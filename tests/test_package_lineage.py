"""A package's lineage: the runs behind it, every file they read, and where on Drive each came
from."""

from __future__ import annotations

import csv
import json
from pathlib import Path

from mining_pipeline.core.datasets.package_lineage import (
    drive_origins,
    lineage,
    run_root,
    with_origins,
)

SHA_A = "a" * 64
SHA_B = "b" * 64


def _run(root: Path, run_id: str, entries: list[dict], qualification: str = "") -> Path:
    run = root / "runs" / run_id
    scientific = run / "phases" / "09" / "scientific"
    scientific.mkdir(parents=True)
    (run / "run_manifest.json").write_text(
        json.dumps(
            {
                "run_id": run_id,
                "finished_at": "2026-11-03T01:02:03+00:00",
                "workflow": {"id": "assays.process"},
                "execution_identity": {"code_version": "0.8.1:abc"},
                "input_snapshots": [{"phase_id": "09", "entries": entries}],
            }
        ),
        encoding="utf-8",
    )
    (scientific / "Operation_Facts.json").write_text(
        json.dumps({"result": {"qualification": qualification}}), encoding="utf-8"
    )
    return scientific


def _entry(path: Path, sha: str, key: str = "native_source", status: str = "consumed") -> dict:
    return {
        "configured_path": str(path),
        "sha256": sha,
        "size_bytes": 10,
        "source_keys": [key],
        "status": status,
    }


def test_the_lineage_follows_each_run_back_to_the_files_outside_any_run(tmp_path):
    archive = tmp_path / "INPUTS" / "licence"
    raw = archive / "geochem" / "UB1.csv"
    upstream = _run(
        tmp_path / "work",
        "assays-r1",
        [_entry(raw, SHA_A), _entry(archive / "skipped.csv", SHA_B, status="missing")],
        qualification="Results as the certificates report them.",
    )
    package_input = _run(
        tmp_path / "work",
        "package-r1",
        [
            _entry(upstream / "Assay_Fences.csv", "c" * 64, key="assay_run"),
            _entry(tmp_path / "config.json", "d" * 64, key="native_spec"),
        ],
    )
    assert run_root(upstream / "Assay_Fences.csv") == upstream.parents[2]
    runs, files = lineage([package_input])
    # The package's own input run first, then the run behind it; the upstream run's output is
    # followed into that run rather than listed, and an unconsumed entry is not a source.
    assert [run.run_id for run in runs] == ["package-r1", "assays-r1"]
    assert runs[1].qualification == "Results as the certificates report them."
    assert sorted((Path(f.path).name, f.read_by, f.role) for f in files) == [
        ("UB1.csv", "assays-r1", "native_source"),
        ("config.json", "package-r1", "native_spec"),
    ]


def test_an_earlier_runs_checkpoints_a_run_resumed_from_are_working_state_not_sources(tmp_path):
    # An IP run resumes from the .ip_cache checkpoints of an earlier run that never sealed; they
    # are intermediate numbers from the same raw data the run lists, not sources of their own.
    raw = tmp_path / "INPUTS" / "licence" / "ip" / "AJ-1-L1.bin"
    cache = tmp_path / "work" / "checkpoints" / "ip-r1" / ".ip_cache" / "AJ_1_L1" / "fit.npz"
    resumed = _run(
        tmp_path / "work",
        "ip-r2",
        [_entry(raw, SHA_A), _entry(cache, SHA_B, key="previous_delivery")],
    )
    runs, files = lineage([resumed])
    assert [run.run_id for run in runs] == ["ip-r2"]
    assert [Path(f.path).name for f in files] == ["AJ-1-L1.bin"]


def test_each_file_takes_its_drive_origin_by_its_bytes_or_its_archive_path(tmp_path):
    licence = tmp_path / "INPUTS" / "licence"
    governance = licence / "0. Governance"
    (governance / "Previous register versions").mkdir(parents=True)
    with (governance / "Inventory.csv").open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(["Source_Tree", "Source_Path", "Current_Path", "Drive_File_ID"])
        writer.writerow(
            ["Drive 1AbCdEfGhIjK (Licence\\Acquisition)", "Raw\\a.csv", "geochem\\a.csv", ""]
        )
    with (governance / "Pull_MANIFEST.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["local_path", "sha256", "drive_id", "drive_path"])
        writer.writerow(["geochem/b.csv", SHA_B, "1FileIdOfB000", "3. Geochemistry/b.csv"])
    # A superseded register version is not read.
    with (governance / "Previous register versions" / "Old.csv").open("w", newline="") as handle:
        csv.writer(handle).writerows([["sha256", "drive_id"], [SHA_A, "1WrongOldId00"]])
    origins = drive_origins(governance, licence)
    from mining_pipeline.core.datasets.package_lineage import SourceFile

    files = [
        SourceFile(str(licence / "geochem" / "a.csv"), SHA_A, 1, "native_source", "r1"),
        SourceFile(str(licence / "geochem" / "b.csv"), SHA_B, 1, "native_source", "r1"),
        SourceFile(str(tmp_path / "elsewhere.json"), "e" * 64, 1, "native_spec", "r1"),
    ]
    a, b, other = with_origins(files, archive_root=tmp_path / "INPUTS", origins=origins)
    assert a.archive_path == "licence/geochem/a.csv"
    assert (a.drive_folder_id, a.drive_tree, a.drive_path) == (
        "1AbCdEfGhIjK",
        "Licence\\Acquisition",
        "Raw/a.csv",
    )
    assert a.drive_file_id == "" and a.drive_link.endswith("/folders/1AbCdEfGhIjK")
    assert (b.drive_file_id, b.drive_path) == ("1FileIdOfB000", "3. Geochemistry/b.csv")
    assert b.drive_link == "https://drive.google.com/file/d/1FileIdOfB000/view"
    assert other.archive_path == "" and other.drive_link == ""
