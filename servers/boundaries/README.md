# geo-boundaries-mcp

An MCP server for the administrative boundaries of any country. It answers which district a point is in, gives a unit's
outline as GeoJSON, lists the units at a level, and computes the geodesic area of any shape. The data comes from
[geoBoundaries](https://www.geoboundaries.org), open boundaries for about 200 countries, and every answer carries the
credit and licence of the release it used.

## Tools

| Tool | What it does |
|---|---|
| `find_district` | The unit at a level (ADM2 by default) that contains a latitude and longitude |
| `get_boundary` | One unit's outline as a GeoJSON Polygon or MultiPolygon, with area, perimeter, bounding box and a label point inside it. `detail_m` simplifies it, 100 m by default; the area is always of the full shape |
| `list_units` | The units at a level, A to Z, with areas. `contains` filters by name |
| `area_km2` | The geodesic area and perimeter of any GeoJSON polygon, feature or collection. Works offline |

Countries are ISO 3166-1 alpha-3 codes (`BGD`, `IND`, `KEN`, `BRA`). Levels go from `ADM0` (the country) and `ADM1`
(division, state, province) to `ADM2` (district, county) and below. Not every country has every level. A unit can be
named by its id, its full name or a unique part of its name; a name that fits several units is refused with the matches.

## Install and run

```bash
pip install ./servers/boundaries
geo-boundaries-mcp                 # stdio
geo-boundaries-mcp --http          # Streamable HTTP at http://127.0.0.1:8000/mcp
claude mcp add geo-boundaries -- geo-boundaries-mcp
```

The first request for a country and level downloads it from geoBoundaries (a few MB). The download is kept for 30 days
in `%LOCALAPPDATA%\geo-boundaries-mcp` or `~/.cache/geo-boundaries-mcp`; set `GEO_BOUNDARIES_CACHE` to put it
elsewhere. After that, answers come from disk and memory.

## Credit

The licence differs by country: CC BY 4.0, CC BY 3.0 IGO, ODbL and others. Every answer has
`source.credit`, for example `Boundaries: geoBoundaries BGD-ADM2-…, from BBS and OCHA ROAP (CC BY 3.0 IGO)`. It
also has `licence_url`. Show the credit wherever the boundaries appear.

## Details

- Areas use the WGS84 ellipsoid (`pyproj.Geod`), so they are right at any latitude, not only near the equator.
- Invalid shapes, such as a polygon that crosses itself, are repaired before measuring. Coordinates outside
  ±180 / ±90 are refused, which catches latitude and longitude written the wrong way round.
- Point lookups use a spatial index (`STRtree`). Shapes sent back are simplified with their topology kept and rounded
  to about 1 m, and capped at 20,000 points.
- geoBoundaries' boundaries are for analysis, not legal use. Some borders are disputed, and they show what the
  national source published.

## Develop

```bash
pip install -e "./servers/boundaries[test]"
cd servers/boundaries && pytest && ruff check . && ruff format --check .
GEO_BOUNDARIES_LIVE=1 pytest tests/test_live.py      # against the real service
```

The tests use a made-up country served by a fake API, so they need no network.

Licensed under Apache-2.0. This server grew out of [TerraLink](https://github.com/AfrinJahanEra/TerraLink)'s water
atlas, which measured lakes and wetlands per district of Bangladesh.
