"""Laboratory assays of surface samples, read as populations judged by their own controls.

A certificate gives each result but neither where its sample was taken nor what it is: the
laboratory reports field duplicates, blanks and reference materials under ids shaped like any
soil sample. A population therefore takes its values from the certificates as the laboratory
wrote them (``assay_lab``: a censored result keeps its limit, an over-range one its ceiling, an
analyte not run stays absent) and each result's sample, position, role, duplicate parent and
control material from a declared sample register.

Each certificate is one batch. A reference material is judged on accuracy against its
certified values (``qc_controls.crm_assessment``: within 2SD passes, 2-3SD warns, beyond 3SD
fails, and so does the second of two successive readings of one material by one method beyond
2SD on the same side, in the order the certificates are declared and list their samples), and
judges its batch only where its certified value exceeds
``judging_detection_multiple`` times the laboratory's detection limit; closer to the limit a
certified value lies within the laboratory's reporting step and counting error. A blank is
judged on contamination instead (``qc_controls.blank_contamination``): it fails where it reads
above both what its material is certified to hold and ``blank_detection_multiple`` times the
detection limit. A control judges only the results of its own method, so a batch is judged per
element and method: it fails where a judging control of that method fails, and its routine
results by that method are set aside with the control that failed them. A failure the population
declares accepted, with its basis and the jobs, methods and range of readings its review covered,
is reported and sets nothing aside; any failure outside that review still fails its batch.
"""

from __future__ import annotations

import collections
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, Self

import numpy as np
import pandas as pd
from pydantic import Field, field_validator, model_validator

from mining_pipeline.core.geochemistry import qc_controls, sample_ids
from mining_pipeline.core.geochemistry.geochem import FenceRule
from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import (
    Contract,
    NamedPopulation,
    PopulationSpec,
    TableSource,
)
from mining_pipeline.core.geochemistry.pxrf_readers import ControlKind, canonical_element

__all__ = [
    "AcceptedFailure",
    "AssayPopulation",
    "AssayPopulationData",
    "AssaySpec",
    "FAILURE_ACCEPTED",
    "Register",
    "assay_source_paths",
    "element_fences",
    "load_assay_spec",
    "read_assay_population",
    "screen_results",
]

_REQUIRED_COLUMNS = frozenset({"laboratory_id", "sample_id", "kind", "easting", "northing"})
_OPTIONAL_COLUMNS = frozenset({"parent_id", "crs", "unit_id", "from_m", "to_m", "length_m"})
#: The roles that make each routine row an interval along its unit (a trench or channel line):
#: all named or none; ``length_m``, the length the register writes, is optional and checked.
_INTERVAL_COLUMNS = frozenset({"unit_id", "from_m", "to_m"})
#: How far an interval's recorded length may differ from its from and to, in metres: the
#: register writes them to the centimetre.
LENGTH_TOLERANCE_M = 0.01
#: A batch's status where a judging control failed and the population accepted the failure
#: (:class:`AcceptedFailure`): its results stay in, and the evidence counts how many rest on it.
FAILURE_ACCEPTED = "failure accepted"
#: What a failed laboratory control does (:func:`_batches`), as every sheet and table
#: counting the controls says it.
BATCH_EFFECT = (
    "A laboratory batch that a judging control of an element and method fails has its routine "
    "results of that element by that method set aside, listed in the run's set-aside table and "
    "read by no fence, map or evidence, unless the population accepts that material's failure "
    "with its basis."
)
_ROLES = frozenset(
    {ControlKind.FIELD, ControlKind.CRM, ControlKind.BLANK, ControlKind.FIELD_DUPLICATE}
)
_ROUTINE = ControlKind.FIELD.value
_DUPLICATE = ControlKind.FIELD_DUPLICATE.value
_CONTROLS = (ControlKind.CRM.value, ControlKind.BLANK.value)
_JUDGED = ("PASS", "WARNING", "FAIL")
_UNRESOLVED = ("ambiguous_method", "ambiguous_result", "requested_method_missing")


class IdentifierRewrite(Contract):
    """One declared respelling of the ids a laboratory reported, applied before the join.

    An id the whole ``pattern`` matches becomes ``replacement`` (with the pattern's groups), so
    a laboratory's ``SL-0740`` meets the register's ``SL0740``. Every id it respells is recorded.
    """

    pattern: str = Field(min_length=1)
    replacement: str
    basis: str = Field(min_length=1)

    @field_validator("pattern")
    @classmethod
    def compiles(cls, value: str) -> str:
        re.compile(value)
        return value


class DeclaredControls(Contract):
    """Control insertions a register does not list, typed by the evidence in their ``basis``.

    A contractor's register may list its routine samples alone while the laboratory reports the
    reference materials inserted among them under ids of the same series. Their material can
    then be settled only by what they read, against every certificate held, and that evidence
    is the declaration's basis.
    """

    laboratory_ids: tuple[str, ...] = Field(min_length=1)
    kind: ControlKind
    material: str = Field(min_length=1)
    basis: str = Field(min_length=1)

    @field_validator("kind")
    @classmethod
    def a_control(cls, kind: ControlKind) -> ControlKind:
        if kind not in (ControlKind.CRM, ControlKind.BLANK):
            raise ValueError("a declared control is a reference material or a blank")
        return kind


class IntervalCorrection(Contract):
    """The from and to of one interval where the register writes them wrongly, and why: the
    raw register is never edited, so a typing error is corrected here, with its evidence."""

    from_m: float = Field(ge=0)
    to_m: float = Field(gt=0)
    basis: str = Field(min_length=1)

    @model_validator(mode="after")
    def ordered(self) -> Self:
        if self.to_m <= self.from_m:
            raise ValueError("a corrected interval must end below where it starts")
        return self


