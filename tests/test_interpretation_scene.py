"""The licence's sealed runs drawn in one 3-D view, as the 2-D packages draw them."""

import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest

from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.helpers.laboratory import passing_gate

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
    passing_gate(folder, "field", ["Cu"])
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
                "standard_exceptions": {
                    "margin_m": "a small test licence",
                    "terrain_cells": "a small test terrain",
                    "elements": "the test samples hold Cu alone",
                },
            }
        ),
        encoding="utf-8",
    )
    return spec


def test_the_view_draws_the_package_terrain_and_samples_and_opens(tmp_path):
    from mining_pipeline.engine.workflows.interpretation_scene import execute
    from mining_pipeline.products import color_ramps

    spec = _spec(tmp_path)
    # The terrain's source declares its vertical datum; the view records it in its frame.
    terrain = Path(json.loads(spec.read_text(encoding="utf-8"))["terrain"])
    Path(f"{terrain}.terrain-source.json").write_text(
        json.dumps({"vertical_datum": "EGM2008/EPSG:3855"}), encoding="utf-8"
    )
    facts = execute(spec, tmp_path / "out", pxrf_run=_pxrf_run(tmp_path / "pxrf"))
    page = tmp_path / "out" / facts["html"]
    assert page.name == "Test_licence_3D_View.html" and page.stat().st_size > 0
    assert facts["vertical_datum"] == "EGM2008"
    embedded = re.search(
        r'<script id="scene" type="application/json">(.*?)</script>',
        page.read_text(encoding="utf-8"),
        re.S,
    )
    assert embedded is not None
    assert json.loads(embedded.group(1))["frame"]["vertical_datum"] == "EGM2008"
    # The surface samples open hidden, one tick away; the hillshade is the opening ground image
    # where the view declares no geological map.
    assert not any(
        record["visible_default"] for record in json.loads(embedded.group(1))["textured"]
    )
    assert [
        surface["visible_default"] for surface in json.loads(embedded.group(1))["surfaces"]
    ] == [True]
    assert facts["colour_standard"] == color_ramps.STYLE_VERSION
    assert facts["layers"]["drapes"] == ["Terrain hillshade (sun 315/45)"]
    assert facts["layers"]["sample_layers"] == 1 and facts["layers"]["overlays"] == ["Sub-areas"]
    # The sub-areas are a dashed black line, however the packages colour them; the ground is drawn
    # at 30 % over what lies beneath it.
    payload = json.loads(embedded.group(1))
    (areas,) = payload["overlays"]
    assert areas["line_style"] == "dashed"
    assert {tuple(item["colour"]) for item in areas["classes"]} == {(0.0, 0.0, 0.0)}
    assert payload["ground_opacity_over_solids"] == 0.3 and "surface_opacity" not in payload
    stored = json.loads((tmp_path / "out" / "Scene_Facts.json").read_text(encoding="utf-8"))
    assert stored["runs"]["pxrf"] == "pxrf"
    browser = require_browser("opening the licence view")
    # A layer's image is let go when its row is unticked, whether it had arrived or was still
    # loading, so ticking it again starts a new load instead of waiting on the abandoned one.
    checks = (
        "(async()=>{const m=textured[0],key='textured:'+m.index;texturedVisible[m.toggle]=true;"
        "for(let k=0;k<200&&three?.state(key)!=='ready';k++){draw();await new Promise(r=>setTimeout(r,20));}"
        "texturedVisible[m.toggle]=false;draw();const before=three.pending();"
        "texturedVisible[m.toggle]=true;draw();const again=three.pending()-before;"
        "const out=document.createElement('pre');out.id='opened';out.textContent=JSON.stringify("
        "{title:document.title,groups:Object.keys(texturedGroups),textured:textured.length,"
        "terrain:!!TER,again});document.body.append(out);})();"
    )
    result = browser_result(
        browser, tmp_path, before_first_draw(page.read_text(encoding="utf-8"), checks), "opened"
    )
    assert result == {
        "title": "Test licence: 3-D view",
        "groups": ["Surface samples: Cu"],
        "textured": 1,
        "terrain": True,
        "again": 1,
    }


def test_a_section_hangs_from_the_view_terrain_on_its_shells_scale_with_its_doi_line():
    """A section is drawn on the fixed scale its quantity's shells are coloured on, in their
    colours, with the line's own stretch beside it for the reader who asks for it; both carry
    the DOI line, and each has its legend."""

    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.licence_scene import DOI_LINE_RGBA, section_layers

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

    def decoded(uri):
        return np.asarray(Image.open(io.BytesIO(base64.b64decode(uri.split(",", 1)[1]))))

    image, stretched = decoded(charge["image"]), decoded(charge["stretch_image"])
    # Rows are depth below ground at the section's 2.5 m step: the DOI at 40 m is row 16, drawn
    # as a line, and every other cell keeps its whole colour above and below it.
    for picture in (image, stretched):
        assert (picture[..., 3] == 255).all()
        assert (picture[16] == DOI_LINE_RGBA).all()
        assert not (picture[:16] == DOI_LINE_RGBA).all(axis=-1).any()
        assert not (picture[17:] == DOI_LINE_RGBA).all(axis=-1).any()
        assert len(np.unique(picture[17:, 0, :3], axis=0)) > 1
    # Each pixel of the curtain is the section pixel holding its centre, 1.25 m below the top of
    # its row: no colour between two cells'. On the fixed scale a value takes the colour a
    # chargeability shell at that level is drawn in.
    rows = [i for i in range(len(image)) if i != 16]
    fixed = color_ramps.shell_scale_rgba(field, "chargeability", "mV/V")
    assert np.array_equal(image[rows], fixed[[39 - i for i in rows]])
    shown = color_ramps.colourize(field, section.scales["chargeability"])
    assert np.array_equal(stretched[rows], shown[[39 - i for i in rows]])
    # A section coloured by value is drawn smooth close up, as the view draws IP sections
    # (cell-true everywhere else).
    assert charge["interpolation"] == "linear"
    legend = charge["legend"]
    assert (legend["scale"], legend["minimum"], legend["maximum"], legend["normalization"]) == (
        "chargeability",
        1.0,
        100.0,
        "log",
    )
    assert legend["colours"] == color_ramps.shell_scale_legend("chargeability")["colours"]
    assert "On the fixed scale its quantity's shells are drawn on (run-l1)" in legend["note"]
    assert layers[1]["legend"]["scale"] == "resistivity"
    own = charge["stretch_legend"]
    assert (own["minimum"], own["maximum"]) == (
        section.scales["chargeability"].minimum,
        section.scales["chargeability"].maximum,
    )
    assert own["note"].startswith("Each line on its own 2nd-98th percentile stretch (run-l1)")


def test_a_curtain_meets_the_ground_where_the_model_s_cells_stop_short_of_it():
    """The model's cells follow the terrain in 10 m steps, its surface 6 m above their tops:
    the curtain's top rows, hung from the ground, take each column's uppermost cell, with no
    gap under the ground."""

    import base64
    import io

    from PIL import Image

    from mining_pipeline.products.ip_section_display import line_section
    from mining_pipeline.products.licence_scene import section_layers

    along, depth = np.meshgrid(np.arange(5.0, 100.0, 10.0), np.arange(11.0, 60.0, 10.0))
    along, depth = along.ravel(), depth.ravel()
    cells = pd.DataFrame(
        {
            "along_m": along,
            "elevation_m": 1006.0 - depth,
            "depth_m": depth,
            "cell_m": 10.0,
            "chargeability_mv_v": along / 10.0 + depth / 100.0,
            "resistivity_ohm_m": 100.0 + along,
            "doi_index": 0.1,
            "doi_dc_index": 0.1,
        }
    )
    stations = pd.DataFrame(
        {"station_m": [5.0, 95.0], "easting": [WEST + 5, WEST + 95], "northing": [SOUTH] * 2}
    )
    line = SimpleNamespace(
        line_id="L1", run_id="run-l1", cells=cells, electrode_from=5.0, electrode_to=95.0,
        stations=stations, bounds=None, doi_threshold=0.4,
    )  # fmt: skip
    section = line_section(line)
    assert np.allclose(section.ground, 1006.0)
    layers = section_layers(line, section, lambda e, n: np.full(np.shape(e), 1006.0), visible=True)
    for layer in layers:
        image = np.asarray(
            Image.open(io.BytesIO(base64.b64decode(layer["image"].split(",", 1)[1])))
        )
        # The rows over the model's top, from the ground down to 6 m, are drawn opaque.
        assert (image[:3, :-1, 3] == 255).all()


def test_the_hillshade_is_shaded_on_the_terrain_s_own_cells_and_drawn_as_a_picture(
    tmp_path, monkeypatch
):
    """The hillshade drape is the terrain raster's own cells over the view, every cell the
    extent touches, each shaded from its neighbours, one pixel a cell, and a picture, which the
    page magnifies linearly; a terrain too large for a texture is shaded on blocks of whole
    cells, and the view says so."""

    from mining_pipeline.core.terrain.terrain_sampling import terrain_cells
    from mining_pipeline.engine.workflows.interpretation_scene import _notes
    from mining_pipeline.products import color_ramps, licence_scene, map_sheets

    terrain = _terrain(tmp_path / "dem.tif")
    extent = (WEST + 60.0, SOUTH + 60.0, WEST + 940.0, SOUTH + 940.0)
    drape = licence_scene.hillshade_drape(terrain, extent, EPSG)
    assert drape is not None
    # The cells 50-950 m in from the raster's corner, 25 m each, whole.
    assert drape["extent"] == [WEST + 50.0, SOUTH + 50.0, WEST + 950.0, SOUTH + 950.0]
    assert drape["pixels"] == [36, 36] and drape["cell_m"] == [25.0, 25.0]
    assert drape["image_kind"] == "picture" and drape["interpolation"] == "linear"
    assert not drape["classes"]
    elevation, _, _ = terrain_cells(terrain, extent, EPSG)
    expected = color_ramps.lut("hillshade", 257)[
        np.round(map_sheets.hillshade(elevation, 25.0) * 256).astype(int)
    ]
    assert np.array_equal(_image(drape)[..., :3], expected)
    assert "on its own cells, one pixel a cell, drawn bilinearly" in drape["legend"]["note"]
    assert drape["legend"]["note"] not in _notes(
        terrain, historical=False, remote=False, zonation=False, hillshade=drape
    )
    # Over more cells than a texture takes, blocks of the fewest whole cells that fit.
    monkeypatch.setattr(licence_scene, "HILLSHADE_MAX_PIXELS", 10)
    coarse = licence_scene.hillshade_drape(terrain, extent, EPSG)
    assert coarse is not None
    assert coarse["pixels"] == [9, 9] and coarse["cell_m"] == [100.0, 100.0]
    assert coarse["extent"] == [WEST + 50.0, SOUTH + 50.0, WEST + 950.0, SOUTH + 950.0]
    assert "blocks of 4 by 4 of its cells" in coarse["legend"]["note"]
    assert coarse["legend"]["note"] in _notes(
        terrain, historical=False, remote=False, zonation=False, hillshade=coarse
    )


def test_a_hung_sections_doi_line_has_no_gap_where_the_doi_steps():
    from mining_pipeline.products.licence_scene import doi_trace

    depths = np.arange(0.0, 50.0, 2.5)
    trace = doi_trace(depths, np.array([10.0, 10.0, 30.0, np.nan, 20.0]))
    assert np.flatnonzero(trace[:, 0]).tolist() == [4]
    # The step from 10 m to 30 m is joined down the column before it.
    assert np.flatnonzero(trace[:, 1]).tolist() == list(range(4, 13))
    assert np.flatnonzero(trace[:, 2]).tolist() == [12]
    # A column without a DOI has no line, and the column before it does not reach for one.
    assert not trace[:, 3].any()
    assert np.flatnonzero(trace[:, 4]).tolist() == [8]


