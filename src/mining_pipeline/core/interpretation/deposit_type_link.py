"""The drill calculation's link to the deposit models: a deposit type for every realisation.

Without the link a drill calculation draws every source's option on its own, and a source whose
readings stand for deposit models (the magnetic field's high at the target, a low beside a
high, or silence; the IP's chargeable ground at the target, beside it or nowhere) weighs them by
one declared prior: the deposit models' mixture over the area.
No realisation then carries a deposit type, and meeting the target is no likelier under one type
than under another.

The link (``targets.deposit_types`` of a drill specification, :class:`DepositTypeLink`) names a
finished ``interpretation.deposit-hypotheses`` run and one of its targets, whose relative weights
over the deposit models are the prior over types, and for each linked source the catalogue's
kind of evidence its option groups read, with the catalogue levels each group stands for. Each
realisation draws its type by that prior, and each linked source draws a group by the type's
catalogue row summed over the group's levels (:class:`target_model.DepositTypes`). Where the
source's own group shares are the types' mixture of these rows, the options are drawn as often
over all realisations as without the link; what changes is that they now go with a type.

Where the link's economics is on (``economics``, whose default the processing standard lays), a
realisation of a deposit type also holds a deposit of its type with the type's chance of
holding one at the linked target, at the value run's base rate of record (the deposit-value
run's ``existence_given_type_<rate>``), drawn from the draws of the
``interpretation.deposit-value`` run the link names, which valued the same deposit-hypotheses
run (:func:`realisation_deposits`). Its value is that draw's value at the linked target's mining
method, nothing for a type without commodities, and nothing, recorded as not valued, for a type
the run does not value, as the value run counts them. A realisation whose target is absent from
a target volume holds no deposit there (:func:`held_in_regions`). With economics off the
realisations carry their types alone: no value run is read and no deposit is drawn.

Where the drilled holes falsify every one of the link's leading deposit types against the null
(``target_test``), the realisations are drawn again from the next types of the run's weights
(:class:`Rejuvenation`, :func:`rejuvenation`): reserve hypotheses taken up when the current ones
fail, as the rejuvenation step of the hierarchical exploration code behind Mern et al. (2024,
arXiv:2410.10610; Corso, HierarchicalMineralExploration.jl) takes them up, rather than carrying
on with failed models.

The prior is the linked target's weights as its run scored them from every kind of evidence,
the magnetics and the IP among them, which the calculation's own sources then read again; the
run records which of the target's observations share a survey file with a source of the
calculation (:func:`evidence_prior`). With ``prior_evidence`` ``leave_sources_out`` the target is
scored again without them and without every observation of a linked source's kind, so the type
mixture does not recycle the evidence that also scores the target (audit DRL-08); with
``declared`` the prior is the licence's declared deposit-model priors alone, elicited apart from
any of the target's evidence, the comparison the review of 16 December 2026 asked for under the
same sources. Every reading records the barren model's weight beside it, included in the types
or not, so a decision whether to drill at all sees it.
"""

from __future__ import annotations

import dataclasses
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np
import pandas as pd
from pydantic import Field, model_validator

from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import Contract
from mining_pipeline.core.interpretation.target_model import DepositTypes

__all__ = [
    "DRAW_COLUMNS",
    "HELD_RULE",
    "PRIOR_EVIDENCE",
    "VALUE_RULE",
    "DepositTypeLink",
    "LinkedSource",
    "LinkedTypes",
    "Rejuvenation",
    "TypeValuation",
    "evidence_prior",
    "held_in_regions",
    "lineage",
    "linked_types",
    "realisation_deposits",
    "rejuvenation",
    "type_prior",
]