class Register(TableSource):
    """The sample register that places and types every laboratory result.

    ``columns`` names the ``laboratory_id`` (the id the certificate reports), ``sample_id``,
    ``kind``, ``easting`` and ``northing`` columns, and may name ``parent_id`` and ``crs``.
    ``kind_values`` gives each value of the kind column its role, and a row whose parent is
    filled is a field duplicate of that sample. ``blank_kind`` is the role of a row whose kind
    cell is blank, for a register that writes only its controls' kind; without it a blank kind
    is refused. A control's material is the first filled ``material_columns`` cell, which
    ``materials`` maps to a certified code; a material column may be one a role already names.
    ``laboratory_id_rewrite`` respells the certificate's ids where they spell the register's
    ids another way. ``duplicate_parent_rule`` names the parent of a field duplicate whose
    register gives none, from the duplicate's own sample id; the data that justify the rule
    belong in its basis. ``declared_controls`` adds the controls the table does not list
    (:class:`DeclaredControls`); an id the table lists cannot be declared again.

    A register of channel or trench samples names ``unit_id`` (the trench or channel line),
    ``from_m`` and ``to_m``, and may name ``length_m``: each routine sample is then an interval
    along its unit, composited per unit (:func:`unit_composites`), and its position is where the
    register places the interval. An interval must end below where it starts, agree with its
    recorded length and overlap no other interval of its unit; ``interval_corrections`` (by
    sample id) replaces the from and to of one the register writes wrongly.
    """

    kind_values: dict[str, ControlKind]
    blank_kind: ControlKind | None = None
    material_columns: tuple[str, ...] = ()
    materials: dict[str, str] = Field(default_factory=dict)
    laboratory_id_rewrite: IdentifierRewrite | None = None
    duplicate_parent_rule: IdentifierRewrite | None = None
    declared_controls: tuple[DeclaredControls, ...] = ()
    interval_corrections: dict[str, IntervalCorrection] = Field(default_factory=dict)
    basis: str = Field(min_length=1)

    @property
    def intervals(self) -> bool:
        """Whether each routine sample is an interval along a unit."""

        return set(self.columns) >= _INTERVAL_COLUMNS

    @model_validator(mode="after")
    def declared_roles(self) -> Self:
        missing = _REQUIRED_COLUMNS - set(self.columns)
        if missing:
            raise ValueError(f"a sample register must name its {sorted(missing)} column(s)")
        unknown = set(self.columns) - _REQUIRED_COLUMNS - _OPTIONAL_COLUMNS
        if unknown:
            raise ValueError(f"a sample register has no {sorted(unknown)} column role(s)")
        named = _INTERVAL_COLUMNS & set(self.columns)
        if named and named != _INTERVAL_COLUMNS:
            raise ValueError(
                f"an interval register names all of {sorted(_INTERVAL_COLUMNS)}, not only "
                f"{sorted(named)}"
            )
        if "length_m" in self.columns and not named:
            raise ValueError("a register names length_m only beside unit_id, from_m and to_m")
        if self.interval_corrections and not named:
            raise ValueError("interval corrections need a register of intervals")
        roles = set(self.kind_values.values())
        if self.blank_kind is not None:
            roles.add(self.blank_kind)
        if roles - _ROLES:
            raise ValueError(f"a sample register cannot declare {sorted(roles - _ROLES)} samples")
        if ControlKind.FIELD not in roles:
            raise ValueError("a sample register must declare which kind is a routine sample")
        declared = [
            sample_ids.normalise(i)
            for group in self.declared_controls
            for i in group.laboratory_ids
        ]
        twice = sorted({i for i in declared if declared.count(i) > 1})
        if twice:
            raise ValueError(f"controls {twice[:5]} are declared more than once")
        return self


class AcceptedFailure(Contract):
    """What a reviewed control failure covers: the jobs and methods it was seen in and the range
    of the material's failing readings the review judged, with the basis of the acceptance.

    A reason written for one excursion says nothing of another job, another digestion or a
    reading ten times further out, so each of those still fails its batch."""

    basis: str
    jobs: tuple[str, ...]
    methods: tuple[str, ...]
    readings_ppm: tuple[float, float]

    @model_validator(mode="before")
    @classmethod
    def bound(cls, declared: Any) -> Any:
        if not isinstance(declared, dict):
            raise ValueError(
                "an accepted failure names the jobs, methods and readings its review covered "
                "beside its basis ({basis, jobs, methods, readings_ppm}), not a reason alone"
            )
        return declared

    @model_validator(mode="after")
    def reviewed(self) -> Self:
        if not self.basis.strip():
            raise ValueError("an accepted failure states its basis")
        if not self.jobs or not self.methods:
            raise ValueError(
                "an accepted failure names the jobs, methods and readings its review covered"
            )
        low, high = self.readings_ppm
        if not (math.isfinite(low) and math.isfinite(high) and 0 <= low <= high):
            raise ValueError(
                "an accepted failure's readings_ppm is the finite range [lowest, highest] of "
                "the failing readings its review judged"
            )
        jobs = tuple(sample_ids.normalise(job) for job in self.jobs)
        methods = tuple(method.strip().upper() for method in self.methods)
        object.__setattr__(self, "jobs", jobs)
        object.__setattr__(self, "methods", methods)
        return self

    def excuses(self, job: str, method: str, reading: float) -> str | None:
        """None where the review covered this failure, else why it did not."""

        if sample_ids.normalise(job) not in self.jobs:
            return f"job {job} is not among the jobs its acceptance reviewed"
        if str(method).strip().upper() not in self.methods:
            return f"method {method} is not among the methods its acceptance reviewed"
        low, high = self.readings_ppm
        if not (math.isfinite(reading) and low <= reading <= high):
            return (
                f"its reading lies outside the readings its acceptance reviewed "
                f"({low:.4g}-{high:.4g} ppm)"
            )
        return None


class AssayPopulation(NamedPopulation):
    certificates: tuple[Path, ...] = Field(min_length=1)
    sample_register: Register
    #: Element -> material -> the reviewed failure of that material on that element that does
    #: not set its batches aside (:class:`AcceptedFailure`). A failure of any other material, or
    #: outside the jobs, methods and readings reviewed, still does. Elements are read as element
    #: symbols and materials as the register's codes, whatever their case and spacing.
    accepted_failures: dict[str, dict[str, AcceptedFailure]] = Field(default_factory=dict)

    @field_validator("accepted_failures")
    @classmethod
    def reasoned_acceptance(
        cls, declared: dict[str, dict[str, AcceptedFailure]]
    ) -> dict[str, dict[str, AcceptedFailure]]:
        accepted: dict[str, dict[str, AcceptedFailure]] = {}
        for written, materials in declared.items():
            element = canonical_element(written)
            if element in accepted:
                raise ValueError(f"accepted_failures names {element} twice")
            if not materials:
                raise ValueError(f"an accepted {element} failure names its material and basis")
            codes = {code.strip().casefold(): review for code, review in materials.items()}
            if len(codes) != len(materials):
                raise ValueError(f"accepted_failures names one material twice for {element}")
            accepted[element] = codes
        return accepted


class AssaySpec(PopulationSpec[AssayPopulation]):
    STANDARD: ClassVar[str] = "assays.process"

    #: The tables of certified values, one or several. Each certificate transcribed later is
    #: its own table, so a table once read is never edited; a material certified for one element
    #: in two tables is refused.
    certified_values: tuple[TableSource, ...] = ()
    certified_code_prefix: str = ""
    #: Where the licence's certified values come from (which certificates, transcribed when).
    certified_values_basis: str = ""
    judging_detection_multiple: float = Field(default=5.0, gt=0)
    judging_basis: str = Field(min_length=1)
    blank_detection_multiple: float = Field(default=3.0, gt=0)
    blank_basis: str = Field(min_length=1)
    #: The share of a unit's sampled extent that must be analysed for its composite to stand
    #: (:func:`unit_composites`).
    unit_minimum_coverage: float = Field(default=0.5, gt=0, le=1)

    @field_validator("certified_values", mode="before")
    @classmethod
    def one_or_more_tables(cls, declared):
        if declared is None:
            return ()
        return (declared,) if isinstance(declared, dict | TableSource) else declared


load_assay_spec = AssaySpec.load


def certified_values(spec: AssaySpec) -> tuple[qc_controls.CertifiedValue, ...]:
    """Every certified value the specification's tables give, refusing one given twice."""

    from mining_pipeline.core.geochemistry.pxrf_campaign.ingest import read_table

    certified: list[qc_controls.CertifiedValue] = []
    for table in spec.certified_values:
        certified.extend(
            qc_controls.certified_value_table(
                read_table(spec.resolve(table.path), table), code_prefix=spec.certified_code_prefix
            )
        )
    counts = collections.Counter((value.code, value.element) for value in certified)
    twice = sorted(key for key, count in counts.items() if count > 1)
    if twice:
        raise ValueError(f"certified values are given more than once for {twice[:5]}")
    return tuple(certified)


