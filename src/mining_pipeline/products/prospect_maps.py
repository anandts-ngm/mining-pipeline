"""Phase 04 prospect map products: score surfaces, PDF maps and QGIS surface layers.

Everything here takes plain data - a scored-cell frame, prospect records, geometries and a few
labels - and either writes a product or describes one for the QGIS project. The score colour
is the one rule every product shares: the standard spectral ramp (see
:mod:`mining_pipeline.core.color_ramps`) over a fixed 0-100 domain, so a 72 on one licence's PDF is
the same colour as a 72 hovered in another licence's QGIS project, and the same hue a 72nd-percentile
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
from mining_pipeline.products import color_ramps, pdf_map, qgis_project

SCORE_RAMP = color_ramps.ROLES["magnitude"]
SCORE_RANGE = (0.0, 100.0)
#: Frozen A/B/C class floors (Phase-4 guide §6), drawn as ticks on the 0-100 bar.
CLASS_FLOORS: tuple[tuple[int, str], ...] = ((35, "C"), (55, "B"), (75, "A"))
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


@dataclass(frozen=True)
class MapIdentity:
    """Who the map is for and which run drew it."""

    project_code: str
    project_name: str
    crs_label: str
    run_id: str


# --------------------------------------------------------------------------- colour


def score_colour(score: float) -> color_ramps.RGB:
    low, high = SCORE_RANGE
    return color_ramps.sample(SCORE_RAMP, (float(score) - low) / (high - low))


def score_ramp_legend(scores: Sequence[float] = ()) -> pdf_map.MapColorRamp:
    """The fixed 0-100 bar, the class floors, and where this licence's cells actually fall.

    The marks are what stop a reader asking why a sheet has no blue: they show that the licence
    simply never scored low, rather than that the ramp is broken.
    """

    finite = sorted(float(value) for value in scores if math.isfinite(float(value)))
    marks: tuple[tuple[float, str], ...] = ()
    if finite:
        low, high = finite[0], finite[-1]
        if high - low < 4.0:
            marks = ((high / 100.0, f"cells {low:.0f}-{high:.0f}"),)
        else:
            marks = ((low / 100.0, f"min {low:.0f}"), (high / 100.0, f"max {high:.0f}"))
    return pdf_map.MapColorRamp(
        name="Score 0-100 (blue low, magenta peak)",
        colours=color_ramps.sample_colours(SCORE_RAMP, 29),
        ticks=(
            (0.0, "0"),
            *((floor / 100.0, f"{floor} {code}") for floor, code in CLASS_FLOORS),
            (1.0, "100"),
        ),
        marks=marks,
    )


# --------------------------------------------------------------------------- PDF layers


def score_heatmap_layers(grid) -> list[pdf_map.MapLayer]:
    """One fill per distinct integer score, so the PDF carries the same continuum as QGIS.

    The cells are drawn exactly, not smoothed: a 250 m cell scored 72 is a 250 m square of the
    72 colour, and nothing is implied between cells.
    """

    if grid is None or grid.empty or "score" not in grid:
        return []
    rounded = grid["score"].astype(float).round().astype(int)
    layers: list[pdf_map.MapLayer] = []
    for value in sorted(int(item) for item in rounded.unique()):
        selected = grid[rounded == value]
        geometries = tuple(
            geometry
            for geometry in selected.geometry
            if isinstance(geometry, BaseGeometry) and not geometry.is_empty
        )
        if not geometries:
            continue
        colour = score_colour(value)
        layers.append(
            pdf_map.MapLayer(
                name=f"Score {value}",
                geometries=geometries,
                stroke=colour,
                fill=colour,
                line_width=0.1,
                show_in_legend=False,
            )
        )
    return layers


def context_layers(
    *,
    structures: Sequence[BaseGeometry] = (),
    occurrences: Sequence[BaseGeometry] = (),
    routes: Sequence[BaseGeometry] = (),
) -> list[pdf_map.MapLayer]:
    """High-contrast context drawn above the heatmap, with white casings for dark cells."""

    layers: list[pdf_map.MapLayer] = []
    if routes:
        layers.extend(
            (
                pdf_map.MapLayer(
                    name="Mapped routes casing",
                    geometries=tuple(routes),
                    stroke=(1.0, 1.0, 1.0),
                    line_width=2.0,
                    dashed=True,
                    show_in_legend=False,
                ),
                pdf_map.MapLayer(
                    name="Mapped routes/tracks",
                    geometries=tuple(routes),
                    stroke=(0.05, 0.22, 0.62),
                    line_width=0.9,
                    dashed=True,
                ),
            )
        )
    if structures:
        layers.extend(
            (
                pdf_map.MapLayer(
                    name="Structures casing",
                    geometries=tuple(structures),
                    stroke=(1.0, 1.0, 1.0),
                    line_width=1.35,
                    show_in_legend=False,
                ),
                pdf_map.MapLayer(
                    name="Faults, dykes and veins",
                    geometries=tuple(structures),
                    stroke=(0.04, 0.04, 0.04),
                    line_width=0.55,
                ),
            )
        )
    if occurrences:
        layers.append(
            pdf_map.MapLayer(
                name="Known occurrences",
                geometries=tuple(occurrences),
                stroke=(0.78, 0.0, 0.68),
                fill=(1.0, 1.0, 1.0),
                line_width=1.4,
            )
        )
    return layers


def prospect_boundary_layers(prospects: Sequence[dict]) -> list[pdf_map.MapLayer]:
    """Outline-only class boundaries: the heatmap carries colour, the outline carries the decision."""

    layers: list[pdf_map.MapLayer] = []
    for prospect_class, stroke, width, dashed in (
        ("C", (0.30, 0.30, 0.30), 0.65, True),
        ("B", (0.08, 0.08, 0.08), 0.95, True),
        ("A", (0.03, 0.03, 0.03), 1.45, False),
    ):
        geometries = tuple(
            prospect["_geometry"]
            for prospect in prospects
            if prospect.get("prospect_class") == prospect_class
            and isinstance(prospect.get("_geometry"), BaseGeometry)
        )
        if geometries:
            layers.append(
                pdf_map.MapLayer(
                    name=f"Class {prospect_class} prospect boundary",
                    geometries=geometries,
                    stroke=stroke,
                    line_width=width,
                    dashed=dashed,
                )
            )
    return layers


def licence_boundary_layer(boundary: Sequence[BaseGeometry]) -> pdf_map.MapLayer:
    return pdf_map.MapLayer(
        name="Licence boundary",
        geometries=tuple(boundary),
        stroke=(0.05, 0.16, 0.55),
        line_width=1.8,
    )


def prospect_labels(
    prospects: Sequence[dict], *, classes: Sequence[str], limit: int = 50
) -> list[pdf_map.MapLabel]:
    """Candidate suffix and maximum score at each prospect's representative point."""

    labels: list[pdf_map.MapLabel] = []
    for prospect in prospects:
        if len(labels) >= limit:
            break
        geometry = prospect.get("_geometry")
        if prospect.get("prospect_class") not in classes:
            continue
        if not isinstance(geometry, BaseGeometry) or geometry.is_empty:
            continue
        point = geometry.representative_point()
        labels.append(
            pdf_map.MapLabel(
                x=float(point.x),
                y=float(point.y),
                text=(
                    f"{str(prospect.get('candidate_id', ''))[-4:]} "
                    f"{int(prospect.get('max_score', 0))}"
                ),
            )
        )
    return labels


