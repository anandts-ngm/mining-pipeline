"""``intake ip-lines``: a contractor's IP delivery extracted, read, placed and declared."""

from __future__ import annotations

import errno
import json
import locale
import os
import shutil
import subprocess
import zipfile
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.core.intake import archives
from mining_pipeline.core.intake.ip_lines import (
    DECLARED,
    FLAGGED,
    READY,
    discover,
    inspect_delivery,
    report_table,
)
from mining_pipeline.core.intake.ip_specification import (
    SpecificationError,
    StationFrame,
    append_declarations,
    load_specification,
    render,
)
from mining_pipeline.core.ip.declared_lines import declared_deliveries
from mining_pipeline.core.ip.iris_binary import FORMAT_VERSION
from tests.conftest import BUDUUNKHAD_CONFIG_DIR
from tests.helpers.ip import REMOTE, _write_bin, pole_pole_readings

EPSG = 32647
FRAME = StationFrame(EPSG, EPSG)
TODAY = date(2026, 11, 9)
CHAINAGES = np.arange(0.0, 301.0, 50.0)
EAST, NORTH = 600_000.0, 5_000_000.0


def pole_dipole(*, chargeability: float = 6.0) -> list[dict]:
    """Pole-dipole readings over the stations, the remote B stored at the receiver's infinity."""

    rows = []
    for index, xa in enumerate(CHAINAGES):
        for xm, xn in zip(CHAINAGES[index + 1 :], CHAINAGES[index + 2 :], strict=False):
            rows.append(
                {
                    "x_a": xa,
                    "x_b": REMOTE,
                    "x_m": xm,
                    "x_n": xn,
                    "z_a": 1000.0,
                    "z_m": 1000.0,
                    "vp_mv": 50.0 / (xm - xa),
                    "iab_ma": 1000.0,
                    "rho": 100.0,
                    "m": chargeability,
                    "y": 1.0,
                }
            )
    return rows


def write_stations(path: Path, easting: float, chainages=CHAINAGES) -> None:
    """A north-running station table at ``easting``."""

    pd.DataFrame({"Station": chainages, "X": easting, "Y": NORTH + chainages, "Z": 1000.0}).to_csv(
        path, index=False
    )


def write_line(folder: Path, line_id: str, easting: float | None = None, *, receivers=None) -> Path:
    """A line folder as the contractor delivers it; no GPS in the receiver file."""

    folder.mkdir(parents=True, exist_ok=True)
    for name, rows in (receivers or {f"{line_id}.bin": pole_dipole()}).items():
        _write_bin(folder / name, rows, gps=(0.0, 0.0))
    if easting is not None:
        write_stations(folder / f"{line_id}_point.csv", easting)
    return folder


def write_specification(tmp_path: Path) -> Path:
    """A specification declaring TD-X0, a north-running line at ``EAST``.

    Its receiver file holds other values than the delivered lines' files, which a receiver file
    holding the same bytes would otherwise be recognised as.
    """

    receivers = {"TD-X0.bin": pole_dipole(chargeability=5.0)}
    write_line(tmp_path / "declared" / "TD-X0", "TD-X0", EAST, receivers=receivers)
    spec = {
        "root": str(tmp_path / "declared"),
        "lines": [
            {
                "line_id": "TD-X0",
                "receiver_files": ["TD-X0/TD-X0.bin"],
                "stations": "TD-X0/TD-X0_point.csv",
                "area": "Цагаан Дэл",
                "basis": "Өмнө зарласан.",
            }
        ],
    }
    path = tmp_path / "config" / "ip.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(render(spec).encode("utf-8"))
    return path


def inspect(delivery: Path, spec_path: Path, **options):
    spec = load_specification(spec_path, FRAME)
    return inspect_delivery(delivery, spec, frame=FRAME, today=TODAY, **options)


def command(tmp_path: Path, delivery: Path, spec_path: Path, *options: str) -> list[str]:
    """``intake ip-lines`` over ``delivery``, with an area configuration placing its stations."""

    config_dir = tmp_path / "config"
    shutil.copytree(BUDUUNKHAD_CONFIG_DIR, config_dir, dirs_exist_ok=True)
    area_path = config_dir / "areas" / "buduunkhad.json"
    area = json.loads(area_path.read_text(encoding="utf-8"))
    area["ip_survey"] = {"source_crs": EPSG}
    area_path.write_text(json.dumps(area), encoding="utf-8")
    return [
        "intake",
        "ip-lines",
        "--delivery",
        str(delivery),
        "--spec",
        str(spec_path),
        "--config",
        str(area_path),
        *options,
    ]


# --------------------------------------------------------------------------- archives


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("../evil.txt", "climbs out"),
        ("TD-X1\\..\\..\\evil.txt", "climbs out"),
        ("/etc/evil.txt", "absolute"),
        ("C:/evil.txt", "absolute"),
        ("TD-X1/notes.txt:hidden", "alternate data stream"),
    ],
)
def test_a_member_that_could_land_outside_its_folder_is_unsafe(name, reason):
    assert reason in (archives.unsafe_member(archives.Member(name, 1)) or "")
    assert archives.unsafe_member(archives.Member("TD-X1/TD-X1.bin", 1)) is None