def assay_source_paths(spec: AssaySpec, population_ids) -> list[Path]:
    """Every file the named populations read, with the certified values they are judged by."""

    found = []
    for population_id in population_ids:
        population = spec.population(population_id)
        found.extend(spec.resolve(path) for path in population.certificates)
        found.append(spec.resolve(population.sample_register.path))
    found.extend(spec.resolve(table.path) for table in spec.certified_values)
    return found


@dataclass
class AssayPopulationData:
    """One population read from its certificates and register.

    ``observations`` holds one row per routine sample and element assayed, at the sample's
    position. A result below detection has no value and its limit in ``detection_limit_ppm``; an
    over-range one has its ceiling as value and ``over_limit``. Samples and elements set aside
    are absent and listed in ``tables["Set_Aside"]`` with why. ``pairs`` are the field
    duplicates and laboratory replicates, each against a result of its own method, with their RPD
    verdicts.
    """

    spec: AssayPopulation
    observations: pd.DataFrame
    pairs: pd.DataFrame
    tables: dict[str, pd.DataFrame]
    facts: dict[str, Any]


def read_assay_population(spec: AssaySpec, population: AssayPopulation) -> AssayPopulationData:
    from mining_pipeline.core.geochemistry.assay_lab import (
        assay_selection,
        combine_certificates,
        read_sgs_certificate,
    )
    from mining_pipeline.core.geochemistry.pxrf_campaign.ingest import read_table, source_record

    paths = [spec.resolve(path) for path in population.certificates]
    certificates = [read_sgs_certificate(path) for path in paths]
    results = assay_selection(combine_certificates(certificates).results).rename(
        columns={"sample_id": "laboratory_id", "source_job": "job"}
    )
    declared = population.sample_register
    respelled: dict[str, str] = {}
    if declared.laboratory_id_rewrite is not None:
        results, respelled = _respell(results, declared.laboratory_id_rewrite)
    register_path = spec.resolve(declared.path)
    register = _register(read_table(register_path, declared), declared, epsg=spec.epsg)
    certified = certified_values(spec)
    accepted = population.accepted_failures
    carried = set(register.material[register.kind.isin(_CONTROLS)].dropna())
    uncarried = sorted({code for materials in accepted.values() for code in materials} - carried)
    if uncarried:
        raise ValueError(
            f"{population.id}: accepted failures name material(s) {uncarried} that no control "
            "of its register carries"
        )
    named = {code.strip().casefold() for code in population.sample_register.materials.values()}
    named |= {code for materials in accepted.values() for code in materials}
    named |= {group.material.strip().casefold() for group in declared.declared_controls}
    unknown = sorted(named - {value.code for value in certified})
    if unknown:
        raise ValueError(f"{population.id}: materials {unknown} have no certified values")
    unreported = sorted(
        {
            sample_ids.normalise(i)
            for group in declared.declared_controls
            for i in group.laboratory_ids
        }
        - set(results.laboratory_id)
    )
    if unreported:
        raise ValueError(f"{population.id}: declared control(s) {unreported[:5]} have no result")

    aside: list[dict[str, Any]] = []
    known = results.laboratory_id.isin(register.laboratory_id)
    for (laboratory_id, job), _ in results[~known].groupby(["laboratory_id", "job"]):
        aside.append(
            _aside(laboratory_id, None, job, "", "the register names no sample for this id")
        )
    results = results[known].merge(register, on="laboratory_id", how="left")
    located = np.isfinite(results.easting) & np.isfinite(results.northing)
    for mask, reason in (
        (
            results.kind.eq(_DUPLICATE) & results.parent_id.isna(),
            "a field duplicate with no parent",
        ),
        (results.kind.eq(_ROUTINE) & ~located, "the register gives no position"),
    ):
        for (laboratory_id, sample, job), _ in results[mask].groupby(
            ["laboratory_id", "sample_id", "job"]
        ):
            aside.append(_aside(laboratory_id, sample, job, "", reason))

    primary = results[results.element.notna() & results.analyte.eq(results.element)].copy()
    primary["measured_ppm"] = primary.value_ppm.where(
        ~primary.censored & ~primary.over_limit & ~primary.not_analysed
    )
    unreported = sorted(set(accepted) - set(primary.element[primary.kind.eq(_ROUTINE)]))
    if unreported:
        raise ValueError(
            f"{population.id}: accepted failures name element(s) {unreported} that no routine "
            "result reports"
        )
    assessment = _assessment(primary, certified, spec)
    batches, met = _batches(primary, assessment, accepted, spec.judging_detection_multiple)
    failed = {
        (row.job, row.element, row.method): row.reason
        for row in batches[batches.status == "failed"].itertuples()
    }

    routine = primary[primary.kind.eq(_ROUTINE) & located.loc[primary.index]]
    unresolved = routine.selection_status.isin(_UNRESOLVED)
    for row in routine[unresolved].itertuples():
        aside.append(
            _aside(
                row.laboratory_id,
                row.sample_id,
                row.job,
                row.element,
                f"the certificates leave its {row.element} method unresolved "
                f"({row.selection_status})",
            )
        )
    in_failed = pd.Series(
        [key in failed for key in zip(routine.job, routine.element, routine.method, strict=True)],
        index=routine.index,
        dtype=bool,
    )
    for row in routine[in_failed & ~routine.not_analysed].itertuples():
        aside.append(
            _aside(
                row.laboratory_id,
                row.sample_id,
                row.job,
                row.element,
                f"batch {row.job} fails QC for {row.element} by {row.method}: "
                f"{failed[(row.job, row.element, row.method)]}",
            )
        )
    kept = routine[routine.selection_status.eq("selected") & ~in_failed]
    # An ore-grade result is fenced and screened as the routine result it replaced (see
    # ``element_fences``), so each keeps that result's method and ceiling beside it.
    replaced = replaced_routine(routine[routine.selection_status.eq("over_range_reassayed")], kept)
    keys = list(zip(kept.laboratory_id, kept.element, strict=True))
    observations = pd.DataFrame(
        {
            "sample_id": kept.sample_id,
            "laboratory_id": kept.laboratory_id,
            "job": kept.job,
            "easting": kept.easting.astype(float),
            "northing": kept.northing.astype(float),
            "unit_id": kept.unit_id,
            "from_m": kept.from_m.astype(float),
            "to_m": kept.to_m.astype(float),
            "element": kept.element,
            "method": kept.method,
            "reported_unit": kept.reported_unit,
            "raw_value": kept.raw_value,
            "value_ppm": kept.value_ppm.where(~kept.censored).astype(float),
            "censored": kept.censored.astype(bool),
            # A result below detection is bounded by the limit its own cell states (``<x``),
            # which can sit above the analyte's nominal limit.
            "detection_limit_ppm": kept.value_ppm.where(
                kept.censored, kept.lower_detection_ppm
            ).astype(float),
            "over_limit": kept.over_limit.astype(bool),
            "upper_detection_ppm": kept.upper_detection_ppm.astype(float),
            "selection_basis": kept.selection_basis,
            "routine_method": [replaced[key][0] if key in replaced else None for key in keys],
            "routine_ceiling_ppm": [
                replaced[key][1] if key in replaced else math.nan for key in keys
            ],
        },
        index=kept.index,
    ).reset_index(drop=True)

    pairs = qc_controls.duplicate_rpd(
        _pairs(results, primary),
        good_pct=spec.duplicate_good_pct,
        investigate_pct=spec.duplicate_investigate_pct,
    )
    set_aside = pd.DataFrame(
        aside, columns=["laboratory_id", "sample_id", "job", "element", "reason"]
    )
    samples = (
        results[results.kind.eq(_ROUTINE) & located][
            ["sample_id", "laboratory_id", "job", "easting", "northing"]
        ]
        .drop_duplicates()
        .reset_index(drop=True)
    )
    tables = {
        "Samples": samples,
        "QC_Controls": assessment,
        "QC_Batches": batches,
        "QC_Materials": _materials(primary, certified),
        "QC_Duplicates": pairs,
        "Set_Aside": set_aside,
    }
    facts = {
        "kind": "laboratory assay",
        "population": population.id,
        "name": population.name,
        "certificates": [
            source_record(
                path,
                job=certificate.job,
                batch=certificate.batch,
                received=certificate.received,
                reported=certificate.reported,
                laboratory_ids=len(certificate.sample_ids),
            )
            for path, certificate in zip(paths, certificates, strict=True)
        ],
        "register": source_record(
            register_path,
            sheet=population.sample_register.sheet,
            header=population.sample_register.header,
            basis=population.sample_register.basis,
            blank_kind=None if declared.blank_kind is None else declared.blank_kind.value,
            laboratory_id_rewrite=None
            if declared.laboratory_id_rewrite is None
            else {
                **declared.laboratory_id_rewrite.model_dump(),
                "respelled": dict(sorted(respelled.items())),
            },
            duplicate_parent_rule=None
            if declared.duplicate_parent_rule is None
            else declared.duplicate_parent_rule.model_dump(),
            declared_controls=[
                group.model_dump(mode="json") for group in declared.declared_controls
            ],
            interval_corrections={
                key: value.model_dump(mode="json")
                for key, value in declared.interval_corrections.items()
            },
        ),
        "support": "unit composites" if declared.intervals else "samples",
        "certified_values": _certified_facts(spec, certified),
        "judging": {
            "detection_multiple": spec.judging_detection_multiple,
            "basis": spec.judging_basis,
            "blank_detection_multiple": spec.blank_detection_multiple,
            "blank_basis": spec.blank_basis,
        },
        "laboratory_ids": int(register.laboratory_id.nunique()),
        "kinds": {str(k): int(v) for k, v in register.kind.value_counts().items()},
        "routine_located": len(samples),
        "not_returned": sorted(set(register.laboratory_id) - set(results.laboratory_id)),
        "set_aside_samples": sorted(set(set_aside[set_aside.element.eq("")].laboratory_id)),
        "accepted_failures": {
            element: {code: review.model_dump(mode="json") for code, review in materials.items()}
            for element, materials in population.accepted_failures.items()
        },
        "unused_accepted_failures": {
            element: unused
            for element, materials in accepted.items()
            if (unused := sorted(code for code in materials if (element, code) not in met))
        },
        "batches": _batch_facts(batches),
        "controls": _control_facts(assessment),
        "duplicates": _pair_facts(pairs),
        "elements": _element_facts(primary[primary.kind.eq(_ROUTINE)], observations, set_aside),
        "ore_grade_reassays": _reassay_facts(routine),
    }
    return AssayPopulationData(population, observations, pairs, tables, facts)


