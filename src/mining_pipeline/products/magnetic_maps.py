"""Detailed magnetic map surfaces, coloured traverses and portable QGIS styles."""

from __future__ import annotations

import json
import math
import os
import re
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.magnetics import cartography
from mining_pipeline.core.magnetics.anomalies import PICK_COLUMNS
from mining_pipeline.core.spatial import vector_io
from mining_pipeline.products import color_ramps, magnetic_grids, pdf_map, qgis_project

MAX_IMAGE_PIXELS = 1400


CONTEXT_PIXELS = 1100


DIVERGING = color_ramps.ROLES["signed"]


ALTERATION = color_ramps.ROLES["magnitude"]


BACKGROUND = (247, 247, 247)


GEOLOGY_STROKE = (0.25, 0.25, 0.25)


FAULT_STROKE = (0.80, 0.10, 0.10)


def map_directory(output_dir, prefix):
    return Path(output_dir) / f"{prefix}_Magnetic_Detailed_Maps"


def output_files(output_dir, prefix):
    return tuple(
        sorted(path for path in map_directory(output_dir, prefix).glob("*") if path.is_file())
    )


def _observation_grids(directory, campaign_package, rasters, available):
    import pyogrio
    import rasterio

    outputs = []
    for source in rasters:
        if "residual_tmi" not in source.name:
            continue
        is_ground = "_Ground_" in source.name
        scope = "ground" if is_ground else "airborne"
        table = (
            "ground_magnetic_observations"
            if is_ground and "ground_magnetic_observations" in available
            else "magnetic_observations_10hz"
        )
        if table not in available:
            continue
        fields = pyogrio.read_info(campaign_package, layer=table)["fields"]
        quantity = "levelled_nt" if "levelled_nt" in fields else "tmi_anomaly_nt"
        observations = pyogrio.read_dataframe(campaign_package, layer=table, columns=[quantity])
        with rasterio.open(source) as dataset:
            profile, tags = dataset.profile, dataset.tags()
            values, counts = cartography.bin_observations(
                observations.to_crs(dataset.crs), dataset.shape, dataset.transform
            )
        destination = directory / f"{scope}_observed_residual_tmi_v01.tif"
        profile.update(
            driver="GTiff", dtype="float32", nodata=-9999.0, compress="deflate", predictor=3
        )
        with rasterio.open(destination, "w", **profile) as dataset:
            dataset.write(np.nan_to_num(values, nan=-9999).astype("float32"), 1)
            dataset.update_tags(
                **{
                    **tags,
                    "prediction_surface": "variable acquisition height; no height normalization",
                    "prediction_height_m": "",
                    "grid_method": "median corrected readings per cell; no interpolation",
                    "observation_layer": table,
                    "source_readings_binned": str(int(counts.sum())),
                }
            )
        count_path = directory / f"{scope}_reading_count.tif"
        profile.update(dtype="uint32", nodata=0, predictor=2)
        with rasterio.open(count_path, "w", **profile) as dataset:
            dataset.write(counts, 1)
            dataset.update_tags(
                units="readings", observation_layer=table, zero_meaning="no direct reading in cell"
            )
        outputs.append(destination)
    return outputs


