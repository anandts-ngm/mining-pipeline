"""The deposit hypotheses' validation scorecard: whether a change to the scoring makes the
predictions at drilled places better, worse or not measurably different.

A scorecard judges a candidate's predictions against an approved baseline's on one fixed
population of drilled places (:class:`Series`), frozen with the baseline, so the same places stay
in the comparison when bodies vanish, split or merge and a method cannot gain by dropping a hard
place. A place the candidate no longer predicts is scored by its fallback (a body's hole by its
area, an area's by the licence's priors, a map cell nothing observes by a support ratio of one),
recorded as an abstention, and where the candidate abstains on a place the baseline predicted,
the verdict is taken with those abstentions counted as wrong (:func:`pessimistic`).

Five prediction objectives are kept apart (:data:`OBJECTIVES`), with the decisions a ranking
would make beside them, and every metric (:meth:`ScorecardSettings.metrics`) states the kind of label and the kind of prediction it needs. A metric is
refused, with its reason, where they are not of that kind (:func:`refusal`): a support ratio or a
relative weight is not a probability of mineralisation, so no calibration metric reads one, and
the deposit model the catalogue favours for a hole's own evidence is derived from the same
catalogue rows the predictions are scored with, so it is not a deposit-type label. The labels the
pipeline holds are proxies (:data:`LABEL_KINDS`): core pXRF over a declared cut and the drill
back-test's intersections at its follow-up level; neither is an assayed or reportable intercept
(JORC Code).

Every number carries the places and holes behind it and an interval from resampling whole
places (``validation.cluster_bootstrap``); holes whose scored ground overlaps are one place
(``deposit_map_validation.drilled_places``), counted once. Baseline and candidate are resampled
with the same draws (``validation.paired_cluster_bootstrap``), and a candidate is better or worse
only where the interval of its paired difference lies wholly on one side of zero.

Three datasets are kept apart (:data:`ROLES`) and never pooled. Development places (Zuun, and any
place used to choose a method) may be scored after their labels were known, and are marked
retrospective. A prospective place is refused unless its prediction was finished before the hole
was started (:func:`prospective_refusal`). An independent place is refused unless the method was
frozen before the place was read and no other method has read it (:func:`independent_refusal`),
so repeated looking cannot turn it into development data unnoticed. A prediction that read the
run its labels come from as evidence is refused whatever the role (:func:`label_source_refusal`).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from mining_pipeline.core.drilling import validation
from mining_pipeline.core.interpretation.deposit_map_validation import MINIMUM_HOLES

__all__ = [
    "LABEL_KINDS",
    "OBJECTIVES",
    "PREDICTION_KINDS",
    "ROLES",
    "SETTINGS_FILE",
    "LabelKind",
    "Look",
    "Metric",
    "PredictionKind",
    "ScorecardSettings",
    "Series",
    "compare",
    "finite",
    "independent_refusal",
    "label_source_refusal",
    "leading_changes",
    "load_settings",
    "measure",
    "pessimistic",
    "prospective_refusal",
    "refusal",
    "unmeasurable",
    "verdict",
]

#: The scorecard's settings, with their bases, under ``config/methodology``.
SETTINGS_FILE = "validation_scorecard.json"

#: The three datasets a place may belong to, never pooled.
ROLES = {
    "development": (
        "places used to develop or choose the methods (Zuun since 10 December 2026, and every "
        "place whose result was read while a method was chosen); scored retrospectively, never "
        "blind validation"
    ),
    "independent": (
        "drilled places no method was chosen on, read once by a method frozen before they were read"
    ),
    "prospective": "holes drilled after the prediction they are scored against was frozen",
}

#: The prediction objectives, kept apart.
OBJECTIVES = {
    "detection": "Mineralisation detection",
    "ranking": "Prospectivity ranking",
    "classification": "Deposit-type classification",
    "calibration": "Probability calibration",
    "spatial": "Spatial and drilling-intersection prediction",
    "decision": "Drilling decisions",
}


@dataclass(frozen=True)
class LabelKind:
    """What a label says: its form (``binary``, ``categorical`` or ``intervals``), its meaning in
    words, whether it is independent of the catalogue the predictions are scored with, and
    whether it names a deposit type."""

    form: str
    meaning: str
    independent: bool
    deposit_type: bool


LABEL_KINDS = {
    "core_pxrf_cut": LabelKind(
        "binary",
        "the place's core pXRF reaches the declared cut of one of the model's commodities over "
        "the declared length of core (the deposit maps' drilled test): a screening-grade "
        "geochemical proxy of metal above a background fence, not an assayed or reportable "
        "intercept (JORC Code) and not a deposit type",
        True,
        False,
    ),
    "backtest_intersection": LabelKind(
        "binary",
        "the hole holds an intersection of at least the back-test's minimum length at the drill "
        "calculation's follow-up level: a proxy of a hole worth following up, not an assayed or "
        "reportable intercept",
        True,
        False,
    ),
    "logged_level": LabelKind(
        "categorical",
        "the level of one kind of evidence the deposit check reads from a hole's log and core "
        "pXRF (host rock, intrusion proximity, logged magnetite and sulphide, alteration, the "
        "core suite): an observation, not a deposit type. The method of record reads it over "
        "the hole's whole length, so a body's prediction is checked against the hole as a "
        "whole, not against the stretch inside the body, and the bodies one hole crosses share "
        "its observations; a check that reads each body on its own stretch (body_stretch) says "
        "so in its series' support",
        True,
        False,
    ),
    "catalogue_reading": LabelKind(
        "categorical",
        "the deposit model the catalogue's likelihoods favour for a hole's own evidence (the "
        "deposit check's hole_top): derived from the same catalogue rows the predictions are "
        "scored with, so not independent ground truth",
        False,
        True,
    ),
    "independent_type": LabelKind(
        "categorical",
        "a deposit type assigned to a drilled place from evidence the catalogue does not score "
        "(assays and a geologist's classification against a published scheme)",
        True,
        True,
    ),
    "assayed_intercept": LabelKind(
        "intervals",
        "laboratory-assayed intervals along a hole above a declared grade",
        True,
        False,
    ),
}


@dataclass(frozen=True)
class PredictionKind:
    """What a prediction states: its meaning, the label kind whose outcome it gives a
    probability of (``None`` for a score that only ranks), and whether it is a yes-or-no
    decision from a declared threshold."""

    meaning: str
    probability_of: str | None = None
    decision: bool = False


PREDICTION_KINDS = {
    "log10_support_ratio": PredictionKind(
        "a log10 support ratio of a deposit model under the catalogue's drafted likelihoods: it "
        "ranks places and is not a probability of mineralisation"
    ),
    "relative_weight": PredictionKind(
        "a deposit model's relative weight under drafted likelihoods and priors: it ranks places "
        "and types and is not a probability of mineralisation or of discovery"
    ),
    "level_probability": PredictionKind(
        "the probability a prediction gives the level a hole showed (the deposit check's "
        "p_observed and the probability of its most likely level, p_mode)",
        probability_of="logged_level",
    ),
}


@dataclass(frozen=True)
class Metric:
    """A metric: its objective, the label form it needs, the prediction kinds it reads, whether
    more is better, and how it is computed from a series' units (``None`` where undefined)."""

    name: str
    objective: str
    form: str
    predictions: tuple[str, ...]
    higher_is_better: bool
    compute: Callable[[Mapping[str, np.ndarray]], float | None] = field(repr=False)
    needs_cost: bool = False
    needs_decision: bool = False
    needs_type: bool = False
    needs_probability: bool = False


