"""Repeat acquisitions of an IP line: which receiver file is the line, and how far a repeat departs.

A crew sometimes re-measures part of a line and downloads it as a second receiver file beside
the first (at Nergui Undur ``HRG-1_davtalt.bin``, "davtalt" being Mongolian for repeat). A repeat
is recognised by its electrode geometry, not its name: every quadripole it holds was measured in
the line's own receiver file. It is compared with the line and never inverted beside it, so each
quadripole enters the inversion once, and the differences between the two measurements are an
empirical check on the error model.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np

#: Electrode chainages are compared to the centimetre: the receiver writes the sequence's
#: positions, so the same electrode is the same number in both files.
_DECIMALS = 2
#: Values the receiver measured for a reading. A repeat record carrying exactly the line's values
#: for the same quadripole is the line's own measurement stored again, not a second measurement.
_MEASURED = ("vp_mv", "iab_ma", "m_mv_v", "q")


def quadripoles(frame) -> list[tuple]:
    """Each reading's electrode chainages along the line, with a remote electrode as ``None``.

    Only the chainage identifies an electrode, as it does when the line is inverted. The
    receiver's y and z are a profile label and a typed-in elevation that crews change between
    downloads: HRG-1.bin carries y = 1 and its topography, its repeat y = 11 and z = 0.
    """

    keys = []
    for row in frame.to_dict("records"):
        keys.append(
            tuple(
                None
                if end in "bn" and bool(row.get(f"remote_{end}", False))
                else round(float(row[f"x_{end}"]), _DECIMALS)
                for end in "abmn"
            )
        )
    return keys


def _readings(path: Path):
    from .readers import read_elrec_bin

    return read_elrec_bin(path)[1]


def assign_receivers(line_id: str, files: Sequence[Path]) -> tuple[Path, tuple[Path, ...]]:
    """The line's receiver file and the repeat acquisitions beside it.

    The file named after the line is the line, as discovery has always read it; without one, the
    line is the only file holding every quadripole the others hold. Every other file must
    re-measure only quadripoles of the line. Anything else - a different line filed in the same
    folder, or a repeat that also measures new quadripoles - stays an error rather than being
    dropped or merged silently.
    """

    files = sorted(files, key=str)
    if not files:
        raise ValueError(f"{line_id}: no receiver file to assign")
    if len(files) == 1:
        return files[0], ()
    held = {path: set(quadripoles(_readings(path))) for path in files}
    named = [path for path in files if path.stem.casefold() == line_id.casefold()]
    if named:
        line = named[0]
    else:
        holding_all = [path for path in files if all(held[o] <= held[path] for o in files)]
        if len(holding_all) != 1:
            raise ValueError(
                f"{line_id}: ambiguous receiver files in {files[0].parent}: no file is named "
                f"after the line and {len(holding_all) or 'none'} of {len(files)} hold every "
                "quadripole the others measured"
            )
        line = holding_all[0]
    for path in files:
        extra = held[path] - held[line]
        if path != line and extra:
            raise ValueError(
                f"Unassigned IP acquisition {path}: {len(extra)} of its quadripoles were not "
                f"measured in {line.name}, so it is not a repeat of line {line_id}"
            )
    return line, tuple(path for path in files if path != line)


def _percentiles(values: np.ndarray) -> dict[str, float | None]:
    values = values[np.isfinite(values)]
    if not values.size:
        return {"median": None, "p90": None, "p95": None}
    return {
        "median": float(np.median(values)),
        "p90": float(np.percentile(values, 90)),
        "p95": float(np.percentile(values, 95)),
    }


def _symmetric_relative(first: np.ndarray, second: np.ndarray) -> np.ndarray:
    scale = (np.abs(first) + np.abs(second)) / 2.0
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(scale > 0, (second - first) / scale, np.nan)


def repeat_statistics(line_readings, repeat_readings) -> dict[str, Any]:
    """How the repeat's readings differ from the line's readings of the same quadripoles.

    Differences are the repeat minus the line, relative to their mean magnitude (as the
    reciprocity check measures them). Resistance stands for apparent resistivity: both
    readings of a quadripole share its geometric factor. A repeat record identical to the
    line's reading is counted as a stored copy and left out of the comparison.
    """

    line_keys = quadripoles(line_readings)
    first = {}
    for index, key in enumerate(line_keys):
        first.setdefault(key, index)
    line_rows = line_readings.reset_index(drop=True)
    repeat_rows = repeat_readings.reset_index(drop=True)
    pairs, copies, unmatched = [], 0, 0
    for index, key in enumerate(quadripoles(repeat_rows)):
        match = first.get(key)
        if match is None:
            unmatched += 1
            continue
        original, repeat = line_rows.iloc[match], repeat_rows.iloc[index]
        if all(
            name in line_rows
            and name in repeat_rows
            and float(original[name]) == float(repeat[name])
            for name in _MEASURED
        ):
            copies += 1
            continue
        pairs.append((match, index))
    matched = np.asarray(pairs, dtype=int).reshape(-1, 2)
    resistance = _symmetric_relative(
        line_rows["r_ohm"].to_numpy(float)[matched[:, 0]],
        repeat_rows["r_ohm"].to_numpy(float)[matched[:, 1]],
    )
    line_m = line_rows["m_mv_v"].to_numpy(float)[matched[:, 0]]
    repeat_m = repeat_rows["m_mv_v"].to_numpy(float)[matched[:, 1]]
    signed = resistance[np.isfinite(resistance)]
    return {
        "repeat_readings": int(len(repeat_rows)),
        "pairs": int(len(matched)),
        "quadripoles": int(len({line_keys[i] for i in matched[:, 0]})),
        "copies_of_line_readings": int(copies),
        "unmatched_readings": int(unmatched),
        "resistance_relative_difference": {
            **_percentiles(np.abs(resistance)),
            "median_signed": float(np.median(signed)) if signed.size else None,
        },
        "chargeability_relative_difference": _percentiles(
            np.abs(_symmetric_relative(line_m, repeat_m))
        ),
        "chargeability_difference_mv_v": _percentiles(np.abs(repeat_m - line_m)),
        "use": (
            "Diagnostic only: the line's own readings are inverted, the repeat is not, and no "
            "uncertainty or data selection is changed by the comparison."
        ),
    }
