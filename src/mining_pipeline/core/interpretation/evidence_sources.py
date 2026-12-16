"""Independent evidence sources for target modelling, built from declared evidence.

Sources fall in two kinds. Geology, geophysics, surface screening and satellite mineral
systems do not depend on which drilled hole is withheld, so they are built once
(:func:`fixed_sources`). Drilled analyses,
the grade model kriged from them and logged or trenched structure lose a held-out hole's own
observations, so they are rebuilt per hold-out fold (:func:`drilled_sources`,
:func:`grade_evidence`). Every reliability, threshold and option comes from the
specification's ``targets.sources`` block.

A reliability fitted to drilled intervals reads each source's support at them. A source built
from the drilling holds each interval's own hole there, unless the support is cross-fitted
(``targets.calibration.support``, :func:`cross_fitted_support`): each hole's support is then
read from the source built without that hole, as the source will meet ground no hole has
reached. The in-sample support stays the default, so a run made before it can be made again.
"""

from __future__ import annotations

import dataclasses
import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.hole_evidence import HoleEvidence
from mining_pipeline.core.drilling.logged_holes import favour
from mining_pipeline.core.drilling.positions import position_draws
from mining_pipeline.core.interpretation.target_model import (
    ActiveCells,
    SourceModel,
    cell_centres,
    grid_cell_index,
)
from mining_pipeline.core.interpretation.volume_stack import BeliefLayer, VoxelGrid

if TYPE_CHECKING:
    from mining_pipeline.core.interpretation.target_sources import GridMember, HaloGround

__all__ = [
    "ABSENCE_BASIS",
    "ABSENCE_SOURCES",
    "GEOPHYSICAL_SOURCES",
    "IP_GROUPS",
    "IP_HYPOTHESES",
    "IP_READING",
    "MAGNETIC_GROUPS",
    "MAGNETIC_HYPOTHESES",
    "MAGNETIC_READING",
    "GradeEvidence",
    "SUPPORTS",
    "absence_share",
    "calibrated_sources",
    "calibration_support",
    "check_calibration",
    "cross_fitted_support",
    "downhole_favour",
    "drilled_sources",
    "fixed_sources",
    "geology_source",
    "grade_evidence",
    "ip_groups",
    "ip_hypothesis_prior",
    "magnetic_groups",
    "magnetic_hypothesis_prior",
    "measured_masses",
    "measured_support",
    "merged_source",
    "outcome_intervals",
    "outcome_known",
    "outcome_level",
]


def outcome_intervals(holes: HoleEvidence, spec: dict[str, Any]) -> pd.DataFrame:
    """Drilled intervals whose outcome calibrates and tests the sources.

    ``spec`` is the ``targets`` block: its ``calibration.outcome_sources`` name the composited
    analyses that count (historical analyses by default), and an interval is mineralised where
    its strongest target metal's favour reaches ``calibration.outcome_favour`` (one half by
    default, the declared follow-up level). An area never drilled declares no downhole source,
    and no interval has an outcome.
    """

    downhole = spec["sources"].get("downhole")
    if downhole is None:
        return pd.DataFrame(columns=[*FAVOUR_COLUMNS, "mineralised"])
    calibration = spec.get("calibration", {})
    sources = calibration.get("outcome_sources", ["historical analysis"])
    composites_table = holes.composites
    chosen = composites_table[composites_table.source.isin(sources)]
    intervals = downhole_favour(chosen, downhole["elements"])
    known = outcome_known(intervals, outcome_level(spec))
    # An interval whose readings below detection leave the outcome level open is neither
    # mineralised nor barren, so it can neither calibrate a source nor test one.
    intervals = intervals[np.isfinite(known)].assign(mineralised=known[np.isfinite(known)] > 0)
    return intervals.reset_index(drop=True)


#: How a fitted source's support at the drilled intervals is read
#: (``targets.calibration.support``): ``in_sample`` from the source the fit's drilling built,
#: each interval's own hole included, or ``cross_fitted`` from the source built without the
#: interval's own hole (:func:`cross_fitted_support`).
SUPPORTS = ("in_sample", "cross_fitted")
DEFAULT_SUPPORT = "in_sample"
#: How each kind of support was measured, in words, for a fit's record.
SUPPORT_FIXED = "on the source's own layer, which no drilled hole built"
SUPPORT_IN_SAMPLE = (
    "in-sample: each interval's own hole helped build the layer its support was read from"
)
SUPPORT_KRIGED_OUT = (
    "each interval kriged without its own hole, from variograms and score transforms fitted with it"
)
SUPPORT_CROSS_FITTED = (
    "cross-fitted: each interval's support read from the source built without its own hole"
)


def calibration_support(targets: dict[str, Any]) -> str:
    """The support the ``targets`` block declares its fits read (``calibration.support``), the
    default where it declares none."""

    support = targets.get("calibration", {}).get("support", DEFAULT_SUPPORT)
    if support not in SUPPORTS:
        raise ValueError(f"targets.calibration.support must be one of {SUPPORTS}, not {support!r}")
    return str(support)


def _fitted_downhole_groups(spec: dict[str, Any]) -> list[str]:
    sources_spec = spec.get("targets", {}).get("sources", {})
    groups = sources_spec.get("downhole", {}).get("groups", {})
    return sorted(
        name for name in groups if sources_spec.get(name, {}).get("fit_prior_count") is not None
    )


def check_calibration(spec: dict[str, Any]) -> None:
    """Refuse a specification whose calibration cannot be made as declared: an unknown
    counting method or support, a prior of no declared kind or without its basis
    (``source_calibration.prior_provenance``), or a fitted downhole group read in-sample, whose
    support at a drilled interval would be that interval's own analyses."""

    from mining_pipeline.core.interpretation.calibration_weights import calibration_method
    from mining_pipeline.core.interpretation.source_calibration import prior_provenance

    targets = spec.get("targets", {})
    calibration_method(targets)
    support = calibration_support(targets)
    for name, block in targets.get("sources", {}).items():
        if isinstance(block, dict) and block.get("fit_prior_count") is not None:
            prior_provenance(name, block)
    fitted = _fitted_downhole_groups(spec)
    if fitted and support != "cross_fitted":
        raise ValueError(
            f"downhole groups {fitted} declare fit_prior_count, but in-sample their support at a "
            "drilled interval is that interval's own analyses, so the fit would grade the "
            "analyses on themselves; declare targets.calibration.support 'cross_fitted'"
        )


