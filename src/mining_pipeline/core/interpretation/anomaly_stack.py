"""Assemble Phase 02's separate remote-sensing evidence into one reviewable anomaly layer.

Phase 02 emits roughly eighty products across four sensors. Each answers a different question and
each is stamped support-only, which is correct - but it leaves the geologist to work out, footprint
by footprint, which evidence lines actually agree on the same ground. That reconciliation is
mechanical and it should not be done by hand in QGIS.

What this module does *not* do is combine those lines into a single number. A composite score
across ASTER, Sentinel and lineaments would carry authority none of the inputs have, and
it would pre-empt Phase 04, which owns prospect scoring and is accountable for it. So each anomaly
records what was measured on it and which lines are present, and the weighting stays downstream.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mining_pipeline.core.geology import geological_campaign
from mining_pipeline.core.remote_sensing import aster_support, sentinel

#: Configured footprint screening; sensor support supplies a separate lower bound.
MIN_ANOMALY_AREA_M2 = 10_000.0

ANOMALY_LAYER = "remote_sensing_anomaly_polygon"

VALIDATION_STATUS = "Machine draft — requires geologist review"
LIMITATION = (
    "Co-located remote-sensing support only. Agreement between sensors is not confirmation: "
    "all lines share the same viewing geometry, season and cover, and none observes composition "
    "at depth. Not a target and not ore proof"
)


@dataclass(frozen=True)
class EvidenceRaster:
    """A continuous raster sampled as a mean inside each anomaly footprint.

    ``line`` names the evidence line the raster belongs to, or is ``None`` when the value is
    reported for information without counting as independent support.
    """

    column: str
    path: Path
    line: str | None = None
    band: int = 1


@dataclass(frozen=True)
class EvidenceLines:
    """The vector evidence tested against each anomaly footprint."""

    lineaments: Any = None


def spectral_contrast_candidates(
    path: Path,
    *,
    target_epsg: int,
    band_names: tuple[str, ...],
    percentile: float = 95.0,
    minimum_indices: int = 2,
    min_area_m2: float = MIN_ANOMALY_AREA_M2,
    usable_mask: Path | None = None,
    require_usable_support: bool = False,
    effective_support_m: float | None = None,
):
    """Polygonise coherent high-tail contrast in a received spectral-index stack.

    This is deliberately a candidate generator, not an alteration classifier. Each requested
    index is thresholded independently over the valid clipped scene, and a pixel is retained only
    where at least ``minimum_indices`` exceed their percentile thresholds. If the percentile
    falls on a tied maximum, that upper plateau is retained only when a lower background exists.
    Constant bands supply no contrast vote. The exact basis remains machine-draft support until
    geological review.

    A companion ``usable_mask`` must share the index grid and encode usable pixels as 1.
    A self-screened source may instead declare ``quality_mask_applied=true`` in its raster
    tags and carry exclusions in its own masks/NoData. Mere NoData from an AOI clip does not
    establish cloud, vegetation or water screening when ``require_usable_support`` is set.
    """

    from importlib.metadata import version

    import geopandas as gpd
    import numpy as np
    import rasterio
    from rasterio import features
    from shapely.geometry import shape

    from mining_pipeline.core.datasets.fingerprints import sha256_file, sha256_value

    path = Path(path)
    if not band_names:
        raise ValueError("at least one spectral index band is required")
    if not 0 < percentile < 100:
        raise ValueError("percentile must be between 0 and 100")
    if not 1 <= minimum_indices <= len(band_names):
        raise ValueError("minimum_indices must be between one and the number of bands")
    if not np.isfinite(min_area_m2) or min_area_m2 < 0:
        raise ValueError("minimum candidate area must be finite and nonnegative")
    if effective_support_m is not None and (
        not np.isfinite(effective_support_m) or effective_support_m <= 0
    ):
        raise ValueError("effective spectral support must be finite and positive")
    requested_area = float(min_area_m2)
    min_area_m2 = max(requested_area, effective_support_m**2 if effective_support_m else 0)

    method = {
        "method": "multi-index-high-tail-spectral-contrast-v1",
        "parameters": {
            "target_epsg": target_epsg,
            "band_names": list(band_names),
            "percentile": float(percentile),
            "percentile_method": "linear",
            "minimum_indices": minimum_indices,
            "min_area_m2": float(min_area_m2),
            "requested_min_area_m2": requested_area,
            "effective_support_m": effective_support_m,
            "effective_pixel_area_m2": effective_support_m**2 if effective_support_m else None,
            "require_usable_support": require_usable_support,
            "usable_mask_supplied": usable_mask is not None,
        },
        "processing_code_sha256": {"anomaly_stack.py": sha256_file(Path(__file__))},
        "software_versions": {
            **{
                name: version(name)
                for name in ("numpy", "rasterio", "geopandas", "shapely", "pyproj")
            },
            "GDAL": rasterio.__gdal_version__,
        },
    }
    method["method_fingerprint"] = sha256_value(method)

    def processing_record(valid_pixels, reason, thresholds=None):
        return {
            **method,
            "status": "processed",
            "jointly_valid_pixel_count": valid_pixels,
            "empty_reason": reason,
            "threshold_values": (
                dict(zip(band_names, thresholds, strict=True)) if thresholds is not None else None
            ),
            "threshold_evaluation": (
                "evaluated" if thresholds is not None else "not_evaluated_no_valid_pixels"
            ),
        }

    columns = {
        "candidate_basis": [],
        "source_file": [],
        "spectral_indices": [],
        "spectral_percentile": [],
        "spectral_indices_min": [],
        "threshold_values": [],
    }

    def empty_result(valid_pixels, reason, thresholds=None):
        frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {**columns, "geometry": []}, geometry="geometry", crs=f"EPSG:{target_epsg}"
        )
        frame.attrs["candidate_processing"] = processing_record(valid_pixels, reason, thresholds)
        return frame

    with rasterio.open(path) as reader:
        if reader.crs is None:
            raise ValueError(f"spectral-index raster has no CRS: {path}")
        if reader.count < len(band_names):
            raise ValueError(
                f"spectral-index raster has {reader.count} band(s), expected {len(band_names)}"
            )
        indexes = list(range(1, len(band_names) + 1))
        data = reader.read(indexes, masked=True)
        valid = ~np.any(np.ma.getmaskarray(data), axis=0)
        valid &= np.all(np.isfinite(data.filled(np.nan)), axis=0)
        if usable_mask is not None:
            with rasterio.open(usable_mask) as support:
                if (support.crs, support.transform, support.shape) != (
                    reader.crs,
                    reader.transform,
                    reader.shape,
                ):
                    raise ValueError("spectral indices and usable mask must use the same grid")
                usable = support.read(1, masked=True)
                valid &= ~np.ma.getmaskarray(usable) & (np.asarray(usable) == 1)
        elif require_usable_support and reader.tags().get("quality_mask_applied") != "true":
            raise ValueError("Sentinel quality support is unavailable; retain indices as context")
        valid_pixels = int(np.count_nonzero(valid))
        if not valid_pixels:
            return empty_result(
                0,
                "No jointly valid pixels remain after source validity and explicit quality screening.",
            )
        thresholds = tuple(
            float(
                np.percentile(
                    np.asarray(data[index][valid], dtype="float64"), percentile, method="linear"
                )
            )
            for index in range(len(indexes))
        )
        votes = np.zeros(valid.shape, dtype="uint8")
        for index, threshold in enumerate(thresholds):
            values = np.asarray(data[index])
            if np.ptp(values[valid]) > 0:
                tail = values > threshold
                if threshold == np.max(values[valid]):
                    tail = values == threshold
                votes += (tail & valid).astype("uint8")
        candidate = valid & (votes >= minimum_indices)
        geometries = [
            shape(geometry)
            for geometry, value in features.shapes(
                candidate.astype("uint8"), mask=candidate, transform=reader.transform
            )
            if value == 1
        ]
        source_crs = reader.crs

    if not geometries:
        return empty_result(
            valid_pixels,
            "No pixels have the required number of spectral high-tail contrast votes.",
            thresholds,
        )
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "candidate_basis": ["multi-index high-tail spectral contrast"] * len(geometries),
            "source_file": [path.name] * len(geometries),
            "spectral_indices": [";".join(band_names)] * len(geometries),
            "spectral_percentile": [percentile] * len(geometries),
            "spectral_indices_min": [minimum_indices] * len(geometries),
            "threshold_values": [
                ";".join(
                    f"{name}={threshold:.8g}"
                    for name, threshold in zip(band_names, thresholds, strict=True)
                )
            ]
            * len(geometries),
        },
        geometry=geometries,
        crs=source_crs,
    )
    if frame.crs is None or frame.crs.to_epsg() != target_epsg:
        frame = frame.to_crs(epsg=target_epsg)
    result = frame[frame.geometry.area >= min_area_m2].reset_index(drop=True)
    result.attrs["candidate_processing"] = processing_record(
        valid_pixels,
        "No candidate footprint meets the minimum area." if result.empty else None,
        thresholds,
    )
    return result


def _mean_within(
    path: Path, geometries: list, *, band: int = 1, all_touched: bool = False
) -> list[float | None]:
    """Mean raster value inside each geometry, or ``None`` where nothing valid falls inside."""

    import numpy as np
    import rasterio
    from rasterio.mask import mask as rio_mask

    values: list[float | None] = []
    with rasterio.open(path) as reader:
        for geometry in geometries:
            try:
                window, _transform = rio_mask(
                    reader, [geometry], crop=True, filled=False, all_touched=all_touched
                )
            except ValueError:
                # Geometry falls outside the raster: absence of overlap, not a failure.
                values.append(None)
                continue
            selected = window[band - 1]
            valid = np.ma.compressed(selected)
            if reader.nodata is not None:
                valid = valid[valid != reader.nodata]
            values.append(float(valid.mean()) if valid.size else None)
    return values


def stack_remote_sensing_anomalies(
    anomalies,
    *,
    evidence_rasters: tuple[EvidenceRaster, ...] = (),
    vectors: EvidenceLines | None = None,
    target_epsg: int,
    min_area_m2: float = MIN_ANOMALY_AREA_M2,
    spine_line: str = "aster-alteration",
):
    """Attach every co-located Phase 02 measurement to each alteration-support footprint.

    ``anomalies`` is a polygonised spectral-candidate layer. It is the geometric spine rather than
    a privileged line of evidence; ``spine_line`` records whether ASTER alteration support or a
    less specific Sentinel spectral-contrast draft supplied those footprints. Everything else is
    measured against them.

    Returns a GeoDataFrame in ``target_epsg``. ``evidence_lines`` lists which independent lines are
    present on each anomaly, semicolon-separated; ``evidence_line_count`` counts them. Neither is a
    score - two lines agreeing on a shadowed slope is weaker than one line on clean exposure, and
    resolving that is Phase 04's job.
    """

    import geopandas as gpd
    import pandas as pd

    frame = anomalies.copy()
    if frame.crs is None:
        raise ValueError("anomaly polygons must declare a CRS")
    if frame.crs.to_epsg() != target_epsg:
        frame = frame.to_crs(epsg=target_epsg)
    frame = frame[frame.geometry.notna() & ~frame.geometry.is_empty]
    frame = frame[frame.geometry.area >= min_area_m2].reset_index(drop=True)
    if frame.empty:
        empty = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {column: [] for column in _COLUMNS if column != "geometry"},
            geometry=[],
            crs=f"EPSG:{target_epsg}",
        )
        for column in _TRAILING:
            empty[column] = []
        return empty

    geometries = list(frame.geometry)
    lines_present: list[set[str]] = [{spine_line} for _ in geometries]

    out = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "anomaly_id": [f"RS-ANOM-{index:05d}" for index in range(1, len(geometries) + 1)],
            "area_m2": [round(float(geometry.area), 1) for geometry in geometries],
        },
        geometry=geometries,
        crs=f"EPSG:{target_epsg}",
    )
    preserved = [
        column
        for column in frame.columns
        if column not in {*_COLUMNS, *_TRAILING, frame.geometry.name}
    ]
    for column in preserved:
        out[column] = frame[column].to_numpy()

    # Retain the old field for readers of earlier packages. No current product records how many
    # indices agreed on a footprint, so it stays empty rather than being invented.
    out["aster_indices_agreeing"] = pd.array([None] * len(geometries), dtype="Int64")

    for raster in evidence_rasters:
        means = _mean_within(raster.path, geometries, band=raster.band)
        out[raster.column] = [None if value is None else round(value, 5) for value in means]
        if raster.line is not None:
            for index, value in enumerate(means):
                if value is not None:
                    lines_present[index].add(raster.line)

    vectors = vectors or EvidenceLines()
    out["lineaments_crossing"] = _count_crossing(vectors.lineaments, geometries, target_epsg)
    for index, count in enumerate(out["lineaments_crossing"]):
        if count:
            lines_present[index].add("structure")

    out["evidence_lines"] = [";".join(sorted(entry)) for entry in lines_present]
    out["evidence_line_count"] = [len(entry) for entry in lines_present]
    out["validation_status"] = VALIDATION_STATUS
    out["limitation"] = LIMITATION
    out["reviewer"] = ""
    out["review_date"] = ""
    measured = [column for column in _COLUMNS if column != "geometry"]
    extra = [column for column in out.columns if column not in {*measured, *_TRAILING, "geometry"}]
    return out[[*measured, *extra, *_TRAILING, "geometry"]].set_geometry("geometry")


_COLUMNS = (
    "anomaly_id",
    "area_m2",
    "aster_indices_agreeing",
    "lineaments_crossing",
    "evidence_lines",
    "evidence_line_count",
    "geometry",
)

_TRAILING = ("validation_status", "limitation", "reviewer", "review_date")


def _count_crossing(lines, geometries: list, target_epsg: int) -> list[int]:
    if lines is None or len(lines) == 0:
        return [0] * len(geometries)
    if lines.crs is not None and lines.crs.to_epsg() != target_epsg:
        lines = lines.to_crs(epsg=target_epsg)
    index = lines.sindex
    counts = []
    for geometry in geometries:
        candidates = lines.iloc[list(index.query(geometry, predicate="intersects"))]
        counts.append(int(len(candidates)))
    return counts


def _overlap_fraction(polygons, geometries: list, target_epsg: int) -> list[float]:
    if polygons is None or len(polygons) == 0:
        return [0.0] * len(geometries)
    if polygons.crs is not None and polygons.crs.to_epsg() != target_epsg:
        polygons = polygons.to_crs(epsg=target_epsg)
    index = polygons.sindex
    fractions = []
    for geometry in geometries:
        area = geometry.area
        if area <= 0:
            fractions.append(0.0)
            continue
        candidates = polygons.iloc[list(index.query(geometry, predicate="intersects"))]
        if candidates.empty:
            fractions.append(0.0)
            continue
        overlap = candidates.geometry.intersection(geometry).area.sum()
        fractions.append(round(min(float(overlap) / float(area), 1.0), 4))
    return fractions


@dataclass(frozen=True)
class RemoteSensingAnomalyAssembly:
    frame: Any
    acquisitions: list[dict[str, object]]
    failures: list[str]
    failed_sources: tuple[Path, ...] = ()


def assemble_remote_sensing_anomalies(
    root: Path,
    *,
    target_epsg: int,
    aster_polygons: tuple[Path, ...] = (),
    aster_bindings: Mapping[Path, aster_support.AsterSupportResult] | None = None,
    campaign_bindings: Mapping[Path, geological_campaign.GeologicalCampaignResult] | None = None,
    received_polygons: tuple[Path, ...] = (),
    outputs: tuple[Path, ...] = (),
    sentinel_masks: Mapping[Path, Path] | None = None,
    sentinel_scenes: Mapping[Path, sentinel.SentinelSceneProducts] | None = None,
    evidence_rasters: tuple[EvidenceRaster, ...] = (),
    vectors: EvidenceLines | None = None,
) -> RemoteSensingAnomalyAssembly:
    """Reconcile acquisitions while retaining their own measurements and source authority."""
    import json

    import geopandas as gpd
    import pandas as pd
    import rasterio

    from mining_pipeline.core.datasets.run_artifacts import sha256_file
    from mining_pipeline.core.spatial import vector_io

    frames = []
    acquisitions: list[dict[str, object]] = []
    failures: list[str] = []
    failed_sources: list[Path] = []
    shared_rasters = evidence_rasters
    sentinel_masks = sentinel_masks or {}
    sentinel_scenes = sentinel_scenes or {}
    aster_bindings = aster_bindings or {}
    campaign_bindings = campaign_bindings or {}

    def stack_source(
        anomalies,
        source,
        spine_line,
        *,
        scene=None,
        scene_record=None,
        aster_result=None,
        campaign_result=None,
    ):
        anomalies = anomalies.copy()
        relative = source.relative_to(root).as_posix() if source is not None else ""
        identity: dict[str, object] = {"source_product": relative}
        if source is not None and source.is_file():
            identity["source_product_sha256"] = sha256_file(source)
        anomalies["source_product"] = relative
        anomalies["evidence_family"] = "remote_sensing"
        anomalies["spectral_acquisition_qualification"] = (
            "Spectral measurements are source-specific; separate acquisition rows do not "
            "supply independent evidence families. No cross-acquisition means are assigned."
        )
        rasters = list(shared_rasters)
        if spine_line == "sentinel-spectral-contrast":
            rasters.extend(
                EvidenceRaster(column, source, band=band)
                for band, column in enumerate(
                    ("sentinel_b11_b12_mean", "sentinel_b08_b11_mean", "sentinel_b04_b03_mean"),
                    1,
                )
            )
            if source.is_file():
                with rasterio.open(source) as reader:
                    anomalies["source_grid_resolution_m"] = max(reader.res)
                    anomalies["source_native_sensor_resolution_m"] = reader.tags().get(
                        "native_sensor_resolution_m", "unrecorded"
                    )
                    identity.update(
                        grid_resolution_m=list(reader.res),
                        native_sensor_resolution_m=reader.tags().get(
                            "native_sensor_resolution_m", "unrecorded"
                        ),
                        processing_crs=reader.crs.to_string() if reader.crs else None,
                    )
            mask = sentinel_masks.get(source)
            anomalies["source_usable_mask"] = (
                mask.relative_to(root).as_posix() if mask is not None else ""
            )
            identity["source_usable_mask"] = (
                mask.relative_to(root).as_posix() if mask is not None else None
            )
            if mask is not None and mask.is_file():
                identity["source_usable_mask_sha256"] = sha256_file(mask)
            if scene is not None:
                anomalies["source_identity_status"] = "verified_native_processing_record"
                anomalies["source_sha256"] = scene.source_sha256
                anomalies["source_metadata_member"] = scene.metadata_member
                anomalies["source_processing_record"] = scene.record_path.relative_to(
                    root
                ).as_posix()
                anomalies["source_band_members_json"] = json.dumps(
                    scene.band_members, sort_keys=True
                )
                identity.update(
                    source_identity_status="verified_native_processing_record",
                    source_sha256=scene.source_sha256,
                    metadata_member=scene.metadata_member,
                    source_processing_record=scene.record_path.relative_to(root).as_posix(),
                    source_band_members=scene.band_members,
                    source_processing_record_sha256=scene.record_sha256,
                )
                if scene_record is not None:
                    spectral_product = next(
                        output
                        for output in scene_record.outputs
                        if output.product == "LithologyIndex_B11B12_B08B11_B04B03"
                    )
                    effective_support = max(
                        spectral_product.scientific_contract.spatial.native_resolution[:2]
                    )
                    anomalies["source_effective_support_resolution_m"] = effective_support
                    anomalies["source_acquisition_time"] = scene_record.acquisition_time
                    anomalies["source_product_id"] = scene_record.source_product_id
                    identity.update(
                        acquisition_time=scene_record.acquisition_time,
                        source_product_id=scene_record.source_product_id,
                        spacecraft_name=scene_record.spacecraft_name,
                        processing_baseline=scene_record.processing_baseline,
                        effective_support_resolution_m=effective_support,
                    )
                for column, product in (
                    ("sentinel_clay_index_mean", "ClaySWIRIndex_B11B12"),
                    ("sentinel_ferric_index_mean", "FerricIndex_B11B08"),
                ):
                    if (path := scene.products.get(product)) is not None:
                        # Ratios from the same observation belong to the spine's single family.
                        rasters.append(EvidenceRaster(column, path))
        elif aster_result is not None:
            metadata = aster_result.metadata
            record = aster_result.record_path
            anomalies["source_identity_status"] = "verified_native_processing_record"
            anomalies["source_sha256"] = metadata["dependencies"]["source_sha256"]
            anomalies["source_acquisition_date"] = metadata["scene"]["acquisition_date"]
            anomalies["source_processing_record"] = record.relative_to(root).as_posix()
            identity.update(
                source_sha256=metadata["dependencies"]["source_sha256"],
                acquisition_date=metadata["scene"]["acquisition_date"],
                source_processing_record=record.relative_to(root).as_posix(),
                source_identity_status="verified_native_processing_record",
                source_processing_generation_sha256=metadata["generation_sha256"],
            )
        elif campaign_result is not None:
            anomalies["source_identity_status"] = "verified_spectral_campaign"
            anomalies["source_acquisition_ids_json"] = json.dumps(campaign_result.acquisition_ids)
            anomalies["source_processing_record"] = campaign_result.record_path.relative_to(
                root
            ).as_posix()
            identity.update(
                source_identity_status="verified_spectral_campaign",
                acquisition_ids=list(campaign_result.acquisition_ids),
                source_manifest_sha256=campaign_result.source_manifest_sha256,
                source_processing_record=campaign_result.record_path.relative_to(root).as_posix(),
            )
        stacked = stack_remote_sensing_anomalies(
            anomalies,
            evidence_rasters=tuple(rasters),
            vectors=vectors,
            target_epsg=target_epsg,
            spine_line=spine_line,
        )
        if scene is not None:
            scene.verify(source, sentinel_masks.get(source), root)
        if aster_result is not None:
            aster_support.verify_result(aster_result)
        if campaign_result is not None:
            geological_campaign.verify_result(campaign_result)
        processing = anomalies.attrs.get("candidate_processing")
        thresholds = processing.get("threshold_values") if processing is not None else None
        threshold_values = (
            [";".join(f"{name}={value:.8g}" for name, value in thresholds.items())]
            if thresholds is not None
            else sorted(set(anomalies.get("threshold_values", [])))
        )
        frames.append(stacked)
        acquisitions.append(
            {
                **identity,
                "spine": spine_line,
                "status": "candidates" if len(stacked) else "empty_valid_result",
                "candidate_count": len(stacked),
                "threshold_values": threshold_values,
                "processing": processing,
            }
        )

    for source in dict.fromkeys(aster_polygons):
        try:
            aster_result = aster_bindings.get(source)
            campaign_result = campaign_bindings.get(source)
            if aster_result is None and campaign_result is None:
                raise ValueError(
                    "ASTER analytical evidence requires a current source-bound spectral contract; regenerate the legacy product"
                )
            if aster_result is not None and campaign_result is not None:
                raise ValueError("ASTER polygon has competing source contracts")
            if aster_result is not None:
                aster_support.verify_result(aster_result)
                if aster_result.polygon_file != source:
                    raise ValueError("ASTER polygon differs from its captured native source")
            if campaign_result is not None:
                geological_campaign.verify_result(campaign_result)
                if campaign_result.polygon_file != source:
                    raise ValueError("ASTER polygon differs from its captured spectral campaign")
            anomalies = vector_io.read_layer(source, "aster_high_alteration_support")
            stack_source(
                anomalies,
                source,
                "aster-alteration",
                aster_result=aster_result,
                campaign_result=campaign_result,
            )
        except Exception as exc:  # noqa: BLE001 - continue independently resolved acquisitions
            failures.append(f"{source.name}: {type(exc).__name__}: {str(exc)[:120]}")
            failed_sources.append(source)
    if received_polygons:
        anomalies = received_alteration_candidates(received_polygons, target_epsg=target_epsg)
        anomalies["source_products_json"] = json.dumps(
            [path.relative_to(root).as_posix() for path in received_polygons]
        )
        source = received_polygons[0] if len(received_polygons) == 1 else None
        stack_source(anomalies, source, "received-alteration-mapping")
    sources = list(sentinel_masks)
    sources.extend(
        path
        for path in dict.fromkeys(outputs)
        if path not in sentinel_masks and path.suffix == ".tif" and "lith" in path.name.casefold()
    )
    for source in sources:
        try:
            scene = sentinel_scenes.get(source)
            if scene is None:
                raise ValueError(
                    "Sentinel analytical evidence requires a current source-bound spectral contract; received rasters remain context"
                )
            scene_record = scene.verify(source, sentinel_masks.get(source), root)
            spectral_product = next(
                output
                for output in scene_record.outputs
                if output.product == "LithologyIndex_B11B12_B08B11_B04B03"
            )
            effective_support = max(
                spectral_product.scientific_contract.spatial.native_resolution[:2]
            )
            anomalies = spectral_contrast_candidates(
                source,
                target_epsg=target_epsg,
                band_names=("B11/B12", "B08/B11", "B04/B03"),
                usable_mask=sentinel_masks.get(source),
                require_usable_support=True,
                effective_support_m=effective_support,
            )
            stack_source(
                anomalies,
                source,
                "sentinel-spectral-contrast",
                scene=scene,
                scene_record=scene_record,
            )
        except Exception as exc:  # noqa: BLE001 - unsupported context cannot hide another scene
            failures.append(f"{source.name}: {type(exc).__name__}: {str(exc)[:120]}")
            failed_sources.append(source)
    if not frames:
        return RemoteSensingAnomalyAssembly(None, acquisitions, failures, tuple(failed_sources))
    nonempty = [frame for frame in frames if len(frame)]
    stacked = (
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            pd.concat(nonempty, ignore_index=True),
            geometry="geometry",
            crs=target_epsg,
        )
        if nonempty
        else frames[0]
    )
    stacked["anomaly_id"] = [f"RS-ANOM-{i:05d}" for i in range(1, len(stacked) + 1)]
    return RemoteSensingAnomalyAssembly(stacked, acquisitions, failures, tuple(failed_sources))


def received_alteration_candidates(paths: tuple[Path, ...], *, target_epsg: int):
    """Merge contiguous received alteration polygons into reviewable footprints."""

    import geopandas as gpd
    import pandas as pd

    from mining_pipeline.core.spatial import vector_io

    frames = [vector_io.read_layer(path, "received_alteration") for path in paths]
    combined = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        pd.concat(frames, ignore_index=True),
        geometry="geometry",
        crs=frames[0].crs,
    )
    if combined.crs is None or combined.crs.to_epsg() != target_epsg:
        combined = combined.to_crs(epsg=target_epsg)
    dissolved = combined[["alteration_type", "geometry"]].dissolve(
        by="alteration_type", as_index=False
    )
    dissolved = dissolved.explode(index_parts=False).reset_index(drop=True)
    dissolved["candidate_basis"] = "received digitised alteration polygon"
    dissolved["source_file"] = dissolved["alteration_type"].map(
        {
            str(frame["alteration_type"].iloc[0]): str(frame["source_file"].iloc[0])
            for frame in frames
            if len(frame)
        }
    )
    return dissolved
