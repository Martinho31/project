"""build_supply / build_demand against a real (SQLite-backed) session — the
DB-touching half of Milestone 4, as opposed to feasibility.py/matching.py's
pure in-memory tests."""
from datetime import datetime, timedelta, timezone

from dispatch.db.models.assets import Driver, Facility, PowerUnit, Tractor, Trailer
from dispatch.db.models.enums import AppointmentType, DriverPayType, DriverStatus, DutyStatus, EquipmentType, LoadStatus, SleeperSplitState, StopType
from dispatch.db.models.hos import HosClock
from dispatch.db.models.loads import Load, LoadRequirement, Stop
from dispatch.solver.demand import build_demand
from dispatch.solver.supply import build_supply

NOW = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)


def _make_power_unit(session, hazmat=False):
    driver = Driver(
        cdl_number=f"CDL-{id(object())}", domicile_lat=44.9, domicile_lon=-93.2,
        pay_type=DriverPayType.PER_MILE, pay_rate_cents=60, endorsements=["HAZMAT"] if hazmat else [],
        target_weekly_miles=2500, status=DriverStatus.ACTIVE,
    )
    tractor = Tractor(unit_number=f"T-{id(object())}", cost_per_mile_cents=65)
    trailer = Trailer(unit_number=f"R-{id(object())}", equipment_type=EquipmentType.DRY_VAN, length_ft=53, max_weight_lb=44000, current_lat=44.9, current_lon=-93.2)
    session.add_all([driver, tractor, trailer])
    session.flush()
    unit = PowerUnit(tractor_id=tractor.id, trailer_id=trailer.id, driver_ids=[driver.id], effective_from=NOW - timedelta(days=30))
    session.add(unit)
    session.flush()
    session.add(HosClock(
        driver_id=driver.id, drive_seconds_remaining=11 * 3600, window_seconds_remaining=14 * 3600,
        seconds_until_break_required=8 * 3600, cycle_seconds_remaining=70 * 3600,
        sleeper_split_state=SleeperSplitState.NONE, current_duty_status=DutyStatus.OFF, as_of=NOW,
    ))
    session.commit()
    return unit, driver


def test_build_supply_returns_a_unit_with_its_drivers_clock_and_current_location(sqlite_session):
    unit, driver = _make_power_unit(sqlite_session)

    supply_units = build_supply(sqlite_session, now=NOW, horizon_end=NOW + timedelta(hours=12))

    assert len(supply_units) == 1
    su = supply_units[0]
    assert su.power_unit_id == unit.id
    assert su.free_at == NOW
    assert su.crew_clocks[0].drive_seconds_remaining == 11 * 3600
    assert su.crew_drivers[0].driver_id == driver.id


def test_build_supply_skips_power_units_with_no_trailer(sqlite_session):
    driver = Driver(cdl_number="CDL-X", domicile_lat=0, domicile_lon=0, pay_type=DriverPayType.PER_MILE, pay_rate_cents=60, target_weekly_miles=2500)
    tractor = Tractor(unit_number="T-X", cost_per_mile_cents=65)
    sqlite_session.add_all([driver, tractor])
    sqlite_session.flush()
    unit = PowerUnit(tractor_id=tractor.id, trailer_id=None, driver_ids=[driver.id], effective_from=NOW)
    sqlite_session.add(unit)
    sqlite_session.commit()

    supply_units = build_supply(sqlite_session, now=NOW, horizon_end=NOW + timedelta(hours=12))
    assert supply_units == []


def _make_load(session, window_start, status=LoadStatus.NEW):
    facility = Facility(name="Test", lat=44.9, lon=-93.2)
    session.add(facility)
    session.flush()
    load = Load(reference_number=f"L-{id(object())}", status=status, revenue_cents=150_000, created_at=NOW)
    session.add(load)
    session.flush()
    session.add(LoadRequirement(load_id=load.id, equipment_type=EquipmentType.DRY_VAN, min_length_ft=53, max_weight_lb=44000, required_endorsements=[], team_required=False))
    session.add(Stop(
        load_id=load.id, sequence=1, stop_type=StopType.PICKUP, facility_id=facility.id, lat=44.9, lon=-93.2,
        appointment_type=AppointmentType.WINDOW, window_start=window_start, window_end=window_start + timedelta(hours=2),
        service_time_minutes=30, weight_lb=20000,
    ))
    session.add(Stop(
        load_id=load.id, sequence=2, stop_type=StopType.DELIVERY, facility_id=facility.id, lat=41.8, lon=-87.6,
        appointment_type=AppointmentType.WINDOW, window_start=window_start + timedelta(hours=8), window_end=window_start + timedelta(hours=10),
        service_time_minutes=30, weight_lb=20000,
    ))
    session.commit()
    return load


def test_build_demand_returns_loads_with_pickup_inside_the_horizon(sqlite_session):
    load = _make_load(sqlite_session, window_start=NOW + timedelta(hours=5))

    demand = build_demand(sqlite_session, now=NOW, horizon_end=NOW + timedelta(hours=12))

    assert len(demand) == 1
    assert demand[0].load_id == load.id
    assert len(demand[0].stops) == 2
    assert demand[0].purchased_transport_cost_cents == round(150_000 * 1.15)


def test_build_demand_excludes_loads_with_pickup_outside_the_horizon(sqlite_session):
    _make_load(sqlite_session, window_start=NOW + timedelta(hours=20))

    demand = build_demand(sqlite_session, now=NOW, horizon_end=NOW + timedelta(hours=12))
    assert demand == []


def test_build_demand_excludes_loads_not_in_new_status(sqlite_session):
    _make_load(sqlite_session, window_start=NOW + timedelta(hours=5), status=LoadStatus.CANCELLED)

    demand = build_demand(sqlite_session, now=NOW, horizon_end=NOW + timedelta(hours=12))
    assert demand == []
