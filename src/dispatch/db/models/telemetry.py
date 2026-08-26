"""GPS history, out of the transactional path (architecture §8). Partitioning by
recorded_at range is a real production concern but not required at MVP scale —
deferred per the anti-goal against over-engineering infrastructure ahead of the
decision logic. TODO(scale): convert to a partitioned table when position volume
warrants it."""
from datetime import datetime

from sqlalchemy import ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from dispatch.db.base import Base


class Position(Base):
    __tablename__ = "positions"

    tractor_id: Mapped[int] = mapped_column(ForeignKey("tractors.id"), primary_key=True)
    recorded_at: Mapped[datetime] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    lat: Mapped[float]
    lon: Mapped[float]
    speed_mph: Mapped[float]
    heading: Mapped[float]
    odometer: Mapped[int]
