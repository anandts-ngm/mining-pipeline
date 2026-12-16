"""Surface-composition domains and attributed geological reconnaissance from ASTER."""

from __future__ import annotations

import json
import math
import warnings
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import pandas as pd
import rasterio
from pyproj import CRS
from rasterio.features import geometry_mask, rasterize, shapes
from scipy.ndimage import binary_erosion, label, maximum_filter, median_filter, uniform_filter
from shapely import force_2d
from shapely.geometry import LineString, shape

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.scientific_contract import (
    ScientificDatasetContract,
    ScientificPrerequisiteError,
)
from mining_pipeline.core.geology.geology_inputs import read_observations, stratigraphic_context
from mining_pipeline.core.geology.geology_legend import (
    ALTERATION,
    LITHOLOGY,
    MINERALIZATION,
    MINERALIZATION_FIELD_TRACES,
    MINERALIZATION_SUPPLIED_TRACES,
)
from mining_pipeline.core.lineaments import _drop_small_blobs, _skeleton_polylines
from mining_pipeline.core.remote_sensing.aster_spectral import resample
from mining_pipeline.core.remote_sensing.spectral_contract import require_spectral_processing
from mining_pipeline.core.spatial.raster_writers import write_cog, write_index_raster
from mining_pipeline.core.spatial.vector_io import read_layer_as_written, to_target_crs


def relative_high(values, percentile):
    finite = values[np.isfinite(values)]
    if not finite.size:
        raise ValueError("no screened ASTER pixels for geological classification")
    threshold = float(np.percentile(finite, percentile))
    return np.isfinite(values) & (values > threshold), threshold


def response_classes(responses, valid):
    """Exclusive classes: mixed wins over a single response; invalid remains nodata."""
    stack = np.stack(responses)
    count = stack.sum(axis=0)
    result = np.where(count > 1, 4, np.where(count == 1, stack.argmax(axis=0) + 1, 0))
    return np.where(valid, result, 255).astype("uint8")


#: A classified cell before and after the mapping-area filter. The class grids give 0 both to a
#: cell with no high response and to a high response whose connected patch is smaller than the
#: mapping area; this grid keeps the two apart.
RESPONSE_STATE = {
    0: ("No high response", "#eeeade"),
    1: ("Mapped high response", "#bd3b59"),
    2: ("High response below the mapping area", "#ed9b45"),
}

#: The traces within the structural proximity of a thermal cell, by origin. An edge traced in
#: the same ASTER scene comes from the same readings as the responses beside it, so it places
#: them but does not corroborate them; a supplied trace keeps the provenance its map records.
TRACE_CONTEXT = {
    0: ("No trace within the proximity", "#eeeade"),
    1: ("Only an edge traced in this ASTER scene", "#9ecae1"),
    2: ("Only a supplied mapped trace", "#3182bd"),
    3: ("A supplied mapped trace and an edge traced in this scene", "#08519c"),
}


def response_state(classes, generalized):
    """:data:`RESPONSE_STATE` of each cell, from its class before and after
    :func:`generalize_classes`; 255 where the class grid holds no observation."""

    state = np.where(generalized != 0, 1, np.where(classes != 0, 2, 0))
    return np.where(classes == 255, 255, state).astype("uint8")


#: How a cell's median window treats a neighbour without a measured value (audit SAT-16):
#: ``filled``, the method of record, gives it the scene's median and mirrors the raster's edge;
#: ``masked`` takes the median of the measured neighbours only; ``complete`` maps a cell only
#: where its whole window is measured inside the raster; ``supported`` takes the median of the
#: measured neighbours where more than ``filter_measured_share`` of the window is measured, and
#: leaves the cell unmapped otherwise (:func:`window_median`).
FILTER_WINDOWS = ("filled", "masked", "complete", "supported")
#: Judgement: under ``supported`` a window is read where more than half its cells are measured,
#: so its median is the median of a majority of the window; no published source sets the share.
FILTER_MEASURED_SHARE = 0.5


def supported_minimum(size, share=FILTER_MEASURED_SHARE):
    """The fewest measured cells a ``size`` x ``size`` window needs under ``supported``: more
    than ``share`` of the window."""

    return math.floor(share * size * size) + 1


#: Which traces set the coincidence class "near a trace" (audit SAT-15): ``any``, the method of
#: record, an edge traced in the same ASTER scene or a supplied trace; ``supplied``, a supplied
#: trace only, since an edge traced from the readings the responses come from does not
#: corroborate them.
#: ``field`` (review of 16 December 2026, SAT-15): a supplied trace whose specification declares
#: it mapped on the ground only (:data:`TRACE_LINEAGES`), since a supplied map may itself be an
#: interpretation of imagery, perhaps of this scene.
NEAR_TRACE_ORIGINS = ("any", "supplied", "field")
#: What a supplied trace layer was drawn from, as its ``structures`` item declares it
#: (``lineage``): ``field``, mapped on the ground; ``imagery``, interpreted from imagery, this
#: scene's or another's; ``unknown`` where the item declares nothing.
TRACE_LINEAGES = ("field", "imagery", "unknown")


