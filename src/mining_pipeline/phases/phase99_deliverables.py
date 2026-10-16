"""Deliver exact, sealed predecessor products through the shared local exporter."""

from __future__ import annotations

from pathlib import Path
from typing import cast

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.run_artifacts import require_regular_file_under, sha256_file
from mining_pipeline.core.qaqc import Decision, QAQCReport
from mining_pipeline.engine.phase_registry import PHASE_ORDER, phase_spec
from mining_pipeline.engine.publication.deliverables import assemble_delivery, verify_delivery
from mining_pipeline.phases.base import Phase, PhaseResult, RequiredProduct, RunContext
from mining_pipeline.strict_json import dump_json, load_json

_PREDECESSORS = tuple(
    phase for phase in PHASE_ORDER if phase in phase_spec("99").optional_predecessors
)


class Phase99DataError(ValueError):
    """No verified predecessor output is available for delivery."""


class Phase99Deliverables(Phase):
    id = "99"
    name = "Final Deliverables"
    mode = "build"
    consumes_raw_archive = False
    required_products = (
        RequiredProduct("Verified delivery manifest", "manifest.json"),
        RequiredProduct("Scientific report", "report.pdf"),
    )
    gate_condition = (
        "Every delivered scientific artifact matches its exact sealed source and portable "
        "references resolve. Missing phases remain named gaps."
    )

    def __init__(self) -> None:
        super().__init__()
        self._source_phases: tuple[str, ...] = ()
        self._missing_phases: tuple[str, ...] = ()
        self._output_count = 0

    def execute(self, ctx: RunContext, result: PhaseResult) -> None:
        sources = {}
        for phase_id in _PREDECESSORS:
            directory = ctx.optional_phase_dir(phase_id)
            artifacts = ctx.output_artifacts_for(phase_id) if directory is not None else ()
            if directory is not None and directory.is_dir() and artifacts:
                sources[phase_id] = (directory, artifacts)
        if not sources:
            raise Phase99DataError("no sealed predecessor artifacts are bound to this delivery")
        self._source_phases = tuple(sources)
        self._missing_phases = tuple(phase for phase in _PREDECESSORS if phase not in sources)
        gaps = tuple(
            f"Phase {phase} has no bound sealed products." for phase in self._missing_phases
        )
        result.outputs.extend(
            assemble_delivery(
                ctx.phase_dir(self.id),
                config=ctx.config,
                run_id=ctx.run_id,
                phase_sources=sources,
                phases=tuple(ctx.phase_records.values()),
                gaps=gaps,
            )
        )
        self._output_count = len(result.outputs)
        result.facts.update(
            {
                "source_phases": list(self._source_phases),
                "missing_phases": list(self._missing_phases),
                "gaps": list(gaps),
                "external_delivery_used": False,
            }
        )
        result.log(f"Delivered {self._output_count} files from {len(sources)} sealed phase(s).")

    def finalize_after_qaqc(self, ctx: RunContext, report: QAQCReport, qaqc_path: Path) -> None:
        if ctx.dry_run:
            return
        root = ctx.phase_dir(self.id)
        manifest_path = root / "manifest.json"
        document = load_json(manifest_path, label="delivery manifest")
        if not isinstance(document, dict):
            raise Phase99DataError("delivery manifest has no file inventory")
        raw_inventory = document.get("files")
        if not isinstance(raw_inventory, list) or any(
            not isinstance(row, dict) or not isinstance(row.get("path"), str)
            for row in raw_inventory
        ):
            raise Phase99DataError("delivery manifest has no valid file inventory")
        inventory = cast(list[dict[str, object]], raw_inventory)
        path = require_regular_file_under(root, qaqc_path, description="delivery QA/QC record")
        relative = path.relative_to(root).as_posix()
        if any(row["path"] == relative for row in inventory):
            raise Phase99DataError("delivery QA/QC record was already inventoried")
        inventory.append(
            {
                "path": relative,
                "sha256": sha256_file(path),
                "size_bytes": path.stat().st_size,
                "phase_id": self.id,
                "role": "delivery_qaqc",
            }
        )
        atomic_bytes(manifest_path, dump_json(document).encode("utf-8"))
        verify_delivery(root)

    def assess(self, ctx: RunContext, report: QAQCReport) -> None:
        report.add(
            "Verified local delivery",
            "Scientific artifacts and references match the bound sealed inventories.",
            decision=Decision.PASS if self._output_count else Decision.FAIL,
            note=f"{self._output_count} delivered files.",
        )
        report.add(
            "Delivery gaps recorded",
            "An absent phase is a named gap; it does not prevent supported delivery.",
            decision=Decision.PASS,
            note=", ".join(self._missing_phases) or "All predecessor phases contributed.",
        )
