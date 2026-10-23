"""Tests for raw read-only enforcement and integrity verification."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from mining_pipeline.core.datasets import paths, raw_guard, run_artifacts
from mining_pipeline.core.datasets.raw_guard import RawReadOnlyError


def test_assert_not_raw_write(tmp_path):
    raw_root = tmp_path / "raw"
    raw_root.mkdir()
    # inside raw -> refused
    with pytest.raises(RawReadOnlyError):
        raw_guard.assert_not_raw_write(raw_root / "a" / "b.tif", raw_root)
    # outside raw -> allowed (no exception)
    raw_guard.assert_not_raw_write(tmp_path / "outputs" / "b.tif", raw_root)


def test_sha256_file_stable(tmp_path):
    f = tmp_path / "f.bin"
    f.write_bytes(b"hello world")
    digest = run_artifacts.sha256_file(f)
    # sha256("hello world")
    assert digest == "b94d27b9934d3e08a52e52d7da7dabfac484efe37a5380ee9088f7ace2efcde9"
    assert run_artifacts.sha256_file(f) == digest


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


def test_selected_source_integrity_does_not_hash_unprocessed_exports(tmp_path):
    source = tmp_path / "registered.tif"
    export = tmp_path / "unregistered_export.tif"
    source.write_bytes(b"registered source")
    export.write_bytes(b"derived export")
    checksums = raw_guard.build_checksum_records(tmp_path, files=(source,))
    expected = {record.relative_path: record.sha256 for record in checksums}
    assert set(expected) == {source.name}
    export.write_bytes(b"changed unregistered export")
    assert raw_guard.verify_against(tmp_path, expected, files=(source,)).ok
    source.unlink()
    missing = raw_guard.verify_against(tmp_path, expected, files=(source,))
    assert not missing.ok
    assert missing.missing == [source.name]


def test_archive_source_closure_keeps_registered_directory_and_raster_sidecars(tmp_path):
    from mining_pipeline.config import InputRecord

    raster = tmp_path / "surface.tif"
    world_file = tmp_path / "surface.tfw"
    geodatabase = tmp_path / "source.gdb"
    geodatabase.mkdir()
    table = geodatabase / "a00000001.gdbtable"
    readme = tmp_path / "README.txt"
    export = tmp_path / "unregistered_surface.tif"
    for path in (raster, world_file, table, readme, export):
        path.write_bytes(path.name.encode())
    records = [
        InputRecord(
            no=number,
            evidence_group="sources",
            filename=source.name,
            relative_path=source.name,
            file_type=kind,
            primary_phase="02",
        )
        for number, source, kind in (
            (1, raster, "raster"),
            (2, geodatabase, "file_geodatabase"),
        )
    ]
    assert set(raw_guard.archive_input_files(tmp_path, records)) == {
        raster,
        world_file,
        table,
        readme,
    }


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


def test_the_registered_boundary_resolves_once_for_every_operation(tmp_path):
    from mining_pipeline.config import InputRecord
    from mining_pipeline.core.magnetics.processing import (
        MagneticProcessingError,
        resolve_registered_support_paths,
    )

    boundary = tmp_path / "admin" / "license.gpkg"
    boundary.parent.mkdir()
    boundary.write_bytes(b"licence polygon")
    register = [
        InputRecord(
            no=7,
            evidence_group="admin",
            filename="license.gpkg",
            file_type="geopackage",
            primary_phase="01",
        )
    ]
    config = SimpleNamespace(raw_root=tmp_path, boundary=SimpleNamespace(input_no=7))

    assert raw_guard.registered_boundary_path(config, register) == boundary
    index = raw_guard.registered_input_index(tmp_path, register)
    assert raw_guard.registered_boundary_path(config, register, index=index) == boundary
    assert resolve_registered_support_paths(config, register) == (boundary, None)

    absent = SimpleNamespace(raw_root=tmp_path, boundary=SimpleNamespace(input_no=8))
    with pytest.raises(ValueError, match="the configured boundary input is absent"):
        raw_guard.registered_boundary_path(absent, register)
    with pytest.raises(MagneticProcessingError, match="boundary input is absent"):
        resolve_registered_support_paths(absent, register)
    boundary.unlink()
    with pytest.raises(raw_guard.RegisteredBoundaryError, match="does not resolve under"):
        raw_guard.registered_boundary_path(config, register)
    with pytest.raises(MagneticProcessingError, match="does not resolve under"):
        resolve_registered_support_paths(config, register)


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

    conftest._assert_writes_stay_inside(_Config(tmp_path / "raw"), tmp_path)

    escaped = tmp_path.parent / "not-the-workdir" / "raw"
    with pytest.raises(AssertionError, match="outside the temp workdir"):
        conftest._assert_writes_stay_inside(_Config(escaped), tmp_path)


def test_machine_specific_path_keys_cover_every_pinned_root():
    """Every path key an area config can pin must be dropped from the fixture's copy."""

    from tests import conftest

    areas = (*(conftest.REPO_ROOT / "config" / "areas").glob("*.json"),)
    areas += (*(conftest.BUDUUNKHAD_CONFIG_DIR / "areas").glob("*.json"),)
    for area in areas:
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