def outcome_level(spec: dict[str, Any]) -> float:
    """The favour at which a drilled interval counts as mineralised: ``calibration.
    outcome_favour`` of the ``targets`` block ``spec``, one half (the declared follow-up level)
    where it declares none. The calibration, the hold-outs and the blind tests all count it."""

    return float(spec.get("calibration", {}).get("outcome_favour", 0.5))


#: The sources whose mass against the target comes from a reading that is not anomalous (an
#: IP or magnetic member below its threshold, or outside the magnetic low beside a high or the
#: IP's ground beside chargeable ground; soil below its anomaly), and so carries the reliability
#: of an absence: the source's reliability times its ``absence_share``, which the processing
#: standard lays under each. The geology declares its absence reliability outright
#: (``absence_reliability``); drilled analyses and the grade model count a measured low grade
#: against the target at their full reliability, and the satellite source and the structure
#: never count against it.
ABSENCE_SOURCES = ("ip", "magnetics", "surface")
#: The geophysical sources: a drill calculation needs one of them
#: (``drill_targeting.check_geophysical_evidence``), and a deposit-body hole runs on as deep as
#: one sees (``drill_body_holes.model_support``).
GEOPHYSICAL_SOURCES = ("ip", "magnetics")
#: Why an absence counts for less than a presence; the processing standard gives the default.
ABSENCE_BASIS = (
    "A source's non-anomalous reading counts against a target with its own reliability, the "
    "source's reliability times its absence_share: a target can lie under quiet ground because "
    "it is too deep, covered, too small or of a style the method does not see, so the absence of "
    "a response is weaker evidence than its presence. Where drilled intervals lie under ground "
    "the source counts against, the absence reliability is fitted as the measure of increased "
    "disbelief (Shortliffe and Buchanan 1975), Beta-shrunk towards the declared one; belief and "
    "disbelief are fitted separately, as data-driven evidential belief functions are (Carranza "
    "and Hale 2003)."
)


def absence_share(name: str, block: dict[str, Any]) -> float | None:
    """The share of source ``name``'s reliability its non-anomalous reading commits against the
    target (``targets.sources.<name>.absence_share``), the processing standard's where the block
    holds none (a specification read without the standard laid under it, as a fixture builds
    one); None for a source whose mass against the target is not an absence
    (:data:`ABSENCE_SOURCES`)."""

    if name not in ABSENCE_SOURCES:
        return None
    if "absence_share" in block:
        share = float(block["absence_share"])
    else:
        from mining_pipeline.core.processing_standard import operation_standard

        standard = operation_standard("drilling.calculate")["targets"]["sources?"]
        share = float(standard[f"{name}?"]["absence_share"])
    if not 0.0 <= share <= 1.0:
        raise ValueError(f"targets.sources.{name}.absence_share must lie in [0, 1], not {share}")
    return share


def _with_absence(source: SourceModel, block: dict[str, Any]) -> SourceModel:
    """``source`` with its mass against the target discounted to its declared absence share."""

    import dataclasses

    share = absence_share(source.name, block)
    if share is None or share == 1.0:
        return source
    return dataclasses.replace(source, against_scale=source.against_scale * share)


def _fits_absence(source: SourceModel, block: dict[str, Any]) -> bool:
    """Whether the drilled intervals fit the source's absence reliability as well as its
    reliability: a source of :data:`ABSENCE_SOURCES` that declares a fitted reliability."""

    return block.get("fit_prior_count") is not None and source.name in ABSENCE_SOURCES


def measured_masses(
    sources: list[SourceModel],
    sources_spec: dict[str, Any],
    cells: np.ndarray,
    *,
    below: np.ndarray | None = None,
) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray]]:
    """Support for and against the target at the outcome intervals of every source that declares
    a fitted reliability, per unit reliability; the second only for the sources whose absence is
    fitted too (``source_calibration.unit_masses``).

    ``below`` is the mask of the cells the realisations will combine; given it, the layers
    built to be measured are kept for the realisations.
    """

    from mining_pipeline.core.interpretation.source_calibration import unit_masses

    active = None if below is None else ActiveCells.where(below)
    support, against = {}, {}
    for source in sources:
        declared_spec = sources_spec.get(source.name, {})
        if declared_spec.get("fit_prior_count") is not None and len(cells):
            support[source.name], measured = unit_masses(
                source, cells, reliability=float(declared_spec["reliability"]), active=active
            )
            if _fits_absence(source, declared_spec):
                against[source.name] = measured
    return support, against


def measured_support(
    sources: list[SourceModel],
    sources_spec: dict[str, Any],
    cells: np.ndarray,
    *,
    below: np.ndarray | None = None,
) -> dict[str, np.ndarray]:
    """Support at the outcome intervals of every source that declares a fitted reliability
    (:func:`measured_masses`' first part)."""

    return measured_masses(sources, sources_spec, cells, below=below)[0]


