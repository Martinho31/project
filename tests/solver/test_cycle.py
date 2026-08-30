"""run_dispatch_cycle: the full loop wired end to end against a real
(SQLite-backed) session — supply + demand builders, feasibility+cost for
every pair, min-cost flow, and persistence to dispatch_runs/dispatch_decisions
plus TENTATIVE assignments. Shadow mode: nothing operational is ever touched.
"""
from datetime import datetime, timedelta, timezone

from dispatch.db.models.assets import Driver, Facility, PowerUnit, Tractor, Trailer
from dispatch.db.models.audit import DispatchDecision, DispatchRun
from dispatch.db.models.assignments import Assignment
from dispatch.db.models.enums import (
    AppointmentType, AssignmentState, DispatchRunMode, DriverPayType, DriverStatus,
    DutyStatus, EquipmentType, LoadStatus, SleeperSplitState, StopType, TriggerReason,
)
from dispatch.db.models.hos import HosClock
from dispatch.db.models.loads import Load, LoadRequirement, Stop
from dispatch.routing.stub import StubRouteProvider
from dispatch.solver.cycle import run_dispatch_cycle

NOW = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)


def _make_power_unit(session, organization_id, lat, lon):
    driver = Driver(
        organization_id=organization_id,
        cdl_number=f"CDL-{id(object())}", domicile_lat=lat, domicile_lon=lon,
        pay_type=DriverPayType.PER_MILE, pay_rate_cents=60, endorsements=[],
        target_weekly_miles=2500, status=DriverStatus.ACTIVE,
    )
    tractor = Tractor(organization_id=organization_id, unit_number=f"T-{id(object())}", cost_per_mile_cents=65)
    trailer = Trailer(organization_id=organization_id, unit_number=f"R-{id(object())}", equipment_type=EquipmentType.DRY_VAN, length_ft=53, max_weight_lb=44000, current_lat=lat, current_lon=lon)
    session.add_all([driver, tractor, trailer])
    session.flush()
    unit = PowerUnit(organization_id=organization_id, tractor_id=tractor.id, trailer_id=trailer.id, driver_ids=[driver.id], effective_from=NOW - timedelta(days=30))
    session.add(unit)
    session.flush()
    session.add(HosClock(
        organization_id=organization_id,
        driver_id=driver.id, drive_seconds_remaining=11 * 3600, window_seconds_remaining=14 * 3600,
        seconds_until_break_required=8 * 3600, cycle_seconds_remaining=70 * 3600,
        sleeper_split_state=SleeperSplitState.NONE, current_duty_status=DutyStatus.OFF, as_of=NOW,
    ))
    return unit


def _make_load(session, organization_id, lat, lon, revenue_cents=150_000):
    facility = Facility(organization_id=organization_id, name="Test", lat=lat, lon=lon)
    session.add(facility)
    session.flush()
    load = Load(organization_id=organization_id, reference_number=f"L-{id(object())}", status=LoadStatus.NEW, revenue_cents=revenue_cents, purchased_transport_cost_cents=round(revenue_cents * 1.15), created_at=NOW)
    session.add(load)
    session.flush()
    session.add(LoadRequirement(organization_id=organization_id, load_id=load.id, equipment_type=EquipmentType.DRY_VAN, min_length_ft=53, max_weight_lb=44000, required_endorsements=[], team_required=False))
    session.add(Stop(organization_id=organization_id, load_id=load.id, sequence=1, stop_type=StopType.PICKUP, facility_id=facility.id, lat=lat, lon=lon, appointment_type=AppointmentType.WINDOW, window_start=NOW + timedelta(hours=2), window_end=NOW + timedelta(hours=4), service_time_minutes=30, weight_lb=20000))
    session.add(Stop(organization_id=organization_id, load_id=load.id, sequence=2, stop_type=StopType.DELIVERY, facility_id=facility.id, lat=lat + 1, lon=lon + 1, appointment_type=AppointmentType.WINDOW, window_start=NOW + timedelta(hours=10), window_end=NOW + timedelta(hours=14), service_time_minutes=30, weight_lb=20000))
    return load


