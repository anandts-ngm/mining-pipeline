"""Systematic soil-grid geometry and laboratory-validated anomaly interpretation.

The systematic grid is judged from what was walked, not from a design file: the campaign's
planned-point layer was never archived, so the executed stations are the only geometry that
exists. Everything here therefore reconstructs - extent, lines, spacing, grid class - and says
so, rather than presenting a reconstruction as a plan.

Anomaly classing follows the methodology's percentile ladder (75/90/95/98) computed per element
over uncensored routine values only. Censored readings are bounds, not measurements: letting a
wall of <2 ppm silver rows into a percentile computation would place the 75th percentile at the
detection limit and manufacture anomalies out of censoring.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - typing only
    import geopandas as gpd
    import pandas as pd

#: Ordered anomaly classes; index is the rank used for comparisons.
ANOMALY_CLASSES: tuple[str, ...] = ("background", "weak", "moderate", "strong", "very_strong")

#: The methodology's four staged grid designs (line spacing m, station spacing m).
GRID_TYPES: dict[str, tuple[float, float]] = {
    "recon": (200.0, 50.0),
    "target": (100.0, 25.0),
    "infill": (50.0, 25.0),
    "vein_detail": (25.0, 10.0),
}

#: The staged-refinement ladder: what a grid escalates to when an anomaly needs resolving.
NEXT_GRID: dict[str, str] = {
    "recon": "target",
    "target": "infill",
    "infill": "vein_detail",
    "vein_detail": "vein_detail",
}


@dataclass(frozen=True)
class ExecutedGrid:
    """What the walked stations say the grid actually was.

    ``median_line_azimuth_deg`` retains its historical field name for compatibility, but holds
    the axial circular mean. A balanced set without a preferred axis has no aggregate bearing.
    """

    line_count: int
    station_count: int
    median_station_spacing_m: float | None
    median_line_separation_m: float | None
    median_line_azimuth_deg: float | None
    grid_type: str | None
    extent: gpd.GeoDataFrame
    lines: gpd.GeoDataFrame


#: How Buduunkhad codes its systematic grid, and the default every project keeps.
DEFAULT_GRID_SERIES_PATTERN = r"^[A-Za-z]+\d*-\d+(?:-\d+)?S$"


def grid_series(
    soil: pd.DataFrame,
    *,
    id_column: str = "sample_id",
    pattern: str = DEFAULT_GRID_SERIES_PATTERN,
) -> pd.DataFrame:
    """The systematic-grid rows of a soil journal.

    Buduunkhad codes its systematic grid ``<area>-NNNS`` (QC inserts ``<area>-NNN-1S``) and its
    later orientation batch ``...SS``. Matching the suffix exactly keeps the two surveys apart -
    a filter on "contains S" would swallow both.

    The pattern is the caller's because the coding is the campaign's: Nergui Undur codes its
    systematic 100 x 100 m grid ``NU26-1-SS``, which the default reads as an orientation batch.
    See ``Phase09SoilGridConfig``.
    """

    ids = soil[id_column].astype(str)
    mask = ids.str.match(pattern, na=False)
    return soil[mask].copy()


def mean_axial_azimuth(azimuths: Iterable[float]) -> float | None:
    """Mean undirected bearing in degrees clockwise from north, in [0, 180).

    Doubling the bearings makes opposite ends of one axis coincide on the circle. Empty or
    numerically balanced directions have no preferred axis; nonfinite observations are invalid.
    """

    return _mean_axial_azimuth(azimuths)


def _mean_axial_azimuth(
    azimuths: Iterable[float], *, numerical_resultant_error: float = 0.0
) -> float | None:
    import math

    angles = [float(value) for value in azimuths]
    if not all(math.isfinite(value) for value in angles):
        raise ValueError("axial azimuths must be finite")
    if not angles:
        return None
    doubled = [math.radians(2.0 * (value % 180.0)) for value in angles]
    sine = math.fsum(math.sin(value) for value in doubled)
    cosine = math.fsum(math.cos(value) for value in doubled)
    # This tolerance removes floating-point cancellation, not a scientific spread threshold.
    if math.hypot(sine, cosine) <= numerical_resultant_error + 32.0 * math.ulp(1.0) * len(angles):
        return None
    bearing = (math.degrees(math.atan2(sine, cosine)) / 2.0) % 180.0
    return bearing if bearing < 180.0 else 0.0


def _principal_axis_with_roundoff(coords):
    """Line PCA and an angular bound for floating-point effects, not survey uncertainty.

    Coordinate ULPs bound representation error; gamma_n bounds centering and matrix products.
    The scatter perturbation is bounded by 2||X||||dX|| + ||dX||². Its eigenvalue gap gives
    the Davis–Kahan angular bound, including the computed eigensystem's residual.
    """

    import math

    import numpy as np

    unit_roundoff = float(np.finfo(float).eps) / 2.0

    def gamma(operations: int) -> float:
        scaled = operations * unit_roundoff
        return scaled / (1.0 - scaled)

    offsets = coords - coords[0]
    centred = offsets - offsets.mean(axis=0)
    scatter = centred.T @ centred
    eigenvalues, vectors = np.linalg.eigh(scatter)
    axis = vectors[:, -1]
    coordinate_error = float(np.linalg.norm(np.spacing(np.abs(coords))))
    centering_error = coordinate_error + gamma(len(coords) + 3) * float(np.linalg.norm(offsets))
    scatter_error = 2.0 * float(np.linalg.norm(centred)) * centering_error + centering_error**2
    scatter_error += gamma(len(coords)) * float(np.linalg.norm(np.abs(centred).T @ np.abs(centred)))
    scatter_error += float(np.linalg.norm(scatter - (vectors * eigenvalues) @ vectors.T))
    scatter_error += float(np.linalg.norm(scatter)) * (
        float(np.linalg.norm(vectors.T @ vectors - np.eye(2))) + gamma(8)
    )
    gap = float(eigenvalues[-1] - eigenvalues[0])
    angular_error = math.asin(min(1.0, 2.0 * scatter_error / gap)) if gap > 0 else math.pi / 2.0
    return centred, axis, angular_error


def executed_grid(points: gpd.GeoDataFrame, *, line_column: str = "line_id") -> ExecutedGrid:
    """Reconstruct the executed grid from station points.

    Lines are ordered along their own principal axis (not x or y, which breaks on oblique
    grids); line separation is the median gap between line centroids projected onto the normal
    of the axial mean line azimuth. The grid classifies as the nearest methodology design in
    log-space, because 100 x 25 versus 200 x 50 is a ratio question, not a difference question.
    """

    import math

    import geopandas as gpd
    import numpy as np
    import pandas as pd
    from shapely.geometry import LineString

    located = points[points.geometry.notna() & ~points.geometry.is_empty]
    if located.empty:
        raise ValueError("no located station: an executed grid cannot be reconstructed")
    line_rows: list[dict[str, object]] = []
    station_gaps: list[float] = []
    azimuths: list[float] = []
    angular_errors: list[float] = []
    for line_id, group in located.groupby(line_column, dropna=True):
        coords = np.column_stack([group.geometry.x.to_numpy(), group.geometry.y.to_numpy()])
        coords = np.unique(coords, axis=0)
        if len(coords) < 2:
            continue
        centred, axis, angular_error = _principal_axis_with_roundoff(coords)
        order = np.argsort(centred @ axis)
        ordered = coords[order]
        gaps = np.linalg.norm(np.diff(ordered, axis=0), axis=1)
        station_gaps.extend(float(g) for g in gaps)
        azimuth = float(np.degrees(np.arctan2(axis[0], axis[1])) % 180.0)
        azimuths.append(azimuth)
        angular_errors.append(angular_error)
        line_rows.append(
            {
                "line_id": line_id,
                "station_count": len(ordered),
                "length_m": float(gaps.sum()),
                "median_station_spacing_m": float(np.median(gaps)),
                "azimuth_deg": azimuth,
                "axis_numerical_error_deg": math.degrees(angular_error),
                "geometry": LineString(ordered),
            }
        )
    crs = located.crs
    lines = (
        gpd.GeoDataFrame(line_rows, geometry="geometry", crs=crs)  # ty: ignore[no-matching-overload]
        if line_rows
        else gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {
                column: []
                for column in (
                    "line_id",
                    "station_count",
                    "length_m",
                    "median_station_spacing_m",
                    "azimuth_deg",
                    "axis_numerical_error_deg",
                    "geometry",
                )
            },
            geometry="geometry",
            crs=crs,
        )
    )

    # A doubled-angle unit vector moves at most 2*sin(error) for an axis error in radians.
    resultant_error = math.fsum(2.0 * math.sin(error) for error in angular_errors)
    median_azimuth = _mean_axial_azimuth(azimuths, numerical_resultant_error=resultant_error)
    line_separation = None
    if median_azimuth is not None and len(lines) >= 2:
        theta = np.radians(median_azimuth)
        # Unit normal to the median line direction (direction vector is (sin, cos) in E,N).
        normal = np.array([np.cos(theta), -np.sin(theta)])
        offsets = np.sort(
            lines.geometry.centroid.x.to_numpy() * normal[0]
            + lines.geometry.centroid.y.to_numpy() * normal[1]
        )
        gaps = np.diff(offsets)
        gaps = gaps[gaps > 1.0]  # coincident or split lines are not a separation
        if len(gaps):
            line_separation = float(np.median(gaps))

    station_spacing = float(np.median(station_gaps)) if station_gaps else None
    grid_type = None
    if station_spacing is not None and line_separation is not None:
        designs = pd.DataFrame(
            [(name, line_m, station_m) for name, (line_m, station_m) in GRID_TYPES.items()],
            columns=["name", "line_m", "station_m"],
        )
        distance = np.log(designs["line_m"] / line_separation) ** 2 + (
            np.log(designs["station_m"] / station_spacing) ** 2
        )
        grid_type = str(designs.loc[distance.idxmin(), "name"])

    hull = located.geometry.union_all().convex_hull
    buffer = (line_separation or 100.0) / 2.0
    extent = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        [
            {
                "kind": "executed_grid_extent",
                "derivation": "convex hull of executed stations, buffered half a line separation",
                "geometry": hull.buffer(buffer),
            }
        ],
        geometry="geometry",
        crs=crs,
    )
    return ExecutedGrid(
        line_count=len(lines),
        station_count=int(len(located)),
        median_station_spacing_m=station_spacing,
        median_line_separation_m=line_separation,
        median_line_azimuth_deg=median_azimuth,
        grid_type=grid_type,
        extent=extent,
        lines=lines,
    )


def percentile_thresholds(
    tidy: pd.DataFrame,
    *,
    elements: tuple[str, ...] | None = None,
    minimum_values: int = 20,
) -> pd.DataFrame:
    """Per-element class thresholds at the methodology's 75/90/95/98 percentiles.

    ``tidy`` carries ``element``, ``value_ppm`` and ``censored`` for routine samples only.
    Censored rows are excluded before the percentiles are taken; an element left with fewer than
    ``minimum_values`` real measurements gets null thresholds and ``usable`` False, because four
    numbers have no meaningful 98th percentile.
    """

    import numpy as np
    import pandas as pd

    bounded = tidy.get("over_limit", pd.Series(False, index=tidy.index))
    frame = tidy[~tidy["censored"] & ~bounded].copy()
    frame["value_ppm"] = pd.to_numeric(frame["value_ppm"], errors="coerce")
    frame = frame.dropna(subset=["value_ppm"])
    wanted = elements if elements is not None else tuple(sorted(frame["element"].unique()))
    rows = []
    for element in wanted:
        values = frame.loc[frame["element"] == element, "value_ppm"].to_numpy()
        usable = len(values) >= minimum_values
        quantiles = np.percentile(values, [75, 90, 95, 98]) if usable else (np.nan,) * 4
        rows.append(
            {
                "element": element,
                "n_values": len(values),
                "p75_ppm": float(quantiles[0]) if usable else None,
                "p90_ppm": float(quantiles[1]) if usable else None,
                "p95_ppm": float(quantiles[2]) if usable else None,
                "p98_ppm": float(quantiles[3]) if usable else None,
                "usable": usable,
            }
        )
    return pd.DataFrame(rows)


def classify_percentiles(
    wide: pd.DataFrame, thresholds: pd.DataFrame, *, suffix: str = "_ppm"
) -> pd.DataFrame:
    """Attach ``<element>_class`` columns per the percentile ladder.

    Missing values class as null, never as background: a station that was not measured is not
    evidence of low ground.
    """

    import pandas as pd

    frame = wide.copy()
    for row in thresholds.itertuples():
        column = f"{row.element}{suffix}"
        if column not in frame.columns or not row.usable:
            continue
        values = pd.to_numeric(frame[column], errors="coerce")
        classes = pd.Series("background", index=frame.index, dtype="object")
        classes[values >= row.p75_ppm] = "weak"
        classes[values >= row.p90_ppm] = "moderate"
        classes[values >= row.p95_ppm] = "strong"
        classes[values >= row.p98_ppm] = "very_strong"
        classes[values.isna()] = None
        frame[f"{row.element}_class"] = classes
    return frame


def class_rank(value: object) -> int:
    """Rank of an anomaly class; nulls and unknown text rank below background."""

    try:
        return ANOMALY_CLASSES.index(str(value))
    except ValueError:
        return -1


def anomaly_corridors(
    points: gpd.GeoDataFrame,
    class_columns: tuple[str, ...],
    *,
    buffer_m: float,
    minimum_class: str = "moderate",
    minimum_samples: int = 2,
) -> gpd.GeoDataFrame:
    """Cluster anomalous stations into corridors by buffer union.

    A station joins when any listed element reaches ``minimum_class``. Clusters smaller than
    ``minimum_samples`` are dropped - the methodology treats a single hot sample as a follow-up
    candidate, not an anomaly. Corridor shape statistics come from the minimum rotated
    rectangle, which gives length, width and orientation without assuming the grid azimuth.
    """

    import geopandas as gpd
    import numpy as np
    from shapely.geometry import MultiPoint

    minimum_rank = class_rank(minimum_class)
    ranks = points[list(class_columns)].map(class_rank) if len(points) else None
    anomalous = points[ranks.max(axis=1) >= minimum_rank] if ranks is not None else points.iloc[:0]
    import pandas as pd

    # Typed, because a caller asks `element_suite.str.contains(",")` and an empty column built
    # from `[]` is float64, where `.str` raises. An area whose assays have not come back has
    # no corridors, and that is a gap to report rather than an AttributeError three phases on.
    empty = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "corridor_id": pd.Series(dtype="object"),
            "sample_count": pd.Series(dtype="int64"),
            "element_suite": pd.Series(dtype="object"),
            "max_class": pd.Series(dtype="object"),
            "length_m": pd.Series(dtype="float64"),
            "width_m": pd.Series(dtype="float64"),
            "orientation_deg": pd.Series(dtype="float64"),
            "geometry": gpd.GeoSeries(dtype="geometry"),
        },
        geometry="geometry",
        crs=points.crs,
    )
    if anomalous.empty:
        return empty
    merged = anomalous.geometry.buffer(buffer_m).union_all()
    parts = list(merged.geoms) if merged.geom_type == "MultiPolygon" else [merged]
    rows = []
    for part in parts:
        inside = anomalous[anomalous.geometry.within(part)]
        if len(inside) < minimum_samples:
            continue
        suite = []
        best = "background"
        for column in class_columns:
            member = inside[inside[column].map(class_rank) >= minimum_rank]
            if len(member):
                suite.append(column.removesuffix("_class"))
                top = max(inside[column].map(class_rank))
                if top > class_rank(best):
                    best = ANOMALY_CLASSES[top]
        rectangle = MultiPoint(list(inside.geometry)).minimum_rotated_rectangle
        if rectangle.geom_type == "Polygon":
            corners = np.asarray(rectangle.exterior.coords)[:4]
            edges = np.diff(np.vstack([corners, corners[:1]]), axis=0)[:2]
            lengths = np.linalg.norm(edges, axis=1)
            long_edge = edges[int(np.argmax(lengths))]
            length_m = float(lengths.max())
            width_m = float(lengths.min())
            orientation = float(np.degrees(np.arctan2(long_edge[0], long_edge[1])) % 180.0)
        else:  # collinear stations collapse the rectangle to a line
            length_m = float(rectangle.length)
            width_m = 0.0
            coords = np.asarray(rectangle.coords)
            delta = coords[-1] - coords[0]
            orientation = float(np.degrees(np.arctan2(delta[0], delta[1])) % 180.0)
        rows.append(
            {
                "sample_count": int(len(inside)),
                "element_suite": ", ".join(suite),
                "max_class": best,
                "length_m": length_m,
                "width_m": width_m,
                "orientation_deg": orientation,
                "geometry": part,
            }
        )
    if not rows:
        return empty
    rows.sort(key=lambda row: (-row["sample_count"], -row["length_m"]))
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        rows, geometry="geometry", crs=points.crs
    )
    frame.insert(0, "corridor_id", [f"COR-{index + 1:02d}" for index in range(len(frame))])
    return frame


def open_directions(
    corridors: gpd.GeoDataFrame, extent: gpd.GeoDataFrame, *, edge_m: float
) -> gpd.GeoDataFrame:
    """Flag the compass directions in which a corridor runs into the edge of coverage.

    A corridor is "open" in a direction when its envelope comes within ``edge_m`` of the sampled
    extent's envelope on that side - beyond the last line there is no data, so the anomaly may
    continue. This measures coverage, not geology.
    """

    frame = corridors.copy()
    if frame.empty:
        for column in ("open_north", "open_south", "open_east", "open_west"):
            frame[column] = []
        return frame
    west, south, east, north = extent.geometry.union_all().bounds
    bounds = frame.geometry.bounds
    frame["open_north"] = bounds["maxy"] >= north - edge_m
    frame["open_south"] = bounds["miny"] <= south + edge_m
    frame["open_east"] = bounds["maxx"] >= east - edge_m
    frame["open_west"] = bounds["minx"] <= west + edge_m
    return frame


def infill_recommendations(
    corridors: gpd.GeoDataFrame, *, current_grid_type: str | None
) -> pd.DataFrame:
    """Staged infill per corridor, following the methodology's grid ladder.

    Open-ended corridors and thin clusters recommend the next-tighter design; a closed corridor
    already sampled by several stations recommends review instead of densification for its own
    sake. An unknown executed grid remains unknown. The legacy recon starting point may support
    a provisional design recommendation only as a separately recorded assumption.
    """

    import pandas as pd

    observed_known = current_grid_type in GRID_TYPES
    design_start = (
        current_grid_type if current_grid_type is not None and observed_known else "recon"
    )
    tighter = NEXT_GRID[design_start]
    rows = []
    for row in corridors.itertuples():
        open_any = any(
            bool(getattr(row, direction, False))
            for direction in ("open_north", "open_south", "open_east", "open_west")
        )
        if open_any or int(row.sample_count) < 4:  # ty: ignore[invalid-argument-type]
            recommendation = f"infill at {tighter} ({GRID_TYPES[tighter][0]:.0f} x {GRID_TYPES[tighter][1]:.0f} m)"
            reason = "anomaly open at coverage edge" if open_any else "defined by few stations"
        else:
            recommendation = "geological review before densifying"
            reason = "closed, multi-station corridor: geometry is resolved at this spacing"
        if not observed_known:
            if open_any or int(row.sample_count) < 4:  # ty: ignore[invalid-argument-type]
                recommendation = f"provisional {recommendation} (assumed recon start)"
            else:
                reason = "closed, multi-station corridor: review coverage before selecting a grid"
            reason += "; observed grid unknown; recon is a design assumption, not an executed grid"
        rows.append(
            {
                "corridor_id": row.corridor_id,
                "element_suite": row.element_suite,
                "max_class": row.max_class,
                "sample_count": row.sample_count,
                "current_grid": current_grid_type,
                "observed_grid_state": "reconstructed" if observed_known else "unknown",
                "design_start_grid": design_start,
                "design_start_assumed": not observed_known,
                "design_start_basis": "nearest methodology design reconstructed from executed stations"
                if observed_known
                else "conservative design assumption when observed grid cannot be classified",
                "recommendation": recommendation,
                "reason": reason,
            }
        )
    return pd.DataFrame(
        rows,
        columns=[
            "corridor_id",
            "element_suite",
            "max_class",
            "sample_count",
            "current_grid",
            "observed_grid_state",
            "design_start_grid",
            "design_start_assumed",
            "design_start_basis",
            "recommendation",
            "reason",
        ],
    )


def updated_ranking(
    prospects: gpd.GeoDataFrame,
    points: gpd.GeoDataFrame,
    corridors: gpd.GeoDataFrame,
    class_columns: tuple[str, ...],
) -> gpd.GeoDataFrame:
    """Update the Phase 04 prospect ranking with laboratory-validated soil evidence.

    The soil score is provisional and additive (0-25 on top of the Phase 04 0-100 scale);
    the full re-weighting is Phase 10's hundred-point matrix, not this table. Decisions:

    - UPGRADE   strong-or-better, multi-element anomaly inside the prospect
    - INFILL    anomalous but open or thin - geometry unresolved
    - MAINTAIN  weak-to-moderate coherent response
    - DOWNGRADE well covered and background throughout
    - HOLD      the grid never reached it - absence of data, not absence of anomaly
    """

    import pandas as pd

    frame = prospects.copy()
    class_points = points[points.geometry.notna()]
    rows = []
    for prospect in frame.itertuples():
        inside = class_points[class_points.geometry.within(prospect.geometry)]
        ranks = (
            inside[list(class_columns)].map(class_rank).max(axis=1)
            if len(inside) and class_columns
            else pd.Series(dtype="int64")
        )
        usable_ranks = ranks[ranks >= 0]
        anomalous = int((ranks >= class_rank("moderate")).sum()) if len(ranks) else 0
        best = ANOMALY_CLASSES[int(usable_ranks.max())] if len(usable_ranks) else None
        elements = [
            column.removesuffix("_class")
            for column in class_columns
            if len(inside) and (inside[column].map(class_rank) >= class_rank("moderate")).any()
        ]
        touching = (
            corridors[corridors.geometry.intersects(prospect.geometry)]
            if len(corridors)
            else corridors
        )
        corridor_open = bool(
            len(touching)
            and touching[["open_north", "open_south", "open_east", "open_west"]].any(axis=None)
        )
        if not len(inside) or not len(usable_ranks):
            decision, score = "HOLD", 0
        elif best in ("strong", "very_strong") and len(elements) >= 2:
            decision, score = "UPGRADE", 19 + (6 if best == "very_strong" else 0)
        elif anomalous and (corridor_open or anomalous < 3):
            decision, score = "INFILL", 12
        elif anomalous:
            decision, score = "MAINTAIN", 8
        elif best == "weak":
            decision, score = "MAINTAIN", 4
        else:
            decision, score = "DOWNGRADE", 0
        rows.append(
            {
                "samples_inside": int(len(inside)),
                "anomalous_samples": anomalous,
                "best_class": best,
                "anomalous_elements": ", ".join(elements),
                "corridor_count": int(len(touching)),
                "soil_geochem_score": score,
                "decision": decision,
            }
        )
    update = pd.DataFrame(rows, index=frame.index)
    for column in update.columns:
        frame[column] = update[column]
    previous = (
        pd.to_numeric(frame["max_score"], errors="coerce").fillna(0.0)
        if "max_score" in frame.columns
        else pd.Series(0.0, index=frame.index)
    )
    frame["updated_score"] = previous + frame["soil_geochem_score"]
    frame["previous_rank"] = frame.get("rank")
    frame["updated_rank"] = frame["updated_score"].rank(ascending=False, method="min").astype(int)
    return frame.sort_values("updated_rank")


def split_primary_and_repeat_jobs(certificates_with_overlap):
    """Separate a survey's own laboratory jobs from jobs that merely revisit a few samples.

    ``certificates_with_overlap`` pairs each certificate with the count of its samples that
    belong to the survey. A job mostly made of survey samples is a primary batch; a job where
    the survey appears only incidentally (a handful of soils re-run inside a rock-chip batch)
    is an inter-batch laboratory repeat. Merging the two would force one analytical contract
    over methods the lab never claimed were the same - the repeats are QA/QC evidence, not
    database rows.
    """

    primaries, repeats = [], []
    for certificate, overlap in certificates_with_overlap:
        total = len(certificate.sample_ids)
        (primaries if total and overlap / total >= 0.5 else repeats).append(certificate)
    return primaries, repeats


def repeat_pairs(primary_tidy: pd.DataFrame, repeat_certificates, survey_ids) -> pd.DataFrame:
    """Pair every repeated survey sample's primary value against its re-analysis.

    Matching methods pair first. A unique primary measured by another method can support a
    descriptive inter-method comparison, not a precision verdict. Unresolved primary choices
    retain the repeat with a null original value so missing comparisons remain inspectable.
    """

    import pandas as pd

    from mining_pipeline.core.geochemistry import sample_ids as sample_id_rules

    primary = primary_tidy[
        ~primary_tidy["censored"]
        & ~primary_tidy["not_analysed"]
        & ~primary_tidy["over_limit"]
        & primary_tidy["analyte"].eq(primary_tidy["element"])
    ]
    primary = primary.copy()
    primary["sample_id"] = primary["sample_id"].map(lambda v: sample_id_rules.normalise(str(v)))
    rows = []
    for certificate in repeat_certificates:
        results = certificate.results
        results = results[
            ~results["censored"]
            & ~results["not_analysed"]
            & ~results["over_limit"]
            & results["analyte"].eq(results["element"])
        ]
        for record in results.itertuples():
            sample_id = sample_id_rules.normalise(str(record.sample_id))
            if sample_id not in survey_ids or record.element is None:
                continue
            candidates = primary[
                primary.sample_id.eq(sample_id) & primary.element.eq(record.element)
            ]
            matching = candidates[candidates.method.eq(record.method)]
            if len(matching):
                candidates = matching
            if candidates.empty or record.value_ppm is None:
                continue
            original = candidates.iloc[0] if len(candidates) == 1 else None
            primary_method = (
                original.method
                if original is not None
                else " | ".join(sorted(set(candidates.method.astype(str))))
            )
            comparison_kind = (
                "unresolved_primary"
                if original is None
                else "same_method_repeat"
                if original.method == record.method
                else "inter_method_comparison"
            )
            rows.append(
                {
                    "sample_id": sample_id,
                    "element": record.element,
                    "original_ppm": original.value_ppm if original is not None else float("nan"),
                    "duplicate_ppm": record.value_ppm,
                    "repeat_job": certificate.job,
                    "primary_method": primary_method,
                    "repeat_method": record.method,
                    "comparison_kind": comparison_kind,
                }
            )
    return pd.DataFrame(
        rows,
        columns=[
            "sample_id",
            "element",
            "original_ppm",
            "duplicate_ppm",
            "repeat_job",
            "primary_method",
            "repeat_method",
            "comparison_kind",
        ],
    )


def validate_assays(lab, primaries, *, method_by_element=None):
    """Standardised wide + tidy assay tables from one combined certificate.

    Censored values substitute at half the detection limit and carry their flag; the raw bound
    stays in ``value_ppm``. The wide pivot covers routine samples only - QC inserts are judged
    against certificates, not mapped.
    """

    import pandas as pd

    from mining_pipeline.core.geochemistry import assay_lab, geochem

    if lab is None:
        # Typed, not just named. An empty frame built from column names alone gives every
        # column object dtype, and `tidy[tidy["routine"]]` on an empty object Series is read
        # by pandas as a list of column labels rather than a boolean mask - so it returns a
        # frame with no columns at all, and the next caller fails on a missing `censored`
        # rather than on the absence of assays. An area awaiting its certificates is a gap to
        # report, not a crash.
        wide = pd.DataFrame({"sample_id": pd.Series(dtype="object")})
        tidy = pd.DataFrame(
            {
                "sample_id": pd.Series(dtype="object"),
                "element": pd.Series(dtype="object"),
                "value_ppm": pd.Series(dtype="float64"),
                "censored": pd.Series(dtype="bool"),
                "routine": pd.Series(dtype="bool"),
            }
        )
        return wide, tidy
    tidy = assay_lab.assay_selection(lab.results, method_by_element=method_by_element)
    limits = {(a.name, a.method): a.lower_detection_ppm for a in lab.analytes}
    tidy["detection_ppm"] = [limits.get((r.analyte, r.method)) for r in tidy.itertuples()]
    # The limit printed beside an individual result takes precedence over a nominal method DL.
    tidy.loc[tidy["censored"], "detection_ppm"] = tidy.loc[tidy["censored"], "value_ppm"]
    tidy["value_validated_ppm"] = geochem.substitute_censored(
        tidy["value_ppm"].where(~tidy["censored"]),
        tidy["detection_ppm"],
        convention=geochem.CensorConvention.HALF_DETECTION_LIMIT,
    )
    tidy.loc[tidy["over_limit"] | tidy["not_analysed"], "value_validated_ppm"] = float("nan")
    tidy["routine"] = tidy["sample_id"].isin(set(primaries)) & tidy.selection_status.eq("selected")
    wide = (
        tidy[tidy["routine"]]
        .pivot(index="sample_id", columns="element", values="value_validated_ppm")
        .add_suffix("_ppm")
        .reset_index()
    )
    return wide, tidy


def duplicate_pairs(qc_key: pd.DataFrame, lab_results: pd.DataFrame) -> pd.DataFrame:
    """Pair each blind field duplicate against its parent station, per element.

    The campaign's insert repeats the station it follows: ``BK26-020-1S`` pairs with
    ``BK26-020S``. Only values real on both sides pair.
    """

    import re

    import pandas as pd

    tidy = lab_results[
        ~lab_results["censored"]
        & ~lab_results["not_analysed"]
        & ~lab_results["over_limit"]
        & lab_results["analyte"].eq(lab_results["element"])
    ].copy()
    if "method" not in tidy:
        tidy["method"] = ""
    values = tidy.set_index(["sample_id", "element", "method"])["value_ppm"].sort_index()
    rows = []
    for duplicate_id in qc_key.loc[qc_key["kind"] == "field_duplicate", "sample_id"]:
        match = re.fullmatch(r"(.*)-\d+(S+)", str(duplicate_id))
        if match is None:
            continue
        parent_id = f"{match.group(1)}{match.group(2)}"
        measured = tidy.loc[
            tidy["sample_id"] == duplicate_id, ["element", "method"]
        ].drop_duplicates()
        for element, method in measured.itertuples(index=False, name=None):
            original = values.get((parent_id, element, method))
            pair = values.get((duplicate_id, element, method))
            if original is None or pair is None:
                continue
            if any(isinstance(value, pd.Series) and len(value) != 1 for value in (original, pair)):
                raise ValueError(
                    f"duplicate pairing requires unique primary sample/element assays: "
                    f"{parent_id}, {duplicate_id}, {element}"
                )
            original = original.iloc[0] if isinstance(original, pd.Series) else original
            pair = pair.iloc[0] if isinstance(pair, pd.Series) else pair
            rows.append(
                {
                    "original_id": parent_id,
                    "duplicate_id": duplicate_id,
                    "element": element,
                    "original_ppm": original,
                    "duplicate_ppm": pair,
                    "method": method,
                }
            )
    return pd.DataFrame(
        rows,
        columns=[
            "original_id",
            "duplicate_id",
            "element",
            "original_ppm",
            "duplicate_ppm",
            "method",
        ],
    )
