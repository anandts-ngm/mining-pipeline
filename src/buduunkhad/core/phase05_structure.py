"""Structural reading of drone terrain: lineament candidates and what follows from them.

Nothing here decides what a feature *is*. A line extracted from shaded relief is a candidate for
structural control; calling it a fault needs field validation. The layers therefore carry an
explicit ``interpretation`` of ``candidate`` and an evidence count, never a geological label.

The multi-evidence rule is the point of the module, not a refinement of it: a single illumination
hides every lineament parallel to its azimuth and invents others along its own gradient, so a
feature is only recorded when independent evidence rasters agree on it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np

#: Working resolution for line extraction, in metres. Geological lineaments are tens to hundreds of
#: metres long; at the native 0.5 m the edge detector follows individual boulders and vegetation.
DEFAULT_EXTRACTION_RESOLUTION_M = 2.0
#: How far apart two segments may sit and still be the same feature seen twice.
DEFAULT_AGREEMENT_DISTANCE_M = 25.0
#: How far apart two segments may point and still be the same feature.
DEFAULT_AGREEMENT_AZIMUTH_DEG = 20.0
#: Independent evidence *families* that must show a feature before it is recorded.
DEFAULT_MIN_EVIDENCE = 2


def evidence_family(label: str) -> str:
    """Group evidence rasters that cannot corroborate each other.

    Hillshades lit from opposite azimuths are one computation with the sign flipped: a slope break
    is a bright-then-dark edge under 045 and dark-then-bright under 225, and an edge detector finds
    it in both. Counting those as two independent confirmations satisfies the multi-evidence rule
    without meeting it. Reciprocal illuminations therefore share a family, and corroboration must
    come from a genuinely different view of the terrain.
    """

    prefix = "hillshade_"
    if not label.startswith(prefix):
        return label
    try:
        azimuth = float(label[len(prefix) :].rstrip("deg_"))
    except ValueError:
        return label
    return f"{prefix}axis_{int(azimuth % 180):03d}"


#: Shortest feature worth recording, in metres.
DEFAULT_MIN_LENGTH_M = 40.0


@dataclass(frozen=True)
class LineamentParams:
    resolution_m: float = DEFAULT_EXTRACTION_RESOLUTION_M
    agreement_distance_m: float = DEFAULT_AGREEMENT_DISTANCE_M
    agreement_azimuth_deg: float = DEFAULT_AGREEMENT_AZIMUTH_DEG
    min_evidence: int = DEFAULT_MIN_EVIDENCE
    min_length_m: float = DEFAULT_MIN_LENGTH_M
    canny_sigma: float = 2.0
    hough_threshold: int = 10
    hough_line_gap: int = 3


def azimuth_degrees(x0: float, y0: float, x1: float, y1: float) -> float:
    """Compass azimuth of a segment, folded to 0-180: a line has no direction of travel."""

    angle = math.degrees(math.atan2(x1 - x0, y1 - y0)) % 180.0
    return angle


def azimuth_difference(first: float, second: float) -> float:
    """Smallest angle between two undirected azimuths, in degrees."""

    delta = abs(first - second) % 180.0
    return min(delta, 180.0 - delta)


def _read_for_extraction(path: Path, resolution_m: float):
    """Read one evidence raster decimated to the extraction resolution."""

    import rasterio
    from rasterio.enums import Resampling

    with rasterio.open(path) as source:
        native = abs(float(source.res[0]))
        factor = max(1, int(round(resolution_m / native)))
        width = max(1, source.width // factor)
        height = max(1, source.height // factor)
        data = source.read(1, out_shape=(height, width), resampling=Resampling.average, masked=True)
        transform = source.transform * source.transform.scale(
            source.width / width, source.height / height
        )
        crs = source.crs
    values = np.ma.filled(data.astype("float32"), np.nan)
    return values, transform, crs


def _segments_from_raster(values: np.ndarray, transform, params: LineamentParams):
    """Detect straight edges in one evidence raster and return them in world coordinates."""

    from skimage.feature import canny
    from skimage.transform import probabilistic_hough_line

    finite = np.isfinite(values)
    if not finite.any():
        return []
    filled = np.where(finite, values, np.nanmedian(values[finite]))
    spread = float(np.nanmax(filled) - np.nanmin(filled))
    if spread <= 0:
        return []
    normalized = (filled - np.nanmin(filled)) / spread
    edges = canny(normalized, sigma=params.canny_sigma, mask=finite)
    cell = abs(transform.a)
    min_length_px = max(3, int(round(params.min_length_m / cell)))
    detected = probabilistic_hough_line(
        edges,
        threshold=params.hough_threshold,
        line_length=min_length_px,
        line_gap=params.hough_line_gap,
    )
    segments = []
    for (c0, r0), (c1, r1) in detected:
        x0, y0 = transform * (c0 + 0.5, r0 + 0.5)
        x1, y1 = transform * (c1 + 0.5, r1 + 0.5)
        length = math.hypot(x1 - x0, y1 - y0)
        if length < params.min_length_m:
            continue
        segments.append((x0, y0, x1, y1, length, azimuth_degrees(x0, y0, x1, y1)))
    return segments


def extract_lineaments(
    evidence: dict[str, Path],
    *,
    target_epsg: int,
    params: LineamentParams | None = None,
):
    """Lineament candidates that independent evidence rasters agree on.

    ``evidence`` maps a label (the illumination or derivative it came from) to a raster. Segments
    are detected in each independently, then a segment is kept only when at least
    ``min_evidence`` distinct rasters show something close by at a similar orientation. The number
    that agreed is carried through as ``evidence_count`` and mapped to a 1-5 confidence, so a
    reviewer can see how much of the terrain supported each line.
    """

    import geopandas as gpd
    from shapely.geometry import LineString

    settings = params or LineamentParams()
    columns = [
        "feature_id",
        "azimuth_deg",
        "length_m",
        "evidence_count",
        "evidence_sources",
        "confidence",
        "interpretation",
        "geometry",
    ]

    def _empty():
        # An empty result is a legitimate outcome — terrain with no agreed lineaments — so it must
        # still be a typed, writable layer rather than a construction error.
        return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {name: [] for name in columns}, geometry="geometry", crs=f"EPSG:{target_epsg}"
        )

    per_source: dict[str, list[tuple[float, float, float, float, float, float]]] = {}
    for label, path in evidence.items():
        values, transform, _crs = _read_for_extraction(path, settings.resolution_m)
        per_source[label] = _segments_from_raster(values, transform, settings)

    records = []
    for label, segments in per_source.items():
        for x0, y0, x1, y1, length, azimuth in segments:
            records.append(
                {
                    "source": label,
                    "azimuth_deg": round(azimuth, 1),
                    "length_m": round(length, 1),
                    "geometry": LineString([(x0, y0), (x1, y1)]),
                }
            )
    if not records:
        return _empty()

    frame = gpd.GeoDataFrame(records, geometry="geometry", crs=f"EPSG:{target_epsg}")  # ty: ignore[no-matching-overload]
    index = frame.sindex
    kept: list[dict[str, object]] = []
    claimed = np.zeros(len(frame), dtype=bool)
    # Longest first: the representative of a cluster should be the best-expressed line in it.
    for position in frame["length_m"].sort_values(ascending=False).index:
        if claimed[frame.index.get_loc(position)]:
            continue
        row = frame.loc[position]
        buffered = row.geometry.buffer(settings.agreement_distance_m)
        neighbours = list(index.query(buffered, predicate="intersects"))
        agreeing: set[str] = set()
        members: list[int] = []
        for neighbour in neighbours:
            other = frame.iloc[neighbour]
            if azimuth_difference(row["azimuth_deg"], other["azimuth_deg"]) > (
                settings.agreement_azimuth_deg
            ):
                continue
            agreeing.add(evidence_family(str(other["source"])))
            members.append(neighbour)
        if len(agreeing) < settings.min_evidence:
            continue
        for member in members:
            claimed[member] = True
        kept.append(
            {
                "azimuth_deg": row["azimuth_deg"],
                "length_m": row["length_m"],
                "evidence_count": len(agreeing),
                "evidence_sources": ",".join(sorted(agreeing)),
                # 1-5 to match the SOP's confidence convention: how much of the terrain agreed.
                "confidence": min(5, len(agreeing)),
                "interpretation": "candidate",
                "geometry": row.geometry,
            }
        )

    kept.sort(key=lambda item: -float(str(item["length_m"])))
    for order, item in enumerate(kept, start=1):
        item["feature_id"] = f"LIN-{order:04d}"
    if not kept:
        return _empty()
    result = gpd.GeoDataFrame(kept, geometry="geometry", crs=f"EPSG:{target_epsg}")  # ty: ignore[no-matching-overload]
    return result.reindex(columns=columns)


def lineament_intersections(lines, *, target_epsg: int):
    """Points where two differently-oriented lineaments cross.

    Intersections of similarly-oriented lines are usually the same feature detected twice, so a
    minimum angular difference is required before a crossing is recorded.
    """

    import geopandas as gpd
    from shapely.geometry import Point

    records: list[dict[str, object]] = []
    if lines is None or len(lines) < 2:
        return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            [],
            columns=["intersection_id", "azimuth_a", "azimuth_b", "angle_deg", "geometry"],
            geometry="geometry",
            crs=f"EPSG:{target_epsg}",
        )
    index = lines.sindex
    seen: set[tuple[int, int]] = set()
    for position, row in lines.iterrows():
        for neighbour in index.query(row.geometry, predicate="intersects"):
            other = lines.iloc[neighbour]
            first, second = sorted((int(lines.index.get_loc(position)), int(neighbour)))
            key = (first, second)
            if first == second or key in seen:
                continue
            seen.add(key)
            angle = azimuth_difference(row["azimuth_deg"], other["azimuth_deg"])
            if angle < 20.0:
                continue
            crossing = row.geometry.intersection(other.geometry)
            if crossing.is_empty:
                continue
            point = crossing if isinstance(crossing, Point) else crossing.centroid
            records.append(
                {
                    "azimuth_a": row["azimuth_deg"],
                    "azimuth_b": other["azimuth_deg"],
                    "angle_deg": round(angle, 1),
                    "geometry": point,
                }
            )
    for order, item in enumerate(records, start=1):
        item["intersection_id"] = f"INT-{order:04d}"
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        records,
        columns=["intersection_id", "azimuth_a", "azimuth_b", "angle_deg", "geometry"],
        geometry="geometry",
        crs=f"EPSG:{target_epsg}",
    )


def azimuth_rose(lines, *, bin_degrees: float = 10.0) -> list[dict[str, object]]:
    """Length-weighted azimuth distribution.

    Weighted by length rather than count: one 400 m lineament says more about the structural grain
    than ten 40 m ones, and a count-weighted rose is dominated by detector noise.
    """

    bins = int(round(180.0 / bin_degrees))
    totals = [0.0] * bins
    counts = [0] * bins
    if lines is not None:
        for _position, row in lines.iterrows():
            index = min(bins - 1, int(float(row["azimuth_deg"]) // bin_degrees))
            totals[index] += float(row["length_m"])
            counts[index] += 1
    grand = sum(totals) or 1.0
    return [
        {
            "azimuth_from": round(index * bin_degrees, 1),
            "azimuth_to": round((index + 1) * bin_degrees, 1),
            "lineament_count": counts[index],
            "total_length_m": round(totals[index], 1),
            "length_fraction": round(totals[index] / grand, 4),
        }
        for index in range(bins)
    ]