def _grid_scores(grid) -> tuple[float, ...]:
    if grid is None or grid.empty or "score" not in grid:
        return ()
    return tuple(float(value) for value in grid["score"].dropna())


# --------------------------------------------------------------------------- PDF maps


def write_ranking_map(
    path: Path,
    *,
    identity: MapIdentity,
    grid,
    prospects: Sequence[dict],
    structures: Sequence[BaseGeometry] = (),
    occurrences: Sequence[BaseGeometry] = (),
    boundary: Sequence[BaseGeometry] = (),
    data_gaps: Sequence[str] = (),
    dry_run: bool = False,
) -> Path:
    """The ranking sheet: every scored cell in the shared colour, A/B/C outlines on top."""

    heat = score_heatmap_layers(grid)
    layers = [*heat, *context_layers(structures=structures, occurrences=occurrences)]
    layers.extend(prospect_boundary_layers(prospects))
    if boundary:
        layers.append(licence_boundary_layer(boundary))
    notes = (
        "Colour is the exact 0-100 cell score on the standard spectral ramp shared by every "
        "licence and product: blue low, red high, magenta for the peaks beyond red. Candidate "
        "outlines stay discrete and queryable.",
        "No spatial smoothing or inferred score between cells. Legend marks show the lowest "
        "and highest cell scored on this licence.",
        (
            "No A/B/C prospect polygons were produced; all cells remained class D."
            if not prospects
            else f"Automated prospect polygons produced: {len(prospects)}."
        ),
        f"Data gaps scored zero: {', '.join(data_gaps) or 'none'}.",
        "A/B/C classes are automated priorities, not proof of mineralization.",
    )
    return pdf_map.write_map_pdf(
        path,
        title="Phase 4 Preliminary Prospect Ranking Map",
        subtitle=f"{identity.project_code} / {identity.project_name} - automated ranking",
        crs_label=identity.crs_label,
        run_id=identity.run_id,
        layers=tuple(layers),
        labels=tuple(prospect_labels(prospects, classes=("A",))),
        color_ramps=(score_ramp_legend(_grid_scores(grid)),) if heat else (),
        notes=notes,
        footer="Preliminary support evidence only - not ore proof or an operational decision.",
        empty_message=(
            "Dry-run layout only; no source geometry was opened."
            if dry_run
            else "No automated prospect geometry was produced; see the data-gap register."
        ),
        clip_boundary=tuple(boundary) or None,
    )


