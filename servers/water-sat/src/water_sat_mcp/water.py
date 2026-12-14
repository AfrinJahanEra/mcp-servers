"""Open water inside an outline, from one Sentinel-2 L2A scene, and a careful comparison of two measurements.

Method (from TerraLink, where it is checked against the browser version):
- NDWI = (Green - NIR) / (Green + NIR), bands B03 and B08 at 10 m; a pixel is water when NDWI > 0.
- The study area is the outline plus a 10 m margin, in the scene's own UTM zone (from its metadata, so it is right in
  both hemispheres), minus any islands (holes).
- Pixels flagged by the scene classification (SCL) as no data, saturated, cloud shadow, cloud, cirrus or snow are left
  out. Under 90 % usable pixels the scene is "limited"; under 60 % "unavailable".
- Uncertainty is half a pixel for every water pixel on the shore: the edge is where 10 m pixels mix water and land.
- The SCL's own water class is a second opinion: when the two disagree by more than 25 % the quality drops to limited.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

import numpy as np
import shapely
from pyproj import Geod, Transformer
from shapely import union_all
from shapely.geometry import MultiPolygon, Polygon, mapping

from water_sat_mcp.scenes import Scene

PIXEL_M = 10.0
PIXEL_AREA_M2 = 100.0
MARGIN_M = 10.0
REFLECTANCE_SCALE = 0.0001
INVALID_SCL = np.array([0, 1, 3, 8, 9, 10, 11], dtype=np.uint8)
SCL_WATER = 6
SUITABLE = 90.0
LIMITED = 60.0
MIN_RELIABLE_HA = 1.0
MAX_SEASON_GAP_DAYS = 45
METHOD = "NDWI > 0 from Sentinel-2 L2A B03 and B08 at 10 m, cloud and shadow removed with the SCL band"

GEOD = Geod(ellps="WGS84")


class MeasureError(ValueError):
    """A scene or outline that cannot be measured, said plainly."""


@dataclass
class Bands:
    green: np.ndarray
    nir: np.ndarray
    scl: np.ndarray  # on the same 10 m grid
    transform: Any  # affine transform of the window, in the scene's CRS
    epsg: int


@dataclass(frozen=True)
class Measurement:
    scene_id: str
    acquired_at: str
    cloud_cover: float | None
    water_area_m2: float
    uncertainty_m2: float
    valid_percent: float
    quality: str  # suitable, limited or unavailable
    scl_water_area_m2: float
    agreement: float
    reflectance_offset: float


@dataclass(frozen=True)
class Comparison:
    delta_m2: float
    percent: float | None
    uncertainty_m2: float
    verdict: str  # increase, decrease, within_uncertainty or not_reliable
    reliable: bool
    season_gap_days: int
    warnings: list[str]


def area_ha(outline) -> float:
    area, _ = GEOD.geometry_area_perimeter(outline)
    return abs(area) / 10_000


def quality_for(valid_percent: float) -> str:
    return "suitable" if valid_percent >= SUITABLE else "limited" if valid_percent >= LIMITED else "unavailable"


def reflectance_offset(nir: np.ndarray) -> float:
    """Scenes processed since January 2022 (baseline 04.00) carry +1000 in their numbers; older ones do not. The
    darkest real pixels tell which: they sit near 1000 or above with the offset, near 0 without."""
    positive = np.sort(np.asarray(nir).ravel()[::5])
    positive = positive[positive > 0]
    if positive.size == 0:
        return 0.0
    return -0.1 if positive[int(positive.size * 0.01)] >= 1000 else 0.0


def study_area(outline: Polygon | MultiPolygon, epsg: int) -> Polygon | MultiPolygon:
    """The outline in the scene's UTM metres, its outer edge widened by MARGIN_M, islands kept out."""
    to_utm = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg}", always_xy=True)
    projected = shapely.transform(outline, lambda xy: np.column_stack(to_utm.transform(xy[:, 0], xy[:, 1])))
    parts = list(getattr(projected, "geoms", [projected]))
    widened = union_all([Polygon(part.exterior).buffer(MARGIN_M) for part in parts])
    holes = [Polygon(ring) for part in parts for ring in part.interiors]
    return widened.difference(union_all(holes)) if holes else widened


