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
given a depth stands as its collar only (``products.historical_holes``). Historical trenches lie
on the ground with their logged zones along them.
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
from mining_pipeline.products.scene_compose import ground_image, png_data_uri, textured_mesh
from mining_pipeline.products.scene_models import CLASS_QUANTITIES, MODEL_VOLUMES
from mining_pipeline.products.scene_value_drape import DrapeContours, surface_drape

__all__ = [
    "AREA_OUTLINE_COLOUR",
    "AREA_OUTLINE_STYLE",
    "GROUND_OPACITY_OVER_SOLIDS",
    "MAGNETIC_DRAPE_GRIDS",
    "MODEL_CHECK_TABLE",
    "LICENCE_WIDE_GROUND",
    "ONE_LEVEL_BASIS",
    "area_overlay",
    "assemblage_channels",
    "covered_area",
    "geochemistry_layers",
    "hillshade_drape",
    "layer_area",
    "licence_wide",
    "licence_wide_ground",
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
    "scope_heading",
    "section_layers",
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
    outlines: list[tuple[dict, dict]] | None = None,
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
    cells under different metadata tags.

    Each image is a surface (``ImageKind.SURFACE``, the owner's decision of 2 December 2026): a
    magnetic grid is an interpolated continuous surface, so the page draws it from its values
    between its cells' centres, contoured as the magnetics package contours it
    (:func:`magnetic_contours`, ``scene_value_drape``). Where ``outlines`` is a list, each drawn
    grid's contours as the magnetics package draws them (``magnetic_grids.grid_contours``) are
    appended to it as an outline layer beside its image, (image, layer), for the caller to name
    once the images' headings are final; the layer is hidden when the page opens and names the
    image whose contours it draws (``contours_of``), so the page leaves it undrawn over that
    image while it draws the same contours on the image itself."""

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
        note = f"{path.name} of run {label}, as the magnetics package draws it, between the cell centres."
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
        key = f"magnetics:{label}:{product}"
        image = {
            "name": f"{described.title} ({described.unit})",
            "group": survey,
            **({"area": area} if area is not None else {}),
            "run_id": label,
            "extent": extent,
            # A GeoTIFF band is north-row-first, as the drape's values are, and each cell of
            # the grid is one of them.
            **surface_drape(grid, extent, scale, contours=magnetic_contours(grid, scale), key=key),
            "role": "observation",
            "legend": legend(scale, note=note),
        }
        found.append(image)
        if outlines is not None:
            layer = magnetic_outline(grid, extent, scale, described.unit, transform.a)
            if layer is not None:
                outlines.append((image, layer | {"contours_of": key}))
    return found


#: What a magnetic grid's contour classes say: a contour, an index contour, and their spacing.
CONTOUR_LABEL = "contour every {0}"
INDEX_LABEL = "index contour every {0}"


def magnetic_contours(grid, scale) -> DrapeContours:
    """A magnetic grid's contours as the page draws them on the grid (``scene_value_drape``): at
    the levels the magnetics package contours it at (``between_centres.grid_levels`` over its
    colour stretch, as ``magnetic_grids.grid_contours``), every index contour heavier, in the
    sheets' dark greys, and below zero dashed where the grid is signed."""

    from mining_pipeline.products import between_centres, magnetic_grids

    levels = between_centres.grid_levels(grid, scale.minimum, scale.maximum)
    every = between_centres.display_standard().continuous_grids.index_every
    return DrapeContours(
        levels.levels,
        levels.index,
        colour=magnetic_grids.CONTOUR_COLOUR,
        heavier_colour=magnetic_grids.INDEX_COLOUR,
        dashed_below=0.0 if scale.normalization == "symmetric" else None,
        interval=levels.interval,
        heavier_interval=levels.interval * every if levels.interval is not None else None,
        outer_interval=levels.outer_interval,
        unit=magnetic_grids.unit_text(scale.unit),
    )


def magnetic_outline(grid, extent, scale, unit: str, cell_m: float) -> dict | None:
    """A magnetic grid's contours (``magnetic_grids.grid_contours``) as an unnamed outline
    layer of the view: the contours and the index contours as two classes in the sheets' colours,
    each line simplified within the processing standard's share of a cell."""

    from shapely.geometry import MultiLineString

    from mining_pipeline.products import between_centres, magnetic_grids

    west, south, east, north = extent
    contours = magnetic_grids.grid_contours(grid, (west, east, south, north), scale)
    if contours.interval is None or not contours.lines:
        return None
    rule = between_centres.display_standard().continuous_grids
    every = contours.interval * rule.index_every
    # The lines are gathered, not merged: they cross nothing, and merging thousands of them would
    # only node them again.
    parts = {
        kind: MultiLineString(
            [
                line
                for _level, index, geometry in contours.lines
                if index == (kind == "index")
                for line in geometry.geoms
            ]
        )
        for kind in ("contour", "index")
    }
    unit_words = magnetic_grids.unit_text(unit)
    return between_centres.outline_layer(
        "",
        [
            ("contour", CONTOUR_LABEL.format(f"{contours.interval:g}{unit_words}"),
             magnetic_grids.CONTOUR_COLOUR, parts["contour"]),
            ("index", INDEX_LABEL.format(f"{every:g}{unit_words}"),
             magnetic_grids.INDEX_COLOUR, parts["index"]),
        ],
        simplify_m=abs(float(cell_m)) * rule.scene_simplify_cells,
    )  # fmt: skip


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
    field, fit and DOI support, and the ground the run drew its products within (its block's
    survey coverage, or an area's own ground: :func:`_scope_footprint`), which also sets the
    sensitivity floor, so a shell carries the same qualification and keeps to the same ground it
    would have had the run drawn it. The cells its fits held at a bound are left out as the run
    leaves them out, read from the fields the models mark them in (``model_quality.HELD_FIELDS``).
    The surfaces are display geometry written beside the view; the sealed run is not touched.

    Only fixed levels are contoured, since the view lists no percentile shell of a magnetic
    model (``magnetic_levels``): the metadata's, with any of ``levels_si`` it does not record
    added, so a level keeps the rank its run gives it."""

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
    footprint, basis = _scope_footprint(scope_dir, scope)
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
        footprint_basis=basis,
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
    """Name each inversion by the area nearest its shells' centre, or as licence-wide where its
    footprint covers every area (:func:`licence_wide`), and the survey it inverted, so the page
    can head a run's shells with words rather than its run and block identifiers."""

    from shapely import wkt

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
        outline = next(
            (shell["footprint_wkt"] for shell in group if shell.get("footprint_wkt")), None
        )
        heading = scope_heading(
            scope,
            str(group[0].get("quantity") or ""),
            centres,
            areas,
            footprint=None if outline is None else wkt.loads(outline),
        )
        for shell in group:
            shell.update(heading)


def licence_wide(footprint, areas: Sequence[tuple[str, Any]]) -> bool:
    """Whether an inversion whose ``footprint`` this is models the licence rather than one of its
    areas: the view has at least two areas and the footprint covers more than ``AREA_COVER`` of
    the ground of every one of them, as a survey's grid is licence-wide by its cover
    (:func:`covered_area`). A model of a block or an area covers one area, or some, and is that
    area's or the nearest one's."""

    outlines = [
        outline
        for _, outline in areas
        if outline is not None and not outline.is_empty and outline.area > 0
    ]
    if footprint is None or footprint.is_empty or len(outlines) < 2:
        return False
    return all(
        footprint.intersection(outline).area > AREA_COVER * outline.area for outline in outlines
    )


#: How a licence-wide magnetic model is drawn beside the view's area models
#: (:func:`licence_wide_ground`), recorded on each of its shells as ``drawn_within_basis``.
LICENCE_WIDE_GROUND = (
    "A licence-wide model: drawn wherever it was inverted except in the ground the view's area "
    "models cover, which show that ground at their own detail, so the two are never drawn over "
    "each other (the owner's decision of 4 December 2026)."
)


def licence_wide_ground(shells: Sequence[dict]) -> None:
    """Bound the shells of each licence-wide magnetic model (``licence_wide``, given by
    :func:`name_scopes`) to its footprint less the ground the view's other magnetic models
    cover (``drawn_within_wkt``, with ``drawn_within_basis``), so the page opens with it shown
    over the whole licence, beyond the areas too, and leaves it out only where an area's own
    model shows the ground (the owner's decision of 4 December 2026). The solids and the
    certainty shells are contoured within that ground (``scene_solids.doi_solids``,
    ``scene_certainty``); the run's shells and footprint stay as they are. A view with no other
    magnetic model leaves the licence-wide one whole."""

    from shapely import wkt
    from shapely.ops import unary_union

    magnetic = [
        shell
        for shell in shells
        if _shell_kind(shell)[0] in MAGNETIC_QUANTITIES and shell.get("footprint_wkt")
    ]
    covered = {shell["footprint_wkt"] for shell in magnetic if not shell.get("licence_wide")}
    if not covered:
        return
    areas = unary_union([wkt.loads(outline) for outline in covered])
    ground: dict[str, str] = {}
    for shell in magnetic:
        if not shell.get("licence_wide"):
            continue
        outline = shell["footprint_wkt"]
        if outline not in ground:
            ground[outline] = wkt.loads(outline).difference(areas).wkt
        shell["drawn_within_wkt"] = ground[outline]
        shell["drawn_within_basis"] = LICENCE_WIDE_GROUND


#: The magnetic quantities whose shells the view lists only at its declared levels.
MAGNETIC_QUANTITIES = ("susceptibility", "mvi_amplitude")


def open_shells(
    shells: Sequence[dict],
    magnetic: Sequence[Any] = (),
    hidden_runs: Mapping[str, str] | None = None,
) -> None:
    """The shells the view opens with: one level of each quantity of each inversion (the owner's
    decision of 3 December 2026; every level before), each drawn solid. Each 3-D IP model's
    chargeability shells, its classes of chargeable ground by resistivity, its conductors and its
    resistors are listed at every level its run drew, and each magnetic model's shells at the
    levels ``magnetic`` (the view's ``magnetic_shells``) declares. The level a quantity opens at
    is its leading shell (``leading``): the shell at its first fixed level where it has one, else
    at its 90th percentile, else its first by rank. Its other levels open hidden, a choice away
    in the layer list, which shows one level of a quantity at a time (``ONE_LEVEL_BASIS``).

    A shell of a run whose id matches a pattern of ``hidden_runs`` (the view's) opens hidden
    whatever it is, and records why, as do the conductors and resistors (context, not deposit
    candidates); a magnetic level declared not shown opens hidden too. Where the leading shell
    opens hidden so, the first other level that is not hidden so opens in its place. Shells open
    even where their campaign or fit keeps them from planning, as a diagnostic magnetic model's
    do."""

    groups: dict[str, list[dict]] = {}
    for shell in shells:
        groups.setdefault(str(shell.get("scope") or ""), []).append(shell)
    for group in groups.values():
        eligible: list[dict] = []
        for shell in group:
            declared = _declared_level(shell, magnetic)
            shown = declared is None or bool(declared.shown)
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
            elif declared is None and _shell_kind(shell)[0] in CONTEXT_QUANTITIES:
                # Conductors and resistors are context, never scored as deposit candidates, so
                # they start hidden, a tick away (the owner's decision of 2 December 2026).
                shown = False
                shell["hidden_at_opening"] = CONTEXT_HIDDEN_BASIS
            shell["visible_default"] = False
            if shown:
                eligible.append(shell)
        for quantity in dict.fromkeys(_shell_kind(shell)[0] for shell in group):
            levels = [shell for shell in group if _shell_kind(shell)[0] == quantity]
            lead = (
                _first_shell(group, quantity, "absolute", None)
                or _first_shell(group, quantity, "percentile", 90.0)
                or min(levels, key=lambda shell: int(shell.get("rank") or 0))
            )
            opening = next(
                (shell for shell in [lead, *levels] if any(shell is item for item in eligible)),
                None,
            )
            for shell in levels:
                shell["leading"] = shell is lead
                if shell is opening:
                    shell["visible_default"] = True
                    shell["shown_despite_exclusion"] = True
                elif any(shell is item for item in eligible):
                    shell["hidden_at_opening"] = ONE_LEVEL_BASIS


#: Why a shell opens hidden that would otherwise open shown: another level of its quantity in its
#: inversion opens instead (``open_shells``).
ONE_LEVEL_BASIS = (
    "One level of each quantity of an inversion is shown at a time, each drawn solid: the page "
    "opens at its run's fixed threshold where it has one, else at its 90th percentile, and "
    "choosing another level hides this one (the owner's decision of 3 December 2026)."
)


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
            {
                key: shell[key]
                for key in ("scope_area", "scope_method", "licence_wide")
                if key in shell
            },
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
                if key in ("scope_area", "scope_method", "licence_wide")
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
        footprint, _basis = _scope_footprint(scope_dir, scope)
        centres = (
            [footprint.centroid.coords[0]]
            if footprint is not None and not footprint.is_empty
            else []
        )
        found[f"{run_id}: {scope}"] = {
            "quantities": quantities,
            "run_id": run_id,
            **scope_heading(
                scope, next(iter(sorted(quantities))), centres, areas, footprint=footprint
            ),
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


def scope_heading(
    scope: str, quantity: str, centres, areas: Sequence[tuple[str, Any]], *, footprint=None
) -> dict:
    """How the page heads an inversion: the area nearest its ``centres`` (easting, northing
    points), or licence-wide (``licence_wide``, no area) where its ``footprint`` covers every
    area (:func:`licence_wide`), and the survey or model it inverted, from its first
    ``quantity`` and its ``scope``."""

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
    if licence_wide(footprint, areas):
        heading["licence_wide"] = True
    elif centres and areas:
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


#: The shells of a joint 3-D IP model that are context rather than evidence a deposit model
#: scores: its conductors and its resistors, hidden when the page opens.
CONTEXT_QUANTITIES = frozenset({"conductivity", "resistivity"})
CONTEXT_HIDDEN_BASIS = (
    "Conductors and resistors are context, not deposit candidates: hidden when the page opens, "
    "shown by their tick (the owner's decision of 2 December 2026)."
)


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


#: Where the footprint of an area's scope comes from when its run did not record it: the cells
#: the run judged the area by, within the survey coverage.
CORE_FOOTPRINT = (
    "the declared inversion area, where its survey covers it, as the cells the run judged its "
    "model over (in_core)"
)
#: A scope of an area whose run records neither its footprint nor the cells it judged the area by.
UNRECORDED_AREA_FOOTPRINT = (
    "the run's whole survey coverage: the run records neither its area's footprint nor the "
    "cells it judged the area by"
)


def _scope_footprint(scope_dir: Path, scope: str) -> tuple[Any, str | None]:
    """The ground a scope's run drew its products within and where that came from, or
    ``(None, None)``.

    A run records it beside the scope's models (``footprint_wkt``, ``footprint_basis`` of the
    inversion metadata). Of a run written before then it is read from what the run did record.
    A scope named after a survey block (``block_MAG_B03``) takes that block's coverage. A run of
    one area inverts one scope named after the area (``block_GROUND_Sant``, ``block_Khargant``),
    while its campaign data name the survey blocks it read (``GROUND-B01``, ``MAG-B01``), so no
    block matches. The run fitted the readings within the area's margin
    (``inversion_area.margin_m``) but judged the model, its depth of investigation and its
    sensitivity floor over the area alone, where the survey covers it, and marked those cells
    ``in_core``: the margin's readings are there so that what lies beyond the area does not
    leak into its edge, and the model under the margin is the area's padding, not a model of the
    margin. So that scope takes the outline of its core cells within the survey coverage
    (:data:`CORE_FOOTPRINT`). A lone scope that inverted the run's whole survey, a licence's
    model, takes the whole coverage. A run of several scopes gets no such fallback, since its
    whole coverage is not any one scope's. The footprint places a model the view draws no shell
    of under its area (``magnetic_models``) and bounds the shells the view contours again from a
    scope's models (``model_shells``), as the run bounds its own."""

    import pyogrio
    from shapely import wkt

    from mining_pipeline.core.magnetics import bodies
    from mining_pipeline.core.magnetics.inversion_scopes import SURVEY_FOOTPRINT

    metadata = bodies.scope_metadata(scope_dir)
    if metadata.get("footprint_wkt"):
        return wkt.loads(metadata["footprint_wkt"]), metadata.get("footprint_basis")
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
                return own.geometry.union_all(), SURVEY_FOOTPRINT
            whole.append(coverage.geometry.union_all())
    if not (alone and whole):
        return None, None
    from shapely.ops import unary_union

    covered = unary_union(whole)
    if not metadata.get("inversion_area"):
        return covered, SURVEY_FOOTPRINT
    core = _core_outline(scope_dir, scope)
    if core is None:
        return covered, UNRECORDED_AREA_FOOTPRINT
    return core.intersection(covered), CORE_FOOTPRINT


def _core_outline(scope_dir: Path, scope: str):
    """The plan outline of the smallest cells a scope's model marks in its core (``in_core``),
    or ``None`` where no model of the scope marks any. Its smallest cells are the ones the run
    resolved the ground under the survey with, so their columns are the run's footprint to
    within half a cell; a larger, deeper cell would reach out past it by half its own width."""

    import pyvista as pv

    from mining_pipeline.core.interpretation.body_inventory import plan_footprint
    from mining_pipeline.core.magnetics.model_quality import IN_CORE

    for _quantity, stem, _field in MODEL_VOLUMES:
        path = scope_dir / f"{scope}_{stem}_v01.vtu"
        if not path.is_file():
            continue
        mesh = pv.read(path)
        if IN_CORE not in mesh.cell_data:
            continue
        core = np.asarray(mesh.cell_data[IN_CORE], float) > 0.5
        if not core.any():
            return None
        volumes = mesh.compute_cell_sizes(length=False, area=False, volume=True)
        sizes = np.cbrt(np.abs(np.asarray(volumes.cell_data["Volume"], float)))[core]
        centres = np.asarray(mesh.cell_centers().points, float)[core]
        smallest = sizes <= sizes.min() * (1.0 + 1e-6)
        return plan_footprint(centres[smallest], float(sizes.min()))
    return None


def section_layers(line, section, terrain, *, visible: bool) -> list[dict]:
    """A 2.5-D section hung below its line as two textured curtains, chargeability and
    resistivity, each with the run's depth of investigation as a black line (:func:`doi_trace`).
    Each is drawn on the fixed scale the view's shells of its quantity are coloured on, in the
    shells' colours (``color_ramps.shell_scale_rgba``), so a section and a shell of one colour
    hold the same value; its ``stretch_image`` is the same section on the line's own 2nd-98th
    percentile stretch in full colour, as the IP packages draw it, which the page draws instead
    while the reader asks for each section's own stretch (``stretch_legend`` its legend).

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
        scale = section.scales[name]
        trace = doi_trace(depths, ground - np.asarray(section.doi[name], float))
        fixed = color_ramps.shell_scale_rgba(values, name, scale.unit)
        stretched = color_ramps.colourize(values, scale)
        for rgba in (fixed, stretched):
            rgba[trace & (rgba[..., 3] > 0)] = DOI_LINE_RGBA
        shell_scale = color_ramps.SHELL_SCALES[color_ramps.SHELL_SCALE_OF[name]]
        layer = textured_mesh(
            f"{line.line_id} {title}",
            f"IP sections: {title}",
            points,
            faces,
            uv,
            fixed,
            legend={
                **legend_record(
                    shell_scale.palette,
                    minimum=shell_scale.minimum,
                    maximum=shell_scale.maximum,
                    units=shell_scale.unit,
                    normalization="log",
                    note=f"On the fixed scale its quantity's shells are drawn on ({line.run_id}); "
                    "the black line is the run's depth of investigation. Interpolated linearly "
                    "between cell centres for display; the values are the model's cells'.",
                    colours=color_ramps.shell_scale_legend(color_ramps.SHELL_SCALE_OF[name])[
                        "colours"
                    ],
                ),
                "scale": color_ramps.SHELL_SCALE_OF[name],
            },
            visible=visible and name == "chargeability",
            nearest=True,
        )
        layer["stretch_image"] = png_data_uri(stretched)
        layer["stretch_legend"] = legend(
            scale,
            note=f"Each line on its own 2nd-98th percentile stretch ({line.run_id}); "
            "the black line is the run's depth of investigation. Interpolated linearly "
            "between cell centres for display (resistivity in log10); the values are "
            "the model's cells'.",
        )
        layers.append(layer)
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
      of any kind is listed under the area it is headed by, and an inversion whose footprint
      covers every area (``licence_wide``) licence-wide;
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
