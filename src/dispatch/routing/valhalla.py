"""Docker Valhalla with truck costing (architecture §9). Uses the
/sources_to_targets matrix endpoint — never N individual /route calls.

IMPORTANT: Valhalla mileage here is for PLANNING ONLY. Carriers settle on
PC*MILER practical miles for billing; this codebase never assumes the two are
the same number. Picking a single company-wide mileage source of truth for
billing is a separate, later decision (architecture §9) — do not wire this
provider's output into an invoice.

This class has no live integration test in this repo: standing up a real
Valhalla instance requires building routing tiles from an OSM extract, which
is an operational/ops task, not something this milestone's automated test
suite can exercise. Request-building and response-parsing are tested against
a mocked HTTP transport instead (see tests/routing/test_valhalla_provider.py).
"""
import httpx

from dispatch.hos.types import LatLon
from dispatch.routing.types import RoutePair, TruckProfile

INCHES_TO_METERS = 0.0254
FEET_TO_METERS = 0.3048
POUNDS_TO_METRIC_TONS = 0.000453592


class ValhallaRouteProvider:
    def __init__(self, base_url: str = "http://localhost:8002", client: httpx.Client | None = None):
        self._client = client or httpx.Client(base_url=base_url, timeout=30.0)

    def matrix(
        self, origins: list[LatLon], destinations: list[LatLon], profile: TruckProfile
    ) -> list[list[RoutePair | None]]:
        payload = {
            "sources": [{"lat": o.lat, "lon": o.lon} for o in origins],
            "targets": [{"lat": d.lat, "lon": d.lon} for d in destinations],
            "costing": "truck",
            "units": "miles",
            "costing_options": {
                "truck": {
                    "height": profile.height_in * INCHES_TO_METERS,
                    "width": profile.width_in * INCHES_TO_METERS,
                    "length": profile.length_ft * FEET_TO_METERS,
                    "weight": profile.weight_lb * POUNDS_TO_METRIC_TONS,
                    "axle_count": profile.axle_count,
                    "hazmat": profile.hazmat_class is not None,
                }
            },
        }

        response = self._client.post("/sources_to_targets", json=payload)
        response.raise_for_status()
        data = response.json()

        return [
            [
                RoutePair(miles=cell["distance"], drive_seconds=round(cell["time"]))
                if cell.get("distance") is not None and cell.get("time") is not None
                else None
                for cell in row
            ]
            for row in data["sources_to_targets"]
        ]
