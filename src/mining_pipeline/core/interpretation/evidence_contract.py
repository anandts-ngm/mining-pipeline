"""The evidence contract: what an observation of one kind of evidence carries, and how every
observation is weighted and scored.

Every operation that scores the deposit evidence reads it through this contract: the deposit
hypotheses (areas and bodies) and the deposit maps (each cell a window), the deposit check, the
update after drilling, the stability of the ranking and the value of information. Each kind of
evidence is read once, by one reader (``deposit_evidence``, ``geophysical_levels``), into an
:class:`Observation` that carries, beside its levels, the support it rests on
(:class:`Support`), the runs it was read from, which representation of its readings was scored
where several stand for them (:attr:`Observation.representation`) and its reliability
(:class:`Reliability`). It is scored
with one exponent (:func:`weights`): its dependency group's share (:func:`group_shares`,
:func:`dependency_group`) times its support's weight times its reliability. One without a
reliability is set aside: recorded with its levels, never scored. :func:`score` is the one
scorer, over the existing posterior
(:func:`~mining_pipeline.core.interpretation.deposit_hypotheses.posterior`). A run writes each
observation whole (:meth:`Observation.record`), and every consumer reads it back exactly
(:meth:`Observation.from_record`).
"""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from mining_pipeline.core.interpretation import deposit_hypotheses as hypotheses
from mining_pipeline.core.interpretation.deposit_models import CompiledHypotheses

__all__ = [
    "ACQUISITION",
    "DECLARED",
    "DEPENDENCE_SETTINGS",
    "ELECTRICAL",
    "FAMILIES",
    "HOLE_PRESENT",
    "HOLE_UNSEEN",
    "MORPHOLOGY",
    "MORPHOLOGY_KINDS",
    "NOT_OBSERVED_STATUS",
    "OBSERVED",
    "SATELLITE_SET_ASIDE",
    "SET_ASIDE",
    "SPLIT_BY_RESISTIVITY",
    "Observation",
    "Reliability",
    "Support",
    "support_ratios",
    "dependence",
    "dependency_group",
    "family_of",
    "group_shares",
    "score",
    "weights",
    "without",
]


@dataclass(frozen=True)
class Support:
    """What an observation's level rests on, and how much of one observation it counts as.

    ``count`` is in ``unit``: judged results (a pXRF result counted at its reliability) or
    interpreted cells. ``covered_share`` is the share of the target's plan the source sees, for
    the kinds read from model cells (``None`` for samples). ``weight``, in (0, 1], is the power
    the observation's likelihood is raised to (:func:`weights`), for the reason ``basis``."""

    count: float
    unit: str
    weight: float
    basis: str
    covered_share: float | None = None

    def __post_init__(self):
        if not math.isfinite(self.weight) or not 0.0 < self.weight <= 1.0:
            raise ValueError(f"a support weight must lie in (0, 1], not {self.weight}")

    def record(self) -> dict[str, Any]:
        return {
            "count": self.count,
            "unit": self.unit,
            "covered_share": self.covered_share,
            "weight": self.weight,
            "basis": self.basis,
        }

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> Support:
        share = record.get("covered_share")
        return cls(
            count=float(record["count"]),
            unit=str(record["unit"]),
            weight=float(record["weight"]),
            basis=str(record.get("basis") or ""),
            covered_share=None if share is None else float(share),
        )


@dataclass(frozen=True)
class Reliability:
    """How far an observation's source is trusted: ``value`` in (0, 1], or ``None`` where no
    reliability has been fitted or declared for it, and the observation is then set aside
    (recorded, never scored); ``basis`` says why."""

    value: float | None
    basis: str

    def __post_init__(self):
        if self.value is not None and (
            not math.isfinite(self.value) or not 0.0 < self.value <= 1.0
        ):
            raise ValueError(f"a reliability must lie in (0, 1] or be none, not {self.value}")

    def record(self) -> dict[str, Any]:
        return {"value": self.value, "basis": self.basis}

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> Reliability:
        value = record.get("value")
        return cls(None if value is None else float(value), str(record.get("basis") or ""))