#: The columns of a value run's draws a realisation's deposit is read from.
DRAW_COLUMNS = ("type", "method", "draw", "grade_tonnage_model", "tonnage_mt", "value_usd")
#: What a realisation's deposit is worth, as the records state it.
VALUE_RULE = (
    "A realisation of a deposit type holds a deposit of the type with the type's chance of "
    "holding one at the linked target given that the type explains it (the deposit-value run's "
    "existence_given_type at its base rate of record: a published deposit density over the "
    "target's ground, over the type's prior), and otherwise none (holds_deposit). The deposit is "
    "a draw of the deposit-value run, drawn from one of the type's grade-tonnage models and "
    "valued as a mine by the type's mining method at the linked target, worth its after-tax net "
    "present value at the decision where positive and nothing otherwise. A type without "
    "commodities is worth nothing; a type the value run does not value (valued: not valued) is "
    "counted as worth nothing, as the value run counts it, so a mean over the realisations is a "
    "lower bound by its share."
)
#: How a realisation holds the target in a target volume, as the records state it.
HELD_RULE = (
    "A realisation holds the target in a target volume where at least the run's minimum_cells "
    "of the volume's cells reach the belief threshold in it, the smallest group of cells the "
    "run calls a target volume; elsewhere it holds no deposit there and is worth nothing."
)


class LinkedTarget(Contract):
    """The area or body of the deposit-hypotheses run whose relative weights are the prior."""

    kind: Literal["area", "body"]
    name: str = Field(min_length=1)


class LinkedSource(Contract):
    """One source whose options follow the deposit type: the catalogue's kind of evidence its
    option groups read (``magnetic`` for the magnetic source, ``ip`` for the IP source) and, for
    each of its option groups by name, the catalogue levels that group stands for. Every level
    of the kind is named once."""

    kind: str = Field(min_length=1)
    groups: dict[str, tuple[str, ...]] = Field(min_length=1)
    basis: str = Field(min_length=1)

    @model_validator(mode="after")
    def _partition(self):
        named = [level for levels in self.groups.values() for level in levels]
        if any(not levels for levels in self.groups.values()):
            raise ValueError("every linked option group stands for at least one catalogue level")
        if len(set(named)) != len(named):
            raise ValueError("a catalogue level is named by more than one option group")
        return self


class Rejuvenation(Contract):
    """When and how far the link's deposit types are renewed (``targets.deposit_types.
    rejuvenation``, laid by the processing standard wherever a link is declared): where the holes
    falsify every one of the ``leading`` highest-weighted deposit types, the realisations are
    drawn again from at most ``reserve`` of the next types by the run's weights."""

    leading: int = Field(ge=1)
    reserve: int = Field(ge=1)
    basis: str = ""


class DepositTypeLink(Contract):
    """The ``targets.deposit_types`` block of a drill specification.

    ``hypotheses`` is the licence's hypotheses file the deposit-hypotheses run was scored with
    (its compiled catalogue gives each type's likelihood rows), ``hypotheses_run`` and
    ``value_run`` the scientific folders of that run and of the ``interpretation.deposit-value``
    run that valued it, ``target`` the area or body whose relative weights are the prior over
    types, ``include_barren`` whether the barren model is one of the types (left out, every
    realisation is a deposit type and the prior is the weights over the deposit models), and
    ``sources`` the linked sources by name. ``economics`` (``on`` or ``off``, the processing
    standard laying the default) says whether the realisations also hold the value run's deposits, from
    which the drill calculation values its holes and draws an economic contingent plan; with
    ``off`` the value run is named but not read, and the calculation is geological alone.
    ``rejuvenation`` says when the types are renewed after the holes falsify the leading ones;
    without it they never are. ``prior_evidence`` (:data:`PRIOR_EVIDENCE`) says whether the
    prior is the target's weights as scored (``all``), scored again without the evidence the
    calculation's sources read (``leave_sources_out``), or the licence's declared priors alone
    (``declared``, :func:`evidence_prior`).
    """

    hypotheses: str = Field(min_length=1)
    hypotheses_run: str = Field(min_length=1)
    value_run: str = Field(min_length=1)
    target: LinkedTarget
    include_barren: bool
    sources: dict[str, LinkedSource] = Field(min_length=1)
    economics: Literal["on", "off"]
    basis: str = Field(min_length=1)
    rejuvenation: Rejuvenation | None = None
    prior_evidence: Literal["all", "leave_sources_out", "declared"] = "all"


