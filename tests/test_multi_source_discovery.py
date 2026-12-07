"""A campaign delivered in several folders: files read once, derived copies and archives skipped."""

from __future__ import annotations

import shutil

import pytest

from mining_pipeline.core.datasets.paths import as_roots
from mining_pipeline.core.interpretation import delivered_vectors
from mining_pipeline.core.magnetics import acquisition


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
    assert as_roots(None) == () and as_roots(str(operator)) == (operator,)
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
