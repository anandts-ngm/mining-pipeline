"""An ASTER scene none of whose pixels passes the VNIR screen (a summer scene over green steppe,
every pixel above the vegetation NDVI) has nothing to map, and says why, naming the share of the
ground each flag took (Nergui Undur's August 2001 and 2005 scenes with AST_07XT surface
reflectance, 2 December 2026). The geological mapping leaves such a scene out of its campaign
(tests/test_geological_mapping_scenes.py)."""

from __future__ import annotations

import pytest

from mining_pipeline.core.remote_sensing import aster_spectral
from mining_pipeline.core.remote_sensing.satellite_common import NoUsableData
from tests.helpers.aster import synthetic_scene

SCREENED = "no pixel inside the analysis boundary passes the VNIR screen"


def test_a_scene_every_pixel_of_which_is_screened_out_says_why(tmp_path, monkeypatch):
    source, geometry = synthetic_scene(tmp_path, monkeypatch)
    with pytest.raises(NoUsableData, match=rf"{SCREENED}.*NDVI > -1 100\.0 %"):
        aster_spectral.process_scene(
            source, tmp_path / "products", geometry, epsg=32649, vegetation_ndvi=-1.0
        )