@dataclass(frozen=True)
class TypeValuation:
    """How the value run values a deposit of one type at the linked target: ``valued``,
    ``worthless`` (no commodities) or ``not valued`` (no grade-tonnage model), the mining method
    it is valued by, the run's draws of it by that method (``DRAW_COLUMNS``), and its chance of
    holding a deposit at the target given that it explains it, by base rate (``existence``,
    empty for a worthless type)."""

    valued: str
    method: str | None = None
    draws: pd.DataFrame | None = None
    existence: Mapping[str, float] = dataclasses.field(default_factory=dict)

    def held(self, base_rate: str | None) -> float:
        """The chance that a realisation of the type holds a deposit, at ``base_rate``: none for
        a worthless type, and a whole deposit where no base rate is given."""

        if self.valued == "worthless":
            return 0.0
        return 1.0 if base_rate is None else float(self.existence[base_rate])

    def __post_init__(self) -> None:
        if self.valued not in ("valued", "worthless", "not valued"):
            raise ValueError(f"a type is valued, worthless or not valued, not {self.valued!r}")
        if (self.valued == "valued") != (self.draws is not None and len(self.draws) > 0):
            raise ValueError("a valued type has draws, and only a valued type")


@dataclass(frozen=True)
class LinkedTypes:
    """A resolved link: the block, the runs it read (no value run with economics off), the
    types with how each linked source follows them, how each type is valued (none with
    economics off) and the value run's base rate of record (``base_rate``, none with economics
    off), at which a realisation holds a deposit."""

    block: DepositTypeLink
    hypotheses_run: str
    value_run: str | None
    barren: str
    types: DepositTypes
    valuations: Mapping[str, TypeValuation]
    base_rate: str | None = None
    #: How the prior was read from the target's evidence (:func:`evidence_prior`'s record).
    evidence: Mapping[str, Any] = dataclasses.field(default_factory=dict)

    def record(self) -> dict[str, Any]:
        """The link as the run records it."""

        names = self.types.names
        sources = {}
        for name, source in self.block.sources.items():
            given = self.types.linked[name]
            sources[name] = {
                "kind": source.kind,
                "groups": {group: list(levels) for group, levels in source.groups.items()},
                "given_type": {
                    kind: {group: float(rows[k]) for group, rows in given.items()}
                    for k, kind in enumerate(names)
                },
                "marginal": {
                    group: float(self.types.prior @ rows) for group, rows in given.items()
                },
                "basis": source.basis,
            }
        return {
            "hypotheses_run": self.hypotheses_run,
            "value_run": self.value_run,
            "target": self.block.target.model_dump(),
            "include_barren": self.block.include_barren,
            "economics": self.block.economics,
            "barren": self.barren,
            "prior": dict(zip(names, self.types.prior.tolist(), strict=True)),
            "sources": sources,
            "valuation": {
                kind: {
                    "valued": item.valued,
                    "method": item.method,
                    "draws": 0 if item.draws is None else len(item.draws),
                    "existence_given_type": dict(item.existence),
                }
                for kind, item in self.valuations.items()
            },
            "base_rate": self.base_rate,
            "prior_evidence": dict(self.evidence),
            "basis": self.block.basis,
            **lineage(self.block, hypotheses_run=self.hypotheses_run, value_run=self.value_run),
        }

    def ranked(self) -> list[str]:
        """The deposit types other than the barren model, highest prior first (by name where
        two are equal), the order the run's weights put them in."""

        prior = dict(zip(self.types.names, self.types.prior.tolist(), strict=True))
        return sorted((name for name in prior if name != self.barren), key=lambda k: (-prior[k], k))

    def restricted(self, names: Sequence[str]) -> LinkedTypes:
        """The link drawing only ``names`` (and the barren model where it is a type), each by its
        weight among them; the linked sources keep each type's rows and the valuations theirs."""

        wanted = set(names)
        kept = [
            k
            for k, name in enumerate(self.types.names)
            if name in wanted or (name == self.barren and self.block.include_barren)
        ]
        chosen = tuple(self.types.names[k] for k in kept)
        types = DepositTypes(
            chosen,
            self.types.prior[kept],
            {
                source: {group: np.asarray(rows)[kept] for group, rows in groups.items()}
                for source, groups in self.types.linked.items()
            },
        )
        return dataclasses.replace(
            self,
            types=types,
            valuations={k: v for k, v in self.valuations.items() if k in chosen},
        )


