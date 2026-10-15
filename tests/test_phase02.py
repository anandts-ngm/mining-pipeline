"""Phase 02 (Remote Sensing Preprocessing) tests against synthetic fixtures.

Phase 02 clips to Phase 01's AOIs (5 km / 1 km buffers), so the
real-run test runs Phase 00 (working copies) and Phase 01 (buffers + boundary) first.
"""

from __future__ import annotations

from pathlib import Path

from mining_pipeline.phases.base import RunContext


def _ctx(config, register, *, dry_run=False):
    return RunContext(config=config, register=register, run_id="test02", dry_run=dry_run)


def test_register_loader_carries_the_declared_processing_role(tmp_path):
    """A role the register states must survive being loaded, or it routes nothing.

    The column was added to both registers and Phase 02 reads ``rec.processing_role``, but the CSV
    loader never populated it - so every record arrived blank. Buduunkhad hid this because it binds
    by pinned numbering and falls back to the legacy number sets; Sant, binding by primary_phase,
    has no fallback and reprojected zero rasters while its gate still reported go.
    """

    from mining_pipeline.config import load_register

    path = tmp_path / "register.csv"
    path.write_text(
        "no,evidence_group,filename,file_type,primary_phase,methodology_action,"
        "is_sidecar,parent_file,processing_role\n"
        "1,02_Topography,dem.tif,raster,02,Clip,false,,dem-elevation\n"
        "2,06_Remote_Sensing,composite.tif,raster,02,Clip,false,,\n",
        encoding="utf-8",
    )

    records = load_register(path)

    assert records[0].processing_role == "dem-elevation"
    # A blank column stays blank rather than becoming a guess; that is what hands routing back to
    # the legacy numbering for an area that still relies on it.
    assert records[1].processing_role == ""


def test_artsat_routes_every_registered_phase02_raster():
    from mining_pipeline.config import load_register

    records = [
        record
        for record in load_register(Path("config/artsat_register.csv"))
        if record.primary_phase == "02" and record.file_type == "raster"
    ]

    assert len(records) == 10
    assert all(record.processing_role for record in records)
    assert {record.processing_role for record in records} == {
        "retired-palsar",
        "remote-sensing-composite",
        "sentinel-composite",
        "sentinel-lithology",
    }


def test_producing_no_raster_fails_the_gate_when_the_register_offered_some():
    """Nothing failing is not the same as everything succeeding.

    The item read the failure count alone, so a phase that routed no raster at all passed it. Sant
    reprojected zero rasters across several runs - its processing_role column was never parsed -
    and every run gated go while the note printed three honest zeros. What tells a real zero from
    a broken one is whether the register offered any raster to begin with.
    """

    from mining_pipeline.core.gates import GateStatus, evaluate_gate
    from mining_pipeline.core.qaqc import Decision, new_report

    def item(candidates: int, reprojected: int):
        produced_nothing = candidates > 0 and reprojected == 0
        report = new_report("02", "Remote Sensing Preprocessing")
        report.add(
            "Rasters reprojected/clipped",
            "recorded",
            decision=(
                Decision.FAIL
                if produced_nothing
                else (Decision.NA if candidates == 0 else Decision.PASS)
            ),
            note="",
        )
        return evaluate_gate(report, condition="x")

    # The case that hid two real defects.
    assert item(candidates=21, reprojected=0).status is GateStatus.BLOCKED
    # A register that routes no raster here is a legitimate zero, not a failure.
    assert item(candidates=0, reprojected=0).status is GateStatus.GO
    assert item(candidates=21, reprojected=21).status is GateStatus.GO