def calibrated_sources(
    sources: list[SourceModel],
    sources_spec: dict[str, Any],
    intervals: pd.DataFrame,
    cells: np.ndarray,
    *,
    exclude_holes: Iterable[str] = (),
    measured: dict[str, np.ndarray] | None = None,
    measured_against: dict[str, np.ndarray] | None = None,
    below: np.ndarray | None = None,
    method: str = "composites",
    support_measured: dict[str, str] | None = None,
):
    """Each source that declares ``fit_prior_count`` discounted to its fitted reliability, and
    a source of :data:`ABSENCE_SOURCES` to its fitted absence reliability as well.

    The fits use only intervals of holes outside ``exclude_holes``, so a held-out hole never
    chooses the reliability it is graded with, and the base rate they measure the source
    against is the mineralised share of those same intervals. ``method`` counts those
    intervals (``calibration_weights``; every interval once by default), and whatever it
    measures to count them, such as how far outcomes stay correlated down a hole, it measures
    on them alone. ``measured`` and
    ``measured_against`` hold the support for and against the target already measured for
    sources that do not change between folds (see :func:`measured_masses`); any other fitted
    source is measured here, and with ``below`` its layers are kept for the realisations as
    there. Every fit records its prior's declared kind and basis and, from
    ``support_measured`` (source name to words), how its support was measured. Returns the
    sources (fitted ones replaced by discounted copies sharing their layers), the reliability
    fits and the absence fits made.
    """

    from mining_pipeline.core.interpretation.calibration_weights import calibration_design
    from mining_pipeline.core.interpretation.source_calibration import (
        fit_absence_reliability,
        fit_reliability,
        prior_provenance,
        rescaled_source,
        unit_masses,
    )

    active = None
    excluded = set(exclude_holes)
    keep = ~intervals.hole_id.isin(excluded).to_numpy() if len(intervals) else np.zeros(0, bool)
    mineralised = intervals.mineralised.to_numpy(bool) if len(intervals) else np.zeros(0, bool)
    design = None
    if len(intervals) and any(
        sources_spec.get(source.name, {}).get("fit_prior_count") is not None for source in sources
    ):
        design = calibration_design(method, intervals[keep])
    out, fits, absence_fits = [], [], []
    for source in sources:
        declared_spec = sources_spec.get(source.name, {})
        prior = declared_spec.get("fit_prior_count")
        if prior is None or not len(intervals):
            out.append(source)
            continue
        declared = float(declared_spec["reliability"])
        fitting_absence = _fits_absence(source, declared_spec)
        support = (measured or {}).get(source.name)
        against = (measured_against or {}).get(source.name)
        if support is None or (fitting_absence and against is None):
            if active is None and below is not None:
                active = ActiveCells.where(below)
            support, against = unit_masses(source, cells, reliability=declared, active=active)
        provenance = dataclasses.replace(
            prior_provenance(source.name, declared_spec),
            support=(support_measured or {}).get(source.name),
        )
        fit = fit_reliability(
            source.name,
            support[keep],
            mineralised[keep],
            declared=declared,
            prior_count=float(prior),
            design=design,
        )
        fit = dataclasses.replace(fit, provenance=provenance)
        fits.append(fit)
        absence = None
        if fitting_absence and against is not None:
            share = absence_share(source.name, declared_spec)
            assert share is not None
            absence_fit = fit_absence_reliability(
                source.name,
                against[keep],
                mineralised[keep],
                declared=share * declared,
                prior_count=float(prior),
                design=design,
            )
            absence_fit = dataclasses.replace(absence_fit, provenance=provenance)
            absence_fits.append(absence_fit)
            absence = absence_fit.fitted
        out.append(rescaled_source(source, fit.fitted, declared=declared, absence=absence))
    return out, fits, absence_fits


#: The readings of the magnetic field a specification weighs (``hypothesis_prior``): the
#: target lies in a magnetic high (``direct``), in a magnetic low beside a magnetic high
#: (``halo``), or it is sulphide with no magnetic expression (``non_magnetic``), so that the
#: field says nothing about it either way.
MAGNETIC_HYPOTHESES = ("direct", "halo", "non_magnetic")
#: The interpretation group each magnetic reading's options belong to, as a realisation names it.
#: The names are the keys by which licence specifications declare each group's prior
#: (``deposit_types.sources.magnetics.groups``) and runs record it, so they stay as written
#: until the specifications are renamed with them (BACKLOG); a group names the hypothesis its
#: options stand for, and the halo's is a low beside a high, not alteration shown.
MAGNETIC_GROUPS = {
    "direct": "magnetite-bearing core",
    "halo": "magnetite-destructive halo",
    "non_magnetic": "sulphides with no magnetic expression",
}


#: What the IP and magnetic sources read at a cell, as their skill tables name it
#: (``core.drilling.source_skill``). The IP members hold chargeability ranked within its own line
#: or chargeability fit (``geophysical_members.within_line_ranks``), not chargeability itself.
IP_READING = (
    "chargeability ranked within its own line or chargeability fit (by section area or model "
    "volume), in (0, 1]"
)
MAGNETIC_READING = (
    "the magnetic model's value: a scalar model's susceptibility or a vector model's "
    "magnetisation amplitude (SI)"
)


def magnetic_groups(declared: dict[str, Any]) -> tuple[str, ...]:
    """The groups the magnetic source has under the declared prior: the non-magnetic reading's
    only where its prior is above zero (:func:`fixed_sources`)."""

    prior = magnetic_hypothesis_prior(declared)
    return tuple(
        MAGNETIC_GROUPS[name]
        for name in MAGNETIC_HYPOTHESES
        if name != "non_magnetic" or prior[name] > 0
    )


def magnetic_hypothesis_prior(declared: dict[str, Any]) -> dict[str, float]:
    """The declared prior of every magnetic reading, ``non_magnetic`` 0 where undeclared."""

    return _hypothesis_prior("magnetics", declared, MAGNETIC_HYPOTHESES, ("direct", "halo"))


#: The readings of the IP a specification may weigh (``targets.sources.ip.hypothesis_prior``),
#: the catalogue's IP levels (``ip`` in ``deposit_models.json``) as the drill calculation can
#: read them: the target is chargeable itself (``direct``: chargeable_conductive and
#: chargeable_resistive, which the calculation cannot tell apart, since it reads no
#: resistivity), it is not chargeable but lies beside chargeable ground (``adjacent``:
#: adjacent_chargeable), or it is not chargeable at all (``not_chargeable``), so that the IP
#: says nothing about it either way.
IP_HYPOTHESES = ("direct", "adjacent", "not_chargeable")
#: The interpretation group each IP reading's options belong to, as a realisation names it.
IP_GROUPS = {
    "direct": "chargeable at the target",
    "adjacent": "chargeable beside the target",
    "not_chargeable": "not chargeable",
}