def rejuvenation(link: LinkedTypes, verdicts: Mapping[str, str]) -> dict[str, Any]:
    """Whether the holes falsify every leading deposit type of ``link``, and which types to draw
    instead, by the link's :class:`Rejuvenation` and each type's verdict against the null
    (``verdicts`` by type name, ``target_test``'s; a type absent is untested).

    The leading types are the ``leading`` highest-weighted ones other than the barren model.
    Only where every one of them is falsified are the types renewed: the next types by weight
    are taken up in order, a type the holes also falsify passed over and named, until
    ``reserve`` are taken. A type the holes could not test may be taken up, and is named so.
    ``triggered`` is False, with why, where nothing changes; otherwise ``drawn`` lists the types
    the realisations are drawn from (the barren model among them where it is a type) and
    ``prior`` their weights.
    """

    settings = link.block.rejuvenation
    if settings is None:
        return {"triggered": False, "why": "the link declares no rejuvenation"}
    order = link.ranked()
    leading = order[: settings.leading]
    record: dict[str, Any] = {
        "leading": leading,
        "leading_verdicts": {name: verdicts.get(name, "untested") for name in leading},
        "settings": settings.model_dump(),
    }
    if any(verdicts.get(name) != "falsified" for name in leading):
        return {
            **record,
            "triggered": False,
            "why": "the holes do not falsify every leading deposit type against the null",
        }
    taken: list[str] = []
    passed: list[str] = []
    for name in order[settings.leading :]:
        if len(taken) == settings.reserve:
            break
        (passed if verdicts.get(name) == "falsified" else taken).append(name)
    record.update(
        triggered=bool(taken),
        brought_in=taken,
        brought_in_verdicts={name: verdicts.get(name, "untested") for name in taken},
        passed_over_as_falsified=passed,
        left_out_beyond_reserve=[
            name for name in order[settings.leading :] if name not in {*taken, *passed}
        ],
    )
    if not taken:
        record["why"] = (
            "the holes falsify every leading deposit type, and no other type of the run's "
            "weights is left that they do not falsify, so the realisations keep the leading types"
        )
        return record
    prior = dict(zip(link.types.names, link.types.prior.tolist(), strict=True))
    drawn = [
        name
        for name in link.types.names
        if name in taken or (name == link.barren and link.block.include_barren)
    ]
    total = sum(prior[name] for name in drawn)
    record.update(
        why=f"the holes falsify the leading deposit types {', '.join(leading)} against the "
        f"null, so the realisations are drawn from the next {len(taken)} by the run's weights",
        drawn=drawn,
        prior={name: prior[name] / total for name in drawn},
    )
    return record


#: How the prior over deposit types is read from the linked target's evidence
#: (``targets.deposit_types.prior_evidence``): ``all``, its weights as its run scored them, the
#: method of record; ``leave_sources_out``, scored again without the evidence the calculation's
#: own sources read; ``declared``, the licence's declared priors alone (:func:`evidence_prior`).
PRIOR_EVIDENCE = ("all", "leave_sources_out", "declared")


