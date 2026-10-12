"""Phase 04 score surfaces, colour scales and QGIS layers.

Everything here takes plain data - a scored-cell frame, prospect records, geometries and a few
labels - and either writes a product or describes one for the QGIS project. The score colour
is the one rule every product shares: the standard spectral ramp (see
:mod:`mining_pipeline.products.color_ramps`) over a fixed 0-100 domain, so a 72 in one licence's
QGIS project is the same colour as a 72 hovered in another's, and the same hue a 72nd-percentile
magnetic anomaly takes on the Phase 11 sheets.
"""

from __future__ import annotations

import math
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from shapely.geometry.base import BaseGeometry

from mining_pipeline.core.spatial import raster_writers
from mining_pipeline.products import color_ramps, qgis_project

SCORE_RAMP = color_ramps.ROLES["magnitude"]
SCORE_RANGE = (0.0, 100.0)
HEATMAP_NODATA = -9999.0
#: Translucency of the score surfaces over the greyscale hillshade they are meant to sit on. A
#: colour surface over colour imagery shifts every hue, so the imagery stays off by default.
SURFACE_OPACITY = 0.7
SURFACE_GROUP = "09_EVIDENCE_SCORE_SURFACE"
CRITERIA_GROUP = "09B_CRITERION_CONTRIBUTION"
SCORE_LAYER_NAME = "Prospectivity score heatmap (0-100)"
RELATIVE_LAYER_NAME = "Score, relative stretch (this licence p2-p98; not comparable across areas)"
BREADTH_LAYER_NAME = "Local evidence breadth (0-6 criteria; alternative view)"
GRID_LAYER_NAME = "Scored-cell grid (query only)"


# --------------------------------------------------------------------------- rasters


def _cell_grid(cells, pixel_metres: float):
    from rasterio.transform import from_origin

    xmin, ymin, xmax, ymax = (float(value) for value in cells.total_bounds)
    if not all(math.isfinite(value) for value in (xmin, ymin, xmax, ymax)):
        raise ValueError("Phase 04 heatmap bounds must be finite")
    width = max(1, math.ceil((xmax - xmin) / pixel_metres))
    height = max(1, math.ceil((ymax - ymin) / pixel_metres))
    return from_origin(xmin, ymax, pixel_metres, pixel_metres), (height, width)


def _rasterize(cells, values, transform, shape):
    from rasterio.features import rasterize

    shapes = (
        (geometry, float(value))
        for geometry, value in zip(cells.geometry, values, strict=True)
        if isinstance(geometry, BaseGeometry) and not geometry.is_empty
    )
    return rasterize(
        shapes,
        out_shape=shape,
        transform=transform,
        fill=HEATMAP_NODATA,
        dtype="float32",
        all_touched=False,
    )


def _write_cog(write_bands, path: Path, *, count: int, transform, shape, epsg: int, tags) -> Path:
    import numpy as np
    import rasterio

    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="p04-heatmap-") as temp:
        plain = Path(temp) / path.name
        with rasterio.open(
            plain,
            "w",
            driver="GTiff",
            width=shape[1],
            height=shape[0],
            count=count,
            dtype="float32",
            crs=f"EPSG:{epsg}",
            transform=transform,
            nodata=HEATMAP_NODATA,
        ) as target:
            write_bands(target, np)
            target.update_tags(**tags)
        raster_writers.write_cog(
            plain,
            path,
            compress="DEFLATE",
            predictor="3",
            overview_resampling="NEAREST",
        )
    return path


