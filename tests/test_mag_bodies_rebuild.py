"""Rebuilding bodies keeps a complete campaign and writes only into the operation's copy."""

from __future__ import annotations

import json

import numpy as np

from mining_pipeline.engine.publication.delivery_refresh import clone_delivery
from mining_pipeline.engine.workflows.magnetics import _campaign_package, rebuild_campaign_bodies
from tests.helpers.magnetic_campaign import EPSG, GROUND, _campaign_folder


def _mvi_model(scope_dir, centre):
    """A saved MVI amplitude model with one compact source beneath the strongest pick."""

    import pyvista as pv

    x, y = centre
    grid = pv.ImageData(
        dimensions=(21, 21, 13), spacing=(25.0, 25.0, 25.0), origin=(x - 250, y - 250, GROUND - 300)
    )
    points = np.asarray(grid.cell_centers().points, dtype=float)
    distance2 = (
        (points[:, 0] - x) ** 2 + (points[:, 1] - y) ** 2 + (points[:, 2] - GROUND + 120) ** 2
    )
    grid.cell_data["magnetization_amplitude_si"] = 0.05 * np.exp(-distance2 / 80.0**2) + 1e-4
    grid.cast_to_unstructured_grid().save(
        str(scope_dir / f"{scope_dir.name}_MVI_Sparse_Spherical_Model_v01.vtu")
    )


def test_rebuilt_bodies_leave_a_complete_campaign(tmp_path):
    import geopandas as gpd

    campaign = tmp_path / "campaign"
    campaign.mkdir()
    prefix, boundary = _campaign_folder(campaign)
    picks = gpd.read_file(
        campaign / f"{prefix}_Phase11_Magnetic_Campaign_Data_v01.gpkg",
        layer="magnetic_anomaly_picks",
    )
    _mvi_model(
        campaign / "inversion" / "block_MAG_B01",
        (float(picks.geometry.iloc[0].x), float(picks.geometry.iloc[0].y)),
    )
    output = tmp_path / "bodies_run"
    clone_delivery(campaign, output)

    facts = rebuild_campaign_bodies(
        output, epsg=EPSG, project_name="Test", run_id="bodies-test", boundary=boundary
    )

    assert facts["body_surfaces"] > 0
    assert all(
        row["decision_use"] in {"eligible", "diagnostic_only"} and row["fit_status"]
        for row in facts["bodies"]
    )
    assert all(row["qualification"] for row in facts["bodies"])
    assert f"{prefix}_Phase11_Magnetic_3D_Scene_v01.html" in facts["outputs"]
    assert f"{prefix}_Phase11_Magnetic_Interpretation.qgz" in facts["outputs"]
    json.dumps(facts, allow_nan=False, default=str)
    # The rebuilt folder is still a whole campaign: its manifest and package are found again.
    assert _campaign_package(output)[0] == prefix
    scene = (output / f"{prefix}_Phase11_Magnetic_3D_Scene_v01.html").read_text(encoding="utf-8")
    assert '"bodies": [' in scene
    # The source campaign is untouched: bodies are written only into the operation's own copy.
    assert not (campaign / f"{prefix}_Phase11_Magnetic_3D_Scene_v01.html").exists()
