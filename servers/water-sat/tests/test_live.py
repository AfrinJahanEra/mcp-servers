"""Against the real Earth Search catalogue and Sentinel-2 images: run with WATER_SAT_LIVE=1 (needs the internet)."""

import os

import pytest
from mcp import Client

from water_sat_mcp.server import build_server

pytestmark = pytest.mark.skipif(not os.environ.get("WATER_SAT_LIVE"), reason="set WATER_SAT_LIVE=1")

# Ramna Lake, Dhaka (about 2.5 ha), from OpenStreetMap way 31664577 (ODbL), in [longitude, latitude].
RAMNA = {
    "type": "Polygon",
    "coordinates": [
        [
            [90.400208, 23.738266],
            [90.400396, 23.738234],
            [90.400989, 23.736259],
            [90.401088, 23.736164],
            [90.401179, 23.736146],
            [90.401822, 23.736151],
            [90.402038, 23.736119],
            [90.402312, 23.736006],
            [90.402494, 23.735868],
            [90.402632, 23.735672],
            [90.402625, 23.735398],
            [90.402579, 23.735243],
            [90.402468, 23.735153],
            [90.402286, 23.735129],
            [90.402136, 23.735202],
            [90.401909, 23.735638],
            [90.401788, 23.735792],
            [90.401654, 23.735887],
            [90.401449, 23.735952],
            [90.40127, 23.735964],
            [90.401036, 23.735888],
            [90.400963, 23.735775],
            [90.401027, 23.735382],
            [90.400909, 23.735428],
            [90.400309, 23.736447],
            [90.400025, 23.737127],
            [90.399942, 23.737549],
            [90.399942, 23.737753],
            [90.399987, 23.738077],
            [90.400068, 23.7382],
            [90.400208, 23.738266],
        ]
    ],
}


async def test_ramna_lake_in_the_dry_season():
    async with Client(build_server()) as client:
        found = await client.call_tool("find_scenes", {"outline": RAMNA, "date": "2025-01-15"})
        measured = await client.call_tool("measure_water", {"outline": RAMNA, "date": "2025-01-15"})
    assert not found.is_error, found.content
    assert found.structured_content["count"] > 0
    assert not measured.is_error, measured.content
    out = measured.structured_content
    assert out["scene"]["utm_epsg"] in (32645, 32646)  # Dhaka is on the edge of zones 45 and 46: tiles overlap
    assert 0 < out["water_ha"] <= out["outline_ha"] + 1
    assert out["credit"].startswith("Contains modified Copernicus Sentinel data 2025")