def test_samples_and_log_channels_follow_the_packages():
    from mining_pipeline.engine.workflows.interpretation_scene import _core_pxrf_channel
    from mining_pipeline.products.licence_scene import (
        FENCE_RADIUS_M,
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
    # A tetrahedron a sample, standing on the ground with its apex 4/3 of its size up; the one
    # above the fence stands taller, the censored one is grey.
    assert layer["extent_m"][2] == pytest.approx(0.0, abs=1e-3)
    assert layer["extent_m"][5] == pytest.approx(4 / 3 * FENCE_RADIUS_M)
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
    # A 2.5-D section and a 3-D model judging the same ground keep a channel each.
    checks = pd.DataFrame(
        {
            "hole_id": ["H1", "H1"], "comparison": ["sulphides", "sulphides"],
            "quantity": ["chargeability_mv_v"] * 2, "source": ["IP 2.5-D", "IP 3-D"],
            "from_m": [10.0, 12.0], "to_m": [30.0, 28.0], "peak": [22.5, 18.0],
            "threshold": [15.0, 16.0], "inside_doi": [1.0, 1.0], "logged": ["pyrite 2", ""],
            "ensemble_agreement": [np.nan, np.nan], "verdict": ["explained", "not_explained"],
        }
    )  # fmt: skip
    section, volume = model_check_channels(checks)["H1"]
    assert section["key"] == "model_check_sulphides_IP_2_5_D"
    assert section["label"] == "Model check: sulphides (IP 2.5-D)"
    assert section["intervals"][0]["value"] == "explained by the log"
    assert volume["intervals"][0]["value"] == "not explained by the log"
    # The database's core pXRF channels give way to the element tracks; its other channels stay.
    assert _core_pxrf_channel("pxrf_bruker_cu") and _core_pxrf_channel("pxrf_reference_s")
    assert not _core_pxrf_channel("pxrf_rock_class") and not _core_pxrf_channel("logged_lithology")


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
    mesh.cell_data["sensitivity_doi_index"] = np.full(mesh.n_cells, 0.1)
    mesh.save(scope / "block_GROUND_B01_Scalar_Susceptibility_Model_v01.vtu")
    (scope / "block_GROUND_B01_Inversion_Metadata_v01.json").write_text(
        json.dumps(
            {
                "display_cutoff": {"min_sensitivity_percentile": 25.0},
                "body_absolute_levels_si": [0.02],
                "depth_core_m": 400.0,
                "campaign_status": "PROVISIONAL_NON_SCORING",
                "inducing_field": {
                    "amplitude_nt": 59_000.0,
                    "inclination_deg": 69.0,
                    "declination_deg": -10.0,
                },
                "depth_of_investigation": {
                    "status": "ESTIMATED",
                    "basis": "reference_pair",
                    "threshold": 0.3,
                },
            }
        ),
        encoding="utf-8",
    )
    shells = model_shells(
        scope,
        tmp_path / "shells",
        lambda e, n: np.full(np.shape(e), 800.0),
        EPSG,
        levels_si=(0.01,),
    )
    assert {shell["quantity"] for shell in shells} == {"susceptibility"}
    # Only fixed levels: its own and the view's, which the view lists, in their order.
    assert {shell["level_kind"] for shell in shells} == {"absolute"}
    assert [(shell["level"], shell["rank"]) for shell in shells] == [(0.01, 0), (0.02, 1)]
    assert all(Path(shell["path"]).is_relative_to(tmp_path / "shells") for shell in shells)
    # Each shell carries the qualification the run would have given it, from the scope's own
    # records, not the empty record of a model without metadata.
    assert {shell["field_nt"] for shell in shells} == {59_000.0}
    assert {shell["doi_basis"] for shell in shells} == {"reference_pair"}
    assert all("PROVISIONAL_NON_SCORING" in shell["decision_basis"] for shell in shells)


def test_the_operation_takes_its_declared_settings_and_runs():
    from mining_pipeline.engine.phase_registry import operation_spec
    from mining_pipeline.engine.workflows.interpretation_scene import SceneSpec

    operation = operation_spec("interpretation.scene")
    assert operation.native_keys == set(SceneSpec.model_fields)
    assert "database_run" in operation.run_folder_inputs
    with pytest.raises(ValueError, match="unknown scientific workflow"):
        operation_spec("drilling.log-scene")


def test_the_flown_residual_field_is_drawn_before_a_walking_grid(tmp_path):
    import rasterio
    from rasterio.transform import from_origin

    from mining_pipeline.products.scene_magnetic_drapes import magnetic_field_drapes

    for name, value in (
        ("XV_Phase11_Ground_Magnetic_residual_tmi_v01.tif", -50.0),
        ("XV_Phase11_Magnetic_residual_tmi_v01.tif", 50.0),
    ):
        grid = np.full((4, 4), value, dtype="float32")
        grid[0, 0] = -value
        with rasterio.open(
            tmp_path / name, "w", driver="GTiff", height=4, width=4, count=1, dtype="float32",
            crs=f"EPSG:{EPSG}", transform=from_origin(WEST, SOUTH + 40, 10, 10),
        ) as target:  # fmt: skip
            target.write(grid, 1)
    # The walking grid's name also ends in the flown grid's suffix and sorts first; the flown
    # grid is still the one drawn, under its own name.
    (drape,) = magnetic_field_drapes(tmp_path, "run")
    assert (drape["name"], drape["group"], drape["run_id"]) == (
        "Residual total magnetic intensity (nT)",
        "flown survey",
        "run",
    )
    assert "Ground" not in drape["legend"]["note"]


def test_a_magnetics_runs_grids_lie_on_the_ground_as_its_package_draws_them(tmp_path):
    """The residual field, its reduction to the pole, first vertical derivative, tilt derivative
    and analytic signal of a run's walking survey, each in its quantity's palette and stretch as
    the magnetics package draws it, named by quantity and unit, grouped by its survey and
    recording its run, which its legend's note names; a grid another run of the view already
    drew is drawn once."""

    import rasterio
    from rasterio.transform import from_origin

    from mining_pipeline.products import color_ramps, magnetic_grids
    from mining_pipeline.products.scene_magnetic_drapes import magnetic_field_drapes

    rng = np.random.default_rng(3)
    grids = {}
    for run in ("licence", "area"):
        (tmp_path / run).mkdir()
        for product in (
            "residual_tmi",
            "reduced_to_pole",
            "first_vertical_derivative",
            "tilt_derivative",
            "analytic_signal",
            "pseudo_gravity",
        ):
            grid = grids.setdefault(product, rng.normal(0.0, 30.0, (6, 6)).astype("float32"))
            grid[0, 0] = np.nan
            with rasterio.open(
                tmp_path / run / f"XV_Phase11_Ground_Magnetic_{product}_v01.tif", "w",
                driver="GTiff", height=6, width=6, count=1, dtype="float32", nodata=np.nan,
                crs=f"EPSG:{EPSG}", transform=from_origin(WEST, SOUTH + 60, 10, 10),
            ) as target:  # fmt: skip
                target.write(grid, 1)
                # Runs of different code write the same cells under different tags.
                target.update_tags(PRODUCER=run)
    seen: set[str] = set()
    outlines: list[tuple[dict, dict]] = []
    drapes = magnetic_field_drapes(tmp_path / "licence", "mag-r1", seen, outlines=outlines)
    assert [drape["name"] for drape in drapes] == [
        "Residual total magnetic intensity (nT)",
        "Reduced to the pole (nT)",
        "First vertical derivative (nT/m)",
        "Tilt derivative (degrees)",
        "Analytic signal amplitude (nT/m)",
    ]
    assert {(drape["group"], drape["run_id"]) for drape in drapes} == {("walking survey", "mag-r1")}
    assert drapes[0]["legend"]["note"] == (
        "XV_Phase11_Ground_Magnetic_residual_tmi_v01.tif of run mag-r1, as the magnetics "
        "package draws it, between the cell centres."
    )
    # Each grid's contours, as the magnetics package draws them, are an outline layer beside its
    # image, hidden when the page opens: its contours and its index contours, in the sheets'
    # dark greys, named after the image once its heading is final, and naming the image whose
    # contours the page draws on it. The analytic signal, an edge detector, has none; the
    # derivatives have their zero contour alone.
    contoured = drapes[:4]
    assert [image["name"] for image, _layer in outlines] == [d["name"] for d in contoured]
    assert "contours" not in drapes[4]["value_drape"]
    assert [d["value_drape"]["contours"]["levels"] for d in drapes[2:4]] == [[0.0], [0.0]]
    _image_record, layer = outlines[0]
    assert layer["visible_default"] is False and not layer.get("name")
    assert [layer["contours_of"] for _image, layer in outlines] == [
        drape["value_drape"]["key"] for drape in contoured
    ]
    assert len({drape["value_drape"]["key"] for drape in drapes}) == len(drapes)
    assert [item["key"] for item in layer["classes"]] in (["contour", "index"], ["contour"])
    assert layer["classes"][0]["label"].startswith("contour every ")
    assert layer["classes"][0]["label"].endswith(" nT")
    degrees = dict(outlines[3][1]["classes"][0])
    assert degrees["label"].endswith("°")
    tilt = drapes[3]["legend"]
    assert (tilt["minimum"], tilt["maximum"]) == (-90.0, 90.0)
    expected = magnetic_grids.scale("reduced_to_pole", grids["reduced_to_pole"])
    assert drapes[1]["legend"]["palette"] == color_ramps.PALETTE_NAMES[expected.palette]
    assert drapes[1]["legend"]["minimum"] == pytest.approx(expected.minimum)
    # Cells without a value are clear.
    assert _image(drapes[0])[0, 0, 3] == 0 and _image(drapes[0])[1, 1, 3] == 255
    # The area run wrote the same cells again, in files whose bytes differ: nothing more is drawn.
    assert magnetic_field_drapes(tmp_path / "area", "mag-r2", seen) == []
    # Every grid reaches the page as its own cells, a value a cell, and is a surface the page
    # draws from them between their centres (the owner's decisions of 2 and 3 December 2026):
    # no picture, its palette as a table and its stretch.
    for drape in drapes:
        assert drape["pixels"] == [6, 6] and drape["cell_m"] == [10.0, 10.0]
        assert drape["interpolation"] == "linear" and not drape["classes"]
        assert drape["image_kind"] == "surface" and "image" not in drape
        assert _image(drape).shape == (6, 6, 4)
        assert drape["value_drape"]["palette"] == drape["legend"]["palette"]
        assert (drape["value_drape"]["minimum"], drape["value_drape"]["maximum"]) == (
            drape["legend"]["minimum"],
            drape["legend"]["maximum"],
        )
    # Each is contoured on the page at the levels its package contours it at, every index
    # contour heavier, in the sheets' greys; a signed grid is dashed below zero.
    from mining_pipeline.products import between_centres

    residual = magnetic_grids.scale("residual_tmi", grids["residual_tmi"])
    levels = between_centres.grid_levels(grids["residual_tmi"], residual.minimum, residual.maximum)
    drawn = drapes[0]["value_drape"]["contours"]
    assert drawn["levels"] == pytest.approx(sorted(levels.levels))
    assert sum(drawn["heavier"]) == sum(levels.index)
    assert drawn["colour"] == list(color_ramps.hex_to_rgb(magnetic_grids.CONTOUR_COLOUR))
    assert drawn["heavier_colour"] == list(color_ramps.hex_to_rgb(magnetic_grids.INDEX_COLOUR))
    assert drawn["interval"] == pytest.approx(levels.interval) and drawn["unit"] == " nT"
    signed = [drape["value_drape"]["normalization"] == "symmetric" for drape in drapes]
    assert [drape["value_drape"].get("contours", {}).get("dashed_below") for drape in drapes] == [
        0.0 if each else None for each in signed
    ]
    # Each grid's cells ride with its image, in its unit, read back within half a step.
    from mining_pipeline.products.scene_values import read_value_grid

    assert [drape["values"]["unit"] for drape in drapes] == ["nT", "nT", "nT/m", "degrees", "nT/m"]
    values = read_value_grid(drapes[1]["values"])
    assert np.isnan(values[0, 0])
    assert np.nanmax(np.abs(values - grids["reduced_to_pole"])) <= drapes[1]["values"]["step"]


def test_a_ground_image_keeps_every_cell_of_its_grid_on_the_page_and_in_its_asset(
    tmp_path, monkeypatch
):
    """No step between a grid and the page shrinks it: its values, the asset file beside the page
    and the page read back all hold one value per cell of the grid, here the size of Nudengiin
    Khar's 10 m magnetic grids."""

    import rasterio
    from rasterio.transform import from_origin

    from mining_pipeline.core.datasets import scene_transport
    from mining_pipeline.products import scene_assets, scene_compose
    from mining_pipeline.products.scene_magnetic_drapes import magnetic_field_drapes

    write = scene_assets.write_scene_document
    monkeypatch.setattr(
        scene_assets,
        "write_scene_document",
        lambda path, scene, **kwargs: write(path, scene, asset_threshold_bytes=0, **kwargs),
    )
    grid = np.random.default_rng(11).normal(0.0, 30.0, (548, 1129)).astype("float32")
    with rasterio.open(
        tmp_path / "XV_Phase11_Magnetic_residual_tmi_v01.tif", "w", driver="GTiff", height=548,
        width=1129, count=1, dtype="float32", nodata=np.nan, crs=f"EPSG:{EPSG}",
        transform=from_origin(WEST, SOUTH + 5480, 10, 10),
    ) as target:  # fmt: skip
        target.write(grid, 1)
    (drape,) = magnetic_field_drapes(tmp_path, "mag-r1")
    assert drape["pixels"] == [1129, 548] and drape["cell_m"] == [10.0, 10.0]
    path = scene_compose.write_scene_html(
        tmp_path, "Test", project_name="Grid", run_id="r", epsg=EPSG, bodies=[],
        surface_rgb=None, surface_extent=None, surface_elevation_m=900.0, boundary=None,
        status="test", drapes=[drape],
    )  # fmt: skip
    transport = scene_transport.read_scene_payload(path, hydrate=False)
    held = transport["surfaces"][0]
    assert "image" not in held
    assert "scene_asset" in held["values"], "the values were not put in an asset"
    (surface,) = scene_transport.read_scene_payload(path)["surfaces"]
    assert _image(surface).shape == (548, 1129, 4)
    assert surface["pixels"] == [1129, 548] and surface["interpolation"] == "linear"


def _grid_run(
    folder: Path,
    grid: np.ndarray,
    *,
    origin: tuple[float, float] = (WEST, SOUTH),
    epsg: int = EPSG,
    survey: str = "Magnetic_Merged",
    inferred: np.ndarray | None = None,
    ground_bins: float = 3720.0,
) -> Path:
    """A magnetics run's residual field of ``survey`` on 10 m cells from ``origin`` (west, south),
    tagged as a run tags its merged grids, with its inferred-cell mask in ``merged_support/``
    where ``inferred`` is given."""

    import rasterio
    from rasterio.transform import from_origin

    from mining_pipeline.products import magnetic_maps

    folder.mkdir(parents=True)
    transform = from_origin(origin[0], origin[1] + 10 * grid.shape[0], 10, 10)
    marked = 0 if inferred is None else int(inferred.sum())
    tags = {
        "merged_bins_ground": str(ground_bins),
        "merged_inferred_beyond_m": "394.4",
        "merged_inferred_marked_area_ha": str(marked * 100 / 1e4),
        "merged_area_ha": str(np.isfinite(grid).sum() * 100 / 1e4),
    }

    def write(path: Path, values: np.ndarray, dtype: str, nodata) -> None:
        with rasterio.open(
            path, "w", driver="GTiff", height=values.shape[0], width=values.shape[1], count=1,
            dtype=dtype, nodata=nodata, crs=f"EPSG:{epsg}", transform=transform,
        ) as target:  # fmt: skip
            target.write(values.astype(dtype), 1)
            target.update_tags(**tags)

    write(folder / f"XV_Phase11_{survey}_residual_tmi_v01.tif", grid, "float32", np.nan)
    if inferred is not None:
        mask, _ = magnetic_maps.merged_support_paths(folder, "XV")
        mask.parent.mkdir()
        write(mask, inferred, "uint8", 0)
    return folder


def test_a_merged_field_leaves_its_inferred_cells_blank_as_its_sheets_do(tmp_path):
    """The cells a run's inferred-cell mask marks as interpolated rather than measured are left
    clear, and the colour stretch comes from the measured cells alone, as the run's sheets and
    the magnetics package draw the merged field; the legend's note says so. A run that wrote no
    mask, or whose mask marks no cell, is drawn as its grid holds it, and a mask on another grid
    is refused. A merged field is grouped by what it merges."""

    from mining_pipeline.products import magnetic_grids
    from mining_pipeline.products.scene_magnetic_drapes import magnetic_field_drapes

    rng = np.random.default_rng(5)
    grid = rng.normal(0.0, 30.0, (20, 20))
    inferred = np.zeros(grid.shape, bool)
    inferred[:, 12:] = True
    # Between the flown blocks, far from any reading, the interpolation swings far beyond the
    # measured field: drawn, it would take the stretch and leave the measured cells pale.
    grid[inferred] = 900.0 + rng.normal(0.0, 5.0, int(inferred.sum()))
    (drape,) = magnetic_field_drapes(
        _grid_run(tmp_path / "masked", grid, inferred=inferred), "mag-r1"
    )
    image = _image(drape)
    assert (image[inferred][:, 3] == 0).all() and (image[~inferred][:, 3] == 255).all()
    measured = magnetic_grids.scale("residual_tmi", np.where(inferred, np.nan, grid))
    legend = drape["legend"]
    assert (legend["minimum"], legend["maximum"]) == pytest.approx(
        (measured.minimum, measured.maximum)
    )
    assert legend["maximum"] < 200
    assert drape["group"] == "merged flown and walking field" and drape["run_id"] == "mag-r1"
    assert legend["note"] == (
        "XV_Phase11_Magnetic_Merged_residual_tmi_v01.tif of run mag-r1, as the magnetics "
        "package draws it, between the cell centres. Cells more than 394 m from any reading "
        "(2 ha of 4 ha) are left "
        "blank, as on the run's sheets; the GeoTIFF keeps their values."
    )
    # No mask, or a mask that marks nothing: every cell drawn, on the stretch of them all.
    for name, mask in (("whole", None), ("unmarked", np.zeros(grid.shape, bool))):
        (whole,) = magnetic_field_drapes(
            _grid_run(tmp_path / name, grid, inferred=mask, ground_bins=0.0), name
        )
        assert (_image(whole)[..., 3] == 255).all() and whole["legend"]["maximum"] > 800
        assert whole["group"] == "merged field of the flown blocks"
        assert "left blank" not in whole["legend"]["note"]
    with pytest.raises(ValueError, match="not on the merged field's grid"):
        magnetic_field_drapes(
            _grid_run(tmp_path / "other", grid, inferred=np.zeros((5, 5), bool)), "other"
        )


def test_a_geophysical_grid_is_listed_under_the_one_area_its_cells_cover(tmp_path):
    """A survey whose cells cover more than half of one area's ground is that area's, though its
    grid reaches beyond the area; a survey over both areas is licence-wide, though few of its
    cells lie in either; a small survey that covers little of an area is placed as any image is,
    by the area holding its whole extent, and one beyond every area is licence-wide."""

    from rasterio.transform import from_origin
    from shapely.geometry import box

    from mining_pipeline.products.licence_scene import covered_area
    from mining_pipeline.products.scene_magnetic_drapes import magnetic_field_drapes

    areas = [
        ("West", box(WEST, SOUTH, WEST + 100, SOUTH + 100)),
        ("East", box(WEST + 100, SOUTH, WEST + 200, SOUTH + 100)),
    ]
    transform = from_origin(WEST, SOUTH + 100, 10, 10)
    drawn = np.zeros((10, 20), bool)
    drawn[:, :12] = True
    assert covered_area(drawn, transform, areas) == "West"
    drawn[:, :] = True
    assert covered_area(drawn, transform, areas) is None
    assert covered_area(drawn, transform, []) is None

    def placed(name: str, shape: tuple[int, int], origin: tuple[float, float]):
        grid = np.random.default_rng(2).normal(0.0, 30.0, shape)
        run = _grid_run(tmp_path / name, grid, origin=origin, survey="Ground_Magnetic")
        return {drape.get("area") for drape in magnetic_field_drapes(run, name, areas=areas)}

    assert placed("west", (12, 13), (WEST - 10, SOUTH - 10)) == {"West"}
    assert placed("licence", (60, 60), (WEST - 200, SOUTH - 250)) == {None}
    assert placed("small", (3, 3), (WEST + 140, SOUTH + 20)) == {"East"}
    assert placed("beyond", (3, 3), (WEST + 400, SOUTH + 20)) == {None}


def test_a_views_magnetic_maps_record_their_area_survey_and_run(tmp_path):
    """In a view of areas, a merged field over the south is listed under the south and its
    survey, named by its quantity, its inferred cells blank; the page and the facts record its
    area, group and run."""

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from tests.test_ip_package import E0, N0
    from tests.test_ip_package import EPSG as IP_EPSG

    grid = np.random.default_rng(4).normal(0.0, 30.0, (40, 100))
    inferred = np.zeros(grid.shape, bool)
    inferred[:, 90:] = True
    run = _grid_run(
        tmp_path / "runs" / "merged",
        grid,
        origin=(E0 - 250, N0 - 300),
        epsg=IP_EPSG,
        inferred=inferred,
    )
    facts, out = _area_view(tmp_path, areas=True, more_magnetics=(run,))
    page = read_scene_payload(out / facts["html"])
    (surface,) = [item for item in page["surfaces"] if item.get("category") == "magnetics"]
    assert (surface["name"], surface.get("area"), surface["group"], surface["run_id"]) == (
        "Residual total magnetic intensity (nT)",
        "South",
        "merged flown and walking field",
        "merged",
    )
    assert "of run merged" in surface["legend"]["note"]
    assert "left blank" in surface["legend"]["note"]
    assert (_image(surface)[:, 90:, 3] == 0).all() and surface["visible_default"] is False
    (recorded,) = [item for item in facts["layers"]["ground_images"] if item.get("run_id")]
    assert (recorded["area"], recorded["group"], recorded["run_id"]) == (
        "South",
        "merged flown and walking field",
        "merged",
    )


def test_runs_under_one_heading_are_told_apart_by_their_run():
    """Each image is named by its quantity under a heading of its area and survey; where two runs'
    images would share a heading, each run's group also names its run."""

    from mining_pipeline.engine.workflows.interpretation_scene import _apart

    drapes = [
        {"name": "Tilt derivative (degrees)", "group": "walking survey", "area": "South",
         "run_id": run}
        for run in ("mag-r1", "mag-r2")
    ] + [{"name": "Tilt derivative (degrees)", "group": "walking survey", "run_id": "mag-r3"}]  # fmt: skip
    assert [drape["group"] for drape in _apart(drapes)] == [
        "walking survey · mag-r1",
        "walking survey · mag-r2",
        "walking survey",
    ]


def _area_specifications(tmp_path: Path) -> tuple[Path, Path]:
    """Two drilling specifications of one register: ``west`` whose extent holds only the west
    half of the holes, then ``whole`` holding them all."""

    import geopandas as gpd
    from shapely.geometry import box

    from tests.helpers.historical import write_drill_specification

    x0, y0 = WEST + 300.0, SOUTH + 300.0
    base = write_drill_specification(tmp_path / "drill", epsg=EPSG, origin=(x0, y0))
    spec = json.loads(base.read_text(encoding="utf-8"))
    inputs = tmp_path / "drill" / "inputs"
    paths = []
    for name, area in (
        ("west", box(x0, y0, x0 + 60.0, y0 + 100.0)),
        ("whole", box(x0 - 20.0, y0 - 20.0, x0 + 160.0, y0 + 120.0)),
    ):
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"name": [name]}, geometry=[area], crs=f"EPSG:{EPSG}"
        ).to_file(inputs / f"{name}.gpkg", driver="GPKG")
        path = base.parent / f"{name}.json"
        extent = {
            "footprints": [{"vector": f"../inputs/{name}.gpkg"}],
            "buffer_m": 0.0,
            "clip_to_boundary": False,
        }
        path.write_text(
            json.dumps({**spec, "grid": {"extent": extent, "cell_m": 10.0}}), encoding="utf-8"
        )
        paths.append(path)
    return paths[0], paths[1]


