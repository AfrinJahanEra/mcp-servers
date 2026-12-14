import json
from datetime import date

import httpx
import pytest
from shapely.geometry import box, mapping

from water_sat_mcp.scenes import STAC_SEARCH, SceneError, rank, search

AREA = box(90.40, 23.73, 90.41, 23.74)
TARGET = date(2025, 1, 15)
ASSETS = {name: {"href": f"https://example.test/{name}.tif"} for name in ("green", "nir", "scl", "red")}


def feature(item_id, day, cloud, footprint=None, assets=None, **properties):
    return {
        "id": item_id,
        "geometry": mapping(footprint or box(90.0, 23.5, 91.0, 24.5)),
        "properties": {"datetime": f"2025-01-{day:02d}T04:30:00Z", "eo:cloud_cover": cloud, "proj:epsg": 32646}
        | properties,
        "assets": ASSETS if assets is None else assets,
    }


def test_clear_scenes_nearest_the_date_come_first_then_the_least_cloudy():
    found = rank(
        [
            feature("far-clear", 2, 1.0),
            feature("near-clear", 14, 15.0),
            feature("cloudy", 15, 80.0),
            feature("less-cloudy", 20, 40.0),
        ],
        AREA,
        TARGET,
    )
    assert [scene.id for scene in found] == ["near-clear", "far-clear", "less-cloudy", "cloudy"]
    assert found[0].days_from_target == 1
    assert found[0].assets == {
        "green": ASSETS["green"]["href"],
        "nir": ASSETS["nir"]["href"],
        "scl": ASSETS["scl"]["href"],
    }


def test_scenes_that_miss_part_of_the_area_or_a_band_are_dropped():
    found = rank(
        [
            feature("edge", 15, 1.0, footprint=box(90.405, 23.5, 91.0, 24.5)),
            feature("no-scl", 15, 1.0, assets={k: v for k, v in ASSETS.items() if k != "scl"}),
            feature("ok", 15, 1.0),
        ],
        AREA,
        TARGET,
    )
    assert [scene.id for scene in found] == ["ok"]


def test_the_utm_zone_comes_from_either_projection_field():
    new_style = feature("new", 15, 1.0)
    del new_style["properties"]["proj:epsg"]
    new_style["properties"]["proj:code"] = "EPSG:32723"
    no_zone = feature("none", 15, 1.0)
    del no_zone["properties"]["proj:epsg"]
    assert [(scene.id, scene.epsg) for scene in rank([new_style, no_zone], AREA, TARGET)] == [("new", 32723)]


async def test_search_asks_earth_search_for_the_window():
    seen = {}

    def answer(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"features": [feature("ok", 15, 1.0)]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        found = await search(AREA, TARGET, 10, client=client)
    assert seen["url"] == STAC_SEARCH
    assert seen["body"]["collections"] == ["sentinel-2-l2a"]
    assert seen["body"]["datetime"] == "2025-01-05T00:00:00Z/2025-01-25T23:59:59Z"
    assert seen["body"]["bbox"] == pytest.approx([90.40, 23.73, 90.41, 23.74])
    assert [scene.id for scene in found] == ["ok"]


async def test_an_unreachable_catalogue_is_said_plainly():
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(502))) as client:
        with pytest.raises(SceneError, match="could not be reached"):
            await search(AREA, TARGET, 10, client=client)
