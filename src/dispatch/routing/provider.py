"""RouteProvider interface. Every implementation must answer with a single
batch matrix call — never N individual directions calls (architecture §9)."""
from typing import Protocol

from dispatch.hos.types import LatLon
from dispatch.routing.types import RoutePair, TruckProfile


class RouteProvider(Protocol):
    def matrix(
        self, origins: list[LatLon], destinations: list[LatLon], profile: TruckProfile
    ) -> list[list[RoutePair | None]]:
        """Returns a len(origins) x len(destinations) matrix. A cell is None
        only when no truck-legal route exists between that pair."""
        ...
