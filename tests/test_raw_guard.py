"""Tests for raw read-only enforcement and integrity verification."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import mining_pipeline
from mining_pipeline.core.datasets import paths, raw_guard, run_artifacts
from mining_pipeline.core.datasets.raw_guard import RawReadOnlyError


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


@pytest.mark.parametrize("kind", ["file", "parent", "broken"])
def test_artifact_checks_preserve_links_until_they_are_inspected(tmp_path, kind):
    root = tmp_path / "package"
    root.mkdir()
    target = root / "target"
    target.mkdir()
    (target / "data.txt").write_bytes(b"source bytes")
    link = root / "link"
    destination = target if kind == "parent" else target / "data.txt"
    if kind == "broken":
        destination = target / "missing.txt"
    try:
        link.symlink_to(destination, target_is_directory=kind == "parent")
    except OSError as exc:
        pytest.skip(f"operating system cannot create the required symlink: {exc}")
    candidate = link / "not-yet-created.txt" if kind == "parent" else link

    assert run_artifacts.has_symlink_component(candidate)
    with pytest.raises(run_artifacts.ArtifactSealError, match="symlink"):
        run_artifacts.require_regular_file_under(root, candidate, description="test artifact")
    assert (target / "data.txt").read_bytes() == b"source bytes"
    assert not run_artifacts.has_symlink_component(target / "data.txt")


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


def test_checksum_inventory_includes_extended_length_paths(tmp_path):
    raw_root = tmp_path / "raw"
    deep = raw_root
    while len(str(deep / "source.bin")) <= 280:
        deep /= "received_package_with_a_long_descriptive_folder_name"
    paths.make_long_dirs(deep)
    source = deep / "source.bin"
    with paths.accessible_path(source).open("wb") as stream:
        stream.write(b"complete archive member")
    assert paths.accessible_path(source, resolve=False).read_bytes() == b"complete archive member"

    records = raw_guard.build_checksum_records(raw_root)

    assert [record.relative_path for record in records] == [source.relative_to(raw_root).as_posix()]
    assert records[0].size_bytes == len(b"complete archive member")


def test_registered_exact_path_resolves_amid_duplicate_basenames(tmp_path):
    from mining_pipeline.config import InputRecord

    first = tmp_path / "day1" / "license.gpkg"
    second = tmp_path / "day2" / "license.gpkg"
    first.parent.mkdir()
    second.parent.mkdir()
    first.write_bytes(b"authoritative")
    second.write_bytes(b"later copy")
    record = InputRecord(
        no=1,
        evidence_group="boundary",
        filename="license.gpkg",
        relative_path="day1/license.gpkg",
        file_type="geopackage",
        primary_phase="01",
    )

    assert raw_guard.registered_input_index(tmp_path, [record]) == {"license.gpkg": first}


def test_registered_file_geodatabase_is_one_directory_dataset(tmp_path):
    from mining_pipeline.config import InputRecord

    geodatabase = tmp_path / "gis" / "project.gdb"
    geodatabase.mkdir(parents=True)
    table = geodatabase / "a00000001.gdbtable"
    index = geodatabase / "a00000001.gdbtablx"
    table.write_bytes(b"boundary features")
    index.write_bytes(b"index")
    record = InputRecord(
        no=1,
        evidence_group="boundary",
        filename="project.gdb",
        relative_path="gis/project.gdb",
        file_type="file_geodatabase",
        primary_phase="01",
    )

    assert raw_guard.registered_input_index(tmp_path, [record]) == {"project.gdb": geodatabase}
    assert raw_guard.dataset_size_bytes(geodatabase) == len(b"boundary featuresindex")
    before = raw_guard.compute_dataset_sha256(geodatabase)
    table.write_bytes(b"changed boundary features")
    assert raw_guard.compute_dataset_sha256(geodatabase) != before


def test_registered_legacy_duplicates_must_be_content_identical(tmp_path):
    from mining_pipeline.config import InputRecord

    original = tmp_path / "geology" / "unit.shp"
    duplicate = tmp_path / "geology" / "copy (1)" / "unit.shp"
    original.parent.mkdir()
    duplicate.parent.mkdir()
    original.write_bytes(b"same geological feature")
    duplicate.write_bytes(original.read_bytes())
    record = InputRecord(
        no=1,
        evidence_group="geology",
        filename="unit.shp",
        file_type="vector",
        primary_phase="03",
    )

    assert raw_guard.registered_input_index(tmp_path, [record]) == {"unit.shp": original}

    duplicate.write_bytes(b"conflicting geological feature")
    with pytest.raises(raw_guard.RawIntegrityError, match="byte-different candidate paths"):
        raw_guard.registered_input_index(tmp_path, [record])


def test_required_basename_index_omits_unregistered_unique_files(tmp_path):
    selected = tmp_path / "selected" / "license.gpkg"
    supplementary = tmp_path / "notes" / "readme.txt"
    selected.parent.mkdir()
    supplementary.parent.mkdir()
    selected.write_bytes(b"authoritative")
    supplementary.write_bytes(b"supplementary")

    assert raw_guard.unique_basename_index(tmp_path, required={selected.name}) == {
        selected.name: selected
    }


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

    from tests import conftest

    for area in (conftest.REPO_ROOT / "config" / "areas").glob("*.json"):
        pinned = json.loads(area.read_text(encoding="utf-8")).get("paths") or {}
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
