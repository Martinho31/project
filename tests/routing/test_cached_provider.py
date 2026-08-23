"""CachedRouteProvider: the four-layer matrix cache from architecture §9 —
haversine prefilter, H3-cell cache lookup, one batch call for misses. Uses a
hand-written spy RouteProvider (not a mocking framework) so tests can assert
on call counts/arguments, which is what this behavior actually is about.
"""
from dispatch.hos.types import LatLon
from dispatch.routing.cache import CachedRouteProvider
from dispatch.routing.types import RoutePair, TruckProfile

MSP = LatLon(44.9778, -93.2650)
CHI = LatLon(41.8781, -87.6298)
NYC = LatLon(40.7128, -74.0060)  # ~1000+ miles from MSP — beyond plausible deadhead

PROFILE = TruckProfile(equipment_type="DRY_VAN")


class SpyRouteProvider:
    def __init__(self):
        self.calls: list[tuple[list[LatLon], list[LatLon]]] = []

    def matrix(self, origins, destinations, profile):
        self.calls.append((list(origins), list(destinations)))
        return [[RoutePair(miles=100.0, drive_seconds=7200) for _ in destinations] for _ in origins]


def test_prefilter_drops_implausible_pairs_without_calling_the_inner_provider():
    spy = SpyRouteProvider()
    cached = CachedRouteProvider(spy, max_plausible_deadhead_miles=500)

    matrix = cached.matrix([MSP], [NYC], PROFILE)

    assert matrix[0][0] is None
    assert spy.calls == []
    assert cached.metrics.prefiltered == 1


def test_a_cache_miss_calls_the_inner_provider_and_caches_the_result():
    spy = SpyRouteProvider()
    cached = CachedRouteProvider(spy, max_plausible_deadhead_miles=500)

    matrix = cached.matrix([MSP], [CHI], PROFILE)

    assert matrix[0][0] == RoutePair(miles=100.0, drive_seconds=7200)
    assert len(spy.calls) == 1
    assert cached.metrics.cache_misses == 1
    assert cached.metrics.cache_hits == 0


def test_a_repeated_pair_is_served_from_cache_without_calling_the_inner_provider_again():
    spy = SpyRouteProvider()
    cached = CachedRouteProvider(spy, max_plausible_deadhead_miles=500)

    cached.matrix([MSP], [CHI], PROFILE)
    cached.matrix([MSP], [CHI], PROFILE)

    assert len(spy.calls) == 1  # second call served entirely from cache
    assert cached.metrics.cache_hits == 1
    assert cached.metrics.cache_misses == 1


def test_misses_across_a_larger_matrix_are_fetched_in_a_single_batch_call():
    """Never N individual directions calls — one batch call for all misses,
    however many there are."""
    spy = SpyRouteProvider()
    cached = CachedRouteProvider(spy, max_plausible_deadhead_miles=2000)
    origins = [MSP, CHI]
    destinations = [CHI, MSP, LatLon(43.0731, -89.4012)]  # Madison, WI

    cached.matrix(origins, destinations, PROFILE)

    assert len(spy.calls) == 1
    assert cached.metrics.cache_misses == len(origins) * len(destinations)


def test_hit_rate_reflects_cumulative_hits_and_misses_across_calls():
    spy = SpyRouteProvider()
    cached = CachedRouteProvider(spy, max_plausible_deadhead_miles=500)

    cached.matrix([MSP], [CHI], PROFILE)  # 1 miss
    cached.matrix([MSP], [CHI], PROFILE)  # 1 hit
    cached.matrix([MSP], [CHI], PROFILE)  # 1 hit

    assert cached.metrics.cache_hits == 2
    assert cached.metrics.cache_misses == 1
    assert cached.metrics.hit_rate == 2 / 3


def test_cache_entries_expire_after_ttl_and_are_refetched():
    spy = SpyRouteProvider()
    cached = CachedRouteProvider(spy, max_plausible_deadhead_miles=500, ttl_seconds=100)

    cached.matrix([MSP], [CHI], PROFILE, now=1000.0)
    cached.matrix([MSP], [CHI], PROFILE, now=1050.0)  # within TTL -> hit
    cached.matrix([MSP], [CHI], PROFILE, now=1200.0)  # past TTL -> refetch

    assert len(spy.calls) == 2
    assert cached.metrics.cache_hits == 1
    assert cached.metrics.cache_misses == 2