def ip_groups(declared: dict[str, Any]) -> tuple[str, ...]:
    """The groups the IP source has under the declared prior: the direct reading's always and
    each other reading's only where its prior is above zero (:func:`fixed_sources`)."""

    prior = ip_hypothesis_prior(declared)
    return tuple(IP_GROUPS[name] for name in IP_HYPOTHESES if name == "direct" or prior[name] > 0)


def ip_hypothesis_prior(declared: dict[str, Any]) -> dict[str, float]:
    """The declared prior of every IP reading, ``adjacent`` and ``not_chargeable`` 0 where
    undeclared."""

    return _hypothesis_prior("ip", declared, IP_HYPOTHESES, ("direct",))


def _hypothesis_prior(
    source: str, declared: dict[str, Any], readings: tuple[str, ...], required: tuple[str, ...]
) -> dict[str, float]:
    """The declared prior of each of a source's ``readings``, 0 for an undeclared one that is
    not ``required``; refused unless every share is finite and nonnegative and they sum to one."""

    where = f"targets.sources.{source}.hypothesis_prior"
    unknown = set(declared) - set(readings)
    if unknown:
        raise ValueError(f"{where} names {sorted(unknown)}; the readings are {readings}")
    missing = [name for name in required if name not in declared]
    if missing:
        raise ValueError(f"{where} must declare {missing}")
    prior = {name: float(declared.get(name, 0.0)) for name in readings}
    if any(not math.isfinite(share) or share < 0 for share in prior.values()):
        raise ValueError(f"{where} shares must be finite and nonnegative: {prior}")
    if not math.isclose(sum(prior.values()), 1.0, abs_tol=1e-9):
        raise ValueError(f"{where} shares must sum to one: {prior}")
    return prior


def merged_source(name, parts) -> SourceModel:
    """One source from several groups of options, each group given a share of the prior.

    The groups' readings are one reading: a group without one reads nothing, and groups that
    take opposite ends as favourable make a reading favouring ``either``."""

    from mining_pipeline.core.interpretation.target_model import SourceReading

    options, weights, labels, groups, readings = [], [], [], [], []
    for source, share, group in parts:
        options.extend(source.options)
        weights.extend(np.asarray(source.option_weights) * share)
        labels.extend(source.option_labels)
        groups.extend([group] * len(source.options))
        readings.extend(
            source.reading.options if source.reading is not None else [None] * len(source.options)
        )
    read = [source.reading for source, _, _ in parts if source.reading is not None]
    reading = None
    if read:
        favours = {part.favours for part in read}
        end = favours.pop() if len(favours) == 1 else "either"
        reading = SourceReading(read[0].description, end, tuple(readings))
    return SourceModel(
        name, options, np.asarray(weights), labels, option_groups=groups, reading=reading
    )


#: Columns of :func:`downhole_favour`'s table, one row per composited interval.
FAVOUR_COLUMNS = ["hole_id", "from_m", "to_m", "favour", "favour_upper", "reliability"]


def downhole_favour(table, elements: dict[str, Any]) -> pd.DataFrame:
    """Per composited interval: how strongly its target metals favour the target, and reliability.

    A composite's true value lies in a range (:func:`~mining_pipeline.core.drilling.
    hole_analyses.composite_range`): up to ``value + censored_bound`` where part of it is below
    detection (unbounded where a limit is unknown), and either side of ``value`` where it was
    converted from another instrument's scale. Its favour is a range too. ``favour`` is the
    strongest favour of the lower bounds and ``favour_upper`` the strongest favour the metals
    could reach. A reading below a detection limit that lies above the threshold, or a converted
    one whose range straddles it, therefore leaves the interval open between the two instead of
    counting for or against the target. ``reliability`` is that of the metal setting ``favour``.
    """

    from mining_pipeline.core.drilling.hole_analyses import composite_range

    rows = []
    if not len(table):
        return pd.DataFrame(columns=FAVOUR_COLUMNS)
    lower, upper_value = composite_range(table)
    table = table.assign(range_lower=lower, range_upper=upper_value)
    for (hole, start, end), block in table.groupby(["hole_id", "from_m", "to_m"]):
        best, upper, reliability = -1.0, -1.0, 0.0
        for row in block.itertuples():
            rule = elements.get(row.element)
            if rule is None:
                continue
            value = float(favour([row.range_lower], rule["threshold"], rule["width_log10"])[0])
            if not np.isfinite(value):
                continue
            reach = (
                1.0
                if math.isnan(row.range_upper)
                else float(favour([row.range_upper], rule["threshold"], rule["width_log10"])[0])
            )
            upper = max(upper, reach)
            if value > best:
                best, reliability = value, float(row.reliability)
        if best >= 0:
            rows.append(
                {
                    "hole_id": hole,
                    "from_m": start,
                    "to_m": end,
                    "favour": best,
                    "favour_upper": max(upper, best),
                    "reliability": reliability,
                }
            )
    return pd.DataFrame(rows, columns=FAVOUR_COLUMNS)


def outcome_known(intervals: pd.DataFrame, threshold: float) -> np.ndarray:
    """Per interval: 1 at or above ``threshold``, 0 known below it, NaN where it stays open."""

    if not len(intervals):
        return np.zeros(0)
    lower = intervals.favour.to_numpy(float)
    upper = intervals.favour_upper.to_numpy(float) if "favour_upper" in intervals else lower.copy()
    return np.where(lower >= threshold, 1.0, np.where(upper < threshold, 0.0, np.nan))


def interval_cells(holes: HoleEvidence, table, grid: VoxelGrid, *, terrain, draws: int, rng):
    """Cell indices of every interval's position draws: (intervals, draws), -1 outside."""

    positions = holes.positions()
    cells = np.full((len(table), draws), -1, dtype=np.int64)
    blocks = [(hole, block) for hole, block in table.groupby("hole_id") if hole in positions]
    paths = position_draws(
        [
            (positions[hole], ((block.from_m + block.to_m) / 2).to_numpy(float))
            for hole, block in blocks
        ],
        terrain=terrain,
        draws=draws,
        rng=rng,
    )
    for (_, block), path in zip(blocks, paths, strict=True):
        flat = grid_cell_index(grid, path.transpose(1, 0, 2).reshape(-1, 3)).reshape(
            len(block), draws
        )
        cells[block.index.to_numpy()] = flat
    return cells


