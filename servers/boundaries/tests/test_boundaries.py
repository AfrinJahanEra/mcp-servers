import httpx
import pytest
from mcp import Client

from geo_boundaries_mcp.geometry import GeometryError, area_km2, read_geojson, smaller
from geo_boundaries_mcp.server import build_server
from geo_boundaries_mcp.source import BoundaryError, GeoBoundaries, check_request
from tests.conftest import square


async def call(boundaries, tool, **arguments):
    async with Client(build_server(boundaries)) as client:
        return await client.call_tool(tool, arguments)


async def test_the_server_lists_four_read_only_tools(boundaries):
    async with Client(build_server(boundaries)) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
    assert set(tools) == {"find_district", "get_boundary", "list_units", "area_km2"}
    assert all(tool.annotations.read_only_hint for tool in tools.values())
    assert tools["find_district"].annotations.open_world_hint and not tools["area_km2"].annotations.open_world_hint


async def test_a_point_is_found_in_its_district_with_the_credit(boundaries):
    data = (await call(boundaries, "find_district", latitude=23.5, longitude=90.5, country="tst")).structured_content
    assert data["name"] == "North" and data["id"] == "TST-ADM2-1" and data["level"] == "ADM2"
    assert 11_000 < data["area_km2"] < 11_700  # 1 degree square near 23.5 N
    assert (
        data["source"]["credit"] == "Boundaries: geoBoundaries TST-ADM2-00000000, from Test Survey Office (CC BY 4.0)"
    )


async def test_a_point_outside_every_unit_says_so(boundaries):
    result = await call(boundaries, "find_district", latitude=10, longitude=10, country="TST")
    assert result.is_error and "not inside any ADM2 unit of TST" in result.content[0].text


async def test_get_boundary_by_exact_or_unique_name_and_ambiguity_is_refused(boundaries):
    data = (await call(boundaries, "get_boundary", country="TST", name="north")).structured_content
    assert data["name"] == "North" and data["geometry"]["type"] == "Polygon"
    assert data["bbox"] == [90, 23, 91, 24] and 90 < data["label_lon_lat"][0] < 91
    assert (await call(boundaries, "get_boundary", country="TST", name="wood")).structured_content[
        "name"
    ] == "Northwood"
    assert (await call(boundaries, "get_boundary", country="TST", name="TST-ADM2-2")).structured_content[
        "name"
    ] == "South"
    ambiguous = await call(boundaries, "get_boundary", country="TST", name="orth")
    assert ambiguous.is_error and "more than one" in ambiguous.content[0].text


async def test_list_units_is_sorted_filtered_and_capped(boundaries):
    data = (await call(boundaries, "list_units", country="TST")).structured_content
    assert [unit["name"] for unit in data["units"]] == ["North", "Northwood", "South"]
    filtered = (await call(boundaries, "list_units", country="TST", contains="north", limit=1)).structured_content
    assert filtered["total"] == 2 and filtered["shown"] == 1


async def test_a_release_is_downloaded_once_then_read_from_disk(api, boundaries, tmp_path):
    await boundaries.release("TST", "ADM2")
    await boundaries.release("TST", "ADM2")
    assert len(api.requests) == 2  # the metadata and the shapes, once
    api.down = True
    offline = GeoBoundaries(cache_dir=tmp_path, client=httpx.AsyncClient(transport=httpx.MockTransport(api)))
    assert len((await offline.release("TST", "ADM2")).units) == 3
    assert len(api.requests) == 2


async def test_bad_countries_levels_and_missing_data_are_refused(boundaries):
    for country, level, message in (
        ("Bangladesh", "ADM2", "alpha-3"),
        ("BGD", "ADM9", "level must"),
        ("ZZZ", "ADM2", "no such"),
    ):
        with pytest.raises(BoundaryError, match=message):
            await boundaries.release(country, level)


def test_check_request_normalises():
    assert check_request(" bgd ", "adm1") == ("BGD", "ADM1")


async def test_area_of_any_shape(boundaries):
    data = (await call(boundaries, "area_km2", geojson=square(90.40, 23.78, 90.41, 23.79))).structured_content
    assert 1.1 < data["area_km2"] < 1.2 and data["area_ha"] == round(data["area_km2"] * 100, 2)
    feature = {
        "type": "FeatureCollection",
        "features": [{"type": "Feature", "properties": {}, "geometry": square(0, 0, 1, 1)}],
    }
    assert 12_300 < (await call(boundaries, "area_km2", geojson=feature)).structured_content["area_km2"] < 12_400
    bad = await call(boundaries, "area_km2", geojson={"type": "Point", "coordinates": [90, 23]})
    assert bad.is_error and "points and lines" in bad.content[0].text


def test_lat_lon_swapped_out_of_range_is_caught():
    with pytest.raises(GeometryError, match="longitude, latitude"):
        read_geojson(square(23, 90, 24, 191))


def test_a_self_crossing_polygon_is_repaired_before_measuring():
    bow_tie = {"type": "Polygon", "coordinates": [[[0, 0], [1, 1], [1, 0], [0, 1], [0, 0]]]}
    assert 0 < area_km2(read_geojson(bow_tie)) < 12_400


def test_detailed_shapes_are_simplified_below_the_point_cap():
    import shapely

    circle = shapely.Point(90, 23).buffer(1, quad_segs=10_000)  # 40,000 points
    geometry, used = smaller(circle, 0)
    assert used > 0 and sum(len(ring) for ring in geometry["coordinates"]) <= 20_000