def window_median(values, size, rule="filled", share=FILTER_MEASURED_SHARE):
    """``values`` filtered by the median of each ``size`` x ``size`` window under ``rule``
    (:data:`FILTER_WINDOWS`). Where a window is measured throughout inside the raster the rules
    agree exactly: the median of its nine values. Elsewhere ``filled`` lets the scene's median
    and the mirrored edge stand in for the missing cells, ``masked`` reads the measured cells
    alone (a cell no window cell measures is NaN), ``complete`` gives NaN, and ``supported``
    reads the measured cells alone where more than ``share`` of the window holds them
    (:func:`supported_minimum`), else gives NaN."""

    if rule == "filled":
        return median_filter(np.where(np.isfinite(values), values, np.nanmedian(values)), size=size)
    if rule not in FILTER_WINDOWS:
        raise ValueError(f"unknown median window rule {rule!r}; one of {FILTER_WINDOWS}")
    half = size // 2
    padded = np.pad(values, half, constant_values=np.nan)
    windows = np.lib.stride_tricks.sliding_window_view(padded, (size, size))
    windows = windows.reshape(*values.shape, size * size)
    with warnings.catch_warnings():
        # A window holding no measured cell has no median; it is NaN, as intended.
        warnings.simplefilter("ignore", RuntimeWarning)
        median = np.nanmedian(windows, axis=-1).astype(values.dtype)
    if rule == "complete":
        return np.where(np.isfinite(windows).all(axis=-1), median, np.nan).astype(values.dtype)
    if rule == "supported":
        enough = np.isfinite(windows).sum(axis=-1) >= supported_minimum(size, share)
        return np.where(enough, median, np.nan).astype(values.dtype)
    return median


def _required(rule, size, share):
    """The measured cells of its ``size`` x ``size`` window, of every index filtered together
    (:func:`filter_support`), a cell needs to be classified under ``rule``: the whole window
    under ``complete``, more than ``share`` of it under ``supported``, none otherwise."""

    if rule == "complete":
        return size * size
    return supported_minimum(size, share) if rule == "supported" else 0


def _near(traces, distance, shape, transform):
    """The cells within ``distance`` of any of ``traces``."""

    if traces.empty:
        return np.zeros(shape, bool)
    return rasterize(
        [(geom.buffer(distance), 1) for geom in traces.geometry],
        out_shape=shape,
        transform=transform,
        fill=0,
        dtype="uint8",
    ).astype(bool)


def _settings(spec):
    """The percentiles, filter size, mapping area and the two method choices of a mapping
    specification, checked."""

    percentile = float(spec.get("response_percentile", 90))
    lith_percentile = float(spec.get("lithology_percentile", 75))
    window = int(spec.get("lithology_filter_cells", 3))
    minimum_area = float(spec.get("minimum_mapping_area_m2", 20000))
    if not 50 < percentile < 100 or not 50 < lith_percentile < 100 or window < 1 or window % 2 != 1:
        raise ValueError("invalid geological mapping percentile or odd median-filter size")
    if not np.isfinite(minimum_area) or minimum_area <= 0:
        raise ValueError("minimum geological mapping area must be positive and finite")
    rule = spec.get("filter_window", "filled")
    origin = spec.get("near_trace_origin", "any")
    if rule not in FILTER_WINDOWS or origin not in NEAR_TRACE_ORIGINS:
        raise ValueError(
            f"filter_window is one of {FILTER_WINDOWS} and near_trace_origin one of "
            f"{NEAR_TRACE_ORIGINS}, not {rule!r} and {origin!r}"
        )
    share = float(spec.get("filter_measured_share", FILTER_MEASURED_SHARE))
    if not 0 <= share < 1:
        raise ValueError("filter_measured_share must lie in [0, 1)")
    return percentile, lith_percentile, window, minimum_area, rule, origin, share


def _alternatives(rule, origin, share=FILTER_MEASURED_SHARE):
    """The method choices that differ from the method of record, with what each does; empty
    under the method of record."""

    found = {}
    if rule != "filled":
        found["filter_window"] = (
            f"{rule}: the median windows read only measured cells"
            + {
                "complete": ", and a cell is mapped only where its whole window is measured",
                "supported": f", and a cell is mapped only where more than {share:g} of its "
                "window is measured",
            }.get(rule, "")
            + " (audit SAT-16); not the method of record, a comparison the owner has not approved"
        )
    if origin == "field":
        found["near_trace_origin"] = (
            "field: only a supplied trace its specification declares mapped on the ground sets "
            "the coincidence class near a trace, not an edge traced in the same ASTER scene nor "
            "a supplied interpretation of imagery or of unknown lineage (review of 16 December "
            "2026, SAT-15); not the method of record, a comparison the owner has not approved"
        )
    elif origin != "any":
        found["near_trace_origin"] = (
            "supplied: only a supplied mapped trace sets the coincidence class near a trace, not "
            "an edge traced in the same ASTER scene (audit SAT-15); not the method of record, a "
            "comparison the owner has not approved"
        )
    return found


