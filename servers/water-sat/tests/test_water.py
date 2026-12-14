import numpy as np
import pytest

from tests.conftest import make_lake
from water_sat_mcp.water import (
    MeasureError,
    Measurement,
    area_ha,
    compare,
    measure,
    quality_for,
    reflectance_offset,
    season_gap,
)

WATER_M2 = 50 * 50 * 100  # the 500 m square of water
SHORE_PIXELS = 4 * 50 - 4


def test_measures_the_water_inside_the_outline(lake):
    result = measure(lake.scene, lake.bands, lake.outline)
    assert result.water_area_m2 == WATER_M2
    assert result.uncertainty_m2 == SHORE_PIXELS * 50
    assert result.valid_percent == 100.0
    assert result.quality == "suitable"
    assert result.scl_water_area_m2 == WATER_M2
    assert result.agreement == 1.0
    assert result.reflectance_offset == 0.0


def test_the_outline_area_is_geodesic(lake):
    assert area_ha(lake.outline) == pytest.approx(100, rel=0.002)  # 1 km2 in UTM, within the zone's scale error


def test_works_in_the_southern_hemisphere():
    south = make_lake(epsg=32723, west=330_000, north=7_400_000)
    assert measure(south.scene, south.bands, south.outline).water_area_m2 == WATER_M2


def test_water_outside_the_outline_does_not_count():
    outside = make_lake(water_cells=(slice(0, 5), slice(0, 120)))  # the top 50 m of the grid, beyond the margin
    assert measure(outside.scene, outside.bands, outside.outline).water_area_m2 == 0


def test_islands_are_left_out():
    west, north = 230_000, 2_636_000
    island = (west + 400, north - 400, west + 600, north - 600)  # 200 m square in the middle of the water
    with_island = make_lake(holes_m=[island])
    result = measure(with_island.scene, with_island.bands, with_island.outline)
    assert result.water_area_m2 == WATER_M2 - 20 * 20 * 100


def test_clouds_lower_the_quality(lake):
    lake.bands.scl[10:60, :] = 9  # high-probability cloud over the northern part
    result = measure(lake.scene, lake.bands, lake.outline)
    assert result.valid_percent < 60
    assert result.quality == "unavailable"


def test_disagreement_with_the_scene_classification_lowers_the_quality(lake):
    lake.bands.scl[lake.bands.scl == 6] = 5  # the SCL calls the water bare soil
    assert measure(lake.scene, lake.bands, lake.outline).quality == "limited"


def test_an_outline_off_the_image_is_refused(lake):
    elsewhere = make_lake(west=250_000)  # 20 km east of the band grid
    with pytest.raises(MeasureError, match="No 10 m pixel"):
        measure(lake.scene, lake.bands, elsewhere.outline)


def test_reflectance_offset_follows_the_processing_baseline():
    assert reflectance_offset(np.array([1200, 1500, 3000])) == -0.1
    assert reflectance_offset(np.array([200, 1500, 3000])) == 0.0
    assert reflectance_offset(np.array([0, 0])) == 0.0


def test_quality_thresholds():
    assert [quality_for(v) for v in (95, 90, 75, 60, 59.9)] == [
        "suitable",
        "suitable",
        "limited",
        "limited",
        "unavailable",
    ]


def test_season_gap_ignores_the_year():
    assert season_gap("2024-01-10", "2025-01-20") == 10
    assert season_gap("2024-12-31", "2025-01-01") == 1
    assert season_gap("2024-01-15", "2024-07-15") > 45


def reading(water_m2: float, error_m2: float = 5_000, when: str = "2024-01-15", quality: str = "suitable"):
    return Measurement(
        scene_id="S2",
        acquired_at=when,
        cloud_cover=1.0,
        water_area_m2=water_m2,
        uncertainty_m2=error_m2,
        valid_percent=99.0,
        quality=quality,
        scl_water_area_m2=water_m2,
        agreement=1.0,
        reflectance_offset=0.0,
    )


def test_a_real_loss_is_a_decrease():
    result = compare(reading(400_000), reading(370_000, when="2025-01-20"), outline_ha=50)
    assert result.verdict == "decrease"
    assert result.reliable
    assert result.delta_m2 == -30_000
    assert result.percent == -7.5
    assert result.warnings == []


def test_a_gain_is_an_increase():
    assert compare(reading(400_000), reading(420_000, when="2025-01-10"), 50).verdict == "increase"


def test_noise_is_not_change():
    result = compare(reading(400_000), reading(404_000, when="2025-01-15"), 50)
    assert result.verdict == "within_uncertainty"
    assert result.uncertainty_m2 == round((5_000**2 * 2) ** 0.5)


def test_a_cloudy_image_is_not_reliable():
    result = compare(reading(400_000), reading(100_000, quality="unavailable"), 50)
    assert result.verdict == "not_reliable"
    assert not result.reliable


def test_a_tiny_outline_is_not_reliable():
    assert compare(reading(4_000), reading(1_000), outline_ha=0.6).verdict == "not_reliable"


def test_different_seasons_are_flagged():
    result = compare(reading(400_000, when="2024-01-15"), reading(300_000, when="2024-08-15"), 50)
    assert result.verdict == "decrease"
    assert not result.reliable
    assert any("seasonal" in warning for warning in result.warnings)


def test_no_water_before_gives_no_percent():
    assert compare(reading(0, error_m2=0), reading(20_000), 50).percent is None
