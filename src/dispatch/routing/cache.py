"""The four-layer matrix cache from architecture §9:

  1. Haversine prefilter — drop pairs beyond max plausible deadhead. Free,
     kills ~95% before anything expensive runs.
  2. H3-cell cache lookup (resolution 6) — bucket by (h3_from, h3_to,
     equipment_class) so nearby-but-not-identical coordinates still hit.
  3. One batch call to the wrapped RouteProvider for every remaining miss —
     never N individual calls.
  4. "Self-hosted fallback" (architecture's layer 4) is just whichever
     RouteProvider is wrapped — in this stack that's Valhalla itself, so
     there's no separate paid-API tier to fall back from.

Simplification vs. the doc: architecture §9 describes two TTLs (7 days for
distance, 15 minutes for traffic-adjusted time). This implementation uses one
TTL for the whole cached (miles, drive_seconds) pair, because neither
RouteProvider here (Valhalla truck costing, or the offline stub) currently
returns traffic-adjusted time from a separate, cheaper-to-refresh source —
splitting the TTL wouldn't save a single API call yet. Revisit if a
traffic-aware time source is added later (see docs/DECISIONS.md).
"""
import time
from dataclasses import dataclass, field
from functools import lru_cache

import h3

from dispatch.hos.types import LatLon
from dispatch.routing.provider import RouteProvider
from dispatch.routing.stub import haversine_miles
from dispatch.routing.types import RoutePair, TruckProfile

H3_RESOLUTION = 6
DEFAULT_TTL_SECONDS = 7 * 24 * 3600
DEFAULT_MAX_PLAUSIBLE_DEADHEAD_MILES = 800

CacheKey = tuple[str, str, str]


@lru_cache(maxsize=100_000)
def _h3_cell(lat: float, lon: float) -> str:
    """Memoized: the same handful of facility/yard coordinates recur across
    thousands of pairs in one dispatch cycle (every truck considered against
    every load sharing a pickup), and h3 hashing measurably adds up at
    75,000+ pairs/cycle scale."""
    return h3.latlng_to_cell(lat, lon, H3_RESOLUTION)


@dataclass
class CacheMetrics:
    requested: int = 0
    prefiltered: int = 0
    cache_hits: int = 0
    cache_misses: int = 0
    provider_calls: int = 0

    @property
    def hit_rate(self) -> float:
        considered = self.cache_hits + self.cache_misses
        return self.cache_hits / considered if considered else 0.0


class CachedRouteProvider:
    def __init__(
        self,
        inner: RouteProvider,
        max_plausible_deadhead_miles: float = DEFAULT_MAX_PLAUSIBLE_DEADHEAD_MILES,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
    ):
        self._inner = inner
        self._max_plausible_deadhead_miles = max_plausible_deadhead_miles
        self._ttl_seconds = ttl_seconds
        self._cache: dict[CacheKey, tuple[RoutePair, float]] = {}
        self.metrics = CacheMetrics()

    def _cache_key(self, o: LatLon, d: LatLon, profile: TruckProfile) -> CacheKey:
        return (_h3_cell(o.lat, o.lon), _h3_cell(d.lat, d.lon), profile.equipment_type)

    def matrix(
        self,
        origins: list[LatLon],
        destinations: list[LatLon],
        profile: TruckProfile,
        now: float | None = None,
    ) -> list[list[RoutePair | None]]:
        now = time.time() if now is None else now
        result: list[list[RoutePair | None]] = [[None] * len(destinations) for _ in origins]
        miss_pairs: list[tuple[int, int, CacheKey]] = []

        for i, o in enumerate(origins):
            for j, d in enumerate(destinations):
                self.metrics.requested += 1
                if haversine_miles(o, d) > self._max_plausible_deadhead_miles:
                    self.metrics.prefiltered += 1
                    continue
                key = self._cache_key(o, d, profile)
                cached = self._cache.get(key)
                if cached is not None and (now - cached[1]) < self._ttl_seconds:
                    result[i][j] = cached[0]
                    self.metrics.cache_hits += 1
                else:
                    miss_pairs.append((i, j, key))

        if miss_pairs:
            self.metrics.cache_misses += len(miss_pairs)
            unique_miss_origins = list(dict.fromkeys(origins[i] for i, _, _ in miss_pairs))
            unique_miss_destinations = list(dict.fromkeys(destinations[j] for _, j, _ in miss_pairs))

            self.metrics.provider_calls += 1
            sub_matrix = self._inner.matrix(unique_miss_origins, unique_miss_destinations, profile)

            # Cache every cell we just paid for, not only the ones actually
            # requested — free warmth for adjacent pairs in the same batch.
            for oi, o in enumerate(unique_miss_origins):
                for di, d in enumerate(unique_miss_destinations):
                    pair = sub_matrix[oi][di]
                    if pair is not None:
                        self._cache[self._cache_key(o, d, profile)] = (pair, now)

            origin_index = {o: idx for idx, o in enumerate(unique_miss_origins)}
            dest_index = {d: idx for idx, d in enumerate(unique_miss_destinations)}
            for i, j, _key in miss_pairs:
                oi = origin_index[origins[i]]
                di = dest_index[destinations[j]]
                result[i][j] = sub_matrix[oi][di]

        return result
