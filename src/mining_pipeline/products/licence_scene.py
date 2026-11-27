"""The sealed runs of a licence in one offline 3-D view, coloured as the 2-D packages colour them.

The view computes nothing. Its ground is the packages' terrain raster under their grey hillshade.
The magnetic and IP shells are the bodies their runs wrote. A 2.5-D IP section hangs below its line
as the IP package draws it: chargeability and resistivity on the line's own stretches in full
colour, the run's depth of investigation a black line across it, re-hung from the inversion's surface onto the view's terrain.
Soil and pXRF samples sit on the ground on their population's own stretch, as the geochemistry
package colours them. The drill holes carry their database logs, the logged alteration
assemblages and, where a model check is given, the intervals it read. Historical holes stand where
their area's drilling specification places them, with its logged classes and register analyses,
or, where a register of record is declared, where the drill specification its placement names
places them, with the register's descriptions classed into rock units; a hole located but never
given a depth stands as its collar only. Historical trenches lie on the ground with their logged
zones along them.
"""

from __future__ import annotations

import fnmatch
import json
import math
import re
import warnings
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.values import finite_float, optional_finite
from mining_pipeline.products import color_ramps, map_sheets
from mining_pipeline.products.image_kinds import ImageKind
from mining_pipeline.products.scene_compose import ground_image, textured_mesh
from mining_pipeline.products.scene_models import CLASS_QUANTITIES, MODEL_VOLUMES

__all__ = [
    "AREA_OUTLINE_COLOUR",
    "AREA_OUTLINE_STYLE",
    "GROUND_OPACITY_OVER_SOLIDS",
    "MAGNETIC_DRAPE_GRIDS",
    "MODEL_CHECK_TABLE",
    "OPEN_QUANTITIES",
    "area_overlay",
    "assemblage_channels",
    "covered_area",
    "geochemistry_layers",
    "hillshade_drape",
    "historical_holes",
    "layer_area",
    "line_overlay",
    "magnetic_field_drapes",
    "magnetic_levels",
    "magnetic_models",
    "model_check_channels",
    "name_scopes",
    "name_fits",
    "open_drape",
    "open_shells",
    "outline_overlay",
    "register_holes",
    "scope_heading",
    "section_layers",
    "trench_overlay",
]

#: The most pixels along either side of the hillshade drape, which is otherwise one pixel a
#: terrain cell: 8,192 is the largest texture side nearly every WebGL device takes, and the page
#: shrinks a larger image itself, averaging its pixels.
HILLSHADE_MAX_PIXELS = 8192
#: Mesh columns a hung section is drawn with; its image keeps the IP package's display grid.
SECTION_COLUMNS = 240
#: Colour (RGBA) of a hung section's depth-of-investigation line.
DOI_LINE_RGBA = (0, 0, 0, 255)
#: Display size of a sample point, and of one above its population's fence.
POINT_RADIUS_M = 12.0
FENCE_RADIUS_M = 22.0
#: Colours of a sample layer's strip; the strip's first swatch is the below-detection grey.
STRIP = 64
BELOW_DETECTION_RGB = (190, 190, 190)
#: The table a ``drilling.model-check`` run writes, one row per interval it read.
MODEL_CHECK_TABLE = "Model_Check_Intersections.csv"
VERDICT_LABELS = {
    "explained": "explained by the log",
    "not_explained": "not explained by the log",
    "not_logged": "not logged",
}


def legend_record(
    palette: str,
    *,
    minimum: float,
    maximum: float,
    units: str,
    normalization: str,
    note: str = "",
    colours: list[str] | None = None,
) -> dict[str, Any]:
    """The page's legend record of one palette: nine swatches unless ``colours`` are given, the
    limits and normalization, and the versions ``ColorScale.as_dict`` records (``version`` the
    colour standard, ``palette_version`` the palette library's)."""

    return {
        "palette": color_ramps.PALETTE_NAMES[palette],
        "version": color_ramps.STYLE_VERSION,
        "palette_version": color_ramps.PALETTE_VERSION,
        "colours": colours
        or [
            "#{:02x}{:02x}{:02x}".format(*(round(channel * 255) for channel in rgb))
            for rgb in color_ramps.sample_colours(palette, 9)
        ],
        "minimum": float(minimum),
        "maximum": float(maximum),
        "units": units,
        "normalization": normalization,
        "note": note,
    }


def legend(scale: color_ramps.ColorScale, *, note: str = "") -> dict[str, Any]:
    """The page's legend record of a colour scale: its swatches, limits and normalization."""

    return legend_record(
        scale.palette,
        minimum=scale.minimum,
        maximum=scale.maximum,
        units=scale.unit,
        normalization=scale.normalization,
        note=note,
    )


