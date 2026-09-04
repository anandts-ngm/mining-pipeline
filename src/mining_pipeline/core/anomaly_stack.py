"""Assemble Phase 02's separate remote-sensing evidence into one reviewable anomaly layer.

Phase 02 emits roughly eighty products across four sensors. Each answers a different question and
each is stamped support-only, which is correct - but it leaves the geologist to work out, footprint
by footprint, which evidence lines actually agree on the same ground. That reconciliation is
mechanical and it should not be done by hand in QGIS.

What this module does *not* do is combine those lines into a single number. A composite score
across ASTER, Sentinel, lineaments and exposure would carry authority none of the inputs have, and
it would pre-empt Phase 04, which owns prospect scoring and is accountable for it. So each anomaly
records what was measured on it and which lines are present, and the weighting stays downstream.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

#: A polygon smaller than this is below the coarsest contributing sensor's ability to place it.
#: ASTER is 15-30 m; a sub-hectare "anomaly" is a threshold artefact, not a footprint.
MIN_ANOMALY_AREA_M2 = 10_000.0

#: Fraction of an anomaly that must read as unvegetated before exposure counts as an evidence
#: line. Below this the anomaly is mostly under cover, which is a statement about what the imagery
#: could see rather than about the ground.
MIN_EXPOSURE_FRACTION = 0.10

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
    exposure: Any = None


def spectral_contrast_candidates(
    path: Path,
    *,
    target_epsg: int,
    band_names: tuple[str, ...],
    percentile: float = 95.0,
    minimum_indices: int = 2,
    min_area_m2: float = MIN_ANOMALY_AREA_M2,
):
    """Polygonise coherent high-tail contrast in a received spectral-index stack.

    This is deliberately a candidate generator, not an alteration classifier. Each requested
    index is thresholded independently over the valid clipped scene, and a pixel is retained only
    where at least ``minimum_indices`` exceed their percentile thresholds. The result records the
    exact mechanical basis and remains machine-draft support until geological review.
    """

    import geopandas as gpd
    import numpy as np
    import rasterio
    from rasterio import features
    from shapely.geometry import shape

    path = Path(path)
    if not band_names:
        raise ValueError("at least one spectral index band is required")
    if not 0 < percentile < 100:
        raise ValueError("percentile must be between 0 and 100")
    if not 1 <= minimum_indices <= len(band_names):
        raise ValueError("minimum_indices must be between one and the number of bands")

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
        if not valid.any():
            raise ValueError(f"spectral-index raster has no jointly valid pixels: {path}")
        thresholds = tuple(
            float(np.percentile(np.asarray(data[index][valid], dtype="float64"), percentile))
            for index in range(len(indexes))
        )
        votes = np.zeros(valid.shape, dtype="uint8")
        for index, threshold in enumerate(thresholds):
            votes += ((np.asarray(data[index]) >= threshold) & valid).astype("uint8")
        candidate = valid & (votes >= minimum_indices)
        geometries = [
            shape(geometry)
            for geometry, value in features.shapes(
                candidate.astype("uint8"), mask=candidate, transform=reader.transform
            )
            if value == 1
        ]
        source_crs = reader.crs

    columns = {
        "candidate_basis": [],
        "source_file": [],
        "spectral_indices": [],
        "spectral_percentile": [],
        "spectral_indices_min": [],
        "threshold_values": [],
    }
    if not geometries:
        return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {**columns, "geometry": []}, geometry="geometry", crs=f"EPSG:{target_epsg}"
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
    return frame[frame.geometry.area >= min_area_m2].reset_index(drop=True)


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


def _max_within(path: Path, geometries: list) -> list[int | None]:
    """Largest integer class present inside each geometry."""

    import numpy as np
    import rasterio
    from rasterio.mask import mask as rio_mask

    values: list[int | None] = []
    with rasterio.open(path) as reader:
        for geometry in geometries:
            try:
                window, _transform = rio_mask(reader, [geometry], crop=True, filled=False)
            except ValueError:
                values.append(None)
                continue
            valid = np.ma.compressed(window[0])
            if reader.nodata is not None:
                valid = valid[valid != reader.nodata]
            values.append(int(valid.max()) if valid.size else None)
    return values


def stack_remote_sensing_anomalies(
    anomalies,
    *,
    support_class_raster: Path | None = None,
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

    if support_class_raster is not None:
        classes = _max_within(support_class_raster, geometries)
        out["aster_indices_agreeing"] = [value if value is not None else 0 for value in classes]
        out["aster_support_class"] = [_class_label(value) for value in classes]
    else:
        out["aster_indices_agreeing"] = [0] * len(geometries)
        out["aster_support_class"] = ["Unknown"] * len(geometries)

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

    out["exposure_fraction"] = _overlap_fraction(vectors.exposure, geometries, target_epsg)
    for index, fraction in enumerate(out["exposure_fraction"]):
        if fraction >= MIN_EXPOSURE_FRACTION:
            lines_present[index].add("exposure")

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
    "aster_support_class",
    "lineaments_crossing",
    "exposure_fraction",
    "evidence_lines",
    "evidence_line_count",
    "geometry",
)

_TRAILING = ("validation_status", "limitation", "reviewer", "review_date")


def _class_label(indices_agreeing: int | None) -> str:
    """Read the class off the same index count the Phase 02 class raster encodes."""

    if indices_agreeing is None or indices_agreeing <= 0:
        return "None"
    if indices_agreeing >= 4:
        return "High"
    if indices_agreeing >= 3:
        return "Moderate"
    return "Low"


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