def evidence_prior(
    compiled,
    observations: Mapping[str, Any],
    recorded: Mapping[str, float],
    *,
    linked_kinds: Sequence[str],
    readings: Mapping[str, Sequence[str]],
    reading: str,
) -> tuple[dict[str, float], dict[str, Any]]:
    """The linked target's weights over the deposit models the prior is read from, and how.

    ``observations`` are what the target's run observed there (``HypothesesRun.observations``),
    ``recorded`` its weights as the run scored them, ``compiled`` the licence as the run scored
    it (``HypothesesRun.scored_as``), ``linked_kinds`` the catalogue kinds of the linked sources
    and ``readings`` the survey files each of the calculation's sources reads, by source
    (``drill_dependence.source_readings``). Every scored observation that names one of those
    readings is recorded with the sources it shares them with: the prior and the calculation's
    likelihood then read the same measurements, and Dempster's rule needs distinct bodies of
    evidence (Shafer 1976).

    ``reading`` is the link's ``prior_evidence`` (:data:`PRIOR_EVIDENCE`). Under ``all`` the
    prior is ``recorded`` as it stands. Under ``leave_sources_out`` the target is scored again
    (``evidence_contract.score``) without those observations and without every observation of a
    linked kind's family (``evidence_contract.without``), whose readings an older run may not
    record; the rest keep their dependency groups, renormalised over what is left. A run whose
    observations, scored again whole, do not give its recorded weights to within 1e-9 is
    refused: its prior could not then be told apart from the rescoring. Under ``declared`` it is
    the licence's declared priors (scored on no observation), which no evidence the
    calculation reads has shaped. The record gives the barren model's weight in the prior read
    (``barren_weight``) and in the weights as scored.
    """

    from mining_pipeline.core.interpretation.evidence_contract import family_of, score, without

    held = {source: set(found) for source, found in readings.items()}
    shared = {
        name: sorted(source for source, found in held.items() if found & set(item.readings))
        for name, item in observations.items()
        if item.scored and item.readings
    }
    shared = {name: sources for name, sources in shared.items() if sources}
    families = sorted({family_of(kind) for kind in linked_kinds})
    if reading not in PRIOR_EVIDENCE:
        raise ValueError(f"prior_evidence must be one of {PRIOR_EVIDENCE}, not {reading!r}")
    barren = str(compiled.barren)
    record: dict[str, Any] = {
        "prior_evidence": reading,
        "shares_readings_with_sources": shared,
        "linked_families": families,
        "barren": barren,
        "barren_weight_scored": float(recorded.get(barren, 0.0)),
    }
    if reading == "all":
        return dict(recorded), {**record, "barren_weight": record["barren_weight_scored"]}
    if reading == "declared":
        declared = {
            model: float(weight) for model, weight in score(compiled, {})["probabilities"].items()
        }
        record.update(
            weights_scored=dict(recorded),
            weights_declared=declared,
            barren_weight=declared.get(barren, 0.0),
        )
        return declared, record
    whole = score(compiled, observations)["probabilities"]
    differs = sorted(
        model
        for model in set(whole) | set(recorded)
        if not math.isclose(whole.get(model, 0.0), recorded.get(model, 0.0), abs_tol=1e-9)
    )
    if differs:
        raise ValueError(
            "targets.deposit_types.prior_evidence: the linked target's observations scored "
            f"again do not give its recorded weights ({', '.join(differs)}); read the run with "
            "the licence file and catalogue it was scored with"
        )
    kept = {
        name: item for name, item in without(observations, families).items() if name not in shared
    }
    left = score(compiled, kept)["probabilities"]
    record.update(
        left_out=sorted(set(observations) - set(kept)),
        weights_scored=dict(recorded),
        weights_left_out={model: float(weight) for model, weight in left.items()},
        barren_weight=float(left.get(barren, 0.0)),
    )
    return {model: float(weight) for model, weight in left.items()}, record


