"""Every phase shares one dry-run plan, one QA/QC dry-run report and one folder contract."""

from __future__ import annotations

import importlib
from types import SimpleNamespace
from typing import Any, cast

import pytest

from mining_pipeline.core.qaqc import Decision
from mining_pipeline.phases.base import Phase, PhaseResult

MODULES = (
    "phase00_archive",
    "phase01_data_audit",
    "phase03_geology_synthesis",
    "phase04_prospect_ranking",
    "phase05_drone_lidar",
    "phase06_recon_pxrf",
    "phase07_rock_chip_sampling",
    "phase08_orientation_geochem",
    "phase09_soil_grid",
    "phase10_integration",
    "phase11_followup",
    "phase99_deliverables",
)


def _phase(module: str) -> Phase:
    loaded = importlib.import_module(f"mining_pipeline.phases.{module}")
    phase_class = next(
        value
        for value in vars(loaded).values()
        if isinstance(value, type)
        and issubclass(value, Phase)
        and value.__module__ == loaded.__name__
    )
    return phase_class()


def _context(tmp_path, *, dry_run: bool):
    return cast(
        Any,
        SimpleNamespace(
            dry_run=dry_run,
            register=[],
            phase_dir=lambda phase_id: tmp_path / "phases" / phase_id,
        ),
    )


@pytest.mark.parametrize("module", MODULES)
def test_a_dry_run_plans_without_processing_or_writing_products(tmp_path, module):
    phase = _phase(module)
    ctx = _context(tmp_path, dry_run=True)

    result = phase.run(ctx)
    report = phase.qaqc(ctx)

    assert result.status == "dry-run"
    assert result.messages == [
        f"Planned Phase {phase.id}; no inputs processed or scientific products written."
    ]
    assert result.outputs == []
    assert [(item.item, item.decision) for item in report.items] == [("Dry-run plan", Decision.NA)]
    written = [path for path in (tmp_path / "phases").rglob("*") if path.is_file()]
    assert written == []


@pytest.mark.parametrize("module", MODULES)
def test_prepare_creates_only_the_phase_directory(tmp_path, module):
    phase = _phase(module)

    phase.prepare(_context(tmp_path, dry_run=False))

    root = tmp_path / "phases" / phase.id
    assert root.is_dir()
    assert list(root.iterdir()) == []


@pytest.mark.parametrize("module", MODULES)
def test_phase_state_and_ingest_failures_come_from_the_shared_base(module):
    phase = _phase(module)

    assert phase.pending_notes() == ()
    assert phase.ingest_failures() == ()
    assert phase._gaps == [] and phase._sources == []


def test_a_real_run_delegates_to_execute_and_assess(tmp_path):
    class Probe(Phase):
        id = "98"
        name = "Probe"

        def execute(self, ctx, result: PhaseResult) -> None:
            path = ctx.phase_dir(self.id) / "01_Nested" / "product.txt"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("product", encoding="utf-8")
            result.add_output(path)

        def assess(self, ctx, report) -> None:
            report.add("Probe check", "Probe ran.", decision=Decision.PASS)

    ctx = _context(tmp_path, dry_run=False)
    phase = Probe()

    result = phase.run(ctx)
    report = phase.qaqc(ctx)

    assert result.status == "ok"
    assert [path.name for path in result.outputs] == ["product.txt"]
    assert [item.item for item in report.items] == ["Probe check"]