def replaced_routine(replaced, kept) -> dict[tuple[str, str], tuple[str, float]]:
    """The routine method and ceiling each ore-grade result stands for, by (laboratory id,
    element).

    A sample can have more than one routine result over range for an element: the same method in
    two jobs, or two routine methods. Its ore-grade result still joins one fence. That is the
    replaced method when there is one, or else the replaced method by which the population's kept
    results of that element are most often read (the first by name on a tie). The ceiling is the
    highest that method's replaced results report, since each says only that the value lies above
    its own ceiling.
    """

    counts = kept.groupby(["element", "method"]).size().to_dict()
    choice: dict[tuple[str, str], tuple[str, float]] = {}
    for (laboratory_id, element), part in replaced.groupby(["laboratory_id", "element"]):
        methods = sorted(set(part.method))
        method = max(methods, key=lambda m: (counts.get((element, m), 0), -methods.index(m)))
        ceiling = float(part.loc[part.method.eq(method), "value_ppm"].astype(float).max())
        choice[(laboratory_id, element)] = (method, ceiling)
    return choice


def element_fences(observations: pd.DataFrame, rule: FenceRule = FenceRule()) -> pd.DataFrame:
    """Each element's background fence (``rule``) over a population's routine results, per
    method.

    The fence is :func:`~mining_pipeline.core.geochemistry.geochem.element_thresholds` over the
    results of one element by one method, so two digestions of one element are never pooled
    into one fence. Results below detection enter as their limits where every limit is known
    (otherwise the fence is drawn from the detections, and says so); an over-range result enters
    at its ceiling, a value below its true one. An ore-grade result enters as the routine
    result it replaced, over range at that method's ceiling: the fence describes the routine
    method's results, and that method's own reading of the sample is what places the sample
    against it. ``anomalies`` counts the results :func:`screen_results` finds certainly above
    the fence.
    """

    from mining_pipeline.core.geochemistry.geochem import element_thresholds

    observations = _as_fenced(observations)
    rows = []
    for (element, method), group in observations.groupby(["element", "method"], sort=True):
        found = element_thresholds(group, elements=(str(element),), rule=rule).iloc[0]
        fence = float(found.fence_ppm) if found.fence_ppm is not None else math.nan
        rows.append(
            {
                "element": str(element),
                "method": str(method),
                "results": len(group),
                "detections": int(found.detections),
                "below_detection": int(group.censored.sum()),
                "over_range": int(group.over_limit.sum()),
                "threshold_ppm": fence,
                "reason": str(found.reason or ""),
                "population_method": str(found.population_method),
                "anomalies": int(_screen(group, fence).fillna(False).sum()),
                "max_ppm": found.max_ppm,
            }
        )
    columns = [
        "element", "method", "results", "detections", "below_detection", "over_range",
        "threshold_ppm", "reason", "population_method", "anomalies", "max_ppm",
    ]  # fmt: skip
    return pd.DataFrame(rows, columns=columns).astype({"threshold_ppm": float})


def screen_results(observations: pd.DataFrame, fences: pd.DataFrame) -> pd.Series:
    """Whether each result lies above its element and method's fence: ``True``, ``False`` or
    unknown (``<NA>``).

    A result is unknown where no fence was drawn, where it is below a detection limit that lies
    above the fence, and where it is over range with a ceiling at or below the fence: its bound
    cannot settle which side of the fence its true value lies. An ore-grade result is screened
    as the routine result it replaced (see :func:`element_fences`).
    """

    observations = _as_fenced(observations)
    keyed = fences.set_index(["element", "method"]).threshold_ppm
    fence = pd.Series(
        [
            keyed.get((e, m), math.nan)
            for e, m in zip(observations.element, observations.method, strict=True)
        ],
        index=observations.index,
        dtype=float,
    )
    return _screen(observations, fence)


