from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from mining_pipeline.core.datasets import paths
from mining_pipeline.engine.storage import run_storage
from mining_pipeline.engine.storage.run_storage import (
    CURRENT_VIEW_FILENAME,
    RunLayout,
    SourcePhaseBinding,
    prepare_staging_phase,
    promote_phase_to_current,
    seal_and_finalize_phase,
)
from mining_pipeline.pipeline import RunManifest, _promote_phase_compatibility


def _sealed_phase(
    tmp_path: Path,
    run_id: str,
    phase_id: str,
    payload: str,
) -> tuple[RunLayout, tuple[run_storage.RunOutputArtifact, ...]]:
    layout = RunLayout(tmp_path / "runs", run_id)
    layout.initialize()
    stage = prepare_staging_phase(layout, phase_id)
    output = stage / "result.json"
    output.write_text(payload, encoding="utf-8")
    _finalized, _outputs, sealed = seal_and_finalize_phase(layout, phase_id, [output])
    return layout, sealed


def _current_record(root: Path) -> dict[str, Any]:
    return json.loads((root / CURRENT_VIEW_FILENAME).read_text(encoding="utf-8"))


def test_current_projection_copies_phase99_without_aliasing_the_sealed_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    regular, regular_artifacts = _sealed_phase(tmp_path, "regular-run", "04", "prospects")
    regular_source = regular.sealed_phase("04") / "result.json"
    regular_view = promote_phase_to_current(regular, "04", tmp_path / "regular", regular_artifacts)
    assert not os.path.samefile(regular_source, regular_view / "result.json")

    layout, artifacts = _sealed_phase(tmp_path, "source-run", "99", "package")
    source = layout.sealed_phase("99") / "result.json"
    monkeypatch.setattr(
        run_storage.os,
        "link",
        lambda *_args: (_ for _ in ()).throw(AssertionError("hard links are forbidden")),
    )
    copied = promote_phase_to_current(layout, "99", tmp_path / "current", artifacts)
    assert copied.joinpath("result.json").read_text(encoding="utf-8") == "package"
    assert not os.path.samefile(source, copied / "result.json")
    copied.joinpath("result.json").write_text("mutable", encoding="utf-8")
    assert source.read_text(encoding="utf-8") == "package"


