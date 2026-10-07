"""A legacy input number cannot override a dynamically bound phase owner."""

from __future__ import annotations

import openpyxl
import pytest

from mining_pipeline.core.spatial import vector_io
from mining_pipeline.phases.base import RunContext
from mining_pipeline.phases.phase00_archive import Phase00Archive
from mining_pipeline.phases.phase01_data_audit import Phase01DataAudit
from mining_pipeline.phases.phase03_geology_synthesis import Phase03GeologySynthesis


@pytest.mark.parametrize(
    ("binding", "owner", "expected_points"),
    [("primary_phase", "02", 0), ("primary_phase", "03", 2), ("pinned", "02", 2)],
)
def test_occurrence_ingestion_respects_executable_phase_binding(
    raw_archive, binding, owner, expected_points
):
    config, original, _raw = raw_archive
    config = config.model_copy(
        update={
            "project": config.project.model_copy(
                update={"slug": "ownership-test" if binding == "primary_phase" else "buduunkhad"}
            ),
            "input_register": config.input_register.model_copy(update={"phase_binding": binding}),
        }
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
