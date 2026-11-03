"""What the magnetics package draws, as layers beside its sheets.

These are the package's standard outputs (``products.package_outputs``). The GeoPackage holds
every vector the sheets draw, each table with the style its sheets draw it in: the licence, the
detail areas, each survey block's coverage and its outer edge, the survey lines, the anomaly
picks drawn in the detail frames and the solutions of each Euler sheet. ``rasters/`` holds each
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
    "layers",
    "write_grid",
    "write_project",
]

AREA_COLOUR = map_sheets.AREA_COLOUR
LINE_COLOUR = "#3a3a3a"
RASTERS = "rasters"
OUTLINES = "Outlines"
PICKS = "Anomaly picks"
COVERAGE = "Coverage"
LICENCE = "Licence field"
SURVEYS = {"airborne": "UAV", "ground": "walking"}
#: The sheets size lines and markers in points; QGIS sizes them in millimetres.
MM_PER_POINT = 25.4 / 72.0
#: The column each labelled layer is labelled with, as the sheets label it.
LABELS = {"detail_areas": "area", "anomaly_picks": "anomaly_id"}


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
        Layer("detail_areas", areas, "Detail areas", OUTLINES, _outline(AREA_COLOUR, 1.5)),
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
            )
        )
    if len(picks):
        polarities = sorted(set(picks["polarity"].astype(str)))
        style = categorized_qml(
            "polarity",
            [(polarity, f"Anomaly pick, {polarity}", _pick(polarity)) for polarity in polarities],
            geometry_type=0,
        )
        found.append(Layer("anomaly_picks", picks, "Anomaly picks", PICKS, style))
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


def write_project(
    folder: Path,
    stem: str,
    *,
    title: str,
    epsg: int,
    frame: tuple[float, float, float, float],
    vectors: Sequence[package_outputs.Layer],
    grids: Sequence[Grid],
    groups: Sequence[str],
) -> Path:
    """``<stem>.qgz``: the GeoPackage's tables and the rasters, every path relative to it, in
    ``groups`` order from the top, a group's vectors above its grids; opened on ``frame`` (west,
    east, south, north).

    ``package_outputs.write_outputs`` writes a project of the GeoPackage alone; this one replaces
    it, because the standard writer draws no rasters.
    """

    from mining_pipeline.products.qgis_project import (
        QgzExtent,
        QgzLayer,
        style_from_scale,
        write_layered_qgz,
    )

    entries = [
        QgzLayer(
            name=layer.title,
            source=f"{stem}.gpkg|layername={layer.name}",
            geometry=package_outputs._geometry(layer.frame),
            group=layer.group,
            visible=layer.visible,
            renderer_qml=layer.style,
            read_only=True,
            label_field=LABELS.get(layer.name),
        )
        for layer in vectors
        if len(layer.frame)
    ]
    entries += [
        QgzLayer(
            name=grid.title,
            source=grid.file,
            geometry="Raster",
            provider="gdal",
            group=grid.group,
            visible=grid.visible,
            read_only=True,
            raster_style=style_from_scale(grid.scale),
        )
        for grid in grids
    ]
    rank = {group: index for index, group in enumerate(groups)}
    entries.sort(key=lambda entry: rank.get(entry.group, len(rank)))
    west, east, south, north = frame
    path = Path(folder) / f"{stem}.qgz"
    write_layered_qgz(
        path, epsg=epsg, title=title, layers=entries,
        initial_extent=QgzExtent(west, south, east, north),
    )  # fmt: skip
    return path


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
