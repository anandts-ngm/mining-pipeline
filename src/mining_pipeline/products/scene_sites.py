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
  drawn cell for cell in classes at the limits the run recorded (:func:`slope_classes`: with
  the owner's limits, up to 10° any vehicle way, 10 to 15° a collar and a vehicle climbing along
  the slope, over 15° neither; the owner's request of 8 December 2026, since a continuous
  surface with contours was too busy to read over a licence), each cell carrying its slope,
  which the page reads under the pointer.

Beside the layers, each run's collar rules (:func:`collar_rules`) give the view's hole sketch
what the run asks of a collar and a hole, so the sketch reads a sketched hole by the run's rules
rather than its own: the names of the run's two layers, which the sketch reads in the cell
holding a sketched collar; the steepest collar the run took; the reach class of a reached cell;
and the rigs the run declared (its ``equipment`` file as the run read it, ``run_file``), each
with the inclinations it drills between and the length it drills at the run's core size
(``contracts.Rig.limit``), the bounds ``Rig.accepts`` holds a hole to.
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
    "SLOPE_COLOURS",
    "SLOPE_NAME",
    "collar_rules",
    "rule_paths",
    "site_drapes",
    "slope_classes",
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
#: The slope classes' colours and opacities over the grey relief, from the gentlest class to the
#: steepest, in the reach's manner (a presentation judgement): the ground any vehicle way crosses
#: green at less than half opacity, so the relief reads through it, then ColorBrewer's RdYlGn
#: yellow and orange, and the ground too steep for a collar or a vehicle red, lighter than the
#: reach's red, as it covers much of a hilly licence. A run's limits make two to four classes:
#: the first and last take the ends, the middle ones the middle colours in turn.
SLOPE_COLOURS: tuple[tuple[str, float], ...] = (
    ("#1a9850", 0.45),
    ("#fee08b", 0.8),
    ("#fdae61", 0.85),
    ("#d73027", 0.6),
)
#: What a class of slope allows, by whether a collar may stand there and how a vehicle may move
#: over it: any way, along the slope only (up or down it, not across it), or not at all; ``None``
#: where the run recorded no vehicle limits.
SLOPE_ALLOWS: dict[tuple[bool, str | None], str] = {
    (True, "any"): "any vehicle way; a collar may stand",
    (True, "along"): "a collar may stand; a vehicle may climb along it but not cross it",
    (True, "none"): "a collar may stand; too steep for a vehicle",
    (False, "any"): "any vehicle way; too steep for a collar",
    (False, "along"): "a vehicle may climb along it but not cross it; too steep for a collar",
    (False, "none"): "too steep for a collar or a vehicle",
    (True, None): "a collar may stand",
    (False, None): "too steep for a collar",
}
REACH_NOTE = (
    "Where a vehicle can drive, as the drill calculation found it over {0} m cells: from the open "
    "plain beyond the licence or a declared track, between neighbouring cells no steeper than "
    "{1}° along its way and {2}° across it. A collar or trench is reachable where its cell is "
    "reached. Drawn cell for cell as the run wrote it."
)
SLOPE_NOTE = (
    "The ground's slope across {0} m as the drill calculation reads it for a collar, worked out "
    "with its own function on the terrain its collars stand on at the centre of each {1} m cell, "
    "and drawn cell for cell in classes at the run's limits: a collar may stand on ground no "
    "steeper than {2}°, and a vehicle drives between cells no steeper than {3}° along its way "
    "and {4}° across it. The pointer reads a cell's slope."
)
#: The note of a run that recorded no vehicle limits.
SLOPE_NOTE_COLLAR = (
    "The ground's slope across {0} m as the drill calculation reads it for a collar, worked out "
    "with its own function on the terrain its collars stand on at the centre of each {1} m cell, "
    "and drawn cell for cell in classes at the run's limit: a collar may stand on ground no "
    "steeper than {2}°. The pointer reads a cell's slope."
)
#: The note behind About where the view draws a programme's collar ground.
SITES_NOTE = (
    "Each drill programme lists two ground images of the ground its collars were searched in, "
    "hidden when the page opens: the vehicle reach, where a vehicle can drive from the open "
    "plain or a declared track within the drill calculation's slope limits, cell for cell as "
    "the run wrote it; and the collar slope, the ground's slope across 25 m as the calculation "
    "reads it for a collar, in classes at the calculation's collar and vehicle limits, the "
    "pointer reading a cell's slope. The run writes no slope grid, so the view works it out "
    "with the calculation's own function on the run's own terrain. A hole or trench whose id "
    "carries an asterisk was kept though no site of its ground met these limits; its details "
    "give its collar slope and, where a vehicle reaches it, its route length."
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


def collar_rules(drill_runs: Sequence[Path]) -> list[dict]:
    """What each run asks of a collar and a hole, for the view's hole sketch: its id; the names
    of its collar slope and vehicle reach layers (None where it has none, a run that names no
    terrain or wrote no reach); its slope limit; the label of a reached cell in its reach layer;
    its core size; and its rigs, each with the inclinations below horizontal it drills between
    and the length it drills at that core size. ``rigs`` is None where the equipment file is not
    the one the run read, and ``rigs_note`` says why."""

    from mining_pipeline.core.drilling.contracts import TrajectorySearch
    from mining_pipeline.core.drilling.site_reach import REACH_CLASSES, REACH_FILES, REACHED
    from mining_pipeline.products.sheet_package import run_folder

    found = []
    for path in drill_runs:
        folder, run_id = run_folder(Path(path), "drilling.calculate", "Operation_Native_Spec.json")
        spec = json.loads((folder / "Operation_Native_Spec.json").read_text(encoding="utf-8"))
        search = TrajectorySearch.declared(((spec.get("designs") or {}).get("search")) or {})
        ground = "terrain" in spec
        reach = ground and (folder / "06_designs" / REACH_FILES[0]).is_file()
        rigs, note = _rigs(folder, spec, search.core_size)
        found.append(
            {
                "run_id": run_id,
                "slope_layer": SLOPE_NAME if ground else None,
                "reach_layer": REACH_NAME if reach else None,
                "maximum_terrain_slope_deg": _slope_limit(_site_record(folder), spec),
                "reached": _sentence(REACH_CLASSES[REACHED]),
                "core_size": search.core_size,
                "rigs": rigs,
                **({"rigs_note": note} if note else {}),
            }
        )
    return found


def rule_paths(drill_run: Path) -> list[Path]:
    """The equipment file the rigs of :func:`collar_rules` are read from, where it is the one
    the run read, which the view's run binds."""

    from mining_pipeline.core.datasets.run_specification import run_file
    from mining_pipeline.products.sheet_package import run_folder

    folder, _ = run_folder(Path(drill_run), "drilling.calculate", "Operation_Native_Spec.json")
    spec = json.loads((folder / "Operation_Native_Spec.json").read_text(encoding="utf-8"))
    try:
        return [run_file(folder, spec["equipment"])] if spec.get("equipment") else []
    except ValueError:
        return []


def _rigs(folder: Path, spec: dict[str, Any], core_size: str) -> tuple[list[dict] | None, str]:
    """The rigs the run declared, read as ``contracts.Rig`` reads them, each with the bounds
    ``Rig.accepts`` holds a hole to at ``core_size``; None and why where they cannot be read as
    the run read them."""

    from mining_pipeline.core.datasets.run_specification import run_file
    from mining_pipeline.core.drilling.contracts import Rig

    if not spec.get("equipment"):
        return None, "the run names no equipment file"
    try:
        path = run_file(folder, spec["equipment"])
    except ValueError:
        # The refusal names the run's paths, which a published page does not carry.
        return None, f"{Path(spec['equipment']).name} on this machine is not the file the run read"
    rigs = [Rig(**item) for item in json.loads(path.read_text(encoding="utf-8"))["rigs"]]
    return [
        {
            "name": rig.name,
            "minimum_inclination_deg": float(rig.minimum_inclination_deg),
            "maximum_inclination_deg": float(rig.maximum_inclination_deg),
            "depth_limit_m": float(rig.limit(core_size)),
        }
        for rig in rigs
    ], ""


def _slope_limit(sites: dict[str, Any], spec: dict[str, Any]) -> float:
    """The steepest collar the run took: as its collar-site record gives it, else as its
    search declares it."""

    from mining_pipeline.core.drilling.contracts import TrajectorySearch

    recorded = sites.get("maximum_terrain_slope_deg")
    if recorded is not None:
        return float(recorded)
    search = ((spec.get("designs") or {}).get("search")) or {}
    return float(TrajectorySearch.declared(search).maximum_terrain_slope_deg)


def _sentence(words: str) -> str:
    """A class's words as its legend writes them, opening with a capital."""

    return words[0].upper() + words[1:]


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
        code: (REACH_COLOURS[code][0], REACH_COLOURS[code][1], _sentence(words))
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


def slope_classes(collar: float, travel: float | None, side: float | None) -> list[dict]:
    """The collar slope's classes at a run's limits: a collar may stand on ground no steeper than
    ``collar`` degrees, and a vehicle drive between cells no steeper than ``travel`` along its
    way and ``side`` across it (``None`` where the run recorded no vehicle limits). Each class,
    gentlest first, gives the steepest slope it holds (``top``, inclusive, as the search keeps
    a collar; infinite for the last), its label and its colour and opacity."""

    vehicle = travel is not None and side is not None
    limits = sorted({float(collar), *((float(travel), float(side)) if vehicle else ())})
    middle = SLOPE_COLOURS[1:-1]
    classes = []
    for k in range(len(limits) + 1):
        top = limits[k] if k < len(limits) else math.inf
        if not vehicle:
            moves = None
        elif top <= float(side):
            moves = "any"
        else:
            moves = "along" if top <= float(travel) else "none"
        if k == 0:
            words, colour = f"Up to {_degrees(top)}°", SLOPE_COLOURS[0]
        elif k == len(limits):
            words, colour = f"Over {_degrees(limits[-1])}°", SLOPE_COLOURS[-1]
        else:
            words = f"{_degrees(limits[k - 1])}–{_degrees(top)}°"
            colour = middle[(k - 1) % len(middle)]
        allows = SLOPE_ALLOWS[(top <= float(collar), moves)]
        classes.append({"top": top, "label": f"{words} · {allows}", "colour": colour})
    return classes


def _slope(folder: Path, spec: dict[str, Any], grid, window, sites: dict[str, Any]) -> dict:
    """The collar slope at the centre of each of the grid's cells in ``window``, as a class
    image carrying each cell's slope."""

    from mining_pipeline.core.drilling.collar_sites import collar_surface, extent_terrain
    from mining_pipeline.core.drilling.planning import SLOPE_BASELINE_M, collar_slopes
    from mining_pipeline.products.mineral_systems import class_rgba
    from mining_pipeline.products.scene_compose import ground_image
    from mining_pipeline.products.scene_imagery import class_legend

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
    limit = _slope_limit(sites, spec)
    reach = sites.get("reachability") or {}
    travel, side = reach.get("travel_grade_deg"), reach.get("side_slope_deg")
    bands = slope_classes(limit, travel, side)
    finite = np.isfinite(slopes)
    codes = np.zeros(slopes.shape, int)
    codes[finite] = np.searchsorted([band["top"] for band in bands[:-1]], slopes[finite]) + 1
    found = {int(code) for code in np.unique(codes[finite])}
    classes = {
        k + 1: (band["colour"][0], band["colour"][1], band["label"])
        for k, band in enumerate(bands)
        if k + 1 in found
    }
    if travel is not None and side is not None:
        note = SLOPE_NOTE.format(
            _degrees(SLOPE_BASELINE_M), _degrees(cell), _degrees(limit), _degrees(travel),
            _degrees(side),
        )  # fmt: skip
    else:
        note = SLOPE_NOTE_COLLAR.format(_degrees(SLOPE_BASELINE_M), _degrees(cell), _degrees(limit))
    held = slopes[finite]
    return {
        "drape": {
            "extent": list(window),
            **ground_image(
                class_rgba(codes, classes, finite),
                window,
                classes=True,
                values=slopes,
                unit="degrees",
            ),  # fmt: skip
            "legend": class_legend(classes, note=note),
        },
        "facts": {
            "function": "planning.collar_slopes",
            "terrain": resolve(spec["terrain"]).name,
            "site_terrain": Path(site_terrain["path"]).name if site_terrain else None,
            "baseline_m": SLOPE_BASELINE_M,
            "cell_m": cell,
            "cells": int(slopes.size),
            "maximum_terrain_slope_deg": limit,
            "classes": {classes[code][2]: int((codes == code).sum()) for code in sorted(classes)},
            "steeper_than_limit": int((held > limit).sum()),
            "range_deg": [float(held.min()), float(held.max())] if held.size else None,
        },
    }


def _degrees(value) -> str:
    """A recorded number of degrees or metres as the notes write it: whole where it is whole."""

    number = float(value) if isinstance(value, int | float) else math.nan
    if not math.isfinite(number):
        return "?"
    return f"{number:.0f}" if number.is_integer() else f"{number:g}"
