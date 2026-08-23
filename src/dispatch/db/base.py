from datetime import datetime

from sqlalchemy import DateTime, create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from dispatch.config import settings


class Base(DeclarativeBase):
    # Every Mapped[datetime] field defaults to a real timestamptz on Postgres.
    # Dispatch timing must never be ambiguous about timezone — a naive
    # timestamp column here would silently diverge from the hand-written
    # Alembic migration, which declares DateTime(timezone=True) everywhere.
    type_annotation_map = {datetime: DateTime(timezone=True)}


engine = create_engine(settings.database_url, future=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)
