"""Tie-line levelling, network joins and microlevelling of a magnetic survey.

The survey's crossovers give line offsets (:func:`level_survey`); parts of the network that no
tie joins are brought together where their lines overlap (:func:`join_network_parts`); the
gridded field is microlevelled where its corrugation exceeds the readings' noise
(:func:`refine_levelling`); and :func:`accept_levelling` judges each block's levelling and
writes what the run may claim of it. The workflow calls them in that order. The line-network
geometry and the offset solver they share with gamma-ray radiometrics live in
``core/survey_lines.py``; what a crossover's values are and how a magnetic survey is grouped
into blocks stay here and in ``corrections``.
"""

from __future__ import annotations

import json

import numpy as np

from mining_pipeline.core import survey_lines
from mining_pipeline.core.magnetics import anomalies, corrections
from mining_pipeline.core.magnetics.contracts import CampaignStage


def levelling_evidence(crossovers):
    """The crossovers that count as levelling evidence; QA-only ones stay in the record only."""

    if crossovers.empty or "qa_only" not in crossovers:
        return crossovers.copy()
    return crossovers.loc[~crossovers["qa_only"].astype(bool)].copy()


def level_survey(observations, crossovers):
    """Tie-line levelling of the survey, applied wherever its crossover network reaches.

    Vendor heading compensation is not a prerequisite: the crossovers are compared with the same
    corrections as the readings (:func:`corrections.correct_crossover_residuals`), so the line
    offsets they give are the readings' own. That holds where the base record covers only part
    of the survey too, because each side of a crossover is base-corrected exactly when a reading
    taken at its time is; a line flown outside the base record keeps its diurnal variation, and
    its offset absorbs the level part of it. The offsets are applied when they reduce the
    crossover misfit. A line no tie crosses has no offset to solve and keeps its own level; each
    part of the network is levelled about its own mean, so it stays at the level the survey
    recorded.

    The offsets are solved before the grids exist, so each crossover is weighted by its sensor
    noise alone. Whether the result is accepted is decided once the levelled field's vertical
    gradient is known (:func:`accept_levelling`).

    Returns ``(observations, offsets, metrics, reason)``. ``offsets`` is empty when nothing was
    applied, and ``reason`` then says why.
    """

    unlevelled = observations.copy()
    unlevelled["line_level_offset_nt"] = 0.0
    unlevelled["levelled_nt"] = unlevelled["tmi_anomaly_nt"]
    metrics: dict[str, object] = {"level_applied": False, "crossover_count": len(crossovers)}
    if crossovers.empty:
        return (
            unlevelled,
            {},
            metrics,
            "no crossover between a tie and a production line holds readings at a common "
            "position within the height tolerance",
        )
    solved, offsets = corrections.level_lines(observations, crossovers)
    before = survey_lines.rms(crossovers["residual_nt"])
    after = survey_lines.rms(
        survey_lines.crossover_residuals_after(crossovers, offsets, residual_column="residual_nt")
    )
    metrics["crossover_rmse_before_nt"] = before
    metrics["crossover_rmse_after_nt"] = after
    if not after < before:
        return unlevelled, {}, metrics, "the solved offsets do not reduce the crossover misfit"
    metrics["level_applied"] = True
    return solved, offsets, metrics, ""


def join_network_parts(observations, crossovers, offsets, lines, settings):
    """Tie the parts of each block's crossover network through their overlap, before gridding.

    Only a network the crossover levelling was applied to has parts to join. Every join with
    enough line and reading pairs is applied here, its parts shifted by the median of its
    ties (:func:`corrections.join_parts`); whether it is accepted is decided once the grid
    exists (:func:`refine_levelling`), as for the crossovers. Returns ``(observations,
    offsets, overlap)``, ``overlap`` being ``None`` when nothing was levelled.
    """

    if not offsets:
        return observations, offsets, None
    overlap = corrections.overlap_ties(
        observations,
        levelling_evidence(crossovers),
        lines,
        radius_m=settings.overlap_tie_radius_m,
        height_tolerance_m=settings.crossover_height_tolerance_m,
        min_line_pairs=settings.overlap_tie_min_line_pairs,
        min_reading_pairs=settings.overlap_tie_min_reading_pairs,
    )
    return corrections.join_parts(observations, offsets, overlap, accepted_only=False)


