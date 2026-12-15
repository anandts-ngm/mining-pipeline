"""Deposit-model hypotheses for each interpreted body, scored by Bayes' rule.

Each hypothesis declares a prior and, for every kind of evidence, the probability of each
observable level under it (``P(level | hypothesis)``). Both come from a declared configuration
with the basis of every number; nothing here holds a probability of its own. A body's posterior
is its prior times the probability of what was observed under each hypothesis, normalised:

    P(H | evidence) is proportional to P(H) times the product over evidence k of P(e_k | H)

Evidence that was not observed is left out rather than scored as absent: an IP line that never
crossed a body says nothing about its chargeability, and an element no hole analysed near it
says nothing about its geochemistry. Where an observation narrows the level only partly (a
3-D chargeability body has no resistivity, so it is conductive or resistive), its likelihood is
the sum over the levels it allows.

The kinds of evidence are treated as independent given the hypothesis (naive Bayes), except
where a model declares one kind scored given another (``HypothesisModel.conditionals``), which
is then scored by the chain rule. They are not quite independent elsewhere: a large body tends
to be a volume, and a magnetic body near a chargeable one is both. Counting correlated evidence
twice sharpens the posterior, so each body also carries the contribution of every kind of
evidence, and the posterior is a ranking of explanations under stated assumptions, not a
frequency of deposits.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

__all__ = [
    "EVIDENCE",
    "Conditional",
    "HypothesisModel",
    "conditional_likelihood",
    "context_of",
    "contradicts",
    "deposit_preference",
    "hypotheses_from",
    "level_of",
    "load_hypotheses",
    "marginal_row",
    "observation_likelihood",
    "posterior",
    "relative_weights",
    "shape_level",
]

#: The evidence a body can show and the levels each takes, in a configuration of this module's
#: own form (:func:`hypotheses_from`). The cut values that turn a measurement into a level are
#: declared with the likelihoods. A model compiled from the general deposit catalogue
#: (``deposit_models``) declares its own kinds of evidence and their levels instead.
EVIDENCE: dict[str, tuple[str, ...]] = {
    "shape": ("tabular_steep", "tabular_moderate", "tabular_flat", "rod", "volume"),
    "size": ("small", "medium", "large"),
    "top": ("near_surface", "buried"),
    "magnetic": ("strong", "moderate", "adjacent", "absent"),
    "ip": (
        "chargeable_conductive",
        "chargeable_resistive",
        "adjacent_chargeable",
        "not_chargeable",
    ),
}
_TOLERANCE = 1e-6


@dataclass(frozen=True)
class Conditional:
    """A kind of evidence scored given another (``given``) that the same observation decides in
    part: each level of ``given`` in ``implies`` fixes this kind's level outright (a target in an
    intrusive host is inside an intrusion), and under any other level of ``given`` this kind
    takes none of the fixed levels."""

    given: str
    implies: Mapping[str, str]


@dataclass(frozen=True)
class HypothesisModel:
    """The declared hypotheses, priors, likelihoods and level cuts, as read and checked.

    ``levels`` names the levels of every kind of evidence the likelihoods score; an observation
    of a level its kind does not have is refused rather than scored as nothing. ``conditionals``
    names the kinds scored given another (:class:`Conditional`), none in this module's own
    form.
    """

    hypotheses: dict[str, dict[str, Any]]
    priors: dict[str, float]
    likelihoods: dict[str, dict[str, dict[str, float]]]
    elements: dict[str, dict[str, float]]
    cuts: dict[str, dict[str, float]]
    document: dict[str, Any]
    path: Path | None = None
    levels: dict[str, tuple[str, ...]] = field(default_factory=lambda: dict(EVIDENCE))
    conditionals: dict[str, Conditional] = field(default_factory=dict)

    @property
    def keys(self) -> tuple[str, ...]:
        return tuple(self.hypotheses)


def context_of(model: HypothesisModel, name: str, observations: Mapping[str, Any]) -> Any:
    """The levels the kind ``name`` is scored given, from ``observations`` (evidence name to its
    levels, ``None`` where not observed): the conditioning kind's, ``None`` where ``name`` is
    not conditioned or its conditioning kind was not observed."""

    link = model.conditionals.get(name)
    return None if link is None else observations.get(link.given)


def _probability(value: Any, where: str) -> float:
    if not isinstance(value, int | float) or not math.isfinite(float(value)):
        raise ValueError(f"{where} must be a number")
    if not 0.0 <= float(value) <= 1.0:
        raise ValueError(f"{where} must lie between 0 and 1")
    return float(value)


def load_hypotheses(path: Path) -> HypothesisModel:
    """Read a declared hypothesis configuration and refuse anything incomplete or improper.

    Priors must sum to one, every likelihood table must give each hypothesis a probability for
    every level summing to one, and every number must sit beside its basis.
    """

    path = Path(path)
    document = json.loads(path.read_text(encoding="utf-8"))
    return hypotheses_from(document, path=path)


def hypotheses_from(document: Mapping[str, Any], *, path: Path | None = None) -> HypothesisModel:
    hypotheses = document.get("hypotheses")
    if not isinstance(hypotheses, Mapping) or len(hypotheses) < 2:
        raise ValueError("declare at least two hypotheses")
    priors: dict[str, float] = {}
    for key, item in hypotheses.items():
        if not str(item.get("prior_basis", "")).strip():
            raise ValueError(f"hypothesis {key} has no prior_basis")
        if not isinstance(item.get("expected"), Mapping):
            raise ValueError(f"hypothesis {key} declares no expected signature")
        priors[str(key)] = _probability(item.get("prior"), f"prior of {key}")
    if abs(sum(priors.values()) - 1.0) > _TOLERANCE:
        raise ValueError(f"priors sum to {sum(priors.values()):g}, not 1")
    evidence = document.get("evidence")
    if not isinstance(evidence, Mapping):
        raise ValueError("declare the evidence likelihoods")
    likelihoods: dict[str, dict[str, dict[str, float]]] = {}
    cuts: dict[str, dict[str, float]] = {}
    for name, levels in EVIDENCE.items():
        table = evidence.get(name)
        if not isinstance(table, Mapping):
            raise ValueError(f"no likelihood table for {name}")
        if not str(table.get("basis", "")).strip():
            raise ValueError(f"likelihood table {name} has no basis")
        rows = table.get("likelihood")
        if not isinstance(rows, Mapping) or set(rows) != set(priors):
            raise ValueError(f"likelihood table {name} must give every hypothesis, and no other")
        likelihoods[name] = {}
        for key, row in rows.items():
            if not isinstance(row, Mapping) or set(row) != set(levels):
                raise ValueError(f"{name} likelihood of {key} must give the levels {levels}")
            values = {level: _probability(row[level], f"P({level} | {key})") for level in levels}
            if abs(sum(values.values()) - 1.0) > _TOLERANCE:
                raise ValueError(
                    f"P({name} | {key}) sums to {sum(values.values()):g} over its levels, not 1"
                )
            likelihoods[name][str(key)] = values
        cuts[name] = {
            str(cut): float(value)
            for cut, value in (table.get("cuts") or {}).items()
            if isinstance(value, int | float)
        }
    table = document.get("elements")
    elements: dict[str, dict[str, float]] = {}
    if table is not None:
        if not str(table.get("basis", "")).strip():
            raise ValueError("the element likelihoods have no basis")
        for element, row in (table.get("anomalous_likelihood") or {}).items():
            if set(row) != set(priors):
                raise ValueError(f"element {element} must give every hypothesis, and no other")
            elements[str(element)] = {
                str(key): _probability(value, f"P({element} anomalous | {key})")
                for key, value in row.items()
            }
    _require_cuts(cuts)
    return HypothesisModel(
        hypotheses={str(key): dict(item) for key, item in hypotheses.items()},
        priors=priors,
        likelihoods=likelihoods,
        elements=elements,
        cuts=cuts,
        document=dict(document),
        path=path,
    )


def _require_cuts(cuts: Mapping[str, Mapping[str, float]]) -> None:
    needed = {
        "shape": ("steep_from_deg", "flat_below_deg"),
        "size": ("small_below_m", "large_from_m"),
        "top": ("buried_from_m",),
    }
    for name, keys in needed.items():
        missing = [key for key in keys if key not in cuts.get(name, {})]
        if missing:
            raise ValueError(f"evidence {name} declares no cut {', '.join(missing)}")


def relative_weights(
    log_score: Mapping[str, float],
    ruled_out: str,
    total: Callable[[Iterable[float]], float] = sum,
) -> dict[str, float]:
    """Each model's share of the whole from its log score: its exponential over the total of
    all of them, each taken from the greatest finite score so that none overflows. A score that
    is not finite weighs nought; where none is finite, ``ValueError(ruled_out)``.

    ``total`` adds the exponentials up. Each caller keeps the summation it has always used
    (``sum`` here, ``math.fsum`` for the drilled update), since the two can differ in the last
    bit and the weights a run recorded must not move."""

    finite = [value for value in log_score.values() if math.isfinite(value)]
    if not finite:
        raise ValueError(ruled_out)
    peak = max(finite)
    weights = {
        key: math.exp(value - peak) if math.isfinite(value) else 0.0
        for key, value in log_score.items()
    }
    whole = total(weights.values())
    return {key: weight / whole for key, weight in weights.items()}


def posterior(
    model: HypothesisModel,
    observations: Mapping[str, Any],
    elements: Mapping[str, bool | None] | None = None,
    *,
    weights: Mapping[str, float] | None = None,
    given: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Posterior over the hypotheses, and what each observation contributed.

    ``observations`` maps an evidence name to the levels the body allows (one level, several,
    or ``None`` for not observed). ``elements`` maps an element to ``True`` (anomalous),
    ``False`` (analysed and below its fence) or ``None`` (not analysed nearby). The
    contribution of an observation is its likelihood under each hypothesis divided by the mean
    over the hypotheses, so a value above one favours that hypothesis.

    ``weights`` raises an observation's likelihood to a power (1 where not given). Observations
    that measure one thing several times over, such as the suites of several deposit models read
    from the same samples, share a weight that sums to one, so together they count as one
    observation (each hypothesis scores their geometric mean) instead of once each. Its
    contribution is that of the weighted likelihood, and records the weight.

    ``given`` names, for an observation, the levels its target was selected for: a body drawn
    at a model's upper percentile is magnetic or chargeable because it was drawn, whatever the
    hypothesis. Its likelihood is then the probability of the observed levels among those
    (``P(observed | H) / P(given | H)``), so only what it shows beyond its selection counts; an
    observation that shows no more than its selection scores one under every hypothesis.

    A kind the model scores given another (``model.conditionals``: intrusion proximity given
    the host rock, which the same map polygons decide) takes the probability of its levels given
    the conditioning kind's observed levels, so the two count once together, as their joint
    probability (:func:`conditional_likelihood`); its contribution records those levels
    (``given_by``, ``given_levels``).

    The result also holds each hypothesis's weighted log-likelihood of all the evidence
    (``log_likelihood``, the prior left out), from which a support ratio between two hypotheses
    is read without the priors.
    """

    keys = model.keys
    log_score = {
        key: math.log(model.priors[key]) if model.priors[key] > 0 else -math.inf for key in keys
    }
    log_likelihood = dict.fromkeys(keys, 0.0)
    contributions: dict[str, dict[str, Any]] = {}
    for name, observed in observations.items():
        if observed is None or name not in model.likelihoods:
            continue
        levels = _levels(model, name, observed)
        condition = (given or {}).get(name)
        context = context_of(model, name, observations)
        likelihood = observation_likelihood(model, name, levels, condition, context)
        weight = float((weights or {}).get(name, 1.0))
        if not math.isfinite(weight) or not 0.0 < weight <= 1.0:
            raise ValueError(f"the weight of {name} must lie in (0, 1]")
        likelihood = {key: value**weight for key, value in likelihood.items()}
        _add(log_score, likelihood)
        _add(log_likelihood, likelihood)
        contributions[name] = {
            "observed": list(levels),
            "weight": weight,
            **({"given": list(_levels(model, name, condition))} if condition is not None else {}),
            **(
                {
                    "given_by": model.conditionals[name].given,
                    "given_levels": list(_levels(model, model.conditionals[name].given, context))
                    if context is not None
                    else None,
                }
                if name in model.conditionals
                else {}
            ),
            **_relative(likelihood),
        }
    for element, anomalous in (elements or {}).items():
        if anomalous is None or element not in model.elements:
            continue
        rates = model.elements[element]
        likelihood = {key: rates[key] if anomalous else 1.0 - rates[key] for key in keys}
        _add(log_score, likelihood)
        _add(log_likelihood, likelihood)
        contributions[f"element {element}"] = {
            "observed": ["anomalous" if anomalous else "below fence"],
            **_relative(likelihood),
        }
    probabilities = relative_weights(
        log_score, "every hypothesis is ruled out by the declared likelihoods"
    )
    ranked = sorted(probabilities, key=probabilities.__getitem__, reverse=True)
    return {
        "probabilities": probabilities,
        "ranked": ranked,
        "top": ranked[0],
        "summary": ", ".join(
            f"{model.hypotheses[key].get('label', key)} {100 * probabilities[key]:.0f} %"
            for key in ranked
            if probabilities[key] >= 0.005
        ),
        "contributions": contributions,
        "log_likelihood": log_likelihood,
    }