def write_cell_surface(
    cells,
    path: Path,
    *,
    field: str,
    epsg: int,
    description: str,
    scale_min: float,
    scale_max: float,
    pixel_metres: float,
    cell_metres: float,
) -> Path:
    """Rasterize one scored-cell field at display resolution without inventing values.

    Smaller pixels remove the polygon grid strokes and let QGIS shade continuously, but every
    pixel still inherits the exact value of its source cell. No spatial smoothing is applied.
    """

    if cells is None or cells.empty or field not in cells:
        raise ValueError(f"cannot create Phase 04 heatmap without populated {field!r} cells")
    transform, shape = _cell_grid(cells, pixel_metres)
    array = _rasterize(cells, cells[field], transform, shape)
    if not (array != HEATMAP_NODATA).any():
        raise ValueError(f"Phase 04 {field} heatmap contains no licensed pixels")

    def write(target, np) -> None:
        target.write(array.astype(np.float32, copy=False), 1)
        target.set_band_description(1, description)

    return _write_cog(
        write,
        path,
        count=1,
        transform=transform,
        shape=shape,
        epsg=epsg,
        tags={
            "value_field": field,
            "fixed_scale_min": f"{scale_min:g}",
            "fixed_scale_max": f"{scale_max:g}",
            "source_cell_metres": f"{cell_metres:g}",
            "display_pixel_metres": f"{pixel_metres:g}",
            "spatial_smoothing": "none",
        },
    )


def write_criterion_surfaces(
    cells,
    path: Path,
    *,
    criteria: Sequence[tuple[str, int]],
    epsg: int,
    pixel_metres: float,
    cell_metres: float,
) -> Path:
    """One band per criterion, each as percent of that criterion's maximum weight.

    Normalising to percent puts every criterion on the same 0-100 ramp as the total score, so a
    reviewer can flip between bands and read which criterion made a cell hot without relearning
    the colours. Cells keep their exact values; nothing is smoothed.
    """

    if cells is None or cells.empty:
        raise ValueError("cannot create Phase 04 criterion surfaces without scored cells")
    missing = [key for key, _ in criteria if f"score_{key}" not in cells]
    if missing:
        raise ValueError(f"scored cells lack criterion columns: {missing}")
    transform, shape = _cell_grid(cells, pixel_metres)
    bands = []
    for key, maximum in criteria:
        if maximum <= 0:
            raise ValueError(f"criterion {key!r} needs a positive maximum")
        values = cells[f"score_{key}"].astype(float) / float(maximum) * 100.0
        bands.append(_rasterize(cells, values, transform, shape))

    def write(target, np) -> None:
        for index, ((key, maximum), array) in enumerate(zip(criteria, bands, strict=True), 1):
            target.write(array.astype(np.float32, copy=False), index)
            target.set_band_description(index, f"{key} (percent of {maximum} points)")

    return _write_cog(
        write,
        path,
        count=len(bands),
        transform=transform,
        shape=shape,
        epsg=epsg,
        tags={
            "value_field": "score_<criterion> as percent of criterion maximum",
            "criteria": ",".join(f"{key}:{maximum}" for key, maximum in criteria),
            "fixed_scale_min": "0",
            "fixed_scale_max": "100",
            "source_cell_metres": f"{cell_metres:g}",
            "display_pixel_metres": f"{pixel_metres:g}",
            "spatial_smoothing": "none",
        },
    )


def relative_range(scores: Sequence[float]) -> tuple[float, float] | None:
    """This licence's own score stretch, or None when there is nothing to stretch."""

    import numpy as np

    finite = np.asarray([float(value) for value in scores if math.isfinite(float(value))])
    if finite.size < 2 or finite.min() == finite.max():
        return None
    return color_ramps.stretch_limits(finite)


# --------------------------------------------------------------------------- QGIS layers


@dataclass(frozen=True)
class SurfaceSources:
    """Datasource strings, relative to the project file, for each surface product present."""

    score: str | None = None
    breadth: str | None = None
    criteria: str | None = None
    grid: str | None = None


def grid_map_tip(criteria: Sequence[tuple[str, int]], *, breadth_max: int) -> str:
    """Hover text for a scored cell: the total, its class, and every criterion's contribution."""

    parts = " &middot; ".join(
        f'{key.replace("_", " ")} [% "score_{key}" %]/{maximum}' for key, maximum in criteria
    )
    return (
        '<b>Cell [% "grid_id" %]</b> &middot; score <b>[% "score" %]</b>/100 &middot; '
        'class [% "priority" %]<br/>'
        f"{parts}<br/>"
        f'local evidence types [% "local_evidence_count" %]/{breadth_max} &middot; '
        'signature [% "evidence_signature" %]'
    )


