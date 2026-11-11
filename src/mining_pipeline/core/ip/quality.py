"""Measurement quality and uncertainty for DC and IP observations."""

from __future__ import annotations

import json
from itertools import combinations

import numpy as np

from .iris_binary import CHARGEABILITY_LIMITS_MV_V

MONOTONE_FRACTION_FLOOR = 0.5


#: The QC columns holding each reading's spread among its quadripole's readings
#: (``repeat_spreads``), written where ``repeat_uncertainty`` is set: the resistance in ohm and
#: the chargeability in mV/V. The error model takes each as the least uncertainty of the reading.
REPEAT_SPREAD_DC = "r_repeat_spread_ohm"
REPEAT_SPREAD_IP = "m_repeat_spread_mv_v"


def decay_diagnostics(frame):
    """Describe decay shape; the legacy ``physical`` column is a heuristic QC flag.

    Rising or negative windows can have instrumental, noise or physical causes. These
    diagnostics alone neither identify an artefact nor justify deleting a measurement.
    """

    import numpy as np
    import pandas as pd

    if frame is None or not len(frame) or "window_m_mv_v" not in frame:
        return pd.DataFrame(
            columns=[
                "reading",
                "windows",
                "monotone_fraction",
                "early_mv_v",
                "late_mv_v",
                "decay_ratio",
                "has_negative_window",
                "rises",
                "physical",
            ]
        )
    # Each curve is assessed at its own length. Truncating every reading to the shortest one
    # in the file would compute a twenty-window decay from two windows, collapsing its ratio
    # toward 1.0 and turning a clean decay into a borderline call; and one blank window cell
    # would make the stack ragged and lose the diagnostic for every other reading.
    curves = [_windows(value) for value in frame["window_m_mv_v"]]
    if not any(len(curve) >= 2 for curve in curves):
        raise ValueError("decay windows are absent or too short to assess")
    rows = []
    for curve in curves:
        values = np.asarray(curve, dtype=float)
        if values.size < 2:
            # A reading whose windows are missing or unreadable is reported as unassessable
            # rather than dropped: the count of readings has to keep matching the file.
            rows.append((values.size, np.nan, np.nan, np.nan, np.nan, False, False, False))
            continue
        steps = np.diff(values)
        span = max(1, min(3, values.size // 2))
        early = float(values[:span].mean())
        late = float(values[-span:].mean())
        monotone = float((steps <= 0).sum() / steps.size)
        negative = bool((values < 0).any())
        rises = bool(late > early)
        rows.append(
            (
                int(values.size),
                monotone,
                early,
                late,
                float(early / late) if late != 0 else np.nan,
                negative,
                rises,
                (not negative) and (not rises) and monotone >= MONOTONE_FRACTION_FLOOR,
            )
        )
    columns = (
        "windows",
        "monotone_fraction",
        "early_mv_v",
        "late_mv_v",
        "decay_ratio",
        "has_negative_window",
        "rises",
        "physical",
    )
    table = pd.DataFrame(rows, columns=list(columns))
    table.insert(0, "reading", list(frame.get("reading", pd.RangeIndex(len(frame)))))
    return table


def _windows(value) -> list[float]:
    """The receiver's per-window chargeabilities, however they were carried.

    ``read_elrec_bin`` serialises them as JSON so the frame stays writable to parquet, so a
    reader that has been through a round trip holds text where the parser held floats.
    """

    if isinstance(value, str):
        try:
            return [float(v) for v in json.loads(value)]
        except TypeError, ValueError:
            return []
    try:
        return [float(v) for v in value]
    except TypeError:
        return []


def _ip_standard_deviation(frame, eta_obs, settings):
    """Chargeability error from relative error, a floor and q with verified mV/V units."""

    relative = settings.ip_relative_error * np.abs(eta_obs)
    floor = settings.ip_noise_floor_mv_v / 1000.0
    if "q" in frame:
        q = np.abs(frame["q"].to_numpy(float)) / 1000.0
        q = np.where(np.isfinite(q), q, floor)
    else:
        q = np.full(np.shape(eta_obs), floor)
    if "q_unit" in frame:
        q = np.where(frame["q_unit"].to_numpy() == "mV/V", q, floor)
    else:
        q = np.full(np.shape(eta_obs), floor)
    scale = frame["ip_error_factor"].to_numpy(float) if "ip_error_factor" in frame else 1.0
    uncertainty = relative + np.maximum(q, floor)
    if REPEAT_SPREAD_IP in frame:
        # ``fmax`` keeps the error model where a reading has no repeat (a NaN spread).
        uncertainty = np.fmax(uncertainty, frame[REPEAT_SPREAD_IP].to_numpy(float) / 1000.0)
    return uncertainty * scale


def dc_standard_deviation(frame, settings):
    values = frame["r_ohm"].to_numpy(float)
    floor = max(settings.dc_noise_floor_fraction * float(np.median(np.abs(values))), 1e-12)
    uncertainty = np.hypot(settings.dc_relative_error * np.abs(values), floor)
    if REPEAT_SPREAD_DC in frame:
        uncertainty = np.fmax(uncertainty, frame[REPEAT_SPREAD_DC].to_numpy(float))
    if "r_std_ohm" in frame:
        supplied = frame["r_std_ohm"].to_numpy(float)
        uncertainty = np.where(np.isfinite(supplied) & (supplied > 0), supplied, uncertainty)
    return uncertainty, floor


def repeat_spreads(frame, *, line_id=None) -> tuple[np.ndarray, np.ndarray]:
    """Each reading's spread among the readings of its quadripole on its line: the standard
    deviation (one degree of freedom taken by their mean) of the resistance of those in the DC
    fit (``use_dc``) and of the chargeability of those in the IP fit (``use_ip``), NaN for a
    reading measured once. A frame without a ``line_id`` column is one line, ``line_id``."""

    import pandas as pd

    from .repeats import quadripoles

    lines = (
        frame["line_id"].astype(str).to_list()
        if "line_id" in frame
        else [str(line_id)] * len(frame)
    )
    key = pd.Series(
        [(line, *position) for line, position in zip(lines, quadripoles(frame), strict=True)],
        index=frame.index,
    ).astype(str)
    found = []
    for column, used in (("r_ohm", "use_dc"), ("m_mv_v", "use_ip")):
        values = frame[column].where(frame[used].astype(bool)).astype(float)
        spread = values.groupby(key).transform(lambda group: group.std(ddof=1))
        counted = values.groupby(key).transform("count")
        found.append(np.where(frame[used].astype(bool) & (counted > 1), spread, np.nan))
    return found[0], found[1]


def full_scale_chargeability(frame) -> np.ndarray:
    """Readings at either limit of the receiver's range, an overload the flag can miss."""

    if "m_mv_v" not in frame:
        return np.zeros(len(frame), bool)
    lower, upper = CHARGEABILITY_LIMITS_MV_V
    values = frame["m_mv_v"].to_numpy(float)
    # The limits are stored as float32, which reads back as -299.98999 and 999.98999.
    return (values <= lower + 0.005) | (values >= upper - 0.005)


def declared_exclusions(frame, settings, line_id=None):
    """Readings whose current injection is excluded by declaration, and each one's reason.

    A reading belongs to the line in its ``line_id`` column, or to ``line_id`` when the frame
    holds one line. Its injection is matched by the chainage of current electrode A.
    """

    excluded = np.zeros(len(frame), bool)
    reasons = np.full(len(frame), "", dtype=object)
    if not settings.excluded_injections:
        return excluded, reasons
    lines = (
        frame["line_id"].astype(str).to_numpy()
        if "line_id" in frame
        else np.full(len(frame), "" if line_id is None else str(line_id), dtype=object)
    )
    current = frame["x_a"].to_numpy(float)
    for declaration in settings.excluded_injections:
        own = lines == declaration.line
        if not own.any():
            continue
        for position in declaration.current_electrodes_m:
            matched = own & np.isclose(current, position, rtol=0.0, atol=0.01)
            if not matched.any():
                raise ValueError(
                    f"{declaration.line}: no reading has its current electrode at "
                    f"{position:g} m, so the declared exclusion does not describe this line"
                )
            excluded |= matched
            reasons[matched] = declaration.reason
    return excluded, reasons


def assess_readings(readings, settings, *, line_id=None):
    """Record QC decisions for every datum; decay-shape warnings increase IP uncertainty.

    ``line_id`` names the line of a frame without a ``line_id`` column, for the declared
    exclusions (`InversionSettings.excluded_injections`).
    """
    frame = readings.copy().reset_index(drop=True)
    valid_dc = np.isfinite(frame["r_ohm"].to_numpy(float))
    if "iab_ma" in frame:
        current = frame["iab_ma"].to_numpy(float)
        valid_dc &= np.isfinite(current) & (np.abs(current) > 0)
    overload = (
        frame["overload"].fillna(False).to_numpy(bool)
        if "overload" in frame
        else np.zeros(len(frame), bool)
    )
    # The primary voltage of a reading whose decay hit a limit was taken in the same
    # overloaded cycle, so its resistance is excluded with its chargeability.
    full_scale = full_scale_chargeability(frame) & ~overload
    valid_dc &= ~overload & ~full_scale
    mapped = any(f"e_{end}" in frame for end in "abmn")
    coordinates = ("e_{}", "n_{}", "z_{}_terrain") if mapped else ("x_{}", "y_{}", "z_{}")
    if mapped and any(
        template.format(end) not in frame for end in "abmn" for template in coordinates
    ):
        raise ValueError("Incomplete mapped electrode coordinates")
    for end in "abmn":
        remote = (
            frame[f"remote_{end}"].to_numpy(bool) if end in "bn" else np.zeros(len(frame), bool)
        )
        for template in coordinates:
            column = template.format(end)
            if column in frame:
                valid_dc &= remote | np.isfinite(frame[column].to_numpy(float))
    # Distinct chainages can map to identical surveyed positions. Use the forward
    # problem's geometry: collocated pairs are singular or define a zero-length dipole.
    coincident = np.zeros(len(frame), bool)
    for first, second in combinations("abmn", 2):
        remote = np.zeros(len(frame), bool)
        for end in (first, second):
            if end in "bn":
                remote |= frame[f"remote_{end}"].to_numpy(bool)
        distance2 = sum(
            (
                frame[template.format(first)].to_numpy(float)
                - frame[template.format(second)].to_numpy(float)
            )
            ** 2
            for template in coordinates
            if template.format(first) in frame and template.format(second) in frame
        )
        coincident |= ~remote & (distance2 <= 1e-12)
    valid_dc &= ~coincident
    low_voltage = np.zeros(len(frame), bool)
    if "vp_mv" in frame:
        voltage = np.abs(frame["vp_mv"].to_numpy(float))
        low_voltage = np.isfinite(voltage) & (voltage <= settings.minimum_primary_voltage_mv)
        # The resistance is this voltage over the current, so a voltage too small to trust
        # removes the resistance with the chargeability. Sant ST-L1's eight readings below 1 mV
        # give 0.006 to 2.6 ohm m on a line that reads about 200 ohm m elsewhere.
        valid_dc &= np.isfinite(voltage) & ~low_voltage
    declared, declared_reasons = declared_exclusions(frame, settings, line_id)
    valid_dc &= ~declared
    valid_ip = valid_dc & np.isfinite(frame["m_mv_v"].to_numpy(float))
    frame["use_dc"], frame["use_ip"] = valid_dc, valid_ip
    frame["qc_reason"] = np.where(
        ~valid_dc,
        "invalid_dc_or_geometry",
        np.where(~valid_ip, "invalid_chargeability", ""),
    )
    frame.loc[low_voltage, "qc_reason"] = "primary_voltage_below_minimum"
    frame.loc[overload, "qc_reason"] = "receiver_overload"
    frame.loc[full_scale, "qc_reason"] = "chargeability_full_scale"
    frame.loc[coincident, "qc_reason"] = "coincident_electrodes"
    frame.loc[declared, "qc_reason"] = "declared_exclusion"
    frame["declared_exclusion_reason"] = declared_reasons
    frame["decay_assessed"] = False
    frame["decay_warning"] = False
    if "window_m_mv_v" in frame:
        try:
            decay = decay_diagnostics(frame)
        except ValueError:
            decay = None
        if decay is not None and len(decay):
            assessed = (decay["windows"].to_numpy() >= 2) & np.isfinite(
                decay["early_mv_v"].to_numpy()
            )
            if "windows_ms" in frame:
                assessed &= np.asarray(
                    [sum(v > 0 for v in _windows(w)) >= 2 for w in frame["windows_ms"]]
                )
            frame["decay_assessed"] = assessed
            frame["decay_warning"] = assessed & ~decay["physical"].to_numpy(bool)
            frame["decay_monotone_fraction"] = decay["monotone_fraction"].to_numpy(float)
    frame["ip_error_factor"] = np.where(
        frame["decay_warning"], settings.decay_warning_error_factor, 1.0
    )
    if settings.repeat_uncertainty:
        frame[REPEAT_SPREAD_DC], frame[REPEAT_SPREAD_IP] = repeat_spreads(frame, line_id=line_id)
    frame.loc[frame["decay_warning"] & frame["use_ip"], "qc_reason"] = (
        "decay_shape_warning_downweighted"
    )
    return frame


def qc_summary(frame):
    reasons = frame["qc_reason"].astype(str)
    declared = []
    if "declared_exclusion_reason" in frame:
        excluded = frame[reasons == "declared_exclusion"]
        for reason, group in excluded.groupby("declared_exclusion_reason", sort=False):
            declared.append(
                {
                    "lines": (
                        sorted(group["line_id"].astype(str).unique()) if "line_id" in group else []
                    ),
                    "current_electrodes_m": sorted(float(x) for x in group["x_a"].unique()),
                    "readings": len(group),
                    "reason": str(reason),
                }
            )
    repeats = {}
    for column, used, unit in (
        (REPEAT_SPREAD_DC, "use_dc", "ohm"),
        (REPEAT_SPREAD_IP, "use_ip", "mV/V"),
    ):
        if column in frame:
            spread = frame.loc[frame[used].astype(bool), column].to_numpy(float)
            spread = spread[np.isfinite(spread)]
            repeats[column] = {
                "readings_with_repeats": int(spread.size),
                "unit": unit,
                "p50": float(np.median(spread)) if spread.size else None,
                "p95": float(np.percentile(spread, 95)) if spread.size else None,
            }
    return {
        **({"repeat_spreads": repeats} if repeats else {}),
        "input_readings": len(frame),
        "dc_used": int(frame["use_dc"].sum()),
        "ip_used": int(frame["use_ip"].sum()),
        "decays_assessed": int(frame["decay_assessed"].sum()),
        "decay_warnings": int(frame["decay_warning"].sum()),
        "readings_by_reason": {
            str(reason): int(count)
            for reason, count in sorted(reasons[reasons != ""].value_counts().items())
        },
        "declared_exclusions": declared,
        "policy": (
            "Invalid numerical data/geometry, primary voltages at or below the minimum, receiver "
            "overload, chargeability at either limit of the receiver's "
            f"{CHARGEABILITY_LIMITS_MV_V[0]} to {CHARGEABILITY_LIMITS_MV_V[1]} mV/V range and "
            "injections excluded by declaration, with their stated reason, are excluded; decay "
            "warnings retained with increased IP uncertainty; negative values alone are not "
            "rejected."
        ),
    }
