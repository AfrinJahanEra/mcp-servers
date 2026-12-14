"""The MCP server: find_district, get_boundary, list_units and area_km2.

geo-boundaries-mcp            # stdio
geo-boundaries-mcp --http     # Streamable HTTP at http://127.0.0.1:8000/mcp
"""

from __future__ import annotations

import argparse
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from geo_boundaries_mcp import __version__
from geo_boundaries_mcp.geometry import GeometryError, area_km2, label_point, perimeter_km, read_geojson, smaller
from geo_boundaries_mcp.source import BoundaryError, GeoBoundaries, Release, Unit, find_unit

# Reads a public dataset over the network; changes nothing.
OPEN_WORLD = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True)
PURE = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)

INSTRUCTIONS = """\
Administrative boundaries for any country, from geoBoundaries. Countries are ISO 3166-1 alpha-3 codes (BGD, IND, KEN).
Levels: ADM0 is the country, ADM1 the first division (division, state, province), ADM2 the next (district, county)
and so on; not every country has every level. Coordinates are [longitude, latitude] (WGS84) in GeoJSON and
separate latitude/longitude numbers in find_district. Areas are geodesic, in km2.
Every answer has a credit: show it wherever you show the boundaries, as their licence asks."""

Country = Annotated[str, Field(description="ISO 3166-1 alpha-3 code, e.g. BGD for Bangladesh.")]
Level = Annotated[str, Field(description="ADM1, ADM2 (default), ADM3 ... The country itself is ADM0.")]


class Source(BaseModel):
    credit: str = Field(description="Show this with the boundaries.")
    licence: str | None
    licence_url: str | None
    release: str | None


class Found(BaseModel):
    summary: str
    country: str
    level: str
    id: str
    name: str
    area_km2: float
    source: Source


class Boundary(BaseModel):
    summary: str
    country: str
    level: str
    id: str
    name: str
    area_km2: float = Field(description="Of the source shape, before simplifying for sending.")
    perimeter_km: float
    bbox: list[float] = Field(description="[west, south, east, north]")
    label_lon_lat: list[float] = Field(description="A point inside the shape, for a label.")
    simplified_to_m: float = Field(description="Shape detail kept, in metres. 0 means not simplified.")
    geometry: dict[str, Any] = Field(description="GeoJSON Polygon or MultiPolygon, [longitude, latitude].")
    source: Source


class UnitRow(BaseModel):
    id: str
    name: str
    area_km2: float


class UnitList(BaseModel):
    summary: str
    country: str
    level: str
    total: int
    shown: int
    units: list[UnitRow]
    source: Source


class Area(BaseModel):
    area_km2: float
    area_ha: float
    perimeter_km: float
    bbox: list[float]


def _source(release: Release) -> Source:
    return Source(
        credit=release.credit,
        licence=release.meta.get("boundaryLicense"),
        licence_url=release.licence_url,
        release=release.meta.get("boundaryID"),
    )


