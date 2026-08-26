"""run_one_tick / run_forever: the scheduled loop iterates every organization
once per tick, each in its own session, so one tenant's cycle can't see or
affect another's, and a failing tenant doesn't block the rest of the tick."""
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import sessionmaker

from dispatch.db.models.assets import Driver, Facility, PowerUnit, Tractor, Trailer
from dispatch.db.models.audit import DispatchRun
from dispatch.db.models.enums import (
    AppointmentType, DriverPayType, DriverStatus, DutyStatus, EquipmentType,
    LoadStatus, SleeperSplitState, StopType,
)
from dispatch.db.models.hos import HosClock
from dispatch.db.models.loads import Load, LoadRequirement, Stop
from dispatch.db.models.tenancy import Organization
from dispatch.routing.stub import StubRouteProvider
from dispatch.shadow.runner import run_one_tick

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


def test_run_one_tick_runs_exactly_one_cycle_per_organization(sqlite_session):
    engine = sqlite_session.get_bind()
    session_factory = sessionmaker(bind=engine, future=True)

    org_a = Organization(name="Org A", created_at=NOW)
    org_b = Organization(name="Org B", created_at=NOW)
    sqlite_session.add_all([org_a, org_b])
    sqlite_session.flush()
    _make_power_unit(sqlite_session, org_a.id, 44.98, -93.27)
    _make_load(sqlite_session, org_a.id, 44.98, -93.27)
    _make_power_unit(sqlite_session, org_b.id, 44.98, -93.27)
    _make_load(sqlite_session, org_b.id, 44.98, -93.27)
    sqlite_session.commit()

    results = run_one_tick(session_factory, StubRouteProvider(), horizon_hours=12)

    assert len(results) == 2
    runs = sqlite_session.query(DispatchRun).order_by(DispatchRun.organization_id).all()
    assert [r.organization_id for r in runs] == [org_a.id, org_b.id]
    assert all(r.n_units == 1 and r.n_loads == 1 for r in runs)  # never sees the other tenant's fleet/loads


def test_run_one_tick_skips_a_failing_organization_and_still_runs_the_rest(sqlite_session, monkeypatch):
    engine = sqlite_session.get_bind()
    session_factory = sessionmaker(bind=engine, future=True)

    org_a = Organization(name="Org A", created_at=NOW)
    org_b = Organization(name="Org B", created_at=NOW)
    sqlite_session.add_all([org_a, org_b])
    sqlite_session.flush()
    _make_power_unit(sqlite_session, org_a.id, 44.98, -93.27)
    _make_load(sqlite_session, org_a.id, 44.98, -93.27)
    _make_power_unit(sqlite_session, org_b.id, 44.98, -93.27)
    _make_load(sqlite_session, org_b.id, 44.98, -93.27)
    sqlite_session.commit()

    import dispatch.shadow.runner as runner_module

    real_run_dispatch_cycle = runner_module.run_dispatch_cycle

    def _flaky(session, organization_id, *args, **kwargs):
        if organization_id == org_a.id:
            raise RuntimeError("simulated failure for org A")
        return real_run_dispatch_cycle(session, organization_id, *args, **kwargs)

    monkeypatch.setattr(runner_module, "run_dispatch_cycle", _flaky)

    results = run_one_tick(session_factory, StubRouteProvider(), horizon_hours=12)

    assert len(results) == 1
    assert results[0].n_units == 1  # org B's cycle still ran despite org A's failure
