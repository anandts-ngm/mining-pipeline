from types import SimpleNamespace

import pytest

from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError
from mining_pipeline.engine.workflows.magnetic_context import geological_model_support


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
    # An ordered list of maps, the first winning where they overlap, is declared the same way.
    fill = dict(declared, path="regional.gpkg")
    assert CampaignSettings(target_epsg=32649, scene_geology_map=[declared, fill]).scene_geology
    with pytest.raises(MagneticCampaignError, match="support_buffer_m"):
        CampaignSettings(
            target_epsg=32649,
            scene_geology_map=[dict(declared, support_buffer_m=250.0), fill],
        )


def test_the_scene_model_is_not_built_when_switched_off(tmp_path):
    state = SimpleNamespace(gaps=[], metrics={})
    settings = CampaignSettings(target_epsg=32649, scene_geology=False)
    model = geological_model_support(
        None,
        tmp_path,
        data_prefix="X",
        target_epsg=32649,
        extent_xy=(0.0, 0.0, 1000.0, 1000.0),
        terrain_of=None,
        dem_path=None,
        state=state,
        settings=settings,
    )
    assert model is None
    assert any("scene_geology is off" in gap for gap in state.gaps)
