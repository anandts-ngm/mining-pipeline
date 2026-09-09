"""A viewable PDF atlas of the magnetic interpretation grids with picked anomalies.

Every page shares one map frame (graticule in projected metres, scale bar, north arrow, licence
boundary, survey lines) so a reader can move between the residual field, its derivatives, the
imagery and alteration context, and the inversion depth slices without losing position. Anomaly
picks are numbered on the maps and listed with projected and geographic coordinates in a closing
table. Context layers (DEM hillshade, satellite composite, ASTER ratio rasters, geology) come from
the area's registered inputs, so nothing is drawn that the register does not already govern.
Written with the repository's own PDF writer, so it needs no matplotlib or ReportLab.
"""

from __future__ import annotations

import json
import math
import re
import tempfile
import textwrap
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core import color_ramps, pdf_map
from mining_pipeline.core.magnetics import anomalies as anomalies_module
from mining_pipeline.core.magnetics import bodies as iso_bodies
from mining_pipeline.core.magnetics.anomalies import (
    INTERPRETATION_CAVEAT,
    PICK_COLUMNS,
    grid_axes,
    pick_summary,
    pick_with_ground_survey,
)
from mining_pipeline.core.magnetics.contracts import MagneticCampaignError

PAGE_WIDTH, PAGE_HEIGHT = 842.0, 595.0
MAX_IMAGE_PIXELS = 1400
CONTEXT_PIXELS = 1100
LEGEND_X = 664.0
TABLE_ROWS_PER_PAGE = 26
GRID_OPACITY = 0.72
#: Field grids drawn with a hillshade of their own surface, so texture reads through colour.
SHADED_GRIDS = frozenset({"residual_tmi", "reduced_to_pole"})
MAX_VECTOR_LABELS = 40

#: name, title, units, ramp, stretch
GRID_PAGES: tuple[tuple[str, str, str, str, str], ...] = (
    ("residual_tmi", "Residual total magnetic intensity", "nT", "diverging", "symmetric"),
    ("reduced_to_pole", "Reduced-to-pole field", "nT", "diverging", "symmetric"),
    ("analytic_signal", "Analytic signal amplitude", "nT/m", "sequential", "positive"),
    ("tilt_derivative", "Tilt derivative", "degrees", "diverging", "fixed90"),
    ("first_vertical_derivative", "First vertical derivative", "nT/m", "diverging", "symmetric"),
    ("horizontal_gradient", "Total horizontal gradient", "nT/m", "sequential", "positive"),
)
#: Sheets the atlas leaves out: derivable or redundant grids (the horizontal gradient repeats
#: the analytic signal, upward continuations smooth what the residual already shows), the
#: extra band combinations and alteration ratios (context for the licence, not the survey),
#: and every depth slice but susceptibility and MVI amplitude near 50 m and 100 m. The QGIS
#: project still carries all of them.
LEAN_SKIPPED_GRIDS = frozenset({"horizontal_gradient"})
LEAN_SLICE_DEPTHS_M = (50.0, 100.0)
LEAN_SLICE_QUANTITIES = ("Susceptibility", "Amplitude")
#: Margin around the surveyed ground when a sheet frames the survey rather than the licence.
SURVEY_FRAME_MARGIN = 0.06
#: Atlas ramp roles, resolved through the shared colour standard so a sheet and the QGIS project
#: colour the same grid the same way. Unsigned amplitudes (analytic signal, gradients, the full
#: field, alteration ratios) take the spectral rainbow; signed fields take the diverging ramp.
SEQUENTIAL = color_ramps.ROLES["magnitude"]
DIVERGING = color_ramps.ROLES["signed"]
SPECTRUM = color_ramps.ROLES["magnitude"]
ALTERATION = color_ramps.ROLES["magnitude"]
BACKGROUND = (247, 247, 247)
GEOLOGY_STROKE = (0.25, 0.25, 0.25)
FAULT_STROKE = (0.80, 0.10, 0.10)
IP_STROKE = (0.45, 0.10, 0.55)


@dataclass(frozen=True)
class VectorOverlay:
    """One registered vector layer drawn as outlines (polygons) or lines, optionally labelled."""

    name: str
    frame: Any  # GeoDataFrame in the atlas CRS
    stroke: tuple[float, float, float] = GEOLOGY_STROKE
    line_width: float = 0.4
    dashed: bool = False
    label_field: str | None = None
    source: str = ""
    #: Where the layer was read from, so a QGIS project can reference it rather than a copy.
    path: Path | None = None
    layer: str = ""
    #: Legend wording; empty falls back to the geology / structure reading of the stroke.
    legend_label: str = ""
    #: For point layers: the marker drawn at each point (square, triangle or circle).
    marker: str = ""
    marker_size: float = 2.4


@dataclass(frozen=True)
class AtlasContext:
    """Registered context for the atlas; every member is optional."""

    dem: Path | None = None
    basemap: Path | None = None
    basemap_title: str = "Satellite composite"
    #: Further multi-band composites of the same scene (geology and lithology stretches). The
    #: atlas keeps one basemap, but every composite is imagery worth draping and mapping.
    composites: tuple[tuple[str, Path], ...] = ()
    rasters: tuple[tuple[str, Path], ...] = ()
    vectors: tuple[VectorOverlay, ...] = ()
    sources: tuple[str, ...] = field(default_factory=tuple)

    @property
    def is_empty(self) -> bool:
        return (
            self.dem is None
            and self.basemap is None
            and not self.composites
            and not self.rasters
            and not self.vectors
        )


def resolve_atlas_context(records, raw_index, *, epsg: int) -> AtlasContext:
    """Select context layers from register records already resolved to local paths.

    DEM: ``processing_role == dem-elevation``. Basemap: a ``sentinel-composite`` or
    ``remote-sensing-composite`` raster, preferring a true-colour product. Ratio rasters:
    ``received-alteration`` products, one per ratio, the working-area clip (``WorkingArea``)
    preferred over the licence-only clip because it covers the survey around the licence. Vectors: every
    polygon or line layer registered under a geology evidence group. Anything unresolved on disk
    is skipped and reported in ``sources`` rather than failing the atlas.
    """

    dem = basemap = None
    basemap_title = "Satellite composite"
    rasters: list[tuple[str, Path]] = []
    vectors: list[VectorOverlay] = []
    sources: list[str] = []
    basemap_candidates: list[tuple[int, Path, str]] = []
    ratio_candidates: dict[str, list[tuple[int, Path, Any]]] = {}
    for record in records:
        if getattr(record, "is_sidecar", False):
            continue
        path = raw_index.get(record.filename)
        if path is None:
            continue
        role = str(getattr(record, "processing_role", "") or "")
        suffix = Path(record.filename).suffix.casefold()
        group = str(getattr(record, "evidence_group", "")).casefold()
        if role == "dem-elevation" and suffix in {".tif", ".tiff"} and dem is None:
            dem = path
            sources.append(f"DEM hillshade: {record.filename} (register #{record.no})")
        elif role in {"sentinel-composite", "remote-sensing-composite"} and suffix in {
            ".tif",
            ".tiff",
        }:
            score = 2 if "true" in record.filename.casefold() else 1
            basemap_candidates.append((score, path, record.filename))
        elif role == "received-alteration" and any(
            clip in record.filename.casefold() for clip in ("workingarea", "licenseonly")
        ):
            title = re.sub(r"_B\d+.*$", "", Path(record.filename).stem).replace("_", " ")
            # The same ratio arrives clipped two ways. The working-area clip covers the survey
            # around the licence, so it draws; the licence-only clip is the fallback.
            preference = 0 if "workingarea" in record.filename.casefold() else 1
            ratio_candidates.setdefault(title, []).append((preference, path, record))
        elif "geolog" in group and suffix in {".gpkg", ".shp"}:
            try:
                layers = _vector_layers(path)
            except Exception as exc:  # noqa: BLE001 - a broken layer must not sink the atlas
                sources.append(f"Skipped {record.filename}: {exc}")
                continue
            for layer_name, frame in layers:
                if (
                    not hasattr(frame, "geometry")
                    or frame.empty
                    or getattr(frame, "crs", None) is None
                ):
                    continue
                geometry_types = set(frame.geom_type.dropna())
                if not geometry_types & {
                    "Polygon",
                    "MultiPolygon",
                    "LineString",
                    "MultiLineString",
                }:
                    continue
                if frame.crs.to_epsg() != epsg:
                    frame = frame.to_crs(epsg=epsg)
                is_line = geometry_types <= {"LineString", "MultiLineString"}
                fault_like = is_line or any(
                    token in f"{record.filename} {layer_name}".casefold()
                    for token in ("fault", "hagaral", "structure")
                )
                label_field = None
                if not is_line:
                    label_field = next(
                        (
                            column
                            for column in ("utga_code", "lithology_value", "code", "name", "text_")
                            if column in frame.columns
                        ),
                        None,
                    )
                stem = Path(record.filename).stem
                vectors.append(
                    VectorOverlay(
                        name=f"{stem}: {layer_name}" if layer_name else stem,
                        frame=frame,
                        stroke=FAULT_STROKE if fault_like else GEOLOGY_STROKE,
                        line_width=0.9 if fault_like else 0.4,
                        dashed=False,
                        label_field=label_field,
                        source=f"{record.filename} (register #{record.no})",
                        path=path,
                        layer=layer_name,
                    )
                )
                sources.append(
                    f"{'Structure' if fault_like else 'Geology'}: {record.filename}"
                    f"{' / ' + layer_name if layer_name else ''} (register #{record.no})"
                )
    for title, candidates in ratio_candidates.items():
        candidates.sort(key=lambda item: item[0])
        _preference, path, record = candidates[0]
        rasters.append((f"ASTER {title}", path))
        sources.append(f"ASTER ratio: {record.filename} (register #{record.no})")
    composites: list[tuple[str, Path]] = []
    if basemap_candidates:
        basemap_candidates.sort(key=lambda item: (-item[0], item[2]))
        _score, basemap, name = basemap_candidates[0]
        basemap_title = _composite_title(name, basemap)
        sources.insert(0, f"Basemap: {name}")
        # The same scene in other band combinations - geology and lithology stretches - is
        # imagery in its own right, so it stays available even though only one can be the basemap.
        for _score, path, other in basemap_candidates[1:]:
            composites.append((_composite_title(other, path), path))
            sources.append(f"Satellite composite: {other}")
    return AtlasContext(
        dem=dem,
        basemap=basemap,
        basemap_title=basemap_title,
        composites=tuple(composites),
        rasters=tuple(rasters),
        vectors=tuple(vectors),
        sources=tuple(sources),
    )


def _merged_from_geopackage(gpkg: Path, *, epsg: int, spacing: float):
    """Rebuild the merged field for a finished folder straight from its campaign GeoPackage.

    The package already holds every retained reading of both systems and both coverages, so a
    completed run gains the merged sheet without reprocessing the raw survey.
    """

    import fiona
    import geopandas as gpd

    from mining_pipeline.core.magnetics import interpretation
    from mining_pipeline.core.magnetics.contracts import CampaignSettings

    try:
        layers = set(fiona.listlayers(gpkg))
    except (OSError, ValueError):
        return None, None
    if "magnetic_observations_10hz" not in layers:
        return None, None

    def read(name):
        return gpd.read_file(gpkg, layer=name) if name in layers else None

    airborne = read("magnetic_observations_10hz")
    ground = read("ground_magnetic_observations")
    coverage = read("survey_coverage")
    ground_coverage = read("ground_magnetic_coverage")
    gaps = read("coverage_gaps")
    lines = read("flight_lines")
    nominal = None
    if lines is not None and "spacing_from_previous_m" in lines:
        spacings = lines["spacing_from_previous_m"].dropna()
        nominal = float(spacings.median()) if len(spacings) else None
    try:
        mask_geometry = interpretation.merged_mask_geometry(coverage, ground_coverage, gaps)
        merged = interpretation.build_merged_field(
            airborne,
            ground,
            mask_geometry,
            CampaignSettings(target_epsg=epsg, grid_spacing_m=spacing),
            nominal_spacing_m=nominal,
        )
    except (MagneticCampaignError, ValueError, KeyError):
        # The merged sheet is an extra reading of the same data; it must not sink the atlas.
        return None, ground_coverage
    return merged, ground_coverage


def write_merged_raster(output_dir: Path, prefix: str, epsg: int, merged: dict) -> Path:
    """Write the merged residual field as a COG beside the other interpretation rasters."""

    import rasterio

    from mining_pipeline.core import raster_writers

    output_dir = Path(output_dir)
    destination = output_dir / f"{prefix}_Phase11_Magnetic_{MERGED_TAG}_residual_tmi_v01.tif"
    array = np.flipud(np.asarray(merged["field"], dtype=float)).astype("float32")
    array[~np.isfinite(array)] = -9999.0
    with tempfile.TemporaryDirectory(dir=output_dir) as temporary:
        plain = Path(temporary) / "merged.tif"
        with rasterio.open(
            plain,
            "w",
            driver="GTiff",
            width=array.shape[1],
            height=array.shape[0],
            count=1,
            dtype="float32",
            crs=f"EPSG:{epsg}",
            transform=merged["transform"],
            nodata=-9999.0,
        ) as dataset:
            dataset.write(array, 1)
            dataset.update_tags(
                units="nT",
                grid_method="Harmonica EquivalentSources, both systems in one fit",
                **{
                    key: str(value)
                    for key, value in merged.get("metrics", {}).items()
                    if key.startswith("merged_")
                },
            )
        destination.unlink(missing_ok=True)
        raster_writers.write_cog(
            plain, destination, compress="DEFLATE", predictor="3", overview_resampling="AVERAGE"
        )
    return destination


def _composite_title(filename: str, path: Path) -> str:
    """Name a satellite composite, saying so when the drawn bands are a guess.

    A three-band file is read as red, green and blue by convention. A file with more bands and no
    declared colour interpretation is a stack whose meaning is not recorded, so drawing its first
    three bands is a choice the title has to admit rather than pass off as a defined product.
    """

    title = f"Satellite composite {Path(filename).stem}"
    try:
        import rasterio

        with rasterio.open(path) as dataset:
            count = int(dataset.count)
            declared = {band.name for band in dataset.colorinterp}
    except (OSError, ValueError):
        return title
    if count > 3 and not {"red", "green", "blue"} <= declared:
        return f"{title} (bands 1-3 of {count}, combination undocumented)"
    return title


def resolve_atlas_context_for_config(config, register) -> AtlasContext:
    """Resolve the atlas context from an area config and its loaded register."""

    from mining_pipeline.core import raw_guard

    raw_archive = getattr(config.paths, "raw_archive", None)
    if raw_archive is None:
        return AtlasContext()
    raw_root = Path(raw_archive)
    if not raw_root.is_dir():
        return AtlasContext()
    index = raw_guard.registered_input_index(raw_root, register)
    return resolve_atlas_context(register, index, epsg=config.target_epsg)


