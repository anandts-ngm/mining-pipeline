"""One physical colour scale survives native, raster and browser display paths."""

import base64
import hashlib
import io

import numpy as np
import pytest
from PIL import Image
from rasterio.transform import from_origin

from mining_pipeline.core.datasets.scientific_scene import ScientificScene, encode_display_surface
from mining_pipeline.products import color_ramps
from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_native import NativeScene
from mining_pipeline.products.scene_surfaces import context_rasters, raster_surface
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.helpers.rasters import write_raster
from tests.helpers.scenes import _scene


def _pixels(surface):
    return np.asarray(Image.open(io.BytesIO(base64.b64decode(surface["image"].split(",", 1)[1]))))


def test_context_log_resistivity_shares_qgis_preview_scale_and_masks_nonpositive(tmp_path):
    path = tmp_path / "resistivity.tif"
    values = np.array([[-1, 0, 1, 10, 100, np.nan]], dtype="float32")
    write_raster(path, values, crs=32649, transform=from_origin(0, 10, 10, 10), units="ohm-m")
    output = tmp_path / "delivery"
    output.mkdir()
    layers, surfaces, evidence = context_rasters(
        output,
        [
            {
                "name": "Resistivity",
                "path": path,
                "quantity": "resistivity",
                "units": "ohm-m",
                "minimum": 1,
                "maximum": 100,
            }
        ],
        epsg=32649,
    )
    declared = surfaces[0]["scientific_metadata"]["display_color_scale"]
    scale = color_ramps.color_scale_from_dict(declared)
    assert scale.normalization == "log"
    assert surfaces[0]["legend"]["minimum"] == 1
    assert surfaces[0]["legend"]["maximum"] == 100
    np.testing.assert_array_equal(_pixels(surfaces[0]), color_ramps.colourize(values, scale))
    np.testing.assert_array_equal(_pixels(surfaces[0])[0, :, 3], [0, 0, 255, 255, 255, 0])
    style = layers[0].raster_style
    assert style.color_scale.normalization == "log"
    assert (style.minimum, style.maximum) == (1, 100)
    assert evidence[0]["scientific_metadata"]["display_color_scale"] == declared
    assert path.read_bytes() == (output / layers[0].source).read_bytes()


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
    source = tmp_path / "signed.tif"
    values = np.array([[-7, 0, 7, np.nan]], dtype="float32")
    write_raster(source, values, crs=32649, transform=from_origin(-100, 100, 50, 50), units="nT")
    surface = raster_surface(
        source,
        name="Residual",
        epsg=32649,
        minimum=-7,
        maximum=7,
        units="nT",
        ramp="diverging",
        quantity="magnetic_residual",
    )
    scene = _scene()
    scene.update(bodies=[], geology=[], drillholes=[], surfaces=[surface])
    page = render_scene_html(scene)
    checks = r"""
window.addEventListener('load',()=>setTimeout(async()=>{
const result={};try{
 const image=new Image();image.src=S.surfaces[0].image;await image.decode();
 const canvas=document.createElement('canvas');canvas.width=4;canvas.height=1;
 const ctx=canvas.getContext('2d');ctx.drawImage(image,0,0);
 result.pixels=Array.from(ctx.getImageData(0,0,4,1).data);
 result.legend=document.getElementById('surface-legend').textContent;
 result.textureLoaded=Boolean(surfaces[0].tex);
 result.glError=gl.getError();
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
