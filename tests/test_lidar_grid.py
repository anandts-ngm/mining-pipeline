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


def _classified_cloud(path, points):
    header = laspy.LasHeader(point_format=3, version="1.2")
    header.scales = np.full(3, 0.001)
    header.offsets = np.array([500000.0, 5400000.0, 0.0])
    header.add_crs(CRS(32649))
    cloud = laspy.LasData(header)
    cloud.x = [p[0] for p in points]
    cloud.y = [p[1] for p in points]
    cloud.z = [p[2] for p in points]
    cloud.classification = [p[3] for p in points]
    cloud.write(path)


# Two occupied 1 m cells; the rest of the 4 x 4 m block must stay nodata.
_CLASSIFIED = (
    (500000.5, 5400003.5, 10.0, 2),
    (500000.5, 5400003.5, 15.0, 5),  # vegetation over the same cell
    (500002.5, 5400001.5, 20.0, 2),
    (500002.5, 5400001.5, 18.0, 2),  # the lower ground return
    (500000.0, 5400000.0, 12.0, 5),
    (500004.0, 5400004.0, 12.0, 5),
)


def _grid(tmp_path, points, name):
    source = tmp_path / f"{name}.las"
    _classified_cloud(source, points)
    dtm, dsm = tmp_path / f"{name}_dtm.tif", tmp_path / f"{name}_dsm.tif"
    result = grid_point_cloud(source, dtm_path=dtm, dsm_path=dsm, resolution=1, target_epsg=32649)
    with rasterio.open(dtm) as d, rasterio.open(dsm) as s:
        return (
            result,
            d.read(1),
            s.read(1),
            d.index(500000.5, 5400003.5),
            d.index(500002.5, 5400001.5),
        )


def test_vegetation_lifts_the_surface_but_not_bare_earth(tmp_path):
    result, dtm, dsm, vegetated, bare = _grid(tmp_path, _CLASSIFIED, "classified")
    assert dsm[vegetated] == pytest.approx(15.0)
    assert dtm[vegetated] == pytest.approx(10.0)
    assert dtm[bare] == pytest.approx(18.0)
    assert dsm[bare] == pytest.approx(20.0)
    # Unreached cells stay nodata: an empty cell is missing data, never interpolated terrain.
    assert result.dtm_filled_cells == 2
    assert (dtm == -9999.0).sum() == dtm.size - 2


def test_chunking_does_not_change_the_grids(tmp_path, monkeypatch):
    from mining_pipeline.core.terrain import lidar_grid

    whole = _grid(tmp_path, _CLASSIFIED, "whole")
    monkeypatch.setattr(lidar_grid, "_CHUNK", 1)
    split = _grid(tmp_path, _CLASSIFIED, "split")
    assert whole[0] == split[0]
    np.testing.assert_array_equal(whole[1], split[1])
    np.testing.assert_array_equal(whole[2], split[2])


def test_a_cloud_without_ground_returns_yields_no_terrain_model(tmp_path):
    points = tuple((x, y, z, 5) for x, y, z, _ in _CLASSIFIED)
    result, dtm, dsm, vegetated, _ = _grid(tmp_path, points, "unclassified")
    assert result.ground_count == 0
    assert result.dtm_filled_cells == 0
    assert (dtm == -9999.0).all()
    assert dsm[vegetated] == pytest.approx(15.0)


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
