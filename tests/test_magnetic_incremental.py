import json
from dataclasses import asdict

import geopandas as gpd
import pandas as pd
from shapely.geometry import Point

from mining_pipeline.core.magnetics import incremental
from mining_pipeline.core.magnetics.contracts import CampaignSettings


def test_reused_scopes_keep_their_inversion_metrics_under_their_current_name():
    document = {"metrics": {"block_B02_observations": 7}}
    old = {
        "metrics": {
            "block_B01_scalar_rmse_nt": 3.5,
            "block_B01_observations": 9,
            "block_B09_scalar_rmse_nt": 1.0,
            "inversion_mode": "both",
            "inversion_skipped_blocks": "B03",
        }
    }
    decisions = [
        {"scope": "block_B02", "previous_scope": "block_B01", "action": "REUSED"},
        {"scope": "block_B05", "previous_scope": None, "action": "REINVERTED"},
    ]
    incremental._carry_reused_metrics(document, old, decisions)
    metrics = document["metrics"]
    assert metrics["block_B02_scalar_rmse_nt"] == 3.5
    assert metrics["block_B02_observations"] == 7  # this run's own value stays
    assert "block_B09_scalar_rmse_nt" not in metrics and "block_B05_scalar_rmse_nt" not in metrics
    assert metrics["inversion_mode"] == "both" and metrics["inversion_skipped_blocks"] == "B03"
    assert metrics["inversion_scopes"] == 2


def test_refresh_uses_the_same_conservative_uncertainty_as_initial_inversion(tmp_path, monkeypatch):
    manifest = tmp_path / "Test_Magnetic_Campaign_Manifest_v01.json"
    document = {
        "settings": asdict(CampaignSettings(target_epsg=32646, inversion_mode="none")),
        "metrics": {"lolo_rmse_nt": 90.0},
        "status": "PROVISIONAL_NON_SCORING",
        "checks": {},
        "data_gaps": ["No inversion was run: mode none", "No base coverage"],
    }
    frame = gpd.GeoDataFrame(
        pd.DataFrame({"uncertainty_nt": [2.0], "line_id": ["L1"], "geometry": [Point(1, 2)]}),
        crs=32646,
    )  # ty: ignore[no-matching-overload]
    frames = {"magnetic_observations_10hz": frame}
    monkeypatch.setattr(incremental, "_campaign", lambda _: (manifest, document, frames))
    monkeypatch.setattr(incremental, "_scopes", lambda *args: [])
    incremental.refresh(tmp_path, previous=None, dem=tmp_path / "dem.tif")
    delivered = gpd.read_file(tmp_path / "Test_Magnetic_Campaign_Data_v01.gpkg")
    assert delivered.uncertainty_nt.tolist() == [90.0]
    assert (
        json.loads(manifest.read_text())["metrics"]["provisional_inversion_uncertainty_floor_nt"]
        == 90
    )
    assert document["data_gaps"] == ["No base coverage"]
