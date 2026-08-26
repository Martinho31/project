"""Synthetic fleet + load generator (architecture-doc Milestone 0 requirement):
60 power units across a Midwest footprint, mixed dry van and reefer, a few
hazmat-endorsed drivers, one team, and ~150 loads/day with a realistic mix of
strict appointments, windows, FCFS, and multi-stop loads.

Fully deterministic: every random draw comes from a single seeded
random.Random instance, never the global `random` module, so the same
(rng_seed, days) always produces byte-identical rows (invariant 8's spirit
applied to test data, not just the solver) — now byte-identical per tenant,
too: two organizations seeded with the same rng_seed get the same CDL
numbers/unit numbers, which is fine now that those are unique per tenant
(multi-tenancy design spec) rather than globally.
"""
import argparse
import random
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from dispatch.db.base import SessionLocal, engine, Base
from dispatch.db.models.assets import Driver, Facility, PowerUnit, Tractor, Trailer
from dispatch.db.models.enums import (
    AppointmentType,
    DriverPayType,
    DriverStatus,
    DutyStatus,
    EquipmentType,
    LoadStatus,
    SleeperSplitState,
    StopType,
)
from dispatch.db.models.hos import HosClock
from dispatch.db.models.loads import Load, LoadRequirement, Stop
from dispatch.db.models.reference import MarketValue
from dispatch.db.models.tenancy import Organization
from dispatch.seed.midwest import KMA_BY_CITY, MIDWEST_CITIES

N_POWER_UNITS = 60
N_HAZMAT_DRIVERS = 8
LOADS_PER_DAY_DEFAULT = 150
DEFAULT_ORGANIZATION_NAME = "Demo Carrier"

HOS_DRIVE_LIMIT_S = 11 * 3600
HOS_WINDOW_LIMIT_S = 14 * 3600
HOS_BREAK_THRESHOLD_S = 8 * 3600
HOS_CYCLE_LIMIT_S = 70 * 3600


def _jitter(rng: random.Random, value: float, spread: float = 0.05) -> float:
    return value + rng.uniform(-spread, spread)


def get_or_create_organization(session: Session, name: str) -> Organization:
    """Looks up a tenant by name, creating it if it doesn't exist yet. Used by
    both the seed CLI and the demo scripts so repeated runs against the same
    tenant name reuse the same organization_id instead of creating a new
    tenant every time."""
    org = session.scalar(select(Organization).where(Organization.name == name))
    if org is None:
        org = Organization(name=name, created_at=datetime.now(timezone.utc))
        session.add(org)
        session.flush()
    return org


def seed_facilities(session: Session, rng: random.Random, organization_id: int) -> list[Facility]:
    facilities = []
    for city, state, lat, lon in MIDWEST_CITIES:
        f = Facility(organization_id=organization_id, name=f"{city}, {state}", lat=lat, lon=lon)
        session.add(f)
        facilities.append(f)
    session.flush()
    return facilities


def seed_market_values(session: Session, rng: random.Random, as_of: date) -> None:
    # market_values is global reference data (no organization_id — multi-tenancy
    # design spec), so this must be idempotent per as_of date: seeding a second
    # organization on the same day must not re-insert rows for KMAs already
    # seeded today, or the (kma_code, as_of_date) primary key raises IntegrityError.
    existing_kmas = set(
        session.scalars(select(MarketValue.kma_code).where(MarketValue.as_of_date == as_of))
    )
    seen_kmas = set()
    for city_state, kma in KMA_BY_CITY.items():
        if kma in seen_kmas or kma in existing_kmas:
            continue
        seen_kmas.add(kma)
        # Hand-set index, not learned — architecture §5 "v1 of the term."
        session.add(
            MarketValue(
                kma_code=kma,
                as_of_date=as_of,
                value_index=rng.randint(80, 130),  # 100 = neutral; >100 = tight/hot market
                source="hand_set_seed_v1",
            )
        )