def _scored(units) -> tuple[np.ndarray, np.ndarray]:
    return np.asarray(units["score"], dtype=float), validation.binary_labels(units["label"])


def _roc(units):
    return validation.roc_auc(*_scored(units))


def _pr(units):
    return validation.average_precision(*_scored(units))


def _at(function, k: int):
    return lambda units: function(*_scored(units), k)


def _first(units):
    return validation.to_first_success(*_scored(units))


def _first_cost(units):
    return validation.to_first_success(*_scored(units), np.asarray(units["cost"], dtype=float))


def _cost_at(k: int):
    return lambda units: validation.cost_per_success_at(
        *_scored(units), np.asarray(units["cost"], dtype=float), k
    )


def _log_loss(units):
    p = np.asarray(units["p_observed"], dtype=float)
    if not len(p):
        return None
    # A unit with no chance of its own (an abstention without a fallback) leaves the loss
    # undefined, as it always has; a chance outside [0, 1] is refused.
    return float("nan") if np.isnan(p).any() else validation.event_log_score(p)


def _top_brier(units):
    # Only a hole that showed one level says whether the most likely level was shown; one whose
    # log allows several leaves it open (mode_observed missing) and is left out.
    shown = np.asarray(units["mode_observed"], dtype=float)
    known = ~np.isnan(shown)
    if not known.any():
        return None
    p = np.asarray(units["p_mode"], dtype=float)[known]
    happened = shown[known].astype(int)
    # The two-class Brier score sums both classes' squared errors, twice the one-event score.
    return validation.brier_score(np.column_stack([1.0 - p, p]), happened) / 2.0