#: The reliability of evidence read from a model, map, sample or log its own run admits for
#: decisions: a model its run judges diagnostic only is withheld before it is read, and a pXRF
#: element its laboratory gate fails is held out of its population.
DECLARED = Reliability(
    1.0, "declared: read from a model, map, sample or log its own run admits for decisions"
)
#: The satellite systems carry no reliability. The owner's decision of 9 December 2026 keeps the
#: satellite out of both integrators; under the contract that is the general rule for evidence
#: without a reliability, not a case of its own.
SATELLITE_SET_ASIDE = Reliability(
    None,
    "set aside: no reliability has been fitted on drilled ground or declared for the satellite "
    "systems (the owner's decision of 9 December 2026); the mineral-systems mapping is "
    "descriptive",
)
#: An observation's status as the outputs write it.
OBSERVED, SET_ASIDE, NOT_OBSERVED_STATUS = "observed", "set aside", "not observed"


@dataclass(frozen=True)
class Observation:
    """The levels a target shows of one kind of evidence, or ``None`` with why it shows none.

    ``given`` holds the levels the target was selected for, where it was drawn for this kind of
    evidence: the observation is then scored only on what it shows beyond them. ``support``
    says what the level rests on and how much of one observation it counts as (``None``: one
    whole observation), ``source`` the runs or models it was read from, and ``reliability`` how
    far its source is trusted: an observation whose reliability is none is set aside, recorded
    with its levels and never scored.

    ``representation``, for a kind read from model cells, records which representation of the
    readings was scored under the target and which was not, where several models stand for the
    same readings (``evidence_ownership.one_per_place``): ``scored``, each model scored with its
    kind, cells, physical support and the share of the level it carries; ``unscored``, each
    model whose cells under the target another representation of the same readings owns, with
    the models that own them; ``unscored_level``, what those cells alone would read, and
    ``disagrees``, whether that differs from what was scored. It is a record and is never
    scored.

    ``readings`` names the readings the models it was scored from were fitted to
    (``evidence_inputs.Cells.readings``), by which two kinds read from one acquisition are
    known to depend on each other (:func:`dependency_group`).
    """

    levels: tuple[str, ...] | None
    reason: str
    measure: Mapping[str, Any] = field(default_factory=dict)
    given: tuple[str, ...] | None = None
    support: Support | None = None
    source: tuple[str, ...] = ()
    reliability: Reliability = DECLARED
    representation: Mapping[str, Any] | None = None
    readings: tuple[str, ...] = ()

    @property
    def observed(self) -> bool:
        return self.levels is not None

    @property
    def scored(self) -> bool:
        """Whether the observation enters the scores: observed, with a reliability."""

        return self.observed and self.reliability.value is not None

    @property
    def status(self) -> str:
        if not self.observed:
            return NOT_OBSERVED_STATUS
        return OBSERVED if self.scored else SET_ASIDE

    @property
    def weight(self) -> float:
        """The power its likelihood is raised to before its dependency group's share: its
        support's weight times its reliability (zero where it is set aside)."""

        support = self.support.weight if self.support is not None else 1.0
        return support * float(self.reliability.value or 0.0)

    def record(self) -> dict[str, Any]:
        """What a run keeps of the observation, its measure apart, so that it can be scored
        again exactly (:meth:`from_record`)."""

        return {
            "levels": None if self.levels is None else list(self.levels),
            "drawn_as": None if self.given is None else list(self.given),
            "reason": self.reason,
            "support": None if self.support is None else self.support.record(),
            "source": list(self.source),
            "reliability": self.reliability.record(),
            "representation": None if self.representation is None else dict(self.representation),
            "readings": list(self.readings),
        }

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> Observation:
        def levels(value) -> tuple[str, ...] | None:
            return None if value is None else tuple(str(level) for level in value)

        support = record.get("support")
        reliability = record.get("reliability")
        representation = record.get("representation")
        return cls(
            levels(record.get("levels")),
            str(record.get("reason") or ""),
            given=levels(record.get("drawn_as")),
            support=None if support is None else Support.from_record(support),
            source=tuple(str(item) for item in record.get("source") or ()),
            reliability=DECLARED if reliability is None else Reliability.from_record(reliability),
            representation=None if representation is None else dict(representation),
            readings=tuple(str(item) for item in record.get("readings") or ()),
        )