def seed_fleet(
    session: Session, rng: random.Random, now: datetime, organization_id: int, n_power_units: int = N_POWER_UNITS
) -> list[PowerUnit]:
    drivers: list[Driver] = []
    for i in range(n_power_units + 1):  # +1 because the one team needs a second driver
        city, state, lat, lon = rng.choice(MIDWEST_CITIES)
        d = Driver(
            organization_id=organization_id,
            cdl_number=f"CDL-{100000 + i}",
            domicile_lat=lat,
            domicile_lon=lon,
            pay_type=DriverPayType.PER_MILE,
            pay_rate_cents=rng.randint(55, 70),  # cents per mile
            endorsements=[],
            home_time_promised_by=now + timedelta(days=rng.randint(2, 10)),
            target_weekly_miles=rng.randint(2200, 3200),
            status=DriverStatus.ACTIVE,
        )
        drivers.append(d)
        session.add(d)
    session.flush()

    hazmat_drivers = rng.sample(drivers, min(N_HAZMAT_DRIVERS, len(drivers)))
    for d in hazmat_drivers:
        d.endorsements = ["HAZMAT"]

    tractors: list[Tractor] = []
    trailers: list[Trailer] = []
    for i in range(n_power_units):
        tractors.append(
            Tractor(
                organization_id=organization_id,
                unit_number=f"T-{1000 + i}",
                eld_device_id=f"ELD-{1000 + i}",
                vin=f"1FUJA6CV{100000 + i:06d}",
                cost_per_mile_cents=rng.randint(55, 75),
            )
        )
        equipment_type = EquipmentType.DRY_VAN if rng.random() < 0.7 else EquipmentType.REEFER
        temp_min = temp_max = None
        if equipment_type == EquipmentType.REEFER:
            temp_min, temp_max = 34, 38
        trailers.append(
            Trailer(
                organization_id=organization_id,
                unit_number=f"R-{2000 + i}",
                equipment_type=equipment_type,
                length_ft=53,
                max_weight_lb=44000,
                has_liftgate=rng.random() < 0.1,
                temp_min_f=temp_min,
                temp_max_f=temp_max,
            )
        )
    session.add_all(tractors)
    session.add_all(trailers)
    session.flush()

    for tractor, trailer in zip(tractors, trailers):
        trailer.current_tractor_id = tractor.id
        city, state, lat, lon = rng.choice(MIDWEST_CITIES)
        trailer.current_lat = _jitter(rng, lat)
        trailer.current_lon = _jitter(rng, lon)

    power_units: list[PowerUnit] = []
    solo_drivers = drivers[:n_power_units]  # last one held back for the team's second seat
    team_second_driver = drivers[n_power_units]
    for i, (tractor, trailer, driver) in enumerate(zip(tractors, trailers, solo_drivers)):
        driver_ids = [driver.id]
        if i == 0:  # exactly one team power unit, per Milestone 0 spec
            driver_ids.append(team_second_driver.id)
        power_units.append(
            PowerUnit(
                organization_id=organization_id,
                tractor_id=tractor.id,
                trailer_id=trailer.id,
                driver_ids=driver_ids,
                effective_from=now - timedelta(days=30),
                effective_to=None,
            )
        )
    session.add_all(power_units)
    session.flush()

    for d in drivers:
        session.add(
            HosClock(
                organization_id=organization_id,
                driver_id=d.id,
                drive_seconds_remaining=rng.randint(0, HOS_DRIVE_LIMIT_S),
                window_seconds_remaining=rng.randint(0, HOS_WINDOW_LIMIT_S),
                seconds_until_break_required=rng.randint(0, HOS_BREAK_THRESHOLD_S),
                cycle_seconds_remaining=rng.randint(0, HOS_CYCLE_LIMIT_S),
                sleeper_split_state=SleeperSplitState.NONE,
                current_duty_status=rng.choice([DutyStatus.OFF, DutyStatus.D, DutyStatus.ON]),
                as_of=now,
            )
        )

    return power_units


_APPT_WEIGHTS = [(AppointmentType.STRICT, 0.25), (AppointmentType.WINDOW, 0.50), (AppointmentType.FCFS, 0.25)]


def _pick_appointment_type(rng: random.Random) -> AppointmentType:
    r = rng.random()
    cumulative = 0.0
    for appt_type, weight in _APPT_WEIGHTS:
        cumulative += weight
        if r <= cumulative:
            return appt_type
    return _APPT_WEIGHTS[-1][0]


def _stop_shape(rng: random.Random) -> list[str]:
    """Returns a list like ['PICKUP', 'DELIVERY'] describing the stop sequence."""
    r = rng.random()
    if r < 0.70:
        return ["PICKUP", "DELIVERY"]
    if r < 0.85:
        return ["PICKUP", "PICKUP", "DELIVERY"]
    if r < 0.95:
        return ["PICKUP", "DELIVERY", "DELIVERY"]
    return ["PICKUP", "PICKUP", "DELIVERY", "DELIVERY"]


