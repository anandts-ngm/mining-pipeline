"""Single metadata registry for phases, dependencies, inputs, and results."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from enum import StrEnum
from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from mining_pipeline.phases.base import Phase


class PhaseImplementation(StrEnum):
    """Whether a phase runs its own implementation or only owns registered operations."""

    AUTOMATED = "automated"
    #: The phase id keeps its run storage, execution policy and delivery position for the
    #: scientific operations registered under it, but there is no phase to run on its own.
    OPERATIONS = "operations"


@dataclass(frozen=True, slots=True)
class PhaseSpec:
    """Stable metadata and lazy factory for one workflow phase."""

    id: str
    name: str
    mode: str
    module: str | None
    class_name: str | None
    implementation: PhaseImplementation
    required_predecessors: frozenset[str] = frozenset()
    optional_predecessors: frozenset[str] = frozenset()
    external_sources: tuple[str, ...] = ()
    consumes_raw_archive: bool = False
    results_dir: str | None = None

    def __post_init__(self) -> None:
        implemented = self.module is not None and self.class_name is not None
        if implemented != (self.implementation is PhaseImplementation.AUTOMATED):
            raise ValueError(f"Phase {self.id} implementation metadata is inconsistent")

    @property
    def executable(self) -> bool:
        return self.implementation is PhaseImplementation.AUTOMATED

    def load_class(self) -> type[Phase]:
        """Import and validate the phase class only when execution needs it."""

        from mining_pipeline.phases.base import Phase

        if self.module is None or self.class_name is None:
            raise ValueError(
                f"Phase {self.id} runs only its registered operations; select one with --workflow"
            )
        candidate = getattr(import_module(self.module), self.class_name)
        if not isinstance(candidate, type) or not issubclass(candidate, Phase):
            raise TypeError(f"{self.module}.{self.class_name} is not a Phase")
        if candidate.id != self.id or candidate.name != self.name or candidate.mode != self.mode:
            raise RuntimeError(f"Phase {self.id} metadata disagrees with its implementation")
        if bool(candidate.consumes_raw_archive) is not self.consumes_raw_archive:
            raise RuntimeError(f"Phase {self.id} raw-input metadata disagrees with implementation")
        return candidate

    def instantiate(self) -> Phase:
        return self.load_class()()


PHASE_SPECS: tuple[PhaseSpec, ...] = (
    PhaseSpec(
        "00",
        "Raw Files Archive",
        "build",
        "mining_pipeline.phases.phase00_archive",
        "Phase00Archive",
        PhaseImplementation.AUTOMATED,
        consumes_raw_archive=True,
        results_dir="00_inventory",
    ),
    PhaseSpec(
        "01",
        "Data Audit and Master GIS Setup",
        "build",
        "mining_pipeline.phases.phase01_data_audit",
        "Phase01DataAudit",
        PhaseImplementation.AUTOMATED,
        required_predecessors=frozenset({"00"}),
        results_dir="01_master_gis",
    ),
    PhaseSpec(
        "02",
        "Remote Sensing Preprocessing",
        "build",
        "mining_pipeline.phases.phase02_remote_sensing",
        "Phase02RemoteSensing",
        PhaseImplementation.AUTOMATED,
        required_predecessors=frozenset({"00", "01"}),
        results_dir="02_remote_sensing",
    ),
    PhaseSpec(
        "03",
        "Geological, Metallogenic and CMCS Synthesis (incl. 03A Deposit Model)",
        "orchestrate",
        "mining_pipeline.phases.phase03_geology_synthesis",
        "Phase03GeologySynthesis",
        PhaseImplementation.AUTOMATED,
        required_predecessors=frozenset({"00", "01"}),
        optional_predecessors=frozenset({"02"}),
        results_dir="03_geology",
    ),
    PhaseSpec(
        "04",
        "Preliminary Prospect Delineation and Ranking",
        "build",
        "mining_pipeline.phases.phase04_prospect_ranking",
        "Phase04ProspectRanking",
        PhaseImplementation.AUTOMATED,
        required_predecessors=frozenset({"01", "03"}),
        optional_predecessors=frozenset({"00", "02"}),
        results_dir="04_prospects",
    ),
    PhaseSpec(
        "05",
        "DJI Matrice 400 Drone / LiDAR / Photogrammetry Survey",
        "orchestrate",
        "mining_pipeline.phases.phase05_drone_lidar",
        "Phase05DroneLidar",
        PhaseImplementation.AUTOMATED,
        optional_predecessors=frozenset({"04"}),
        external_sources=("phase05_campaign",),
        results_dir="05_drone_lidar",
    ),
    PhaseSpec(
        "06",
        "Recon Mapping and Portable XRF Field Screening",
        "orchestrate",
        "mining_pipeline.phases.phase06_recon_pxrf",
        "Phase06ReconPXRF",
        PhaseImplementation.AUTOMATED,
        external_sources=("phase06_capture", "phase06_pxrf"),
        results_dir="06_recon_pxrf",
    ),
    PhaseSpec(
        "07",
        "Rock Chip, Channel and Verification Sampling",
        "orchestrate",
        "mining_pipeline.phases.phase07_rock_chip_sampling",
        "Phase07RockChipSampling",
        PhaseImplementation.AUTOMATED,
        external_sources=(
            "phase07_journal",
            "phase07_geochemistry",
            "phase07_photos",
            "phase07_lab",
        ),
        results_dir="07_rock_chip_sampling",
    ),
    PhaseSpec(
        "08",
        "Orientation Soil / Stream Sediment and Heavy Mineral Check",
        "orchestrate",
        "mining_pipeline.phases.phase08_orientation_geochem",
        "Phase08OrientationGeochem",
        PhaseImplementation.AUTOMATED,
        external_sources=("phase08_journal", "phase08_geochemistry", "phase08_pxrf"),
        results_dir="08_orientation_geochem",
    ),
    PhaseSpec(
        "09",
        "Systematic Soil Grid and Laboratory QA/QC",
        "build",
        "mining_pipeline.phases.phase09_soil_grid",
        "Phase09SoilGrid",
        PhaseImplementation.AUTOMATED,
        optional_predecessors=frozenset({"04"}),
        external_sources=("phase09_journal", "phase09_lab", "phase09_geochemistry"),
        results_dir="09_soil_geochemistry",
    ),
    PhaseSpec(
        "10",
        "Integrated Interpretation and Final Target Ranking",
        "build",
        "mining_pipeline.phases.phase10_integration",
        "Phase10Integration",
        PhaseImplementation.AUTOMATED,
        required_predecessors=frozenset({"04"}),
        optional_predecessors=frozenset({"02", "03", "05", "06", "07", "08", "09"}),
        external_sources=("phase10_magnetics",),
        results_dir="10_final_targets",
    ),
    PhaseSpec(
        "11",
        "Geophysics and Drilling Operations",
        "orchestrate",
        None,
        None,
        PhaseImplementation.OPERATIONS,
        results_dir="11_followup_planning",
    ),
    PhaseSpec(
        "99",
        "Final Deliverables",
        "build",
        "mining_pipeline.phases.phase99_deliverables",
        "Phase99Deliverables",
        PhaseImplementation.AUTOMATED,
        required_predecessors=frozenset(),
        optional_predecessors=frozenset(
            {"01", "02", "03", "04", "05", "06", "07", "08", "09", "10", "11"}
        ),
        results_dir="99_final_deliverables",
    ),
)

#: Every phase id, including those that only own operations: run storage, input-run selectors
#: and delivery accept them all.
PHASE_ORDER: tuple[str, ...] = tuple(spec.id for spec in PHASE_SPECS)
#: The phase ids a phase selection can run.
EXECUTABLE_PHASES: tuple[str, ...] = tuple(spec.id for spec in PHASE_SPECS if spec.executable)
_SPECS_BY_ID = {spec.id: spec for spec in PHASE_SPECS}


def phase_spec(phase_id: str) -> PhaseSpec:
    try:
        return _SPECS_BY_ID[phase_id]
    except KeyError as exc:
        raise ValueError(f"unknown phase id: {phase_id}") from exc


def build_registry(phase_ids: Collection[str] | None = None) -> list[Phase]:
    """Instantiate only requested implementations, preserving workflow order."""

    wanted = set(EXECUTABLE_PHASES if phase_ids is None else phase_ids)
    unknown = wanted - set(PHASE_ORDER)
    if unknown:
        raise ValueError(f"unknown phase id(s): {sorted(unknown)}")
    return [spec.instantiate() for spec in PHASE_SPECS if spec.id in wanted]


@dataclass(frozen=True, slots=True)
class ScientificOperation:
    """A scientific execution that uses the same sealed lifecycle as its owning phase."""

    id: str
    phase_id: str
    module: str
    function: str
    input_keys: tuple[str, ...]
    native_spec: bool = False
    #: Glob patterns, relative to the operation's scientific output folder, that must match at
    #: least one file the operation itself wrote. A copied input never satisfies them.
    required_outputs: tuple[str, ...] = ()

    @property
    def name(self) -> str:
        return self.id.replace(".", ": ").replace("-", " ")


SCIENTIFIC_OPERATIONS: tuple[ScientificOperation, ...] = (
    ScientificOperation(
        "evidence.import-local-layer",
        "03",
        "engine.workflows.local_evidence_intake",
        "register_local_evidence",
        ("source",),
        required_outputs=("Evidence_Registration.json",),
    ),
    ScientificOperation(
        "evidence.register-run-layer",
        "03",
        "engine.storage.evidence_manifest",
        "register_pipeline_evidence",
        (),
        required_outputs=("Evidence_Registration.json",),
    ),
    ScientificOperation(
        "spatial.georeference-record",
        "01",
        "core.spatial.georeference",
        "create_georeference_record",
        ("source", "derivative"),
        required_outputs=("*_Georeference_Record.json",),
    ),
    ScientificOperation(
        "magnetics.normalize",
        "11",
        "core.magnetics.normalization",
        "normalize_campaign",
        ("source_roots", "converter"),
        required_outputs=("Normalized_Magnetics.json",),
    ),
    ScientificOperation(
        "magnetics.process",
        "11",
        "engine.workflows.magnetics",
        "process_campaign",
        (
            "source_roots",
            "boundary",
            "dem",
            "converter",
            "targets",
            "historical_source_root",
            "ip_delivery",
        ),
    ),
    ScientificOperation(
        "magnetics.diagnostic",
        "10",
        "engine.workflows.magnetics",
        "run_magnetic_trial",
        ("source_roots", "boundary", "dem", "converter"),
    ),
    ScientificOperation(
        "magnetics.inversions",
        "11",
        "engine.workflows.magnetic_refresh",
        "refresh",
        ("campaign", "previous", "dem"),
    ),
    ScientificOperation(
        "magnetics.coverage",
        "11",
        "engine.workflows.magnetic_coverage",
        "execute",
        ("campaign", "source_root"),
    ),
    ScientificOperation(
        "magnetics.bodies",
        "11",
        "engine.workflows.magnetics",
        "rebuild_campaign_bodies",
        ("campaign", "boundary", "dem", "source_roots", "historical_source_root"),
    ),
    ScientificOperation(
        "ip.process", "11", "core.ip.campaign", "process", ("source_roots", "previous_delivery")
    ),
    ScientificOperation(
        "ip.report",
        "11",
        "products.ip",
        "write_delivery",
        ("previous_delivery",),
        required_outputs=("*_IP_Run.json",),
    ),
    ScientificOperation(
        "ip.plan", "11", "engine.workflows.ip_plan", "execute", ("input_root", "work_root"), True
    ),
    ScientificOperation(
        "pxrf.process",
        "06",
        "core.geochemistry.pxrf_campaign",
        "process_campaign",
        ("input_root",),
        True,
        required_outputs=("pXRF_Field_Screening_Register.xlsx",),
    ),
    ScientificOperation(
        "pxrf.refresh",
        "06",
        "core.geochemistry.pxrf_campaign",
        "process_campaign",
        ("previous_delivery", "delivery_spec", "input_root"),
        True,
        required_outputs=("**/pXRF_Field_Screening_Register.xlsx",),
    ),
    ScientificOperation(
        "drilling.calculate",
        "11",
        "engine.workflows.drill_targeting",
        "execute",
        ("previous",),
        True,
        required_outputs=("Targeting_Run.json",),
    ),
    ScientificOperation(
        "drilling.depth",
        "11",
        "engine.workflows.drill_depth",
        "execute",
        ("scene_path", "dem", "model_profile", "intersections"),
    ),
    ScientificOperation(
        "drilling.core-photos",
        "11",
        "engine.workflows.core_logging",
        "execute",
        ("photo_root", "annotations", "source_manifest"),
    ),
    ScientificOperation(
        "drilling.log-scene",
        "11",
        "engine.workflows.drill_logs",
        "execute",
        ("scene_path", "core_photos"),
    ),
    ScientificOperation(
        "interpretation.target-table",
        "10",
        "core.interpretation.target_table",
        "write_target_table",
        ("campaign",),
    ),
    ScientificOperation(
        "interpretation.scene",
        "10",
        "products.target_scene",
        "write_target_scene",
        (
            "inversion",
            "targets",
            "samples",
            "ferric",
            "magnetic_bodies",
            "dtm",
            "dsm",
            "terrain",
            "previews",
            "masters",
            "boundary",
        ),
        required_outputs=("*.html",),
    ),
    ScientificOperation(
        "interpretation.qgis",
        "10",
        "products.target_project",
        "write_combined_project",
        (
            "targets",
            "samples",
            "ferric",
            "magnetic_bodies",
            "magnetic_bodies_3d",
            "magnetic_voxels_3d",
            "magnetic_amplitude",
            "residual_tmi",
            "euler",
            "terrain",
            "hillshade",
            "ortho",
            "ortho_detail",
            "coverage",
            "boundary",
        ),
        required_outputs=("*.qgz",),
    ),
    ScientificOperation(
        "interpretation.target-facts",
        "10",
        "engine.workflows.target_reports",
        "write_target_facts",
        ("campaign", "geometry_document", "own_campaigns"),
    ),
    ScientificOperation(
        "interpretation.fractionation",
        "07",
        "core.interpretation.fractionation",
        "write_fractionation_screen",
        ("lab_root", "samples"),
    ),
    ScientificOperation(
        "interpretation.sample-elements",
        "07",
        "core.interpretation.sample_elements",
        "write_element_points",
        ("lab_root", "location_sources"),
    ),
    ScientificOperation(
        "interpretation.ferric-oxide",
        "02",
        "core.interpretation.ferric_oxide",
        "write_ferric_layer",
        ("ortho_paths",),
    ),
    ScientificOperation(
        "interpretation.sample-targets",
        "10",
        "core.interpretation.sample_targets",
        "write_sample_targets",
        (
            "magnetic_raster",
            "magnetic_bodies",
            "ferric_polygons",
            "sample_points",
            "boundary",
            "ferric_support",
            "magnetic_support",
        ),
    ),
    ScientificOperation(
        "interpretation.merged-field",
        "10",
        "engine.workflows.merged_field",
        "write_merged_field_derivatives",
        ("campaign",),
    ),
    ScientificOperation(
        "interpretation.evidence-stack",
        "10",
        "engine.workflows.evidence_stack",
        "write_evidence_stack",
        ("campaign", "soil"),
    ),
    ScientificOperation(
        "interpretation.drilling-3d",
        "11",
        "engine.workflows.drilling_3d",
        "write_drilling_3d",
        ("campaign", "halos"),
    ),
    ScientificOperation(
        "interpretation.geological-mapping",
        "02",
        "engine.workflows.geological_mapping",
        "execute",
        (),
        True,
    ),
    ScientificOperation(
        "interpretation.prospect-ranking",
        "04",
        "core.interpretation.prospect_scoring",
        "measure_and_rank_prospects",
        ("prospect_path", "scorecard_path", "supporting_records"),
        required_outputs=("ranked_prospects.gpkg", "prospect_measurements.csv"),
    ),
    ScientificOperation(
        "terrain.previews", "05", "products.ortho_previews", "write_package", ("sources",)
    ),
)


def operation_spec(operation_id: str) -> ScientificOperation:
    for specification in SCIENTIFIC_OPERATIONS:
        if specification.id == operation_id:
            return specification
    raise ValueError(f"unknown scientific workflow: {operation_id}")