def type_prior(
    weights: Mapping[str, float], barren: str, *, include_barren: bool
) -> dict[str, float]:
    """The prior over deposit types: the target's relative weights over its models, without the
    barren model unless it is included, and without models it gives no weight; refused where
    nothing is left."""

    found = {
        str(key): float(weight)
        for key, weight in weights.items()
        if float(weight) > 0 and (include_barren or key != barren)
    }
    if not found:
        raise ValueError("the linked target gives no deposit type any relative weight")
    total = sum(found.values())
    return {key: weight / total for key, weight in found.items()}


#: A run id as the runs are named (``<words>-r<n>``), to find the runs a hand-written basis names.
_NAMED_RUN = re.compile(r"\b[a-z0-9]+(?:[._-][a-z0-9]+)*-r\d+\b")


def lineage(block: DepositTypeLink, *, hypotheses_run: str, value_run: str | None) -> dict:
    """What the link read, in words made from the runs it bound (``lineage``), and the runs the
    hand-written ``basis`` of the link and of its sources name that are neither of them
    (``basis_names_other_runs``). A basis is declared prose: a rebound specification keeps the
    run names it was written with, so it can name runs the calculation did not read (REL-04:
    every BT-1 and Nudengiin Khar link of December 2026 named an earlier hypotheses run). The
    prose is kept as declared; the lineage and the list say which runs it stands on."""

    target = f"{block.target.kind} {block.target.name}"
    words = (
        f"The prior over deposit types is the relative weights of {target} in deposit-"
        f"hypotheses run {hypotheses_run}"
    )
    words += (
        f"; each deposit is a draw of deposit-value run {value_run}'s values."
        if value_run is not None and block.economics == "on"
        else "; no deposit-value run is read (economics off)."
    )
    texts = [block.basis, *(source.basis for source in block.sources.values())]
    named = {match for text in texts for match in _NAMED_RUN.findall(text)}
    bound = {hypotheses_run, value_run} - {None}
    return {"lineage": words, "basis_names_other_runs": sorted(named - bound)}


def linked_types(
    block: DepositTypeLink,
    compiled,
    weights: Mapping[str, float],
    valuations: Mapping[str, TypeValuation],
    *,
    hypotheses_run: str,
    value_run: str | None,
    base_rate: str | None = None,
    evidence: Mapping[str, Any] | None = None,
) -> LinkedTypes:
    """The link resolved against the licence's compiled hypotheses (``compiled``), the linked
    target's relative ``weights`` and the value run's ``valuations`` of its types, which every
    type must have unless no value run was read (``value_run`` ``None``, economics off), and
    the value run's base rate of record (``base_rate``); ``evidence`` records how the prior was
    read from the target's evidence (:func:`evidence_prior`).

    Each linked source's group probability under a type is the type's catalogue row for the
    source's kind summed over the levels the group stands for. A kind the catalogue does not
    score, a level it does not hold, and a kind's level no group names are refused."""

    prior = type_prior(weights, compiled.barren, include_barren=block.include_barren)
    names = tuple(prior)
    missing = sorted(set(names) - set(valuations)) if value_run is not None else []
    if missing:
        raise ValueError(f"{value_run} does not value the linked target's types {missing}")
    linked: dict[str, dict[str, np.ndarray]] = {}
    for name, source in block.sources.items():
        rows = compiled.model.likelihoods.get(source.kind)
        if rows is None:
            raise ValueError(
                f"targets.deposit_types.sources.{name}: the catalogue scores no {source.kind!r}; "
                f"it scores {sorted(compiled.model.likelihoods)}"
            )
        levels = tuple(compiled.model.levels[source.kind])
        named = {level for group in source.groups.values() for level in group}
        unknown = sorted(named - set(levels))
        if unknown:
            raise ValueError(
                f"targets.deposit_types.sources.{name}: {source.kind} has no level {unknown}"
            )
        unnamed = [level for level in levels if level not in named]
        if unnamed:
            raise ValueError(
                f"targets.deposit_types.sources.{name}: no group stands for {source.kind}'s "
                f"{unnamed}"
            )
        linked[name] = {
            group: np.array([sum(rows[kind][level] for level in group_levels) for kind in names])
            for group, group_levels in source.groups.items()
        }
    return LinkedTypes(
        block=block,
        hypotheses_run=hypotheses_run,
        value_run=value_run,
        barren=compiled.barren,
        types=DepositTypes(names, np.array([prior[kind] for kind in names]), linked),
        valuations={kind: valuations[kind] for kind in names if kind in valuations},
        base_rate=base_rate,
        evidence=dict(evidence or {}),
    )