def _never(_units):
    return None


def _metrics(k_values: Sequence[int]) -> tuple[Metric, ...]:
    ranking = ("log10_support_ratio", "relative_weight", "level_probability")
    found = [
        Metric("precision", "detection", "binary", (), True, _never, needs_decision=True),
        Metric("recall", "detection", "binary", (), True, _never, needs_decision=True),
        Metric("f1", "detection", "binary", (), True, _never, needs_decision=True),
        Metric("pr_auc", "detection", "binary", ranking, True, _pr),
        Metric("roc_auc", "ranking", "binary", ranking, True, _roc),
    ]
    for k in k_values:
        found += [
            Metric(f"precision_at_{k}", "ranking", "binary", ranking, True,
                   _at(validation.precision_at, k)),
            Metric(f"lift_at_{k}", "ranking", "binary", ranking, True,
                   _at(validation.lift_at, k)),
        ]  # fmt: skip
    found += [
        Metric("rank_of_first_success", "decision", "binary", ranking, False, _first),
        Metric("metres_to_first_success", "decision", "binary", ranking, False, _first_cost,
               needs_cost=True),
    ]  # fmt: skip
    found += [
        Metric(f"metres_per_success_at_{k}", "decision", "binary", ranking, False, _cost_at(k),
               needs_cost=True)
        for k in k_values
    ]  # fmt: skip
    found += [
        Metric(name, "classification", "categorical", ("relative_weight",), higher, _never,
               needs_type=True)
        for name, higher in (
            ("top_1_accuracy", True), ("top_3_accuracy", True), ("macro_f1", True),
            ("confusion_matrix", True),
        )
    ]  # fmt: skip
    found += [
        Metric("multiclass_log_loss", "classification", "categorical", (), False, _never,
               needs_type=True, needs_probability=True),
        Metric("log_loss", "calibration", "categorical", ("level_probability",), False,
               _log_loss, needs_probability=True),
        Metric("brier_top_level", "calibration", "categorical", ("level_probability",), False,
               _top_brier, needs_probability=True),
        Metric("brier", "calibration", "binary", (), False, _never, needs_probability=True),
        Metric("intersection_rate", "spatial", "intervals", (), True, _never),
        Metric("depth_error_m", "spatial", "intervals", (), False, _never),
        Metric("interval_iou", "spatial", "intervals", (), True, _never),
    ]  # fmt: skip
    return tuple(found)


