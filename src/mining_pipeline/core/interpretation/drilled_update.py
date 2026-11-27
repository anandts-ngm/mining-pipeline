"""An area's deposit-model weights after drilling: its weights before drilling updated by the
evidence of the holes drilled in it, as the deposit-hypotheses scorer updates weights.

The weights before drilling are the deposit-hypotheses run's: the licence's priors updated by
what the area's surface evidence showed. ``drilling.deposit-check`` reads what each drilled hole
shows as the catalogue's levels (its host rock and intrusion proximity, logged magnetite and
sulphides, the alteration of each mineral system and each model's pathfinder suite in the core).
Those levels are scored here by the same likelihood rows, family rules and link between the host
rock and the intrusion proximity as the scorer applies to an area (``deposit_hypotheses.posterior``),
and Bayes' rule updates the weights before drilling by them.

- **Nothing counted twice.** A kind of evidence the area's surface observed is already in its
  weights, so a hole's reading of the same kind (logged magnetite where a magnetic model read
  the area, the core's suites where its soils were read) is not counted again. The suites, and
  the systems, count together as one kind (``deposit_evidence.family_weights``), so a hole's
  member of a family the surface observed any member of is not counted either: the rule
  ``drilling.hole-value`` applies to the holes it values (``information_value.new_readings``).
  The host rock and the intrusion proximity are one observation joined by the map's link (the
  catalogue's ``given``): a hole's reading of one of them that the surface did not observe is
  scored given the surface's reading of the other, as the scorer scores the pair, and is left
  out where the link makes the two impossible together (``deposit_evidence.conditioned``).
- **Holes in one area are one observation of each kind.** An area's holes read one target, whose
  level of a kind the catalogue's row gives once; they are neither independent readings of it
  nor known to be the same reading. Each unit of evidence (a kind, a family, or the host rock
  with the intrusion proximity) counts for the area as ``kind_weight`` of one observation, the
  weight the area's own surface reading of a kind carries, and the holes that read it share that
  weight equally: each hole's likelihood of the unit is raised to ``kind_weight / n`` for n such
  holes, so the area scores the geometric mean of its holes' likelihoods. This is the scorer's
  own rule for readings that measure one thing several times over (``family_weights``), the
  weighting a composite likelihood gives the members of a fully dependent cluster (Varin, Reid
  and Firth 2011, Statistica Sinica 21, 5-42), and a tempered likelihood in the sense of general
  Bayesian updating (Bissiri, Holmes and Walker 2016, Journal of the Royal Statistical Society B
  78, 1103-1130). Counting each hole as an independent observation would multiply one fact n
  times over, as scoring every suite apart would.
- **The update.** The weight of each model after drilling is its weight before times the holes'
  likelihood of it, normalised; its Bayes factor against barren ground is its factor before
  times the holes' factor. The priors enter only through the weights before, so the result is
  what the scorer gives the area with the holes' readings added to its observations.

The levels are the deposit check's; nothing here reads a log or a reading again.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from mining_pipeline.core.interpretation import deposit_hypotheses as hypotheses
from mining_pipeline.core.interpretation.deposit_evidence import Observation, family_weights
from mining_pipeline.core.interpretation.deposit_models import CompiledHypotheses

__all__ = [
    "BASIS",
    "GEOLOGY",
    "IMPOSSIBLE",
    "SEEN",
    "AreaHoles",
    "Reading",
    "area_holes",
    "hole_factors",
    "kind_of",
    "log_likelihood",
    "reading_log_likelihoods",
    "unit_of",
    "updated",
]

#: The unit the host rock and the intrusion proximity form: one observation joined by the map's
#: link, as the deposit maps count them in one geology family.
GEOLOGY = "geology"

BASIS = (
    "Each area's weights before drilling (the deposit-hypotheses run's) are updated by Bayes' "
    "rule with the evidence of the holes drilled in it (every hole whose trace crosses it), each "
    "hole's levels as the deposit check read them and scored by the catalogue's likelihood rows "
    "and the scorer's family rules. A kind of evidence the area's surface already observed is in "
    "its weights and is not counted again, and no member of a family (the suites, the systems) "
    "the surface observed any member of; the host rock and the intrusion proximity are scored "
    "together by the map's link, a hole's reading of one given the surface's reading of the "
    "other. The holes in one area read one target, so each unit of evidence counts for the area "
    "as one observation (the processing standard's drilled_kind_weight), the holes that read it "
    "sharing that weight equally: the area scores the geometric mean of its holes' likelihoods, "
    "the scorer's rule for readings that measure one thing several times over, the weighting a "
    "composite likelihood gives a fully dependent cluster (Varin, Reid and Firth 2011, "
    "Statistica Sinica 21, 5-42) and a tempered likelihood (Bissiri, Holmes and Walker 2016, "
    "Journal of the Royal Statistical Society B 78, 1103-1130). A model's weight after drilling "
    "is its weight before times the holes' likelihood of it, normalised, and its Bayes factor "
    "against barren ground its factor before times the holes'."
)


def unit_of(name: str) -> str:
    """The unit of evidence ``name`` counts in: its family for a family member
    (``geochemistry:<model>`` in ``geochemistry``), ``GEOLOGY`` for the host rock and the
    intrusion proximity, and the kind itself otherwise."""

    if ":" in name:
        return name.split(":", 1)[0]
    return GEOLOGY if name in ("host_rock", "intrusion_proximity") else name


@dataclass(frozen=True)
class Reading:
    """One hole's reading of one unit of evidence the area's surface did not observe: the kinds
    of the unit it observed (``observations``), the area's surface readings of the kinds linked
    to them, which they are scored given (``context``), and the share of the area's kind weight
    the reading carries (``share``: the kind weight over the number of holes that read the
    unit). Within the hole the members of a family share one weight, as the scorer shares it."""

    hole: str
    unit: str
    observations: Mapping[str, Observation]
    context: Mapping[str, Observation]
    share: float

    @property
    def signature(self) -> tuple:
        """What the reading's likelihood depends on, so holes that read alike are scored once."""

        def levels(items: Mapping[str, Observation]) -> tuple:
            return tuple(sorted((name, tuple(item.levels or ())) for name, item in items.items()))

        return levels(self.observations), levels(self.context), self.share


