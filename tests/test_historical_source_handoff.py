from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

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


def _registered_report(root, epsg):
    """One digitised historical well in a registered report GeoPackage, with its selection."""

    import geopandas as gpd
    from shapely.geometry import Point

    from mining_pipeline.core.datasets.fingerprints import sha256_file

    historical_root = root / "registered" / "previous-work"
    historical_root.mkdir(parents=True)
    original = historical_root / "3694_report.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"SAMPLE_ID": ["C01"], "Depth": ["74.0"], "Year": [1982], "report": [3694]},
        geometry=[Point(314000, 5096000)],
        crs=epsg,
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
    return original, digest, selected


@pytest.mark.parametrize("identifier", ["magnetics.process", "magnetics.bodies"])
def test_registered_historical_sources_are_bound_to_magnetic_operations(
    project, monkeypatch, identifier
):
    import geopandas as gpd
    from shapely.geometry import box

    from mining_pipeline.engine.workflows.operations import resolve_operation

    cfg, register, work = project
    original, _digest, selected = _registered_report(work, cfg.target_epsg)
    monkeypatch.setattr(historical_workings, "configured_historical_sources", lambda _: selected)
    campaign = work / "sealed-campaign"
    campaign.mkdir()
    boundary = work / "boundary.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[box(313500, 5095500, 314500, 5096500)],
        crs=cfg.target_epsg,
    ).to_file(boundary, layer="licence", driver="GPKG")
    inputs = {"boundary": str(boundary), "dem": None, "source_roots": []}
    if identifier == "magnetics.bodies":
        inputs["campaign"] = str(campaign)
    invocation = work / "operation.json"
    invocation.write_text(json.dumps({"inputs": inputs}))
    operation = resolve_operation(identifier, invocation)
    operation.bind_context(cfg, register)
    assert operation.historical_sources is selected
    assert original in {item.path for item in operation.input_candidates()}


def test_campaign_records_configured_historical_identity_and_gaps(tmp_path):
    from mining_pipeline.core.datasets.fingerprints import sha256_file
    from mining_pipeline.core.magnetics import bodies

    original, digest, selected = _registered_report(tmp_path, 32649)
    output = tmp_path / "campaign"
    state = SimpleNamespace(metrics={}, gaps=[])
    magnetics._historical_support(
        (),
        output,
        data_prefix="Test",
        target_epsg=32649,
        terrain_of=bodies.terrain_sampler(None, epsg=32649, fallback_elevation=float("nan")),
        state=state,
        historical_source_selection=selected,
    )
    support = historical_workings.load_historical_workings(output, "Test")
    assert support is not None and len(support.collars) == 1
    collar = support.collars.iloc[0]
    assert collar.label == "C01" and collar.depth_m == 74
    assert collar.source_sha256 == digest
    assert support.manifest is not None
    manifest = json.loads(support.manifest.read_text())
    assert any(row.get("input_record") == {"no": 71} for row in manifest["sources"])
    assert "input 72 missing" in manifest["notes"]
    assert state.metrics["historical_collars"] == 1
    assert "input 72 missing" in state.gaps
    assert sha256_file(original) == digest
