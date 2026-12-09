"""One physical colour scale survives the native display path."""

import hashlib

import numpy as np
import pytest
from PIL import Image

from mining_pipeline.core.datasets.scientific_scene import ScientificScene, encode_display_surface
from mining_pipeline.products import color_ramps
from mining_pipeline.products.scene_native import NativeScene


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
