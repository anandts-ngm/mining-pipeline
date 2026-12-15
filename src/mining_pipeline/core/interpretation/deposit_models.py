"""The general catalogue of deposit models, and a licence's choice among them.

The catalogue (``config/methodology/deposit_models.json``) describes each deposit model once, for
every licence: what it is (label, commodities, pathfinder element suite, the alteration groups
and mineral systems of the mineral-systems library it would show), how likely each level of each
kind of evidence is under it, the USGS grade-tonnage models that would size it, and the
literature behind it. Every probability sits in a row beside its basis, and every cut value that
turns a measurement into a level sits beside its basis.

A licence names the models it finds plausible, each with a prior and its basis
(``config/interpretation/<licence>_deposit_priors.json``), and may replace a model's row or
an evidence cut, again each with its basis. :func:`compile_hypotheses` turns the two into the
:class:`~mining_pipeline.core.interpretation.deposit_hypotheses.HypothesisModel` the existing
scorer reads, so a posterior is computed exactly as the body inventory computes it.

A prior says how often a model holds a target before any of the target's own evidence is read,
so it may rest only on what the scoring does not read (:data:`PRIOR_BASES`: the regional
setting, the deposit types known in the belt, base rates, or nothing at all). A prior argued from
a target's soils, rock chips, geophysics, satellite systems, map units or holes would count that
evidence twice, once in the prior and again in the likelihoods. Each prior declares the kinds of
basis it rests on (``basis_kind``), and the catalogue names the barren model and the least prior
it takes (``priors.barren``), because most of the ground an area outlines and most of the bodies
an inventory draws are rock units.

A barren target is a rock unit of the licence, so its host rock and its intrusion band are those
of the licence's ground: where the catalogue declares it (``priors.barren.from_map``), barren
ground scores the kinds read from the maps by the licence's own mapped shares
(:func:`barren_from_shares`), as weights of evidence takes a pattern's chance away from the
deposits to be its share of the study area. A belt-wide abundance in its place would let every
target on a licence that is mostly granite favour the granite-hosted models, whatever share of
the licence the granite is.

Two kinds of evidence come as families, one member per item: the pathfinder suite of every
plausible model (read twice: in the soils, the primary evidence, and in the rock chips at their
own population's higher percentiles, a family scored by the same rows at a declared lower
weight), and every mineral system a plausible model links. A model's own suite and its
own systems take its own rows. Any other member takes a mixture of two rows: the share of that
suite's elements the model's own suite also holds (for a system, the share of its alteration
groups one of the model's own systems also holds) weights the model's own row, and the rest its
row for unrelated items, the catalogue's default where it declares none. A deposit enriches the
elements it shares with another model's suite as it enriches its own, and the satellite sees
groups rather than systems, so a member scored as if it were unrelated would count the same
signal for one model and against its neighbour. A model without a suite (barren ground) scores
every suite by its one row.

A kind of evidence may be scored given another (an evidence entry's ``given``): the catalogue
scores the intrusion proximity given the host rock, because the same map polygons decide both,
so an intrusive host fixes the band at ``inside`` and any other host rules it out. The two then
count once, as their joint probability by the chain rule, and the host rows decide how often a
model is inside an intrusion; a proximity row's own ``inside`` share is not read.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import Contract
from mining_pipeline.core.interpretation.deposit_hypotheses import Conditional, HypothesisModel

__all__ = [
    "CATALOGUE_SCHEMA",
    "CUTS",
    "FAMILIES",
    "LEVELS",
    "LICENCE_SCHEMA",
    "MAP_KINDS",
    "PRIOR_BASES",
    "SINGLE",
    "Catalogue",
    "CompiledHypotheses",
    "LicenceHypotheses",
    "barren_from_shares",
    "compile_hypotheses",
    "load_catalogue",
    "load_licence",
    "with_barren_rows",
]

CATALOGUE_SCHEMA = "mining-pipeline.deposit-models.v1"
LICENCE_SCHEMA = "mining-pipeline.licence-deposit-hypotheses.v1"

#: Every kind of evidence the catalogue scores and the levels each takes. The evidence assembly
#: (``deposit_evidence``) observes exactly these levels, so a catalogue must declare them as given.
LEVELS: dict[str, tuple[str, ...]] = {
    "shape": ("tabular_steep", "tabular_moderate", "tabular_flat", "rod", "volume"),
    "size": ("small", "medium", "large"),
    "depth": ("near_surface", "buried"),
    "magnetic": ("direct", "halo", "adjacent", "absent"),
    "ip": (
        "chargeable_conductive",
        "chargeable_resistive",
        "adjacent_chargeable",
        "not_chargeable",
    ),
    "resistivity": ("conductive", "resistive", "neutral"),
    "geochemistry": ("strong", "moderate", "weak", "absent"),
    "mineral_system": ("expressed", "weak", "not_expressed"),
    "intrusion_proximity": ("inside", "proximal", "distal", "remote"),
    "host_rock": (
        "felsic_intrusive",
        "intermediate_mafic_intrusive",
        "volcanic",
        "carbonate",
        "clastic",
        "chemical",
        "metamorphic",
    ),
}
#: The kinds scored once per target, each by one row per model.
SINGLE = (
    "shape",
    "size",
    "depth",
    "magnetic",
    "ip",
    "resistivity",
    "intrusion_proximity",
    "host_rock",
)
#: The kinds read from the declared maps, whose barren rows the catalogue may take from the
#: licence's own maps (``priors.barren.from_map``).
MAP_KINDS = ("host_rock", "intrusion_proximity")
#: The kinds scored once per member: ``geochemistry:<model>`` per plausible model's suite read
#: in the soils, ``rock_geochemistry:<model>`` the same suite read in the rock chips (scored by
#: the suite's ``geochemistry`` row), and ``mineral_system:<system>`` per system a plausible
#: model links.
FAMILIES = ("geochemistry", "rock_geochemistry", "mineral_system")
#: The cut values each kind needs to turn a measurement into a level; a catalogue declares
#: exactly these, so none is silently ignored.
CUTS: dict[str, tuple[str, ...]] = {
    "shape": ("steep_from_deg", "flat_below_deg"),
    "size": ("small_below_m", "large_from_m"),
    "depth": ("buried_from_m",),
    "magnetic": (
        "direct_from_percentile",
        "halo_high_percentile",
        "halo_below_percentile",
        "halo_within_m",
        "adjacent_within_m",
        "direct_from_ratio",
        "halo_from_ratio",
        "area_depth_m",
        "coverage_within_m",
    ),
    "ip": (
        "chargeable_minimum_share",
        "chargeable_from_ratio",
        "adjacent_within_m",
        "area_depth_m",
        "coverage_within_m",
        "minimum_coverage",
    ),
    "resistivity": ("shell_minimum_share", "area_depth_m", "coverage_within_m"),
    "geochemistry": (
        "sample_share",
        "minimum_samples",
        "minimum_elements",
        "strong_from",
        "moderate_from",
        "fallback_percentile",
        "fallback_minimum_results",
        "body_reach_m",
        "rock_moderate_percentile",
        "rock_strong_percentile",
        "rock_share_ratio",
        "rock_minimum_results",
        "rock_family_weight",
    ),
    "mineral_system": (
        "expressed_from_ratio",
        "weak_from_ratio",
        "minimum_cells",
        "body_reach_m",
    ),
    "intrusion_proximity": ("proximal_within_m", "distal_within_m", "minimum_share"),
    "host_rock": ("minimum_share",),
}
#: Cut values that are percentiles, and those that are weights or shares: each must lie in its
#: range.
_PERCENTILES = frozenset(
    {
        "direct_from_percentile",
        "halo_high_percentile",
        "halo_below_percentile",
        "fallback_percentile",
        "rock_moderate_percentile",
        "rock_strong_percentile",
    }
)
_WEIGHTS = frozenset({"rock_family_weight", "minimum_coverage"})
#: What a licence's prior may rest on: evidence the scoring never reads. The catalogue defines
#: each (``priors.basis_kinds``) and must declare exactly these.
PRIOR_BASES = ("regional_setting", "belt_deposits", "base_rate", "uninformative")
_TOLERANCE = 1e-6
_ID = re.compile(r"^[a-z][a-z0-9_]*$")


class Row(Contract):
    """The probability of each level of one kind of evidence under one model, and why."""

    likelihood: dict[str, float]
    basis: str = Field(min_length=1)

    @field_validator("likelihood")
    @classmethod
    def _probabilities(cls, value: dict[str, float]) -> dict[str, float]:
        for level, probability in value.items():
            if not math.isfinite(probability) or not 0.0 <= probability <= 1.0:
                raise ValueError(f"P({level}) must lie between 0 and 1")
        if abs(sum(value.values()) - 1.0) > _TOLERANCE:
            raise ValueError(f"the row sums to {sum(value.values()):g} over its levels, not 1")
        return value

    def check(self, kind: str, where: str) -> None:
        if set(self.likelihood) != set(LEVELS[kind]):
            raise ValueError(f"{where} must give the levels {LEVELS[kind]} of {kind}")


class Cut(Contract):
    """One value that turns a measurement into a level, and why it is that value.

    ``pinned`` marks a licence's value it means to keep whatever the catalogue later sets; an
    unpinned licence value equal to the catalogue's shadows any change to the catalogue, which
    the compiled cuts say (:func:`compile_hypotheses`)."""

    value: float
    basis: str = Field(min_length=1)
    pinned: bool = False

    @field_validator("value")
    @classmethod
    def _finite(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("a cut value must be finite")
        return value


class Given(Contract):
    """A kind of evidence scored given another kind (``kind``) that the same observation decides
    in part: each level of ``kind`` named in ``implies`` fixes this kind's level outright, and
    under any other level of ``kind`` this kind takes none of the fixed levels, its row read
    without them and renormalised (the chain rule; ``deposit_hypotheses.conditional_likelihood``).
    """

    kind: str
    implies: dict[str, str] = Field(min_length=1)
    basis: str = Field(min_length=1)


class EvidenceKind(Contract):
    """How one kind of evidence is observed: its levels, its definition and its cut values, and
    the kind it is scored given (``given``), if any."""

    levels: tuple[str, ...]
    definition: str = Field(min_length=1)
    cuts: dict[str, Cut] = Field(default_factory=dict)
    given: Given | None = None


class Suite(Contract):
    """A model's pathfinder elements, read against their fences in a target's samples."""

    elements: tuple[str, ...]
    basis: str = Field(min_length=1)


class GradeTonnage(Contract):
    """The USGS grade-tonnage models that would size the model, by their ids in the licence's
    ``grade_tonnage_models.json``, or the reason none applies (``no_model``).

    A model names one or the other: one naming neither would be left unvalued by every
    valuation without a reason the library could show."""

    models: tuple[str, ...] = ()
    no_model: str | None = None
    usgs: str | None = None
    basis: str = Field(min_length=1)

    @model_validator(mode="after")
    def _one_or_the_other(self):
        if bool(self.models) == (self.no_model is not None):
            raise ValueError("grade_tonnage names either its models or a no_model entry")
        return self


class Likelihoods(Contract):
    """A model's rows. ``geochemistry`` is its own suite's (every suite's, for a model without
    one); ``mineral_system`` holds one row per system it links. The ``_other`` rows score the
    unrelated part of another model's suite or another system (``Unlinked`` where absent)."""

    shape: Row
    size: Row
    depth: Row
    magnetic: Row
    ip: Row
    resistivity: Row
    intrusion_proximity: Row
    host_rock: Row
    geochemistry: Row
    geochemistry_other: Row | None = None
    mineral_system: dict[str, Row] = Field(default_factory=dict)
    mineral_system_other: Row | None = None

    def rows(self) -> dict[str, Row]:
        """Every row by the evidence it scores: the single kinds, ``geochemistry``,
        ``geochemistry_other``, ``mineral_system:<system>`` and ``mineral_system_other``."""

        found: dict[str, Row] = {kind: getattr(self, kind) for kind in SINGLE}
        found["geochemistry"] = self.geochemistry
        if self.geochemistry_other is not None:
            found["geochemistry_other"] = self.geochemistry_other
        found.update({f"mineral_system:{key}": row for key, row in self.mineral_system.items()})
        if self.mineral_system_other is not None:
            found["mineral_system_other"] = self.mineral_system_other
        return found


