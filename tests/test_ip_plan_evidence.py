"""Scientific calibration, survey masking and multi-target geometry regressions."""

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import MultiPolygon, Point, box

from mining_pipeline.core.ip.consolidation import consolidated_lines
from mining_pipeline.core.ip.planning import PlanSettings, electrode_stations
from mining_pipeline.core.magnetics.tilt import tilt_grid
from mining_pipeline.core.remote_sensing.aster_spectral import (
    calibrate,
    spectral_indices,
    toa_reflectance,
)


@pytest.mark.parametrize("with_alpha", [False, True])
def test_rgb_preview_reads_colour_bands_and_preserves_transparency(tmp_path, with_alpha):
    from rasterio.enums import ColorInterp

    from mining_pipeline.products.ip_evidence import raster_preview

    rgb = np.tile(np.array([30, 90, 150], dtype="uint8")[:, None, None], (1, 2, 3))
    alpha = np.array([[255, 128, 0], [255, 255, 255]], dtype="uint8")
    path = tmp_path / "preview.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=3,
        height=2,
        count=4 if with_alpha else 3,
        dtype="uint8",
        crs="EPSG:32649",
        transform=from_origin(500000, 5100000, 1, 1),
    ) as ds:
        ds.write(rgb, indexes=(1, 2, 3))
        if with_alpha:
            ds.write(alpha, 4)
            ds.colorinterp = (
                ColorInterp.red,
                ColorInterp.green,
                ColorInterp.blue,
                ColorInterp.alpha,
            )
    image, bounds = raster_preview({"path": path, "kind": "rgb"})
    pixels = np.asarray(image)
    assert image.mode == "RGBA" and image.size == (3, 2)
    np.testing.assert_array_equal(pixels[1, :, :3], rgb[:, 1, :].T)
    np.testing.assert_array_equal(pixels[:, :, 3], alpha if with_alpha else np.full((2, 3), 255))
    assert bounds == (500000, 5099998, 500003, 5100000)


def test_aster_calibration_masks_saturation_and_applies_actual_offset():
    meta = {
        "INCL1": ".676",
        "OFFSET1": "-.676",
        "SOLARDIRECTION": "160, 40",
        "CALENDARDATE": "2002-09-27",
    }
    dn = np.array([0, 1, 2, 101, 254, 255], dtype=float)
    radiance = calibrate(dn, "1", meta)
    assert np.isnan(radiance[[0, 1, 5]]).all()
    np.testing.assert_allclose(radiance[[2, 3, 4]], [0.676, 67.6, 171.028], rtol=1e-6)
    reflectance = toa_reflectance(radiance, "1", meta)
    assert 0.17 < reflectance[3] < 0.19
    meta["INCL10"], meta["OFFSET10"] = ".006882", "-.006882"
    thermal = calibrate(np.array([1, 101, 4094, 4095]), "10", meta)
    assert thermal[1] == pytest.approx(0.6882)
    assert np.isnan(thermal[-1])


def test_spectral_absorption_and_tir_curvature_are_not_raw_dn_ratios():
    bands = {str(i): np.full((2, 2), 0.4) for i in range(1, 15)}
    bands["3N"] = bands["3"]
    bands["6"] = np.full((2, 2), 0.2)
    bands["11"] = np.full((2, 2), 0.8)
    indices = spectral_indices(bands)
    assert np.all(indices["SWIR_AlOH_Proxy"][0] == 2)
    np.testing.assert_allclose(indices["TIR_Quartz_Index"][0], 4)


@pytest.mark.parametrize("angle", [0, 45, 90])
def test_consolidation_crosses_all_collinear_targets_with_one_line(angle):
    theta = np.radians(angle)
    direction = np.array([np.sin(theta), np.cos(theta)])
    centers = [np.array([500000.0, 5100000.0]) + i * direction * 700 for i in range(4)]
    targets = gpd.GeoDataFrame(
        pd.DataFrame(
            {
                "target_id": ["A", "B", "C", "D"],
                "priority": [1, 2, 3, 4],
                "geometry": [Point(p).buffer(100) for p in centers],
            }
        ),
        geometry="geometry",
        crs=32646,
    )  # ty: ignore[no-matching-overload]
    licence = box(499000, 5099000, 504000, 5104000)
    lines, coverage = consolidated_lines(targets, licence, PlanSettings())
    assert len(lines) == 1
    assert lines.target_count.iloc[0] == 4
    assert set(coverage.target_id) == set("ABCD")
    assert np.all(coverage.crossing_m > 100)
    assert lines.within(licence).all()
    stations = electrode_stations(lines)
    assert stations.iloc[-1].geometry.distance(lines.iloc[0].geometry.boundary.geoms[-1]) < 1e-6


