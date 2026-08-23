"""StubRouteProvider: haversine x 1.25 at a fixed average speed. Deterministic
and fully offline — this is what the test suite runs against so it never
needs a network connection or a live Valhalla instance (Milestone 2 gate).
Never use for billing: it isn't even truck-legal routing, let alone
PC*MILER practical miles.
"""
import math

from dispatch.hos.types import LatLon
from dispatch.routing.types import RoutePair, TruckProfile

EARTH_RADIUS_MILES = 3958.8


def haversine_miles(a: LatLon, b: LatLon) -> float:
    lat1, lat2 = math.radians(a.lat), math.radians(b.lat)
    dlat = math.radians(b.lat - a.lat)
    dlon = math.radians(b.lon - a.lon)
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return EARTH_RADIUS_MILES * 2 * math.asin(math.sqrt(h))


class StubRouteProvider:
    ROUTE_FACTOR = 1.25  # approximates real-road distance vs. straight-line
    AVERAGE_SPEED_MPH = 50

    def matrix(
        self, origins: list[LatLon], destinations: list[LatLon], profile: TruckProfile
    ) -> list[list[RoutePair | None]]:
        result = []
        for o in origins:
            row = []
            for d in destinations:
                miles = haversine_miles(o, d) * self.ROUTE_FACTOR
                drive_seconds = round(miles / self.AVERAGE_SPEED_MPH * 3600)
                row.append(RoutePair(miles=miles, drive_seconds=drive_seconds))
            result.append(row)
        return result
