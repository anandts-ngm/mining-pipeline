"""One physical colour scale survives native, raster and browser display paths."""

import base64
import hashlib
import io

import numpy as np
import pytest
from PIL import Image

from mining_pipeline.core.datasets.scientific_scene import ScientificScene, encode_display_surface
from mining_pipeline.products import color_ramps
from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import png_data_uri
from mining_pipeline.products.scene_native import NativeScene
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.helpers.scenes import _scene


def _pixels(surface):
    return np.asarray(Image.open(io.BytesIO(base64.b64decode(surface["image"].split(",", 1)[1]))))


@pytest.mark.parametrize(
    ("quantity", "unit", "values", "limits", "normalization"),
    [
        ("magnetic_residual", "nT", [-2.0, 7.0], (-7.0, 7.0), "symmetric"),
        ("resistivity", "ohm-m", [-1.0, 0.0, 1.0, 100.0], (1.0, 100.0), "log"),
    ],
)
def test_native_slices_share_physical_scale_and_preserve_original_cells(
    tmp_path, quantity, unit, values, limits, normalization
):
    import pyvista as pv

    values = np.asarray(values)
    grid = pv.ImageData(dimensions=(len(values) + 1, 2, 2)).cast_to_unstructured_grid()
    grid.cell_data[quantity] = values
    path = tmp_path / "source.vtu"
    grid.save(path)
    before = path.read_bytes()
    scale = color_ramps.resolve_scale(
        color_ramps.quantity_style(quantity, unit=unit),
        values,
        limits=limits,
    )
    surface = grid.extract_surface(algorithm="dataset_surface").triangulate()
    record = {
        **encode_display_surface(surface.points, np.asarray(surface.faces).reshape(-1, 4)[:, 1:]),
        "quantity": quantity,
        "unit": unit,
        "quantity_field": quantity,
        "authoritative_vtu": {"path": str(path), "sha256": hashlib.sha256(before).hexdigest()},
        "scientific_metadata": {"display_color_scale": scale.as_dict()},
        "qualification": {
            "decision_use": "eligible",
            "fit_status": "FIT_TARGET_REACHED",
            "doi_state": "computed",
            "decision_basis": "Analytical display fixture",
        },
    }
    view = NativeScene(
        ScientificScene.from_portable({"epsg": 32649, "origin": [0, 0, 0], "bodies": [record]})
    )
    plotter = view.plotter(off_screen=True, diagnostic=True, window_size=(300, 250))
    try:
        for name in ("bodies:0", "bodies:0:slice", "bodies:0:clip"):
            actor = plotter.actors[name]
            assert actor.mapper.scalar_range == limits
            assert actor.mapper.lookup_table.log_scale == (normalization == "log")
            np.testing.assert_array_equal(
                actor.mapper.lookup_table.values[:, :3], color_ramps.lut(scale.palette)
            )
        plotter.show(auto_close=False, screenshot=str(tmp_path / "signed.png"))
        assert np.asarray(Image.open(tmp_path / "signed.png")).std() > 10
        displayed = np.asarray(plotter.actors["bodies:0"].mapper.dataset.cell_data[quantity])
        if normalization == "log":
            assert np.isnan(displayed[:2]).all()
    finally:
        plotter.close()
    assert path.read_bytes() == before
    np.testing.assert_array_equal(view.volume("bodies:0").cell_data[quantity], values)


def test_browser_legend_and_texture_preserve_signed_zero_and_missing_alpha(tmp_path):
    browser = require_browser("shared scientific colour scale and raster alpha")
    values = np.array([[-7, 0, 7, np.nan]], dtype="float32")
    scale = color_ramps.resolve_scale(
        color_ramps.quantity_style("magnetic_residual", unit="nT", signed=True),
        values,
        limits=(-7, 7),
    )
    surface = {
        "name": "Residual",
        "extent": [-100, 50, 100, 100],
        "image": png_data_uri(color_ramps.colourize(values, scale)),
        "scientific_metadata": {"display_color_scale": scale.as_dict()},
        "legend": {
            **scale.as_dict(),
            "units": "nT",
            "colours": [
                "#" + "".join(f"{round(channel * 255):02x}" for channel in colour)
                for colour in color_ramps.sample_colours(scale.palette, 16)
            ],
        },
    }
    scene = _scene()
    scene.update(bodies=[], geology=[], drillholes=[], surfaces=[surface])
    page = render_scene_html(scene)
    checks = r"""
window.addEventListener('load',()=>setTimeout(async()=>{
const result={};try{
 const image=new Image();image.src=S.surfaces[0].image;await image.decode();
 const scratch=document.createElement('canvas');scratch.width=4;scratch.height=1;
 const ctx=scratch.getContext('2d');ctx.drawImage(image,0,0);
 result.pixels=Array.from(ctx.getImageData(0,0,4,1).data);
 result.legend=document.getElementById('surface-legend').textContent;
 for(let tries=0;tries<200&&three.state('ground:0')!=='ready';tries++){draw();await new Promise(resolve=>setTimeout(resolve,20));}
 result.textureLoaded=three.state('ground:0')==='ready';
 result.glError=canvas.getContext('webgl2').getError();
}catch(error){result.error=String(error);}
const out=document.createElement('pre');out.id='colour-result';out.textContent=JSON.stringify(result);document.body.append(out);
},200));"""
    result = browser_result(browser, tmp_path, before_first_draw(page, checks), "colour-result")
    assert "error" not in result
    assert result["textureLoaded"] and result["glError"] == 0
    pixels = np.array(result["pixels"], dtype="uint8").reshape(1, 4, 4)
    np.testing.assert_array_equal(pixels[..., :3][:, :3], _pixels(surface)[..., :3][:, :3])
    np.testing.assert_array_equal(pixels[0, :, 3], [255, 255, 255, 0])
    assert "centre 0" in result["legend"]
    assert "Palette:" in result["legend"]
    assert "nT" in result["legend"]
