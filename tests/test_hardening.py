"""Tests for the run-start hardening: path-length pre-flight + raw-integrity baseline."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import pytest

from mining_pipeline.core.datasets import winpath
from mining_pipeline.pipeline import (
    PathTooLongError,
    preflight_path_lengths,
    run_pipeline,
)

LOG = logging.getLogger("test")


# --------------------------------------------------------------------------- #
# winpath helpers
# --------------------------------------------------------------------------- #


def test_long_paths_enabled_returns_tristate():
    assert winpath.long_paths_enabled() in (True, False, None)


def test_overlength_paths_flags_only_long():
    drive = "C:/" if sys.platform == "win32" else "/"
    long_p = drive + "a" * 300
    short_p = drive + "x.txt"
    hits = winpath.overlength_paths([long_p, short_p], limit=260)
    assert hits, "expected the 300-char path to be flagged"
    assert all(length >= 260 for _, length in hits)
    assert all("x.txt" not in p for p, _ in hits)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows UNC path spelling")
def test_windows_long_path_preserves_unc_share():
    from mining_pipeline.core.datasets.paths import windows_long_path

    assert windows_long_path(Path(r"\\server\share\folder\file.tif"), resolve=False) == (
        r"\\?\UNC\server\share\folder\file.tif"
    )


# --------------------------------------------------------------------------- #
# path-length pre-flight
# --------------------------------------------------------------------------- #


def test_preflight_blocks_real_run_when_disabled(project):
    config, register, _tmp = project
    with pytest.raises(PathTooLongError):
        preflight_path_lengths(config, register, dry_run=False, logger=LOG, limit=10, enabled=False)


def test_preflight_blocks_dry_run_before_scaffold_writes(project):
    config, register, _tmp = project
    with pytest.raises(PathTooLongError, match="Refusing dry-run"):
        preflight_path_lengths(config, register, dry_run=True, logger=LOG, limit=10, enabled=False)


def test_preflight_skipped_when_enabled(project):
    config, register, _tmp = project
    # even with an impossibly small limit, long paths being enabled means no block
    assert (
        preflight_path_lengths(config, register, dry_run=False, logger=LOG, limit=10, enabled=True)
        == []
    )


def test_preflight_models_only_selected_phase_outputs(project):
    config, register, _tmp = project

    assert (
        preflight_path_lengths(
            config,
            register,
            dry_run=False,
            logger=LOG,
            selected_phases=["07"],
            limit=10,
            enabled=False,
        )
        == []
    )
    with pytest.raises(PathTooLongError):
        preflight_path_lengths(
            config,
            register,
            dry_run=False,
            logger=LOG,
            selected_phases=["00"],
            limit=10,
            enabled=False,
        )


# --------------------------------------------------------------------------- #
# raw-integrity baseline
# --------------------------------------------------------------------------- #


def test_first_real_run_has_no_baseline(raw_archive):
    config, register, _raw = raw_archive
    # no baseline yet -> integrity check is a no-op and the run proceeds
    manifest = run_pipeline(config, register, only=["00"], dry_run=False)
    assert manifest.stopped_at == ""


def test_changed_raw_inputs_stop_without_editing_frozen_source(raw_archive):
    from mining_pipeline.core.datasets.raw_guard import RawIntegrityError
    from mining_pipeline.engine.storage.run_manifest import load_run_manifest
    from mining_pipeline.engine.storage.run_storage import RunLayout

    config, register, raw_root = raw_archive
    first = run_pipeline(config, register, only=["00"])
    before = (config.runs_root / first.run_id / "run_manifest.json").read_bytes()
    source = next(raw_root.rglob("*.tif"))
    source.write_bytes(b"revised original input")
    # An archived source that changed without an exact RawIdentityTransition is drift, not a
    # new observation; the authorized path is covered in test_lifecycle_raw_gate.
    with pytest.raises(RawIntegrityError):
        run_pipeline(config, register, only=["00"], input_phase_runs={"00": first.run_id})
    assert (config.runs_root / first.run_id / "run_manifest.json").read_bytes() == before
    assert load_run_manifest(RunLayout(config.runs_root, first.run_id)).run_id == first.run_id


def test_resume_rejects_changed_raw_inputs_without_mutating_record(raw_archive):
    from mining_pipeline.pipeline import ResumeError

    config, register, raw_root = raw_archive
    first = run_pipeline(config, register, only=["00"])
    before = (config.runs_root / first.run_id / "run_manifest.json").read_bytes()
    source = next(raw_root.rglob("*.tif"))
    source.write_bytes(b"changed input")
    with pytest.raises(ResumeError, match="identity differs"):
        run_pipeline(config, register, only=["00"], run_id=first.run_id, resume=True)
    assert (config.runs_root / first.run_id / "run_manifest.json").read_bytes() == before
