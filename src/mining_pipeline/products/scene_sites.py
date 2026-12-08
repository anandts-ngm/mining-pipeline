"""Where a drill programme's collars could stand, as the licence's 3-D view draws it: the ground a
vehicle reaches and the slope a collar would stand on (the owner's request of 8 December 2026).

A drill calculation keeps a hole without an accessible site, marked with an asterisk, where no
site of its ground meets the collar slope limit and the vehicle reach (Altan Jim's AJDH-DB03 and
Nogoon Tolgoi's NTDH-NM02 on 8 December 2026); these two layers let the reader see why. Each drill
run given to ``interpretation.scene`` adds both to its programme's list of ground images
(``category`` ``drilling``, grouped by the run, placed in the programme's area), each hidden when
the page opens and each over the run's analysis extent, the ground its collars were searched in,
so a run's grids over the whole licence and the plain around it do not widen the view's ground:

- the vehicle reach as the run wrote it (``06_designs/Reachable_Ground.tif``, the classes of
  ``site_reach.REACH_CLASSES``), a class image drawn cell for cell, each class in its colour over
  the grey relief;
- the collar slope, of which the run writes no raster. It is the one value here the view works
  out, with the function the hole search keeps a collar by (``planning.collar_slopes``, across
  ``planning.SLOPE_BASELINE_M``) on the surface the run's collars stand on
  (``collar_sites.collar_surface``: the run's terrain, or its declared site terrain laid over
  it), at the centre of each cell of the reach's grid (a grid of the baseline's size where the
  run wrote no reach), so it is the slope the search would have read for a collar there. It is
  drawn from its values between those centres, on the slope palette from level to twice the
  collar slope limit the run recorded, contoured every ``SLOPE_CONTOUR_DEG``, the contours at
  multiples of that limit heavier.
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np

__all__ = [
    "REACH_COLOURS",
    "REACH_NAME",
    "SITES_NOTE",
    "SLOPE_CONTOUR_DEG",
    "SLOPE_NAME",
    "site_drapes",
    "surface_paths",
]

#: The two layers' names, the same in every programme's list (``scene_i18n.ts`` holds their
#: Mongolian).
REACH_NAME = "Vehicle reach"
SLOPE_NAME = "Collar slope"
#: The heading a run's two layers are listed under, after its area.
GROUP = "Drill programme ({0})"
#: Each reach class's colour and opacity over the grey relief (a presentation judgement, after
#: ColorBrewer's RdYlBu and RdYlGn ends): water blue, a no-go area purple, ground with no move
#: within the limits red, drivable ground no vehicle reaches orange, and reached ground green at
#: half opacity, so the relief reads through the ground a rig can drive over.
REACH_COLOURS: dict[int, tuple[str, float]] = {
    1: ("#4575b4", 0.85),
    2: ("#762a83", 0.85),
    3: ("#d73027", 0.75),
    4: ("#fdae61", 0.85),
    5: ("#1a9850", 0.5),
}
#: The slope's contour interval: a judgement, a third of the 15-degree collar limit, so the limit
#: falls on a contour.
SLOPE_CONTOUR_DEG = 5.0
#: The colour of the slope's contours, white over a dark edge, which reads on the slope palette
#: from its near-black level ground to its pale yellow steep ground.
SLOPE_CONTOUR_COLOUR = "#ffffff"
SLOPE_CONTOUR_HALO = "#202020"
REACH_NOTE = (
    "Where a vehicle can drive, as the drill calculation found it over {0} m cells: from the open "
    "plain beyond the licence or a declared track, between neighbouring cells no steeper than "
    "{1}° along its way and {2}° across it. A collar or trench is reachable where its cell is "
    "reached. Drawn cell for cell as the run wrote it."
)
SLOPE_NOTE = (
    "The ground's slope across {0} m as the drill calculation reads it for a collar, worked out "
    "with its own function on the terrain its collars stand on, at the centre of each {1} m cell "
    "and drawn between them. A collar may stand on ground no steeper than {2}°: the heavier "
    "contours are at multiples of it."
)
#: The note behind About where the view draws a programme's collar ground.
SITES_NOTE = (
    "Each drill programme lists two ground images of the ground its collars were searched in, "
    "hidden when the page opens: the vehicle reach, where a vehicle can drive from the open "
    "plain or a declared track within the drill calculation's slope limits, cell for cell as "
    "the run wrote it; and the collar slope, the ground's slope across 25 m as the calculation "
    "reads it for a collar, with the collar slope limit's contour heavier. The run writes no "
    "slope grid, so the view works it out with the calculation's own function on the run's own "
    "terrain. A hole or trench whose id carries an asterisk was kept though no site of its "
    "ground met these limits; its details give its collar slope and, where a vehicle reaches "
    "it, its route length."
)


def site_drapes(drill_runs: Sequence[Path], *, epsg: int) -> tuple[list[dict], list[dict]]:
    """Each run's vehicle reach and collar slope as ground images in the view's ``epsg`` (a run
    drawn in another is refused, as its holes are), and what was drawn of each run."""

    from mining_pipeline.core.drilling.design_records import programme_area
    from mining_pipeline.products.sheet_package import run_folder

    drapes: list[dict] = []
    facts: list[dict] = []
    for path in drill_runs:
        folder, run_id = run_folder(Path(path), "drilling.calculate", "Operation_Native_Spec.json")
        spec = json.loads((folder / "Operation_Native_Spec.json").read_text(encoding="utf-8"))
        if int(spec.get("epsg", 0)) != int(epsg):
            raise ValueError(f"{run_id} is drawn in EPSG:{spec.get('epsg')}, the view in {epsg}")
        if "terrain" not in spec:
            facts.append({"run": run_id, "drawn": [], "note": "the run names no terrain"})
            continue
        sites = _site_record(folder)
        window, grid = _window(folder, spec)
        common = {
            "group": GROUP.format(run_id),
            "run_id": run_id,
            "role": "collar ground",
            "visible_default": False,
            **({"area": area} if (area := programme_area(folder)) else {}),
        }
        record: dict[str, Any] = {"run": run_id, "extent": list(window), "drawn": []}
        reach = _reach(folder, window, sites)
        if reach is not None:
            drapes.append({"name": REACH_NAME, **common, **reach["drape"]})
            record["drawn"].append(REACH_NAME)
            record["reach"] = reach["facts"]
        slope = _slope(folder, spec, grid, window, sites)
        drapes.append({"name": SLOPE_NAME, **common, **slope["drape"]})
        record["drawn"].append(SLOPE_NAME)
        record["slope"] = slope["facts"]
        facts.append(record)
    return drapes, facts


def surface_paths(drill_run: Path) -> list[Path]:
    """The rasters the collar slope of ``drill_run`` is read from: its terrain and any declared
    site terrain, which the view's run binds."""

    spec = json.loads((Path(drill_run) / "Operation_Native_Spec.json").read_text(encoding="utf-8"))
    resolve = _resolver(Path(drill_run))
    found = [resolve(spec["terrain"])] if "terrain" in spec else []
    block = ((spec.get("designs") or {}).get("search") or {}).get("site_terrain")
    if isinstance(block, dict) and block.get("path"):
        found.append(resolve(block["path"]))
    return found