def write_anomaly_atlas(
    output_dir: Path,
    prefix: str,
    *,
    project_name: str,
    run_id: str,
    epsg: int,
    grids: dict[str, np.ndarray],
    transform,
    boundary,
    lines,
    anomalies,
    status: str,
    stage: str,
    grid_spacing_m: float,
    notes: Sequence[str] = (),
    inversion_slices: Sequence[Path] = (),
    context: AtlasContext | None = None,
    bodies: Sequence[dict] = (),
    surface_elevation_m: float | None = None,
    merged: dict | None = None,
    airborne_coverage=None,
    ground_coverage=None,
    followup=None,
    ip_support=None,
    delivered=None,
    terrain_of=None,
    euler=None,
    cutoff_percentile: float | None = None,
    section_count: int = 4,
    euler_window_m: float | None = None,
    historical=None,
    ip_inversion=None,
    geomodel=None,
    inventory: dict | None = None,
    ground: dict | None = None,
) -> Path:
    """Write ``<prefix>_Phase11_Magnetic_Anomaly_Atlas_v01.pdf`` and return its path.

    ``merged`` is the output of :func:`interpretation.build_merged_field`: one continuous field
    over everything both systems recorded, which leads the atlas because it is the sheet a reader
    wants first. ``followup`` is a :class:`magnetic_followup.FollowupProposal`; when one exists
    the atlas closes with its map sheet and schedule, ahead of the anomaly table.
    ``ip_support`` is an :class:`ip_survey.IpLineSupport`: each acquired IP line gets a
    pseudo-section sheet and is drawn on the proposal sheet. ``delivered`` is a
    :class:`delivered_vectors.DeliveredVectors`: its outlines are drawn on the merged, residual
    and proposal sheets and listed on the sources page. ``euler`` is the Euler solution cloud
    (see :mod:`core.magnetics.euler`); ``terrain_of`` samples ground elevation for the model
    sections, which are planned from the body parts under ``output_dir/inversion`` and drawn
    with the sensitivity ``cutoff_percentile`` applied. Inversion QC sheets are built from the
    residual tables and metadata every scope writes.
    """

    from mining_pipeline.products import magnetic_atlas_qc as qc

    output_dir = Path(output_dir)
    context = context or AtlasContext()
    parts = _load_parts(output_dir)
    # The sheets draw the percentile bodies; absolute-cutoff shells live in the scene and
    # the project, where they can be switched on beside them.
    bodies = [body for body in bodies if str(body.get("level_kind") or "percentile") != "absolute"]
    grid_extent = _grid_extent(next(iter(grids.values())).shape, transform)
    bounds = _union_bounds(tuple(boundary.total_bounds), grid_extent)
    # Two frames: the licence for the one location sheet, the surveyed ground (plus a
    # margin) for every sheet that is about reading the data. At Nergui Undur the licence
    # is five times the survey and would shrink the grids to a corner.
    frame = pdf_map.map_frame(bounds)
    frame_extent = (frame.xmin, frame.ymin, frame.xmax, frame.ymax)
    # The data sheets frame every surveyed piece of ground, flown and walked: a walking
    # block outside the flight box would otherwise be cropped off the very sheets that
    # are supposed to show the field.
    ground_grids = (ground or {}).get("grids") or {}
    ground_transform = (ground or {}).get("transform")
    ground_extent = (
        _grid_extent(next(iter(ground_grids.values())).shape, ground_transform)
        if ground_grids and ground_transform is not None
        else None
    )
    surveyed_extent = (
        grid_extent if ground_extent is None else _union_bounds(grid_extent, ground_extent)
    )
    survey_frame = pdf_map.map_frame(_pad_extent(surveyed_extent, SURVEY_FRAME_MARGIN))
    survey_extent = (survey_frame.xmin, survey_frame.ymin, survey_frame.xmax, survey_frame.ymax)
    # At survey scale the line traces overprint the grids; coverage is read from the merged
    # sheet and the location sheet, so the data sheets draw the picks and outlines only.
    no_lines = lines.iloc[0:0] if lines is not None and len(lines) else lines
    subtitle = f"{project_name}  |  run {run_id}  |  {status} / {stage}  |  EPSG:{epsg}"
    page_specs = [
        spec for spec in GRID_PAGES if spec[0] in grids and spec[0] not in LEAN_SKIPPED_GRIDS
    ]
    if not page_specs:
        raise MagneticCampaignError("no interpretation grid is available for the anomaly atlas")

    underlay = _underlay_image(context, survey_frame, epsg)
    basemap = _basemap_image(context, frame, epsg)
    vectors = _clip_vectors(context.vectors, frame_extent)
    survey_vectors = _clip_vectors(context.vectors, survey_extent)
    # The residual sheet carries the geology and the old workings; the delivered outlines
    # (241 polygons at zuun) stay on the merged and proposal sheets, where the comparison is
    # the point, unless there is no merged sheet to carry them.
    historical_overlays = historical_overlay_vectors(historical, survey_extent)
    residual_overlays = [
        *historical_overlays,
        *(delivered_overlay_vectors(delivered, survey_extent) if merged is None else ()),
    ]
    summary = [
        f"Grid spacing {grid_spacing_m:g} m; {len(lines)} survey line(s).",
        f"{len(anomalies)} anomaly pick(s) on {_pick_basis(anomalies)}.",
        *notes,
        *(("Underlay: DEM hillshade.",) if underlay is not None else ()),
        INTERPRETATION_CAVEAT,
    ]
    pages: list[pdf_map.PdfPage] = []
    pages.extend(
        _summary_pages(
            subtitle,
            inventory=inventory,
            anomalies=anomalies,
            parts=parts,
            bodies=bodies,
            followup=followup,
            ip_inversion=ip_inversion,
            geomodel=geomodel,
            historical=historical,
            merged=merged,
            ground=ground,
            notes=notes,
        )
    )
    if merged is not None:
        merged_field = np.asarray(merged["field"], dtype=float)
        metrics = merged.get("metrics", {})
        inferred = merged.get("inferred")
        overlap = metrics.get("merged_overlap_median_difference_nt")
        # This sheet is about reading the field, so it frames the surveyed ground rather than the
        # whole licence: at Nergui Undur the licence is five times the survey and would shrink the
        # data to a corner. The licence outline still draws, clipped to the frame.
        merged_extent = _grid_extent(merged_field.shape, merged["transform"])
        merged_frame = pdf_map.map_frame(merged_extent)
        pages.append(
            _merged_field_page(
                merged_frame,
                np.flipud(merged_field),
                merged_extent,
                subtitle=subtitle,
                boundary=boundary,
                lines=lines,
                anomalies=anomalies,
                airborne_coverage=airborne_coverage,
                ground_coverage=ground_coverage,
                inferred_top_first=None if inferred is None else np.flipud(np.asarray(inferred)),
                vectors=[
                    *delivered_overlay_vectors(delivered, merged_extent),
                    *historical_overlay_vectors(historical, merged_extent),
                ],
                summary=[
                    "Every reading of both systems in one equivalent-source model at its own "
                    "elevation, predicted onto a single surface, so there is no seam to level.",
                    f"{metrics.get('merged_bins_airborne', 0):,} UAV and "
                    f"{metrics.get('merged_bins_ground', 0):,} ground bins over "
                    f"{metrics.get('merged_area_ha', 0):,.0f} ha at "
                    f"{metrics.get('merged_grid_spacing_m', grid_spacing_m):g} m.",
                    f"Prediction surface {metrics.get('merged_prediction_height_m', 0):,.0f} m, "
                    "above every reading; short wavelengths the ground survey saw are attenuated "
                    "at that height.",
                    f"Hatched: {metrics.get('merged_inferred_marked_area_ha', 0):,.0f} ha of "
                    f"{metrics.get('merged_inferred_area_ha', 0):,.0f} ha lying further than "
                    f"{metrics.get('merged_inferred_beyond_m', 0):,.0f} m from any reading, in "
                    "patches over a hectare; interpolated rather than measured.",
                    *(
                        (
                            f"Where both systems covered the same ground the walking survey reads "
                            f"{overlap:+,.0f} nT against the UAV, an unlevelled difference the "
                            "joint model absorbs as an elevation effect.",
                        )
                        if isinstance(overlap, int | float)
                        else ()
                    ),
                    INTERPRETATION_CAVEAT,
                ],
                page_number=len(pages) + 1,
            )
        )
    if inventory and inventory.get("sources"):
        pages.append(_inventory_page(inventory, subtitle, len(pages) + 1))
    ground_note = (
        "Both systems, one colour scale: the UAV grid plus the GEM GSM-19W walking grid, "
        "on top where they overlap."
    )
    for index, (name, title, units, ramp_name, stretch) in enumerate(page_specs):
        grid = np.asarray(grids[name], dtype=float)
        companion = ground_grids.get(name)
        walked = (
            (np.flipud(np.asarray(companion, dtype=float)), ground_extent)
            if companion is not None and ground_extent is not None
            else None
        )
        pages.append(
            _grid_page(
                survey_frame,
                np.flipud(grid),
                _grid_extent(grid.shape, transform),
                walked=walked,
                coverages=(
                    (
                        (airborne_coverage, (0.05, 0.05, 0.05), False),
                        (ground_coverage, (0.00, 0.35, 0.85), True),
                    )
                    if walked is not None
                    else ()
                ),
                title=f"{title} ({units})",
                subtitle=subtitle,
                units=units,
                ramp=SEQUENTIAL if ramp_name == "sequential" else DIVERGING,
                stretch=stretch,
                boundary=boundary,
                lines=no_lines,
                anomalies=anomalies,
                label_anomalies=index < 2,
                summary=(
                    [*summary, *((ground_note,) if walked is not None else ())]
                    if index == 0
                    else (
                        *((qc.RTP_CAVEAT,) if name == "reduced_to_pole" else ()),
                        *((ground_note,) if walked is not None else ()),
                    )
                ),
                page_number=len(pages) + 1,
                underlay=underlay,
                vectors=[*survey_vectors, *residual_overlays] if index == 0 else (),
                shaded=name in SHADED_GRIDS,
            )
        )
    if ground is not None and "residual_tmi" in (ground.get("grids") or {}):
        pages.extend(
            _ground_field_pages(
                ground,
                subtitle=subtitle,
                boundary=boundary,
                anomalies=anomalies,
                context=context,
                epsg=epsg,
                airborne_coverage=airborne_coverage,
                first_page=len(pages) + 1,
            )
        )
    if euler is not None and len(euler) and "residual_tmi" in grids:
        # The solution cloud is read at survey scale, not licence scale.
        residual = np.asarray(grids["residual_tmi"], dtype=float)
        euler_frame = pdf_map.map_frame(_grid_extent(residual.shape, transform))
        pages.append(
            qc.euler_page(
                euler_frame,
                np.flipud(residual),
                _grid_extent(residual.shape, transform),
                euler,
                anomalies,
                parts,
                boundary,
                no_lines,
                anomalies,
                subtitle=subtitle,
                page_number=len(pages) + 1,
                underlay=_underlay_image(context, euler_frame, epsg),
                window_m=euler_window_m,
            )
        )
    if basemap is not None:
        pages.append(
            _image_page(
                frame,
                basemap,
                frame_extent,
                title=f"{context.basemap_title} with survey lines, geology and anomaly picks",
                subtitle=subtitle,
                boundary=boundary,
                lines=lines,
                anomalies=anomalies,
                vectors=vectors,
                page_number=len(pages) + 1,
                legend_note="Location sheet: imagery is orientation context only; colours are not calibrated.",
            )
        )
    for path in _lean_slices(inversion_slices):
        page = _inversion_slice_page(
            survey_frame, path, subtitle, boundary, no_lines, anomalies, len(pages) + 1, underlay
        )
        if page is not None:
            pages.append(page)
    if bodies and "residual_tmi" in grids:
        residual = np.asarray(grids["residual_tmi"], dtype=float)
        elevation = iso_bodies.surface_elevation_for(bodies, surface_elevation_m)
        pages.append(
            _oblique_page(
                residual,
                _grid_extent(residual.shape, transform),
                bodies,
                boundary,
                elevation,
                subtitle=subtitle,
                epsg=epsg,
                page_number=len(pages) + 1,
            )
        )
        pages.append(
            _footprint_page(
                survey_frame,
                np.flipud(residual),
                _grid_extent(residual.shape, transform),
                bodies,
                boundary,
                no_lines,
                subtitle=subtitle,
                page_number=len(pages) + 1,
            )
        )
    pages.extend(qc.inversion_qc_pages(output_dir / "inversion", subtitle, len(pages) + 1))
    section_sheets, _sections_path = qc.section_pages(
        output_dir,
        prefix,
        epsg=epsg,
        grids=grids,
        transform=transform,
        terrain_of=terrain_of or _flat_terrain(bodies, surface_elevation_m),
        parts=parts,
        ip_lines=ip_support.lines if ip_support is not None else None,
        collars=(followup.collars if followup is not None and len(followup.collars) else None),
        boundary=boundary,
        subtitle=subtitle,
        first_page=len(pages) + 1,
        count=section_count,
        cutoff_percentile=cutoff_percentile,
        historical=historical,
    )
    pages.extend(section_sheets)
    if ip_support is not None and len(ip_support.readings):
        pages.extend(_ip_pseudosection_pages(ip_support, subtitle, len(pages) + 1))
    if ip_inversion is not None and not ip_inversion.is_empty:
        pages.extend(
            qc.ip_inversion_pages(
                ip_inversion,
                subtitle,
                len(pages) + 1,
                stations=ip_support.stations if ip_support is not None else None,
                collars=(
                    followup.collars if followup is not None and len(followup.collars) else None
                ),
                historical_records=qc._historical_collar_records(historical),
            )
        )
    if geomodel is not None and "residual_tmi" in grids:
        residual = np.asarray(grids["residual_tmi"], dtype=float)
        pages.extend(
            qc.geomodel_pages(
                geomodel,
                subtitle,
                len(pages) + 1,
                extent=_grid_extent(residual.shape, transform),
                boundary=boundary,
                lines=lines,
                anomalies=anomalies,
                context=context,
                epsg=epsg,
                terrain_of=terrain_of or _flat_terrain(bodies, surface_elevation_m),
                collars=(
                    followup.collars if followup is not None and len(followup.collars) else None
                ),
                historical_records=qc._historical_collar_records(historical),
            )
        )
    if followup is not None and not followup.is_empty and "residual_tmi" in grids:
        residual = np.asarray(grids["residual_tmi"], dtype=float)
        pages.extend(
            _followup_pages(
                frame,
                np.flipud(residual),
                _grid_extent(residual.shape, transform),
                followup,
                boundary=boundary,
                lines=lines,
                anomalies=anomalies,
                subtitle=subtitle,
                epsg=epsg,
                first_page=len(pages) + 1,
                context=context,
                ip_lines=ip_support.lines if ip_support is not None else None,
                delivered=delivered,
                historical=historical,
            )
        )
    pages.extend(_table_pages(anomalies, subtitle, epsg, len(pages) + 1))
    drawn_overlays = [*delivered_overlay_vectors(delivered, survey_extent), *historical_overlays]
    if context.sources or vectors or drawn_overlays:
        pages.append(_sources_page(context, [*vectors, *drawn_overlays], subtitle, len(pages) + 1))
    destination = output_dir / f"{prefix}_Phase11_Magnetic_Anomaly_Atlas_v01.pdf"
    return pdf_map.write_pdf_document(
        destination, pages, page_width=PAGE_WIDTH, page_height=PAGE_HEIGHT
    )


def _load_parts(output_dir: Path):
    """The body parts table under ``output_dir/inversion`` (empty when there is none)."""

    import pandas as pd

    from mining_pipeline.products import magnetic_followup

    try:
        return magnetic_followup.load_parts(output_dir)
    except (OSError, ValueError, KeyError):
        return pd.DataFrame()


def _flat_terrain(bodies: Sequence[dict], fallback: float | None):
    """A terrain sampler at one elevation, for sections without a DEM at hand."""

    elevation = iso_bodies.surface_elevation_for(bodies, fallback)

    def sample(eastings, northings):
        return np.full(len(np.asarray(eastings)), elevation, dtype=float)

    return sample


def _field_shade(top_first: np.ndarray, vmin: float, vmax: float, *, relief: float = 24.0):
    """Hillshade of the field surface itself: a 0-1 multiplier for the rendered colours."""

    array = np.asarray(top_first, dtype=float)
    span = (vmax - vmin) if vmax > vmin else 1.0
    surface = np.clip((array - vmin) / span, -0.5, 1.5) * relief
    return _hillshade(surface, 1.0)


def write_anomaly_csv(output_dir: Path, prefix: str, anomalies) -> Path:
    import pandas as pd

    path = Path(output_dir) / f"{prefix}_Phase11_Magnetic_Anomaly_Picks_v01.csv"
    columns = [column for column in PICK_COLUMNS if column in anomalies]
    frame = pd.DataFrame(anomalies.drop(columns="geometry", errors="ignore"))[columns]
    frame.to_csv(path, index=False, lineterminator="\n", float_format="%.3f")
    return path


