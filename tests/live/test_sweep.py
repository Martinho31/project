"""dispatch.live.sweep — the backlog sweep, closing the driver-availability
gap (see the spec's Architecture section: availability isn't a real DB
event, so this re-runs the live cycle only for organizations still sitting
on an uncovered load).

_make_load/_make_power_unit are duplicated here rather than imported from
tests/live/test_commit.py — see test_agent.py's identical note (Task 6):
`tests/` has no top-level __init__.py, so that cross-file import doesn't
resolve under pytest's default rootdir-relative collection."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from dispatch.db.models.assets import Driver, Facility, PowerUnit, Tractor, Trailer
from dispatch.db.models.enums import (
    AppointmentType, DriverPayType, DriverStatus, DutyStatus, EquipmentType,
    LoadStatus, SleeperSplitState, StopType, TriggerReason,
)
from dispatch.db.models.hos import HosClock
from dispatch.db.models.loads import Load, LoadRequirement, Stop
from dispatch.live.sweep import run_backlog_sweep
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


def test_run_backlog_sweep_only_touches_organizations_with_an_uncovered_load(sqlite_session_factory, make_organization_via_factory):
    org_with_backlog = make_organization_via_factory("Has Backlog")
    org_fully_covered = make_organization_via_factory("Fully Covered")

    with sqlite_session_factory() as session:
        _make_load(session, org_with_backlog)  # no power unit seeded -> stays uncovered
        # org_fully_covered has a Load row too, deliberately not status=NEW: if
        # the LoadStatus.NEW filter in run_backlog_sweep's query were dropped
        # (or replaced with e.g. "any load exists for this org"), this row
        # would make org_fully_covered incorrectly get swept as well, and the
        # assertion below would fail. A version of this test where
        # org_fully_covered has no Load row at all would pass regardless of
        # whether that filter exists -- it wouldn't actually exercise it.
        _make_load(session, org_fully_covered, status=LoadStatus.COVERED)
        unit, driver = _make_power_unit(session, org_fully_covered)
        driver.email = "driver@example.com"
        session.commit()

    with patch("dispatch.live.sweep.run_live_cycle", wraps=lambda *a, **k: None) as mock_run:
        mock_run.return_value = None
        run_backlog_sweep(sqlite_session_factory, StubRouteProvider(), now=NOW)

    called_org_ids = [call.args[1] for call in mock_run.call_args_list]
    assert called_org_ids == [org_with_backlog]


def test_run_backlog_sweep_uses_backlog_sweep_trigger_reason(sqlite_session_factory, make_organization_via_factory):
    org_with_backlog = make_organization_via_factory("Has Backlog")
    with sqlite_session_factory() as session:
        _make_load(session, org_with_backlog)

    with patch("dispatch.live.sweep.run_live_cycle") as mock_run:
        run_backlog_sweep(sqlite_session_factory, StubRouteProvider(), now=NOW)

    assert mock_run.call_args.kwargs["trigger_reason"] == TriggerReason.BACKLOG_SWEEP


def test_run_backlog_sweep_continues_past_one_organizations_failure(sqlite_session_factory, make_organization_via_factory):
    org_a = make_organization_via_factory("Org A")
    org_b = make_organization_via_factory("Org B")
    with sqlite_session_factory() as session:
        _make_load(session, org_a)
        _make_load(session, org_b)

    with patch("dispatch.live.sweep.run_live_cycle", side_effect=[Exception("boom"), None]) as mock_run:
        run_backlog_sweep(sqlite_session_factory, StubRouteProvider(), now=NOW)

    assert mock_run.call_count == 2
