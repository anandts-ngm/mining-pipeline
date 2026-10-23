"""One processing record per onboard analysis, placed in time and space by the streams sharing its clock.

An onboard analysis sums consecutive one-second spectra (normalization links each to its first
spectrum). A record is placed at the middle of those spectra on the instrument clock, plus a
declared lag. Whether a spectrum's stamp marks the start or the end of its second is not
documented, so the middle carries up to half a second (about 2 m at survey speed) of ambiguity
until a lag test on lines flown in opposite directions settles it. GNSS position and air
pressure/temperature are interpolated at that time; the laser clearance is the mean of the valid
ranges logged with the summed spectra themselves.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from pyproj import Transformer

from mining_pipeline.core.datasets.normalized_data import NormalizedData
from mining_pipeline.core.radiometrics.normalization import STABILISED_BIN_KEV, STABILISED_FIRST_BIN

#: IAEA total-count window (IAEA-TECDOC-1363, Table 3.1), in keV.
TC_WINDOW_KEV = (400.0, 2810.0)
#: Peak centroid windows for the stabilisation check, in keV, with the peaks' energies.
STABILISATION_PEAKS = {"k40": (1380.0, 1550.0, 1460.8), "tl208": (2500.0, 2730.0, 2614.5)}
_SAMPLE_TOLERANCE_MS = 600


def _float(values) -> np.ndarray:
    return pd.to_numeric(pd.Series(values), errors="coerce").to_numpy(dtype=float, na_value=np.nan)


def _interpolate(times: np.ndarray, source_times: np.ndarray, values: np.ndarray, gap_ms: float):
    """Linear interpolation that refuses to bridge a gap longer than ``gap_ms`` between samples."""

    keep = np.isfinite(source_times) & np.isfinite(values)
    source_times, values = source_times[keep], values[keep]
    out = np.full(len(times), np.nan)
    if len(source_times) < 2:
        return out
    order = np.argsort(source_times, kind="stable")
    source_times, values = source_times[order], values[order]
    after = np.clip(np.searchsorted(source_times, times, side="left"), 1, len(source_times) - 1)
    before = after - 1
    inside = (times >= source_times[0]) & (times <= source_times[-1])
    bridged = (source_times[after] - source_times[before]) <= gap_ms
    usable = inside & bridged & np.isfinite(times)
    out[usable] = np.interp(times[usable], source_times, values)
    return out


def _nearest(times: np.ndarray, source_times: np.ndarray, values: np.ndarray, tolerance_ms: float):
    out = np.full(len(times), np.nan)
    if not len(source_times):
        return out
    order = np.argsort(source_times, kind="stable")
    source_times, values = source_times[order], values[order]
    index = np.clip(np.searchsorted(source_times, times), 1, len(source_times) - 1)
    pick = np.where(
        np.abs(times - source_times[index - 1]) <= np.abs(source_times[index] - times),
        index - 1,
        index,
    )
    close = np.abs(source_times[pick] - times) <= tolerance_ms
    out[close] = values[pick][close]
    return out


def along_track(times: np.ndarray, x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Distance flown from the first positioned record, in time order; NaN where unpositioned.

    Across a GNSS gap the step is the straight line between the fixes either side. A straight
    line is never longer than the path flown, so two records within some distance of each other
    along the track are at least as close on the ground.
    """

    order = np.argsort(times, kind="stable")
    xs, ys = np.asarray(x, dtype=float)[order], np.asarray(y, dtype=float)[order]
    placed = np.isfinite(xs) & np.isfinite(ys)
    sorted_along = np.full(len(order), np.nan)
    if placed.any():
        steps = np.hypot(np.diff(xs[placed]), np.diff(ys[placed]))
        sorted_along[placed] = np.concatenate([[0.0], np.cumsum(steps)])
    out = np.empty(len(order))
    out[order] = sorted_along
    return out


def window_counts(stabilised: pd.Series, lower_kev: float, upper_kev: float) -> np.ndarray:
    """Counts of the stabilised spectra whose 10 keV bins lie inside [lower, upper) keV."""

    first = max(STABILISED_FIRST_BIN, int(round(lower_kev / STABILISED_BIN_KEV)))
    last = int(round(upper_kev / STABILISED_BIN_KEV))
    return np.array([float(np.sum(item[first:last])) for item in stabilised])


def stabilisation_peaks(analysis: pd.DataFrame) -> dict[str, float]:
    """Net-count centroids of the K-40 and Tl-208 peaks in a recording's summed stabilised spectra."""

    valid = analysis[analysis.analysis_valid.astype(bool)]
    if valid.empty:
        return {name: float("nan") for name in STABILISATION_PEAKS}
    total = np.sum(
        np.vstack([np.asarray(item, dtype=float) for item in valid.stabilised_spectrum]), axis=0
    )
    energies = (np.arange(len(total)) + 0.5) * STABILISED_BIN_KEV
    centroids = {}
    for name, (lower, upper, _) in STABILISATION_PEAKS.items():
        inside = (energies >= lower) & (energies < upper)
        inside[:STABILISED_FIRST_BIN] = False
        counts, centres = total[inside], energies[inside]
        # A straight background between the window's edge bins leaves the peak's net counts.
        background = np.interp(
            centres, [centres[0], centres[-1]], [counts[:2].mean(), counts[-2:].mean()]
        )
        net = np.clip(counts - background, 0, None)
        centroids[name] = (
            float(np.sum(centres * net) / np.sum(net)) if net.sum() > 0 else float("nan")
        )
    return centroids


