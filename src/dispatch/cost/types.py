"""Cost-model domain types. Dependency-free, same pattern as dispatch.hos:
DriverPayType lives here (not in dispatch/db/models/enums.py) so the cost
model never imports SQLAlchemy transitively. dispatch/db/models/enums.py
imports and re-exports it.
"""
import enum
from dataclasses import dataclass
from datetime import datetime

from dispatch.hos.types import TripLegEvent


class DriverPayType(str, enum.Enum):
    PER_MILE = "PER_MILE"
    HOURLY = "HOURLY"
    PERCENTAGE = "PERCENTAGE"  # pay_rate_cents holds basis points of revenue, not cents


@dataclass(frozen=True)
class DriverPayBasis:
    """Everything the cost model needs about one crew member to price their
    pay, home-time penalty, and fairness term for this trip."""

    pay_type: DriverPayType
    pay_rate_cents: int
    drive_seconds: int  # this driver's own driving time on this trip, from the HOS ledger
    home_time_promised_by: datetime | None
    current_week_miles_before_trip: int
    target_weekly_miles: int


@dataclass(frozen=True)
class TripPricingInput:
    """The assembled facts Milestone 1 (HOS) and Milestone 2 (routing)
    produce for one (power unit, load) pairing — everything the cost model
    needs to price it. Milestone 4 assembles this from a real simulate_trip
    result + routing matrix; the cost model itself never calls either."""

    deadhead_miles: float
    loaded_miles: float
    trip_events: list[TripLegEvent]
    trip_end_time: datetime
    revenue_cents: int
    drivers: list[DriverPayBasis]
    destination_dwell_p50_minutes: int | None  # None: no facility_dwell_stats row yet
    will_miss_preferred_window: bool
    destination_value_index: int | None  # None: unknown market, treated as neutral
