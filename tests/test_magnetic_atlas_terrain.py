"""Rebuilt magnetic products preserve the declared physical terrain reference."""

import json

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import LineString, box

from mining_pipeline.core.magnetics import euler
from mining_pipeline.core.spatial import vector_io
from mining_pipeline.core.terrain.terrain_sampling import SceneRasterTerrain
from mining_pipeline.engine.workflows import magnetics as magnetic_workflow
from mining_pipeline.products import magnetic_maps

EPSG = 32649
PREFIX = "Terrain_Test"
EAST = np.array([500005.0, 500105.0])
NORTH = np.array([5500205.0, 5500105.0])


@pytest.mark.parametrize("declared", [False, True])
def test_scene_terrain_exposes_the_original_raster_contract_without_guessed_datum(
    tmp_path, declared
):
    from pyproj import CRS, Transformer

    path = tmp_path / "source-terrain.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=2,
        height=2,
        count=1,
        dtype="float32",
        crs="EPSG:32648",
        transform=from_origin(500000, 5500020, 10, 10),
    ) as dataset:
        dataset.write(np.full((2, 2), 150, dtype="float32"), 1)
        dataset.scales = (0.5,)
        dataset.offsets = (100.0,)
        dataset.write_mask(np.array([[255, 0], [255, 255]], dtype="uint8"))
        dataset.update_tags(source_identity="literal terrain")
        if declared:
            dataset.set_band_unit(1, "ft")
            dataset.update_tags(1, vertical_datum="local surveyed datum")
    sampler = SceneRasterTerrain(path, epsg=EPSG, fallback=1234, offset=25)
    contract = json.loads(sampler.source_contract)
    assert CRS.from_wkt(contract["crs"]) == CRS.from_epsg(32648)
    assert contract["scales"] == [0.5]
    assert contract["offsets"] == [100.0]
    assert contract["units"] == ["ft" if declared else None]
    assert contract["metadata"]["0"][""]["source_identity"] == "literal terrain"
    band_tags = contract["metadata"].get("1", {}).get("", {})
    assert band_tags.get("vertical_datum") == ("local surveyed datum" if declared else None)
    assert sampler.source_metadata[0]["source_contract"] == sampler.source_contract
    assert sampler.source_metadata[0]["processing_crs_epsg"] == EPSG
    assert sampler.resolution_m > 0
    xy = Transformer.from_crs(32648, EPSG, always_xy=True).transform(
        [500005, 500015, 600000], [5500015, 5500015, 5600000]
    )
    observed = sampler.sample_metadata(*xy)
    assert observed["observed_valid"].tolist() == [True, False, False]
    assert not observed["derived_interpolated"].any()
    assert observed["source_index"].tolist() == [0, -1, -1]
    expected = 175 * (0.3048 if declared else 1) + 25
    assert observed["elevation"][0] == pytest.approx(expected)
    assert np.isnan(observed["elevation"][1:]).all()
    np.testing.assert_allclose(sampler(*xy), [expected, 1234, 1234])


@pytest.fixture
def campaign(tmp_path):
    transform = from_origin(500000, 5500210, 10, 10)
    rows, cols = np.mgrid[:21, :21]
    profile = {
        "driver": "GTiff",
        "width": 21,
        "height": 21,
        "count": 1,
        "dtype": "float32",
        "crs": f"EPSG:{EPSG}",
        "transform": transform,
    }
    residual = np.exp(-((rows - 10) ** 2 + (cols - 10) ** 2) / 20).astype("float32")
    for name in ("residual_tmi", "analytic_signal"):
        with rasterio.open(
            tmp_path / f"{PREFIX}_Phase11_Magnetic_{name}_v01.tif", "w", **profile
        ) as ds:
            ds.write(residual, 1)
    dem = tmp_path / "inclined-dem.tif"
    with rasterio.open(dem, "w", **profile) as ds:
        ds.write((1200 + 5 * cols + 15 * rows).astype("float32"), 1)
        ds.set_band_unit(1, "m")
    lines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"line_id": ["L"], "block_id": ["B01"]},
        geometry=[LineString([(500005, 5500005), (500005, 5500205)])],
        crs=f"EPSG:{EPSG}",
    )
    boundary = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[box(500000, 5500000, 500210, 5500210)], crs=lines.crs
    )
    gpkg = tmp_path / f"{PREFIX}_Phase11_Magnetic_Campaign_Data_v01.gpkg"
    vector_io.write_layer(lines, gpkg, "flight_lines")
    vector_io.write_layer(boundary, gpkg, "survey_coverage")
    manifest = {
        "run_id": "analytic-terrain",
        "status": "PROVISIONAL_NON_SCORING",
        "stage": "INTERPRETATION_READY",
        "settings": {"grid_spacing_m": 10, "dem_vertical_offset_m": 25},
        "metrics": {"terrain_median_m": 1500, "prediction_height_m": 1600},
    }
    path = tmp_path / f"{PREFIX}_Phase11_Magnetic_Campaign_Manifest_v01.json"
    path.write_text(json.dumps(manifest))
    return tmp_path, dem, boundary, path


