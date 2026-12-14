"""A synthetic lake on a real UTM grid: a 1 km square outline with a 500 m square of water in its middle."""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pytest
from affine import Affine
from pyproj import Transformer
from shapely.geometry import Polygon

from water_sat_mcp.scenes import Scene
from water_sat_mcp.water import Bands

LAND = (800, 3000)  # green, nir: NDWI < 0
WATER = (2000, 500)  # NDWI > 0


@dataclass
class Lake:
    """Everything a test needs: the outline in lon/lat, the scene and its bands."""

    epsg: int
    outline: Polygon
    scene: Scene
    bands: Bands
    grid: tuple[float, float] = field(default=(0.0, 0.0))  # top-left corner of the band grid, in metres


def make_lake(
    epsg: int = 32646,
    west: float = 230_000,
    north: float = 2_636_000,
    water_cells: tuple[slice, slice] = (slice(35, 85), slice(35, 85)),
    holes_m: list[tuple[float, float, float, float]] | None = None,
    when: str = "2025-01-15T04:30:00Z",
    scene_id: str = "S2A_TEST",
) -> Lake:
    """A 1000 m square outline at (west, north) in `epsg`, on a 1200 m grid of 10 m pixels with a 100 m skirt."""
    to_lonlat = Transformer.from_crs(f"EPSG:{epsg}", "EPSG:4326", always_xy=True).transform

    def lonlat(ring):
        return [to_lonlat(x, y) for x, y in ring]

    square = [(west, north), (west + 1000, north), (west + 1000, north - 1000), (west, north - 1000)]
    holes = [[(a, b), (c, b), (c, d), (a, d)] for a, b, c, d in holes_m or []]
    outline = Polygon(lonlat(square), [lonlat(hole) for hole in holes])
    left, top = west - 100, north + 100
    size = 120
    green = np.full((size, size), LAND[0], dtype=np.uint16)
    nir = np.full((size, size), LAND[1], dtype=np.uint16)
    scl = np.full((size, size), 4, dtype=np.uint8)  # vegetation
    rows, cols = water_cells
    green[rows, cols], nir[rows, cols], scl[rows, cols] = WATER[0], WATER[1], 6
    bands = Bands(green=green, nir=nir, scl=scl, transform=Affine(10, 0, left, 0, -10, top), epsg=epsg)
    scene = Scene(
        id=scene_id,
        acquired_at=when,
        cloud_cover=3.0,
        days_from_target=0,
        epsg=epsg,
        assets={"green": "g.tif", "nir": "n.tif", "scl": "s.tif"},
    )
    return Lake(epsg=epsg, outline=outline, scene=scene, bands=bands, grid=(left, top))


@pytest.fixture
def lake() -> Lake:
    return make_lake()