def analysis_records(
    data: NormalizedData,
    *,
    target_epsg: int,
    lag_ms: float = 0.0,
    position_gap_s: float = 2.0,
) -> pd.DataFrame:
    """One row per onboard analysis of a normalized recording, with position, clearance and air."""

    analysis = data.frame("analysis").reset_index(drop=True)
    gnss = data.frame("gnss")
    laser = data.frame("laser")
    atmosphere = data.frame("atmosphere")
    stamps = _float(analysis.unit_time_ms)
    realtime = _float(analysis.realtime_s)
    count = np.where(np.isfinite(realtime), np.maximum(1, np.round(realtime)), 1)
    first = _float(analysis.first_spectrum_unit_time_ms)
    linked = np.isfinite(first)
    start = np.where(linked, first, stamps)
    centre = start + (count - 1) / 2 * 1000.0 + lag_ms
    fixes = gnss[gnss.fix_valid.astype(bool)]
    fix_times = _float(fixes.unit_time_ms)
    gap = position_gap_s * 1000.0
    latitude = _interpolate(centre, fix_times, _float(fixes.latitude_deg), gap)
    longitude = _interpolate(centre, fix_times, _float(fixes.longitude_deg), gap)
    transformer = Transformer.from_crs(4326, target_epsg, always_xy=True)
    x, y = transformer.transform(longitude, latitude)
    half = count / 2 * 1000.0
    before_x, before_y = transformer.transform(
        _interpolate(centre - half, fix_times, _float(fixes.longitude_deg), gap),
        _interpolate(centre - half, fix_times, _float(fixes.latitude_deg), gap),
    )
    after_x, after_y = transformer.transform(
        _interpolate(centre + half, fix_times, _float(fixes.longitude_deg), gap),
        _interpolate(centre + half, fix_times, _float(fixes.latitude_deg), gap),
    )
    east = np.asarray(after_x) - np.asarray(before_x)
    north = np.asarray(after_y) - np.asarray(before_y)
    speed = np.hypot(east, north) / (2 * half / 1000.0)
    heading = np.degrees(np.arctan2(east, north)) % 360.0
    valid_ranges = laser[laser.range_valid.astype(bool)]
    range_times, ranges = _float(valid_ranges.unit_time_ms), _float(valid_ranges.range_m)
    samples = (
        np.column_stack(
            [
                _nearest(start + step * 1000.0, range_times, ranges, _SAMPLE_TOLERANCE_MS)
                for step in range(int(np.nanmax(count)) if len(count) else 1)
            ]
        )
        if len(analysis)
        else np.empty((0, 1))
    )
    # Only the seconds the analysis actually summed contribute to its clearance.
    steps = np.arange(samples.shape[1])[None, :]
    samples = np.where(steps < count[:, None], samples, np.nan)
    clearance_samples = np.isfinite(samples).sum(axis=1)
    clearance = np.full(len(analysis), np.nan)
    has = clearance_samples > 0
    clearance[has] = np.nanmean(samples[has], axis=1)
    air_times = _float(atmosphere.unit_time_ms)
    livetime = _float(analysis.livetime_s)
    tc_counts = window_counts(analysis.stabilised_spectrum, *TC_WINDOW_KEV)
    accuracy = _nearest(centre, fix_times, _float(fixes.horizontal_accuracy_m), gap)
    records = pd.DataFrame(
        {
            "recording": data.metadata["recording"],
            "export": data.metadata["export"],
            "analysis_line": analysis.line.to_numpy(dtype=np.int64),
            "unit_time_ms": stamps,
            "first_spectrum_unit_time_ms": first,
            "spectra_in_window": count.astype(int),
            "linked_to_spectra": linked,
            "centre_time_ms": centre,
            "latitude_deg": latitude,
            "longitude_deg": longitude,
            "x": np.asarray(x, dtype=float),
            "y": np.asarray(y, dtype=float),
            "horizontal_accuracy_m": accuracy,
            "orthometric_height_m": _interpolate(
                centre, fix_times, _float(fixes.orthometric_height_m), gap
            ),
            "horizontal_speed_m_s": speed,
            "heading_deg": heading,
            "along_track_m": along_track(centre, np.asarray(x), np.asarray(y)),
            "clearance_m": clearance,
            "clearance_samples": clearance_samples.astype(int),
            "pressure_hpa": _interpolate(centre, air_times, _float(atmosphere.pressure_hpa), gap),
            "housing_temperature_c": _interpolate(
                centre, air_times, _float(atmosphere.temperature_c), gap
            ),
            "realtime_s": realtime,
            "livetime_s": livetime,
            "total_counts": _float(analysis.total_counts),
            "above_range_cps": _float(analysis.above_range_counts) / livetime,
            "stabilisation_quality": _float(analysis.stabilisation_quality),
            "stabilisation_gain_a1": _float(analysis.stabilisation_gain_a1),
            "analysis_valid": analysis.analysis_valid.to_numpy(dtype=bool),
            "tc_cps": tc_counts / livetime,
            "tc_sigma_cps": np.sqrt(np.clip(tc_counts, 0, None)) / livetime,
        }
    )
    for nuclide in ("k40", "u238", "th232", "cs137"):
        records[f"{nuclide}_bq_kg"] = _float(analysis[f"{nuclide}_bq_kg"])
        records[f"{nuclide}_sigma_bq_kg"] = _float(analysis[f"{nuclide}_sigma_bq_kg"])
    for name, value in stabilisation_peaks(analysis).items():
        records[f"recording_{name}_centroid_kev"] = value
    return records