def unobserved(reason: str, **measure) -> Observation:
    """No level of the evidence, with why, and what was measured on the way to saying so."""

    return Observation(None, reason, measure)


#: The IP levels that split chargeable ground by the resistivity of the same model.
SPLIT_BY_RESISTIVITY = ("chargeable_conductive", "chargeable_resistive")
#: The kinds of evidence a drilled hole does not show, and why: the deposit check reads none of
#: them from a hole, and the value of information counts none of them among what a hole reads.
HOLE_UNSEEN = {
    "shape": "a drill hole shows no body's shape",
    "size": "a drill hole shows no body's plan size",
    "depth": "a drill hole shows no body's depth to top",
    "resistivity": "the logs record no resistivity",
}
#: The levels a hole shows where its logged magnetite or sulphides reach the declared share of its
#: logged metres; below that share the hole rules them out and allows every other level.
HOLE_PRESENT = {
    "magnetic": ("direct",),
    "ip": ("chargeable_conductive", "chargeable_resistive"),
}
#: The dependency group the IP and the resistivity form where the IP reads the resistivity of
#: its own model, and, where the scoring applies :data:`ACQUISITION`, where they are read from
#: one acquisition.
ELECTRICAL = "electrical"
#: The kinds measured on one body's cells as its model drew them at one threshold, and the
#: dependency group they form where the scoring applies it.
MORPHOLOGY_KINDS = ("shape", "size", "depth")
MORPHOLOGY = "morphology"
#: The name under which a scoring applies the acquisition rule of :data:`ELECTRICAL`.
ACQUISITION = "acquisition"
#: The name under which a scoring counts the suites of one group by their elements
#: (:func:`group_shares`).
SUITE = "suite"
#: The setting of the deposit specifications (``deposit_hypotheses.EvidenceSettings``) that
#: applies each dependency group beyond the method of record.
DEPENDENCE_SETTINGS = {
    ACQUISITION: "acquisition_group",
    MORPHOLOGY: "morphology_group",
    SUITE: "suite_group",
}


def dependence(settings: Mapping[str, Any]) -> frozenset[str]:
    """The dependency groups beyond the method of record that ``settings``, a specification's
    evidence settings as a run records them, apply (``CompiledHypotheses.dependence``); none
    for a run recorded before the settings were."""

    return frozenset(group for group, key in DEPENDENCE_SETTINGS.items() if settings.get(key))


#: The families of evidence, each the kinds read from one sort of record (a member of a kind,
#: ``geochemistry:<model>``, by its kind): a body's geometry, measured on its cells; the magnetic
#: models; the IP; the joint models' resistivity; the soils; the rock chips (laboratory and pXRF
#: channel samples among them, read as rock-chip populations); the geological maps, whose host
#: rock and intrusion proximity are read from the same polygons; and the satellite systems. A
#: sensitivity leaves a family out whole (:func:`without`).
FAMILIES: dict[str, tuple[str, ...]] = {
    "geometry": MORPHOLOGY_KINDS,
    "magnetics": ("magnetic",),
    "ip": ("ip",),
    "resistivity": ("resistivity",),
    "soils": ("geochemistry",),
    "rock chips": ("rock_geochemistry",),
    "geology": ("host_rock", "intrusion_proximity"),
    "remote sensing": ("mineral_system",),
}


def family_of(name: str) -> str:
    """The family (:data:`FAMILIES`) of the observation ``name``; a kind no family holds is a
    family of its own."""

    kind = name.split(":", 1)[0]
    return next((family for family, kinds in FAMILIES.items() if kind in kinds), kind)


def without(
    observations: Mapping[str, Observation], families: Collection[str]
) -> dict[str, Observation]:
    """``observations`` with every observation of the ``families`` left out, as a target that
    never showed them. Scored again (:func:`score`), every dependency group and its shares are
    taken over what is left: the IP left out, a target's resistivity is no longer in the
    electrical group and weighs its whole share, so the score is not the full score less the
    family's contribution. A family no observation and no :data:`FAMILIES` entry names is refused
    rather than leaving everything in."""

    unknown = set(families) - set(FAMILIES) - {family_of(name) for name in observations}
    if unknown:
        raise ValueError(f"no family of evidence is called {sorted(unknown)}")
    return {name: item for name, item in observations.items() if family_of(name) not in families}


