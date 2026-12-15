"""A heading correction measured from a flown survey's own readings, and the run's check of it.

A total-field sensor carried on a platform reads its own magnetisation as well as the earth's,
and how much depends on the direction it is flown in: the heading error. A survey contractor
compensates it from a calibration flight (a cloverleaf over one point, a manoeuvre test and its
figure of merit). Where no such compensation was delivered, a licence may declare a correction
measured from the survey itself, between lines flown in opposite directions
(``decision_acceptance.checked_measured_heading_compensation``). It is a measured acceptance,
never vendor-validated compensation: the campaign records it as ``measured``, and its check is
the run's own readings.

The correction is the declared difference split evenly between opposite headings, so it moves no
level the survey's opposite lines share: a reading flown on track ``t`` (clockwise from north)
takes ``-(east_west/2) sin t - (north_south/2) cos t``, the north-south term only where it was
established. It is applied before the base correction and levelling, to the readings and to both
sides of every crossover alike, and only to readings taken on the days the declaration holds for.

The check (:func:`check`) measures the heading error left in each flown block from its own
adjacent lines, on the field before levelling: a line flown one way along the block's axis is
compared with the lines beside it, and if those were flown the other way a heading error shows as
a level step between them. It is measured before and after the correction. Levelling would take
the step out of every tied line, so the field before levelling is the one that shows it, and a
block whose lines no crossover reaches (none of its readings entered the crossovers the
correction was measured from) is a test out of sample. The heading error left in each heading is
half the step between opposite headings, which the declared tolerance bounds (Geoscience Australia
Record 2023/04, section 10.7: heading error compensated to +-1 nT or less).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np

#: The campaign manifest key and ``ProcessingState.comparisons`` name of the check.
NAME = "heading_compensation"
#: Lines are compared with their neighbours in pieces this long along the block's axis, the
#: piece the 23 November 2026 Nergui Undur investigation used (two cells of the 10 m grid).
PIECE_M = 20.0
#: A neighbour counts when it lies this far across the axis, in the line's own measured spacing:
#: nearer than a quarter is a repeat of the line, and beyond two a line is missing on that side
#: as well as the one the gap already skips. A judgement.
NEIGHBOUR_SPACINGS = (0.25, 2.0)
#: A line is compared over at least this many pieces (200 m), so one anomaly does not set it.
MIN_PIECES = 10
#: A line counts towards the heading difference only where its neighbours were flown the other way
#: on at least about half of the comparison: the share of its interpolated neighbours' direction
#: that differs from its own (1 when both were flown the other way, 0.5 when one was).
MIN_OPPOSITION = 0.4
#: The fewest lines of each direction a block's heading difference is measured from.
MIN_LINES_PER_DIRECTION = 3
METHOD = (
    "each flown block's production lines are cut into 20 m pieces along the block's axis and the "
    "median field of each line in each piece is compared with its two neighbours across the "
    "axis (within 0.25-2 of its own line spacing), interpolated to its position; a line's step "
    "is the median over at least 10 pieces, and divided by how far its neighbours were flown the "
    "other way along the axis it estimates the difference between the two directions (forward "
    "minus reverse, forward pointing east of north); the block's difference is the median over "
    "lines whose neighbours were flown the other way for at least 0.4 of the comparison, with a "
    "standard error of 1.2533 x 1.4826 x their median absolute deviation over the root of their "
    "number. It is measured on the field before levelling (base- and IGRF-corrected), without "
    "and with the measured correction; the heading error left in each heading is half the "
    "difference after it, against the declared tolerance"
)
#: Why the internal harmonic fit (``corrections.heading_diagnostic``) is no evidence either way.
HARMONIC_FIT_NOTE = (
    "diagnostic only: the harmonic fit regresses each reading less the running median of the 201 "
    "readings around it on the sines and cosines of its track, so a heading error that is "
    "constant along a line is taken out with the median before the fit sees it; on Nergui "
    "Undur's flown readings a synthetic east-west error of 4.4 nT moved its peak-to-peak from "
    "0.39 to 0.59 nT (23 November 2026), so its small value does not show that no heading "
    "correction is needed"
)


def correction_nt(track_deg, declaration: dict[str, Any]) -> np.ndarray:
    """The declared correction for readings flown on ``track_deg`` (clockwise from north)."""

    track = np.radians(np.asarray(track_deg, dtype=float))
    east_west = float(declaration["east_west_nt"])
    north_south = declaration.get("north_south_nt")
    correction = -0.5 * east_west * np.sin(track)
    if north_south is not None:
        correction = correction - 0.5 * float(north_south) * np.cos(track)
    return correction


def apply(frame, declaration: dict[str, Any] | None):
    """``frame`` with the declared correction added to its platform correction, and the counts
    of the readings it reached, of those taken outside the days it holds for and of those with
    no track; ``frame`` unchanged and no counts where nothing is declared.

    The frame holds ``platform_correction_nt`` and ``platform_corrected_nt``
    (``corrections.apply_vendor_compensation``); the correction joins both and is kept on its own
    as ``heading_correction_nt``.
    """

    import pandas as pd

    if declaration is None:
        return frame, {}
    result = frame.copy()
    track = pd.to_numeric(result.get("track_deg"), errors="coerce").to_numpy(float)
    day = pd.to_datetime(result["timestamp_utc"], utc=True, format="mixed").dt.strftime("%Y-%m-%d")
    inside = (
        day.ge(str(declaration["valid_from"])) & day.le(str(declaration["valid_until"]))
    ).to_numpy(bool)
    tracked = np.isfinite(track)
    reached = inside & tracked
    correction = np.where(reached, correction_nt(np.where(tracked, track, 0.0), declaration), 0.0)
    result["heading_correction_nt"] = correction
    result["platform_correction_nt"] = result["platform_correction_nt"].to_numpy(float) + correction
    result["platform_corrected_nt"] = result["platform_corrected_nt"].to_numpy(float) + correction
    return result, {
        "readings": len(result),
        "corrected": int(reached.sum()),
        "outside_validity": int((~inside).sum()),
        "without_track": int((inside & ~tracked).sum()),
    }


def _axis_deg(azimuths: np.ndarray, weights: np.ndarray) -> float:
    """The lines' common axis, from 0 to 180 degrees (east of north first), by
    ``orientation_statistics.axial_mean``. A block whose lines cancel exactly, or have no
    length, has no axis to split its two directions by, and is refused."""

    from mining_pipeline.core.geology.orientation_statistics import axial_mean

    mean, _ = axial_mean(azimuths, weights, angle_from="sums")
    if math.isnan(mean):
        raise ValueError("the block's line directions cancel or have no length: no axis")
    return mean


def adjacent_line_difference(observations, lines, column: str) -> list[dict[str, Any]]:
    """Each flown block's difference between its two directions along its axis, measured from
    its adjacent lines in ``column`` (:data:`METHOD`)."""

    import pandas as pd

    records = []
    production = lines
    if "line_role" in lines:
        production = lines.loc[lines["line_role"].astype(str).eq("production")]
    for block_id, block_lines in production.groupby(production["block_id"].astype(str)):
        azimuth = block_lines["azimuth_deg"].to_numpy(float)
        length = block_lines["length_m"].to_numpy(float) if "length_m" in block_lines else None
        weights = np.ones(len(block_lines)) if length is None else np.nan_to_num(length, nan=0.0)
        axis = _axis_deg(azimuth, weights)
        record: dict[str, Any] = {"block_id": block_id, "axis_deg": axis}
        line_ids = block_lines["line_id"].astype(str).to_numpy()
        sign = 0.5 * np.cos(np.radians(azimuth - axis))
        spacing = (
            block_lines["line_spacing_m"].to_numpy(float)
            if "line_spacing_m" in block_lines
            else np.full(len(block_lines), np.nan)
        )
        finite = spacing[np.isfinite(spacing) & (spacing > 0)]
        if not finite.size:
            records.append({**record, "lines": 0, "reason": "no measured line spacing"})
            continue
        spacing = np.where(np.isfinite(spacing) & (spacing > 0), spacing, float(np.median(finite)))
        own = observations.loc[observations["line_id"].astype(str).isin(set(line_ids))]
        values = pd.to_numeric(own[column], errors="coerce").to_numpy(float)
        keep = np.isfinite(values)
        if not keep.any():
            records.append({**record, "lines": 0, "reason": f"no finite {column}"})
            continue
        a = math.radians(axis)
        east = own["easting_m"].to_numpy(float)[keep]
        north = own["northing_m"].to_numpy(float)[keep]
        pieces = pd.DataFrame(
            {
                "piece": np.floor((east * math.sin(a) + north * math.cos(a)) / PIECE_M),
                "line": own["line_id"].astype(str).to_numpy()[keep],
                "across": east * math.cos(a) - north * math.sin(a),
                "value": values[keep],
            }
        )
        pieces = (
            pieces.groupby(["piece", "line"], sort=False)
            .agg(value=("value", "median"), across=("across", "median"))
            .reset_index()
            .sort_values(["piece", "across"], kind="stable")
        )
        pieces["sign"] = pieces["line"].map(dict(zip(line_ids, sign, strict=True)))
        pieces["spacing"] = pieces["line"].map(dict(zip(line_ids, spacing, strict=True)))
        grouped = pieces.groupby("piece", sort=False)
        before = {name: grouped[name].shift(1) for name in ("value", "across", "sign")}
        after = {name: grouped[name].shift(-1) for name in ("value", "across", "sign")}
        gap_before = pieces["across"] - before["across"]
        gap_after = after["across"] - pieces["across"]
        low, high = NEIGHBOUR_SPACINGS
        near = (
            gap_before.gt(low * pieces["spacing"])
            & gap_before.lt(high * pieces["spacing"])
            & gap_after.gt(low * pieces["spacing"])
            & gap_after.lt(high * pieces["spacing"])
        )
        weight_before = gap_after / (gap_before + gap_after)
        weight_after = gap_before / (gap_before + gap_after)
        pieces["step"] = pieces["value"] - (
            weight_before * before["value"] + weight_after * after["value"]
        )
        pieces["opposition"] = pieces["sign"] - (
            weight_before * before["sign"] + weight_after * after["sign"]
        )
        compared = pieces.loc[near.fillna(False).to_numpy(bool)]
        per_line = compared.groupby("line").agg(
            pieces=("step", "size"),
            step=("step", "median"),
            opposition=("opposition", "median"),
            sign=("sign", "first"),
        )
        per_line = per_line.loc[per_line["pieces"].ge(MIN_PIECES)]
        forward = per_line["sign"].gt(0)
        stripe = (
            float(per_line.loc[forward, "step"].median() - per_line.loc[~forward, "step"].median())
            if forward.any() and (~forward).any()
            else math.nan
        )
        opposed = per_line.loc[per_line["opposition"].abs().ge(MIN_OPPOSITION)]
        ratio = (opposed["step"] / opposed["opposition"]).to_numpy(float)
        forward_lines = int(opposed["sign"].gt(0).sum())
        reverse_lines = int(opposed["sign"].lt(0).sum())
        measured = (
            forward_lines >= MIN_LINES_PER_DIRECTION and reverse_lines >= MIN_LINES_PER_DIRECTION
        )
        difference = float(np.median(ratio)) if measured else math.nan
        error = (
            1.2533 * 1.4826 * float(np.median(np.abs(ratio - difference))) / math.sqrt(len(ratio))
            if measured
            else math.nan
        )
        records.append(
            {
                **record,
                "lines": len(per_line),
                "forward_lines": forward_lines,
                "reverse_lines": reverse_lines,
                "stripe_nt": stripe,
                "difference_nt": difference,
                "difference_standard_error_nt": error,
                "reason": ""
                if measured
                else (
                    f"fewer than {MIN_LINES_PER_DIRECTION} lines of each direction have "
                    "neighbours flown the other way"
                ),
            }
        )
    return records


@dataclass
class HeadingCheck:
    """The measured correction as a run applied it, and its check against the run's own lines."""

    declaration: dict[str, Any]
    applied: dict[str, int]
    blocks: list[dict[str, Any]]
    passed: bool
    finding: str
    #: The crossovers' misfit before and after levelling, filled in once the survey is levelled.
    levelling: dict[str, Any] = field(default_factory=dict)

    @property
    def checks(self) -> dict[str, bool]:
        return {"measured_heading_compensation": self.passed}

    @property
    def metrics(self) -> dict[str, Any]:
        measured = [block for block in self.blocks if block.get("measured")]
        return {
            "platform_compensation": "measured",
            "heading_compensation_east_west_nt": float(self.declaration["east_west_nt"]),
            "heading_compensation_north_south_applied": self.declaration.get("north_south_nt")
            is not None,
            "heading_compensation_corrected_observations": self.applied.get("corrected", 0),
            "heading_compensation_outside_validity": self.applied.get("outside_validity", 0),
            "heading_check_blocks_measured": len(measured),
            "heading_check_largest_residual_nt": max(
                (abs(block["residual_heading_error_nt"]) for block in measured), default=math.nan
            ),
            "heading_check_tolerance_nt": float(self.declaration["tolerance_nt"]),
        }

    def note(self) -> str:
        """The data-gap sentence of the correction: what it is, what it rests on and what its
        check found."""

        declared = self.declaration
        north_south = declared.get("north_south_nt")
        terms = f"lines flown east read {declared['east_west_nt']:g} ± " + (
            f"{declared['east_west_standard_error_nt']:g} nT above lines flown west"
        )
        terms += (
            f", and north {north_south:g} ± {declared['north_south_uncertainty_nt']:g} nT above "
            "south"
            if north_south is not None
            else "; the north-south term was not established (up to "
            f"{declared['north_south_uncertainty_nt']:g} nT) and is not applied"
        )
        return (
            "Heading compensation is measured, not vendor-validated: the owner's declaration of "
            f"{declared['accepted_on']} ({terms}) corrected "
            f"{self.applied.get('corrected', 0):,} flown readings by their track before "
            f"levelling. Basis: {str(declared['basis']).rstrip('.')}. Limits: "
            f"{str(declared['limits']).rstrip('.')}. Check: {self.finding}."
        )

    def record_levelling(self, metrics: dict[str, Any], coverage) -> None:
        """Keep the crossovers' misfit before and after levelling, of the survey and of each
        block, with the correction applied to both sides of every crossover."""

        blocks = []
        if coverage is not None and "level_rms_after_nt" in coverage:
            for row in coverage.itertuples():
                blocks.append(
                    {
                        "block_id": str(row.block_id),
                        "verdict": str(getattr(row, "level_verdict", "")),
                        "crossovers": int(getattr(row, "level_crossovers", 0) or 0),
                        "rms_before_nt": float(getattr(row, "level_rms_before_nt", math.nan)),
                        "rms_after_nt": float(getattr(row, "level_rms_after_nt", math.nan)),
                        "tolerance_nt": float(getattr(row, "level_tolerance_nt", math.nan)),
                    }
                )
        self.levelling = {
            "crossover_rmse_before_nt": metrics.get("crossover_rmse_before_nt"),
            "crossover_rmse_after_nt": metrics.get("crossover_rmse_after_nt"),
            "level_verdict": metrics.get("level_verdict"),
            "blocks": blocks,
        }

    def sheets(self) -> dict[str, Any]:
        import pandas as pd

        return {"heading_check_blocks": pd.DataFrame(self.blocks)}

    def manifest(self) -> dict[str, Any]:
        return {
            "kind": "measured",
            "vendor_validated": False,
            "declaration": self.declaration,
            "applied": self.applied,
            "method": METHOD,
            "blocks": self.blocks,
            "levelling": self.levelling,
            "passed": self.passed,
            "finding": self.finding,
        }


