"""Loads are stop sequences, not origin/destination pairs (architecture §3).
A two-stop load is just the common case, not a special-cased shape."""
from datetime import datetime

from sqlalchemy import ForeignKey, String, UniqueConstraint, Enum as SAEnum
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from dispatch.db.base import Base
from dispatch.db.models.enums import AppointmentType, EquipmentType, LoadStatus, StopType


class Load(Base):
    __tablename__ = "loads"
    __table_args__ = (UniqueConstraint("organization_id", "reference_number", name="uq_loads_org_reference_number"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    customer_id: Mapped[int | None]
    reference_number: Mapped[str]
    status: Mapped[LoadStatus] = mapped_column(SAEnum(LoadStatus, native_enum=False), default=LoadStatus.NEW)
    revenue_cents: Mapped[int]
    # Price of NOT covering the load — the Ø-row cost in the solver's matrix (§6.1).
    # Without this the "leave uncovered" option cannot be priced at all.
    purchased_transport_cost_cents: Mapped[int | None]
    created_at: Mapped[datetime]


class Stop(Base):
    __tablename__ = "stops"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    load_id: Mapped[int] = mapped_column(ForeignKey("loads.id"))
    sequence: Mapped[int]
    stop_type: Mapped[StopType] = mapped_column(SAEnum(StopType, native_enum=False))
    facility_id: Mapped[int | None] = mapped_column(ForeignKey("facilities.id"))
    lat: Mapped[float]
    lon: Mapped[float]
    appointment_type: Mapped[AppointmentType] = mapped_column(SAEnum(AppointmentType, native_enum=False))
    window_start: Mapped[datetime]
    window_end: Mapped[datetime]
    service_time_minutes: Mapped[int]
    weight_lb: Mapped[int]
    driver_load: Mapped[bool] = mapped_column(default=False)


class LoadRequirement(Base):
    """One row per load: the equipment/endorsement envelope the whole trip must
    satisfy. Kept 1:1 with loads (a load needs one trailer for its whole life),
    not 1:many with stops."""

    __tablename__ = "load_requirements"

    load_id: Mapped[int] = mapped_column(ForeignKey("loads.id"), primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    equipment_type: Mapped[EquipmentType] = mapped_column(SAEnum(EquipmentType, native_enum=False))
    min_length_ft: Mapped[int]
    max_weight_lb: Mapped[int]
    required_endorsements: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    temp_f: Mapped[int | None]
    team_required: Mapped[bool] = mapped_column(default=False)
