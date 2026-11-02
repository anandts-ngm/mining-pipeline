"""The licence's sealed runs drawn in one 3-D view, as the 2-D packages draw them."""

import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from tests.helpers.browser import before_first_draw, browser_result, require_browser

EPSG = 32649
WEST, SOUTH = 683_000.0, 5_452_000.0


def _terrain(path: Path, *, size: int = 40, cell: float = 25.0) -> Path:
    import rasterio
    from rasterio.transform import from_origin

    x = np.arange(size) * cell
    elevation = (900.0 + 0.05 * x[None, :] + 0.02 * x[::-1, None]).astype("float32")
    with rasterio.open(
        path, "w", driver="GTiff", width=size, height=size, count=1, dtype="float32",
        crs=f"EPSG:{EPSG}", transform=from_origin(WEST, SOUTH + size * cell, cell, cell),
    ) as target:  # fmt: skip
        target.write(elevation, 1)
    return path


def _boundary(path: Path) -> Path:
    import geopandas as gpd
    from shapely.geometry import box

    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["licence"]},
        geometry=[box(WEST + 100, SOUTH + 100, WEST + 900, SOUTH + 900)],
        crs=f"EPSG:{EPSG}",
    ).to_file(path, driver="GPKG")
    return path


def _pxrf_run(folder: Path) -> Path:
    folder.mkdir()
    values = [5.0, 50.0, 500.0, None]
    pd.DataFrame(
        {
            "population": "field", "area": "Field", "sample_id": [f"S{i}" for i in range(4)],
            "easting": WEST + 200 + 100 * np.arange(4), "northing": SOUTH + 500.0,
            "instrument": "Bruker", "Cu_ppm": values,
            "Cu_raw": ["5", "50", "500", "<LOD"],
        }
    ).to_csv(folder / "pXRF_samples.csv", index=False)  # fmt: skip
    return folder


def _spec(tmp_path: Path) -> Path:
    spec = tmp_path / "scene.json"
    spec.write_text(
        json.dumps(
            {
                "project": "Test licence",
                "epsg": EPSG,
                "terrain": str(_terrain(tmp_path / "dem.tif")),
                "boundary": str(_boundary(tmp_path / "licence.gpkg")),
                "areas": [{"name": "Block", "path": str(tmp_path / "licence.gpkg")}],
                "elements": ["Cu"],
                "margin_m": 50.0,
                "terrain_cells": 32,
            }
        ),
        encoding="utf-8",
    )
    return spec


def test_the_view_draws_the_package_terrain_and_samples_and_opens(tmp_path):
    from mining_pipeline.engine.workflows.interpretation_scene import execute
    from mining_pipeline.products import color_ramps

    facts = execute(_spec(tmp_path), tmp_path / "out", pxrf_run=_pxrf_run(tmp_path / "pxrf"))
    page = tmp_path / "out" / facts["html"]
    assert page.name == "Test_licence_3D_View.html" and page.stat().st_size > 0
    assert facts["colour_standard"] == color_ramps.STYLE_VERSION
    assert facts["layers"]["drapes"] == ["Terrain hillshade (sun 315/45)"]
    assert facts["layers"]["sample_layers"] == 1 and facts["layers"]["overlays"] == ["Areas"]
    stored = json.loads((tmp_path / "out" / "Scene_Facts.json").read_text(encoding="utf-8"))
    assert stored["runs"]["pxrf"] == "pxrf"
    browser = require_browser("opening the licence view")
    checks = (
        "const out=document.createElement('pre');out.id='opened';out.textContent=JSON.stringify("
        "{title:document.title,groups:Object.keys(texturedGroups),textured:textured.length,"
        "terrain:!!TER});document.body.append(out);"
    )
    result = browser_result(
        browser, tmp_path, before_first_draw(page.read_text(encoding="utf-8"), checks), "opened"
    )
    assert result == {
        "title": "Test licence: 3-D view",
        "groups": ["Surface samples: Cu"],
        "textured": 1,
        "terrain": True,
    }


def test_a_section_hangs_from_the_view_terrain_faded_below_its_doi():
    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.licence_scene import BELOW_DOI_ALPHA, section_layers

    x = np.arange(0.0, 100.0, 5.0)
    z = np.arange(700.0, 800.0, 2.5)
    ground = np.full(len(x), 797.5)
    field = np.tile(np.linspace(1.0, 10.0, len(z))[:, None], (1, len(x)))
    style = color_ramps.quantity_style("chargeability", unit="mV/V")
    section = SimpleNamespace(
        x=x,
        z=z,
        ground=ground,
        fields={"chargeability": field, "resistivity": field * 100},
        doi={"chargeability": ground - 40.0, "resistivity": ground - 40.0},
        scales={
            "chargeability": color_ramps.resolve_scale(style, field),
            "resistivity": color_ramps.resolve_scale(
                color_ramps.quantity_style("resistivity", unit="ohm m"), field * 100
            ),
        },
    )
    line = SimpleNamespace(
        line_id="L1",
        run_id="run-l1",
        stations=pd.DataFrame(
            {"station_m": [0.0, 100.0], "easting": [WEST, WEST + 100], "northing": [SOUTH] * 2}
        ),
    )
    # The view's ground stands 30 m above the inversion's surface: the section hangs from it.
    layers = section_layers(line, section, lambda e, n: np.full(np.shape(e), 827.5), visible=True)
    assert [layer["group"] for layer in layers] == [
        "IP sections: chargeability",
        "IP sections: resistivity",
    ]
    charge = layers[0]
    assert charge["visible_default"] and not layers[1]["visible_default"]
    assert charge["extent_m"][5] == pytest.approx(827.5)
    import base64
    import io

    from PIL import Image

    image = np.asarray(Image.open(io.BytesIO(base64.b64decode(charge["image"].split(",", 1)[1]))))
    # Rows are depth below ground at the section's 2.5 m step: 16 rows above the DOI, then faded.
    assert (image[:16, :, 3] == 255).all() and (image[17:, :, 3] == BELOW_DOI_ALPHA).all()


