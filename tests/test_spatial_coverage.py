"""Raster coverage preserves outer pixel support through affine and CRS transforms."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from affine import Affine
from pyproj import Transformer
from shapely.geometry import Point, Polygon, box
from shapely.ops import transform as transform_geometry

from mining_pipeline.core.spatial.coverage import (
    COVERAGE_COLUMNS,
    CoverageEntry,
    coverage_index,
    raster_coverage,
)
from tests.helpers.rasters import write_raster as _write_test_raster


def _write_raster(path: Path, transform: Affine, *, epsg: int | None = 32649) -> Path:
    _write_test_raster(
        path,
        width=10,
        height=20,
        count=1,
        dtype="uint8",
        crs=f"EPSG:{epsg}" if epsg is not None else None,
        transform=transform,
        values=np.ones((20, 10), dtype="uint8"),
        indexes=1,
    )
    return path


@pytest.mark.parametrize(
    "transform, corners, expected_area",
    [
        (
            Affine(2, 0, 500_000, 0, -3, 5_500_000),
            [
                (500_000, 5_500_000),
                (500_020, 5_500_000),
                (500_020, 5_499_940),
                (500_000, 5_499_940),
            ],
            1200,
        ),
        (
            Affine(2, 0, 500_000, 0, 3, 5_500_000),
            [
                (500_000, 5_500_000),
                (500_020, 5_500_000),
                (500_020, 5_500_060),
                (500_000, 5_500_060),
            ],
            1200,
        ),
        (
            Affine(2, 0.4, 500_000, 0.7, -3, 5_500_000),
            [
                (500_000, 5_500_000),
                (500_020, 5_500_007),
                (500_028, 5_499_947),
                (500_008, 5_499_940),
            ],
            1256,
        ),
    ],
    ids=["north-up", "south-up", "rotated-and-sheared"],
)
def test_same_crs_coverage_matches_outer_pixel_corners_and_area(
    tmp_path, transform, corners, expected_area
):
    path = _write_raster(tmp_path / "source.tif", transform)

    result = raster_coverage(CoverageEntry("survey", "dem", path), target_epsg=32649)

    assert result is not None
    geometry = result["geometry"]
    assert isinstance(geometry, Polygon)
    expected = Polygon(corners)
    assert geometry.is_valid
    assert geometry.area == pytest.approx(expected_area, abs=1e-6)
    assert geometry.symmetric_difference(expected).area < 1e-6
    assert all(geometry.buffer(1e-8).covers(Point(corner)) for corner in corners)
    assert result["native_epsg"] == 32649
    assert result["declared_crs_matches_target"] is True
    assert (result["width_px"], result["height_px"], result["band_count"]) == (10, 20, 1)


def test_nonlinear_reprojection_retains_source_corners_and_curved_edges(tmp_path):
    path = _write_raster(
        tmp_path / "geographic.tif", Affine(0.04, 0, 110.1, 0, -0.02, 49.4), epsg=4326
    )
    project = Transformer.from_crs(4326, 32649, always_xy=True).transform
    source = box(110.1, 49.0, 110.5, 49.4)
    reference = transform_geometry(project, source.segmentize(0.0002))

    result = raster_coverage(CoverageEntry("survey", "satellite", path), target_epsg=32649)

    assert result is not None
    geometry = result["geometry"]
    assert isinstance(geometry, Polygon)
    assert geometry.is_valid
    assert all(
        geometry.buffer(0.001).covers(Point(project(*corner)))
        for corner in [(110.1, 49.0), (110.5, 49.0), (110.5, 49.4), (110.1, 49.4)]
    )
    # This 0.4-degree Mongolian extent has kilometre-scale pixels; one metre bounds the
    # approximation against an independently densified boundary, not every possible CRS.
    assert geometry.boundary.hausdorff_distance(reference.boundary) < 1.0
    assert geometry.area == pytest.approx(reference.area, rel=1e-5)
    assert result["pixel_size_m"] == 0.0
    assert result["pixel_size_native"] == 0.04
    assert result["declared_crs_matches_target"] is False


@pytest.mark.parametrize("unreadable", ["missing", "corrupt", "missing-crs"])
def test_unreadable_or_undeclared_rasters_have_no_invented_footprint(tmp_path, unreadable):
    path = tmp_path / "source.tif"
    if unreadable == "corrupt":
        path.write_bytes(b"not a raster")
    elif unreadable == "missing-crs":
        _write_raster(path, Affine(2, 0, 500_000, 0, -3, 5_500_000), epsg=None)
    entry = CoverageEntry("survey", "dem", path)

    assert raster_coverage(entry, target_epsg=32649) is None
    index = coverage_index([entry], target_epsg=32649)

    assert index.empty
    assert list(index.columns) == COVERAGE_COLUMNS
    assert index.crs.to_epsg() == 32649


def test_coverage_index_keeps_readable_source_identity_and_excludes_missing_input(tmp_path):
    path = _write_raster(tmp_path / "source.tif", Affine(2, 0, 500_000, 0, -3, 5_500_000))
    index = coverage_index(
        [
            CoverageEntry("observed", "dem", path, source_scale="1:50,000", note="source extent"),
            CoverageEntry("missing", "dem", tmp_path / "missing.tif"),
        ],
        target_epsg=32649,
    )

    assert index.crs.to_epsg() == 32649
    assert index["dataset_id"].tolist() == ["observed"]
    assert index["filename"].tolist() == [path.name]
    assert index["source_scale"].tolist() == ["1:50,000"]
    assert index["note"].tolist() == ["source extent"]
    assert index.geometry.iloc[0].area == pytest.approx(1200, abs=1e-6)


def test_invalid_target_crs_is_reported_instead_of_empty_coverage(tmp_path):
    path = _write_raster(tmp_path / "source.tif", Affine(2, 0, 500_000, 0, -3, 5_500_000))

    from pyproj.exceptions import CRSError

    with pytest.raises(CRSError):
        coverage_index([CoverageEntry("survey", "dem", path)], target_epsg=-1)


@pytest.mark.parametrize(
    "transform, epsg",
    [
        (Affine(2, 4, 500_000, 3, 6, 5_500_000), 32649),
        (Affine(2, 0, float("nan"), 0, -3, 5_500_000), 32649),
        (Affine(float("inf"), 0, 500_000, 0, -3, 5_500_000), 32649),
        (Affine(1, 0, 1e20, 0, -1, 1e20), 32649),
        (Affine(0.01, 0, 110, 0, -0.01, 100), 4326),
    ],
    ids=["singular", "nan-coordinate", "infinite-scale", "collapsed-precision", "invalid-latitude"],
)
def test_readable_raster_with_invalid_georeferencing_reports_source_instead_of_coverage(
    tmp_path, transform, epsg
):
    path = _write_raster(tmp_path / "source.tif", transform, epsg=epsg)
    entry = CoverageEntry("survey", "dem", path)

    with pytest.raises(ValueError, match=r"survey.*source\.tif") as caught:
        raster_coverage(entry, target_epsg=32649)

    if epsg == 4326:
        from pyproj.exceptions import ProjError

        assert isinstance(caught.value.__cause__, ProjError)
        assert str(caught.value.__cause__) in str(caught.value)

    with pytest.raises(ValueError, match=r"survey.*source\.tif"):
        coverage_index([entry], target_epsg=32649)
