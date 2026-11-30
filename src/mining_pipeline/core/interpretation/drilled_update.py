"""An area's deposit-model weights after drilling: the area scored again with what its holes read
directly in place of the surface's readings of the same evidence.

The weights before drilling are the deposit-hypotheses run's: the licence's priors updated by
what the area's surface evidence showed. ``drilling.deposit-check`` reads what each drilled hole
shows as the catalogue's levels (its host rock and intrusion proximity, logged magnetite and
sulphides, the alteration of each mineral system and each model's pathfinder suite in the core).

- **The hole's reading wins** (the owner's decision of 27 November 2026). The catalogue gives one
  row per kind of evidence for the level a target shows, so where a hole and the surface both
  read a kind they are two readings of one level, and the hole's is the rock itself at depth
  while the surface's is a proxy for it. Each unit a hole reads (``SUPERSEDES``: a kind, a
  family of suites or systems, or the host rock with the intrusion proximity) therefore replaces
  the surface's reading of the same unit for the area: logged rock and its band along the hole
  replace the map's host rock and intrusion proximity, logged magnetite the magnetic models'
  level, logged sulphides the IP models' chargeability, the core's logged alteration the
  satellite's, and the core's suites the soils'. A family and the host with its band are one
  observation each (``deposit_evidence.family_weights``, the catalogue's ``given``), so they are
  replaced whole. The surface's resistivity and rock chips have no reading in a hole and are
  kept, as is every unit no hole in the area reads; a unit only a hole reads is added.
- **Holes in one area are one observation of each unit.** An area's holes read one target, whose
  level of a kind the catalogue's row gives once; they are neither independent readings of it
  nor known to be the same reading. Each unit counts for the area as ``kind_weight`` of one
  observation, the weight a surface reading of it carries, and the holes that read it share that
  weight equally: each hole's likelihood of the unit is raised to ``kind_weight / n`` for n such
  holes, so the area scores the geometric mean of its holes' likelihoods. This is the scorer's
  own rule for readings that measure one thing several times over (``family_weights``), the
  weighting a composite likelihood gives the members of a fully dependent cluster (Varin, Reid
  and Firth 2011, Statistica Sinica 21, 5-42), and a tempered likelihood in the sense of general
  Bayesian updating (Bissiri, Holmes and Walker 2016, Journal of the Royal Statistical Society B
  78, 1103-1130). Within a hole the members of a family share one weight and the intrusion
  proximity is scored given the host rock, as the scorer scores them.
- **The weights after drilling** are the scorer's own result: the area's surface observations
  with the replaced units left out are scored again (``deposit_evidence.score``), and Bayes' rule
  updates those weights by the holes' pooled likelihood. Nothing is divided out of the weights
  before drilling.

The levels are the deposit check's; nothing here reads a log or a reading again.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from mining_pipeline.core.interpretation import deposit_evidence
from mining_pipeline.core.interpretation import deposit_hypotheses as hypotheses
from mining_pipeline.core.interpretation.deposit_evidence import Observation, family_weights
from mining_pipeline.core.interpretation.deposit_models import CompiledHypotheses

__all__ = [
    "BASIS",
    "GEOLOGY",
    "SUPERSEDES",
    "AreaHoles",
    "Reading",
    "after_drilling",
    "area_holes",
    "hole_factors",
    "kept",
    "kind_of",
    "log_likelihood",
    "reading_log_likelihoods",
    "unit_of",
    "updated",
]

#: The unit the host rock and the intrusion proximity form: one observation joined by the map's
#: link, as the deposit maps count them in one geology family.
GEOLOGY = "geology"

#: Each unit a hole reads directly and why it supersedes the surface's reading of the same unit,
#: the catalogue scoring both by one row: the hole reads the rock itself at depth, the surface a
#: proxy for it. The surface's resistivity and rock chips have no reading in a hole, so they are
#: never superseded.
SUPERSEDES: dict[str, str] = {
    GEOLOGY: (
        "the core's logged rock (its chemistry's rock class where it was not logged) and its band "
        "along the hole, against the map's host rock and distance to intrusive polygons at the "
        "surface"
    ),
    "magnetic": (
        "logged magnetite, the mineral that makes ground magnetic, against the magnetic models' "
        "inverted susceptibility"
    ),
    "ip": (
        "logged sulphides, the minerals that make ground chargeable, against the IP models' "
        "inverted chargeability"
    ),
    "mineral_system": (
        "the alteration logged in the core, against the satellite's spectral alteration of the "
        "surface"
    ),
    "geochemistry": (
        "the pathfinder suites of the core's pXRF or assays, against the soils' over the rock"
    ),
}

BASIS = (
    "Each area is scored again after drilling with what the holes drilled in it (every hole whose "
    "trace crosses it) read directly in place of the surface's readings of the same evidence (the "
    "owner's decision of 27 November 2026): the catalogue scores a target's level of a kind by "
    "one row, and a hole reads the rock itself at depth while the surface reads a proxy for it. "
    "The core's logged rock and band replace the map's host rock and intrusion proximity, logged "
    "magnetite the magnetic models' level, logged sulphides the IP models' chargeability, the "
    "core's logged alteration the satellite's and the core's suites the soils'; a family of "
    "suites or systems, and the host rock with its band, are replaced whole, and the surface's "
    "resistivity and rock chips, which no hole reads, are kept, as is every kind no hole in the "
    "area reads. The holes in one area read one target, so each unit counts for the area as one "
    "observation (the processing standard's drilled_kind_weight), the holes that read it sharing "
    "that weight equally: the area scores the geometric mean of its holes' likelihoods, the "
    "scorer's rule for readings that measure one thing several times over, the weighting a "
    "composite likelihood gives a fully dependent cluster (Varin, Reid and Firth 2011, "
    "Statistica Sinica 21, 5-42) and a tempered likelihood (Bissiri, Holmes and Walker 2016, "
    "Journal of the Royal Statistical Society B 78, 1103-1130). The weights after drilling are "
    "the scorer's on the surface's remaining observations, updated by Bayes' rule with the holes' "
    "pooled likelihood, each hole's levels as the deposit check read them and scored by the "
    "catalogue's rows, family rules and host-band link."
)


def unit_of(name: str) -> str:
    """The unit of evidence ``name`` counts in: its family for a family member
    (``geochemistry:<model>`` in ``geochemistry``), ``GEOLOGY`` for the host rock and the
    intrusion proximity, and the kind itself otherwise."""

    if ":" in name:
        return name.split(":", 1)[0]
    return GEOLOGY if name in ("host_rock", "intrusion_proximity") else name


def kind_of(name: str) -> str:
    """The kind of evidence ``name`` is named by in words: a family member by its family
    (``geochemistry``), any other kind by itself."""

    return name.split(":", 1)[0]


@dataclass(frozen=True)
class Reading:
    """One hole's reading of one unit of evidence: the kinds of the unit it observed
    (``observations``) and the share of the area's kind weight the reading carries (``share``:
    the kind weight over the number of holes that read the unit). Within the hole the members of
    a family share one weight, and the intrusion proximity is scored given the host rock, as the
    scorer scores them."""

    hole: str
    unit: str
    observations: Mapping[str, Observation]
    share: float

    @property
    def signature(self) -> tuple:
        """What the reading's likelihood depends on, so holes that read alike are scored once."""

        levels = sorted(
            (name, tuple(item.levels or ())) for name, item in self.observations.items()
        )
        return tuple(levels), self.share