def test_samples_and_log_channels_follow_the_packages():
    from mining_pipeline.engine.workflows.interpretation_scene import _drawn_element
    from mining_pipeline.products.licence_scene import (
        STRIP,
        assemblage_channels,
        geochemistry_layers,
        model_check_channels,
    )

    population = SimpleNamespace(
        name="Soil",
        method="laboratory (IC40A)",
        values=pd.DataFrame(
            {
                "element": "Cu",
                "easting": [WEST, WEST + 10, WEST + 20],
                "northing": [SOUTH] * 3,
                "value_ppm": [10.0, 200.0, np.nan],
                "censored": [False, False, True],
            }
        ),
        fence=lambda element: 100.0,
    )
    (layer,) = geochemistry_layers(
        population, ["Cu"], lambda e, n: np.zeros(np.shape(e)), visible=True
    )
    assert layer["interpolation"] == "nearest" and layer["group"] == "Surface samples: Cu"
    # Six vertices a sample; the one above the fence stands taller, the censored one is grey.
    assert layer["extent_m"][5] == pytest.approx(44.0)
    assert "fence (100 ppm)" in layer["legend"]["note"] and STRIP == 64

    assemblages = pd.DataFrame(
        {
            "hole_id": ["H1"] * 3,
            "from_m": [0.0, 5.0, 9.0],
            "to_m": [5.0, 9.0, 12.0],
            "assemblage": "phyllic",
            "status": ["present", "absent", "not_logged"],
        }
    )
    (channel,) = assemblage_channels(assemblages, {"phyllic": "sericite with pyrite"})["H1"]
    assert channel["label"] == "Alteration: sericite with pyrite (logged)"
    assert [row["value"] for row in channel["intervals"]] == ["present", "not logged"]
    checks = pd.DataFrame(
        {
            "hole_id": ["H1"], "quantity": ["chargeability"], "source": ["ZN-L5"],
            "from_m": [10.0], "to_m": [30.0], "peak": [22.5], "threshold": [15.0],
            "inside_doi": [True], "logged": ["pyrite 2"], "verdict": ["explained"],
        }
    )  # fmt: skip
    (check,) = model_check_channels(checks)["H1"]
    assert check["key"] == "model_check_chargeability"
    assert check["intervals"][0]["value"] == "explained by the log"
    assert _drawn_element("pxrf_bruker_cu", ["Cu"]) and not _drawn_element("pxrf_bruker_zn", ["Cu"])
    assert _drawn_element("pxrf_rock_class", ["Cu"]) and _drawn_element("logged_lithology", [])


def test_a_models_only_scope_is_contoured_at_its_own_cutoffs(tmp_path):
    import pyvista as pv

    from mining_pipeline.products.licence_scene import model_shells

    scope = tmp_path / "block_GROUND_B01"
    scope.mkdir()
    grid = pv.ImageData(
        dimensions=(21, 21, 11), spacing=(20.0, 20.0, 20.0), origin=(WEST, SOUTH, 600.0)
    )
    mesh = grid.cast_to_unstructured_grid()
    centres = np.asarray(mesh.cell_centers().points)
    blob = np.exp(-(((centres - [WEST + 200, SOUTH + 200, 760.0]) / 80.0) ** 2).sum(axis=1))
    mesh.cell_data["susceptibility_si"] = 0.001 + 0.05 * blob
    mesh.cell_data["sensitivity"] = np.ones(mesh.n_cells)
    mesh.save(scope / "block_GROUND_B01_Scalar_Susceptibility_Model_v01.vtu")
    (scope / "block_GROUND_B01_Inversion_Metadata_v01.json").write_text(
        json.dumps(
            {
                "display_cutoff": {"min_sensitivity_percentile": 25.0},
                "body_absolute_levels_si": [0.02],
                "depth_core_m": 400.0,
            }
        ),
        encoding="utf-8",
    )
    shells = model_shells(
        scope, tmp_path / "shells", lambda e, n: np.full(np.shape(e), 800.0), EPSG
    )
    assert {shell["quantity"] for shell in shells} == {"susceptibility"}
    assert {shell["level_kind"] for shell in shells} == {"percentile", "absolute"}
    assert all(Path(shell["path"]).is_relative_to(tmp_path / "shells") for shell in shells)


def test_the_operation_takes_its_declared_settings_and_runs():
    from mining_pipeline.engine.phase_registry import operation_spec
    from mining_pipeline.engine.workflows.interpretation_scene import SceneSpec

    operation = operation_spec("interpretation.scene")
    assert operation.native_keys == set(SceneSpec.model_fields)
    assert "database_run" in operation.run_folder_inputs
    with pytest.raises(ValueError, match="unknown scientific workflow"):
        operation_spec("drilling.log-scene")
