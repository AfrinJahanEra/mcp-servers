"""Against the real geoBoundaries service: run with GEO_BOUNDARIES_LIVE=1 (needs the internet)."""

import os

import pytest

from geo_boundaries_mcp.source import GeoBoundaries

pytestmark = pytest.mark.skipif(not os.environ.get("GEO_BOUNDARIES_LIVE"), reason="set GEO_BOUNDARIES_LIVE=1")


async def test_dhaka_is_in_dhaka_district(tmp_path):
    release = await GeoBoundaries(cache_dir=tmp_path).release("BGD", "ADM2")
    assert len(release.units) == 64
    assert [unit.name for unit in release.containing(90.4125, 23.8103)] == ["Dhaka"]
    assert "geoBoundaries" in release.credit
