"""Pick discrete magnetic anomalies from the interpretation grids.

The pick is made on the residual field: its local extremes (positive or negative, so remanent and
reversed bodies are kept) sit over the anomaly, whereas the analytic signal peaks over source edges
and would return a ring of picks around one compact body. Each pick is attributed with the analytic
signal, tilt and vertical derivative at the same cell, a footprint estimate, its polarity, and
geographic coordinates so it can be located in the field. A pick stands more than three robust
standard deviations of the residual clear of its background (``pick_levels``). The list keeps the
strongest ``max_picks`` and says how many picks that cap dropped.

A pick is a magnetisation contrast in a 2-D grid, not mineralisation and not a body: every pick
row carries that caveat verbatim in its ``qualification`` column, so the GeoPackage layer, the
CSV and the pick summary all say it.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

from mining_pipeline.core.magnetics.contracts import MagneticCampaignError

INTERPRETATION_CAVEAT = (
    "Anomaly picks locate magnetisation contrasts in the provisional grids; they are not evidence "
    "of grade or commodity and require geological, geochemical and petrophysical follow-up. A 2-D "
    "pick has no depth, thickness or volume."
)

PICK_COLUMNS = (
    "anomaly_id",
    "rank",
    "easting_m",
    "northing_m",
    "longitude",
    "latitude",
    "analytic_signal_nt_m",
    "residual_tmi_nt",
    "polarity",
    "tilt_deg",
    "first_vertical_derivative_nt_m",
    "footprint_m",
    "strength",
    "block_id",
    "pick_basis",
    "qualification",
)
#: A median absolute deviation as the standard deviation of a normal distribution that has it:
#: one over 0.67449, the 75th percentile of the standard normal distribution.
MAD_TO_SD = 1.4826
#: The pick column holding how many picks of the row's own system (flown or walked, each
#: picked under the cap on its own grid) the cap on the list dropped.
DROPPED_COLUMN = "picks_dropped_by_cap"


def grid_axes(shape: tuple[int, int], transform) -> tuple[np.ndarray, np.ndarray]:
    """Cell-centre eastings and northings for a south-first grid with a north-up transform."""

    rows, columns = shape
    spacing = float(transform.a)
    eastings = transform.c + (np.arange(columns) + 0.5) * spacing
    ymin = transform.f + transform.e * rows
    northings = ymin + (np.arange(rows) + 0.5) * spacing
    return eastings, northings


def grid_values_at(grid: np.ndarray, transform, eastings, northings) -> np.ndarray:
    """The value of the cell holding each point of a south-first grid; NaN off the grid."""

    rows, columns = grid.shape
    spacing = float(transform.a)
    x = np.asarray(eastings, dtype=float)
    y = np.asarray(northings, dtype=float)
    finite = np.isfinite(x) & np.isfinite(y)
    column = np.floor((np.where(finite, x, transform.c) - transform.c) / spacing).astype(int)
    ymin = transform.f + transform.e * rows
    row = np.floor((np.where(finite, y, ymin) - ymin) / spacing).astype(int)
    inside = finite & (column >= 0) & (column < columns) & (row >= 0) & (row < rows)
    values = np.full(x.shape, np.nan)
    values[inside] = grid[row[inside], column[inside]]
    return values


def pick_anomalies(
    grids: dict[str, np.ndarray],
    transform,
    boundary,
    *,
    epsg: int,
    coverage=None,
    sigma: float = 3.0,
    min_separation_m: float | None = None,
    max_picks: int = 60,
):
    """Return a GeoDataFrame of ranked anomaly picks (possibly empty, never None)."""

    import geopandas as gpd
    import pandas as pd
    from pyproj import Transformer
    from scipy import ndimage

    basis = _pick_basis(grids)
    signed = np.asarray(grids[basis], dtype=float)
    if basis == "residual_tmi":
        # A residual still carries the regional level IGRF did not remove; a body then shows as a
        # dip in |residual| instead of a peak. Take a first-order surface out before picking.
        signed = _remove_plane(signed, transform, coverage)
    values = np.abs(signed) if basis == "residual_tmi" else signed
    spacing = float(transform.a)
    eastings, northings = grid_axes(values.shape, transform)
    boundary_union = boundary.geometry.union_all()
    finite = np.isfinite(values)
    empty = _empty_picks(epsg)
    if not finite.any():
        return empty

    threshold, strong = pick_levels(signed[finite], signed=basis == "residual_tmi", sigma=sigma)

    separation = min_separation_m if min_separation_m is not None else max(5.0 * spacing, 50.0)
    size = max(3, int(round(separation / spacing)) | 1)
    filled = np.where(finite, values, -np.inf)
    local_max = filled == ndimage.maximum_filter(filled, size=size, mode="nearest")
    candidates = np.argwhere(local_max & finite & (values > threshold))
    if not len(candidates):
        return empty

    from shapely.geometry import Point

    inverse = Transformer.from_crs(epsg, 4326, always_xy=True)
    residual = signed if basis == "residual_tmi" else grids.get("residual_tmi")
    analytic = grids.get("analytic_signal")
    tilt = grids.get("tilt_derivative")
    vertical = grids.get("first_vertical_derivative")
    rows: list[dict[str, Any]] = []
    for row, column in candidates:
        easting = float(eastings[column])
        northing = float(northings[row])
        if not boundary_union.covers(Point(easting, northing)):
            continue
        amplitude = float(values[row, column])
        residual_value = _cell(residual, row, column)
        rows.append(
            {
                "easting_m": easting,
                "northing_m": northing,
                "analytic_signal_nt_m": _cell(analytic, row, column),
                "residual_tmi_nt": residual_value,
                "polarity": (
                    "negative"
                    if math.isfinite(residual_value) and residual_value < 0
                    else "positive"
                ),
                "tilt_deg": _cell(tilt, row, column),
                "first_vertical_derivative_nt_m": _cell(vertical, row, column),
                "footprint_m": _footprint(values, row, column, amplitude, spacing),
                "strength": "high" if amplitude >= strong else "moderate",
                "pick_basis": basis,
                "_amplitude": amplitude,
            }
        )
    if not rows:
        return empty
    frame = pd.DataFrame(rows).sort_values("_amplitude", ascending=False)
    frame = _one_pick_per_anomaly(frame.reset_index(drop=True))
    dropped = max(0, len(frame) - max_picks)
    frame = frame.head(max_picks).reset_index(drop=True)
    frame["rank"] = np.arange(1, len(frame) + 1)
    frame["anomaly_id"] = [f"AN-{index:03d}" for index in frame["rank"]]
    longitude, latitude = inverse.transform(
        frame["easting_m"].to_numpy(), frame["northing_m"].to_numpy()
    )
    frame["longitude"] = np.round(longitude, 6)
    frame["latitude"] = np.round(latitude, 6)
    frame["block_id"] = _block_ids(frame, coverage)
    frame["qualification"] = INTERPRETATION_CAVEAT
    frame = frame.drop(columns="_amplitude")[list(PICK_COLUMNS)]
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        frame,
        geometry=gpd.points_from_xy(frame["easting_m"], frame["northing_m"]),
        crs=f"EPSG:{epsg}",
    ).assign(threshold_value=threshold, **{DROPPED_COLUMN: dropped})


def pick_levels(values, *, signed: bool, sigma: float = 3.0) -> tuple[float, float]:
    """The magnitude a cell must exceed to be picked, and the one at which a pick is strong.

    The spread a pick must stand clear of is the robust standard deviation of ``values``:
    ``MAD_TO_SD`` times their median absolute deviation. On Gaussian noise alone, three of them
    leave 0.27 % of the cells above the threshold. An anomaly over a minority of the cells
    hardly moves the deviation, so it does not raise the threshold it is picked against; one
    whose flanks fill the grid is most of the spread, and stands less clear of it.

    A ``signed`` residual is picked on its magnitude, measured from the zero its detrending
    left, so the threshold is ``sigma`` deviations; any other grid (the analytic signal, which
    is never negative) is picked ``sigma`` deviations above its median. A pick is strong at
    twice the distance.
    """

    values = np.asarray(values, dtype=float)
    middle = float(np.median(values))
    spread = MAD_TO_SD * float(np.median(np.abs(values - middle)))
    if not math.isfinite(spread) or spread <= 0:
        spread = float(np.std(values)) or 1.0
    base = 0.0 if signed else middle
    return base + sigma * spread, base + 2.0 * sigma * spread


def _one_pick_per_anomaly(frame):
    """Keep the strongest pick on each anomaly and drop the shoulders of the same one.

    The local-maximum filter runs at five cells, which on a 10 m grid is 50 m, so a body a few
    hundred metres across offers several maxima and gets listed several times over. A pick
    within half of a stronger pick's own half-amplitude width is that pick's shoulder, not
    another body; six rows on one anomaly crowd the sheet and make the labels unreadable.
    ``frame`` must already be in descending order of amplitude.
    """

    kept: list[int] = []
    eastings = frame["easting_m"].to_numpy(float)
    northings = frame["northing_m"].to_numpy(float)
    footprints = frame["footprint_m"].to_numpy(float)
    for index in range(len(frame)):
        shoulder = False
        for other in kept:
            reach = footprints[other] / 2.0
            if not math.isfinite(reach) or reach <= 0:
                continue
            if (
                math.hypot(eastings[index] - eastings[other], northings[index] - northings[other])
                < reach
            ):
                shoulder = True
                break
        if not shoulder:
            kept.append(index)
    return frame.iloc[kept]


def _remove_plane(values: np.ndarray, transform, coverage=None) -> np.ndarray:
    """Subtract a first-order regional surface, fitted inside each survey block on its own.

    One plane across the whole grid treats the unsurveyed ground between blocks as if it carried
    readings. Over a licence the blocks sit kilometres apart, each levelled against its own base,
    and the ramp the fit lays across the gap reaches a few hundred nT: enough to invert the sign
    of a pick and to rank a block by its datum instead of its geology. So each block gets its own
    plane, which is what an anomaly against the local background means for a survey block.

    Every finite cell is assigned to a block, not only the cells inside a coverage polygon: the
    grid runs a buffer past the outermost line, and leaving that fringe on a different plane from
    the data it borders would put a step along the edge and pick the step as an anomaly.
    """

    finite = np.isfinite(values)
    blocks = _block_labels(values.shape, transform, coverage, finite)
    if blocks is None:
        return _plane_removed(values, finite, transform)
    result = np.array(values, dtype=float)
    for label in np.unique(blocks[finite]):
        block = finite & (blocks == label)
        if block.sum() >= 3:
            result[block] = _plane_removed(values, block, transform)[block]
    return result


def _block_labels(shape, transform, coverage, finite: np.ndarray):
    """Index of the survey block each finite cell belongs to, or None if there is one block.

    A cell inside a coverage polygon takes that block; the rest take the block whose extent lies
    nearest, so a buffer fringe stays with the data it came from.
    """

    if coverage is None or getattr(coverage, "empty", True) or len(coverage) < 2:
        return None

    import rasterio.features
    from shapely.geometry import mapping

    geometries = [g for g in coverage.geometry if g is not None and not g.is_empty]
    if len(geometries) < 2:
        return None
    labels = np.full(shape, -1, dtype=int)
    for index, geometry in enumerate(geometries):
        inside = np.flipud(
            rasterio.features.rasterize(
                [(mapping(geometry), 1)],
                out_shape=shape,
                transform=transform,
                fill=0,
                dtype="uint8",
            ).astype(bool)
        )
        labels[inside & (labels < 0)] = index
    loose = finite & (labels < 0)
    if loose.any():
        eastings, northings = grid_axes(shape, transform)
        xx, yy = np.meshgrid(eastings, northings)
        best = np.full(shape, np.inf)
        for index, geometry in enumerate(geometries):
            x0, y0, x1, y1 = geometry.bounds
            dx = np.maximum(np.maximum(x0 - xx, 0.0), xx - x1)
            dy = np.maximum(np.maximum(y0 - yy, 0.0), yy - y1)
            distance = dx * dx + dy * dy
            closer = loose & (distance < best)
            best[closer] = distance[closer]
            labels[closer] = index
    return labels


def _plane_removed(values: np.ndarray, fit_on: np.ndarray, transform) -> np.ndarray:
    """``values`` less the least-squares plane through the cells ``fit_on`` selects."""

    if fit_on.sum() < 3:
        return values
    eastings, northings = grid_axes(values.shape, transform)
    xx, yy = np.meshgrid(eastings - eastings.mean(), northings - northings.mean())
    rows, columns = np.nonzero(fit_on)
    if len(rows) > 200_000:
        step = len(rows) // 200_000 + 1
        rows, columns = rows[::step], columns[::step]
    design = np.column_stack([xx[rows, columns], yy[rows, columns], np.ones(len(rows))])
    coefficients, *_ = np.linalg.lstsq(design, values[rows, columns], rcond=None)
    plane = coefficients[0] * xx + coefficients[1] * yy + coefficients[2]
    return values - plane


def _pick_basis(grids: dict[str, np.ndarray]) -> str:
    for basis in ("residual_tmi", "analytic_signal"):
        if basis in grids:
            return basis
    raise MagneticCampaignError("anomaly picking needs a residual_tmi or analytic_signal grid")


GROUND_BLOCK_ID = "GROUND"
GROUND_PICK_PREFIX = "GN-"


def pick_with_ground_survey(
    grids,
    transform,
    boundary,
    *,
    epsg: int,
    coverage=None,
    ground_grids=None,
    ground_transform=None,
    ground_coverage=None,
    **kwargs,
):
    """Airborne picks, plus walking-survey picks on the ground the aircraft never flew.

    A walking magnetometer reads at the surface, so one body gives a far larger amplitude
    there than it does at flight height; picking both grids over the same ground would list
    that body twice with two irreconcilable numbers. The ground grid therefore contributes
    only outside the flown coverage, which is where it adds something no flight recorded.
    Ground picks are numbered GN-nnn against the airborne AN-nnn and the merged table is
    ordered by residual amplitude, so the strongest anomaly leads whichever system found it.
    """

    import geopandas as gpd
    import pandas as pd

    picks = pick_anomalies(grids, transform, boundary, epsg=epsg, coverage=coverage, **kwargs)
    if not ground_grids or ground_transform is None:
        return picks
    ground = pick_anomalies(
        ground_grids,
        ground_transform,
        boundary,
        epsg=epsg,
        coverage=ground_coverage,
        **kwargs,
    )
    if len(ground) and ground_coverage is not None and len(ground_coverage):
        # The grid runs a line buffer beyond the walk; a pick out there is interpolated.
        walked = ground_coverage.geometry.union_all().buffer(float(ground_transform.a))
        ground = ground[ground.geometry.within(walked)]
    if len(ground) and coverage is not None and len(coverage):
        ground = ground[~ground.geometry.within(coverage.geometry.union_all())]
    if not len(ground):
        return picks
    ground = ground.assign(
        block_id=GROUND_BLOCK_ID,
        pick_basis="ground_" + ground["pick_basis"].astype(str),
        anomaly_id=[f"{GROUND_PICK_PREFIX}{index:03d}" for index in range(1, len(ground) + 1)],
    )
    merged = pd.concat([picks, ground], ignore_index=True)
    amplitude = merged["residual_tmi_nt"].abs()
    if "analytic_signal_nt_m" in merged:
        amplitude = amplitude.fillna(merged["analytic_signal_nt_m"].abs())
    order = amplitude.fillna(0.0).sort_values(ascending=False).index
    merged = _one_pick_per_anomaly(merged.loc[order].reset_index(drop=True))
    merged = merged.reset_index(drop=True)
    merged["rank"] = np.arange(1, len(merged) + 1)
    # Suppression can drop a pick from either system, so both families are numbered again:
    # a table that runs AN-001, AN-003 reads as a missing anomaly rather than a tidy one.
    from_ground = merged["block_id"] == GROUND_BLOCK_ID
    merged.loc[from_ground, "anomaly_id"] = [
        f"{GROUND_PICK_PREFIX}{index:03d}" for index in range(1, int(from_ground.sum()) + 1)
    ]
    merged.loc[~from_ground, "anomaly_id"] = [
        f"AN-{index:03d}" for index in range(1, int((~from_ground).sum()) + 1)
    ]
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        merged, geometry="geometry", crs=picks.crs or f"EPSG:{epsg}"
    )


def pick_summary(picks, grids: dict[str, np.ndarray]) -> dict[str, float | int | str]:
    basis = _pick_basis(grids)
    summary: dict[str, float | int | str] = {
        "anomaly_picks": int(len(picks)),
        "anomaly_pick_basis": basis,
        "anomaly_regional_removed": "first-order plane" if basis == "residual_tmi" else "none",
        "anomaly_picks_high": int((picks["strength"] == "high").sum()) if len(picks) else 0,
        # A merged table holds the picks of two systems, each cut at the cap on its own grid.
        "anomaly_picks_dropped_by_cap": (
            int(picks.groupby("pick_basis")[DROPPED_COLUMN].first().sum())
            if len(picks) and DROPPED_COLUMN in picks
            else 0
        ),
        "anomaly_pick_qualification": INTERPRETATION_CAVEAT,
    }
    if len(picks) and "block_id" in picks:
        ground = int((picks["block_id"] == GROUND_BLOCK_ID).sum())
        if ground:
            summary["anomaly_picks_ground_survey"] = ground
    if len(picks) and "threshold_value" in picks:
        # Each system has its own robust threshold and a merged table holds both; report
        # the one belonging to the grids this summary describes.
        own = picks
        if "pick_basis" in picks:
            matching = picks[picks["pick_basis"] == basis]
            own = matching if len(matching) else picks
        threshold = float(own["threshold_value"].iloc[0])
        if math.isfinite(threshold):
            summary["anomaly_threshold"] = threshold
    return summary


def _empty_picks(epsg: int):
    import geopandas as gpd
    import pandas as pd

    frame = pd.DataFrame({column: pd.Series(dtype="object") for column in PICK_COLUMNS})
    return gpd.GeoDataFrame(frame, geometry=[], crs=f"EPSG:{epsg}")  # ty: ignore[no-matching-overload]


def _cell(grid, row: int, column: int) -> float:
    if grid is None:
        return float("nan")
    value = float(np.asarray(grid)[row, column])
    return value if math.isfinite(value) else float("nan")


def _footprint(
    values: np.ndarray, row: int, column: int, amplitude: float, spacing: float
) -> float:
    """Width over which the amplitude stays above half its peak, averaged over both axes."""

    half = amplitude / 2.0
    extents = []
    for axis_values, centre in ((values[row, :], column), (values[:, column], row)):
        left = centre
        while (
            left - 1 >= 0 and math.isfinite(axis_values[left - 1]) and axis_values[left - 1] >= half
        ):
            left -= 1
        right = centre
        while (
            right + 1 < len(axis_values)
            and math.isfinite(axis_values[right + 1])
            and axis_values[right + 1] >= half
        ):
            right += 1
        extents.append((right - left + 1) * spacing)
    return float(np.mean(extents))


def _block_ids(frame, coverage) -> list[str]:
    if coverage is None or getattr(coverage, "empty", True) or "block_id" not in coverage:
        return [""] * len(frame)
    from shapely.geometry import Point

    labels = []
    for easting, northing in zip(frame["easting_m"], frame["northing_m"], strict=True):
        point = Point(easting, northing)
        hit = coverage.loc[coverage.geometry.covers(point), "block_id"]
        if hit.empty:
            hit = coverage.iloc[[coverage.geometry.distance(point).idxmin()]]["block_id"]
        labels.append(str(hit.iloc[0]))
    return labels
