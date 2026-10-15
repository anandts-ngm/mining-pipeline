from types import SimpleNamespace

import pytest

from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError
from mining_pipeline.engine.workflows.magnetics import _geological_model_support


def test_a_declared_scene_map_must_say_how_to_read_it():
    with pytest.raises(MagneticCampaignError, match="code_column"):
        CampaignSettings(target_epsg=32649, scene_geology_map={"path": "map.gpkg", "layer": "x"})
    declared = {
        "path": "map.gpkg",
        "layer": "geology",
        "code_column": "CODE",
        "name_column": "NAME",
        "age_tokens": [["J", "Jurassic"]],
    }
    assert CampaignSettings(target_epsg=32649, scene_geology_map=declared).scene_geology


def test_the_scene_model_is_not_built_when_switched_off(tmp_path):
    state = SimpleNamespace(gaps=[], metrics={})
    settings = CampaignSettings(target_epsg=32649, scene_geology=False)
    model = _geological_model_support(
        None,
        tmp_path,
        data_prefix="X",
        target_epsg=32649,
        extent_xy=(0.0, 0.0, 1000.0, 1000.0),
        terrain_of=None,
        dem_path=None,
        historical=None,
        state=state,
        settings=settings,
    )
    assert model is None
    assert any("scene_geology is off" in gap for gap in state.gaps)
