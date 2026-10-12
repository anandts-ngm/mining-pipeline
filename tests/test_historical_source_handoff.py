from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, cast

from mining_pipeline.core.drilling import historical_workings
from mining_pipeline.engine.workflows import magnetics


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


def test_registered_followup_consumes_configured_historical_identity_and_records(
    project, monkeypatch
):
    import geopandas as gpd
    from shapely.geometry import Point, box

    from mining_pipeline.core.datasets.fingerprints import sha256_file
    from mining_pipeline.engine.workflows.operations import resolve_operation
    from mining_pipeline.phases.base import RunContext

    cfg, register, work = project
    historical_root = work / "registered" / "previous-work"
    historical_root.mkdir(parents=True)
    original = historical_root / "3694_report.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"SAMPLE_ID": ["C01"], "Depth": ["74.0"], "Year": [1982], "report": [3694]},
        geometry=[Point(314000, 5096000)],
        crs=cfg.target_epsg,
    ).to_file(original, layer="3694_wells", driver="GPKG")
    digest = sha256_file(original)
    selected = historical_workings.ConfiguredHistoricalSources(
        (historical_root,),
        (
            {
                "resolution_status": "resolved",
                "input_record": {"no": 71},
                "path": str(original),
                "sha256": digest,
                "file": original.name,
            },
        ),
        ("input 72 missing",),
    )
    monkeypatch.setattr(historical_workings, "configured_historical_sources", lambda _: selected)
    campaign = work / "sealed-campaign"
    campaign.mkdir()
    (campaign / "Test_Phase11_Magnetic_Campaign_Manifest_v01.json").write_text(
        json.dumps(
            {
                "status": "PROVISIONAL_NON_SCORING",
                "settings": {},
            }
        )
    )
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "anomaly_id": ["AN-001"],
            "rank": [1],
            "footprint_m": [300.0],
            "residual_tmi_nt": [300.0],
            "strength": ["high"],
        },
        geometry=[Point(314050, 5096050)],
        crs=cfg.target_epsg,
    ).to_file(
        campaign / "Test_Phase11_Magnetic_Campaign_Data_v01.gpkg",
        layer="magnetic_anomaly_picks",
        driver="GPKG",
    )
    before = {path: sha256_file(path) for path in campaign.iterdir()}
    boundary = work / "boundary.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[box(313500, 5095500, 314500, 5096500)],
        crs=cfg.target_epsg,
    ).to_file(boundary, layer="licence", driver="GPKG")
    invocation = work / "operation.json"
    invocation.write_text(
        json.dumps(
            {
                "inputs": {"campaign": str(campaign), "boundary": str(boundary), "dem": None},
                "parameters": {"settings": {"max_holes": 4, "dip_deg": -60}},
            }
        )
    )
    operation = resolve_operation("magnetics.followup", invocation)
    operation.bind_context(cfg, register)
    assert original in {item.path for item in operation.input_candidates()}
    ctx = RunContext(cfg, register, "historical-followup", run_isolated=True, active_phase_id="11")
    result = operation.run(ctx)
    output = ctx.phase_dir("11") / "scientific"
    support = historical_workings.load_historical_workings(output, "Test")
    assert support is not None and len(support.collars) == 1
    collar = support.collars.iloc[0]
    assert collar.label == "C01" and collar.depth_m == 74
    assert collar.source_sha256 == digest
    assert support.manifest is not None
    manifest = json.loads(support.manifest.read_text())
    assert any(row.get("input_record") == {"no": 71} for row in manifest["sources"])
    assert "input 72 missing" in manifest["notes"]
    assert cast(dict[str, Any], result.facts["result"])["settings"]["max_holes"] == 4
    assert operation.qaqc(ctx).passed
    assert {path: sha256_file(path) for path in campaign.iterdir()} == before
    assert sha256_file(original) == digest