def test_an_unsafe_zip_is_refused_and_nothing_is_written(tmp_path):
    delivery = tmp_path / "delivery"
    delivery.mkdir()
    climbing, linked = delivery / "TD-X1.zip", delivery / "TD-X2.zip"
    with zipfile.ZipFile(climbing, "w") as bundle:
        bundle.writestr("TD-X1/TD-X1.bin", b"receiver")
        bundle.writestr("../evil.txt", b"outside")
    with zipfile.ZipFile(linked, "w") as bundle:
        link = zipfile.ZipInfo("TD-X2/elsewhere")
        link.external_attr = 0o120777 << 16
        bundle.writestr(link, "../../somewhere")

    plans = archives.plan_archives(delivery)

    assert [(plan.status, plan.reason) for plan in plans] == [
        (archives.REFUSED, "member '../evil.txt' climbs out with '..'"),
        (archives.REFUSED, "member 'TD-X2/elsewhere' is a link"),
    ]
    for plan in plans:
        with pytest.raises(archives.ArchiveError, match="not pending"):
            archives.extract(plan)
    assert sorted(path.name for path in delivery.iterdir()) == ["TD-X1.zip", "TD-X2.zip"]
    assert not (tmp_path / "evil.txt").exists()


def test_a_zip_is_extracted_beside_itself_once_and_kept(tmp_path):
    archive = tmp_path / "TD-X1.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("TD-X1/TD-X1.bin", b"receiver")
        bundle.writestr("TD-X1/TD-X1_point.csv", b"Station,X,Y,Z\n")

    plan = archives.plan_archive(archive)
    assert (plan.status, [target.name for target in plan.targets]) == (archives.PENDING, ["TD-X1"])
    archives.extract(plan)

    assert (tmp_path / "TD-X1" / "TD-X1.bin").read_bytes() == b"receiver"
    assert archive.is_file()
    again = archives.plan_archive(archive)
    assert again.status == archives.EXTRACTED
    with pytest.raises(archives.ArchiveError, match="not pending"):
        archives.extract(again)
    # A plan made before the extraction finds its target there now and stops.
    with pytest.raises(archives.ArchiveError, match="appeared beside it"):
        archives.extract(plan)


def test_an_existing_target_that_differs_is_never_extracted_over(tmp_path):
    archive = tmp_path / "TD-X1.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("TD-X1/TD-X1.bin", b"receiver")
        bundle.writestr("TD-X1/TD-X1_point.csv", b"Station,X,Y,Z\n")
    (tmp_path / "TD-X1").mkdir()
    (tmp_path / "TD-X1" / "TD-X1.bin").write_bytes(b"another receiver file")

    plan = archives.plan_archive(archive)

    assert plan.status == archives.REFUSED
    assert "TD-X1 already exist beside the archive but 2 of its 2 members" in plan.reason
    with pytest.raises(archives.ArchiveError):
        archives.extract(plan)
    assert (tmp_path / "TD-X1" / "TD-X1.bin").read_bytes() == b"another receiver file"
    assert not (tmp_path / "TD-X1" / "TD-X1_point.csv").exists()


def test_a_zip_holding_one_windows_name_twice_is_refused(tmp_path):
    archive = tmp_path / "TD-X1.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("TD-X1/TD-X1.bin", b"first")
        bundle.writestr("TD-X1/td-x1.BIN", b"second")
    plan = archives.plan_archive(archive)
    assert (plan.status, plan.reason) == (
        archives.REFUSED,
        "member 'TD-X1/td-x1.BIN' is listed twice",
    )


RAR_LISTING = (
    "-rw-r--r--  0 0      0           8 Nov 04 21:42 AJ-9/AJ-9-L0/AJ-9-L0 45°.bin\n"
    "-rw-r--r--  0 0      0           3 Nov 06 15:22 AJ-9/AJ-9-L0/AJ-9-L0_Res2D section.png\n"
    "drwxr-xr-x  0 0      0           0 Nov 06 15:22 AJ-9/AJ-9-L0\n"
)
RAR_FILES = {
    "AJ-9/AJ-9-L0/AJ-9-L0 45°.bin": b"12345678",
    "AJ-9/AJ-9-L0/AJ-9-L0_Res2D section.png": b"png",
}


def fake_bsdtar(calls: list, listing: str = RAR_LISTING, files=RAR_FILES, *, refusal: bytes = b""):
    """A stand-in for Windows' tar, which writes what it lists in the system's code page and
    takes only names it can convert to it."""

    def run(arguments, *, cwd, **_options):
        calls.append(list(arguments))
        assert all(str(argument).isascii() for argument in arguments[1:]), arguments
        if refusal:
            return subprocess.CompletedProcess(arguments, 1, b"", refusal)
        folder = Path(cwd)
        if "-tvf" in arguments:
            assert (folder / arguments[-1]).read_bytes() == b"Rar!"
            return subprocess.CompletedProcess(
                arguments, 0, listing.encode(locale.getencoding()), b""
            )
        staged = folder / arguments[arguments.index("-C") + 1]
        for name, data in files.items():
            (staged / name).parent.mkdir(parents=True, exist_ok=True)
            (staged / name).write_bytes(data)
        return subprocess.CompletedProcess(arguments, 0, b"", b"")

    return run


def test_a_rar_is_listed_in_the_code_page_and_extracted_through_an_ascii_staging_folder(
    tmp_path,
):
    delivery = tmp_path / "Нэргүй Өндөр"
    delivery.mkdir()
    archive = delivery / "АЖ-9.rar"
    archive.write_bytes(b"Rar!")
    tar = tmp_path / "bsdtar.exe"
    calls = []
    run = fake_bsdtar(calls)

    plan = archives.plan_archive(archive, tar=tar, run=run)
    assert plan.status == archives.PENDING
    assert {member.name: member.size for member in plan.members} == {
        "AJ-9/AJ-9-L0/AJ-9-L0 45°.bin": 8,
        "AJ-9/AJ-9-L0/AJ-9-L0_Res2D section.png": 3,
        "AJ-9/AJ-9-L0": 0,
    }
    archives.extract(plan, tar=tar, run=run)

    assert calls == [
        [str(tar), "-tvf", "archive.rar"],
        [str(tar), "-x", "-k", "-f", "archive.rar", "-C", "staged"],
    ]
    assert (delivery / "AJ-9" / "AJ-9-L0" / "AJ-9-L0 45°.bin").read_bytes() == b"12345678"
    assert archives.plan_archive(archive, tar=tar, run=run).status == archives.EXTRACTED

    listing = RAR_LISTING + "-rw-r--r--  0 0      0      1 Nov 06 15:22 ../evil.txt\n"
    hostile = fake_bsdtar([], listing)
    assert archives.plan_archive(archive, tar=tar, run=hostile).status == archives.REFUSED


