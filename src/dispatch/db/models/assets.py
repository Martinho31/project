"""Drivers, tractors, trailers, and power units are deliberately separate tables
(architecture §3): equipment type lives on the trailer, endorsements on the
driver, and a power unit is the tuple that actually supplies capacity.

`Facility` is not in the architecture doc's §8 schema, but `stops.facility_id`
and `facility_dwell_stats.facility_id` both reference it, so it must exist for
referential integrity. Recorded in DECISIONS.md as an addition.

Every table here is tenant-owned (multi-tenancy design,
docs/superpowers/specs/2026-08-23-multi-tenancy-design.md): `organization_id`
is required, and what used to be globally-unique identifiers (`cdl_number`,
`unit_number`) are now unique per tenant instead.
"""
from datetime import datetime

from sqlalchemy import BigInteger, ForeignKey, String, UniqueConstraint, Enum as SAEnum
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from dispatch.db.base import Base
from dispatch.db.models.enums import (
    AssetStatus,
    DriverPayType,
    DriverStatus,
    EquipmentType,
)


class Driver(Base):
    __tablename__ = "drivers"
    __table_args__ = (UniqueConstraint("organization_id", "cdl_number", name="uq_drivers_org_cdl_number"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    cdl_number: Mapped[str]
    domicile_lat: Mapped[float]
    domicile_lon: Mapped[float]
    pay_type: Mapped[DriverPayType] = mapped_column(SAEnum(DriverPayType, native_enum=False))
    pay_rate_cents: Mapped[int]  # cents per mile, cents per hour, or basis points of revenue
    endorsements: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    home_time_promised_by: Mapped[datetime | None]
    target_weekly_miles: Mapped[int] = mapped_column(default=0)
    status: Mapped[DriverStatus] = mapped_column(SAEnum(DriverStatus, native_enum=False), default=DriverStatus.ACTIVE)
    email: Mapped[str | None]


class Tractor(Base):
    __tablename__ = "tractors"
    __table_args__ = (UniqueConstraint("organization_id", "unit_number", name="uq_tractors_org_unit_number"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    unit_number: Mapped[str]
    eld_device_id: Mapped[str | None]
    vin: Mapped[str | None]
    cost_per_mile_cents: Mapped[int]
    status: Mapped[AssetStatus] = mapped_column(SAEnum(AssetStatus, native_enum=False), default=AssetStatus.ACTIVE)


class Trailer(Base):
    __tablename__ = "trailers"
    __table_args__ = (UniqueConstraint("organization_id", "unit_number", name="uq_trailers_org_unit_number"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    unit_number: Mapped[str]
    equipment_type: Mapped[EquipmentType] = mapped_column(SAEnum(EquipmentType, native_enum=False))
    length_ft: Mapped[int]
    max_weight_lb: Mapped[int]
    has_liftgate: Mapped[bool] = mapped_column(default=False)
    temp_min_f: Mapped[int | None]
    temp_max_f: Mapped[int | None]
    current_lat: Mapped[float | None]
    current_lon: Mapped[float | None]
    current_tractor_id: Mapped[int | None] = mapped_column(ForeignKey("tractors.id"))
    status: Mapped[AssetStatus] = mapped_column(SAEnum(AssetStatus, native_enum=False), default=AssetStatus.ACTIVE)


class PowerUnit(Base):
    """The actual unit of supply: a tractor + driver(s) (+ trailer). `driver_ids`
    is an array, not a scalar, specifically so team operations (two independent
    HOS clocks on one tractor) are expressible — see architecture §3."""

    __tablename__ = "power_units"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    tractor_id: Mapped[int] = mapped_column(ForeignKey("tractors.id"))
    trailer_id: Mapped[int | None] = mapped_column(ForeignKey("trailers.id"))
    driver_ids: Mapped[list[int]] = mapped_column(ARRAY(BigInteger))
    effective_from: Mapped[datetime]
    effective_to: Mapped[datetime | None]


class Facility(Base):
    """Shipper/receiver/yard identity — not in the architecture doc's schema
    verbatim, but required for stops.facility_id and facility_dwell_stats
    referential integrity. See DECISIONS.md."""

    __tablename__ = "facilities"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    name: Mapped[str]
    lat: Mapped[float]
    lon: Mapped[float]