def filter_support(arrays, size):
    """For each cell, the cells of its ``size`` x ``size`` median window that hold a measured
    value of every array. The filter fills a window cell without one with the scene's median
    and mirrors the raster's edge, so neither counts as measured here."""

    counts = [
        uniform_filter(np.isfinite(a).astype("float64"), size=size, mode="constant", cval=0.0)
        for a in arrays
    ]
    return np.rint(np.min(counts, axis=0) * size * size)


def _support_summary(support, valid, high, size):
    window = size * size
    incomplete = valid & (support < window)
    return {
        "window_cells": window,
        "valid_cells": int(valid.sum()),
        "cells_with_incomplete_window": int(incomplete.sum()),
        "mean_filled_share": round(float(np.mean(1 - support[valid] / window)), 4)
        if valid.any()
        else None,
        "high_cells_with_incomplete_window": int((incomplete & high).sum()),
    }


def _state_summary(state):
    return {
        "mapped_high_cells": int((state == 1).sum()),
        "high_cells_below_mapping_area": int((state == 2).sum()),
        "no_high_response_cells": int((state == 0).sum()),
    }


def _count_raster(values, valid, profile, output, name, maximum):
    path = write_index_raster(
        np.where(valid, values, np.nan).astype("float32"),
        profile,
        output / f"{name}.tif",
        unit="cells",
        description=name.replace("_", " "),
    )
    return {
        "name": name.replace("_", " "),
        "path": str(path),
        "group": "ASTER geological mapping",
        "kind": "count",
        "units": "cells",
        "minimum": 0,
        "maximum": maximum,
        "pixel_m": abs(profile["transform"].a),
        "visible": False,
    }


def generalize_classes(classes, minimum_cells):
    result = classes.copy()
    for code in np.unique(classes):
        if code in (0, 255):
            continue
        components, _ = label(classes == code)
        sizes = np.bincount(components.ravel())
        result[(classes == code) & (sizes[components] < minimum_cells)] = 0
    return result


def domain_polygons(classes, profile, aoi, legend, prefix):
    records: list[dict[str, Any]] = []
    for geometry, code in shapes(
        classes.astype("int32"), mask=classes != 255, transform=profile["transform"]
    ):
        geom = shape(geometry).intersection(aoi)
        if geom.is_empty or geom.area == 0:
            continue
        records.append(
            {
                "class_id": int(code),
                "interpretation": legend[int(code)][0],
                "colour": legend[int(code)][1],
                "area_ha": geom.area / 10000,
                "geometry": geom,
            }
        )
    records.sort(key=lambda r: (-r["area_ha"], r["geometry"].centroid.x))
    for i, record in enumerate(records, 1):
        record.update(
            domain_id=f"{prefix}-{i:05d}",
            evidence_family="remote_sensing",
            age="Unknown",
            confidence="Spectral hypothesis; field correlation required",
        )
    # Named columns keep a frame with no domain (a scene with no valid cell for the classes) a
    # layer of its own kind.
    columns = [
        "class_id",
        "interpretation",
        "colour",
        "area_ha",
        "geometry",
        "domain_id",
        "evidence_family",
        "age",
        "confidence",
    ]
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        pd.DataFrame(records, columns=columns), geometry="geometry", crs=profile["crs"]
    )


#: The column of a supplied geological trace that says what it is (``FAULT``, ``ORE_VEIN`` for a
#: quartz vein or stockwork), which the drill package's structure sheet reads.
TRACE_CLASS_COLUMN = "STD_CLASS"


def _classified_traces(frame, item: dict[str, Any], path: Path):
    """A supplied trace layer with its ``STD_CLASS``: the layer's own column, or the class the
    specification declares for the whole layer (``std_class``) where the map's legend names its
    traces in its own words. A layer with neither, or with both, is refused."""

    declared = item.get("std_class")
    named = f"{path.name} layer {item.get('layer')!r}"
    if TRACE_CLASS_COLUMN in frame.columns:
        if declared is not None:
            raise ValueError(
                f"{named} carries its own {TRACE_CLASS_COLUMN}, so it declares no std_class"
            )
        return frame
    if not isinstance(declared, str) or not declared.strip():
        raise ValueError(
            f"{named} carries no {TRACE_CLASS_COLUMN}; declare the std_class of its traces "
            "(FAULT, or ORE_VEIN for a quartz vein or stockwork)"
        )
    return frame.assign(**{TRACE_CLASS_COLUMN: declared.strip()})


