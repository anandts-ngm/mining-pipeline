"""IP inside the magnetic workflows: an existing inversion is reused, a new one sees the terrain."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from rasterio.transform import from_origin
from shapely.geometry import LineString

from mining_pipeline.core.ip import workflow as ip_workflow
from mining_pipeline.core.magnetics.contracts import MagneticCampaignError, ProcessingState
from mining_pipeline.engine.workflows import magnetics
from tests.helpers.rasters import write_raster as _write_test_raster

EPSG = 32649


def _ip_delivery(root: Path, prefix: str, *, terrain_source: str = "a recorded DEM") -> Path:
    """One inverted line in the legacy root layout, as ``ip.process`` once wrote it."""

    root.mkdir(parents=True, exist_ok=True)
    along = np.array([12.5, 37.5, 62.5, 87.5])
    base = root / f"{prefix}_Phase11_IP_Inversion_L1"
    pd.DataFrame(
        {
            "line_id": "L1",
            "along_m": along,
            "easting": 600_000 + along,
            "northing": 5_000_012.5,
            "elevation_m": 612.5,
            "depth_m": 50.0,
            "cell_m": 25.0,
            "chargeability_mv_v": 2.0,
            "resistivity_ohm_m": 100.0,
            "in_core": True,
            "doi_index": 0.1,
        }
    ).to_parquet(f"{base}_Model_v01.parquet", index=False)
    pd.DataFrame({"line_id": ["L1"], "r_ohm": [1.0]}).to_parquet(
        f"{base}_Data_v01.parquet", index=False
    )
    pair = {"usable": True, "method": "reference pair"}
    Path(f"{base}_Metadata_v01.json").write_text(
        json.dumps(
            {
                "line_id": "L1",
                "array": "pole-pole",
                "dc": {"status": "FIT_TARGET_REACHED", "normalised_rms": 1.1},
                "ip": {"status": "FIT_TARGET_REACHED", "normalised_rms": 0.9},
                "settings": {"doi": True},
                "depth_of_investigation": {"dc": pair, "ip": pair, "threshold": 0.4},
                "terrain_source": terrain_source,
            }
        ),
        encoding="utf8",
    )
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        [
            {
                "line_id": "L1",
                "geometry": LineString([(600_000, 5_000_012.5), (600_100, 5_000_012.5)]),
            }
        ],
        geometry="geometry",
        crs=EPSG,
    ).to_file(root / f"{prefix}_Phase11_IP_Inversion_v01.gpkg", layer="ip_inversion_line")
    return root


def test_an_existing_ip_inversion_is_reused_rather_than_inverted_again(tmp_path, monkeypatch):
    def forbidden(*_args, **_kwargs):
        pytest.fail("an existing IP inversion must not be inverted again")

    monkeypatch.setattr(ip_workflow, "invert_delivered_lines", forbidden)
    delivery = _ip_delivery(tmp_path / "ip_run", "Test")
    state = ProcessingState()
    output = tmp_path / "campaign"
    support = magnetics._ip_inversion_support(
        SimpleNamespace(lines=pd.DataFrame({"line_id": ["L1"]})),
        output,
        data_prefix="Test",
        target_epsg=EPSG,
        state=state,
        existing=delivery,
    )
    assert support is not None and [line.line_id for line in support.lines] == ["L1"]
    assert all(path.is_relative_to(output) and path.is_file() for path in support.outputs)
    reloaded = ip_workflow.load_ip_inversion(output, "Test")
    assert reloaded is not None and reloaded.lines[0].metadata["terrain_source"] == "a recorded DEM"
    assert str(delivery) in str(state.metrics["ip_inversion_source"])
    assert state.metrics["ip_L1_terrain_source"] == "a recorded DEM"
    assert state.metrics["ip_L1_dc_normalised_rms"] == 1.1
    with pytest.raises(MagneticCampaignError, match="no IP inversion"):
        magnetics._ip_inversion_support(
            None,
            tmp_path / "other",
            data_prefix="Other",
            target_epsg=EPSG,
            state=ProcessingState(),
            existing=delivery,
        )


def _dem(path: Path) -> Path:
    _write_test_raster(
        path,
        width=10,
        height=10,
        count=1,
        dtype="float32",
        crs=f"EPSG:{EPSG}",
        transform=from_origin(600_000, 5_000_100, 10, 10),
        nodata=-9999,
        values=np.full((10, 10), 1500.0, dtype="float32"),
        indexes=1,
    )
    return path


def test_a_new_ip_inversion_uses_the_campaign_terrain_and_says_so(tmp_path, monkeypatch):
    captured = {}

    def invert(support, output_dir, **kwargs):
        captured.update(kwargs)
        return None

    monkeypatch.setattr(ip_workflow, "invert_delivered_lines", invert)
    dem = _dem(tmp_path / "terrain.tif")
    state = ProcessingState()
    magnetics._ip_inversion_support(
        SimpleNamespace(lines=pd.DataFrame({"line_id": ["L1"]})),
        tmp_path / "campaign",
        data_prefix="Test",
        target_epsg=EPSG,
        state=state,
        dem_path=dem,
        vertical_offset_m=-12.0,
        vertical_offset_basis="ground-survey alignment",
    )
    terrain = captured["terrain_of"]
    inside = np.asarray(terrain(np.array([600_050.0]), np.array([5_000_050.0])), dtype=float)
    outside = np.asarray(terrain(np.array([620_000.0]), np.array([5_020_000.0])), dtype=float)
    assert inside[0] == pytest.approx(1488.0)
    # Off the DEM the line keeps its surveyed station heights instead of a stand-in elevation.
    assert np.isnan(outside[0])
    source = captured["terrain_source"]
    assert "terrain.tif" in source and "-12" in source and "station" in source
    assert state.metrics["ip_terrain_source"] == source

    captured.clear()
    magnetics._ip_inversion_support(
        SimpleNamespace(lines=pd.DataFrame({"line_id": ["L1"]})),
        tmp_path / "campaign",
        data_prefix="Test",
        target_epsg=EPSG,
        state=ProcessingState(),
        dem_path=None,
    )
    assert captured["terrain_of"] is None
    assert "station elevations" in captured["terrain_source"]


def test_followup_reuses_an_existing_ip_inversion(tmp_path, monkeypatch):
    from mining_pipeline.engine.workflows.magnetic_followup import run_followup
    from tests.helpers.magnetic_campaign import _campaign_folder

    def forbidden(*_args, **_kwargs):
        pytest.fail("an existing IP inversion must not be inverted again")

    monkeypatch.setattr(ip_workflow, "invert_delivered_lines", forbidden)
    campaign = tmp_path / "campaign"
    campaign.mkdir()
    prefix, boundary = _campaign_folder(campaign)
    delivery = _ip_delivery(tmp_path / "ip_run", prefix)
    _proposal, outputs = run_followup(
        campaign, boundary=boundary, epsg=EPSG, project_name="Test", ip_delivery=delivery
    )
    reused = ip_workflow.load_ip_inversion(campaign, prefix)
    assert reused is not None
    assert set(reused.outputs) <= set(outputs)
