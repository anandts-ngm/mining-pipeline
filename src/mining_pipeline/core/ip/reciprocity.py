"""Observed DC reciprocity diagnostics; no inferred or invented reciprocal readings."""

from __future__ import annotations

import numpy as np


def electrode_keys(frame) -> tuple[list[tuple], list[int], int]:
    """Each reading's electrodes as a key that its reciprocal reverses, its polarity, and the
    count of readings with a remote electrode of unknown position.

    A key is ``(scope, source, receiver)``, each pair sorted, so the reciprocal of a reading
    keyed ``(scope, s, r)`` is keyed ``(scope, r, s)``, and ``sign`` times its transfer
    resistance is the same quantity whichever way round its pairs were recorded. A remote
    electrode is keyed as :func:`reciprocal_diagnostics` describes."""

    keys, signs = [], []
    at_infinity = 0
    infinity = float("inf")
    for row in frame.to_dict("records"):
        # Each electrode as (x, y, z, which): ``which`` names a remote whose position the key
        # cannot hold, and is blank for one keyed by its position.
        ends: dict[str, tuple[float, float, float, str]] = {}
        line = str(row.get("line_id", "line"))
        unknown = False
        for end in "abmn":
            remote = end in "bn" and row[f"remote_{end}"]
            # Frames of lines without a declaration hold no flag, or a blank once concatenated.
            flag = row.get(f"remote_{end}_located", False)
            located = remote and isinstance(flag, bool | np.bool_) and bool(flag)
            if remote and not located:
                ends[end] = (infinity, infinity, infinity, line)
                unknown = True
            elif located and f"e_{end}" not in row:
                ends[end] = (infinity, infinity, infinity, f"{line} declared {end}")
            else:
                axes = (
                    (f"e_{end}", f"n_{end}", f"z_{end}_terrain")
                    if f"e_{end}" in row
                    else (f"x_{end}", f"y_{end}", f"z_{end}")
                )
                x, y, z = (round(float(row.get(key, 0)), 3) for key in axes)
                ends[end] = (x, y, z, "")
        source = (ends["a"], ends["b"])
        receiver = (ends["m"], ends["n"])
        sign = (-1 if source[0] > source[1] else 1) * (-1 if receiver[0] > receiver[1] else 1)
        scope = "world" if "e_a" in row else str(row.get("line_id", "line"))
        key = (scope, tuple(sorted(source)), tuple(sorted(receiver)))
        keys.append(key)
        signs.append(sign)
        at_infinity += unknown
    return keys, signs, at_infinity


def reciprocal_diagnostics(frame):
    """Attach symmetric reciprocal errors, keeping current/potential polarity consistent.

    Coordinates use mapped positions when present and line-scoped chainages otherwise.
    Repeated direct readings use their median for comparison but remain separate observations.

    A reciprocal swaps the same four electrodes, so a remote electrode is keyed by where it
    stands. One placed at a declared position (``geometry.place_remote_electrodes``) is keyed
    by that position where the frame holds it, and else as its line's declared B or N, which
    pairs with nothing across the swap since the frame cannot say whether the two stand
    together. One of unknown position is taken at infinity, as the forward model takes it, but
    only within its own line: another line's remote is another electrode.
    """
    result = frame.copy()
    keys, signs, at_infinity = electrode_keys(frame)
    grouped = {}
    for row, key, sign in zip(frame.to_dict("records"), keys, signs, strict=True):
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
        "readings_with_remote_at_infinity": at_infinity,
        "remote_electrodes": (
            "a placed remote is keyed by its position; one of unknown position is taken at "
            "infinity within its own line only"
        ),
        "use": "Diagnostic only; uncertainties and data selection are not changed. Unmeasured reciprocals remain absent.",
    }