def deposit_preference(scored: Mapping[str, Any], barren: str) -> dict[str, Any]:
    """Which deposit model the evidence prefers over the others, barren ground left out.

    ``leading`` is the first model other than ``barren`` in ``scored["ranked"]``. Where other
    deposit models hold the same relative weight (to a relative 1e-9), the ranking's order,
    the catalogue's, put it first and the evidence prefers none of them: ``tied_with`` names
    them. Where no observation was scored, every factor is one and the ranking is the priors'
    alone (``prior_only``). Neither changes ``leading``; both say what it does not mean
    (audit HYP-07)."""

    weights = scored["probabilities"]
    deposits = [key for key in scored["ranked"] if key != barren]
    leading = deposits[0] if deposits else None
    tied = [
        key
        for key in deposits[1:]
        if leading is not None and math.isclose(weights[key], weights[leading], rel_tol=1e-9)
    ]
    return {
        "leading": leading,
        "tied_with": tied,
        "prior_only": not scored.get("contributions"),
    }


def observation_likelihood(
    model: HypothesisModel, name: str, observed: Any, given: Any = None, context: Any = None
) -> dict[str, float]:
    """Each hypothesis's probability of one observation, unweighted: the row summed over the
    levels it allows, or, with ``given``, the probability of those levels among the levels the
    target was selected for (see :func:`posterior`).

    A kind the model scores given another (``model.conditionals``) is scored by the chain rule:
    ``context`` holds the levels the conditioning kind was observed at, ``None`` where it was not
    observed (:func:`conditional_likelihood`)."""

    levels = _levels(model, name, observed)
    if name in model.conditionals:
        if given is not None:
            raise ValueError(
                f"{name} is scored given {model.conditionals[name].given}, not given a selection"
            )
        return conditional_likelihood(model, name, levels, context)
    if given is not None:
        return _conditioned(model, name, levels, _levels(model, name, given))
    rows = model.likelihoods[name]
    return {key: sum(rows[key][level] for level in levels) for key in model.keys}