def _rebuild(campaign, monkeypatch, *, context_dem=True, **options):
    directory, dem, boundary, _manifest = campaign
    observed = {}

    original = magnetic_workflow._rebuild_terrain

    def terrain(*args, **kwargs):
        result = original(*args, **kwargs)
        observed["ground"] = result[0](EAST, NORTH)
        return result

    def solve(*args, **kwargs):
        observed["euler_ground"] = kwargs["terrain_of"](EAST, NORTH)
        return pd.DataFrame()

    monkeypatch.setattr(magnetic_workflow, "_rebuild_terrain", terrain)
    monkeypatch.setattr(euler, "solutions_for_grids", solve)
    magnetic_workflow.derive_campaign_results(
        directory,
        boundary=boundary,
        epsg=EPSG,
        project_name="Analytic terrain",
        context=magnetic_maps.AtlasContext(dem=dem) if context_dem else None,
        **options,
    )
    observed["manifest"] = json.loads(
        (directory / f"{PREFIX}_Phase11_Magnetic_Derived_Results_Manifest_v01.json").read_text()
    )
    from types import SimpleNamespace

    observed["euler"] = euler.load_euler_solutions(directory, PREFIX)
    observed["context"] = SimpleNamespace(sources=observed["manifest"]["context_sources"])
    return observed


def test_rebuild_uses_physical_dem_and_campaign_offset(campaign, monkeypatch):
    result = _rebuild(campaign, monkeypatch)
    np.testing.assert_array_equal(result["ground"], [1225, 1425])
    np.testing.assert_array_equal(result["euler_ground"], [1225, 1425])
    terrain = result["manifest"]["terrain_reference"]
    assert terrain["basis"] == "dem"
    assert terrain["vertical_offset_m"] == 25
    assert len(terrain["sha256"]) == 64
    assert terrain["historical_identity"] == "unrecorded"
    assert terrain["source_contract"]["units"] == ["m"]
    assert (
        terrain["source_contract"]["metadata"].get("0", {}).get("", {}).get("vertical_datum")
        is None
    )


def test_explicit_dem_works_without_visual_context(campaign, monkeypatch):
    result = _rebuild(campaign, monkeypatch, context_dem=False, dem_path=campaign[1])
    np.testing.assert_array_equal(result["ground"], [1225, 1425])


def test_missing_dem_is_an_assumption_not_euler_ground(campaign, monkeypatch):
    result = _rebuild(campaign, monkeypatch, context_dem=False)
    assert result["manifest"]["terrain_reference"]["basis"] == "assumed_flat"
    assert any("assumed flat" in note.lower() for note in result["context"].sources)
    assert np.isnan(result["euler_ground"]).all()
    assert result["manifest"]["euler_reference"]["selection"] == "ground_screening_unavailable"


def test_dem_nodata_is_not_replaced_by_median_ground(campaign, monkeypatch):
    with rasterio.open(campaign[1], "r+") as ds:
        valid = np.full((21, 21), 255, dtype="uint8")
        valid[10, 10] = 0
        ds.write_mask(valid)
    result = _rebuild(campaign, monkeypatch)
    assert result["ground"][0] == 1225
    assert np.isnan(result["ground"][1])
    assert np.isnan(result["euler_ground"][1])


def test_cached_euler_keeps_source_coordinates_and_updates_only_ground_reference(
    campaign, monkeypatch
):
    saved = pd.DataFrame(
        {
            "easting": EAST,
            "northing": NORTH,
            "source_elevation_m": [1000.0, 1000.0],
            "plane_elevation_m": [1600.0, 1600.0],
            "depth_below_plane_m": [600.0, 600.0],
            "ground_elevation_m": [1500.0, 1500.0],
            "depth_below_ground_m": [500.0, 500.0],
            "structural_index": [3.0, 3.0],
        }
    )
    euler.write_euler_solutions(campaign[0], PREFIX, EPSG, saved)
    result = _rebuild(campaign, monkeypatch)
    revised = result["euler"]
    np.testing.assert_array_equal(revised.source_elevation_m, saved.source_elevation_m)
    np.testing.assert_array_equal(revised.depth_below_plane_m, saved.depth_below_plane_m)
    np.testing.assert_array_equal(revised.ground_elevation_m, [1225, 1425])
    np.testing.assert_array_equal(revised.depth_below_ground_m, [225, 425])
    assert result["manifest"]["euler_reference"]["selection"] == "retained_previous_screening"
    stored = euler.load_euler_solutions(campaign[0], PREFIX)
    np.testing.assert_array_equal(stored.depth_below_ground_m, [225, 425])