def test_a_rar_whose_extraction_differs_from_its_listing_leaves_nothing_beside_it(tmp_path):
    archive = tmp_path / "AJ-9.rar"
    archive.write_bytes(b"Rar!")
    tar = tmp_path / "bsdtar.exe"
    plan = archives.plan_archive(archive, tar=tar, run=fake_bsdtar([]))
    unlisted = {**RAR_FILES, "AJ-9/AJ-9-L0/unlisted.bin": b"?"}
    garbled = {"AJ-9/AJ-9-L0/AJ-9-L0 45_.bin": b"12345678"}

    for files, reason in (
        (unlisted, "which its listing does not hold"),
        (garbled, "not extracted"),
    ):
        with pytest.raises(archives.ArchiveError, match=reason):
            archives.extract(plan, tar=tar, run=fake_bsdtar([], files=files))
        assert sorted(path.name for path in tmp_path.iterdir()) == ["AJ-9.rar"]


def test_a_rar_with_a_name_the_code_page_cannot_hold_is_refused_before_extraction(tmp_path):
    archive = tmp_path / "AJ-9.rar"
    archive.write_bytes(b"Rar!")
    skipped = b"tar.exe: Archive entry has empty or unreadable filename ... skipping\r\n"
    run = fake_bsdtar([], refusal=skipped * 2 + b"tar.exe: Error exit delayed\r\n")

    (plan,) = archives.plan_archives(tmp_path, tar=tmp_path / "bsdtar.exe", run=run)

    assert plan.status == archives.REFUSED
    assert "2 of its member names cannot be written in this system's code page" in plan.reason
    assert sorted(path.name for path in tmp_path.iterdir()) == ["AJ-9.rar"]


def test_a_rar_without_bsdtar_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(archives, "system_tar", lambda: None)
    archive = tmp_path / "AJ-9.rar"
    archive.write_bytes(b"Rar!")

    with pytest.raises(archives.ArchiveError, match=r"read by bsdtar"):
        archives.list_members(archive)
    (plan,) = archives.plan_archives(tmp_path)
    assert plan.status == archives.REFUSED and "bsdtar" in plan.reason


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("TD-X1/notes.", "last dot or space"),
        ("TD-X1/notes ", "last dot or space"),
        ("TD-X1 /notes.txt", "last dot or space"),
        ("CON/notes.txt", "device name"),
        ("TD-X1/nul.txt", "device name"),
        ("TD-X1/Com1.bin", "device name"),
        ("TD-X1/LPT9", "device name"),
        ("TD-X1/aux .txt", "device name"),
        ("TD-X1/line?.bin", "character Windows forbids"),
        ("TD-X1/line*.bin", "character Windows forbids"),
    ],
)
def test_a_name_windows_would_write_as_another_is_refused(tmp_path, name, reason):
    archive = tmp_path / "TD-X1.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("TD-X1/TD-X1.bin", b"receiver")
        bundle.writestr(name, b"x")

    plan = archives.plan_archive(archive)

    assert plan.status == archives.REFUSED
    assert reason in plan.reason
    for ordinary in ("TD-X1/CONSOLE.bin", "TD-X1/COM10.bin", "TD-X1/con-1.bin", "TD-X1/.notes"):
        assert archives.unsafe_member(archives.Member(ordinary, 1)) is None


def _zip(path: Path, members: dict[str, bytes], compression=zipfile.ZIP_STORED) -> Path:
    with zipfile.ZipFile(path, "w", compression) as bundle:
        for name, data in members.items():
            bundle.writestr(name, data)
    return path


def test_two_archives_with_one_top_level_folder_are_both_refused(tmp_path):
    first = _zip(tmp_path / "TD-X1 part 1.zip", {"TD-X1/TD-X1.bin": b"receiver"})
    second = _zip(tmp_path / "TD-X1 part 2.zip", {"td-x1/TD-X1_point.csv": b"Station\n"})
    _zip(tmp_path / "TD-X2.zip", {"TD-X2/TD-X2.bin": b"receiver"})

    plans = {plan.archive.name: plan for plan in archives.plan_archives(tmp_path)}

    assert plans[first.name].status == plans[second.name].status == archives.REFUSED
    assert plans[first.name].reason == (
        f"TD-X1 would also be extracted from {second.name} beside it, which would mix the two "
        "archives' files; neither is extracted"
    )
    assert plans["TD-X2.zip"].status == archives.PENDING
    replanned, extracted = archives.extract_pending(tmp_path)
    assert extracted == ["TD-X2.zip"]
    assert [plan.status for plan in replanned] == [
        archives.REFUSED,
        archives.REFUSED,
        archives.EXTRACTED,
    ]
    assert not (tmp_path / "TD-X1").exists()