def seed_loads_for_day(
    session: Session, rng: random.Random, facilities: list[Facility], day: date, n_loads: int, start_ref_idx: int,
    organization_id: int,
) -> None:
    day_start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)

    for i in range(n_loads):
        ref_idx = start_ref_idx + i
        equipment_type = EquipmentType.DRY_VAN if rng.random() < 0.7 else EquipmentType.REEFER
        requires_hazmat = rng.random() < 0.05
        requires_team = rng.random() < 0.02

        revenue_cents = rng.randint(80000, 350000)
        load = Load(
            organization_id=organization_id,
            reference_number=f"L-{day.isoformat()}-{ref_idx:05d}",
            status=LoadStatus.NEW,
            revenue_cents=revenue_cents,
            purchased_transport_cost_cents=round(revenue_cents * 1.15),
            created_at=day_start + timedelta(hours=rng.uniform(0, 20)),
        )
        session.add(load)
        session.flush()

        session.add(
            LoadRequirement(
                organization_id=organization_id,
                load_id=load.id,
                equipment_type=equipment_type,
                min_length_ft=53,
                max_weight_lb=44000,
                required_endorsements=["HAZMAT"] if requires_hazmat else [],
                temp_f=36 if equipment_type == EquipmentType.REEFER else None,
                team_required=requires_team,
            )
        )

        shape = _stop_shape(rng)
        stop_facilities = rng.sample(facilities, k=len(shape)) if len(facilities) >= len(shape) else [
            rng.choice(facilities) for _ in shape
        ]
        cursor = load.created_at + timedelta(hours=rng.uniform(2, 6))
        for seq, (stop_type_str, facility) in enumerate(zip(shape, stop_facilities), start=1):
            stop_type = StopType.PICKUP if stop_type_str == "PICKUP" else StopType.DELIVERY
            appt_type = _pick_appointment_type(rng)

            if appt_type == AppointmentType.STRICT:
                window_start = window_end = cursor
            elif appt_type == AppointmentType.WINDOW:
                window_start = cursor
                window_end = cursor + timedelta(hours=rng.uniform(1, 3))
            else:  # FCFS
                window_start = cursor
                window_end = cursor + timedelta(hours=rng.uniform(6, 9))

            session.add(
                Stop(
                    organization_id=organization_id,
                    load_id=load.id,
                    sequence=seq,
                    stop_type=stop_type,
                    facility_id=facility.id,
                    lat=_jitter(rng, facility.lat),
                    lon=_jitter(rng, facility.lon),
                    appointment_type=appt_type,
                    window_start=window_start,
                    window_end=window_end,
                    service_time_minutes=rng.randint(30, 60) if stop_type == StopType.PICKUP else rng.randint(45, 90),
                    weight_lb=rng.randint(15000, 44000),
                    driver_load=rng.random() < 0.15,
                )
            )
            cursor = window_end + timedelta(hours=rng.uniform(3, 10))


def run(
    days: int = 1,
    loads_per_day: int = LOADS_PER_DAY_DEFAULT,
    rng_seed: int = 42,
    n_power_units: int = N_POWER_UNITS,
    organization_name: str = DEFAULT_ORGANIZATION_NAME,
) -> int:
    rng = random.Random(rng_seed)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    today = now.date()

    Base.metadata.create_all(bind=engine, checkfirst=True)

    with SessionLocal() as session:
        organization = get_or_create_organization(session, organization_name)
        organization_id = organization.id
        session.commit()

        facilities = seed_facilities(session, rng, organization_id)
        seed_market_values(session, rng, today)
        seed_fleet(session, rng, now, organization_id, n_power_units=n_power_units)

        for day_idx in range(days):
            day = today - timedelta(days=(days - 1 - day_idx))
            seed_loads_for_day(
                session, rng, facilities, day, loads_per_day, start_ref_idx=day_idx * loads_per_day,
                organization_id=organization_id,
            )

        session.commit()

    print(
        f"Seeded organization {organization_id} ({organization_name!r}): {n_power_units} power units, "
        f"{days} day(s) x {loads_per_day} loads (rng_seed={rng_seed})."
    )
    return organization_id


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=1, help="Number of days of loads to seed (Milestone 5 replay uses 7)")
    parser.add_argument("--loads-per-day", type=int, default=LOADS_PER_DAY_DEFAULT)
    parser.add_argument("--rng-seed", type=int, default=42)
    parser.add_argument("--power-units", type=int, default=N_POWER_UNITS, help="Fleet size (Milestone 4's latency gate uses 150)")
    parser.add_argument(
        "--organization-name", type=str, default=DEFAULT_ORGANIZATION_NAME,
        help="Tenant to seed into; created if it doesn't exist yet (multi-tenancy design spec)",
    )
    args = parser.parse_args()
    run(
        days=args.days, loads_per_day=args.loads_per_day, rng_seed=args.rng_seed, n_power_units=args.power_units,
        organization_name=args.organization_name,
    )
