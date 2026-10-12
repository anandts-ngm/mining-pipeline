"""Terrain recovered from a draped airborne survey."""

from __future__ import annotations

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from mining_pipeline.core.magnetics import drape_terrain
from tests.helpers.rasters import write_raster as _write_test_raster

EPSG = 32646
LEFT, TOP = 450_000.0, 5_100_000.0
CELL = 20.0
WIDTH = HEIGHT = 60


def _ground(x, y):
    """A ridge with 300 m of relief, so a drape has something to follow."""

    return 1800.0 + 150.0 * np.sin((x - LEFT) / 400.0) + 150.0 * np.cos((TOP - y) / 500.0)


@pytest.fixture
def reference_dem(tmp_path):
    """A DEM over the western half only, the way a drone survey covers part of a flight."""

    columns, rows = np.meshgrid(np.arange(WIDTH // 2), np.arange(HEIGHT))
    x = LEFT + (columns + 0.5) * CELL
    y = TOP - (rows + 0.5) * CELL
    path = tmp_path / "reference_dem.tif"
    _write_test_raster(
        path,
        width=WIDTH // 2,
        height=HEIGHT,
        count=1,
        dtype="float32",
        crs=f"EPSG:{EPSG}",
        transform=from_origin(LEFT, TOP, CELL, CELL),
        nodata=-9999.0,
        values=_ground(x, y).astype("float32"),
        indexes=1,
    )
    return path


def _flight(clearance, *, jitter=0.0, constant_height=False, seed=0):
    """Flight fixes on north-south lines 100 m apart across the whole area."""

    rng = np.random.default_rng(seed)
    xs, ys = [], []
    for line in np.arange(LEFT + 10.0, LEFT + WIDTH * CELL, 100.0):
        along = np.arange(TOP - HEIGHT * CELL + 10.0, TOP, 5.0)
        xs.append(np.full(along.shape, line))
        ys.append(along)
    x = np.concatenate(xs)
    y = np.concatenate(ys)
    ground = _ground(x, y)
    if constant_height:
        altitude = np.full(x.shape, ground.max() + clearance)
    else:
        altitude = ground + clearance + rng.normal(0.0, jitter, size=x.shape)
    return x, y, altitude


def test_a_draped_flight_is_recognised_and_its_clearance_measured(reference_dem):
    x, y, altitude = _flight(100.0, jitter=5.0)
    measurement = drape_terrain.measure_drape(
        x, y, altitude, reference_dem_paths=[reference_dem], target_epsg=EPSG
    )
    assert measurement.draped
    assert measurement.median_clearance_m == pytest.approx(100.0, abs=2.0)
    assert measurement.spread_m < 10.0
    assert measurement.relief_m > 200.0
    assert abs(measurement.correlation) < 0.3


def test_retired_palsar_reference_cannot_drive_drape_measurement(reference_dem):
    with rasterio.open(reference_dem, "r+") as raster:
        raster.update_tags(product_id="ALOS_PALSAR_auxiliary_DEM")
    x, y, altitude = _flight(100.0)
    with pytest.raises(ValueError, match="PALSAR.*retired"):
        drape_terrain.measure_drape(
            x, y, altitude, reference_dem_paths=[reference_dem], target_epsg=EPSG
        )
    assert reference_dem.is_file()


def test_a_flight_at_constant_height_is_refused_as_a_terrain_source(reference_dem, tmp_path):
    """Holding one altitude over a ridge says nothing about the ridge."""

    x, y, altitude = _flight(100.0, constant_height=True)
    measurement = drape_terrain.measure_drape(
        x, y, altitude, reference_dem_paths=[reference_dem], target_epsg=EPSG
    )
    assert not measurement.draped
    assert "held a height" in measurement.reason
    assert measurement.correlation < -0.9

    with pytest.raises(ValueError, match="not flown draped"):
        drape_terrain.write_drape_terrain(
            x,
            y,
            altitude,
            tmp_path / "terrain.tif",
            reference_dem_paths=[reference_dem],
            target_epsg=EPSG,
        )


def test_the_recovered_surface_reproduces_ground_the_dem_never_saw(reference_dem, tmp_path):
    """The half with no DEM is the half that matters; it must come back close to the truth."""

    x, y, altitude = _flight(100.0, jitter=4.0)
    result = drape_terrain.write_drape_terrain(
        x,
        y,
        altitude,
        tmp_path / "terrain.tif",
        reference_dem_paths=[reference_dem],
        target_epsg=EPSG,
        cell_m=CELL,
    )
    assert result.cells_from_reference > 0
    assert result.cells_from_drape > 0

    eastern = LEFT + (WIDTH * CELL) * 0.75  # well beyond the DEM's eastern edge
    sample_x = np.full(20, eastern)
    sample_y = TOP - np.linspace(100.0, HEIGHT * CELL - 100.0, 20)
    with rasterio.open(result.path) as raster:
        recovered = np.array(
            [v[0] for v in raster.sample(np.column_stack([sample_x, sample_y]))], dtype=float
        )
    truth = _ground(sample_x, sample_y)
    assert np.isfinite(recovered).all()
    assert np.abs(recovered - truth).max() < 25.0


def test_a_compound_crs_dem_is_used_rather_than_skipped(tmp_path):
    """A photogrammetric DEM carries its vertical datum, and then has no EPSG code of its own."""

    columns, rows = np.meshgrid(np.arange(WIDTH // 2), np.arange(HEIGHT))
    x = LEFT + (columns + 0.5) * CELL
    y = TOP - (rows + 0.5) * CELL
    compound = (
        'COMPD_CS["WGS 84 / UTM zone 46N + Baltic 1977 height",'
        'PROJCS["WGS 84 / UTM zone 46N",GEOGCS["WGS 84",DATUM["WGS_1984",'
        'SPHEROID["WGS 84",6378137,298.257223563]],PRIMEM["Greenwich",0],'
        'UNIT["degree",0.0174532925199433]],PROJECTION["Transverse_Mercator"],'
        'PARAMETER["latitude_of_origin",0],PARAMETER["central_meridian",93],'
        'PARAMETER["scale_factor",0.9996],PARAMETER["false_easting",500000],'
        'PARAMETER["false_northing",0],UNIT["metre",1],AUTHORITY["EPSG","32646"]],'
        'VERT_CS["Baltic 1977 height",VERT_DATUM["Baltic 1977",2005],UNIT["metre",1],'
        'AXIS["Gravity-related height",UP],AUTHORITY["EPSG","5705"]]]'
    )
    path = tmp_path / "compound_dem.tif"
    _write_test_raster(
        path,
        width=WIDTH // 2,
        height=HEIGHT,
        count=1,
        dtype="float32",
        crs=compound,
        transform=from_origin(LEFT, TOP, CELL, CELL),
        nodata=-9999.0,
        values=_ground(x, y).astype("float32"),
        indexes=1,
    )

    with rasterio.open(path) as raster:
        assert raster.crs.to_epsg() is None, "this test is meaningless if the CRS resolves plainly"
        assert drape_terrain._horizontal_epsg(raster.crs) == EPSG

    flight_x, flight_y, altitude = _flight(100.0, jitter=4.0)
    measurement = drape_terrain.measure_drape(
        flight_x, flight_y, altitude, reference_dem_paths=[path], target_epsg=EPSG
    )
    assert measurement.readings > 100
    assert measurement.median_clearance_m == pytest.approx(100.0, abs=3.0)


def test_ground_nothing_flew_over_is_left_empty(reference_dem, tmp_path):
    """Past the fill distance there is no measurement, and terrain must not be invented."""

    x, y, altitude = _flight(100.0, jitter=3.0)
    result = drape_terrain.write_drape_terrain(
        x,
        y,
        altitude,
        tmp_path / "terrain.tif",
        reference_dem_paths=[],
        target_epsg=EPSG,
        cell_m=CELL,
        fill_distance_m=20.0,
        clearance_m=100.0,  # no DEM here to measure it against, so it is stated
    )
    with rasterio.open(result.path) as raster:
        band = raster.read(1, masked=True)
    # Lines are 100 m apart and the fill reaches one 20 m cell, so mid-line ground stays nodata.
    assert band.mask.any()


def test_a_flight_holding_its_clearance_exactly_is_a_drape(reference_dem):
    """Quantised or synthetic heights can hold the clearance to the centimetre or better.

    The clearance then has no variance, so its correlation with the ground is undefined; that is
    the ideal drape, not a failed one. A level flight over the same ridge is still refused.
    """

    x, y, _ = _flight(100.0)
    with rasterio.open(reference_dem) as raster:
        ground = np.array([v[0] for v in raster.sample(np.column_stack([x, y]))], dtype=float)
    covered = ground > -9000.0
    altitude = np.where(covered, ground + 100.0, _ground(x, y) + 100.0)

    exact = drape_terrain.measure_drape(
        x, y, altitude, reference_dem_paths=[reference_dem], target_epsg=EPSG
    )
    level = drape_terrain.measure_drape(
        x,
        y,
        np.full(x.shape, ground[covered].max() + 100.0),
        reference_dem_paths=[reference_dem],
        target_epsg=EPSG,
    )

    assert exact.draped, exact.reason
    assert exact.median_clearance_m == pytest.approx(100.0, abs=1e-6)
    assert exact.spread_m < 1e-6 and exact.relief_m > 200.0
    assert not level.draped


def test_terrain_measured_along_a_single_line_is_filled_along_it_and_no_further():
    """Measured cells in one row or column have no triangulation; the fill must not need one."""

    complete = np.array([[1.0, 2.0, 3.0]])
    filled, reachable = drape_terrain._fill_between(complete, limit_cells=2)
    np.testing.assert_array_equal(filled, complete)
    assert not reachable.any()

    line = np.full((7, 9), np.nan)
    line[3, [0, 4, 8]] = [0.0, 4.0, 8.0]
    filled, reachable = drape_terrain._fill_between(line, limit_cells=2)
    np.testing.assert_allclose(filled[3], np.arange(9.0))
    rows, columns = np.indices(line.shape)
    nearest = np.min([np.hypot(rows - 3, columns - column) for column in (0, 4, 8)], axis=0)
    assert np.isfinite(filled[nearest <= 2]).all()
    assert np.isnan(filled[nearest > 2]).all()


def test_a_single_flight_line_still_yields_its_terrain(tmp_path):
    along = np.arange(TOP - HEIGHT * CELL + 10.0, TOP, 5.0)
    x = np.full(along.shape, LEFT + 510.0)
    altitude = _ground(x, along) + 100.0
    result = drape_terrain.write_drape_terrain(
        x,
        along,
        altitude,
        tmp_path / "terrain.tif",
        target_epsg=EPSG,
        cell_m=CELL,
        clearance_m=100.0,
    )
    with rasterio.open(result.path) as raster:
        recovered = np.array(
            [v[0] for v in raster.sample(np.column_stack([x, along]))], dtype=float
        )
    assert np.abs(recovered - _ground(x, along)).max() < 5.0
