"""Test DB fixture. Uses an in-memory SQLite engine, not Postgres — this is a
model round-trip / ORM-shape check (Milestone 0's gate), not a migration test.
Real migrations are exercised against Postgres via `alembic upgrade head`
(see README). SQLite can't express ARRAY/JSONB natively; the model layer is
written against those types intentionally (they are real Postgres features
the schema depends on), so this fixture swaps in JSON-backed equivalents only
for the columns SQLite cannot represent, purely so the round-trip test can run
without a live Postgres instance.
"""
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.types import DateTime, JSON, TypeDecorator

from dispatch.db.base import Base
from dispatch.db import models  # noqa: F401 — populates Base.metadata
from dispatch.db.models.tenancy import Organization


class _UTCDateTime(TypeDecorator):
    """SQLite has no real timestamptz type — it silently hands back naive
    datetimes even for columns declared DateTime(timezone=True), unlike
    Postgres. This makes the round trip UTC-aware so solver code that
    compares DB-sourced datetimes against tz-aware `now`/`horizon_end`
    values behaves the same under this fixture as it does against real
    Postgres — a test-fixture concern only, not a production code path."""

    impl = DateTime
    cache_ok = True

    def process_result_value(self, value, dialect):
        if value is not None and value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value


@pytest.fixture()
def sqlite_session():
    # Swap Postgres-only ARRAY/JSONB for SQLite-compatible JSON so create_all works.
    for table in Base.metadata.tables.values():
        for column in table.columns:
            if isinstance(column.type, (ARRAY, JSONB)):
                column.type = JSON()
            elif isinstance(column.type, DateTime) and column.type.timezone:
                column.type = _UTCDateTime()

    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, future=True)
    session = Session()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def make_organization(sqlite_session):
    """Factory fixture for tests that need one or more tenants: call with a
    name to create a new organization, get back its id. Use directly for
    cross-tenant-leak tests that need two or more organizations; use `org_id`
    below for tests that only need a single tenant to exist."""

    def _make(name: str) -> int:
        org = Organization(name=name, created_at=datetime.now(timezone.utc))
        sqlite_session.add(org)
        sqlite_session.commit()
        return org.id

    return _make


@pytest.fixture()
def org_id(make_organization):
    return make_organization("Test Org")


@pytest.fixture()
def sqlite_session_factory():
    """Like sqlite_session, but yields a session_factory (sessionmaker) instead
    of one open session — for code under test that opens its own session per
    organization, mirroring shadow/runner.py's pattern."""
    for table in Base.metadata.tables.values():
        for column in table.columns:
            if isinstance(column.type, (ARRAY, JSONB)):
                column.type = JSON()
            elif isinstance(column.type, DateTime) and column.type.timezone:
                column.type = _UTCDateTime()

    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine, future=True)


@pytest.fixture()
def make_organization_via_factory(sqlite_session_factory):
    def _make(name: str) -> int:
        with sqlite_session_factory() as session:
            org = Organization(name=name, created_at=datetime.now(timezone.utc))
            session.add(org)
            session.commit()
            return org.id
    return _make
