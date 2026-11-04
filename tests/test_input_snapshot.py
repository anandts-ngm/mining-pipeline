from __future__ import annotations

import os

from mining_pipeline.engine.input_snapshot import (
    InputCandidate,
    InputHashCache,
    InputStatus,
    build_input_snapshot,
)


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
