"""replay_day / replay_week: reprocess historical days with the same
dispatch cycle the live runner would have executed."""
from datetime import datetime, timedelta, timezone

from dispatch.db.models.assets import Driver, Facility, PowerUnit, Tractor, Trailer
from dispatch.db.models.audit import DispatchRun
from dispatch.db.models.enums import (
    AppointmentType, DriverPayType, DriverStatus, DutyStatus, EquipmentType,
    LoadStatus, SleeperSplitState, StopType,
)
from dispatch.db.models.hos import HosClock
from dispatch.db.models.loads import Load, LoadRequirement, Stop
from dispatch.routing.stub import StubRouteProvider
from dispatch.shadow.replay import replay_day, replay_week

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


def _make_load(session, organization_id, lat, lon):
    facility = Facility(organization_id=organization_id, name="Test", lat=lat, lon=lon)
    session.add(facility)
    session.flush()
    load = Load(organization_id=organization_id, reference_number=f"L-{id(object())}", status=LoadStatus.NEW, revenue_cents=150_000, purchased_transport_cost_cents=172_500, created_at=NOW)
    session.add(load)
    session.flush()
    session.add(LoadRequirement(organization_id=organization_id, load_id=load.id, equipment_type=EquipmentType.DRY_VAN, min_length_ft=53, max_weight_lb=44000, required_endorsements=[], team_required=False))
    session.add(Stop(organization_id=organization_id, load_id=load.id, sequence=1, stop_type=StopType.PICKUP, facility_id=facility.id, lat=lat, lon=lon, appointment_type=AppointmentType.WINDOW, window_start=NOW + timedelta(hours=2), window_end=NOW + timedelta(hours=4), service_time_minutes=30, weight_lb=20000))
    session.add(Stop(organization_id=organization_id, load_id=load.id, sequence=2, stop_type=StopType.DELIVERY, facility_id=facility.id, lat=lat + 1, lon=lon + 1, appointment_type=AppointmentType.WINDOW, window_start=NOW + timedelta(hours=10), window_end=NOW + timedelta(hours=14), service_time_minutes=30, weight_lb=20000))
    return load


def test_replay_day_runs_exactly_the_requested_number_of_cycles(sqlite_session, org_id):
    _make_power_unit(sqlite_session, org_id, 44.98, -93.27)
    _make_load(sqlite_session, org_id, 44.98, -93.27)
    sqlite_session.commit()

    results = replay_day(sqlite_session, org_id, StubRouteProvider(), day=NOW.date(), cycles_per_day=3)

    assert len(results) == 3
    assert sqlite_session.query(DispatchRun).count() == 3
    assert all(r.n_units == 1 for r in results)


def test_replay_week_runs_seven_days_worth_of_cycles(sqlite_session, org_id):
    _make_power_unit(sqlite_session, org_id, 44.98, -93.27)
    _make_load(sqlite_session, org_id, 44.98, -93.27)
    sqlite_session.commit()

    results = replay_week(sqlite_session, org_id, StubRouteProvider(), start_day=NOW.date(), cycles_per_day=1)

    assert len(results) == 7
    assert sqlite_session.query(DispatchRun).count() == 7
    # the seeded load's pickup window is within the first day's horizon
    assert results[0].n_loads == 1


def test_replay_day_never_mixes_in_another_organizations_fleet_or_loads(sqlite_session, make_organization):
    org_a = make_organization("Org A")
    org_b = make_organization("Org B")
    _make_power_unit(sqlite_session, org_a, 44.98, -93.27)
    _make_load(sqlite_session, org_a, 44.98, -93.27)
    _make_power_unit(sqlite_session, org_b, 44.98, -93.27)
    _make_load(sqlite_session, org_b, 44.98, -93.27)
    sqlite_session.commit()

    results = replay_day(sqlite_session, org_a, StubRouteProvider(), day=NOW.date(), cycles_per_day=1)

    assert results[0].n_units == 1  # only org A's power unit
    assert results[0].n_loads == 1  # only org A's load