def conditional_likelihood(
    model: HypothesisModel, name: str, levels: tuple[str, ...], context: Any = None
) -> dict[str, float]:
    """P(``levels`` of ``name`` | the conditioning kind's observed ``context``, hypothesis), by
    the chain rule over the conditioning kind's levels.

    A conditioning level the declared link fixes (``Conditional.implies``) fixes this kind's
    level outright; under any other, this kind takes its row without the fixed levels,
    renormalised. So with ``context`` the observed conditioning levels, the probability is
    sum over h in context of P(h | H) P(levels | h, H), over sum over h of P(h | H); with
    ``context`` ``None`` (the conditioning kind not observed) the sum runs over all its levels,
    which is this kind's marginal row as the link reconciles it with the conditioning kind's."""

    link = model.conditionals[name]
    known = model.levels[link.given]
    condition = known if context is None else _levels(model, link.given, context)
    fixed = set(link.implies.values())
    found = {}
    for key in model.keys:
        host = model.likelihoods[link.given][key]
        row = model.likelihoods[name][key]
        free = sum(value for level, value in row.items() if level not in fixed)
        shown = sum(row[level] for level in levels if level not in fixed)
        weight = sum(host[h] for h in condition)
        joint = sum(
            host[h]
            * (
                float(link.implies[h] in levels)
                if h in link.implies
                else (shown / free if free > 0 else 0.0)
            )
            for h in condition
        )
        found[key] = joint / weight if weight > 0 else 0.0
    return found