def test_historical_holes_and_trenches_stand_where_their_specification_places_them(tmp_path):
    from mining_pipeline.core.drilling.hole_support import read_specification_holes
    from mining_pipeline.core.terrain.terrain_sampling import SceneRasterTerrain
    from mining_pipeline.engine.workflows.interpretation_scene import execute

    spec = _spec(tmp_path)
    west, whole = _area_specifications(tmp_path)
    table = tmp_path / "endpoints.csv"
    pd.DataFrame(
        {
            "Нэр": ["K-1 again", "К-9 test"],
            "Эхлэл_E": [WEST + 300.0, WEST + 600.0],
            "Эхлэл_N": [SOUTH + 300.0, SOUTH + 600.0],
            "Төгсгөл_E": [WEST + 400.0, WEST + 700.0],
            "Төгсгөл_N": [SOUTH + 300.0, SOUTH + 600.0],
        }
    ).to_csv(table, index=False, encoding="utf-8-sig")
    for trench, zones in (
        ("K-1", [(0, 10, "CRUSH")]),
        ("K-9", [(10, 30, "CRUSH"), (40, 45, "QV")]),
    ):
        folder = tmp_path / "tables" / trench / "csv"
        folder.mkdir(parents=True)
        pd.DataFrame(
            [{"HOLE_ID": trench, "FROM": a, "TO": b, "ZONE": zone} for a, b, zone in zones]
        ).to_csv(folder / f"{trench}_ZONE.csv", index=False)

    facts = execute(
        spec,
        tmp_path / "out",
        drill_specs=[west, whole],
        trenches=table,
        trench_tables=[tmp_path / "tables"],
    )

    # Each hole is drawn once, from the first specification whose extent holds it; the recent
    # hole the specifications also read is the database run's to draw, not theirs.
    history = facts["historical"]
    assert history["holes_by_specification"] == {"west.json": 2, "whole.json": 3}
    assert history["trenches"] == ["K-1", "K-9"]
    drawn = json.loads((tmp_path / "out" / "Scene_Drill_Logs.json").read_text(encoding="utf-8"))
    holes = {hole["id"]: hole for hole in drawn["holes"]}
    assert sorted(holes) == ["DH-3694-1", "DH-3694-2", "DH-3694-3", "DH-3694-4", "DH-3694-7"]
    assert {hole["kind"] for hole in holes.values()} == {"historical"}
    terrain = SceneRasterTerrain(Path(tmp_path / "dem.tif"), epsg=EPSG, fallback=np.nan)
    placed = read_specification_holes(west, epsg=EPSG, terrain=terrain).collars.set_index("hole_id")
    assert holes["DH-3694-1"]["e"] == pytest.approx(placed.loc["DH-3694-1", "easting"])
    assert "west.json" in holes["DH-3694-1"]["position_basis"]
    # The register's per cent is shown in ppm beside the database's logs; the logged class
    # carries the recorded description.
    channels = {
        channel["key"]: channel
        for log in drawn["logs"]
        if log["hole_id"] == "DH-3694-1"
        for channel in log["channels"]
    }
    copper = channels["historical_cu_ppm"]
    assert copper["unit"] == "ppm"
    assert [row["value"] for row in copper["intervals"]] == pytest.approx([70.0, 1200.0])
    classes = channels["historical_log_class"]["intervals"]
    assert [row["value"] for row in classes] == ["cover", "granodiorite"]
    assert classes[1]["notes"] == "Выветрелые гранодиориты"
    page = (tmp_path / "out" / facts["html"]).read_text(encoding="utf-8")
    assert "Historical trenches" in page and "crush zone" in page and "quartz vein" in page


def _map_hole(
    drill: Path, number: int, offset: tuple[float, float], depth: float | None = None
) -> None:
    """Add a hole to the test specifications' map-position table, which their register does
    not hold, at ``depth`` (none recorded without)."""

    table = drill / "inputs" / "map_positions.csv"
    rows = pd.read_csv(table)
    x0, y0 = WEST + 300.0, SOUTH + 300.0
    extra = {
        "hole_id": f"DH-3694-{number}",
        "easting": x0 + offset[0],
        "northing": y0 + offset[1],
        "depth": depth,
    }
    pd.concat([rows, pd.DataFrame([extra])], ignore_index=True).to_csv(table, index=False)


def _register_of_record(tmp_path: Path, placement: Path) -> Path:
    """A specification whose ``historical`` block names a register of record, as the deposit
    check's does: DH-3694-1 and -7 (logged and assayed), -8 (listed, but no map or field fix
    places it) and -6 (in the register, listed by no placement), placed by ``placement``."""

    from tests.helpers.historical import write_register

    write_register(
        tmp_path / "register_of_record.xlsx",
        [("DH-3694-1", 60.0), ("DH-3694-6", 30.0), ("DH-3694-7", 57.6), ("DH-3694-8", 40.0)],
        [
            ("DH-3694-1", 0.0, 2.0, "Песчано-дресвянистые отложения"),
            ("DH-3694-1", 2.0, 60.0, "Выветрелые гранодиориты"),
            ("DH-3694-7", 0.0, 57.6, "Брекчия дробления"),
        ],
        [{"hole_id": "DH-3694-1", "from_m": 20.0, "to_m": 22.0, "cu_pct": 0.12}],
    )
    path = tmp_path / "check.json"
    path.write_text(
        json.dumps(
            {
                "historical": {
                    "register_workbook": "register_of_record.xlsx",
                    "placements": [
                        {
                            "drill_spec": placement.relative_to(tmp_path).as_posix(),
                            "holes": ["DH-3694-1", "DH-3694-7", "DH-3694-8"],
                            "basis": "the test sheet",
                        }
                    ],
                    "analyses": {
                        "composite_length_m": 2.0,
                        "minimum_coverage": 0.5,
                        "elements": {
                            "Cu": {
                                "unit": "%",
                                "columns": [
                                    {
                                        "column": "cu_pct",
                                        "method": "historical spectral",
                                        "method_weight": 0.5,
                                    }
                                ],
                            }
                        },
                        "verification_tiers": {
                            "default": 0.85,
                            "checked_tokens": [],
                            "withheld_tokens": [],
                            "notes": [],
                        },
                    },
                    "rock_units": {
                        "units": [
                            {"name": "cover", "tokens": ["отложени"], "host": None},
                            {
                                "name": "granodiorite",
                                "tokens": ["гранодиорит"],
                                "host": "felsic_intrusive",
                                "intrusive": True,
                            },
                        ],
                        "basis": "test",
                    },
                    "basis": "the test register of record",
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return path


def test_a_register_of_record_draws_its_holes_and_says_which_it_cannot_place(tmp_path):
    """The register of record's holes stand where their placement puts them, ahead of the drill
    specifications' own reading of them; the drill specifications draw the holes it does not
    hold. A hole it holds but nothing places is noted and not drawn, a located hole of no
    recorded depth is drawn as its collar only, and a hole on the maps that no placement lists
    and no drill specification's extent holds is noted as not drawn."""

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.engine.workflows.interpretation_scene import execute

    spec = _spec(tmp_path)
    west, whole = _area_specifications(tmp_path)
    _map_hole(tmp_path / "drill", 5, (70.0, 20.0))
    _map_hole(tmp_path / "drill", 10, (400.0, 400.0), depth=50.0)
    check = _register_of_record(tmp_path, whole)

    facts = execute(spec, tmp_path / "out", historical_spec=check, drill_specs=[west, whole])

    history = facts["historical"]
    assert history["register_of_record"] == {
        "specification": "check.json",
        "register_workbook": "register_of_record.xlsx",
        "holes": 2,
        "collars_without_depth": [],
        "not_placed": {
            "DH-3694-8": "whole.json gives it no map position or field fix",
            "DH-3694-6": "no placement lists it (in register_of_record.xlsx)",
        },
        "unlisted_on_maps": {
            "DH-3694-10": "whole.json locates it on its maps, but no placement lists it and no "
            "drilling specification's extent holds it"
        },
    }
    # West reads DH-3694-1 and -7 first, but the register of record places them; the drill
    # specifications draw the map's own holes.
    assert history["holes_by_specification"] == {"whole.json": 4, "west.json": 1}
    assert history["collars_without_depth"] == {"DH-3694-5": "whole.json"}
    assert not any("DH-3694-5" in note for note in history["notes"])
    assert (
        facts["layers"]["historical_holes"],
        facts["layers"]["historical_collars_without_depth"],
    ) == (5, 1)
    drawn = json.loads((tmp_path / "out" / "Scene_Drill_Logs.json").read_text(encoding="utf-8"))
    holes = {hole["id"]: hole for hole in drawn["holes"]}
    assert sorted(holes) == [f"DH-3694-{n}" for n in (1, 2, 3, 4, 5, 7)]
    assert "whole.json" in holes["DH-3694-1"]["position_basis"]
    channels = {
        channel["key"]: channel
        for log in drawn["logs"]
        if log["hole_id"] == "DH-3694-1"
        for channel in log["channels"]
    }
    units = channels["historical_rock_unit"]["intervals"]
    assert [row["value"] for row in units] == ["cover", "granodiorite"]
    assert units[1]["notes"] == "Выветрелые гранодиориты"
    assert [row["value"] for row in channels["historical_cu_ppm"]["intervals"]] == [1200.0]
    # A description no rock unit holds is not classed, its text kept.
    crush = next(log for log in drawn["logs"] if log["hole_id"] == "DH-3694-7")["channels"][0]
    assert [row["value"] for row in crush["intervals"]] == ["not classed"]
    # The collar-only hole has a collar and nothing below it.
    collar = holes["DH-3694-5"]
    assert collar["collar_only"] is True and collar["depth_m"] is None and not collar["surveys"]
    assert "Depth never recorded" in collar["survey_record"]
    scene = read_scene_payload(tmp_path / "out" / facts["html"])
    assert {hole["id"] for hole in scene["drillholes"] if hole.get("collar_only")} == {"DH-3694-5"}
    notes = scene["scene_notes"]
    assert any(note.startswith("The historical holes of the register of record") for note in notes)
    assert any("drawn as its collar only" in note for note in notes)
    assert any(note.startswith("Historical hole DH-3694-8 is in the register") for note in notes)
    assert any(note.startswith("Historical hole DH-3694-10 is on the historical") for note in notes)


def test_a_collar_only_hole_is_a_post_on_its_collar_named_and_picked_as_any_hole():
    """A hole whose depth was never recorded has no path below the ground: the page draws a post
    of a few trace radii on its collar, which the hole's other symbols are sized without."""

    from mining_pipeline.engine.workflows.drill_logs import MeasuredHole
    from mining_pipeline.products.drill_style import drillhole_path, drillhole_style

    collar = {
        "id": "DH-5",
        "kind": "historical",
        "collar_only": True,
        "e": 100.0,
        "n": 200.0,
        "z": 900.0,
        "position_basis": "map",
        "elevation_basis": "terrain",
        "survey_record": "never recorded",
    }
    traced = {
        **{key: collar[key] for key in ("kind", "e", "n", "z")},
        "id": "DH-1",
        "depth_m": 110.0,
        "azimuth_reference": "grid",
        "surveys": [{"depth_m": 0.0, "azimuth_deg": 0.0, "dip_deg_below_horizontal": 90.0}],
    }
    style = drillhole_style({"drillholes": [collar, traced]})
    assert style["reference_length_m"] == pytest.approx(110.0)
    assert drillhole_path(collar) is None
    post = drillhole_path(collar, post_m=style["collar_post_m"])
    assert post is not None
    assert np.asarray(post["points"]) == pytest.approx(
        np.array([[100.0, 200.0, 900.0], [100.0, 200.0, 905.0]])
    )
    assert "never recorded" in post["path_basis"]
    MeasuredHole.model_validate(collar)
    with pytest.raises(ValueError, match="collar-only"):
        MeasuredHole.model_validate({**collar, "depth_m": 10.0})
    with pytest.raises(ValueError, match="needs its depth"):
        MeasuredHole.model_validate({**collar, "collar_only": None})


def test_the_facts_count_the_drilled_holes_apart_from_the_proposed_ones(tmp_path):
    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.engine.workflows.interpretation_scene import execute
    from tests.helpers.proposed import drill_run
    from tests.test_drill_pxrf_tracks import database_run

    spec = _spec(tmp_path)
    west, whole = _area_specifications(tmp_path)
    database = database_run(
        tmp_path / "database",
        holes={"DH1": (WEST + 400.0, SOUTH + 600.0), "DH2": (WEST + 500.0, SOUTH + 600.0)},
        epsg=EPSG,
    )
    designed = drill_run(tmp_path / "designed", WEST + 500.0, SOUTH + 500.0, epsg=EPSG)
    facts = execute(
        spec,
        tmp_path / "out",
        database_run=database,
        drill_specs=[west, whole],
        drill_runs=[designed],
    )
    # Two database holes and five historical ones are drilled; the four proposed ones are
    # counted beside them, not among them.
    layers = facts["layers"]
    assert (layers["holes"], layers["historical_holes"], layers["proposed_holes"]) == (7, 5, 4)
    assert len(read_scene_payload(tmp_path / "out" / facts["html"])["drillholes"]) == 11
    # A view of proposed holes alone draws no drilled hole.
    alone = execute(spec, tmp_path / "alone", drill_runs=[designed])["layers"]
    assert (alone["holes"], alone["proposed_holes"]) == (0, 4)


#: Run in the page once it has loaded: where the programme's ground images are listed, which
#: ground image the page opens on, the legend of the collar slope once it is chosen, and what
#: the pointer reads of it at the middle of its extent.
COLLAR_GROUND_CHECKS = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const out=document.createElement('pre');out.id='collar-ground';
 const done=result=>{out.textContent=JSON.stringify(result);document.body.append(out);};
 try{
  const select=document.getElementById('drape-drilling');
  const opening=S.surfaces[surfaceIndex].name;
  const slope=[...select.options].find(o=>o.textContent==='Collar slope');
  select.value=slope.value;select.dispatchEvent(new Event('change'));
  const result={opening,
   group:select.closest('details.layer-group').id,
   lists:[...select.querySelectorAll('optgroup')].map(g=>[g.label,[...g.querySelectorAll('option')].map(o=>o.textContent)]),
   legend:document.getElementById('legend').textContent,
   terrain:[...document.querySelectorAll('#surface-legend>div')].map(row=>row.textContent)};
  const [w,s,e,n]=S.surfaces[surfaceIndex].extent,reader=SceneProbe.drapeReader(S.surfaces,()=>{});
  const probe=()=>{const reading=reader.read(surfaceIndex,(w+e)/2,(s+n)/2);if(reading.kind==='loading'){setTimeout(probe,20);return;}
   result.probe=reading;done(result);};
  probe();
 }catch(error){done({error:String(error.stack||error)});}
},50));
"""


def test_each_drill_programme_lists_its_collar_ground_hidden_without_widening_the_ground(
    tmp_path,
):
    """The owner's request of 8 December 2026: the view shows why a hole is kept with an
    asterisk, each programme listing its vehicle reach and collar slope under the proposed
    holes, hidden when the page opens and over the ground its collars were searched in."""

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.engine.workflows.interpretation_scene import execute
    from mining_pipeline.products.scene_sites import REACH_NAME, SITES_NOTE, SLOPE_NAME
    from tests.helpers.proposed import drill_run, with_collar_ground

    spec = _spec(tmp_path)
    plain = drill_run(tmp_path / "plain", WEST + 500.0, SOUTH + 500.0, epsg=EPSG)
    without = read_scene_payload(
        tmp_path / "without" / execute(spec, tmp_path / "without", drill_runs=[plain])["html"]
    )
    # The run's reach spreads a kilometre beyond the licence on every side, as a run's 2 km
    # margin does.
    designed = with_collar_ground(
        drill_run(tmp_path / "designed", WEST + 500.0, SOUTH + 500.0, epsg=EPSG),
        tmp_path / "dem.tif",
        np.full((120, 120), 5, dtype="uint8"),
        west=WEST - 1000.0,
        north=SOUTH + 2000.0,
        bounds=(WEST + 310.0, SOUTH + 290.0, WEST + 690.0, SOUTH + 710.0),
    )
    facts = execute(spec, tmp_path / "out", drill_runs=[designed])
    page = tmp_path / "out" / facts["html"]
    scene = read_scene_payload(page)
    sites = [surface for surface in scene["surfaces"] if surface.get("category") == "drilling"]
    extent = [WEST + 300.0, SOUTH + 275.0, WEST + 700.0, SOUTH + 725.0]
    assert [
        (surface["name"], surface["group"], surface["area"], surface["extent"]) for surface in sites
    ] == [
        (name, "Drill programme (designed)", "Block", extent) for name in (REACH_NAME, SLOPE_NAME)
    ]
    assert not any(surface["visible_default"] for surface in sites)
    # Its images keep to the extent, so the view's ground is the one drawn without them.
    assert scene["terrain"]["extent"] == without["terrain"]["extent"]
    assert SITES_NOTE in scene["scene_notes"]
    assert [record["drawn"] for record in facts["collar_ground"]] == [[REACH_NAME, SLOPE_NAME]]
    # The page carries the run's collar rules, which name its two layers, for the hole sketch to
    # read a sketched hole by; the facts record them.
    (rules,) = scene["collar_rules"]
    assert (rules["run_id"], rules["slope_layer"], rules["reach_layer"]) == (
        "designed",
        SLOPE_NAME,
        REACH_NAME,
    )
    assert facts["collar_rules"] == scene["collar_rules"]
    browser = require_browser("the collar ground in the licence view")
    result = browser_result(
        browser,
        tmp_path,
        before_first_draw(page.read_text(encoding="utf-8"), COLLAR_GROUND_CHECKS),
        "collar-ground",
    )
    assert "error" not in result, result
    # Listed with the proposed holes, under the programme's area and run; the page still opens
    # on the hillshade.
    assert result["opening"] == "Terrain hillshade (sun 315/45)"
    assert result["group"] == "layers-proposed"
    assert result["lists"] == [["Block · Drill programme (designed)", [REACH_NAME, SLOPE_NAME]]]
    assert "Collar slope" in result["legend"] and "no steeper than 15°" in result["legend"]
    # Drawn in classes, the pointer still reads a cell's own slope: the test terrain rises one
    # in twenty eastwards and one in fifty northwards, 3.1 degrees.
    assert result["probe"]["kind"] == "value" and result["probe"]["unit"] == "degrees"
    assert 2.9 < float(result["probe"]["value"]) < 3.3, result["probe"]
    # The terrain's heights close the legend of an image laid on it, said as the terrain's.
    assert result["terrain"][0] == "Up to 10° · any vehicle way; a collar may stand"
    assert result["terrain"][-1].startswith("Laid on the terrain, which spans ")


#: Run in the page once it has drawn: the drilled holes by kind, the colour each kind's traces
#: are drawn in, and the legend.
HOLE_COLOUR_CHECKS = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const out=document.createElement('pre');out.id='holes';
 try{
  showGround=showFloor=false;draw();
  const kinds={};holes.forEach(o=>{if(o.kind!=='proposed')kinds[o.kind]=(kinds[o.kind]||0)+1;});
  const colours={};three.holeSymbols().forEach(s=>{colours[holes[s.hole].kind]=s.pieces[0].colour;});
  out.textContent=JSON.stringify({kinds,colours,
   legend:document.getElementById('legend-layers').textContent});
 }catch(error){out.textContent=JSON.stringify({error:String(error.stack||error)});}
 document.body.append(out);
},50));
"""


def test_current_and_historical_holes_are_drawn_and_keyed_each_in_its_campaigns_colour(tmp_path):
    """The database's holes are the current drilling's, drawn neon magenta; the historical
    holes a drilling specification places are drawn in the historical holes' sage; the legend
    names both."""

    from mining_pipeline.engine.workflows.interpretation_scene import execute
    from mining_pipeline.products import color_ramps
    from tests.test_drill_pxrf_tracks import database_run

    spec = _spec(tmp_path)
    west, whole = _area_specifications(tmp_path)
    database = database_run(
        tmp_path / "database", holes={"DH1": (WEST + 400.0, SOUTH + 600.0)}, epsg=EPSG
    )
    facts = execute(spec, tmp_path / "out", database_run=database, drill_specs=[west, whole])
    browser = require_browser("drilled holes in their campaigns' colours")
    page = (tmp_path / "out" / facts["html"]).read_text(encoding="utf-8")
    result = browser_result(
        browser, tmp_path, before_first_draw(page, HOLE_COLOUR_CHECKS), "holes",
        window="1200,900", budget_ms=4000, timeout=90,
    )  # fmt: skip
    assert "error" not in result, result
    assert result["kinds"] == {"current": 1, "historical": 5}
    current, historical = result["colours"]["current"], result["colours"]["historical"]
    assert current == pytest.approx(color_ramps.hex_to_rgb(color_ramps.DRILL_TRACE_COLOUR))
    assert historical == pytest.approx(color_ramps.hex_to_rgb(color_ramps.HISTORICAL_HOLE_COLOUR))
    assert "Current drill hole" in result["legend"] and "Historical drill hole" in result["legend"]


def _raster(path: Path, bands: np.ndarray, *, crs: str, transform) -> Path:
    import rasterio

    path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(
        path, "w", driver="GTiff", height=bands.shape[1], width=bands.shape[2],
        count=bands.shape[0], dtype=bands.dtype, crs=crs, transform=transform,
        nodata=255 if bands.dtype == np.uint8 else -9999.0,
    ) as target:  # fmt: skip
        target.write(bands)
    return path


def _satellite_run(folder: Path) -> Path:
    from rasterio.transform import from_origin

    utm = from_origin(WEST, SOUTH + 400.0, 100.0, 100.0)
    rgb = np.stack([np.full((4, 4), value, dtype="float32") for value in (0.0, 0.1, 0.2)])
    rgb[:, 0, 0] = -9999.0
    _raster(folder / "S2" / "NaturalRGB.tif", rgb, crs=f"EPSG:{EPSG}", transform=utm)
    index = np.linspace(1.0, 2.0, 16, dtype="float32").reshape(1, 4, 4)
    _raster(
        folder / "EMIT" / "Ferric.tif",
        index,
        crs="EPSG:4326",
        transform=from_origin(113.45, 49.22, 0.001, 0.001),
    )
    classes = np.array([[[0, 8, 8, 0]] * 4], dtype="float32")
    _raster(folder / "EMIT" / "MineralId.tif", classes, crs=f"EPSG:{EPSG}", transform=utm)
    layers = [
        {
            "scene_id": "S2", "name": "NaturalRGB", "path": "S2/NaturalRGB.tif",
            "quantity": "surface_reflectance", "unit": "1", "scale": None,
            "rendering": "RGB wavelengths 0.665/0.560/0.495 um", "bands": [1, 2, 3],
            "band_limits": [[0.0, 0.2], [0.0, 0.2], [0.0, 0.2]], "categories": [],
            "purpose": "optical_context", "visible": True,
        },
        {
            "scene_id": "EMIT", "name": "Ferric", "path": "EMIT/Ferric.tif",
            "quantity": "spectral_index", "unit": "1",
            "scale": {"minimum": 1.0, "maximum": 2.0, "palette_name": "an older palette"},
            "rendering": "scalar", "bands": [1], "band_limits": [], "categories": [],
            "purpose": "geological_support", "visible": True,
        },
        {
            "scene_id": "EMIT", "name": "MineralId", "path": "EMIT/MineralId.tif",
            "quantity": "mineral_identification", "unit": "class_code", "scale": None,
            "rendering": "Categorical provider codes", "bands": [1], "band_limits": [],
            "categories": [[0, "Provider code 0", "#cc5252"], [8, "Provider code 8", "#5295cc"]],
            "purpose": "geological_support", "visible": True,
        },
        {
            "scene_id": "S2", "name": "UsablePixelMask", "path": "S2/NaturalRGB.tif",
            "quantity": "quality_flags", "unit": "1", "scale": None, "rendering": "",
            "bands": [1], "band_limits": [], "categories": [], "visible": False,
        },
    ]  # fmt: skip
    (folder / "Satellite_Layer_Styles.json").write_text(
        json.dumps({"profile": "essentials", "layers": layers}), encoding="utf-8"
    )
    return folder


def _mineral_systems_run(folder: Path) -> Path:
    import geopandas as gpd
    from rasterio.transform import from_origin
    from shapely.geometry import LineString, box

    transform = from_origin(WEST, SOUTH + 400.0, 100.0, 100.0)
    counts = np.array([[[0, 1, 2, 3], [255, 1, 2, 3], [0, 0, 0, 0], [3, 3, 3, 3]]], dtype=np.uint8)
    _raster(folder / "systems" / "porphyry.tif", counts, crs=f"EPSG:{EPSG}", transform=transform)
    group = np.array([[[0, 1, 255, 1]] * 4], dtype=np.uint8)
    _raster(folder / "groups" / "silica.tif", group, crs=f"EPSG:{EPSG}", transform=transform)
    package = folder / "Mineral_Systems.gpkg"
    crs = f"EPSG:{EPSG}"
    # The area leaves out the southern row, so its cells are clear whatever they hold.
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["area"]}, geometry=[box(WEST, SOUTH + 100.0, WEST + 400.0, SOUTH + 400.0)],
        crs=crs,
    ).to_file(package, layer="area", driver="GPKG")  # fmt: skip
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"candidate_id": ["PORPHYRY-001"], "groups_anomalous": ["a, b, c"], "area_ha": [4.0]},
        geometry=[box(WEST + 200.0, SOUTH + 200.0, WEST + 400.0, SOUTH + 400.0)],
        crs=crs,
    ).to_file(package, layer="porphyry_candidates", driver="GPKG")
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"trend_id": ["T1"]},
        geometry=[LineString([(WEST, SOUTH + 250.0), (WEST + 400.0, SOUTH + 350.0)])],
        crs=crs,
    ).to_file(package, layer="silica_trend_axes", driver="GPKG")
    summary = {
        "package": package.name,
        "systems": {"porphyry": {"label": "Porphyry Cu-Mo-Au", "minimum_groups": 2}},
        "rasters": [
            {
                "kind": "system", "name": "porphyry", "label": "Porphyry Cu-Mo-Au",
                "path": "systems/porphyry.tif", "groups": 3, "minimum_groups": 2,
            },
            {"kind": "group", "name": "silica", "label": "Silica", "path": "groups/silica.tif"},
        ],
    }  # fmt: skip
    (folder / "Mineral_Systems.json").write_text(json.dumps(summary), encoding="utf-8")
    return folder


