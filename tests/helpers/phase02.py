"""Shared synthetic fixtures for phase02 tests."""

from __future__ import annotations

import logging
from contextlib import nullcontext
from types import SimpleNamespace


def _context(tmp_path, *, binding="pinned"):
    return SimpleNamespace(
        config=SimpleNamespace(
            input_register=SimpleNamespace(phase_binding=binding),
            data_prefix="Survey",
            register_prefix="Survey",
            target_epsg=32647,
        ),
        logger=logging.getLogger(__name__),
        phase_dir=lambda phase_id: tmp_path / phase_id,
        phase00_input_path=lambda record: tmp_path / "source" / record.filename,
    )


def _record(no, filename, *, role="dem-elevation", profile_id=""):
    return SimpleNamespace(
        no=no,
        filename=filename,
        evidence_group="terrain",
        processing_role=role,
        processing_profile_id=profile_id,
        file_type="raster",
    )


def _run_routing_only(phase, ctx, record, tmp_path, monkeypatch, *, aoi=None):
    ctx.dry_run = False
    ctx.run_id = "route"
    ctx.source_run_id_for = lambda _: "source"
    ctx.step = lambda _: nullcontext()
    ctx.records_for_phase = lambda _: [record]
    ctx.config.phase02_geological_deliverables_root = None
    ctx.config.project = SimpleNamespace(name="Survey", project_code="Survey")
    monkeypatch.setattr(phase, "_load_buffer_aoi", lambda *a: aoi)
    monkeypatch.setattr(phase, "_write_handover", lambda *a: None)
    monkeypatch.setattr(phase, "_write_geology_project", lambda *a: 0)
    monkeypatch.setattr(phase, "_do_anomaly_stack", lambda *a: None)
    return phase.run(ctx)
