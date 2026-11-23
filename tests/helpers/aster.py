"""Shared synthetic fixtures for aster tests."""

from __future__ import annotations

import json
import subprocess

import numpy as np
import pytest
from rasterio.transform import from_origin
from shapely.geometry import box

from mining_pipeline.core.remote_sensing import aster_spectral
from tests.helpers.rasters import write_raster as _write_test_raster


@pytest.fixture
def spectral_scene(tmp_path, monkeypatch):
    return synthetic_scene(tmp_path, monkeypatch)


def synthetic_scene(
    tmp_path, monkeypatch, *, origin=(600030, 5100030), crs=32649, missing_columns=None
):
    """A 360 m square ASTER L1B acquisition of 2003, every band at one value but its first
    pixel. ``missing_columns`` maps a telescope (``VNIR``, ``SWIR``, ``TIR``) to the columns of
    its grid that its swath does not cover."""

    missing_columns = missing_columns or {}
    source = tmp_path / "scene.hdf"
    source.write_bytes(b"independent analytical ASTER radiometry fixture")
    metadata = {"CALENDARDATE": "2003-01-04", "SOLARDIRECTION": "100,90"}
    for band in ("1", "2", "3N", "4", "5", "6", "7", "8", "9"):
        metadata["INCL" + band] = "5"
        metadata["OFFSET" + band] = "-5"
    for band in ("10", "11", "12", "13", "14"):
        metadata["INCL" + band] = "0.1"
        metadata["OFFSET" + band] = "-0.1"
    info, warp = tmp_path / "gdalinfo.exe", tmp_path / "gdalwarp.exe"
    info.write_bytes(b"controlled GDALinfo fixture executable identity")
    warp.write_bytes(b"controlled GDALwarp fixture executable identity")
    monkeypatch.setattr(aster_spectral.toolchain, "find_gdalinfo", lambda: info)
    monkeypatch.setattr(aster_spectral.toolchain, "find_gdalwarp", lambda: warp)

    def supplied_gdal_output(command, **kwargs):
        if command[1] == "-json":
            return subprocess.CompletedProcess(
                command, 0, stdout=json.dumps({"metadata": {"": metadata}})
            )
        resolution = int(command[command.index("-tr") + 1])
        height = width = 360 // resolution
        values = np.full((height, width), 21, dtype="uint16")
        values[0, 0] = 0
        telescope = command[-2].split(":")[-2].removesuffix("_Swath")
        if telescope in missing_columns:
            values[:, missing_columns[telescope]] = 0
        _write_test_raster(
            command[-1],
            height=height,
            width=width,
            count=1,
            dtype="uint16",
            crs=crs,
            transform=from_origin(origin[0], origin[1], resolution, resolution),
            nodata=0,
            values=values,
            indexes=1,
        )
        return subprocess.CompletedProcess(command, 0, stdout="")

    monkeypatch.setattr(aster_spectral.subprocess, "run", supplied_gdal_output)
    return source, box(origin[0], origin[1] - 360, origin[0] + 360, origin[1])