def geology_source(
    geology: dict[str, Any],
    holes: HoleEvidence,
    grid: VoxelGrid,
    *,
    below: np.ndarray,
    host_classes: Iterable[str],
    contact_distance_m: float,
    spec: dict[str, Any],
) -> SourceModel:
    """Permissive host per geological model, with the declared reliabilities. Each model is
    read on its own classified cells below ground (``host_rock_source``), and a host class the
    logs' rules do not name is refused rather than left out."""

    from mining_pipeline.core.interpretation.target_sources import host_rock_source

    host_names = set(host_classes)
    named = {rule.name for rule in holes.rules}
    unknown = sorted(host_names - named)
    if unknown:
        raise ValueError(
            f"geology.host_classes names {', '.join(unknown)}, which no rule of the logs "
            f"classifies (the rules are {', '.join(sorted(named))})"
        )
    host = [i for i, rule in enumerate(holes.rules) if rule.name in host_names]
    labels = [f"geology-{i:03d}" for i in range(len(geology["weights"]))]
    return host_rock_source(
        "geology",
        geology["classes"],
        geology["weights"],
        labels,
        grid,
        host_classes=host,
        supported=below,
        contact_distance_m=float(contact_distance_m),
        reliability=float(spec["reliability"]),
        absence_reliability=float(spec["absence_reliability"]),
        groups=labels,
    )


def _silent(name: str, label: str, count: int) -> SourceModel:
    """A reading under which the source says nothing about the target either way: one option
    that commits nothing on any of the ``count`` cells and reads nothing."""

    silent = np.zeros(count)
    return SourceModel(
        name, [BeliefLayer(label, name, "volume", silent, silent)], np.ones(1), [label]
    )


def _ip_source(
    spec: dict[str, Any],
    ip: dict[str, Any],
    grid: VoxelGrid,
    halo: HaloGround,
    negatives: str = "value",
) -> SourceModel:
    """The IP source from its members (``ip``: ``members`` and, where both inversions are read,
    ``member_weights``) under ``targets.sources.ip`` (``spec``).

    Without ``hypothesis_prior`` the source reads chargeability one way: high ranks favour the
    target. With it, the source weighs the IP readings of :data:`IP_HYPOTHESES` as the magnetic
    source weighs its own, each a group of options (:data:`IP_GROUPS`) with its share of the
    prior: the direct reading's options are those of the source without the prior; the adjacent
    reading's (where its share is above zero) mark each member's cells at or below
    ``adjacent.low_percentile`` within ``adjacent.distance_m`` of a cell at or above
    ``adjacent.high_percentile``, read as the direct reading reads a rank, and its members weigh
    as the direct reading's do, high and low ground taken by ``halo`` (``targets.halo_ground``,
    :class:`~target_sources.HaloGround`); and the not-chargeable reading (where its share is
    above zero) commits nothing anywhere. ``negatives`` is the geophysics'
    ``negative_support`` (``target_sources.NEGATIVE_SUPPORT``), by which the direct and adjacent
    readings count quiet ground against the target.
    """

    from mining_pipeline.core.interpretation.target_sources import (
        geophysical_source,
        halo_values,
        indicator_source,
        member_readings,
    )

    members, weights = ip["members"], ip.get("member_weights")
    reliability = float(spec["reliability"])
    direct = geophysical_source(
        "ip",
        members,
        threshold_percentiles=spec["threshold_percentiles"],
        reliability=reliability,
        width_fraction=float(spec["width_fraction"]),
        ranked=True,
        member_weights=weights,
        reading=IP_READING,
        negatives=negatives,
    )
    declared = spec.get("hypothesis_prior")
    # Built exactly as before the readings existed wherever a specification weighs none.
    if declared is None:
        return direct
    prior = ip_hypothesis_prior(declared)
    parts = [(direct, prior["direct"], IP_GROUPS["direct"])]
    if prior["adjacent"] > 0:
        adjacent = spec.get("adjacent")
        if adjacent is None:
            raise ValueError(
                "targets.sources.ip.hypothesis_prior gives the adjacent reading a share, so "
                "targets.sources.ip.adjacent must declare its high_percentile, low_percentile "
                "and distance_m"
            )
        beside = [
            halo_values(
                member,
                grid,
                high_percentile=float(adjacent["high_percentile"]),
                low_percentile=float(adjacent["low_percentile"]),
                distance_m=float(adjacent["distance_m"]),
                ranked=True,
                label="adjacent",
                rule=halo,
                negatives=negatives,
            )
            for member in members
        ]
        # An adjacent option reads the ranks its indicator was drawn from, where low ranks
        # beside chargeable ground are favourable.
        parts.append(
            (
                indicator_source(
                    "ip",
                    beside,
                    reliability=reliability,
                    reading=member_readings(IP_READING, members, favours="lower"),
                    member_weights=weights,
                ),
                prior["adjacent"],
                IP_GROUPS["adjacent"],
            )
        )
    if prior["not_chargeable"] > 0:
        parts.append(
            (
                _silent("ip", "not-chargeable", grid.count),
                prior["not_chargeable"],
                IP_GROUPS["not_chargeable"],
            )
        )
    return merged_source("ip", parts)


