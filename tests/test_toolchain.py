from __future__ import annotations

import numpy as np
import pytest
from pyproj import CRS

from mining_pipeline.core import toolchain
from mining_pipeline.core.terrain import drone_survey


def test_gdal_override_accepts_a_directory_and_can_be_disabled(tmp_path, monkeypatch):
    executable = tmp_path / "gdalwarp.exe"
    executable.write_bytes(b"stub")
    monkeypatch.setenv("MINING_PIPELINE_GDAL_BIN", str(tmp_path))
    assert toolchain.find_gdalwarp() == executable.resolve()

    monkeypatch.setenv("MINING_PIPELINE_GDAL_BIN", "")
    assert toolchain.find_gdalwarp() is None


def test_qgis_override_resolves_the_batch_launcher(tmp_path, monkeypatch):
    executable = tmp_path / "qgis_process-qgis.bat"
    executable.write_bytes(b"@echo off\r\n")
    monkeypatch.setenv("MINING_PIPELINE_QGIS_BIN", str(tmp_path))
    assert toolchain.find_qgis_process() == executable.resolve()


def test_installed_pdal_independently_verifies_a_las_header(tmp_path):
    executable = toolchain.find_pdal()
    if executable is None:
        pytest.skip("PDAL is not installed")

    import laspy

    path = tmp_path / "cloud.las"
    header = laspy.LasHeader(point_format=3, version="1.2")
    header.add_crs(CRS.from_epsg(32647))
    data = laspy.LasData(header)
    data.x = np.array([314_000.0, 314_001.0, 314_002.0])
    data.y = np.array([5_096_000.0, 5_096_001.0, 5_096_002.0])
    data.z = np.array([1_100.0, 1_101.0, 1_102.0])
    data.classification = np.array([2, 2, 5], dtype="uint8")
    data.write(path)

    direct = drone_survey.inspect_las(path, tmp_path)
    independent = drone_survey.inspect_las_with_pdal(path, executable=executable)

    assert independent.point_count == 3
    assert independent.crs_authority == "EPSG:32647"
    assert drone_survey.pdal_discrepancies(direct, independent) == ()


def test_installed_qgis_and_gdal_versions_are_readable():
    found = {item.name: item for item in toolchain.inventory()}
    if "qgis_process" not in found or "gdalinfo" not in found:
        pytest.skip("QGIS/GDAL toolchain is not installed")
    assert found["qgis_process"].version.startswith("QGIS ")
    assert found["gdalinfo"].version.startswith("GDAL ")