def realisation_deposits(
    kinds: np.ndarray,
    names: Sequence[str],
    valuations: Mapping[str, TypeValuation],
    rng,
    base_rate: str | None = None,
) -> pd.DataFrame:
    """One deposit or none per realisation, of its type (``kinds`` indexes ``names``).

    A realisation holds a deposit with its type's chance at ``base_rate``
    (``TypeValuation.held``: a whole deposit where none is given, never for a worthless type),
    drawn after the deposits so that leaving the chance out changes no draw. A valued type's
    deposits are draws of the value run, each drawn from one of the type's grade-tonnage models
    and valued as a mine by the type's method at the target, without repeating a draw while the
    run has enough of them; a realisation holding none, or of an unvalued type, is worth
    nothing. The draws are taken in the order of ``names`` from ``rng``, so a seed repeats
    them."""

    count = len(kinds)
    frame = pd.DataFrame(
        {
            "deposit_type": [names[k] for k in kinds],
            "valued": "",
            "holds_deposit": False,
            "method": None,
            "grade_tonnage_model": None,
            "draw": pd.array([pd.NA] * count, dtype="Int64"),
            "tonnage_mt": np.nan,
            "value_usd": 0.0,
        }
    )
    for k, name in enumerate(names):
        rows = np.flatnonzero(np.asarray(kinds) == k)
        valuation = valuations[name]
        frame.loc[rows, "valued"] = valuation.valued
        if not rows.size or valuation.draws is None:
            continue
        draws = valuation.draws
        pick = rng.choice(len(draws), size=rows.size, replace=rows.size > len(draws))
        chosen = draws.iloc[pick]
        frame.loc[rows, "method"] = valuation.method
        frame.loc[rows, "grade_tonnage_model"] = chosen["grade_tonnage_model"].to_numpy()
        frame.loc[rows, "draw"] = chosen["draw"].to_numpy()
        frame.loc[rows, "tonnage_mt"] = chosen["tonnage_mt"].to_numpy(float)
        frame.loc[rows, "value_usd"] = chosen["value_usd"].to_numpy(float)
    for k, name in enumerate(names):
        rows = np.flatnonzero(np.asarray(kinds) == k)
        if not rows.size:
            continue
        held = rng.random(rows.size) < valuations[name].held(base_rate)
        frame.loc[rows, "holds_deposit"] = held
        empty = rows[~held]
        frame.loc[empty, ["method", "grade_tonnage_model"]] = None
        frame.loc[empty, "draw"] = pd.NA
        frame.loc[empty, "tonnage_mt"] = np.nan
        frame.loc[empty, "value_usd"] = 0.0
    return frame


def held_in_regions(target, regions, minimum_cells: int) -> dict[str, np.ndarray]:
    """Whether each realisation holds the target in each target volume (``HELD_RULE``):
    ``target`` is the (realisations, cells) table, ``regions`` the volumes with their
    ``region_id`` and ``cells``."""

    count = int(target.shape[0])
    found = {}
    for region in regions:
        cells = np.asarray(region["cells"])
        reached = np.zeros(count, dtype=np.int64)
        # In blocks of realisations, so a large volume never unpacks its whole table at once.
        for start in range(0, count, 256):
            rows = np.arange(start, min(start + 256, count))
            reached[rows] = np.asarray(target[rows[:, None], cells[None, :]]).sum(axis=1)
        found[str(region["region_id"])] = reached >= int(minimum_cells)
    return found
