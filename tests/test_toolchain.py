from __future__ import annotations

import pytest

from mining_pipeline.core import toolchain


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


def test_installed_qgis_and_gdal_versions_are_readable():
    found = {item.name: item for item in toolchain.inventory()}
    if "qgis_process" not in found or "gdalinfo" not in found:
        pytest.skip("QGIS/GDAL toolchain is not installed")
    assert found["qgis_process"].version.startswith("QGIS ")
    assert found["gdalinfo"].version.startswith("GDAL ")