def test_an_archive_that_fails_to_extract_is_reported_and_leaves_nothing_beside_it(tmp_path):
    corrupt = _zip(
        tmp_path / "TD-X1.zip",
        {"TD-X1/first.bin": b"written first", "TD-X1/second.bin": b"0123456789abcdef"},
    )
    corrupt.write_bytes(corrupt.read_bytes().replace(b"0123456789abcdef", b"fedcba9876543210"))
    _zip(tmp_path / "TD-X2.zip", {"TD-X2/TD-X2.bin": b"receiver"})

    plans, extracted = archives.extract_pending(tmp_path)

    assert extracted == ["TD-X2.zip"]
    assert plans[0].status == archives.REFUSED
    assert plans[0].reason.startswith("not extracted: TD-X1.zip: it could not be extracted")
    assert not (tmp_path / "TD-X1").exists()
    assert (tmp_path / "TD-X2" / "TD-X2.bin").read_bytes() == b"receiver"


def test_an_archive_arrives_whole_across_volumes_or_not_at_all(tmp_path, monkeypatch):
    archive = _zip(tmp_path / "AJ.zip", {"AJ-1/AJ-1.bin": b"first", "AJ-2/AJ-2.bin": b"second"})
    rename = os.rename

    def across_volumes(source, target):
        if "intake-archive-" in str(source):
            raise OSError(errno.EXDEV, "not the same device")
        rename(source, target)

    monkeypatch.setattr(archives.os, "rename", across_volumes)
    archives.extract(archives.plan_archive(archive))
    assert (tmp_path / "AJ-2" / "AJ-2.bin").read_bytes() == b"second"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["AJ-1", "AJ-2", "AJ.zip"]

    (tmp_path / "next").mkdir()
    again = _zip(tmp_path / "next" / "AJ.zip", {"AJ-3/a.bin": b"a", "AJ-4/b.bin": b"b"})

    def second_fails(source, target):
        if Path(target).name == "AJ-4":
            raise PermissionError(errno.EACCES, "held open by another program")
        rename(source, target)

    monkeypatch.setattr(archives.os, "rename", second_fails)
    with pytest.raises(archives.ArchiveError, match="could not be moved beside it"):
        archives.extract(archives.plan_archive(again))
    assert sorted(path.name for path in again.parent.iterdir()) == ["AJ.zip"]


#: bsdtar recognises an archive by its contents, so a zip named .rar takes the RAR path.
REAL_TAR = archives.system_tar()
needs_bsdtar = pytest.mark.skipif(
    REAL_TAR is None,
    reason=r"no bsdtar to read RAR with: Windows' C:\Windows\System32\tar.exe, or bsdtar "
    "elsewhere, is not on this machine",
)


@needs_bsdtar
def test_bsdtar_extracts_non_ascii_names_from_a_non_ascii_folder_and_keeps_what_exists(tmp_path):
    delivery = tmp_path / "Нэргүй Өндөр IP"
    delivery.mkdir()
    archive = _zip(
        delivery / "АЖ-5 шугам.rar",
        {"AJ-5/AJ-5 45°.bin": b"12345678", "AJ-5/AJ-5_point.csv": b"Station,X,Y,Z\n"},
    )

    plan = archives.plan_archive(archive)
    assert plan.status == archives.PENDING, plan.reason
    assert {member.name for member in plan.members} == {"AJ-5/AJ-5 45°.bin", "AJ-5/AJ-5_point.csv"}
    archives.extract(plan)
    assert (delivery / "AJ-5" / "AJ-5 45°.bin").read_bytes() == b"12345678"
    assert archive.is_file()
    assert archives.plan_archive(archive).status == archives.EXTRACTED

    # A top-level folder of a name beyond ASCII is recognised as already there, whether it was
    # there when the archive was planned or appeared after; what it holds is never replaced.
    second = _zip(delivery / "AJ-6.rar", {"AJ-6 45°/AJ-6.bin": b"receiver"})
    pending = archives.plan_archive(second)
    assert pending.status == archives.PENDING, pending.reason
    (delivery / "AJ-6 45°").mkdir()
    (delivery / "AJ-6 45°" / "AJ-6.bin").write_bytes(b"kept")
    with pytest.raises(archives.ArchiveError, match="appeared beside it"):
        archives.extract(pending)
    refused = archives.plan_archive(second)
    assert refused.status == archives.REFUSED
    assert refused.reason.startswith("AJ-6 45° already exist beside the archive")
    assert [path.name for path in (delivery / "AJ-6 45°").iterdir()] == ["AJ-6.bin"]
    assert (delivery / "AJ-6 45°" / "AJ-6.bin").read_bytes() == b"kept"


@needs_bsdtar
def test_bsdtar_refuses_a_name_its_code_page_cannot_hold_before_extracting(tmp_path):
    # Cyrillic, Chinese and Arabic together fit no single ANSI code page.
    name = "Шугам 测 خط/AJ-5.bin"
    encoding = locale.getencoding()
    try:
        name.encode(encoding)
    except UnicodeEncodeError:
        pass
    else:
        pytest.skip(f"this system's code page ({encoding}) holds {name!r}, so tar keeps it")
    _zip(tmp_path / "AJ-5.rar", {"AJ-5/AJ-5.bin": b"receiver", name: b"x"})

    plans, extracted = archives.extract_pending(tmp_path)

    assert extracted == []
    assert plans[0].status == archives.REFUSED
    assert "1 of its member names cannot be written in this system's code page" in plans[0].reason
    assert sorted(path.name for path in tmp_path.iterdir()) == ["AJ-5.rar"]


# --------------------------------------------------------------------------- discovery


