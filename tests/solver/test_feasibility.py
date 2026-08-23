"""evaluate_pair: ties HOS simulation (Milestone 1), routing (Milestone 2),
and cost pricing (Milestone 3) together for one (truck, load) pairing.
Cheap structural checks (equipment, dims, endorsements, team) run before any
HOS simulation or routing call — infeasible pairs never reach simulate_trip.
"""
from datetime import datetime, timedelta, timezone

from dispatch.cost.config import CostWeights
from dispatch.cost.types import DriverPayType
from dispatch.hos.clock import HosClock
from dispatch.hos.types import AppointmentType, DutyStatus, InfeasibilityReason, LatLon, SleeperSplitState
from dispatch.routing.stub import StubRouteProvider
from dispatch.solver.feasibility import evaluate_pair
from dispatch.solver.types import DemandLoad, DriverProfile, StopInfo, SupplyUnit

NOW = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)
HERE = LatLon(44.9778, -93.2650)
THERE = LatLon(41.8781, -87.6298)
WEIGHTS = CostWeights()
ROUTES = StubRouteProvider()


def fresh_clock() -> HosClock:
    return HosClock(
        drive_seconds_remaining=11 * 3600, window_seconds_remaining=14 * 3600,
        seconds_until_break_required=8 * 3600, cycle_seconds_remaining=70 * 3600,
        sleeper_split_state=SleeperSplitState.NONE, current_duty_status=DutyStatus.OFF, as_of=NOW,
    )


def driver_profile(**overrides) -> DriverProfile:
    base = dict(
        driver_id=1, endorsements=[], pay_type=DriverPayType.PER_MILE, pay_rate_cents=60,
        home_time_promised_by=None, current_week_miles=2000, target_weekly_miles=2500,
    )
    base.update(overrides)
    return DriverProfile(**base)


def supply(**overrides) -> SupplyUnit:
    base = dict(
        power_unit_id=1, cost_per_mile_cents=65, equipment_type="DRY_VAN",
        trailer_length_ft=53, trailer_max_weight_lb=44000, trailer_temp_min_f=None, trailer_temp_max_f=None,
        crew_clocks=[fresh_clock()], crew_drivers=[driver_profile()],
        free_at=NOW, free_location=HERE,
    )
    base.update(overrides)
    return SupplyUnit(**base)


def demand(**overrides) -> DemandLoad:
    base = dict(
        load_id=1, revenue_cents=150_000, purchased_transport_cost_cents=172_500,
        equipment_type="DRY_VAN", min_length_ft=53, max_weight_lb=44000,
        required_endorsements=[], team_required=False, temp_f=None,
        stops=[
            StopInfo(
                stop_id=1, location=HERE, appointment_type=AppointmentType.WINDOW,
                window_start=NOW + timedelta(hours=1), window_end=NOW + timedelta(hours=3),
                service_time_seconds=1800, weight_lb=20000,
            ),
            StopInfo(
                stop_id=2, location=THERE, appointment_type=AppointmentType.WINDOW,
                window_start=NOW + timedelta(hours=8), window_end=NOW + timedelta(hours=12),
                service_time_seconds=1800, weight_lb=20000,
            ),
        ],
    )
    base.update(overrides)
    return DemandLoad(**base)


def test_equipment_mismatch_is_infeasible_without_needing_hos_or_routing():
    result = evaluate_pair(supply(equipment_type="DRY_VAN"), demand(equipment_type="REEFER"), ROUTES, WEIGHTS, NOW)
    assert result.feasible is False
    assert result.infeasibility_reason == InfeasibilityReason.EQUIPMENT_MISMATCH
    assert result.cost_cents is None


def test_trailer_too_short_is_infeasible():
    result = evaluate_pair(supply(trailer_length_ft=48), demand(min_length_ft=53), ROUTES, WEIGHTS, NOW)
    assert result.infeasibility_reason == InfeasibilityReason.WEIGHT_LENGTH


def test_trailer_under_max_weight_capacity_is_infeasible():
    result = evaluate_pair(supply(trailer_max_weight_lb=40000), demand(max_weight_lb=44000), ROUTES, WEIGHTS, NOW)
    assert result.infeasibility_reason == InfeasibilityReason.WEIGHT_LENGTH


def test_missing_hazmat_endorsement_is_infeasible():
    result = evaluate_pair(
        supply(crew_drivers=[driver_profile(endorsements=[])]),
        demand(required_endorsements=["HAZMAT"]),
        ROUTES, WEIGHTS, NOW,
    )
    assert result.infeasibility_reason == InfeasibilityReason.ENDORSEMENT