def contradicts(model: HypothesisModel, name: str, levels: Any, context: Any) -> bool:
    """Whether the observed ``levels`` of a conditioned kind are impossible under the declared
    link given the conditioning kind's observed ``context``, whatever the hypothesis: every
    conditioning level allowed either fixes a level the observation does not allow, or forbids
    every level it does."""

    link = model.conditionals.get(name)
    if link is None or context is None:
        return False
    shown = set(_levels(model, name, levels))
    fixed = set(link.implies.values())
    for h in _levels(model, link.given, context):
        if (h in link.implies and link.implies[h] in shown) or (
            h not in link.implies and shown - fixed
        ):
            return False
    return True


def marginal_row(model: HypothesisModel, name: str, key: str) -> dict[str, float]:
    """A kind's probability of each of its levels under hypothesis ``key``: its row, or for a
    conditioned kind the row the link implies with the conditioning kind unobserved."""

    if name not in model.conditionals:
        return dict(model.likelihoods[name][key])
    return {
        level: conditional_likelihood(model, name, (level,))[key] for level in model.levels[name]
    }


def _levels(model: HypothesisModel, name: str, observed: Any) -> tuple[str, ...]:
    levels = (observed,) if isinstance(observed, str) else tuple(observed)
    unknown = [level for level in levels if level not in model.levels[name]]
    if unknown:
        raise ValueError(f"{name} has no level {unknown}")
    return levels


