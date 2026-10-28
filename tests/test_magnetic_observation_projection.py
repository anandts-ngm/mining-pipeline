"""Measured map bins read only their selected quantity and preserve native coordinates."""

import geopandas as gpd
import numpy as np
import pyogrio
import pytest
import rasterio
from affine import Affine
from shapely.geometry import Point

from mining_pipeline.products import magnetic_maps
from tests.helpers.rasters import write_raster


@pytest.mark.parametrize("source_epsg", [32649, 4326])
@pytest.mark.parametrize("ground", [False, True])
@pytest.mark.parametrize("levelled", [False, True])
def test_public_measured_maps_project_only_selected_quantity(
    tmp_path, monkeypatch, source_epsg, ground, levelled
):
    values = [0.0, 2.0, 100.0, 0.0, np.nan, 8.0, 10.0, 99.0]
    positions = [(2, 18), (3, 18), (4, 18), (12, 18), (2, 2), (12, 2), (13, 2), (-2, 18)]
    data = {
        "tmi_anomaly_nt": [999.0] * len(values) if levelled else values,
        "source_provenance": ["unrelated instrument and original-record metadata" * 100]
        * len(values),
    }
    if levelled:
        data["levelled_nt"] = values
    observation = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        data,
        geometry=[Point(685500 + x, 5452000 + y) for x, y in positions],
        crs=32649,
    ).to_crs(epsg=source_epsg)
    package = tmp_path / "campaign.gpkg"
    layer = "ground_magnetic_observations" if ground else "magnetic_observations_10hz"
    observation.to_file(package, layer=layer, driver="GPKG")
    quantity = "levelled_nt" if levelled else "tmi_anomaly_nt"
    source = tmp_path / (
        "test_Ground_Magnetic_residual_tmi_v01.tif"
        if ground
        else "test_Magnetic_residual_tmi_v01.tif"
    )
    transform = Affine(10, 0, 685500, 0, -10, 5452020)
    write_raster(
        source,
        np.zeros((2, 2), dtype="float32"),
        crs=32649,
        transform=transform,
        nodata=-9999,
        tags={"units": "nT", "campaign_status": "PROVISIONAL_NON_SCORING"},
    )
    original = pyogrio.read_dataframe
    calls = []

    def selected_read(*args, **kwargs):
        assert kwargs.get("columns") == [quantity]
        result = original(*args, **kwargs)
        assert list(result.columns) == [quantity, "geometry"]
        assert result.crs.to_epsg() == source_epsg
        assert len(result) == len(values)
        calls.append(kwargs["layer"])
        return result

    monkeypatch.setattr(pyogrio, "read_dataframe", selected_read)
    layers = magnetic_maps.write_essential_maps(tmp_path, "test", package, [source])
    assert len(layers) == 1 and calls == [layer]
    style = layers[0].raster_style
    # The residual keeps the reference field's datum, so its colours centre on the median.
    centre = float(np.median([2.0, 0.0, 9.0]))  # the measured cells written below
    assert style.color_scale.center == pytest.approx(centre)
    assert style.maximum - centre == pytest.approx(centre - style.minimum)
    assert style.color_scale.palette == "signed_geophysics"
    assert style.color_scale.normalization == "centred"
    directory = magnetic_maps.map_directory(tmp_path, "test")
    scope = "ground" if ground else "airborne"
    with rasterio.open(directory / f"{scope}_observed_residual_tmi_v01.tif") as raster:
        np.testing.assert_array_equal(raster.read(1), [[2.0, 0.0], [-9999.0, 9.0]])
        assert raster.crs.to_epsg() == 32649 and raster.transform == transform
        assert raster.tags()["source_readings_binned"] == "6"
        assert raster.tags()["units"] == "nT"
        assert raster.tags()["campaign_status"] == "PROVISIONAL_NON_SCORING"
    with rasterio.open(directory / f"{scope}_reading_count.tif") as raster:
        np.testing.assert_array_equal(raster.read(1), [[3, 1], [0, 2]])
        assert raster.nodata == 0
