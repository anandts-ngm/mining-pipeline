"""The uniform Phase interface and the per-run context passed to every phase."""

from __future__ import annotations

import logging
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from mining_pipeline.config import InputRecord, ProjectConfig
from mining_pipeline.core.datasets import naming, paths
from mining_pipeline.core.datasets.evidence import (
    EvidenceExecutionMode,
    EvidenceRole,
    PhaseEvidenceProduct,
    ResolvedEvidence,
)
from mining_pipeline.core.datasets.ingestion import IngestFailure
from mining_pipeline.core.datasets.run_artifacts import RunOutputArtifact
from mining_pipeline.core.datasets.run_records import RunStorageError
from mining_pipeline.core.execution_policy import ExecutionMode
from mining_pipeline.core.gates import GateDecision, evaluate_gate
from mining_pipeline.core.qaqc import Decision, QAQCReport, new_report

Mode = Literal["build", "orchestrate"]


@dataclass(frozen=True, slots=True)
class RequiredProduct:
    """A file group that must be present and non-empty before a phase can seal."""

    label: str
    relative_glob: str
    minimum_matches: int = 1
    minimum_size_bytes: int = 1


@dataclass
class RunContext:
    """Everything a phase needs at run time. Built once per pipeline run."""

    config: ProjectConfig
    register: list[InputRecord]
    run_id: str
    dry_run: bool = False
    override: bool = False
    logger: logging.Logger = field(default_factory=lambda: logging.getLogger("mining_pipeline"))
    run_isolated: bool = False
    active_phase_id: str | None = None
    resolved_evidence: tuple[ResolvedEvidence, ...] = ()
    source_phase_dirs: dict[str, Path] = field(default_factory=dict)
    source_phase_run_ids: dict[str, str] = field(default_factory=dict)
    source_phase_output_artifacts: dict[str, tuple[RunOutputArtifact, ...]] = field(
        default_factory=dict
    )
    execution_modes: dict[str, ExecutionMode] = field(default_factory=dict)
    step_seconds: dict[str, float] = field(default_factory=dict)
    phase_records: dict[str, dict[str, object]] = field(default_factory=dict)
    #: Registered raw filenames a scoped DataGapAcknowledgement declares absent, mapped to the
    #: authorization that is the recorded basis for treating each absence as a known gap.
    acknowledged_raw_gaps: dict[str, str] = field(default_factory=dict)

    # ---- profiling -------------------------------------------------------- #

    @contextmanager
    def step(self, label: str) -> Iterator[None]:
        """Time one named unit of work, to the run log and to :attr:`step_seconds`.

        Without this the only evidence of where a phase spends its time is the mtime of the file
        each step happens to write last, which charges every step with the cost of whatever ran
        before it. That misattribution is not a small one: it put the cost of Phase 02's raster
        work on the contour step, which actually takes about a second.

        Repeated labels accumulate, so a per-record step reports the total across records rather
        than only its final pass.
        """

        start = time.perf_counter()
        try:
            yield
        finally:
            elapsed = time.perf_counter() - start
            self.step_seconds[label] = self.step_seconds.get(label, 0.0) + elapsed
            self.logger.info("step %s | %.1fs", label, elapsed)

    # ---- derived paths ---------------------------------------------------- #

    @property
    def raw_root(self) -> Path:
        return self.config.raw_root

    @property
    def output_root(self) -> Path:
        return self.config.output_root

    @property
    def run_dir(self) -> Path:
        return self.config.runs_root / self.run_id

    def phase_dir(self, phase_id: str) -> Path:
        if self.run_isolated:
            if phase_id == self.active_phase_id:
                return self.run_dir / "staging" / phase_id
            sealed = self.run_dir / "phases" / phase_id
            if sealed.is_dir():
                return sealed
            source = self.source_phase_dirs.get(phase_id)
            if source is not None:
                return source
            raise RunStorageError(
                f"Phase {phase_id} input is not available in this run or through an exact "
                "predecessor-run binding"
            )
        return paths.phase_dir(self.output_root, phase_id)

    def optional_phase_dir(self, phase_id: str) -> Path | None:
        """Return a declared predecessor directory when it is bound, otherwise ``None``."""

        try:
            return self.phase_dir(phase_id)
        except RunStorageError:
            return None

    def stable_output_path(self, path: Path) -> Path:
        """Translate an active staging path to its immutable finalized run location."""

        candidate = Path(path)
        if not self.run_isolated or self.active_phase_id is None:
            return candidate
        stage = self.run_dir / "staging" / self.active_phase_id
        try:
            relative = candidate.resolve().relative_to(stage.resolve())
        except ValueError:
            return candidate
        return self.run_dir / "phases" / self.active_phase_id / relative

    def source_run_id_for(self, phase_id: str) -> str:
        """Return the exact run that owns a phase directory selected as input."""

        if not self.run_isolated:
            return self.run_id
        if (self.run_dir / "phases" / phase_id).is_dir():
            return self.run_id
        try:
            return self.source_phase_run_ids[phase_id]
        except KeyError as exc:
            raise RunStorageError(f"Phase {phase_id} has no exact source-run identity") from exc

    def output_artifacts_for(self, phase_id: str) -> tuple[RunOutputArtifact, ...]:
        """Return the sealed deliverable inventory for a bound or completed phase."""

        try:
            return self.source_phase_output_artifacts[phase_id]
        except KeyError as exc:
            raise RunStorageError(
                f"Phase {phase_id} has no exact sealed output-artifact inventory"
            ) from exc

    # ---- register helpers ------------------------------------------------- #

    def records_for_phase(self, phase_id: str) -> list[InputRecord]:
        return [r for r in self.register if r.primary_phase == phase_id]

    def record_by_no(self, no: int) -> InputRecord:
        for r in self.register:
            if r.no == no:
                return r
        raise KeyError(f"No input #{no} in register")

    def records_by_numbers(self, numbers: list[int]) -> list[InputRecord]:
        wanted = set(numbers)
        return [r for r in self.register if r.no in wanted]

    def phase00_input_path(self, record: InputRecord) -> Path:
        """Resolve one registered input exactly as it was sealed by Phase 00."""

        root = self.phase_dir("00").resolve()
        candidate = (root / record.evidence_group / record.filename).resolve()
        try:
            candidate.relative_to(root)
        except ValueError as exc:
            raise FileNotFoundError(
                f"registered input #{record.no} resolves outside the sealed Phase 00 archive"
            ) from exc
        if not candidate.is_file():
            raise FileNotFoundError(
                f"sealed Phase 00 input #{record.no} is missing: "
                f"{record.evidence_group}/{record.filename}"
            )
        return candidate

    def evidence_for(
        self,
        phase_id: Literal["03", "04"],
        *,
        mode: EvidenceExecutionMode,
        roles: frozenset[EvidenceRole] | None = None,
    ) -> tuple[ResolvedEvidence, ...]:
        """Return only manifest-authorized evidence for one exact phase execution mode."""

        return tuple(
            item
            for item in self.resolved_evidence
            if phase_id in item.record.eligible_phases
            and mode in item.record.eligible_modes
            and (roles is None or item.record.evidence_role in roles)
        )

    def execution_mode_for(self, phase_id: str) -> ExecutionMode:
        """Return the policy-resolved execution purpose for one selected phase."""

        try:
            return self.execution_modes[phase_id]
        except KeyError:
            return ExecutionMode.SCAFFOLD if self.dry_run else ExecutionMode.SUPPORT_EVIDENCE

    # ---- naming helpers --------------------------------------------------- #

    def data_name(
        self,
        description: str,
        *,
        crs_or_param: str | None = None,
        version: int = 1,
        ext: str,
        draft: bool = False,
    ) -> str:
        return naming.data_name(
            self.config.data_prefix,
            description,
            crs_or_param=crs_or_param,
            version=version,
            ext=ext,
            draft=draft,
        )

    def register_name(
        self, description: str, *, ext: str, version: int | None = None, draft: bool = False
    ) -> str:
        return naming.register_name(
            self.config.register_prefix, description, ext=ext, version=version, draft=draft
        )


