"""Navigation values at retained magnetic sampling times."""

from __future__ import annotations

import numpy as np


def interpolate_navigation_speed(frame, *, maximum_gap_s: float = 2.0):
    """Fill speed on interpolated positions only between adjacent navigation fixes."""
    result = frame.copy()
    result["speed_interpolated"] = False
    if "LocationSource" not in frame or "SpeedOverGround" not in frame:
        return result
    fixes = (
        frame.loc[frame["LocationSource"].eq("G"), ["timestamp", "SpeedOverGround"]]
        .dropna()
        .sort_values("timestamp")
        .drop_duplicates("timestamp")
    )
    if len(fixes) < 2:
        return result
    origin = fixes["timestamp"].iloc[0]
    times = (frame["timestamp"] - origin).dt.total_seconds().to_numpy(float)
    fix_times = (fixes["timestamp"] - origin).dt.total_seconds().to_numpy(float)
    right = np.searchsorted(fix_times, times, side="right").clip(1, len(fixes) - 1)
    left = right - 1
    eligible = (
        frame["LocationSource"].eq("I").to_numpy()
        & frame["SpeedOverGround"].isna().to_numpy()
        & np.isfinite(times)
        & (times >= fix_times[left])
        & (times <= fix_times[right])
        & (fix_times[right] - fix_times[left] <= maximum_gap_s)
    )
    result.loc[eligible, "SpeedOverGround"] = np.interp(
        times[eligible], fix_times, fixes["SpeedOverGround"].to_numpy(float)
    )
    result.loc[eligible, "speed_interpolated"] = True
    return result