def _as_fenced(observations: pd.DataFrame) -> pd.DataFrame:
    """The results as their fences see them: an ore-grade result as the routine result it
    replaced, over range at that method's ceiling."""

    if "routine_method" not in observations:
        return observations
    reassayed = observations.routine_method.notna()
    if not reassayed.any():
        return observations
    fenced = observations.copy()
    fenced.loc[reassayed, "method"] = fenced.routine_method[reassayed]
    fenced.loc[reassayed, "value_ppm"] = fenced.routine_ceiling_ppm[reassayed]
    fenced.loc[reassayed, "over_limit"] = True
    fenced.loc[reassayed, "censored"] = False
    return fenced


def _screen(results: pd.DataFrame, fence) -> pd.Series:
    from mining_pipeline.core.geochemistry.verdicts import screen

    return screen(
        results.value_ppm.astype(float),
        pd.Series(fence, index=results.index, dtype=float),
        censored=results.censored.astype(bool),
        limits=results.detection_limit_ppm.astype(float),
        over_range=results.over_limit.astype(bool),
    )


def _respell(
    results: pd.DataFrame, rewrite: IdentifierRewrite
) -> tuple[pd.DataFrame, dict[str, str]]:
    """The results with their ids respelled by ``rewrite``, and each id it changed.

    A respelled id that another result of the same certificate already carries would merge two
    samples into one, so it is refused.
    """

    pattern = re.compile(rewrite.pattern)
    respelled = {}
    for reported in results.laboratory_id.dropna().unique():
        matched = pattern.fullmatch(str(reported))
        if matched is not None:
            spelled = sample_ids.normalise(matched.expand(rewrite.replacement))
            if spelled != reported:
                respelled[str(reported)] = spelled
    if not respelled:
        return results, respelled
    for job, ids in results.groupby("job").laboratory_id:
        held = set(ids) - set(respelled)
        merged = sorted(new for old, new in respelled.items() if old in set(ids) and new in held)
        if merged:
            raise ValueError(
                f"{job}: respelling its ids would merge them with ids it already reports: "
                f"{merged[:5]}"
            )
    return results.assign(laboratory_id=results.laboratory_id.replace(respelled)), respelled


def _text(value) -> str | None:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    text = str(value).strip()
    return text or None


def _aside(laboratory_id, sample_id, job, element, reason) -> dict[str, Any]:
    return {
        "laboratory_id": laboratory_id,
        "sample_id": sample_id,
        "job": job,
        "element": element,
        "reason": reason,
    }


def _register(frame: pd.DataFrame, register: Register, *, epsg: int) -> pd.DataFrame:
    name = register.path.name
    # A material column a role already names was renamed to that role when the table was read.
    named = {}
    for role, column in register.columns.items():
        named.setdefault(column, role)
    material_columns = [named.get(column, column) for column in register.material_columns]
    missing = {
        column
        for column, read in zip(register.material_columns, material_columns, strict=True)
        if read not in frame.columns
    }
    if missing:
        raise ValueError(f"{name}: missing material column(s) {sorted(missing)}")
    # Rows never sent to the laboratory carry no laboratory id and are not this population's.
    laboratory = frame.laboratory_id.map(_text)
    frame = frame[laboratory.notna()].copy()
    frame["laboratory_id"] = laboratory[laboratory.notna()].map(sample_ids.normalise)
    repeated = sorted(set(frame.laboratory_id[frame.laboratory_id.duplicated()]))
    if repeated:
        raise ValueError(f"{name}: laboratory id(s) {repeated[:5]} appear more than once")
    kinds = frame.kind.map(_text)
    undeclared = sorted(set(kinds.dropna()) - set(register.kind_values))
    blank = kinds.isna()
    if undeclared or (blank.any() and register.blank_kind is None):
        raise ValueError(f"{name}: sample kind(s) {undeclared or ['<blank>']} are not declared")
    kind = kinds.map({text: role.value for text, role in register.kind_values.items()})
    if register.blank_kind is not None:
        kind = kind.mask(blank, register.blank_kind.value)
    if "parent_id" in register.columns:
        parent = frame.parent_id.map(_text).map(sample_ids.normalise, na_action="ignore")
    else:
        parent = pd.Series(None, index=frame.index, dtype=object)
    rule = register.duplicate_parent_rule
    if rule is not None:
        pattern = re.compile(rule.pattern)

        def ruled(sample) -> str | None:
            matched = pattern.fullmatch(sample_ids.normalise(str(sample)))
            return sample_ids.normalise(matched.expand(rule.replacement)) if matched else None

        unparented = kind.eq(_DUPLICATE) & parent.isna()
        parent = parent.mask(unparented, frame.sample_id[unparented].map(ruled))
    contradicted = kind.isin(_CONTROLS) & parent.notna()
    if contradicted.any():
        raise ValueError(
            f"{name}: control(s) {sorted(frame.laboratory_id[contradicted])[:5]} name a parent"
        )
    kind = kind.mask(parent.notna(), _DUPLICATE)
    material = pd.Series(None, index=frame.index, dtype=object)
    for column in material_columns:
        material = material.fillna(frame[column].map(_text))
    mapped = {text: code.strip().casefold() for text, code in register.materials.items()}
    material = material.map(lambda text: mapped.get(text, text.casefold()), na_action="ignore")
    sample = frame.sample_id.map(_text)
    if sample.isna().any():
        raise ValueError(
            f"{name}: laboratory id(s) {sorted(frame.laboratory_id[sample.isna()])[:5]} name no sample"
        )
    easting = pd.to_numeric(frame.easting, errors="coerce")
    northing = pd.to_numeric(frame.northing, errors="coerce")
    intervals = _intervals(frame, kind, sample.map(sample_ids.normalise), register)
    if "crs" in register.columns:
        declared = frame.crs.map(_text)
        located = np.isfinite(easting) & np.isfinite(northing)
        wrong = located & declared.notna() & declared.str.upper().ne(f"EPSG:{epsg}")
        if wrong.any():
            raise ValueError(f"{name}: positions declared in {sorted(set(declared[wrong]))}")
    out = pd.DataFrame(
        {
            "laboratory_id": frame.laboratory_id,
            "sample_id": sample.map(sample_ids.normalise),
            "kind": kind,
            "parent_id": parent,
            "material": material,
            "easting": easting.astype(float),
            "northing": northing.astype(float),
            **intervals,
        }
    ).reset_index(drop=True)
    routine = out[out.kind.eq(_ROUTINE)]
    twice = sorted(set(routine.sample_id[routine.sample_id.duplicated()]))
    if twice:
        raise ValueError(f"{name}: sample(s) {twice[:5]} are reported under two laboratory ids")
    declared = pd.DataFrame(
        [
            {
                "laboratory_id": sample_ids.normalise(laboratory_id),
                "sample_id": sample_ids.normalise(laboratory_id),
                "kind": group.kind.value,
                "parent_id": None,
                "material": group.material.strip().casefold(),
                "easting": np.nan,
                "northing": np.nan,
                "unit_id": None,
                "from_m": np.nan,
                "to_m": np.nan,
            }
            for group in register.declared_controls
            for laboratory_id in group.laboratory_ids
        ],
        columns=out.columns,
    )
    listed = sorted(set(declared.laboratory_id) & set(out.laboratory_id))
    if listed:
        raise ValueError(f"{name}: declared control(s) {listed[:5]} are listed by the register")
    return pd.concat([out, declared], ignore_index=True) if len(declared) else out


