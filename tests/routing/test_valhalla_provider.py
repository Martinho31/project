"""ValhallaRouteProvider tests. Uses httpx.MockTransport — a fake transport,
not a live Valhalla server — so this runs fully offline (Milestone 2 gate)
while still exercising the real request-building and response-parsing code.
"""
import httpx
import pytest

from dispatch.hos.types import LatLon
from dispatch.routing.types import TruckProfile
from dispatch.routing.valhalla import ValhallaRouteProvider

MSP = LatLon(44.9778, -93.2650)
CHI = LatLon(41.8781, -87.6298)


def make_provider(handler) -> ValhallaRouteProvider:
    transport = httpx.MockTransport(handler)
    client = httpx.Client(transport=transport, base_url="http://valhalla.test")
    return ValhallaRouteProvider(client=client)


def test_sends_a_single_batch_request_to_sources_to_targets():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["request"] = request
        return httpx.Response(200, json={"sources_to_targets": [[{"distance": 100.0, "time": 7200}]]})

    provider = make_provider(handler)
    provider.matrix([MSP], [CHI], TruckProfile(equipment_type="DRY_VAN"))

    assert captured["request"].url.path == "/sources_to_targets"
    assert captured["request"].method == "POST"


def test_request_converts_truck_dimensions_to_valhalla_metric_units():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import json
        captured["json"] = json.loads(request.content)
        return httpx.Response(200, json={"sources_to_targets": [[{"distance": 100.0, "time": 7200}]]})

    provider = make_provider(handler)
    profile = TruckProfile(equipment_type="DRY_VAN", height_in=162, width_in=102, length_ft=53, weight_lb=80000, axle_count=5)
    provider.matrix([MSP], [CHI], profile)

    body = captured["json"]
    assert body["costing"] == "truck"
    assert body["units"] == "miles"
    truck_opts = body["costing_options"]["truck"]
    assert truck_opts["height"] == pytest.approx(162 * 0.0254, rel=1e-3)
    assert truck_opts["width"] == pytest.approx(102 * 0.0254, rel=1e-3)
    assert truck_opts["length"] == pytest.approx(53 * 0.3048, rel=1e-3)
    assert truck_opts["weight"] == pytest.approx(80000 * 0.000453592, rel=1e-3)
    assert truck_opts["axle_count"] == 5
    assert truck_opts["hazmat"] is False


def test_hazmat_class_sets_the_hazmat_flag():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import json
        captured["json"] = json.loads(request.content)
        return httpx.Response(200, json={"sources_to_targets": [[{"distance": 100.0, "time": 7200}]]})

    provider = make_provider(handler)
    profile = TruckProfile(equipment_type="TANKER", hazmat_class="3")
    provider.matrix([MSP], [CHI], profile)

    assert captured["json"]["costing_options"]["truck"]["hazmat"] is True


def test_parses_response_distance_and_time_into_route_pairs():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"sources_to_targets": [[{"distance": 409.2, "time": 26640}]]})

    provider = make_provider(handler)
    matrix = provider.matrix([MSP], [CHI], TruckProfile(equipment_type="DRY_VAN"))

    assert matrix[0][0].miles == 409.2
    assert matrix[0][0].drive_seconds == 26640


def test_an_unreachable_cell_becomes_none():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"sources_to_targets": [[{"distance": None, "time": None}]]})

    provider = make_provider(handler)
    matrix = provider.matrix([MSP], [CHI], TruckProfile(equipment_type="DRY_VAN"))

    assert matrix[0][0] is None


def test_http_error_status_raises():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "boom"})

    provider = make_provider(handler)
    with pytest.raises(httpx.HTTPStatusError):
        provider.matrix([MSP], [CHI], TruckProfile(equipment_type="DRY_VAN"))
