"""Tests for raw read-only enforcement and integrity verification."""

from __future__ import annotations

from pathlib import Path

import pytest

import mining_pipeline
from mining_pipeline.core import raw_guard
from mining_pipeline.core.raw_guard import RawReadOnlyError


def test_open_raw_refuses_write_modes(tmp_path):
    f = tmp_path / "raw.bin"
    f.write_bytes(b"abc")
    # read is fine
    with raw_guard.open_raw(f, "rb") as fh:
        assert fh.read() == b"abc"
    for mode in ("w", "wb", "a", "r+", "x"):
        with pytest.raises(RawReadOnlyError):
            raw_guard.open_raw(f, mode)


def test_open_raw_enforces_root(tmp_path):
    raw_root = tmp_path / "raw"
    raw_root.mkdir()
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"x")
    with pytest.raises(RawReadOnlyError):
        raw_guard.open_raw(outside, "rb", raw_root=raw_root)


def test_assert_not_raw_write(tmp_path):
    raw_root = tmp_path / "raw"
    raw_root.mkdir()
    # inside raw -> refused
    with pytest.raises(RawReadOnlyError):
        raw_guard.assert_not_raw_write(raw_root / "a" / "b.tif", raw_root)
    # outside raw -> allowed (no exception)
    raw_guard.assert_not_raw_write(tmp_path / "outputs" / "b.tif", raw_root)


def test_compute_sha256_stable(tmp_path):
    f = tmp_path / "f.bin"
    f.write_bytes(b"hello world")
    digest = raw_guard.compute_sha256(f)
    # sha256("hello world")
    assert digest == "b94d27b9934d3e08a52e52d7da7dabfac484efe37a5380ee9088f7ace2efcde9"
    assert raw_guard.compute_sha256(f) == digest


def test_build_and_verify_checksums(tmp_path):
    raw_root = tmp_path / "raw"
    (raw_root / "g").mkdir(parents=True)
    a = raw_root / "g" / "a.txt"
    b = raw_root / "g" / "b.txt"
    a.write_text("alpha")
    b.write_text("beta")

    records = raw_guard.build_checksum_records(raw_root)
    assert {r.filename for r in records} == {"a.txt", "b.txt"}
    expected = {r.relative_path: r.sha256 for r in records}

    # unchanged -> ok
    assert raw_guard.verify_against(raw_root, expected).ok

    # modify a file -> mismatch detected, integrity fails
    a.write_text("ALPHA-CHANGED")
    result = raw_guard.verify_against(raw_root, expected)
    assert not result.ok
    assert "g/a.txt" in result.mismatched

    # remove a file -> missing detected
    b.unlink()
    result2 = raw_guard.verify_against(raw_root, expected)
    assert "g/b.txt" in result2.missing


def test_fixtures_refuse_to_write_outside_their_temp_workdir(tmp_path):
    """The synthetic fixtures must never resolve a write root onto a real archive.

    On 2026-08-12 a pinned ``paths.raw_archive`` survived into the fixture's config copy, so the
    ``raw_archive`` fixture wrote 79 placeholder files over the real Buduunkhad archive. Read-only
    enforcement did not catch it: ``assert_not_raw_write`` guards the pipeline, and this write came
    from the test suite. The containment assertion is what closes that path, so it is worth a test
    of its own.
    """

    from tests import conftest

    class _Config:
        def __init__(self, raw_root):
            self.raw_root = raw_root
            self.output_root = tmp_path / "out"
            self.runs_root = tmp_path / "runs"
            self.evidence_root = tmp_path / "evidence"
            self.results_root = tmp_path / "results"

    conftest._assert_writes_stay_inside(_Config(tmp_path / "raw"), tmp_path)

    escaped = tmp_path.parent / "not-the-workdir" / "raw"
    with pytest.raises(AssertionError, match="outside the temp workdir"):
        conftest._assert_writes_stay_inside(_Config(escaped), tmp_path)


def test_machine_specific_path_keys_cover_every_pinned_root():
    """Every path key an area config can pin must be dropped from the fixture's copy."""

    import yaml

    from tests import conftest

    for area in (conftest.REPO_ROOT / "config" / "areas").glob("*.yaml"):
        pinned = (yaml.safe_load(area.read_text(encoding="utf-8")) or {}).get("paths") or {}
        absolute = {
            key
            for key, value in pinned.items()
            if isinstance(value, str) and Path(value).is_absolute()
        }
        assert absolute <= set(conftest._MACHINE_SPECIFIC_PATH_KEYS), (
            f"{area.name} pins an absolute path the fixtures do not strip: "
            f"{sorted(absolute - set(conftest._MACHINE_SPECIFIC_PATH_KEYS))}"
        )


def test_every_basename_index_call_scopes_itself_to_the_register():
    """An unscoped call refuses an archive because two folders share a README.

    ``unique_basename_index`` exists to bind *registered* inputs unambiguously, but its default
    demands uniqueness across every file in the tree. Nergui Undur ships a per-file passport beside
    each input and a README in several subject folders, so one unscoped call site was enough to
    refuse the whole archive - and it was missed twice because it sat below a truncated grep.
    """

    import re

    package = Path(mining_pipeline.__file__).parent
    unscoped: list[str] = []
    for module in sorted(package.rglob("*.py")):
        if module.name == "raw_guard.py":
            continue  # the definition and its own docstring
        text = module.read_text(encoding="utf-8")
        for match in re.finditer(r"unique_basename_index\((.*?)\)\s*\)?", text, re.S):
            args = match.group(1)
            if "required" not in args:
                line = text[: match.start()].count("\n") + 1
                unscoped.append(f"{module.relative_to(package).as_posix()}:{line}")

    assert not unscoped, (
        "unique_basename_index called without required=; a shared README would refuse the "
        f"archive at: {', '.join(unscoped)}"
    )