class ScorecardSettings(BaseModel):
    """``config/methodology/validation_scorecard.json``: the interval's confidence, the
    bootstrap's draws and seed, the ranks of the ranking and decision metrics, the bins of a
    calibration table, the fewest groups an interval is trusted over and the smallest difference
    a verdict needs, each with its basis."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_: str = Field(alias="schema")
    version: str
    status: str
    confidence: float = Field(gt=0, lt=1)
    bootstrap: dict[str, int]
    precision_at: tuple[int, ...]
    calibration_bins: int = Field(ge=1)
    minimum_groups: int = Field(ge=1)
    minimum_difference: float = Field(ge=0)
    basis: dict[str, str]

    @property
    def draws(self) -> int:
        return int(self.bootstrap["draws"])

    @property
    def seed(self) -> int:
        return int(self.bootstrap["seed"])

    def metrics(self) -> tuple[Metric, ...]:
        return _metrics(self.precision_at)


def load_settings() -> tuple[ScorecardSettings, str]:
    """The scorecard's settings and the SHA-256 of the file they were read from."""

    from mining_pipeline.core.datasets.fingerprints import sha256_bytes
    from mining_pipeline.core.methodology import methodology_resource_bytes
    from mining_pipeline.strict_json import parse_json

    payload = methodology_resource_bytes(SETTINGS_FILE)
    settings = ScorecardSettings.model_validate(parse_json(payload, label=SETTINGS_FILE))
    missing = [
        key
        for key in ("confidence", "bootstrap.draws", "bootstrap.seed", "precision_at",
                    "calibration_bins", "minimum_groups", "minimum_difference")
        if key not in settings.basis
    ]  # fmt: skip
    if missing:
        raise ValueError(f"{SETTINGS_FILE} gives no basis for {', '.join(missing)}")
    return settings, sha256_bytes(payload)


@dataclass(frozen=True)
class Series:
    """One population of drilled units a source predicts, frozen with the baseline.

    ``units`` holds one row per unit, in the benchmark's order: ``unit`` (its name), ``group``
    (the place it belongs to, resampled whole), ``holes`` (its holes, joined by '; '), ``role``
    (:data:`ROLES`), ``abstained`` (the run did not predict it and its fallback stands in),
    ``retrospective`` (its label was known before the prediction run started) and the columns
    its metrics read: ``score`` and ``label`` for a binary label, with ``cost`` (metres drilled)
    where known; ``p_observed``, ``p_mode`` and ``mode_observed`` for a logged level.
    ``provenance`` names the label's source run and rule."""

    source: str
    name: str
    label_kind: str
    prediction_kind: str
    units: pd.DataFrame
    provenance: Mapping[str, Any] = field(default_factory=dict)
    has_cost: bool = False


def refusal(
    metric: Metric, label_kind: str, prediction_kind: str, *, has_cost: bool = False
) -> str | None:
    """Why ``metric`` cannot be computed on labels of ``label_kind`` and predictions of
    ``prediction_kind``, or ``None`` where it can."""

    label = LABEL_KINDS[label_kind]
    prediction = PREDICTION_KINDS[prediction_kind]
    if metric.needs_type and not label.deposit_type:
        return (
            f"{metric.name} needs a deposit-type label for each place; {label_kind} is "
            f"{label.meaning}"
        )
    if metric.needs_type and not label.independent:
        return (
            f"{metric.name} needs deposit types assigned independently of the catalogue; "
            f"{label_kind} is {label.meaning}"
        )
    if metric.form != label.form:
        return f"{metric.name} needs {metric.form} labels; {label_kind} is {label.form}"
    if metric.needs_decision and not prediction.decision:
        return (
            f"{metric.name} needs a yes-or-no prediction from a declared decision threshold; "
            f"{prediction_kind} is {prediction.meaning}, and no decision threshold on it is "
            "declared (the deposit maps' colour limit of 2 log10 is a display threshold, not a "
            "decision)"
        )
    if metric.needs_probability and prediction.probability_of != label_kind:
        return (
            f"{metric.name} needs the probability of the outcome it is scored on; "
            f"{prediction_kind} is {prediction.meaning}"
        )
    if prediction_kind not in metric.predictions:
        return f"{metric.name} does not read a {prediction_kind}"
    if metric.needs_cost and not has_cost:
        return f"{metric.name} needs the metres drilled at each place, which the benchmark lacks"
    return None


