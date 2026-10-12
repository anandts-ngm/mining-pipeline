"""Registered KOMPSAT imagery is reported as unsupported now that its adapter is retired."""

from __future__ import annotations

from typing import cast

from mining_pipeline.phases import phase02_remote_sensing as module
from tests.helpers.phase02 import _context, _record, _run_routing_only


def test_registered_kompsat_band_is_reported_as_an_unsupported_input(tmp_path, monkeypatch):
    phase = module.Phase02RemoteSensing()
    ctx = _context(tmp_path, binding="primary_phase")

    def forbidden_read(record):
        raise AssertionError(f"retired imagery was opened: {record.filename}")

    ctx.phase00_input_path = forbidden_read
    record = _record(120, "customPAN.tif", role="kompsat-band")
    result = _run_routing_only(phase, ctx, record, tmp_path, monkeypatch)

    assert phase._outputs == []
    row = phase._rows[0]
    assert row["no"] == 120
    assert row["decision"] == "Unsupported"
    assert row["note"] == "KOMPSAT adapter retired; registered imagery not processed"
    assert row["validation_status"] == "Support evidence only"

    retired = cast(list[dict[str, object]], result.facts["unsupported_inputs"])
    assert retired == [
        {
            "no": 120,
            "filename": "customPAN.tif",
            "evidence_group": "terrain",
            "reason": "KOMPSAT adapter retired; registered imagery not processed",
        }
    ]
    limitations = cast(list[str], result.facts["limitations"])
    assert any("customPAN.tif" in item for item in limitations)

    report = phase.qaqc(ctx)
    unsupported = next(item for item in report.items if "without a supported adapter" in item.item)
    assert unsupported.decision.value == "N/A"
    assert "customPAN.tif" in unsupported.note
    # An input with no adapter is not a raster this phase was asked to normalise, so it neither
    # passes nor fails that item; it is reported in its own row instead.
    normalized = next(item for item in report.items if "Rasters normalized" in item.item)
    assert normalized.decision.value == "N/A"


def test_area_without_kompsat_reports_no_unsupported_input(tmp_path, monkeypatch):
    phase = module.Phase02RemoteSensing()
    ctx = _context(tmp_path, binding="primary_phase")
    record = _record(5, "notes.pdf", role="")
    record.file_type = "pdf"
    result = _run_routing_only(phase, ctx, record, tmp_path, monkeypatch)

    assert result.facts["unsupported_inputs"] == []
    assert result.facts["limitations"] == [
        "Support evidence only",
        "Not ore proof; requires field/lab validation",
    ]
    report = phase.qaqc(ctx)
    assert not any("without a supported adapter" in item.item for item in report.items)
