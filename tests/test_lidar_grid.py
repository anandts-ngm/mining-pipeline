import laspy
import numpy as np
import pytest
import rasterio
from pyproj import CRS, Transformer

from mining_pipeline.core.terrain.drone_survey import inspect_las
from mining_pipeline.core.terrain.lidar_grid import grid_point_cloud


def _cloud(path, crs):
    header = laspy.LasHeader(point_format=3, version="1.2")
    header.scales = np.array([0.001, 0.001, 0.001])
    header.offsets = np.array([500000.0, 5400000.0, 0.0])
    if crs is not None:
        header.add_crs(CRS(crs))
    cloud = laspy.LasData(header)
    cloud.x = np.array([500000.0, 500020.0])
    cloud.y = np.array([5400000.0, 5400020.0])
    cloud.z = np.array([1000.0, 1001.0])
    cloud.classification = [2, 2]
    cloud.write(path)


def test_geotiff_las_crs_is_read_and_transformed_before_gridding(tmp_path):
    path = tmp_path / "utm48.las"
    _cloud(path, 32648)
    metadata = inspect_las(path, tmp_path)
    assert metadata.crs_authority == "EPSG:32648"
    dtm, dsm = tmp_path / "dtm.tif", tmp_path / "dsm.tif"
    grid_point_cloud(path, dtm_path=dtm, dsm_path=dsm, resolution=5, target_epsg=32649)
    expected = Transformer.from_crs(32648, 32649, always_xy=True).transform(500000, 5400000)
    with rasterio.open(dtm) as dataset:
        assert dataset.crs.to_epsg() == 32649
        row, col = dataset.index(*expected)
        assert 0 <= row < dataset.height and 0 <= col < dataset.width
        assert dataset.read(1)[row, col] == 1000
        assert dataset.width < 20 and dataset.height < 20
        assert dataset.units == ("m",)
        assert dataset.tags()["vertical_datum"] == "unspecified"
        assert "assumed metres" in dataset.tags()["height_unit_basis"]


def test_unknown_crs_cannot_be_silently_labelled_as_the_target(tmp_path):
    path = tmp_path / "unknown.las"
    _cloud(path, None)
    with pytest.raises(ValueError, match="CRS"):
        grid_point_cloud(
            path,
            dtm_path=tmp_path / "dtm.tif",
            dsm_path=tmp_path / "dsm.tif",
            resolution=5,
            target_epsg=32649,
        )
    assert not (tmp_path / "dtm.tif").exists()


def _height_cloud(path, crs):
    header = laspy.LasHeader(point_format=6, version="1.4")
    header.scales = np.full(3, 0.001)
    header.offsets = np.array([6500000.0, 1850000.0, 0.0])
    header.add_crs(CRS(crs))
    cloud = laspy.LasData(header)
    cloud.x = [6500000.0, 6500000.0]
    cloud.y = [1850000.0, 1850000.0]
    cloud.z = [100.0, 120.0]
    cloud.classification = [2, 5]
    cloud.write(path)


@pytest.mark.parametrize("vertical_epsg,metres_per_unit", [(6360, 1200 / 3937), (5703, 1)])
def test_declared_vertical_units_and_datum_survive_horizontal_reprojection(
    tmp_path, vertical_epsg, metres_per_unit
):
    source = tmp_path / "height.las"
    _height_cloud(source, f"EPSG:2229+{vertical_epsg}")
    dtm, dsm = tmp_path / "dtm.tif", tmp_path / "dsm.tif"
    grid_point_cloud(source, dtm_path=dtm, dsm_path=dsm, resolution=5, target_epsg=32611)
    for path, height in ((dtm, 100), (dsm, 120)):
        with rasterio.open(path) as ds:
            np.testing.assert_allclose(
                ds.read(1, masked=True).compressed(), height * metres_per_unit
            )
            assert ds.units == ("m",)
            output_crs = CRS(ds.crs)
            assert output_crs.to_2d().to_epsg() == 32611
            vertical = next(c for c in output_crs.sub_crs_list if c.is_vertical)
            assert vertical.datum == CRS(vertical_epsg).datum
            assert vertical.axis_info[0].unit_conversion_factor == 1
            assert vertical.axis_info[0].direction == "up"
            assert CRS(ds.tags()["source_crs_wkt"]) == CRS(f"EPSG:2229+{vertical_epsg}")


@pytest.mark.parametrize("crs", ["EPSG:2229", "EPSG:2229+5706", "EPSG:4326"])
def test_ambiguous_or_depth_coordinates_are_rejected_before_writing(tmp_path, crs):
    source = tmp_path / "ambiguous.las"
    _height_cloud(source, crs)
    dtm, dsm = tmp_path / "dtm.tif", tmp_path / "dsm.tif"
    with pytest.raises(ValueError, match="height|vertical"):
        grid_point_cloud(source, dtm_path=dtm, dsm_path=dsm, resolution=5, target_epsg=32611)
    assert not dtm.exists() and not dsm.exists()


@pytest.mark.parametrize("target_epsg", [32611, 26911])
def test_ellipsoidal_height_is_preserved_only_with_the_same_geodetic_datum(tmp_path, target_epsg):
    source = tmp_path / "ellipsoidal.las"
    header = laspy.LasHeader(point_format=6, version="1.4")
    header.scales = np.array([1e-7, 1e-7, 0.001])
    header.offsets = np.array([-117.0, 34.0, 0.0])
    header.add_crs(CRS(4979))
    cloud = laspy.LasData(header)
    cloud.x, cloud.y, cloud.z, cloud.classification = [-117.0], [34.0], [100.0], [2]
    cloud.write(source)
    dtm, dsm = tmp_path / "dtm.tif", tmp_path / "dsm.tif"
    if target_epsg == 26911:
        with pytest.raises(ValueError, match="same.*geodetic datum"):
            grid_point_cloud(
                source, dtm_path=dtm, dsm_path=dsm, resolution=5, target_epsg=target_epsg
            )
        assert not dtm.exists() and not dsm.exists()
    else:
        grid_point_cloud(source, dtm_path=dtm, dsm_path=dsm, resolution=5, target_epsg=target_epsg)
        with rasterio.open(dtm) as ds:
            np.testing.assert_allclose(ds.read(1, masked=True).compressed(), [100.0])
            assert CRS(ds.crs).geodetic_crs == CRS(4979)
            assert CRS(ds.crs).axis_info[-1].direction == "up"


@pytest.mark.parametrize("resolution", [0, -1, np.nan, np.inf])
def test_invalid_resolution_is_rejected_without_writing(tmp_path, resolution):
    path = tmp_path / "source.las"
    _cloud(path, 32649)
    with pytest.raises(ValueError, match="resolution"):
        grid_point_cloud(
            path,
            dtm_path=tmp_path / "dtm.tif",
            dsm_path=tmp_path / "dsm.tif",
            resolution=resolution,
            target_epsg=32649,
        )
