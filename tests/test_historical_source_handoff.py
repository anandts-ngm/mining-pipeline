from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from mining_pipeline import cli
from mining_pipeline.core.drilling import historical_workings
from mining_pipeline.engine.workflows import magnetics
from mining_pipeline.products import magnetic_atlas, magnetic_followup


def _selection(tmp_path):
    return historical_workings.ConfiguredHistoricalSources(
        (tmp_path / "registered" / "previous-work",),
        ({"resolution_status": "resolved", "input_record": {"no": 71}},),
        ("input 72 missing",),
    )


def test_campaign_retains_every_registered_root_identity_and_missing_source(tmp_path, monkeypatch):
    selected = _selection(tmp_path)
    received = {}

    def build(roots, output, **kwargs):
        received.update(roots=roots, output=output, **kwargs)

    monkeypatch.setattr(historical_workings, "build_historical_workings", build)
    state = SimpleNamespace(metrics={}, gaps=[])
    magnetics._historical_support(
        (tmp_path / "campaign", None),
        tmp_path / "output",
        data_prefix="Test",
        target_epsg=32649,
        terrain_of=None,
        state=state,
        historical_source_selection=selected,
    )
    assert set(received["roots"]) == {tmp_path / "campaign", *selected.roots}
    assert received["registered_sources"] == selected.records
    assert received["source_diagnostics"] == selected.diagnostics
    assert "input 72 missing" in state.gaps


def test_followup_cli_consumes_configured_selection_without_singular_folder_guess(
    tmp_path, monkeypatch
):
    selected = _selection(tmp_path)
    cfg = SimpleNamespace(
        raw_root=tmp_path / "raw",
        target_epsg=32649,
        project=SimpleNamespace(name="Test"),
        phase11_magnetic_roots=(),
        ip_survey=SimpleNamespace(station_options=lambda: {}),
    )
    received = {}
    monkeypatch.setattr(cli, "load_project", lambda _: (cfg, []))
    monkeypatch.setattr(historical_workings, "configured_historical_sources", lambda _: selected)
    monkeypatch.setattr(
        "mining_pipeline.core.magnetics.processing.resolve_registered_support",
        lambda *_: (None, None),
    )
    monkeypatch.setattr(magnetic_atlas, "resolve_atlas_context_for_config", lambda *_: None)
    monkeypatch.setattr(magnetic_followup, "base_cell_m", lambda _: None)

    def followup(*args, **kwargs):
        received.update(kwargs)
        return SimpleNamespace(
            summary=lambda: {"trenches": 0, "trench_metres": 0, "scout_holes": 0, "drill_metres": 0}
        ), ()

    monkeypatch.setattr(magnetic_followup, "run_followup", followup)
    cli.magnetics_followup(config=Path("config.json"), deliverables=tmp_path, max_holes=4, dip=-60)
    assert received.get("historical_source_selection") is selected
