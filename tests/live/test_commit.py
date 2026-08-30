"""dispatch.live.commit — transitioning run_dispatch_cycle's TENTATIVE
Assignment rows to COMMITTED and marking the Load covered."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.exc import NoResultFound

from dispatch.db.models.assignments import Assignment
from dispatch.db.models.enums import AssignmentState, DriverPayType, EquipmentType, LoadStatus, StopType, AppointmentType
from dispatch.db.models.assets import Driver, Facility, PowerUnit, Tractor, Trailer
from dispatch.db.models.hos import HosClock
from dispatch.db.models.loads import Load, LoadRequirement, Stop
from dispatch.db.models.enums import SleeperSplitState, DutyStatus, DriverStatus
from dispatch.live.commit import commit_covered_assignments

NOW = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)


def _make_power_unit(session, organization_id):
    driver = Driver(
        organization_id=organization_id, cdl_number=f"CDL-{id(object())}", domicile_lat=44.9, domicile_lon=-93.2,
        pay_type=DriverPayType.PER_MILE, pay_rate_cents=60, target_weekly_miles=2500, status=DriverStatus.ACTIVE,
    )
    tractor = Tractor(organization_id=organization_id, unit_number=f"T-{id(object())}", cost_per_mile_cents=65)
    trailer = Trailer(organization_id=organization_id, unit_number=f"R-{id(object())}", equipment_type=EquipmentType.DRY_VAN, length_ft=53, max_weight_lb=44000, current_lat=44.9, current_lon=-93.2)
    session.add_all([driver, tractor, trailer])
    session.flush()
    unit = PowerUnit(organization_id=organization_id, tractor_id=tractor.id, trailer_id=trailer.id, driver_ids=[driver.id], effective_from=NOW - timedelta(days=30))
    session.add(unit)
    session.flush()
    session.add(HosClock(
        organization_id=organization_id, driver_id=driver.id, drive_seconds_remaining=11 * 3600,
        window_seconds_remaining=14 * 3600, seconds_until_break_required=8 * 3600, cycle_seconds_remaining=70 * 3600,
        sleeper_split_state=SleeperSplitState.NONE, current_duty_status=DutyStatus.OFF, as_of=NOW,
    ))
    session.commit()
    return unit, driver


def _make_load(session, organization_id, status=LoadStatus.NEW):
    facility = Facility(organization_id=organization_id, name="Test", lat=44.9, lon=-93.2)
    session.add(facility)
    session.flush()
    load = Load(organization_id=organization_id, reference_number=f"L-{id(object())}", status=status, revenue_cents=150_000, created_at=NOW)
    session.add(load)
    session.flush()
    session.add(LoadRequirement(organization_id=organization_id, load_id=load.id, equipment_type=EquipmentType.DRY_VAN, min_length_ft=53, max_weight_lb=44000, required_endorsements=[], team_required=False))
    session.add(Stop(organization_id=organization_id, load_id=load.id, sequence=1, stop_type=StopType.PICKUP, facility_id=facility.id, lat=44.9, lon=-93.2, appointment_type=AppointmentType.FCFS, window_start=NOW + timedelta(hours=1), window_end=NOW + timedelta(hours=3), service_time_minutes=60, weight_lb=10000))
    session.add(Stop(organization_id=organization_id, load_id=load.id, sequence=2, stop_type=StopType.DELIVERY, facility_id=facility.id, lat=44.9, lon=-93.2, appointment_type=AppointmentType.FCFS, window_start=NOW + timedelta(hours=5), window_end=NOW + timedelta(hours=7), service_time_minutes=60, weight_lb=10000))
    session.commit()
    return load


def test_commit_covered_assignments_transitions_tentative_to_committed_and_covers_the_load(sqlite_session, org_id):
    unit, driver = _make_power_unit(sqlite_session, org_id)
    load = _make_load(sqlite_session, org_id)
    assignment = Assignment(
        organization_id=org_id, load_id=load.id, power_unit_id=unit.id, state=AssignmentState.TENTATIVE,
        planned_cost_cents=100_000, created_by="SOLVER", created_at=NOW,
    )
    sqlite_session.add(assignment)
    sqlite_session.commit()

    committed = commit_covered_assignments(sqlite_session, org_id, {load.id: unit.id}, NOW)

    assert len(committed) == 1
    assert committed[0].id == assignment.id
    assert committed[0].state == AssignmentState.COMMITTED
    assert committed[0].committed_at == NOW
    sqlite_session.refresh(load)
    assert load.status == LoadStatus.COVERED


def test_commit_covered_assignments_never_touches_another_organizations_assignment(sqlite_session, make_organization):
    org_a = make_organization("Org A")
    org_b = make_organization("Org B")
    unit_a, _ = _make_power_unit(sqlite_session, org_a)
    unit_b, _ = _make_power_unit(sqlite_session, org_b)
    load_a = _make_load(sqlite_session, org_a)
    load_b = _make_load(sqlite_session, org_b)
    assignment_a = Assignment(organization_id=org_a, load_id=load_a.id, power_unit_id=unit_a.id, state=AssignmentState.TENTATIVE, planned_cost_cents=1, created_by="SOLVER", created_at=NOW)
    assignment_b = Assignment(organization_id=org_b, load_id=load_b.id, power_unit_id=unit_b.id, state=AssignmentState.TENTATIVE, planned_cost_cents=1, created_by="SOLVER", created_at=NOW)
    sqlite_session.add_all([assignment_a, assignment_b])
    sqlite_session.commit()

    commit_covered_assignments(sqlite_session, org_a, {load_a.id: unit_a.id}, NOW)

    sqlite_session.refresh(assignment_b)
    assert assignment_b.state == AssignmentState.TENTATIVE


def test_commit_covered_assignments_cancels_orphaned_tentative_rows_for_the_same_load(sqlite_session, org_id):
    """Simulates orphaned TENTATIVE rows left over from prior shadow-mode
    ticks (shadow/runner.py::run_forever writes a fresh TENTATIVE Assignment
    every cycle and never commits any of them) — see final-review finding
    C3. commit_covered_assignments must still commit today's fresh row and
    clean up the others rather than crashing or leaving them dangling."""
    unit, driver = _make_power_unit(sqlite_session, org_id)
    other_unit, _ = _make_power_unit(sqlite_session, org_id)
    load = _make_load(sqlite_session, org_id)
    orphan_1 = Assignment(
        organization_id=org_id, load_id=load.id, power_unit_id=other_unit.id, state=AssignmentState.TENTATIVE,
        planned_cost_cents=90_000, created_by="SOLVER", created_at=NOW - timedelta(minutes=2),
    )
    orphan_2 = Assignment(
        organization_id=org_id, load_id=load.id, power_unit_id=other_unit.id, state=AssignmentState.TENTATIVE,
        planned_cost_cents=95_000, created_by="SOLVER", created_at=NOW - timedelta(minutes=1),
    )
    fresh = Assignment(
        organization_id=org_id, load_id=load.id, power_unit_id=unit.id, state=AssignmentState.TENTATIVE,
        planned_cost_cents=100_000, created_by="SOLVER", created_at=NOW,
    )
    sqlite_session.add_all([orphan_1, orphan_2, fresh])
    sqlite_session.commit()

    committed = commit_covered_assignments(sqlite_session, org_id, {load.id: unit.id}, NOW)

    assert len(committed) == 1
    assert committed[0].id == fresh.id
    assert committed[0].state == AssignmentState.COMMITTED
    sqlite_session.refresh(orphan_1)
    sqlite_session.refresh(orphan_2)
    assert orphan_1.state == AssignmentState.CANCELLED
    assert orphan_2.state == AssignmentState.CANCELLED


def test_commit_covered_assignments_rejects_another_organizations_load_and_power_unit(sqlite_session, make_organization):
    """Feeds org A's real (load_id, power_unit_id) pair into a call made
    *as* org B. Unlike the sibling cross-tenant test above, load_id/power_unit_id
    here genuinely belong to org A's own TENTATIVE assignment — so this only
    fails to match if the organization_id clause in commit_covered_assignments'
    query is actually applied. Without that clause, this call would incorrectly
    commit org A's assignment and cover org A's load under an org B call."""
    org_a = make_organization("Org A")
    org_b = make_organization("Org B")
    unit_a, _ = _make_power_unit(sqlite_session, org_a)
    load_a = _make_load(sqlite_session, org_a)
    assignment_a = Assignment(organization_id=org_a, load_id=load_a.id, power_unit_id=unit_a.id, state=AssignmentState.TENTATIVE, planned_cost_cents=1, created_by="SOLVER", created_at=NOW)
    sqlite_session.add(assignment_a)
    sqlite_session.commit()

    with pytest.raises(NoResultFound):
        commit_covered_assignments(sqlite_session, org_b, {load_a.id: unit_a.id}, NOW)

    sqlite_session.refresh(assignment_a)
    sqlite_session.refresh(load_a)
    assert assignment_a.state == AssignmentState.TENTATIVE
    assert load_a.status == LoadStatus.NEW
