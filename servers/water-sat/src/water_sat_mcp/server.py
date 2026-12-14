"""The MCP server: find_scenes, measure_water and compare_dates for any outline on Earth.

water-sat-mcp            # stdio
water-sat-mcp --http     # Streamable HTTP at http://127.0.0.1:8000/mcp
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from dataclasses import dataclass
from datetime import date
from typing import Annotated, Any

import shapely
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field
from rasterio.errors import RasterioError
from shapely.geometry import MultiPolygon, Polygon, shape

from water_sat_mcp import __version__
from water_sat_mcp.scenes import CLEAR_CLOUD, Scene, SceneError, search
from water_sat_mcp.water import (
    METHOD,
    MeasureError,
    Measurement,
    area_ha,
    compare,
    measure,
    read_bands,
)

MAX_AREA_KM2 = 400  # the outline's bounding box: about 4 million pixels, a few MB per band
MAX_TRIES = 4
READS = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True)

INSTRUCTIONS = """\
Measures open water inside an outline (a lake, reservoir, wetland or river reach) from Sentinel-2 satellite images, and
compares two dates honestly. Outlines are GeoJSON Polygon or MultiPolygon in [longitude, latitude]; a boundaries
server's get_boundary output works as is. Dates are YYYY-MM-DD; each tool looks within window_days of the date.
A change smaller than its uncertainty is noise, not a change. Compare the same season of different years: water
follows the rains. Show the credit with any result."""

Outline = Annotated[dict[str, Any], Field(description="GeoJSON Polygon/MultiPolygon (or a Feature) in [lon, lat].")]
Window = Annotated[int, Field(ge=1, le=90, description="Look this many days either side of the date.")]


class SceneOut(BaseModel):
    id: str
    acquired_at: str
    cloud_cover: float | None
    days_from_target: int
    utm_epsg: int


class SceneList(BaseModel):
    summary: str
    count: int
    scenes: list[SceneOut]


class WaterOut(BaseModel):
    summary: str
    date: str = Field(description="When the image was taken (UTC).")
    scene: SceneOut
    water_ha: float
    uncertainty_ha: float = Field(description="Half a pixel per shore pixel: the honest error bar.")
    outline_ha: float
    valid_percent: float = Field(description="Share of the outline's pixels not hidden by cloud, shadow or no data.")
    quality: str = Field(description="suitable (>= 90% usable), limited, or unavailable (< 60%).")
    scl_water_ha: float = Field(description="Water by the scene's own classification: a second opinion.")
    agreement: float
    scenes_tried: int
    method: str = METHOD
    credit: str


class ChangeOut(BaseModel):
    summary: str
    earlier: WaterOut
    later: WaterOut
    change_ha: float = Field(description="Later minus earlier. Negative means water was lost.")
    change_percent: float | None
    uncertainty_ha: float
    verdict: str = Field(description="increase, decrease, within_uncertainty or not_reliable")
    reliable: bool
    season_gap_days: int
    warnings: list[str]
    credit: str


def read_outline(value: dict[str, Any]) -> Polygon | MultiPolygon:
    if not isinstance(value, dict):
        raise ToolError("Send the outline as a GeoJSON object.")
    if value.get("type") == "Feature":
        value = value.get("geometry") or {}
    try:
        outline = shape(value)
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise ToolError(f"The outline could not be read as GeoJSON: {error}") from error
    if not isinstance(outline, (Polygon, MultiPolygon)) or outline.is_empty:
        raise ToolError("The outline must be a Polygon or MultiPolygon.")
    if not outline.is_valid:
        outline = shapely.make_valid(outline)
        parts = [p for p in getattr(outline, "geoms", [outline]) if isinstance(p, (Polygon, MultiPolygon))]
        outline = shapely.union_all(parts)
    west, south, east, north = outline.bounds
    if west < -180 or east > 180 or south < -90 or north > 90:
        raise ToolError("Coordinates must be [longitude, latitude] in degrees.")
    box = shapely.box(west, south, east, north)
    if area_ha(box) / 100 > MAX_AREA_KM2:
        raise ToolError(f"The outline spans more than {MAX_AREA_KM2} km2; measure a smaller area.")
    return outline


def read_date(value: str, what: str) -> date:
    try:
        return date.fromisoformat((value or "").strip()[:10])
    except ValueError as error:
        raise ToolError(f"The {what} must be a date like 2025-01-15.") from error


def credit(year: str) -> str:
    return f"Contains modified Copernicus Sentinel data {year}, via Earth Search (Element 84) on AWS."


def scene_out(scene: Scene) -> SceneOut:
    return SceneOut(
        id=scene.id,
        acquired_at=scene.acquired_at,
        cloud_cover=scene.cloud_cover,
        days_from_target=scene.days_from_target,
        utm_epsg=scene.epsg,
    )


@dataclass(frozen=True)
class Found:
    measurement: Measurement
    scene: Scene
    tries: int


def water_out(found: Found, outline_ha: float) -> WaterOut:
    result = found.measurement
    water = round(result.water_area_m2 / 10_000, 2)
    error = round(result.uncertainty_m2 / 10_000, 2)
    return WaterOut(
        summary=(
            f"{water} ± {error} ha of open water on {result.acquired_at[:10]} "
            f"({result.valid_percent}% of the outline clear, quality {result.quality})."
        ),
        date=result.acquired_at,
        scene=scene_out(found.scene),
        water_ha=water,
        uncertainty_ha=error,
        outline_ha=round(outline_ha, 2),
        valid_percent=result.valid_percent,
        quality=result.quality,
        scl_water_ha=round(result.scl_water_area_m2 / 10_000, 2),
        agreement=result.agreement,
        scenes_tried=found.tries,
        credit=credit(result.acquired_at[:4]),
    )


class Satellite:
    """What the tools call: searching and reading. Tests replace it with fakes."""

    async def scenes(self, outline, target: date, window_days: int) -> list[Scene]:
        return await search(outline, target, window_days)

    async def measure(self, scene: Scene, outline) -> Measurement:
        bands = await asyncio.to_thread(read_bands, scene, outline)
        return measure(scene, bands, outline)


def build_server(satellite: Satellite | None = None) -> MCPServer:
    sat = satellite or Satellite()
    server = MCPServer(
        name="water-sat",
        title="Water from satellite",
        description="Open water inside any outline from Sentinel-2, and honest comparisons between dates.",
        instructions=INSTRUCTIONS,
        version=__version__,
    )

    async def scenes(outline, target: date, window_days: int) -> list[Scene]:
        try:
            return await sat.scenes(outline, target, window_days)
        except SceneError as error:
            raise ToolError(str(error)) from error

    async def best(outline, target: date, window_days: int, scene_id: str | None = None) -> Found:
        """The first usable measurement among the best few scenes; a cloudy one only when nothing better is there."""
        found = await scenes(outline, target, window_days)
        if scene_id:
            found = [scene for scene in found if scene.id == scene_id]
        if not found:
            raise ToolError(
                f"No Sentinel-2 image covers the whole outline within {window_days} days of {target}. "
                "Widen window_days, or check the outline is [longitude, latitude]."
            )
        fallback: Found | None = None
        failure: Exception | None = None
        for tries, scene in enumerate(found[:MAX_TRIES], start=1):
            try:
                result = await sat.measure(scene, outline)
            except MeasureError as error:
                raise ToolError(str(error)) from error
            except (OSError, RasterioError) as error:  # a read that failed over the network: try the next scene
                failure = error
                continue
            if result.quality != "unavailable":
                return Found(result, scene, tries)
            fallback = fallback or Found(result, scene, tries)
        if fallback:
            return fallback
        raise ToolError(f"The images near {target} could not be read ({failure}). Try again later.")

    @server.tool(title="Find Sentinel-2 images", annotations=READS)
    async def find_scenes(
        outline: Outline,
        date: Annotated[str, Field(description="YYYY-MM-DD")],
        window_days: Window = 15,
        limit: Annotated[int, Field(ge=1, le=50)] = 10,
    ) -> SceneList:
        """Sentinel-2 images covering the whole outline near a date: clear ones (<= 20% cloud), nearest first."""
        target = read_date(date, "date")
        found = await scenes(read_outline(outline), target, window_days)
        shown = [scene_out(scene) for scene in found[:limit]]
        clear = sum(1 for scene in found if scene.cloud_cover is not None and scene.cloud_cover <= CLEAR_CLOUD)
        return SceneList(
            summary=f"{len(found)} images within {window_days} days of {target}, {clear} of them clear.",
            count=len(shown),
            scenes=shown,
        )

    @server.tool(title="Measure open water", annotations=READS)
    async def measure_water(
        outline: Outline,
        date: Annotated[str, Field(description="YYYY-MM-DD")],
        window_days: Window = 15,
        scene_id: Annotated[str | None, Field(description="Measure this image from find_scenes instead.")] = None,
    ) -> WaterOut:
        """Open water inside the outline on the clearest image near a date, with its uncertainty and image quality."""
        area = read_outline(outline)
        return water_out(await best(area, read_date(date, "date"), window_days, scene_id), area_ha(area))

    @server.tool(title="Compare two dates", annotations=READS)
    async def compare_dates(
        outline: Outline,
        earlier_date: Annotated[str, Field(description="YYYY-MM-DD")],
        later_date: Annotated[str, Field(description="YYYY-MM-DD")],
        window_days: Window = 15,
    ) -> ChangeOut:
        """How open water changed between two dates, with a verdict that never reports noise as change."""
        area = read_outline(outline)
        first, second = read_date(earlier_date, "earlier date"), read_date(later_date, "later date")
        if second <= first:
            raise ToolError("later_date must come after earlier_date.")
        outline_ha = area_ha(area)
        before = await best(area, first, window_days)
        after = await best(area, second, window_days)
        result = compare(before.measurement, after.measurement, outline_ha)
        change = round(result.delta_m2 / 10_000, 2)
        error = round(result.uncertainty_m2 / 10_000, 2)
        words = {
            "increase": "grew",
            "decrease": "shrank",
            "within_uncertainty": "did not change beyond the measurement's uncertainty",
            "not_reliable": "cannot be compared reliably",
        }[result.verdict]
        earlier, later = water_out(before, outline_ha), water_out(after, outline_ha)
        return ChangeOut(
            summary=f"Open water {words}: {change:+} ± {error} ha from {earlier.date[:10]} to {later.date[:10]}.",
            earlier=earlier,
            later=later,
            change_ha=change,
            change_percent=result.percent,
            uncertainty_ha=error,
            verdict=result.verdict,
            reliable=result.reliable,
            season_gap_days=result.season_gap_days,
            warnings=result.warnings,
            credit=credit("-".join(sorted({earlier.date[:4], later.date[:4]}))),
        )

    return server


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="water-sat-mcp", description="Open water from Sentinel-2 for AI tools.")
    parser.add_argument("--http", action="store_true", help="serve Streamable HTTP instead of stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)
    for noisy in ("httpx", "rasterio"):  # one line per request or file read is noise in a client's log
        logging.getLogger(noisy).setLevel(logging.WARNING)
    server = build_server()
    if args.http:
        server.run("streamable-http", host=args.host, port=args.port)
    else:
        server.run("stdio")


if __name__ == "__main__":
    main()