def _row_kind(name: str) -> str:
    kind = name.split(":", 1)[0].removesuffix("_other")
    if kind not in LEVELS:
        raise ValueError(f"{name} is not a row of the catalogue")
    return kind


class DepositModel(Contract):
    label: str = Field(min_length=1)
    commodities: tuple[str, ...]
    suite: Suite
    alteration_groups: tuple[str, ...] = ()
    mineral_systems: tuple[str, ...] = ()
    expected: dict[str, str]
    likelihoods: Likelihoods
    grade_tonnage: GradeTonnage
    references: tuple[str, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _consistent(self):
        if set(self.mineral_systems) != set(self.likelihoods.mineral_system):
            raise ValueError("give one mineral_system row for each linked mineral system")
        for name, row in self.likelihoods.rows().items():
            row.check(_row_kind(name), name)
        return self


class Unlinked(Contract):
    """The default rows for another model's suite and for a system a model does not link."""

    geochemistry: Row
    mineral_system: Row


class FromMap(Contract):
    """Barren ground's rows of the kinds read from the maps (:data:`MAP_KINDS`), taken from the
    licence's own maps: each level's share of the mapped ground, with ``generic_share`` of the
    barren model's catalogue row mixed in, and the rule's basis."""

    generic_share: Cut
    basis: str = Field(min_length=1)

    @field_validator("generic_share")
    @classmethod
    def _weight(cls, value: Cut) -> Cut:
        if not 0.0 <= value.value < 1.0:
            raise ValueError("the generic share is a weight and must lie in [0, 1)")
        return value


class Barren(Contract):
    """The model every deposit model must beat, the least prior a licence may give it, and,
    where declared, how its map rows are taken from the licence's own maps (``from_map``)."""

    model: str = Field(min_length=1)
    minimum: Cut
    from_map: FromMap | None = None

    @field_validator("minimum")
    @classmethod
    def _share(cls, value: Cut) -> Cut:
        if not 0.0 < value.value < 1.0:
            raise ValueError("the barren minimum is a prior and must lie in (0, 1)")
        return value


class PriorRule(Contract):
    """What a licence's priors may rest on (``basis_kinds``, each defined) and the barren
    model's least prior, with the rule in words."""

    rule: str = Field(min_length=1)
    basis_kinds: dict[str, str]
    barren: Barren

    @field_validator("basis_kinds")
    @classmethod
    def _exact(cls, value: dict[str, str]) -> dict[str, str]:
        if set(value) != set(PRIOR_BASES) or not all(text.strip() for text in value.values()):
            raise ValueError(f"define the prior basis kinds {PRIOR_BASES}, and no other")
        return value


class Catalogue(Contract):
    """The general catalogue, as read and checked."""

    schema_id: Literal["mining-pipeline.deposit-models.v1"] = Field(alias="schema")
    version: str = Field(min_length=1)
    status: str = Field(min_length=1)
    basis: str = Field(min_length=1)
    mineral_systems: str = Field(min_length=1)
    grade_tonnage_models: str | None = None
    references: tuple[str, ...] = Field(min_length=1)
    evidence: dict[str, EvidenceKind]
    unlinked: Unlinked
    priors: PriorRule
    models: dict[str, DepositModel] = Field(min_length=2)

    @model_validator(mode="after")
    def _complete(self):
        if set(self.evidence) != set(LEVELS):
            raise ValueError(f"declare the evidence {sorted(LEVELS)}, and no other")
        if self.priors.barren.model not in self.models:
            raise ValueError(f"the barren model {self.priors.barren.model!r} is not a model")
        for kind, item in self.evidence.items():
            if item.levels != LEVELS[kind]:
                raise ValueError(f"evidence {kind} takes the levels {LEVELS[kind]}")
            if set(item.cuts) != set(CUTS[kind]):
                raise ValueError(f"evidence {kind} declares the cuts {CUTS[kind]}, and no other")
            if item.given is not None:
                _check_given(kind, item.given, self.evidence)
        self.unlinked.geochemistry.check("geochemistry", "unlinked.geochemistry")
        self.unlinked.mineral_system.check("mineral_system", "unlinked.mineral_system")
        for key in self.models:
            if not _ID.match(key):
                raise ValueError(f"model id {key!r} is not a lower-case identifier")
        return self


def _check_given(kind: str, given: Given, evidence: Mapping[str, EvidenceKind]) -> None:
    """A kind is scored given another single kind that is itself scored on its own row, and its
    link names levels both kinds have."""

    if kind not in SINGLE or given.kind not in SINGLE or given.kind == kind:
        raise ValueError(f"evidence {kind} can be scored only given another single kind")
    if evidence[given.kind].given is not None:
        raise ValueError(
            f"evidence {kind} is scored given {given.kind}, which is itself conditioned"
        )
    unknown = sorted(set(given.implies) - set(LEVELS[given.kind]))
    if unknown:
        raise ValueError(f"evidence {kind}: {given.kind} has no level {unknown}")
    unknown = sorted(set(given.implies.values()) - set(LEVELS[kind]))
    if unknown:
        raise ValueError(f"evidence {kind} has no level {unknown}")
    if set(given.implies.values()) == set(LEVELS[kind]):
        raise ValueError(
            f"evidence {kind}: the link fixes every level, so nothing is left to score"
        )


class Prior(Contract):
    """One model's prior, its basis in words, and the kinds of basis it rests on, each one of
    :data:`PRIOR_BASES`."""

    prior: float = Field(ge=0.0, le=1.0)
    basis: str = Field(min_length=1)
    basis_kind: tuple[str, ...] = Field(min_length=1)

    @field_validator("basis_kind")
    @classmethod
    def _unscored(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        cited = sorted(set(value) - set(PRIOR_BASES))
        if cited:
            raise ValueError(
                f"a prior rests on {cited}: a prior may cite only evidence the scoring does not "
                f"read ({', '.join(PRIOR_BASES)}); a target's geophysics, soils, rock chips, "
                "satellite systems, map units and holes are scored by the likelihoods, and a "
                "prior argued from them would count them twice"
            )
        return value


class LicenceHypotheses(Contract):
    """A licence's plausible models: a prior and its basis for each, the rows it replaces and the
    cut values it sets, each with its basis. ``catalogue`` is the catalogue's path, relative to
    this file."""

    schema_id: Literal["mining-pipeline.licence-deposit-hypotheses.v1"] = Field(alias="schema")
    project: str = Field(min_length=1)
    status: str = Field(min_length=1)
    basis: str = Field(min_length=1)
    catalogue: str = Field(min_length=1)
    models: dict[str, Prior] = Field(min_length=2)
    overrides: dict[str, dict[str, Row]] = Field(default_factory=dict)
    evidence: dict[str, dict[str, Cut]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _proper(self):
        total = sum(item.prior for item in self.models.values())
        if abs(total - 1.0) > _TOLERANCE:
            raise ValueError(f"priors sum to {total:g}, not 1")
        unknown = sorted(set(self.overrides) - set(self.models))
        if unknown:
            raise ValueError(f"overrides name models the licence does not hold: {unknown}")
        for key, rows in self.overrides.items():
            for name, row in rows.items():
                row.check(_row_kind(name), f"override {key}.{name}")
        for kind, cuts in self.evidence.items():
            unknown = sorted(set(cuts) - set(CUTS.get(kind, ())))
            if unknown:
                raise ValueError(f"evidence {kind} has no cut {unknown}")
        return self


@dataclass(frozen=True)
class CompiledHypotheses:
    """The scorer's model with what the evidence assembly needs beside it.

    ``cuts`` are the resolved cut values with their basis and where each was set (catalogue or
    licence); ``suites`` the pathfinder elements of every plausible model that has a suite;
    ``systems`` the alteration groups of every system a plausible model links; ``bases`` the
    basis of each scored row, by evidence and model; ``barren`` the model each deposit model's
    support ratio is taken against. ``barren_rows`` records barren ground's rows taken from the
    licence's own maps (:func:`barren_from_shares`), ``None`` while it scores by the catalogue's.
    ``system_labels`` names each linked system as the mineral-systems library does, for pages.
    ``dependence`` names the dependency groups the scoring applies beyond the method of record
    (``evidence_contract.ACQUISITION``, ``evidence_contract.MORPHOLOGY``; see
    ``evidence_contract.dependency_group``), each a scientific-method change off until the owner
    approves it; a run sets it from its specification, and an operation scoring a run's
    observations again takes it from the run (``HypothesesRun.scored_as``).
    """

    model: HypothesisModel
    catalogue: Catalogue
    licence: LicenceHypotheses
    cuts: dict[str, dict[str, dict[str, Any]]]
    suites: dict[str, tuple[str, ...]]
    systems: dict[str, tuple[str, ...]]
    bases: dict[str, dict[str, str]]
    paths: dict[str, str]
    barren: str
    barren_rows: dict[str, Any] | None = None
    system_labels: dict[str, str] = field(default_factory=dict)
    dependence: frozenset[str] = frozenset()

    def system_label(self, system: str) -> str:
        return self.system_labels.get(system, system)

    def cut(self, kind: str, name: str) -> float:
        return float(self.cuts[kind][name]["value"])

    def kind_cuts(self, kind: str) -> dict[str, float]:
        return {name: float(item["value"]) for name, item in self.cuts[kind].items()}


def _read(path: Path) -> Any:
    from mining_pipeline.strict_json import load_json

    return load_json(Path(path))


def load_catalogue(path: Path):
    """The catalogue at ``path`` and the mineral-systems library it names, both checked: every
    linked system and alteration group must be one the library declares."""

    from mining_pipeline.core.remote_sensing.mineral_systems import load_library

    path = Path(path).resolve()
    catalogue = Catalogue.model_validate(_read(path))
    library = load_library((path.parent / catalogue.mineral_systems).resolve())
    for key, model in catalogue.models.items():
        unknown = sorted(set(model.mineral_systems) - set(library.systems))
        if unknown:
            raise ValueError(f"model {key} links mineral systems the library lacks: {unknown}")
        unknown = sorted(set(model.alteration_groups) - set(library.groups))
        if unknown:
            raise ValueError(f"model {key} names alteration groups the library lacks: {unknown}")
    return catalogue, library


def load_licence(path: Path) -> CompiledHypotheses:
    """A licence's hypotheses at ``path``, compiled against the catalogue it names."""

    path = Path(path).resolve()
    licence = LicenceHypotheses.model_validate(_read(path))
    catalogue_path = (path.parent / licence.catalogue).resolve()
    catalogue, library = load_catalogue(catalogue_path)
    groups = {key: tuple(system.groups) for key, system in library.systems.items()}
    return compile_hypotheses(
        catalogue,
        licence,
        groups,
        paths={"licence": str(path), "catalogue": str(catalogue_path)},
        system_labels={key: system.label for key, system in library.systems.items()},
    )


def _mix(own: Mapping[str, float], other: Mapping[str, float], share: float) -> dict[str, float]:
    return {level: share * own[level] + (1.0 - share) * other[level] for level in own}


def compile_hypotheses(
    catalogue: Catalogue,
    licence: LicenceHypotheses,
    system_groups: Mapping[str, tuple[str, ...]],
    *,
    paths: Mapping[str, str] | None = None,
    system_labels: Mapping[str, str] | None = None,
) -> CompiledHypotheses:
    """The scorer's model for the licence's plausible models; ``system_groups`` gives each
    mineral system's alteration groups and ``system_labels`` its name (the mineral-systems
    library's)."""

    unknown = sorted(set(licence.models) - set(catalogue.models))
    if unknown:
        raise ValueError(f"the licence names models the catalogue lacks: {unknown}")
    barren, least = catalogue.priors.barren.model, catalogue.priors.barren.minimum.value
    if barren not in licence.models:
        raise ValueError(f"the licence must weigh barren ground ({barren}) against its models")
    if licence.models[barren].prior < least - _TOLERANCE:
        raise ValueError(
            f"barren ground ({barren}) takes a prior of at least {least:g}, not "
            f"{licence.models[barren].prior:g}: {catalogue.priors.barren.minimum.basis}"
        )
    keys = list(licence.models)
    rows: dict[str, dict[str, Row]] = {}
    for key in keys:
        own = catalogue.models[key].likelihoods.rows()
        for name, row in licence.overrides.get(key, {}).items():
            if name.startswith("mineral_system:") and name not in own:
                raise ValueError(f"override {key}.{name}: {key} does not link that system")
            own[name] = row
        rows[key] = own
    suites = {
        key: tuple(catalogue.models[key].suite.elements)
        for key in keys
        if catalogue.models[key].suite.elements
    }
    linked = sorted({system for key in keys for system in catalogue.models[key].mineral_systems})
    missing = [system for system in linked if not system_groups.get(system)]
    if missing:
        raise ValueError(f"no alteration groups are known for the systems {missing}")
    systems = {system: tuple(system_groups[system]) for system in linked}

    likelihoods: dict[str, dict[str, dict[str, float]]] = {}
    bases: dict[str, dict[str, str]] = {}
    levels: dict[str, tuple[str, ...]] = {}
    for kind in SINGLE:
        likelihoods[kind] = {key: dict(rows[key][kind].likelihood) for key in keys}
        bases[kind] = {key: rows[key][kind].basis for key in keys}
        levels[kind] = LEVELS[kind]
    for suite_key, elements in suites.items():
        name = f"geochemistry:{suite_key}"
        likelihoods[name], bases[name] = {}, {}
        levels[name] = LEVELS["geochemistry"]
        for key in keys:
            mine = rows[key]
            own_suite = suites.get(key, ())
            other = mine.get("geochemistry_other") or (
                mine["geochemistry"] if not own_suite else catalogue.unlinked.geochemistry
            )
            share = len(set(elements) & set(own_suite)) / len(elements)
            if key == suite_key:
                share = 1.0
            likelihoods[name][key] = _mix(mine["geochemistry"].likelihood, other.likelihood, share)
            bases[name][key] = _mixed_basis(
                share, f"{key}'s own suite", mine["geochemistry"], other
            )
    for system, groups in systems.items():
        name = f"mineral_system:{system}"
        likelihoods[name], bases[name] = {}, {}
        levels[name] = LEVELS["mineral_system"]
        for key in keys:
            mine = rows[key]
            other = mine.get("mineral_system_other") or catalogue.unlinked.mineral_system
            best, share = None, 0.0
            for own_system in catalogue.models[key].mineral_systems:
                shared = len(set(groups) & set(system_groups[own_system])) / len(groups)
                if own_system == system:
                    shared = 1.0
                if shared > share:
                    best, share = own_system, shared
            own = mine[f"mineral_system:{best}"] if best is not None else other
            likelihoods[name][key] = _mix(own.likelihood, other.likelihood, share)
            bases[name][key] = _mixed_basis(share, f"{key}'s {best} system", own, other)
    # Rock chips read the same suites at their own population's higher percentiles; what a
    # model predicts of its suite is the same in either medium, so each rock member takes its
    # soil member's row, and is weighted down as a family when scored (``rock_family_weight``).
    for suite_key in suites:
        soil, rock = f"geochemistry:{suite_key}", f"rock_geochemistry:{suite_key}"
        likelihoods[rock] = {key: dict(row) for key, row in likelihoods[soil].items()}
        bases[rock] = {
            key: f"the suite's row, read in rock chips at their own percentiles: {basis}"
            for key, basis in bases[soil].items()
        }
        levels[rock] = LEVELS["geochemistry"]

    cuts: dict[str, dict[str, dict[str, Any]]] = {}
    for kind, item in catalogue.evidence.items():
        cuts[kind] = {
            name: {"value": cut.value, "basis": cut.basis, "set_by": "catalogue"}
            for name, cut in item.cuts.items()
        }
        for name, cut in licence.evidence.get(kind, {}).items():
            shared = item.cuts.get(name)
            found: dict[str, Any] = {"value": cut.value, "basis": cut.basis, "set_by": "licence"}
            if cut.pinned:
                found["relation"] = "pinned"
            elif shared is None:
                found["relation"] = "the licence's own"
            elif shared.value == cut.value:
                found["relation"] = "restates the catalogue, not pinned"
            else:
                found["relation"] = "departs from the catalogue"
            if shared is not None:
                found["catalogue_value"] = shared.value
            cuts[kind][name] = found
        for name, cut in cuts[kind].items():
            value = float(cut["value"])
            if name in _PERCENTILES and not 0.0 < value < 100.0:
                raise ValueError(f"{kind}.{name} is a percentile and must lie in (0, 100)")
            if name in _WEIGHTS and not 0.0 < value <= 1.0:
                raise ValueError(f"{kind}.{name} is a weight or share and must lie in (0, 1]")
    hypotheses = {
        key: {
            "label": catalogue.models[key].label,
            "commodities": list(catalogue.models[key].commodities),
            "prior_basis": licence.models[key].basis,
            "prior_basis_kind": list(licence.models[key].basis_kind),
            "expected": dict(catalogue.models[key].expected),
            "suite": list(catalogue.models[key].suite.elements),
            "mineral_systems": list(catalogue.models[key].mineral_systems),
            "grade_tonnage": catalogue.models[key].grade_tonnage.model_dump(),
        }
        for key in keys
    }
    conditionals = {
        kind: Conditional(item.given.kind, dict(item.given.implies))
        for kind, item in catalogue.evidence.items()
        if item.given is not None
    }
    model = HypothesisModel(
        hypotheses=hypotheses,
        priors={key: float(licence.models[key].prior) for key in keys},
        likelihoods=likelihoods,
        elements={},
        cuts={
            kind: {name: item["value"] for name, item in found.items()}
            for kind, found in cuts.items()
        },
        document={
            "catalogue": {
                "version": catalogue.version,
                "status": catalogue.status,
                "path": (paths or {}).get("catalogue"),
            },
            "licence": licence.model_dump(by_alias=True),
        },
        levels=levels,
        conditionals=conditionals,
    )
    return CompiledHypotheses(
        model=model,
        catalogue=catalogue,
        licence=licence,
        cuts=cuts,
        suites=suites,
        systems=systems,
        bases=bases,
        paths=dict(paths or {}),
        barren=barren,
        system_labels={system: (system_labels or {}).get(system, system) for system in linked},
    )


def barren_from_shares(
    compiled: CompiledHypotheses, shares: Mapping[str, Mapping[str, float]], *, source: str
) -> CompiledHypotheses:
    """``compiled`` with barren ground's rows of the map kinds taken from the licence's own maps
    (the catalogue's ``priors.barren.from_map``), unchanged where the catalogue declares no
    such rule.

    ``shares`` gives, for each kind of :data:`MAP_KINDS` the maps observe, each level's share of
    the licence's mapped ground (``deposit_evidence.mapped_shares``); ``source`` says which
    ground. Each row is those shares with the declared ``generic_share`` of barren ground's
    catalogue row mixed in, so a level the map does not draw (a dyke narrower than its smallest
    polygon, which a hole can still log) stays possible. A kind the maps did not observe keeps
    its catalogue row. The deposit models' rows are not touched: they say how often a deposit
    type shows a level where it occurs, which no licence's map can say.
    """

    rule = compiled.catalogue.priors.barren.from_map
    if rule is None:
        return compiled
    weight = rule.generic_share.value
    barren = compiled.barren
    rows, read = {}, {}
    for kind in MAP_KINDS:
        found = shares.get(kind)
        if not found:
            continue
        unknown = sorted(set(found) - set(LEVELS[kind]))
        total = sum(found.values())
        if unknown or not math.isfinite(total) or total <= 0:
            raise ValueError(f"the {kind} shares {dict(found)} are not shares of its levels")
        generic = compiled.model.likelihoods[kind][barren]
        rows[kind] = {
            level: (1.0 - weight) * float(found.get(level, 0.0)) / total + weight * generic[level]
            for level in LEVELS[kind]
        }
        read[kind] = {level: float(found.get(level, 0.0)) / total for level in LEVELS[kind]}
    if not rows:
        return compiled
    record = {
        "basis": rule.basis,
        "generic_share": weight,
        "generic_share_basis": rule.generic_share.basis,
        "source": source,
        "shares": read,
        "generic_rows": {kind: dict(compiled.model.likelihoods[kind][barren]) for kind in rows},
        "rows": rows,
    }
    return with_barren_rows(compiled, record)


def with_barren_rows(compiled: CompiledHypotheses, record: Mapping[str, Any]) -> CompiledHypotheses:
    """``compiled`` with barren ground scoring the map kinds by ``record``'s rows, as
    :func:`barren_from_shares` recorded them (and a deposit-hypotheses run keeps them), so an
    operation reading that run scores barren ground as the run did."""

    barren = compiled.barren
    likelihoods = {kind: dict(rows) for kind, rows in compiled.model.likelihoods.items()}
    bases = {kind: dict(found) for kind, found in compiled.bases.items()}
    for kind, row in record["rows"].items():
        if kind not in MAP_KINDS or set(row) != set(LEVELS[kind]):
            raise ValueError(f"barren ground's {kind} row must give the levels {LEVELS[kind]}")
        if abs(sum(row.values()) - 1.0) > _TOLERANCE:
            raise ValueError(f"barren ground's {kind} row sums to {sum(row.values()):g}, not 1")
        likelihoods[kind][barren] = {level: float(value) for level, value in row.items()}
        shown = ", ".join(
            f"{level} {100 * share:.1f} %"
            for level, share in record["shares"][kind].items()
            if share > 0
        )
        bases[kind][barren] = (
            f"The licence's own mapped shares ({record['source']}: {shown}), with "
            f"{100 * record['generic_share']:g} % of the catalogue's generic row: "
            f"{record['basis']}"
        )
    return replace(
        compiled,
        model=replace(compiled.model, likelihoods=likelihoods),
        bases=bases,
        barren_rows=dict(record),
    )


def _mixed_basis(share: float, own_name: str, own: Row, other: Row) -> str:
    if share >= 1.0:
        return own.basis
    if share <= 0.0:
        return other.basis
    return (
        f"{100 * share:.0f} % from {own_name} ({own.basis}); {100 * (1 - share):.0f} % from the "
        f"row for unrelated items ({other.basis})"
    )
