"""Plan stability (§6.3) and holds (§7) are out of scope for the MVP — nothing
is committed in shadow mode, so nothing can churn. The `state` enum and the
distinction from `dispatch_decisions` (every considered pair) vs. `assignments`
(a committed plan) are kept so V1/V2 can add commitment without a schema change.
TODO(v1): plan-stability switching penalty, see architecture §6.3.
TODO(v1): TTL holds + reaper + idempotency keys, see architecture §7.
"""
from datetime import datetime

from sqlalchemy import ForeignKey, Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column

from dispatch.db.base import Base
from dispatch.db.models.enums import AssignmentState


class Assignment(Base):
    __tablename__ = "assignments"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    load_id: Mapped[int] = mapped_column(ForeignKey("loads.id"))
    power_unit_id: Mapped[int] = mapped_column(ForeignKey("power_units.id"))
    state: Mapped[AssignmentState] = mapped_column(
        SAEnum(AssignmentState, native_enum=False), default=AssignmentState.TENTATIVE
    )
    planned_cost_cents: Mapped[int]
    actual_cost_cents: Mapped[int | None]
    created_by: Mapped[str]  # "SOLVER" or "DISPATCHER:{id}"
    created_at: Mapped[datetime]
    committed_at: Mapped[datetime | None]
    override_reason: Mapped[str | None]


class AssignmentStop(Base):
    __tablename__ = "assignment_stops"

    assignment_id: Mapped[int] = mapped_column(ForeignKey("assignments.id"), primary_key=True)
    stop_id: Mapped[int] = mapped_column(ForeignKey("stops.id"), primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    planned_arrival: Mapped[datetime]
    planned_departure: Mapped[datetime]
    actual_arrival: Mapped[datetime | None]
    actual_departure: Mapped[datetime | None]