def dependency_group(
    name: str,
    observations: Mapping[str, Observation],
    dependence: Collection[str] = frozenset(),
) -> str:
    """The dependency group of the observation ``name`` among ``observations``: the observations
    of one group are read from the same samples or the same model cells, so together they count
    as one observation, sharing its weight (:func:`weights`).

    - Every suite read in the soils is one group (``geochemistry``), every suite read in the rock
      chips another (``rock_geochemistry``) and every satellite system a third
      (``mineral_system``): the plausible models' suites overlap in their elements and are read
      from the same samples, and the systems from the same pixels, so an area with nothing above
      its fences shows every suite absent at once, and n members scored apart would multiply one
      fact n times over. A laboratory and a pXRF result of the same sample are one result before
      any suite is read (``deposit_sources.prefer_laboratory``).
    - The IP and the resistivity are one group (``electrical``) where the target is chargeable
      and its IP level reads the split: chargeable ground is conductive or resistive by the
      median resistivity of the same model's chargeable cells, which the resistivity evidence
      reads again. Where ``dependence`` holds :data:`ACQUISITION` they are one group too where
      they were read from one acquisition, models fitted to common readings
      (:attr:`Observation.readings`): a joint model's chargeability fits and its resistivity, or
      a 2.5-D section of one of its lines and its resistivity. A line's chargeability and
      resistivity are measured together, by the same electrodes in the same readings, so they
      share its errors, its coverage and its depth of investigation, and two kinds read from
      them are not independent evidence. Otherwise the two count apart.
    - Where ``dependence`` holds :data:`MORPHOLOGY`, a body's shape, plan size and depth to top
      are one group (``morphology``): all three are measured on the same cells, those its model
      holds at or above the one threshold the body was drawn at, so a choice of threshold or a
      smooth model's spread moves them together, and counted apart they would credit one
      thresholded body three times over. Without it each is a group of its own.
    - Every other kind is a group of its own. The host rock and the intrusion proximity, read
      from the same polygons, are joined by the chain rule (the catalogue's ``given``) rather than
      by a shared weight. Different methods on different samples or cells are taken as
      independent given the deposit model, the naive-Bayes assumption of weights of evidence
      (Bonham-Carter 1994, ch. 9), which Agterberg and Cheng's (2002) test can check.

    ``dependence`` names the groups of the external review of 10 December 2026 the scoring
    applies (``CompiledHypotheses.dependence``), each a scientific-method change off until the
    owner approves it.
    """

    if ":" in name:
        return name.split(":", 1)[0]
    if name in MORPHOLOGY_KINDS and MORPHOLOGY in dependence:
        return MORPHOLOGY
    if name in ("ip", "resistivity") and _electrical(observations, ACQUISITION in dependence):
        return ELECTRICAL
    return name


def _electrical(observations: Mapping[str, Observation], acquisition: bool) -> bool:
    """Whether the IP and the resistivity, both scored, are one group: the IP reading the split
    by its own model's resistivity, or, by the ``acquisition`` rule, read from common
    readings."""

    ip, resistivity = observations.get("ip"), observations.get("resistivity")
    if ip is None or resistivity is None or not ip.scored or not resistivity.scored:
        return False
    levels = set(ip.levels or ())
    split = len(levels) == 1 and levels <= set(SPLIT_BY_RESISTIVITY)
    return split or (acquisition and bool(set(ip.readings) & set(resistivity.readings)))