def _intervals(
    frame: pd.DataFrame, kind: pd.Series, sample: pd.Series, register: Register
) -> dict[str, pd.Series]:
    """Each row's unit, from and to (empty where the register declares no intervals), every
    routine interval checked and corrected as :class:`Register` says."""

    name = register.path.name
    if not register.intervals:
        empty = pd.Series(np.nan, index=frame.index, dtype=float)
        return {"unit_id": pd.Series(None, index=frame.index, dtype=object), "from_m": empty,
                "to_m": empty.copy()}  # fmt: skip
    unit = frame.unit_id.map(_text).map(sample_ids.normalise, na_action="ignore")
    start = pd.to_numeric(frame.from_m, errors="coerce").astype(float)
    end = pd.to_numeric(frame.to_m, errors="coerce").astype(float)
    corrections = {sample_ids.normalise(k): v for k, v in register.interval_corrections.items()}
    routine = kind.eq(_ROUTINE)
    unknown = sorted(set(corrections) - set(sample[routine]))
    if unknown:
        raise ValueError(f"{name}: interval corrections name no routine sample {unknown[:5]}")
    for sample_id, correction in corrections.items():
        at = routine & sample.eq(sample_id)
        start[at], end[at] = correction.from_m, correction.to_m
    problems = []
    for index in frame.index[routine]:
        label = sample[index]
        if unit[index] is None or not (np.isfinite(start[index]) and np.isfinite(end[index])):
            problems.append(f"{label} has no unit, from or to")
        elif end[index] <= start[index]:
            problems.append(f"{label} runs from {start[index]:g} m to {end[index]:g} m")
        elif "length_m" in register.columns and sample_ids.normalise(label) not in corrections:
            length = pd.to_numeric(pd.Series([frame.length_m[index]]), errors="coerce").iloc[0]
            if np.isfinite(length) and abs(end[index] - start[index] - length) > LENGTH_TOLERANCE_M:
                problems.append(
                    f"{label} runs from {start[index]:g} m to {end[index]:g} m but is recorded "
                    f"{length:g} m long"
                )
    if not problems:
        ordered = pd.DataFrame({"unit": unit, "start": start, "end": end, "sample": sample})[
            routine
        ].sort_values(["unit", "start"])
        for unit_id, rows in ordered.groupby("unit", sort=True):
            overlapping = rows.start.to_numpy()[1:] < rows.end.to_numpy()[:-1] - 1e-9
            for later in rows["sample"].to_numpy()[1:][overlapping]:
                problems.append(f"{later} overlaps the interval before it along {unit_id}")
    if problems:
        raise ValueError(
            f"{name}: interval(s) the register writes wrongly (correct them in "
            f"interval_corrections, with the basis): {'; '.join(problems[:8])}"
        )
    return {"unit_id": unit.where(routine), "from_m": start.where(routine),
            "to_m": end.where(routine)}  # fmt: skip


def unit_composites(observations: pd.DataFrame, *, minimum_coverage: float) -> pd.DataFrame:
    """Each unit's results of each element as one length-weighted composite over the length it
    was sampled, placed at the length-weighted mean of its intervals' positions.

    The intervals of one trench lie side by side along one exposure, so they are one result of
    the ground there, not as many independent ones: a population's results are its units.
    ``observations`` are an interval population's kept routine results (``unit_id``, ``from_m``,
    ``to_m``, ``element``, ``method``, ``value_ppm``, ``censored``, ``detection_limit_ppm``,
    ``over_limit``). An ore-grade result stands at its own value under the routine method it
    replaced, which names the composite. The composite is averaged by
    ``hole_analyses.censored_composites`` over one length, from the unit's first sampled metre
    to its last, and is withheld below ``minimum_coverage`` of that length analysed. Where part of
    it lies below detection its value is known only to lie below its upper bound, so it is a
    result below that bound (``censored``, ``detection_limit_ppm``), as a laboratory's ``<x``
    is; where part is over range its value is at least its lower bound (``over_limit``). Its
    ``low_ppm`` and ``high_ppm`` give the range either way (``high_ppm`` empty where a limit is
    unknown or part is over range, since nothing bounds a result above its ceiling)."""

    from mining_pipeline.core.drilling.hole_analyses import censored_composites, composite_range

    columns = [
        "unit_id", "element", "method", "from_m", "to_m", "length_m", "sampled_m", "intervals",
        "samples", "value_ppm", "censored", "detection_limit_ppm", "over_limit", "low_ppm",
        "high_ppm", "censored_share", "coverage", "easting", "northing",
    ]  # fmt: skip
    if observations.empty or observations.unit_id.isna().all():
        return pd.DataFrame(columns=columns)
    frame = observations[observations.unit_id.notna()].assign(
        method=lambda f: f.routine_method.fillna(f.method) if "routine_method" in f else f.method,
    )
    rows = []
    for (unit_id, element, method), block in frame.groupby(
        ["unit_id", "element", "method"], sort=True
    ):
        first, last = float(block.from_m.min()), float(block.to_m.max())
        censored = block.censored.astype(bool)
        analyses = pd.DataFrame(
            {
                # The compositing reads a unit as it reads a drill hole.
                "hole_id": unit_id,
                "element": element,
                "source": method,
                "from_m": block.from_m.to_numpy(float) - first,
                "to_m": block.to_m.to_numpy(float) - first,
                "value": block.value_ppm.where(~censored, 0.0).to_numpy(float),
                "censored": censored.to_numpy(bool),
                "detection_limit": block.detection_limit_ppm.to_numpy(float),
            }
        )
        table = censored_composites(
            analyses, length_m=last - first, minimum_coverage=minimum_coverage,
            columns=("value",),
        )  # fmt: skip
        if table.empty:
            continue
        low, high = composite_range(table)
        share = float(table.censored.iloc[0])
        over = bool(block.over_limit.astype(bool).any())
        weight = (block.to_m - block.from_m).to_numpy(float)
        rows.append(
            {
                "unit_id": unit_id,
                "element": element,
                "method": method,
                "from_m": first,
                "to_m": last,
                "length_m": last - first,
                "sampled_m": float(weight.sum()),
                "intervals": len(block),
                "samples": ";".join(block.sample_id.astype(str)),
                "value_ppm": float(low[0]) if share == 0 or over else math.nan,
                "censored": bool(share > 0 and not over),
                "detection_limit_ppm": float(high[0]) if share > 0 and not over else math.nan,
                "over_limit": over,
                "low_ppm": float(low[0]),
                # A result over range lies somewhere above its ceiling, so no finite upper bound
                # is known for a composite holding one.
                "high_ppm": math.nan if over else float(high[0]),
                "censored_share": share,
                "coverage": float(table.value_coverage.iloc[0]),
                "easting": float(np.average(block.easting.to_numpy(float), weights=weight)),
                "northing": float(np.average(block.northing.to_numpy(float), weights=weight)),
            }
        )
    return pd.DataFrame(rows, columns=columns)


