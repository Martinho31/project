"""Truck-legal routing types. `LatLon` is reused from dispatch.hos.types
rather than redefined — one geo point type for the whole codebase."""
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class TruckProfile:
    """Dimensions/weight/hazmat passed to truck-aware routing (architecture
    §9). `equipment_type` is deliberately coarse — it's the cache-bucketing
    key for CachedRouteProvider, not a precise per-trailer spec; exact
    dimensions vary slightly per trailer and that's an acceptable
    approximation at this fleet's scale."""

    equipment_type: str
    height_in: int = 162  # 13'6", standard dry van/reefer
    width_in: int = 102  # 8'6"
    length_ft: int = 53
    weight_lb: int = 80000  # fully loaded gross, federal max
    axle_count: int = 5
    hazmat_class: str | None = None


@dataclass(frozen=True, slots=True)
class RoutePair:
    """One origin-destination result. `miles` is for PLANNING ONLY — carriers
    settle on PC*MILER practical miles for billing, and this codebase never
    assumes the two are the same number (architecture §9)."""

    miles: float
    drive_seconds: int