def _resolver(folder: Path):
    from mining_pipeline.core.datasets.paths import beside

    return lambda value: Path(beside(value, folder))


def _site_record(folder: Path) -> dict[str, Any]:
    path = folder / "06_designs" / "Designs_Summary.json"
    summary = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    return summary.get("collar_sites") or {}


def _window(folder: Path, spec: dict[str, Any]):
    """The run's analysis extent (west, south, east, north), widened to whole cells of its reach
    grid, and that grid (its west and north edges and cell) where the run wrote one."""

    import rasterio

    from mining_pipeline.core.drilling.site_reach import REACH_FILES

    recorded = folder / "00_extent" / "Analysis_Extent.json"
    if recorded.is_file():
        bounds = [float(v) for v in json.loads(recorded.read_text(encoding="utf-8"))["bounds"]]
    else:
        from mining_pipeline.core.interpretation.analysis_extent import declared_extent

        bounds = list(declared_extent(spec, resolve=_resolver(folder))[0].bounds)
    reach = folder / "06_designs" / REACH_FILES[0]
    if reach.is_file():
        with rasterio.open(reach) as dataset:
            outer, cell = dataset.bounds, float(dataset.res[0])
        west, north = float(outer.left), float(outer.top)
        bounds = [max(bounds[0], outer.left), max(bounds[1], outer.bottom),
                  min(bounds[2], outer.right), min(bounds[3], outer.top)]  # fmt: skip
    else:
        from mining_pipeline.core.drilling.planning import SLOPE_BASELINE_M

        west, north, cell = 0.0, 0.0, SLOPE_BASELINE_M
    snapped = (
        west + math.floor((bounds[0] - west) / cell) * cell,
        north - math.ceil((north - bounds[1]) / cell) * cell,
        west + math.ceil((bounds[2] - west) / cell) * cell,
        north - math.floor((north - bounds[3]) / cell) * cell,
    )
    return snapped, (west, north, cell)


def _rows_cols(window, grid):
    """The window's rows and columns of the grid (north row first)."""

    west, north, cell = grid
    col0 = round((window[0] - west) / cell)
    row0 = round((north - window[3]) / cell)
    cols = round((window[2] - window[0]) / cell)
    rows = round((window[3] - window[1]) / cell)
    return row0, col0, rows, cols