def spectral_structures(arrays, profile, valid, *, minimum_length_m=300.0):
    """Trace multi-band tonal edges; band agreement does not establish a geological fault."""
    from skimage.feature import canny
    from skimage.morphology import skeletonize

    safe = binary_erosion(valid, iterations=4)
    support = np.zeros(valid.shape, dtype="uint8")
    for array in arrays:
        low, high = np.percentile(array[valid], [2, 98])
        if high <= low:
            continue
        norm = np.clip(np.nan_to_num((array - low) / (high - low)), 0, 1)
        edges = canny(norm, sigma=1.5, low_threshold=0.08, high_threshold=0.18, mask=safe)
        support += maximum_filter(edges, size=3).astype("uint8")
    skeleton = skeletonize(_drop_small_blobs((support >= 2) & safe, 12))
    records = []
    for chain in _skeleton_polylines(skeleton):
        line = LineString([profile["transform"] * (c + 0.5, r + 0.5) for r, c in chain]).simplify(
            15
        )
        if line.length < minimum_length_m:
            continue
        start, end = np.array(line.coords[0]), np.array(line.coords[-1])
        dx, dy = end - start
        rows, cols = np.array(chain).T
        records.append(
            {
                "geometry": line,
                "length_m": line.length,
                "grid_azimuth_deg": float(np.degrees(np.arctan2(dx, dy)) % 180),
                "band_support": int(np.median(support[rows, cols])),
                "source_kind": "ASTER spectral edge",
                "interpretation": "Possible contact, fracture, drainage or cultural edge; not a confirmed fault",
                "dip_deg": None,
            }
        )
    for i, record in enumerate(records, 1):
        record["trace_id"] = f"AST-STR-{i:04d}"
    return gpd.GeoDataFrame(
        pd.DataFrame(
            records,
            columns=[
                "trace_id",
                "source_kind",
                "interpretation",
                "length_m",
                "grid_azimuth_deg",
                "band_support",
                "dip_deg",
                "geometry",
            ],
        ),
        geometry="geometry",
        crs=profile["crs"],
    )  # ty: ignore[no-matching-overload]


def class_raster(classes, profile, output, name, legend):
    path = write_index_raster(classes, profile, output / f"{name}_Classes.tif")
    lut = np.zeros((256, 3), dtype="uint8")
    for code, (_, colour) in legend.items():
        lut[code] = [int(colour[i : i + 2], 16) for i in (1, 3, 5)]
    rgb = lut[classes].transpose(2, 0, 1)
    temporary = output / f"_{name}.tif"
    destination = output / f"{name}.tif"
    with rasterio.open(
        temporary,
        "w",
        driver="GTiff",
        height=classes.shape[0],
        width=classes.shape[1],
        count=3,
        dtype="uint8",
        crs=profile["crs"],
        transform=profile["transform"],
        nodata=0,
    ) as ds:
        ds.write(rgb)
    write_cog(temporary, destination, compress="DEFLATE")
    temporary.unlink()
    return {
        "name": name.replace("_", " "),
        "path": str(destination),
        "class_path": str(path),
        "group": "ASTER geological mapping",
        "kind": "rgb",
        "units": "categorical interpretation",
        "minimum": 0,
        "maximum": 255,
        "pixel_m": abs(profile["transform"].a),
        "legend": {str(k): {"label": v[0], "colour": v[1]} for k, v in legend.items()},
        "visible": False,
    }


def attribute_ground_evidence(domains, observations, samples, structures):
    """Count the field observations, anomalous samples and traces each domain meets. Where the
    traces record their ``trace_origin``, the edges traced in the same ASTER scene and the
    supplied traces are also counted apart, since only the second can come from other readings."""

    domains = domains.copy()
    for frame, count_column, attributes in [
        (
            observations,
            "field_observations",
            {"rock_type": "observed_rocks", "observation_id": "field_ids"},
        ),
        (samples, "metal_anomaly_samples", {"sample_id": "assay_ids"}),
        (structures, "structure_traces", {}),
        *(
            (structures[structures["trace_origin"] == origin], f"{origin}_traces", {})
            for origin in ("same_scene_edge", "supplied")
            if "trace_origin" in structures
        ),
    ]:
        domains[count_column] = 0
        for column in attributes.values():
            domains[column] = ""
        if frame.empty:
            continue
        domain_positions, source_positions = frame.sindex.query(
            domains.geometry, predicate="intersects"
        )
        domains[count_column] = np.bincount(domain_positions, minlength=len(domains))
        for source, destination in attributes.items():
            if source not in frame:
                continue
            joined = pd.DataFrame(
                {
                    "domain": domain_positions,
                    "value": frame.iloc[source_positions][source].to_numpy(),
                }
            ).dropna()
            grouped = joined.groupby("domain").value.agg(
                lambda values: "; ".join(sorted(set(values.astype(str))))
            )
            domains[destination] = [grouped.get(i, "") for i in range(len(domains))]
    return domains