def pessimistic(units: pd.DataFrame, dropped) -> pd.DataFrame:
    """``units`` with the abstentions ``dropped`` marks scored as wrong as they can be: a place
    reaching the label below every score and one not reaching it above, and a logged level
    given the probability floor of ``validation.log_score`` (its most likely level given
    certainty where the hole did not show it, none where it did). ``dropped`` names only the
    units a candidate newly abstains on; an abstention the baseline shares keeps its fallback
    in both, so the paired difference treats it alike on either side."""

    found = units.copy()
    held = found["abstained"].to_numpy(bool) & np.asarray(dropped, dtype=bool)
    if not held.any():
        return found
    if "label" in found:
        label = validation.binary_labels(found["label"])
        found.loc[held & label, "score"] = -np.inf
        found.loc[held & ~label, "score"] = np.inf
    if "p_observed" in found:
        found.loc[held, "p_observed"] = 0.0
        observed = found["mode_observed"].to_numpy(float)
        found.loc[held, "p_mode"] = np.where(observed[held] == 1.0, 0.0, 1.0)
    return found


def _support(metric: Metric, units: pd.DataFrame) -> str | None:
    """Why ``units`` are too few for ``metric``: a binary label needs ``MINIMUM_HOLES`` groups
    of each outcome (``deposit_map_validation``), a level ``MINIMUM_HOLES`` groups."""

    if not len(units):
        return "no place of the benchmark is in this dataset"
    if "label" in units and metric.form == "binary":
        label = validation.binary_labels(units["label"])
        reaching = units.loc[label, "group"].nunique()
        not_reaching = units.loc[~label, "group"].nunique()
        if reaching < MINIMUM_HOLES or not_reaching < MINIMUM_HOLES:
            return (
                f"{reaching} places reach the label and {not_reaching} do not; a metric needs at "
                f"least {MINIMUM_HOLES} of each"
            )
        return None
    groups = units["group"].nunique()
    if groups < MINIMUM_HOLES:
        return f"{groups} places; a metric needs at least {MINIMUM_HOLES}"
    return None


def _counts(units: pd.DataFrame) -> dict[str, Any]:
    holes = {hole for text in units["holes"].astype(str) for hole in text.split("; ") if hole}
    return {
        "units": int(len(units)),
        "places": int(units["group"].nunique()),
        "holes": len(holes),
        "abstentions": int(units["abstained"].astype(bool).sum()),
        "coverage": float(1.0 - units["abstained"].astype(bool).mean()) if len(units) else None,
        "retrospective": int(units["retrospective"].astype(bool).sum())
        if "retrospective" in units
        else 0,
    }


#: The columns a metric reads.
READ = ("score", "label", "cost", "p_observed", "p_mode", "mode_observed")


def _statistic(metric: Metric, units: pd.DataFrame):
    """``metric`` over the rows a resample draws, read from arrays taken once."""

    columns = {name: units[name].to_numpy() for name in READ if name in units}
    return lambda rows: metric.compute({name: values[rows] for name, values in columns.items()})


def measure(metric: Metric, units: pd.DataFrame, settings: ScorecardSettings) -> dict[str, Any]:
    """``metric`` over ``units`` with an interval from resampling whole places, and the counts
    behind it; ``reason`` says why it is not measured where the units are too few."""

    found: dict[str, Any] = {**_counts(units)}
    reason = _support(metric, units)
    if reason:
        return {**found, "value": None, "interval": None, "reason": reason}
    boot = validation.cluster_bootstrap(
        _statistic(metric, units),
        units["group"].to_numpy(),
        draws=settings.draws,
        seed=settings.seed,
        confidence=settings.confidence,
    )
    return {
        **found,
        "value": boot["value"],
        "interval": boot["interval"],
        "resamples": boot["resamples"],
        "interval_reliable": boot["groups"] >= settings.minimum_groups,
        "reason": None,
    }


def verdict(
    difference: float | None,
    interval: Sequence[float] | None,
    *,
    higher_is_better: bool,
    unchanged: bool,
    margin: float = 0.0,
) -> str:
    """``unchanged`` where every unit's prediction is the baseline's within the numerical
    tolerance; ``better`` or ``worse`` where the paired interval lies wholly beyond ``margin`` on
    one side of zero; ``not measurably different`` otherwise; ``not determined`` where no
    difference or interval could be computed."""

    if unchanged:
        return "unchanged"
    if difference is None or interval is None:
        return "not determined"
    low, high = float(interval[0]), float(interval[1])
    gain = low > margin if higher_is_better else high < -margin
    loss = high < -margin if higher_is_better else low > margin
    if gain:
        return "better"
    if loss:
        return "worse"
    return "not measurably different"