def _magnetic_source(
    spec: dict[str, Any],
    members: list[GridMember],
    grid: VoxelGrid,
    halo: HaloGround,
    negatives: str = "value",
) -> SourceModel:
    """The magnetic source from its scalar and vector members under ``targets.sources.
    magnetics`` (``spec``): the readings of :data:`MAGNETIC_HYPOTHESES`, each a group of
    options with its share of ``hypothesis_prior``, the halo's high and low ground taken by
    ``halo`` (``targets.halo_ground``), quiet ground counted against the target by
    ``negatives`` (the geophysics' ``negative_support``)."""

    from mining_pipeline.core.interpretation.target_sources import (
        geophysical_source,
        halo_values,
        indicator_source,
        member_readings,
    )

    direct = geophysical_source(
        "magnetics",
        members,
        threshold_percentiles=spec["threshold_percentiles"],
        reliability=float(spec["reliability"]),
        width_fraction=float(spec["width_fraction"]),
        reading=MAGNETIC_READING,
        negatives=negatives,
    )
    halo_spec = spec["halo"]
    halos = [
        halo_values(
            member,
            grid,
            high_percentile=float(halo_spec["high_percentile"]),
            low_percentile=float(halo_spec["low_percentile"]),
            distance_m=float(halo_spec["distance_m"]),
            rule=halo,
            negatives=negatives,
        )
        for member in members
    ]
    # A halo option reads the magnetic model its halo was drawn from, where low is favourable.
    beside = indicator_source(
        "magnetics",
        halos,
        reliability=float(spec["reliability"]),
        reading=member_readings(MAGNETIC_READING, members, favours="lower"),
    )
    prior = magnetic_hypothesis_prior(spec["hypothesis_prior"])
    parts = [
        (direct, prior["direct"], MAGNETIC_GROUPS["direct"]),
        (beside, prior["halo"], MAGNETIC_GROUPS["halo"]),
    ]
    # Left out at a zero prior, so a specification that declares no such reading builds
    # exactly the source it built before the reading existed.
    if prior["non_magnetic"] > 0:
        parts.append(
            (
                _silent("magnetics", "non-magnetic", grid.count),
                prior["non_magnetic"],
                MAGNETIC_GROUPS["non_magnetic"],
            )
        )
    return merged_source("magnetics", parts)


def fixed_sources(
    sources_spec: dict[str, Any],
    grid: VoxelGrid,
    *,
    depth: np.ndarray,
    geophysics: dict[str, Any],
    surface: dict[str, Any],
    satellite: dict[str, Any] | None = None,
    halo: HaloGround | None = None,
) -> list[SourceModel]:
    """IP, magnetics, surface screening and satellite mineral systems: the sources no hold-out
    fold changes. ``halo`` is the specification's ``targets.halo_ground``, by which the magnetic
    halo and the IP's adjacent reading take their high and low ground (the method of record
    where none is given); ``geophysics`` (the members, ``drill_geophysics.geophysical_members``)
    carries its ``negative_support``, by which the geophysical readings count quiet ground
    against the target (``value``, the method of record, where it carries none).

    ``satellite`` holds the per-column ``support`` read for a ``targets.sources.satellite``
    block (``engine.workflows.drill_targeting.satellite_evidence``); without the block there is
    no satellite source.
    """

    from mining_pipeline.core.interpretation.target_sources import (
        HaloGround,
        satellite_source,
        surface_source,
    )

    halo = HaloGround() if halo is None else halo
    negatives = str(geophysics.get("negative_support", "value"))
    sources = []
    if geophysics["ip"]["members"]:
        # An area no IP line crosses has no member, and declares no IP source to read here.
        sources.append(_ip_source(sources_spec["ip"], geophysics["ip"], grid, halo, negatives))
    magnetic_members = [
        m for kind in ("scalar", "mvi") for m in geophysics["magnetics"]["members"][kind]
    ]
    if magnetic_members:
        sources.append(
            _magnetic_source(sources_spec["magnetics"], magnetic_members, grid, halo, negatives)
        )
    estimated = surface["results"]
    if estimated:
        surface_spec = sources_spec["surface"]
        # An element declared but not estimated reaches no column; it still keeps every column
        # from counting against the target.
        unreached = np.zeros(next(iter(estimated.values()))["probability"].shape)
        layers = [estimated.get(element) for element in surface["elements"]]
        sources.append(
            surface_source(
                "surface",
                grid,
                depth=depth,
                probability=np.stack(
                    [unreached if r is None else r["probability"] for r in layers]
                ),
                supported=np.stack(
                    [unreached.astype(bool) if r is None else r["supported"] for r in layers]
                ),
                reliability=float(surface_spec["reliability"]),
                decay_lengths_m=surface_spec["decay_lengths_m"],
            )
        )
    satellite_spec = sources_spec.get("satellite")
    if satellite_spec is not None:
        if satellite is None:
            raise ValueError("targets.sources.satellite is declared but its columns were not read")
        sources.append(
            satellite_source(
                "satellite",
                grid,
                depth=depth,
                support=satellite["support"],
                reliability=float(satellite_spec["reliability"]),
                decay_lengths_m=satellite_spec["decay_lengths_m"],
            )
        )
    # A non-anomalous reading of the IP, the magnetics or the soil counts against the target
    # with its own, weaker reliability (absence_share).
    return [_with_absence(source, sources_spec.get(source.name) or {}) for source in sources]


