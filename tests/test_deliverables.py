"""Delivered raster and point-cloud metadata retain physical CRS identities."""

from pathlib import Path

import pytest

from mining_pipeline.engine.publication import deliverables
from tests.helpers.rasters import write_raster as _write_test_raster


def test_point_cloud_crs_is_read_from_las_header(tmp_path: Path):
    import laspy
    import numpy as np
    from pyproj import CRS

    path = tmp_path / "Cloud_v01.las"
    header = laspy.LasHeader(point_format=3, version="1.4")
    header.add_crs(CRS.from_epsg(32647))
    cloud = laspy.LasData(header)
    cloud.x = np.array([500000.0])
    cloud.y = np.array([5000000.0])
    cloud.z = np.array([1200.0])
    cloud.write(str(path))

    assert deliverables.crs_of(path) == "EPSG:32647"


def test_compound_raster_crs_uses_its_horizontal_epsg(tmp_path: Path):
    import numpy as np
    from pyproj import CRS
    from pyproj.crs import CompoundCRS
    from rasterio.transform import from_origin

    path = tmp_path / "Orthomosaic_v01.tif"
    compound = CompoundCRS(
        "WGS 84 / UTM zone 47N + Baltic 1977 height",
        [CRS.from_epsg(32647), CRS.from_epsg(5705)],
    )
    _write_test_raster(
        path,
        height=2,
        width=2,
        count=1,
        dtype="uint8",
        crs=compound.to_wkt(),
        transform=from_origin(322_000, 5_091_000, 1, 1),
        values=np.ones((2, 2), dtype="uint8"),
        indexes=1,
    )

    assert deliverables.crs_of(path) == "EPSG:32647"


@pytest.mark.parametrize("suffix", [".csv", ".xlsx", ".tif", ".vrt", ".pdf", ".las"])
def test_readability_rejects_empty_and_corrupt_structured_payloads(tmp_path: Path, suffix):
    path = tmp_path / ("broken" + suffix)
    path.write_bytes(b"")
    item = deliverables.CollectedFile("data/06", path)
    assert deliverables.readability_findings([item])
    path.write_bytes(b"not a structured binary format")
    if suffix != ".csv":
        assert deliverables.readability_findings([item])