def refine_levelling(
    observations, crossovers, offsets, overlap, lines, coverage, *, gridded, settings, regrid
):
    """Accept or undo the overlap joins and microlevel lines, once the field is gridded.

    ``gridded`` is :func:`interpretation.build_interpretation_grids`'s result for
    ``observations``, and ``regrid`` grids changed readings again. A join's ties are judged
    with the gradients of the grid it was applied to (:func:`corrections.accept_overlap_ties`),
    against the tolerance the block's crossover misfit is held to on the same grid; a join not
    accepted is undone, each of its parts keeping its own level, and the field is regridded.
    Lines are then microlevelled (:func:`microlevel`).

    Returns ``(observations, offsets, overlap, gridded, microlevelled, metrics)``:
    ``microlevelled`` holds one record per microlevelled line, and ``metrics`` how far the
    final grid moved from the first under the readings microlevelling left alone.
    """

    observations = observations.copy()
    observations["microlevel_nt"] = 0.0
    first_field = gridded[0]["residual_tmi"]
    factor = float(settings.crossover_uncertainty_factor)
    evidence = levelling_evidence(crossovers) if offsets else crossovers.iloc[:0]
    if not evidence.empty:
        evidence = corrections.add_height_uncertainty(
            evidence,
            anomalies.grid_values_at(
                gridded[0]["first_vertical_derivative"],
                gridded[1],
                evidence.geometry.x,
                evidence.geometry.y,
            ),
        )
        evidence["residual_after_nt"] = survey_lines.crossover_residuals_after(
            evidence, offsets, residual_column="residual_nt"
        )
    _status, blocks = survey_lines.levelling_verdicts(
        evidence,
        lines,
        unit="nt",
        uncertainty_factor=factor,
        uncertainty_terms=corrections.CROSSOVER_UNCERTAINTY_TERMS,
    )
    if overlap is not None and overlap.joins:
        grids, transform = gridded[0], gridded[1]

        def gradient(name):
            return anomalies.grid_values_at(
                grids[name], transform, overlap.ties["easting_m"], overlap.ties["northing_m"]
            )

        overlap = corrections.accept_overlap_ties(
            overlap,
            vertical_gradient_nt_per_m=gradient("first_vertical_derivative"),
            horizontal_gradient_nt_per_m=gradient("horizontal_gradient"),
            uncertainty_factor=factor,
            block_tolerance_nt={block["block_id"]: block["tolerance_nt"] for block in blocks},
        )
        if any(join["applied"] and not join["accepted"] for join in overlap.joins):
            observations, offsets, overlap = corrections.join_parts(
                observations, offsets, overlap, accepted_only=True
            )
            gridded = regrid(observations)
    observations, gridded, microlevelled = microlevel(
        observations, lines, coverage, blocks, gridded, settings=settings, regrid=regrid
    )
    final_field = gridded[0]["residual_tmi"]
    metrics = (
        {}
        if final_field is first_field
        else _regrid_change(first_field, final_field, gridded[1], observations)
    )
    return observations, offsets, overlap, gridded, microlevelled, metrics


def _microlevel_targets(lines, coverage, blocks, settings) -> list[dict]:
    """The lines of each block to microlevel, with the block's line direction and spacing.

    Untied production lines are chosen in a block whose levelling passed: a block whose
    levelling failed, or that no tie crosses, has no tied neighbour to bring a line to. With
    ``microlevel_all_lines`` every production line of every block is chosen. The filter needs
    parallel flight lines a measured spacing apart, so all-valid surveys are not microlevelled.
    """

    if settings.survey_selection != "production_lines" or "line_spacing_m" not in coverage:
        return []
    spacing = {
        str(block_id): float(value)
        for block_id, value in zip(coverage["block_id"], coverage["line_spacing_m"], strict=True)
    }
    passed = {survey_lines.LEVEL_ACCEPTED, survey_lines.LEVEL_PARTLY_ACCEPTED}
    targets = []
    for block in blocks:
        own = lines.loc[lines["block_id"].astype(str).eq(block["block_id"])]
        production = own.loc[own["line_role"].eq("production")] if "line_role" in own else own
        line_spacing = spacing.get(block["block_id"], float("nan"))
        if production.empty or not np.isfinite(line_spacing):
            continue
        identifiers = set(production["line_id"].astype(str))
        untied = set(block["untied_lines"]) & identifiers
        if settings.microlevel_all_lines:
            chosen = identifiers
        elif settings.microlevel_untied_lines and block["verdict"] in passed:
            chosen = untied
        else:
            continue
        if chosen:
            targets.append(
                {
                    "block_id": block["block_id"],
                    "lines": sorted(chosen),
                    "untied": untied,
                    "azimuth_deg": survey_lines.dominant_axis(production),
                    "line_spacing_m": line_spacing,
                }
            )
    return targets