def classify(bands: Bands, study) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(in_study, valid, water) masks on the band grid."""
    from rasterio.features import geometry_mask

    height, width = bands.green.shape
    in_study = geometry_mask([mapping(study)], out_shape=(height, width), transform=bands.transform, invert=True)
    green = bands.green.astype(np.float64)
    nir = bands.nir.astype(np.float64)
    invalid = (green == 0) | (nir == 0) | np.isin(bands.scl, INVALID_SCL)
    valid = in_study & ~invalid
    offset = reflectance_offset(bands.nir)
    green_r = green * REFLECTANCE_SCALE + offset
    nir_r = nir * REFLECTANCE_SCALE + offset
    total = green_r + nir_r
    ndwi = np.where(total == 0, -1.0, (green_r - nir_r) / np.where(total == 0, 1.0, total))
    return in_study, valid, valid & (ndwi > 0)


def measure(scene: Scene, bands: Bands, outline) -> Measurement:
    study = study_area(outline, bands.epsg)
    in_study, valid, water = classify(bands, study)
    study_pixels = int(in_study.sum())
    if study_pixels == 0:
        raise MeasureError("No 10 m pixel of the image falls inside the outline.")
    land = valid & ~water
    padded = np.pad(land, 1)
    touches_land = padded[1:-1, :-2] | padded[1:-1, 2:] | padded[:-2, 1:-1] | padded[2:, 1:-1]
    edge = int((water & touches_land).sum())
    valid_percent = round(float(valid.sum()) / study_pixels * 100, 1)
    water_pixels = int(water.sum())
    scl_water = int((valid & (bands.scl == SCL_WATER)).sum())
    larger = max(water_pixels, scl_water)
    agreement = round(min(water_pixels, scl_water) / larger, 2) if larger else 1.0
    quality = quality_for(valid_percent)
    if quality == "suitable" and agreement < 0.75:
        quality = "limited"
    return Measurement(
        scene_id=scene.id,
        acquired_at=scene.acquired_at,
        cloud_cover=scene.cloud_cover,
        water_area_m2=water_pixels * PIXEL_AREA_M2,
        uncertainty_m2=round(edge * PIXEL_AREA_M2 * 0.5),
        valid_percent=valid_percent,
        quality=quality,
        scl_water_area_m2=scl_water * PIXEL_AREA_M2,
        agreement=agreement,
        reflectance_offset=reflectance_offset(bands.nir),
    )


def read_bands(scene: Scene, outline) -> Bands:
    """Reads only the window around the outline from the scene's cloud-optimised GeoTIFFs (a few hundred kB)."""
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.windows import Window, from_bounds
    from rasterio.windows import bounds as window_bounds
    from rasterio.windows import transform as window_transform

    minx, miny, maxx, maxy = study_area(outline, scene.epsg).bounds
    pad = 2 * PIXEL_M
    with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", AWS_NO_SIGN_REQUEST="YES"):
        with rasterio.open(scene.assets["green"]) as green_ds:
            window = from_bounds(minx - pad, miny - pad, maxx + pad, maxy + pad, green_ds.transform)
            window = window.round_offsets().round_lengths().intersection(Window(0, 0, green_ds.width, green_ds.height))
            if window.width < 1 or window.height < 1:
                raise MeasureError(f"Scene {scene.id} does not cover the outline.")
            grid = window_transform(window, green_ds.transform)
            green = green_ds.read(1, window=window)
            bounds = window_bounds(window, green_ds.transform)
        with rasterio.open(scene.assets["nir"]) as nir_ds:
            nir = nir_ds.read(1, window=from_bounds(*bounds, nir_ds.transform), out_shape=green.shape)
        with rasterio.open(scene.assets["scl"]) as scl_ds:
            scl = scl_ds.read(
                1, window=from_bounds(*bounds, scl_ds.transform), out_shape=green.shape, resampling=Resampling.nearest
            )
    return Bands(green=green, nir=nir, scl=scl.astype(np.uint8), transform=grid, epsg=scene.epsg)


def season_gap(a: str | date | datetime, b: str | date | datetime) -> int:
    """Days apart on the calendar, ignoring the year (0 to 182): 10 Jan and 20 Jan the next year are 10 days apart."""

    def day(value) -> int:  # day of a common (non-leap) year, so 31 December is always day 365
        value = value if isinstance(value, date) else date.fromisoformat(str(value)[:10])
        return date(2001, value.month, min(value.day, 28) if value.month == 2 else value.day).timetuple().tm_yday

    gap = abs(day(a) - day(b))
    return min(gap, 365 - gap)


def compare(earlier: Measurement, later: Measurement, outline_ha: float) -> Comparison:
    """Later minus earlier, with a verdict that never calls noise a change."""
    too_small = outline_ha < MIN_RELIABLE_HA
    usable = earlier.quality != "unavailable" and later.quality != "unavailable"
    delta = later.water_area_m2 - earlier.water_area_m2
    uncertainty = round(math.hypot(earlier.uncertainty_m2, later.uncertainty_m2))
    percent = round(delta / earlier.water_area_m2 * 100, 2) if earlier.water_area_m2 > 0 else None
    gap = season_gap(earlier.acquired_at, later.acquired_at)
    warnings = []
    if too_small:
        warnings.append("The outline is under one hectare, so only a few 10 m pixels fall inside it.")
    if gap > MAX_SEASON_GAP_DAYS:
        warnings.append(
            f"The two dates are {gap} days apart in the seasonal cycle; water levels change with the seasons, "
            "so this is not a like-for-like comparison. Compare the same time of year."
        )
    if "limited" in (earlier.quality, later.quality):
        warnings.append(
            "At least one image is of limited quality (cloud, missing data, or the two estimates disagree)."
        )
    if not usable:
        warnings.append("At least one image is mostly cloud or missing data.")
    if not usable or too_small:
        verdict = "not_reliable"
    elif abs(delta) <= uncertainty:
        verdict = "within_uncertainty"
    else:
        verdict = "decrease" if delta < 0 else "increase"
    reliable = (
        verdict != "not_reliable" and earlier.quality == later.quality == "suitable" and gap <= MAX_SEASON_GAP_DAYS
    )
    return Comparison(delta, percent, uncertainty, verdict, reliable, gap, warnings)