def _image(drape: dict) -> np.ndarray:
    from tests.helpers.value_drapes import image_of

    return image_of(drape)


def test_satellite_layers_are_draped_as_their_run_styles_them(tmp_path):
    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.scene_imagery import satellite_drapes

    drapes = satellite_drapes(_satellite_run(tmp_path / "satellite"), "sat-r1", EPSG)
    # A layer the run does not show is not draped.
    assert [drape["name"] for drape in drapes] == [
        "S2: NaturalRGB",
        "EMIT: Ferric",
        "EMIT: MineralId",
    ]
    assert {drape["group"] for drape in drapes} == {"Satellite (sat-r1)"}
    rgb, ferric, classes = drapes
    # Each band on the run's own limits; a masked cell is clear.
    image = _image(rgb)
    assert image[1, 1].tolist() == [0, 128, 255, 255] and image[0, 0, 3] == 0
    assert rgb["legend"]["kind"] == "rgb"
    # A quantity takes the palette the colour standard now gives it, between the run's limits;
    # a raster stored in latitude and longitude is placed in the view's projected metres.
    assert (
        ferric["legend"]["palette"]
        == color_ramps.PALETTE_NAMES[color_ramps.palette_of("spectral_index")]
    )
    assert (ferric["legend"]["minimum"], ferric["legend"]["maximum"]) == (1.0, 2.0)
    assert 600_000 < ferric["extent"][0] < 700_000 and ferric["extent"][1] > 5_000_000
    # Provider classes keep the run's colours, cell for cell.
    image = _image(classes)
    assert image[0, 1, :3].tolist() == [0x52, 0x95, 0xCC]
    assert [entry["label"] for entry in classes["legend"]["classes"]] == [
        "Provider code 0",
        "Provider code 8",
    ]
    # A layer in the view's CRS is drawn at its own grid, a pixel per cell, every data layer
    # cell for cell close up; only a class map keeps one class per pixel far off too. The
    # natural colour is a picture of the ground, magnified linearly.
    assert rgb["pixels"] == [4, 4] and rgb["cell_m"] == [100.0, 100.0]
    assert classes["pixels"] == [4, 4] and classes["classes"]
    assert ferric["interpolation"] == classes["interpolation"] == "nearest"
    assert ferric["image_kind"] == classes["image_kind"] == "data"
    assert rgb["image_kind"] == "picture" and rgb["interpolation"] == "linear"
    assert not rgb["classes"] and not ferric["classes"]


def test_the_natural_colour_is_shaded_by_the_terrain_relative_to_flat_ground(tmp_path):
    """The shaded image is the natural colour multiplied by the light the packages' hillshade
    (sun 315/45) gives each cell over the light it gives flat ground: flat ground keeps its
    colour, a slope facing the sun is brighter and one facing away darker."""

    from rasterio.transform import from_origin

    from mining_pipeline.products.scene_imagery import natural_colour_drape

    utm = from_origin(WEST, SOUTH + 400.0, 100.0, 100.0)
    folder = tmp_path / "satellite"
    scene = "S2_L2A_20261004T043231_T46TGR"
    rgb = np.stack([np.full((4, 4), value, dtype="float32") for value in (0.05, 0.1, 0.15)])
    _raster(folder / scene / "NaturalRGB.tif", rgb, crs=f"EPSG:{EPSG}", transform=utm)
    layers = [{"scene_id": scene, "name": "NaturalRGB", "path": f"{scene}/NaturalRGB.tif"}]
    (folder / "Satellite_Layer_Styles.json").write_text(json.dumps({"layers": layers}), "utf-8")
    columns, rows = np.meshgrid(np.arange(40), np.arange(40))
    grids = {
        "flat": np.full((40, 40), 1000.0),
        # Rising to the south-east, so the slope faces the north-west sun.
        "facing the sun": 1000.0 + 2.0 * (columns + rows),
        "facing away": 1000.0 - 2.0 * (columns + rows),
    }
    images = {}
    for name, grid in grids.items():
        terrain = tmp_path / f"{name}.tif"
        transform = from_origin(WEST, SOUTH + 400.0, 10.0, 10.0)
        _raster(terrain, grid[None].astype("float32"), crs=f"EPSG:{EPSG}", transform=transform)
        drape = natural_colour_drape(folder, "sat-r1", EPSG, terrain=terrain)
        assert drape is not None
        shaded = drape["relief_shaded"]
        assert shaded["name"] == "Sentinel-2 natural colour shaded by the terrain, 2026-10-04"
        assert shaded["shaded_by_terrain"] and shaded["pixels"] == drape["pixels"] == [4, 4]
        assert shaded["extent"] == drape["extent"] and terrain.name in shaded["legend"]["note"]
        # Both are pictures of the ground, magnified linearly.
        assert drape["image_kind"] == shaded["image_kind"] == "picture"
        assert drape["interpolation"] == shaded["interpolation"] == "linear"
        images[name] = (_image(drape)[..., :3].astype(int), _image(shaded)[..., :3].astype(int))
    plain, flat = images["flat"]
    assert np.array_equal(flat, plain)
    assert (images["facing the sun"][1] > plain).all()
    assert (images["facing away"][1] < plain).all()
    # Without terrain the run's natural colour is drawn plain alone.
    alone = natural_colour_drape(folder, "sat-r1", EPSG)
    assert alone is not None and "relief_shaded" not in alone


def test_the_clearest_sentinel_scene_is_draped_in_natural_colour(tmp_path):
    """Bands B4, B3 and B2 of the Sentinel-2 scene whose usable-pixel mask is clearest over the
    licence, each from 0 to 0.3 reflectance with the same sRGB gamma, clear where a band holds no
    value, hidden when the page opens; the choice is recorded."""

    import geopandas as gpd
    from rasterio.transform import from_origin
    from shapely.geometry import box

    from mining_pipeline.products.scene_imagery import natural_colour_drape

    utm = from_origin(WEST, SOUTH + 400.0, 100.0, 100.0)
    folder = tmp_path / "satellite"
    layers = []
    for scene, cloudy in (("S2_L2A_20260914T043231_T46TGR", 8), ("S2_L2A_20261004T043231_T46TGR", 1)):  # fmt: skip
        rgb = np.stack([np.full((4, 4), value, dtype="float32") for value in (0.0, 0.1, 0.2)])
        rgb[:, 0, 0] = -9999.0
        _raster(folder / scene / "NaturalRGB.tif", rgb, crs=f"EPSG:{EPSG}", transform=utm)
        usable = np.ones((1, 4, 4), dtype="uint8")
        usable.reshape(-1)[:cloudy] = 0
        _raster(folder / scene / "UsablePixelMask.tif", usable, crs=f"EPSG:{EPSG}", transform=utm)
        layers += [
            {"scene_id": scene, "name": "NaturalRGB", "path": f"{scene}/NaturalRGB.tif",
             "bands": [1, 2, 3], "band_limits": [[0.0, 0.2]] * 3, "visible": scene.endswith("TGR")},
            {"scene_id": scene, "name": "UsablePixelMask", "path": f"{scene}/UsablePixelMask.tif",
             "bands": [1], "visible": False},
        ]  # fmt: skip
    (folder / "Satellite_Layer_Styles.json").write_text(
        json.dumps({"layers": layers}), encoding="utf-8"
    )
    licence = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[box(WEST, SOUTH, WEST + 400, SOUTH + 400)], crs=EPSG
    )
    drape = natural_colour_drape(folder, "sat-r1", EPSG, within=licence)
    assert drape is not None
    assert drape["name"] == "Sentinel-2 natural colour, 2026-10-04"
    assert drape["visible_default"] is False and drape["group"] == "Satellite (sat-r1)"
    assert drape["selection"]["scene"] == "S2_L2A_20261004T043231_T46TGR"
    assert drape["selection"]["usable_share"] == {
        "S2_L2A_20260914T043231_T46TGR": 0.5,
        "S2_L2A_20261004T043231_T46TGR": 15 / 16,
    }
    # 0, 0.1 and 0.2 of reflectance on one stretch: 0, a third and two thirds of it, sRGB-encoded.
    image = _image(drape)
    assert image[1, 1].tolist() == [0, 156, 213, 255] and image[0, 0, 3] == 0
    assert (drape["legend"]["minimum"], drape["legend"]["maximum"]) == (0.0, 0.3)
    # A run without a Sentinel-2 natural-colour layer draws none.
    (tmp_path / "none").mkdir()
    (tmp_path / "none" / "Satellite_Layer_Styles.json").write_text(
        json.dumps({"layers": layers[2:2]}), encoding="utf-8"
    )
    assert natural_colour_drape(tmp_path / "none", "x", EPSG) is None


def test_mineral_system_maps_are_draped_in_their_package_colours(tmp_path):
    from mining_pipeline.products import mineral_systems
    from mining_pipeline.products.color_ramps import hex_to_rgb
    from mining_pipeline.products.scene_imagery import (
        mineral_system_drapes,
        mineral_system_overlays,
    )

    run = _mineral_systems_run(tmp_path / "minerals")
    system, group = mineral_system_drapes(run, "ms-r1")
    assert system["name"] == "Porphyry Cu-Mo-Au: groups of its assemblage anomalous"
    image = _image(system)

    def colour(hex_colour: str, opacity: float) -> list[int]:
        return [*(round(255 * v) for v in hex_to_rgb(hex_colour)), round(255 * opacity)]

    # Short of the system's minimum is faint, at or above it strong, unobserved grey; no group
    # anomalous and anything outside the area is clear.
    assert image[0, 1].tolist() == colour(mineral_systems.SUPPORT_COLOURS[1], 0.3)
    assert image[0, 2].tolist() == colour(mineral_systems.SUPPORT_COLOURS[2], 0.9)
    assert image[1, 0].tolist() == colour(mineral_systems.UNOBSERVED, 0.6)
    assert image[0, 0, 3] == 0 and (image[3, :, 3] == 0).all()
    assert [entry["label"] for entry in system["legend"]["classes"]][-1] == (
        "no indicator observes any group"
    )
    assert _image(group)[0, 1].tolist() == colour(mineral_systems.GROUP_COLOURS[1][1], 1.0)
    # Class maps are drawn at the mapping's own cells and never blended between them.
    assert system["interpolation"] == group["interpolation"] == "nearest"
    assert system["classes"] and group["classes"]
    assert system["pixels"] == list(image.shape[1::-1])
    overlays = mineral_system_overlays(run, "ms-r1")
    assert [overlay["name"] for overlay in overlays] == [
        "Porphyry Cu-Mo-Au: candidate areas (ms-r1)",
        "Silica trend axes (ms-r1)",
    ]
    assert not any(overlay["visible_default"] for overlay in overlays)
    assert overlays[0]["rings"][0]["label"] == "PORPHYRY-001"