def test_consolidation_does_not_join_across_excluded_ground_or_ignore_parts():
    licence = box(499000, 5099000, 504000, 5104000).difference(
        box(501000, 5099000, 501300, 5104000)
    )
    targets = gpd.GeoDataFrame(
        pd.DataFrame(
            {
                "target_id": ["A"],
                "priority": [1],
                "geometry": [
                    MultiPolygon(
                        [Point(500000, 5101000).buffer(100), Point(502000, 5101000).buffer(100)]
                    )
                ],
            }
        ),
        geometry="geometry",
        crs=32646,
    )  # ty: ignore[no-matching-overload]
    lines, coverage = consolidated_lines(targets, licence, PlanSettings())
    assert len(lines) == 2
    assert coverage.component_id.nunique() == 2
    assert lines.within(licence).all()


@pytest.mark.parametrize("angle", [0, 45, 90])
def test_consolidation_length_cap_retains_every_target_and_valid_stations(angle):
    direction = np.array([np.sin(np.radians(angle)), np.cos(np.radians(angle))])
    centres = [np.array([500000.0, 5100000.0]) + i * direction * 1400 for i in range(4)]
    targets = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "target_id": list("ABCD"),
            "priority": [1, 2, 3, 4],
            "geometry": [Point(p).buffer(100) for p in centres],
        },
        geometry="geometry",
        crs=32646,
    )
    licence = box(498000, 5098000, 506500, 5106500)
    lines, coverage = consolidated_lines(targets, licence, PlanSettings(), maximum_length_m=2000)
    assert len(lines) >= 2
    assert lines.length.between(1000 - 1e-6, 2000 + 1e-6).all()
    assert set(coverage.target_id) == set("ABCD")
    assert lines.within(licence).all()
    for target in targets.itertuples():
        assert max(line.intersection(target.geometry).length for line in lines.geometry) >= 30
    stations = electrode_stations(lines)
    for line in lines.itertuples():
        points = stations[stations.line_id == line.line_id].geometry
        assert len(points) <= 41
        assert points.iloc[0].distance(Point(line.geometry.coords[0])) < 1e-6
        assert points.iloc[-1].distance(Point(line.geometry.coords[-1])) < 1e-6


def test_consolidation_distinguishes_length_cap_from_licence_clipping():
    targets = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"target_id": ["A"], "priority": [1], "geometry": [box(500000, 5100000, 503000, 5103000)]},
        geometry="geometry",
        crs=32646,
    )
    lines, _ = consolidated_lines(
        targets, box(498000, 5098000, 505000, 5105000), PlanSettings(), maximum_length_m=2000
    )
    assert not lines.boundary_limited.any()
    assert lines.length_limited.all()
    assert not lines.deep_aperture_at_target.any()


def test_tilt_retains_holes_and_uses_upward_positive_sign(tmp_path):
    n = 128
    x = np.arange(n) * 10.0
    field = np.tile(np.cos(2 * np.pi * x / 400), (n, 1)).astype("float32")
    field[45:55, 60:70] = -9999
    profile = {
        "driver": "GTiff",
        "width": n,
        "height": n,
        "count": 1,
        "dtype": "float32",
        "nodata": -9999,
        "crs": "EPSG:32646",
        "transform": from_origin(500000, 5100000, 10, 10),
    }
    source, destination = tmp_path / "field.tif", tmp_path / "tilt.tif"
    with rasterio.open(source, "w", **profile) as ds:
        ds.write(field, 1)
    tilt_grid(source, destination)
    with rasterio.open(destination) as ds:
        a = ds.read(1, masked=True)
    assert a.mask[45:55, 60:70].all()
    assert a.mask[:2].all()
    assert a[90, 40] < -70  # A positive anomaly decreases upward.
    assert a[90, 60] > 70
    assert a.count() > n * n * 0.8