def _reach(folder: Path, window, sites: dict[str, Any]) -> dict[str, Any] | None:
    """The run's vehicle reach over ``window`` as a class image, or None where it wrote none."""

    import rasterio
    from rasterio.windows import Window

    from mining_pipeline.core.drilling.site_reach import REACH_CLASSES, REACH_FILES
    from mining_pipeline.products.mineral_systems import class_rgba
    from mining_pipeline.products.scene_compose import ground_image
    from mining_pipeline.products.scene_imagery import class_legend

    path = folder / "06_designs" / REACH_FILES[0]
    if not path.is_file():
        return None
    with rasterio.open(path) as dataset:
        grid = (dataset.bounds.left, dataset.bounds.top, dataset.res[0])
        row0, col0, rows, cols = _rows_cols(window, grid)
        codes = dataset.read(1, window=Window.from_slices((row0, row0 + rows), (col0, col0 + cols)))
    found = {int(code) for code in np.unique(codes)}
    classes = {
        code: (REACH_COLOURS[code][0], REACH_COLOURS[code][1], words[0].upper() + words[1:])
        for code, words in REACH_CLASSES.items()
        if code in found
    }
    reach = sites.get("reachability") or {}
    note = REACH_NOTE.format(
        _degrees(grid[2]),
        _degrees(reach.get("travel_grade_deg")),
        _degrees(reach.get("side_slope_deg")),
    )
    image = class_rgba(codes, classes, np.ones(codes.shape, bool))
    return {
        "grid": grid,
        "drape": {
            "extent": list(window),
            **ground_image(image, window, classes=True),
            "legend": class_legend(classes, note=note),
        },
        "facts": {
            "file": f"06_designs/{REACH_FILES[0]}",
            "cells": int(codes.size),
            "classes": {REACH_CLASSES[c]: int((codes == c).sum()) for c in sorted(classes)},
        },
    }


def _slope(folder: Path, spec: dict[str, Any], grid, window, sites: dict[str, Any]) -> dict:
    """The collar slope at the centre of each of the grid's cells in ``window``, as a surface."""

    from mining_pipeline.core.drilling.collar_sites import collar_surface, extent_terrain
    from mining_pipeline.core.drilling.planning import SLOPE_BASELINE_M, collar_slopes
    from mining_pipeline.products import color_ramps, licence_scene
    from mining_pipeline.products.scene_value_drape import DrapeContours, surface_drape

    resolve = _resolver(folder)
    surface, site_terrain = collar_surface(
        spec, resolve=resolve, base=extent_terrain(spec, resolve)
    )
    west, north, cell = grid
    row0, col0, rows, cols = _rows_cols(window, grid)
    eastings = west + (col0 + np.arange(cols) + 0.5) * cell
    northings = north - (row0 + np.arange(rows) + 0.5) * cell
    x, y = np.meshgrid(eastings, northings)
    slopes = np.asarray(collar_slopes(surface, x.ravel(), y.ravel()), float).reshape(rows, cols)
    limit = float(
        sites.get("maximum_terrain_slope_deg")
        or ((spec.get("designs") or {}).get("search") or {}).get("maximum_terrain_slope_deg")
        or 15.0
    )
    style = color_ramps.quantity_style("slope_angle", unit="degrees")
    scale = color_ramps.resolve_scale(style, slopes, limits=(0.0, 2.0 * limit))
    finite = slopes[np.isfinite(slopes)]
    top = float(finite.max()) if finite.size else 2.0 * limit
    levels = tuple(np.arange(SLOPE_CONTOUR_DEG, max(top, limit) + 1e-9, SLOPE_CONTOUR_DEG))
    contours = DrapeContours(
        levels,
        tuple(bool(math.isclose(level / limit, round(level / limit))) for level in levels),
        colour=SLOPE_CONTOUR_COLOUR,
        heavier_colour=SLOPE_CONTOUR_COLOUR,
        halo=SLOPE_CONTOUR_HALO,
        interval=SLOPE_CONTOUR_DEG,
        heavier_interval=limit,
        unit="°",
    )
    note = SLOPE_NOTE.format(_degrees(SLOPE_BASELINE_M), _degrees(cell), _degrees(limit))
    return {
        "drape": {
            "extent": list(window),
            **surface_drape(slopes, window, scale, contours=contours),
            "legend": licence_scene.legend(scale, note=note),
        },
        "facts": {
            "function": "planning.collar_slopes",
            "terrain": resolve(spec["terrain"]).name,
            "site_terrain": Path(site_terrain["path"]).name if site_terrain else None,
            "baseline_m": SLOPE_BASELINE_M,
            "cell_m": cell,
            "cells": int(slopes.size),
            "maximum_terrain_slope_deg": limit,
            "steeper_than_limit": int((finite > limit).sum()),
            "range_deg": [float(finite.min()), top] if finite.size else None,
        },
    }


def _degrees(value) -> str:
    """A recorded number of degrees or metres as the notes write it: whole where it is whole."""

    number = float(value) if isinstance(value, int | float) else math.nan
    if not math.isfinite(number):
        return "?"
    return f"{number:.0f}" if number.is_integer() else f"{number:g}"
