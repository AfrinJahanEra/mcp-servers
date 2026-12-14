"""Shapes: reading GeoJSON, geodesic area on the WGS84 ellipsoid, and smaller copies to send back."""

from __future__ import annotations

from typing import Any

import shapely
from pyproj import Geod
from shapely.geometry import MultiPolygon, Polygon, mapping, shape

GEOD = Geod(ellps="WGS84")
METRES_PER_DEGREE = 111_320
MAX_POINTS = 20_000


class GeometryError(ValueError):
    """A shape that cannot be read or used, said plainly."""


def read_geojson(value: dict[str, Any]) -> Polygon | MultiPolygon:
    """A Polygon or MultiPolygon from a GeoJSON geometry, Feature or FeatureCollection (polygons are merged)."""
    if not isinstance(value, dict) or "type" not in value:
        raise GeometryError("Send GeoJSON: an object with a 'type'.")
    kind = value["type"]
    if kind == "FeatureCollection":
        parts = [read_geojson(feature) for feature in value.get("features") or []]
        if not parts:
            raise GeometryError("The FeatureCollection has no features.")
        geometry = shapely.union_all(parts)
    elif kind == "Feature":
        if not value.get("geometry"):
            raise GeometryError("The Feature has no geometry.")
        return read_geojson(value["geometry"])
    else:
        try:
            geometry = shape(value)
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise GeometryError(f"That {kind} could not be read: {error}") from error
    if not geometry.is_valid:
        geometry = shapely.make_valid(geometry)
    polygons = [part for part in getattr(geometry, "geoms", [geometry]) if isinstance(part, (Polygon, MultiPolygon))]
    if not polygons:
        raise GeometryError("Area needs a Polygon or MultiPolygon; points and lines have none.")
    geometry = shapely.union_all(polygons)
    minx, miny, maxx, maxy = geometry.bounds
    if minx < -180 or maxx > 180 or miny < -90 or maxy > 90:
        raise GeometryError("Coordinates must be [longitude, latitude] in degrees (WGS84).")
    return geometry


def area_km2(geometry) -> float:
    area, _ = GEOD.geometry_area_perimeter(geometry)
    return abs(area) / 1e6


def perimeter_km(geometry) -> float:
    _, perimeter = GEOD.geometry_area_perimeter(geometry)
    return perimeter / 1000


def label_point(geometry) -> list[float]:
    """A point always inside the shape (a centroid can fall outside a curved one), as [lon, lat]."""
    parts = list(getattr(geometry, "geoms", [geometry]))
    largest = max(parts, key=lambda part: part.area)
    point = largest.representative_point()
    return [round(point.x, 5), round(point.y, 5)]


def _points(geometry) -> int:
    return shapely.get_num_coordinates(geometry)


def smaller(geometry, tolerance_m: float, digits: int = 5) -> tuple[dict[str, Any], float]:
    """A simplified copy for sending: shared borders stay where they are, coordinates are rounded (5 digits is about
    1 m). The tolerance is raised until the shape has at most MAX_POINTS points; the one used is returned."""
    tolerance = max(tolerance_m, 0.0)
    while True:
        simple = (
            shapely.simplify(geometry, tolerance / METRES_PER_DEGREE, preserve_topology=True) if tolerance else geometry
        )
        if _points(simple) <= MAX_POINTS:
            break
        tolerance = max(tolerance * 2, 50.0)
    rounded = shapely.set_precision(simple, 10**-digits)
    if rounded.is_empty:
        rounded = simple
    return mapping(rounded), tolerance
