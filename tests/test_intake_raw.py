"""Raw-data intake: what a pull takes, where it files it, and that the archive is only added to."""

from __future__ import annotations

import csv
import json
import os
import sqlite3
import zipfile
from datetime import date
from pathlib import Path, PurePosixPath

import numpy as np
import pytest
from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.core.intake import drivefs, file_types
from mining_pipeline.core.intake.mapping import IntakeMapping, load_mapping
from mining_pipeline.core.intake.raw_pull import (
    IntakeError,
    Retry,
    carry_out,
    plan_pull,
    refuse_inside_archive,
    summary,
    write_plan,
)

TODAY = date(2026, 11, 4)
NO_WAIT = Retry(attempts=3, pause_s=0.0, sleep=lambda _: None)


def _write(path: Path, data: bytes | str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        data = data.encode("utf-8")
    path.write_bytes(data)
    return path


def _tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _mapping(tmp_path: Path, **overrides) -> IntakeMapping:
    document = {
        "format_version": "1.0.0",
        "label": "TEST",
        "source": {"root": str(tmp_path / "drive"), "drive_path": "Contractor/Delivery"},
        "archive": {"root": str(tmp_path / "archive"), "manifest_folder": "0. Governance"},
        "skip_folders": ["restrict"],
        "routes": [
            {"source": "Magnetics", "destination": "5. Geophysics/5.1 Magnetics/Raw"},
            {"source": "Magnetics/Grids", "destination": "5. Geophysics/5.1 Magnetics/Grids"},
            {"source": "Geology", "destination": "3. Field Geology"},
            {"source": "99. Archive", "archive_copies": True},
        ],
        "rules": [
            {
                "match": "Magnetics/Compiled/**",
                "take": False,
                "classification": "processed",
                "reason": "compiled table",
            },
            {"match": "**", "take": True, "classification": "raw", "reason": "field record"},
        ],
    } | overrides
    path = tmp_path / "mapping.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return load_mapping(path)


@pytest.fixture
def layout(tmp_path: Path) -> tuple[Path, Path]:
    drive, archive = tmp_path / "drive", tmp_path / "archive"
    _write(drive / "Magnetics/Base/base_0802.txt", "time,nT\n1,58750.1\n")
    _write(drive / "Magnetics/Compiled/tmi.csv", "x,y,nT\n")
    _write(drive / "Magnetics/Report.pdf", b"%PDF-1.7")
    _write(drive / "Magnetics/photo.JPG", b"\xff\xd8")
    _write(drive / "Magnetics/register.gsheet", '{"doc_id": "1abc"}')
    _write(drive / "Magnetics/desktop.ini", "[.ShellClassInfo]")
    _write(drive / "Magnetics/Base/empty.csv", b"")
    _write(drive / "Unrouted/notes.csv", "a\n")
    _write(drive / "Restricted Personal/salaries.xlsx", b"PK")
    _write(archive / "README.txt", "archive\n")
    return drive, archive


def _row(plan, relative: str):
    return next(row for row in plan.rows if row.relative == PurePosixPath(relative))


def test_mapping_routes_by_longest_folder_and_takes_the_first_matching_rule(tmp_path):
    mapping = _mapping(tmp_path)
    grid = PurePosixPath("magnetics/grids/tmi.grd")
    route = mapping.route(grid)
    assert route is not None and route.destination == "5. Geophysics/5.1 Magnetics/Grids"
    assert mapping.destination(grid, route) == PurePosixPath(
        "5. Geophysics/5.1 Magnetics/Grids/tmi.grd"
    )
    assert mapping.route(PurePosixPath("Elsewhere/x.csv")) is None
    assert mapping.disposition(PurePosixPath("Magnetics/Compiled/x.csv")).take is False
    assert mapping.disposition(PurePosixPath("Magnetics/Base/x.txt")).classification == "raw"


@pytest.mark.parametrize(
    ("routes", "message"),
    [
        ([{"source": "a", "destination": "b", "archive_copies": True}], "either names"),
        ([{"source": "a"}], "either names"),
        ([{"source": "../a", "destination": "b"}], "relative path"),
        ([{"source": "a", "destination": "C:/b"}], "relative path"),
        ([{"source": "a", "destination": "b"}, {"source": "A", "destination": "c"}], "same"),
    ],
)
def test_mapping_refuses_routes_that_cannot_be_followed(tmp_path, routes, message):
    with pytest.raises(ValueError, match=message):
        _mapping(tmp_path, routes=routes)


def test_mapping_refuses_duplicate_and_unknown_keys(tmp_path):
    path = tmp_path / "mapping.json"
    path.write_text('{"format_version": "1.0.0", "label": "A", "label": "B"}', encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate key"):
        load_mapping(path)
    with pytest.raises(ValueError, match="Extra inputs"):
        _mapping(tmp_path, colour="blue")


def test_a_plan_classifies_every_file_and_writes_nothing_to_the_archive(tmp_path, layout):
    drive, archive = layout
    before = _tree(archive)
    plan = plan_pull(_mapping(tmp_path), retry=NO_WAIT)
    assert _tree(archive) == before

    base = _row(plan, "Magnetics/Base/base_0802.txt")
    assert (base.action, base.classification) == ("would-pull", "raw")
    assert base.destination == PurePosixPath("5. Geophysics/5.1 Magnetics/Raw/Base/base_0802.txt")
    assert len(base.sha256) == 64
    compiled = _row(plan, "Magnetics/Compiled/tmi.csv")
    assert (compiled.action, compiled.classification, compiled.sha256) == (
        "skipped",
        "processed",
        "",
    )
    assert _row(plan, "Magnetics/Report.pdf").reason == "PDF"
    assert _row(plan, "Magnetics/photo.JPG").classification == "excluded-type"
    assert "Google-native stub" in _row(plan, "Magnetics/register.gsheet").reason
    assert "system" in _row(plan, "Magnetics/desktop.ini").reason
    assert _row(plan, "Magnetics/Base/empty.csv").reason == "empty file: it holds no data"
    assert _row(plan, "Unrouted/notes.csv").classification == "unrouted"
    assert [folder.as_posix() for folder, _ in plan.skipped_folders] == ["Restricted Personal"]
    assert not any(row.relative.parts[0] == "Restricted Personal" for row in plan.rows)

    written = write_plan(plan, tmp_path / "work", today=TODAY)
    with written["plan"].open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert rows[0]["classification"] == "skipped-folder"
    pulled = next(row for row in rows if row["action"] == "would-pull")
    assert pulled["drive_relative_path"] == r"Contractor\Delivery\Magnetics\Base\base_0802.txt"
    assert pulled["local_path"] == r"5. Geophysics\5.1 Magnetics\Raw\Base\base_0802.txt"
    report = json.loads(written["summary"].read_text(encoding="utf-8"))
    assert report["by_action"]["would-pull"]["files"] == 1
    assert report["google_native_stubs"] == [
        {"path": "Magnetics/register.gsheet", "drive_id": None, "exported_as": None}
    ]


def test_content_already_held_is_not_filed_again_and_archive_only_files_are_listed(
    tmp_path, layout
):
    drive, archive = layout
    _write(
        archive / "elsewhere/renamed_base.txt",
        (drive / "Magnetics/Base/base_0802.txt").read_bytes(),
    )
    _write(archive / "5. Geophysics/5.1 Magnetics/Raw/Base/base_0801.txt", "only in the archive\n")
    plan = plan_pull(_mapping(tmp_path), retry=NO_WAIT)
    base = _row(plan, "Magnetics/Base/base_0802.txt")
    assert base.action == "held"
    assert "identical (sha256) to elsewhere/renamed_base.txt" in base.reason
    assert [item["archive_path"] for item in plan.archive_only] == [
        "5. Geophysics/5.1 Magnetics/Raw/Base/base_0801.txt"
    ]
    assert carry_out(plan, tmp_path / "staging", today=TODAY) is None


def test_a_destination_holding_other_bytes_stops_the_pull_before_anything_is_written(
    tmp_path, layout
):
    drive, archive = layout
    _write(drive / "Geology/obs.csv", "id,rock\n1,granite\n")
    _write(archive / "5. Geophysics/5.1 Magnetics/Raw/Base/base_0802.txt", "older dump\n")
    before = _tree(archive)
    plan = plan_pull(_mapping(tmp_path), retry=NO_WAIT)
    assert [row.relative.name for row in plan.blocking] == ["base_0802.txt"]
    assert "DESTINATION HOLDS DIFFERENT BYTES" in plan.blocking[0].reason
    with pytest.raises(IntakeError, match="nothing was written"):
        carry_out(plan, tmp_path / "staging", today=TODAY)
    assert _tree(archive) == before


def test_bytes_held_elsewhere_are_held_even_where_the_destination_holds_other_bytes(
    tmp_path, layout
):
    drive, archive = layout
    _write(archive / "5. Geophysics/5.1 Magnetics/Raw/Base/base_0802.txt", "older dump\n")
    _write(
        archive / "5. Geophysics/5.1 Magnetics/Raw/Base/base_0802 (2026-11-02).txt",
        (drive / "Magnetics/Base/base_0802.txt").read_bytes(),
    )
    plan = plan_pull(_mapping(tmp_path), retry=NO_WAIT)
    base = _row(plan, "Magnetics/Base/base_0802.txt")
    assert base.action == "held" and not plan.blocking
    assert "its destination holds other bytes under this name" in base.reason
    assert "identical (sha256) to 5. Geophysics/5.1 Magnetics/Raw/Base/base_0802 (2026-11-02)" in (
        base.reason
    )


def test_a_changed_file_can_be_filed_beside_its_earlier_version_under_a_dated_name(
    tmp_path, layout
):
    drive, archive = layout
    earlier = _write(archive / "5. Geophysics/5.1 Magnetics/Raw/Base/base_0802.txt", "older\n")
    for suffix, data in ((".shp", b"shp"), (".dbf", b"dbf")):
        _write(drive / f"Geology/contacts{suffix}", data)
        _write(archive / f"3. Field Geology/contacts{suffix}", data + b" older")
    mapping = _mapping(tmp_path, changed_files="dated-version")
    plan = plan_pull(mapping, retry=NO_WAIT, today=TODAY)
    base = _row(plan, "Magnetics/Base/base_0802.txt")
    assert base.action == "would-pull"
    assert base.destination == PurePosixPath(
        "5. Geophysics/5.1 Magnetics/Raw/Base/base_0802 (2026-11-04).txt"
    )
    assert "base_0802.txt holds other bytes" in base.reason
    # A dataset is never renamed file by file, so its change still stops the pull.
    assert {row.relative.name for row in plan.blocking} == {"contacts.shp", "contacts.dbf"}

    (archive / "3. Field Geology/contacts.shp").unlink()
    (archive / "3. Field Geology/contacts.dbf").unlink()
    plan = plan_pull(mapping, retry=NO_WAIT, today=TODAY)
    carry_out(plan, tmp_path / "staging", today=TODAY)
    assert earlier.read_text(encoding="utf-8") == "older\n"
    dated = archive / "5. Geophysics/5.1 Magnetics/Raw/Base/base_0802 (2026-11-04).txt"
    assert dated.read_bytes() == (drive / "Magnetics/Base/base_0802.txt").read_bytes()
    again = plan_pull(mapping, retry=NO_WAIT, today=TODAY)
    assert _row(again, "Magnetics/Base/base_0802.txt").action == "held"

    (drive / "Magnetics/Base/base_0802.txt").write_text("a third version\n", encoding="utf-8")
    third = plan_pull(mapping, retry=NO_WAIT, today=TODAY)
    assert "WHICH ALSO HOLDS DIFFERENT BYTES" in _row(third, "Magnetics/Base/base_0802.txt").reason
    assert third.blocking


@pytest.mark.parametrize(
    ("name", "dated"),
    [
        ("collar.xlsx", "collar (2026-11-04).xlsx"),
        ("Shift Report.gsheet.xlsx", "Shift Report (2026-11-04).gsheet.xlsx"),
        ("dem.tif.aux.xml", "dem (2026-11-04).tif.aux.xml"),
        ("Drilling log", "Drilling log (2026-11-04)"),
        ("Vanta_143.4-152.4m", "Vanta_143.4-152.4m (2026-11-04)"),
    ],
)
def test_a_dated_name_keeps_the_file_type_at_the_end(name, dated):
    from mining_pipeline.core.intake.raw_pull import dated_name

    assert dated_name(PurePosixPath("a", name), TODAY) == PurePosixPath("a", dated)


def test_google_native_files_exported_by_hand_are_filed_in_place_of_their_stubs(tmp_path, layout):
    drive, archive = layout
    exports = tmp_path / "exports"
    export = _write(exports / "Magnetics/register.gsheet.xlsx", b"PK exported sheet")
    plan = plan_pull(_mapping(tmp_path), retry=NO_WAIT, exports=exports)
    filed = _row(plan, "Magnetics/register.gsheet.xlsx")
    assert filed.action == "would-pull"
    assert filed.destination == PurePosixPath(
        "5. Geophysics/5.1 Magnetics/Raw/register.gsheet.xlsx"
    )
    assert filed.reason.startswith("Google-native .gsheet (Drive id not resolved) exported by hand")
    assert "taken as register.gsheet.xlsx" in _row(plan, "Magnetics/register.gsheet").reason
    assert summary(plan)["google_native_stubs"] == [
        {
            "path": "Magnetics/register.gsheet",
            "drive_id": None,
            "exported_as": "register.gsheet.xlsx",
        }
    ]
    carry_out(plan, tmp_path / "staging", today=TODAY)
    target = archive / "5. Geophysics/5.1 Magnetics/Raw/register.gsheet.xlsx"
    assert target.read_bytes() == export.read_bytes()

    _write(exports / "Magnetics/unknown.gsheet.xlsx", b"PK")
    with pytest.raises(IntakeError, match="names no Google-native file"):
        plan_pull(_mapping(tmp_path), retry=NO_WAIT, exports=exports)


def test_carrying_out_adds_verified_copies_and_an_exclusive_manifest(tmp_path, layout):
    drive, archive = layout
    source = drive / "Magnetics/Base/base_0802.txt"
    os.utime(source, (1_700_000_000, 1_700_000_000))
    before = _tree(archive)
    plan = plan_pull(_mapping(tmp_path), retry=NO_WAIT)
    manifest = carry_out(plan, tmp_path / "work" / "staging", today=TODAY)
    assert manifest == archive / "0. Governance" / "PULL_MANIFEST_2026-11-04_TEST.csv"
    assert manifest is not None
    target = archive / "5. Geophysics/5.1 Magnetics/Raw/Base/base_0802.txt"
    assert target.read_bytes() == source.read_bytes()
    assert target.stat().st_mtime == pytest.approx(1_700_000_000)
    after = _tree(archive)
    assert {name: data for name, data in after.items() if name in before} == before
    assert set(after) - set(before) == {
        "5. Geophysics/5.1 Magnetics/Raw/Base/base_0802.txt",
        "0. Governance/PULL_MANIFEST_2026-11-04_TEST.csv",
    }
    with manifest.open(encoding="utf-8-sig", newline="") as stream:
        rows = {row["drive_relative_path"]: row for row in csv.DictReader(stream)}
    pulled = rows[r"Contractor\Delivery\Magnetics\Base\base_0802.txt"]
    assert (pulled["action"], pulled["size_bytes"]) == ("pulled", str(source.stat().st_size))
    assert rows[r"Contractor\Delivery\Magnetics\Report.pdf"]["action"] == "skipped"
    assert not (tmp_path / "work" / "staging" / "Magnetics/Base/base_0802.txt").exists()

    again = plan_pull(_mapping(tmp_path), retry=NO_WAIT)
    assert _row(again, "Magnetics/Base/base_0802.txt").action == "held"
    assert "already at its destination" in _row(again, "Magnetics/Base/base_0802.txt").reason
    assert carry_out(again, tmp_path / "work" / "staging", today=TODAY) is None

    _write(drive / "Magnetics/Base/base_0803.txt", "time,nT\n2,58751.0\n")
    later = plan_pull(_mapping(tmp_path), retry=NO_WAIT)
    second = carry_out(later, tmp_path / "work" / "staging", today=TODAY)
    assert second == archive / "0. Governance" / "PULL_MANIFEST_2026-11-04_TEST_2.csv"
    assert manifest.read_bytes() == after["0. Governance/PULL_MANIFEST_2026-11-04_TEST.csv"]


def test_a_source_changed_after_planning_stops_the_pull_and_the_manifest_says_where(
    tmp_path, layout
):
    drive, archive = layout
    _write(drive / "Magnetics/Base/base_0803.txt", "time,nT\n2,58751.0\n")
    plan = plan_pull(_mapping(tmp_path), retry=NO_WAIT)
    (drive / "Magnetics/Base/base_0803.txt").write_text("time,nT\n2,99999.0\n", encoding="utf-8")
    with pytest.raises(IntakeError, match="changed since the plan hashed it"):
        carry_out(plan, tmp_path / "staging", today=TODAY)
    manifest = archive / "0. Governance" / "PULL_MANIFEST_2026-11-04_TEST.csv"
    with manifest.open(encoding="utf-8-sig", newline="") as stream:
        actions = {
            row["drive_relative_path"].rsplit("\\", 1)[-1]: row for row in csv.DictReader(stream)
        }
    assert actions["base_0802.txt"]["action"] == "pulled"
    assert actions["base_0803.txt"]["action"] == "not-pulled"
    assert not (archive / "5. Geophysics/5.1 Magnetics/Raw/Base/base_0803.txt").exists()


def test_datasets_are_filed_whole_and_follow_their_primary_file(tmp_path, layout):
    drive, archive = layout
    for suffix, data in ((".shp", b"shp"), (".shx", b"shx"), (".dbf", b"dbf"), (".cpg", b"UTF-8")):
        _write(drive / f"Geology/contacts{suffix}", data)
    _write(archive / "other/old.cpg", b"UTF-8")
    for suffix, data in ((".gpkg", b"gpkg"), (".gpkg-wal", b"wal")):
        _write(drive / f"Geology/held{suffix}", data)
        _write(archive / f"3. Field Geology/held{suffix}", data)
    plan = plan_pull(_mapping(tmp_path), retry=NO_WAIT)
    cpg = _row(plan, "Geology/contacts.cpg")
    assert cpg.action == "would-pull"
    assert "filed so the dataset stays whole" in cpg.reason
    assert cpg.dataset == PurePosixPath("Geology/contacts.shp")
    assert {_row(plan, f"Geology/held{s}").action for s in (".gpkg", ".gpkg-wal")} == {"held"}
    groups = file_types.dataset_groups(
        [
            PurePosixPath(p)
            for p in ("a/x.tif", "a/x.tfw", "a/x.tif.aux.xml", "a/y.csv", "b.gdb/a00")
        ]
    )
    assert groups == {
        PurePosixPath("a/x.tfw"): PurePosixPath("a/x.tif"),
        PurePosixPath("a/x.tif.aux.xml"): PurePosixPath("a/x.tif"),
        PurePosixPath("b.gdb/a00"): PurePosixPath("b.gdb"),
    }


def _raster(path: Path, data: np.ndarray, **profile) -> Path:
    import rasterio
    from rasterio.transform import from_origin

    path.parent.mkdir(parents=True, exist_ok=True)
    count = 1 if data.ndim == 2 else data.shape[0]
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=data.shape[-1],
        height=data.shape[-2],
        count=count,
        dtype=data.dtype,
        crs="EPSG:32647",
        transform=from_origin(500000, 5000000, 30, 30),
        **profile,
    ) as target:
        target.write(data if data.ndim == 3 else data[np.newaxis])
    return path


def test_pictures_and_image_archives_are_excluded_by_their_content(tmp_path, layout):
    drive, _ = layout
    _raster(drive / "Geology/dem.tif", np.ones((4, 4), dtype="float32"))
    _raster(drive / "Geology/scan.tif", np.zeros((3, 4, 4), dtype="uint8"), photometric="RGB")
    _write(drive / "Geology/scan.tfw", "30\n0\n0\n-30\n500000\n5000000\n")
    for name, members in (("photos.zip", ("a.jpg", "b.pdf")), ("data.zip", ("a.csv", "b.png"))):
        with zipfile.ZipFile(_write(drive / f"Geology/{name}", b""), "w") as bundle:
            for member in members:
                bundle.writestr(member, "x")
    plan = plan_pull(_mapping(tmp_path), retry=NO_WAIT)
    assert _row(plan, "Geology/dem.tif").action == "would-pull"
    assert "numeric raster" in _row(plan, "Geology/dem.tif").reason
    scan = _row(plan, "Geology/scan.tif")
    assert (scan.classification, scan.action) == ("excluded-type", "skipped")
    assert "RGB" in scan.reason
    assert _row(plan, "Geology/scan.tfw").classification == "excluded-type"
    assert "zip holding only 1 PDF, 1 image" in _row(plan, "Geology/photos.zip").reason
    assert _row(plan, "Geology/data.zip").action == "would-pull"


def test_archive_copies_are_never_taken_and_name_their_live_twin(tmp_path, layout):
    drive, _ = layout
    _write(
        drive / "99. Archive/Base/base_0802.txt",
        (drive / "Magnetics/Base/base_0802.txt").read_bytes(),
    )
    _write(drive / "99. Archive/Base/base_0799.txt", "an older version\n")
    plan = plan_pull(_mapping(tmp_path), retry=NO_WAIT)
    twin = _row(plan, "99. Archive/Base/base_0802.txt")
    assert (twin.classification, twin.action) == ("archive-copy", "skipped")
    assert "identical (sha256) to the live file Magnetics/Base/base_0802.txt" in twin.reason
    assert "no live or held twin" in _row(plan, "99. Archive/Base/base_0799.txt").reason


def test_identical_files_of_one_pull_are_filed_once(tmp_path, layout):
    drive, _ = layout
    _write(drive / "Geology/a/obs.csv", "same\n")
    _write(drive / "Geology/b/obs_copy.csv", "same\n")
    plan = plan_pull(_mapping(tmp_path), retry=NO_WAIT)
    assert _row(plan, "Geology/a/obs.csv").action == "would-pull"
    duplicate = _row(plan, "Geology/b/obs_copy.csv")
    assert duplicate.action == "duplicate"
    assert "identical (sha256) to Geology/a/obs.csv in this pull" in duplicate.reason


def test_a_registered_file_name_is_not_made_ambiguous(tmp_path, layout):
    drive, archive = layout
    _write(drive / "Geology/collar.csv", "hole,x\nA,1\n")
    _write(archive / "9. Drilling/collar.csv", "hole,x\nB,2\n")
    plan = plan_pull(_mapping(tmp_path), registered_names=("Collar.csv",), retry=NO_WAIT)
    refused = _row(plan, "Geology/collar.csv")
    assert refused.action == "refused" and refused in plan.blocking
    unregistered = plan_pull(_mapping(tmp_path), retry=NO_WAIT)
    noted = _row(unregistered, "Geology/collar.csv")
    assert noted.action == "would-pull"
    assert "a different file of this name is held at 9. Drilling/collar.csv" in noted.reason


def test_a_dated_version_of_a_registered_input_is_filed_and_the_input_keeps_its_file(
    tmp_path, layout
):
    drive, archive = layout
    earlier = _write(archive / "5. Geophysics/5.1 Magnetics/Raw/Base/base_0802.txt", "older\n")
    mapping = _mapping(tmp_path, changed_files="dated-version")
    plan = plan_pull(mapping, registered_names=("Base_0802.txt",), retry=NO_WAIT, today=TODAY)
    base = _row(plan, "Magnetics/Base/base_0802.txt")
    # The dated name is another name, so the registered one still resolves to one file.
    assert base.action == "would-pull" and not plan.blocking
    assert base.destination is not None
    assert base.destination.name == "base_0802 (2026-11-04).txt"
    assert (
        "a registered input resolves by the name base_0802.txt and keeps resolving to the "
        "version already held" in base.reason
    )
    carry_out(plan, tmp_path / "staging", today=TODAY)
    named = [path for path in archive.rglob("*") if path.name.casefold() == "base_0802.txt"]
    assert named == [earlier] and earlier.read_text(encoding="utf-8") == "older\n"


def test_a_file_filed_under_a_registered_name_held_with_other_bytes_is_still_refused(
    tmp_path, layout
):
    drive, archive = layout
    mapping = _mapping(tmp_path, changed_files="dated-version")
    # Its own destination is free, so it would be filed under the registered name itself.
    _write(drive / "Geology/collar.csv", "hole,x\nA,1\n")
    _write(archive / "9. Drilling/collar.csv", "hole,x\nB,2\n")
    # The name judged is the one a file is filed under: here the dated name is the registered one.
    _write(archive / "5. Geophysics/5.1 Magnetics/Raw/Base/base_0802.txt", "older\n")
    _write(archive / "elsewhere/base_0802 (2026-11-04).txt", "another file of the dated name\n")
    plan = plan_pull(
        mapping,
        registered_names=("collar.csv", "base_0802 (2026-11-04).txt"),
        retry=NO_WAIT,
        today=TODAY,
    )
    assert {row.relative.name for row in plan.blocking} == {"collar.csv", "base_0802.txt"}
    assert {row.action for row in plan.blocking} == {"refused"}
    dated = _row(plan, "Magnetics/Base/base_0802.txt")
    assert "elsewhere/base_0802 (2026-11-04).txt already holds different bytes" in dated.reason
    assert "keeps resolving" not in dated.reason


def test_a_dataset_member_filed_over_a_destination_holding_other_bytes_stops_the_pull(
    tmp_path, layout
):
    drive, archive = layout
    for suffix, data in ((".shp", b"shp"), (".dbf", b"dbf"), (".prj", b"old projection")):
        _write(archive / f"3. Field Geology/contacts{suffix}", data)
        _write(drive / f"Geology/contacts{suffix}", data)
    # The shapefile gains a .cpg, and its .prj changes to bytes another dataset already holds.
    _write(drive / "Geology/contacts.cpg", b"UTF-8")
    _write(drive / "Geology/contacts.prj", b"new projection")
    _write(archive / "other/roads.prj", b"new projection")
    before = _tree(archive)
    plan = plan_pull(_mapping(tmp_path), retry=NO_WAIT)
    assert _row(plan, "Geology/contacts.cpg").action == "would-pull"
    prj = _row(plan, "Geology/contacts.prj")
    assert prj.action == "collision" and plan.blocking == [prj]
    assert "DESTINATION HOLDS DIFFERENT BYTES" in prj.reason
    with pytest.raises(IntakeError, match="nothing was written"):
        carry_out(plan, tmp_path / "staging", today=TODAY)
    assert _tree(archive) == before
    dated = plan_pull(_mapping(tmp_path, changed_files="dated-version"), retry=NO_WAIT, today=TODAY)
    assert [row.relative.name for row in dated.blocking] == ["contacts.prj"]
    assert "not given dated names one by one" in dated.blocking[0].reason

    # With nothing new in the dataset nothing would be written, so the changed .prj is only noted.
    (drive / "Geology/contacts.cpg").unlink()
    settled = plan_pull(_mapping(tmp_path), retry=NO_WAIT)
    assert _row(settled, "Geology/contacts.prj").action == "held" and not settled.blocking


def test_unreadable_folders_are_retried_with_a_growing_pause_then_stop_the_plan(
    tmp_path, layout, monkeypatch
):
    from mining_pipeline.core.intake import raw_pull

    pauses: list[float] = []
    calls = {"count": 0}
    real = raw_pull._scan

    def stalling(folder):
        calls["count"] += 1
        if calls["count"] <= 2:
            raise OSError(121, "The semaphore timeout period has expired")
        return real(folder)

    monkeypatch.setattr(raw_pull, "_scan", stalling)
    retry = Retry(attempts=3, pause_s=10.0, sleep=pauses.append)
    plan = plan_pull(_mapping(tmp_path), retry=retry)
    assert pauses == [10.0, 20.0]
    assert _row(plan, "Magnetics/Base/base_0802.txt").action == "would-pull"

    monkeypatch.setattr(raw_pull, "_scan", lambda folder: (_ for _ in ()).throw(OSError("gone")))
    with pytest.raises(IntakeError, match="cannot list"):
        plan_pull(_mapping(tmp_path), retry=NO_WAIT)


def test_the_work_folder_is_never_inside_the_archive(tmp_path, layout):
    mapping = _mapping(tmp_path)
    with pytest.raises(IntakeError, match="inside the archive"):
        refuse_inside_archive(tmp_path / "archive" / "work", mapping)
    refuse_inside_archive(tmp_path / "work", mapping)


def _drive_database(path: Path) -> Path:
    path.parent.mkdir(parents=True)
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE items (stable_id INTEGER PRIMARY KEY, id TEXT UNIQUE, local_title TEXT,
            is_folder BOOLEAN, mime_type TEXT, trashed BOOLEAN, file_size INTEGER);
        CREATE TABLE stable_parents (item_stable_id INTEGER, parent_stable_id INTEGER);
        CREATE TABLE shortcut_details (shortcut_stable_id INTEGER PRIMARY KEY,
            target_stable_id INTEGER, target_mime_type TEXT);
        CREATE TABLE stable_ids (stable_id INTEGER PRIMARY KEY, cloud_id TEXT);
        """
    )
    folder = "application/vnd.google-apps.folder"
    items = [
        (1, "ROOT", "Delivery", 1, folder, 0, None, None),
        (2, "MAG", "Magnetics", 1, folder, 0, None, 1),
        (3, "BASEDIR", "Base", 1, folder, 0, None, 2),
        (4, "FILE-0802", "base_0802.txt", 0, "text/plain", 0, 20, 3),
        (5, "SHEET", "register", 0, "application/vnd.google-apps.spreadsheet", 0, None, 2),
        (6, "LINK", "Photos.lnk", 0, "application/vnd.google-apps.shortcut", 0, 0, 2),
        (7, "TRASHED", "base_0802.txt", 0, "text/plain", 1, 20, 3),
    ]
    for stable, cloud, title, is_folder, mime, trashed, size, parent in items:
        connection.execute(
            "INSERT INTO items VALUES (?, ?, ?, ?, ?, ?, ?)",
            (stable, cloud, title, is_folder, mime, trashed, size),
        )
        if parent is not None:
            connection.execute("INSERT INTO stable_parents VALUES (?, ?)", (stable, parent))
    connection.execute("INSERT INTO shortcut_details VALUES (6, 99, ?)", (folder,))
    connection.execute("INSERT INTO stable_ids VALUES (99, 'TARGET-FOLDER')")
    connection.commit()
    connection.close()
    return path


def test_drive_ids_and_shortcut_targets_come_from_a_copy_of_the_metadata_database(tmp_path, layout):
    drive, _ = layout
    _write(drive / "Magnetics/Photos.lnk", b"")
    database = _drive_database(tmp_path / "account" / drivefs.DATABASE_NAME)
    live = database.read_bytes()
    mapping = _mapping(tmp_path, source={"root": str(drive), "drive_folder_id": "ROOT"})
    with drivefs.account_index([database], "ROOT", tmp_path / "scratch") as index:
        assert index is not None
        plan = plan_pull(mapping, drive_index=index, retry=NO_WAIT)
    assert database.read_bytes() == live
    assert list((tmp_path / "scratch").iterdir()) == []
    assert _row(plan, "Magnetics/Base/base_0802.txt").drive_id == "FILE-0802"
    assert _row(plan, "Magnetics/register.gsheet").drive_id == "SHEET"
    shortcut = _row(plan, "Magnetics/Photos.lnk")
    assert shortcut.classification == "drive-shortcut"
    assert "TARGET-FOLDER" in shortcut.reason
    assert plan.shortcuts[0].target_id == "TARGET-FOLDER"
    assert summary(plan)["shortcuts"] == [vars(plan.shortcuts[0])]
    with drivefs.account_index([database], "UNKNOWN", tmp_path / "scratch") as index:
        assert index is None


def test_cli_plans_by_default_and_copies_only_when_asked(tmp_path, layout):
    _, archive = layout
    mapping = tmp_path / "mapping.json"
    _mapping(tmp_path)
    runner = CliRunner()
    before = _tree(archive)
    arguments = ["intake", "raw", "--mapping", str(mapping), "--out", str(tmp_path / "work")]
    planned = runner.invoke(app, [*arguments, "--no-drive-ids"])
    assert planned.exit_code == 0, planned.output
    report = json.loads(planned.stdout)
    assert report["copied"] is False and report["manifest"] is None
    assert _tree(archive) == before
    assert Path(report["outputs"]["plan"]).is_file()

    copied = runner.invoke(app, [*arguments, "--no-drive-ids", "--copy"])
    assert copied.exit_code == 0, copied.output
    assert json.loads(copied.stdout)["manifest"].endswith("_TEST.csv")
    assert (archive / "5. Geophysics/5.1 Magnetics/Raw/Base/base_0802.txt").is_file()

    inside = runner.invoke(
        app, ["intake", "raw", "--mapping", str(mapping), "--out", str(archive / "work")]
    )
    assert inside.exit_code == 2
    assert "inside the archive" in inside.output