def test_run_dispatch_cycle_persists_a_run_decisions_and_tentative_assignments(sqlite_session, org_id):
    unit = _make_power_unit(sqlite_session, org_id, 44.98, -93.27)
    load = _make_load(sqlite_session, org_id, 44.98, -93.27)
    sqlite_session.commit()

    result = run_dispatch_cycle(sqlite_session, org_id, StubRouteProvider(), now=NOW, horizon_hours=12)

    run = sqlite_session.get(DispatchRun, result.run_id)
    assert run.organization_id == org_id
    assert run.mode == DispatchRunMode.SHADOW
    assert run.n_units == 1
    assert run.n_loads == 1

    decisions = sqlite_session.query(DispatchDecision).filter_by(run_id=run.id).all()
    assert len(decisions) == 1  # exactly one (unit, load) pair was considered
    assert decisions[0].feasible is True
    assert decisions[0].chosen is True
    assert decisions[0].cost_breakdown is not None
    assert decisions[0].organization_id == org_id

    assignments = sqlite_session.query(Assignment).all()
    assert len(assignments) == 1
    assert assignments[0].load_id == load.id
    assert assignments[0].power_unit_id == unit.id
    assert assignments[0].state == AssignmentState.TENTATIVE
    assert assignments[0].created_by == "SOLVER"
    assert assignments[0].organization_id == org_id

    assert result.assignments == {load.id: unit.id}


def test_run_dispatch_cycle_logs_infeasible_pairs_too_not_just_chosen_ones(sqlite_session, org_id):
    """Invariant 4: every considered pair is logged, feasible or not."""
    _make_power_unit(sqlite_session, org_id, 44.98, -93.27)  # dry van
    hazmat_load = _make_load(sqlite_session, org_id, 44.98, -93.27)
    sqlite_session.flush()
    # Make the load require an endorsement nothing in the fleet has.
    req = sqlite_session.query(LoadRequirement).filter_by(load_id=hazmat_load.id).one()
    req.required_endorsements = ["HAZMAT"]
    sqlite_session.commit()

    result = run_dispatch_cycle(sqlite_session, org_id, StubRouteProvider(), now=NOW, horizon_hours=12)

    decisions = sqlite_session.query(DispatchDecision).all()
    assert len(decisions) == 1
    assert decisions[0].feasible is False
    assert decisions[0].infeasibility_reason.value == "ENDORSEMENT"
    assert result.assignments == {}


def test_run_dispatch_cycle_never_creates_assignments_or_decisions_for_another_organization(sqlite_session, make_organization):
    org_a = make_organization("Org A")
    org_b = make_organization("Org B")
    _make_power_unit(sqlite_session, org_a, 44.98, -93.27)
    _make_load(sqlite_session, org_a, 44.98, -93.27)
    _make_power_unit(sqlite_session, org_b, 44.98, -93.27)
    _make_load(sqlite_session, org_b, 44.98, -93.27)
    sqlite_session.commit()

    result = run_dispatch_cycle(sqlite_session, org_a, StubRouteProvider(), now=NOW, horizon_hours=12)

    run = sqlite_session.get(DispatchRun, result.run_id)
    assert run.n_units == 1  # only org A's power unit, not org B's
    assert run.n_loads == 1  # only org A's load, not org B's

    decisions = sqlite_session.query(DispatchDecision).filter_by(run_id=run.id).all()
    assert all(d.organization_id == org_a for d in decisions)

    assignments_a = sqlite_session.query(Assignment).filter_by(organization_id=org_a).all()
    assert len(assignments_a) == 1
    assignments_b = sqlite_session.query(Assignment).filter_by(organization_id=org_b).all()
    assert assignments_b == []


def test_run_dispatch_cycle_records_the_given_trigger_reason(sqlite_session, org_id):
    unit = _make_power_unit(sqlite_session, org_id, 44.98, -93.27)
    load = _make_load(sqlite_session, org_id, 44.98, -93.27)
    sqlite_session.commit()

    result = run_dispatch_cycle(
        sqlite_session, org_id, StubRouteProvider(), now=NOW, horizon_hours=12,
        trigger_reason=TriggerReason.BACKLOG_SWEEP,
    )

    run = sqlite_session.get(DispatchRun, result.run_id)
    assert run.trigger_reason == TriggerReason.BACKLOG_SWEEP


def test_run_dispatch_cycle_defaults_trigger_reason_to_new_load(sqlite_session, org_id):
    unit = _make_power_unit(sqlite_session, org_id, 44.98, -93.27)
    load = _make_load(sqlite_session, org_id, 44.98, -93.27)
    sqlite_session.commit()

    result = run_dispatch_cycle(sqlite_session, org_id, StubRouteProvider(), now=NOW, horizon_hours=12)

    run = sqlite_session.get(DispatchRun, result.run_id)
    assert run.trigger_reason == TriggerReason.NEW_LOAD
