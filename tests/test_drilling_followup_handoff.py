from types import SimpleNamespace
from typing import cast

import geopandas as gpd
import pytest
from shapely.geometry import box

from mining_pipeline.core.drilling import historical_workings
from mining_pipeline.phases import phase11_followup
from mining_pipeline.phases.base import RunContext
from mining_pipeline.products import magnetic_atlas, magnetic_followup


def test_phase11_forwards_all_registered_historical_sources_and_gaps(tmp_path, monkeypatch):
    roots = (tmp_path / "historical-one", tmp_path / "historical-two")
    selection = historical_workings.ConfiguredHistoricalSources(
        roots,
        ({"resolution_status": "resolved", "path": str(roots[0])},),
        ("Registered historical sample source missing",),
    )
    magnetic_root = tmp_path / "magnetic"
    magnetic_root.mkdir()
    config = SimpleNamespace(
        raw_root=tmp_path / "raw",
        phase11_magnetic_roots=(magnetic_root,),
        phase11_ip_roots=(),
        target_epsg=32649,
        data_prefix="Test",
        register_prefix="Test",
        project=SimpleNamespace(name="Test"),
        ip_survey=SimpleNamespace(station_options=lambda: {}),
    )
    ctx = SimpleNamespace(
        dry_run=False, config=config, register=[], phase_dir=lambda _: tmp_path / "output"
    )
    boundary = gpd.GeoDataFrame(geometry=[box(0, 0, 1000, 1000)], crs=32649)  # ty: ignore[no-matching-overload]
    targets = boundary.assign(target_id="T1", decision="GO", final_rank=1)
    phase = phase11_followup.Phase11Followup()
    monkeypatch.setattr(phase, "_read_final_targets", lambda _: targets)
    monkeypatch.setattr(
        phase, "_read_layer", lambda _ctx, step, *_: None if step == "09" else boundary
    )
    monkeypatch.setattr(phase11_followup, "_has_native_magnetic_campaign", lambda _: True)
    monkeypatch.setattr(
        phase11_followup.magnetics,
        "attach_configured_phase11_campaign",
        lambda *_: SimpleNamespace(output_dir=tmp_path / "campaign"),
    )
    monkeypatch.setattr(
        phase11_followup.processed_geophysics, "build_ddip_support", lambda *_, **__: None
    )
    monkeypatch.setattr(
        phase11_followup.magnetics, "apply_readiness_coverage", lambda readiness, _: readiness
    )
    monkeypatch.setattr(
        phase11_followup.magnetic_processing, "resolve_registered_support", lambda *_: (None, None)
    )
    monkeypatch.setattr(magnetic_atlas, "resolve_atlas_context_for_config", lambda *_: None)
    monkeypatch.setattr(historical_workings, "configured_historical_sources", lambda _: selection)
    received = {}

    class FollowupReached(Exception):
        pass

    def followup(*args, **kwargs):
        received.update(kwargs)
        raise FollowupReached

    monkeypatch.setattr(magnetic_followup, "run_followup", followup)
    with pytest.raises(FollowupReached):
        phase.run(cast(RunContext, ctx))
    assert received.get("historical_source_selection") is selection
    assert selection.diagnostics[0] in phase._gaps