def _evidence_lines(crossovers) -> set[str]:
    if crossovers is None or crossovers.empty:
        return set()
    evidence = crossovers
    if "qa_only" in crossovers:
        evidence = crossovers.loc[~crossovers["qa_only"].astype(bool)]
    return set(evidence["line_a"].astype(str)) | set(evidence["line_b"].astype(str))


def check(
    observations, lines, crossovers, declaration: dict[str, Any], applied: dict[str, int]
) -> HeadingCheck:
    """The heading error each flown block keeps before and after the declared correction.

    ``observations`` hold the corrected field before levelling (``tmi_anomaly_nt``) and the
    correction each reading took (``heading_correction_nt``). The check passes when every reading
    lies on a day the declaration holds for, at least one block was measured, and every measured
    block keeps a heading error within the tolerance in each heading.
    """

    before = observations.copy()
    before["_uncorrected"] = before["tmi_anomaly_nt"] - before["heading_correction_nt"]
    uncorrected = {
        record["block_id"]: record
        for record in adjacent_line_difference(before, lines, "_uncorrected")
    }
    tolerance = float(declaration["tolerance_nt"])
    east_west = float(declaration["east_west_nt"])
    north_south = declaration.get("north_south_nt")
    tied = _evidence_lines(crossovers)
    block_of_line = dict(
        zip(lines["line_id"].astype(str), lines["block_id"].astype(str), strict=True)
    )
    tied_blocks = {block_of_line[line] for line in tied if line in block_of_line}
    blocks = []
    for record in adjacent_line_difference(observations, lines, "tmi_anomaly_nt"):
        prior = uncorrected.get(record["block_id"], {})
        axis = math.radians(record["axis_deg"])
        applied_difference = -(
            east_west * math.sin(axis)
            + (0.0 if north_south is None else float(north_south) * math.cos(axis))
        )
        measured = math.isfinite(record.get("difference_nt", math.nan))
        residual = record["difference_nt"] / 2.0 if measured else math.nan
        blocks.append(
            {
                "block_id": record["block_id"],
                "axis_deg": record["axis_deg"],
                "out_of_sample": record["block_id"] not in tied_blocks,
                "lines_compared": record.get("lines", 0),
                "forward_lines": record.get("forward_lines", 0),
                "reverse_lines": record.get("reverse_lines", 0),
                "correction_difference_nt": applied_difference,
                "stripe_before_nt": prior.get("stripe_nt", math.nan),
                "stripe_after_nt": record.get("stripe_nt", math.nan),
                "difference_before_nt": prior.get("difference_nt", math.nan),
                "difference_before_standard_error_nt": prior.get(
                    "difference_standard_error_nt", math.nan
                ),
                "difference_after_nt": record.get("difference_nt", math.nan),
                "difference_after_standard_error_nt": record.get(
                    "difference_standard_error_nt", math.nan
                ),
                "residual_heading_error_nt": residual,
                "measured": measured,
                "within_tolerance": bool(abs(residual) <= tolerance) if measured else None,
                "reason": record.get("reason", ""),
            }
        )
    measured = [block for block in blocks if block["measured"]]
    beyond = [block for block in measured if not block["within_tolerance"]]
    outside = int(applied.get("outside_validity", 0))
    problems = []
    if outside:
        problems.append(
            f"{outside:,} readings were taken outside {declaration['valid_from']} to "
            f"{declaration['valid_until']}, the days the correction was measured for, and were "
            "not corrected"
        )
    if not measured:
        problems.append(
            "no flown block has lines of both directions beside each other to measure the heading "
            "error left"
        )
    for block in beyond:
        problems.append(
            f"{block['block_id']} keeps {block['residual_heading_error_nt']:+.2f} nT in each "
            f"heading (difference {block['difference_after_nt']:+.2f} ± "
            f"{block['difference_after_standard_error_nt']:.2f} nT), beyond ±{tolerance:g} nT"
        )
    summary = "; ".join(
        f"{block['block_id']}{' (out of sample)' if block['out_of_sample'] else ''} "
        f"{block['difference_before_nt']:+.2f} -> {block['difference_after_nt']:+.2f} ± "
        f"{block['difference_after_standard_error_nt']:.2f} nT between opposite headings, "
        f"{block['residual_heading_error_nt']:+.2f} nT in each"
        for block in measured
    )
    passed = not problems
    finding = (
        f"heading error left after the measured correction, within ±{tolerance:g} nT in each "
        f"heading in every measured block: {summary}"
        if passed
        else "the measured heading correction does not pass: "
        + "; ".join(problems)
        + (f" (measured: {summary})" if summary else "")
    )
    return HeadingCheck(
        declaration=dict(declaration),
        applied=dict(applied),
        blocks=blocks,
        passed=passed,
        finding=finding,
    )
