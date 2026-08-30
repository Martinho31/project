"""dispatch.live.agent — run_dispatch_cycle + commit + notify, end to end.

_make_power_unit/_make_load are duplicated here rather than imported from
tests/live/test_commit.py — this project's `tests/` has no top-level
__init__.py (only its subpackages do), so a `from tests.live.test_commit
import ...` cross-file import doesn't resolve under pytest's default
rootdir-relative collection. Matches the established convention already used
throughout this codebase (e.g. tests/solver/test_supply_demand.py and
tests/solver/test_cycle.py each duplicate their own copies too)."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from dispatch.db.models.assets import Driver, Facility, PowerUnit, Tractor, Trailer
from dispatch.db.models.enums import (
    AppointmentType, AssignmentState, DriverPayType, DriverStatus, DutyStatus, EquipmentType,
    LoadStatus, SleeperSplitState, StopType, TriggerReason,
)
from dispatch.db.models.hos import HosClock
from dispatch.db.models.loads import Load, LoadRequirement, Stop
from dispatch.live.agent import run_live_cycle
from dispatch.routing.stub import StubRouteProvider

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


def _make_load(session, organization_id, status=LoadStatus.NEW, equipment_type=EquipmentType.DRY_VAN):
    facility = Facility(organization_id=organization_id, name="Test", lat=44.9, lon=-93.2)
    session.add(facility)
    session.flush()
    load = Load(organization_id=organization_id, reference_number=f"L-{id(object())}", status=status, revenue_cents=150_000, created_at=NOW)
    session.add(load)
    session.flush()
    session.add(LoadRequirement(organization_id=organization_id, load_id=load.id, equipment_type=equipment_type, min_length_ft=53, max_weight_lb=44000, required_endorsements=[], team_required=False))
    session.add(Stop(organization_id=organization_id, load_id=load.id, sequence=1, stop_type=StopType.PICKUP, facility_id=facility.id, lat=44.9, lon=-93.2, appointment_type=AppointmentType.FCFS, window_start=NOW + timedelta(hours=1), window_end=NOW + timedelta(hours=3), service_time_minutes=60, weight_lb=10000))
    session.add(Stop(organization_id=organization_id, load_id=load.id, sequence=2, stop_type=StopType.DELIVERY, facility_id=facility.id, lat=44.9, lon=-93.2, appointment_type=AppointmentType.FCFS, window_start=NOW + timedelta(hours=5), window_end=NOW + timedelta(hours=7), service_time_minutes=60, weight_lb=10000))
    session.commit()
    return load


def test_run_live_cycle_commits_a_covered_load_and_sends_email(sqlite_session, org_id):
    unit, driver = _make_power_unit(sqlite_session, org_id)
    driver.email = "driver@example.com"
    sqlite_session.commit()
    load = _make_load(sqlite_session, org_id)

    with patch("dispatch.live.agent.send_assignment_email", return_value=True) as mock_send:
        result = run_live_cycle(
            sqlite_session, org_id, StubRouteProvider(), now=NOW, trigger_reason=TriggerReason.NEW_LOAD,
        )

    assert len(result.committed_assignments) == 1
    assert result.committed_assignments[0].state == AssignmentState.COMMITTED
    assert result.uncovered_load_ids == []
    assert result.notified_load_ids == [load.id]
    assert result.notify_failed_load_ids == []
    mock_send.assert_called_once()
    sent_emails = mock_send.call_args[0][0]
    assert sent_emails == ["driver@example.com"]


def test_run_live_cycle_leaves_an_unassignable_load_uncovered_with_no_email(sqlite_session, org_id):
    # No power unit seeded at all -> the one load can never be covered.
    load = _make_load(sqlite_session, org_id)

    with patch("dispatch.live.agent.send_assignment_email") as mock_send:
        result = run_live_cycle(
            sqlite_session, org_id, StubRouteProvider(), now=NOW, trigger_reason=TriggerReason.NEW_LOAD,
        )

    assert result.committed_assignments == []
    assert result.uncovered_load_ids == [load.id]
    mock_send.assert_not_called()
    sqlite_session.refresh(load)
    assert load.status == LoadStatus.NEW


def test_run_live_cycle_tracks_notify_failure_without_failing_the_cycle(sqlite_session, org_id):
    unit, driver = _make_power_unit(sqlite_session, org_id)
    driver.email = "driver@example.com"
    sqlite_session.commit()
    load = _make_load(sqlite_session, org_id)

    with patch("dispatch.live.agent.send_assignment_email", return_value=False):
        result = run_live_cycle(
            sqlite_session, org_id, StubRouteProvider(), now=NOW, trigger_reason=TriggerReason.NEW_LOAD,
        )

    assert len(result.committed_assignments) == 1  # assignment still committed
    assert result.notify_failed_load_ids == [load.id]
    assert result.notified_load_ids == []


def test_run_live_cycle_never_commits_or_notifies_for_another_organization(sqlite_session, make_organization):
    org_a = make_organization("Org A")
    org_b = make_organization("Org B")
    unit_a, driver_a = _make_power_unit(sqlite_session, org_a)
    driver_a.email = "a@example.com"
    unit_b, driver_b = _make_power_unit(sqlite_session, org_b)
    driver_b.email = "b@example.com"
    sqlite_session.commit()
    load_a = _make_load(sqlite_session, org_a)
    # A second org-A load that unit_a (DRY_VAN trailer) can never cover --
    # org A's own solve leaves this genuinely uncovered, independent of org
    # B entirely. This makes the *correct* expected uncovered_load_ids for
    # org A a specific non-empty, org-A-only set ([load_a2.id]), rather than
    # [] -- which was also the value you'd get if the internal build_demand
    # call were scoped to a nonexistent or wrong organization_id. Without
    # this second load, an org-scoping bug in that call couldn't be
    # distinguished from correct behavior by this test.
    load_a2 = _make_load(sqlite_session, org_a, equipment_type=EquipmentType.REEFER)
    load_b = _make_load(sqlite_session, org_b)

    with patch("dispatch.live.agent.send_assignment_email", return_value=True) as mock_send:
        result = run_live_cycle(sqlite_session, org_a, StubRouteProvider(), now=NOW, trigger_reason=TriggerReason.NEW_LOAD)

    # Only org A's load was ever considered/committed -- org B's run_dispatch_cycle
    # inputs (its power unit, its load) are invisible to this call, so if org
    # scoping anywhere in run_live_cycle broke, org B's load would show up
    # here too (a second committed assignment, a second send_assignment_email
    # call, or org B's load flipping to COVERED).
    assert len(result.committed_assignments) == 1
    assert result.committed_assignments[0].load_id == load_a.id
    mock_send.assert_called_once_with(["a@example.com"], load_a, result.committed_assignments[0])

    # uncovered_load_ids must be exactly org A's own uncoverable load, not []
    # and not org B's load -- this exercises the organization_id scoping in
    # run_live_cycle's own build_demand(organization_id=org_a) call, not just
    # the already-tested scoping inside run_dispatch_cycle.
    assert result.uncovered_load_ids == [load_a2.id]
    sqlite_session.refresh(load_b)
    assert load_b.status == LoadStatus.NEW
