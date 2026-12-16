"""Repeat acquisitions of an IP line: which receiver file is the line, and how far a repeat departs.

A crew sometimes re-measures part of a line and downloads it as a second receiver file beside
the first (at Nergui Undur ``HRG-1_davtalt.bin``, "davtalt" being Mongolian for repeat). A repeat
is recognised by its electrode geometry, not its name: every quadripole it holds was measured in
the line's own receiver file. It is compared with the line and never inverted beside it, so a
repeat file adds no reading to the inversion, and the differences between the two measurements
are an empirical check on the error model.

A quadripole the line's own file measured more than once still enters the fit once per reading,
each as an observation of its own: the misfit target counts them all, and a repeated reading
shares its geometry, its contacts and its timing with the others. ``repetition`` records how far
that carries a fit's misfit (IP-03); weighting the repeats as one observation is a change of the
statistical method, left to the owner.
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


def repetition(frame, settings) -> dict[str, dict[str, Any]]:
    """How much of each fit (``dc``, ``ip``) of ``frame``'s fitted readings rests on repeated
    quadripoles: the readings fitted (those with a normalised residual), the distinct
    quadripoles among them (by line and electrode chainages, ``quadripoles``), and the fit's
    objective normalised misfit as fitted, every reading one observation, beside the same
    misfit with each quadripole one observation, its readings sharing one vote.

    A diagnostic of a fit already made, not a fit: the status reads every reading. How much
    information a repeat adds is estimated from the frame's own repeats and reciprocals
    (:func:`error_components`, under its stated model); no weighting of the fit follows from it.
    """

    keys = quadripoles(frame)
    lines = frame["line_id"].astype(str).tolist() if "line_id" in frame else [""] * len(frame)
    numbered: dict[tuple, int] = {}
    identity = np.array(
        [
            numbered.setdefault((line, *key), len(numbered))
            for line, key in zip(lines, keys, strict=True)
        ],
        dtype=int,
    )
    record: dict[str, dict[str, Any]] = {}
    for fit, column in (("dc", "dc_normalised_residual"), ("ip", "ip_normalised_residual")):
        residual = frame[column].to_numpy(float) if column in frame else np.zeros(0)
        fitted = np.isfinite(residual)
        _, group, counts = np.unique(identity[fitted], return_inverse=True, return_counts=True)
        terms = settings.data_objective(residual[fitted])
        votes = 1.0 / counts[group] if group.size else np.zeros(0)
        as_fitted = float(np.sqrt(terms.mean())) if terms.size else None
        one_vote = float(np.sqrt((terms * votes).sum() / votes.sum())) if terms.size else None
        record[fit] = {
            "error_components": error_components(frame, fit),
            "readings": int(fitted.sum()),
            "quadripoles": int(counts.size),
            "readings_in_repeated_quadripoles": int(counts[counts > 1].sum()),
            "most_readings_of_one_quadripole": int(counts.max()) if counts.size else 0,
            "objective_normalised_rms": as_fitted,
            "objective_normalised_rms_one_vote_per_quadripole": one_vote,
            "within_tolerance_one_vote_per_quadripole": (
                bool(one_vote <= settings.maximum_nrms) if one_vote is not None else None
            ),
        }
    return record


#: The value each fit's readings are compared by, and whether as a share of its magnitude: the
#: transfer resistance times its polarity (``reciprocity.electrode_keys``), the chargeability
#: in mV/V, which the polarity does not change.
_COMPARED = {"dc": ("r_ohm", True), "ip": ("m_mv_v", False)}


def error_components(frame, fit: str) -> dict[str, Any]:
    """How much of a reading's error its repeats share, from the readings' own repeats and
    their reciprocals, and so how many independent observations a fit's readings hold.

    A reading's error is taken as a part its quadripole's repeats share (contacts, geometry,
    the setting-up, ``shared_sigma``) and a part each reading has alone (``repeat_sigma``). The
    repeats of one quadripole (exact copies of a reading left out, since a copy is the same
    measurement stored twice) differ by the second part only, so their pooled scatter about
    their mean measures it. A reciprocal, the same four electrodes with source and receiver
    swapped, reads the same transfer resistance under other contacts and timing, so its
    quadripole's shared error is its own: the variance of the difference between the means of
    a quadripole and its reciprocal is ``2 shared^2 + repeat^2 (1/n_1 + 1/n_2)``, which gives
    the shared part. With ``rho`` the shared part's share of a reading's variance, ``n``
    readings of one quadripole hold ``n / (1 + (n - 1) rho)`` independent observations
    (``effective_observations``): ``n`` for independent repeats, one for a shared error.

    A diagnostic: the fit counts every reading, and the model (a shared error the reciprocal
    does not share, the same for every quadripole of the fit) is an assumption the readings do
    not test."""

    from .reciprocity import electrode_keys

    column, relative = _COMPARED[fit]
    record: dict[str, Any] = {"compared": column, "relative": relative}
    if column not in frame or not len(frame):
        return {**record, "status": "NOT_ASSESSED", "reason": f"no {column} in the readings"}
    keys, signs, _ = electrode_keys(frame)
    values = frame[column].to_numpy(float) * (np.asarray(signs, float) if relative else 1.0)
    use = frame.get(f"use_{fit}")
    usable = np.isfinite(values) & (
        np.ones(len(frame), bool) if use is None else np.asarray(use, bool)
    )
    measured = [name for name in _MEASURED if name in frame]
    stored = frame[measured].to_numpy(float) if measured else values[:, None]
    groups: dict[tuple, list[int]] = {}
    copies = 0
    for row in np.flatnonzero(usable):
        members = groups.setdefault(keys[row], [])
        if any(np.array_equal(stored[row], stored[other], equal_nan=True) for other in members):
            copies += 1
            continue
        members.append(int(row))

    def scaled(members):
        group = values[members]
        scale = float(np.mean(np.abs(group))) if relative else 1.0
        return group / scale if scale > 0 else None

    squares, freedom = 0.0, 0
    for members in groups.values():
        group = scaled(members) if len(members) > 1 else None
        if group is not None:
            squares += float(np.sum((group - group.mean()) ** 2))
            freedom += len(group) - 1
    repeat = squares / freedom if freedom else None
    differences, repeat_parts = [], []
    for key, members in groups.items():
        partner = (key[0], key[2], key[1])
        if key[1] == key[2] or partner not in groups or not key < partner:
            continue
        first, second = values[members].mean(), values[groups[partner]].mean()
        scale = (abs(first) + abs(second)) / 2.0 if relative else 1.0
        if scale <= 0:
            continue
        differences.append((first - second) / scale)
        repeat_parts.append(1.0 / len(members) + 1.0 / len(groups[partner]))
    counts = np.array([len(members) for members in groups.values()], dtype=float)
    record.update(
        readings=int(usable.sum()),
        copies_of_readings=copies,
        quadripoles=len(groups),
        repeat_degrees_of_freedom=freedom,
        reciprocal_pairs=len(differences),
        repeat_sigma=None if repeat is None else float(np.sqrt(repeat)),
    )
    if repeat is None or not differences:
        return {
            **record,
            "status": "NO_REPEATS" if repeat is None else "NO_RECIPROCALS",
            "shared_sigma": None,
            "shared_correlation": None,
            "effective_observations": None,
        }
    excess = float(np.mean(np.square(differences)) - repeat * np.mean(repeat_parts))
    shared = max(excess / 2.0, 0.0)
    rho = shared / (shared + repeat) if shared + repeat > 0 else 0.0
    return {
        **record,
        "status": "ESTIMATED",
        "shared_sigma": float(np.sqrt(shared)),
        "shared_correlation": float(rho),
        "effective_observations": float(np.sum(counts / (1.0 + (counts - 1.0) * rho))),
    }