def hillshade_drape(terrain: Path, extent, epsg: int) -> dict | None:
    """The packages' grey hillshade over ``extent`` (west, south, east, north), as a drape.

    It is shaded on the terrain raster's own cells, every cell the extent touches
    (``terrain_sampling.terrain_cells``; a terrain in another CRS warped bilinearly), with the
    packages' sun (``map_sheets.hillshade``), one pixel a cell. It is a picture
    (``ImageKind.PICTURE``), so the page magnifies it linearly between its pixels, as the sheets
    draw it bilinearly. A terrain over more than ``HILLSHADE_MAX_PIXELS`` cells along either side
    is shaded on blocks of the fewest whole cells that fit, each the mean of its cells, and its
    legend says so. Cells without a value are clear."""

    from mining_pipeline.core.terrain.terrain_sampling import terrain_cells

    elevation, bounds, cell = terrain_cells(terrain, extent, epsg, bilinear=True)
    if not np.isfinite(elevation).any():
        return None
    block = math.ceil(max(elevation.shape) / HILLSHADE_MAX_PIXELS)
    if block > 1:
        rows, columns = (math.ceil(size / block) * block for size in elevation.shape)
        padded = np.full((rows, columns), np.nan)
        padded[: elevation.shape[0], : elevation.shape[1]] = elevation
        blocks = padded.reshape(rows // block, block, columns // block, block)
        with np.errstate(invalid="ignore"), warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            elevation = np.nanmean(blocks, axis=(1, 3))
        west, south, east, north = bounds
        bounds = (west, north - rows * cell[1], west + columns * cell[0], north)
        cell = (cell[0] * block, cell[1] * block)
    relief = map_sheets.hillshade(elevation, (cell[0] + cell[1]) / 2.0)
    held = np.isfinite(elevation) & np.isfinite(relief)
    positions = np.where(held, relief, 0.0)
    rgba = np.empty((*elevation.shape, 4), np.uint8)
    rgba[..., :3] = color_ramps.lut("hillshade", 257)[np.round(positions * 256).astype(int)]
    rgba[..., 3] = np.where(held, 255, 0)
    note = (
        f"Relief shading of {Path(terrain).name} on its own cells, one pixel a cell, drawn "
        "bilinearly: a picture, not data."
    )
    if block > 1:
        note = (
            f"Relief shading of {Path(terrain).name} on blocks of {block} by {block} of its "
            f"cells, each the mean of its block, drawn bilinearly: the view draws at most "
            f"{HILLSHADE_MAX_PIXELS} pixels a side."
        )
    return {
        "name": "Terrain hillshade (sun 315/45)",
        "extent": [float(value) for value in bounds],
        **ground_image(rgba, bounds, kind=ImageKind.PICTURE),
        "block_cells": block,
        "role": "terrain_context",
        "legend": legend_record(
            "hillshade",
            minimum=0.0,
            maximum=1.0,
            units="illumination",
            normalization="linear",
            note=note,
            colours=["#000000", "#ffffff"],
        ),
    }


#: The 2-D grids of a magnetics run the view lays on the ground, in this order, whichever the run
#: writes (``core.magnetics.interpretation.GRID_PRODUCTS``): the residual total magnetic
#: intensity (the total field less IGRF), its reduction to the pole, the first vertical
#: derivative, the tilt derivative and the analytic signal amplitude.
MAGNETIC_DRAPE_GRIDS = (
    "residual_tmi",
    "reduced_to_pole",
    "first_vertical_derivative",
    "tilt_derivative",
    "analytic_signal",
)
#: The surveys a run's grids are drawn from, the first a run gridded: the merged field, else the
#: flown survey, else the walking survey. A walking grid's name also ends in the flown grid's
#: suffix, so a flown grid is one that is not the walking grid.
MAGNETIC_SURVEYS = (
    ("_Magnetic_Merged_", "merged field"),
    ("_Magnetic_", "flown survey"),
    ("_Ground_Magnetic_", "walking survey"),
)
#: A merged field is named by what it merges, which its grids' tags record
#: (``merged_bins_ground``, the walking survey's share of the merge), as the run's sheets and the
#: magnetics package name it; a merged grid without that tag keeps the plain ``merged field``.
MERGED_SURVEYS = {True: "merged flown and walking field", False: "merged field of the flown blocks"}
#: The share of an area's ground a geophysical grid's drawn cells must cover for the grid to be
#: that area's: more than half of it, so a survey is its area's when it measured most of it.
AREA_COVER = 0.5


def _grid_content(product: str, grid: np.ndarray, transform, crs) -> str:
    """A digest of what a magnetic grid shows: its product, its cells (missing cells as NaN) and
    where they lie."""

    import hashlib

    digest = hashlib.sha256()
    digest.update(product.encode())
    digest.update(str(grid.shape).encode())
    digest.update(np.ascontiguousarray(grid, dtype="<f8").tobytes())
    digest.update(repr(tuple(transform)[:6]).encode())
    digest.update(str(crs.to_wkt() if crs is not None else "").encode())
    return digest.hexdigest()


def magnetic_field_drapes(
    run: Path,
    label: str,
    seen: set[str] | None = None,
    areas: Sequence[tuple[str, Any]] = (),
) -> list[dict]:
    """The ground images of the 2-D grids a magnetics run wrote (``MAGNETIC_DRAPE_GRIDS``) from
    its first gridded survey (``MAGNETIC_SURVEYS``), each in its quantity's palette and stretch as
    the magnetics package draws it (``magnetic_grids.scale``), named by its quantity and unit,
    grouped by its survey (``group``; a merged field by what it merges, ``MERGED_SURVEYS``) and
    recording its run (``run_id``, which its legend's note also names).

    A merged field's cells its run marked as interpolated rather than measured (its inferred-cell
    mask, ``magnetic_maps.inferred_cells``) are left blank and its colour stretch is taken from
    the measured cells alone, as the run's sheets and the magnetics package draw it, and its
    legend's note says so; a run that wrote no mask, or whose mask marks no cell, is drawn as its
    grids hold it.

    Every image of the run is placed in one of the view's ``areas`` (``area``) by the cells its
    first grid draws (``covered_area``), else in the area holding its whole extent, else none, so
    the page lists it under that area's heading or licence-wide.

    A grid whose content ``seen`` already holds (the same field another run of the view wrote, as
    each area's 3-D run and a licence-wide 3-D run write the licence's walking grids again) is
    drawn once, from the first run given. Content is the grid's cells as written, their
    georeferencing and the product, not the file's bytes: runs of different code write the same
    cells under different metadata tags."""

    import rasterio
    from shapely.geometry import box

    from mining_pipeline.core.datasets.values import as_float
    from mining_pipeline.core.magnetics.interpretation import grid_product
    from mining_pipeline.products import magnetic_grids, magnetic_maps

    seen = set() if seen is None else seen
    walking = MAGNETIC_SURVEYS[-1][0]
    merged = MAGNETIC_SURVEYS[0][0]

    def written(marker: str) -> dict[str, Path]:
        return {
            product: path
            for product in MAGNETIC_DRAPE_GRIDS
            if (
                path := next(
                    (
                        candidate
                        for candidate in sorted(Path(run).glob(f"*{marker}{product}_v01.tif"))
                        if marker == walking or f"{walking}{product}_v01" not in candidate.name
                    ),
                    None,
                )
            )
            is not None
        }

    marker, survey, grids = next(
        (
            (marker, survey, grids)
            for marker, survey in MAGNETIC_SURVEYS
            if (grids := written(marker))
        ),
        ("", "", {}),
    )
    found = []
    area: str | None = None
    for index, (product, path) in enumerate(grids.items()):
        with rasterio.open(path) as source:
            grid = source.read(1, masked=True).filled(np.nan).astype(float)
            bounds, transform, tags = source.bounds, source.transform, source.tags()
            digest = _grid_content(product, grid, transform, source.crs)
        note = f"{path.name} of run {label}, as the magnetics package draws it."
        if marker == merged:
            ground = as_float(tags.get("merged_bins_ground"))
            if np.isfinite(ground):
                survey = MERGED_SURVEYS[bool(ground > 0)]
            # The run names its merged grids <prefix>_Phase11_Magnetic_Merged_<product>_v01.tif
            # and their mask after the same prefix (magnetic_maps.merged_support_paths).
            prefix = path.name.removesuffix(f"_Phase11{marker}{product}_v01.tif")
            mask, _ = magnetic_maps.merged_support_paths(path.parent, prefix)
            blank = magnetic_maps.inferred_cells(
                mask if mask.is_file() else None, grid.shape, transform
            )
            if blank is not None and blank.any():
                grid[blank] = np.nan
                note = " ".join(filter(None, (note, magnetic_maps.inferred_note(tags))))
        extent = [bounds.left, bounds.bottom, bounds.right, bounds.top]
        if index == 0:
            area = layer_area(
                areas,
                declared=covered_area(np.isfinite(grid), transform, areas),
                within=box(*extent),
            )
        if digest in seen:
            continue
        seen.add(digest)
        scale = magnetic_grids.scale(product, grid)
        described = grid_product(product)
        found.append(
            {
                "name": f"{described.title} ({described.unit})",
                "group": survey,
                **({"area": area} if area is not None else {}),
                "run_id": label,
                "extent": extent,
                # A GeoTIFF band is north-row-first, as the drape's image is, and each cell of
                # the grid is one pixel of it.
                **ground_image(color_ramps.colourize(grid, scale), extent),
                "role": "observation",
                "legend": legend(scale, note=note),
            }
        )
    return found


def covered_area(drawn: np.ndarray, transform, areas: Sequence[tuple[str, Any]]) -> str | None:
    """The one area of ``areas`` more than ``AREA_COVER`` of whose ground the cells ``drawn``
    cover (a grid's cells with a value, on its ``transform``), or ``None`` where they cover
    several areas or none: a survey of one area is that area's, a survey over several or between
    them is not. An area is judged by its own ground, not by the grid's: a licence-wide survey
    holds little of its cells in any one area yet covers every area."""

    from rasterio.features import geometry_mask

    cell = abs(transform.a * transform.e - transform.b * transform.d)
    covered = []
    for name, outline in areas:
        if outline is None or outline.is_empty or outline.area <= 0:
            continue
        inside = geometry_mask([outline], out_shape=drawn.shape, transform=transform, invert=True)
        if np.count_nonzero(drawn & inside) * cell > AREA_COVER * outline.area:
            covered.append(name)
    return covered[0] if len(covered) == 1 else None


def model_shells(
    scope_dir: Path, output_dir: Path, terrain, epsg: int, *, levels_si: Sequence[float] = ()
) -> list[dict]:
    """The shells of a scope whose run kept its models but drew no bodies, contoured by the body
    code the run itself uses (``bodies.write_scope_bodies``) with what the scope's metadata
    records: its display sensitivity cutoff, absolute levels, core depth, DOI threshold, inducing
    field, fit and DOI support, and the survey coverage of its block, so a shell carries the same
    qualification it would have had the run drawn it. The cells its fits held at a bound are
    left out as the run leaves them out, read from the fields the models mark them in
    (``model_quality.HELD_FIELDS``). The surfaces are display geometry written beside the view;
    the sealed run is not touched.

    Only fixed levels are contoured, since the view lists no percentile shell of a magnetic
    model (``magnetic_levels``): the metadata's, with any of ``levels_si`` it does not record
    added, so a level keeps the rank, and so the colour, its run gives it."""

    import pyvista as pv

    from mining_pipeline.core.body_model_support import body_model_support
    from mining_pipeline.core.magnetics import bodies
    from mining_pipeline.core.magnetics.model_quality import (
        HELD_FIELDS,
        held_cells,
        magnetic_doi_basis,
    )

    scope_dir = Path(scope_dir)
    scope = scope_dir.name
    metadata = bodies.scope_metadata(scope_dir)
    quantities, sensitivity, doi, held = {}, {}, {}, {}
    centres = widths = None
    for quantity, stem, field in MODEL_VOLUMES:
        path = scope_dir / f"{scope}_{stem}_v01.vtu"
        if not path.is_file():
            continue
        mesh = pv.read(path)
        if field not in mesh.cell_data:
            continue
        values = np.asarray(mesh.cell_data[field], float)
        active = np.isfinite(values)
        here = np.asarray(mesh.cell_centers().points, float)[active]
        if centres is not None and (len(here) != len(centres) or not np.allclose(here, centres)):
            continue
        volumes = mesh.compute_cell_sizes(length=False, area=False, volume=True)
        size = np.cbrt(np.abs(np.asarray(volumes.cell_data["Volume"], float)))[active]
        centres, widths = here, np.repeat(size[:, None], 3, axis=1)
        quantities[quantity] = values[active]
        marked = held_cells(dict(mesh.cell_data.items()), field)
        if marked is not None:
            held[quantity] = (HELD_FIELDS[field], marked[active])
        if "sensitivity" in mesh.cell_data:
            sensitivity[quantity] = np.asarray(mesh.cell_data["sensitivity"], float)[active]
        for name in ("sensitivity_doi_index", "doi_index"):
            if name in mesh.cell_data:
                doi[quantity] = np.asarray(mesh.cell_data[name], float)[active]
                break
    if not quantities or centres is None or widths is None:
        return []
    cutoff = (metadata.get("display_cutoff") or {}).get("min_sensitivity_percentile")
    field = metadata.get("inducing_field") or {}
    inducing = (
        (
            float(field["amplitude_nt"]),
            float(field["inclination_deg"]),
            float(field["declination_deg"]),
        )
        if {"amplitude_nt", "inclination_deg", "declination_deg"} <= set(field)
        else None
    )
    footprint = _scope_footprint(scope_dir, scope)
    target = Path(output_dir) / scope
    bodies.write_scope_bodies(
        centres=centres,
        widths=widths,
        quantities=quantities,
        output_dir=target,
        scope=scope,
        cell=float(np.median(widths.min(axis=1))),
        epsg=epsg,
        terrain_of=terrain,
        max_depth_m=metadata.get("depth_core_m"),
        sensitivity=sensitivity or None,
        min_sensitivity_percentile=cutoff,
        levels=(),
        absolute_levels_si=sorted(
            {float(level) for level in metadata.get("body_absolute_levels_si") or ()}
            | {float(level) for level in levels_si}
        ),
        doi_index=doi or None,
        doi_threshold=float((metadata.get("depth_of_investigation") or {}).get("threshold", 0.2)),
        doi_basis={
            quantity: magnetic_doi_basis(
                metadata, "scalar" if quantity == "susceptibility" else "mvi"
            )
            for quantity in doi
        },
        model_support={quantity: body_model_support(metadata, quantity) for quantity in quantities},
        inducing_field=inducing,
        footprint_geometry=footprint,
        footprint_basis="survey coverage of the inversion scope" if footprint is not None else None,
        held_at_bound=held,
    )
    from mining_pipeline.core.datasets.fingerprints import sha256_file

    models = {
        quantity: scope_dir / f"{scope}_{stem}_v01.vtu"
        for quantity, stem, _ in MODEL_VOLUMES
        if quantity in quantities
    }
    shells = bodies.load_bodies(target)
    for shell in shells:
        model = models.get(str(shell.get("quantity")))
        if model is not None and not shell.get("authoritative_vtu"):
            shell["authoritative_vtu"] = {"path": str(model), "sha256": sha256_file(model)}
    return shells


def name_fits(shells: Sequence[dict], run: Path) -> None:
    """Give each chargeability shell of a joint 3-D IP model with more than one chargeability
    fit the lines of its fit (``scope_lines``), so the page tells the fits apart under one area:
    each fit's lines measured chargeability over their own decay window, and its shells are
    drawn at its own levels."""

    from mining_pipeline.core.ip.contracts import IP3D_SCOPE, chargeability_views

    path = Path(run) / "inversion" / IP3D_SCOPE / f"{IP3D_SCOPE}_Inversion_Metadata_v01.json"
    if not path.is_file():
        return
    views = chargeability_views(json.loads(path.read_text(encoding="utf-8")))
    if len(views) < 2:
        return
    lines = {
        str(view["chargeability_scope"]): ", ".join(
            str(line["line_id"]) for line in view["lines"] if line.get("chargeability_inverted")
        )
        for view in views
    }
    for shell in shells:
        scope = str(shell.get("scope") or "").rpartition(": ")[2]
        if scope in lines:
            shell["scope_lines"] = lines[scope]


def name_scopes(shells: Sequence[dict], areas: Sequence[tuple[str, Any]]) -> None:
    """Name each inversion by the area nearest its shells' centre and the survey it inverted, so
    the page can head a run's shells with words rather than its run and block identifiers."""

    groups: dict[str, list[dict]] = {}
    for shell in shells:
        groups.setdefault(str(shell.get("scope") or ""), []).append(shell)
    for scope, group in groups.items():
        centres = [
            (easting, northing)
            for shell in group
            if (easting := optional_finite(shell.get("centroid_easting_m"))) is not None
            and (northing := optional_finite(shell.get("centroid_northing_m"))) is not None
        ]
        heading = scope_heading(scope, str(group[0].get("quantity") or ""), centres, areas)
        for shell in group:
            shell.update(heading)


#: The quantities every shell of which the view opens with (the owner's opening view of 12
#: November 2026): a 3-D IP model's chargeability at every level its run drew, its chargeable
#: thresholds and its percentiles, and a joint model's chargeable ground split by the resistivity,
#: both classes. Conductors and resistors open hidden; a magnetic model opens with the levels its
#: view declares shown (``magnetic_levels``).
OPEN_QUANTITIES = frozenset({"chargeability", "chargeable_conductive", "chargeable_resistive"})
#: The magnetic quantities whose shells the view lists only at its declared levels.
MAGNETIC_QUANTITIES = ("susceptibility", "mvi_amplitude")


def open_shells(
    shells: Sequence[dict],
    magnetic: Sequence[Any] = (),
    hidden_runs: Mapping[str, str] | None = None,
) -> None:
    """The shells the view opens with: every chargeability shell of each 3-D IP model and both
    classes of its chargeable ground by resistivity (``OPEN_QUANTITIES``), and each magnetic
    model's shells at the levels ``magnetic`` (the view's ``magnetic_shells``) declares shown.
    These open even where their campaign or fit keeps them from planning, as a diagnostic
    magnetic model's does; every other shell opens hidden, so the conductors, the resistors and
    the magnetic levels declared hidden are one click away. A shell of a run whose id matches a
    pattern of ``hidden_runs`` (the view's) opens hidden whatever it is, and records why.

    Each quantity of an inversion also has a leading shell (``leading``), which the layer list
    shows at the inversion's head, shown or not, while its other levels wait under its further
    thresholds: the shell at its first fixed level where it has one, else at its 90th
    percentile. So a conductor or resistor shell, which opens hidden, is still one click away
    rather than behind the further thresholds."""

    groups: dict[str, list[dict]] = {}
    for shell in shells:
        groups.setdefault(str(shell.get("scope") or ""), []).append(shell)
    for group in groups.values():
        for shell in group:
            declared = _declared_level(shell, magnetic)
            shown = _shell_kind(shell)[0] in OPEN_QUANTITIES or bool(
                declared is not None and declared.shown
            )
            held = next(
                (
                    basis
                    for pattern, basis in (hidden_runs or {}).items()
                    if fnmatch.fnmatchcase(str(shell.get("run_id") or ""), pattern)
                ),
                None,
            )
            if held is not None:
                shown = False
                shell["hidden_at_opening"] = held
            shell["visible_default"] = shown
            if shown:
                shell["shown_despite_exclusion"] = True
        for quantity in dict.fromkeys(_shell_kind(shell)[0] for shell in group):
            lead = _first_shell(group, quantity, "absolute", None) or _first_shell(
                group, quantity, "percentile", 90.0
            )
            for shell in group:
                if _shell_kind(shell)[0] == quantity:
                    shell["leading"] = shell is lead


def magnetic_levels(
    shells: Sequence[dict], magnetic: Sequence[Any], modelled: dict[str, dict[str, Any]]
) -> tuple[list[dict], list[dict]]:
    """Of each magnetic model's shells, those at the levels the view declares (``magnetic``, its
    ``magnetic_shells``: a quantity and a fixed level in SI), and every other shell; a magnetic
    shell at any other level, a percentile among them, is not listed in the view (it stays in its
    run, package and QGIS project). Fixed levels in SI read alike in every model, area and licence,
    where a percentile is relative to its own model.

    ``modelled`` names each magnetic inversion the view draws (its ``scope``) with the quantities
    it modelled and its heading (``scope_area``, ``scope_method``, ``run_id``). For each declared
    level of a modelled quantity the inversion has no shell at (a smooth model in a weakly
    magnetic area may not reach 0.01 SI), a note says so; nothing is drawn in its place."""

    kept, found, headings = [], set(), {}
    for shell in shells:
        # The heading its shells gave an inversion stands before the shells are narrowed.
        headings.setdefault(
            str(shell.get("scope") or ""),
            {key: shell[key] for key in ("scope_area", "scope_method") if key in shell},
        )
        quantity = _shell_kind(shell)[0]
        if quantity not in MAGNETIC_QUANTITIES:
            kept.append(shell)
            continue
        declared = _declared_level(shell, magnetic)
        if declared is not None:
            kept.append(shell)
            found.add((str(shell.get("scope") or ""), quantity, float(declared.level_si)))
    absent = [
        {
            "scope": scope,
            "run_id": heading["run_id"],
            **{
                key: value
                for key, value in (headings.get(scope) or heading).items()
                if key in ("scope_area", "scope_method")
            },
            "quantity": level.quantity,
            "level": float(level.level_si),
            "unit": "SI",
        }
        for scope, heading in modelled.items()
        for level in magnetic
        if level.quantity in heading["quantities"]
        and (scope, level.quantity, float(level.level_si)) not in found
    ]
    return kept, absent


def magnetic_models(
    run: Path, run_id: str, areas: Sequence[tuple[str, Any]]
) -> dict[str, dict[str, Any]]:
    """Each inversion scope of a magnetics run (its ``scope`` as the view names its shells) with
    the quantities it modelled (``MODEL_VOLUMES``), its ``run_id`` and the heading its survey
    coverage gives it (``scope_heading``), which stands where none of its shells is drawn."""

    found = {}
    for scope_dir in sorted(path for path in (Path(run) / "inversion").glob("*") if path.is_dir()):
        scope = scope_dir.name
        quantities = {
            quantity
            for quantity, stem, _ in MODEL_VOLUMES
            if (scope_dir / f"{scope}_{stem}_v01.vtu").is_file()
        }
        if not quantities:
            continue
        footprint = _scope_footprint(scope_dir, scope)
        centres = (
            [footprint.centroid.coords[0]]
            if footprint is not None and not footprint.is_empty
            else []
        )
        found[f"{run_id}: {scope}"] = {
            "quantities": quantities,
            "run_id": run_id,
            **scope_heading(scope, next(iter(sorted(quantities))), centres, areas),
        }
    return found


def _declared_level(shell: dict, magnetic: Sequence[Any]):
    """The view's declared magnetic level a shell is drawn at, or ``None``."""

    quantity, kind, _ = _shell_kind(shell)
    level = optional_finite(shell.get("level"))
    if kind != "absolute" or level is None:
        return None
    return next(
        (
            item
            for item in magnetic
            if item.quantity == quantity and math.isclose(level, item.level_si, rel_tol=1e-6)
        ),
        None,
    )


def scope_heading(scope: str, quantity: str, centres, areas: Sequence[tuple[str, Any]]) -> dict:
    """How the page heads an inversion: the area nearest its ``centres`` (easting, northing
    points) and the survey or model it inverted, from its first ``quantity`` and its ``scope``."""

    from shapely.geometry import Point

    quantity = quantity.casefold()
    method = (
        "3-D IP"
        if quantity == "chargeability"
        else "3-D IP conductors"
        if quantity == "conductivity"
        else "3-D IP resistors"
        if quantity == "resistivity"
        else "3-D IP chargeable ground by resistivity"
        if quantity in CLASS_QUANTITIES
        else "ground magnetics"
        if "GROUND" in scope
        else "airborne magnetics"
        if "MAG_" in scope
        else "magnetics"
    )
    heading: dict[str, Any] = {"scope_method": method}
    centres = [tuple(point) for point in centres]
    if centres and areas:
        centre = Point(np.mean(centres, axis=0))
        heading["scope_area"] = min(areas, key=lambda item: item[1].distance(centre))[0]
    return heading


#: The ground's opacity over the shells, sections, surfaces and holes beneath it when the page
#: opens, so they show through it; elsewhere the ground is opaque. The page's ground opacity
#: control, which opens at 1, scales it and the opacity of the rest of the ground alike.
GROUND_OPACITY_OVER_SOLIDS = 0.3
#: The areas' outlines in the view: a dotted black line, in every licence's view (the owner's
#: choice of 24 November 2026), its dots keeping their size on the screen; the packages' maps
#: keep their own dark green (``map_sheets.AREA_COLOUR``).
AREA_OUTLINE_COLOUR = "#000000"
AREA_OUTLINE_STYLE = "dotted"


def open_drape(drapes: Sequence[dict]) -> None:
    """The one ground image the view opens with, since the page shows one at a time, drawn at
    the ground opacity's full 1 and at ``GROUND_OPACITY_OVER_SOLIDS`` over what lies beneath the
    ground: the Sentinel-2 natural-colour image shaded by the terrain
    (``scene_imagery.relief_shaded``; the owner's request of 16 November 2026), else the terrain
    hillshade (the owner's choice of 12 November 2026), else the licence's own geological map
    (the first declared for no area). Every other image (the plain hillshade and natural colour,
    the geological maps, the magnetic grids, satellite, mineral-system and zonation maps) opens
    hidden, one choice away in its ground image list (the magnetic grids' under Magnetics)."""

    from mining_pipeline.products.geology_map import GROUP

    opening = (
        next((drape for drape in drapes if drape.get("shaded_by_terrain")), None)
        or next((drape for drape in drapes if drape.get("role") == "terrain_context"), None)
        or next(
            (drape for drape in drapes if drape.get("group") == GROUP and not drape.get("area")),
            None,
        )
    )
    for drape in drapes:
        drape["visible_default"] = drape is opening


def _shell_kind(shell: dict) -> tuple[str, str, float | None]:
    return (
        str(shell.get("quantity") or "").casefold(),
        str(shell.get("level_kind") or "percentile"),
        finite_float(shell.get("percentile")),
    )


def _first_shell(
    group: Sequence[dict], quantity: str, level_kind: str, percentile: float | None
) -> dict | None:
    """An inversion's shell of ``quantity`` at the kind of level given: its first fixed level
    by rank, or the percentile given."""

    matching = [
        shell
        for shell in group
        if _shell_kind(shell)[:2] == (quantity, level_kind)
        and (percentile is None or _shell_kind(shell)[2] == percentile)
    ]
    return min(matching, key=lambda shell: int(shell.get("rank") or 0)) if matching else None


def _scope_footprint(scope_dir: Path, scope: str):
    """The survey coverage of a scope's block from its run's campaign data, or ``None``.

    A scope named after a survey block (``block_MAG_B03``) takes that block's coverage. A run of
    one area inverts one scope named after the area (``block_GROUND_Sant``, ``block_Khargant``),
    while its campaign data name the survey blocks it read (``GROUND-B01``, ``MAG-B01``), so no
    block matches; that scope covers the run's whole survey, whose coverage it takes. A run of
    several scopes gets no such fallback, since its whole coverage is not any one scope's. The
    footprint places a model the view draws no shell of under its area (``magnetic_models``)
    and bounds the shells the view contours again from a scope's models (``model_shells``), as
    the run bounds its own by its survey."""

    import pyogrio

    inverted = scope_dir.parent.name == "inversion"
    run = scope_dir.parents[1] if inverted else scope_dir.parent
    block = scope.removeprefix("block_").replace("_", "-")
    alone = inverted and [path for path in scope_dir.parent.iterdir() if path.is_dir()] == [
        scope_dir
    ]
    whole = []
    for data in sorted(run.glob("*_Magnetic_Campaign_Data_v01.gpkg")):
        held = {str(name) for name, _ in pyogrio.list_layers(data)}
        for layer in ("survey_coverage", "ground_magnetic_coverage"):
            if layer not in held:
                continue
            coverage = pyogrio.read_dataframe(data, layer=layer)
            if "block_id" not in coverage:
                continue
            own = coverage[coverage.block_id.astype(str) == block]
            if len(own):
                return own.geometry.union_all()
            whole.append(coverage.geometry.union_all())
    if alone and whole:
        from shapely.ops import unary_union

        return unary_union(whole)
    return None


def section_layers(line, section, terrain, *, visible: bool) -> list[dict]:
    """A 2.5-D section hung below its line as two textured curtains, chargeability and
    resistivity, each on the line's own stretch in full colour with the run's depth of
    investigation as a black line (:func:`doi_trace`).

    The image is the IP package's display grid read in depth below the inversion's surface, and
    the curtain hangs it the same depth below the view's terrain, so the section's top meets the
    ground the holes and shells are drawn on. Each of its pixels takes the section pixel holding
    its centre, interpolated between the model's cell centres as the packages draw it, each
    column's uppermost cell drawn up to the ground (``ip_section_display.line_section``), and the
    page draws it by nearest pixel, so the curtain shows the section's own pixels, its DOI line
    unblended and no gap under its top edge.
    """

    x, z = np.asarray(section.x, float), np.asarray(section.z, float)
    ground = np.asarray(section.ground, float)
    step = float(z[1] - z[0]) if len(z) > 1 else 2.5
    deepest = float(np.nanmax(ground - z.min()))
    depths = np.arange(0.0, deepest, step)
    centres = ground[None, :] - (depths[:, None] + step / 2)
    rows = np.floor((centres - z[0]) / step + 0.5).astype(int)
    inside = (rows >= 0) & (rows < len(z))
    columns = np.broadcast_to(np.arange(len(x))[None, :], rows.shape)
    stations = line.stations.station_m.to_numpy(float)
    eastings = np.interp(x, stations, line.stations.easting.to_numpy(float))
    northings = np.interp(x, stations, line.stations.northing.to_numpy(float))
    picked = np.unique(np.linspace(0, len(x) - 1, min(SECTION_COLUMNS, len(x))).round().astype(int))
    top = np.asarray(terrain(eastings[picked], northings[picked]), float)
    top = np.where(np.isfinite(top), top, ground[picked])
    bottom = top - len(depths) * step
    points = np.empty((2 * len(picked), 3))
    points[0::2] = np.c_[eastings[picked], northings[picked], top]
    points[1::2] = np.c_[eastings[picked], northings[picked], bottom]
    u = (picked + 0.5) / len(x)
    uv = np.empty((2 * len(picked), 2))
    uv[0::2] = np.c_[u, np.zeros(len(picked))]
    uv[1::2] = np.c_[u, np.ones(len(picked))]
    k = np.arange(len(picked) - 1) * 2
    faces = np.r_[np.c_[k, k + 1, k + 2], np.c_[k + 1, k + 3, k + 2]]
    layers = []
    for name, title in (("chargeability", "chargeability"), ("resistivity", "resistivity")):
        field = np.asarray(section.fields[name], float)
        values = np.where(inside, field[np.clip(rows, 0, len(z) - 1), columns], np.nan)
        rgba = color_ramps.colourize(values, section.scales[name])
        trace = doi_trace(depths, ground - np.asarray(section.doi[name], float))
        rgba[trace & (rgba[..., 3] > 0)] = DOI_LINE_RGBA
        layers.append(
            textured_mesh(
                f"{line.line_id} {title}",
                f"IP sections: {title}",
                points,
                faces,
                uv,
                rgba,
                legend=legend(
                    section.scales[name],
                    note=f"Each line on its own 2nd-98th percentile stretch ({line.run_id}); "
                    "the black line is the run's depth of investigation. Interpolated linearly "
                    "between cell centres for display (resistivity in log10); the values are "
                    "the model's cells'.",
                ),
                visible=visible and name == "chargeability",
                nearest=True,
            )
        )
    return layers


def doi_trace(depths: np.ndarray, doi_depths: np.ndarray) -> np.ndarray:
    """The cells of a hung section's image (depth rows by columns) its DOI line passes through:
    in each column the first row at or below the DOI depth, joined down or up to the next
    column's so the line has no gaps where the DOI steps. A column without a DOI has none."""

    rows = np.searchsorted(depths, doi_depths)
    held = np.isfinite(doi_depths) & (rows < len(depths))
    trace = np.zeros((len(depths), len(doi_depths)), bool)
    for column in np.flatnonzero(held):
        low = high = rows[column]
        if column + 1 < len(rows) and held[column + 1]:
            low, high = min(low, rows[column + 1]), max(high, rows[column + 1])
        trace[low : high + 1, column] = True
    return trace


def line_overlay(lines: Sequence[Any]) -> dict | None:
    """The IP lines as labelled ground ribbons, whose labels the page ranks as lines' names
    (``label_role``), after the areas' and the deposit bodies'."""

    rings = [
        {
            "pts": np.c_[line.stations.easting, line.stations.northing].tolist(),
            "cls": "line",
            "label": line.line_id,
            "title": f"{line.line_id}, run {line.run_id}",
        }
        for line in lines
        if len(line.stations) > 1
    ]
    if not rings:
        return None
    colour = list(color_ramps.sample(color_ramps.palette_of("chargeability"), 0.75))
    return {
        "name": "IP lines",
        "title": "IP lines",
        "role": "observation",
        "label_role": "line",
        "classes": [{"key": "line", "label": "DC/IP line", "colour": colour, "count": len(rings)}],
        "rings": rings,
        "visible_default": True,
    }


def outline_overlay(
    name: str,
    outlines: Sequence[tuple[str, Any]],
    colour: str,
    *,
    line_style: str | None = None,
) -> dict | None:
    """Named outlines (the areas a package draws) as ground ribbons, one class per outline,
    whose labels the page ranks as areas' names (``label_role``), above every other label;
    ``line_style`` ``dotted`` draws them as a dotted line (``AREA_OUTLINE_STYLE``)."""

    from mining_pipeline.products.scene_compose import outline_rings

    classes, rings = [], []
    for label, geometry in outlines:
        parts = outline_rings(geometry)
        if not parts:
            continue
        classes.append(
            {
                "key": label,
                "label": label,
                "colour": list(color_ramps.hex_to_rgb(colour)),
                "count": len(parts),
            }
        )
        rings += [
            {"pts": [[float(a), float(b)] for a, b in ring], "cls": label, "label": label}
            for ring in parts
        ]
    if not rings:
        return None
    return {
        "name": name,
        "title": name,
        "role": "interpretation",
        "label_role": "area",
        **({"line_style": line_style} if line_style else {}),
        "classes": classes,
        "rings": rings,
        "visible_default": True,
    }


def area_overlay(areas: Sequence[tuple[str, Any]]) -> dict | None:
    """The view's Areas layer: the named areas' outlines as a dotted black line
    (``AREA_OUTLINE_COLOUR``, ``AREA_OUTLINE_STYLE``)."""

    return outline_overlay("Areas", areas, AREA_OUTLINE_COLOUR, line_style=AREA_OUTLINE_STYLE)


def geochemistry_layers(population, elements: Sequence[str], terrain, *, visible) -> list[dict]:
    """One point layer per mapped element of a population: each detected sample on the
    population's own concentration stretch, a sample below detection in grey, and one above the
    population's fence drawn larger, as the geochemistry package rings it."""

    values = population.values
    layers = []
    for element in elements:
        rows = values[values.element == element]
        if rows.empty:
            continue
        censored = rows.censored.astype(bool).to_numpy()
        measured = pd.to_numeric(rows.value_ppm, errors="coerce").to_numpy(float)
        detected = ~censored & np.isfinite(measured)
        style = color_ramps.quantity_style("concentration_ppm", unit="ppm")
        scale = color_ramps.resolve_scale(style, measured[detected])
        position = color_ramps.normalize(np.where(detected, measured, np.nan), scale).filled(np.nan)
        swatch = np.where(
            detected & np.isfinite(position),
            1 + np.minimum(np.floor(np.nan_to_num(position) * STRIP), STRIP - 1),
            0,
        ).astype(int)
        fence = population.fence(element)
        above = detected & (measured > fence) if fence is not None else np.zeros(len(rows), bool)
        e, n = rows.easting.to_numpy(float), rows.northing.to_numpy(float)
        ground = np.asarray(terrain(e, n), float)
        keep = np.isfinite(e) & np.isfinite(n) & np.isfinite(ground)
        if not keep.any():
            continue
        radius = np.where(above, FENCE_RADIUS_M, POINT_RADIUS_M)[keep]
        points, faces, index = _markers(np.c_[e, n, ground][keep], radius)
        u = (swatch[keep][index] + 0.5) / (STRIP + 1)
        uv = np.c_[u, np.full(len(u), 0.5)]
        strip = np.vstack(
            [
                np.asarray(BELOW_DETECTION_RGB, float)[None, :],
                np.asarray(color_ramps.sample_colours(scale.palette, STRIP), float) * 255,
            ]
        )
        rgba = np.concatenate([np.round(strip), np.full((STRIP + 1, 1), 255.0)], axis=1)
        layer = textured_mesh(
            f"{population.name}: {element}",
            f"Surface samples: {element}",
            points,
            faces,
            uv,
            rgba.astype(np.uint8)[None, :, :],
            legend=legend(
                scale,
                note=f"{population.method}; the population's own stretch. Grey: below "
                "detection. Larger: above the population's fence"
                + (f" ({fence:.4g} ppm)." if fence is not None else " (none drawn)."),
            ),
            visible=visible and element == elements[0],
            nearest=True,
        )
        # The page grows the markers far off so that none shrinks below a few pixels; it reads
        # them four vertices a marker (``_markers``) and keeps the larger ones larger by this,
        # the smallest marker's size.
        layer["marker_radius_m"] = float(radius.min())
        layers.append(layer)
    return layers


def _markers(centres: np.ndarray, radius: np.ndarray):
    """A small tetrahedron standing on each ground point, its apex up; ``index`` maps vertices to
    points. Four corners and four faces a sample keep a layer of thousands of samples small: each
    element of a population needs its own markers, sized by that element's fence.

    The corners are written four to a marker, in order, around the marker's centre, which stands
    a third of ``radius`` above its ground point: the page relies on that layout to grow each
    marker about its ground point far off (``marker_radius_m``)."""

    # A regular tetrahedron of unit circumradius, apex up and its base a third of that below.
    third, side = 1.0 / 3.0, np.sqrt(8.0) / 3.0
    unit = np.array(
        [
            [0.0, 0.0, 1.0],
            [side, 0.0, -third],
            [-side / 2, side * np.sqrt(3.0) / 2, -third],
            [-side / 2, -side * np.sqrt(3.0) / 2, -third],
        ]
    )
    shape = np.array([[0, 1, 2], [0, 2, 3], [0, 3, 1], [1, 3, 2]])
    lifted = centres + np.c_[np.zeros((len(centres), 2)), radius / 3]
    points = (lifted[:, None, :] + unit[None, :, :] * radius[:, None, None]).reshape(-1, 3)
    faces = (shape[None, :, :] + 4 * np.arange(len(centres))[:, None, None]).reshape(-1, 3)
    return points, faces, np.repeat(np.arange(len(centres)), 4)


def assemblage_channels(table: pd.DataFrame, labels: dict[str, str]) -> dict[str, list[dict]]:
    """Per hole, one categorical log channel per alteration assemblage the database read:
    present, or not logged where the hole's log does not write the minerals that decide it."""

    out: dict[str, list[dict]] = {}
    if table.empty or "status" not in table:
        return out
    for (hole, name), rows in table.groupby(["hole_id", "assemblage"], sort=False):
        rows = rows[rows.status.isin(["present", "not_logged"])]
        intervals = [
            {
                "from_m": float(row["from_m"]),
                "to_m": float(row["to_m"]),
                "value": "present" if row["status"] == "present" else "not logged",
                "source": "Log_Assemblages.csv",
                "method": "Read from the logged intensities by the declared assemblage rule",
            }
            for row in rows.to_dict("records")
            if float(row["to_m"]) > float(row["from_m"])
        ]
        if intervals:
            out.setdefault(str(hole), []).append(
                {
                    "key": f"assemblage_{name}",
                    "label": f"Alteration: {labels.get(str(name), str(name))} (logged)",
                    "type": "categorical",
                    "intervals": intervals,
                }
            )
    return out


def model_check_channels(table: pd.DataFrame) -> dict[str, list[dict]]:
    """Per hole, one categorical channel per comparison and model source a
    ``drilling.model-check`` run read, each interval labelled with its verdict. Two sources of
    one quantity (a 2.5-D section and a 3-D model) judge the same ground separately, so each
    keeps its own channel rather than overlapping in one."""

    out: dict[str, list[dict]] = {}
    if table.empty:
        return out
    keys = (
        ["hole_id", "comparison", "source"]
        if "comparison" in table
        else ["hole_id", "quantity", "source"]
    )
    for (hole, comparison, source), rows in table.groupby(keys, sort=False):
        intervals = []
        for row in rows.to_dict("records"):
            if not float(row["to_m"]) > float(row["from_m"]):
                continue
            verdict = str(row["verdict"])
            intervals.append(
                {
                    "from_m": float(row["from_m"]),
                    "to_m": float(row["to_m"]),
                    "value": VERDICT_LABELS.get(verdict, verdict.replace("_", " ")),
                    "source": f"{MODEL_CHECK_TABLE}: {row['source']}",
                    "method": f"peak {_number(row['peak'])} against {_number(row['threshold'])}; "
                    f"inside the DOI: {row['inside_doi']}"
                    + (
                        f"; ensemble members reaching it: {_number(row['ensemble_agreement'])}"
                        if pd.notna(row.get("ensemble_agreement"))
                        else ""
                    ),
                    "notes": "" if pd.isna(row["logged"]) else str(row["logged"]),
                }
            )
        if intervals:
            out.setdefault(str(hole), []).append(
                {
                    "key": "model_check_"
                    + re.sub(r"[^A-Za-z0-9]+", "_", f"{comparison}_{source}").strip("_"),
                    "label": f"Model check: {comparison} ({source})",
                    "type": "categorical",
                    "intervals": intervals,
                }
            )
    return out


#: Register units of a historical analysis and the factor to the ppm the database logs use.
PPM_PER_UNIT = {"ppm": 1.0, "g/t": 1.0, "%": 1.0e4, "ppb": 1.0e-3}
HISTORICAL_SURVEY = (
    "No downhole survey: the nominal straight path the drilling specification's calculation "
    "spreads its plausible positions around."
)
#: What the details of a historical hole drawn as its collar only say of its depth.
COLLAR_ONLY_RECORD = (
    "Depth never recorded: no register, map or sample gives how deep the hole went, so it is "
    "drawn as its collar only, with nothing below the ground."
)


def historical_holes(
    supports, *, held: frozenset[str] = frozenset()
) -> tuple[list[dict], list[dict], dict[str, str]]:
    """The historical holes of drilling specifications (``hole_support.DrillHoleSupport``), in
    the drill-log specification's form: the holes, their logs, and the specification each came
    from. A hole of ``held``, drawn from a register of record (:func:`register_holes`), is left
    to it.

    A specification places a hole with its own area's position controls, so a hole two of them
    read is drawn once, from the first given. Its logs are the class its specification reads
    from each logged interval, the recorded description beside it, and the register analyses
    the calculation composites (one value per sample, by the declared preferred method) in ppm.
    A hole located but with no recorded depth is drawn as its collar only (:func:`_collar_hole`),
    where no specification draws its whole path.
    """

    holes: list[dict] = []
    logs: list[dict] = []
    origin: dict[str, str] = {}
    for support in supports:
        source = Path(support.specification).name
        classes, analyses = support.evidence.classes, support.evidence.analyses
        for row in support.collars.itertuples():
            hole = str(row.hole_id)
            if row.role != "historical" or hole in origin or hole in held:
                continue
            origin[hole] = source
            holes.append(
                _traced_hole(
                    hole,
                    e=float(row.easting),
                    n=float(row.northing),
                    z=float(row.rl_m),
                    depth_m=float(row.depth_m),
                    azimuth_deg=float(row.azimuth_deg),
                    dip_deg=float(row.dip_deg),
                    position_basis=f"{row.position_basis} ({source})",
                    elevation_basis=str(row.elevation_basis),
                    path_basis=str(row.path_basis),
                )
            )
            rows = classes[classes.hole_id == hole]
            channels = _class_channel(
                rows.assign(class_name=rows.class_name.where(rows.class_index >= 0)),
                key="historical_log_class",
                label="Historical log: class read from the description",
                method=f"class read from the description by {source}",
            )
            channels += _analysis_channels(analyses[analyses.hole_id == hole])
            if channels:
                logs.append({"hole_id": hole, "channels": channels})
    for support in supports:
        source = Path(support.specification).name
        for row in support.depthless.itertuples():
            hole = str(row.hole_id)
            if hole in origin or hole in held:
                continue
            origin[hole] = source
            holes.append(
                _collar_hole(
                    hole,
                    e=float(row.easting),
                    n=float(row.northing),
                    z=float(row.rl_m),
                    position_basis=f"{row.position_basis} ({source})",
                    elevation_basis=str(row.elevation_basis),
                )
            )
    return holes, logs, origin


def _traced_hole(
    hole: str,
    *,
    e: float,
    n: float,
    z: float,
    depth_m: float,
    azimuth_deg: float,
    dip_deg: float,
    position_basis: str,
    elevation_basis: str,
    path_basis: str,
) -> dict:
    """A historical hole on its nominal straight path, in the drill-log specification's form."""

    return {
        "id": hole,
        "kind": "historical",
        "e": e,
        "n": n,
        "z": z,
        "depth_m": depth_m,
        "position_basis": position_basis,
        "elevation_basis": elevation_basis,
        "survey_record": HISTORICAL_SURVEY,
        "path_basis": path_basis,
        "surveys": [
            {
                "depth_m": 0.0,
                "azimuth_deg": azimuth_deg % 360.0,
                "dip_deg_below_horizontal": dip_deg,
            }
        ],
    }


def _collar_hole(
    hole: str, *, e: float, n: float, z: float, position_basis: str, elevation_basis: str
) -> dict:
    """A historical hole whose depth was never recorded, in the drill-log specification's form:
    its collar alone, which the page marks on the ground and names as any hole
    (``drill_style.drillhole_path``)."""

    return {
        "id": hole,
        "kind": "historical",
        "collar_only": True,
        "e": e,
        "n": n,
        "z": z,
        "position_basis": position_basis,
        "elevation_basis": elevation_basis,
        "survey_record": COLLAR_ONLY_RECORD,
    }


def register_holes(placed, rock_units, terrain) -> dict[str, Any]:
    """The historical holes of a register of record (``historical_check.place_historical``),
    each placed by the drill specification its placement names, as the deposit check places
    them: the ``holes``, their ``logs`` and the specification each came from (``origin``), in
    :func:`historical_holes`' form, the register's holes not drawn with why (``not_placed``),
    and every hole any placement's reading locates on its maps or field fixes, listed or not,
    with the first such placement and where it puts the hole (``located``).

    Every hole a placement lists and locates is drawn: on its nominal straight path where its
    depth is recorded, as its collar only (:func:`_collar_hole`) where it is not. Its log is the
    register's descriptions, each classed into the first of ``rock_units`` whose word it holds
    (``historical_check.classify_descriptions``), and its analyses the register's, composited
    by the declared preferred method, in ppm. A register hole no placement lists, or whose
    placement does not locate it, is not drawn. ``terrain`` collars every hole.
    """

    from mining_pipeline.core.drilling.historical_check import classify_descriptions
    from mining_pipeline.core.drilling.hole_support import ELEVATION_BASIS, nominal_path, path_basis

    holes: list[dict] = []
    logs: list[dict] = []
    origin: dict[str, str] = {}
    not_placed: dict[str, str] = {}
    method = f"rock unit read from the description by the rock units declared with {placed.register.name}"
    for item in placed.placements:
        source = item.path.name
        evidence = item.evidence
        positions = evidence.positions()
        depthless = {str(row["hole_id"]): row for row in evidence.depthless.to_dict("records")}
        for hole in item.placement.holes:
            position = positions.get(hole)
            if position is None and hole in depthless:
                row = depthless[hole]
                e, n = float(row["easting"]), float(row["northing"])
                z = float(np.asarray(terrain(np.array([e]), np.array([n])), float).ravel()[0])
                if not math.isfinite(z):
                    not_placed[hole] = f"{source}: its collar lies off the view's terrain"
                    continue
                origin[hole] = source
                holes.append(
                    _collar_hole(
                        hole,
                        e=e,
                        n=n,
                        z=z,
                        position_basis=f"{row['position_basis']} ({source})",
                        elevation_basis=ELEVATION_BASIS,
                    )
                )
                continue
            if position is None:
                not_placed[hole] = item.unlocated(hole)
                continue
            try:
                path = nominal_path(position, terrain)
            except ValueError as exc:
                not_placed[hole] = f"{source}: {exc}"
                continue
            origin[hole] = source
            holes.append(
                _traced_hole(
                    hole,
                    e=position.easting,
                    n=position.northing,
                    z=float(path[0, 2]),
                    depth_m=position.length_m,
                    azimuth_deg=position.azimuth_deg,
                    dip_deg=position.dip_deg,
                    position_basis=f"{position.basis} ({source})",
                    elevation_basis=ELEVATION_BASIS,
                    path_basis=path_basis(position),
                )
            )
            classed = classify_descriptions(
                evidence.classes[evidence.classes.hole_id.astype(str) == hole], rock_units
            )
            channels = _class_channel(
                classed.rename(
                    columns={"unit": "class_name", "code": "text", "code_source": "source"}
                ),
                key="historical_rock_unit",
                label="Historical log: rock unit read from the description",
                method=method,
            )
            channels += _analysis_channels(
                evidence.analyses[evidence.analyses.hole_id.astype(str) == hole]
            )
            if channels:
                logs.append({"hole_id": hole, "channels": channels})
    for hole in placed.unlisted():
        not_placed[hole] = f"no placement lists it (in {placed.register.name})"
    located = {
        str(row["hole_id"]): (item.path.name, float(row["easting"]), float(row["northing"]))
        for item in reversed(placed.placements)
        for frame in (item.evidence.holes, item.evidence.depthless)
        for row in frame.to_dict("records")
    }
    return {
        "holes": holes,
        "logs": logs,
        "origin": origin,
        "not_placed": not_placed,
        "located": located,
    }


def _class_channel(rows: pd.DataFrame, *, key: str, label: str, method: str) -> list[dict]:
    """The logged intervals as a categorical channel of their ``class_name``, "not classed"
    where it is missing, each with its recorded description (``text``) beside it."""

    intervals = [
        {
            "from_m": float(row["from_m"]),
            "to_m": float(row["to_m"]),
            "value": "not classed"
            if pd.isna(row["class_name"]) or not str(row["class_name"])
            else str(row["class_name"]).replace("_", " "),
            "source": str(row.get("source") or "historical log"),
            "method": method,
            "notes": "" if pd.isna(row.get("text")) else str(row["text"]),
        }
        for row in rows.to_dict("records")
        if float(row["to_m"]) > float(row["from_m"])
    ]
    if not intervals:
        return []
    return [{"key": key, "label": label, "type": "categorical", "intervals": intervals}]


def _analysis_channels(rows: pd.DataFrame) -> list[dict]:
    if rows.empty:
        return []
    if "composited" in rows:
        rows = rows[rows.composited.astype(bool)]
    channels = []
    for (element, unit), group in rows.groupby(["element", "unit"], sort=True):
        factor = PPM_PER_UNIT.get(str(unit))
        shown = "ppm" if factor is not None else str(unit)
        factor = factor or 1.0
        intervals = []
        for row in group.sort_values("from_m").to_dict("records"):
            if not float(row["to_m"]) > float(row["from_m"]):
                continue
            censored = bool(row.get("censored"))
            limit = finite_float(row.get("detection_limit"))
            if censored:
                qualifier = f"<{limit * factor:g} {shown}" if math.isfinite(limit) else "<DL"
            else:
                qualifier = ""
            intervals.append(
                {
                    "from_m": float(row["from_m"]),
                    "to_m": float(row["to_m"]),
                    "value": None if censored else float(row["value"]) * factor,
                    "qualifier": qualifier,
                    "sample_id": str(row.get("sample_id") or ""),
                    "source": str(row.get("source") or "historical analysis"),
                    "method": str(row.get("method") or ""),
                    "notes": "" if censored else f"register value {row['value']:g} {unit}",
                }
            )
        if intervals:
            key = re.sub(r"[^A-Za-z0-9]+", "_", f"{element}_{shown}").strip("_").casefold()
            channels.append(
                {
                    "key": f"historical_{key}",
                    "label": f"{element}, historical register analyses",
                    "unit": shown,
                    "type": "numeric",
                    "intervals": intervals,
                }
            )
    return channels


#: How far above a trench's ribbon its logged zones are lifted, as a multiple of the ribbon's
#: own lift, so the zones are drawn over the trench rather than flickering against it.
ZONE_LIFT = 1.6


def trench_overlay(trenches: Sequence[dict], tables: Sequence[Path] = ()) -> dict | None:
    """Trenches (``id``, ``geometry``, optional ``status`` and ``source``) as labelled ground
    ribbons, with their logged zones (``trench_tables.trench_zones``) laid along them by
    chainage, metres from the first point of the line. The page names each trench at that first
    point whatever its size on the screen (``label_role``), as it names a dug trench."""

    from matplotlib.colors import to_rgb
    from shapely.ops import substring

    from mining_pipeline.core.drilling.hole_support import TRENCH_COLOUR
    from mining_pipeline.core.drilling.trench_tables import trench_zones

    colours: dict[str, tuple[str, list[float]]] = {"trench": ("trench", list(TRENCH_COLOUR))}
    counts: dict[str, int] = {"trench": 0}
    rings = []
    folders = tuple(Path(table) for table in tables)
    for trench in trenches:
        line = trench["geometry"]
        if line is None or line.is_empty:
            continue
        status = f" ({trench['status']})" if trench.get("status") else ""
        source = f"; {trench['source']}" if trench.get("source") else ""
        rings.append(
            {
                "pts": [[float(x), float(y)] for x, y, *_ in line.coords],
                "cls": "trench",
                "label": trench["id"],
                "title": f"{trench['id']}{status}, {line.length:.0f} m{source}",
            }
        )
        counts["trench"] += 1
        zones, _ = trench_zones(folders, trench["id"])
        for start, end, name, colour in zones:
            if not end > start or start >= line.length:
                continue
            piece = substring(line, start, min(end, line.length))
            if piece.geom_type != "LineString" or piece.length <= 0:
                continue
            key = f"zone_{name}"
            colours.setdefault(key, (name, list(to_rgb(colour))))
            counts[key] = counts.get(key, 0) + 1
            rings.append(
                {
                    "pts": [[float(x), float(y)] for x, y, *_ in piece.coords],
                    "cls": key,
                    "label": "",
                    "title": f"{trench['id']} {name}, {start:g}-{end:g} m",
                    "lift": ZONE_LIFT,
                }
            )
    if not rings:
        return None
    return {
        "name": "Historical trenches",
        "title": "Historical trenches",
        "role": "observation",
        "label_role": "trench",
        "classes": [
            {"key": key, "label": label, "colour": colour, "count": counts[key]}
            for key, (label, colour) in colours.items()
        ],
        "rings": rings,
        "visible_default": True,
    }


def layer_area(
    areas: Sequence[tuple[str, Any]],
    *,
    declared: str | None = None,
    trace=None,
    start=None,
    within=None,
) -> str | None:
    """The sub-area the page's layer tree lists a layer under, or ``None`` for its licence-wide
    group, which holds the layers no single area does. ``areas`` are the view's named areas
    (``(name, outline)``) in the order the view declares them, the order the tree keeps.

    This is the one rule for every kind of layer, each placed by what it already records:

    - a shell by the area that heads its inversion (``scope_area``, the area nearest its shells,
      given by :func:`name_scopes`), which the page reads from the shell itself, so an inversion
      of any kind is listed under the area it is headed by;
    - a 2.5-D IP section by its line's ``declared`` area, which the line support records per
      line, where that is one of the view's areas, else by the area its ``trace`` runs furthest
      through;
    - a drill hole by the area holding its collar, a trench by the area holding its first point
      (``start``);
    - a sample population by the area holding every one of its samples, a draped image by the
      area holding its whole extent (``within``), or a geological map by the area it is
      ``declared`` for;
    - a geophysical grid's image by the one area more than half of whose ground its drawn cells
      cover (:func:`covered_area`, which ``magnetic_field_drapes`` gives as its ``declared``
      area), else as any draped image, so a survey of one area is listed under it and a survey
      over several areas licence-wide;
    - the outlines (areas, IP lines, candidate areas, trend axes) and the licence boundary span
      the licence, and are licence-wide without asking.

    Where two areas overlap, the one declared first takes the layer.
    """

    names: dict[str, str] = {}
    for name, _ in areas:
        names.setdefault(str(name).casefold(), name)
    named = names.get(str(declared or "").strip().casefold())
    if named is not None:
        return named
    if trace is not None and not trace.is_empty:
        reach = [(outline.intersection(trace).length, name) for name, outline in areas]
        length, name = max(reach, key=lambda item: item[0], default=(0.0, None))
        return name if length > 0 else None
    held = start if start is not None else within
    if held is None or held.is_empty:
        return None
    return next((name for name, outline in areas if outline.covers(held)), None)


def _number(value) -> str:
    try:
        number = float(value)
    except TypeError, ValueError:
        return str(value)
    return f"{number:.4g}" if math.isfinite(number) else "-"


def read_table(path: Path) -> pd.DataFrame:
    if not Path(path).is_file():
        return pd.DataFrame()
    try:
        return pd.read_csv(path, dtype={"hole_id": str})
    except pd.errors.EmptyDataError:
        return pd.DataFrame()


def write_facts(path: Path, facts: dict[str, Any]) -> Path:
    from mining_pipeline.core.datasets.atomic import atomic_bytes

    atomic_bytes(
        path, (json.dumps(facts, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()
    )
    return path