def test_receivers_are_found_by_content_and_paired_with_their_station_tables(tmp_path):
    delivery = tmp_path / "5.2 IP & Resistivity"
    folder = write_line(delivery / "TD-X1", "TD-X1", EAST + 100)
    # The contractor's model and pictures are never opened, even ones that open as a receiver's.
    iris_bytes = FORMAT_VERSION.to_bytes(4, "little") + bytes(300)
    (folder / "TD-X1.INV").write_bytes(iris_bytes)
    (folder / "TD-X1_res2d.jpg").write_bytes(iris_bytes)
    (folder / "TD-X1_topo.txt").write_text("x,z\n0,1000\n", encoding="utf-8")
    write_line(delivery / "AJ-9" / "AJ-9-L0", "AJ-9-L0")
    write_line(
        delivery / "AJ-9" / "AJ-9-L4",
        "AJ-9-L4",
        EAST + 500,
        receivers={"AJ-9-L4-PD.bin": pole_dipole(), "AJ-9-L4-PP.bin": pole_pole_readings()},
    )
    write_line(delivery / "Flat", "Line-1", EAST + 1000)
    write_line(delivery / "Flat", "Line-10", EAST + 1100)

    found = {line.line_id: line for line in discover(delivery)}

    assert sorted(found) == ["AJ-9-L0", "AJ-9-L4", "Line-1", "Line-10", "TD-X1"]
    assert [path.name for path in found["TD-X1"].receivers] == ["TD-X1.bin"]
    assert [path.name for path in found["TD-X1"].station_tables] == ["TD-X1_point.csv"]
    assert (found["AJ-9-L0"].station_tables, found["AJ-9-L0"].shapefiles) == ((), ())
    assert [path.name for path in found["AJ-9-L4"].receivers] == [
        "AJ-9-L4-PD.bin",
        "AJ-9-L4-PP.bin",
    ]
    assert [path.name for path in found["Line-1"].receivers] == ["Line-1.bin"]
    assert [path.name for path in found["Line-10"].station_tables] == ["Line-10_point.csv"]


# --------------------------------------------------------------------------- inspection


def test_a_located_line_is_placed_and_declared_through_the_ip_process_path(tmp_path):
    spec_path = write_specification(tmp_path)
    delivery = tmp_path / "delivery"
    write_line(delivery / "TD-X1", "TD-X1", EAST + 100)
    (delivery / "TD-X1" / "TD-X1.INV").write_text("contractor's model", encoding="utf-8")

    (report,) = inspect(delivery, spec_path, areas={"TD": "Tsagaan Del", "T": "Too short"})

    assert report.status == READY, report.flags
    facts = report.receivers[0]
    assert (facts["readings"], facts["dated"], facts["header_date"]) == (
        15,
        "2026-09-06",
        "9/6/2026 8:49:51 PM",
    )
    assert (facts["array"], facts["remote_electrodes"], facts["remote_off_line"]) == (
        "pole-dipole",
        ["B"],
        True,
    )
    assert facts["chargeability"] == [
        {"receiver": "IRIS M", "window_ms": [240.0, 1840.0], "unit": "mV/V"}
    ]
    assert facts["gps"] is False and facts["line_number"] == [1]
    assert {key: report.placed[key] for key in ("stations", "spacing_m", "length_m")} == {
        "stations": 7,
        "spacing_m": 50.0,
        "length_m": 300.0,
    }
    assert report.placed["azimuth_deg"] == 0.0
    assert report.placed["electrodes_off_stations_m"] == []
    assert report.position == {
        "nearest_line": "TD-X0",
        "distance_m": 100.0,
        "angle_deg": 0.0,
        "parallel": True,
        "offset_m": [100.0, 100.0],
        "side": "east",
        "overlap_m": 300.0,
    }
    declaration = report.declaration
    assert declaration is not None
    assert list(declaration) == ["line_id", "receiver_files", "stations", "area", "basis"]
    assert declaration["receiver_files"] == [(delivery / "TD-X1" / "TD-X1.bin").as_posix()]
    assert declaration["area"] == "Tsagaan Del"
    assert declaration["basis"] == (
        "Taken in on 9 November 2026 from delivery/TD-X1: an IRIS Elrec Pro pole-dipole line, "
        "its file dated 6 September 2026, 15 readings over 7 stations 50 m apart (stations 0 to "
        "300), the remote B electrode off the line, every electrode on a station. Its station "
        "table (TD-X1_point.csv, read in WGS 84 / UTM zone 47N) places it at azimuth 0.0, "
        "parallel to TD-X0, the nearest declared line, and 100 m east of it over 300 m of its "
        "length. The file states its chargeability (IRIS M over 240-1840 ms, in mV/V), so the "
        "line takes no declaration. The folder's other files (.INV) are not read."
    )
    assert "TD-X1" in report_table([report])

    append_declarations(spec_path, [declaration])
    written = json.loads(spec_path.read_text(encoding="utf-8"))
    assert [line.line_id for line in declared_deliveries(written, spec_path.parent)] == [
        "TD-X0",
        "TD-X1",
    ]
    (again,) = inspect(delivery, spec_path, areas={"TD": "Tsagaan Del"})
    assert (again.status, again.declared_as, again.declaration) == (DECLARED, ["TD-X1"], None)


def test_electrodes_off_the_station_table_keep_a_line_undeclared(tmp_path):
    spec_path = write_specification(tmp_path)
    folder = write_line(tmp_path / "delivery" / "TD-X2", "TD-X2")
    write_stations(folder / "TD-X2_point.csv", EAST + 200, np.array([0, 50, 100, 200, 250, 300.0]))

    (report,) = inspect(tmp_path / "delivery", spec_path, areas={"TD": "Tsagaan Del"})

    assert (report.status, report.declaration) == (FLAGGED, None)
    assert report.flags == ["1 electrode position lies on no station of TD-X2_point.csv (150 m)"]
    assert report.placed["electrodes_off_stations_m"] == [150.0]