def _same_labels(base: pd.DataFrame, candidate: pd.DataFrame) -> str | None:
    if base["unit"].tolist() != candidate["unit"].tolist():
        return "the candidate's units are not the benchmark's, in its order"
    for column in ("label", "observed"):
        if column in base:
            differ = base[column].astype(str).to_numpy() != candidate[column].astype(str).to_numpy()
            if differ.any():
                names = ", ".join(base.loc[differ, "unit"].astype(str).head(5))
                return (
                    f"the labels of {int(differ.sum())} units differ from the benchmark's "
                    f"({names}): the candidate read its labels otherwise, so its predictions "
                    "cannot be paired with the baseline's"
                )
    return None


def _unchanged(base: pd.DataFrame, candidate: pd.DataFrame, tolerance) -> bool:
    """Whether every unit's prediction and abstention is the baseline's within ``tolerance``,
    compared as ``runs compare`` compares two tables (``value_comparison.compare_tables``)."""

    from mining_pipeline.core.datasets.value_comparison import Rules, compare_tables

    columns = ["unit", "abstained"] + [
        column for column in ("score", "p_observed", "p_mode") if column in base
    ]
    quantities, shape = compare_tables(
        base[columns].reset_index(drop=True),
        candidate[columns].reset_index(drop=True),
        Rules(tolerance=tolerance),
    )
    return not shape and not any(item.changed for item in quantities)


def compare(
    metric: Metric,
    base: pd.DataFrame,
    candidate: pd.DataFrame,
    settings: ScorecardSettings,
    tolerance,
) -> dict[str, Any]:
    """The baseline's and the candidate's ``metric`` on the same units and their paired
    difference (candidate less baseline) with its interval and :func:`verdict`.

    Refused where the units or their labels differ from the baseline's. The difference is
    judged on the candidate's own fallbacks, except that where the candidate abstains on a unit
    the baseline predicted, that abstention is counted as wrong (:func:`pessimistic`), so a
    candidate cannot gain by dropping a hard place; an abstention both share keeps its fallback. ``tolerance`` is a
    ``value_comparison.Tolerance``: a candidate whose every prediction is within it of the
    baseline's is ``unchanged``."""

    found: dict[str, Any] = {
        "baseline": measure(metric, base, settings),
        "candidate": measure(metric, candidate, settings),
    }
    mismatch = _same_labels(base, candidate)
    if mismatch:
        return {**found, "difference": None, "interval": None, "verdict": "refused",
                "reason": mismatch}  # fmt: skip
    if found["baseline"]["reason"] or found["candidate"]["reason"]:
        reason = found["baseline"]["reason"] or found["candidate"]["reason"]
        return {**found, "difference": None, "interval": None, "verdict": "not measured",
                "reason": reason}  # fmt: skip
    dropped = candidate["abstained"].to_numpy(bool) & ~base["abstained"].to_numpy(bool)
    judged = pessimistic(candidate, dropped)
    unchanged = _unchanged(base, candidate, tolerance)
    paired = validation.paired_cluster_bootstrap(
        _statistic(metric, base),
        _statistic(metric, judged),
        base["group"].to_numpy(),
        draws=settings.draws,
        seed=settings.seed,
        confidence=settings.confidence,
    )
    return {
        **found,
        "difference": paired["difference"],
        "interval": paired["interval"],
        "share_of_draws_with_gain": paired["share_of_draws_with_gain"],
        "abstentions_counted_wrong": int(dropped.sum()),
        "verdict": verdict(
            paired["difference"],
            paired["interval"],
            higher_is_better=metric.higher_is_better,
            unchanged=unchanged,
            margin=settings.minimum_difference,
        ),
        "reason": None,
    }


