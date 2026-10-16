"""Phase 03 reads a registered occurrence workbook only when the register assigns it to Phase 03."""

from __future__ import annotations

import openpyxl
import pytest

from mining_pipeline.core.spatial import vector_io
from mining_pipeline.phases.base import RunContext
from mining_pipeline.phases.phase00_archive import Phase00Archive
from mining_pipeline.phases.phase01_data_audit import Phase01DataAudit
from mining_pipeline.phases.phase03_geology_synthesis import Phase03GeologySynthesis


@pytest.mark.parametrize(("owner", "expected_points"), [("02", 0), ("03", 2)])
def test_occurrence_ingestion_follows_the_registered_owner(raw_archive, owner, expected_points):
    config, original, _raw = raw_archive
    config = config.model_copy(
        update={"project": config.project.model_copy(update={"slug": "ownership-test"})}
    )
    register = [
        record.model_copy(update={"primary_phase": owner}) if record.no == 68 else record
        for record in original
    ]
    ctx = RunContext(config=config, register=register, run_id="ownership03")
    Phase00Archive().run(ctx)
    audit = Phase01DataAudit()
    audit.prepare(ctx)
    audit.run(ctx)

    record = ctx.record_by_no(68)
    working = ctx.phase00_input_path(record)
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.append(["name", "commodity", "lon", "lat"])
    sheet.append(["SourceA", "Au", 96.50, 45.50])
    sheet.append(["SourceB", "Cu", 96.55, 45.52])
    workbook.save(working)
    source_bytes = working.read_bytes()

    phase = Phase03GeologySynthesis()
    phase.prepare(ctx)
    phase.run(ctx)

    evidence = next(
        (ctx.phase_dir("03") / "09_Geological_Evidence_Layers_GPKG").glob(
            "*Geological_Evidence*.gpkg"
        )
    )
    occurrences = vector_io.read_layer(evidence, "mineralized_points_point")
    assert len(occurrences) == expected_points
    assert working.read_bytes() == source_bytes
    if expected_points:
        assert set(occurrences.source_raw_input_no.astype(str)) == {"68"}
        assert (occurrences.validation_status == "Historical only").all()
    else:
        assert any("not assigned to Phase 03" in note for note in phase._notes)


def test_the_point_register_is_found_by_its_role_not_its_number(raw_archive):
    """Register numbers identify inputs; Buduunkhad's point register happens to be #68."""

    config, original, _raw = raw_archive
    renumbered = {66: 68, 68: 66}
    register = [
        record.model_copy(update={"no": renumbered.get(record.no, record.no)})
        for record in original
    ]
    ctx = RunContext(config=config, register=register, run_id="pointrole03")
    Phase00Archive().run(ctx)
    audit = Phase01DataAudit()
    audit.prepare(ctx)
    audit.run(ctx)

    record = next(r for r in register if r.processing_role == "mineralized-point-register")
    assert record.no == 66
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.append(["name", "commodity", "lon", "lat"])
    sheet.append(["SourceA", "Au", 96.50, 45.50])
    sheet.append(["SourceB", "Cu", 96.55, 45.52])
    workbook.save(ctx.phase00_input_path(record))

    phase = Phase03GeologySynthesis()
    phase.prepare(ctx)
    phase.run(ctx)

    evidence = next(
        (ctx.phase_dir("03") / "09_Geological_Evidence_Layers_GPKG").glob(
            "*Geological_Evidence*.gpkg"
        )
    )
    occurrences = vector_io.read_layer(evidence, "mineralized_points_point")
    assert len(occurrences) == 2
    assert set(occurrences.source_raw_input_no.astype(str)) == {"66"}