def test_a_line_without_a_station_table_is_flagged_and_never_declared(tmp_path):
    spec_path = write_specification(tmp_path)
    write_line(tmp_path / "delivery" / "AJ-9" / "AJ-9-L0", "AJ-9-L0")

    (report,) = inspect(tmp_path / "delivery", spec_path, areas={"AJ": "Altan Jim"})

    assert (report.status, report.declaration, report.placed) == (FLAGGED, None, {})
    assert report.flags == [
        "no station table (AJ-9-L0_point.xlsx/.xls/.csv/.txt or a AJ-9-L0_point shapefile), so "
        "the line cannot be placed and is not declared; its IRIS file holds no GPS either: its x "
        "is metres along the line and its y the line number (1)"
    ]


def test_a_line_with_several_receiver_files_is_declared_only_with_the_one_named(tmp_path):
    spec_path = write_specification(tmp_path)
    delivery = tmp_path / "delivery"
    folder = write_line(
        delivery / "AJ-9" / "AJ-9-L4",
        "AJ-9-L4",
        EAST + 300,
        receivers={"AJ-9-L4-PD.bin": pole_dipole(), "AJ-9-L4-PP.bin": pole_pole_readings()},
    )
    areas = {"AJ": "Altan Jim"}

    (unnamed,) = inspect(delivery, spec_path, areas=areas)
    assert (unnamed.status, unnamed.declaration) == (FLAGGED, None)
    assert unnamed.flags == [
        "2 receiver files: AJ-9-L4-PD.bin (pole-dipole, 15 readings, dated 2026-09-06); "
        "AJ-9-L4-PP.bin (pole-pole, 15 readings, dated 2026-09-06); an IRIS line is never merged "
        "from several files, so it is declared only when --receiver AJ-9-L4=<file> names the one "
        "to declare"
    ]

    (named,) = inspect(delivery, spec_path, areas=areas, choices={"aj-9-l4": ["AJ-9-L4-PD.bin"]})
    assert named.status == READY, named.flags
    assert named.declaration is not None
    assert named.declaration["receiver_files"] == [(folder / "AJ-9-L4-PD.bin").as_posix()]
    assert (
        "AJ-9-L4-PP.bin (pole-pole, 15 readings, dated 6 September 2026) is not read: the owner "
        "named AJ-9-L4-PD.bin." in named.declaration["basis"]
    )

    both = {"AJ-9-L4": ["AJ-9-L4-PD.bin", "AJ-9/AJ-9-L4/AJ-9-L4-PP.bin"]}
    (merged,) = inspect(delivery, spec_path, areas=areas, choices=both)
    assert merged.status == FLAGGED
    assert merged.flags == ["an IRIS line is read from one receiver file; name only one"]
    with pytest.raises(ValueError, match="names no single receiver file of the line"):
        inspect(delivery, spec_path, areas=areas, choices={"AJ-9-L4": ["AJ-9-L4.bin"]})
    with pytest.raises(ValueError, match="which the delivery does not hold"):
        inspect(delivery, spec_path, areas=areas, choices={"AJ-9-L9": ["AJ-9-L9.bin"]})


def test_a_line_needs_an_area_and_a_line_id_of_its_own(tmp_path):
    spec_path = write_specification(tmp_path)
    delivery = tmp_path / "delivery"
    receivers = {"TD-X0.bin": pole_dipole(chargeability=7.0)}
    write_line(delivery / "TD-X0", "TD-X0", EAST + 100, receivers=receivers)
    write_line(delivery / "ZZ-1", "ZZ-1", EAST + 200)
    write_line(delivery / "first" / "TD-X5", "TD-X5", EAST + 300)
    write_line(
        delivery / "second" / "TD-X5",
        "TD-X5",
        EAST + 400,
        receivers={"TD-X5.bin": pole_dipole(chargeability=8.0)},
    )

    reports = {
        (report.line_id, report.folder.parent.name): report
        for report in inspect(delivery, spec_path, areas={"TD": "Tsagaan Del"})
    }

    assert reports["TD-X0", "delivery"].flags == [
        "line id TD-X0 is already declared, with TD-X0.bin; give this acquisition its own line id"
    ]
    assert reports["ZZ-1", "delivery"].flags == ["no area for ZZ-1: give --area PREFIX=Name"]
    for twin in ("first", "second"):
        assert reports["TD-X5", twin].status == FLAGGED
        assert reports["TD-X5", twin].flags == ["line id TD-X5 is found 2 times in the delivery"]


def test_a_receiver_file_declared_elsewhere_is_recognised_by_its_bytes(tmp_path):
    spec_path = write_specification(tmp_path)
    folder = tmp_path / "delivery" / "copy"
    folder.mkdir(parents=True)
    shutil.copyfile(tmp_path / "declared" / "TD-X0" / "TD-X0.bin", folder / "TD-X0-again.bin")

    (report,) = inspect(tmp_path / "delivery", spec_path)

    assert (report.line_id, report.status, report.declared_as) == (
        "TD-X0-again",
        DECLARED,
        ["TD-X0"],
    )


def test_a_new_receiver_file_beside_a_declared_one_is_flagged(tmp_path):
    spec_path = write_specification(tmp_path)
    folder = tmp_path / "declared" / "TD-X0"
    _write_bin(folder / "TD-X0-2.bin", pole_dipole(chargeability=9.0), gps=(0.0, 0.0))

    (report,) = inspect(tmp_path / "declared", spec_path, areas={"TD": "Tsagaan Del"})

    assert (report.line_id, report.status, report.declared_as) == ("TD-X0", FLAGGED, ["TD-X0"])
    assert report.flags == [
        "TD-X0-2.bin (pole-dipole, 15 readings, dated 2026-09-06) is not declared, beside the "
        "specification's TD-X0.bin as TD-X0; that line id is taken, so --receiver and --write "
        "cannot declare it: give the acquisition a line id of its own (its own folder and "
        "station table) and run intake again"
    ]
    result = CliRunner().invoke(
        app, command(tmp_path, tmp_path / "declared", spec_path, "--area", "TD=Tsagaan Del")
    )
    assert result.exit_code == 1, result.output
    assert json.loads(result.stdout)["summary"]["flagged"] == 1
    assert "Not declared: TD-X0" in result.stderr


