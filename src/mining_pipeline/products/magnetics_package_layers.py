"""What the magnetics package draws, as layers beside its sheets.

These are the package's standard outputs (``products.package_outputs``). The GeoPackage holds
every vector the sheets draw, each table with the style its sheets draw it in: the licence, the
detail areas, each survey block's coverage and its outer edge, the survey lines, the anomaly
picks drawn in the detail frames, the solutions of each Euler sheet and each grid sheet's
contours, drawn between the cell centres as the sheet draws them. ``rasters/`` holds each
grid a sheet draws, with the cells the sheet leaves blank as no data, so a raster holds what its
sheet coloured. The QGIS project draws them all, grouped as the sheets are, each grid on the
colour scale of its sheet. The sheets take their colours from here too.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.products import (
    color_ramps,
    magnetic_grids,
    map_sheets,
    package_outputs,
    sheet_package,
)

__all__ = [
    "AREA_COLOUR",
    "LINE_COLOUR",
    "Grid",
    "contour_layer",
    "layers",
    "rasters",
    "write_grid",
]

AREA_COLOUR = map_sheets.AREA_COLOUR
LINE_COLOUR = "#3a3a3a"
RASTERS = "rasters"
OUTLINES = package_outputs.OUTLINES
PICKS = "Anomaly picks"
COVERAGE = "Coverage"
LICENCE = "Licence field"
SURVEYS = {"airborne": "UAV", "ground": "walking"}
#: The sheets size lines and markers in points; QGIS sizes them in millimetres.
MM_PER_POINT = 25.4 / 72.0
#: Pick columns the run keeps for its own record and the package does not repeat: the run's
#: statement of what a pick is not evidence of, since packages state what they show.
RUN_ONLY = ("qualification",)
#: The column each labelled layer is labelled with, as the sheets label it.


@dataclass(frozen=True)
class Grid:
    """A grid one sheet draws: its file (relative to the package folder), its name and group in
    the QGIS project, and the colour scale the sheet draws it on."""

    file: str
    title: str
    group: str
    scale: color_ramps.ColorScale
    visible: bool = False


def write_grid(
    folder: Path,
    name: str,
    values,
    transform,
    crs,
    *,
    scale: color_ramps.ColorScale,
    title: str,
    group: str,
    unit: str,
    tags: Mapping[str, Any],
    visible: bool = False,
) -> Grid:
    """``values`` (top row first, on ``transform`` in ``crs``) as ``rasters/<name>.tif``, a cell
    left blank (NaN) as no data, with ``tags``: those of the grid it was read from and what the
    sheet drew of it."""

    from mining_pipeline.core.spatial import raster_writers

    path = Path(folder) / RASTERS / f"{sheet_package.safe_name(name, 'grid')}.tif"
    # The run's grids archive their own metadata under this tag; the copy here archives its own.
    kept = {key: str(value) for key, value in tags.items() if key != raster_writers.METADATA_TAG}
    raster_writers.write_index_raster(
        np.asarray(values, dtype=float),
        {"crs": crs, "transform": transform},
        path,
        unit=unit,
        description=title,
        metadata=kept,
    )
    return Grid(f"{RASTERS}/{path.name}", title, group, scale, visible)


def _spacing(contours, unit: str) -> str:
    """How a contour layer's title states its levels: their interval, or zero where a grid is
    contoured there alone (``magnetic_grids.contouring``)."""

    words = magnetic_grids.unit_text(unit)
    if contours.interval is None:
        return f"at 0{words}"
    return f"every {map_sheets.plain_number(contours.interval)}{words}"


def contour_layer(
    sheet: str, contours, crs, *, unit: str, title: str, group: str
) -> package_outputs.Layer | None:
    """A grid sheet's contours (``magnetic_grids.GridContours``) as the GeoPackage table
    ``<sheet>_contours``: each line's level, whether it is an index contour and its sign, styled
    as the sheet draws them (dark lines, the index contours heavier, a signed grid's lines below
    zero dashed); hidden
    when the project opens. ``None`` where the sheet draws none."""

    import geopandas as gpd

    from mining_pipeline.products.qgis_project import categorized_qml, line_symbol

    if not contours.lines:
        return None
    rows = [
        {
            "level": float(level),
            "unit": unit,
            "index_contour": bool(index),
            "kind": ("index" if index else "contour")
            + (" below zero" if contours.signed and level < 0 else ""),
            "geometry": geometry,
        }
        for level, index, geometry in contours.lines
    ]
    styles = [
        (
            kind, kind,
            line_symbol(
                _rgba(magnetic_grids.INDEX_COLOUR if kind.startswith("index")
                      else magnetic_grids.CONTOUR_COLOUR),
                _mm(magnetic_grids.INDEX_WIDTH if kind.startswith("index")
                    else magnetic_grids.CONTOUR_WIDTH),
                dash=kind.endswith("below zero"),
            ),
        )
        for kind in ("index", "contour", "index below zero", "contour below zero")
    ]  # fmt: skip
    return package_outputs.Layer(
        name=f"{sheet_package.safe_name(sheet, 'grid')}_contours",
        frame=gpd.GeoDataFrame(rows, geometry="geometry", crs=crs),  # ty: ignore[no-matching-overload]
        title=f"{title} {_spacing(contours, unit)}",
        group=group,
        style=categorized_qml("kind", styles, geometry_type=1),
        visible=False,
        label=None,
    )


def layers(
    *,
    epsg: int,
    boundary: Sequence[Any],
    areas,
    coverage: Mapping[str, Any],
    lines: Mapping[str, Any],
    picks,
    euler: Sequence[tuple[str, Any, color_ramps.ColorScale]],
) -> list[package_outputs.Layer]:
    """The GeoPackage tables of the package, each with the style its sheets draw it in.

    ``areas`` is the detail areas' table with their outlines and ``picks`` the anomaly picks the
    detail sheets draw; ``coverage`` and ``lines`` are the run's block coverage and survey lines
    by survey (``airborne``, ``ground``); ``euler`` holds each Euler sheet's area, solutions and
    depth colour scale.
    """

    import geopandas as gpd
    import pandas as pd

    from mining_pipeline.products.qgis_project import (
        categorized_qml,
        line_symbol,
        polygon_fill,
        single_symbol_qml,
    )

    crs = f"EPSG:{epsg}"
    Layer = package_outputs.Layer
    blocks = [
        (scope, str(block_id), part.geometry.union_all())
        for scope, frame in coverage.items()
        for block_id, part in frame.groupby("block_id", sort=True)
    ]
    # The coverage sheet colours the blocks in this order.
    colours = color_ramps.categorical_colours(len(blocks))
    licence = gpd.GeoDataFrame(geometry=list(boundary), crs=crs)  # ty: ignore[no-matching-overload]
    outlines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "block_id": [block for _, block, _ in blocks],
            "survey": [SURVEYS[scope] for scope, _, _ in blocks],
        },
        geometry=[map_sheets.exterior(geometry) for _, _, geometry in blocks],
        crs=crs,
    )
    found = [
        Layer(
            "licence",
            licence,
            "Licence",
            OUTLINES,
            _outline(map_sheets.BOUNDARY_COLOUR, 1.3, dash=True),
        ),
        Layer(
            "detail_areas",
            areas,
            "Detail areas",
            OUTLINES,
            _outline(AREA_COLOUR, 1.5),
            label="area",
        ),
        Layer(
            "coverage_outlines",
            outlines,
            "Survey coverage",
            OUTLINES,
            _outline(magnetic_grids.COVERAGE_COLOUR, 0.9),
        ),
    ]
    if coverage:
        frame = pd.concat(
            [part.assign(survey=SURVEYS[scope]) for scope, part in coverage.items()],
            ignore_index=True,
        )
        style = categorized_qml(
            "block_id",
            [
                (block, block, polygon_fill(_rgba(colour, 0.35), _rgba(colour), _mm(0.6)))
                for (_, block, _), colour in zip(blocks, colours, strict=True)
            ],
            geometry_type=2,
        )
        found.append(
            Layer(
                "survey_coverage",
                gpd.GeoDataFrame(frame, geometry="geometry", crs=crs),  # ty: ignore[no-matching-overload]
                "Block coverage",
                COVERAGE,
                style,
                visible=False,
                label="block_id",
            )
        )
    if lines:
        frame = pd.concat(
            [part.assign(survey=SURVEYS[scope]) for scope, part in lines.items()],
            ignore_index=True,
        )
        found.append(
            Layer(
                "survey_lines",
                gpd.GeoDataFrame(frame, geometry="geometry", crs=crs),  # ty: ignore[no-matching-overload]
                "Survey lines",
                COVERAGE,
                single_symbol_qml(line_symbol(_rgba(LINE_COLOUR), _mm(0.15)), geometry_type=1),
                visible=False,
                label="line_id",
                label_scale=package_outputs.DETAIL_LABEL_SCALE,
            )
        )
    if len(picks):
        polarities = sorted(set(picks["polarity"].astype(str)))
        style = categorized_qml(
            "polarity",
            [(polarity, f"Anomaly pick, {polarity}", _pick(polarity)) for polarity in polarities],
            geometry_type=0,
        )
        found.append(
            Layer(
                "anomaly_picks",
                picks.drop(columns=list(RUN_ONLY), errors="ignore"),
                "Anomaly picks",
                PICKS,
                style,
                label="anomaly_id",
            )
        )
    for name, solutions, scale in euler:
        style = package_outputs.scale_qml(
            "depth_below_ground_m", scale, solutions["depth_below_ground_m"], size_mm=1.0
        )
        found.append(
            Layer(
                f"euler_{sheet_package.safe_name(name, 'area')}",
                solutions,
                "Euler solutions, depth below ground (m)",
                name,
                style,
                visible=False,
            )
        )
    return found


def rasters(grids: Sequence[Grid]) -> list[package_outputs.Raster]:
    """The grids as the project lists them, each on the colour scale its sheet draws it on."""

    from mining_pipeline.products.qgis_project import style_from_scale

    return [
        package_outputs.Raster(
            grid.file, grid.title, grid.group, style_from_scale(grid.scale), visible=grid.visible
        )
        for grid in grids
    ]


def _mm(points: float) -> float:
    return round(points * MM_PER_POINT, 3)


def _rgba(colour: str, alpha: float = 1.0) -> str:
    red, green, blue = (round(255 * value) for value in color_ramps.hex_to_rgb(colour))
    return f"{red},{green},{blue},{round(255 * alpha)}"


def _outline(colour: str, points: float, *, dash: bool = False) -> str:
    from mining_pipeline.products.qgis_project import polygon_outline, single_symbol_qml

    return single_symbol_qml(
        polygon_outline(_rgba(colour), _mm(points), dash=dash), geometry_type=2
    )


def _pick(polarity: str) -> tuple[str, dict[str, str]]:
    """The sheets' pick marker: a white triangle outlined in black, pointing down for a negative
    anomaly and up for any other."""

    return (
        "marker",
        {
            "angle": "180" if polarity == "negative" else "0",
            "color": "255,255,255,255",
            "name": "triangle",
            "outline_color": "0,0,0,255",
            "outline_width": str(_mm(0.8)),
            "outline_width_unit": "MM",
            "size": str(_mm(6.0)),
            "size_unit": "MM",
        },
    )
