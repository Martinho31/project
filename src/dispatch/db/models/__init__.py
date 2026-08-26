"""Import every model module so Base.metadata is fully populated for Alembic
autogenerate and for create_all() in tests."""
from dispatch.db.models.tenancy import Organization
from dispatch.db.models.assets import Driver, Tractor, Trailer, PowerUnit, Facility
from dispatch.db.models.hos import HosClock
from dispatch.db.models.loads import Load, Stop, LoadRequirement
from dispatch.db.models.assignments import Assignment, AssignmentStop
from dispatch.db.models.audit import DispatchRun, DispatchDecision, DispatcherOverride
from dispatch.db.models.reference import FacilityDwellStats, MarketValue
from dispatch.db.models.telemetry import Position

__all__ = [
    "Organization",
    "Driver",
    "Tractor",
    "Trailer",
    "PowerUnit",
    "Facility",
    "HosClock",
    "Load",
    "Stop",
    "LoadRequirement",
    "Assignment",
    "AssignmentStop",
    "DispatchRun",
    "DispatchDecision",
    "DispatcherOverride",
    "FacilityDwellStats",
    "MarketValue",
    "Position",
]
