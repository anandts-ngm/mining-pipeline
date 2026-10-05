import json

import pytest
from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.products.scene_viewer import _local_reference, open_scene


def test_cli_renders_a_supported_projected_drill_scene(tmp_path):
    scene = tmp_path / "planned scene.json"
    scene.write_text(
        json.dumps(
            {
                "epsg": 32649,
                "origin": [685524, 5452380, 1500],
                "drillholes": [
                    {
                        "id": "DDH-01",
                        "kind": "proposed",
                        "e": 685524,
                        "n": 5452380,
                        "z": 1500,
                        "e1": 685524,
                        "n1": 5452380,
                        "z1": 1400,
                        "depth_m": 100,
                        "path_basis": "Straight design",
                    }
                ],
            }
        )
    )
    image = tmp_path / "nested" / "view.png"
    result = CliRunner().invoke(app, ["interpret", "view-3d", str(scene), "--snapshot", str(image)])
    assert result.exit_code == 0, result.output
    from PIL import Image

    with Image.open(image) as rendered:
        assert rendered.getbbox() is not None
        colours = rendered.convert("RGB").getcolors(rendered.width * rendered.height)
        assert colours is not None
        assert len(colours) > 2, (
            "Native renderer must produce visible scene geometry, not an empty image"
        )


@pytest.mark.parametrize(
    "value", ["https://example.org/x.json", "file:///x.json", "x.json?x=1", "x.json#data"]
)
def test_native_reference_rejects_external_or_ambiguous_urls(tmp_path, value):
    with pytest.raises(ValueError, match="local file"):
        _local_reference(tmp_path, value)


def test_native_reference_preserves_windows_and_portable_unicode_paths(tmp_path):
    assert (
        _local_reference(tmp_path, "folder%20name/%D0%BA%D0%B5%D1%80%D0%BD.json")
        == tmp_path / "folder name" / "керн.json"
    )
    assert _local_reference(tmp_path, str(tmp_path / "absolute.json")) == tmp_path / "absolute.json"


def test_cli_rejects_unknown_crs_as_a_clear_failure(tmp_path):
    scene = tmp_path / "scene.json"
    scene.write_text(json.dumps({"epsg": None, "origin": [0, 0, 0]}))
    result = CliRunner().invoke(app, ["interpret", "view-3d", str(scene)])
    assert result.exit_code == 2
    assert not result.exception or isinstance(result.exception, SystemExit)


def test_local_scene_does_not_invent_missing_native_exports(tmp_path):
    scene = tmp_path / "local.json"
    scene.write_text(json.dumps({"coordinate_mode": "local_hole", "drillholes": []}))
    with pytest.raises(ValueError, match="explicit native_drill_export"):
        open_scene(scene, snapshot=tmp_path / "view.png")
