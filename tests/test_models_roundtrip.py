"""Milestone 0 gate: every table in the domain model can be written and read
back with the right shape. Not a business-logic test — HOS, cost, and solver
correctness are Milestones 1, 3, and 4."""
from datetime import date, datetime, timezone

from dispatch.db.models.assets import Driver, Facility, PowerUnit, Tractor, Trailer
from dispatch.db.models.assignments import Assignment, AssignmentStop
from dispatch.db.models.audit import DispatchDecision, DispatchRun, DispatcherOverride
from dispatch.db.models.enums import (
    AppointmentType,
    AssignmentState,
    DispatchRunMode,
    DriverPayType,
    DutyStatus,
    EquipmentType,
    LoadStatus,
    SleeperSplitState,
    StopType,
    TriggerReason,
)
from dispatch.db.models.hos import HosClock
from dispatch.db.models.loads import Load, LoadRequirement, Stop
from dispatch.db.models.reference import FacilityDwellStats, MarketValue
from dispatch.db.models.telemetry import Position
from dispatch.db.models.tenancy import Organization

import pytest
from sqlalchemy.exc import IntegrityError


def test_organization_name_is_unique(sqlite_session):
    """Finding 4: get_or_create_organization looks up by name before
    creating, but nothing at the DB level enforced uniqueness — a race or a
    bug elsewhere could silently create duplicate-named orgs. A second
    Organization row with a duplicate name must fail at commit."""
    sqlite_session.add(Organization(name="Acme Trucking", created_at=datetime.now(timezone.utc)))
    sqlite_session.commit()

    sqlite_session.add(Organization(name="Acme Trucking", created_at=datetime.now(timezone.utc)))
    with pytest.raises(IntegrityError):
        sqlite_session.commit()


def test_asset_split_round_trip(sqlite_session, org_id):
    """Driver, tractor, trailer are separate rows; a power unit ties them
    together with an array of driver ids so team ops are expressible."""
    driver1 = Driver(
        organization_id=org_id, cdl_number="CDL-1", domicile_lat=44.98, domicile_lon=-93.27,
        pay_type=DriverPayType.PER_MILE, pay_rate_cents=60, endorsements=["HAZMAT"],
    )
    driver2 = Driver(
        organization_id=org_id, cdl_number="CDL-2", domicile_lat=44.98, domicile_lon=-93.27,
        pay_type=DriverPayType.PER_MILE, pay_rate_cents=58, endorsements=[],
    )
    tractor = Tractor(organization_id=org_id, unit_number="T-1", cost_per_mile_cents=65)
    trailer = Trailer(organization_id=org_id, unit_number="R-1", equipment_type=EquipmentType.REEFER, length_ft=53, max_weight_lb=44000)
    sqlite_session.add_all([driver1, driver2, tractor, trailer])
    sqlite_session.flush()

    team_unit = PowerUnit(
        organization_id=org_id,
        tractor_id=tractor.id,
        trailer_id=trailer.id,
        driver_ids=[driver1.id, driver2.id],
        effective_from=datetime.now(timezone.utc),
    )
    sqlite_session.add(team_unit)
    sqlite_session.commit()

    fetched = sqlite_session.get(PowerUnit, team_unit.id)
    assert fetched.driver_ids == [driver1.id, driver2.id]
    assert sqlite_session.get(Driver, driver1.id).endorsements == ["HAZMAT"]
    assert sqlite_session.get(Trailer, trailer.id).equipment_type == EquipmentType.REEFER


def test_same_cdl_number_is_allowed_across_different_organizations(sqlite_session, make_organization):
    """Proves the multi-tenancy design's composite UNIQUE(organization_id,
    cdl_number) actually replaced the old globally-unique constraint — two
    tenants each seeding a driver named CDL-100000 (as dispatch.seed.generate
    would with the same rng_seed) must not collide."""
    org_a = make_organization("Org A")
    org_b = make_organization("Org B")
    driver_a = Driver(organization_id=org_a, cdl_number="CDL-100000", domicile_lat=0, domicile_lon=0, pay_type=DriverPayType.PER_MILE, pay_rate_cents=60, endorsements=[])
    driver_b = Driver(organization_id=org_b, cdl_number="CDL-100000", domicile_lat=0, domicile_lon=0, pay_type=DriverPayType.PER_MILE, pay_rate_cents=60, endorsements=[])
    sqlite_session.add_all([driver_a, driver_b])
    sqlite_session.commit()  # must not raise IntegrityError

    assert sqlite_session.get(Driver, driver_a.id).cdl_number == "CDL-100000"
    assert sqlite_session.get(Driver, driver_b.id).cdl_number == "CDL-100000"