def drilled_sources(
    spec: dict[str, Any],
    holes: HoleEvidence,
    grid: VoxelGrid,
    *,
    terrain,
    resolve: Callable[[Any], Path],
    rng,
    exclude_holes: Iterable[str] = (),
) -> tuple[list[SourceModel], dict[str, pd.DataFrame]]:
    """Drilled analyses and observed structure without the withheld holes' own observations.

    ``spec`` is the whole specification (the ``structure`` block lives beside ``targets``).
    Returns the sources and the tables that record what went into them.
    """

    from mining_pipeline.core.drilling.structure_zones import crush_zones
    from mining_pipeline.core.interpretation.target_sources import (
        downhole_source,
        structural_source,
    )

    check_calibration(spec)
    excluded = set(exclude_holes)
    sources_spec = spec["targets"]["sources"]
    sources: list[SourceModel] = []
    tables: dict[str, pd.DataFrame] = {}
    # An area never drilled declares no downhole source.
    downhole_spec = sources_spec.get("downhole", {"groups": {}})
    if "grade_model" in spec:
        kriged = set(spec["grade_model"]["sources"])
        twice = sorted(
            name for name, groups in downhole_spec["groups"].items() if kriged & set(groups)
        )
        if twice:
            raise ValueError(
                f"downhole groups {twice} read analyses the grade model also reads; one survey "
                "cannot corroborate itself, so drop them from targets.sources.downhole.groups "
                "or their sources from grade_model.sources"
            )
    composites_table = holes.composites
    composites_table = composites_table[~composites_table.hole_id.isin(excluded)]
    for name, source_names in downhole_spec["groups"].items():
        chosen = composites_table[composites_table.source.isin(source_names)]
        intervals = downhole_favour(chosen, downhole_spec["elements"]).reset_index(drop=True)
        if not len(intervals):
            continue
        cells = interval_cells(
            holes,
            intervals,
            grid,
            terrain=terrain,
            draws=int(downhole_spec["position_draws"]),
            rng=rng,
        )
        sources.append(
            downhole_source(
                name,
                grid,
                cell_draws=cells,
                favour=intervals.favour.to_numpy(float),
                favour_upper=intervals.favour_upper.to_numpy(float),
                reliability=intervals.reliability.to_numpy(float),
                continuity_m=[float(v) for v in downhole_spec.get("continuity_m", [0.0])],
            )
        )
        tables[f"Downhole_{name}"] = intervals
    structure_spec = sources_spec.get("structure")
    if structure_spec is not None:
        zones, attitudes, zone_table = crush_zones(
            spec["structure"],
            holes,
            terrain=terrain,
            resolve=resolve,
            seed=int(spec.get("seed", 20261012)),
            exclude_holes=excluded,
            epsg=int(spec["epsg"]) if "epsg" in spec else None,
        )
        if zones:
            sources.append(
                structural_source(
                    "structure",
                    grid,
                    zones,
                    attitudes=attitudes,
                    attitude_sd_deg=float(structure_spec["attitude_sd_deg"]),
                    reach_m=[float(v) for v in structure_spec["reach_m"]],
                    draws=int(structure_spec["draws"]),
                    reliability=float(structure_spec["reliability"]),
                    minimum_half_width_m=float(spec["structure"]["minimum_half_width_m"]),
                    seed=int(spec.get("seed", 20261012)),
                )
            )
        tables["Structure_Zones"] = zone_table
    return sources, tables


@dataclass
class GradeEvidence:
    """The grade model's belief source and what it was built from.

    ``models`` are the fitted element models, ``summary`` their records, ``grid`` (only when
    asked for) each element's description on every cell, and ``support`` the source's support
    at the outcome intervals with each interval's own hole left out of the kriging, per unit
    reliability (``None`` unless the source declares a fitted reliability).
    """

    source: SourceModel
    models: dict[str, Any]
    summary: dict[str, Any]
    grid: dict[str, dict[str, np.ndarray]] = field(default_factory=dict)
    support: np.ndarray | None = None