def _assessment(primary: pd.DataFrame, certified, spec: AssaySpec) -> pd.DataFrame:
    columns = [
        "laboratory_id",
        "sample_id",
        "job",
        "kind",
        "material",
        "element",
        "method",
        "raw_value",
        "reported_unit",
        "lower_detection_ppm",
        "value_ppm",
        "censored",
        "over_limit",
        "not_analysed",
    ]
    controls = primary[primary.kind.isin(_CONTROLS)][columns].rename(columns={"material": "code"})
    extra = ["readings", "mean_ppm", "certified_ppm", "bias_pct", "verdict", "criterion"]
    extra += ["contamination_ceiling_ppm", "certified_level_ppm", "judges"]
    if controls.empty:
        return pd.DataFrame(columns=[*controls.columns, *extra])
    # A bounded result keeps the limit or ceiling the certificate states as its value, which
    # is all that settles whether it passes.
    controls["code"] = controls.code.fillna("")
    controls["order"] = range(len(controls))
    parts = []
    references = controls[controls.kind.eq(ControlKind.CRM.value)]
    if len(references):
        parts.append(
            qc_controls.crm_assessment(
                references, certified, bias_limit=qc_controls.LABORATORY_BIAS_LIMIT
            )
        )
    blanks = controls[controls.kind.eq(ControlKind.BLANK.value)]
    if len(blanks):
        parts.append(
            qc_controls.blank_contamination(
                blanks, certified, detection_multiple=spec.blank_detection_multiple
            )
        )
    assessment = pd.concat(parts, ignore_index=True).sort_values("order", kind="stable")
    levels = {
        (value.code.casefold(), value.element): value.value_ppm
        if value.value_ppm is not None
        else value.upper_limit_ppm
        for value in certified
    }
    assessment["certified_level_ppm"] = [
        levels.get((str(code).casefold(), element))
        for code, element in zip(assessment.code, assessment.element, strict=True)
    ]
    level = pd.to_numeric(assessment.certified_level_ppm, errors="coerce")
    limit = pd.to_numeric(assessment.lower_detection_ppm, errors="coerce")
    accurate = (level > spec.judging_detection_multiple * limit).fillna(False).astype(bool)
    reference = assessment.kind.eq(ControlKind.CRM.value)
    assessment["judges"] = np.where(
        reference,
        accurate & assessment.verdict.isin(_JUDGED),
        assessment.verdict.isin(("PASS", "FAIL")),
    ).astype(bool)
    return assessment.drop(columns="order").reset_index(drop=True)


def _reading(row) -> str:
    if row.mean_ppm is not None and not pd.isna(row.mean_ppm):
        return f"{float(row.mean_ppm):.4g} ppm"
    return f"{row.raw_value} {str(row.reported_unit).lower()}"


def _failure_text(row) -> str:
    reading = f"{row.sample_id} ({row.code}) read {_reading(row)}"
    if row.kind == ControlKind.BLANK.value:
        ceiling = float(row.contamination_ceiling_ppm)
        return f"{reading} above its contamination ceiling of {ceiling:.4g} ppm"
    level = float(row.certified_level_ppm)
    if row.certified_ppm is not None and not pd.isna(row.certified_ppm):
        if str(row.criterion).startswith(qc_controls.TWO_OF_TWO_RULE):
            return (
                f"{reading} against {level:.4g} ppm certified, the second successive reading "
                f"of the material beyond its 2SD window on one side ({qc_controls.TWO_OF_TWO_RULE})"
            )
        return f"{reading} against {level:.4g} ppm certified, beyond its 3SD window"
    return f"{reading} against a certified bound of {level:.4g} ppm"


def _unjudged(group: pd.DataFrame, multiple: float) -> str:
    if group.empty:
        return "the batch holds no control"
    reasons = []
    counts = {
        "NOT_CERTIFIED": "of a material with no certified value",
        "UNASSESSABLE": "below detection, over range or not analysed",
    }
    for verdict, text in counts.items():
        count = int(group.verdict.eq(verdict).sum())
        if count:
            reasons.append(f"{count} control reading(s) {text}")
    shallow = int((group.verdict.isin(_JUDGED) & ~group.judges.astype(bool)).sum())
    if shallow:
        reasons.append(
            f"{shallow} reading(s) of controls certified at no more than {multiple:g} times "
            "the detection limit"
        )
    return "no control judges it: " + "; ".join(reasons)


def _batches(
    primary, assessment, accepted: dict[str, dict[str, AcceptedFailure]], multiple: float
) -> tuple[pd.DataFrame, set[tuple[str, str]]]:
    """Each batch's status for every element and method its routine samples were analysed by.

    A control judges only results of its own method: another method's digestion and
    measurement can fail where this one passes. Also returns the accepted (element, material)
    failures that some batch met.
    """

    routine = primary[primary.kind.eq(_ROUTINE) & ~primary.not_analysed]
    keys = routine[["job", "element", "method"]].drop_duplicates()
    rows = []
    met: set[tuple[str, str]] = set()
    for job, element, method in keys.itertuples(index=False):
        group = assessment[
            assessment.job.eq(job) & assessment.element.eq(element) & assessment.method.eq(method)
        ]
        judging = group[group.judges.astype(bool)]
        failures = judging[judging.verdict.eq("FAIL")]
        basis = None
        if len(failures):
            reviews = accepted.get(element, {})
            outside: list[str] = []
            bases: dict[str, str] = {}
            # Only a failure the acceptance reviewed is excused: another material, job, method
            # or a reading outside the reviewed range still fails the batch.
            for row in failures.itertuples():
                code = str(row.code).casefold()
                review = reviews.get(code)
                if review is None:
                    outside.append(_failure_text(row))
                    continue
                met.add((element, code))
                reading = _number(row.mean_ppm)
                why = review.excuses(
                    str(job), str(method), math.nan if reading is None else reading
                )
                if why is None:
                    bases[code] = review.basis
                else:
                    outside.append(f"{_failure_text(row)}, accepted for {row.code} but {why}")
            if outside:
                status, reason = "failed", "; ".join(outside)
            else:
                status = FAILURE_ACCEPTED
                basis = "; ".join(bases[code] for code in sorted(bases))
                reason = "; ".join(_failure_text(row) for row in failures.itertuples())
        elif len(judging):
            status = "passed"
            accuracy = int(judging.kind.eq(ControlKind.CRM.value).sum())
            clean = len(judging) - accuracy
            parts = []
            if accuracy:
                parts.append(f"{accuracy} reference reading(s) within their 3SD windows")
            if clean:
                parts.append(f"{clean} blank reading(s) within their contamination ceilings")
            if not accuracy:
                parts.append("no reference material judges its accuracy")
            reason = "; ".join(parts)
        else:
            status, reason = "not judged", _unjudged(group, multiple)
        rows.append(
            {
                "job": job,
                "element": element,
                "method": method,
                "status": status,
                "judging_readings": len(judging),
                "failures": len(failures),
                "reason": reason,
                "accepted_basis": basis,
            }
        )
    columns = ["job", "element", "method", "status", "judging_readings", "failures", "reason"]
    return pd.DataFrame(rows, columns=[*columns, "accepted_basis"]), met