def test_a_zonation_run_lies_on_the_ground_in_its_package_colours(tmp_path):
    from mining_pipeline.engine.workflows.interpretation_scene import execute
    from mining_pipeline.products import color_ramps, zonation_sheets
    from mining_pipeline.products.geochemistry_zonation import read_zonation_run
    from mining_pipeline.products.scene_imagery import zonation_drapes, zonation_outlines
    from tests.helpers.zonation import zonation_run

    run = zonation_run(tmp_path / "zonation")
    drapes = zonation_drapes(run, "zon-r1")
    assert [drape["name"] for drape in drapes] == [
        "Soil, Vanta: proximity index", "Soil, Vanta: Cu/Zn P50", "Soil, Vanta: Zn/Pb P50"
    ]  # fmt: skip
    assert {drape["group"] for drape in drapes} == {"Geochemical zonation (zon-r1)"}
    assert not any(drape["visible_default"] for drape in drapes)
    # The index is coloured as the package draws it, each cell centre within a step of the
    # package's 257 colours; cells the run left unmapped are clear.
    (population,) = read_zonation_run(run).populations
    expected = color_ramps.colourize(
        np.flipud(population.index), zonation_sheets.index_scale(population)
    )
    drawn = _image(drapes[0])
    assert np.array_equal(drawn[..., 3], expected[..., 3])
    assert np.abs(drawn[..., :3].astype(int) - expected[..., :3]).max() <= 2
    assert (expected[..., 3] == 0).any()
    assert drapes[1]["legend"]["normalization"] == "log"
    # A log-scaled surface's values are cut in their log10, as it is coloured.
    assert drapes[1]["values"]["space"] == "log10" and "space" not in drapes[0]["values"]
    # Each surface reaches the page as the run's own grid, a value a cell, drawn from its values
    # between the cells' centres (the owner's decisions of 2 and 3 December 2026).
    assert drapes[0]["pixels"] == list(expected.shape[1::-1])
    assert drapes[0]["interpolation"] == "linear" and not drapes[0]["classes"]
    assert drapes[0]["image_kind"] == "surface" and "image" not in drapes[0]
    assert "Drawn between the cell centres" in drapes[0]["legend"]["note"]
    # Each is contoured on the page at the package's levels, in its palette's colours over a
    # dark edge, the highest heavier.
    index_levels = [level for level, _rule in zonation_sheets.index_levels(population)]
    contours = drapes[0]["value_drape"]["contours"]
    assert contours["levels"] == pytest.approx(sorted(index_levels))
    assert contours["colouring"] == "scale" and contours["halo"] == [32 / 255] * 3
    assert contours["heavier"] == [level == max(index_levels) for level in contours["levels"]]
    surface = read_zonation_run(run).mapped[0][1]
    assert drapes[1]["value_drape"]["contours"]["levels"] == pytest.approx(
        sorted(level for level, _rule in zonation_sheets.surface_levels(surface))
    )
    # The package's contours lie on the ground as outlines, hidden when the page opens, each
    # naming the surface the page draws them on.
    outlines = zonation_outlines(run, "zon-r1")
    assert [layer["name"] for layer in outlines] == [
        "Soil, Vanta: proximity index, contours",
        "Soil, Vanta: Cu/Zn P50, contours",
        "Soil, Vanta: Zn/Pb P50, contours",
    ]
    assert not any(layer["visible_default"] for layer in outlines)
    assert [layer["contours_of"] for layer in outlines] == [
        drape["value_drape"]["key"] for drape in drapes
    ]
    index = [line.key for line in zonation_sheets.index_contours(population)]
    assert [item["key"] for item in outlines[0]["classes"]] == list(dict.fromkeys(index))
    assert outlines[1]["classes"][0]["label"].endswith("(median of the mapped cells)")
    # The index's cells ride with the image, read back within half a step, unmapped cells blank.
    from mining_pipeline.products.scene_value_drape import drape_summary
    from mining_pipeline.products.scene_values import read_value_grid, value_summary

    values = read_value_grid(drapes[0]["values"])
    assert np.array_equal(np.isnan(values), np.isnan(np.flipud(population.index)))
    assert np.nanmax(np.abs(values - np.flipud(population.index))) <= drapes[0]["values"]["step"]
    facts = execute(_spec(tmp_path), tmp_path / "out", zonation_run=run)
    assert {
        "Soil, Vanta: proximity index, contours",
        "Soil, Vanta: Cu/Zn P50, contours",
    } <= set(facts["layers"]["overlays"])
    assert facts["runs"]["zonation"] == "zonation_run"
    assert "Soil, Vanta: proximity index" in facts["layers"]["drapes"]
    assert "Soil, Vanta: proximity index" in facts["layers"]["ground_images_with_values"]
    (image,) = (
        item for item in facts["layers"]["ground_images"]
        if item["name"] == "Soil, Vanta: proximity index"
    )  # fmt: skip
    assert image == {
        "group": "Geochemical zonation (zonation_run)",
        **{
            key: drapes[0][key]
            for key in ("name", "pixels", "cell_m", "image_kind", "interpolation", "classes")
        },
        "values": value_summary(drapes[0]["values"]),
        "drawn_from_values": drape_summary(drapes[0]),
        "cursor": "value",
    }
    # The values resolve far finer than the palette's table: a step is a small share of a colour.
    assert image["drawn_from_values"]["step_share_of_a_colour"] < 0.01


def test_the_view_lists_remote_sensing_by_run_with_class_legends(tmp_path):
    from mining_pipeline.engine.workflows.interpretation_scene import execute

    facts = execute(
        _spec(tmp_path),
        tmp_path / "out",
        satellite_run=_satellite_run(tmp_path / "satellite"),
        mineral_systems_run=_mineral_systems_run(tmp_path / "minerals"),
    )
    assert facts["runs"]["satellite"] == "satellite"
    # The run's three layers shown, its Sentinel-2 natural-colour image plain and shaded by the
    # terrain, two mineral-system maps.
    assert facts["layers"]["remote_sensing_drapes"] == 7
    page = tmp_path / "out" / facts["html"]
    browser = require_browser("listing the draped images by run")
    checks = (
        "const select=document.getElementById('drape');"
        "const groups=[...select.querySelectorAll('optgroup')].map(g=>[g.label,g.children.length]);"
        "const index=S.surfaces.findIndex(s=>s.legend&&s.legend.kind==='classes');"
        "select.value=String(index);select.dispatchEvent(new Event('change'));"
        "const swatches=document.querySelectorAll('#surface-legend .sw').length;"
        "const out=document.createElement('pre');out.id='listed';out.textContent=JSON.stringify("
        "{groups,swatches});document.body.append(out);"
    )
    result = browser_result(
        browser, tmp_path, before_first_draw(page.read_text(encoding="utf-8"), checks), "listed"
    )
    assert result == {
        "groups": [
            ["Base map", 1],
            ["Satellite (satellite)", 5],
            ["Mineral systems (minerals)", 2],
        ],
        "swatches": 2,
    }


def test_a_shell_is_drawn_as_the_closed_solid_its_model_resolves(tmp_path):
    import pyvista as pv
    from shapely.geometry import box

    from mining_pipeline.core.spatial.model_surfaces import read_surface
    from mining_pipeline.products.licence_scene import model_shells, name_scopes, open_shells
    from mining_pipeline.products.scene_solids import doi_solids

    scope = tmp_path / "block_GROUND_B01"
    scope.mkdir()
    grid = pv.ImageData(
        dimensions=(21, 21, 11), spacing=(20.0, 20.0, 20.0), origin=(WEST, SOUTH, 600.0)
    )
    mesh = grid.cast_to_unstructured_grid()
    centres = np.asarray(mesh.cell_centers().points)
    blob = np.exp(-(((centres - [WEST + 200, SOUTH + 200, 720.0]) / 80.0) ** 2).sum(axis=1))
    mesh.cell_data["susceptibility_si"] = 0.001 + 0.05 * blob
    # The data resolve the ground above 720 m only.
    mesh.cell_data["sensitivity_doi_index"] = np.where(centres[:, 2] > 720.0, 0.1, 0.6)
    model = scope / "block_GROUND_B01_Scalar_Susceptibility_Model_v01.vtu"
    mesh.save(model)
    shells = model_shells(
        scope,
        tmp_path / "shells",
        lambda e, n: np.full(np.shape(e), 800.0),
        EPSG,
        levels_si=(0.01, 0.02),
    )
    # A shell the view contoured itself names the model it came from.
    assert {shell["authoritative_vtu"]["path"] for shell in shells} == {str(model)}
    ground = lambda e, n: np.full(np.shape(e), 800.0)  # noqa: E731
    doi_solids(shells, ground, magnetic=0.2, ip=0.4)
    for shell in shells:
        points, faces = shell["doi_solid"]
        # A closed solid, not the shell's surface cut open: it ends where the resolved ground
        # ends, between the cells centred at 710 m and at 730 m.
        surface = pv.PolyData(points, np.column_stack((np.full(len(faces), 3), faces)).ravel())
        assert len(faces) and surface.n_open_edges == 0
        assert points[:, 2].min() > 705.0
        assert 0.0 < shell["inside_doi_fraction"] < 1.0
        assert shell["inside_doi_basis"] == "sensitivity_doi_index at most 0.2"
        # The run's shell is contoured from the same field without the DOI: it reaches below
        # the resolved ground the solid ends at. The view draws the solid alone, so the whole
        # it once contoured beside it is not made.
        whole_points, _ = read_surface(shell["path"])
        assert whole_points[:, 2].min() < points[:, 2].min()
        assert "display_shell" not in shell
    # Ground outside the footprint the run contoured within is left out of the solid and the
    # share alike: the solid stops at its edge (here through the blob's centre), and the share
    # of the symmetric blob inside the DOI stays what it was.
    edge = WEST + 200.0
    halves = [
        {key: value for key, value in shell.items() if key != "doi_solid"}
        | {"footprint_wkt": box(WEST, SOUTH, edge, SOUTH + 400).wkt}
        for shell in shells
    ]
    doi_solids(halves, ground, magnetic=0.2, ip=0.4)
    for whole, half in zip(shells, halves, strict=True):
        points, faces = half["doi_solid"]
        assert len(faces) and points[:, 0].max() < edge + 20.0
        assert half["inside_doi_fraction"] == pytest.approx(whole["inside_doi_fraction"], abs=0.1)
    # A level opens shown although its campaign keeps it from planning; only a level the view
    # declares not shown opens hidden.
    from mining_pipeline.engine.workflows.interpretation_scene import MagneticShell

    open_shells(
        shells,
        (
            MagneticShell(quantity="susceptibility", level_si=0.01),
            MagneticShell(quantity="susceptibility", level_si=0.02, shown=False),
        ),
    )
    opened = [shell for shell in shells if shell["visible_default"]]
    assert [(shell["level_kind"], shell["level"]) for shell in opened] == [("absolute", 0.01)]
    assert opened[0]["shown_despite_exclusion"] is True
    name_scopes(
        shells,
        [("Far", box(WEST + 5_000, SOUTH, WEST + 6_000, SOUTH + 1_000)),
         ("Near", box(WEST, SOUTH, WEST + 400, SOUTH + 400))],
    )  # fmt: skip
    assert {(shell["scope_area"], shell["scope_method"]) for shell in shells} == {
        ("Near", "ground magnetics")
    }


def test_a_joint_models_conductor_is_solid_where_the_resistivity_is_resolved(tmp_path):
    """A conductor shell is contoured from the model's conductivity in mS/m and judged against the
    resistivity's DOI index, not the chargeability's; its inversion is headed as conductors, opens
    with its shells hidden (context, not a deposit candidate: the owner's decision of 2 December
    2026) and its 90th-percentile shell leading its list, and is drawn on the resistivity
    palette, darker at its core."""

    import pyvista as pv
    from shapely.geometry import box

    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.licence_scene import name_scopes, open_shells
    from mining_pipeline.products.scene_compose import shell_colour
    from mining_pipeline.products.scene_solids import doi_solids

    grid = pv.ImageData(
        dimensions=(21, 21, 11), spacing=(20.0, 20.0, 20.0), origin=(WEST, SOUTH, 600.0)
    )
    mesh = grid.cast_to_unstructured_grid()
    centres = np.asarray(mesh.cell_centers().points)
    blob = np.exp(-(((centres - [WEST + 200, SOUTH + 200, 720.0]) / 80.0) ** 2).sum(axis=1))
    mesh.cell_data["conductivity_ms_m"] = 1.0 + 40.0 * blob
    # The resistivity is resolved above 720 m; the chargeability nowhere, so a conductor judged
    # against the chargeability's DOI would have no solid at all.
    mesh.cell_data["doi_dc_index"] = np.where(centres[:, 2] > 720.0, 0.1, 0.6)
    mesh.cell_data["doi_ip_index"] = np.full(len(centres), 0.9)
    model = tmp_path / "IP_3D_Chargeability_Model_v01.vtu"
    mesh.save(model)
    shells: list[dict] = [
        {
            "scope": "run-1: IP_3D_Conductors",
            "quantity": "conductivity",
            "quantity_field": "conductivity_ms_m",
            "authoritative_vtu": {"path": str(model)},
            "level": level,
            "percentile": percentile,
            "level_kind": "percentile",
            "display_cell_m": 20.0,
            "core_depth_m": 300.0,
            "centroid_easting_m": WEST + 200.0,
            "centroid_northing_m": SOUTH + 200.0,
        }
        for percentile, level in ((90.0, 12.0), (97.0, 25.0))
    ]
    ground = lambda e, n: np.full(np.shape(e), 800.0)  # noqa: E731
    doi_solids(shells, ground, magnetic=0.2, ip=0.4)
    for shell in shells:
        points, faces = shell["doi_solid"]
        assert len(faces) and points[:, 2].min() > 705.0
        assert shell["inside_doi_basis"] == "doi_dc_index at most 0.4"
    open_shells(shells)
    assert not any(shell["visible_default"] for shell in shells)
    assert all("context, not deposit candidates" in shell["hidden_at_opening"] for shell in shells)
    assert [shell["percentile"] for shell in shells if shell["leading"]] == [90.0]
    name_scopes(shells, [("Near", box(WEST, SOUTH, WEST + 400, SOUTH + 400))])
    assert {shell["scope_method"] for shell in shells} == {"3-D IP conductors"}
    # A conductor is coloured as the resistivity it is (1000 over 12 and 25 mS/m: 83 and 40
    # ohm m) on the resistivity scale, so the more conductive core is the darker.
    halo, core = (shell_colour("conductivity", shell["level"], "mS/m") for shell in shells)
    viridis = color_ramps.palette_of("conductivity_ms_m")
    assert viridis == color_ramps.palette_of("resistivity") == "resistivity"
    for colour, ohm_m in ((halo, 1000 / 12), (core, 1000 / 25)):
        assert colour == shell_colour("resistivity", ohm_m, "ohm m")
        assert colour == color_ramps.solid_colour(
            color_ramps.sample(viridis, color_ramps.shell_scale_position("resistivity", ohm_m))
        )
    assert color_ramps.oklch(core)[0] < color_ramps.oklch(halo)[0]
    assert halo != shell_colour("chargeability", 12.0, "mV/V")


def test_a_joint_models_resistors_are_headed_coloured_and_open_hidden(tmp_path):
    """A resistor shell is contoured from the model's resistivity in ohm m and judged against the
    resistivity's DOI index, not the chargeability's. Its inversion is headed as resistors and
    opens with its shells hidden, as the conductors do, while the chargeability beside it opens
    shown (the owner's decision of 2 December 2026: conductors and resistors are context, not
    deposit candidates); its 90th-percentile shell leads its list. It
    is drawn by its level on the resistivity scale, lighter at its core, as the conductors are
    drawn darker on the same scale, and the view's notes say so."""

    import pyvista as pv
    from shapely.geometry import box

    from mining_pipeline.engine.workflows.interpretation_scene import _notes
    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.licence_scene import name_scopes, open_shells
    from mining_pipeline.products.scene_compose import shell_colour
    from mining_pipeline.products.scene_solids import doi_solids

    grid = pv.ImageData(
        dimensions=(21, 21, 11), spacing=(20.0, 20.0, 20.0), origin=(WEST, SOUTH, 600.0)
    )
    mesh = grid.cast_to_unstructured_grid()
    centres = np.asarray(mesh.cell_centers().points)
    blob = np.exp(-(((centres - [WEST + 200, SOUTH + 200, 720.0]) / 80.0) ** 2).sum(axis=1))
    mesh.cell_data["resistivity_ohm_m"] = 100.0 + 4000.0 * blob
    # The resistivity is resolved above 720 m; the chargeability nowhere.
    mesh.cell_data["doi_dc_index"] = np.where(centres[:, 2] > 720.0, 0.1, 0.6)
    mesh.cell_data["doi_ip_index"] = np.full(len(centres), 0.9)
    model = tmp_path / "IP_3D_Chargeability_Model_v01.vtu"
    mesh.save(model)
    common = {
        "authoritative_vtu": {"path": str(model)},
        "display_cell_m": 20.0,
        "core_depth_m": 300.0,
        "centroid_easting_m": WEST + 200.0,
        "centroid_northing_m": SOUTH + 200.0,
    }
    # No quantity_field: the view finds the resistivity under the quantity's own field name.
    resistors: list[dict] = [
        {
            **common,
            "scope": "run-1: IP_3D_Resistors",
            "quantity": "resistivity",
            "level": level,
            "percentile": percentile,
            "level_kind": "percentile",
        }
        for percentile, level in ((90.0, 1200.0), (97.0, 2500.0))
    ]
    beside: list[dict] = [
        {
            **common,
            "scope": "run-1: IP_3D_Conductors",
            "quantity": "conductivity",
            "level": 12.0,
            "percentile": 90.0,
            "level_kind": "percentile",
        },
        {
            **common,
            "scope": "run-1: IP_3D",
            "quantity": "chargeability",
            "level": 20.0,
            "percentile": None,
            "level_kind": "absolute",
        },
    ]
    doi_solids(resistors, lambda e, n: np.full(np.shape(e), 800.0), magnetic=0.2, ip=0.4)
    for shell in resistors:
        points, faces = shell["doi_solid"]
        assert len(faces) and points[:, 2].min() > 705.0
        assert shell["inside_doi_basis"] == "doi_dc_index at most 0.4"
    shells = [*resistors, *beside]
    open_shells(shells)
    conductors, chargeability = beside
    assert not any(shell["visible_default"] for shell in [*resistors, conductors])
    assert chargeability["visible_default"]
    assert [shell["percentile"] for shell in resistors if shell["leading"]] == [90.0]
    assert all(shell["leading"] for shell in beside)
    name_scopes(shells, [("Near", box(WEST, SOUTH, WEST + 400, SOUTH + 400))])
    assert {shell["scope_method"] for shell in resistors} == {"3-D IP resistors"}

    halo, core = (shell_colour("resistivity", shell["level"], "ohm m") for shell in resistors)
    viridis = color_ramps.palette_of("resistivity_ohm_m")
    assert viridis == color_ramps.palette_of("resistivity")
    assert halo == color_ramps.solid_colour(
        color_ramps.sample(viridis, color_ramps.shell_scale_position("resistivity", 1200.0))
    )
    # Up viridis toward its yellow end: the more resistive core is the lighter and the yellower,
    # and neither takes the conductor's or the chargeability shell's colour beside it.
    assert color_ramps.oklch(core)[0] > color_ramps.oklch(halo)[0] and core[0] > halo[0]
    others = {shell_colour(shell["quantity"], shell["level"], None) for shell in beside}
    assert not {halo, core} & others

    notes = " ".join(_notes(Path("ground.tif"), historical=False, remote=False, zonation=False))
    assert "its resistors, the resistivity in ohm m" in notes
    assert (
        "Conductors and resistors are context, not deposit candidates, so they are hidden when "
        "the page opens and shown by their tick." in notes
    )
    assert "hidden until turned on" not in notes


