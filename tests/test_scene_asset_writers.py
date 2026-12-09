"""Public scene producers use the shared offline transport without changing evidence."""

import json

import numpy as np

from mining_pipeline.core.datasets import scene_transport
from mining_pipeline.core.datasets.scientific_scene import ScientificScene
from mining_pipeline.products import scene_assets, scene_compose


def test_public_model_scene_writer_packages_original_images_and_hidden_features(
    tmp_path, monkeypatch
):
    write = scene_assets.write_scene_document
    calls = []

    def bounded_write(path, scene, **kwargs):
        calls.append(path)
        return write(path, scene, asset_threshold_bytes=0, **kwargs)

    monkeypatch.setattr(scene_assets, "write_scene_document", bounded_write)
    pixels = np.full((3, 4, 4), [14, 81, 135, 255], dtype=np.uint8)
    features = [
        {
            "pts": [[500002.125, 5100002.25], [500004.5, 5100003.75]],
            "cls": "field",
            "attributes": {
                "_source_id": "original-acquisition",
                "_source_record": 17,
                "depth_cm": 10,
                "description": "Хөрс · field screening",
                "elevation_m": None,
            },
        }
    ]
    overlay = {
        "name": "Qualified original field observations",
        "classes": [{"key": "field", "colour": [0.5, 0.4, 0.3], "label": "Field", "count": 1}],
        "rings": features,
        "visible_default": False,
        "role": "observation",
        "scientific_metadata": {"decision_use": "diagnostic_only", "vertical_datum": "unknown"},
    }
    corners = [[500000.0, 5100000.0, 900.0], [500010.0, 5100000.0, 900.0],
               [500010.0, 5100010.0, 900.0], [500000.0, 5100010.0, 900.0]]  # fmt: skip
    section = scene_compose.textured_mesh(
        "Original section",
        "IP sections: chargeability",
        corners,
        [[0, 1, 2], [0, 2, 3]],
        [[0.0, 1.0], [1.0, 1.0], [1.0, 0.0], [0.0, 0.0]],
        pixels,
        legend={"name": "Chargeability"},
        visible=True,
    )
    path = scene_compose.write_scene_html(
        tmp_path,
        "Test",
        project_name="Qualified model scene",
        run_id="frozen-source",
        epsg=32649,
        bodies=[],
        surface_elevation_m=900,
        boundary=None,
        status="DIAGNOSTIC ONLY",
        overlays=[overlay],
        textured=[section],
    )
    transport = scene_transport.read_scene_payload(path, hydrate=False)
    assert isinstance(transport["textured"][0]["image"], dict)
    assert isinstance(transport["overlays"][0]["rings"], dict)
    assert calls == [path]
    assert len(scene_transport.scene_asset_dependencies(transport, path.parent)) == 2
    canonical = ScientificScene.read(path).payload
    assert canonical["textured"][0]["image"] == scene_compose.png_data_uri(pixels)
    assert canonical["overlays"][0]["rings"] == features
    assert canonical["overlays"][0]["scientific_metadata"] == overlay["scientific_metadata"]
    assert canonical["epsg"] == 32649
    json.dumps(canonical, allow_nan=False)
