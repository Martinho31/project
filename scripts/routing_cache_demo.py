"""Milestone 2 gate: report the cache hit rate. Simulates several dispatch
cycles (60s apart) over the seeded Midwest footprint: each cycle asks about
the full cross-product of truck locations x load locations in one batch call,
same as Milestone 4's supply/demand matching will. Locations mostly repeat
cycle to cycle with a few new ones mixed in — "a carrier runs the same few
hundred lanes constantly" (architecture §9). Runs entirely offline against
StubRouteProvider; no network, no Docker, no live Valhalla required.
"""
import random

from dispatch.hos.types import LatLon
from dispatch.routing.cache import CachedRouteProvider
from dispatch.routing.stub import StubRouteProvider
from dispatch.routing.types import TruckProfile
from dispatch.seed.midwest import MIDWEST_CITIES

N_CYCLES = 20
N_TRUCK_LOCATIONS = 15
N_LOAD_LOCATIONS = 10
NEW_LOCATION_FRACTION = 0.15  # most cycles reuse the same yards/facilities


def pick_locations(rng: random.Random, stable_pool: list[LatLon], full_pool: list[LatLon], n: int) -> list[LatLon]:
    return [
        rng.choice(full_pool) if rng.random() < NEW_LOCATION_FRACTION else rng.choice(stable_pool)
        for _ in range(n)
    ]


def main() -> None:
    rng = random.Random(42)
    points = [LatLon(lat, lon) for _, _, lat, lon in MIDWEST_CITIES]
    stable = points[: max(4, len(points) // 3)]
    profile = TruckProfile(equipment_type="DRY_VAN")
    cached = CachedRouteProvider(StubRouteProvider())

    for cycle in range(1, N_CYCLES + 1):
        truck_locations = pick_locations(rng, stable, points, N_TRUCK_LOCATIONS)
        load_locations = pick_locations(rng, stable, points, N_LOAD_LOCATIONS)

        cached.matrix(truck_locations, load_locations, profile)
        m = cached.metrics
        print(
            f"cycle {cycle:2d}: requested={m.requested:5d} prefiltered={m.prefiltered:5d} "
            f"hits={m.cache_hits:5d} misses={m.cache_misses:5d} provider_calls={m.provider_calls:3d} "
            f"hit_rate={m.hit_rate:.1%}"
        )


if __name__ == "__main__":
    main()