def test_a_line_is_credited_only_to_an_archive_extracted_beside_it(tmp_path):
    spec_path = write_specification(tmp_path)
    delivery = tmp_path / "delivery"
    write_line(delivery / "TD-X1", "TD-X1", EAST + 100)
    # The archive holds another file under the line's name, so it was not what made the folder.
    _zip(delivery / "TD-X1.zip", {"TD-X1/TD-X1.bin": b"another acquisition"})
    plans = archives.plan_archives(delivery)
    assert [plan.status for plan in plans] == [archives.REFUSED]

    (report,) = inspect(delivery, spec_path, areas={"TD": "Tsagaan Del"}, archives=plans)

    assert report.status == READY, report.flags
    assert report.archive is None
    assert report.declaration is not None
    assert report.declaration["basis"].startswith(
        "Taken in on 9 November 2026 from delivery/TD-X1: "
    )


def test_gdp32_dumps_of_one_line_are_merged_only_when_each_is_named(tmp_path):
    from tests.test_ip_gdp32 import _dump, _reading, _setup, _stations

    spec_path = write_specification(tmp_path)
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    spec["chargeability"] = {
        "receiver": "Zonge GDP-32 Mx",
        "window_ms": [450, 1100],
        "unit": "mV/V",
        "basis": "declared for the test",
    }
    spec_path.write_bytes(render(spec).encode("utf-8"))
    folder = tmp_path / "delivery" / "Line-4"
    folder.mkdir(parents=True)
    _dump(
        folder / "Line-4.raw",
        _setup(2, "TDIP", "10:09:32", 4),
        _reading(10, "10:12:17", 900, 1100, [(1, 1, "0.4620", "3.6", "622.0")]),
    )
    _dump(
        folder / "Line-4-2.raw",
        _setup(2, "TDIP", "10:09:32", 4),
        _reading(11, "10:13:37", 800, 1000, [(1, 1, "0.3070", "2.7", "445.2")]),
    )
    rows = [(c, EAST + 2000, NORTH + c, 1700) for c in range(-200, 1300, 100)]
    _stations(folder / "Line-4_point.csv", rows)
    areas = {"Line": "Nogoon Tolgoi"}

    (unnamed,) = inspect(tmp_path / "delivery", spec_path, areas=areas)
    assert unnamed.status == FLAGGED
    assert unnamed.flags[0].endswith(
        "GDP-32 dumps are merged as parts of one acquisition only when --receiver "
        "Line-4=<file> names each of them"
    )

    both = {"Line-4": ["Line-4.raw", "Line-4-2.raw"]}
    (merged,) = inspect(tmp_path / "delivery", spec_path, areas=areas, choices=both)
    assert merged.status == READY, merged.flags
    assert merged.declaration is not None
    assert [Path(path).name for path in merged.declaration["receiver_files"]] == [
        "Line-4.raw",
        "Line-4-2.raw",
    ]
    assert merged.declaration["receiver_line"] == "4"
    assert merged.placed["readings"] == 2
    basis = merged.declaration["basis"]
    assert "a Zonge GDP-32 dipole-dipole line, its file dated 18 August 2025, 2 readings" in basis
    assert (
        "Its chargeability is the specification's declaration (Zonge GDP-32 Mx over 450-1100 ms, "
        "in mV/V), as a GDP-32 dump states neither its window nor its unit." in basis
    )


# --------------------------------------------------------------------------- the specification


def test_appending_keeps_the_layout_and_refuses_what_is_declared(tmp_path):
    spec_path = write_specification(tmp_path)
    original = json.loads(spec_path.read_text(encoding="utf-8"))
    added = {
        "line_id": "TD-X1",
        "receiver_files": ["TD-X1/TD-X1.bin"],
        "stations": "TD-X1/TD-X1_point.csv",
        "area": "Цагаан Дэл",
        "basis": "Шинэ шугам.",
    }

    append_declarations(spec_path, [added])

    text = spec_path.read_text(encoding="utf-8")
    assert text == render({**original, "lines": [*original["lines"], added]})
    assert "Цагаан Дэл" in text and "\\u" not in text
    written = spec_path.read_bytes()
    refused = (
        (
            [{**added, "line_id": "td-x1", "receiver_files": ["TD-X1/other.bin"]}],
            "already declared",
        ),
        ([{**added, "line_id": "TD-X9"}], "already declared for another line"),
        (
            [
                {**added, "line_id": "TD-X7", "receiver_files": ["a.bin"]},
                {**added, "line_id": "td-x7", "receiver_files": ["b.bin"]},
            ],
            "td-x7 is already declared",
        ),
    )
    for declarations, reason in refused:
        with pytest.raises(SpecificationError, match=reason):
            append_declarations(spec_path, declarations)
        assert spec_path.read_bytes() == written

    another = {**added, "line_id": "TD-X8", "receiver_files": ["c.bin"]}
    crlf = render(json.loads(written), "\r\n").encode("utf-8")
    spec_path.write_bytes(crlf)
    append_declarations(spec_path, [another])
    assert spec_path.read_bytes() == render(
        {**original, "lines": [*original["lines"], added, another]}, "\r\n"
    ).encode("utf-8")

    spec_path.write_bytes((json.dumps(json.loads(written), indent=4) + "\n").encode("utf-8"))
    with pytest.raises(SpecificationError, match="not kept as indent-2 UTF-8 JSON"):
        append_declarations(spec_path, [another])


# --------------------------------------------------------------------------- the command