def build_atlas_from_deliverables(
    directory: Path,
    *,
    boundary,
    epsg: int,
    project_name: str,
    context: AtlasContext | None = None,
) -> tuple[Path, ...]:
    """Pick anomalies and write the atlas for an already-processed campaign folder.

    Reads the interpretation rasters, the campaign GeoPackage and the manifest that the campaign
    workflow wrote, so a run completed before the atlas existed gains it without reprocessing.
    Appends the ``magnetic_anomaly_picks`` layer to the GeoPackage and writes a sidecar manifest.
    """

    import fiona
    import geopandas as gpd
    import rasterio

    from mining_pipeline.core import vector_io

    directory = Path(directory)
    manifests = sorted(directory.glob("*_Phase11_Magnetic_Campaign_Manifest_v01.json"))
    if not manifests:
        raise MagneticCampaignError(f"no Phase 11 campaign manifest under {directory}")
    manifest_path = manifests[0]
    prefix = manifest_path.name.removesuffix("_Phase11_Magnetic_Campaign_Manifest_v01.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    gpkg = directory / f"{prefix}_Phase11_Magnetic_Campaign_Data_v01.gpkg"
    if not gpkg.is_file():
        raise MagneticCampaignError(f"campaign GeoPackage is missing: {gpkg}")
    lines = gpd.read_file(gpkg, layer="flight_lines")
    coverage = gpd.read_file(gpkg, layer="survey_coverage")

    grids: dict[str, np.ndarray] = {}
    transform = None
    grid_family = ""
    for family in ("Magnetic", "Ground_Magnetic"):
        for raster in sorted(directory.glob(f"{prefix}_Phase11_{family}_*_v01.tif")):
            name = raster.name.removeprefix(f"{prefix}_Phase11_{family}_").removesuffix("_v01.tif")
            if name.startswith(f"{MERGED_TAG}_"):
                # The merged UAV-and-ground field is a product of these grids, on its own extent.
                # It is rebuilt below, never read back as an interpretation grid: on a
                # case-sensitive filesystem it sorts first and would otherwise set the transform
                # every real grid is then rejected against.
                continue
            with rasterio.open(raster) as dataset:
                array = dataset.read(1).astype(float)
                if dataset.nodata is not None:
                    array[array == dataset.nodata] = np.nan
                if transform is None:
                    transform = dataset.transform
                elif not _same_transform(transform, dataset.transform, array.shape, grids):
                    continue
            grids[name] = np.flipud(array)
        if grids:
            grid_family = family
            break
    ground_grids: dict[str, np.ndarray] = {}
    ground_transform = None
    # A ground-only campaign has no airborne family, so the loop above already loaded these
    # very rasters as the interpretation grids; loading them again would pick every anomaly
    # twice and draw one field as two sheets.
    for raster in (
        sorted(directory.glob(f"{prefix}_Phase11_Ground_Magnetic_*_v01.tif"))
        if grid_family == "Magnetic"
        else ()
    ):
        name = raster.name.removeprefix(f"{prefix}_Phase11_Ground_Magnetic_").removesuffix(
            "_v01.tif"
        )
        with rasterio.open(raster) as dataset:
            array = dataset.read(1).astype(float)
            if dataset.nodata is not None:
                array[array == dataset.nodata] = np.nan
            if ground_transform is None:
                ground_transform = dataset.transform
            elif not _same_transform(
                ground_transform, dataset.transform, array.shape, ground_grids
            ):
                continue
        ground_grids[name] = np.flipud(array)
    if not grids or transform is None:
        raise MagneticCampaignError(f"no interpretation rasters under {directory}")

    boundary = boundary.to_crs(epsg=epsg)
    ground_coverage = None
    if "ground_magnetic_coverage" in fiona.listlayers(gpkg):
        ground_coverage = gpd.read_file(gpkg, layer="ground_magnetic_coverage")
    ground_lines = None
    if "ground_magnetic_lines" in fiona.listlayers(gpkg):
        ground_lines = gpd.read_file(gpkg, layer="ground_magnetic_lines")
    picks = pick_with_ground_survey(
        grids,
        transform,
        boundary,
        epsg=epsg,
        coverage=coverage,
        ground_grids=ground_grids,
        ground_transform=ground_transform,
        ground_coverage=ground_coverage,
    )
    slices = tuple(sorted(directory.glob("inversion/**/*_Depth_*m_v01.tif")))
    body_records = iso_bodies.load_bodies(directory / "inversion")
    from mining_pipeline.products import magnetic_followup

    followup = magnetic_followup.load_proposal(directory, prefix)
    from mining_pipeline.core import ip_survey

    ip_support = ip_survey.load_ip_support(directory, prefix)
    from mining_pipeline.core import delivered_vectors

    delivered = delivered_vectors.load_delivered_vectors(directory, prefix)
    from mining_pipeline.core import historical_workings

    historical = historical_workings.load_historical_workings(directory, prefix)
    from mining_pipeline.core import ip_inversion as ip_inversion_module

    ip_model = ip_inversion_module.load_ip_inversion(directory, prefix)
    inventory = campaign_inventory(
        manifest.get("sources", []),
        manifest.get("ground_campaign"),
        roots=manifest.get("source_roots", ()),
        duplicates=int((manifest.get("metrics") or {}).get("source_files_duplicated", 0) or 0),
        metrics=manifest.get("metrics"),
        blocks=iso_bodies.campaign_block_summaries(directory, prefix),
    )
    from mining_pipeline.core import geological_model

    geomodel = geological_model.load_geological_model(directory, prefix)
    settings = manifest.get("settings", {}) or {}
    metrics = manifest.get("metrics", {}) or {}
    from mining_pipeline.core.magnetics import euler as euler_module

    terrain_elevation = iso_bodies.surface_elevation_for(
        body_records, metrics.get("terrain_median_m")
    )
    flat_terrain = iso_bodies.terrain_sampler(None, epsg=epsg, fallback_elevation=terrain_elevation)
    euler_window_cells = int(settings.get("euler_window_cells") or 11)
    euler_frame = euler_module.load_euler_solutions(directory, prefix)
    if euler_frame is None:
        # A run finished before Euler existed gains the solution cloud here, on the plane
        # the grids were predicted at (or, unrecorded, a nominal 40 m above the ground).
        plane = metrics.get("prediction_height_m")
        eastings, northings = grid_axes(next(iter(grids.values())).shape, transform)
        computed = euler_module.solutions_for_grids(
            grids,
            eastings,
            northings,
            plane_elevation_m=(
                float(plane) if isinstance(plane, int | float) else terrain_elevation + 40.0
            ),
            terrain_of=flat_terrain,
            structural_indices=tuple(
                float(v) for v in (settings.get("euler_structural_indices") or (1.0, 2.0, 3.0))
            ),
            window_cells=euler_window_cells,
        )
        if len(computed):
            euler_module.write_euler_solutions(directory, prefix, epsg, computed)
            euler_frame = euler_module.load_euler_solutions(directory, prefix)
    merged, merged_ground_coverage = _merged_from_geopackage(
        gpkg, epsg=epsg, spacing=float(settings.get("grid_spacing_m", transform.a))
    )
    if merged is not None:
        write_merged_raster(directory, prefix, epsg, merged)
    atlas = write_anomaly_atlas(
        directory,
        prefix,
        project_name=project_name,
        run_id=str(manifest.get("run_id", "")),
        epsg=epsg,
        grids=grids,
        transform=transform,
        boundary=boundary,
        lines=lines,
        anomalies=picks,
        status=str(manifest.get("status", "")),
        stage=str(manifest.get("stage", "")),
        grid_spacing_m=float(settings.get("grid_spacing_m", transform.a)),
        inversion_slices=slices,
        context=context,
        bodies=body_records,
        merged=merged,
        airborne_coverage=coverage,
        ground_coverage=ground_coverage,
        followup=followup,
        ip_support=ip_support,
        delivered=delivered,
        terrain_of=flat_terrain,
        euler=euler_frame,
        cutoff_percentile=float(settings.get("voxel_min_sensitivity_percentile") or 25.0),
        section_count=int(settings.get("section_count") or 4),
        euler_window_m=euler_window_cells * float(transform.a),
        historical=historical,
        ip_inversion=ip_model,
        geomodel=geomodel,
        inventory=inventory,
        ground=ground_survey_support(
            ground_grids,
            ground_transform,
            ground_coverage,
            coverage,
            manifest,
            lines=ground_lines,
        ),
    )
    csv_path = write_anomaly_csv(directory, prefix, picks)
    from mining_pipeline.core.magnetics import sections as model_sections

    sections_json = directory / f"{prefix}{model_sections.SECTIONS_SUFFIX}.json"
    section_count = (
        len(json.loads(sections_json.read_text(encoding="utf-8"))) if sections_json.is_file() else 0
    )
    if len(picks):
        vector_io.write_layer(picks, gpkg, "magnetic_anomaly_picks")
    sidecar = directory / f"{prefix}_Phase11_Magnetic_Anomaly_Atlas_Manifest_v01.json"
    sidecar.write_text(
        json.dumps(
            {
                "format_version": "1.1.0",
                "source_manifest": manifest_path.name,
                "grids": sorted(grids),
                "inversion_slices": [path.name for path in slices],
                "inversion_bodies": len(body_records),
                "followup_trenches": int(len(followup.trenches)) if followup is not None else 0,
                "followup_scout_holes": int(len(followup.collars)) if followup is not None else 0,
                "ip_lines": ip_support.line_count if ip_support is not None else 0,
                "delivered_vector_layers": len(delivered.layers) if delivered is not None else 0,
                "euler_solutions": int(len(euler_frame)) if euler_frame is not None else 0,
                "model_sections": section_count,
                "historical_collars": (
                    int(len(historical.collars)) if historical is not None else 0
                ),
                "ip_inverted_lines": len(ip_model.lines) if ip_model is not None else 0,
                "geological_model_units": len(geomodel.units) if geomodel is not None else 0,
                "context_sources": list((context or AtlasContext()).sources),
                **(merged or {}).get("metrics", {}),
                **pick_summary(picks, grids),
                "outputs": [atlas.name, csv_path.name],
                "caveat": INTERPRETATION_CAVEAT,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    return (atlas, csv_path, sidecar)


# --------------------------------------------------------------------------- context rasters


def _vector_layers(path: Path):
    import geopandas as gpd

    if path.suffix.casefold() == ".gpkg":
        import fiona

        return [(layer, gpd.read_file(path, layer=layer)) for layer in fiona.listlayers(path)]
    return [("", gpd.read_file(path))]


def _clip_vectors(
    vectors: Sequence[VectorOverlay], extent: tuple[float, float, float, float]
) -> tuple[VectorOverlay, ...]:
    from shapely.geometry import box

    window = box(*extent)
    clipped = []
    for overlay in vectors:
        frame = overlay.frame
        hits = frame[frame.geometry.notna() & frame.geometry.intersects(window)]
        if hits.empty:
            continue
        clipped.append(
            VectorOverlay(
                name=overlay.name,
                frame=hits,
                stroke=overlay.stroke,
                line_width=overlay.line_width,
                dashed=overlay.dashed,
                label_field=overlay.label_field,
                source=overlay.source,
                path=overlay.path,
                layer=overlay.layer,
            )
        )
    return tuple(clipped)


def _raster_to_frame(
    path: Path,
    frame: pdf_map.MapFrame | _Bounds,
    epsg: int,
    *,
    bands: Sequence[int],
    pixels: int = CONTEXT_PIXELS,
):
    """Reproject/resample the raster's bands onto the frame extent (north-up array).

    ``frame`` need only carry ``xmin``/``ymin``/``xmax``/``ymax``: an atlas map frame when drawing
    a page, a plain :class:`_Bounds` when building a scene drape.
    """

    import rasterio
    from affine import Affine
    from rasterio.enums import Resampling
    from rasterio.warp import reproject

    span_x = frame.xmax - frame.xmin
    span_y = frame.ymax - frame.ymin
    width = int(pixels)
    height = max(1, int(round(width * span_y / span_x)))
    cell_x = span_x / width
    cell_y = span_y / height
    destination_transform = Affine(cell_x, 0.0, frame.xmin, 0.0, -cell_y, frame.ymax)
    stack = np.full((len(bands), height, width), np.nan, dtype=float)
    with rasterio.open(path) as dataset:
        for position, band in enumerate(bands):
            target = np.full((height, width), np.nan, dtype="float32")
            reproject(
                source=rasterio.band(dataset, band),
                destination=target,
                dst_transform=destination_transform,
                dst_crs=f"EPSG:{epsg}",
                dst_nodata=np.nan,
                src_nodata=dataset.nodata,
                resampling=Resampling.bilinear,
            )
            stack[position] = target
    return stack, (cell_x + cell_y) / 2.0


def _hillshade(
    elevation: np.ndarray, cell: float, *, azimuth: float = 315.0, altitude: float = 45.0
):
    filled = np.where(np.isfinite(elevation), elevation, np.nanmedian(elevation))
    dy, dx = np.gradient(filled, cell)
    slope = np.arctan(np.hypot(dx, dy))
    aspect = np.arctan2(-dx, dy)
    az = math.radians(360.0 - azimuth + 90.0)
    alt = math.radians(altitude)
    shade = np.sin(alt) * np.cos(slope) + np.cos(alt) * np.sin(slope) * np.cos(az - aspect)
    return np.clip(shade, 0.0, 1.0)


def _underlay_image(context: AtlasContext, frame, epsg: int, *, pixels: int = CONTEXT_PIXELS):
    if context.dem is None:
        return None
    try:
        stack, cell = _raster_to_frame(context.dem, frame, epsg, bands=[1], pixels=pixels)
    except (OSError, ValueError):
        return None
    elevation = stack[0]
    if not np.isfinite(elevation).any():
        return None
    shade = _hillshade(elevation, cell)
    grey = np.clip(np.round(120 + shade * 135), 0, 255).astype(np.uint8)
    grey[~np.isfinite(elevation)] = BACKGROUND[0]
    rgb = np.repeat(grey[..., None], 3, axis=2)
    return pdf_map.PdfImage(width=rgb.shape[1], height=rgb.shape[0], rgb=rgb.tobytes())


def _basemap_image(context: AtlasContext, frame, epsg: int, *, pixels: int = CONTEXT_PIXELS):
    if context.basemap is None:
        return None
    import rasterio

    try:
        with rasterio.open(context.basemap) as dataset:
            count = dataset.count
        bands = [1, 2, 3] if count >= 3 else [1]
        stack, _cell = _raster_to_frame(context.basemap, frame, epsg, bands=bands, pixels=pixels)
    except (OSError, ValueError):
        return None
    finite = np.isfinite(stack).all(axis=0)
    if not finite.any():
        return None
    rgb = np.empty((*finite.shape, 3), dtype=np.uint8)
    rgb[...] = BACKGROUND
    for channel in range(3):
        band = stack[channel if stack.shape[0] == 3 else 0]
        values = band[finite]
        low, high = np.percentile(values, (2.0, 98.0))
        scaled = (band - low) / ((high - low) or 1.0)
        channel_values = np.clip(np.round(scaled[finite] * 255.0), 0, 255).astype(np.uint8)
        rgb[..., channel][finite] = channel_values
    return pdf_map.PdfImage(width=rgb.shape[1], height=rgb.shape[0], rgb=rgb.tobytes())


def _ratio_image(path: Path, frame, epsg: int, *, pixels: int = CONTEXT_PIXELS):
    try:
        stack, _cell = _raster_to_frame(path, frame, epsg, bands=[1], pixels=pixels)
    except (OSError, ValueError):
        return None, 0.0, 0.0
    values = stack[0]
    if not np.isfinite(values).any():
        return None, 0.0, 0.0
    vmin, vmax = _stretch(values, "percentile")
    image = _render_image(values, ALTERATION, vmin, vmax)
    return image, vmin, vmax


# --------------------------------------------------------------------------- rendering helpers


def grid_extent(shape: tuple[int, int], transform) -> tuple[float, float, float, float]:
    """World extent (xmin, ymin, xmax, ymax) of a south-first grid with a north-up transform."""

    return _grid_extent(shape, transform)


#: Name segment that marks the merged UAV-and-ground field among the interpretation rasters.
MERGED_TAG = "Merged"
#: Raster families in the order the 3-D scene prefers them for its field drape. The merged field
#: covers everything both systems recorded with no holes, so it leads where it exists; the airborne
#: grid covers the whole survey; a ground walking-magnetometer grid usually covers a fraction of
#: it, so picking it first would hang a small image over a scene the airborne bodies fill.
RASTER_FAMILIES: tuple[str, ...] = (f"Magnetic_{MERGED_TAG}", "Magnetic", "Ground_Magnetic")


def residual_raster(directory: Path, prefix: str) -> Path | None:
    """The residual TMI raster a scene should drape, airborne before ground."""

    for family in RASTER_FAMILIES:
        raster = Path(directory) / f"{prefix}_Phase11_{family}_residual_tmi_v01.tif"
        if raster.is_file():
            return raster
    return None


def raster_drape(path: Path) -> tuple[np.ndarray, tuple[float, float, float, float]]:
    """A residual-field raster as a scene drape: RGBA, top-first, with its world extent."""

    import rasterio

    with rasterio.open(path) as dataset:
        array = dataset.read(1).astype(float)
        if dataset.nodata is not None:
            array[array == dataset.nodata] = np.nan
        extent = (
            float(dataset.bounds.left),
            float(dataset.bounds.bottom),
            float(dataset.bounds.right),
            float(dataset.bounds.top),
        )
    # residual_rgba expects the pipeline's south-first grid convention; a GeoTIFF is north-first.
    return residual_rgba(np.flipud(array)), extent


def field_drape_name(path: Path) -> str:
    """What to call a residual-field drape, from which family the raster belongs to."""

    name = Path(path).name.casefold()
    if f"_{MERGED_TAG.casefold()}_residual_tmi" in name:
        return "Merged residual field (UAV + ground)"
    if "_ground_magnetic_residual_tmi" in name:
        return "Residual field, ground survey only"
    return "Residual field, UAV survey only"


def residual_rgb(grid: np.ndarray) -> np.ndarray:
    """Top-first RGB rendering of a residual field with the atlas' symmetric diverging stretch."""

    top_first = np.flipud(np.asarray(grid, dtype=float))
    vmin, vmax = _stretch(top_first, "symmetric")
    lookup = _ramp(DIVERGING)
    scaled = (top_first - vmin) / (vmax - vmin if vmax > vmin else 1.0)
    index = np.clip(np.round(scaled * 255.0), 0, 255)
    finite = np.isfinite(top_first)
    rgb = np.empty((*top_first.shape, 3), dtype=np.uint8)
    rgb[...] = BACKGROUND
    rgb[finite] = lookup[index[finite].astype(int)]
    return rgb


def residual_rgba(grid: np.ndarray) -> np.ndarray:
    """:func:`residual_rgb` with an alpha channel that is zero wherever the grid has no data.

    The 3-D scene hangs this image over the bodies. Painting unsurveyed ground in the flat
    background colour would hide whatever sits beneath it, so those pixels are made transparent.
    """

    top_first = np.flipud(np.asarray(grid, dtype=float))
    rgba = np.empty((*top_first.shape, 4), dtype=np.uint8)
    rgba[..., :3] = residual_rgb(grid)
    rgba[..., 3] = np.where(np.isfinite(top_first), 255, 0).astype(np.uint8)
    return rgba


@dataclass(frozen=True)
class _Bounds:
    """The four attributes :func:`_raster_to_frame` reads off a map frame."""

    xmin: float
    ymin: float
    xmax: float
    ymax: float


def context_drapes(
    context: AtlasContext,
    extent: tuple[float, float, float, float],
    *,
    epsg: int,
    pixels: int = 720,
) -> tuple[tuple[str, np.ndarray, tuple[float, float, float, float]], ...]:
    """Named RGBA images of the registered context, resampled onto ``extent``.

    The 3-D scene hangs one of these under the bodies at a time, so every image shares the survey
    extent and the same pixel grid. Alpha is zero where a source has no data there. Returns the
    satellite composite, a DEM hillshade and one image per ASTER ratio, in that order.
    """

    xmin, ymin, xmax, ymax = (float(value) for value in extent)
    bounds = _Bounds(xmin, ymin, xmax, ymax)
    drapes: list[tuple[str, np.ndarray, tuple[float, float, float, float]]] = []
    if context.basemap is not None:
        image = _basemap_image(context, bounds, epsg, pixels=pixels)
        if image is not None:
            drapes.append((context.basemap_title, _pdf_image_rgba(image), extent))
    for title, path in context.composites:
        image = _basemap_image(replace(context, basemap=path), bounds, epsg, pixels=pixels)
        if image is not None:
            drapes.append((title, _pdf_image_rgba(image), extent))
    if context.dem is not None:
        image = _underlay_image(context, bounds, epsg, pixels=pixels)
        if image is not None:
            drapes.append(("DEM hillshade", _pdf_image_rgba(image), extent))
    for title, path in context.rasters:
        image, _vmin, _vmax = _ratio_image(path, bounds, epsg, pixels=pixels)
        if image is not None:
            drapes.append((title, _pdf_image_rgba(image), extent))
    return tuple(drapes)


def _pdf_image_rgba(image) -> np.ndarray:
    """A rendered context image as RGBA, transparent where it was left at the flat background."""

    rgb = np.frombuffer(image.rgb, dtype=np.uint8).reshape(image.height, image.width, 3)
    alpha = np.where((rgb == np.asarray(BACKGROUND, dtype=np.uint8)).all(axis=2), 0, 255)
    return np.dstack((rgb, alpha.astype(np.uint8)))


def _grid_extent(shape: tuple[int, int], transform) -> tuple[float, float, float, float]:
    rows, columns = shape
    xmin = float(transform.c)
    xmax = xmin + columns * float(transform.a)
    ymax = float(transform.f)
    ymin = ymax + rows * float(transform.e)
    return xmin, ymin, xmax, ymax


def _union_bounds(*bounds: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    return (
        min(item[0] for item in bounds),
        min(item[1] for item in bounds),
        max(item[2] for item in bounds),
        max(item[3] for item in bounds),
    )


def _same_transform(reference, candidate, shape, grids) -> bool:
    if not grids:
        return True
    sample = next(iter(grids.values()))
    return sample.shape == shape and all(
        math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-6)
        for a, b in zip(reference[:6], candidate[:6], strict=True)
    )


def _ramp(ramp: str, count: int = 256) -> np.ndarray:
    return color_ramps.lut(ramp, count)


def _stretch(values: np.ndarray, mode: str) -> tuple[float, float]:
    finite = values[np.isfinite(values)]
    if finite.size == 0:
        return -1.0, 1.0
    if mode == "fixed90":
        return -90.0, 90.0
    if mode == "positive":
        top = float(np.percentile(finite, 99.0))
        return 0.0, top if top > 0 else float(finite.max() or 1.0)
    if mode == "symmetric":
        limit = float(np.percentile(np.abs(finite), 98.0))
        limit = limit if limit > 0 else float(np.abs(finite).max() or 1.0)
        return -limit, limit
    low, high = (float(np.percentile(finite, 2.0)), float(np.percentile(finite, 98.0)))
    return (low, high) if high > low else (low - 1.0, high + 1.0)


def _render_image(
    top_first: np.ndarray,
    ramp: str,
    vmin: float,
    vmax: float,
    *,
    opacity: float | None = None,
    shade: np.ndarray | None = None,
) -> pdf_map.PdfImage:
    array = np.asarray(top_first, dtype=float)
    step = max(1, int(math.ceil(max(array.shape) / MAX_IMAGE_PIXELS)))
    if step > 1:
        array = array[::step, ::step]
        if shade is not None:
            shade = np.asarray(shade, dtype=float)[::step, ::step]
    lookup = _ramp(ramp)
    scaled = (array - vmin) / (vmax - vmin if vmax > vmin else 1.0)
    index = np.clip(np.round(scaled * 255.0), 0, 255)
    finite = np.isfinite(array)
    rgb = np.empty((*array.shape, 3), dtype=np.uint8)
    rgb[...] = BACKGROUND
    rgb[finite] = lookup[index[finite].astype(int)]
    if shade is not None:
        factor = 0.55 + 0.45 * np.clip(np.asarray(shade, dtype=float), 0.0, 1.0)
        shaded = np.clip(rgb.astype(float) * factor[..., None], 0, 255).astype(np.uint8)
        rgb[finite] = shaded[finite]
    alpha = None
    if opacity is not None:
        alpha = np.where(finite, int(round(opacity * 255)), 0).astype(np.uint8).tobytes()
    return pdf_map.PdfImage(
        width=array.shape[1], height=array.shape[0], rgb=rgb.tobytes(), alpha=alpha
    )


def _colour_bar(
    x: float, y: float, height: float, ramp: str, vmin: float, vmax: float, units: str
) -> list[str]:
    lookup = _ramp(ramp, 64)
    segment = height / len(lookup)
    commands = []
    for index, colour in enumerate(lookup):
        fill = " ".join(f"{value / 255:.3f}" for value in colour)
        commands.append(f"{fill} rg {x:.2f} {y + index * segment:.2f} 14 {segment + 0.2:.2f} re f")
    commands.extend(("0 0 0 RG", "0.45 w", f"{x:.2f} {y:.2f} 14 {height:.2f} re S", "0 0 0 rg"))
    for fraction in (0.0, 0.25, 0.5, 0.75, 1.0):
        value = vmin + fraction * (vmax - vmin)
        tick_y = y + fraction * height
        commands.append(f"{x + 14:.2f} {tick_y:.2f} m {x + 18:.2f} {tick_y:.2f} l S")
        commands.append(pdf_map.pdf_text(x + 21, tick_y - 2, _format_value(value), 6))
    commands.append(pdf_map.pdf_text(x, y + height + 8, units, 7))
    return commands


def _format_value(value: float) -> str:
    if not math.isfinite(value):
        return "n/a"
    magnitude = abs(value)
    if magnitude >= 1000:
        return f"{value:,.0f}"
    if magnitude >= 10:
        return f"{value:.1f}"
    return f"{value:.3g}"


def _vector_commands(frame: pdf_map.MapFrame, vectors: Sequence[VectorOverlay]) -> list[str]:
    commands: list[str] = []
    labels_left = MAX_VECTOR_LABELS
    for overlay in vectors:
        stroke = " ".join(f"{value:g}" for value in overlay.stroke)
        commands.extend(
            (
                f"{stroke} RG",
                f"{overlay.line_width:g} w",
                "[3 2] 0 d" if overlay.dashed else "[] 0 d",
            )
        )
        for geometry in overlay.frame.geometry:
            if geometry is None or geometry.is_empty:
                continue
            if geometry.geom_type in {"Point", "MultiPoint"}:
                commands.append(f"{stroke} rg")
                for point in getattr(geometry, "geoms", [geometry]):
                    x, y = frame.transform(float(point.x), float(point.y))
                    commands.extend(_marker_commands(overlay.marker, x, y, overlay.marker_size))
                continue
            commands.extend(frame.geometry_commands(geometry))
        commands.append("[] 0 d")
        if overlay.label_field and overlay.label_field in overlay.frame.columns:
            commands.append("0.15 0.15 0.15 rg")
            for text, geometry in zip(
                overlay.frame[overlay.label_field], overlay.frame.geometry, strict=True
            ):
                if labels_left <= 0 or geometry is None or geometry.is_empty or text is None:
                    continue
                point = geometry.representative_point()
                inside = frame.xmin <= point.x <= frame.xmax and frame.ymin <= point.y <= frame.ymax
                if not inside:
                    continue
                x, y = frame.transform(float(point.x), float(point.y))
                commands.append(pdf_map.pdf_text(x - 4, y - 2, str(text)[:12], 5.5))
                labels_left -= 1
    return commands


def _overlay_commands(
    frame: pdf_map.MapFrame, boundary, lines, anomalies, *, label: bool, vectors=()
) -> list[str]:
    commands = _vector_commands(frame, vectors)
    commands.extend(("0.1 0.1 0.35 RG", "0.5 w", "[] 0 d"))
    for geometry in lines.geometry:
        if geometry is not None and not geometry.is_empty:
            commands.extend(frame.geometry_commands(geometry))
    commands.extend(("0.75 0.05 0.05 RG", "1.2 w", "[4 3] 0 d"))
    for geometry in boundary.geometry:
        commands.extend(frame.geometry_commands(geometry))
    commands.append("[] 0 d")
    if len(anomalies):
        commands.extend(("1 1 1 RG", "1.6 w"))
        for point in anomalies.geometry:
            x, y = frame.transform(float(point.x), float(point.y))
            commands.extend(pdf_map.circle_commands(x, y, 5.0))
        commands.extend(("0 0 0 RG", "0.7 w"))
        for point in anomalies.geometry:
            x, y = frame.transform(float(point.x), float(point.y))
            commands.extend(pdf_map.circle_commands(x, y, 5.0))
        if label:
            commands.append("0 0 0 rg")
            for anomaly_id, point in zip(anomalies["anomaly_id"], anomalies.geometry, strict=True):
                x, y = frame.transform(float(point.x), float(point.y))
                commands.append(pdf_map.pdf_text(x + 6, y + 4, str(anomaly_id), 6))
    return commands


def _marker_commands(kind: str, x: float, y: float, size: float) -> list[str]:
    if kind == "triangle":
        return [
            f"{x:.2f} {y + size:.2f} m {x + size:.2f} {y - size * 0.8:.2f} l "
            f"{x - size:.2f} {y - size * 0.8:.2f} l h f"
        ]
    if kind == "circle":
        return pdf_map.circle_commands(x, y, size, fill=True)
    return [f"{x - size:.2f} {y - size:.2f} {2 * size:.2f} {2 * size:.2f} re f"]


def _legend_spacing(anomalies, vectors: Sequence[VectorOverlay]) -> tuple[float, float]:
    """Row spacing and text size: tighter once the legend has more than seven entries."""

    entries = 2 + (1 if len(anomalies) else 0) + len(_legend_keys(vectors))
    return (16.0, 8.0) if entries <= 7 else (12.0, 7.0)


def _legend_keys(vectors: Sequence[VectorOverlay]) -> list[tuple]:
    keys: list[tuple] = []
    for overlay in vectors:
        label = overlay.legend_label or (
            "Mapped structure" if overlay.stroke == FAULT_STROKE else "Geology unit outline"
        )
        key = (overlay.stroke, overlay.line_width, label)
        if key not in keys:
            keys.append(key)
    return keys


def _legend(
    frame_top: float, anomalies, vectors: Sequence[VectorOverlay] = (), *, show_lines: bool = True
) -> list[str]:
    commands = [pdf_map.pdf_text(LEGEND_X, frame_top, "Legend", 11)]
    step, size = _legend_spacing(anomalies, vectors)
    y = frame_top - 18
    commands.extend(("0.75 0.05 0.05 RG", "1.2 w", "[4 3] 0 d"))
    commands.append(f"{LEGEND_X:.2f} {y:.2f} m {LEGEND_X + 30:.2f} {y:.2f} l S")
    commands.extend(("[] 0 d", "0 0 0 rg"))
    commands.append(pdf_map.pdf_text(LEGEND_X + 38, y - 3, "Licence boundary", size))
    if show_lines:
        y -= step
        commands.extend(("0.1 0.1 0.35 RG", "0.5 w"))
        commands.append(f"{LEGEND_X:.2f} {y:.2f} m {LEGEND_X + 30:.2f} {y:.2f} l S")
        commands.append(pdf_map.pdf_text(LEGEND_X + 38, y - 3, "Survey lines", size))
    if len(anomalies):
        y -= step
        commands.extend(("0 0 0 RG", "0.7 w"))
        commands.extend(pdf_map.circle_commands(LEGEND_X + 15, y, 5.0))
        ground = any(
            str(value).startswith(anomalies_module.GROUND_PICK_PREFIX)
            for value in anomalies.get("anomaly_id", [])
        )
        label = "Anomaly pick (AN-nnn UAV, GN-nnn ground)" if ground else "Anomaly pick (AN-nnn)"
        commands.append(pdf_map.pdf_text(LEGEND_X + 38, y - 3, label, size))
    seen: set[tuple[tuple[float, float, float], float, str]] = set()
    for overlay in vectors:
        label = overlay.legend_label or (
            "Mapped structure" if overlay.stroke == FAULT_STROKE else "Geology unit outline"
        )
        key = (overlay.stroke, overlay.line_width, label)
        if key in seen:
            continue
        seen.add(key)
        y -= step
        stroke = " ".join(f"{value:g}" for value in overlay.stroke)
        if overlay.marker:
            commands.append(f"{stroke} rg")
            commands.extend(
                _marker_commands(overlay.marker, LEGEND_X + 15, y, overlay.marker_size + 0.6)
            )
        else:
            commands.extend(
                (
                    f"{stroke} RG",
                    f"{overlay.line_width:g} w",
                    "[3 2] 0 d" if overlay.dashed else "[] 0 d",
                )
            )
            commands.append(f"{LEGEND_X:.2f} {y:.2f} m {LEGEND_X + 30:.2f} {y:.2f} l S")
        commands.append("[] 0 d")
        commands.append(pdf_map.pdf_text(LEGEND_X + 38, y - 3, label, size))
    commands.extend(("0 0 0 RG", "0 0 0 rg"))
    return commands


def _notes_column(summary: Sequence[str], y: float) -> list[str]:
    """Notes under the legend; what would run into the footer continues along the page foot."""

    commands: list[str] = []
    spill: list[str] = []
    for note in summary:
        for line in textwrap.wrap(note, 34):
            if y < 48.0:
                spill.append(line)
                continue
            commands.append(pdf_map.pdf_text(LEGEND_X, y, line, 6))
            y -= 8.5
        if y >= 48.0:
            y -= 3
    if spill:
        # One line between the graticule labels and the footer; the rest is in the manifest.
        text = " ".join(spill)
        line = textwrap.wrap(text, 165)[0] if text else ""
        if len(text) > len(line):
            line = line.rstrip(" ,;") + " ..."
        commands.append(pdf_map.pdf_text(48, 42.0, line, 5.8))
    return commands


def _grid_page(
    frame: pdf_map.MapFrame,
    top_first: np.ndarray,
    extent: tuple[float, float, float, float],
    *,
    title: str,
    subtitle: str,
    units: str,
    ramp,
    stretch: str,
    boundary,
    lines,
    anomalies,
    label_anomalies: bool,
    summary: Sequence[str],
    page_number: int,
    underlay: pdf_map.PdfImage | None = None,
    vectors: Sequence[VectorOverlay] = (),
    opacity: float | None = None,
    shaded: bool = False,
    walked: tuple[np.ndarray, tuple[float, float, float, float]] | None = None,
    coverages: Sequence[tuple[Any, tuple[float, float, float], bool]] = (),
) -> pdf_map.PdfPage:
    # One colour scale has to describe everything drawn, so it is stretched over both grids.
    vmin, vmax = _stretch(
        top_first if walked is None else np.concatenate((top_first.ravel(), walked[0].ravel())),
        stretch,
    )
    effective_opacity = opacity if opacity is not None else (GRID_OPACITY if underlay else None)
    image = _render_image(
        top_first,
        ramp,
        vmin,
        vmax,
        opacity=effective_opacity,
        shade=_field_shade(top_first, vmin, vmax) if shaded else None,
    )
    images = {"Im1": image}
    content = ["1 1 1 rg", f"0 0 {PAGE_WIDTH:.2f} {PAGE_HEIGHT:.2f} re f"]
    content.extend(frame.open_commands())
    if underlay is not None:
        images["Im0"] = underlay
        content.extend(frame.image_commands("Im0", frame.xmin, frame.ymin, frame.xmax, frame.ymax))
    content.extend(frame.image_commands("Im1", *extent))
    if walked is not None:
        # This layer must carry alpha: without an opacity the renderer paints the cells outside
        # the walked ground in the background colour, and the opaque rectangle that makes would
        # rub out the flown grid underneath it.
        images["Im2"] = _render_image(
            walked[0],
            ramp,
            vmin,
            vmax,
            opacity=effective_opacity if effective_opacity is not None else 1.0,
            shade=_field_shade(walked[0], vmin, vmax) if shaded else None,
        )
        content.extend(frame.image_commands("Im2", *walked[1]))
    content.extend(frame.graticule_commands())
    for coverage_frame, stroke, dashed in coverages:
        if coverage_frame is None or not len(coverage_frame):
            continue
        content.append("1.6 w" if dashed else "1.4 w")
        content.append("[6 3] 0 d" if dashed else "[] 0 d")
        content.append("{:g} {:g} {:g} RG".format(*stroke))
        for geometry in _coverage_outline(coverage_frame):
            content.extend(frame.geometry_commands(geometry))
        content.append("[] 0 d")
    content.extend(
        _overlay_commands(frame, boundary, lines, anomalies, label=label_anomalies, vectors=vectors)
    )
    content.extend(frame.close_commands())
    content.extend(
        (
            pdf_map.pdf_text(48, 560, title, 15),
            pdf_map.pdf_text(48, 544, subtitle, 8),
        )
    )
    # A long legend (delivered outlines, historical workings) lifts the colour bar and the
    # legend into the empty space under the north arrow so the notes keep their room.
    long_legend = _legend_spacing(anomalies, vectors)[0] < 16.0
    bar_y, legend_top = (360.0, 335.0) if long_legend else (300.0, 275.0)
    content.extend(_colour_bar(LEGEND_X, bar_y, 130, ramp, vmin, vmax, units))
    content.extend(
        _legend(legend_top, anomalies, vectors, show_lines=lines is not None and len(lines) > 0)
    )
    y = min(190.0 if vectors else 200.0, _legend_bottom(legend_top, anomalies, vectors) - 14.0)
    content.extend(_notes_column(summary, y))
    content.append(pdf_map.pdf_text(48, 30, "Provisional, non-scoring magnetic interpretation.", 8))
    content.append(pdf_map.pdf_text(760, 30, f"Page {page_number}", 8))
    return pdf_map.PdfPage("\n".join(content), images)


def _merged_field_page(
    frame: pdf_map.MapFrame,
    top_first: np.ndarray,
    extent: tuple[float, float, float, float],
    *,
    subtitle: str,
    boundary,
    lines,
    anomalies,
    airborne_coverage,
    ground_coverage,
    inferred_top_first: np.ndarray | None,
    summary: Sequence[str],
    page_number: int,
    vectors: Sequence[VectorOverlay] = (),
) -> pdf_map.PdfPage:
    """The whole surveyed area as one continuous field, in the full colour range.

    Both systems contribute, so the page carries their coverage outlines: the reader has to be
    able to see which ground the aircraft flew, which the walking magnetometer walked, and where
    the value between readings is interpolation.
    """

    vmin, vmax = _stretch(top_first, "percentile")
    images = {
        "Im1": _render_image(
            top_first, SPECTRUM, vmin, vmax, shade=_field_shade(top_first, vmin, vmax)
        )
    }
    content = ["1 1 1 rg", f"0 0 {PAGE_WIDTH:.2f} {PAGE_HEIGHT:.2f} re f"]
    content.extend(frame.open_commands())
    content.extend(frame.image_commands("Im1", *extent))
    if inferred_top_first is not None and inferred_top_first.any():
        images["Im2"] = _hatch_image(inferred_top_first)
        content.extend(frame.image_commands("Im2", *extent))
    content.extend(frame.graticule_commands())
    for coverage_frame, stroke, dashed in (
        (airborne_coverage, (0.05, 0.05, 0.05), False),
        (ground_coverage, (0.00, 0.35, 0.85), True),
    ):
        if coverage_frame is None or not len(coverage_frame):
            continue
        content.append("1.4 w" if not dashed else "1.6 w")
        content.append("[6 3] 0 d" if dashed else "[] 0 d")
        content.append("{:g} {:g} {:g} RG".format(*stroke))
        for geometry in _coverage_outline(coverage_frame):
            content.extend(frame.geometry_commands(geometry))
        content.append("[] 0 d")
    # The flight lines are deliberately left off: 150 traces across the sheet hide the very field
    # the page exists to show, and the closed coverage outline already says where they flew.
    content.extend(
        _overlay_commands(frame, boundary, lines.iloc[:0], anomalies, label=True, vectors=vectors)
    )
    content.extend(frame.close_commands())
    content.extend(
        (
            pdf_map.pdf_text(48, 560, "Merged residual magnetic field: UAV and ground survey", 15),
            pdf_map.pdf_text(48, 544, subtitle, 8),
        )
    )
    content.extend(_colour_bar(LEGEND_X, 300, 130, SPECTRUM, vmin, vmax, "nT"))
    y = 268.0
    for label, swatch in (
        ("UAV flight coverage", (0.05, 0.05, 0.05)),
        ("Ground walking coverage", (0.00, 0.35, 0.85)),
        ("Interpolated between readings", (0.55, 0.55, 0.55)),
    ):
        content.append("{:g} {:g} {:g} RG".format(*swatch))
        content.append("1.4 w")
        content.append(f"{LEGEND_X:.2f} {y + 3:.2f} m {LEGEND_X + 14:.2f} {y + 3:.2f} l S")
        content.append("0 0 0 rg")
        content.append(pdf_map.pdf_text(LEGEND_X + 19, y, label, 6))
        y -= 12
    seen: set[str] = set()
    for overlay in vectors:
        label = overlay.legend_label or overlay.name
        if label in seen:
            continue
        seen.add(label)
        content.append("{:g} {:g} {:g} RG".format(*overlay.stroke))
        content.append(f"{overlay.line_width:g} w")
        content.append("[3 2] 0 d" if overlay.dashed else "[] 0 d")
        content.append(f"{LEGEND_X:.2f} {y + 3:.2f} m {LEGEND_X + 14:.2f} {y + 3:.2f} l S")
        content.append("[] 0 d")
        content.append("0 0 0 rg")
        content.append(pdf_map.pdf_text(LEGEND_X + 19, y, label, 6))
        y -= 12
    y -= 6
    # Notes that would run into the footer spill along the page foot instead.
    content.extend(_notes_column(summary, y))
    content.append(pdf_map.pdf_text(48, 30, "Provisional, non-scoring magnetic interpretation.", 8))
    content.append(pdf_map.pdf_text(760, 30, f"Page {page_number}", 8))
    return pdf_map.PdfPage("\n".join(content), images)


def _coverage_outline(coverage_frame, closing_m: float = 60.0, tolerance: float = 20.0):
    """The outer edge of a survey's coverage, as one boundary a reader can follow.

    An airborne coverage polygon is the union of a buffer around every flight line. Wherever two
    neighbouring lines fail to touch, the exterior weaves in and out between them, so the true
    outline of 150 parallel lines is a comb with a tooth per gap. Stroked at map scale that is a
    hatch of its own and hides the field underneath. Closing the polygon by ``closing_m`` first
    seals gaps narrower than twice that, then interior holes are dropped and the result
    simplified: the hatched distance-from-reading overlay already says where data is thin.
    """

    from shapely.geometry import Polygon
    from shapely.ops import unary_union

    union = unary_union([g for g in coverage_frame.geometry if g is not None and not g.is_empty])
    if union.is_empty:
        return []
    sealed = union.buffer(closing_m).buffer(-closing_m)
    if sealed.is_empty:
        sealed = union
    pieces = sealed.geoms if sealed.geom_type == "MultiPolygon" else [sealed]
    outlines = []
    for piece in pieces:
        if piece.area <= 0 or piece.geom_type != "Polygon":
            continue
        simplified = Polygon(piece.exterior).simplify(tolerance, preserve_topology=True)
        if not simplified.is_empty:
            outlines.append(simplified)
    return outlines


def _hatch_image(mask_top_first: np.ndarray) -> pdf_map.PdfImage:
    """A translucent diagonal hatch over ``mask``, for ground that is inferred not measured."""

    array = np.asarray(mask_top_first, dtype=bool)
    step = max(1, int(math.ceil(max(array.shape) / MAX_IMAGE_PIXELS)))
    if step > 1:
        array = array[::step, ::step]
    rows, columns = array.shape
    row_index, column_index = np.mgrid[0:rows, 0:columns]
    stripes = ((row_index + column_index) % 10) < 2
    rgb = np.zeros((rows, columns, 3), dtype=np.uint8)
    rgb[...] = 60
    alpha = np.where(array & stripes, 170, 0).astype(np.uint8)
    return pdf_map.PdfImage(width=columns, height=rows, rgb=rgb.tobytes(), alpha=alpha.tobytes())


def _image_page(
    frame: pdf_map.MapFrame,
    image: pdf_map.PdfImage,
    extent: tuple[float, float, float, float],
    *,
    title: str,
    subtitle: str,
    boundary,
    lines,
    anomalies,
    vectors: Sequence[VectorOverlay],
    page_number: int,
    colour_bar: tuple | None = None,
    legend_note: str = "",
) -> pdf_map.PdfPage:
    content = ["1 1 1 rg", f"0 0 {PAGE_WIDTH:.2f} {PAGE_HEIGHT:.2f} re f"]
    content.extend(frame.open_commands())
    content.extend(frame.image_commands("Im0", *extent))
    content.extend(frame.graticule_commands())
    content.extend(
        _overlay_commands(frame, boundary, lines, anomalies, label=True, vectors=vectors)
    )
    content.extend(frame.close_commands())
    content.extend((pdf_map.pdf_text(48, 560, title, 14), pdf_map.pdf_text(48, 544, subtitle, 8)))
    legend_top = 455.0
    if colour_bar is not None:
        ramp, vmin, vmax, units = colour_bar
        content.extend(_colour_bar(LEGEND_X, 300, 130, ramp, vmin, vmax, units))
        legend_top = 275.0
    content.extend(
        _legend(legend_top, anomalies, vectors, show_lines=lines is not None and len(lines) > 0)
    )
    y = legend_top - 110
    for line in textwrap.wrap(legend_note, 34):
        content.append(pdf_map.pdf_text(LEGEND_X, y, line, 6))
        y -= 8.5
    content.append(
        pdf_map.pdf_text(48, 30, "Context layer from registered inputs; see sources page.", 8)
    )
    content.append(pdf_map.pdf_text(760, 30, f"Page {page_number}", 8))
    return pdf_map.PdfPage("\n".join(content), {"Im0": image})


def _pad_extent(extent, fraction: float):
    xmin, ymin, xmax, ymax = (float(v) for v in extent)
    dx = (xmax - xmin) * fraction
    dy = (ymax - ymin) * fraction
    return (xmin - dx, ymin - dy, xmax + dx, ymax + dy)


def _lean_slices(paths: Sequence[Path]) -> list[Path]:
    """Susceptibility and MVI amplitude slices nearest the depths in LEAN_SLICE_DEPTHS_M."""

    def depth(path: Path) -> float:
        match = re.search(r"_Depth_(\d+)m", path.name)
        return float(match.group(1)) if match else float("inf")

    chosen: list[Path] = []
    for quantity in LEAN_SLICE_QUANTITIES:
        candidates = [p for p in paths if quantity in p.name and math.isfinite(depth(p))]
        for target in LEAN_SLICE_DEPTHS_M:
            if not candidates:
                break
            best = min(candidates, key=lambda p: (abs(depth(p) - target), p.name))
            if best not in chosen:
                chosen.append(best)
    return sorted(chosen, key=lambda p: (depth(p), p.name))


def _ordered_slices(paths: Sequence[Path]) -> list[Path]:
    def depth(path: Path) -> float:
        match = re.search(r"_Depth_(\d+)m", path.name)
        return float(match.group(1)) if match else float("inf")

    return sorted(paths, key=lambda path: (depth(path), path.name))[:12]


def _inversion_slice_page(
    frame, path: Path, subtitle, boundary, lines, anomalies, page_number, underlay
):
    import rasterio

    try:
        with rasterio.open(path) as dataset:
            array = dataset.read(1).astype(float)
            if dataset.nodata is not None:
                array[array == dataset.nodata] = np.nan
            extent = (
                float(dataset.bounds.left),
                float(dataset.bounds.bottom),
                float(dataset.bounds.right),
                float(dataset.bounds.top),
            )
    except (OSError, ValueError):
        return None
    if not np.isfinite(array).any():
        return None
    match = re.match(r"(?P<scope>.+?)_(?P<label>.+?)_Depth_(?P<depth>\d+)m_v01", path.stem)
    if match:
        title = (
            f"Inversion {match['label'].replace('_', ' ')} at {int(match['depth'])} m depth "
            f"({match['scope']})"
        )
    else:
        title = path.stem
    positive = bool(np.nanmin(array) >= 0)
    from mining_pipeline.core.magnetics import units as magnetic_units

    field_nt = (iso_bodies.scope_metadata(path.parent).get("inducing_field") or {}).get(
        "amplitude_nt"
    )
    if field_nt:
        title += f"  |  1 SI = {magnetic_units.field_h_a_per_m(float(field_nt)):,.1f} A/m"
    return _grid_page(
        frame,
        array,
        extent,
        title=title,
        subtitle=subtitle,
        units=(
            "SI (susceptibility)"
            if "scalar" in path.stem.casefold()
            else "SI (effective susceptibility, MVI amplitude)"
        ),
        ramp=SEQUENTIAL if positive else DIVERGING,
        stretch="positive" if positive else "symmetric",
        boundary=boundary,
        lines=lines,
        anomalies=anomalies,
        label_anomalies=False,
        summary=(),
        page_number=page_number,
        underlay=underlay,
    )


def _table_pages(anomalies, subtitle: str, epsg: int, first_page: int) -> list[pdf_map.PdfPage]:
    columns = (
        ("ID", 48),
        ("Easting m", 90),
        ("Northing m", 158),
        ("Latitude", 232),
        ("Longitude", 296),
        ("Res TMI nT", 364),
        ("Pol.", 428),
        ("AS nT/m", 462),
        ("Tilt deg", 522),
        ("1VD nT/m", 574),
        ("Footprint m", 636),
        ("Class", 700),
        ("Block", 748),
    )
    rows = list(anomalies.itertuples(index=False)) if len(anomalies) else []
    chunks = [
        rows[i : i + TABLE_ROWS_PER_PAGE] for i in range(0, len(rows), TABLE_ROWS_PER_PAGE)
    ] or [[]]
    pages = []
    for chunk_index, chunk in enumerate(chunks):
        content = [
            "1 1 1 rg",
            f"0 0 {PAGE_WIDTH:.2f} {PAGE_HEIGHT:.2f} re f",
            "0 0 0 rg",
            pdf_map.pdf_text(48, 560, "Anomaly picks with coordinates", 15),
            pdf_map.pdf_text(48, 544, f"{subtitle}  |  coordinates in EPSG:{epsg} and WGS84", 8),
        ]
        header_y = 515.0
        for label, x in columns:
            content.append(pdf_map.pdf_text(x, header_y, label, 7))
        content.extend(("0 0 0 RG", "0.5 w", f"48 {header_y - 4:.2f} m 794 {header_y - 4:.2f} l S"))
        y = header_y - 16
        if not chunk:
            content.append(
                pdf_map.pdf_text(
                    48, y, "No anomaly exceeded the robust threshold inside the licence.", 8
                )
            )
        for row in chunk:
            values = (
                str(row.anomaly_id),
                f"{row.easting_m:,.1f}",
                f"{row.northing_m:,.1f}",
                f"{row.latitude:.6f}",
                f"{row.longitude:.6f}",
                _format_value(row.residual_tmi_nt),
                str(getattr(row, "polarity", ""))[:3],
                _format_value(row.analytic_signal_nt_m),
                _format_value(row.tilt_deg),
                _format_value(row.first_vertical_derivative_nt_m),
                _format_value(row.footprint_m),
                str(row.strength),
                str(row.block_id),
            )
            for (_label, x), value in zip(columns, values, strict=True):
                content.append(pdf_map.pdf_text(x, y, value, 7))
            y -= 14
        note_y = 70.0
        for line in textwrap.wrap(INTERPRETATION_CAVEAT, 150):
            content.append(pdf_map.pdf_text(48, note_y, line, 7))
            note_y -= 9
        content.append(pdf_map.pdf_text(760, 30, f"Page {first_page + chunk_index}", 8))
        pages.append(pdf_map.PdfPage("\n".join(content)))
    return pages


def _body_colour(body: dict, index: int = 0) -> tuple[float, float, float]:
    return iso_bodies.body_colour(body.get("quantity"), body.get("percentile"), index)


def _oblique_page(
    residual: np.ndarray,
    extent: tuple[float, float, float, float],
    bodies: Sequence[dict],
    boundary,
    surface_elevation_m: float,
    *,
    subtitle: str,
    epsg: int,
    page_number: int,
) -> pdf_map.PdfPage:
    """Oblique 3-D view: the residual map as a translucent ground surface over the bodies."""

    project = iso_bodies.oblique_projection()
    xmin, ymin, xmax, ymax = extent
    surfaces = []
    all_points = [
        np.array(
            [
                [xmin, ymin, surface_elevation_m],
                [xmax, ymin, surface_elevation_m],
                [xmax, ymax, surface_elevation_m],
                [xmin, ymax, surface_elevation_m],
            ]
        )
    ]
    for index, body in enumerate(bodies):
        points, faces = iso_bodies.read_surface(body["path"])
        surfaces.append((points, faces, _body_colour(body, index)))
        all_points.append(points)
    stacked = np.vstack(all_points)
    depth_span = max(surface_elevation_m - float(stacked[:, 2].min()), 1.0)
    horizontal_span = max(xmax - xmin, ymax - ymin, 1.0)
    exaggeration = float(np.clip(0.35 * horizontal_span / depth_span, 1.0, 3.0))

    def lift(z):
        return (
            surface_elevation_m + (np.asarray(z, dtype=float) - surface_elevation_m) * exaggeration
        )

    projected = [project(p[:, 0], p[:, 1], lift(p[:, 2])) for p in all_points]
    px = np.concatenate([item[0] for item in projected])
    py = np.concatenate([item[1] for item in projected])
    panel = (48.0, 70.0, 590.0, 455.0)
    span_x = max(px.max() - px.min(), 1e-6)
    span_y = max(py.max() - py.min(), 1e-6)
    scale = min(panel[2] / span_x, panel[3] / span_y) * 0.92
    offset_x = panel[0] + (panel[2] - span_x * scale) / 2 - px.min() * scale
    offset_y = panel[1] + (panel[3] - span_y * scale) / 2 - py.min() * scale

    def to_page(e, n, z):
        x, y, depth = project(e, n, lift(z))
        return x * scale + offset_x, y * scale + offset_y, depth

    content = ["1 1 1 rg", f"0 0 {PAGE_WIDTH:.2f} {PAGE_HEIGHT:.2f} re f"]
    content.extend(
        ("0.97 0.97 0.97 rg", f"{panel[0]:.2f} {panel[1]:.2f} {panel[2]:.2f} {panel[3]:.2f} re f")
    )
    # Triangles, farthest first.
    light = np.array([0.3, 0.4, 0.85])
    light /= np.linalg.norm(light)
    triangles = []
    for points, faces, colour in surfaces:
        a, b, c = points[faces[:, 0]], points[faces[:, 1]], points[faces[:, 2]]
        normals = np.cross(b - a, c - a)
        norms = np.linalg.norm(normals, axis=1)
        normals = normals / np.where(norms > 0, norms, 1.0)[:, None]
        shade = 0.35 + 0.65 * np.abs(normals @ light)
        centroid = (a + b + c) / 3.0
        _x, _y, depth = to_page(centroid[:, 0], centroid[:, 1], centroid[:, 2])
        corners = [to_page(p[:, 0], p[:, 1], p[:, 2]) for p in (a, b, c)]
        for index in range(len(faces)):
            triangles.append(
                (
                    float(depth[index]),
                    tuple(
                        float(value)
                        for value in (
                            colour[0] * shade[index],
                            colour[1] * shade[index],
                            colour[2] * shade[index],
                        )
                    ),
                    tuple((float(corner[0][index]), float(corner[1][index])) for corner in corners),
                )
            )
    triangles.sort(key=lambda item: -item[0])
    for _depth, colour, corners in triangles:
        content.append(
            f"{colour[0]:.3f} {colour[1]:.3f} {colour[2]:.3f} rg "
            f"{corners[0][0]:.2f} {corners[0][1]:.2f} m {corners[1][0]:.2f} {corners[1][1]:.2f} l "
            f"{corners[2][0]:.2f} {corners[2][1]:.2f} l h f"
        )
    # Translucent residual map hung at the ground surface.
    image = _render_image(
        np.flipud(residual), DIVERGING, *_stretch(residual, "symmetric"), opacity=0.55
    )
    p00 = to_page(xmin, ymin, surface_elevation_m)
    p10 = to_page(xmax, ymin, surface_elevation_m)
    p01 = to_page(xmin, ymax, surface_elevation_m)
    content.extend(
        (
            "q",
            f"{p10[0] - p00[0]:.3f} {p10[1] - p00[1]:.3f} {p01[0] - p00[0]:.3f} {p01[1] - p00[1]:.3f} "
            f"{p00[0]:.3f} {p00[1]:.3f} cm",
            "/Im0 Do",
            "Q",
        )
    )
    # Licence boundary on the surface and the map frame edges.
    content.extend(("0.75 0.05 0.05 RG", "1.0 w", "[4 3] 0 d"))
    for geometry in boundary.geometry:
        for ring in iso_bodies._rings(geometry):
            coords = np.asarray(ring, dtype=float)
            x, y, _ = to_page(coords[:, 0], coords[:, 1], np.full(len(coords), surface_elevation_m))
            content.append(
                f"{x[0]:.2f} {y[0]:.2f} m "
                + " ".join(f"{px:.2f} {py:.2f} l" for px, py in zip(x[1:], y[1:], strict=True))
                + " S"
            )
    content.extend(("[] 0 d", "0.2 0.2 0.2 RG", "0.6 w"))
    corners_world = [(xmin, ymin), (xmax, ymin), (xmax, ymax), (xmin, ymax)]
    frame_page = [to_page(e, n, surface_elevation_m) for e, n in corners_world]
    content.append(
        f"{frame_page[0][0]:.2f} {frame_page[0][1]:.2f} m "
        + " ".join(f"{x:.2f} {y:.2f} l" for x, y, _ in frame_page[1:])
        + " h S"
    )
    # Vertical drop lines with elevation ticks, and corner coordinates.
    z_floor = float(stacked[:, 2].min())
    content.extend(("0.35 0.35 0.35 RG", "0.5 w", "[2 2] 0 d"))
    for e, n in corners_world:
        top = to_page(e, n, surface_elevation_m)
        bottom = to_page(e, n, z_floor)
        content.append(f"{top[0]:.2f} {top[1]:.2f} m {bottom[0]:.2f} {bottom[1]:.2f} l S")
    content.extend(("[] 0 d", "0 0 0 rg"))
    e, n = corners_world[1]
    for z in np.linspace(z_floor, surface_elevation_m, 5):
        x, y, _ = to_page(e, n, z)
        content.append(f"0.35 0.35 0.35 RG {x:.2f} {y:.2f} m {x + 4:.2f} {y:.2f} l S")
        content.append(pdf_map.pdf_text(x + 6, y - 2, f"{z:.0f} m", 6))
    for (e, n), (x, y, _) in zip(corners_world, frame_page, strict=True):
        content.append(pdf_map.pdf_text(x - 30, y + 4, f"E {e:.0f}  N {n:.0f}", 5.5))
    content.extend(
        (
            pdf_map.pdf_text(
                48, 560, "Oblique 3-D view: inversion bodies beneath the residual field", 15
            ),
            pdf_map.pdf_text(48, 544, subtitle, 8),
            pdf_map.pdf_text(LEGEND_X, 455, "Bodies", 11),
        )
    )
    y = 437.0
    for index, body in enumerate(bodies):
        colour = _body_colour(body, index)
        content.append(
            f"{colour[0]:.3f} {colour[1]:.3f} {colour[2]:.3f} rg {LEGEND_X:.2f} {y - 4:.2f} 12 10 re f"
        )
        content.append("0 0 0 rg")
        depth_text = (
            f"top {body['depth_to_top_m']:.0f} m below ground"
            if body.get("depth_to_top_m") is not None
            and math.isfinite(float(body["depth_to_top_m"]))
            else "depth to top n/a"
        )
        for line_index, text in enumerate(
            (
                f"{body['scope']} {body['quantity']} {iso_bodies.level_tag(body)}",
                f">= {body['level']:.4g}; {depth_text}",
            )
        ):
            content.append(pdf_map.pdf_text(LEGEND_X + 18, y - line_index * 9, text, 6.5))
        y -= 26
    notes = (
        f"View from the south-west, tilted 32 deg; vertical exaggeration x{exaggeration:.1f}.",
        f"Ground surface (residual map) at {surface_elevation_m:.0f} m elevation; drop lines reach {z_floor:.0f} m.",
        f"Coordinates EPSG:{epsg}; corner labels are projected metres.",
        "Isosurfaces of a provisional, non-unique inversion: magnetisation contrast, not ore.",
    )
    for note in notes:
        for line in textwrap.wrap(note, 34):
            content.append(pdf_map.pdf_text(LEGEND_X, y, line, 6))
            y -= 8.5
        y -= 3
    content.append(pdf_map.pdf_text(760, 30, f"Page {page_number}", 8))
    return pdf_map.PdfPage("\n".join(content), {"Im0": image})


def _footprint_page(
    frame: pdf_map.MapFrame,
    residual_top_first: np.ndarray,
    extent: tuple[float, float, float, float],
    bodies: Sequence[dict],
    boundary,
    lines,
    *,
    subtitle: str,
    page_number: int,
) -> pdf_map.PdfPage:
    """Map of body footprints with depth to top, over a muted residual field."""

    import geopandas as gpd

    vmin, vmax = _stretch(residual_top_first, "symmetric")
    image = _render_image(residual_top_first, DIVERGING, vmin, vmax, opacity=0.45)
    content = ["1 1 1 rg", f"0 0 {PAGE_WIDTH:.2f} {PAGE_HEIGHT:.2f} re f"]
    content.extend(frame.open_commands())
    content.extend(frame.image_commands("Im1", *extent))
    content.extend(frame.graticule_commands())
    content.extend(("0.1 0.1 0.35 RG", "0.4 w", "[] 0 d"))
    for geometry in lines.geometry:
        if geometry is not None and not geometry.is_empty:
            content.extend(frame.geometry_commands(geometry))
    legend_rows = []
    seen_files: set[Path] = set()
    for index, body in enumerate(bodies):
        colour = _body_colour(body, index)
        gpkg = body["path"].parent / f"{body['scope']}_Inversion_Body_Footprints_v01.gpkg"
        if not gpkg.is_file():
            continue
        try:
            footprints = gpd.read_file(gpkg, layer="inversion_body_footprints")
        except Exception:  # noqa: BLE001 - a missing layer only loses this body's footprint
            continue
        stem = Path(body["ply"]).stem
        own = (
            footprints[footprints["body"].astype(str) == stem]
            if "body" in footprints
            else footprints
        )
        if own.empty:
            continue
        seen_files.add(gpkg)
        content.extend((f"{colour[0]:.3f} {colour[1]:.3f} {colour[2]:.3f} RG", "1.3 w"))
        for geometry in own.geometry:
            content.extend(frame.geometry_commands(geometry))
        content.append(f"{colour[0]:.3f} {colour[1]:.3f} {colour[2]:.3f} rg")
        for depth, geometry in zip(own["depth_to_top_m"], own.geometry, strict=True):
            point = geometry.representative_point()
            x, y = frame.transform(float(point.x), float(point.y))
            label = f"top {depth:.0f} m" if math.isfinite(float(depth)) else "top n/a"
            content.append(pdf_map.pdf_text(x - 12, y - 2, label, 6))
        legend_rows.append(
            (colour, f"{body['scope']} {body['quantity']} {iso_bodies.level_tag(body)}")
        )
    content.extend(("0.75 0.05 0.05 RG", "1.2 w", "[4 3] 0 d"))
    for geometry in boundary.geometry:
        content.extend(frame.geometry_commands(geometry))
    content.append("[] 0 d")
    content.extend(frame.close_commands())
    content.extend(
        (
            pdf_map.pdf_text(
                48, 560, "Inversion body footprints and depth to top (m below ground)", 15
            ),
            pdf_map.pdf_text(48, 544, subtitle, 8),
            pdf_map.pdf_text(LEGEND_X, 455, "Footprints", 11),
        )
    )
    y = 437.0
    for colour, label in legend_rows:
        content.append(
            f"{colour[0]:.3f} {colour[1]:.3f} {colour[2]:.3f} RG 1.3 w {LEGEND_X:.2f} {y:.2f} m {LEGEND_X + 30:.2f} {y:.2f} l S"
        )
        content.append("0 0 0 rg")
        content.append(pdf_map.pdf_text(LEGEND_X + 38, y - 3, label, 7))
        y -= 16
    for note in (
        "A footprint is where the smoothed body exceeds its level at any depth; the label is the shallowest depth to its top within the polygon.",
        "Residual field shown muted underneath for position.",
        INTERPRETATION_CAVEAT,
    ):
        for line in textwrap.wrap(note, 34):
            content.append(pdf_map.pdf_text(LEGEND_X, y - 10, line, 6))
            y -= 8.5
        y -= 4
    content.append(pdf_map.pdf_text(760, 30, f"Page {page_number}", 8))
    return pdf_map.PdfPage("\n".join(content), {"Im1": image})


def ground_survey_support(
    grids, transform, coverage, airborne_coverage, manifest=None, lines=None
) -> dict | None:
    """What the walking survey contributes to the report: its grids, extent and facts."""

    if not grids or transform is None:
        return None
    metrics = {}
    if isinstance(manifest, dict):
        metrics = (manifest.get("ground_campaign") or {}).get("metrics", {}) or {}
    elif manifest is not None:
        metrics = dict(getattr(manifest, "metrics", {}) or {})
    outside = None
    if (
        coverage is not None
        and len(coverage)
        and airborne_coverage is not None
        and len(airborne_coverage)
    ):
        outside = (
            coverage.geometry.union_all().difference(airborne_coverage.geometry.union_all()).area
            / 1e4
        )
    return {
        "grids": grids,
        "transform": transform,
        "coverage": coverage,
        "metrics": metrics,
        "outside_flight_ha": outside,
        "blocks": iso_bodies.block_summaries(lines, metrics, label="Walking block"),
    }


def _text_pages(title: str, subtitle: str, sections, page_number: int) -> list[pdf_map.PdfPage]:
    """A page of headed prose: the summary and the inventory read better as text than as a map."""

    content = [
        "1 1 1 rg",
        f"0 0 {PAGE_WIDTH:.2f} {PAGE_HEIGHT:.2f} re f",
        "0 0 0 rg",
        pdf_map.pdf_text(48, 560, title, 15),
        pdf_map.pdf_text(48, 544, subtitle, 8),
    ]
    pages: list[pdf_map.PdfPage] = []
    y = 516.0

    def finish():
        content.append(pdf_map.pdf_text(PAGE_WIDTH - 90, 28, f"Page {page_number + len(pages)}", 8))
        pages.append(pdf_map.PdfPage("\n".join(content), {}))

    for heading, lines in sections:
        if not lines:
            continue
        content.append(pdf_map.pdf_text(48, y, heading, 9))
        y -= 13
        for line in lines:
            for piece in textwrap.wrap(str(line), 148):
                # Rather than run off the sheet, carry on over the page.
                if y < 48.0:
                    finish()
                    content = [
                        "1 1 1 rg",
                        f"0 0 {PAGE_WIDTH:.2f} {PAGE_HEIGHT:.2f} re f",
                        "0 0 0 rg",
                        pdf_map.pdf_text(48, 560, f"{title} (continued)", 15),
                        pdf_map.pdf_text(48, 544, subtitle, 8),
                    ]
                    y = 516.0
                content.append(pdf_map.pdf_text(60, y, piece, 7.5))
                y -= 10
        y -= 8
    finish()
    return pages


def _summary_pages(
    subtitle: str,
    *,
    inventory,
    anomalies,
    parts,
    bodies,
    followup,
    ip_inversion,
    geomodel,
    historical,
    merged,
    ground,
    notes,
) -> list[pdf_map.PdfPage]:
    """What was surveyed, what it found and what it proposes: the page to read if you read one."""

    inventory = inventory or {}
    ground_metrics = (ground or {}).get("metrics", {}) or inventory.get("ground_metrics", {}) or {}
    merged_metrics = (merged or {}).get("metrics", {}) or {}
    records = inventory.get("sources", []) or []
    airborne = [r for r in records if "airborne" in r.get("role", "")]

    def total(rows, key):
        return sum(int(r[key]) for r in rows if isinstance(r.get(key), int | float))

    surveyed = []
    if airborne:
        surveyed.append(
            f"UAV magnetics (Geometrics MagArrow): {len(airborne)} flights on "
            f"{len({r['folder'] for r in airborne})} days, {total(airborne, 'lines')} production lines, "
            f"{total(airborne, 'observations'):,} readings."
        )
    if ground_metrics:
        line = (
            f"Ground magnetics (GEM Systems GSM-19W, walking): "
            f"{int(ground_metrics.get('reconstructed_lines', 0))} lines about "
            f"{float(ground_metrics.get('line_spacing_nominal_m', 0)):.0f} m apart, "
            f"{int(ground_metrics.get('retained_line_observations', 0)):,} readings over "
            f"{float(ground_metrics.get('coverage_area_ha', 0)):,.0f} ha"
        )
        outside = (ground or {}).get("outside_flight_ha")
        if outside:
            line += f", {float(outside):,.0f} ha of it on ground no flight covered"
        surveyed.append(line + ".")
    if merged_metrics:
        surveyed.append(
            f"Merged field of both systems over {float(merged_metrics.get('merged_area_ha', 0)):,.0f} ha "
            f"with {int(merged_metrics.get('merged_gap_cells', 0))} gap cells; where they overlap the two "
            f"systems differ by {float(merged_metrics.get('merged_overlap_median_difference_nt', 0)):+,.0f} nT."
        )
    flight_blocks = len(inventory.get("blocks", []) or [])
    walking_blocks = len((ground or {}).get("blocks", []) or [])
    if flight_blocks or walking_blocks:
        surveyed.append(
            f"{flight_blocks} flight block(s) and {walking_blocks} walking block(s); the "
            "survey data inventory names each one and what was inverted from it."
        )

    found = []
    if anomalies is not None and len(anomalies):
        ordered = anomalies.sort_values("rank") if "rank" in anomalies else anomalies
        # The walking survey reads far larger amplitudes than the aircraft, so a plain top-four
        # would hide the best the aircraft found; each system contributes its strongest.
        from_ground = (
            ordered["anomaly_id"].astype(str).str.startswith(anomalies_module.GROUND_PICK_PREFIX)
        )
        chosen = list(ordered.head(3).index)
        for mask in (from_ground, ~from_ground):
            rest = ordered[mask & ~ordered.index.isin(chosen)]
            if len(rest):
                chosen.append(rest.index[0])
        for record in ordered.loc[sorted(chosen)].to_dict("records"):
            system = (
                "walking survey"
                if str(record.get("pick_basis", "")).startswith("ground")
                else "UAV survey"
            )
            found.append(
                f"{record.get('anomaly_id')}: {float(record.get('residual_tmi_nt') or 0):+,.0f} nT "
                f"({record.get('strength')}, {record.get('polarity')}) at E {float(record.get('easting_m') or 0):,.0f} "
                f"N {float(record.get('northing_m') or 0):,.0f}, {system}."
            )
    percentile_parts = (
        parts[parts["level_kind"] != "absolute"]
        if parts is not None and len(parts) and "level_kind" in parts
        else parts
    )
    if percentile_parts is not None and len(percentile_parts):
        largest = percentile_parts.sort_values("volume_m3", ascending=False).iloc[0]
        found.append(
            f"{len(percentile_parts)} measured parts in {len([b for b in bodies if str(b.get('level_kind') or 'percentile') != 'absolute'])} "
            f"body surfaces; the largest is {float(largest.get('volume_m3') or 0):,.0f} m3 with its top "
            f"{float(largest.get('depth_to_top_m') or 0):,.0f} m below ground."
        )
    if ip_inversion is not None and not getattr(ip_inversion, "is_empty", True):
        zones = sum(len(line.zones) for line in ip_inversion.lines)
        found.append(
            f"IP: {len(ip_inversion.lines)} line(s) inverted in-house, {zones} chargeable zone(s)."
        )
    if geomodel is not None:
        check = geomodel.manifest.get("drill_check", {})
        found.append(
            f"Geological model: {len(geomodel.units)} units; {check.get('agree', 0)} of "
            f"{check.get('holes', 0)} logged historical holes agree with it on the bedrock kind."
        )
    if historical is not None and len(getattr(historical, "collars", [])):
        found.append(f"{len(historical.collars)} historical holes located and drawn.")

    proposed = []
    if followup is not None and not followup.is_empty:
        trench_m = float(followup.trenches["length_m"].sum()) if len(followup.trenches) else 0.0
        hole_m = float(followup.collars["planned_depth_m"].sum()) if len(followup.collars) else 0.0
        proposed.append(
            f"{len(followup.trenches)} trenches ({trench_m:,.0f} m) and {len(followup.collars)} scout "
            f"holes ({hole_m:,.0f} m), from the magnetics alone, for review."
        )
        for record in followup.collars.to_dict("records"):
            proposed.append(
                f"{record.get('drill_hole_id')}: {float(record.get('planned_depth_m') or 0):,.0f} m at "
                f"{float(record.get('azimuth_deg') or 0):.0f}/{float(record.get('dip_deg') or 0):.0f} on "
                f"{record.get('source_part')}, near {record.get('nearest_anomaly') or 'no pick'}."
            )
    if anomalies is not None and len(anomalies) and "block_id" in anomalies:
        stranded = anomalies[anomalies["block_id"] == anomalies_module.GROUND_BLOCK_ID]
        if len(stranded):
            proposed.append(
                f"{len(stranded)} of the picks come from the walking survey on ground no flight covered, "
                "so no inversion block and no proposed hole rests on them; extending the flight over that "
                "ground is the cheapest way to bring them into the model."
            )

    return _text_pages(
        "Summary: what was surveyed, what it found, what it proposes",
        subtitle,
        (
            ("Surveyed", surveyed),
            ("Found", found),
            ("Proposed", proposed),
            ("Standing", [*notes, INTERPRETATION_CAVEAT]),
        ),
        1,
    )


def _crop_grid(grid, transform, bounds, *, margin_m: float = 150.0):
    """``(sub-grid, extent)`` of a south-first grid cropped to ``bounds`` plus a margin."""

    eastings, northings = grid_axes(grid.shape, transform)
    x0, y0, x1, y1 = (float(v) for v in bounds)
    columns = np.flatnonzero((eastings >= x0 - margin_m) & (eastings <= x1 + margin_m))
    rows = np.flatnonzero((northings >= y0 - margin_m) & (northings <= y1 + margin_m))
    if not columns.size or not rows.size:
        return None
    spacing = float(transform.a)
    sub = grid[rows[0] : rows[-1] + 1, columns[0] : columns[-1] + 1]
    extent = (
        float(eastings[columns[0]] - spacing / 2),
        float(northings[rows[0]] - spacing / 2),
        float(eastings[columns[-1]] + spacing / 2),
        float(northings[rows[-1]] + spacing / 2),
    )
    return sub, extent


def _ground_field_pages(
    ground: dict,
    *,
    subtitle: str,
    boundary,
    anomalies,
    context,
    epsg: int,
    airborne_coverage,
    first_page: int,
    limit: int = 8,
) -> list[pdf_map.PdfPage]:
    """One sheet per walking block: separate ground kilometres apart share no useful frame."""

    grid = np.asarray(ground["grids"]["residual_tmi"], dtype=float)
    blocks = list(ground.get("blocks") or ())
    if not blocks:
        blocks = [
            {
                "title": "Ground walking survey",
                "facts": "",
                "bounds": _grid_extent(grid.shape, ground["transform"]),
            }
        ]
    pages: list[pdf_map.PdfPage] = []
    dropped = blocks[limit:]
    for block in blocks[:limit]:
        cropped = _crop_grid(grid, ground["transform"], block["bounds"])
        if cropped is None:
            continue
        field, extent = cropped
        if not np.isfinite(field).any():
            continue
        pages.append(
            _ground_field_page(
                field,
                extent,
                block,
                ground,
                subtitle=subtitle,
                boundary=boundary,
                anomalies=anomalies,
                context=context,
                epsg=epsg,
                airborne_coverage=airborne_coverage,
                page_number=first_page + len(pages),
                dropped=dropped if len(pages) == len(blocks[:limit]) - 1 else (),
            )
        )
    return pages


def _ground_field_page(
    field,
    extent,
    block: dict,
    ground: dict,
    *,
    subtitle: str,
    boundary,
    anomalies,
    context,
    epsg: int,
    airborne_coverage,
    page_number: int,
    dropped=(),
) -> pdf_map.PdfPage:
    """The walking survey on its own ground, at its own scale.

    It is a tenth of the flown area but reads at the surface rather than at flight height, so
    it resolves what the aircraft smooths and it covers ground no flight reached. On the
    merged sheet that detail is averaged into the joint model; here it is not.
    """

    frame = pdf_map.map_frame(_pad_extent(extent, SURVEY_FRAME_MARGIN))
    metrics = ground.get("metrics", {}) or {}
    finite = field[np.isfinite(field)]
    summary = [
        block.get("facts", ""),
        f"GEM Systems GSM-19W walking magnetometer: {int(metrics.get('reconstructed_lines', 0))} lines "
        f"about {float(metrics.get('line_spacing_nominal_m', 0)):.0f} m apart, "
        f"{int(metrics.get('retained_line_observations', 0)):,} readings over "
        f"{float(metrics.get('coverage_area_ha', 0)):,.0f} ha.",
    ]
    outside = ground.get("outside_flight_ha")
    if outside:
        summary.append(
            f"{float(outside):,.0f} ha of this sits on ground no flight covered, so it is the only "
            "magnetic reading there."
        )
    if finite.size:
        summary.append(
            f"Residual field {finite.min():+,.0f} to {finite.max():+,.0f} nT on the grid. The "
            f"sensor reads at the surface, but the grid is predicted onto one common surface at "
            f"{float(metrics.get('grid_prediction_height_m', 0)):,.0f} m, above every reading in "
            "the campaign, so the shortest wavelengths the walk recorded are smoothed here."
        )
    summary.append(
        f"Diurnal correction from the GSM-19T base: coverage "
        f"{float(metrics.get('base_coverage_fraction', 0)) * 100:.0f} %, base noise "
        f"{float(metrics.get('base_noise_nt', 0)):.2f} nT; stage {metrics.get('stage', '-')}."
    )
    if dropped:
        summary.append(
            f"{len(dropped)} further walking block(s) are not drawn: "
            + "; ".join(str(block.get("title", "")) for block in dropped)
            + ". Their readings are in the merged field and the picks all the same."
        )
    summary.append(INTERPRETATION_CAVEAT)
    return _grid_page(
        frame,
        np.flipud(field),
        extent,
        title=(
            f"{block.get('title') or 'Ground walking survey'} (GEM GSM-19W): "
            "residual total magnetic intensity (nT)"
        ),
        subtitle=subtitle,
        units="nT",
        ramp=DIVERGING,
        stretch="symmetric",
        boundary=boundary,
        lines=boundary.iloc[0:0],
        anomalies=anomalies,
        label_anomalies=True,
        summary=summary,
        page_number=page_number,
        underlay=_underlay_image(context, frame, epsg) if context is not None else None,
        shaded=True,
    )


def campaign_inventory(
    sources, ground=None, *, roots=(), duplicates: int = 0, metrics=None, blocks=()
) -> dict:
    """What the inventory sheet lists: every source file by role and system, with its counts.

    ``sources`` are the campaign manifest's per-file records (or the workflow's provenance
    list); ``ground`` the ground campaign (object or manifest dict); ``roots`` the folders
    read; ``duplicates`` the byte-identical copies read once.
    """

    records = []
    for source in sources or ():
        path = Path(str(source.get("source_path", source.get("source_file", ""))))
        records.append(
            {
                "file": str(source.get("source_file") or path.name),
                "folder": path.parent.name,
                "role": str(source.get("role", "")),
                "system": _instrument_of(path, str(source.get("role", ""))),
                "lines": source.get("production_lines"),
                "observations": source.get("retained_observations"),
                "rate_hz": source.get("sampling_rate_hz"),
                "acceptance": str(source.get("line_acceptance", "") or ""),
                "disposition": str(source.get("processing_disposition", "") or ""),
            }
        )
    ground_metrics = (
        ground.get("metrics") if isinstance(ground, dict) else getattr(ground, "metrics", None)
    )
    inferred_roots = sorted(
        {
            str(Path(str(s.get("source_path", ""))).parents[1])
            for s in sources or ()
            if s.get("source_path") and len(Path(str(s["source_path"])).parents) > 1
        }
    )
    return {
        "sources": records,
        "ground_metrics": dict(ground_metrics or {}),
        "roots": [str(r) for r in roots] or inferred_roots,
        "duplicates": int(duplicates or 0),
        "metrics": dict(metrics or {}),
        "blocks": [dict(block) for block in blocks or ()],
    }


def _instrument_of(path: Path, role: str) -> str:
    """The instrument a source file came from, read from its own header where it has one."""

    if path.suffix.casefold() == ".magdata":
        return "Geometrics MagArrow (UAV)"
    try:
        with Path(path).open("r", encoding="utf-8-sig", errors="replace") as handle:
            head = "".join(handle.readline() for _ in range(6))
    except OSError:
        head = ""
    match = re.search(r"GSM-19\w*", head)
    if match:
        return f"GEM Systems {match.group(0)}"
    if "walking" in role or "ground" in role:
        return "GEM Systems GSM-19 (walking)"
    if "base" in role:
        return "GEM Systems GSM-19 (base)"
    return "-"


def _inventory_page(inventory: dict, subtitle: str, page_number: int) -> pdf_map.PdfPage:
    """Every source file by system: what was flown, walked, recorded at base, and skipped."""

    content = [
        "1 1 1 rg",
        f"0 0 {PAGE_WIDTH:.2f} {PAGE_HEIGHT:.2f} re f",
        "0 0 0 rg",
        pdf_map.pdf_text(48, 560, "Survey data inventory: every file read, by system", 15),
        pdf_map.pdf_text(48, 544, subtitle, 8),
    ]
    records = inventory.get("sources", [])
    airborne = [r for r in records if "airborne" in r["role"]]
    ground = [r for r in records if "walking" in r["role"] or "ground" in r["role"]]
    bases = [r for r in records if "base" in r["role"]]
    others = [r for r in records if r not in airborne and r not in ground and r not in bases]
    gm = inventory.get("ground_metrics", {})
    metrics = inventory.get("metrics", {})

    def total(rows, key):
        return sum(int(r[key]) for r in rows if isinstance(r.get(key), int | float))

    y = 520.0
    summary = [
        f"Source folders: {'; '.join(inventory.get('roots', [])) or '-'}.",
        f"Airborne: {len(airborne)} MagArrow file(s) on {len({r['folder'] for r in airborne})} day(s), "
        f"{total(airborne, 'lines')} production lines, {total(airborne, 'observations'):,} retained observations.",
        f"Ground walking: {len(ground)} GEM file(s), {total(ground, 'lines')} lines, {total(ground, 'observations'):,} observations"
        + (
            f", {float(gm.get('coverage_area_ha', 0)):,.0f} ha, {float(gm.get('line_spacing_nominal_m', 0)):,.0f} m line spacing, stage {gm.get('stage', '-')}"
            if gm
            else ""
        )
        + ".",
        f"Base stations: {len(bases)} GEM proton file(s) on {len({r['folder'] for r in bases})} day(s)"
        + (
            f"; base coverage {float(metrics.get('base_coverage_fraction', gm.get('base_coverage_fraction', 0)) or 0):.0%}"
            if (metrics.get("base_coverage_fraction") or gm.get("base_coverage_fraction"))
            else ""
        )
        + ".",
        f"Byte-identical copies read once: {inventory.get('duplicates', 0)}. Contractor-derived copies (levelled, gridded) are not acquisition and were not read.",
    ]
    for line in summary:
        for piece in textwrap.wrap(line, 150):
            content.append(pdf_map.pdf_text(48, y, piece, 7.5))
            y -= 10
    y -= 6
    if inventory.get("blocks"):
        content.append(
            pdf_map.pdf_text(
                48,
                y,
                "Flight blocks: the survey was flown in separate blocks, each inverted on its own",
                8,
            )
        )
        y -= 11
        for block in inventory["blocks"]:
            for piece in textwrap.wrap(f"{block.get('title', '')}: {block.get('facts', '')}", 150):
                content.append(pdf_map.pdf_text(60, y, piece, 6.5))
                y -= 9
        y -= 5
    # Non-airborne files first, one line each.
    for title, rows in (
        ("Ground walking survey", ground),
        ("Base stations", bases),
        ("Reports and other inputs", others),
    ):
        if not rows:
            continue
        content.append(pdf_map.pdf_text(48, y, title, 8))
        y -= 11
        for r in rows:
            facts = f"{r['folder']}  {r['file']}  |  {r['system']}"
            if r.get("lines") is not None:
                facts += f"  |  {r['lines']} lines, {int(r['observations'] or 0):,} obs"
            if r.get("disposition"):
                facts += f"  |  {r['disposition'].replace('_', ' ').lower()}"
            content.append(pdf_map.pdf_text(60, y, facts[:170], 6.5))
            y -= 9
        y -= 4
    # Airborne files in columns, one line each.
    if airborne:
        content.append(
            pdf_map.pdf_text(
                48,
                y,
                f"Airborne flights ({airborne[0]['system']}), file  |  day  |  lines  |  retained obs  |  acceptance",
                8,
            )
        )
        y -= 11
        top = y
        per_column = max(1, math.ceil(len(airborne) / 2))
        for column, start in enumerate(range(0, len(airborne), per_column)):
            x = 48 + column * 396
            yy = top
            for r in airborne[start : start + per_column]:
                text = f"{r['file'][:26]:<26} {r['folder']:>10} {str(r.get('lines') or '-'):>4} {int(r['observations'] or 0):>7,} {r['acceptance'].replace('_', ' ').lower()[:26]}"
                content.append(pdf_map.pdf_text(x, yy, text, 5.6))
                yy -= 7.2
                if yy < 40:
                    break
        y = top - per_column * 7.2
    return pdf_map.PdfPage("\n".join(content), {})


def _sources_page(
    context: AtlasContext, vectors: Sequence[VectorOverlay], subtitle: str, page_number: int
) -> pdf_map.PdfPage:
    content = [
        "1 1 1 rg",
        f"0 0 {PAGE_WIDTH:.2f} {PAGE_HEIGHT:.2f} re f",
        "0 0 0 rg",
        pdf_map.pdf_text(48, 560, "Context layers and their sources", 15),
        pdf_map.pdf_text(48, 544, subtitle, 8),
    ]
    y = 512.0
    content.append(
        pdf_map.pdf_text(
            48,
            y,
            "Every context layer is a registered input of this exploration area; the register "
            "number identifies it.",
            8,
        )
    )
    y -= 18
    for source in context.sources:
        for line in textwrap.wrap(source, 130):
            content.append(pdf_map.pdf_text(48, y, line, 7.5))
            y -= 11
    if vectors:
        y -= 8
        content.append(pdf_map.pdf_text(48, y, "Vector layers drawn inside this map frame:", 8))
        y -= 14
        for overlay in vectors:
            content.append(
                pdf_map.pdf_text(
                    60,
                    y,
                    f"{overlay.name}: {len(overlay.frame)} feature(s)"
                    + (f", labelled by {overlay.label_field}" if overlay.label_field else ""),
                    7.5,
                )
            )
            y -= 11
    y -= 10
    for line in textwrap.wrap(
        "Imagery and ASTER ratios are orientation and alteration context; they carry no magnetic "
        "meaning. Geology outlines are as digitised in the registered geology package.",
        130,
    ):
        content.append(pdf_map.pdf_text(48, y, line, 7))
        y -= 9
    content.append(pdf_map.pdf_text(760, 30, f"Page {page_number}", 8))
    return pdf_map.PdfPage("\n".join(content))


def _pick_basis(anomalies) -> str:
    if len(anomalies) and "pick_basis" in anomalies:
        basis = str(anomalies["pick_basis"].iloc[0])
        return basis.replace("_", " ")
    return "residual tmi"


# --------------------------------------------------------------------------- follow-up proposal


def _followup_pages(
    frame: pdf_map.MapFrame,
    residual_top_first: np.ndarray,
    extent: tuple[float, float, float, float],
    proposal,
    *,
    boundary,
    lines,
    anomalies,
    subtitle: str,
    epsg: int,
    first_page: int,
    context: AtlasContext | None = None,
    ip_lines=None,
    delivered=None,
    historical=None,
) -> list[pdf_map.PdfPage]:
    """The magnetics-only trench and scout-hole proposal: a map sheet and its schedule."""

    from mining_pipeline.products import magnetic_followup

    overlays: list[VectorOverlay] = []
    if len(proposal.traces):
        overlays.append(
            VectorOverlay(
                "Proposed hole trace",
                proposal.traces,
                stroke=magnetic_followup.DRILL_STROKE,
                line_width=1.3,
                legend_label="Proposed scout hole, collar to end",
            )
        )
    if len(proposal.collars):
        collars = proposal.collars.copy()
        collars["geometry"] = collars.geometry.buffer(18.0)
        overlays.append(
            VectorOverlay(
                "Proposed collar",
                collars,
                stroke=magnetic_followup.DRILL_STROKE,
                line_width=1.6,
                label_field="drill_hole_id",
                legend_label="Proposed collar (MSC-nn)",
            )
        )
    if len(proposal.trenches):
        overlays.append(
            VectorOverlay(
                "Proposed trench",
                proposal.trenches,
                stroke=magnetic_followup.TRENCH_STROKE,
                line_width=2.2,
                label_field="trench_id",
                legend_label="Proposed trench (MT-nn)",
            )
        )
    if ip_lines is not None and len(ip_lines):
        overlays.append(
            VectorOverlay(
                "Acquired IP line",
                ip_lines,
                stroke=IP_STROKE,
                line_width=1.8,
                dashed=True,
                label_field="line_id",
                legend_label="Acquired IP line (dipole-dipole)",
            )
        )
    summary = proposal.summary()
    notes = [
        f"{summary['trenches']} trench(es), {summary['trench_metres']:.0f} m; "
        f"{summary['scout_holes']} scout hole(s), {summary['drill_metres']:.0f} m.",
        "Trenches cross the halo strike at 90 deg where the modelled magnetisation reaches the "
        "surface; each hole aims between its core's modelled top and centroid and drills across "
        f"strike at {abs(float(proposal.settings.dip_deg)):.0f} deg.",
        magnetic_followup.MAGNETICS_ONLY + ".",
    ]
    # The licence is many times the survey; the sheet frames the work so a reviewer can read
    # trench and hole labels, with the hillshade re-rendered at that scale.
    bounds = _proposal_bounds(proposal, anomalies, ip_lines)
    if bounds is not None:
        frame = pdf_map.map_frame(bounds)
    underlay = _underlay_image(context or AtlasContext(), frame, epsg)
    sheet_extent = (frame.xmin, frame.ymin, frame.xmax, frame.ymax)
    overlays.extend(delivered_overlay_vectors(delivered, sheet_extent))
    # What was already drilled and dug sits on the proposal sheet, so no hole is proposed in
    # ignorance of the one beside it.
    overlays.extend(historical_overlay_vectors(historical, sheet_extent))
    pages = [
        _grid_page(
            frame,
            residual_top_first,
            extent,
            title="Proposed trenches and scout holes from the magnetics (for review)",
            subtitle=subtitle,
            units="nT",
            ramp=DIVERGING,
            stretch="symmetric",
            boundary=boundary,
            lines=lines,
            anomalies=anomalies,
            label_anomalies=True,
            summary=notes,
            page_number=first_page,
            underlay=underlay,
            vectors=overlays,
            opacity=0.5,
        )
    ]
    pages.append(_followup_table_page(proposal, subtitle, epsg, first_page + 1))
    return pages


def _followup_table_page(proposal, subtitle: str, epsg: int, page_number: int) -> pdf_map.PdfPage:
    from mining_pipeline.products import magnetic_followup

    content = [
        "1 1 1 rg",
        f"0 0 {PAGE_WIDTH:.2f} {PAGE_HEIGHT:.2f} re f",
        "0 0 0 rg",
        pdf_map.pdf_text(48, 560, "Proposed trenches and scout holes: schedule", 15),
        pdf_map.pdf_text(48, 544, f"{subtitle}  |  coordinates in EPSG:{epsg}", 8),
    ]
    y = 515.0
    trench_columns = (
        ("ID", 48),
        ("Centre E", 84),
        ("Centre N", 150),
        ("Len m", 222),
        ("Az", 262),
        ("Trend", 296),
        ("Reason", 336),
    )
    content.append(pdf_map.pdf_text(48, y, "Trenches", 10))
    y -= 14
    for label, x in trench_columns:
        content.append(pdf_map.pdf_text(x, y, label, 7))
    content.extend(("0 0 0 RG", "0.5 w", f"48 {y - 4:.2f} m 794 {y - 4:.2f} l S"))
    y -= 14
    trenches = list(proposal.trenches.itertuples(index=False)) if len(proposal.trenches) else []
    if not trenches:
        content.append(
            pdf_map.pdf_text(48, y, "No trench: no modelled magnetisation reaches the surface.", 7)
        )
        y -= 14
    for row in trenches[:12]:
        centre = row.geometry.centroid
        values = (
            str(row.trench_id),
            f"{centre.x:,.0f}",
            f"{centre.y:,.0f}",
            f"{row.length_m:.0f}",
            f"{row.azimuth_deg:.0f}",
            f"{row.trend_azimuth_deg:.0f}",
            textwrap.shorten(str(row.reason_for_trench), 150, placeholder="..."),
        )
        for (_label, x), value in zip(trench_columns, values, strict=True):
            content.append(pdf_map.pdf_text(x, y, value, 7))
        y -= 12
    y -= 10
    hole_columns = (
        ("ID", 48),
        ("Collar E", 84),
        ("Collar N", 150),
        ("RL", 222),
        ("Az", 262),
        ("Dip", 296),
        ("Depth", 330),
        ("Intercept m", 372),
        ("Nearest", 440),
        ("Target", 490),
    )
    content.append(pdf_map.pdf_text(48, y, "Scout holes", 10))
    y -= 14
    for label, x in hole_columns:
        content.append(pdf_map.pdf_text(x, y, label, 7))
    content.append(f"48 {y - 4:.2f} m 794 {y - 4:.2f} l S")
    y -= 14
    holes = list(proposal.collars.itertuples(index=False)) if len(proposal.collars) else []
    if not holes:
        content.append(
            pdf_map.pdf_text(
                48, y, "No scout hole: no inversion core within the scout depth limit.", 7
            )
        )
        y -= 14
    for row in holes[:12]:
        values = (
            str(row.drill_hole_id),
            f"{row.easting:,.0f}",
            f"{row.northing:,.0f}",
            _format_value(row.rl_m),
            f"{row.azimuth_deg:.0f}",
            f"{row.dip_deg:.0f}",
            f"{row.planned_depth_m:.0f}",
            f"{row.target_intercept_from_m:.0f}-{row.target_intercept_to_m:.0f}",
            str(row.nearest_anomaly),
            textwrap.shorten(str(row.target_rationale), 100, placeholder="..."),
        )
        for (_label, x), value in zip(hole_columns, values, strict=True):
            content.append(pdf_map.pdf_text(x, y, value, 7))
        y -= 12
    y -= 10
    if proposal.notes:
        content.append(pdf_map.pdf_text(48, y, "Not drawn, and why", 10))
        y -= 14
        for note in list(proposal.notes)[:8]:
            for line in textwrap.wrap(str(note), 150):
                content.append(pdf_map.pdf_text(48, y, line, 7))
                y -= 9
            y -= 3
    note_y = 70.0
    caveat = f"{magnetic_followup.CAVEAT} {magnetic_followup.MAGNETICS_ONLY}."
    for line in textwrap.wrap(caveat, 150):
        content.append(pdf_map.pdf_text(48, note_y, line, 7))
        note_y -= 9
    content.append(pdf_map.pdf_text(760, 30, f"Page {page_number}", 8))
    return pdf_map.PdfPage("\n".join(content))


def _legend_bottom(frame_top: float, anomalies, vectors: Sequence[VectorOverlay]) -> float:
    """Page y of the legend's last entry text, so notes can start below it."""

    entries = 2 + (1 if len(anomalies) else 0) + len(_legend_keys(vectors))
    step, _size = _legend_spacing(anomalies, vectors)
    return frame_top - 18.0 - step * (entries - 1) - 3.0


def _proposal_bounds(
    proposal, anomalies=None, extra=None
) -> tuple[float, float, float, float] | None:
    """A square frame on the proposed work and every pick: at least 1.5 km across, padded.

    The picks that earned no trench belong on the sheet too, beside the note that refused them.
    """

    frames = [f for f in (proposal.trenches, proposal.traces, proposal.collars) if len(f)]
    if anomalies is not None and len(anomalies):
        frames.append(anomalies)
    if extra is not None and len(extra):
        frames.append(extra)
    if not frames:
        return None
    bounds = np.array([f.total_bounds for f in frames], dtype=float)
    xmin, ymin = float(bounds[:, 0].min()), float(bounds[:, 1].min())
    xmax, ymax = float(bounds[:, 2].max()), float(bounds[:, 3].max())
    span = max(xmax - xmin, ymax - ymin, 1500.0)
    half = span / 2.0 + max(300.0, 0.15 * span)
    cx, cy = (xmin + xmax) / 2.0, (ymin + ymax) / 2.0
    return (cx - half, cy - half, cx + half, cy + half)


# --------------------------------------------------------------------------- acquired IP lines


def _ip_pseudosection_pages(ip_support, subtitle: str, first_page: int) -> list[pdf_map.PdfPage]:
    """One sheet per acquired IP line: the contractor's delivered resistivity and chargeability model."""

    pages: list[pdf_map.PdfPage] = []
    for line in ip_support.lines.to_dict("records"):
        line_id = str(line["line_id"])
        readings = ip_support.readings[ip_support.readings["line_id"] == line_id]
        stations = ip_support.stations[ip_support.stations["line_id"] == line_id]
        if not len(readings):
            continue
        pages.append(
            _ip_pseudosection_page(line, readings, stations, subtitle, first_page + len(pages))
        )
    return pages


def _ip_pseudosection_page(
    line: dict, readings, stations, subtitle: str, page_number: int
) -> pdf_map.PdfPage:
    """The delivered model blocks along the line against depth, one panel per quantity.

    The table is the contractor's inverted model at its block centres; the sheet keeps that
    layering and says so. The pipeline's own inversion of the raw readings has its own sheet.
    """

    from mining_pipeline.core import ip_survey

    line_id = str(line["line_id"])
    x = readings["x_m"].to_numpy(dtype=float)
    depth = readings["block_depth_m"].to_numpy(dtype=float)
    if not np.isfinite(depth).any():
        plot = readings["plot_elevation_m"].to_numpy(dtype=float)
        depth = np.nanmax(plot) - plot
    spacing = float(line.get("electrode_spacing_m") or 0.0)
    if not math.isfinite(spacing) or spacing <= 0:
        spacing = 50.0
    chain = stations["station_m"].to_numpy(dtype=float) if len(stations) else x
    x0 = float(min(np.nanmin(chain), np.nanmin(x))) - spacing / 2.0
    x1 = float(max(np.nanmax(chain), np.nanmax(x))) + spacing / 2.0
    dmax = max(float(np.nanmax(depth)) * 1.08, spacing)
    left, right = 60.0, 640.0
    sx = (right - left) / (x1 - x0)
    levels = np.unique(np.round(depth[np.isfinite(depth)], 1))
    level_step = float(np.median(np.diff(levels))) if len(levels) > 1 else spacing / 2.0
    cell_w = max(spacing * 0.95 * sx, 1.5)
    tick_step = 250.0 if (x1 - x0) > 1200.0 else 100.0
    content = [
        "1 1 1 rg",
        f"0 0 {PAGE_WIDTH:.2f} {PAGE_HEIGHT:.2f} re f",
        "0 0 0 rg",
        pdf_map.pdf_text(
            48,
            560,
            f"Delivered IP inversion on line {line_id} (contractor): resistivity and chargeability",
            15,
        ),
        pdf_map.pdf_text(48, 544, subtitle, 8),
    ]
    panels = (
        (455.0, 305.0, "log10_resistivity", "Resistivity, delivered model", "log10 ohm-m"),
        (230.0, 85.0, "chargeability_mv_v", "Chargeability, delivered model", "mV/V"),
    )
    lookup = _ramp(SPECTRUM)
    for top, bottom, column, label, units in panels:
        sy = (top - bottom) / dmax
        cell_h = max(level_step * 0.9 * sy, 2.0)
        values = readings[column].to_numpy(dtype=float)
        vmin, vmax = _stretch(values, "percentile")
        content.append(pdf_map.pdf_text(left, top + 26, f"{label} ({units})", 9))
        content.append(
            pdf_map.pdf_text(
                left, top + 14, "station (m along line); block-centre depth below ground (m)", 6
            )
        )
        for xi, di, vi in zip(x, depth, values, strict=True):
            if not (math.isfinite(xi) and math.isfinite(di) and math.isfinite(vi)):
                continue
            index = int(
                np.clip(round((vi - vmin) / (vmax - vmin if vmax > vmin else 1.0) * 255), 0, 255)
            )
            colour = lookup[index] / 255.0
            px = left + (xi - x0) * sx - cell_w / 2.0
            py = top - di * sy - cell_h / 2.0
            content.append(
                f"{colour[0]:.3f} {colour[1]:.3f} {colour[2]:.3f} rg "
                f"{px:.2f} {py:.2f} {cell_w:.2f} {cell_h:.2f} re f"
            )
        content.extend(
            (
                "0.3 0.3 0.3 RG",
                "0.6 w",
                f"{left:.2f} {bottom:.2f} {right - left:.2f} {top - bottom:.2f} re S",
            )
        )
        content.append("0 0 0 rg")
        start = math.ceil(x0 / tick_step) * tick_step
        for station in np.arange(start, x1 + 0.1, tick_step):
            px = left + (station - x0) * sx
            content.append(f"{px:.2f} {top:.2f} m {px:.2f} {top + 4:.2f} l S")
            content.append(pdf_map.pdf_text(px - 8, top + 6, f"{station:.0f}", 6))
        depth_step = 50.0 if dmax > 150.0 else 25.0
        for d in np.arange(0.0, dmax + 0.1, depth_step):
            py = top - d * sy
            content.append(f"{left - 4:.2f} {py:.2f} m {left:.2f} {py:.2f} l S")
            content.append(pdf_map.pdf_text(left - 26, py - 2, f"{d:.0f}", 6))
        content.extend(
            _colour_bar(LEGEND_X, bottom + 8, top - bottom - 30, SPECTRUM, vmin, vmax, units)
        )
    facts = (
        f"Line {line_id}: {int(line.get('station_count') or 0)} stations over "
        f"{float(line.get('length_m') or 0.0):.0f} m at {spacing:.0f} m electrode spacing; "
        f"{len(readings)} delivered model blocks to {float(np.nanmax(depth)):.0f} m depth"
        + (
            f"; raw file {int(line['raw_readings'])} readings ({line.get('array', '')})"
            if line.get("raw_readings")
            else ""
        )
        + (f"; {line['instrument']}" if line.get("instrument") else "")
        + (f", acquired {line['acquired_local']}" if line.get("acquired_local") else "")
        + f"; inversion {line.get('inversion_delivered_as', 'not delivered')}."
    )
    y = 68.0
    for note in (facts, ip_survey.CAVEAT):
        for text_line in textwrap.wrap(note, 150):
            content.append(pdf_map.pdf_text(48, y, text_line, 6.5))
            y -= 8
    content.append(
        pdf_map.pdf_text(48, 30, "Provisional geophysical support; not production-accepted.", 8)
    )
    content.append(pdf_map.pdf_text(760, 30, f"Page {page_number}", 8))
    return pdf_map.PdfPage("\n".join(content))


# --------------------------------------------------------------------------- delivered outlines


def geology_frame(context: AtlasContext | None):
    """The registered geology polygons with a unit-code column, for the geological model."""

    from mining_pipeline.core import geological_model

    if context is None:
        return None
    best = None
    for overlay in context.vectors:
        frame = overlay.frame
        if frame is None or not len(frame):
            continue
        if not set(frame.geom_type.dropna()) & {"Polygon", "MultiPolygon"}:
            continue
        if geological_model._column(frame, geological_model.CODE_COLUMNS) is None:
            continue
        if best is None or float(frame.area.sum()) > float(best.area.sum()):
            best = frame
    return best


def historical_overlay_vectors(historical, extent) -> list[VectorOverlay]:
    """Historical collars (labelled squares), trenches and pits within the sheet."""

    from mining_pipeline.core import historical_workings

    if historical is None:
        return []
    overlays: list[VectorOverlay] = []
    report = historical.title.removeprefix("Historical workings").strip(" ()")
    suffix = f" ({report})" if report else ""
    collars = historical_workings.within(historical.collars, extent, 50.0)
    if collars is not None and len(collars):
        overlays.append(
            VectorOverlay(
                name="Historical drill holes",
                frame=collars,
                stroke=(0.47, 0.04, 0.35),
                line_width=0.8,
                label_field="label",
                source=historical.geopackage.name if historical.geopackage else "",
                path=historical.geopackage,
                layer=historical_workings.COLLAR_LAYER,
                legend_label=f"Historical drill hole{suffix}",
                marker="square",
                marker_size=2.4,
            )
        )
    trenches = historical_workings.within(historical.trenches, extent, 50.0)
    if trenches is not None and len(trenches):
        overlays.append(
            VectorOverlay(
                name="Historical trenches",
                frame=trenches,
                stroke=(0.75, 0.45, 0.10),
                line_width=0.7,
                source=historical.geopackage.name if historical.geopackage else "",
                path=historical.geopackage,
                layer=historical_workings.TRENCH_LAYER,
                legend_label=f"Historical trench{suffix}",
            )
        )
    pits = historical_workings.within(historical.pits, extent, 50.0)
    if pits is not None and len(pits):
        overlays.append(
            VectorOverlay(
                name="Historical pits",
                frame=pits,
                stroke=(0.80, 0.62, 0.12),
                line_width=0.5,
                source=historical.geopackage.name if historical.geopackage else "",
                path=historical.geopackage,
                layer=historical_workings.PIT_LAYER,
                legend_label=f"Historical pit{suffix}",
                marker="triangle",
                marker_size=1.8,
            )
        )
    return overlays


def historical_map_drapes(
    historical, extent, *, epsg: int, pixels: int = 1024
) -> tuple[tuple[str, np.ndarray, tuple[float, float, float, float]], ...]:
    """The derived historical map rasters as scene drapes over the survey extent."""

    if historical is None or not historical.maps or extent is None:
        return ()
    bounds = _Bounds(*(float(v) for v in extent))
    drapes = []
    for title, path in historical.maps:
        if not Path(path).is_file():
            continue
        image = _basemap_image(
            AtlasContext(basemap=Path(path), basemap_title=title), bounds, epsg, pixels=pixels
        )
        if image is not None:
            xmin, ymin, xmax, ymax = (float(v) for v in extent)
            drapes.append((title, _pdf_image_rgba(image), (xmin, ymin, xmax, ymax)))
    return tuple(drapes)


def delivered_overlay_vectors(delivered, extent) -> list[VectorOverlay]:
    """One overlay per delivered class, clipped to the sheet and simplified for paper.

    A digitised contour map runs to hundreds of thousands of vertices; a sheet needs only what
    falls inside its frame, drawn thin in the scene's colours (solid positive red, dashed negative
    blue, dash-dot zero grey) so the 1980s interpretation can be read under the new field.
    """

    from shapely.geometry import box

    from mining_pipeline.core import delivered_vectors

    if delivered is None or not getattr(delivered, "layers", ()):
        return []
    xmin, ymin, xmax, ymax = (float(value) for value in extent)
    window = box(xmin, ymin, xmax, ymax)
    overlays: list[VectorOverlay] = []
    for index, layer in enumerate(delivered.layers):
        # A magnetic sheet carries magnetic interpretation; the rest of a licence-wide
        # delivery (IP profiles, geochemistry, targeting) is in the QGIS project.
        if not delivered_vectors.is_magnetic_interpretation(layer):
            continue
        colours = delivered_vectors.class_colours(layer, index)
        frame = layer.frame
        inside = frame[frame.geometry.intersects(window)]
        if inside.empty:
            continue
        for key, colour in colours.items():
            subset = inside
            if layer.class_column and key != "all":
                subset = inside[inside[layer.class_column].astype(str).str.strip() == key]
            if subset.empty:
                continue
            clipped = subset.copy()
            clipped["geometry"] = clipped.geometry.intersection(window).simplify(
                2.0, preserve_topology=True
            )
            clipped = clipped[~clipped.geometry.is_empty]
            if clipped.empty:
                continue
            label = delivered_vectors.class_label(key, layer.class_column)
            legend = f"Delivered {label}" if layer.class_column else f"Delivered {layer.name}"
            if (
                len(legend) > 34
            ):  # the legend column is narrow; a long layer name is on the sources page
                legend = legend[:31] + "..."
            overlays.append(
                VectorOverlay(
                    name=layer.name,
                    frame=clipped,
                    stroke=colour,
                    line_width=0.7,
                    dashed=key.casefold() == "dashed",
                    source=f"delivered beside the survey: {layer.source_file} / {layer.source_layer}",
                    legend_label=legend,
                )
            )
    return overlays
