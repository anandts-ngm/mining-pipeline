"""A campaign delivered in several folders: files read once, derived copies and archives skipped."""

from __future__ import annotations

import shutil

import numpy as np
import pytest

from mining_pipeline.core.drilling import historical_workings
from mining_pipeline.core.interpretation import delivered_vectors
from mining_pipeline.core.magnetics import acquisition
from tests.helpers.rasters import write_raster as _write_test_raster


def _write(path, payload: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return path


def _gpkg(path, offset=0.0):
    import geopandas as gpd
    from shapely.geometry import box

    path.parent.mkdir(parents=True, exist_ok=True)
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"kind": ["solid"]}, geometry=[box(offset, 0, offset + 100, 100)], crs="EPSG:32649"
    )
    frame.to_file(path, layer="anomaly", driver="GPKG")
    return path


def _tif(path, value):
    from rasterio.transform import from_origin

    path.parent.mkdir(parents=True, exist_ok=True)
    _write_test_raster(
        path,
        width=4,
        height=4,
        count=1,
        dtype="uint8",
        crs="EPSG:32649",
        transform=from_origin(600_000.0, 5_000_000.0, 10.0, 10.0),
        values=np.full((4, 4), value, dtype="uint8"),
        indexes=1,
    )
    return path


def test_campaign_files_are_read_once_across_roots(tmp_path):
    operator = tmp_path / "zuun"
    contractor = tmp_path / "kheseg_uul"
    flight = b"MAGARROW" * 512
    first = _write(operator / "2026.09.05" / "SRVY0-ACQU1.magdata", flight)
    # The contractor's archive holds the same flight under another name, plus a new one.
    _write(
        contractor / "raw_canonical" / "Raw data" / "2026.09.05" / "SRVY0-ACQU1 (1).magdata", flight
    )
    second = _write(contractor / "2026.09.06" / "SRVY0-ACQU2.magdata", b"MAGARROW" * 400)
    # A levelled copy of a rover file in a derived-data folder is not a second reading.
    corrected = _write(
        contractor / "raw_canonical" / "Correcd Data" / "0806" / "Walk_006.txt", b"x\n" * 40
    )

    inputs = acquisition.discover_campaign([operator, contractor])
    assert inputs.roots == (operator, contractor) and inputs.root == operator
    assert set(inputs.survey) == {first, second}
    assert inputs.duplicates == (
        contractor / "raw_canonical" / "Raw data" / "2026.09.05" / "SRVY0-ACQU1 (1).magdata",
    )
    assert corrected in inputs.ignored
    # A single folder still works as before, as a path.
    assert acquisition.discover_campaign(operator).survey == (first,)
    assert acquisition.as_roots(None) == () and acquisition.as_roots(str(operator)) == (operator,)
    with pytest.raises(Exception, match="does not exist"):
        acquisition.discover_campaign([operator, tmp_path / "missing"])


def test_delivered_interpretation_stays_near_the_top_or_in_geophysics_folders(tmp_path):
    operator = tmp_path / "zuun"
    contractor = tmp_path / "kheseg_uul"
    _write(operator / "2026.09.05" / "SRVY0-ACQU1.magdata", b"m" * 64)
    top = _gpkg(operator / "HesegUul_magnetic_anomaly.gpkg")
    duplicate = contractor / "HesegUul_magnetic_anomaly.gpkg"
    duplicate.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(top, duplicate)
    buried = _gpkg(
        contractor
        / "raw_canonical"
        / "1. Mapping & Sampling"
        / "Daily_points"
        / "Return"
        / "day.gpkg",
        offset=500.0,
    )
    geophysics = _gpkg(
        contractor / "raw_canonical" / "2. Geophysics" / "Skarn" / "bodies.gpkg", offset=900.0
    )

    found = delivered_vectors.discover_delivered_vectors([operator, contractor])
    assert top in found and geophysics in found
    assert duplicate not in found and buried not in found


def test_historical_maps_need_a_historical_path_and_are_read_once(tmp_path):
    operator = tmp_path / "zuun"
    contractor = tmp_path / "kheseg_uul"
    report_map = _tif(operator / "F3694_historical_workings" / "fact_map_1982" / "171.tif", 7)
    archive_copy = (
        contractor / "raw_canonical" / "0. Raw_Data" / "3694" / "Georeferenced" / "171.tif"
    )
    archive_copy.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(report_map, archive_copy)
    contractor_grid = _tif(contractor / "raw_canonical" / "Skarn Map" / "Tiff" / "RTP.tif", 9)

    found = historical_workings.discover_sources([operator, contractor])
    assert found["maps"] == [report_map]
    assert contractor_grid not in found["maps"]


def test_registered_historical_identity_precedes_unregistered_duplicate(tmp_path):
    archive = tmp_path / "a_archive"
    registered_root = tmp_path / "z_current"
    declared = _tif(registered_root / "declared.tif", 7)
    duplicate = archive / "fact_map_1982" / declared.name
    duplicate.parent.mkdir(parents=True)
    shutil.copyfile(declared, duplicate)

    found = historical_workings.discover_sources(
        [archive, registered_root],
        registered_sources=[{"path": str(declared), "resolution_status": "resolved"}],
    )

    assert found["maps"] == [declared]
