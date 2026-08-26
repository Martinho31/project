"""Tenant identity for the multi-tenant SaaS pivot (see
docs/superpowers/specs/2026-08-23-multi-tenancy-design.md). Every other
tenant-owned table carries an organization_id FK into this table; only
market_values (industry-wide reference data) stays global.
"""
from datetime import datetime

from sqlalchemy.orm import Mapped, mapped_column

from dispatch.db.base import Base


class Organization(Base):
    __tablename__ = "organizations"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(unique=True)
    created_at: Mapped[datetime]
