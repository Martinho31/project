"""Core HOS domain types. Dependency-free on purpose: no SQLAlchemy import
anywhere in this module, directly or transitively, so the HOS engine (the
most important code in this repo per the architecture doc) is testable and
100% offline without pulling in the persistence layer.

`DutyStatus`, `SleeperSplitState`, and `InfeasibilityReason` are the source of
truth; `dispatch/db/models/enums.py` imports and re-exports them rather than
redefining them, so the DB layer depends on the domain layer and not the
other way around.
"""
import enum
from dataclasses import dataclass
from datetime import datetime


class DutyStatus(str, enum.Enum):
    OFF = "OFF"
    SB = "SB"  # sleeper berth
    D = "D"  # driving
    ON = "ON"  # on-duty, not driving


class SleeperSplitState(str, enum.Enum):
    NONE = "NONE"
    FIRST_PERIOD_BANKED = "FIRST_PERIOD_BANKED"


class AppointmentType(str, enum.Enum):
    STRICT = "STRICT"
    WINDOW = "WINDOW"
    FCFS = "FCFS"


class InfeasibilityReason(str, enum.Enum):
    HOS_DRIVE = "HOS_DRIVE"
    HOS_WINDOW = "HOS_WINDOW"
    HOS_CYCLE = "HOS_CYCLE"
    MISSED_APPOINTMENT = "MISSED_APPOINTMENT"
    ENDORSEMENT = "ENDORSEMENT"
    EQUIPMENT_MISMATCH = "EQUIPMENT_MISMATCH"
    WEIGHT_LENGTH = "WEIGHT_LENGTH"
    TEAM_REQUIRED = "TEAM_REQUIRED"
    OUTSIDE_HORIZON = "OUTSIDE_HORIZON"
    NO_ROUTE = "NO_ROUTE"


@dataclass(frozen=True, slots=True)
class LatLon:
    lat: float
    lon: float


@dataclass(frozen=True, slots=True)
class TripStop:
    """One stop in a planned trip, with the drive leg *into* it already
    computed by the caller (a RouteProvider in Milestone 2, or a test
    fixture here) — simulate_trip has no routing dependency of its own."""

    location: LatLon
    drive_seconds_from_prev: int
    miles_from_prev: float
    appointment_type: AppointmentType
    window_start: datetime
    window_end: datetime
    service_time_seconds: int
    stop_id: int | None = None


@dataclass(frozen=True, slots=True)
class TripLegEvent:
    """One entry in the trip's factual ledger — everything Milestone 3 needs
    to price the trip (miles driven, rests taken, time spent waiting),
    without simulate_trip itself knowing about dollars."""

    kind: str  # "DRIVE" | "BREAK_30MIN" | "RESET_10HR" | "RESTART_34HR" | "WAIT" | "SERVICE"
    driver_index: int | None
    start_time: datetime
    end_time: datetime
    miles: float | None = None