def write_field_priority_map(
    path: Path,
    *,
    identity: MapIdentity,
    grid,
    prospects: Sequence[dict],
    class_counts: dict[str, int],
    label_classes: Sequence[str] = ("A", "B"),
    structures: Sequence[BaseGeometry] = (),
    occurrences: Sequence[BaseGeometry] = (),
    routes: Sequence[BaseGeometry] = (),
    boundary: Sequence[BaseGeometry] = (),
) -> Path:
    """The practical bridge into Phase 05: where to go, past what, and in what order.

    The ranking map answers which prospects scored highest. This one answers the question a
    field lead actually asks - given a week and a vehicle, what is the route - so it carries the
    mapped tracks, the known occurrences and the structures alongside the classes.
    """

    heat = score_heatmap_layers(grid)
    layers = [
        *heat,
        *context_layers(structures=structures, occurrences=occurrences, routes=routes),
    ]
    layers.extend(prospect_boundary_layers(prospects))
    if boundary:
        layers.append(licence_boundary_layer(boundary))
    counts = {code: int(class_counts.get(code, 0)) for code in ("A", "B", "C", "D")}
    return pdf_map.write_map_pdf(
        path,
        title="Phase 4 Field Priority Map",
        subtitle=(
            f"{identity.project_code} / {identity.project_name} - "
            f"A:{counts['A']} B:{counts['B']} C:{counts['C']} D:{counts['D']}"
        ),
        crs_label=identity.crs_label,
        run_id=identity.run_id,
        layers=tuple(layers),
        labels=tuple(prospect_labels(prospects, classes=label_classes)),
        color_ramps=(score_ramp_legend(_grid_scores(grid)),) if heat else (),
        notes=(
            "Labels show candidate ID suffix and maximum score; C is retained for context and "
            "D is omitted.",
            "Colour is the exact 0-100 cell score on the standard spectral ramp (blue low, red "
            "high, magenta peaks); no spatial smoothing or inferred values.",
            "Routes are historical source-material tracks, not a verified access assessment.",
        ),
        footer="Preliminary - not ore proof. Desktop prioritisation for field planning only.",
        empty_message="No ranked prospects were delineated.",
        clip_boundary=tuple(boundary) or None,
    )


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
    """This licence's 2nd-98th percentile score span, or None when there is nothing to stretch."""

    import numpy as np

    finite = np.asarray([float(value) for value in scores if math.isfinite(float(value))])
    if finite.size < 2:
        return None
    low, high = (float(value) for value in np.percentile(finite, (2.0, 98.0)))
    if not high > low:
        return None
    return low, high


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