def test_phase99_low_space_preflight_preserves_previous_current_view(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    current = tmp_path / "current"
    previous, previous_artifacts = _sealed_phase(tmp_path, "previous", "99", "previous")
    previous_view = promote_phase_to_current(previous, "99", current, previous_artifacts)
    previous_record = (current / CURRENT_VIEW_FILENAME).read_bytes()

    replacement, replacement_artifacts = _sealed_phase(tmp_path, "replacement", "99", "replacement")
    monkeypatch.setattr(run_storage, "_PHASE99_COMPATIBILITY_PREFLIGHT_MIN_BYTES", 0)
    monkeypatch.setattr(
        run_storage.shutil,
        "disk_usage",
        lambda _path: SimpleNamespace(free=0),
    )
    with pytest.raises(run_storage.RunStorageError, match="sealed package remains authoritative"):
        promote_phase_to_current(replacement, "99", current, replacement_artifacts)

    assert previous_view.joinpath("result.json").read_text(encoding="utf-8") == "previous"
    assert (current / CURRENT_VIEW_FILENAME).read_bytes() == previous_record
    assert not list(current.glob(".promote-*"))


def test_upstream_replacement_invalidates_transitive_current_descendants(tmp_path: Path):
    current = tmp_path / "current"
    phase01_old, artifacts01_old = _sealed_phase(tmp_path, "run-01-old", "01", "old")
    phase03, artifacts03 = _sealed_phase(tmp_path, "run-03", "03", "geology")
    phase04, artifacts04 = _sealed_phase(tmp_path, "run-04", "04", "prospects")

    promote_phase_to_current(phase01_old, "01", current, artifacts01_old)
    promote_phase_to_current(
        phase03,
        "03",
        current,
        artifacts03,
        (
            SourcePhaseBinding(
                phase_id="01",
                source_run_id="run-01-old",
                source_manifest_sha256="1" * 64,
                source_phase_sha256="2" * 64,
            ),
        ),
    )
    promote_phase_to_current(
        phase04,
        "04",
        current,
        artifacts04,
        {"03": "run-03"},
    )

    phase01_new, artifacts01_new = _sealed_phase(tmp_path, "run-01-new", "01", "new")
    promote_phase_to_current(phase01_new, "01", current, artifacts01_new)

    record = _current_record(current)
    assert record["format_version"] == "2.0.0"
    assert record["phases"] == {
        "01": {
            "artifact_inventory_sha256": record["phases"]["01"]["artifact_inventory_sha256"],
            "predecessors": {},
            "run_id": "run-01-new",
        }
    }
    assert not paths.phase_dir(current, "03").exists()
    assert not paths.phase_dir(current, "04").exists()
    assert phase03.sealed_phase("03").is_dir()
    assert phase04.sealed_phase("04").is_dir()


def test_legacy_current_view_rebuilds_from_first_known_lineage_node(tmp_path: Path):
    current = tmp_path / "current"
    phase00, artifacts00 = _sealed_phase(tmp_path, "legacy-run", "00", "raw")
    promote_phase_to_current(phase00, "00", current, artifacts00)
    record = _current_record(current)
    legacy_phases = record["phases"]
    for node in legacy_phases.values():
        del node["predecessors"]
    (current / CURRENT_VIEW_FILENAME).write_text(
        json.dumps({"format_version": "1.0.0", "phases": legacy_phases}),
        encoding="utf-8",
    )

    phase01, artifacts01 = _sealed_phase(tmp_path, "new-run", "01", "audit")
    promote_phase_to_current(phase01, "01", current, artifacts01)

    upgraded = _current_record(current)
    assert upgraded["format_version"] == "2.0.0"
    assert set(upgraded["phases"]) == {"01"}
    assert upgraded["phases"]["01"]["run_id"] == "new-run"
    assert not paths.phase_dir(current, "00").exists()
    assert phase00.sealed_phase("00").is_dir()


def test_replacing_legacy_upstream_conservatively_invalidates_later_phases(
    tmp_path: Path,
):
    current = tmp_path / "current"
    legacy: dict[str, tuple[RunLayout, tuple[run_storage.RunOutputArtifact, ...]]] = {}
    for phase_id in ("00", "01", "03"):
        layout, artifacts = _sealed_phase(
            tmp_path,
            f"legacy-{phase_id}",
            phase_id,
            phase_id,
        )
        legacy[phase_id] = (layout, artifacts)
        promote_phase_to_current(layout, phase_id, current, artifacts)
    record = _current_record(current)
    legacy_nodes = record["phases"]
    for node in legacy_nodes.values():
        del node["predecessors"]
    (current / CURRENT_VIEW_FILENAME).write_text(
        json.dumps({"format_version": "1.0.0", "phases": legacy_nodes}),
        encoding="utf-8",
    )

    replacement, artifacts = _sealed_phase(tmp_path, "replacement-00", "00", "new")
    promote_phase_to_current(replacement, "00", current, artifacts)

    upgraded = _current_record(current)
    assert set(upgraded["phases"]) == {"00"}
    assert upgraded["phases"]["00"]["run_id"] == "replacement-00"
    assert not paths.phase_dir(current, "01").exists()
    assert not paths.phase_dir(current, "03").exists()
    assert legacy["01"][0].sealed_phase("01").is_dir()
    assert legacy["03"][0].sealed_phase("03").is_dir()


def test_first_downstream_promotion_does_not_freeze_unknown_legacy_lineage(
    tmp_path: Path,
):
    current = tmp_path / "current"
    legacy_layouts: list[RunLayout] = []
    for phase_id in ("00", "01", "03"):
        layout, artifacts = _sealed_phase(tmp_path, f"legacy-{phase_id}", phase_id, phase_id)
        legacy_layouts.append(layout)
        promote_phase_to_current(layout, phase_id, current, artifacts)
    record = _current_record(current)
    for node in record["phases"].values():
        del node["predecessors"]
    (current / CURRENT_VIEW_FILENAME).write_text(
        json.dumps({"format_version": "1.0.0", "phases": record["phases"]}),
        encoding="utf-8",
    )

    downstream, artifacts = _sealed_phase(tmp_path, "new-08", "08", "orientation")
    promote_phase_to_current(downstream, "08", current, artifacts)

    upgraded = _current_record(current)
    assert set(upgraded["phases"]) == {"08"}
    assert all(layout.run_dir.is_dir() for layout in legacy_layouts)
    for phase_id in ("00", "01", "03"):
        assert not paths.phase_dir(current, phase_id).exists()


def test_graph_invalidation_rolls_back_all_views_when_record_write_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    current = tmp_path / "current"
    phase01_old, artifacts01_old = _sealed_phase(tmp_path, "run-old", "01", "old")
    phase03, artifacts03 = _sealed_phase(tmp_path, "run-child", "03", "child")
    promote_phase_to_current(phase01_old, "01", current, artifacts01_old)
    promote_phase_to_current(
        phase03,
        "03",
        current,
        artifacts03,
        {"01": "run-old"},
    )
    previous_record = (current / CURRENT_VIEW_FILENAME).read_bytes()
    previous_files = {
        phase_id: {
            path.relative_to(paths.phase_dir(current, phase_id)).as_posix(): path.read_bytes()
            for path in paths.phase_dir(current, phase_id).rglob("*")
            if path.is_file()
        }
        for phase_id in ("01", "03")
    }

    def fail_record(*_args: object, **_kwargs: object) -> None:
        raise OSError("injected graph metadata failure")

    monkeypatch.setattr(run_storage, "_record_current_view", fail_record)
    phase01_new, artifacts01_new = _sealed_phase(tmp_path, "run-new", "01", "new")
    with pytest.raises(OSError, match="injected graph metadata failure"):
        promote_phase_to_current(phase01_new, "01", current, artifacts01_new)

    assert (current / CURRENT_VIEW_FILENAME).read_bytes() == previous_record
    for phase_id, expected in previous_files.items():
        phase_root = paths.phase_dir(current, phase_id)
        assert {
            path.relative_to(phase_root).as_posix(): path.read_bytes()
            for path in phase_root.rglob("*")
            if path.is_file()
        } == expected
    assert not list(current.glob(".promote-*"))
    assert not list(current.glob(".previous-*"))


def test_compatibility_projection_failure_does_not_invalidate_sealed_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    layout, artifacts = _sealed_phase(tmp_path, "sealed-run", "04", "prospects")
    manifest = RunManifest(
        run_id="sealed-run",
        started_at="2026-08-21T00:00:00+00:00",
        dry_run=False,
        override=False,
        selected_phases=["04"],
    )

    def reject_projection(*_args: object, **_kwargs: object) -> None:
        raise run_storage.RunStorageError("active predecessor comes from another run")

    monkeypatch.setattr("mining_pipeline.pipeline.promote_phase_to_current", reject_projection)
    result = _promote_phase_compatibility(
        layout,
        "04",
        artifacts,
        {"03": "historical-source"},
        config=cast(Any, SimpleNamespace(output_root=tmp_path / "current")),
        manifest=manifest,
        logger=logging.getLogger("test-current-projection"),
    )

    assert result is None
    assert layout.sealed_phase("04").is_dir()
    assert manifest.error == ""
    assert len(manifest.warnings) == 1
    assert "sealed successfully" in manifest.warnings[0]
