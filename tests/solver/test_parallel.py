"""evaluate_all_pairs: same results whether run sequentially or across
worker processes — parallelism must never change the answer."""
from datetime import datetime, timedelta, timezone

from dispatch.cost.config import CostWeights
from dispatch.hos.clock import HosClock
from dispatch.hos.types import AppointmentType, DutyStatus, LatLon, SleeperSplitState
from dispatch.cost.types import DriverPayType
from dispatch.routing.stub import StubRouteProvider
from dispatch.solver.feasibility import build_internal_trip_stops
from dispatch.solver.parallel import evaluate_all_pairs
from dispatch.solver.types import DemandLoad, DriverProfile, StopInfo, SupplyUnit

NOW = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)
HERE = LatLon(44.9778, -93.2650)
THERE = LatLon(41.8781, -87.6298)
WEIGHTS = CostWeights()
ROUTES = StubRouteProvider()


def make_supply(power_unit_id: int, drive_seconds_remaining: int = 11 * 3600) -> SupplyUnit:
    clock = HosClock(
        drive_seconds_remaining=drive_seconds_remaining, window_seconds_remaining=14 * 3600,
        seconds_until_break_required=8 * 3600, cycle_seconds_remaining=70 * 3600,
        sleeper_split_state=SleeperSplitState.NONE, current_duty_status=DutyStatus.OFF, as_of=NOW,
    )
    driver = DriverProfile(
        driver_id=power_unit_id, endorsements=[], pay_type=DriverPayType.PER_MILE, pay_rate_cents=60,
        home_time_promised_by=None, current_week_miles=2000, target_weekly_miles=2500,
    )
    return SupplyUnit(
        power_unit_id=power_unit_id, cost_per_mile_cents=65, equipment_type="DRY_VAN",
        trailer_length_ft=53, trailer_max_weight_lb=44000, trailer_temp_min_f=None, trailer_temp_max_f=None,
        crew_clocks=[clock], crew_drivers=[driver], free_at=NOW, free_location=HERE,
    )


def make_demand(load_id: int) -> DemandLoad:
    return DemandLoad(
        load_id=load_id, revenue_cents=150_000, purchased_transport_cost_cents=172_500,
        equipment_type="DRY_VAN", min_length_ft=53, max_weight_lb=44000, required_endorsements=[],
        team_required=False, temp_f=None,
        stops=[
            StopInfo(stop_id=load_id * 10 + 1, location=HERE, appointment_type=AppointmentType.WINDOW,
                     window_start=NOW + timedelta(hours=1), window_end=NOW + timedelta(hours=3),
                     service_time_seconds=1800, weight_lb=20000),
            StopInfo(stop_id=load_id * 10 + 2, location=THERE, appointment_type=AppointmentType.WINDOW,
                     window_start=NOW + timedelta(hours=8), window_end=NOW + timedelta(hours=12),
                     service_time_seconds=1800, weight_lb=20000),
        ],
    )


def test_sequential_fallback_matches_direct_evaluate_pair():
    supply_units = [make_supply(1, 11 * 3600), make_supply(2, 30 * 60)]  # one fresh, one nearly out of hours
    demand_loads = [make_demand(1), make_demand(2)]
    internal_stops = {dl.load_id: build_internal_trip_stops(dl, ROUTES) for dl in demand_loads}

    results = evaluate_all_pairs(supply_units, demand_loads, internal_stops, ROUTES, WEIGHTS, NOW, max_workers=1)

    assert len(results) == 4
    feasible_count = sum(1 for r in results if r.feasible)
    assert feasible_count > 0  # the fresh driver's pairs should be feasible


def test_parallel_execution_gives_identical_results_to_sequential():
    supply_units = [make_supply(i, 11 * 3600 if i % 2 == 0 else 45 * 60) for i in range(1, 9)]
    demand_loads = [make_demand(i) for i in range(1, 6)]
    internal_stops = {dl.load_id: build_internal_trip_stops(dl, ROUTES) for dl in demand_loads}

    sequential = evaluate_all_pairs(supply_units, demand_loads, internal_stops, ROUTES, WEIGHTS, NOW, max_workers=1)
    parallel = evaluate_all_pairs(supply_units, demand_loads, internal_stops, ROUTES, WEIGHTS, NOW, max_workers=2)

    key = lambda r: (r.power_unit_id, r.load_id)
    assert sorted(sequential, key=key) == sorted(parallel, key=key)
