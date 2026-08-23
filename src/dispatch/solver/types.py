"""Solver-layer domain types: the assembled facts about one power unit
(supply) and one load (demand) needed to evaluate a pairing. Built from real
ORM rows by supply.py/demand.py (Milestone 4's DB-touching layer); everything
downstream (feasibility.py, matching.py) is pure and DB-free, same pattern as
dispatch.hos/dispatch.cost.
"""
from dataclasses import dataclass
from datetime import datetime

from dispatch.cost.types import DriverPayType
from dispatch.hos.clock import HosClock
from dispatch.hos.types import AppointmentType, InfeasibilityReason, LatLon


@dataclass(frozen=True, slots=True)
class DriverProfile:
    driver_id: int
    endorsements: list[str]
    pay_type: DriverPayType
    pay_rate_cents: int
    home_time_promised_by: datetime | None
    current_week_miles: int
    target_weekly_miles: int


@dataclass(frozen=True, slots=True)
class SupplyUnit:
    """A power unit projected forward to its next free moment — never
    filtered on `status = 'AVAILABLE'` (invariant 6)."""

    power_unit_id: int
    cost_per_mile_cents: int
    equipment_type: str
    trailer_length_ft: int
    trailer_max_weight_lb: int
    trailer_temp_min_f: int | None
    trailer_temp_max_f: int | None
    crew_clocks: list[HosClock]
    crew_drivers: list[DriverProfile]  # parallel to crew_clocks
    free_at: datetime
    free_location: LatLon


@dataclass(frozen=True, slots=True)
class StopInfo:
    stop_id: int
    location: LatLon
    appointment_type: AppointmentType
    window_start: datetime
    window_end: datetime
    service_time_seconds: int
    weight_lb: int


@dataclass(frozen=True, slots=True)
class DemandLoad:
    load_id: int
    revenue_cents: int
    purchased_transport_cost_cents: int
    equipment_type: str
    min_length_ft: int
    max_weight_lb: int
    required_endorsements: list[str]
    team_required: bool
    temp_f: int | None
    stops: list[StopInfo]  # ordered; stops[0] is the first pickup


@dataclass(frozen=True, slots=True)
class PairEvaluation:
    power_unit_id: int
    load_id: int
    feasible: bool
    infeasibility_reason: InfeasibilityReason | None
    cost_cents: int | None
    cost_breakdown: dict[str, int] | None
    deadhead_miles: float | None = None
    loaded_miles: float | None = None