def test_load_is_a_stop_sequence_not_a_pair(sqlite_session, org_id):
    """A load with 2 pickups + 1 delivery must round-trip as three ordered
    stops, not collapse to origin/destination."""
    facility_a = Facility(organization_id=org_id, name="A", lat=41.0, lon=-91.0)
    facility_b = Facility(organization_id=org_id, name="B", lat=42.0, lon=-90.0)
    facility_c = Facility(organization_id=org_id, name="C", lat=43.0, lon=-89.0)
    sqlite_session.add_all([facility_a, facility_b, facility_c])
    sqlite_session.flush()

    load = Load(
        organization_id=org_id,
        reference_number="L-TEST-0001",
        status=LoadStatus.NEW,
        revenue_cents=150000,
        purchased_transport_cost_cents=172500,
        created_at=datetime.now(timezone.utc),
    )
    sqlite_session.add(load)
    sqlite_session.flush()

    sqlite_session.add(
        LoadRequirement(
            organization_id=org_id, load_id=load.id, equipment_type=EquipmentType.DRY_VAN,
            min_length_ft=53, max_weight_lb=44000, required_endorsements=[], team_required=False,
        )
    )
    now = datetime.now(timezone.utc)
    for seq, (stop_type, facility) in enumerate(
        [(StopType.PICKUP, facility_a), (StopType.PICKUP, facility_b), (StopType.DELIVERY, facility_c)], start=1
    ):
        sqlite_session.add(
            Stop(
                organization_id=org_id, load_id=load.id, sequence=seq, stop_type=stop_type, facility_id=facility.id,
                lat=facility.lat, lon=facility.lon, appointment_type=AppointmentType.WINDOW,
                window_start=now, window_end=now, service_time_minutes=45, weight_lb=20000, driver_load=False,
            )
        )
    sqlite_session.commit()

    stops = sqlite_session.query(Stop).filter_by(load_id=load.id).order_by(Stop.sequence).all()
    assert [s.stop_type for s in stops] == [StopType.PICKUP, StopType.PICKUP, StopType.DELIVERY]
    req = sqlite_session.get(LoadRequirement, load.id)
    assert req.equipment_type == EquipmentType.DRY_VAN


def test_hos_clock_round_trip(sqlite_session, org_id):
    driver = Driver(
        organization_id=org_id, cdl_number="CDL-3", domicile_lat=0, domicile_lon=0,
        pay_type=DriverPayType.HOURLY, pay_rate_cents=2500, endorsements=[],
    )
    sqlite_session.add(driver)
    sqlite_session.flush()

    sqlite_session.add(
        HosClock(
            organization_id=org_id,
            driver_id=driver.id,
            drive_seconds_remaining=39600,
            window_seconds_remaining=50400,
            seconds_until_break_required=28800,
            cycle_seconds_remaining=252000,
            sleeper_split_state=SleeperSplitState.NONE,
            current_duty_status=DutyStatus.OFF,
            as_of=datetime.now(timezone.utc),
        )
    )
    sqlite_session.commit()

    clock = sqlite_session.get(HosClock, driver.id)
    assert clock.drive_seconds_remaining == 39600
    assert clock.current_duty_status == DutyStatus.OFF


def test_dispatch_decision_logs_infeasible_and_feasible_pairs(sqlite_session, org_id):
    """Invariant 4: every considered pair is logged, feasible or not, with a
    cost breakdown — this is the shadow-mode dataset, not debug logging."""
    tractor = Tractor(organization_id=org_id, unit_number="T-9", cost_per_mile_cents=60)
    trailer = Trailer(organization_id=org_id, unit_number="R-9", equipment_type=EquipmentType.DRY_VAN, length_ft=53, max_weight_lb=44000)
    driver = Driver(
        organization_id=org_id, cdl_number="CDL-9", domicile_lat=0, domicile_lon=0,
        pay_type=DriverPayType.PER_MILE, pay_rate_cents=60, endorsements=[],
    )
    sqlite_session.add_all([tractor, trailer, driver])
    sqlite_session.flush()
    unit = PowerUnit(organization_id=org_id, tractor_id=tractor.id, trailer_id=trailer.id, driver_ids=[driver.id], effective_from=datetime.now(timezone.utc))
    load = Load(organization_id=org_id, reference_number="L-TEST-0002", status=LoadStatus.NEW, revenue_cents=100000, purchased_transport_cost_cents=115000, created_at=datetime.now(timezone.utc))
    sqlite_session.add_all([unit, load])
    sqlite_session.flush()

    run = DispatchRun(
        organization_id=org_id, ran_at=datetime.now(timezone.utc), horizon_end=datetime.now(timezone.utc),
        n_units=1, n_loads=1, solver_ms=5, total_cost_cents=41200, mode=DispatchRunMode.SHADOW,
    )
    sqlite_session.add(run)
    sqlite_session.flush()

    breakdown = {"deadhead_cost_cents": 4800, "driver_pay_cents": 36400}
    assert sum(breakdown.values()) == 41200  # invariant 5: breakdown sums exactly to total

    sqlite_session.add(
        DispatchDecision(
            organization_id=org_id, run_id=run.id, load_id=load.id, power_unit_id=unit.id,
            feasible=True, infeasibility_reason=None, cost_cents=41200,
            cost_breakdown=breakdown, chosen=True,
        )
    )
    sqlite_session.add(
        DispatcherOverride(
            organization_id=org_id, run_id=run.id, load_id=load.id, solver_unit_id=unit.id, human_unit_id=None,
            reason_code="CUSTOMER_PREFERENCE", notes="test", created_at=datetime.now(timezone.utc),
        )
    )
    sqlite_session.commit()

    decision = sqlite_session.query(DispatchDecision).filter_by(run_id=run.id).one()
    assert decision.chosen is True
    assert decision.cost_breakdown == breakdown