def _pairs(results: pd.DataFrame, primary: pd.DataFrame) -> pd.DataFrame:
    """Field duplicates against their parent's result, and laboratory replicates against theirs.

    A duplicate is compared with its parent's result only by the method that result was read
    by; a reading of the duplicate by another method would compare two digestions or
    measurements, not two samples.
    """

    measured = primary.set_index(["laboratory_id", "element", "method"]).measured_ppm
    chosen = primary[primary.kind.eq(_ROUTINE) & primary.selection_status.eq("selected")]
    parents = chosen.set_index(["sample_id", "element"])
    rows = []
    duplicates = primary[primary.kind.eq(_DUPLICATE) & primary.parent_id.notna()]
    for row in duplicates.itertuples():
        parent = (row.parent_id, row.element)
        if parent in parents.index and parents.method[parent] != row.method:
            continue
        rows.append(
            {
                "comparison_kind": "field_duplicate",
                "job": row.job,
                "element": row.element,
                "method": row.method,
                "original_id": row.parent_id,
                "duplicate_id": row.sample_id,
                "original_ppm": parents.measured_ppm.get(parent, np.nan),
                "duplicate_ppm": row.measured_ppm,
            }
        )
    # A screen fire assay's fraction assays are parts of the sample, not repeats of its result.
    fraction = (
        results.screen_fraction.fillna("").astype(str)
        if "screen_fraction" in results
        else pd.Series("", index=results.index)
    )
    replicates = results[
        results.element.notna()
        & results.analyte.ne(results.element)
        & ~results.not_analysed
        & fraction.eq("")
    ]
    for row in replicates.itertuples():
        bounded = bool(row.censored) or bool(row.over_limit)
        rows.append(
            {
                "comparison_kind": "laboratory_replicate",
                "job": row.job,
                "element": row.element,
                "method": row.method,
                "original_id": row.sample_id,
                "duplicate_id": f"{row.sample_id} {row.analyte}",
                "original_ppm": measured.get((row.laboratory_id, row.element, row.method), np.nan),
                "duplicate_ppm": np.nan if bounded else row.value_ppm,
            }
        )
    columns = ["comparison_kind", "job", "element", "method", "original_id", "duplicate_id"]
    return pd.DataFrame(rows, columns=[*columns, "original_ppm", "duplicate_ppm"])


def _materials(primary: pd.DataFrame, certified) -> pd.DataFrame:
    """Each control material's repeatability per element and method, with its certified level."""

    levels = {(value.code, value.element): value for value in certified}
    rows = []
    controls = primary[primary.kind.isin(_CONTROLS)]
    for (kind, code, element, method), group in controls.groupby(
        ["kind", controls.material.fillna(""), "element", "method"], sort=True
    ):
        values = group.measured_ppm.dropna().astype(float)
        mean = float(values.mean()) if len(values) else math.nan
        sd = float(values.std(ddof=1)) if len(values) > 1 else math.nan
        record = levels.get((code, element))
        certified_ppm = record.value_ppm if record is not None else None
        rows.append(
            {
                "kind": kind,
                "material": code,
                "element": element,
                "method": method,
                "readings": len(group),
                "measured": len(values),
                "mean_ppm": mean,
                "sd_ppm": sd,
                "rsd_pct": sd / mean * 100.0 if mean > 0 else math.nan,
                "certified_ppm": certified_ppm,
                "recovery_pct": mean / certified_ppm * 100.0
                if certified_ppm and math.isfinite(mean)
                else math.nan,
            }
        )
    columns = ["kind", "material", "element", "method", "readings", "measured", "mean_ppm"]
    columns += ["sd_ppm", "rsd_pct", "certified_ppm", "recovery_pct"]
    return pd.DataFrame(rows, columns=columns)


def _number(value) -> float | None:
    return None if value is None or pd.isna(value) else float(value)


def _certified_facts(spec: AssaySpec, certified) -> dict[str, Any]:
    if not spec.certified_values:
        return {"declared": False, "note": "no certified values are declared"}
    certificates: dict[str, set[str]] = {}
    for value in certified:
        certificates.setdefault(value.code, set()).add(value.certificate or "")
    return {
        "declared": True,
        "tables": [
            {"path": str(spec.resolve(table.path)), "sheet": table.sheet}
            for table in spec.certified_values
        ],
        "materials": {code: sorted(names) for code, names in sorted(certificates.items())},
        "basis": spec.certified_values_basis,
    }


def _batch_facts(batches: pd.DataFrame) -> dict[str, Any]:
    counts = {str(k): int(v) for k, v in batches.status.value_counts().items()}
    listed = batches[batches.status.isin(["failed", FAILURE_ACCEPTED])]
    return {
        "status_counts": counts,
        "failures": [
            {
                "job": row.job,
                "element": row.element,
                "method": row.method,
                "status": row.status,
                "reason": row.reason,
                "accepted_basis": row.accepted_basis
                if isinstance(row.accepted_basis, str)
                else None,
            }
            for row in listed.itertuples()
        ],
    }


def _control_facts(assessment: pd.DataFrame) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for code, group in assessment.groupby("code", sort=True):
        insertions = group.drop_duplicates("laboratory_id")
        out[str(code) or "<unnamed>"] = {
            "kind": "; ".join(sorted(set(group.kind.astype(str)))),
            "insertions": len(insertions),
            "jobs": sorted(set(group.job.astype(str))),
            "verdicts": {str(k): int(v) for k, v in group.verdict.value_counts().items()},
            "judging_failures": sorted(
                set(group.element[group.judges.astype(bool) & group.verdict.eq("FAIL")])
            ),
        }
    return out


def _reassay_facts(routine: pd.DataFrame) -> list[dict[str, Any]]:
    """Each routine result taken from an ore-grade re-assay, beside the bound it replaced."""

    superseded = routine[routine.selection_status.eq("over_range_reassayed")]
    taken: dict[Any, Any] = {
        (row.sample_id, row.element): row
        for row in routine[routine.selection_status.eq("selected")].itertuples()
    }
    facts = []
    for (sample, element), group in superseded.groupby(["sample_id", "element"], sort=True):
        row = taken[(sample, element)]
        facts.append(
            {
                "sample_id": sample,
                "element": element,
                "method": row.method,
                "job": row.job,
                "value_ppm": _number(row.value_ppm),
                "over_limit": bool(row.over_limit),
                "replaces": [
                    {"method": r.method, "job": r.job, "raw_value": str(r.raw_value)}
                    for r in group.itertuples()
                ],
            }
        )
    return facts


def _pair_facts(pairs: pd.DataFrame) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for kind, group in pairs.groupby("comparison_kind", sort=True):
        assessable = group[group.rpd_pct.notna()]
        out[str(kind)] = {
            "pairs": len(group),
            "assessable": len(assessable),
            "median_rpd_pct": _number(assessable.rpd_pct.median()) if len(assessable) else None,
            "verdicts": {str(k): int(v) for k, v in group.verdict.value_counts().items()},
        }
    return out


def _element_facts(routine, observations, set_aside) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for element, rows in routine.groupby("element", sort=True):
        analysed = rows[~rows.not_analysed]
        detected = int((~analysed.censored & ~analysed.over_limit).sum())
        limits = sorted({float(v) for v in rows.lower_detection_ppm.dropna()})
        ceilings = sorted({float(v) for v in rows.upper_detection_ppm.dropna()})
        out[str(element)] = {
            "method": "; ".join(sorted(set(rows.method.astype(str)))),
            "reported_unit": "; ".join(sorted(set(rows.reported_unit.astype(str)))),
            "lower_detection_ppm": limits[0] if len(limits) == 1 else limits,
            "upper_detection_ppm": ceilings[0] if len(ceilings) == 1 else ceilings,
            "routine_results": len(rows),
            "analysed": len(analysed),
            "detected": detected,
            "below_detection": int(analysed.censored.sum()),
            "over_range": int(analysed.over_limit.sum()),
            "detected_share": round(detected / len(analysed), 4) if len(analysed) else None,
            "kept": int(observations.element.eq(element).sum()),
            "set_aside": int(set_aside.element.eq(element).sum()),
        }
    return out