def test_the_view_opens_one_level_of_each_quantity_of_each_inversion():
    """The opening view of the owner's decision of 3 December 2026 (every level before, from 27
    November 2026): each quantity of each inversion at one level, its leading one (its first
    fixed level, else its 90th percentile), drawn solid, shown although its campaign or fit is
    diagnostic only; its other levels open hidden, one choice away, and the conductors and
    resistors, which are context, hidden. A magnetic model lists only its declared levels
    (susceptibility at 0.01 and 0.05 SI, magnetisation amplitude at 0.01 SI), and a model with
    no shell at a declared level says so."""

    from mining_pipeline.core.datasets.scientific_scene import ScientificScene
    from mining_pipeline.engine.workflows.interpretation_scene import SceneSpec
    from mining_pipeline.products.licence_scene import (
        CONTEXT_HIDDEN_BASIS,
        ONE_LEVEL_BASIS,
        magnetic_levels,
        open_shells,
    )

    levels = SceneSpec.model_fields["magnetic_shells"].default

    def shell(scope, quantity, level_kind, percentile=None, rank=0, level=None, **extra):
        return {
            "name": f"{scope} {quantity} {level_kind} {percentile} {rank} {level}",
            "scope": scope,
            "quantity": quantity,
            "level_kind": level_kind,
            "percentile": percentile,
            "rank": rank,
            "level": level,
            "scope_area": "North",
            **extra,
        }

    diagnostic = {"planning_excluded": True, "exclusion_reason": "diagnostic only"}
    mag = "mag-r1: block_GROUND_A"
    magnetic = [
        shell(mag, "mvi_amplitude", "percentile", 90.0, level=0.004, **diagnostic),
        shell(mag, "mvi_amplitude", "absolute", rank=0, level=0.01, **diagnostic),
        shell(mag, "mvi_amplitude", "absolute", rank=1, level=0.02, **diagnostic),
        shell(mag, "susceptibility", "percentile", 97.0, level=0.03, **diagnostic),
        shell(mag, "susceptibility", "percentile", 90.0, level=0.008, **diagnostic),
        shell(mag, "susceptibility", "absolute", rank=0, level=0.01, **diagnostic),
        shell(mag, "susceptibility", "absolute", rank=1, level=0.02, **diagnostic),
        shell(mag, "susceptibility", "absolute", rank=2, level=0.05, **diagnostic),
    ]
    ip = [
        shell("ip-r1: IP_3D", "chargeability", "percentile", 90.0, level=12.0),
        shell("ip-r1: IP_3D", "chargeability", "percentile", 97.0, level=18.0),
        shell("ip-r1: IP_3D", "chargeability", "absolute", level=15.0),
        *(shell("ip-r1: IP_3D_Conductors", "conductivity", "percentile", p) for p in (90, 97)),
        *(shell("ip-r1: IP_3D_Resistors", "resistivity", "percentile", p) for p in (90, 97)),
        shell("ip-r1: IP_3D_Classes", "chargeable_conductive", "absolute", level=1.0),
        shell("ip-r1: IP_3D_Classes", "chargeable_resistive", "absolute", level=1.0),
    ]
    # A smooth model in weakly magnetic ground: no shell reaches 0.01 SI.
    weak = "mag-r2: block_GROUND_B"
    smooth = [shell(weak, "susceptibility", "absolute", rank=0, level=0.05)]
    modelled = {
        mag: {"quantities": {"susceptibility", "mvi_amplitude"}, "run_id": "mag-r1"},
        weak: {"quantities": {"susceptibility"}, "run_id": "mag-r2", "scope_area": "South"},
    }
    shells, absent = magnetic_levels([*magnetic, *ip, *smooth], levels, modelled)
    open_shells(shells, levels)

    def described(selected):
        return [(s["scope"], s["quantity"], s["level_kind"], s["percentile"], s["level"]) for s in selected]  # fmt: skip

    # Of the magnetic shells only the declared levels are listed; nothing else is dropped.
    assert described(s for s in shells if s["scope"].startswith("mag")) == [
        (mag, "mvi_amplitude", "absolute", None, 0.01),
        (mag, "susceptibility", "absolute", None, 0.01),
        (mag, "susceptibility", "absolute", None, 0.05),
        (weak, "susceptibility", "absolute", None, 0.05),
    ]
    assert len(shells) == 4 + len(ip)
    # Each quantity of each inversion opens at its leading level alone, the conductors and
    # resistors not at all (context, the owner's decision of 2 December 2026).
    assert all(level.shown for level in levels) and len(levels) == 3
    context = {"conductivity", "resistivity"}
    assert described(s for s in shells if s["leading"]) == [
        (mag, "mvi_amplitude", "absolute", None, 0.01),
        (mag, "susceptibility", "absolute", None, 0.01),
        ("ip-r1: IP_3D", "chargeability", "absolute", None, 15.0),
        ("ip-r1: IP_3D_Conductors", "conductivity", "percentile", 90, None),
        ("ip-r1: IP_3D_Resistors", "resistivity", "percentile", 90, None),
        ("ip-r1: IP_3D_Classes", "chargeable_conductive", "absolute", None, 1.0),
        ("ip-r1: IP_3D_Classes", "chargeable_resistive", "absolute", None, 1.0),
        (weak, "susceptibility", "absolute", None, 0.05),
    ]
    opened = [s for s in shells if s["visible_default"]]
    assert opened == [s for s in shells if s["leading"] and s["quantity"] not in context]
    assert all(s.get("shown_despite_exclusion") for s in opened)
    # The other levels wait one choice away, saying why; the context says its own reason.
    assert described(s for s in shells if s.get("hidden_at_opening") == ONE_LEVEL_BASIS) == [
        (mag, "susceptibility", "absolute", None, 0.05),
        ("ip-r1: IP_3D", "chargeability", "percentile", 90.0, 12.0),
        ("ip-r1: IP_3D", "chargeability", "percentile", 97.0, 18.0),
    ]
    assert all(
        s["hidden_at_opening"] == CONTEXT_HIDDEN_BASIS for s in shells if s["quantity"] in context
    )
    assert not any(s.get("shown_despite_exclusion") for s in shells if not s["visible_default"])
    # The weak model shows nothing at 0.01 SI and its list says so, under its area.
    assert absent == [
        {
            "scope": weak,
            "run_id": "mag-r2",
            "scope_area": "North",
            "quantity": "susceptibility",
            "level": 0.01,
            "unit": "SI",
        }
    ]
    # The diagnostic magnetic model keeps its qualification and its opening shell stays shown.
    assert sum(s["visible_default"] for s in shells if s["scope"] == mag) == 2
    kept = [s for s in shells if s["scope"] == mag]
    scene = ScientificScene.from_portable(
        {"epsg": EPSG, "origin": [WEST, SOUTH, 0.0], "bodies": kept}
    ).payload
    assert all(body["planning_excluded"] for body in scene["bodies"])
    assert [body["visible_default"] for body in scene["bodies"]] == [
        s["visible_default"] for s in kept
    ]


def _magnetics_run(folder: Path, scopes: list[str], coverage: dict[str, Any]) -> Path:
    """A magnetics run that inverted ``scopes``, each holding a susceptibility model, its
    campaign data covering the survey blocks ``coverage`` gives (block id to outline)."""

    import geopandas as gpd

    for scope in scopes:
        (folder / "inversion" / scope).mkdir(parents=True)
        (folder / "inversion" / scope / f"{scope}_Scalar_Susceptibility_Model_v01.vtu").touch()
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"block_id": list(coverage)}, geometry=list(coverage.values()), crs=EPSG
    ).to_file(folder / "XV1_Phase11_Magnetic_Campaign_Data_v01.gpkg", layer="survey_coverage")
    return folder


def test_an_area_runs_one_scope_is_headed_by_the_area_its_survey_covers(tmp_path):
    """An area's magnetic run names its one inversion scope after the area (block_GROUND_Sant),
    its campaign data the survey block it read (GROUND-B01), so no block matches; the scope takes
    the run's whole survey coverage and is headed by the area it lies in, which a model with no
    shell at any declared level, and so no shell to place it, needs. A scope named after its
    block takes that block's coverage alone, and a run of several scopes falls back to none."""

    from shapely.geometry import box

    from mining_pipeline.products.licence_scene import magnetic_models

    sant, zuun = box(WEST, SOUTH, WEST + 1000, SOUTH + 1000), box(WEST + 3000, SOUTH, WEST + 4000, SOUTH + 1000)  # fmt: skip
    areas = [("Sant", sant), ("Zuun", zuun)]
    inside = {"GROUND-B01": box(WEST + 100, SOUTH + 100, WEST + 900, SOUTH + 900)}
    one = _magnetics_run(tmp_path / "sant", ["block_GROUND_Sant"], inside)
    assert magnetic_models(one, "mag-sant", areas) == {
        "mag-sant: block_GROUND_Sant": {
            "quantities": {"susceptibility"},
            "run_id": "mag-sant",
            "scope_method": "ground magnetics",
            "scope_area": "Sant",
        }
    }
    # The block the scope is named after comes first, wherever the others lie.
    blocks = {"MAG-B01": box(WEST + 3100, SOUTH + 100, WEST + 3900, SOUTH + 900), **inside}
    named = _magnetics_run(tmp_path / "named", ["block_MAG_B01"], blocks)
    assert (
        magnetic_models(named, "mag-b01", areas)["mag-b01: block_MAG_B01"]["scope_area"] == "Zuun"
    )
    # A licence-wide run's coverage is no one scope's, so a scope no block matches has no area.
    several = _magnetics_run(tmp_path / "wide", ["block_North", "block_South"], blocks)
    assert [
        model.get("scope_area") for model in magnetic_models(several, "mag-wide", areas).values()
    ] == [None, None]


def test_an_area_runs_shells_keep_to_the_ground_its_run_judged_its_model_over(tmp_path):
    """An area's run fits every reading within the area's margin but judges its model over the
    area alone, where the survey covers it, and marks those cells in_core; the shells the view
    contours again from its models keep to that ground and say so, so a block running east out
    of the area is cut at the area's edge rather than drawn across the run's whole survey. A run
    that records the ground its products are drawn within is held to that."""

    import geopandas as gpd
    import pyvista as pv
    from shapely import contains_xy, wkt
    from shapely.geometry import box

    from mining_pipeline.products import licence_scene
    from tests.helpers.coincidence import CELL, SHAPE, magnetic_run

    top = 600.0 + SHAPE[2] * CELL
    run = magnetic_run(tmp_path / "area", (WEST, SOUTH, 600.0), ((2, 13), (6, 9), (6, 9)))
    scope = run / "inversion" / "block_GROUND_B01"
    path = scope / "block_GROUND_B01_Scalar_Susceptibility_Model_v01.vtu"
    model = pv.read(path)
    centres = np.asarray(model.cell_centers().points, float)
    area = box(WEST, SOUTH, WEST + 8 * CELL, SOUTH + SHAPE[1] * CELL)
    model.cell_data["in_core"] = contains_xy(area, centres[:, 0], centres[:, 1]).astype(float)
    model.save(path)
    record_path = scope / "block_GROUND_B01_Inversion_Metadata_v01.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    record["inversion_area"] = {"name": "West", "margin_m": 500.0}
    record_path.write_text(json.dumps(record), encoding="utf-8")
    survey = box(WEST, SOUTH, WEST + SHAPE[0] * CELL, SOUTH + SHAPE[1] * CELL)
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"block_id": ["GROUND-B02"]}, geometry=[survey], crs=EPSG
    ).to_file(run / "XV1_Phase11_Magnetic_Campaign_Data_v01.gpkg", layer="survey_coverage")

    def ground(eastings, northings):
        return np.full(np.shape(eastings), top)

    shells = licence_scene.model_shells(scope, tmp_path / "shells", ground, EPSG, levels_si=(0.01,))
    (shell,) = [item for item in shells if item["level"] == pytest.approx(0.01)]
    assert wkt.loads(shell["footprint_wkt"]).symmetric_difference(area).area < 1.0
    manifest = json.loads(
        (
            tmp_path / "shells" / "block_GROUND_B01" / "block_GROUND_B01_Inversion_Bodies_v01.json"
        ).read_text(encoding="utf-8")
    )
    assert manifest["footprint_basis"] == licence_scene.CORE_FOOTPRINT
    # The shell closes at the face of the last cell inside the area, on the area's edge: the
    # level is crossed between that face and the next, blanked, cell's centre, here within a
    # metre of the face.
    eastmost = float(np.asarray(pv.read(shell["path"]).points)[:, 0].max())
    assert WEST + 8 * CELL <= eastmost <= WEST + 8 * CELL + 1.0

    recorded = box(WEST, SOUTH, WEST + 5 * CELL, SOUTH + SHAPE[1] * CELL)
    record |= {"footprint_wkt": recorded.wkt, "footprint_basis": "the declared inversion area"}
    record_path.write_text(json.dumps(record), encoding="utf-8")
    shells = licence_scene.model_shells(scope, tmp_path / "again", ground, EPSG, levels_si=(0.01,))
    (shell,) = [item for item in shells if item["level"] == pytest.approx(0.01)]
    assert wkt.loads(shell["footprint_wkt"]).equals(recorded)


NOTES_ONLY_CHECKS = r"""
(() => {
 const result={};
 try{
  result.groups=[...document.querySelectorAll('#layers-magnetics details.area-group')].map(d=>({title:d.querySelector(':scope>summary').textContent.trim(),
   tick:!!d.querySelector(':scope>summary>input'),layers:d.querySelectorAll(LAYER_TICKS).length,
   levels:[...d.querySelectorAll('details.level-group')].map(level=>[level.querySelector(':scope>summary').textContent,!!level.querySelector(':scope>summary>input'),[...level.querySelectorAll('.grpnote')].map(n=>n.textContent)])}));
  // No tick in the tree switches nothing.
  result.dead=[...document.querySelectorAll('#hud details.layer-group')].filter(d=>d.querySelector(':scope>summary>input')&&!d.querySelector(LAYER_TICKS)).map(d=>d.id);
  // The area's tick still switches its shell.
  const north=document.querySelector('#layers-magnetics details.area-group>summary>input');
  north.click();result.hidden=!visible[1];north.click();result.shownAgain=visible[1];
 }catch(error){result.error=String(error&&error.stack||error);}
 const out=document.createElement('pre');out.id='notes-result';out.textContent=JSON.stringify(result);document.body.append(out);
})();
"""


def test_an_area_group_of_notes_alone_has_no_tick_that_switches_nothing(tmp_path):
    """A magnetic model with no shell at any declared level is listed by its notes alone, each
    under its level, naming the model; a group holding only such notes has no tick, while a group
    with a shell keeps one that works."""

    from mining_pipeline.products.scene_browser import render_scene_html
    from tests.helpers.scenes import _scene

    browser = require_browser("an area group without layers")
    scene = _scene()
    scene["focus_areas"] = [{"name": "North", "bounds": [-100, 0, 100, 100], "elevation_m": 0}]
    magnetic = {**scene["bodies"][0], "name": "block_A susceptibility 0.05 SI", "quantity": "susceptibility", "level_kind": "absolute", "level": 0.05, "unit": "SI", "scope": "mag-r1: block_A", "scope_area": "North", "scope_method": "ground magnetics"}  # fmt: skip
    scene["bodies"].append(magnetic)
    note = {"quantity": "susceptibility", "level": 0.01, "unit": "SI"}
    scene["absent_shells"] = [
        {
            "scope": "mag-r1: block_A",
            "run_id": "mag-r1",
            "scope_area": "North",
            "scope_method": "ground magnetics",
            **note,
        },  # fmt: skip
        {"scope": "mag-r2: block_B", "run_id": "mag-r2", "scope_method": "magnetics", **note},
    ]
    page = before_first_draw(render_scene_html(scene), NOTES_ONLY_CHECKS)
    result = browser_result(browser, tmp_path, page, "notes-result", budget_ms=4000)
    assert "error" not in result, result["error"]
    absent = "Magnetic susceptibility ≥ 0.01 SI (fixed cutoff)"
    assert result["groups"] == [
        {"title": "North", "tick": True, "layers": 1, "levels": [
            ["Magnetic susceptibility ≥ 0.05 SI (fixed cutoff)", True, []],
            [absent, False, ["ground magnetics: no shell at this level"]],
        ]},
        {"title": "Licence-wide", "tick": False, "layers": 0, "levels": [
            [absent, False, ["magnetics: no shell at this level"]],
        ]},
    ]  # fmt: skip
    assert result["dead"] == []
    assert (result["hidden"], result["shownAgain"]) == (True, True)


def test_the_view_opens_on_the_hillshade_else_the_licences_geology_map():
    """One ground image shows at a time, the ground drawn at 30 % opacity over the shells and
    sections beneath it so they show: the natural colour shaded by the terrain opens; without it
    the terrain hillshade; without that the licence's own geological map (declared for no area);
    every other image, the plain natural colour and hillshade among them, opens hidden."""

    from mining_pipeline.products.licence_scene import GROUND_OPACITY_OVER_SOLIDS, open_drape

    shaded = {
        "name": "Sentinel-2 natural colour shaded by the terrain, 2026-10-04",
        "role": "optical_context",
        "shaded_by_terrain": True,
    }
    natural = {"name": "Sentinel-2 natural colour, 2026-10-04", "role": "optical_context"}
    hillshade = {"name": "Terrain hillshade (sun 315/45)", "role": "terrain_context"}
    area_map = {"name": "Geology: Area map", "group": "Geology", "area": "North"}
    licence_map = {"name": "Geology: Licence map", "group": "Geology"}
    second_map = {"name": "Geology: Second map", "group": "Geology"}
    field = {"name": "Reduced to the pole (nT) · walking survey · mag-r1", "role": "observation"}
    satellite = {"name": "S2: ferric index", "group": "Satellite (s2)", "visible_default": False}
    drapes = [hillshade, area_map, licence_map, second_map, field, satellite, shaded, natural]
    open_drape(drapes)
    assert [drape["name"] for drape in drapes if drape["visible_default"]] == [
        "Sentinel-2 natural colour shaded by the terrain, 2026-10-04"
    ]
    assert GROUND_OPACITY_OVER_SOLIDS == 0.3
    drapes = [hillshade, area_map, licence_map, second_map, field, satellite, natural]
    open_drape(drapes)
    assert [drape["name"] for drape in drapes if drape["visible_default"]] == [
        "Terrain hillshade (sun 315/45)"
    ]
    without = [dict(area_map), dict(licence_map), dict(field)]
    open_drape(without)
    assert [drape["name"] for drape in without if drape["visible_default"]] == [
        "Geology: Licence map"
    ]


