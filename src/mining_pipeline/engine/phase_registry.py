"""Single metadata registry for phases, dependencies, inputs, and results."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from enum import StrEnum
from functools import cache
from importlib import import_module
from typing import TYPE_CHECKING

from mining_pipeline.engine.workflows.operation_support import ScientificOperation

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
        None,
        None,
        PhaseImplementation.OPERATIONS,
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
        "05",
        "DJI Matrice 400 Drone / LiDAR / Photogrammetry Survey",
        "orchestrate",
        "mining_pipeline.phases.phase05_drone_lidar",
        "Phase05DroneLidar",
        PhaseImplementation.AUTOMATED,
        external_sources=("phase05_dpp_terrain", "phase05_dpp_imagery"),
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
        external_sources=("phase09_journal", "phase09_lab", "phase09_geochemistry"),
        results_dir="09_soil_geochemistry",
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
        optional_predecessors=frozenset({"01", "02", "03", "05", "06", "07", "08", "09", "11"}),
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


#: The registered scientific operations, in the order they are listed. Each is declared in its
#: own adapter module, ``engine/workflows/adapters/<id>.py`` with the id's dots and hyphens as
#: underscores. The modules are imported by name, and only when asked for, so that one
#: operation's code identity does not take in every other operation's adapter.
OPERATION_IDS: tuple[str, ...] = (
    "remote-sensing.process",
    "terrain.process",
    "spatial.georeference-record",
    "magnetics.process",
    "ip.process",
    "radiometrics.process",
    "ip.report",
    "ip.package",
    "pxrf.process",
    "assays.process",
    "geochemistry.package",
    "drilling.calculate",
    "drilling.package",
    "drilling.database",
    "drilling.database-package",
    "drilling.model-check",
    "magnetics.package",
    "interpretation.body-inventory",
    "drilling.depth",
    "drilling.core-photos",
    "interpretation.scene",
    "interpretation.licence-project",
    "interpretation.fractionation",
    "interpretation.geochemical-zonation",
    "interpretation.sample-elements",
    "interpretation.geological-mapping",
    "interpretation.mineral-systems",
    "remote-sensing.review",
)


def adapter_module(operation_id: str) -> str:
    name = operation_id.replace(".", "_").replace("-", "_")
    return f"mining_pipeline.engine.workflows.adapters.{name}"


@cache
def operation_spec(operation_id: str) -> ScientificOperation:
    """The declaration of one operation, importing only its own adapter.

    Run storage and every phase import this registry, so a broken adapter must break only its
    own operation, not every command.
    """

    if operation_id not in OPERATION_IDS:
        raise ValueError(f"unknown scientific workflow: {operation_id}")
    module = adapter_module(operation_id)
    operation = import_module(module).OPERATION
    if operation.id != operation_id:
        raise RuntimeError(f"{module} declares {operation.id}")
    # The adapter seeds the operation's code identity through its run function's module, so
    # run must be defined there, not borrowed from a shared helper or a domain module.
    if operation.module != module:
        raise RuntimeError(f"{operation_id} runs {operation.module}, not its adapter {module}")
    return operation


def scientific_operations() -> tuple[ScientificOperation, ...]:
    """Every registered operation, in listing order; imports every adapter."""

    return tuple(operation_spec(operation_id) for operation_id in OPERATION_IDS)
