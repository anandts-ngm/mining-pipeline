"""Phase 00 (Raw Files Archive) tests against synthetic fixtures."""

from __future__ import annotations

import pytest

from mining_pipeline.config import InputRecord
from mining_pipeline.core.datasets import paths
from mining_pipeline.core.datasets.registers import read_checksum_register_csv
from mining_pipeline.core.gates import GateStatus
from mining_pipeline.phases.base import RunContext
from mining_pipeline.phases.phase00_archive import Phase00Archive


def _ctx(config, register, *, dry_run=False, override=False):
    return RunContext(
        config=config, register=register, run_id="test00", dry_run=dry_run, override=override
    )


def test_archive_rejects_escaping_destination_before_copying(raw_archive):
    config, register, _raw_root = raw_archive
    altered = register[0].model_copy(update={"evidence_group": "../outside-archive"})
    ctx = _ctx(config, [altered, *register[1:]])
    victim = ctx.phase_dir("00").parent / "outside-archive" / altered.filename
    victim.parent.mkdir(parents=True)
    victim.write_bytes(b"unrelated original")
    with pytest.raises(ValueError, match="archive|component"):
        Phase00Archive().run(ctx)
    assert victim.read_bytes() == b"unrelated original"


def test_phase00_real_run(raw_archive):
    config, register, raw_root = raw_archive
    ctx = _ctx(config, register)
    phase = Phase00Archive()
    phase.prepare(ctx)
    result = phase.run(ctx)

    archive = paths.phase_dir(config.output_root, "00")
    prefix = config.register_prefix
    inv = archive / f"{prefix}_{len(register)}Input_Master_Inventory.xlsx"
    integ = archive / f"{prefix}_Raw_Data_Integrity_Log.xlsx"
    checksum = archive / "SHA-256_Checksum_Register.csv"
    for p in (inv, integ, checksum):
        assert p.exists(), f"missing {p.name}"

    # checksum register has one row per raw file present in the synthetic archive
    checks = read_checksum_register_csv(checksum)
    assert len(checks) == len(register)

    # working copies materialised (e.g. the boundary KMZ into its group folder)
    boundary = ctx.record_by_no(config.boundary.input_no)
    wc = archive / boundary.evidence_group / boundary.filename
    assert wc.exists()

    # raw archive left untouched
    assert result.status == "ok"

    report = phase.qaqc(ctx)
    assert report.passed
    decision = phase.gate(report, ctx)
    assert decision.status is GateStatus.GO


def test_phase00_raw_is_untouched(raw_archive):
    config, register, raw_root = raw_archive
    from mining_pipeline.core.datasets import raw_guard

    before = {r.relative_path: r.sha256 for r in raw_guard.build_checksum_records(raw_root)}
    ctx = _ctx(config, register)
    phase = Phase00Archive()
    phase.prepare(ctx)
    phase.run(ctx)
    after = raw_guard.verify_against(raw_root, before)
    assert after.ok, after.summary()


def test_phase00_dry_run_produces_a_plan_without_scientific_artifacts(project):
    config, register, _tmp = project
    ctx = _ctx(config, register, dry_run=True)
    phase = Phase00Archive()
    phase.prepare(ctx)
    result = phase.run(ctx)
    assert result.status == "dry-run"
    assert result.outputs == []
    assert not any(path.is_file() for path in ctx.phase_dir("00").rglob("*"))
    assert "no inputs processed" in result.messages[0]


@pytest.mark.parametrize(
    "filename", ["MasterRegister_Explanation.docx", "Historical_Report.pdf", "README.txt"]
)
def test_phase00_archives_unregistered_supplementary_documents(raw_archive, filename):
    config, register, raw_root = raw_archive
    supp = raw_root / "ZZ_DataRoom" / filename
    supp.parent.mkdir(parents=True, exist_ok=True)
    supp.write_bytes(b"supplementary register doc not present in input_register")

    ctx = _ctx(config, register)
    phase = Phase00Archive()
    phase.prepare(ctx)
    result = phase.run(ctx)
    assert result.status == "ok"

    archive = paths.phase_dir(config.output_root, "00")
    archived = archive / Phase00Archive.SUPPLEMENTARY_DIR / "ZZ_DataRoom" / filename
    assert archived.exists(), "supplementary (unregistered) raw file was not archived"
    assert archived.read_bytes() == supp.read_bytes()  # byte-identical copy
    assert phase._supplementary == 1


def test_phase00_archives_only_the_resolved_registered_duplicate(raw_archive):
    config, register, raw_root = raw_archive
    source = next(path for path in raw_root.rglob(register[0].filename))
    duplicate = raw_root / "duplicate-group" / source.name
    duplicate.parent.mkdir()
    duplicate.write_bytes(source.read_bytes())

    ctx = _ctx(config, register)
    phase = Phase00Archive()
    phase.prepare(ctx)

    result = phase.run(ctx)

    assert result.status == "ok"
    assert phase._supplementary == 0
    assert len(phase._checksums) == len(register)


def test_phase00_excludes_unregistered_processed_exports_but_keeps_registered_rasters(raw_archive):
    config, register, raw_root = raw_archive
    exports = raw_root / "Processed_Exports"
    exports.mkdir()
    ignored = [exports / name for name in ("merged.tif", "targets.gpkg", "assay_copy.csv")]
    for path in ignored:
        path.write_bytes(b"unregistered processed output")

    ctx = _ctx(config, register)
    phase = Phase00Archive()
    phase.prepare(ctx)
    result = phase.run(ctx)

    archive = ctx.phase_dir("00")
    checksummed = {record.relative_path for record in phase._checksums}
    assert all(path.relative_to(raw_root).as_posix() not in checksummed for path in ignored)
    assert not any(path.name in {item.name for item in ignored} for path in archive.rglob("*"))
    rasters = [record for record in register if record.filename.casefold().endswith(".tif")]
    assert rasters
    for record in rasters:
        copied = archive / record.evidence_group / record.filename
        assert (
            copied.read_bytes() == (raw_root / record.evidence_group / record.filename).read_bytes()
        )
    assert result.facts["supplementary_source_files"] == 0
    assert result.facts["checksummed_files"] == len(register)


def test_phase00_copies_file_geodatabase_once_as_registered_dataset(raw_archive):
    config, register, raw_root = raw_archive
    original = register[0]
    geodatabase = raw_root / original.evidence_group / "project.gdb"
    geodatabase.mkdir()
    (geodatabase / "a00000001.gdbtable").write_bytes(b"features")
    (geodatabase / "a00000001.gdbtablx").write_bytes(b"index")
    replacement = InputRecord(
        no=original.no,
        evidence_group=original.evidence_group,
        filename=geodatabase.name,
        relative_path=geodatabase.relative_to(raw_root).as_posix(),
        file_type="file_geodatabase",
        primary_phase=original.primary_phase,
        methodology_action="Use the named boundary layer.",
    )
    selected = [replacement, *register[1:]]
    ctx = _ctx(config, selected)
    phase = Phase00Archive()
    phase.prepare(ctx)

    phase.run(ctx)

    working = (
        paths.phase_dir(config.output_root, "00")
        / replacement.evidence_group
        / replacement.filename
    )
    assert (working / "a00000001.gdbtable").read_bytes() == b"features"
    assert (working / "a00000001.gdbtablx").read_bytes() == b"index"
    supplementary = paths.phase_dir(config.output_root, "00") / phase.SUPPLEMENTARY_DIR
    assert not (supplementary / replacement.relative_path).exists()
