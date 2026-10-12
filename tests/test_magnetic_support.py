import json
from types import SimpleNamespace
from typing import Any

import geopandas
import pytest
from shapely.geometry import Point, box

from mining_pipeline.core.magnetics.contracts import MagneticCampaignError
from mining_pipeline.core.magnetics.support import CampaignSupport, load_campaign_support
from mining_pipeline.engine.workflows import magnetics as magnetic_processing

gpd: Any = geopandas


def campaign(tmp_path):
    source = tmp_path / "campaign"
    source.mkdir()
    frame = gpd.GeoDataFrame(
        {"levelled_nt": [20.0, 30.0]}, geometry=[Point(1, 1), Point(2, 2)], crs=32646
    )
    frame.to_file(source / "Test_Campaign_Data.gpkg", layer="magnetic_observations_10hz")
    document = {
        "metrics": {"observations_10hz": 2, "production_lines": 1},
        "stage": "INVERSION_READY",
        "status": "PROVISIONAL_NON_SCORING",
        "data_gaps": ["No validated platform compensation"],
    }
    (source / "Test_Campaign_Manifest.json").write_text(json.dumps(document))
    (source / "Test_Merged_residual_tmi.tif").write_bytes(b"copied without raster transformation")
    boundary = gpd.GeoDataFrame(geometry=[box(0, 0, 3, 3)], crs=32646)
    return source, boundary


def test_completed_campaign_reused_without_reprocessing_raw_flights(tmp_path, monkeypatch):
    source, boundary = campaign(tmp_path)
    config = SimpleNamespace(
        phase11_magnetic_deliverables_root=source,
        phase10_magnetic_root=None,
        target_epsg=32646,
    )
    monkeypatch.setattr(
        magnetic_processing,
        "run_magnetic_trial",
        lambda **kwargs: pytest.fail("completed campaign must not reprocess acquisition"),
    )
    outputs, sources, notes, gaps = [], [], [], []
    result = magnetic_processing.attach_configured_phase10_trial(
        SimpleNamespace(config=config),
        tmp_path / "phase10",
        boundary,
        SimpleNamespace(outputs=outputs),
        sources,
        notes,
        gaps,
    )
    assert isinstance(result, CampaignSupport)
    assert result.observation_count == 2
    assert all(path.is_file() for path in outputs)
    assert len(sources) == 3
    assert "INVERSION_READY" in notes[0]
    assert gaps == ["No validated platform compensation"]


def test_campaign_count_mismatch_fails_before_copy(tmp_path):
    source, boundary = campaign(tmp_path)
    manifest = source / "Test_Campaign_Manifest.json"
    document = json.loads(manifest.read_text())
    document["metrics"]["observations_10hz"] = 3
    manifest.write_text(json.dumps(document))
    with pytest.raises(MagneticCampaignError, match="disagree"):
        load_campaign_support(source, tmp_path / "out", target_epsg=32646, boundary=boundary)
    assert not (tmp_path / "out").exists()


def test_campaign_from_another_licence_is_rejected(tmp_path):
    source, _ = campaign(tmp_path)
    boundary = gpd.GeoDataFrame(geometry=[box(10, 10, 20, 20)], crs=32646)
    with pytest.raises(MagneticCampaignError, match="no observations"):
        load_campaign_support(source, tmp_path / "out", target_epsg=32646, boundary=boundary)
