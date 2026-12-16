"""``interpretation.deposit-hypotheses``: every deposit model a licence finds plausible, weighed
against all the evidence its finished runs hold, per detail area and per 3-D body.

The workflow only orchestrates. The licence's hypotheses are compiled against the general
catalogue by ``core.interpretation.deposit_models``; the runs are put in a common form by
``deposit_sources`` (the magnetic and joint 3-D IP models through the body inventory's lattice,
the 2.5-D lines, the judged surface samples, the mineral-systems rasters, the classed maps); the
evidence and the posterior come from ``deposit_evidence`` and ``deposit_hypotheses``; and the
outputs are written by ``products.deposit_hypotheses``. Nothing is re-inverted.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.core.datasets.run_folders import run_identity
from mining_pipeline.core.geology import geology_maps
from mining_pipeline.core.interpretation.deposit_sources import RockUnits
from mining_pipeline.core.interpretation.detection_capability import NegativeSupport
from mining_pipeline.core.interpretation.evidence_contract import dependence
from mining_pipeline.core.interpretation.evidence_inputs import (
    AREA,
    BODY,
    EvidenceInputs,
    Ownership,
    ReadingRule,
    Target,
    standard_setting,
)
from mining_pipeline.core.interpretation.inventory_volumes import BodySupport
from mining_pipeline.core.processing_standard import read_specification
from mining_pipeline.products import sheet_package

__all__ = [
    "AssembledEvidence",
    "DepositHypothesesSpec",
    "EvidenceSettings",
    "EvidenceSpec",
    "SurfaceSamples",
    "assemble_evidence",
    "body_vertical_reference",
    "execute",
    "missing_reasons",
    "read_ip",
    "read_magnetics",
    "read_samples",
    "source_paths",
]


class MagneticChoice(BaseModel):
    """Which of each magnetic scope's models the evidence and the bodies come from."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    models: tuple[Literal["SCALAR", "MVI"], ...] = Field(default=("SCALAR",), min_length=1)
    basis: str = Field(min_length=1)