def microlevel(observations, lines, coverage, blocks, gridded, *, settings, regrid):
    """Microlevel lines in passes until each has converged or the pass limit is reached.

    A production line no tie crosses keeps the level it was flown at, and shows as a stripe
    when that level differs from its tied neighbours'. Each pass removes the grid's
    line-parallel corrugation (:func:`corrections.decorrugation_noise`) from the chosen lines
    (:func:`_microlevel_targets`) and from no others (:func:`corrections.microlevel_pass`), and
    the field is regridded. One pass removes only part of a line's level error, because the
    equivalent-source grid spreads a single line's offset over about two line spacings and the
    across-line high-pass keeps only its narrow part; the next pass finds part of the rest. A
    line stops once its median change falls below ``microlevel_convergence_nt``, and no line
    takes more than ``microlevel_max_passes`` passes or more than ``microlevel_limit_nt`` in all.

    Returns ``(observations, gridded, records)``, one record per line corrected: its block and
    scope (``untied``, or ``all`` for a tied line under ``microlevel_all_lines``), the summary
    of :func:`corrections.microlevel_summary`, the passes it took with each pass's median
    change, and the median corrugation left on it in the final grid.
    """

    targets = _microlevel_targets(lines, coverage, blocks, settings)
    history: dict[str, list[float]] = {line: [] for target in targets for line in target["lines"]}
    active = set(history)
    for _pass in range(settings.microlevel_max_passes if targets else 0):
        grids, transform = gridded[0], gridded[1]
        corrected = False
        for target in targets:
            chosen = [line for line in target["lines"] if line in active]
            if not chosen:
                continue
            noise = corrections.decorrugation_noise(
                grids["residual_tmi"],
                settings.grid_spacing_m,
                azimuth_deg=target["azimuth_deg"],
                line_spacing_m=target["line_spacing_m"],
            )
            observations, changes = corrections.microlevel_pass(
                observations,
                noise,
                transform,
                line_ids=chosen,
                limit_nt=settings.microlevel_limit_nt,
                min_change_nt=settings.microlevel_convergence_nt,
            )
            for line in chosen:
                if line in changes:
                    history[line].append(changes[line])
                else:
                    active.discard(line)
            corrected = corrected or bool(changes)
        if not corrected:
            break
        gridded = regrid(observations)
    records = []
    for target in targets:
        done = [line for line in target["lines"] if history[line]]
        if not done:
            continue
        noise = corrections.decorrugation_noise(
            gridded[0]["residual_tmi"],
            settings.grid_spacing_m,
            azimuth_deg=target["azimuth_deg"],
            line_spacing_m=target["line_spacing_m"],
        )
        for record in corrections.microlevel_summary(
            observations, done, limit_nt=settings.microlevel_limit_nt
        ):
            line = record["line_id"]
            own = observations.loc[observations["line_id"].astype(str).eq(line)]
            left = anomalies.grid_values_at(noise, gridded[1], own["easting_m"], own["northing_m"])
            records.append(
                {
                    "block_id": target["block_id"],
                    "scope": "untied" if line in target["untied"] else "all",
                    **record,
                    "microlevel_passes": len(history[line]),
                    "microlevel_pass_nt": history[line],
                    "microlevel_remaining_nt": float(np.nanmedian(left))
                    if np.isfinite(left).any()
                    else float("nan"),
                }
            )
    return observations, gridded, records


