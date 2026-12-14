"""Magnetic products preserve the declared physical terrain reference."""

import json

import numpy as np
import pytest
from rasterio.transform import from_origin

from mining_pipeline.core.terrain.terrain_sampling import SceneRasterTerrain
from tests.helpers.rasters import write_raster

EPSG = 32649


@pytest.mark.parametrize("declared", [False, True])
def test_scene_terrain_exposes_the_original_raster_contract_without_guessed_datum(
    tmp_path, declared
):
    from pyproj import CRS, Transformer

    path = tmp_path / "source-terrain.tif"
    write_raster(
        path,
        np.full((2, 2), 150, dtype="float32"),
        crs="EPSG:32648",
        transform=from_origin(500000, 5500020, 10, 10),
        scales=(0.5,),
        offsets=(100.0,),
        mask=np.array([[255, 0], [255, 255]], dtype="uint8"),
        tags={"source_identity": "literal terrain"},
        units="ft" if declared else None,
        band_tags={1: {"vertical_datum": "local surveyed datum"}} if declared else None,
    )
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
        boundary=None,
        field_nt=None,
        cutoff_percentile=None,
        subtitle="test",
        page_number=1,
    )
    profile = page.content.split("0 0 0 RG\n0.9 w\n", 1)[1].split("Q\n", 1)[0]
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
    )
    image = page.images["Geo0"]
    alpha = np.frombuffer(image.alpha, dtype="uint8").reshape(image.height, image.width)
    assert alpha[:, 0].all()
    assert not alpha[:, 1].any()


def test_a_scene_ground_read_between_cells_says_so_and_a_cell_value_does_not(tmp_path):
    """DEM-04: a scene's ground read bilinearly is a surface between the DEM's cell centres, not
    the DEM's own value there, so its nodes are flagged as interpolated; a node at a cell
    centre, a node read from its own cell where a neighbour is missing, and a nearest-cell
    reading are the DEM's own values. Nothing moves: the heights are the same either way."""

    path = tmp_path / "terrain.tif"
    rows = np.array([[100, 110, 120], [100, 110, 120], [100, 110, np.nan]], dtype="float32")
    write_raster(path, rows, crs=f"EPSG:{EPSG}", transform=from_origin(500000, 5500030, 10, 10))
    east = np.array([500005.0, 500010.0, 500015.0, 500025.0])
    north = np.array([5500025.0, 5500025.0, 5500020.0, 5500006.0])
    bilinear = SceneRasterTerrain(path, epsg=EPSG, fallback=np.nan, bilinear=True)
    read = bilinear.sample_metadata(east, north)
    np.testing.assert_allclose(read["elevation"][:3], [100.0, 105.0, 110.0])
    assert read["derived_interpolated"].tolist() == [False, True, True, False]
    assert read["observed_valid"].tolist() == [True, True, True, False]
    nearest = SceneRasterTerrain(path, epsg=EPSG, fallback=np.nan)
    assert not nearest.sample_metadata(east, north)["derived_interpolated"].any()
    np.testing.assert_array_equal(read["elevation"], bilinear.native(east, north))