def build_server(boundaries: GeoBoundaries | None = None) -> MCPServer:
    data = boundaries or GeoBoundaries()
    server = MCPServer(
        name="geo-boundaries",
        title="Administrative boundaries",
        description="Which district a point is in, boundary shapes, unit lists and geodesic areas, for any country.",
        instructions=INSTRUCTIONS,
        version=__version__,
    )

    async def release(country: str, level: str) -> Release:
        try:
            return await data.release(country, level)
        except BoundaryError as error:
            raise ToolError(str(error)) from error

    def unit(found: Release, name: str) -> Unit:
        try:
            return find_unit(found, name)
        except BoundaryError as error:
            raise ToolError(str(error)) from error

    @server.tool(title="Which district is this point in?", annotations=OPEN_WORLD)
    async def find_district(
        latitude: Annotated[float, Field(ge=-90, le=90)],
        longitude: Annotated[float, Field(ge=-180, le=180)],
        country: Country,
        level: Level = "ADM2",
    ) -> Found:
        """The administrative unit (a district, by default) that contains a point."""
        found = await release(country, level)
        hits = found.containing(longitude, latitude)
        if not hits:
            raise ToolError(f"({latitude}, {longitude}) is not inside any {found.level} unit of {found.country}.")
        best = hits[0]
        return Found(
            summary=f"({latitude}, {longitude}) is in {best.name} ({found.country} {found.level}).",
            country=found.country,
            level=found.level,
            id=best.id,
            name=best.name,
            area_km2=round(area_km2(best.geometry), 1),
            source=_source(found),
        )

    @server.tool(title="Boundary of a unit", annotations=OPEN_WORLD)
    async def get_boundary(
        country: Country,
        name: Annotated[str, Field(description="The unit's name (or a unique part of it) or its id.")],
        level: Level = "ADM2",
        detail_m: Annotated[
            float, Field(ge=0, le=10_000, description="Simplify to about this many metres. 0 keeps the source detail.")
        ] = 100,
    ) -> Boundary:
        """One unit's outline as GeoJSON, with its area, perimeter, bounding box and a label point."""
        found = await release(country, level)
        chosen = unit(found, name)
        geometry, used = smaller(chosen.geometry, detail_m)
        minx, miny, maxx, maxy = chosen.geometry.bounds
        area = round(area_km2(chosen.geometry), 1)
        return Boundary(
            summary=f"{chosen.name} ({found.country} {found.level}): {area:,} km2.",
            country=found.country,
            level=found.level,
            id=chosen.id,
            name=chosen.name,
            area_km2=area,
            perimeter_km=round(perimeter_km(chosen.geometry), 1),
            bbox=[round(minx, 5), round(miny, 5), round(maxx, 5), round(maxy, 5)],
            label_lon_lat=label_point(chosen.geometry),
            simplified_to_m=used,
            geometry=geometry,
            source=_source(found),
        )

    @server.tool(title="List units", annotations=OPEN_WORLD)
    async def list_units(
        country: Country,
        level: Level = "ADM2",
        contains: Annotated[str | None, Field(description="Only names containing this text.")] = None,
        limit: Annotated[int, Field(ge=1, le=5_000)] = 500,
    ) -> UnitList:
        """The units at one level of a country, A to Z, with their areas."""
        found = await release(country, level)
        wanted = (contains or "").strip().casefold()
        rows = [item for item in found.units if wanted in item.name.casefold()]
        shown = [
            UnitRow(id=item.id, name=item.name, area_km2=round(area_km2(item.geometry), 1)) for item in rows[:limit]
        ]
        return UnitList(
            summary=f"{len(rows)} {found.level} units in {found.country}"
            + (f" matching '{contains}'." if wanted else "."),
            country=found.country,
            level=found.level,
            total=len(rows),
            shown=len(shown),
            units=shown,
            source=_source(found),
        )

    @server.tool(name="area_km2", title="Area of a shape", annotations=PURE)
    def shape_area(
        geojson: Annotated[
            dict[str, Any], Field(description="A GeoJSON Polygon, MultiPolygon, Feature or collection.")
        ],
    ) -> Area:
        """Geodesic area and perimeter of a GeoJSON shape on the WGS84 ellipsoid: right at any latitude."""
        try:
            geometry = read_geojson(geojson)
        except GeometryError as error:
            raise ToolError(str(error)) from error
        area = area_km2(geometry)
        minx, miny, maxx, maxy = geometry.bounds
        return Area(
            area_km2=round(area, 4),
            area_ha=round(area * 100, 2),
            perimeter_km=round(perimeter_km(geometry), 3),
            bbox=[minx, miny, maxx, maxy],
        )

    return server


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="geo-boundaries-mcp", description="Administrative boundaries for AI tools.")
    parser.add_argument("--http", action="store_true", help="serve Streamable HTTP instead of stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)
    server = build_server()
    if args.http:
        server.run("streamable-http", host=args.host, port=args.port)
    else:
        server.run("stdio")


if __name__ == "__main__":
    main()