def _conditioned(
    model: HypothesisModel, name: str, levels: tuple[str, ...], given: tuple[str, ...]
) -> dict[str, float]:
    if not set(levels) <= set(given):
        raise ValueError(f"{name}: the levels {levels} lie outside the selection {given}")
    rows = model.likelihoods[name]
    found = {}
    for key, row in rows.items():
        selected = sum(row[level] for level in given)
        # A hypothesis that never yields a target selected this way cannot hold this one.
        found[key] = sum(row[level] for level in levels) / selected if selected > 0 else 0.0
    return found


def _add(log_score: dict[str, float], likelihood: Mapping[str, float]) -> None:
    for key, value in likelihood.items():
        log_score[key] += math.log(value) if value > 0 else -math.inf


def _relative(likelihood: Mapping[str, float]) -> dict[str, Any]:
    mean = sum(likelihood.values()) / len(likelihood)
    return {
        "likelihood": dict(likelihood),
        "relative": {
            key: (value / mean if mean > 0 else float("nan")) for key, value in likelihood.items()
        },
    }


def level_of(name: str, value: float | None, cuts: Mapping[str, float]) -> str | None:
    """The level of a measured size or depth to top, from the declared cuts."""

    if value is None or not math.isfinite(float(value)):
        return None
    if name == "size":
        if value < cuts["small_below_m"]:
            return "small"
        return "large" if value >= cuts["large_from_m"] else "medium"
    if name == "top":
        return "buried" if value >= cuts["buried_from_m"] else "near_surface"
    raise ValueError(f"{name} is not a measured level")


def shape_level(shape: str, shape_class: str, dip_deg: float | None, cuts) -> str | None:
    """``tabular_steep`` .. ``volume`` from a body's shape class and dip.

    A 2.5-D zone has no shape off its line, and a body open at depth (``open``) was shaped by
    the end of the interpretable ground; neither shows its shape.
    """

    if shape in ("section", "open"):
        return None
    if shape == "tabular" and dip_deg is not None:
        if dip_deg >= cuts["steep_from_deg"]:
            return "tabular_steep"
        return "tabular_flat" if dip_deg < cuts["flat_below_deg"] else "tabular_moderate"
    return "rod" if str(shape_class).startswith("rod") else "volume"
