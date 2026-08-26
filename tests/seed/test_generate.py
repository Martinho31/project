"""seed/generate.py's multi-tenancy threading: every seeded row carries the
requested organization_id, and get_or_create_organization is idempotent by
name."""
import random
from datetime import date, datetime, timezone

from sqlalchemy import create_engine, func
from sqlalchemy.orm import sessionmaker

from dispatch.db.base import Base
from dispatch.db.models.assets import Driver, PowerUnit, Tractor, Trailer
from dispatch.db.models.hos import HosClock
from dispatch.db.models.loads import Load, LoadRequirement, Stop
from dispatch.db.models.reference import MarketValue
from dispatch.db.models.tenancy import Organization
from dispatch.seed import generate as generate_module
from dispatch.seed.generate import get_or_create_organization, seed_facilities, seed_fleet, seed_loads_for_day

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def test_get_or_create_organization_creates_once_and_reuses_by_name(sqlite_session):
    first = get_or_create_organization(sqlite_session, "Acme Trucking")
    sqlite_session.commit()
    second = get_or_create_organization(sqlite_session, "Acme Trucking")
    sqlite_session.commit()

    assert first.id == second.id
    assert sqlite_session.query(Organization).filter_by(name="Acme Trucking").count() == 1


def test_get_or_create_organization_creates_separate_rows_for_different_names(sqlite_session):
    acme = get_or_create_organization(sqlite_session, "Acme Trucking")
    globex = get_or_create_organization(sqlite_session, "Globex Freight")
    sqlite_session.commit()

    assert acme.id != globex.id


def test_seed_fleet_tags_every_row_with_the_given_organization(sqlite_session, org_id):
    rng = random.Random(1)
    seed_fleet(sqlite_session, rng, NOW, org_id, n_power_units=3)
    sqlite_session.commit()

    assert sqlite_session.query(Driver).count() == 4  # 3 + 1 for the team's second seat
    assert all(d.organization_id == org_id for d in sqlite_session.query(Driver).all())
    assert all(t.organization_id == org_id for t in sqlite_session.query(Tractor).all())
    assert all(t.organization_id == org_id for t in sqlite_session.query(Trailer).all())
    assert all(p.organization_id == org_id for p in sqlite_session.query(PowerUnit).all())
    assert all(h.organization_id == org_id for h in sqlite_session.query(HosClock).all())


def test_seed_loads_for_day_tags_every_row_with_the_given_organization(sqlite_session, org_id):
    rng = random.Random(1)
    facilities = seed_facilities(sqlite_session, rng, org_id)
    sqlite_session.commit()

    seed_loads_for_day(sqlite_session, rng, facilities, date(2026, 1, 1), n_loads=5, start_ref_idx=0, organization_id=org_id)
    sqlite_session.commit()

    assert sqlite_session.query(Load).count() == 5
    assert all(l.organization_id == org_id for l in sqlite_session.query(Load).all())
    assert all(r.organization_id == org_id for r in sqlite_session.query(LoadRequirement).all())
    assert all(s.organization_id == org_id for s in sqlite_session.query(Stop).all())


def test_seeding_two_organizations_with_the_same_rng_seed_does_not_collide_on_cdl_number(sqlite_session, make_organization):
    """The whole point of the composite UNIQUE(organization_id, cdl_number)
    constraint: two tenants seeded with the same deterministic rng_seed
    produce the same CDL numbers, and that must be fine now."""
    org_a = make_organization("Org A")
    org_b = make_organization("Org B")

    seed_fleet(sqlite_session, random.Random(42), NOW, org_a, n_power_units=2)
    sqlite_session.commit()
    seed_fleet(sqlite_session, random.Random(42), NOW, org_b, n_power_units=2)
    sqlite_session.commit()  # must not raise IntegrityError

    cdl_numbers_a = {d.cdl_number for d in sqlite_session.query(Driver).filter_by(organization_id=org_a)}
    cdl_numbers_b = {d.cdl_number for d in sqlite_session.query(Driver).filter_by(organization_id=org_b)}
    assert cdl_numbers_a == cdl_numbers_b  # same seed -> same CDL numbers, now allowed across tenants


def test_run_twice_in_one_day_seeds_a_second_organization_without_market_value_collision(sqlite_session, monkeypatch):
    """Finding 1 regression: market_values is global (no organization_id), keyed
    by (kma_code, as_of_date). Before the fix, seed_market_values had no
    existence check, so seeding a SECOND organization on the same day hit a
    duplicate-key IntegrityError on exactly the workflow --organization-name
    exists to support. Exercises through run() itself, not seed_market_values
    directly, since the bug is in how run() calls it unconditionally."""
    # sqlite_session's fixture setup swaps Postgres-only ARRAY/JSONB column
    # types on Base.metadata for SQLite-compatible ones (a module-global
    # mutation), which we need before create_all works against our own
    # in-memory engine below.
    test_engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(test_engine)
    TestSessionLocal = sessionmaker(bind=test_engine, autoflush=False, expire_on_commit=False, future=True)
    monkeypatch.setattr(generate_module, "engine", test_engine)
    monkeypatch.setattr(generate_module, "SessionLocal", TestSessionLocal)

    org_a_id = generate_module.run(days=1, loads_per_day=2, n_power_units=2, organization_name="Demo Carrier")
    org_b_id = generate_module.run(days=1, loads_per_day=2, n_power_units=2, organization_name="Acme Trucking")
    assert org_a_id != org_b_id

    with TestSessionLocal() as session:
        rows = session.query(MarketValue.kma_code, MarketValue.as_of_date).all()
        assert len(rows) == len(set(rows))  # no duplicate (kma_code, as_of_date) pairs
        assert len(rows) > 0
