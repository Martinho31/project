"""evaluate_pair: the feasibility oracle wired up (architecture §4). Cheap
structural checks (equipment, dimensions, endorsements, team) run first and
never touch simulate_trip or routing — an illegal pairing is absent from the
cost matrix, never priced as merely "expensive" (invariant 3). Only pairs
that survive those checks get a real HOS simulation and, if feasible, a real
dollar price.
"""
from datetime import datetime

from dispatch.cost.config import CostWeights
from dispatch.cost.model import compute_cost_breakdown
from dispatch.cost.types import DriverPayBasis, TripPricingInput
from dispatch.hos.simulate import Feasible, simulate_trip
from dispatch.hos.types import AppointmentType, DutyStatus, InfeasibilityReason, TripStop
from dispatch.routing.provider import RouteProvider
from dispatch.routing.types import TruckProfile
from dispatch.solver.types import DemandLoad, PairEvaluation, SupplyUnit


def _check_structural_feasibility(supply: SupplyUnit, demand: DemandLoad) -> InfeasibilityReason | None:
    if supply.equipment_type != demand.equipment_type:
        return InfeasibilityReason.EQUIPMENT_MISMATCH
    if supply.trailer_length_ft < demand.min_length_ft:
        return InfeasibilityReason.WEIGHT_LENGTH
    if supply.trailer_max_weight_lb < demand.max_weight_lb:
        return InfeasibilityReason.WEIGHT_LENGTH
    if demand.temp_f is not None:
        if supply.trailer_temp_min_f is None or supply.trailer_temp_max_f is None:
            return InfeasibilityReason.EQUIPMENT_MISMATCH
        if not (supply.trailer_temp_min_f <= demand.temp_f <= supply.trailer_temp_max_f):
            return InfeasibilityReason.EQUIPMENT_MISMATCH
    if demand.team_required and len(supply.crew_clocks) < 2:
        return InfeasibilityReason.TEAM_REQUIRED
    crew_endorsements = {e for driver in supply.crew_drivers for e in driver.endorsements}
    if not set(demand.required_endorsements).issubset(crew_endorsements):
        return InfeasibilityReason.ENDORSEMENT
    return None


def _infeasible(supply_id: int, load_id: int, reason: InfeasibilityReason) -> PairEvaluation:
    return PairEvaluation(
        power_unit_id=supply_id, load_id=load_id, feasible=False,
        infeasibility_reason=reason, cost_cents=None, cost_breakdown=None,
    )


def build_internal_trip_stops(demand: DemandLoad, route_provider: RouteProvider) -> list[TripStop] | None:
    """The legs from stop[0] to stop[1], stop[1] to stop[2], etc. — every leg
    of a load's own stop sequence EXCEPT the deadhead into stop[0], which
    depends on which truck is being evaluated and so can't be precomputed
    here. These don't vary by truck at all, so computing them once per load
    and reusing across every (truck, load) pair evaluated against it avoids
    redundant routing calls at dispatch-cycle scale (150 units x 500 loads
    would otherwise repeat the same lookup up to 150 times per load). Returns
    None if any leg has no route.
    """
    profile = TruckProfile(equipment_type=demand.equipment_type)
    stops = demand.stops
    trip_stops: list[TripStop] = []
    for i in range(1, len(stops)):
        leg = route_provider.matrix([stops[i - 1].location], [stops[i].location], profile)[0][0]
        if leg is None:
            return None
        stop = stops[i]
        trip_stops.append(
            TripStop(
                location=stop.location, drive_seconds_from_prev=leg.drive_seconds, miles_from_prev=leg.miles,
                appointment_type=stop.appointment_type, window_start=stop.window_start, window_end=stop.window_end,
                service_time_seconds=stop.service_time_seconds, stop_id=stop.stop_id,
            )
        )
    return trip_stops