@pytest.mark.parametrize(
    ("quantity", "field", "scope_name", "unit", "factor"),
    [
        ("conductivity", "conductivity_ms_m", "IP_3D_Conductors", "mS/m", 1.0),
        # Ten times the conductor case in ohm m: the held cluster sits at the 100,000 ohm m
        # ceiling, the lone unheld cell at 30,000 ohm m.
        ("resistivity", "resistivity_ohm_m", "IP_3D_Resistors", "ohm m", 10.0),
    ],
)
def test_the_view_contours_a_resistivity_shell_on_the_scale_and_cells_its_run_recorded(
    tmp_path, quantity, field, scope_name, unit, factor
):
    """A conductor or resistor shell records the scale its run contoured on and the model field
    marking the cells the inversion held at a bound it was given. The view contours the model
    again by that record, so its solid leaves the held cells out, puts the quantity on its
    logarithm and agrees with the run's shell. A shell recorded before the record existed is
    contoured as it was: on the linear scale, nothing left out."""

    import pyvista as pv

    from mining_pipeline.core.magnetics import bodies
    from mining_pipeline.core.spatial.model_surfaces import read_surface
    from mining_pipeline.products.scene_solids import doi_solids

    scope = tmp_path / "IP_3D"
    scope.mkdir()
    grid = pv.ImageData(
        dimensions=(31, 31, 16), spacing=(20.0, 20.0, 20.0), origin=(WEST, SOUTH, 500.0)
    )
    mesh = grid.cast_to_unstructured_grid()
    centres = np.asarray(mesh.cell_centers().points)
    # For a conductor, 1 mS/m around a broad 20 mS/m conductor; in one corner a 3 x 3 x 3
    # cluster the fit held at the 0.1 ohm m floor (10,000 mS/m), in another one 3,000 mS/m cell
    # it did not hold.
    radius = np.sqrt(
        (((centres - [WEST + 300, SOUTH + 300, 700.0]) / [150.0, 150.0, 100.0]) ** 2).sum(axis=1)
    )
    values = factor * (1.0 + 19.0 * np.exp(-(radius**2)))
    cluster = np.array([WEST + 510.0, SOUTH + 90.0, 710.0])
    lone = np.array([WEST + 90.0, SOUTH + 510.0, 710.0])
    held = (np.abs(centres - cluster) <= 20.2).all(axis=1)
    values[held] = factor * 1.0e4
    values[np.argmin(np.linalg.norm(centres - lone, axis=1))] = factor * 3.0e3
    mesh.cell_data[field] = values
    mesh.cell_data["resistivity_at_bound"] = held.astype(float)
    mesh.cell_data["doi_dc_index"] = np.full(len(centres), 0.1)
    mesh.save(scope / "IP_3D_Chargeability_Model_v01.vtu")
    ground = lambda e, n: np.full(np.shape(e), 800.0)  # noqa: E731
    bodies.write_scope_bodies(
        centres=centres,
        widths=np.full_like(centres, 20.0),
        quantities={quantity: values},
        output_dir=scope,
        scope=scope_name,
        cell=20.0,
        epsg=EPSG,
        terrain_of=ground,
        level_unit=unit,
        contour_scale={quantity: "log10"},
        held_at_bound={quantity: ("resistivity_at_bound", held)},
    )
    shells = bodies.load_bodies(tmp_path)
    assert shells and {shell["quantity_field"] for shell in shells} == {field}
    assert {shell["unit"] for shell in shells} == {unit}
    assert all(shell["level"] < factor * 1.0e3 for shell in shells)
    legacy = [
        {k: v for k, v in shell.items() if k not in {"contour_scale", "held_at_bound_field"}}
        for shell in shells
    ]
    doi_solids([*shells, *legacy], ground, magnetic=0.2, ip=0.4)

    def nearest(points, point) -> float:
        return float(np.linalg.norm(points - point, axis=1).min())

    # Every cell is inside the depth of investigation here, so each solid is its whole shell.
    for shell in shells:
        run_points, _ = read_surface(shell["path"])
        points, faces = shell["doi_solid"]
        assert len(faces)
        assert np.allclose(points.min(axis=0), run_points.min(axis=0), atol=20.0)
        assert np.allclose(points.max(axis=0), run_points.max(axis=0), atol=20.0)
        assert nearest(points, cluster) > 100.0 and nearest(points, lone) > 100.0
    for shell in legacy:
        points, _ = shell["doi_solid"]
        assert nearest(points, cluster) < 100.0 and nearest(points, lone) < 100.0


def test_the_view_opens_on_its_focus_area_and_lists_its_layers_by_kind(tmp_path):
    from mining_pipeline.core.datasets.scene_transport import SceneDocument
    from mining_pipeline.engine.workflows.interpretation_scene import execute

    spec = _spec(tmp_path)
    declared = json.loads(spec.read_text(encoding="utf-8"))
    declared["focus_area"] = "Nowhere"
    spec.write_text(json.dumps(declared), encoding="utf-8")
    with pytest.raises(ValueError, match="focus_area 'Nowhere'"):
        execute(spec, tmp_path / "refused")
    declared["focus_area"] = "Block"
    declared["translations"] = {"mn": {"Block": "Талбай"}}
    spec.write_text(json.dumps(declared), encoding="utf-8")
    facts = execute(spec, tmp_path / "out", pxrf_run=_pxrf_run(tmp_path / "pxrf"))
    text = (tmp_path / "out" / facts["html"]).read_text(encoding="utf-8")
    document = SceneDocument(text)
    scene = json.loads(document.scene_json)
    assert [area["name"] for area in scene["focus_areas"]] == ["Test licence", "Block"]
    block = scene["focus_areas"][1]
    assert block["bounds"] == [WEST + 100, SOUTH + 100, WEST + 900, SOUTH + 900]
    # The page opens centred on the area, framed to it rather than to the whole view.
    assert scene["origin"][:2] == [WEST + 500, SOUTH + 500]
    assert scene["view_span_m"] == pytest.approx(800 * 1.4)
    assert scene["translations"] == {"mn": {"Block": "Талбай"}}
    assert [surface["category"] for surface in scene["surfaces"]] == ["base"]
    assert {record["category"] for record in scene["textured"]} == {"geochemistry"}
    assert [overlay["category"] for overlay in scene["overlays"]] == ["context"]


def test_the_view_takes_every_joint_3d_ip_model_it_is_given(tmp_path, monkeypatch):
    """A licence with several areas of parallel lines has a joint 3-D IP model per area
    (Nudengiin Khar: Nogoon Tolgoi, Tsagaan Del, Ulaan Del); the view draws them all."""

    from mining_pipeline.engine.workflows import interpretation_scene
    from mining_pipeline.engine.workflows.adapters import interpretation_scene as adapter

    assert "ip_volume_runs" in adapter.OPERATION.input_keys
    assert "ip_volume_runs" in adapter.OPERATION.run_folder_inputs
    volumes = [tmp_path / name for name in ("nogoon-tolgoi", "tsagaan-del", "ulaan-del")]
    seen = {}

    def execute(spec, output, **inputs):
        seen.update(inputs)
        return {}

    monkeypatch.setattr(interpretation_scene, "execute", execute)
    operation = SimpleNamespace(
        source_spec=tmp_path / "scene.json",
        invocation=SimpleNamespace(parameters={}),
        operation=SimpleNamespace(id="interpretation.scene"),
        path=lambda key, optional=False: None,
        paths=lambda key: volumes if key == "ip_volume_runs" else [],
    )
    adapter._run(operation, SimpleNamespace(run_id="scene-r1"), tmp_path / "out")  # ty: ignore[invalid-argument-type]

    assert seen["ip_volume_runs"] == volumes


def test_each_kind_of_layer_is_placed_in_the_area_that_holds_it():
    from shapely.geometry import LineString, MultiPoint, Point, box

    from mining_pipeline.products.licence_scene import layer_area

    areas = [("West", box(0, 0, 100, 100)), ("East", box(100, 0, 200, 100))]
    # An IP line's declared area is taken when it is one of the view's, whatever its case;
    # otherwise the line goes with the area its trace runs furthest through.
    assert layer_area(areas, declared="east", trace=LineString([(10, 50), (90, 50)])) == "East"
    assert (
        layer_area(areas, declared="Elsewhere", trace=LineString([(40, 50), (180, 50)])) == "East"
    )
    assert layer_area(areas, trace=LineString([(300, 50), (400, 50)])) is None
    # A hole by its collar and a trench by its first point.
    assert layer_area(areas, start=Point(150, 20)) == "East"
    assert layer_area(areas, start=Point(250, 20)) is None
    # A population or a draped image only where one area holds all of it.
    assert layer_area(areas, within=MultiPoint([(10, 10), (90, 90)])) == "West"
    assert layer_area(areas, within=MultiPoint([(10, 10), (190, 90)])) is None
    assert layer_area(areas, within=box(120, 10, 180, 90)) == "East"
    assert layer_area(areas, within=None) is None
    # Outlines ask with nothing and are licence-wide; overlapping areas give a layer to the
    # first declared.
    assert layer_area(areas) is None
    overlapping = [("A", box(0, 0, 100, 100)), ("B", box(50, 0, 150, 100))]
    assert layer_area(overlapping, start=Point(75, 50)) == "A"


def _area_view(
    tmp_path: Path,
    *,
    areas: bool,
    translations: dict | None = None,
    more_magnetics: tuple[Path, ...] = (),
    collar_only: bool = False,
    **runs,
) -> tuple[dict, Path]:
    """A licence view of every kind of layer, split by ``areas`` into a North and a South area:
    a magnetic model and an IP line in the south, a second line declared for the south though
    it runs in the north, the pXRF samples, historical holes and two trenches in the north, a
    trench in the south and one in neither, and a geological map declared for the south.
    ``translations`` replace the view's, ``more_magnetics`` are magnetic runs drawn beside its
    own, ``collar_only`` adds a historical hole located with no recorded depth and ``runs``
    are further sealed runs drawn with it."""

    import geopandas as gpd
    from shapely.geometry import box

    from mining_pipeline.engine.workflows.interpretation_scene import execute
    from tests.test_ip_package import E0, N0, _ip_run, _polygon
    from tests.test_ip_package import EPSG as IP_EPSG
    from tests.test_ip_package import _terrain as ip_terrain
    from tests.test_scene_omf import _drill_specification, _magnetics_run
    from tests.test_scene_omf import _pxrf_run as omf_pxrf_run

    root = tmp_path / ("areas" if areas else "flat")
    root.mkdir()
    ip_terrain(root / "terrain.tif")
    _polygon(root / "licence.gpkg", (E0 - 200, N0 - 300, E0 + 700, N0 + 500))
    _polygon(root / "north.gpkg", (E0 - 200, N0 + 100, E0 + 700, N0 + 500))
    _polygon(root / "south.gpkg", (E0 - 200, N0 - 300, E0 + 700, N0 + 100))
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"unit_code": ["U01"]}, geometry=[box(E0, N0 - 250, E0 + 300, N0)], crs=f"EPSG:{IP_EPSG}"
    ).to_file(root / "south_map.gpkg", layer="geology", driver="GPKG")
    south = _ip_run(root, "L2", northing=N0 + 300)
    support = south / "TEST_Area_Phase11_IP_Line_Support_v01.json"
    record = json.loads(support.read_text(encoding="utf-8"))
    record["lines"][0]["area"] = "south"
    support.write_text(json.dumps(record), encoding="utf-8")
    pd.DataFrame(
        {
            "Нэр": ["K-9", "K-20"],
            "Эхлэл_E": [E0 + 600.0, E0 + 720.0],
            "Эхлэл_N": [N0 - 200.0, N0 - 280.0],
            "Төгсгөл_E": [E0 + 650.0, E0 + 740.0],
            "Төгсгөл_N": [N0 - 200.0, N0 - 280.0],
        }
    ).to_csv(root / "endpoints.csv", index=False, encoding="utf-8-sig")
    declared = {
        "project": "Area licence", "epsg": IP_EPSG, "terrain": "terrain.tif",
        "boundary": "licence.gpkg", "elements": ["Cu"], "margin_m": 50.0, "terrain_cells": 32,
                "standard_exceptions": {"margin_m": "a small test licence", "terrain_cells": "a small test terrain",
                                        "elements": "the test samples hold Cu alone"},
        "geology": [
            {"title": "South map", "path": "south_map.gpkg", "layer": "geology",
             "unit": "unit_code", **({"area": "South"} if areas else {})}
        ],
        "translations": translations or {"mn": {"North": "Хойд"}},
    }  # fmt: skip
    if areas:
        declared["areas"] = [
            {"name": "North", "path": "north.gpkg"},
            {"name": "South", "path": "south.gpkg"},
        ]
        declared["focus_area"] = "South"
    spec = root / "scene.json"
    spec.write_text(json.dumps(declared), encoding="utf-8")
    drill = _drill_specification(root / "drill")
    if collar_only:
        table = root / "drill" / "inputs" / "map_positions.csv"
        extra = {"hole_id": "DH-3694-5", "easting": E0 + 170.0, "northing": N0 + 220.0}
        pd.concat([pd.read_csv(table), pd.DataFrame([extra])]).to_csv(table, index=False)
    facts = execute(
        spec,
        root / "out",
        magnetics_runs=[_magnetics_run(root / "mag"), *more_magnetics],
        ip_runs=[_ip_run(root, "L1"), south],
        pxrf_run=omf_pxrf_run(root / "pxrf"),
        drill_specs=[drill],
        trenches=root / "endpoints.csv",
        **runs,
    )
    return facts, root / "out"


def test_the_view_places_every_layer_in_its_area_and_files_it_once(tmp_path):
    import warnings

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload

    facts, out = _area_view(tmp_path, areas=True)
    page = read_scene_payload(out / facts["html"])
    # The inversion goes with the area nearest its shells; a section with its line's declared
    # area, else the area its trace runs through; the samples and holes in the area holding
    # them all; the outlines and the hillshade licence-wide; the map with its declared area.
    assert {body["scope_area"] for body in page["bodies"]} == {"South"}
    sections = {
        record["name"]: record.get("area")
        for record in page["textured"]
        if record["group"].startswith("IP sections")
    }
    assert sections == {
        "L1 chargeability": "South",
        "L1 resistivity": "South",
        "L2 chargeability": "South",
        "L2 resistivity": "South",
    }
    assert {
        record.get("area")
        for record in page["textured"]
        if record["group"].startswith("Surface samples")
    } == {"North"}
    assert page["drillholes"] and {hole["area"] for hole in page["drillholes"]} == {"North"}
    # Each layer names the part of the tree it belongs in: the magnetic model's shells and the
    # declared levels it has no shell at under Magnetics, the 2.5-D sections under IP.
    assert {body["category"] for body in page["bodies"]} == {"magnetics"}
    assert {item.get("category") for item in page["absent_shells"]} <= {"magnetics"}
    assert {
        record["category"]
        for record in page["textured"]
        if record["group"].startswith("IP sections")
    } == {"ip"}
    drawn = json.loads((out / "Scene_Drill_Logs.json").read_text(encoding="utf-8"))
    assert {hole["area"] for hole in drawn["holes"]} == {"North"}
    assert [surface.get("area") for surface in page["surfaces"]] == [None, "South"]
    # Each historical trench is a channel listed under the area holding its first point,
    # licence-wide where none does; the facts and the OMF file hold their centre-lines.
    trenches = {
        record["trench"]["id"]: record.get("area")
        for record in page["textured"]
        if record.get("trench", {}).get("historical")
    }
    assert trenches == {"K-1": "North", "K-9": "South", "K-20": None}
    assert {record["category"] for record in page["textured"] if "trench" in record} == {"drilling"}
    assert [overlay.get("area") for overlay in page["overlays"][:2]] == [None, None]
    assert facts["layers"]["overlays"] == ["Sub-areas", "IP lines"]
    assert set(facts["historical"]["trenches"]) == set(trenches)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        import omf

        project = omf.OMFReader(str(out / facts["omf"])).get_project()
    (element,) = [element for element in project.elements if element.name == "Trench centre-lines"]
    written = {item.name: item.array.array for item in element.data}["label"]
    assert set(written) == set(trenches)

    browser = require_browser("the layer tree grouped by area")
    checks = r"""
(() => {
 const result={},check=(condition,message)=>{if(!condition)throw Error(message);};
 try{
  const state=tick=>tick.checked?'all':tick.indeterminate?'some':'none';
  const groups=c=>[...document.querySelectorAll(`#layers-${c} details.area-group`)].map(d=>[d.querySelector(':scope>summary').textContent.trim(),d.open,state(d.querySelector(':scope>summary>input'))]);
  result.tree={drilling:groups('drilling'),magnetics:groups('magnetics'),ip:groups('ip'),geochemistry:groups('geochemistry'),maps:groups('maps')};
  result.display=[...document.querySelectorAll('#layers-display input[data-ov]')].map(t=>S.overlays[+t.dataset.ov].name);
  result.ground=[...document.getElementById('drape').querySelectorAll('optgroup')].map(g=>[g.label,g.children.length]);
  // Every group, sub-group and list of further thresholds opens closed, the layer tree the panel
  // open, the legend and the overview map each one press of the action bar away.
  result.closed=[[...document.querySelectorAll('#hud details')].filter(d=>d.open).map(d=>d.id||d.className),panels.open,document.getElementById('legend').hidden&&document.getElementById('minimap').hidden];
  // Geophysics holds Magnetics and IP, each headed, and neither lists a layer of the other.
  result.methods=[...document.querySelectorAll('#layers-geophysics details.method-group')].map(d=>[d.id,d.querySelector(':scope>summary').textContent]);
  const category=tick=>tick.dataset.i!=null?S.bodies[+tick.dataset.i].category:S.textured[textured.find(m=>m.toggle===tick.dataset.tx).index].category;
  result.listed=Object.fromEntries(['magnetics','ip'].map(c=>[c,[...new Set([...document.querySelectorAll(`#layers-${c} input[data-i],#layers-${c} input[data-tx]`)].map(category))]]));
  // Every layer opens as it did before the tree was grouped.
  check(S.bodies.every((b,i)=>visible[i]===(b.visible_default!==false&&(!b.planning_excluded||!!b.shown_despite_exclusion))),'a shell opens otherwise');
  check(textured.every(m=>texturedVisible[m.toggle]===(S.textured[m.index].visible_default!==false)),'a textured layer opens otherwise');
  check(S.overlays.every((o,i)=>overlayVisible[i]===(o.visible_default!==false)),'an outline opens otherwise');
  check(holes.every((_,i)=>holeAreaShown(i))&&showHoles&&!document.getElementById('hol'),'the holes open otherwise');
  // The north's drilling: its holes and its trenches switch together and come back as they were.
  const drilling=document.querySelector('#layers-drilling details.area-group'),tick=drilling.querySelector(':scope>summary>input');
  const north=holes.findIndex(o=>o.h.area==='North'&&o.path),trenches='North / K-1';
  check(drilling.querySelector(`input[data-holes="North"]`)&&drilling.querySelector(`input[data-tx="${trenches}"]`),'the north lists its holes and trenches');
  check([...drilling.querySelectorAll('.grp')].some(g=>g.textContent==='Historical trenches'),'the north heads its historical trenches');
  inspector.inspect('hole:'+north);const details=document.getElementById('feature-inspector');check(!details.hidden,'a north hole cannot be inspected');
  tick.click();
  check(!drilling.open,'ticking a group opens it');
  check(!tick.checked&&!holeAreaShown(north)&&!texturedVisible[trenches],'switching the north off leaves its holes or trenches shown');
  check(details.hidden,'the details of a hidden hole stay open');
  inspector.inspect('hole:'+north);check(details.hidden,'a hidden hole can be inspected');
  check(texturedVisible['South / K-9'],'switching the north off hides the south');
  tick.click();
  check(tick.checked&&holeAreaShown(north)&&texturedVisible[trenches],'switching the north on does not bring its layers back');
  inspector.inspect('hole:'+north);check(!details.hidden,'a shown hole cannot be inspected again');
  // The south's magnetics: off hides every shell and leaves its IP sections shown; the south's
  // IP: off hides its sections and leaves the shells shown; on, each brings back only those shown.
  const magnetics=document.querySelector('#layers-magnetics details.area-group'),geoTick=magnetics.querySelector(':scope>summary>input');
  const ipTick=document.querySelector('#layers-ip details.area-group>summary>input'),sections=textured.filter(m=>m.area==='South'&&!isTrench(m));
  // The samples open hidden; shown, they stay shown while another area's geophysics switches.
  const northSamples=[...document.querySelectorAll('input[data-tx]')].find(i=>i.dataset.tx===textured.find(m=>m.area==='North').toggle);
  check(!northSamples.checked,'the samples open shown');northSamples.click();
  const now=()=>JSON.stringify([S.bodies.map((_,i)=>visible[i]),texturedVisible]),before=now();
  geoTick.click();
  check(S.bodies.every((_,i)=>!visible[i]),'switching the south magnetics off leaves a shell shown');
  check(sections.some(m=>texturedVisible[m.toggle]),'switching the south magnetics off hides its IP sections');
  check(texturedVisible[northSamples.dataset.tx],'switching the south geophysics off hides the north samples');
  geoTick.click();
  check(now()===before,'switching the south magnetics on changes what it shows');
  ipTick.click();
  check(sections.every(m=>!texturedVisible[m.toggle])&&S.bodies.some((_,i)=>visible[i]),'switching the south IP off leaves a section shown or hides a shell');
  ipTick.click();
  check(now()===before,'switching the south IP on changes what it shows');
  // A layer ticked in a group switched off turns the group on, and the group then remembers it.
  geoTick.click();const one=magnetics.querySelector('input[data-i]');one.click();
  check(state(geoTick)!=='none'&&visible[+one.dataset.i],'ticking a layer of a group switched off leaves the group off');
  geoTick.click();geoTick.click();
  check(S.bodies.filter((_,i)=>visible[i]).length===1&&visible[+one.dataset.i],'the group forgets the layer ticked in it');
  // The groups keep their names, their state and their opening in Mongolian.
  SceneI18n.set('mn');
  result.mongolian=groups('drilling');
  SceneI18n.set('en');
  result.passed=true;
 }catch(error){result.error=String(error);}
 const output=document.createElement('pre');output.id='grouped';output.textContent=JSON.stringify(result);document.body.append(output);
})();
"""
    result = browser_result(
        browser,
        tmp_path,
        before_first_draw((out / facts["html"]).read_text(encoding="utf-8"), checks),
        "grouped",
        window="1200,900",
    )
    assert result.pop("passed", False), (result.get("error"), result)
    # Each category's areas in the view's order, then the licence-wide group; groups with no
    # layers are left out. Every group opens closed, the south's too though the page opens on it.
    # A group's tick is on where all its layers are shown, a dash where some are (the south's IP
    # opens with its chargeability shown and its resistivity hidden), off where none is. The IP
    # lines are IP's licence-wide layer; the sub-areas' outlines are listed under Display, which
    # groups nothing by area.
    assert result["tree"] == {
        "drilling": [
            ["North", False, "all"],
            ["South", False, "all"],
            ["Licence-wide", False, "all"],
        ],
        "magnetics": [["South", False, "all"]],
        "ip": [["South", False, "some"], ["Licence-wide", False, "all"]],
        "geochemistry": [["North", False, "none"]],
        "maps": [],
    }
    assert result["display"] == ["Sub-areas"]
    assert result["closed"] == [[], "layers", True]
    assert result["methods"] == [["layers-magnetics", "Magnetics"], ["layers-ip", "IP"]]
    assert result["listed"] == {"magnetics": ["magnetics"], "ip": ["ip"]}
    # One ground image shows at a time: the images stay in one list, headed by area as the tree,
    # the licence-wide ones last under Licence-wide.
    assert result["ground"] == [["South · Geology", 1], ["Licence-wide · Base map", 1]]
    assert result["mongolian"] == [
        ["Хойд", False, "all"],
        ["South", False, "all"],
        ["Тусгай зөвшөөрлийн хэмжээнд", False, "all"],
    ]