@dataclass(frozen=True)
class AreaHoles:
    """The drilled evidence of one area: every hole placed in it (``holes``), each hole's
    reading of each unit (``readings``), how many holes read each kind (``added``, by
    ``kind_of``), the surface's readings the holes' replace (``replaced``: by unit, each surface
    kind with the levels it showed), and the kind weight the readings were weighted by."""

    holes: tuple[str, ...]
    readings: tuple[Reading, ...]
    added: Mapping[str, int]
    replaced: Mapping[str, Mapping[str, tuple[str, ...]]]
    kind_weight: float

    @property
    def counted(self) -> bool:
        """Whether any hole adds a reading, so the weights after drilling differ from before."""

        return bool(self.readings)


def area_holes(
    compiled: CompiledHypotheses,
    surface: Mapping[str, Observation],
    holes: Mapping[str, Mapping[str, Observation]],
    kind_weight: float,
) -> AreaHoles:
    """The readings of the holes drilled in an area (``holes``: each hole's observations, as the
    deposit check recorded them), each unit pooled over the holes that read it, and the readings
    of the area's surface (``surface``, the deposit-hypotheses run's observations of it) that
    they replace (``SUPERSEDES``).

    Refused: a kind weight outside (0, 1], the range the scorer takes an observation's weight
    in."""

    if not 0.0 < kind_weight <= 1.0:
        raise ValueError(f"the kind weight {kind_weight} must lie in (0, 1]")
    model = compiled.model
    kept: dict[tuple[str, str], dict[str, Observation]] = {}
    for hole, observations in holes.items():
        for name, item in observations.items():
            if item.observed and name in model.likelihoods:
                kept.setdefault((hole, unit_of(name)), {})[name] = item
    per_unit = Counter(unit for _hole, unit in kept)
    readings = tuple(
        Reading(hole=hole, unit=unit, observations=observed, share=kind_weight / per_unit[unit])
        for (hole, unit), observed in kept.items()
    )
    replaced: dict[str, dict[str, tuple[str, ...]]] = {}
    for name, item in surface.items():
        unit = unit_of(name)
        if item.observed and unit in per_unit and unit in SUPERSEDES:
            replaced.setdefault(unit, {})[name] = tuple(item.levels or ())
    added = Counter(
        kind
        for reading in readings
        for kind in sorted({kind_of(name) for name in reading.observations})
    )
    return AreaHoles(
        holes=tuple(holes),
        readings=readings,
        added=dict(added),
        replaced=replaced,
        kind_weight=kind_weight,
    )


