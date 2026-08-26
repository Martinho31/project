"""HOS clock cache. Architecture §4.3: the ELD is the source of truth for duty
status, not this table — this is a cache and must be treated as one. `as_of`
is what lets the pipeline degrade to advisory mode when sync lags (Milestone 5+;
the MVP's EldProvider is a stub, see dispatch/hos/eld.py).

`organization_id` is denormalized here (also derivable via driver_id ->
drivers.organization_id) because solver/supply.py queries this table directly
and heavily — see the multi-tenancy design spec's Data model changes section.
"""
from datetime import datetime

from sqlalchemy import Enum as SAEnum, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from dispatch.db.base import Base
from dispatch.db.models.enums import DutyStatus, SleeperSplitState


class HosClock(Base):
    __tablename__ = "hos_clocks"

    driver_id: Mapped[int] = mapped_column(ForeignKey("drivers.id"), primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    drive_seconds_remaining: Mapped[int]
    window_seconds_remaining: Mapped[int]
    seconds_until_break_required: Mapped[int]
    cycle_seconds_remaining: Mapped[int]
    sleeper_split_state: Mapped[SleeperSplitState] = mapped_column(
        SAEnum(SleeperSplitState, native_enum=False), default=SleeperSplitState.NONE
    )
    current_duty_status: Mapped[DutyStatus] = mapped_column(SAEnum(DutyStatus, native_enum=False))
    as_of: Mapped[datetime]