def test_a_view_without_areas_lists_its_layers_as_before(tmp_path):
    from mining_pipeline.core.datasets.scene_transport import read_scene_payload

    facts, out = _area_view(tmp_path, areas=False)
    page = read_scene_payload(out / facts["html"])
    assert not any(
        "area" in record
        for kind in ("textured", "overlays", "surfaces", "drillholes")
        for record in page[kind]
    )
    assert not any("scope_area" in body for body in page["bodies"])
    trenches = [record for record in page["textured"] if "trench" in record]
    assert {record["trench"]["id"] for record in trenches} == {"K-1", "K-9", "K-20"}
    browser = require_browser("the layer tree without areas")
    checks = r"""
(() => {
 const result={};
 result.groups=document.querySelectorAll('details.area-group').length;
 result.holes=!!document.querySelector('#layers-drilling #hol');
 result.toggles=Object.keys(texturedVisible).sort();
 result.groupsByName=Object.keys(texturedGroups).sort();
 result.ground=[...document.getElementById('drape').querySelectorAll('optgroup')].map(g=>[g.label,g.children.length]);
 result.rows=[...new Set([...document.querySelectorAll('#layers-drilling input[data-tx], input[data-ov]')].map(i=>i.closest('details').id))];
 result.opening=[S.surfaces[surfaceIndex].name,document.getElementById('drape').value===String(surfaceIndex)];
 const output=document.createElement('pre');output.id='flat';output.textContent=JSON.stringify(result);document.body.append(output);
})();
"""
    result = browser_result(
        browser,
        tmp_path,
        before_first_draw((out / facts["html"]).read_text(encoding="utf-8"), checks),
        "flat",
    )
    assert result["groups"] == 0 and result["holes"]
    assert result["toggles"] == result["groupsByName"]
    assert result["ground"] == [["Base map", 1], ["Geology", 1]]
    # The page opens on the terrain hillshade, the licence's own map one choice away.
    assert result["opening"] == ["Terrain hillshade (sun 315/45)", True]
    # The trenches straight under Drilling and the IP lines under Geophysics, IP.
    assert result["rows"] == ["layers-drilling", "layers-ip"]


def test_a_solid_is_judged_at_the_level_its_model_s_inversion_recorded(tmp_path):
    from mining_pipeline.products.scene_models import recorded_doi_level

    scope = tmp_path / "block_B01"
    scope.mkdir()
    model = scope / "block_B01_Scalar_Susceptibility_Model_v01.vtu"
    # A model that records no level gains no solid in the view.
    assert recorded_doi_level(model, "susceptibility") is None
    (scope / "block_B01_Inversion_Metadata_v01.json").write_text(
        json.dumps(
            {
                "depth_of_investigation": {"threshold": 0.3},
                "mvi_depth_of_investigation": {"sensitivity": {"threshold": 0.25}},
            }
        ),
        encoding="utf-8",
    )
    assert recorded_doi_level(model, "susceptibility") == pytest.approx(0.3)
    assert recorded_doi_level(model, "mvi_amplitude") == pytest.approx(0.25)


def _chargeability_model(folder: Path, pad: float) -> list[dict]:
    """A joint 3-D IP model of 20 m cells over a 300 m square with a chargeable body in its
    middle, ``pad`` metres of padding around it outside the footprint its bodies record, and
    its fixed 10 mV/V shell. Its judged DOI index (the reference pair's) resolves every cell;
    its sensitivity index sees none of them."""

    import pyvista as pv
    from shapely.geometry import box

    from mining_pipeline.core.magnetics import bodies

    scope = folder / "inversion" / "IP_3D"
    scope.mkdir(parents=True)
    count = 15 + 2 * round(pad / 20.0)
    mesh = pv.ImageData(
        dimensions=(count + 1, count + 1, 11),
        spacing=(20.0,) * 3,
        origin=(WEST - pad, SOUTH - pad, 600.0),
    ).cast_to_unstructured_grid()
    centres = np.asarray(mesh.cell_centers().points)
    radius = np.linalg.norm(
        (centres - [WEST + 150.0, SOUTH + 150.0, 700.0]) / [60.0, 60.0, 40.0], axis=1
    )
    charge = 2.0 + 18.0 * np.exp(-(radius**2))
    mesh.cell_data["chargeability_mv_v"] = charge
    mesh.cell_data["doi_ip_index"] = np.full(len(centres), 0.1)
    mesh.cell_data["sensitivity_doi_ip_index"] = np.full(len(centres), 0.9)
    mesh.save(scope / "IP_3D_Chargeability_Model_v01.vtu")
    (scope / "IP_3D_Inversion_Metadata_v01.json").write_text(
        json.dumps(
            {"depth_of_investigation": {"threshold": 0.4, "basis": {"ip": "reference_pair"}}}
        ),
        encoding="utf-8",
    )
    bodies.write_scope_bodies(
        centres=centres,
        widths=np.full_like(centres, 20.0),
        quantities={"chargeability": charge},
        output_dir=scope,
        scope="IP_3D",
        cell=20.0,
        epsg=EPSG,
        terrain_of=lambda e, n: np.full(np.shape(e), 800.0),
        absolute_levels_si=(10.0,),
        level_unit="mV/V",
        footprint_geometry=box(WEST, SOUTH, WEST + 300.0, SOUTH + 300.0),
        footprint_basis="the test's square",
    )
    return [
        shell
        for shell in bodies.load_bodies(folder / "inversion")
        if shell["quantity"] == "chargeability" and shell["level_kind"] == "absolute"
    ]


def test_the_view_cuts_an_ip_solid_at_its_judged_doi_and_contours_it_finely_however_padded(
    tmp_path, monkeypatch
):
    """An IP solid is cut at the depth of investigation its run judged the model by, the
    reference pair's index, not the sensitivity index beside it, which sees less of a joint
    model: here none of it, so read against it the body had no solid. And a model is cut to
    the cells its masks keep before it is contoured, so padding that makes its whole grid too
    large to be contoured on the finer grid does not change its solid."""

    import pyvista as pv

    from mining_pipeline.core.magnetics import isosurfaces
    from mining_pipeline.core.spatial.model_surfaces import read_surface
    from mining_pipeline.products import scene_solids

    ground = lambda e, n: np.full(np.shape(e), 800.0)  # noqa: E731
    # The unpadded model's grid fits under the cap; the padded one's whole grid does not.
    monkeypatch.setattr(isosurfaces, "REFINED_SAMPLES", 100_000)
    (plain,) = _chargeability_model(tmp_path / "plain", 0.0)
    (padded,) = _chargeability_model(tmp_path / "padded", 1000.0)
    scene_solids.doi_solids([plain, padded], ground, ip=0.4)

    points, faces = plain["doi_solid"]
    assert len(faces) and plain["inside_doi_fraction"] == 1.0
    mesh = pv.read(tmp_path / "plain" / "inversion" / "IP_3D" / "IP_3D_Chargeability_Model_v01.vtu")
    centres = np.asarray(mesh.cell_centers().points)
    hot = centres[np.asarray(mesh.cell_data["chargeability_mv_v"]) >= 10.0]
    surface = pv.PolyData(points, np.c_[np.full(len(faces), 3), faces].ravel())
    enclosed = pv.PolyData(hot).select_interior_points(surface, check_surface=False)
    assert np.asarray(enclosed["selected_points"], bool).all()

    padded_points, padded_faces = padded["doi_solid"]
    assert len(padded_faces) == len(faces)
    np.testing.assert_allclose(
        np.unique(np.round(padded_points, 6), axis=0), np.unique(np.round(points, 6), axis=0)
    )
    # The run cuts its shells' grid the same way, so its shells are contoured on the same finer
    # samples as their solids, padded or not.
    assert plain["contour_refine"] == padded["contour_refine"] == isosurfaces.CONTOUR_REFINE
    plain_shell, plain_faces = read_surface(plain["path"])
    padded_shell, padded_shell_faces = read_surface(padded["path"])
    assert len(plain_faces) == len(padded_shell_faces)
    np.testing.assert_allclose(plain_shell.min(axis=0), padded_shell.min(axis=0), atol=1.0)
    np.testing.assert_allclose(plain_shell.max(axis=0), padded_shell.max(axis=0), atol=1.0)


def test_a_quantity_whose_leading_level_is_declared_hidden_opens_at_its_next_level():
    """A quantity opens at one level: its leading one, else, where that is declared not shown,
    the next level its inversion lists that is not; a quantity of no fixed level and no 90th
    percentile leads with its first level by rank."""

    from mining_pipeline.engine.workflows.interpretation_scene import MagneticShell
    from mining_pipeline.products.licence_scene import ONE_LEVEL_BASIS, open_shells

    def shell(level, rank, quantity="susceptibility", kind="absolute", percentile=None):
        return {
            "scope": "mag-r1: block_GROUND_A",
            "quantity": quantity,
            "level_kind": kind,
            "percentile": percentile,
            "rank": rank,
            "level": level,
        }

    first, second, third = shell(0.01, 0), shell(0.02, 1), shell(0.05, 2)
    p95, p97 = (
        shell(None, rank, "mvi_amplitude", "percentile", p) for rank, p in ((0, 95.0), (1, 97.0))
    )
    levels = (
        MagneticShell(quantity="susceptibility", level_si=0.01, shown=False),
        MagneticShell(quantity="susceptibility", level_si=0.02),
        MagneticShell(quantity="susceptibility", level_si=0.05),
    )
    open_shells([first, second, third, p95, p97], levels)
    assert [s["visible_default"] for s in (first, second, third)] == [False, True, False]
    assert first["leading"] and not second["leading"]
    assert "hidden_at_opening" not in first and third["hidden_at_opening"] == ONE_LEVEL_BASIS
    assert (p95["leading"], p95["visible_default"]) == (True, True)
    assert (p97["leading"], p97["visible_default"]) == (False, False)


def test_a_run_the_view_declares_hidden_opens_hidden_whatever_its_levels():
    from mining_pipeline.engine.workflows.interpretation_scene import MagneticShell
    from mining_pipeline.products.licence_scene import open_shells

    def shell(scope, run_id):
        return {
            "name": f"{scope} susceptibility",
            "scope": scope,
            "run_id": run_id,
            "quantity": "susceptibility",
            "level_kind": "absolute",
            "percentile": None,
            "rank": 0,
            "level": 0.01,
            "scope_area": "North",
        }

    area = shell("nkh-mag-3d-altan-jim-r1: block_GROUND_A", "nkh-mag-3d-altan-jim-r1")
    licence = shell("nkh-mag-3d-licence-r4: block_GROUND_B01", "nkh-mag-3d-licence-r4")
    # A level declared shown, so the hiding is what keeps the licence-wide shell from opening.
    levels = (MagneticShell(quantity="susceptibility", level_si=0.01, shown=True),)
    basis = "licence-wide model over the area models; one click away"

    open_shells([area, licence], levels, {"nkh-mag-3d-licence-*": basis})

    assert area["visible_default"] and "hidden_at_opening" not in area
    assert not licence["visible_default"] and licence["hidden_at_opening"] == basis
    assert licence["leading"]


def test_the_view_takes_its_hidden_runs_with_their_reasons():
    from mining_pipeline.engine.workflows.interpretation_scene import SceneSpec

    spec = SceneSpec(
        project="Test",
        epsg=32647,
        terrain="terrain.tif",
        boundary="boundary.gpkg",
        hidden_runs={"nkh-mag-3d-licence-*": "licence-wide model over the area models"},
    )
    assert spec.hidden_runs == {"nkh-mag-3d-licence-*": "licence-wide model over the area models"}
    assert (
        SceneSpec(project="Test", epsg=32647, terrain="t.tif", boundary="b.gpkg").hidden_runs == {}
    )


def test_a_solid_cut_between_the_samples_follows_the_ground_where_the_default_steps(tmp_path):
    """A model above its level through and through, under ground sloping 1 in 4 and resolved above
    700 m: cut at the last sample inside (the default) the solid's top steps with the grid, up to
    a cell off the ground; cut between the samples it lies on the ground, its top faces sloping
    with it, and it ends at the same depth of investigation with the same resolved share."""

    import pyvista as pv

    from mining_pipeline.products.licence_scene import model_shells
    from mining_pipeline.products.scene_solids import doi_solids

    scope = tmp_path / "block_GROUND_B01"
    scope.mkdir()
    grid = pv.ImageData(
        dimensions=(21, 21, 13), spacing=(20.0, 20.0, 20.0), origin=(WEST, SOUTH, 600.0)
    )
    mesh = grid.cast_to_unstructured_grid()
    centres = np.asarray(mesh.cell_centers().points)
    blob = np.exp(
        -(((centres - [WEST + 200, SOUTH + 200, 760.0]) / [110.0, 110.0, 100.0]) ** 2).sum(axis=1)
    )
    mesh.cell_data["susceptibility_si"] = 0.001 + 0.05 * blob
    mesh.cell_data["sensitivity_doi_index"] = np.where(centres[:, 2] > 700.0, 0.1, 0.6)
    mesh.save(scope / "block_GROUND_B01_Scalar_Susceptibility_Model_v01.vtu")
    ground = lambda e, n: 760.0 + 0.25 * (np.asarray(e) - WEST)  # noqa: E731
    shells = model_shells(scope, tmp_path / "shells", ground, EPSG, levels_si=(0.01,))
    stepped = [dict(shell) for shell in shells]
    sloped = [dict(shell) for shell in shells]
    doi_solids(stepped, ground, magnetic=0.2)
    doi_solids(sloped, ground, magnetic=0.2, cut="interpolated")
    with pytest.raises(ValueError, match="cells or interpolated"):
        doi_solids([dict(shells[0])], ground, magnetic=0.2, cut="smooth")

    def top(shell):
        points, faces = shell["doi_solid"]
        # The faces turned up within 60 m of the body's middle, where it reaches the ground: how
        # far each corner is from the ground, and the share of those faces that lie level.
        normals = np.cross(
            points[faces[:, 1]] - points[faces[:, 0]], points[faces[:, 2]] - points[faces[:, 0]]
        )
        up = normals[:, 2] / np.linalg.norm(normals, axis=1)
        middle = points[faces].mean(axis=1)
        near = np.hypot(middle[:, 0] - WEST - 200, middle[:, 1] - SOUTH - 200) < 60
        chosen = (np.abs(up) > 0.5) & near & (middle[:, 2] > 730)
        corners = points[faces[chosen]].reshape(-1, 3)
        off = np.abs(corners[:, 2] - ground(corners[:, 0], 0))
        level = np.abs(up[chosen]) > 0.999
        return off, level.mean(), points[:, 2].min()

    (stepped_off, stepped_level, stepped_floor), (sloped_off, sloped_level, sloped_floor) = (
        top(stepped[0]),
        top(sloped[0]),
    )
    assert stepped_off.max() > 5.0 and stepped_level > 0.5
    # Between the samples every corner of the top lies on the ground, its faces sloping with it.
    assert sloped_off.max() < 0.1 and sloped_level < 0.05
    # The depth of investigation: the index falls through 0.2 at 706 m, between the cell centres
    # at 690 and 710 m; the default ends at the last sample inside, half way between them.
    assert sloped_floor == pytest.approx(706.0, abs=0.5)
    assert stepped_floor == pytest.approx(700.0, abs=0.5)
    assert sloped[0]["inside_doi_fraction"] == stepped[0]["inside_doi_fraction"]
    assert sloped[0]["doi_solid_surface"]["cut"] == "interpolated"
    assert "cut" not in stepped[0]["doi_solid_surface"]