def test_a_crew_member_with_the_endorsement_makes_it_feasible_on_that_check():
    result = evaluate_pair(
        supply(crew_drivers=[driver_profile(endorsements=["HAZMAT"])]),
        demand(required_endorsements=["HAZMAT"]),
        ROUTES, WEIGHTS, NOW,
    )
    assert result.infeasibility_reason != InfeasibilityReason.ENDORSEMENT


def test_team_required_but_solo_crew_is_infeasible():
    result = evaluate_pair(
        supply(crew_clocks=[fresh_clock()], crew_drivers=[driver_profile()]),
        demand(team_required=True),
        ROUTES, WEIGHTS, NOW,
    )
    assert result.infeasibility_reason == InfeasibilityReason.TEAM_REQUIRED


def test_reefer_load_on_a_trailer_without_temp_range_is_infeasible():
    result = evaluate_pair(
        supply(equipment_type="REEFER", trailer_temp_min_f=None, trailer_temp_max_f=None),
        demand(equipment_type="REEFER", temp_f=36),
        ROUTES, WEIGHTS, NOW,
    )
    assert result.infeasibility_reason == InfeasibilityReason.EQUIPMENT_MISMATCH


def test_a_structurally_valid_pair_is_priced():
    result = evaluate_pair(supply(), demand(), ROUTES, WEIGHTS, NOW)
    assert result.feasible is True
    assert result.infeasibility_reason is None
    assert result.cost_cents == sum(result.cost_breakdown.values())


def test_hos_infeasibility_propagates_through_with_its_real_reason():
    """A structurally fine pair that's still legally impossible — the same
    canonical case from Milestone 1, now flowing through the solver layer."""
    tight_driver = supply(crew_clocks=[fresh_clock().advance(11 * 3600 - 40 * 60, DutyStatus.D)])
    far_demand = demand(
        stops=[
            StopInfo(
                stop_id=1, location=HERE, appointment_type=AppointmentType.FCFS,
                window_start=NOW, window_end=NOW + timedelta(hours=8), service_time_seconds=1800, weight_lb=20000,
            ),
            StopInfo(
                stop_id=2, location=LatLon(25.7617, -80.1918), appointment_type=AppointmentType.STRICT,  # Miami — far
                window_start=NOW + timedelta(hours=9), window_end=NOW + timedelta(hours=9),
                service_time_seconds=1800, weight_lb=20000,
            ),
        ]
    )
    result = evaluate_pair(tight_driver, far_demand, ROUTES, WEIGHTS, NOW)
    assert result.feasible is False
    assert result.infeasibility_reason == InfeasibilityReason.MISSED_APPOINTMENT


def test_projected_availability_beats_current_availability():
    """Required case (architecture §6.2): a truck delivering near the
    shipper in 3 hours must beat an empty truck 100 miles away for a load
    picking up in 5 hours — supply is projected, never filtered on
    `status = 'AVAILABLE'` (invariant 6)."""
    pickup_location = LatLon(44.0121, -92.4802)  # Rochester, MN

    soon_free_nearby = supply(
        power_unit_id=1,
        free_at=NOW + timedelta(hours=3),
        free_location=LatLon(44.05, -92.47),  # a few miles from the pickup
    )
    free_now_but_far = supply(
        power_unit_id=2,
        free_at=NOW,
        free_location=LatLon(44.9778, -93.2650),  # Minneapolis — 100 miles from the pickup
    )
    load = demand(
        stops=[
            StopInfo(
                stop_id=1, location=pickup_location, appointment_type=AppointmentType.WINDOW,
                window_start=NOW + timedelta(hours=5), window_end=NOW + timedelta(hours=7),
                service_time_seconds=1800, weight_lb=20000,
            ),
            StopInfo(
                stop_id=2, location=THERE, appointment_type=AppointmentType.WINDOW,
                window_start=NOW + timedelta(hours=12), window_end=NOW + timedelta(hours=16),
                service_time_seconds=1800, weight_lb=20000,
            ),
        ]
    )

    nearby_result = evaluate_pair(soon_free_nearby, load, ROUTES, WEIGHTS, NOW)
    far_result = evaluate_pair(free_now_but_far, load, ROUTES, WEIGHTS, NOW)

    assert nearby_result.feasible is True
    assert far_result.feasible is True
    assert nearby_result.cost_cents < far_result.cost_cents