def _regrid_change(before, after, transform, observations) -> dict[str, float]:
    """How far regridding moved the field under the readings microlevelling left alone.

    Those readings are unchanged, so the grid under them moves only where a microlevelled
    line's stripe had spread into its neighbours, or where an overlap join was undone.
    """

    untouched = observations.loc[observations["microlevel_nt"].eq(0.0)]
    change = np.abs(
        anomalies.grid_values_at(after, transform, untouched["easting_m"], untouched["northing_m"])
        - anomalies.grid_values_at(
            before, transform, untouched["easting_m"], untouched["northing_m"]
        )
    )
    change = change[np.isfinite(change)]
    if not change.size:
        return {}
    return {
        "regrid_change_untouched_median_nt": float(np.median(change)),
        "regrid_change_untouched_p95_nt": float(np.percentile(change, 95)),
        "regrid_change_untouched_max_nt": float(np.max(change)),
    }


_LEVEL_WORDS = {
    survey_lines.LEVEL_ACCEPTED: "accepted",
    survey_lines.LEVEL_PARTLY_ACCEPTED: "partly accepted",
    survey_lines.LEVEL_REJECTED: "rejected",
    survey_lines.LEVEL_NOT_LEVELLED: "not levelled",
}


def accept_levelling(
    state,
    crossovers,
    offsets,
    lines,
    coverage,
    *,
    vertical_gradient,
    transform,
    settings,
    reason: str,
    overlap=None,
    microlevelled=(),
):
    """Whether the levelled field is accepted, line by line and block by block.

    A crossover compares two readings up to ``crossover_height_tolerance_m`` apart in height, so
    its uncertainty adds the field's change over that separation to the sensor noise: the
    absolute first vertical derivative of the gridded field in the crossover's cell times the
    height separation (:func:`corrections.add_height_uncertainty`). The derivative is the
    levelled field's, because the stripes of an unlevelled field would raise it by themselves.
    It is the gradient on the grid's prediction surface, at the block's median clearance rather
    than at each reading's own height, and the Fourier derivative treats the draped grid as
    level.

    Network parts joined by an accepted overlap tie (``overlap``, from
    :func:`refine_levelling`) count as one network. The verdicts of
    :func:`survey_lines.levelling_verdicts`, the overlap joins and the ``microlevelled`` lines go
    to the flight lines, the survey coverage, the metrics and the checks. A survey not wholly
    accepted gets a data-gap sentence, and each block a map-sheet note.

    Returns ``(crossovers, lines, coverage, notes)``: ``notes`` maps each block to its sheet
    note, and ``""`` to the merged field's note when the survey is not wholly accepted.
    """

    if not crossovers.empty:
        crossovers = corrections.add_height_uncertainty(
            crossovers,
            anomalies.grid_values_at(
                vertical_gradient, transform, crossovers.geometry.x, crossovers.geometry.y
            ),
        )
        crossovers["residual_after_nt"] = survey_lines.crossover_residuals_after(
            crossovers, offsets, residual_column="residual_nt"
        )
    evidence = levelling_evidence(crossovers)
    factor = float(settings.crossover_uncertainty_factor)
    status, blocks = survey_lines.levelling_verdicts(
        evidence,
        lines,
        unit="nt",
        uncertainty_factor=factor,
        joins=None if overlap is None else overlap.accepted_ties(),
        uncertainty_terms=corrections.CROSSOVER_UNCERTAINTY_TERMS,
    )
    beyond = _beyond_height_tolerance(crossovers, lines)
    joins = [] if overlap is None else overlap.joins
    for block in blocks:
        block["beyond_height_tolerance"] = beyond.get(block["block_id"], 0)
        block["overlap_joins"] = [
            _overlap_record(join, overlap, lines)
            for join in joins
            if join["block_id"] == block["block_id"]
        ]
        block["microlevelled_lines"] = [
            {key: value for key, value in record.items() if key != "block_id"}
            for record in microlevelled
            if record["block_id"] == block["block_id"]
        ]
    verdict = survey_lines.campaign_level_verdict(blocks)
    levelled = verdict in {survey_lines.LEVEL_ACCEPTED, survey_lines.LEVEL_PARTLY_ACCEPTED}
    complete = bool(blocks) and all(
        not block["untied_lines"] and block["network_parts"] == 1 for block in blocks
    )

    lines = lines.copy()
    identifiers = lines["line_id"].astype(str)
    for column in status.columns:
        lines[column] = identifiers.map(status[column]).to_numpy()
    lines["line_level_offset_nt"] = [float(offsets.get(line, 0.0)) for line in lines["line_id"]]
    part_of = {} if overlap is None else overlap.part_of()
    shifts = {} if overlap is None else overlap.shifts
    lines["level_part_offset_nt"] = [
        float(shifts.get(part_of.get(line, 0), 0.0)) for line in identifiers
    ]
    micro = {record["line_id"]: record for record in microlevelled}
    lines["microlevelled"] = identifiers.isin(micro).to_numpy()
    lines["microlevel_scope"] = [
        micro[line]["scope"] if line in micro else "" for line in identifiers
    ]
    for column in (
        "microlevel_nt",
        "microlevel_max_abs_nt",
        "microlevel_limited_fraction",
        "microlevel_remaining_nt",
    ):
        lines[column] = [
            float(micro[line][column]) if line in micro else float("nan") for line in identifiers
        ]
    lines["microlevel_passes"] = [
        int(micro[line]["microlevel_passes"]) if line in micro else 0 for line in identifiers
    ]
    lines["microlevel_pass_nt"] = [
        ", ".join(f"{value:+.2f}" for value in micro[line]["microlevel_pass_nt"])
        if line in micro
        else ""
        for line in identifiers
    ]
    by_block = {block["block_id"]: block for block in blocks}
    coverage = coverage.copy()
    records = [by_block.get(str(block_id), {}) for block_id in coverage["block_id"]]
    coverage["level_verdict"] = [
        record.get("verdict", survey_lines.LEVEL_NOT_LEVELLED) for record in records
    ]
    coverage["level_untied_lines"] = [
        ",".join(record.get("untied_lines", ())) for record in records
    ]
    coverage["level_network_parts"] = [record.get("network_parts", 0) for record in records]
    coverage["level_overlap_joins"] = [
        "; ".join(overlap_clause(join) for join in record.get("overlap_joins", ()))
        for record in records
    ]
    coverage["level_microlevelled_lines"] = [
        ", ".join(
            f"{line['line_id']} {line['microlevel_nt']:+.2f} nT"
            for line in record.get("microlevelled_lines", ())
            if line["scope"] == "untied"
        )
        for record in records
    ]
    coverage["level_microlevelled_all_lines"] = [
        any(line["scope"] == "all" for line in record.get("microlevelled_lines", ()))
        for record in records
    ]
    coverage["level_crossovers"] = [record.get("crossovers", 0) for record in records]
    for column, key in (
        ("level_rms_before_nt", "rms_before_nt"),
        ("level_rms_after_nt", "rms_after_nt"),
        ("level_tolerance_nt", "tolerance_nt"),
    ):
        coverage[column] = [float(record.get(key, float("nan"))) for record in records]

    def column_rms(name):
        return survey_lines.rms(survey_lines.finite_column(evidence, name))

    gradient = survey_lines.finite_column(evidence, "vertical_gradient_nt_per_m")
    untied = [line for block in blocks for line in block["untied_lines"]]
    everything = any(record["scope"] == "all" for record in microlevelled)
    scope = "all lines (opt-in)" if everything else "untied lines" if microlevelled else "none"
    state.metrics.update(
        {
            "level_verdict": verdict,
            "levelled": levelled,
            "level_network_complete": complete,
            "level_tied_lines": int(sum(block["tied_lines"] for block in blocks)),
            "level_untied_lines": ",".join(untied),
            "level_blocks": json.dumps([_finite_json(block) for block in blocks], sort_keys=True),
            "crossover_uncertainty_rms_nt": column_rms("uncertainty_nt"),
            "crossover_noise_uncertainty_rms_nt": column_rms("noise_uncertainty_nt"),
            "crossover_height_uncertainty_rms_nt": column_rms("height_uncertainty_nt"),
            "crossover_vertical_gradient_median_nt_per_m": (
                float(np.median(gradient)) if gradient.size else float("nan")
            ),
            "crossover_uncertainty_basis": (
                "sensor noise interpolated to each crossover, and the absolute first vertical "
                "derivative of the levelled field's grid at the crossover times the two "
                "readings' height separation, added in quadrature"
            ),
            "level_tolerance_nt": factor * column_rms("uncertainty_nt"),
            "crossovers_beyond_height_tolerance": int(sum(beyond.values())),
            "level_overlap_joined": int(sum(join.get("accepted", False) for join in joins)),
            "level_microlevelled_lines": ",".join(record["line_id"] for record in microlevelled),
            "microlevel_scope": scope,
            "microlevel_passes": max(
                (record["microlevel_passes"] for record in microlevelled), default=0
            ),
            "microlevel_max_passes": int(settings.microlevel_max_passes),
            "microlevel_convergence_nt": float(settings.microlevel_convergence_nt),
            "microlevel_limit_nt": float(settings.microlevel_limit_nt),
            "microlevel_method": corrections.MICROLEVEL_METHOD,
        }
    )
    if everything:
        state.metrics["microlevel_warning"] = corrections.MICROLEVEL_ALL_LINES_WARNING
        state.gaps.append(f"Microlevelling: {corrections.MICROLEVEL_ALL_LINES_WARNING}.")
    state.checks["tie_line_network_complete"] = complete
    state.checks["tie_line_leveling_passed"] = levelled
    if levelled:
        state.advance(CampaignStage.LEVELLED)
    sentences = []
    if reason:
        sentences.append(f"No tie-line levelling offsets applied: {reason}.")
    if verdict != survey_lines.LEVEL_ACCEPTED and not evidence.empty:
        sentences.append(
            f"Tie-line levelling {_LEVEL_WORDS[verdict]}: "
            + "; ".join(
                f"{block['block_id']}: {_level_account(block, settings)}"
                for block in blocks
                if block["verdict"] != survey_lines.LEVEL_ACCEPTED
            )
            + "."
        )
    if sentences:
        state.gaps.append(" ".join(sentences))
    warning = f" Note: {corrections.MICROLEVEL_ALL_LINES_WARNING}."
    notes = {
        block["block_id"]: (
            f"Tie-line levelling {_LEVEL_WORDS[block['verdict']]}: "
            f"{_level_account(block, settings)}."
            + (
                warning
                if any(line["scope"] == "all" for line in block["microlevelled_lines"])
                else ""
            )
        )
        for block in blocks
    }
    if verdict != survey_lines.LEVEL_ACCEPTED or everything:
        micro = [record["line_id"] for record in microlevelled if record["line_id"] in untied]
        own_level = [line for line in untied if line not in micro]
        notes[""] = (
            f"Tie-line levelling {_LEVEL_WORDS[verdict]}"
            + (f"; lines without a tie microlevelled: {', '.join(micro)}" if micro else "")
            + (
                f"; lines without a tie keep their own level: {', '.join(own_level)}"
                if own_level
                else ""
            )
            + "."
            + (warning if everything else "")
        )
    return crossovers, lines, coverage, notes