def kept(surface: Mapping[str, Observation], area: AreaHoles) -> dict[str, Observation]:
    """The area's surface observations the holes do not replace."""

    gone = {name for kinds in area.replaced.values() for name in kinds}
    return {name: item for name, item in surface.items() if name not in gone}


def _reading_log_likelihood(
    model: hypotheses.HypothesisModel, reading: Reading
) -> dict[str, float]:
    """Each model's log-likelihood of one reading, times its share: the scorer's, the members of
    a family in the hole sharing one weight and the band scored given the host."""

    scored = hypotheses.posterior(
        model,
        {name: item.levels for name, item in reading.observations.items()},
        weights=family_weights(reading.observations),
    )["log_likelihood"]
    return {key: reading.share * value for key, value in scored.items()}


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
    holes add to the area's log-likelihood of the evidence its surface keeps."""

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
    """The relative weights and Bayes factors against ``barren`` of ``weights`` and ``factors``
    updated by Bayes' rule with a log-likelihood of each model (``holes``,
    :func:`log_likelihood`)."""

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


def after_drilling(
    compiled: CompiledHypotheses, surface: Mapping[str, Observation], area: AreaHoles
) -> tuple[dict[str, float], dict[str, float], dict[str, float]]:
    """The area's relative weights and Bayes factors against barren ground after drilling, and
    the holes' log-likelihood of each model: the scorer's result on the surface observations the
    holes do not replace (:func:`kept`), updated by Bayes' rule with the holes' pooled readings."""

    scored = deposit_evidence.score(compiled, kept(surface, area))
    holes = log_likelihood(compiled, area)
    weights, factors = updated(
        scored["probabilities"], scored["bayes_factors"], holes, compiled.barren
    )
    return weights, factors, holes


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
