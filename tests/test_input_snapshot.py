from __future__ import annotations

import os

from mining_pipeline.core.datasets import raw_guard
from mining_pipeline.engine.input_discovery import phase_input_candidates
from mining_pipeline.engine.input_snapshot import (
    InputCandidate,
    InputHashCache,
    InputStatus,
    build_input_snapshot,
)
from mining_pipeline.engine.phase_registry import phase_spec
from mining_pipeline.phases.phase00_archive import Phase00Archive


def test_snapshot_is_content_bound_and_cache_invalidates(tmp_path):
    source = tmp_path / "source.xlsx"
    source.write_bytes(b"first")
    cache_path = tmp_path / "hashes.sqlite3"

    with InputHashCache(cache_path) as cache:
        first = build_input_snapshot(
            "07",
            [InputCandidate("phase07_journal", str(source), source)],
            cache=cache,
        )
        repeated = build_input_snapshot(
            "07",
            [InputCandidate("phase07_journal", str(source), source)],
            cache=cache,
        )
    assert repeated == first
    assert first.entries[0].status is InputStatus.CONSUMED

    source.write_bytes(b"second")
    with InputHashCache(cache_path) as cache:
        changed = build_input_snapshot(
            "07",
            [InputCandidate("phase07_journal", str(source), source)],
            cache=cache,
        )
    assert changed.snapshot_sha256 != first.snapshot_sha256
    assert changed.entries[0].sha256 != first.entries[0].sha256


def test_hash_cache_does_not_reuse_unsafe_windows_metadata(tmp_path, monkeypatch):
    import mining_pipeline.engine.input_snapshot as snapshot_module

    source = tmp_path / "same-size.bin"
    source.write_bytes(b"AAAA")
    original_mtime = source.stat().st_mtime_ns
    cache_path = tmp_path / "hashes.sqlite3"
    monkeypatch.setattr(snapshot_module, "_SAFE_METADATA_CACHE_REUSE", False)

    with InputHashCache(cache_path) as cache:
        first, _size = cache.sha256(source)
    source.write_bytes(b"BBBB")
    os.utime(source, ns=(source.stat().st_atime_ns, original_mtime))
    with InputHashCache(cache_path) as cache:
        changed, _size = cache.sha256(source)

    assert changed != first


def test_snapshot_preserves_missing_and_excluded_inputs(tmp_path):
    excluded = tmp_path / "template.xlsx"
    excluded.write_bytes(b"template")
    with InputHashCache(tmp_path / "hashes.sqlite3") as cache:
        snapshot = build_input_snapshot(
            "06",
            [
                InputCandidate(
                    "phase06_pxrf",
                    str(excluded.parent),
                    excluded,
                    InputStatus.EXCLUDED,
                    "template workbook",
                ),
                InputCandidate(
                    "phase06_capture",
                    str(tmp_path / "missing"),
                    status=InputStatus.MISSING,
                    reason="configured directory does not exist",
                ),
            ],
            cache=cache,
        )

    assert {entry.status for entry in snapshot.entries} == {
        InputStatus.EXCLUDED,
        InputStatus.MISSING,
    }
    assert all(entry.reason for entry in snapshot.entries)


def test_phase00_inventory_covers_registered_sources_documents_and_manifest(raw_archive):
    config, register, raw_root = raw_archive
    supplement = raw_root / "unregistered" / "field-note.txt"
    supplement.parent.mkdir()
    supplement.write_bytes(b"supplement")
    unregistered = supplement.parent / "processed_export.tif"
    unregistered.write_bytes(b"unregistered processed raster")
    raw_index = raw_guard.registered_input_index(raw_root, register)

    candidates = phase_input_candidates(
        config,
        register,
        Phase00Archive(),
        raw_index=raw_index,
        dry_run=False,
    )
    consumed = {candidate.path.resolve() for candidate in candidates if candidate.path}

    assert supplement.resolve() in consumed
    assert config.manifest_path.resolve() in consumed
    assert {f"raw:{record.no:03d}" for record in register} <= {
        candidate.source_key for candidate in candidates
    }
    assert unregistered.resolve() not in consumed
    assert {
        path.resolve() for path in raw_guard.iter_files(raw_root) if path != unregistered
    } <= consumed


def test_phase00_snapshot_ignores_processed_exports_but_binds_registered_rasters(raw_archive):
    config, register, raw_root = raw_archive
    exported = raw_root / "unregistered_export.tif"
    exported.write_bytes(b"derived raster")

    def snapshot(cache):
        return build_input_snapshot(
            "00",
            phase_input_candidates(
                config,
                register,
                Phase00Archive(),
                raw_index=raw_guard.registered_input_index(raw_root, register),
                dry_run=False,
            ),
            cache=cache,
        )

    with InputHashCache(config.output_root / "test_hashes.sqlite3") as cache:
        original = snapshot(cache)
        exported.write_bytes(b"changed unregistered export")
        assert snapshot(cache) == original
        raster = next(path for path in raw_guard.iter_files(raw_root) if path.suffix == ".tif")
        raster.write_bytes(raster.read_bytes() + b"changed registered raster")
        assert snapshot(cache).snapshot_sha256 != original.snapshot_sha256


def test_phases_outside_the_archive_snapshot_only_their_configured_inputs(raw_archive):
    from mining_pipeline.phases.phase05_drone_lidar import Phase05DroneLidar

    config, register, raw_root = raw_archive
    raw_index = raw_guard.registered_input_index(raw_root, register)
    candidates = phase_input_candidates(
        config,
        register,
        Phase05DroneLidar(),
        raw_index=raw_index,
        dry_run=False,
    )

    assert candidates == ()
    assert all(
        not phase_spec(phase_id).consumes_raw_archive
        for phase_id in ("02", "05", "06", "07", "09", "11")
    )
