"""Finding Sentinel-2 L2A scenes on Earth Search (Element 84, on AWS): a public STAC API, no account needed."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

import httpx
from shapely.geometry import shape

STAC_SEARCH = "https://earth-search.aws.element84.com/v1/search"
COLLECTION = "sentinel-2-l2a"
CLEAR_CLOUD = 20.0
BANDS = ("green", "nir", "scl")


class SceneError(ValueError):
    """No usable scene, or the catalogue could not be reached; said plainly."""


@dataclass(frozen=True)
class Scene:
    id: str
    acquired_at: str
    cloud_cover: float | None
    days_from_target: int
    epsg: int
    assets: dict[str, str]


def _epsg(properties: dict[str, Any]) -> int | None:
    if properties.get("proj:epsg") is not None:
        return int(properties["proj:epsg"])
    code = str(properties.get("proj:code") or "")
    return int(code.split(":", 1)[1]) if code.upper().startswith("EPSG:") else None


def rank(features: list[dict[str, Any]], area, target: date) -> list[Scene]:
    """Scenes whose footprint covers the whole area and that have the bands we read; clear ones (cloud <= 20%) first,
    nearest the target date; then the rest, least cloudy first."""
    scenes = []
    for item in features:
        properties = item.get("properties") or {}
        when = properties.get("datetime")
        epsg = _epsg(properties)
        footprint = item.get("geometry")
        if not when or epsg is None or not footprint or not shape(footprint).covers(area):
            continue
        assets = {name: value["href"] for name, value in (item.get("assets") or {}).items() if value.get("href")}
        if not all(band in assets for band in BANDS):
            continue
        cloud = properties.get("eo:cloud_cover")
        scenes.append(
            Scene(
                id=str(item["id"]),
                acquired_at=str(when),
                cloud_cover=None if cloud is None else float(cloud),
                days_from_target=abs((date.fromisoformat(str(when)[:10]) - target).days),
                epsg=epsg,
                assets={band: assets[band] for band in BANDS},
            )
        )

    def order(scene: Scene) -> tuple[int, float]:
        cloud = 100.0 if scene.cloud_cover is None else scene.cloud_cover
        return (0, float(scene.days_from_target)) if cloud <= CLEAR_CLOUD else (1, cloud)

    return sorted(scenes, key=order)


async def search(area, target: date, window_days: int, client: httpx.AsyncClient | None = None) -> list[Scene]:
    """Scenes covering `area` (a shapely shape in lon/lat) within `window_days` of `target`, best first."""
    west, south, east, north = area.bounds
    start, end = target - timedelta(days=window_days), target + timedelta(days=window_days)
    body = {
        "collections": [COLLECTION],
        "bbox": [west, south, east, north],
        "datetime": f"{start}T00:00:00Z/{end}T23:59:59Z",
        "limit": 100,
    }
    own = client is None
    client = client or httpx.AsyncClient(timeout=60)
    try:
        response = await client.post(STAC_SEARCH, json=body)
        response.raise_for_status()
        features = response.json().get("features") or []
    except httpx.HTTPError as error:
        raise SceneError(f"The Sentinel-2 catalogue (Earth Search) could not be reached: {error}") from error
    finally:
        if own:
            await client.aclose()
    return rank(features, area, target)