def kind_of(name: str) -> str:
    """The kind of evidence ``name`` is named by in words: a family member by its family
    (``geochemistry``), any other kind by itself."""

    return name.split(":", 1)[0]


@dataclass(frozen=True)
class AreaHoles:
    """The drilled evidence of one area: every hole placed in it (``holes``), each hole's
    reading of each unit its surface did not observe (``readings``), how many holes each kind
    counted is read by (``added``, by ``kind_of``), the kinds its holes showed that are not
    counted, with why (``not_counted``), and the kind weight the readings were weighted by."""

    holes: tuple[str, ...]
    readings: tuple[Reading, ...]
    added: Mapping[str, int]
    not_counted: Mapping[str, str]
    kind_weight: float

    @property
    def counted(self) -> bool:
        """Whether any hole adds a reading, so the weights after drilling differ from before."""

        return bool(self.readings)


#: Why a hole's reading of a kind is not counted.
SEEN = "observed at the surface"
IMPOSSIBLE = "impossible beside the surface's reading by the map's link"


def area_holes(
    compiled: CompiledHypotheses,
    surface: Mapping[str, Observation],
    holes: Mapping[str, Mapping[str, Observation]],
    kind_weight: float,
) -> AreaHoles:
    """The readings of the holes drilled in an area (``holes``: each hole's observations, as the
    deposit check recorded them) that its weights before drilling do not hold, the area's
    surface having observed ``surface`` (the deposit-hypotheses run's observations of it).

    Refused: a kind weight outside (0, 1], the range the scorer takes an observation's weight
    in."""

    if not 0.0 < kind_weight <= 1.0:
        raise ValueError(f"the kind weight {kind_weight} must lie in (0, 1]")
    model = compiled.model
    seen = {name: item for name, item in surface.items() if item.observed}
    families = {unit_of(name) for name in seen if ":" in name}
    not_counted: dict[str, str] = {}
    kept: dict[tuple[str, str], dict[str, Observation]] = {}
    contexts: dict[tuple[str, str], dict[str, Observation]] = {}
    for hole, observations in holes.items():
        for name, item in observations.items():
            if not item.observed or name not in model.likelihoods:
                continue
            unit = unit_of(name)
            if name in seen or (":" in name and unit in families):
                not_counted[kind_of(name)] = SEEN
                continue
            context = _context(model, name, item, seen)
            if context is None:
                not_counted.setdefault(kind_of(name), IMPOSSIBLE)
                continue
            kept.setdefault((hole, unit), {})[name] = item
            contexts.setdefault((hole, unit), {}).update(context)
    per_unit = Counter(unit for _hole, unit in kept)
    readings = [
        Reading(
            hole=hole,
            unit=unit,
            observations=observed,
            context=contexts[hole, unit],
            share=kind_weight / per_unit[unit],
        )
        for (hole, unit), observed in kept.items()
    ]
    added = Counter(
        kind for reading in readings for kind in {kind_of(name) for name in reading.observations}
    )
    return AreaHoles(
        holes=tuple(holes),
        readings=tuple(readings),
        added=dict(added),
        not_counted=not_counted,
        kind_weight=kind_weight,
    )