def _read_canonical(name, item, path, epsg, native_grids, target=None):
    """One ASTER product of the mapping, by its stem ``name``, read only once its scientific
    contract (``item``'s), its payload hash and its CRS check out, on its own grid or resampled
    to ``target``'s. The products of one telescope read on their own grid must share it
    (``native_grids``, by region, filled as they are read)."""
    if "scientific_contract" not in item:
        raise ScientificPrerequisiteError(
            "Geological mapping requires current canonical spectral products; regenerate legacy untyped rasters"
        )
    contract = ScientificDatasetContract.model_validate_json(
        json.dumps(item["scientific_contract"])
    )
    if contract.fingerprint() != item.get("scientific_contract_sha256"):
        raise ValueError("Geological mapping spectral contract changed")
    quantity = (
        "surface_reflectance"
        if name.endswith("Surface_Reflectance")
        else "toa_reflectance"
        if name.endswith("TOA_Reflectance")
        else "spectral_index"
    )
    region = (
        "TIR"
        if name.startswith("TIR_")
        else "SWIR"
        if name.startswith("SWIR_") or name.startswith(("ASTER_B4_", "ASTER_B6_"))
        else "VNIR"
    )
    require_spectral_processing(
        contract,
        output_quantities=(quantity,),
        regions=(region,),
        input_quantities=("at_sensor_radiance",)
        if region == "TIR"
        else ("toa_reflectance", "surface_reflectance"),
        screened=True,
    )
    digest = sha256_file(path)
    if not any(
        asset.path == path.name and asset.sha256 == digest for asset in contract.provenance.payloads
    ):
        raise ValueError("Geological mapping raster differs from its canonical payload")
    with rasterio.open(path) as ds:
        if (
            ds.crs is None
            or CRS(ds.crs) != CRS.from_user_input(contract.spatial.processing_crs)
            or CRS(ds.crs) != CRS.from_epsg(epsg)
        ):
            raise ValueError(
                "Geological mapping raster CRS differs from the canonical processing CRS"
            )
        if target is None:
            grid = (ds.crs, ds.transform, ds.width, ds.height)
            if native_grids.setdefault(region, grid) != grid:
                raise ValueError("Geological mapping native telescope products must share a grid")
        values, profile = ds.read(1, masked=True).astype("float32").filled(np.nan), ds.profile
    if sha256_file(path) != digest:
        raise ValueError("Geological mapping canonical raster changed while reading")
    return (resample(values, profile, target), target) if target else (values, profile)


def _supplied_traces(items, aoi, epsg, resolve, fingerprint):
    """The geological traces the specification supplies (its ``structures``), each layer
    fingerprinted, classified, flattened to 2-D and clipped to the area, with the file it came
    from and what it is; an empty frame where it supplies none."""

    supplied = []
    for item in items:
        path = resolve(item["path"])
        fingerprint(path, "supplied mapped geological traces")
        frame = to_target_crs(read_layer_as_written(path, item.get("layer")), epsg)
        if frame.empty:
            raise ValueError(f"configured geological trace layer is empty: {path}")
        frame = _classified_traces(frame, item, path)
        frame.geometry = frame.geometry.map(force_2d)
        frame = frame[frame.intersects(aoi)].copy()
        frame.geometry = frame.geometry.intersection(aoi)
        frame["source_kind"] = item.get("description", "Supplied geological trace")
        frame["source_file"] = path.name
        lineage = item.get("lineage", "unknown")
        if lineage not in TRACE_LINEAGES:
            raise ValueError(
                f"the lineage of supplied traces {path.name} is one of {TRACE_LINEAGES}, "
                f"not {lineage!r}"
            )
        frame["trace_lineage"] = lineage
        supplied.append(frame)
    if supplied:
        return gpd.GeoDataFrame(pd.concat(supplied, ignore_index=True), crs=epsg)  # ty: ignore[no-matching-overload]
    return gpd.GeoDataFrame(pd.DataFrame({"geometry": []}), geometry="geometry", crs=epsg)  # ty: ignore[no-matching-overload]