def _beyond_height_tolerance(crossovers, lines) -> dict[str, int]:
    """Per block, the crossovers the height tolerance keeps out of the levelling evidence."""

    if crossovers.empty or "support_status" not in crossovers:
        return {}
    block_of = dict(zip(lines["line_id"].astype(str), lines["block_id"].astype(str), strict=True))
    beyond = crossovers.loc[crossovers["support_status"].eq("different_height_comparison")]
    return beyond["line_a"].astype(str).map(block_of).value_counts().to_dict()


def _level_account(block, settings) -> str:
    """A block's levelling in clauses: its misfit against the tolerance, then what it lacks."""

    if not block["crossovers"]:
        return "no tie crosses it, so every line keeps its own level"
    within = "within" if block["rms_after_nt"] <= block["tolerance_nt"] else "beyond"
    findings = [
        f"{block['crossovers']} crossovers, misfit RMS {block['rms_before_nt']:.2f} nT before and "
        f"{block['rms_after_nt']:.2f} nT after levelling, {within} "
        f"{settings.crossover_uncertainty_factor:g} times the {block['uncertainty_rms_nt']:.2f} nT "
        "crossover uncertainty of sensor noise and height separation"
    ]
    microlevelled = {
        line["line_id"]: line
        for line in block.get("microlevelled_lines", ())
        if line["line_id"] in block["untied_lines"]
    }
    untied = [line for line in block["untied_lines"] if line not in microlevelled]
    if microlevelled:
        passes = max(record["microlevel_passes"] for record in microlevelled.values())
        findings.append(
            f"{len(microlevelled)} line(s) no tie crosses are microlevelled in up to {passes} "
            "pass(es), removing a median "
            + ", ".join(
                f"{record['microlevel_nt']:+.2f} nT from {line}"
                for line, record in microlevelled.items()
            )
            + f" (at most {settings.microlevel_limit_nt:g} nT a reading)"
        )
    if untied:
        findings.append(
            f"{len(untied)} line(s) no tie crosses keep their own level ({', '.join(untied)})"
        )
    findings.extend(overlap_clause(join) for join in block.get("overlap_joins", ()))
    if block["network_parts"] > 1:
        findings.append(
            f"the network falls into {block['network_parts']} parts that nothing joins, "
            "each levelled about its own mean as a separate sub-block (ties "
            + " | ".join(", ".join(ties) for ties in block["part_ties"])
            + ")"
        )
    if block["beyond_height_tolerance"]:
        findings.append(
            f"{block['beyond_height_tolerance']} crossover(s) beyond the "
            f"{settings.crossover_height_tolerance_m:g} m height tolerance are QA only"
        )
    return "; ".join(findings)