@pytest.mark.parametrize("dem_available", [False, True])
def test_cached_euler_unknown_terrain_cannot_retain_old_ground_depth(
    campaign, monkeypatch, dem_available
):
    if dem_available:
        with rasterio.open(campaign[1], "r+") as ds:
            ds.write_mask(np.zeros((21, 21), dtype="uint8"))
    saved = pd.DataFrame(
        {
            "easting": EAST,
            "northing": NORTH,
            "source_elevation_m": [1000.0, 1000.0],
            "ground_elevation_m": [1500.0, 1500.0],
            "depth_below_ground_m": [500.0, 500.0],
            "structural_index": [3.0, 3.0],
        }
    )
    euler.write_euler_solutions(campaign[0], PREFIX, EPSG, saved)
    _rebuild(campaign, monkeypatch, context_dem=dem_available)
    stored = euler.load_euler_solutions(campaign[0], PREFIX)
    np.testing.assert_array_equal(stored.easting, EAST)
    np.testing.assert_array_equal(stored.northing, NORTH)
    np.testing.assert_array_equal(stored.source_elevation_m, saved.source_elevation_m)
    assert stored.ground_elevation_m.isna().all()
    assert stored.depth_below_ground_m.isna().all()
    assert not stored.terrain_depth_supported.any()


def test_unknown_prediction_plane_does_not_invent_absolute_euler_depth(campaign, monkeypatch):
    path = campaign[3]
    document = json.loads(path.read_text())
    document["metrics"].pop("prediction_height_m")
    path.write_text(json.dumps(document))
    result = _rebuild(campaign, monkeypatch)
    assert "euler_ground" not in result
    assert result["manifest"]["euler_reference"]["status"] == "missing_prediction_elevation"


def test_magnetic_section_does_not_draw_model_top_as_observed_ground():
    from mining_pipeline.core.magnetics.sections import SectionLine
    from mining_pipeline.products.inversion_figures import _section_page

    line = SectionLine("S", "test", 0, 5, 30, 5, 90, 30, "known cells")
    page = _section_page(
        line,
        [line],
        {"susceptibility": {"grid": np.ones((2, 1, 3)), "origin": (0, 0, 900), "cell": 10}},
        "scope",
        residual_grid=None,
        transform=None,
        residuals=None,
        terrain_of=lambda x, y: np.full_like(x, np.nan),
        collars=None,
        boundary=None,
        field_nt=None,
        cutoff_percentile=None,
        subtitle="test",
        page_number=1,
    )
    profile = page.content.split("0 0 0 RG\n0.9 w\n", 1)[1].split("0.85 0.1 0.1 RG", 1)[0]
    assert not profile.strip()
    assert "Terrain unavailable" in page.content


def test_geological_section_leaves_unknown_terrain_column_blank(tmp_path):
    import pyvista as pv

    from mining_pipeline.core.geology.geological_model import GeologicalModel, UnitSpec
    from mining_pipeline.products.inversion_figures import _geomodel_section_page

    native = pv.ImageData(dimensions=(5, 3, 3), spacing=(10, 10, 10), origin=(0, 0, 900))
    native.cell_data["unit_index"] = np.zeros(native.n_cells)
    path = tmp_path / "units.vtu"
    native.cast_to_unstructured_grid().save(path)
    model = GeologicalModel(
        (UnitSpec("A", "A", "A", "bedrock", 100, (1.0, 0.0, 0.0)),),
        None,
        None,
        None,
        {
            "extent": {"xmin": 0, "ymin": 0, "zmin": 900},
            "resolution": {"cell_m": 10, "nx": 4, "ny": 2, "nz": 2},
        },
        voxels=path,
    )
    page = _geomodel_section_page(
        model,
        "test",
        1,
        extent=(0, 0, 40, 20),
        terrain_of=lambda x, y: np.where(np.asarray(x) == 10, np.nan, 920.0),
        collars=None,
        historical_records=(),
    )
    image = page.images["Geo0"]
    alpha = np.frombuffer(image.alpha, dtype="uint8").reshape(image.height, image.width)
    assert alpha[:, 0].all()
    assert not alpha[:, 1].any()
