"""Pick discrete magnetic anomalies from the interpretation grids.

The pick is made on the reduction to the pole where the run accepted the induced-magnetisation
assumption it rests on, and otherwise on the analytic signal, which peaks over a body and depends
far less on the direction of its magnetisation (``pick_anomalies``). A total-field anomaly at a
mid-latitude inclination is a high beside a low, both offset from the body, and picking it lists
one body twice. Each pick is attributed with the residual field, analytic signal, tilt and
vertical derivative at the same cell, a footprint estimate, the sign of the residual field's
larger lobe around it (``polarity``, flagged where it opposes the inducing field's sign), and
geographic coordinates so it can be located in the field. A pick stands more than three robust
standard deviations clear of its background (``pick_levels``), and every such pick is kept.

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
    "dominant_lobe_nt",
    "remanence_indicated",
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
#: The inducing inclination, in degrees either side of the equator, from which a compact body
#: more magnetic than its surroundings and magnetised by induction alone gives a total-field
#: anomaly whose larger lobe is a high (Blakely 1995, ch. 12). The sign does not follow the
#: hemisphere: the induced anomaly is the field direction's quadratic form, unchanged when the
#: field is reversed, so it is a high under a field inclined 60 degrees up as under one inclined
#: 60 degrees down. Nearer the equator an induced body's anomaly is dominated by its low.
POLARITY_MIN_INCLINATION_DEG = 45.0
REMANENCE_BASIS = (
    "A pick whose larger residual-field lobe within its footprint is a low under a field "
    "inclined 45 degrees or more, up or down, has the sign a compact body more magnetic than its "
    "surroundings, magnetised by the present field alone, does not give. It is a sign "
    "observation with more than one cause: remanent magnetisation opposed to the present field, "
    "a body less magnetic than its surroundings, or a lobe cut off by the grid's edge or "
    "overlapped by a neighbour's; the sign alone does not tell them apart, and a dominant high "
    "does not rule remanence out (Blakely 1995, Potential Theory in Gravity and Magnetic "
    "Applications, ch. 12; Clark 1997, AGSO J. Aust. Geol. Geophys. 17(2):83-103)."
)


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
    rtp_supported: bool = False,
    inclination_deg: float | None = None,
):
    """Every anomaly above the pick threshold, ranked, as a GeoDataFrame (possibly empty).

    The grid picked (:func:`_pick_basis`) is the reduction to the pole where the run accepted
    the induced-magnetisation assumption it rests on (``rtp_supported``), else the analytic
    signal, whose peaks sit over a body's edges and top and move far less with the direction of
    its magnetisation than the total field's, not at all for a 2-D body (Nabighian 1972; Roest,
    Verhoef & Pilkington 1992; Li 2006, Geophysics 71:L13-L16). A total-field anomaly at a
    mid-latitude inclination is a high beside a low, both offset from the body, so picking it
    lists one body twice and neither pick over it. Every pick is kept; how many a sheet names is the
    sheet's business, not the table's.

    ``polarity`` is the sign of the larger lobe of the plane-detrended residual field within
    the pick's footprint (``dominant_lobe_nt``), and ``remanence_indicated`` marks a dominant low
    under a field inclined at least ``POLARITY_MIN_INCLINATION_DEG`` up or down, a sign
    observation with several causes (``REMANENCE_BASIS``).
    """

    import geopandas as gpd
    import pandas as pd
    from pyproj import Transformer
    from scipy import ndimage

    basis = _pick_basis(grids, rtp_supported=rtp_supported)
    signed = np.asarray(grids[basis], dtype=float)
    if basis != "analytic_signal":
        # A residual still carries the regional level IGRF did not remove; a body then shows as a
        # dip in |residual| instead of a peak. Take a first-order surface out before picking.
        signed = _remove_plane(signed, transform, coverage)
    values = np.abs(signed) if basis != "analytic_signal" else signed
    spacing = float(transform.a)
    eastings, northings = grid_axes(values.shape, transform)
    boundary_union = boundary.geometry.union_all()
    finite = np.isfinite(values)
    empty = _empty_picks(epsg)
    if not finite.any():
        return empty

    threshold, strong = pick_levels(signed[finite], signed=basis != "analytic_signal", sigma=sigma)

    separation = min_separation_m if min_separation_m is not None else max(5.0 * spacing, 50.0)
    size = max(3, int(round(separation / spacing)) | 1)
    filled = np.where(finite, values, -np.inf)
    local_max = filled == ndimage.maximum_filter(filled, size=size, mode="nearest")
    candidates = np.argwhere(local_max & finite & (values > threshold))
    if not len(candidates):
        return empty

    from shapely.geometry import Point

    inverse = Transformer.from_crs(epsg, 4326, always_xy=True)
    residual = grids.get("residual_tmi")
    detrended = (
        None if residual is None else _remove_plane(np.asarray(residual), transform, coverage)
    )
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
        footprint = _footprint(values, row, column, amplitude, spacing)
        lobe = _dominant_lobe(detrended, row, column, max(footprint, separation) / spacing)
        rows.append(
            {
                "easting_m": easting,
                "northing_m": northing,
                "analytic_signal_nt_m": _cell(analytic, row, column),
                "residual_tmi_nt": _cell(residual, row, column),
                "polarity": "negative" if math.isfinite(lobe) and lobe < 0 else "positive",
                "dominant_lobe_nt": lobe,
                "remanence_indicated": _remanence_indicated(lobe, inclination_deg),
                "tilt_deg": _cell(tilt, row, column),
                "first_vertical_derivative_nt_m": _cell(vertical, row, column),
                "footprint_m": footprint,
                "strength": "high" if amplitude >= strong else "moderate",
                "pick_basis": basis,
                "_amplitude": amplitude,
            }
        )
    if not rows:
        return empty
    frame = pd.DataFrame(rows).sort_values("_amplitude", ascending=False)
    frame = _one_pick_per_anomaly(frame.reset_index(drop=True)).reset_index(drop=True)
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
    ).assign(threshold_value=threshold)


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


def _pick_basis(grids: dict[str, np.ndarray], *, rtp_supported: bool = False) -> str:
    """The grid anomalies are picked on (:func:`pick_anomalies`)."""

    order = ("reduced_to_pole",) if rtp_supported else ()
    for basis in (*order, "analytic_signal", "residual_tmi"):
        if basis in grids:
            return basis
    raise MagneticCampaignError("anomaly picking needs a residual_tmi or analytic_signal grid")


def _dominant_lobe(residual, row: int, column: int, radius_cells: float) -> float:
    """The detrended residual of larger magnitude, high or low, within ``radius_cells``."""

    if residual is None:
        return float("nan")
    reach = max(1, int(math.ceil(radius_cells)))
    window = np.asarray(residual)[
        max(0, row - reach) : row + reach + 1, max(0, column - reach) : column + reach + 1
    ]
    if not np.isfinite(window).any():
        return float("nan")
    high, low = float(np.nanmax(window)), float(np.nanmin(window))
    return high if high >= -low else low


def _remanence_indicated(lobe: float, inclination_deg: float | None) -> bool:
    """Whether the dominant lobe is a low under a steep field, up or down (see
    ``REMANENCE_BASIS``)."""

    if inclination_deg is None or not math.isfinite(lobe) or lobe == 0:
        return False
    if abs(float(inclination_deg)) < POLARITY_MIN_INCLINATION_DEG:
        return False
    return bool(lobe < 0)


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
        **{**kwargs, "rtp_supported": False},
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


def pick_summary(
    picks, grids: dict[str, np.ndarray], *, rtp_supported: bool = False
) -> dict[str, float | int | str]:
    basis = _pick_basis(grids, rtp_supported=rtp_supported)
    summary: dict[str, float | int | str] = {
        "anomaly_picks": int(len(picks)),
        "anomaly_pick_basis": basis,
        "anomaly_regional_removed": "none" if basis == "analytic_signal" else "first-order plane",
        "anomaly_picks_high": int((picks["strength"] == "high").sum()) if len(picks) else 0,
        "anomaly_picks_negative": (
            int((picks["polarity"] == "negative").sum()) if len(picks) else 0
        ),
        "anomaly_picks_remanence_indicated": (
            int(picks["remanence_indicated"].astype(bool).sum())
            if len(picks) and "remanence_indicated" in picks
            else 0
        ),
        "anomaly_remanence_basis": REMANENCE_BASIS,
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
