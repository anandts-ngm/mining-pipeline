"""Observed DC reciprocity diagnostics; no inferred or invented reciprocal readings."""

from __future__ import annotations

import numpy as np


def reciprocal_diagnostics(frame):
    """Attach symmetric reciprocal errors, keeping current/potential polarity consistent.

    Coordinates use mapped positions when present and line-scoped chainages otherwise.
    Repeated direct readings use their median for comparison but remain separate observations.
    """
    result = frame.copy()
    grouped = {}
    keys, signs = [], []
    for row in frame.to_dict("records"):
        ends = {}
        for end in "abmn":
            if end in "bn" and row[f"remote_{end}"]:
                ends[end] = (float("inf"),) * 3
            elif f"e_{end}" in row:
                ends[end] = tuple(
                    round(float(row[key]), 3)
                    for key in (f"e_{end}", f"n_{end}", f"z_{end}_terrain")
                )
            else:
                ends[end] = tuple(round(float(row.get(f"{axis}_{end}", 0)), 3) for axis in "xyz")
        source = (ends["a"], ends["b"])
        receiver = (ends["m"], ends["n"])
        sign = (-1 if source[0] > source[1] else 1) * (-1 if receiver[0] > receiver[1] else 1)
        scope = "world" if "e_a" in row else str(row.get("line_id", "line"))
        key = (scope, tuple(sorted(source)), tuple(sorted(receiver)))
        keys.append(key)
        signs.append(sign)
        if np.isfinite(row["r_ohm"]) and row.get("use_dc", True):
            grouped.setdefault(key, []).append(sign * row["r_ohm"])
    error = np.full(len(result), np.nan)
    paired = np.zeros(len(result), bool)
    for i, (key, sign) in enumerate(zip(keys, signs, strict=True)):
        if key[1] == key[2]:
            continue
        reciprocal = grouped.get((key[0], key[2], key[1]))
        direct = sign * float(result.iloc[i]["r_ohm"])
        if not reciprocal or not np.isfinite(direct) or not result.iloc[i].get("use_dc", True):
            continue
        other = float(np.median(reciprocal))
        denominator = (abs(direct) + abs(other)) / 2
        if denominator > 0:
            error[i] = abs(direct - other) / denominator
            paired[i] = True
    result["has_dc_reciprocal"] = paired
    result["dc_reciprocal_relative_error"] = error
    return result, {
        "paired_observations": int(paired.sum()),
        "observations": len(result),
        "median_relative_error": float(np.nanmedian(error)) if paired.any() else None,
        "p95_relative_error": float(np.nanpercentile(error, 95)) if paired.any() else None,
        "use": "Diagnostic only; uncertainties and data selection are not changed. Unmeasured reciprocals remain absent.",
    }
