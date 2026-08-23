"""StubRouteProvider: haversine x 1.25 at a fixed average speed, so the whole
test suite can run offline (Milestone 2 gate). Not for billing — see
docs/DECISIONS.md and the module docstring.
"""
import math

from dispatch.hos.types import LatLon
from dispatch.routing.stub import StubRouteProvider
from dispatch.routing.types import TruckProfile

MSP = LatLon(44.9778, -93.2650)
CHI = LatLon(41.8781, -87.6298)


def straight_line_miles(a: LatLon, b: LatLon) -> float:
    """Independent haversine implementation for the test oracle — deliberately
    not sharing code with the module under test."""
    R = 3958.8
    lat1, lat2 = math.radians(a.lat), math.radians(b.lat)
    dlat = math.radians(b.lat - a.lat)
    dlon = math.radians(b.lon - a.lon)
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return R * 2 * math.asin(math.sqrt(h))


def test_returns_haversine_times_route_factor_for_miles():
    provider = StubRouteProvider()
    profile = TruckProfile(equipment_type="DRY_VAN")

    matrix = provider.matrix([MSP], [CHI], profile)

    expected_miles = straight_line_miles(MSP, CHI) * 1.25
    assert matrix[0][0].miles == expected_miles


def test_drive_seconds_matches_miles_over_fixed_average_speed():
    provider = StubRouteProvider()
    profile = TruckProfile(equipment_type="DRY_VAN")

    matrix = provider.matrix([MSP], [CHI], profile)
    pair = matrix[0][0]

    assert pair.drive_seconds == round(pair.miles / StubRouteProvider.AVERAGE_SPEED_MPH * 3600)


def test_same_point_has_zero_distance_and_time():
    provider = StubRouteProvider()
    profile = TruckProfile(equipment_type="DRY_VAN")

    matrix = provider.matrix([MSP], [MSP], profile)

    assert matrix[0][0].miles == 0
    assert matrix[0][0].drive_seconds == 0


def test_matrix_shape_matches_origins_by_destinations():
    provider = StubRouteProvider()
    profile = TruckProfile(equipment_type="DRY_VAN")

    matrix = provider.matrix([MSP, CHI], [MSP, CHI, LatLon(0, 0)], profile)

    assert len(matrix) == 2
    assert all(len(row) == 3 for row in matrix)
