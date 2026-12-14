"""The tools through a real MCP client, with the satellite replaced by a fake that measures synthetic lakes."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

import pytest
from mcp import Client
from shapely.geometry import mapping

from tests.conftest import make_lake
from water_sat_mcp.scenes import Scene
from water_sat_mcp.server import Satellite, build_server
from water_sat_mcp.water import measure

LAKE = make_lake()
OUTLINE = mapping(LAKE.outline)


class FakeSatellite(Satellite):
    """Scenes by target date; each scene id measures its own synthetic lake. An id ending in 'broken' fails to read."""

    def __init__(self, scenes_by_date: dict[str, list[tuple[str, str, float, object]]]):
        self.scenes_by_date = scenes_by_date
        self.measured: list[str] = []

    async def scenes(self, outline, target: date, window_days: int) -> list[Scene]:
        return [
            replace(LAKE.scene, id=scene_id, acquired_at=when, cloud_cover=cloud)
            for scene_id, when, cloud, _ in self.scenes_by_date.get(str(target), [])
        ]

    async def measure(self, scene: Scene, outline):
        self.measured.append(scene.id)
        if scene.id.endswith("broken"):
            raise OSError("HTTP 503 reading the image")
        lake = next(lake for scenes in self.scenes_by_date.values() for sid, _, _, lake in scenes if sid == scene.id)
        return measure(scene, lake.bands, outline)


def cloudy_lake():
    lake = make_lake()
    lake.bands.scl[:80, :] = 9
    return lake


def smaller_lake():
    return make_lake(water_cells=(slice(35, 85), slice(35, 75)))  # 40 columns of water instead of 50


async def call(satellite: Satellite, tool: str, **arguments):
    async with Client(build_server(satellite)) as client:
        return await client.call_tool(tool, arguments)


async def test_tools_are_listed_as_read_only_and_reaching_the_internet():
    async with Client(build_server(FakeSatellite({}))) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
    assert set(tools) == {"find_scenes", "measure_water", "compare_dates"}
    for tool in tools.values():
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.destructive_hint is False
        assert tool.annotations.open_world_hint is True
        assert tool.output_schema


async def test_find_scenes_lists_images_and_counts_the_clear_ones():
    sat = FakeSatellite(
        {"2025-01-15": [("A", "2025-01-14T04:30:00Z", 0.0, LAKE), ("B", "2025-01-20T04:30:00Z", 60.0, LAKE)]}
    )
    result = await call(sat, "find_scenes", outline=OUTLINE, date="2025-01-15")
    assert not result.is_error
    assert result.structured_content["summary"] == "2 images within 15 days of 2025-01-15, 1 of them clear."
    assert [scene["id"] for scene in result.structured_content["scenes"]] == ["A", "B"]


async def test_measure_water_reports_area_uncertainty_quality_and_credit():
    sat = FakeSatellite({"2025-01-15": [("A", "2025-01-15T04:30:00Z", 1.0, LAKE)]})
    out = (await call(sat, "measure_water", outline=OUTLINE, date="2025-01-15")).structured_content
    assert out["water_ha"] == 25.0
    assert out["uncertainty_ha"] == 0.98
    assert out["quality"] == "suitable"
    assert out["outline_ha"] == pytest.approx(100, rel=0.002)
    assert out["credit"].startswith("Contains modified Copernicus Sentinel data 2025")
    assert "NDWI" in out["method"]
    assert out["summary"].startswith("25.0 ± 0.98 ha of open water on 2025-01-15")


async def test_a_cloudy_or_unreadable_scene_is_skipped_for_the_next():
    sat = FakeSatellite(
        {
            "2025-01-15": [
                ("A", "2025-01-15T04:30:00Z", 1.0, cloudy_lake()),
                ("B-broken", "2025-01-16T04:30:00Z", 2.0, LAKE),
                ("C", "2025-01-18T04:30:00Z", 3.0, LAKE),
            ]
        }
    )
    out = (await call(sat, "measure_water", outline=OUTLINE, date="2025-01-15")).structured_content
    assert sat.measured == ["A", "B-broken", "C"]
    assert out["scene"]["id"] == "C"
    assert out["scenes_tried"] == 3


async def test_only_cloudy_scenes_still_answer_but_say_so():
    sat = FakeSatellite({"2025-01-15": [("A", "2025-01-15T04:30:00Z", 70.0, cloudy_lake())]})
    out = (await call(sat, "measure_water", outline=OUTLINE, date="2025-01-15")).structured_content
    assert out["quality"] == "unavailable"


async def test_a_chosen_scene_is_measured():
    sat = FakeSatellite(
        {"2025-01-15": [("A", "2025-01-15T04:30:00Z", 1.0, LAKE), ("B", "2025-01-17T04:30:00Z", 1.0, LAKE)]}
    )
    out = (await call(sat, "measure_water", outline=OUTLINE, date="2025-01-15", scene_id="B")).structured_content
    assert out["scene"]["id"] == "B"


async def test_compare_dates_gives_an_honest_verdict():
    sat = FakeSatellite(
        {
            "2024-01-15": [("A", "2024-01-14T04:30:00Z", 1.0, LAKE)],
            "2025-01-15": [("B", "2025-01-16T04:30:00Z", 1.0, smaller_lake())],
        }
    )
    out = (
        await call(sat, "compare_dates", outline=OUTLINE, earlier_date="2024-01-15", later_date="2025-01-15")
    ).structured_content
    assert out["verdict"] == "decrease"
    assert out["reliable"] is True
    assert out["change_ha"] == -5.0
    assert out["change_percent"] == -20.0
    assert out["season_gap_days"] == 2
    assert out["credit"].startswith("Contains modified Copernicus Sentinel data 2024-2025")
    assert out["summary"].startswith("Open water shrank: -5.0 ±")


async def test_the_same_water_twice_is_no_change():
    sat = FakeSatellite(
        {
            "2024-01-15": [("A", "2024-01-14T04:30:00Z", 1.0, LAKE)],
            "2024-02-01": [("B", "2024-02-01T04:30:00Z", 1.0, LAKE)],
        }
    )
    out = (
        await call(sat, "compare_dates", outline=OUTLINE, earlier_date="2024-01-15", later_date="2024-02-01")
    ).structured_content
    assert out["verdict"] == "within_uncertainty"
    assert out["credit"].startswith("Contains modified Copernicus Sentinel data 2024,")


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"outline": {"type": "Point", "coordinates": [90.4, 23.7]}, "date": "2025-01-15"}, "Polygon or MultiPolygon"),
        (
            {"outline": {"type": "Polygon", "coordinates": [[[23, 90], [23.1, 90], [23.1, 91], [23, 91], [23, 90]]]}},
            "longitude, latitude",
        ),
        (
            {"outline": {"type": "Polygon", "coordinates": [[[90, 23], [91, 23], [91, 24], [90, 24], [90, 23]]]}},
            "more than 400 km2",
        ),
        ({"outline": OUTLINE, "date": "15/01/2025"}, "a date like"),
        ({"outline": {"type": "Feature", "geometry": None}}, "could not be read"),
    ],
)
async def test_bad_input_is_refused_plainly(arguments, message):
    arguments.setdefault("date", "2025-01-15")
    result = await call(FakeSatellite({}), "measure_water", **arguments)
    assert result.is_error
    assert message in result.content[0].text


async def test_no_image_near_the_date_is_said_plainly():
    result = await call(FakeSatellite({}), "measure_water", outline=OUTLINE, date="2025-01-15")
    assert result.is_error
    assert "No Sentinel-2 image covers the whole outline within 15 days" in result.content[0].text


async def test_dates_must_be_in_order():
    result = await call(
        FakeSatellite({}), "compare_dates", outline=OUTLINE, earlier_date="2025-01-15", later_date="2024-01-15"
    )
    assert result.is_error
    assert "later_date must come after earlier_date" in result.content[0].text


async def test_a_feature_wrapper_is_accepted():
    sat = FakeSatellite({"2025-01-15": [("A", "2025-01-15T04:30:00Z", 1.0, LAKE)]})
    feature = {"type": "Feature", "properties": {"name": "test"}, "geometry": OUTLINE}
    assert not (await call(sat, "measure_water", outline=feature, date="2025-01-15")).is_error
