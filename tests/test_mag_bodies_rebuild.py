"""Rebuilding bodies keeps a complete campaign that the follow-up can still consume."""

from __future__ import annotations

import json

import numpy as np

from mining_pipeline.engine.publication.delivery_refresh import clone_delivery
from mining_pipeline.engine.workflows.magnetic_followup import _campaign_package, run_followup
from mining_pipeline.engine.workflows.magnetics import rebuild_campaign_bodies
from mining_pipeline.products import magnetic_followup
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


def test_rebuilt_bodies_leave_a_campaign_the_followup_can_consume(tmp_path):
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

    assert facts["body_surfaces"] > 0 and facts["proposal_refreshed"] is False
    assert all(
        row["decision_use"] in {"eligible", "diagnostic_only"} and row["fit_status"]
        for row in facts["bodies"]
    )
    assert all(row["qualification"] for row in facts["bodies"])
    assert f"{prefix}_Phase11_Magnetic_3D_Scene_v01.html" in facts["outputs"]
    assert f"{prefix}_Phase11_Magnetic_Interpretation.qgz" in facts["outputs"]
    json.dumps(facts, allow_nan=False, default=str)
    # The rebuilt folder is still a whole campaign: the follow-up finds its manifest and package.
    assert _campaign_package(output)[0] == prefix
    proposal, _outputs = run_followup(output, boundary=boundary, epsg=EPSG, project_name="Test")
    assert magnetic_followup.proposal_path(output, prefix).with_suffix(".json").is_file()

    # With a proposal now resting on the bodies, a second rebuild re-derives it before the scene.
    again = rebuild_campaign_bodies(
        output, epsg=EPSG, project_name="Test", run_id="bodies-test-2", boundary=boundary
    )
    assert again["proposal_refreshed"] is True
    assert f"{prefix}_Phase11_Magnetic_Followup_Proposal_v01.json" in again["outputs"]
    scene = (output / f"{prefix}_Phase11_Magnetic_3D_Scene_v01.html").read_text(encoding="utf-8")
    assert '"bodies": [' in scene
    if len(proposal.collars):
        assert "drillholes" in scene
    # The source campaign is untouched: bodies are written only into the operation's own copy.
    assert not (campaign / f"{prefix}_Phase11_Magnetic_3D_Scene_v01.html").exists()
