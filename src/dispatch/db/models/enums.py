"""All domain enums in one place. Stored as VARCHAR (native_enum=False) so adding
a new value is a data migration, not a schema migration.

DutyStatus, SleeperSplitState, AppointmentType, and InfeasibilityReason are
defined in dispatch.hos.types; DriverPayType is defined in dispatch.cost.types.
Both are dependency-free domain packages, re-exported here so the DB layer
depends on them rather than the other way around — neither the HOS engine
nor the cost model may import SQLAlchemy, even transitively.
"""
import enum

from dispatch.cost.types import DriverPayType
from dispatch.hos.types import AppointmentType, DutyStatus, InfeasibilityReason, SleeperSplitState

__all__ = [
    "DriverPayType", "DriverStatus", "AssetStatus", "EquipmentType",
    "SleeperSplitState", "DutyStatus", "LoadStatus", "StopType",
    "AppointmentType", "AssignmentState", "DispatchRunMode", "InfeasibilityReason",
    "TriggerReason",
]


class DriverStatus(str, enum.Enum):
    ACTIVE = "ACTIVE"
    ON_LEAVE = "ON_LEAVE"
    TERMINATED = "TERMINATED"


class AssetStatus(str, enum.Enum):
    ACTIVE = "ACTIVE"
    OUT_OF_SERVICE = "OUT_OF_SERVICE"
    RETIRED = "RETIRED"


class EquipmentType(str, enum.Enum):
    DRY_VAN = "DRY_VAN"
    REEFER = "REEFER"
    FLATBED = "FLATBED"
    TANKER = "TANKER"


class LoadStatus(str, enum.Enum):
    NEW = "NEW"
    COVERED = "COVERED"
    IN_TRANSIT = "IN_TRANSIT"
    DELIVERED = "DELIVERED"
    CANCELLED = "CANCELLED"


class StopType(str, enum.Enum):
    PICKUP = "PICKUP"
    DELIVERY = "DELIVERY"
    TRAILER_SWAP = "TRAILER_SWAP"


class AssignmentState(str, enum.Enum):
    # Only TENTATIVE is produced by the solver itself (run_dispatch_cycle).
    # COMMITTED/SUPERSEDED are set by the live-agent path (dispatch.live) —
    # see that package's docstring for the TENTATIVE -> COMMITTED -> SUPERSEDED
    # lifecycle. OFFERED/EN_ROUTE/COMPLETED still await §6.3/§7 (TODOs above).
    TENTATIVE = "TENTATIVE"
    OFFERED = "OFFERED"
    COMMITTED = "COMMITTED"
    EN_ROUTE = "EN_ROUTE"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"
    SUPERSEDED = "SUPERSEDED"


class DispatchRunMode(str, enum.Enum):
    SHADOW = "SHADOW"
    ADVISORY = "ADVISORY"
    AUTO = "AUTO"


class TriggerReason(str, enum.Enum):
    NEW_LOAD = "NEW_LOAD"
    BACKLOG_SWEEP = "BACKLOG_SWEEP"