class PopulationChoice(BaseModel):
    """The surface populations read (``assay/<id>`` or ``pxrf/<id>``) and their roles.

    ``soils`` are the primary evidence, each result against its population's fence; every
    population not named a rock chip is a soil where they are omitted. ``rock_chips`` are read
    only at their own population's higher percentiles, as a family of lower weight. A population
    in neither list is not read.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    soils: tuple[str, ...] | None = None
    rock_chips: tuple[str, ...] = ()
    basis: str = Field(min_length=1)

    @model_validator(mode="after")
    def _one_role(self):
        shared = sorted(set(self.soils or ()) & set(self.rock_chips))
        if shared:
            raise ValueError(f"a population is a soil or a rock chip, not both: {shared}")
        return self


def _standard(name: str) -> Any:
    return Field(default_factory=partial(standard_setting, name))


class EvidenceSettings(BaseModel):
    """How the deposit evidence is read where the method before the external review of
    10 December 2026 and the audit of 13 December 2026, and their changes, differ. Each change
    is a scientific-method change: the processing standard gives each setting's value and basis,
    and a run that sets one otherwise names it under ``standard_exceptions`` with its reason. The
    owner's decision of 15 December 2026 switched on all of them but ``accepted_failures_set_aside``,
    ``exact_coverage``, ``geology_support_weight`` and ``suite_group``. Every field's default is
    the standard's value (:func:`_standard`). The deposit hypotheses and the deposit maps take the
    same settings, and each run records them in its facts (``evidence_settings``).

    - ``ownership`` (fixes 6 and 8): how a place two models of the same readings interpret is
      read (``evidence_inputs.Ownership``): by every model that interprets it (``off``), or by
      one, given by the provisional rule or by its reverse (``provisional``, ``reversed``).
    - ``ground_weighting`` (fix 6): every model cell counted by its physical size, the models
      pooled by the share of a target's plan each sees, and a magnetic run's levels taken by
      volume (``evidence_inputs.ReadingRule``).
    - ``ip_partial_coverage``: the IP counts as the share of a target's plan its fits see,
      however small, where otherwise it is not observed below the catalogue's
      ``minimum_coverage``.
    - ``resistivity_without_chargeability`` (fix 5's extension): a joint 3-D model's
      resistivity is read wherever its own DC fit and DC depth of investigation admit it
      (``ip.model_support.resistivity_model_support``), even where every chargeability fit of
      the model is withheld; otherwise it is read only with a chargeability fit of its model.
    - ``resistivity_sensitivity_floor`` (fix 5's condition): a joint model's resistivity, and
      the split of its chargeable ground, are read only above its DC fit's own sensitivity floor
      (``deposit_sources.resistivity_keep``).
    - ``acquisition_group`` (fix 5's condition): the IP and the resistivity read from one
      acquisition count as one dependency group (``evidence_contract.ACQUISITION``).
    - ``morphology_group`` (fix 7): a body's shape, size and depth count as one dependency group
      (``evidence_contract.MORPHOLOGY``).

    The audit of 13 December 2026 added more:

    - ``rock_identified_tails`` (CHEM-02): each rock-chip percentile drawn only where its
      population's results identify it, each level's share taken over the chips known at that
      level, against the share of the chips' own populations at or above it, ties included
      (``deposit_sources.judged_rocks``, ``deposit_evidence.rock_suite_levels``).
    - ``pxrf_explained_weight`` (CHEM-04): a pXRF result counts as its element's r2 of a
      laboratory result rather than the chance its correlation reaches the gate's
      (``pxrf_accuracy.element_weight``).
    - ``accepted_failures_set_aside`` (CHEM-08): a laboratory result that rests on a batch whose
      failed control was accepted is set aside from the evidence; otherwise it counts, and the
      levels and each target's record say how many such results there are.
    - ``exact_coverage`` (HYP-11): the share of a target's plan the model cells see is measured
      as an area (``geophysical_levels.exact_coverage``), not sampled on a lattice of half the
      coverage distance that a thin target can fall between.
    - ``geology_support_weight`` (HYP-06): the host rock counts as the share of a target's plan
      the governing map draws as classed rock, and the intrusion proximity as the share it
      draws at all (``deposit_evidence.geology_levels``), rather than as one observation however
      little of the plan is drawn.
    - ``suite_group`` (HYP-08): the suites of the soils and of the rock chips are counted by their
      elements, so models whose suites hold the same elements split one share of the group
      rather than each taking one (``evidence_contract.group_shares``).

    The owner's decision of 15 December 2026 added one numerical-method change, off by default
    in the same way:

    - ``body_support`` (GEO-07): how the body inventory's lattice cells stand on a 3-D model's
      support, the ground below the surface and above its depth core's base
      (``body_inventory.SUPPORTS``): each by its model cell's centre (``model_cell``, the
      method of record), by its own centre (``cell_centre``), or by any part of it, counting in
      a body's volume by that part (``cell_fraction``). It moves the bodies and the cells the
      3-D models' evidence reads.

    Its review of 16 December 2026 added one more scientific-method change, off by default:

    - ``negative_support`` (HYP-04): a magnetic or IP level that rests on a missing response
      (absent, not_chargeable; and what lies under a target read adjacent or adjacent_chargeable)
      is kept only where a detection test shows the target would have been seen
      (``detection_capability.censored``), as ``detection``; ``value``, the method of record,
      scores it as read.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    ownership: Ownership = _standard("ownership")
    ground_weighting: bool = _standard("ground_weighting")
    ip_partial_coverage: bool = _standard("ip_partial_coverage")
    resistivity_without_chargeability: bool = _standard("resistivity_without_chargeability")
    resistivity_sensitivity_floor: bool = _standard("resistivity_sensitivity_floor")
    acquisition_group: bool = _standard("acquisition_group")
    morphology_group: bool = _standard("morphology_group")
    rock_identified_tails: bool = _standard("rock_identified_tails")
    pxrf_explained_weight: bool = _standard("pxrf_explained_weight")
    accepted_failures_set_aside: bool = _standard("accepted_failures_set_aside")
    exact_coverage: bool = _standard("exact_coverage")
    geology_support_weight: bool = _standard("geology_support_weight")
    suite_group: bool = _standard("suite_group")
    body_support: BodySupport = _standard("body_support")
    negative_support: NegativeSupport = _standard("negative_support")

    def reading_rule(self) -> ReadingRule:
        """How the readers count cells and rock chips under these settings."""

        return ReadingRule(
            ground_weighting=self.ground_weighting,
            ip_partial_coverage=self.ip_partial_coverage,
            resistivity_sensitivity_floor=self.resistivity_sensitivity_floor,
            rock_identified_tails=self.rock_identified_tails,
            geology_support_weight=self.geology_support_weight,
            exact_coverage=self.exact_coverage,
            negative_support=self.negative_support,
        )

    def dependence(self) -> frozenset[str]:
        """The dependency groups the scoring applies beyond the method of record
        (``CompiledHypotheses.dependence``, ``evidence_contract.dependence``)."""

        return dependence(self.evidence_settings())

    def evidence_settings(self) -> dict[str, Any]:
        """The settings as a run records them in its facts."""

        return {name: getattr(self, name) for name in EvidenceSettings.model_fields}


class EvidenceSpec(EvidenceSettings):
    """What the deposit hypotheses and the deposit maps both read, which each specification
    holds alike, so that a cell of a map is scored on the evidence an area or a body is
    (:func:`assemble_evidence`): the licence's hypotheses, its boundary (``boundary``, and
    ``boundary_layer`` naming its polygon layer where the file holds several; the file's first
    layer, reprojected to ``epsg``, where omitted), the detail areas, the maps and the table
    classing their units, which magnetic models and surface populations are read, and
    ``archive_root`` and ``provenance``, which say where the files behind the outputs lie, as
    for a package (``sheet_package.PresentationSpec``). The settings of
    :class:`EvidenceSettings` say how the evidence is read."""

    project: str = Field(min_length=1)
    epsg: int
    hypotheses: str = Field(min_length=1)
    boundary: str | None = None
    boundary_layer: str | None = None
    detail_areas: tuple[sheet_package.AreaOutline, ...] = ()
    geology: tuple[geology_maps.GeologyMap, ...] = ()
    rock_units: RockUnits | None = None
    magnetics: MagneticChoice | None = None
    geochemistry: PopulationChoice | None = None
    archive_root: str | None = None
    provenance: tuple[sheet_package.ProvenanceRegister, ...] = ()
    #: The processing standard's values this licence changes, each with its reason.
    standard_exceptions: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _maps_are_classed(self):
        if self.geology and self.rock_units is None:
            raise ValueError("declared geological maps need the rock_units table to class them")
        geology_maps.check_areas(self.geology, [area.name for area in self.detail_areas])
        return self


class DepositHypothesesSpec(EvidenceSpec):
    """The native specification: what :class:`EvidenceSpec` reads, with at least one detail
    area. ``boundary`` is the licence outline over which barren ground's map rows are taken
    (``deposit_evidence.barren_from_map``); where it is omitted they are taken over all the
    ground the maps draw."""

    detail_areas: tuple[sheet_package.AreaOutline, ...] = Field(min_length=1)


def source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """Every file the specification names: the licence's hypotheses and the catalogue and
    mineral-systems library behind them, the detail areas, the maps and the governance records."""

    from mining_pipeline.engine.workflows import package_layers

    found = package_layers.source_paths(spec, base)
    found += [beside(item["path"], base) for item in spec.get("detail_areas", [])]
    if spec.get("boundary"):
        found.append(beside(spec["boundary"], base))
    hypotheses = beside(spec["hypotheses"], base)
    found.append(hypotheses)
    if hypotheses.is_file():
        catalogue = beside(
            json.loads(hypotheses.read_text("utf-8"))["catalogue"], hypotheses.parent
        )
        found.append(catalogue)
        if catalogue.is_file():
            library = json.loads(catalogue.read_text("utf-8"))["mineral_systems"]
            found.append(beside(library, catalogue.parent))
    return [path for path in dict.fromkeys(found) if path.exists()]


def _withheld(label: str, support, notes: list[str]) -> bool:
    """Whether a model is left out of the evidence: one its own run judged diagnostic only (a fit
    short of its target, or no usable depth of investigation) is drawn for diagnosis, not for
    decisions, and a ranking of deposit models is a decision."""

    if support.eligible:
        return False
    notes.append(f"{label} gave no evidence: diagnostic only ({support.decision_basis})")
    return True


def read_magnetics(
    runs: Sequence[Path],
    tags: Sequence[str],
    notes: list[str],
    *,
    settings: EvidenceSettings | None = None,
    variants: bool = False,
):
    """The declared magnetic models of ``runs`` (``tags``: SCALAR, MVI) on the body inventory's
    lattice, their base bodies and a record of each model read or withheld. With ``variants``
    each body is drawn with its variants too, whose cells the deposit-hypotheses package records
    (``body_inventory.variant_cell_frame``); the evidence reads the base bodies alone either way.

    Each model names the survey files its scope was inverted from, as its run's campaign
    manifest records them (``deposit_sources.magnetic_readings``), and where two models of one
    survey interpret the same place it is owned by one where ``settings.ownership`` names a rule
    (``evidence_ownership.one_per_place``); each model's record counts the places another owns,
    by owner and by the key of the rule that gave them."""

    settings = settings or EvidenceSettings()

    from mining_pipeline.core.interpretation import body_inventory as inventory
    from mining_pipeline.core.interpretation import inventory_volumes
    from mining_pipeline.core.interpretation.deposit_sources import (
        lattice_cells,
        magnetic_readings,
    )
    from mining_pipeline.core.interpretation.target_table import block_models
    from mining_pipeline.core.terrain.global_dem import known_vertical_datum
    from mining_pipeline.products.magnetics_run import MANIFEST_SUFFIX

    cells, bodies, facts = [], [], []
    for run in runs:
        run = Path(run)
        run_id = run_identity(run)
        scopes = block_models(run)
        if not scopes:
            notes.append(f"{run_id} holds no inverted magnetic scope; it gave no evidence")
        manifests = sorted(run.glob(f"*{MANIFEST_SUFFIX}"))
        manifest = json.loads(manifests[0].read_text("utf-8")) if len(manifests) == 1 else {}
        for scope, paths, metadata in scopes:
            readings = magnetic_readings(manifest, scope)
            for model in inventory_volumes.magnetic_models(scope, paths, metadata):
                if model.tag not in tags:
                    continue
                label = f"{run_id}:{model.key}"
                withheld = _withheld(label, model.support, notes)
                # The evidence reads the base bodies and the interpretable mask, no variant.
                result = (
                    None
                    if withheld
                    else inventory.volume_inventory(
                        model, variants=variants, support=settings.body_support
                    )
                )
                if result is not None:
                    cells.append(lattice_cells(model, result, label, readings=readings)[1])
                    bodies += [(label, run_id, body) for body in result.bodies]
                facts.append(
                    {
                        "run": run_id,
                        "model": model.key,
                        "source": label,
                        "path": str(model.path),
                        "bodies": len(result.bodies) if result is not None else 0,
                        "read": not withheld,
                        "vertical_datum": known_vertical_datum(metadata.get("vertical_datum")),
                        "survey_files": len(readings),
                        **model.support.fields(),
                    }
                )
    return _one_per_place(cells, facts, settings.ownership), bodies, facts


def missing_reasons(
    magnetic_runs: Sequence[Path], ip_volume_runs: Sequence[Path], ip_runs: Sequence[Path]
) -> dict[str, str]:
    """Why each kind of evidence no model was read for is absent (``EvidenceInputs.missing``):
    no run was supplied, or every model of the runs supplied was withheld or held none, which
    the notes give model by model."""

    unread = "no {} of the runs supplied could be read (the notes say why)"
    return {
        "magnetic": unread.format("magnetic model")
        if magnetic_runs
        else "no magnetic run was supplied",
        "ip": unread.format("IP model") if ip_volume_runs or ip_runs else "no IP run was supplied",
        "resistivity": unread.format("joint 3-D model's resistivity")
        if ip_volume_runs
        else "no joint 3-D IP run was supplied",
        "geochemistry": "no soil population was read",
        "rock_geochemistry": "no rock-chip population was read",
        "mineral_system": "no mineral-systems run was supplied",
        "geology": "no geological map was declared",
    }


def _one_per_place(cells: list, facts: list[dict[str, Any]], ownership: Ownership) -> list:
    """``cells`` with each place several models of the same readings interpret owned by one
    (``evidence_ownership.one_per_place``, by the rule ``ownership`` names), each model's record
    (``facts``, by its ``source``) counting the interpreted places another model owns, by owner
    and by the key of the rule that gave them (``Cells.owned_by``)."""

    import numpy as np

    from mining_pipeline.core.interpretation.evidence_ownership import one_per_place

    cells = one_per_place(cells, ownership)
    records = {item.get("source"): item for item in facts}
    for item in cells:
        record = records.get(item.source)
        if item.owner is None or record is None:
            continue
        record["places_owned_by"] = item.owned_by(item.supported & np.isfinite(item.value))
    return cells


def read_ip(
    volume_runs: Sequence[Path],
    line_runs: Sequence[Path],
    epsg: int,
    notes: list[str],
    *,
    settings: EvidenceSettings | None = None,
    variants: bool = False,
):
    """Each chargeability fit of the joint 3-D runs on the inventory's lattice and each 2.5-D
    line's cells, each joint model's resistivity as a layer of its own, the 3-D models' bodies
    and a record of each model read or withheld; with ``variants`` each body drawn with its
    variants too (:func:`read_magnetics`).

    The resistivity is read once per joint model, whatever its chargeability fits. It is read
    with a chargeability fit of its model, or, with ``settings.resistivity_without_chargeability``,
    wherever its own fit and DC depth of investigation admit it
    (``ip.model_support.resistivity_model_support``), even where every fit is withheld; with
    ``settings.resistivity_sensitivity_floor`` only above its DC fit's sensitivity floor. Where
    a joint 3-D model and a 2.5-D section of one of its lines interpret the same place, it is
    owned by one where ``settings.ownership`` names a rule (``evidence_ownership.one_per_place``),
    as are places two joint models of the same lines share."""

    settings = settings or EvidenceSettings()

    from mining_pipeline.core.interpretation import body_inventory as inventory
    from mining_pipeline.core.interpretation import inventory_volumes
    from mining_pipeline.core.interpretation.deposit_sources import (
        ip_volume_cells,
        line_set_aside,
        resistivity_cells,
        section_cells,
        shell_levels,
    )
    from mining_pipeline.core.ip.contracts import chargeability_views
    from mining_pipeline.core.ip.model_support import resistivity_model_support
    from mining_pipeline.core.ip.package import read_runs
    from mining_pipeline.core.model_support import ModelSupport
    from mining_pipeline.core.terrain.global_dem import known_vertical_datum

    floor = settings.resistivity_sensitivity_floor
    cells, resistivity, bodies, facts = [], [], [], []
    for run in volume_runs:
        run = Path(run)
        run_id = run_identity(run)
        scope = run / "inversion" / "IP_3D"
        metadata = json.loads((scope / "IP_3D_Inversion_Metadata_v01.json").read_text("utf-8"))
        models = inventory_volumes.ip_volume_models(
            scope / "IP_3D_Chargeability_Model_v01.vtu", metadata
        )
        if not models:
            notes.append(f"{run_id}'s joint 3-D model holds no chargeability; it gave no evidence")
            continue
        # Each chargeability fit is read as a model of its own, by its own threshold.
        fits_read = False
        for model, view in zip(models, chargeability_views(metadata), strict=True):
            label = f"{run_id}:{model.key}"
            withheld = _withheld(label, model.support, notes)
            # As for the magnetic models: the evidence reads the base bodies and the mask alone.
            result = (
                None
                if withheld
                else inventory.volume_inventory(
                    model, variants=variants, support=settings.body_support
                )
            )
            if result is not None:
                cells.append(
                    ip_volume_cells(
                        model,
                        result,
                        view,
                        label,
                        record=metadata,
                        sensitivity_floor=floor,
                        support=settings.body_support,
                    )
                )
                bodies += [(label, run_id, body) for body in result.bodies]
                fits_read = True
            facts.append(
                {
                    "run": run_id,
                    "model": model.scope,
                    "source": label,
                    "bodies": len(result.bodies) if result is not None else 0,
                    "read": not withheld,
                    "vertical_datum": known_vertical_datum(metadata.get("vertical_datum")),
                    **model.support.fields(),
                }
            )
        shells = shell_levels(scope)
        label = f"{run_id}:{scope.name}:resistivity"
        support = resistivity_model_support(metadata)
        if settings.resistivity_without_chargeability:
            admitted = not _withheld(label, support, notes)
        else:
            # The method of record: the model's resistivity is admitted with its chargeability
            # fits, so where every fit is withheld, so is the resistivity.
            admitted = fits_read
        layer = (
            resistivity_cells(
                models[0],
                metadata,
                shells,
                label,
                sensitivity_floor=floor,
                support=settings.body_support,
            )
            if admitted
            else None
        )
        if layer is None and admitted:
            notes.append(f"{label}: the model holds no resistivity; it gave no evidence")
        if layer is not None:
            resistivity.append(layer)
            if "conductor_ms_m" not in shells:
                notes.append(f"{run_id} drew no conductor shell: its resistivity gives no "
                             "evidence")  # fmt: skip
            elif "resistor_ohm_m" not in shells:
                notes.append(f"{run_id} drew no resistor shell: ground outside its conductors "
                             "is scored as resistive or neutral")  # fmt: skip
        facts.append(
            {
                "run": run_id,
                "model": "resistivity",
                "source": label,
                "shells": shells,
                "read": layer is not None,
                **(support.fields() if settings.resistivity_without_chargeability else {}),
            }
        )
    lines = read_runs([Path(run) for run in line_runs], epsg) if line_runs else []
    for line in lines:
        label = f"{line.run_id}:{line.line_id}"
        support = ModelSupport.from_fields(line.metadata.get("model_support") or {})
        withheld = _withheld(label, support, notes)
        if not withheld:
            cells.append(section_cells(line, label))
        facts.append(
            {
                "run": line.run_id,
                "line": line.line_id,
                "source": label,
                "threshold": line.chargeable_mv_v,
                "read": not withheld,
                "vertical_datum": known_vertical_datum(line.metadata.get("vertical_datum")),
                "ip_cells_set_aside": line_set_aside(line).counts(line.admitted("ip")),
                **support.fields(),
            }
        )
    return (
        _one_per_place(cells, facts, settings.ownership),
        _one_per_place(resistivity, facts, settings.ownership),
        bodies,
        facts,
    )


@dataclass(frozen=True)
class SurfaceSamples:
    """The surface samples as the evidence reads them: the judged soils and rock chips (``None``
    where no population of the role is read), what was read of each population, the levels
    each population's elements were judged at (``deposit_sources.judged_levels``) and, per
    family, why an element is judged nowhere (``EvidenceInputs.unjudged``)."""

    soils: Any
    rocks: Any
    populations: list[dict[str, Any]]
    levels: Any
    unjudged: dict[str, dict[str, str]]


def read_samples(
    assay_runs,
    pxrf_runs,
    choice: PopulationChoice | None,
    cuts,
    notes: list[str],
    *,
    settings: EvidenceSettings | None = None,
) -> SurfaceSamples:
    """The soils judged against their fences and the rock chips against their own percentiles,
    each result at its element's reliability, the pXRF results of samples a laboratory population
    of the same role reports left out for the laboratory's (``deposit_sources.prefer_laboratory``),
    with what was read of each population and the levels it was judged at.

    ``settings`` says how a pXRF result is weighed (``pxrf_explained_weight``), how the rock
    chips are judged (``rock_identified_tails``) and whether a result resting on an accepted
    failure is set aside after it was judged against its population's own levels
    (``accepted_failures_set_aside``)."""

    settings = settings or EvidenceSettings()

    from mining_pipeline.core.geochemistry.runs import read_assay_run, read_pxrf_run
    from mining_pipeline.core.interpretation.deposit_sources import (
        judged_levels,
        judged_rocks,
        judged_samples,
        prefer_laboratory,
        unjudged,
    )

    laboratory = [p for run in assay_runs for p in read_assay_run(Path(run))]
    populations = [*laboratory, *(p for run in pxrf_runs for p in read_pxrf_run(Path(run)))]
    rock_keys = set(choice.rock_chips) if choice is not None else set()
    soil_keys = (
        set(choice.soils)
        if choice is not None and choice.soils is not None
        else {p.key for p in populations} - rock_keys
    )
    unknown = sorted((soil_keys | rock_keys) - {p.key for p in populations})
    if unknown:
        raise ValueError(f"the geochemistry runs hold no populations {unknown}")
    soils = [p for p in populations if p.key in soil_keys]
    rocks = [p for p in populations if p.key in rock_keys]
    left = sorted(p.key for p in populations if p.key not in soil_keys | rock_keys)
    if left:
        notes.append(f"populations not read, neither soil nor rock chip: {', '.join(left)}")
    role = {**dict.fromkeys(soil_keys, "soil"), **dict.fromkeys(rock_keys, "rock chip")}
    held_out: dict[tuple[str, str, str], str] = {}
    reliability: dict[str, dict[str, float]] = {}
    for p in (*soils, *rocks):
        for element, why in sorted(p.excluded.items()):
            held_out[(role[p.key], p.key, element)] = why
        own = p.reliability(explained=settings.pxrf_explained_weight)
        for element in sorted(element for element, value in own.items() if value is None):
            held_out[(role[p.key], p.key, element)] = "its gate records no interval for r"
        reliability[p.key] = {e: value for e, value in own.items() if value is not None}
        if p.excluded:
            notes.append(
                f"{p.key}: {', '.join(sorted(p.excluded))} held out by the pXRF laboratory gate "
                f"({'; '.join(f'{e}: {r}' for e, r in sorted(p.excluded.items()))})"
            )

    def evidence(p):
        gone = {element for (_, key, element) in held_out if key == p.key}
        return p.evidence[~p.evidence.element.isin(gone)]

    lab_keys = {p.key for p in laboratory}
    units = {sample: unit for p in laboratory for sample, unit in p.units.items()}
    samples = (
        judged_samples([(p.key, evidence(p), p.fences) for p in soils], cuts, reliability)
        if soils
        else None
    )
    samples, soils_left = prefer_laboratory(samples, sorted(lab_keys & soil_keys), units)
    rocks_judged = (
        judged_rocks(
            [(p.key, evidence(p), p.fences) for p in rocks],
            cuts,
            reliability,
            tails=settings.rock_identified_tails,
        )
        if rocks
        else None
    )
    rocks_judged, rocks_left = prefer_laboratory(rocks_judged, sorted(lab_keys & rock_keys), units)
    left: dict[tuple[str, str, str], int] = {}
    for kind, counts in (("soil", soils_left), ("rock chip", rocks_left)):
        for item in counts.itertuples():
            left[(kind, str(item.population), str(item.element))] = int(item.left_for_laboratory)
            notes.append(
                f"{item.population} {item.element}: {item.left_for_laboratory} results left out "
                "for the laboratory result of the same sample"
            )
    set_aside: dict[tuple[str, str, str], int] = {}
    if settings.accepted_failures_set_aside:
        samples = _set_aside_accepted(samples, "soil", set_aside, notes)
        rocks_judged = _set_aside_accepted(rocks_judged, "rock chip", set_aside, notes)
    levels = judged_levels(samples, rocks_judged, left=left, held_out=held_out, set_aside=set_aside)
    for item in levels[
        levels["reason"].notna() & ~levels["fence_rule"].isin(["held out", "left for laboratory"])
    ].itertuples():
        notes.append(f"{item.role} {item.population} {item.element} not judged: {item.reason}")
    read = [
        {
            "population": p.key,
            "role": role[p.key],
            "run": p.run_id,
            "name": p.name,
            "method": p.method,
        }
        for p in (*soils, *rocks)
    ]
    return SurfaceSamples(
        soils=samples,
        rocks=rocks_judged,
        populations=read,
        levels=levels,
        unjudged={
            "geochemistry": unjudged(levels, "soil"),
            "rock_geochemistry": unjudged(levels, "rock chip"),
        },
    )


def _set_aside_accepted(judged, role: str, counts: dict, notes: list[str]):
    """``judged`` without the results that rest on a batch whose failed control was accepted,
    their number per role, population and element added to ``counts`` and noted."""

    if judged is None or not len(judged) or "accepted_failure" not in judged:
        return judged
    resting = judged["accepted_failure"].fillna(False).to_numpy(bool)
    for (population, element), rows in judged[resting].groupby(["population", "element"]):
        counts[(role, str(population), str(element))] = len(rows)
        notes.append(
            f"{population} {element}: {len(rows)} results resting on an accepted failure of a "
            "batch control set aside (accepted_failures_set_aside)"
        )
    return judged[~resting].reset_index(drop=True)


def licence_boundary(path: Path, layer: str | None, epsg: int):
    """The licence polygon in ``epsg`` and what was read: the named layer, or the file's first
    layer where none is named (a GeoPackage may hold the licence in several CRSs beside its
    outline and vertices; any polygon layer of the licence reprojects to the same ground)."""

    from shapely import force_2d

    from mining_pipeline.core.spatial.vector_io import layer_info, layer_names, read_boundary_in

    read = layer or layer_names(path)[0]
    frame = read_boundary_in(path, epsg, layer=read)
    shape = force_2d(frame.geometry.union_all())
    if shape.is_empty or shape.geom_type not in ("Polygon", "MultiPolygon"):
        raise ValueError(
            f"{path.name} layer {read} holds {shape.geom_type}, not the licence polygon; name its "
            "polygon layer with boundary_layer"
        )
    source = layer_info(path, read).crs
    return shape, {"path": str(path), "layer": read, "layer_crs": source, "epsg": epsg}


@dataclass(frozen=True)
class AssembledEvidence:
    """The evidence a specification and its runs give (:func:`assemble_evidence`): the licence's
    hypotheses compiled under its settings, with barren ground's map rows where its maps are
    classed; the inputs the evidence is read from; the detail areas in plan; the licence
    boundary and what was read of it (``None`` where the specification names none); the base
    bodies of the magnetic models, then of the joint IP fits, each as its model's label, its
    run's id and the body; a record of each model read or withheld; the surface samples; the
    maps read; and the notes the readers left."""

    compiled: Any
    inputs: EvidenceInputs
    areas: list[tuple[str, Any]]
    boundary: Any
    boundary_record: dict[str, Any] | None
    bodies: list[tuple[str, str, Any]]
    magnetic_facts: Any
    ip_facts: Any
    surface: SurfaceSamples
    layers: tuple[geology_maps.MapUnits, ...]
    notes: list[str]


def assemble_evidence(
    spec: EvidenceSpec,
    base: Path,
    *,
    assay_runs: Sequence[Path] = (),
    pxrf_runs: Sequence[Path] = (),
    mineral_systems_run: Path | None = None,
    magnetic_runs: Sequence[Path] = (),
    ip_volume_runs: Sequence[Path] = (),
    ip_runs: Sequence[Path] = (),
    variants: bool = False,
) -> AssembledEvidence:
    """Read the evidence a specification names (its files relative to ``base``) from its runs,
    once for the deposit hypotheses and the deposit maps alike: the boundary, the detail areas,
    the magnetic and IP models, the surface samples, the mineral-systems rasters and the classed
    maps, and the hypotheses compiled under the specification's settings. With ``variants`` the
    3-D bodies are drawn with their variants, for the record of their cells alone."""

    from shapely import force_2d

    from mining_pipeline.core.interpretation import deposit_evidence as evidence
    from mining_pipeline.core.interpretation.deposit_models import load_licence
    from mining_pipeline.core.interpretation.deposit_sources import rock_units, system_rasters
    from mining_pipeline.core.spatial.vector_io import read_layer_in

    compiled = load_licence(beside(spec.hypotheses, base))
    notes: list[str] = []
    boundary = boundary_record = None
    if spec.boundary is not None:
        boundary, boundary_record = licence_boundary(
            beside(spec.boundary, base), spec.boundary_layer, spec.epsg
        )
    # Outlines drawn in Google Earth carry heights; the evidence is measured in plan.
    areas = [
        (
            item.name,
            force_2d(
                read_layer_in(
                    beside(item.path, base), item.layer, spec.epsg, feature=item.feature
                ).geometry.union_all()
            ),
        )
        for item in spec.detail_areas
    ]
    tags = spec.magnetics.models if spec.magnetics is not None else ("SCALAR",)
    magnetic, magnetic_bodies, magnetic_facts = read_magnetics(
        magnetic_runs, tags, notes, settings=spec, variants=variants
    )
    ip, resistivity, ip_bodies, ip_facts = read_ip(
        ip_volume_runs, ip_runs, spec.epsg, notes, settings=spec, variants=variants
    )
    surface = read_samples(
        assay_runs,
        pxrf_runs,
        spec.geochemistry,
        compiled.kind_cuts("geochemistry"),
        notes,
        settings=spec,
    )
    systems = (
        system_rasters(Path(mineral_systems_run), spec.epsg, list(compiled.systems))
        if mineral_systems_run is not None
        else {}
    )
    layers = geology_maps.read_maps(spec.geology, base, spec.epsg)
    geology = (
        rock_units([(item.title, item.area, item.units) for item in layers], spec.rock_units)
        if layers and spec.rock_units is not None
        else None
    )
    compiled = replace(compiled, dependence=spec.dependence())
    if geology is not None:
        compiled = evidence.barren_from_map(compiled, geology, within=boundary)
    inputs = EvidenceInputs(
        magnetic=magnetic,
        ip=ip,
        resistivity=resistivity,
        samples=surface.soils,
        rocks=surface.rocks,
        systems=systems,
        geology=geology,
        unjudged=surface.unjudged,
        missing=missing_reasons(magnetic_runs, ip_volume_runs, ip_runs),
        rule=spec.reading_rule(),
    )
    return AssembledEvidence(
        compiled=compiled,
        inputs=inputs,
        areas=areas,
        boundary=boundary,
        boundary_record=boundary_record,
        bodies=[*magnetic_bodies, *ip_bodies],
        magnetic_facts=magnetic_facts,
        ip_facts=ip_facts,
        surface=surface,
        layers=layers,
        notes=notes,
    )


def body_vertical_reference(models: Sequence[Mapping[str, Any]]) -> tuple[str | None, str]:
    """The vertical reference the run's body cells' elevations are heights on, from the record
    of each model read (``vertical_datum``): the one every 3-D model that gave a body records,
    else None, with why. A comparison of two runs' bodies is decision-grade only on one known
    reference (``body_lineage.common_frame``, audit GEO-10)."""

    sources = [item for item in models if item.get("bodies")]
    if not sources:
        return None, "no 3-D model gave a body"
    unrecorded = sorted(str(item["source"]) for item in sources if not item.get("vertical_datum"))
    if unrecorded:
        return None, f"not recorded by {', '.join(unrecorded)}"
    datums = sorted({str(item["vertical_datum"]) for item in sources})
    if len(datums) > 1:
        return None, f"the 3-D models that gave bodies record different ones ({', '.join(datums)})"
    return datums[0], f"recorded by every 3-D model that gave bodies ({len(sources)})"


def _area_of(footprint, areas: Sequence[tuple[str, Any]]) -> str | None:
    shared = [(footprint.intersection(geometry).area, name) for name, geometry in areas]
    best = max(shared, default=(0.0, None))
    return best[1] if best[0] > 0 else None


def execute(
    spec_path: Path,
    output: Path,
    *,
    assay_runs: Sequence[Path] = (),
    pxrf_runs: Sequence[Path] = (),
    mineral_systems_run: Path | None = None,
    magnetic_runs: Sequence[Path] = (),
    ip_volume_runs: Sequence[Path] = (),
    ip_runs: Sequence[Path] = (),
) -> dict[str, Any]:
    """Score every detail area and every 3-D body the runs hold and write the outputs."""

    from mining_pipeline.core.interpretation import deposit_evidence as evidence
    from mining_pipeline.core.interpretation import evidence_contract
    from mining_pipeline.core.interpretation.body_inventory import variant_cell_frame
    from mining_pipeline.core.interpretation.deposit_sources import body_target
    from mining_pipeline.engine.workflows.package_layers import package_lineage
    from mining_pipeline.products import deposit_hypotheses as product

    if not any(
        (assay_runs, pxrf_runs, mineral_systems_run, magnetic_runs, ip_volume_runs, ip_runs)
    ):
        raise ValueError("interpretation.deposit-hypotheses needs at least one finished run")
    spec_path = Path(spec_path).resolve()
    base = spec_path.parent
    spec = DepositHypothesesSpec.model_validate(
        read_specification(spec_path, "interpretation.deposit-hypotheses")
    )
    found = assemble_evidence(
        spec,
        base,
        assay_runs=assay_runs,
        pxrf_runs=pxrf_runs,
        mineral_systems_run=mineral_systems_run,
        magnetic_runs=magnetic_runs,
        ip_volume_runs=ip_volume_runs,
        ip_runs=ip_runs,
        # The variant cells are a record (audit finding GEO-04): the evidence is the same.
        variants=True,
    )
    compiled, inputs, areas, notes = found.compiled, found.inputs, found.areas, found.notes
    targets = [
        Target(f"area:{name}", AREA, name, name, geometry, 0.0, math.inf)
        for name, geometry in areas
    ]
    variant_cells = []
    for label, run_id, body in found.bodies:
        target = body_target(body, f"body:{label}/{body.body_id}", None)
        targets.append(
            replace(
                target,
                name=f"{run_id} {body.body_id}",
                area=_area_of(target.footprint, areas),
            )
        )
        variant_cells.append(variant_cell_frame(body, f"{run_id} {body.body_id}"))
    results = []
    for target in targets:
        observations = evidence.assemble(target, inputs, compiled)
        results.append((target, observations, evidence_contract.score(compiled, observations)))
    runs = [
        Path(run)
        for run in (
            *assay_runs,
            *pxrf_runs,
            *([mineral_systems_run] if mineral_systems_run else []),
            *magnetic_runs,
            *ip_volume_runs,
            *ip_runs,
        )
    ]
    own = [spec_path, *source_paths(spec.model_dump(exclude={"provenance"}), base)]
    facts = product.write_results(
        Path(output),
        project=spec.project,
        epsg=spec.epsg,
        compiled=compiled,
        results=results,
        provenance=package_lineage(spec, base, runs, own),
        vertical_reference=body_vertical_reference([*found.magnetic_facts, *found.ip_facts]),
        levels=found.surface.levels,
        variant_cells=[frame for frame in variant_cells if frame is not None],
        record={
            "specification": str(spec_path),
            "magnetic_models": found.magnetic_facts,
            "ip_models": found.ip_facts,
            "evidence_settings": spec.evidence_settings(),
            "populations": found.surface.populations,
            "mineral_systems_run": str(mineral_systems_run) if mineral_systems_run else None,
            "geology": [item.title for item in found.layers],
            "boundary": found.boundary_record,
            "rock_units": spec.rock_units.model_dump() if spec.rock_units else None,
            "magnetics": spec.magnetics.model_dump() if spec.magnetics else None,
            "geochemistry": spec.geochemistry.model_dump() if spec.geochemistry else None,
            "notes": notes,
        },
    )
    return {
        "areas": facts["areas"],
        "bodies": len([t for t in targets if t.kind == BODY]),
        "outputs": facts["outputs"],
        "notes": notes,
        "qualification": product.QUALIFICATION,
    }