def test_assignment_state_defaults_tentative_and_stays_uncommitted(sqlite_session, org_id):
    """MVP is read-only w.r.t. operations (invariant 7): assignments produced
    in shadow mode default to TENTATIVE and are never auto-committed."""
    tractor = Tractor(organization_id=org_id, unit_number="T-5", cost_per_mile_cents=60)
    driver = Driver(organization_id=org_id, cdl_number="CDL-5", domicile_lat=0, domicile_lon=0, pay_type=DriverPayType.PER_MILE, pay_rate_cents=60, endorsements=[])
    sqlite_session.add_all([tractor, driver])
    sqlite_session.flush()
    unit = PowerUnit(organization_id=org_id, tractor_id=tractor.id, driver_ids=[driver.id], effective_from=datetime.now(timezone.utc))
    load = Load(organization_id=org_id, reference_number="L-TEST-0003", status=LoadStatus.NEW, revenue_cents=100000, created_at=datetime.now(timezone.utc))
    sqlite_session.add_all([unit, load])
    sqlite_session.flush()

    assignment = Assignment(
        organization_id=org_id, load_id=load.id, power_unit_id=unit.id, planned_cost_cents=50000,
        created_by="SOLVER", created_at=datetime.now(timezone.utc),
    )
    sqlite_session.add(assignment)
    sqlite_session.commit()

    fetched = sqlite_session.get(Assignment, assignment.id)
    assert fetched.state == AssignmentState.TENTATIVE
    assert fetched.committed_at is None


def test_reference_and_telemetry_tables_round_trip(sqlite_session, org_id):
    facility = Facility(organization_id=org_id, name="Test Yard", lat=41.5, lon=-90.5)
    sqlite_session.add(facility)
    sqlite_session.flush()

    tractor = Tractor(organization_id=org_id, unit_number="T-7", cost_per_mile_cents=60)
    sqlite_session.add(tractor)
    sqlite_session.flush()

    sqlite_session.add(FacilityDwellStats(organization_id=org_id, facility_id=facility.id, day_of_week=2, hour_bucket=14, p50_minutes=90, p90_minutes=180, sample_size=12))
    sqlite_session.add(MarketValue(kma_code="MSP", as_of_date=date.today(), value_index=105, source="hand_set_seed_v1"))
    sqlite_session.add(Position(organization_id=org_id, tractor_id=tractor.id, recorded_at=datetime.now(timezone.utc), lat=41.5, lon=-90.5, speed_mph=62.0, heading=180.0, odometer=123456))
    sqlite_session.commit()

    assert sqlite_session.query(FacilityDwellStats).count() == 1
    assert sqlite_session.query(MarketValue).count() == 1
    assert sqlite_session.query(Position).count() == 1


def test_driver_email_and_dispatch_run_trigger_reason_and_assignment_override_reason_round_trip(sqlite_session, org_id):
    now = datetime.now(timezone.utc)
    driver = Driver(
        organization_id=org_id, cdl_number="CDL-EMAIL-1", domicile_lat=0, domicile_lon=0,
        pay_type=DriverPayType.PER_MILE, pay_rate_cents=60, target_weekly_miles=2500,
        email="driver@example.com",
    )
    sqlite_session.add(driver)
    sqlite_session.commit()
    assert driver.email == "driver@example.com"

    run = DispatchRun(
        organization_id=org_id, ran_at=now, horizon_end=now, n_units=0, n_loads=0,
        solver_ms=0, total_cost_cents=0, mode=DispatchRunMode.AUTO, trigger_reason=TriggerReason.BACKLOG_SWEEP,
    )
    sqlite_session.add(run)
    sqlite_session.commit()
    assert run.trigger_reason == TriggerReason.BACKLOG_SWEEP

    assignment = Assignment(
        organization_id=org_id, load_id=1, power_unit_id=1, state=AssignmentState.SUPERSEDED,
        planned_cost_cents=100, created_by="DISPATCHER:test-user", created_at=now,
        override_reason="driver requested this lane",
    )
    sqlite_session.add(assignment)
    sqlite_session.commit()
    assert assignment.state == AssignmentState.SUPERSEDED
    assert assignment.override_reason == "driver requested this lane"