@dataclass
class PhaseResult:
    """What a phase's ``run`` returns."""

    phase_id: str
    status: str = "ok"  # ok | dry-run | stub
    outputs: list[Path] = field(default_factory=list)
    messages: list[str] = field(default_factory=list)
    #: Outputs to register as evidence once the phase seals. Declared here rather than as a class
    #: attribute because output filenames carry the area's prefix and are only known at run time.
    evidence_products: list[PhaseEvidenceProduct] = field(default_factory=list)
    facts: dict[str, object] = field(default_factory=dict)

    def add_output(self, path: Path) -> None:
        self.outputs.append(Path(path))

    def log(self, message: str) -> None:
        self.messages.append(message)


class Phase:
    """Base class for every workflow phase.

    Subclasses set the class attributes and implement :meth:`execute` (the real run) and
    :meth:`assess` (its QA/QC items); :meth:`run` and :meth:`qaqc` own the dry-run plan that is
    the same for every phase. A phase may still override ``run``/``qaqc`` whole.
    """

    id: str = ""
    name: str = ""
    mode: Mode = "build"
    input_numbers: list[int] = []
    #: Whether the phase reads the registered raw archive. ``input_numbers`` records which inputs a
    #: phase is *about* and is not a reliable answer: Phases 04 and 05 both declare numbers while
    #: reading only upstream phase outputs and the acquired campaign respectively. The raw-archive
    #: preflight is scoped by this flag so a phase that never opens the archive is not blocked by it.
    consumes_raw_archive: bool = True
    #: Methodology decision-gate / next-phase condition text.
    gate_condition: str = ""
    required_products: tuple[RequiredProduct, ...] = ()

    def __init__(self) -> None:
        self._notes: list[str] = []
        self._gaps: list[str] = []
        self._ingest_failures: list[IngestFailure] = []
        self._sources: list[dict[str, str]] = []

    # ---- lifecycle -------------------------------------------------------- #

    def pending_notes(self) -> tuple[str, ...]:
        """Notes a phase collected in ``self._notes`` during :meth:`run`.

        Most phases gather skip decisions, dedup counts and data-gap remarks in an instance list
        as they work, because the methods doing the work do not hold the result. The pipeline
        merges these into the run record after ``run`` returns, so a phase cannot collect notes
        and lose them - which happened: Phase 03 recorded every skipped buffer and passed-over
        input for its entire life without one of them reaching a log or an output.
        """

        return tuple(getattr(self, "_notes", ()))

    def omit_required_products(self, *labels: str) -> None:
        """Remove products whose run-specific prerequisite evidence is unavailable."""

        excluded = set(labels)
        self.required_products = tuple(
            requirement
            for requirement in self.required_products
            if requirement.label not in excluded
        )

    def prepare(self, ctx: RunContext) -> None:
        """Create the phase's own directory. Safe to call repeatedly.

        Subfolders are not pre-created: every writer creates the parent of the file it writes,
        so a delivered phase holds only folders that carry a product.
        """

        ctx.phase_dir(self.id).mkdir(parents=True, exist_ok=True)

    def run(self, ctx: RunContext) -> PhaseResult:
        """Process scientific inputs, or describe the plan without producing data in dry-run."""

        result = PhaseResult(self.id, status="dry-run" if ctx.dry_run else "ok")
        if ctx.dry_run:
            result.log(
                f"Planned Phase {self.id}; no inputs processed or scientific products written."
            )
            return result
        self.execute(ctx, result)
        return result

    def execute(self, ctx: RunContext, result: PhaseResult) -> None:
        """Process the scientific inputs of a real (not dry) run into ``result``."""

        raise NotImplementedError(f"Phase {self.id} does not implement execute()")

    def qaqc(self, ctx: RunContext) -> QAQCReport:
        """Run/record acceptance checks and return the QA/QC report."""

        report = new_report(self.id, self.name)
        if ctx.dry_run:
            report.add(
                "Dry-run plan",
                "No scientific inputs processed or outputs generated.",
                decision=Decision.NA,
            )
            return report
        self.assess(ctx, report)
        return report

    def assess(self, ctx: RunContext, report: QAQCReport) -> None:
        """Add the acceptance checks of a real (not dry) run to ``report``."""

        raise NotImplementedError(f"Phase {self.id} does not implement assess()")

    def gate(self, qaqc: QAQCReport, ctx: RunContext) -> GateDecision:
        """Evaluate the decision gate from the QA/QC report."""
        self.apply_product_contract(qaqc, ctx)
        return evaluate_gate(qaqc, condition=self.gate_condition)

    def apply_product_contract(self, report: QAQCReport, ctx: RunContext) -> QAQCReport:
        """Add or refresh checks for required phase files."""

        if ctx.dry_run:
            return report
        root = ctx.phase_dir(self.id)
        for requirement in self.required_products:
            matches = tuple(
                sorted(
                    path
                    for path in root.glob(requirement.relative_glob)
                    if path.is_file() and not path.is_symlink()
                )
            )
            validations = {
                path: self._validate_required_product(path, requirement) for path in matches
            }
            valid = tuple(path for path, (passed, _note) in validations.items() if passed)
            passed = len(valid) >= requirement.minimum_matches
            item_name = f"Required product: {requirement.label}"
            note = (
                f"{len(valid)}/{requirement.minimum_matches} required file(s) are regular and "
                f"at least {requirement.minimum_size_bytes} byte(s); pattern "
                f"{requirement.relative_glob!r}."
            )
            failures = [
                f"{path.name}: {detail}"
                for path, (valid_product, detail) in validations.items()
                if not valid_product
            ]
            if failures:
                note += " Validation failures: " + "; ".join(failures[:4])
            existing = next((item for item in report.items if item.item == item_name), None)
            if existing is None:
                report.add(
                    item_name,
                    "Required output exists as a non-empty regular file.",
                    decision=Decision.PASS if passed else Decision.FAIL,
                    note=note,
                )
            else:
                existing.acceptance = "Required output exists as a non-empty regular file."
                existing.decision = Decision.PASS if passed else Decision.FAIL
                existing.note = note
        return report

    @staticmethod
    def _validate_required_product(path: Path, requirement: RequiredProduct) -> tuple[bool, str]:
        if path.stat().st_size < requirement.minimum_size_bytes:
            return False, f"smaller than {requirement.minimum_size_bytes} bytes"
        suffix = path.suffix.casefold()
        try:
            if suffix == ".gpkg":
                import fiona

                layers = fiona.listlayers(path)
                feature_count = 0
                for layer in layers:
                    with fiona.open(path, layer=layer) as source:
                        feature_count += len(source)
                return (feature_count > 0, f"{len(layers)} layer(s), {feature_count} feature(s)")
            if suffix in {".tif", ".tiff"}:
                import rasterio

                with rasterio.open(path) as raster:
                    valid = raster.width > 0 and raster.height > 0 and raster.count > 0
                    return valid, f"{raster.width}x{raster.height}, {raster.count} band(s)"
            if suffix == ".qgz":
                from mining_pipeline.products import qgis_project

                layers = qgis_project.read_qgz_layers(path)
                missing = []
                for layer in layers:
                    source = layer["datasource"].partition("|")[0]
                    candidate = Path(source)
                    if not candidate.is_absolute():
                        candidate = path.parent / candidate
                    if not candidate.resolve().is_file():
                        missing.append(layer["name"])
                return (
                    bool(layers) and not missing,
                    f"{len(layers)} layer(s); missing sources: {', '.join(missing) or 'none'}",
                )
            if suffix in {".docx", ".xlsx"}:
                import zipfile

                with zipfile.ZipFile(path) as archive:
                    corrupt = archive.testzip()
                    names = archive.namelist()
                expected = "word/document.xml" if suffix == ".docx" else "xl/workbook.xml"
                valid = corrupt is None and expected in names
                return valid, "valid Office package" if valid else "invalid Office package"
            if suffix == ".zip":
                import zipfile

                with zipfile.ZipFile(path) as archive:
                    members = len(archive.infolist())
                return (members > 0, f"{members} archive member(s)")
            if suffix == ".pdf":
                with path.open("rb") as handle:
                    valid = handle.read(5) == b"%PDF-"
                return valid, "PDF signature present" if valid else "invalid PDF signature"
        except Exception as exc:  # noqa: BLE001 - the gate records product unreadability
            return False, f"{type(exc).__name__}: {exc}"
        return True, "regular non-empty file"

    def ingest_failures(self) -> tuple[IngestFailure, ...]:
        """Return configured input candidates that the phase could not consume."""

        return tuple(getattr(self, "_ingest_failures", ()))

    def write_geopackage_project(
        self, ctx: RunContext, path: Path, title: str, packages: Iterable[tuple[Path, str]]
    ) -> Path:
        """A QGIS project over the phase's GeoPackages, each package under its own label."""

        from mining_pipeline.products import qgis_project

        layers, extent = qgis_project.layers_from_geopackages(path, tuple(packages))
        return qgis_project.write_layered_qgz(
            path,
            epsg=ctx.config.target_epsg,
            title=f"{ctx.config.project.name} {title}",
            layers=layers,
            initial_extent=extent,
        )

    def finalize_after_qaqc(
        self,
        ctx: RunContext,
        report: QAQCReport,
        qaqc_path: Path,
    ) -> None:
        """Finalize controls that must include the standard phase QA/QC log."""

        del ctx, report, qaqc_path

    # ---- helpers for subclasses ------------------------------------------ #

    def records(self, ctx: RunContext) -> list[InputRecord]:
        """Inputs assigned to this phase.

        ``input_numbers`` describes one register - Buduunkhad's - where 9-46 are its satellite and
        DEM rasters and 53-72 its geology documents. Those ranges say nothing about another area's
        inputs, so an area whose register declares ``phase_binding: primary_phase`` is bound by its
        own ``primary_phase`` column instead. Buduunkhad keeps the pinned numbers, which Phase 03
        additionally seals into its source-traceability contract.
        """

        if self.input_numbers and ctx.config.input_register.phase_binding == "pinned":
            return ctx.records_by_numbers(self.input_numbers)
        return ctx.records_for_phase(self.id)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<Phase {self.id} {self.name!r} mode={self.mode}>"


#: The layer name a phase project gives the drone terrain model. Phase 11 finds the terrain
#: Phase 10 used by this name, and QGIS drapes its 3D view on the layer it names.
DRONE_DTM_LAYER = "Drone DTM"


def drone_dtm_layer(
    project_path: Path, terrain: Path, *, group: str = "Terrain and 3D", visible: bool = True
):
    """The drone terrain model as a layer of the project at ``project_path``."""

    import os

    from mining_pipeline.core.terrain import drone_survey
    from mining_pipeline.products import qgis_project

    minimum, maximum = drone_survey.display_range(terrain)
    return qgis_project.QgzLayer(
        DRONE_DTM_LAYER,
        os.path.relpath(terrain, project_path.parent).replace("\\", "/"),
        "Raster",
        visible=visible,
        group=group,
        provider="gdal",
        raster_style=qgis_project.pseudocolor_style(minimum, maximum, ramp="terrain"),
    )