def _grade_cells(model, centres: np.ndarray, active: np.ndarray, describe: bool) -> dict:
    """A grade model's evidence on the ``active`` cells, compactly: the prior's exceedance of
    the target cutoff (and with ``describe`` its description), and the cells kriged with their
    information, exceedance (and description). Without ``describe`` only the cells the
    composites could inform are kriged
    (:meth:`~mining_pipeline.core.drilling.grade_model.ElementModel.could_inform`): elsewhere the
    information is zero, so the prior's exceedance there is never committed."""

    prior = model.prior()
    out: dict[str, Any] = {"prior": float(model.exceedance(model.target_cutoff, prior)[0])}
    if describe:
        out["prior_described"] = {k: float(v[0]) for k, v in model.describe(prior).items()}
        out["described"] = {}
    kriged = model.reached if describe else model.could_inform
    reached = active[kriged(centres[active])]
    out["reached"] = reached
    out["information"] = np.zeros(len(reached))
    out["probability"] = np.zeros(len(reached))
    # A prediction holds a normal per draw at every cell, so the cells are predicted in parts
    # of about two million numbers.
    step = max(1000, 2_000_000 // model.components)
    for start in range(0, len(reached), step):
        part = slice(start, start + step)
        prediction = model.predict(centres[reached[part]])
        out["information"][part] = model.information(prediction)
        out["probability"][part] = model.exceedance(model.target_cutoff, prediction)
        if describe:
            for name, values in model.describe(prediction).items():
                kept = out["described"].setdefault(name, np.empty(len(reached), np.float32))
                kept[part] = values
    return out


def grade_evidence(
    spec: dict[str, Any],
    holes: HoleEvidence,
    grid: VoxelGrid,
    *,
    terrain,
    below: np.ndarray,
    exclude_holes: Iterable[str] = (),
    intervals: pd.DataFrame | None = None,
    cells: np.ndarray | None = None,
    describe: bool = False,
    cache=None,
) -> GradeEvidence:
    """The grade model fitted without ``exclude_holes``, as an evidence source.

    ``spec`` is the whole specification: the model is declared by ``grade_model`` and the
    source by ``targets.sources.grade_model``. Every cell in ``below`` is predicted. A grade
    model built from a hole's composites predicts that hole's intervals almost perfectly, so a
    reliability fitted on them would grade the model on its own data; where the source declares
    ``fit_prior_count`` its support at each outcome interval is therefore predicted with that
    interval's hole left out, and handed to :func:`calibrated_sources` as measured support. The
    model's draws come from the specification's ``seed``. A
    :class:`~mining_pipeline.core.drilling.grade_cache.GradeFitCache` (``cache``) reuses a fit
    made before, and its evidence on the same cells, wherever nothing they depend on differs.
    """

    from mining_pipeline.core.drilling.grade_cache import GradeFitCache, digest
    from mining_pipeline.core.interpretation.target_sources import grade_source

    settings = spec["grade_model"]
    source_spec = spec["targets"]["sources"]["grade_model"]
    excluded = {str(h) for h in exclude_holes}
    fitted = (cache if cache is not None else GradeFitCache()).fit(
        settings,
        holes,
        terrain=terrain,
        exclude_holes=excluded,
        seed=int(spec.get("seed", 20261012)),
    )
    models, summary = fitted.models, fitted.summary
    elements = list(settings["elements"])
    inside_ground = np.asarray(below, dtype=bool).reshape(-1)
    active = np.flatnonzero(inside_ground)
    centres = cell_centres(grid)
    place = digest([list(grid.origin), float(grid.cell), list(grid.shape)], inside_ground)
    information = np.zeros((len(elements), grid.count))
    probability = np.zeros((len(elements), grid.count))
    described: dict[str, dict[str, np.ndarray]] = {}
    for index, element in enumerate(elements):
        model = models.get(element)
        if model is None:
            continue
        found = fitted.kept(("cells", element, place, True))
        if found is None:
            found = fitted.product(
                ("cells", element, place, describe),
                lambda model=model: _grade_cells(model, centres, active, describe),
            )
        reached = found["reached"]
        probability[index, active] = found["prior"]
        information[index, reached] = found["information"]
        probability[index, reached] = found["probability"]
        if describe:
            described[element] = {}
            for name, value in found["prior_described"].items():
                full = np.full(grid.count, np.nan, dtype=np.float32)
                full[active] = value
                full[reached] = found["described"][name]
                described[element][name] = full
    reliability = float(source_spec["reliability"])
    source = grade_source(
        "grade_model", information=information, probability=probability, reliability=reliability
    )
    support = None
    if (
        source_spec.get("fit_prior_count") is not None
        and intervals is not None
        and len(intervals)
        and cells is not None
    ):
        drawn = np.asarray(cells)
        support = fitted.product(
            ("support", place, digest(intervals[["hole_id", "from_m", "to_m"]], drawn)),
            lambda: _grade_support(
                models, elements, intervals, drawn, excluded, centres, inside_ground
            ),
        )
    return GradeEvidence(source, models, summary, described, support)


def _grade_support(models, elements, intervals, cells, excluded, centres, inside_ground):
    """The grade source's support per unit reliability at each outcome interval, kriged
    without the interval's own hole."""

    support = np.zeros(len(intervals))
    for hole, rows in intervals.groupby("hole_id").indices.items():
        if str(hole) in excluded:
            continue
        draws = cells[rows]
        inside = draws >= 0
        safe = np.where(inside, draws, 0)
        inside &= inside_ground[safe]
        points = centres[safe.reshape(-1)]
        mass = np.zeros(points.shape[0])
        for element in elements:
            model = models.get(element)
            if model is None:
                continue
            prediction = model.predict(points, exclude_holes=(str(hole),))
            mass = np.maximum(
                mass,
                model.information(prediction) * model.exceedance(model.target_cutoff, prediction),
            )
        support[rows] = np.where(inside, mass.reshape(draws.shape), 0.0).mean(axis=1)
    return support


def cross_fitted_support(
    spec: dict[str, Any],
    holes: HoleEvidence,
    grid: VoxelGrid,
    intervals: pd.DataFrame,
    cells: np.ndarray,
    *,
    terrain,
    resolve: Callable[[Any], Path],
    below: np.ndarray,
    exclude_holes: Iterable[str] = (),
    cache=None,
) -> dict[str, np.ndarray]:
    """The support per unit reliability at the outcome intervals of every fitted source built
    from the drilling, each hole's read from the sources built without that hole as well as
    without ``exclude_holes``: inner cross-fitting.

    A source built from the drilling (logged or trenched structure, a downhole group, the grade
    model with its variograms and score transforms) holds each drilled hole's own observations
    at that hole, so in-sample its support there is the hole describing itself, which it never
    is where the source is used on ground no hole has reached. Built without the hole, the
    sources read the hole as they read undrilled ground. The intervals of holes in
    ``exclude_holes`` keep zero support, since no fit counts them. A source missing once a hole
    is left out (no structural zone left, say) supports nothing at that hole. The grade models
    come from ``cache`` (a ``grade_cache.GradeFitCache``) where one is given, so a fit made
    without the same holes is reused.
    """

    from mining_pipeline.core.drilling.grade_cache import GradeFitCache
    from mining_pipeline.core.interpretation.source_calibration import unit_masses

    sources_spec = spec["targets"]["sources"]
    excluded = {str(hole) for hole in exclude_holes}
    seed = int(spec.get("seed", 20261012))
    drilled_names = ["structure", *sources_spec.get("downhole", {}).get("groups", {})]
    names = [
        name
        for name in drilled_names
        if sources_spec.get(name, {}).get("fit_prior_count") is not None
    ]
    grade = (
        "grade_model" in spec
        and sources_spec.get("grade_model", {}).get("fit_prior_count") is not None
    )
    support = {
        name: np.zeros(len(intervals)) for name in [*names, *(["grade_model"] if grade else [])]
    }
    if not support or not len(intervals):
        return support
    cells = np.asarray(cells)
    inside_ground = np.asarray(below, dtype=bool).reshape(-1)
    centres = cell_centres(grid) if grade else None
    fits = cache if cache is not None else GradeFitCache()
    hole_ids = intervals.hole_id.astype(str).to_numpy()
    for index, hole in enumerate(sorted(set(hole_ids))):
        if hole in excluded:
            continue
        rows = np.flatnonzero(hole_ids == hole)
        without = excluded | {hole}
        if names:
            drilled, _ = drilled_sources(
                spec,
                holes,
                grid,
                terrain=terrain,
                resolve=resolve,
                # Each hole has a generator of its own, so its support does not depend on which
                # other holes a fold leaves out or in what order the holes are read.
                rng=np.random.default_rng((seed, 43, index)),
                exclude_holes=without,
            )
            for source in drilled:
                if source.name in names:
                    reliability = float(sources_spec[source.name]["reliability"])
                    support[source.name][rows] = unit_masses(
                        source, cells[rows], reliability=reliability
                    )[0]
        if grade:
            fitted = fits.fit(
                spec["grade_model"], holes, terrain=terrain, exclude_holes=without, seed=seed
            )
            support["grade_model"][rows] = _grade_support(
                fitted.models,
                list(spec["grade_model"]["elements"]),
                intervals.iloc[rows],
                cells[rows],
                excluded,
                centres,
                inside_ground,
            )
    return support
