"""Single metadata registry for phases, dependencies, inputs, and results."""

from __future__ import annotations

from collections.abc import Collection, Iterator, Sequence
from dataclasses import dataclass
from enum import StrEnum
from importlib import import_module
from typing import TYPE_CHECKING, Any, cast, overload

if TYPE_CHECKING:
    from mining_pipeline.phases.base import Phase


class PhaseImplementation(StrEnum):
    """Whether a phase can perform a real execution."""

    AUTOMATED = "automated"
    STUB = "stub"


@dataclass(frozen=True, slots=True)
class PhaseSpec:
    """Stable metadata and lazy factory for one workflow phase."""

    id: str
    name: str
    mode: str
    module: str
    class_name: str
    implementation: PhaseImplementation
    required_predecessors: frozenset[str] = frozenset()
    optional_predecessors: frozenset[str] = frozenset()
    external_sources: tuple[str, ...] = ()
    consumes_raw_archive: bool = False
    results_dir: str | None = None

    def load_class(self) -> type[Phase]:
        """Import and validate the phase class only when execution needs it."""

        from mining_pipeline.phases.base import Phase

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
        "Follow-up Trench / Geophysics / Scout Drill Planning",
        "orchestrate",
        "mining_pipeline.phases.phase11_followup",
        "Phase11Followup",
        PhaseImplementation.AUTOMATED,
        required_predecessors=frozenset({"10"}),
        optional_predecessors=frozenset({"03", "09"}),
        external_sources=("phase11_magnetics",),
        results_dir="11_followup_planning",
    ),
    PhaseSpec(
        "99",
        "Final Deliverables",
        "build",
        "mining_pipeline.phases.phase99_deliverables",
        "Phase99Deliverables",
        PhaseImplementation.AUTOMATED,
        required_predecessors=frozenset({"10", "11"}),
        optional_predecessors=frozenset({"01", "02", "03", "04", "05", "06", "07", "08", "09"}),
        results_dir="99_final_deliverables",
    ),
)

PHASE_ORDER: tuple[str, ...] = tuple(spec.id for spec in PHASE_SPECS)
_SPECS_BY_ID = {spec.id: spec for spec in PHASE_SPECS}


def phase_spec(phase_id: str) -> PhaseSpec:
    try:
        return _SPECS_BY_ID[phase_id]
    except KeyError as exc:
        raise ValueError(f"unknown phase id: {phase_id}") from exc


def build_registry(phase_ids: Collection[str] | None = None) -> list[Phase]:
    """Instantiate only requested implementations, preserving workflow order."""

    wanted = set(PHASE_ORDER if phase_ids is None else phase_ids)
    unknown = wanted - set(PHASE_ORDER)
    if unknown:
        raise ValueError(f"unknown phase id(s): {sorted(unknown)}")
    return [spec.instantiate() for spec in PHASE_SPECS if spec.id in wanted]


class _LazyPhaseClasses(Sequence[type[Any]]):
    """Compatibility view that loads classes only when legacy callers iterate it."""

    @overload
    def __getitem__(self, index: int) -> type[Any]: ...

    @overload
    def __getitem__(self, index: slice) -> Sequence[type[Any]]: ...

    def __getitem__(self, index: int | slice) -> type[Any] | Sequence[type[Any]]:
        if isinstance(index, slice):
            return tuple(spec.load_class() for spec in PHASE_SPECS[index])
        return PHASE_SPECS[index].load_class()

    def __len__(self) -> int:
        return len(PHASE_SPECS)

    def __iter__(self) -> Iterator[type[Any]]:
        return cast(Iterator[type[Any]], (spec.load_class() for spec in PHASE_SPECS))


PHASE_CLASSES: Sequence[type[Any]] = _LazyPhaseClasses()
