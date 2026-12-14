"""A made-up country, 'TST', served by a fake geoBoundaries so the tests never touch the network."""

import json

import httpx
import pytest

from geo_boundaries_mcp.source import GeoBoundaries


def square(west, south, east, north):
    return {
        "type": "Polygon",
        "coordinates": [[[west, south], [east, south], [east, north], [west, north], [west, south]]],
    }


def feature(name, shape_id, geometry):
    return {
        "type": "Feature",
        "properties": {"shapeName": name, "shapeID": shape_id, "shapeISO": ""},
        "geometry": geometry,
    }


FEATURES = {
    "type": "FeatureCollection",
    "features": [
        feature("North", "TST-ADM2-1", square(90, 23, 91, 24)),
        feature("South", "TST-ADM2-2", square(90, 22, 91, 23)),
        feature("Northwood", "TST-ADM2-3", square(91, 23, 92, 24)),
    ],
}
META = {
    "boundaryID": "TST-ADM2-00000000",
    "boundarySource": "Test Survey Office",
    "boundaryLicense": "CC BY 4.0",
    "licenseSource": "https://example.org/licence",
    "simplifiedGeometryGeoJSON": "https://files.example.org/TST-ADM2.geojson",
}


class FakeApi:
    def __init__(self):
        self.requests: list[str] = []
        self.down = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(str(request.url))
        if self.down:
            return httpx.Response(503)
        if request.url.path == "/api/current/gbOpen/TST/ADM2/":
            return httpx.Response(200, json=META)
        if request.url.path == "/TST-ADM2.geojson":
            return httpx.Response(200, content=json.dumps(FEATURES).encode())
        return httpx.Response(404)


@pytest.fixture
def api():
    return FakeApi()


@pytest.fixture
def boundaries(api, tmp_path):
    return GeoBoundaries(cache_dir=tmp_path, client=httpx.AsyncClient(transport=httpx.MockTransport(api)))