def evaluate_pair(
    supply: SupplyUnit,
    demand: DemandLoad,
    route_provider: RouteProvider,
    weights: CostWeights,
    now: datetime,
    home_time_hard_cutoff_hours: int = 24,
    destination_dwell_p50_minutes: int | None = None,
    destination_value_index: int | None = None,
    internal_trip_stops: list[TripStop] | None = None,
) -> PairEvaluation:
    """`internal_trip_stops`, if provided, must be the result of
    `build_internal_trip_stops(demand, route_provider)` — passing it lets a
    caller evaluating many trucks against the same load skip recomputing
    those legs on every call. Left as None, this computes them itself
    (simpler for one-off use and existing tests; no behavior difference)."""
    structural_reason = _check_structural_feasibility(supply, demand)
    if structural_reason is not None:
        return _infeasible(supply.power_unit_id, demand.load_id, structural_reason)

    profile = TruckProfile(equipment_type=supply.equipment_type)
    first_stop = demand.stops[0]
    deadhead_leg = route_provider.matrix([supply.free_location], [first_stop.location], profile)[0][0]
    if deadhead_leg is None:
        return _infeasible(supply.power_unit_id, demand.load_id, InfeasibilityReason.NO_ROUTE)

    trip_stops: list[TripStop] = [
        TripStop(
            location=first_stop.location, drive_seconds_from_prev=deadhead_leg.drive_seconds,
            miles_from_prev=deadhead_leg.miles, appointment_type=first_stop.appointment_type,
            window_start=first_stop.window_start, window_end=first_stop.window_end,
            service_time_seconds=first_stop.service_time_seconds, stop_id=first_stop.stop_id,
        )
    ]
    if internal_trip_stops is None:
        internal_trip_stops = build_internal_trip_stops(demand, route_provider)
        if internal_trip_stops is None:
            return _infeasible(supply.power_unit_id, demand.load_id, InfeasibilityReason.NO_ROUTE)
    trip_stops.extend(internal_trip_stops)

    result = simulate_trip(supply.crew_clocks, supply.free_location, supply.free_at, trip_stops)

    if not isinstance(result, Feasible):
        return _infeasible(supply.power_unit_id, demand.load_id, result.reason)

    deadhead_miles = trip_stops[0].miles_from_prev
    loaded_miles = sum(s.miles_from_prev for s in trip_stops[1:])

    drive_seconds_by_driver = [0] * len(supply.crew_clocks)
    for event in result.events:
        if event.kind == "DRIVE" and event.driver_index is not None:
            drive_seconds_by_driver[event.driver_index] += int((event.end_time - event.start_time).total_seconds())

    total_miles = deadhead_miles + loaded_miles
    driver_pay_bases = [
        DriverPayBasis(
            pay_type=driver.pay_type, pay_rate_cents=driver.pay_rate_cents, drive_seconds=drive_seconds_by_driver[i],
            home_time_promised_by=driver.home_time_promised_by, current_week_miles_before_trip=driver.current_week_miles,
            target_weekly_miles=driver.target_weekly_miles,
        )
        for i, driver in enumerate(supply.crew_drivers)
    ]

    last_stop = demand.stops[-1]
    will_miss_preferred_window = (
        last_stop.appointment_type != AppointmentType.STRICT and result.arrival_times[-1] > last_stop.window_end
    )

    pricing_input = TripPricingInput(
        deadhead_miles=deadhead_miles, loaded_miles=loaded_miles, trip_events=result.events,
        trip_end_time=result.end_time, revenue_cents=demand.revenue_cents, drivers=driver_pay_bases,
        destination_dwell_p50_minutes=destination_dwell_p50_minutes, will_miss_preferred_window=will_miss_preferred_window,
        destination_value_index=destination_value_index,
    )
    breakdown = compute_cost_breakdown(
        pricing_input, supply.cost_per_mile_cents, weights, home_time_hard_cutoff_hours
    )

    return PairEvaluation(
        power_unit_id=supply.power_unit_id, load_id=demand.load_id, feasible=True,
        infeasibility_reason=None, cost_cents=sum(breakdown.values()), cost_breakdown=breakdown,
        deadhead_miles=deadhead_miles, loaded_miles=loaded_miles,
    )