def prospect_map_tip() -> str:
    return (
        '<b>[% "candidate_id" %]</b> &middot; class <b>[% "prospect_class" %]</b> &middot; '
        'rank [% "rank" %]<br/>'
        'max score [% "max_score" %] &middot; mean [% "mean_score" %] &middot; '
        '[% "area_ha" %] ha<br/>'
        'model [% "dominant_deposit_model" %] ([% "model_confidence" %]) &middot; '
        'priority [% "validation_priority" %]<br/>'
        'next: [% "recommended_followup" %]'
    )


def surface_layers(
    sources: SurfaceSources,
    *,
    criteria: Sequence[tuple[str, int]],
    breadth_max: int,
    relative: tuple[float, float] | None,
) -> tuple[list[qgis_project.QgzLayer], list[qgis_project.QgzLayer]]:
    """Layer specs for the score-surface group and the criterion-contribution group.

    The first list is drawn above the second; both sit below every evidence vector and above
    the imagery. Only the fixed 0-100 score surface is on by default.
    """

    surface: list[qgis_project.QgzLayer] = []
    if sources.score is not None:
        surface.append(
            qgis_project.QgzLayer(
                name=SCORE_LAYER_NAME,
                source=sources.score,
                geometry="Raster",
                provider="gdal",
                raster_style=qgis_project.pseudocolor_style(
                    *SCORE_RANGE,
                    ramp=SCORE_RAMP,
                    opacity=SURFACE_OPACITY,
                    continuous_legend=True,
                ),
                visible=True,
                group=SURFACE_GROUP,
            )
        )
        if relative is not None:
            surface.append(
                qgis_project.QgzLayer(
                    name=RELATIVE_LAYER_NAME,
                    source=sources.score,
                    geometry="Raster",
                    provider="gdal",
                    raster_style=qgis_project.pseudocolor_style(
                        relative[0],
                        relative[1],
                        ramp=SCORE_RAMP,
                        opacity=SURFACE_OPACITY,
                        continuous_legend=True,
                    ),
                    visible=False,
                    group=SURFACE_GROUP,
                )
            )
    if sources.breadth is not None:
        surface.append(
            qgis_project.QgzLayer(
                name=BREADTH_LAYER_NAME,
                source=sources.breadth,
                geometry="Raster",
                provider="gdal",
                raster_style=qgis_project.pseudocolor_style(
                    0.0,
                    float(breadth_max),
                    ramp=SCORE_RAMP,
                    opacity=SURFACE_OPACITY,
                    continuous_legend=True,
                ),
                visible=False,
                group=SURFACE_GROUP,
            )
        )
    if sources.grid is not None:
        surface.append(
            qgis_project.QgzLayer(
                name=GRID_LAYER_NAME,
                source=sources.grid,
                geometry="MultiPolygon",
                symbol=qgis_project.polygon_outline("255,255,255,100", 0.08),
                visible=False,
                group=SURFACE_GROUP,
                map_tip=grid_map_tip(criteria, breadth_max=breadth_max),
            )
        )

    contribution: list[qgis_project.QgzLayer] = []
    if sources.criteria is not None:
        for band, (key, maximum) in enumerate(criteria, 1):
            contribution.append(
                qgis_project.QgzLayer(
                    name=f"{key.replace('_', ' ').capitalize()} contribution (% of {maximum} pts)",
                    source=sources.criteria,
                    geometry="Raster",
                    provider="gdal",
                    raster_style=qgis_project.pseudocolor_style(
                        *SCORE_RANGE,
                        ramp=SCORE_RAMP,
                        opacity=SURFACE_OPACITY,
                        band=band,
                        continuous_legend=True,
                    ),
                    visible=False,
                    group=CRITERIA_GROUP,
                )
            )
    return surface, contribution