def write_essential_maps(output_dir, prefix, campaign_package, rasters):
    """One measured-cell anomaly per acquisition scope; no additional gap filling or smoothing."""
    import rasterio

    selected = [p for p in rasters if "_Merged_" not in p.name and "residual_tmi" in p.name]
    if not selected:
        return ()
    directory = map_directory(output_dir, prefix)
    directory.mkdir(parents=True, exist_ok=True)
    measured = _observation_grids(
        directory, campaign_package, selected, set(vector_io.layer_names(campaign_package))
    )
    layers, scales = [], []
    for source in measured:
        with rasterio.open(source) as dataset:
            values = dataset.read(1, masked=True).filled(np.nan)
        scale = color_ramps.resolve_scale(
            color_ramps.quantity_style("magnetic_residual", unit="nT"), values
        )
        scales.append({"source": source.name, "color_scale": scale.as_dict()})
        layers.append(
            qgis_project.QgzLayer(
                name=f"{source.name.split('_')[0].title()} observed TMI anomaly - measured cells",
                source=os.path.relpath(source, output_dir).replace("\\", "/"),
                geometry="Raster",
                provider="gdal",
                group="Measured magnetics",
                visible=False,
                read_only=True,
                raster_style=qgis_project.style_from_scale(scale),
            )
        )
    (directory / "Map_Methods.json").write_text(
        json.dumps(
            {
                "output_profile": "essentials",
                "interpolation": "none; corrected measured-cell medians",
                "fields": [p.name for p in measured],
                "colour_scales": scales,
                "scientific_grids": "Original common-height grids retained separately",
            },
            indent=2,
        )
        + "\n",
        encoding="utf8",
    )
    return tuple(layers)