def test_the_command_reports_by_default_and_extracts_and_writes_only_when_asked(tmp_path):
    config_dir = tmp_path / "config"
    shutil.copytree(BUDUUNKHAD_CONFIG_DIR, config_dir)
    area_path = config_dir / "areas" / "buduunkhad.json"
    area = json.loads(area_path.read_text(encoding="utf-8"))
    area["ip_survey"] = {"source_crs": EPSG}
    area_path.write_text(json.dumps(area), encoding="utf-8")
    spec_path = write_specification(tmp_path)
    staged = write_line(tmp_path / "staging" / "TD-X1", "TD-X1", EAST + 100)
    delivery = tmp_path / "delivery"
    delivery.mkdir()
    with zipfile.ZipFile(delivery / "TD-X1.zip", "w") as bundle:
        for path in sorted(staged.iterdir()):
            bundle.write(path, f"TD-X1/{path.name}")
    arguments = [
        "intake",
        "ip-lines",
        "--delivery",
        str(delivery),
        "--spec",
        str(spec_path),
        "--config",
        str(area_path),
        "--area",
        "TD=Tsagaan Del",
    ]
    runner = CliRunner()
    specified = spec_path.read_bytes()

    planned = runner.invoke(app, arguments)
    assert planned.exit_code == 0, planned.output
    report = json.loads(planned.stdout)
    assert [plan["status"] for plan in report["archives"]] == ["pending"]
    assert (report["lines"], report["extracted"], report["written"]) == ([], [], [])
    assert sorted(path.name for path in delivery.iterdir()) == ["TD-X1.zip"]

    extracted = runner.invoke(app, [*arguments, "--extract"])
    assert extracted.exit_code == 0, extracted.output
    report = json.loads(extracted.stdout)
    assert report["extracted"] == ["TD-X1.zip"]
    assert [(line["line_id"], line["status"]) for line in report["lines"]] == [("TD-X1", "ready")]
    assert report["lines"][0]["archive"] == "TD-X1.zip"
    assert "extracted beside it" in report["lines"][0]["declaration"]["basis"]
    assert "TD-X1" in extracted.stderr and "ready" in extracted.stderr
    assert spec_path.read_bytes() == specified

    declared = runner.invoke(app, [*arguments, "--write"])
    assert declared.exit_code == 0, declared.output
    assert json.loads(declared.stdout)["written"] == ["TD-X1"]
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    assert [line["line_id"] for line in spec["lines"]] == ["TD-X0", "TD-X1"]

    again = runner.invoke(app, [*arguments, "--write"])
    assert again.exit_code == 0, again.output
    report = json.loads(again.stdout)
    assert [line["status"] for line in report["lines"]] == ["declared"]
    assert report["written"] == []

    malformed = runner.invoke(app, [*arguments, "--area", "TD"])
    assert malformed.exit_code == 2
    assert "--area takes NAME=VALUE" in malformed.output


def test_the_command_exits_1_while_a_line_is_flagged(tmp_path):
    config_dir = tmp_path / "config"
    shutil.copytree(BUDUUNKHAD_CONFIG_DIR, config_dir)
    area_path = config_dir / "areas" / "buduunkhad.json"
    area = json.loads(area_path.read_text(encoding="utf-8"))
    area["ip_survey"] = {"source_crs": EPSG}
    area_path.write_text(json.dumps(area), encoding="utf-8")
    spec_path = write_specification(tmp_path)
    write_line(tmp_path / "delivery" / "AJ-9" / "AJ-9-L0", "AJ-9-L0")
    specified = spec_path.read_bytes()

    result = CliRunner().invoke(
        app,
        [
            "intake",
            "ip-lines",
            "--delivery",
            str(tmp_path / "delivery"),
            "--spec",
            str(spec_path),
            "--config",
            str(area_path),
            "--area",
            "AJ=Altan Jim",
            "--write",
        ],
    )

    assert result.exit_code == 1, result.output
    assert json.loads(result.stdout)["summary"]["flagged"] == 1
    assert "Not declared: AJ-9-L0" in result.stderr
    assert spec_path.read_bytes() == specified


def test_the_command_reports_archives_it_could_not_extract_instead_of_stopping(tmp_path):
    spec_path = write_specification(tmp_path)
    delivery = tmp_path / "delivery"
    staged = write_line(tmp_path / "staging" / "TD-X1", "TD-X1", EAST + 100)
    delivery.mkdir()
    for part, paths in enumerate((["TD-X1.bin"], ["TD-X1_point.csv"]), start=1):
        _zip(
            delivery / f"TD-X1 part {part}.zip",
            {f"TD-X1/{name}": (staged / name).read_bytes() for name in paths},
        )

    result = CliRunner().invoke(
        app, command(tmp_path, delivery, spec_path, "--area", "TD=Tsagaan Del", "--extract")
    )

    assert result.exit_code == 1, result.output
    report = json.loads(result.stdout)
    assert [plan["status"] for plan in report["archives"]] == ["refused", "refused"]
    assert "neither is extracted" in report["archives"][0]["reason"]
    assert (report["extracted"], report["lines"]) == ([], [])
    assert "refused archives: TD-X1 part 1.zip, TD-X1 part 2.zip" in result.stderr
    assert sorted(path.name for path in delivery.iterdir()) == [
        "TD-X1 part 1.zip",
        "TD-X1 part 2.zip",
    ]


def test_top_level_names_differing_only_in_case_are_one_target(tmp_path):
    plan = archives.ArchivePlan(
        tmp_path / "delivery.zip",
        (archives.Member("Data/a.csv", 1), archives.Member("data/b.csv", 1)),
        archives.PENDING,
        "",
    )
    assert plan.targets == (tmp_path / "Data",)
