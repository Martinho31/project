"""dispatch_decisions is the product's memory: one row per (truck, load) pair
the solver considered, feasible or not, chosen or not, with the full cost
breakdown (invariant 4). This is not debug logging — it is the entire dataset
shadow mode and the disagreement report (Milestone 5) are built from."""
from datetime import datetime

from sqlalchemy import ForeignKey, Enum as SAEnum
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from dispatch.db.base import Base
from dispatch.db.models.enums import DispatchRunMode, InfeasibilityReason, TriggerReason


class DispatchRun(Base):
    __tablename__ = "dispatch_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    ran_at: Mapped[datetime]
    horizon_end: Mapped[datetime]
    n_units: Mapped[int]
    n_loads: Mapped[int]
    solver_ms: Mapped[int]
    total_cost_cents: Mapped[int]
    mode: Mapped[DispatchRunMode] = mapped_column(SAEnum(DispatchRunMode, native_enum=False))
    trigger_reason: Mapped[TriggerReason] = mapped_column(
        SAEnum(TriggerReason, native_enum=False), default=TriggerReason.NEW_LOAD
    )


class DispatchDecision(Base):
    __tablename__ = "dispatch_decisions"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("dispatch_runs.id"))
    load_id: Mapped[int] = mapped_column(ForeignKey("loads.id"))
    power_unit_id: Mapped[int] = mapped_column(ForeignKey("power_units.id"))
    feasible: Mapped[bool]
    infeasibility_reason: Mapped[InfeasibilityReason | None] = mapped_column(
        SAEnum(InfeasibilityReason, native_enum=False)
    )
    cost_cents: Mapped[int | None]
    cost_breakdown: Mapped[dict | None] = mapped_column(JSONB)
    chosen: Mapped[bool] = mapped_column(default=False)
    # Raw miles, not cents — kept separate from cost_breakdown (whose values
    # must sum exactly to cost_cents, invariant 5) so Milestone 5's empty-mile
    # metric doesn't need to reverse-engineer miles from a dollar figure.
    deadhead_miles: Mapped[float | None]
    loaded_miles: Mapped[float | None]


class DispatcherOverride(Base):
    __tablename__ = "dispatcher_overrides"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("dispatch_runs.id"))
    load_id: Mapped[int] = mapped_column(ForeignKey("loads.id"))
    solver_unit_id: Mapped[int | None] = mapped_column(ForeignKey("power_units.id"))
    human_unit_id: Mapped[int | None] = mapped_column(ForeignKey("power_units.id"))
    reason_code: Mapped[str | None]
    notes: Mapped[str | None]
    created_at: Mapped[datetime]