def group_shares(
    compiled: CompiledHypotheses, observations: Mapping[str, Observation]
) -> dict[str, float]:
    """Each scored observation's share of its dependency group (:func:`dependency_group`): the
    group's total weight split evenly over its scored members, so the members of a group
    together never weigh more than the group. The total is 1, and for the rock chips the
    declared ``rock_family_weight``, so that selective sampling of mineralised outcrop supports
    the soils rather than dominating them. An observation not observed, or set aside, is no
    member of any group.

    Where ``compiled.dependence`` holds :data:`SUITE` (the audit's HYP-08, off by default), the
    suites of a group are counted by their elements: models whose suites hold the same elements
    are one measurement, so their members split one share between them and a second name for a
    suite takes no weight from the rest. Otherwise each model's suite is a member of its own."""

    totals = {"rock_geochemistry": compiled.cut("geochemistry", "rock_family_weight")}
    members: dict[str, list[str]] = {}
    for name, item in observations.items():
        if item.scored and name in compiled.model.likelihoods:
            group = dependency_group(name, observations, compiled.dependence)
            members.setdefault(group, []).append(name)
    if SUITE not in compiled.dependence:
        return {
            name: float(totals.get(group, 1.0)) / len(names)
            for group, names in members.items()
            for name in names
        }
    shares = {}
    for group, names in members.items():
        keys = {name: _measured(compiled, name) for name in names}
        alike = {key: sum(1 for other in keys.values() if other == key) for key in keys.values()}
        for name in names:
            shares[name] = float(totals.get(group, 1.0)) / len(alike) / alike[keys[name]]
    return shares


def _measured(compiled: CompiledHypotheses, name: str) -> tuple[str, ...]:
    """What a member of a group measures: a suite's kind and elements (``geochemistry:<model>``
    by its model's suite), anything else its own name."""

    kind, _, model = name.partition(":")
    elements = compiled.suites.get(model) if model else None
    return (kind, *sorted(elements)) if elements else (name,)


def weights(
    compiled: CompiledHypotheses, observations: Mapping[str, Observation]
) -> dict[str, float]:
    """The power each scored observation's likelihood is raised to: its share of its
    dependency group (:func:`group_shares`) times its own weight, its support's weight times its
    reliability (:attr:`Observation.weight`). An observation not observed, or set aside, has no
    weight."""

    return {
        name: share * observations[name].weight
        for name, share in group_shares(compiled, observations).items()
    }


def score(
    compiled: CompiledHypotheses,
    observations: Mapping[str, Observation],
    *,
    priors: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """The posterior over the licence's models given what was observed, with every scored
    observation's contribution, dependency group (``groups``) and share of it
    (``group_shares``), each model's weighted support ratio against barren ground, and for each kind of
    evidence the level each model expects.

    Each observation's likelihood is raised to its weight (:func:`weights`); one set aside is
    not scored. The intrusion proximity is scored given the host rock (the catalogue's
    ``given``), so the two count once as their joint probability, and an observation of what a
    body was drawn for is scored given its selection (:func:`given_selection`). ``priors``
    replaces the licence's priors (a deposit-hypotheses run's weights, as the deposit check
    sets a hole against them).

    The support ratio of a model is how many times likelier the target's evidence is under it
    than under the barren model, by the drafted likelihoods alone; unlike the posterior it does
    not depend on the priors.
    """

    model = compiled.model if priors is None else replace(compiled.model, priors=dict(priors))
    exponents = weights(compiled, observations)
    scored = hypotheses.posterior(
        model,
        {name: item.levels if item.scored else None for name, item in observations.items()},
        weights=exponents,
        given={name: item.given for name, item in observations.items() if item.given},
    )
    scored["groups"] = {
        name: dependency_group(name, observations, compiled.dependence) for name in exponents
    }
    scored["group_shares"] = group_shares(compiled, observations)
    scored["support_ratios"] = support_ratios(scored["log_likelihood"], compiled.barren)
    scored["expected_levels"] = {
        name: {
            key: max(row, key=row.__getitem__)
            for key in model.keys
            for row in (hypotheses.marginal_row(model, name, key),)
        }
        for name in observations
        if name in model.likelihoods
    }
    return scored


def support_ratios(log_likelihood: Mapping[str, float], barren: str) -> dict[str, float]:
    """Each model's likelihood of the evidence over the barren model's (1 for barren ground)."""

    reference = log_likelihood[barren]
    found = {}
    for key, value in log_likelihood.items():
        difference = value - reference
        if key == barren:
            found[key] = 1.0
        elif math.isnan(difference):
            # Evidence both models rule out compares nothing.
            found[key] = math.nan
        else:
            found[key] = math.exp(difference) if difference < 700.0 else math.inf
    return found