def _context(
    model: hypotheses.HypothesisModel,
    name: str,
    item: Observation,
    seen: Mapping[str, Observation],
) -> dict[str, Observation] | None:
    """The surface's readings a hole's reading of ``name`` is scored given: the kind it is
    conditioned on, or the kinds conditioned on it, where the surface observed them; ``None``
    where the map's link makes the hole's levels impossible beside the surface's, as the scorer
    leaves out a conditioned kind it cannot score (``deposit_evidence.conditioned``)."""

    found: dict[str, Observation] = {}
    link = model.conditionals.get(name)
    if link is not None and link.given in seen:
        if hypotheses.contradicts(model, name, item.levels, seen[link.given].levels):
            return None
        found[link.given] = seen[link.given]
    for kind, other in model.conditionals.items():
        if other.given == name and kind in seen:
            if hypotheses.contradicts(model, kind, seen[kind].levels, item.levels):
                return None
            found[kind] = seen[kind]
    return found


def _levels(items: Mapping[str, Observation]) -> dict[str, Any]:
    return {name: item.levels for name, item in items.items()}


def _reading_log_likelihood(
    model: hypotheses.HypothesisModel, reading: Reading
) -> dict[str, float]:
    """Each model's log-likelihood of one reading given its context, times the reading's share:
    the scorer's log-likelihood of the reading with its context (the family's members in the
    hole sharing one weight), less that of the context alone, which is the log of the reading's
    probability given the surface's linked reading (by Bayes' rule over the joint the link
    defines, where the surface read the kind conditioned on the hole's)."""

    both = hypotheses.posterior(
        model,
        {**_levels(reading.context), **_levels(reading.observations)},
        weights=family_weights(reading.observations),
    )["log_likelihood"]
    if not reading.context:
        return {key: reading.share * value for key, value in both.items()}
    alone = hypotheses.posterior(model, _levels(reading.context))["log_likelihood"]
    # A model the surface's reading already rules out keeps no weight whatever the hole shows.
    return {
        key: reading.share * (both[key] - alone[key]) if math.isfinite(alone[key]) else 0.0
        for key in model.keys
    }


def reading_log_likelihoods(
    compiled: CompiledHypotheses, area: AreaHoles
) -> list[tuple[Reading, dict[str, float]]]:
    """Each reading of ``area`` with each model's weighted log-likelihood of it, holes that read
    alike scored once."""

    model = compiled.model
    scored: dict[tuple, dict[str, float]] = {}
    found = []
    for reading in area.readings:
        key = reading.signature
        if key not in scored:
            scored[key] = _reading_log_likelihood(model, reading)
        found.append((reading, scored[key]))
    return found


def log_likelihood(compiled: CompiledHypotheses, area: AreaHoles) -> dict[str, float]:
    """Each model's weighted log-likelihood of every reading of the holes in ``area``: what the
    holes add to the area's log-likelihood of the evidence."""

    total = dict.fromkeys(compiled.model.keys, 0.0)
    for _reading, scored in reading_log_likelihoods(compiled, area):
        for key, value in scored.items():
            total[key] += value
    return total


def updated(
    weights: Mapping[str, float],
    factors: Mapping[str, float],
    holes: Mapping[str, float],
    barren: str,
) -> tuple[dict[str, float], dict[str, float]]:
    """The relative weights and Bayes factors against ``barren`` after drilling: ``weights`` and
    ``factors`` before drilling updated by the holes' log-likelihood of each model (``holes``,
    :func:`log_likelihood`) by Bayes' rule."""

    score = {
        key: (math.log(weight) if weight > 0 else -math.inf) + holes[key]
        for key, weight in weights.items()
    }
    finite = [value for value in score.values() if math.isfinite(value)]
    if not finite:
        raise ValueError("the drilled holes rule out every model the area's weights hold")
    peak = max(finite)
    raw = {
        key: math.exp(value - peak) if math.isfinite(value) else 0.0 for key, value in score.items()
    }
    total = math.fsum(raw.values())
    after = {key: value / total for key, value in raw.items()}
    found = {}
    for key, factor in factors.items():
        difference = holes[key] - holes[barren]
        if key == barren:
            found[key] = 1.0
        elif math.isnan(factor) or math.isnan(difference):
            found[key] = math.nan
        else:
            found[key] = factor * (math.exp(difference) if difference < 700.0 else math.inf)
    return after, found


def hole_factors(
    readings: Sequence[tuple[Reading, Mapping[str, float]]], barren: str
) -> dict[str, dict[str, float]]:
    """Each hole's share of the holes' log Bayes factor against ``barren``, by model: the sum
    over its readings of each model's log-likelihood less barren ground's. The shares add up to
    the holes' log Bayes factor, so they say which hole moved which model's weight and how far."""

    found: dict[str, dict[str, float]] = {}
    for reading, scored in readings:
        own = found.setdefault(reading.hole, dict.fromkeys(scored, 0.0))
        for key, value in scored.items():
            own[key] += value - scored[barren]
    return found