def _overlap_record(join, overlap, lines) -> dict:
    """An overlap join with the tie lines of its two parts and its line-pair ties."""

    roles = (
        dict(zip(lines["line_id"].astype(str), lines["line_role"].astype(str), strict=True))
        if "line_role" in lines
        else {}
    )

    def ties_of(number):
        part = overlap.parts[number - 1]
        return [line for line in part if roles.get(line) == "tie"] or part

    own = overlap.ties.loc[
        overlap.ties["part_a"].eq(join["part_a"]) & overlap.ties["part_b"].eq(join["part_b"])
    ]
    columns = [
        column
        for column in (
            "line_a",
            "line_b",
            "pairs",
            "residual_nt",
            "residual_after_nt",
            "uncertainty_nt",
            "distance_m",
            "height_separation_m",
        )
        if column in own
    ]
    return {
        **join,
        "ties_a": ties_of(join["part_a"]),
        "ties_b": ties_of(join["part_b"]),
        "shift_a_nt": float(overlap.shifts.get(join["part_a"], 0.0)),
        "shift_b_nt": float(overlap.shifts.get(join["part_b"], 0.0)),
        "line_pair_ties": own[columns].to_dict("records"),
    }


def overlap_clause(join) -> str:
    """One overlap join in words: the parts, the offset found, and whether it joined them."""

    offset = join["offset_nt"]
    measured = (
        f"the first reads {abs(offset):.2f} ± {join['standard_error_nt']:.2f} nT "
        f"{'lower' if offset < 0 else 'higher'} on {join['line_pairs']} line pairs "
        f"({join['pairs']} reading pairs"
    )
    parts = f"the parts tied by {', '.join(join['ties_a'])} and by {', '.join(join['ties_b'])}"
    if join.get("accepted"):
        return (
            f"{parts} are joined through their overlap: {measured}; misfit RMS "
            f"{join['rms_after_nt']:.2f} nT, tolerance {join['tolerance_nt']:.2f} nT)"
        )
    if not join["sufficient"]:
        reason = "too few line or reading pairs"
    elif not join.get("rms_after_nt", float("nan")) <= join.get("tolerance_nt", float("nan")):
        reason = (
            f"misfit RMS {join.get('rms_after_nt', float('nan')):.2f} nT beyond "
            f"{join.get('tolerance_nt', float('nan')):.2f} nT"
        )
    else:
        reason = (
            "standard error beyond the "
            f"{join.get('block_tolerance_nt', float('nan')):.2f} nT levelling tolerance"
        )
    return f"{parts} overlap but are not joined ({reason}): {measured})"


def _finite_json(value):
    """``value`` with non-finite floats as ``None`` and NumPy scalars as Python ones, for JSON."""

    if isinstance(value, dict):
        return {str(key): _finite_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_finite_json(item) for item in value]
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, float) and not np.isfinite(value):
        return None
    return value
