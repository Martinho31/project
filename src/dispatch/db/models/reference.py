"""Static/slow-moving reference data feeding the Milestone 3 cost model.
facility_dwell_stats starts empty and fills from real ELD arrival/departure
data; market_values starts as a hand-set index per architecture §5.

market_values stays global (no organization_id) — KMA-based market pricing is
industry data, not carrier-specific (multi-tenancy design spec).
"""
from datetime import date

from sqlalchemy import ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from dispatch.db.base import Base


class FacilityDwellStats(Base):
    __tablename__ = "facility_dwell_stats"

    facility_id: Mapped[int] = mapped_column(ForeignKey("facilities.id"), primary_key=True)
    day_of_week: Mapped[int] = mapped_column(primary_key=True)  # 0=Monday .. 6=Sunday
    hour_bucket: Mapped[int] = mapped_column(primary_key=True)  # 0..23
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    p50_minutes: Mapped[int]
    p90_minutes: Mapped[int]
    sample_size: Mapped[int]


class MarketValue(Base):
    __tablename__ = "market_values"

    kma_code: Mapped[str] = mapped_column(primary_key=True)
    as_of_date: Mapped[date] = mapped_column(primary_key=True)
    value_index: Mapped[int]  # basis points; learned value function is a later seam, not built here
    source: Mapped[str]
