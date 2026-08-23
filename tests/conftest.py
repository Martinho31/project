"""Test DB fixture. Uses an in-memory SQLite engine, not Postgres — this is a
model round-trip / ORM-shape check (Milestone 0's gate), not a migration test.
Real migrations are exercised against Postgres via `alembic upgrade head`
(see README). SQLite can't express ARRAY/JSONB natively; the model layer is
written against those types intentionally (they are real Postgres features
the schema depends on), so this fixture swaps in JSON-backed equivalents only
for the columns SQLite cannot represent, purely so the round-trip test can run
without a live Postgres instance.
"""
from datetime import timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.types import DateTime, JSON, TypeDecorator

from dispatch.db.base import Base
from dispatch.db import models  # noqa: F401 — populates Base.metadata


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
