"""One target's deposit-model evidence taken apart for a reader, from what its run recorded.

A deposit-hypotheses run records every observation of every target whole, and every
contribution each made to each model's weighted support ratio against barren ground. This module reads a
target's observations back through the one scorer (``evidence_contract.score``) and gives:

- the run's own numbers again (:func:`reproduce`), refused where they do not come back to the
  run's records within :data:`REPRODUCED_WITHIN`, since every sensitivity below is centred on
  them;
- each family of evidence's share of the log support ratio (:func:`family_factors`), whose sum
  over the families is the model's;
- the scoring again with each family left out (:func:`leave_family_out`) and under equal priors
  (:func:`with_equal_priors`): a family is removed from the observations and the rest scored
  again, so the dependency groups' shares are taken again over what is left, never the full
  score less a contribution;
- how far apart two models are (:func:`separation`): their support ratio against each other, the
  ratio of their support ratios against barren ground, in the bands the 3-D view uses
  (``deposit_bands``: Kass and Raftery's 1995 categories for a Bayes factor, a convention here);
- the support ratio each model needs for its relative weight to reach barren ground's under the
  licence's priors (:func:`factors_needed`);
- which kinds of evidence would separate two models most, by the catalogue's rows
  (:func:`discriminating`).

Nothing here sets a level, a weight or a row; every number is the scorer's or the catalogue's.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from mining_pipeline.core.interpretation import deposit_hypotheses as hypotheses
from mining_pipeline.core.interpretation import evidence_contract as contract
from mining_pipeline.core.interpretation.deposit_bands import glow_band

__all__ = [
    "REPRODUCED_WITHIN",
    "discriminating",
    "factors_needed",
    "family_factors",
    "leave_family_out",
    "log10_factors",
    "ratio",
    "reproduce",
    "separation",
    "with_equal_priors",
]

#: How close a number scored again from a run's recorded observations must come to the run's
#: own record, relative: a part in a billion, as the area ranking's rescoring requires and
#: ``deposit_bands.TIE`` takes two factors for one. The records keep every float whole, so a
#: run scored again by the code that wrote it comes back to within rounding (about 1e-14).
REPRODUCED_WITHIN = 1e-9


def _close(found: float, recorded: float) -> bool:
    if math.isnan(found) or math.isnan(recorded):
        return math.isnan(found) and math.isnan(recorded)
    if math.isinf(found) or math.isinf(recorded):
        return found == recorded
    return math.isclose(found, recorded, rel_tol=REPRODUCED_WITHIN, abs_tol=1e-15)


def reproduce(
    compiled,
    observations: Mapping[str, contract.Observation],
    *,
    factors: Mapping[str, float],
    weights: Mapping[str, float],
    contributions: Mapping[tuple[str, str], float] | None = None,
    label: str = "the target",
) -> dict[str, Any]:
    """``observations`` scored again (``evidence_contract.score``), checked against what the
    run recorded: each model's weighted support ratio against barren ground (``factors``) and relative
    weight (``weights``), and, where given, each observation's factor against barren ground by
    ``(observation, model)`` (``contributions``, the run's ``against_barren``). Refused where any
    differs by more than :data:`REPRODUCED_WITHIN`, or where the run recorded a contribution
    the scoring does not make or the other way round."""

    scored = contract.score(compiled, observations)
    differs = []
    for key in compiled.model.keys:
        for name, found, recorded in (
            ("support ratio", scored["support_ratios"], factors),
            ("relative weight", scored["probabilities"], weights),
        ):
            if key not in recorded:
                differs.append(f"no recorded {name} of {key}")
            elif not _close(float(found[key]), float(recorded[key])):
                differs.append(f"{name} of {key} {found[key]:.12g}, recorded {recorded[key]:.12g}")
    if contributions is not None:
        found = log10_factors(scored, compiled.barren)
        held = {(name, key) for name, row in found.items() for key in row}
        for name, key in sorted(held | set(contributions)):
            if (name, key) not in contributions or (name, key) not in held:
                differs.append(f"{name} under {key} is scored once but not twice")
                continue
            recorded = float(contributions[name, key])
            log = found[name][key]
            value = 10**log if math.isfinite(log) else (math.inf if log > 0 else 0.0)
            if math.isnan(log):
                value = math.nan
            if not _close(value, recorded):
                differs.append(f"{name} under {key} {value:.12g}, recorded {recorded:.12g}")
    if differs:
        raise ValueError(
            f"{label} scored again from its recorded observations does not give the run's "
            f"numbers: {'; '.join(differs[:6])}"
        )
    return scored


def log10_factors(scored: Mapping[str, Any], barren: str) -> dict[str, dict[str, float]]:
    """Each scored observation's factor against barren ground under each model, in log10: its
    likelihood under the model, raised to its weight, over barren ground's. Their sum over the
    observations is the model's log10 weighted support ratio against barren ground."""

    found: dict[str, dict[str, float]] = {}
    for name, item in scored["contributions"].items():
        likelihood = item["likelihood"]
        reference = likelihood[barren]
        found[name] = {
            key: _log10_ratio(float(value), float(reference)) for key, value in likelihood.items()
        }
    return found


def _log10_ratio(value: float, reference: float) -> float:
    if value > 0 and reference > 0:
        return math.log10(value) - math.log10(reference)
    if value > 0:
        return math.inf
    return -math.inf if reference > 0 else math.nan


def family_factors(factors: Mapping[str, Mapping[str, float]]) -> dict[str, dict[str, float]]:
    """``factors`` (log10, by observation and model, :func:`log10_factors`) summed within each
    family of evidence (``evidence_contract.family_of``), in the order of
    ``evidence_contract.FAMILIES``."""

    found: dict[str, dict[str, float]] = {}
    for name, row in factors.items():
        family = found.setdefault(contract.family_of(name), {})
        for key, value in row.items():
            family[key] = family.get(key, 0.0) + value
    order = list(contract.FAMILIES)
    return dict(
        sorted(found.items(), key=lambda item: order.index(item[0]) if item[0] in order else 99)
    )


def leave_family_out(
    compiled, observations: Mapping[str, contract.Observation]
) -> list[dict[str, Any]]:
    """The target scored again with each family of evidence it showed left out in turn: one
    entry per family with at least one scored observation, in the order of
    ``evidence_contract.FAMILIES``, each with the family, the observations left out and the
    score (``evidence_contract.score``) of what is left. A family set aside or not observed
    moved nothing and is not scored again."""

    present = []
    for name, item in observations.items():
        family = contract.family_of(name)
        if item.scored and name in compiled.model.likelihoods and family not in present:
            present.append(family)
    order = list(contract.FAMILIES)
    present.sort(key=lambda family: order.index(family) if family in order else len(order))
    found = []
    for family in present:
        left = contract.without(observations, {family})
        found.append(
            {
                "family": family,
                "left_out": sorted(set(observations) - set(left)),
                "scored": contract.score(compiled, left),
            }
        )
    return found


def with_equal_priors(compiled, observations: Mapping[str, contract.Observation]) -> dict:
    """The target scored with every model given the same prior: its ranking is then its
    ranking by support ratio, the evidence alone."""

    keys = compiled.model.keys
    return contract.score(compiled, observations, priors=dict.fromkeys(keys, 1.0 / len(keys)))


def factors_needed(compiled) -> dict[str, float]:
    """The weighted support ratio against barren ground each model needs for its relative weight to reach
    barren ground's under the licence's priors: barren ground's prior over the model's. Barren
    ground ranks first exactly where every model's factor falls short of its own."""

    priors = compiled.model.priors
    barren = float(priors[compiled.barren])
    return {
        key: (barren / float(value) if value > 0 else math.inf)
        for key, value in priors.items()
        if key != compiled.barren
    }


def separation(factors: Mapping[str, float], first: str, second: str) -> dict[str, Any]:
    """How far the evidence separates ``first`` from ``second``: the support ratio between them,
    the ratio of their factors against barren ground (``factors``), with its log10 and the band
    (``deposit_bands.glow_band``, Kass and Raftery 1995) the larger of it and its inverse falls
    in, and which of the two the evidence favours."""

    a, b = float(factors[first]), float(factors[second])
    ratio = a / b if b > 0 else (math.inf if a > 0 else math.nan)
    larger = max(ratio, 1.0 / ratio) if ratio > 0 and math.isfinite(ratio) else ratio
    return {
        "first": first,
        "second": second,
        "ratio": ratio,
        "log10": math.log10(ratio) if ratio > 0 else -math.inf,
        "band": glow_band(larger),
        "favours": first if ratio >= 1 else second,
    }


def _row(compiled, name: str, key: str, given: tuple[str, ...] | None) -> dict[str, float]:
    """A model's probability of each level of the kind ``name`` that is still open to the
    target: its row (``deposit_hypotheses.marginal_row``), renormalised over the levels it was
    drawn as where its selection fixes the rest."""

    row = hypotheses.marginal_row(compiled.model, name, key)
    if not given:
        return row
    total = sum(row[level] for level in given)
    return {level: (row[level] / total if total > 0 else 0.0) for level in given}


def discriminating(
    compiled,
    first: str,
    second: str,
    observations: Mapping[str, contract.Observation],
    scored: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Every kind of evidence the target has a record of, by how far the catalogue's rows set
    ``first`` and ``second`` apart: their Jeffreys divergence (Jeffreys 1946), the sum over the
    levels still open to the target of the difference of the two rows' probabilities times the
    log of their ratio, which is the weight of evidence (in nats) one whole observation of the
    kind is expected to give between the two, summed over which of the two holds (Good 1950).
    With it, the level that most favours each and the factor it would give, what the target
    shows now and the weight it was scored at. A level one row rules out and the other allows
    separates them without bound. Ordering the kinds by this divergence is a judgement: it
    ranks what a whole new observation could do, not what the target's own support would let
    it weigh."""

    found: list[dict[str, Any]] = []
    for name, item in observations.items():
        if name not in compiled.model.likelihoods:
            continue
        a = _row(compiled, name, first, item.given)
        b = _row(compiled, name, second, item.given)
        levels = [level for level in a if a[level] > 0 or b[level] > 0]
        if not levels:
            continue
        divergence = 0.0
        for level in levels:
            if a[level] > 0 and b[level] > 0:
                divergence += (a[level] - b[level]) * math.log(a[level] / b[level])
            else:
                divergence = math.inf
        ratios = {level: ratio(a[level], b[level]) for level in levels}
        for_first = max(levels, key=lambda level: ratios[level])
        for_second = min(levels, key=lambda level: ratios[level])
        contribution = scored["contributions"].get(name)
        shown = item.levels if item.observed else None
        found.append(
            {
                "evidence": name,
                "family": contract.family_of(name),
                "status": item.status,
                "levels": list(shown) if shown else None,
                "given": list(item.given) if item.given else None,
                "weight": contribution["weight"] if contribution else None,
                "now": ratio(contribution["likelihood"][first], contribution["likelihood"][second])
                if contribution
                else None,
                "divergence": divergence,
                "for_first": for_first,
                "for_first_ratio": ratios[for_first],
                "for_second": for_second,
                "for_second_ratio": ratios[for_second],
            }
        )
    found.sort(key=lambda row: (-float(row["divergence"]), str(row["evidence"])))
    return found


def ratio(a: float, b: float) -> float:
    """``a`` over ``b``, unbounded where only ``b`` is nought and undefined where both are."""

    if b > 0:
        return a / b
    return math.inf if a > 0 else math.nan
