"""geoBoundaries (https://www.geoboundaries.org): open administrative boundaries for every country, with a licence and
source for each. Releases are downloaded once and kept on disk; the parsed shapes stay in memory.

The licence differs by country (CC BY 4.0, CC BY 3.0 IGO, ODbL, ...), so every answer carries the credit of the release
it came from. Show it wherever the boundaries are shown.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import shapely
from shapely.geometry import shape
from shapely.strtree import STRtree

API = "https://www.geoboundaries.org/api/current/gbOpen/{iso3}/{level}/"
LEVELS = ("ADM0", "ADM1", "ADM2", "ADM3", "ADM4", "ADM5")
CACHE_DAYS = 30
MAX_DOWNLOAD_BYTES = 200_000_000
ISO3 = re.compile(r"^[A-Za-z]{3}$")


class BoundaryError(ValueError):
    """A request geoBoundaries cannot answer, said plainly."""


@dataclass
class Unit:
    id: str
    name: str
    iso: str
    geometry: Any


@dataclass
class Release:
    country: str
    level: str
    meta: dict[str, Any]
    units: list[Unit]
    _tree: STRtree | None = field(default=None, repr=False)

    @property
    def credit(self) -> str:
        source = self.meta.get("boundarySource") or "the national source"
        licence = self.meta.get("boundaryLicense") or "see the licence link"
        release = self.meta.get("boundaryID") or f"{self.country}-{self.level}"
        return f"Boundaries: geoBoundaries {release}, from {source} ({licence})"

    @property
    def licence_url(self) -> str | None:
        return self.meta.get("licenseSource") or None

    def containing(self, lon: float, lat: float) -> list[Unit]:
        if self._tree is None:
            self._tree = STRtree([unit.geometry for unit in self.units])
        point = shapely.Point(lon, lat)
        return [self.units[i] for i in self._tree.query(point, predicate="intersects")]


def default_cache() -> Path:
    configured = os.environ.get("GEO_BOUNDARIES_CACHE")
    if configured:
        return Path(configured)
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"
    return Path(base) / "geo-boundaries-mcp"


def check_request(country: str, level: str) -> tuple[str, str]:
    iso3 = (country or "").strip().upper()
    if not ISO3.match(iso3):
        raise BoundaryError("Give the country as its ISO 3166-1 alpha-3 code, e.g. BGD, IND, KEN or BRA.")
    level = (level or "").strip().upper()
    if level not in LEVELS:
        raise BoundaryError(
            "level must be ADM0 (country), ADM1 (e.g. division or state), ADM2 (e.g. district) ... ADM5."
        )
    return iso3, level


class GeoBoundaries:
    def __init__(self, cache_dir: Path | None = None, client: httpx.AsyncClient | None = None):
        self.cache_dir = cache_dir or default_cache()
        self._client = client
        self._releases: dict[tuple[str, str], Release] = {}
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}

    async def _get(self, url: str) -> bytes:
        client = self._client or httpx.AsyncClient(timeout=120, follow_redirects=True)
        try:
            async with client.stream("GET", url) as response:
                if response.status_code == 404:
                    raise BoundaryError("geoBoundaries has no such country and level. Try a lower ADM level.")
                response.raise_for_status()
                chunks, size = [], 0
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > MAX_DOWNLOAD_BYTES:
                        raise BoundaryError("That boundary file is too large to load.")
                    chunks.append(chunk)
                return b"".join(chunks)
        except httpx.HTTPError as error:
            raise BoundaryError(f"geoBoundaries could not be reached: {error}") from error
        finally:
            if self._client is None:
                await client.aclose()

    def _cached(self, path: Path) -> bytes | None:
        if path.exists() and time.time() - path.stat().st_mtime < CACHE_DAYS * 86_400:
            return path.read_bytes()
        return None

    def _keep(self, path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".part")
        temporary.write_bytes(data)
        temporary.replace(path)

    async def release(self, country: str, level: str) -> Release:
        key = check_request(country, level)
        if key in self._releases:
            return self._releases[key]
        async with self._locks.setdefault(key, asyncio.Lock()):
            if key in self._releases:
                return self._releases[key]
            iso3, level = key
            folder = self.cache_dir / iso3 / level
            meta_bytes = self._cached(folder / "meta.json") or await self._get(API.format(iso3=iso3, level=level))
            meta = json.loads(meta_bytes)
            if isinstance(meta, list):  # the API answers a list for some requests
                meta = meta[0] if meta else {}
            url = meta.get("simplifiedGeometryGeoJSON") or meta.get("gjDownloadURL")
            if not url:
                raise BoundaryError("geoBoundaries gave no download for that country and level.")
            shapes_bytes = self._cached(folder / "shapes.geojson") or await self._get(url)
            features = json.loads(shapes_bytes).get("features") or []
            units = []
            for feature in features:
                properties = feature.get("properties") or {}
                geometry = shape(feature["geometry"])
                if not geometry.is_valid:
                    geometry = shapely.make_valid(geometry)
                units.append(
                    Unit(
                        id=str(properties.get("shapeID") or properties.get("shapeName")),
                        name=str(properties.get("shapeName") or "").strip(),
                        iso=str(properties.get("shapeISO") or ""),
                        geometry=geometry,
                    )
                )
            if not units:
                raise BoundaryError("That release has no shapes.")
            self._keep(folder / "meta.json", meta_bytes)
            self._keep(folder / "shapes.geojson", shapes_bytes)
            release = Release(country=iso3, level=level, meta=meta, units=sorted(units, key=lambda unit: unit.name))
            self._releases[key] = release
            return release


def find_unit(release: Release, name: str) -> Unit:
    """By id, exact name, or a unique part of the name (case and spacing ignored). Never a guess."""
    wanted = re.sub(r"\s+", " ", (name or "")).strip().casefold()
    if not wanted:
        raise BoundaryError("Say which unit: its name or id.")
    for unit in release.units:
        if unit.id.casefold() == wanted or unit.iso.casefold() == wanted:
            return unit
    exact = [unit for unit in release.units if unit.name.casefold() == wanted]
    matches = exact or [unit for unit in release.units if wanted in unit.name.casefold()]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise BoundaryError(f"No {release.level} unit of {release.country} is called '{name}'. See list_units.")
    names = ", ".join(unit.name for unit in matches[:10])
    raise BoundaryError(f"'{name}' matches more than one unit: {names}. Use the full name or the id.")