def write_maps(output_dir, prefix, campaign_package, rasters, *, max_gap_m=120.0, smoothing_m=25.0):
    """Render existing corrected fields; no refitting or modification of inversion inputs."""
    import geopandas as gpd
    import rasterio

    selected = [
        path
        for path in rasters
        if "_Merged_" not in path.name
        and any(
            path.name.endswith(f"_{name}_v01.tif") for name in ("residual_tmi", "reduced_to_pole")
        )
    ]
    if not selected:
        return ()
    directory = map_directory(output_dir, prefix)
    directory.mkdir(exist_ok=True, parents=True)
    package = directory / "Detailed_Magnetic_Maps.gpkg"
    package.unlink(missing_ok=True)
    available = set(vector_io.layer_names(campaign_package))
    primary_scope = "ground" if all("_Ground_" in p.name for p in selected) else "airborne"
    selected = [*_observation_grids(directory, campaign_package, selected, available), *selected]
    layers, styles, inventory = [], {}, []
    default_surface = next((p for p in selected if "residual_tmi" in p.name), None)

    def relative(path):
        return os.path.relpath(path, output_dir).replace("\\", "/")

    for source in selected:
        is_ground = "_Ground_" in source.name or source.name.startswith("ground_")
        scope = "ground" if is_ground else "airborne"
        coverage_name = (
            "ground_magnetic_coverage"
            if is_ground and "ground_magnetic_coverage" in available
            else "survey_coverage"
        )
        coverage = gpd.read_file(campaign_package, layer=coverage_name)
        is_rtp = "reduced_to_pole" in source.name
        is_observed = "_observed_" in source.name
        kind = "observed_tmi" if is_observed else "rtp" if is_rtp else "tmi"
        label = (
            "Observed TMI anomaly (acquisition height)"
            if is_observed
            else "Reduced to pole"
            if is_rtp
            else "TMI anomaly"
        )
        group = f"{scope.title()} {label} - detailed maps"
        key = f"{scope}_{kind}"
        source_kind = "measured cell medians" if is_observed else "original model cells"
        with rasterio.open(source) as dataset:
            values = dataset.read(1, masked=True).filled(np.nan).astype(float)
            profile, tags, transform = dataset.profile, dataset.tags(), dataset.transform
            coverage = coverage.to_crs(dataset.crs)
        surface = cartography.fill_between_lines(
            values, transform, coverage, max_gap_m=max_gap_m, smoothing_m=smoothing_m
        )
        scale = color_ramps.resolve_scale(
            color_ramps.quantity_style("rtp" if is_rtp else "magnetic_residual", unit="nT"), values
        )
        lower, upper = scale.minimum, scale.maximum
        ramp = scale.palette
        shader = qgis_project.style_from_scale(scale)
        polygons, contours, edges, interval = cartography.contour_layers(
            surface.smoothed, transform, coverage.crs, lower, upper
        )
        # Equal-value bands and contours share the raster's scale, including both extreme tails.
        for suffix, frame, geometry, title in (
            ("contours", contours, "line", f"{label} - contour lines ({interval:g} nT; smoothed)"),
            (
                "filled",
                polygons,
                "fill",
                f"{label} - filled colour bands (interpolated; {smoothing_m:g} m smoothing)",
            ),
        ):
            if frame.empty:
                continue  # A constant field has no contour crossings.
            name = f"{key}_{suffix}"
            vector_io.write_layer(frame, package, name)
            bins, symbols = qgis_project.graduated_symbols(
                ramp,
                lower,
                upper,
                geometry=geometry,
                edges=edges.tolist(),
                outline=False,
                width_mm=0.23,
            )
            qml = qgis_project.graduated_qml(
                "anomaly_nt", bins, symbols, geometry_type=2 if geometry == "fill" else 1
            )
            styles[name] = qml
            layers.append(
                qgis_project.QgzLayer(
                    f"{scope.title()} {title}",
                    f"{relative(package)}|layername={name}",
                    "Polygon" if geometry == "fill" else "LineString",
                    group=group,
                    visible=False,
                    renderer_qml=qml,
                    read_only=True,
                    map_tip='[% round("anomaly_nt", 1) %] nT (presentation surface)',
                )
            )
        for suffix, array, title in (
            ("interpolated", surface.interpolated, f"{label} - interpolated grid (unsmoothed)"),
            ("smooth", surface.smoothed, f"{label} - smooth raster ({smoothing_m:g} m)"),
            (
                "support",
                surface.support,
                f"{label} grid support: 1 {source_kind}; 2 added interpolation",
            ),
        ):
            destination = directory / f"{key}_{suffix}.tif"
            raster_style = (
                shader
                if suffix != "support"
                else qgis_project.RasterStyle(
                    kind="pseudocolor",
                    minimum=1,
                    maximum=2,
                    ramp=((0.0, "#147d55"), (1.0, "#df931c")),
                )
            )
            profile.update(
                driver="GTiff",
                dtype="float32",
                count=1,
                nodata=-9999.0,
                compress="deflate",
                predictor=3,
            )
            written = np.where(array > 0, array, np.nan) if suffix == "support" else array
            with rasterio.open(destination, "w", **profile) as dataset:
                dataset.write(np.where(np.isfinite(written), written, -9999.0).astype("float32"), 1)
                dataset.update_tags(
                    **{
                        **tags,
                        "source_grid": source.name,
                        "grid_method": "linear gap filling within individual block hulls; presentation only",
                        "max_distance_from_source_grid_m": str(max_gap_m),
                        "smoothing_sigma_m": str(smoothing_m if suffix == "smooth" else 0),
                        "units": "support_class" if suffix == "support" else "nT",
                        "rtp_assumption": "induced magnetization parallel to IGRF"
                        if is_rtp
                        else "not applicable",
                    }
                )
            destination.with_suffix(".qml").write_text(
                qgis_project.raster_qml(raster_style), encoding="utf-8"
            )
            layers.append(
                qgis_project.QgzLayer(
                    f"{scope.title()} {title}",
                    relative(destination),
                    "Raster",
                    provider="gdal",
                    raster_style=raster_style,
                    group=group,
                    visible=source == default_surface and suffix == "smooth",
                    read_only=True,
                )
            )
        layers.append(
            qgis_project.QgzLayer(
                f"{scope.title()} {label} - line coverage ({source_kind})",
                relative(source),
                "Raster",
                provider="gdal",
                raster_style=shader,
                group=group,
                visible=False,
                read_only=True,
            )
        )
        inventory.append(
            {
                "field": key,
                "source": relative(source),
                "source_prediction_height_m": tags.get("prediction_height_m"),
                "grid_spacing_m": transform.a,
                "colour_limits_nt": [lower, upper],
                "color_scale": scale.as_dict(),
                "source_cells": int((surface.support == 1).sum()),
                "source_cell_meaning": source_kind,
                "added_interpolation_cells": int((surface.support == 2).sum()),
                "filled_polygons": len(polygons),
                "contour_lines": len(contours),
                "contour_interval_nt": interval,
            }
        )

        if is_observed:
            source.with_suffix(".qml").write_text(qgis_project.raster_qml(shader), encoding="utf-8")
            count_path = directory / f"{scope}_reading_count.tif"
            with rasterio.open(count_path) as dataset:
                counts = dataset.read(1)
            inventory[-1]["readings_binned"] = int(counts.sum())
            count_style = qgis_project.pseudocolor_style(
                0, max(1, float(counts.max())), ramp="spectral"
            )
            count_path.with_suffix(".qml").write_text(
                qgis_project.raster_qml(count_style), encoding="utf-8"
            )
            layers.append(
                qgis_project.QgzLayer(
                    f"{scope.title()} readings per cell (0 = interpolated or outside)",
                    relative(count_path),
                    "Raster",
                    provider="gdal",
                    raster_style=count_style,
                    visible=False,
                    group=group,
                    read_only=True,
                )
            )
    for scope, table in (
        (primary_scope, "magnetic_observations_10hz"),
        ("ground", "ground_magnetic_observations"),
    ):
        if table not in available:
            continue
        observations = gpd.read_file(campaign_package, layer=table)
        segments = cartography.measured_line_segments(observations)
        if segments.empty:
            continue
        name = f"{scope}_measured_lines"
        vector_io.write_layer(segments, package, name)
        scale = color_ramps.resolve_scale(
            color_ramps.quantity_style("magnetic_residual", unit="nT"),
            segments["anomaly_nt"].to_numpy(),
        )
        observed_scale = next(
            (item["color_scale"] for item in inventory if item["field"] == f"{scope}_observed_tmi"),
            None,
        )
        if observed_scale is not None:
            scale = color_ramps.color_scale_from_dict(observed_scale)
        lower, upper = scale.minimum, scale.maximum
        edges = np.unique(
            np.r_[
                segments.anomaly_nt.min() - 1,
                np.linspace(lower, upper, 29),
                segments.anomaly_nt.max() + 1,
            ]
        )
        edges, symbols = qgis_project.graduated_symbols(
            scale.palette, lower, upper, geometry="line", edges=edges.tolist(), width_mm=0.6
        )
        styles[name] = qgis_project.graduated_qml("anomaly_nt", edges, symbols, geometry_type=1)
        layers.append(
            qgis_project.QgzLayer(
                f"{scope.title()} measured TMI anomaly along flight/survey lines (acquisition height)",
                f"{relative(package)}|layername={name}",
                "LineString",
                group="Measured magnetic traverses",
                renderer_qml=styles[name],
                visible=False,
                read_only=True,
                map_tip='[% "line_id" %]: [% round("anomaly_nt", 1) %] nT at acquisition height',
            )
        )
        inventory.append(
            {
                "field": name,
                "observation_layer": table,
                "segments": len(segments),
                "readings": len(observations),
                "colour_limits_nt": [lower, upper],
                "color_scale": scale.as_dict(),
            }
        )
    if styles:
        qgis_project.write_geopackage_styles(package, styles)
    (directory / "Map_Methods.json").write_text(
        json.dumps(
            {
                "max_distance_from_source_grid_m": max_gap_m,
                "gaussian_sigma_m": smoothing_m,
                "interpolation": "linear within each block hull; no inter-block filling or extrapolation",
                "purpose": "presentation; original observations and inversion inputs unchanged",
                "rtp_assumption": "induced magnetization parallel to IGRF; remanence may displace anomalies",
                "fields": inventory,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return tuple(layers)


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


def context_dependencies(context: AtlasContext) -> tuple[Path, ...]:
    """Files supplying the selected context, including geological model observations."""

    return tuple(
        dict.fromkeys(
            path
            for path in (
                context.dem,
                context.basemap,
                *(path for _, path in (*context.composites, *context.rasters)),
                *(overlay.path for overlay in context.vectors),
            )
            if path is not None
        )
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


def write_merged_rasters(
    output_dir: Path, prefix: str, epsg: int, merged: dict, grids: dict
) -> tuple[Path, ...]:
    """Write the merged field and its derivative suite, residual first, as COGs."""

    names = sorted(grids, key=magnetic_grids.order_key)
    return tuple(
        write_merged_raster(output_dir, prefix, epsg, merged, name=name, values=grids[name])
        for name in names
    )


def write_merged_raster(
    output_dir: Path,
    prefix: str,
    epsg: int,
    merged: dict,
    *,
    name: str = "residual_tmi",
    values=None,
) -> Path:
    """Write one merged-field grid (the residual by default) as a COG beside the other rasters."""

    import rasterio

    from mining_pipeline.core.spatial import raster_writers

    output_dir = Path(output_dir)
    destination = output_dir / f"{prefix}_Phase11_Magnetic_{MERGED_TAG}_{name}_v01.tif"
    field = merged["field"] if values is None else values
    array = np.flipud(np.asarray(field, dtype=float)).astype("float32")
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
                **magnetic_grids.grid_tags(name),
                grid_method="Harmonica EquivalentSources, merged residual-field fit",
                # A source campaign's readiness does not qualify the combined interpolation.
                campaign_status="PROVISIONAL_NON_SCORING",
                target_scoring_allowed="false",
                decision_use="diagnostic_only",
                decision_basis="Merged equivalent-source context; decision support is not independently qualified.",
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


#: The merged field's support rasters sit in their own folder so that the many readers that list
#: a campaign folder's ``*.tif`` as interpretation grids never mistake a mask for a field.
MERGED_SUPPORT_DIR = "merged_support"
MERGED_INFERRED_MEANING = (
    "1 = merged-field cell further than the support distance from any reading, in a patch broad "
    "enough to mark: interpolated rather than measured. Blank cells are within the support "
    "distance of a reading or outside the merged area."
)


def merged_support_paths(output_dir: Path, prefix: str) -> tuple[Path, Path]:
    """Where the merged field's inferred-cell mask and distance-to-reading grid are written."""

    folder = Path(output_dir) / MERGED_SUPPORT_DIR
    stem = f"{prefix}_Phase11_Magnetic_{MERGED_TAG}"
    return (
        folder / f"{stem}_Inferred_Mask_v01.tif",
        folder / f"{stem}_Distance_To_Reading_v01.tif",
    )


def write_merged_support_rasters(
    output_dir: Path, prefix: str, epsg: int, merged: dict
) -> tuple[Path, ...]:
    """Write where the merged field is interpolated rather than measured, and how far it reaches.

    Returns ``(mask, distance)``, or nothing when the merge carries no support grids.
    """

    import rasterio

    from mining_pipeline.core.spatial import raster_writers

    if merged.get("inferred") is None or merged.get("distance_m") is None:
        return ()
    mask_path, distance_path = merged_support_paths(output_dir, prefix)
    mask_path.parent.mkdir(parents=True, exist_ok=True)
    metrics = {
        key: str(value)
        for key, value in merged.get("metrics", {}).items()
        if key.startswith("merged_inferred") or key == "merged_support_distance_basis"
    }
    inferred = np.flipud(np.asarray(merged["inferred"], dtype=bool)).astype("uint8")
    distance = np.flipud(np.asarray(merged["distance_m"], dtype=float)).astype("float32")
    distance[~np.isfinite(distance)] = -9999.0
    for destination, array, dtype, nodata, tags in (
        (mask_path, inferred, "uint8", 0, {"meaning": MERGED_INFERRED_MEANING}),
        (
            distance_path,
            distance,
            "float32",
            -9999.0,
            {
                "units": "m",
                "meaning": "Horizontal distance from each merged-field cell centre to the "
                "nearest block-reduced reading of either survey.",
            },
        ),
    ):
        with tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
            plain = Path(temporary) / "support.tif"
            with rasterio.open(
                plain,
                "w",
                driver="GTiff",
                width=array.shape[1],
                height=array.shape[0],
                count=1,
                dtype=dtype,
                crs=f"EPSG:{epsg}",
                transform=merged["transform"],
                nodata=nodata,
            ) as dataset:
                dataset.write(array, 1)
                dataset.update_tags(decision_use="diagnostic_only", **tags, **metrics)
            destination.unlink(missing_ok=True)
            raster_writers.write_cog(
                plain,
                destination,
                compress="DEFLATE",
                predictor="2" if dtype == "uint8" else "3",
                overview_resampling="NEAREST" if dtype == "uint8" else "AVERAGE",
            )
    return mask_path, distance_path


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
    except OSError, ValueError:
        return title
    if count > 3 and not {"red", "green", "blue"} <= declared:
        return f"{title} (bands 1-3 of {count}, combination undocumented)"
    return title


def resolve_atlas_context_for_config(config, register) -> AtlasContext:
    """Resolve the atlas context from an area config and its loaded register."""

    from mining_pipeline.core.datasets import raw_guard

    raw_archive = getattr(config.paths, "raw_archive", None)
    if raw_archive is None:
        return AtlasContext()
    raw_root = Path(raw_archive)
    if not raw_root.is_dir():
        return AtlasContext()
    index = raw_guard.registered_input_index(raw_root, register)
    return resolve_atlas_context(register, index, epsg=config.target_epsg)


def write_anomaly_csv(output_dir: Path, prefix: str, anomalies) -> Path:
    import pandas as pd

    path = Path(output_dir) / f"{prefix}_Phase11_Magnetic_Anomaly_Picks_v01.csv"
    columns = [column for column in PICK_COLUMNS if column in anomalies]
    frame = pd.DataFrame(anomalies.drop(columns="geometry", errors="ignore"))[columns]
    frame.to_csv(path, index=False, lineterminator="\n", float_format="%.3f")
    return path


def _vector_layers(path: Path):
    import geopandas as gpd

    if path.suffix.casefold() == ".gpkg":
        return [(layer, gpd.read_file(path, layer=layer)) for layer in vector_io.layer_names(path)]
    return [("", gpd.read_file(path))]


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
    except OSError, ValueError:
        return None
    elevation = stack[0]
    if not np.isfinite(elevation).any():
        return None
    shade = _hillshade(elevation, cell)
    grey = np.clip(np.round(120 + shade * 135), 0, 255).astype(np.uint8)
    valid = np.isfinite(elevation)
    grey[~valid] = BACKGROUND[0]
    rgb = np.repeat(grey[..., None], 3, axis=2)
    return pdf_map.PdfImage(
        width=rgb.shape[1], height=rgb.shape[0], rgb=rgb.tobytes(), alpha=_coverage_alpha(valid)
    )


def _basemap_image(context: AtlasContext, frame, epsg: int, *, pixels: int = CONTEXT_PIXELS):
    if context.basemap is None:
        return None
    import rasterio

    try:
        with rasterio.open(context.basemap) as dataset:
            count = dataset.count
        bands = [1, 2, 3] if count >= 3 else [1]
        stack, _cell = _raster_to_frame(context.basemap, frame, epsg, bands=bands, pixels=pixels)
    except OSError, ValueError:
        return None
    finite = np.isfinite(stack).all(axis=0)
    if not finite.any():
        return None
    rgb = np.empty((*finite.shape, 3), dtype=np.uint8)
    rgb[...] = BACKGROUND
    for channel in range(3):
        band = stack[channel if stack.shape[0] == 3 else 0]
        low, high = color_ramps.stretch_limits(band[finite])
        scaled = (band - low) / (high - low)
        channel_values = np.clip(np.round(scaled[finite] * 255.0), 0, 255).astype(np.uint8)
        rgb[..., channel][finite] = channel_values
    return pdf_map.PdfImage(
        width=rgb.shape[1], height=rgb.shape[0], rgb=rgb.tobytes(), alpha=_coverage_alpha(finite)
    )


def _coverage_alpha(valid: np.ndarray) -> bytes | None:
    """A soft mask hiding the pixels without data; None when the image has data everywhere."""

    return None if valid.all() else np.where(valid, 255, 0).astype(np.uint8).tobytes()


def _ratio_image(path: Path, frame, epsg: int, *, pixels: int = CONTEXT_PIXELS):
    try:
        stack, _cell = _raster_to_frame(path, frame, epsg, bands=[1], pixels=pixels)
    except OSError, ValueError:
        return None, 0.0, 0.0
    values = stack[0]
    if not np.isfinite(values).any():
        return None, 0.0, 0.0
    vmin, vmax = color_ramps.stretch_limits(values)
    image = _render_image(values, ALTERATION, vmin, vmax, opacity=1.0)
    return image, vmin, vmax


def grid_extent(shape: tuple[int, int], transform) -> tuple[float, float, float, float]:
    """World extent (xmin, ymin, xmax, ymax) of a south-first grid with a north-up transform."""

    return _grid_extent(shape, transform)


MERGED_TAG = "Merged"


def residual_rgb(grid: np.ndarray) -> np.ndarray:
    """Top-first RGB rendering of a residual field with the atlas' symmetric diverging stretch."""

    top_first = np.flipud(np.asarray(grid, dtype=float))
    vmin, vmax = color_ramps.stretch_limits(top_first, "signed")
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
    """A rendered context image as RGBA, transparent exactly where its soft mask says no data.

    The mask decides, not the colour: a bright hillshade facet or a pale composite pixel can
    match the flat background colour and still be real data.
    """

    rgb = np.frombuffer(image.rgb, dtype=np.uint8).reshape(image.height, image.width, 3)
    if image.alpha is None:
        alpha = np.full((image.height, image.width), 255, dtype=np.uint8)
    else:
        alpha = np.frombuffer(image.alpha, dtype=np.uint8).reshape(image.height, image.width)
    return np.dstack((rgb, alpha))


def _grid_extent(shape: tuple[int, int], transform) -> tuple[float, float, float, float]:
    rows, columns = shape
    xmin = float(transform.c)
    xmax = xmin + columns * float(transform.a)
    ymax = float(transform.f)
    ymin = ymax + rows * float(transform.e)
    return xmin, ymin, xmax, ymax


def _ramp(ramp: str, count: int = 256) -> np.ndarray:
    return color_ramps.lut(ramp, count)


def _block_mean(array: np.ndarray, step: int) -> np.ndarray:
    """``array`` averaged over ``step`` x ``step`` blocks, ignoring the cells that hold no data.

    The block grid tiles the input exactly - the last block is simply smaller - so the result
    covers the same ground as the original and can be drawn over the same extent.
    """

    rows, columns = array.shape
    pad_rows = (-rows) % step
    pad_columns = (-columns) % step
    if pad_rows or pad_columns:
        array = np.pad(
            array, ((0, pad_rows), (0, pad_columns)), mode="constant", constant_values=np.nan
        )
    blocks = array.reshape(array.shape[0] // step, step, array.shape[1] // step, step)
    finite = np.isfinite(blocks)
    counts = finite.sum(axis=(1, 3))
    totals = np.where(finite, blocks, 0.0).sum(axis=(1, 3))
    return np.where(counts > 0, totals / np.maximum(counts, 1), np.nan)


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
        # Averaged in blocks rather than sampled every nth cell: a stride drops the remainder at
        # the far edge, and the shrunken array is then stretched over the full extent, which
        # slides the image against everything else on the sheet by up to a cell. Blocks tile the
        # extent exactly however ragged the last one is.
        array = _block_mean(array, step)
        if shade is not None:
            shade = _block_mean(np.asarray(shade, dtype=float), step)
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


def geology_frame(context: AtlasContext | None):
    """The registered geology polygons with a unit-code column, for the geological model."""

    from mining_pipeline.core.geology import geological_model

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


def _placed_labels(items, placed: list[tuple[float, float, float, float]]) -> list[str]:
    """Labels right of their points; one that would land on a label already placed is left off."""

    commands = []
    for x, y, text in items:
        box = (x + 6, y, x + 6 + 3.4 * len(text), y + 8)
        if any(
            box[0] < other[2] and other[0] < box[2] and box[1] < other[3] and other[1] < box[3]
            for other in placed
        ):
            continue
        placed.append(box)
        commands.append(pdf_map.pdf_text(x + 6, y + 4, text, 6))
    return commands


def _drill_hole_commands(
    frame: pdf_map.MapFrame, holes, placed, *, unlabelled=frozenset()
) -> list[str]:
    """Trench centre-lines, then collars: historical holes as dots, recent holes as diamonds."""

    from mining_pipeline.core.drilling import hole_support

    commands: list[str] = []
    if holes.trenches is not None and len(holes.trenches):
        r, g, b = hole_support.TRENCH_COLOUR
        commands.extend((f"{r:.3f} {g:.3f} {b:.3f} RG", "1.1 w", "[] 0 d"))
        for geometry in holes.trenches.geometry:
            commands.extend(frame.geometry_commands(geometry))
    labels = []
    for row in holes.collars.itertuples():
        x, y = frame.transform(float(row.easting), float(row.northing))
        r, g, b = hole_support.role_colour(str(row.role))
        commands.extend(("1 1 1 RG", "0.4 w", f"{r:.3f} {g:.3f} {b:.3f} rg"))
        if row.role == "historical":
            commands.extend(pdf_map.circle_commands(x, y, 2.3, fill=True))
        else:
            commands.append(
                f"{x:.2f} {y + 3.2:.2f} m {x + 3.2:.2f} {y:.2f} l {x:.2f} {y - 3.2:.2f} l "
                f"{x - 3.2:.2f} {y:.2f} l h B"
            )
        if str(row.hole_id) not in unlabelled:
            labels.append((x, y, str(row.hole_id)))
    commands.append("0.25 0.05 0.2 rg")
    commands.extend(_placed_labels(labels, placed))
    return commands


#: How the map sheets draw the drill holes, for their notes.
DRILL_HOLE_KEY = (
    "Drill holes from the drilling specification: magenta dots historical (field-corrected map "
    "or field GPS positions), blue diamonds recent; brown lines trench centre-lines."
)


def _overlay_commands(
    frame: pdf_map.MapFrame,
    boundary,
    lines,
    anomalies,
    *,
    label: bool,
    holes=None,
    unlabelled_holes=frozenset(),
) -> list[str]:
    """Lines, boundary and anomaly picks, then any drill holes, with labels that do not collide.

    ``holes`` is a campaign's drill-hole support; ``unlabelled_holes`` names holes the sheet
    labels itself.
    """

    commands = ["0.1 0.1 0.35 RG", "0.5 w", "[] 0 d"]
    for geometry in lines.geometry:
        if geometry is not None and not geometry.is_empty:
            commands.extend(frame.geometry_commands(geometry))
    commands.extend(("0.75 0.05 0.05 RG", "1.2 w", "[4 3] 0 d"))
    for geometry in boundary.geometry:
        commands.extend(frame.geometry_commands(geometry))
    commands.append("[] 0 d")
    placed: list[tuple[float, float, float, float]] = []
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
            # Picks strung along one strike sit tens of metres apart on the ground and a few
            # points apart on paper, and stacked labels read as a smear. Strongest first, and a
            # label that would land on one already placed is left off; the circle still marks it
            # and the anomaly table carries every row.
            ordered = anomalies.sort_values("rank") if "rank" in anomalies else anomalies
            commands.extend(
                _placed_labels(
                    (
                        (*frame.transform(float(point.x), float(point.y)), str(anomaly_id))
                        for anomaly_id, point in zip(
                            ordered["anomaly_id"], ordered.geometry, strict=True
                        )
                    ),
                    placed,
                )
            )
    if holes is not None:
        commands.extend(_drill_hole_commands(frame, holes, placed, unlabelled=unlabelled_holes))
    return commands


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
