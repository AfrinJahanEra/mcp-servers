# water-sat-mcp

An MCP server that measures open water inside any outline (a lake, reservoir, wetland or stretch of river) from
Sentinel-2 satellite images, and compares two dates without calling noise a change. It reads public images from
[Earth Search](https://earth-search.aws.element84.com/v1) on AWS: no account or key is needed. Every answer carries
its uncertainty, the image's quality and the Copernicus credit.

## Tools

| Tool | What it does |
|---|---|
| `find_scenes` | Sentinel-2 images that cover the whole outline within `window_days` of a date: clear ones (≤ 20 % cloud), nearest the date first, then the rest, least cloudy first |
| `measure_water` | Open water in hectares on the best image near a date, with its uncertainty, the share of the outline not hidden by cloud, a quality grade and a second opinion from the image's own classification. `scene_id` measures a chosen image instead |
| `compare_dates` | Both measurements, the change, its combined uncertainty and a verdict: `increase`, `decrease`, `within_uncertainty` or `not_reliable`, with warnings when the dates are in different seasons or an image is cloudy |

Outlines are GeoJSON `Polygon` or `MultiPolygon` (or a `Feature`) in **[longitude, latitude]**. The `get_boundary`
output of [geo-boundaries-mcp](../boundaries) works as is. Dates are `YYYY-MM-DD`. Outlines whose bounding box is over
400 km² are refused, because the server reads every pixel inside it.

## Install and run

```bash
pip install ./servers/water-sat
water-sat-mcp                      # stdio
water-sat-mcp --http               # Streamable HTTP at http://127.0.0.1:8000/mcp
claude mcp add water-sat -- water-sat-mcp
```

A measurement reads only the window around the outline from each band's cloud-optimised GeoTIFF, which is a few
hundred kB for a lake. It takes a few seconds.

## Method

- **Water**: NDWI = (Green − NIR) / (Green + NIR) from bands B03 and B08 at 10 m. A pixel is water when NDWI > 0.
  Images processed since January 2022 carry an offset of +1000 in their values; the server detects and removes it.
- **Area**: the outline plus a 10 m margin, in the image's own UTM zone (from its metadata, so it is right in both
  hemispheres and on zone edges), minus islands (holes in the outline).
- **Cloud**: pixels the scene classification (SCL) marks as no data, saturated, cloud shadow, cloud, cirrus or snow
  are left out. With 90 % or more of the outline usable the image is `suitable`; from 60 % it is `limited`; below that
  `unavailable`. If the best image is unavailable the server tries the next, up to four.
- **Uncertainty**: half a pixel (50 m²) for every water pixel on the shore, where 10 m pixels mix water and land. A
  change is reported only when it is larger than the two uncertainties combined.
- **Second opinion**: the SCL's own water class. When it and NDWI disagree by more than 25 % the image drops to
  `limited`.
- **Honest comparisons**: a verdict is `not_reliable` when either image is unavailable or the outline is under one
  hectare, and `reliable` is false unless both images are suitable and the dates are within 45 days of each other in
  the seasonal cycle. Water follows the rains: compare January with January, not January with August.

## Credit

Every answer has `credit`, for example `Contains modified Copernicus Sentinel data 2025, via Earth Search (Element
84) on AWS.` Show it wherever the numbers appear: it is a condition of the Copernicus licence.

## Develop

```bash
pip install -e "./servers/water-sat[test]"
cd servers/water-sat && pytest && ruff check . && ruff format --check .
WATER_SAT_LIVE=1 pytest tests/test_live.py      # Ramna Lake, Dhaka, against the real images
```

The tests measure synthetic lakes on real UTM grids in both hemispheres and use a fake catalogue, so they need no
network.

Licensed under Apache-2.0. This server grew out of [TerraLink](https://github.com/AfrinJahanEra/TerraLink), which
watches the lakes and wetlands of Dhaka, Bangladesh.