def unmeasurable(metrics: Sequence[Metric], series: Sequence[Series]) -> list[dict[str, Any]]:
    """The metrics no series can feed, each with the reasons every series gives (or that no
    series holds labels of its form), so the scorecard names what cannot be measured yet."""

    found = []
    for metric in metrics:
        reasons = [
            refusal(metric, item.label_kind, item.prediction_kind, has_cost=item.has_cost)
            for item in series
        ]
        if series and any(reason is None for reason in reasons):
            continue
        kinds = [name for name, kind in LABEL_KINDS.items() if kind.form == metric.form]
        found.append(
            {
                "metric": metric.name,
                "objective": OBJECTIVES[metric.objective],
                "reasons": sorted(set(filter(None, reasons))),
                "label_kinds_of_its_form": kinds,
            }
        )
    return found


def prospective_refusal(
    prediction_finished: datetime | None, hole_started: datetime | None
) -> str | None:
    """Why a hole cannot be scored prospectively against a prediction: no drilling date to show
    it came after, or a prediction finished after the hole was started (it postdates its
    label)."""

    if hole_started is None:
        return "the hole has no recorded start, so it cannot be shown to follow the prediction"
    if prediction_finished is None:
        return "the prediction run records no finish"
    if prediction_finished > hole_started:
        return (
            f"the prediction was finished {prediction_finished:%Y-%m-%d %H:%M}, after the hole "
            f"was started {hole_started:%Y-%m-%d}: it postdates its label"
        )
    return None


def label_source_refusal(
    lineage: Mapping[str, Sequence[tuple[str, str]]],
    run_id: str,
    label_run: str,
    exempt: Sequence[str] = (),
) -> str | None:
    """Why the predictions of ``run_id`` cannot be scored on labels read from ``label_run``:
    the run, or a run it read, read ``label_run``. ``lineage`` gives each run's sealed inputs
    as (input name, run id); the inputs named in ``exempt`` of ``run_id`` itself are those it
    reads only to test itself (the deposit maps' ``database_run``), never to predict."""

    seen: set[str] = set()
    stack: list[tuple[str, bool, tuple[str, ...]]] = [(run_id, True, (run_id,))]
    while stack:
        current, own, path = stack.pop()
        for key, parent in lineage.get(current, ()):
            if own and key in exempt:
                continue
            if parent == label_run:
                chain = " <- ".join((*path, f"{parent} ({key})"))
                return f"the prediction read the run its labels come from: {chain}"
            if parent not in seen:
                seen.add(parent)
                stack.append((parent, False, (*path, parent)))
    return None


@dataclass(frozen=True)
class Look:
    """One reading of the independent places: when, by which method (a digest of the
    prediction runs' code and the catalogue and priors they bound), under which validation
    protocol (its digest) and what it found."""

    when: str
    method: str
    scorecard: str = ""
    protocol: str = ""


def independent_refusal(
    frozen_method: str | None, method: str, looks: Sequence[Look]
) -> str | None:
    """Why the independent places cannot be read by ``method``: no method was frozen before
    they were read, the candidate's is not the frozen one, or another method has read them
    already, which makes them development data."""

    if not frozen_method:
        return (
            "no method was frozen before the independent places were read; declare the method "
            "(its digest) first, so that reading them cannot choose it"
        )
    if method != frozen_method:
        return (
            f"the candidate's method {method[:12]} is not the one frozen for the independent "
            f"places ({frozen_method[:12]}); reading them with another method makes them "
            "development data"
        )
    other = [look for look in looks if look.method != method]
    if other:
        return (
            f"the independent places were read on {other[0].when} by method "
            f"{other[0].method[:12]}; reading them again with another method makes them "
            "development data"
        )
    return None


def leading_changes(
    base: Mapping[str, str | None], candidate: Mapping[str, str | None]
) -> list[dict[str, Any]]:
    """The units whose leading deposit model differs between the baseline and the candidate
    (an interpretive change), a unit only one of them leads counted as a change."""

    return [
        {"unit": unit, "baseline": base.get(unit), "candidate": candidate.get(unit)}
        for unit in sorted(set(base) | set(candidate))
        if base.get(unit) != candidate.get(unit)
    ]


def finite(value: Any) -> float | None:
    """A number for a record: ``None`` for a missing or infinite one."""

    if value is None:
        return None
    number = float(value)
    return number if math.isfinite(number) else None