def build_mapping(rasters, output, *, aoi, epsg, spec, resolve, fingerprint, anomaly_samples=None):
    """General mapping from calibrated ASTER products and optional geological source records."""
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    paths = {Path(item["path"]).stem: Path(item["path"]) for item in rasters}
    declarations = {Path(item["path"]).stem: item for item in rasters}
    native_grids = {}

    def read(name, target=None):
        return _read_canonical(name, declarations[name], paths[name], epsg, native_grids, target)

    percentile, lith_percentile, window, minimum_area, rule, origin, share = _settings(spec)
    q, thermal = read("TIR_Quartz_Index")
    swir_available = "SWIR_AlOH_Proxy" in paths
    _, optical = read("SWIR_AlOH_Proxy" if swir_available else "VNIR_Ferric_Proxy")
    inside = geometry_mask([aoi], out_shape=q.shape, transform=thermal["transform"], invert=True)
    tir = [read(name)[0] for name in ("TIR_Quartz_Index", "TIR_Carbonate_Index", "TIR_Mafic_Index")]
    tir_observed = inside & np.isfinite(np.stack(tir)).all(axis=0)
    tir_support = filter_support(tir, window)
    valid = tir_observed & (tir_support >= _required(rule, window, share))
    # Do not turn a screened pixel into an interpreted domain through neighbourhood filtering.
    smoothed = [np.where(valid, window_median(a, window, rule, share), np.nan) for a in tir]
    classified = [relative_high(a, lith_percentile) for a in smoothed]
    lithology_responses = response_classes([pair[0] for pair in classified], valid)
    lithology = generalize_classes(
        lithology_responses,
        np.ceil(minimum_area / abs(thermal["transform"].a * thermal["transform"].e)),
    )
    names = [
        "VNIR_Ferric_Proxy",
        "SWIR_AlOH_Proxy",
        "SWIR_Argillic_Proxy",
        "SWIR_MgOH_Carbonate_Proxy",
    ]
    names = [name for name in names if name in paths]
    optical_arrays = [read(name, optical)[0] for name in names]
    optical_observed = np.isfinite(np.stack(optical_arrays)).all(axis=0)
    optical_observed &= geometry_mask(
        [aoi], out_shape=optical_observed.shape, transform=optical["transform"], invert=True
    )
    optical_support = filter_support(optical_arrays, 3)
    optical_valid = optical_observed & (optical_support >= _required(rule, 3, share))
    thresholds, responses = {}, []
    for name, a in zip(names, optical_arrays, strict=True):
        hit, threshold = relative_high(
            np.where(optical_valid, window_median(a, 3, rule, share), np.nan), percentile
        )
        responses.append(hit)
        thresholds[name] = threshold
    optical_groups = (
        [responses[0], responses[1] | responses[2], responses[3]]
        if swir_available
        else [responses[0], np.zeros_like(responses[0]), np.zeros_like(responses[0])]
    )
    alteration_responses = response_classes(optical_groups, optical_valid)
    alteration = generalize_classes(
        alteration_responses,
        np.ceil(minimum_area / abs(optical["transform"].a * optical["transform"].e)),
    )
    bands = [
        read(
            f"ASTER_B{b}_Surface_Reflectance"
            if f"ASTER_B{b}_Surface_Reflectance" in paths
            else f"ASTER_B{b}_TOA_Reflectance",
            optical,
        )[0]
        for b in (("1", "3N", "4", "6") if swir_available else ("1", "3N"))
    ]
    structure_valid = optical_observed & np.isfinite(np.stack(bands)).all(axis=0)
    structures = spectral_structures(
        bands,
        optical,
        structure_valid,
        minimum_length_m=spec.get("minimum_lineament_length_m", 300),
    )
    observations, observation_meta = read_observations(
        spec.get("observations", []), resolve=resolve, fingerprint=fingerprint, epsg=epsg, aoi=aoi
    )
    mapped = _supplied_traces(spec.get("structures", []), aoi, epsg, resolve, fingerprint)
    all_traces = gpd.GeoDataFrame(pd.concat([structures, mapped], ignore_index=True), crs=epsg)  # ty: ignore[no-matching-overload]
    # Optical anomalies occupy at least 25% of a thermal cell; require complete valid coverage.
    thermal_valid = valid & (resample(optical_valid.astype("float32"), optical, thermal) >= 0.999)
    thermal_groups = [
        resample((a & (alteration != 0) & optical_valid).astype("float32"), optical, thermal)
        >= 0.25
        for a in optical_groups
    ]
    thermal_alteration = response_classes(thermal_groups, thermal_valid)
    quartz_high, quartz_threshold = relative_high(np.where(valid, q, np.nan), percentile)
    coincident = (
        thermal_groups[0].astype(int) + (thermal_groups[1] | thermal_groups[2]) + quartz_high
    ) >= 2
    distance = float(spec.get("structural_proximity_m", 150))
    if not np.isfinite(distance) or distance <= 0:
        raise ValueError("structural proximity must be positive and finite")
    all_traces["trace_origin"] = ["same_scene_edge"] * len(structures) + ["supplied"] * len(mapped)
    near_edge, near_mapped = (
        _near(traces, distance, q.shape, thermal["transform"]) for traces in (structures, mapped)
    )
    field_mapped = (
        mapped[mapped["trace_lineage"] == "field"] if "trace_lineage" in mapped else mapped.iloc[:0]
    )
    near_trace = {
        "supplied": near_mapped,
        "field": _near(field_mapped, distance, q.shape, thermal["transform"]),
    }.get(origin, near_edge | near_mapped)
    coincidence_legend = {
        "supplied": MINERALIZATION_SUPPLIED_TRACES,
        "field": MINERALIZATION_FIELD_TRACES,
    }.get(origin, MINERALIZATION)
    trace_context = np.where(
        thermal_valid, near_edge.astype("uint8") + 2 * near_mapped.astype("uint8"), 255
    ).astype("uint8")
    coincidence_responses = np.where(
        thermal_valid, np.where(coincident, np.where(near_trace, 2, 1), 0), 255
    ).astype("uint8")
    mineralization = generalize_classes(
        coincidence_responses,
        np.ceil(minimum_area / abs(thermal["transform"].a * thermal["transform"].e)),
    )
    states = {
        "tir_domains": response_state(lithology_responses, lithology),
        "alteration": response_state(alteration_responses, alteration),
        "coincidence": response_state(coincidence_responses, mineralization),
    }
    lith = domain_polygons(lithology, thermal, aoi, LITHOLOGY, "TIR")
    alt = domain_polygons(alteration, optical, aoi, ALTERATION, "ALT")
    mins = domain_polygons(mineralization, thermal, aoi, coincidence_legend, "COIN")
    # Every valid surface cell remains in the unified layer, including unresolved composition.
    combined = (
        lithology.astype("int32") * 100 + thermal_alteration.astype("int32") * 10 + mineralization
    )
    combined[~thermal_valid] = 255
    combined_legend = {
        int(code): (
            f"{LITHOLOGY[int(code) // 100][0]} | {ALTERATION[int(code) // 10 % 10][0]} | {coincidence_legend[int(code) % 10][0]}",
            LITHOLOGY[int(code) // 100][1],
        )
        for code in np.unique(combined[combined != 255])
    }
    unified = domain_polygons(combined, thermal, aoi, combined_legend, "GEO")
    unified["tir_domain_id"] = unified.class_id // 100
    unified["alteration_id"] = unified.class_id // 10 % 10
    unified["coincidence_id"] = unified.class_id % 10
    if anomaly_samples is None:
        anomaly_samples = gpd.GeoDataFrame(
            pd.DataFrame({"geometry": []}), geometry="geometry", crs=epsg
        )  # ty: ignore[no-matching-overload]
    lith = attribute_ground_evidence(lith, observations, anomaly_samples, all_traces)
    mins = attribute_ground_evidence(mins, observations, anomaly_samples, all_traces)
    unified = attribute_ground_evidence(unified, observations, anomaly_samples, all_traces)
    products = [
        class_raster(a, p, output, name, legend)
        for a, p, name, legend in [
            (lithology, thermal, "ASTER_TIR_Index_Domains", LITHOLOGY),
            (alteration, optical, "ASTER_Alteration_Groups", ALTERATION),
            (mineralization, thermal, "ASTER_Spectral_Coincidence", coincidence_legend),
            (
                states["tir_domains"],
                thermal,
                "ASTER_TIR_Index_Domains_Response_State",
                RESPONSE_STATE,
            ),
            (
                states["alteration"],
                optical,
                "ASTER_Alteration_Groups_Response_State",
                RESPONSE_STATE,
            ),
            (
                states["coincidence"],
                thermal,
                "ASTER_Spectral_Coincidence_Response_State",
                RESPONSE_STATE,
            ),
            (trace_context, thermal, "ASTER_Trace_Context", TRACE_CONTEXT),
        ]
    ]
    products += [
        _count_raster(
            tir_support, tir_observed, thermal, output, "ASTER_TIR_Filter_Support", window**2
        ),
        _count_raster(
            optical_support, optical_observed, optical, output, "ASTER_Optical_Filter_Support", 9
        ),
    ]
    frames = {
        "aster_tir_domains": lith,
        "aster_alteration": alt[alt.class_id != 0].copy(),
        "aster_spectral_coincidence": mins[mins.class_id != 0].copy(),
        "aster_structure": structures,
        "geological_mapping": unified,
        "mapped_geological_trace": mapped,
        "field_geology_observation": observations,
    }
    metadata = {
        "method": "Relative spectral domains with separately attributed geological and analytical evidence",
        "available_optical_responses": names,
        "data_gaps": (
            []
            if swir_available
            else [
                "SWIR unavailable: hydroxyl and MgOH/carbonate alteration responses were not evaluated"
            ]
        )
        + (
            []
            if thermal_valid.any()
            else [
                "No thermal cell holds valid TIR indices with valid optical indices over all of "
                "it, so the spectral coincidence and the unified map hold no ground; the TIR "
                "domains and the alteration groups are mapped each on its own."
            ]
        ),
        "epsg": epsg,
        "response_percentile": percentile,
        "lithology_percentile": lith_percentile,
        "lithology_thresholds": dict(
            zip(("quartz", "carbonate", "mafic"), [v[1] for v in classified], strict=True)
        ),
        "response_thresholds": dict(thresholds, TIR_Quartz_Index=quartz_threshold),
        "lithology_support_m": abs(thermal["transform"].a) * window,
        "minimum_mapping_area_m2": minimum_area,
        "unified_pixel_m": abs(thermal["transform"].a),
        "structural_proximity_m": distance,
        "near_trace_origin": origin,
        "filter_window": rule,
        **(
            {"method_alternatives": alternatives}
            if (alternatives := _alternatives(rule, origin, share))
            else {}
        ),
        "response_state": {name: _state_summary(state) for name, state in states.items()},
        "response_state_legend": {str(k): v[0] for k, v in RESPONSE_STATE.items()},
        "trace_context_cells": {
            "same_scene_edge_only": int((trace_context == 1).sum()),
            "supplied_only": int((trace_context == 2).sum()),
            "both": int((trace_context == 3).sum()),
        },
        "supplied_trace_lineage": {
            lineage: int((mapped.get("trace_lineage", pd.Series(dtype=str)) == lineage).sum())
            for lineage in TRACE_LINEAGES
        },
        "trace_context_basis": "An edge traced in the same ASTER scene comes from the same readings as the responses it lies beside, so it places them but does not corroborate them. A supplied trace keeps the provenance its map records, which may itself be an image interpretation.",
        "filter_support": {
            "tir": _support_summary(
                tir_support, tir_observed, lithology_responses % 255 > 0, window
            ),
            "optical": _support_summary(
                optical_support, optical_observed, alteration_responses % 255 > 0, 3
            ),
            "window_rule": rule,
            **({"measured_share_above": share} if rule == "supported" else {}),
            "basis": "Each count is of the cells in a cell's median window that hold a measured value of every index filtered together. The filter fills a window cell without one with the scene's median and mirrors the raster's edge, and the response thresholds are percentiles of the filtered values, so a cell with an incomplete window is less observed than its class suggests.",
        },
        "counts": {k: len(v) for k, v in frames.items()},
        "observations": observation_meta,
        "stratigraphy": stratigraphic_context(
            spec.get("stratigraphy", {}), resolve=resolve, fingerprint=fingerprint
        ),
        "notes": [
            f"Optical indices receive a 3 x 3 median filter before classification. Connected mapped classes smaller than {minimum_area:g} square metres are not drawn: the class grids give them 0, as they give a cell with no high response, and each class grid's response-state grid keeps them as high responses below the mapping area. Original detailed index rasters remain available; mapping thresholds are applied to the filtered indices.",
            f"TIR index domains say which of the quartz, carbonate and mafic radiance indices lies in the top {100 - lith_percentile:g} % of its own values in the area, not which rock is there: the indices are relative at-sensor responses affected by temperature, atmosphere, grain size and mixed pixels as well as composition.",
            f"TIR index domains use a {window} x {window} median filter at native TIR resolution. Alteration uses {abs(optical['transform'].a):g} m optical support; the unified map uses 90 m thermal support. No high response is not proof of absent alteration or mineralization.",
            "Spectral coincidence needs at least two of the ferric, hydroxyl-group and quartz responses together; it is not a mineralisation indicator. Trace proximity is context, not independent confirmation; ASTER cannot establish ore grade, sulphide content or economic mineralization.",
            "Spectral traces can be contacts, fractures, drainage, illumination or cultural edges. Band agreement is correlated evidence. Supplied vein traces and field structural measurements retain their separate provenance.",
            "Ground-observation and bedrock-anomaly counts are exact spatial intersections, with no invented matching radius. Field rock names are local observations, not a supervised classification or validation of whole spectral domains.",
            "Stratigraphy comes from attributed historical/source geology. No formation ages, thicknesses or stratigraphic contacts are inferred from ASTER. ASTER scene limitations remain applicable.",
        ],
        "references": [
            {
                "title": "USGS ASTER mineral-group mapping and validation",
                "url": "https://www.usgs.gov/maps/description-and-validation-automated-methodology-mapping-mineralogy-vegetation-and",
            },
            {
                "title": "Ninomiya et al. 2005: radiance-based lithologic indices",
                "url": "https://doi.org/10.1016/j.rse.2005.06.009",
            },
        ],
    }
    (output / "Geological_Mapping.json").write_text(
        json.dumps(metadata, indent=2, ensure_ascii=False, allow_nan=False), encoding="utf-8"
    )
    unified.drop(columns="geometry").to_csv(output / "Geological_Domains.csv", index=False)
    return products, frames, metadata
