"""Repeatability and physical invariants for terrain interpretation kernels."""

from __future__ import annotations

import hashlib
import json
import shutil
from copy import copy
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from mining_pipeline.core.lineaments import LineamentParams, extract_lineaments
from mining_pipeline.core.terrain.hydrology import (
    HydrologyError,
    HydrologyParams,
    build_hydrology,
    find_whitebox,
)
from tests.helpers.rasters import write_raster as _write_test_raster


def _raster(path, values):
    _write_test_raster(
        path,
        count=1,
        height=values.shape[0],
        width=values.shape[1],
        dtype=values.dtype,
        nodata=-9999 if values.dtype.kind == "f" else None,
        crs="EPSG:32647",
        transform=from_origin(300000, 5100000, 12.5, 12.5),
        values=values,
        indexes=1,
    )
    return path


def _hillshades(tmp_path):
    rows, cols = np.mgrid[:200, :200]
    pattern = (abs(rows - cols) < 6) | (abs(rows + cols - 200) < 6) | ((rows // 30) % 2 == 0)
    values = np.full(rows.shape, 128, dtype="uint8")
    values[pattern] = 20
    return [_raster(tmp_path / f"hs_az{azimuth}.tif", values) for azimuth in (315, 45)]


def _optional_file_state(path):
    if not path.exists():
        return None
    return path.read_bytes(), path.stat().st_mtime_ns


def test_hough_repeats_the_same_geometries_and_records_an_explicit_seed(tmp_path):
    paths = _hillshades(tmp_path)
    runs = [extract_lineaments(paths) for _ in range(3)]
    assert len(runs[0]) > 0
    expected = sorted(runs[0].geometry.to_wkb())
    assert all(sorted(frame.geometry.to_wkb()) == expected for frame in runs[1:])
    assert all(frame["hough_seed"].eq(0).all() for frame in runs)
    assert all(frame["validation_status"].str.contains("Machine draft").all() for frame in runs)


def test_hough_seed_is_selectable_and_does_not_mutate_numpy_global_rng(tmp_path):
    paths = _hillshades(tmp_path)
    original = np.random.get_state()
    try:
        np.random.seed(318)
        before = np.random.get_state()
        first = extract_lineaments(paths, params=LineamentParams(hough_seed=721))
        second = extract_lineaments(paths, params=LineamentParams(hough_seed=721))
        after = np.random.get_state()
    finally:
        np.random.set_state(original)
    assert sorted(first.geometry.to_wkb()) == sorted(second.geometry.to_wkb())
    assert first["hough_seed"].eq(721).all()
    assert before[0] == after[0] and before[2:] == after[2:]
    np.testing.assert_array_equal(before[1], after[1])
    # NumPy integer scalars satisfy the runtime integral contract.
    other_seed = extract_lineaments(paths, params=LineamentParams(hough_seed=np.int64(0)))  # ty: ignore[invalid-argument-type]
    assert sorted(other_seed.geometry.to_wkb()) != sorted(first.geometry.to_wkb())


@pytest.mark.parametrize("value", [None, True, -1, 1.5, float("nan")])
def test_hough_rejects_unrecordable_or_invalid_seed(value):
    with pytest.raises(ValueError, match="seed"):
        LineamentParams(hough_seed=value)


def test_invalid_whitebox_executable_is_an_explicit_hydrology_failure(tmp_path):
    binary = tmp_path / "installation"
    binary.mkdir()
    (binary / "whitebox_tools.exe").write_bytes(b"invalid executable")
    tool = SimpleNamespace(exe_path=str(binary), exe_name="whitebox_tools.exe")
    source = _raster(tmp_path / "dem.tif", np.ones((20, 20), dtype="float32"))
    with pytest.raises(HydrologyError, match="WhiteboxTools.*initialization"):
        build_hydrology(source, tmp_path / "work", wbt=tool)
    assert not list((tmp_path / "work").glob(".whitebox-*"))


@pytest.mark.xdist_group("whitebox")
@pytest.mark.skipif(find_whitebox() is None, reason="WhiteboxTools executable unavailable")
@pytest.mark.parametrize("settings_present", [False, True], ids=["fresh", "configured"])
def test_hydrology_repeats_equal_pit_routing_without_mutating_shared_installation(
    tmp_path, settings_present
):
    installed_tool = find_whitebox()
    installation = tmp_path / "shared-installation"
    installation.mkdir()
    installed_directory = Path(installed_tool.exe_path)
    installed_settings = installed_directory / "settings.json"
    installed_settings_original = _optional_file_state(installed_settings)
    installed_binary = installed_directory / installed_tool.exe_name
    installed_binary_original = (
        hashlib.sha256(installed_binary.read_bytes()).hexdigest(),
        installed_binary.stat().st_mtime_ns,
    )
    shutil.copy2(installed_binary, installation)
    for library in installed_directory.glob("*.dll"):
        shutil.copy2(library, installation / library.name)
    if settings_present:
        (installation / "settings.json").write_text(
            json.dumps({"max_procs": 3, "verbose_mode": True, "working_directory": "untouched"}),
            encoding="utf-8",
        )
    tool = copy(installed_tool)
    tool.exe_path = str(installation)
    settings = Path(tool.exe_path) / "settings.json"
    original = _optional_file_state(settings)
    original_exe_path = tool.exe_path
    rows, cols = np.mgrid[:120, :120]
    values = (
        1000
        + np.floor((rows - 60) ** 2 / 200 + (cols - 60) ** 2 / 200)
        + np.random.default_rng(721).integers(0, 3, rows.shape)
    ).astype("float32")
    values[0, :] = values[-1, :] = values[:, 0] = values[:, -1] = 1000
    source = _raster(tmp_path / "pits.tif", values)
    snapshots = []
    for repeat in range(3):
        workdir = tmp_path / f"run-{repeat}"
        frames = build_hydrology(
            source,
            workdir,
            wbt=tool,
            params=HydrologyParams(stream_threshold_cells=10, min_basin_area_ha=0),
        )
        arrays = []
        for filename in ("dem_filled.tif", "d8_pointer.tif", "flow_accum.tif", "basins.tif"):
            with rasterio.open(workdir / filename) as dataset:
                arrays.append(dataset.read(1))
        assert np.all(arrays[0] >= values)
        assert arrays[0].max() <= values.max() + 1
        snapshots.append(arrays)
        for frame in frames:
            execution = frame.attrs["hydrology_execution"]
            assert execution["max_procs"] == 1
            assert (
                execution["binary_sha256"]
                == hashlib.sha256(
                    (Path(original_exe_path) / tool.exe_name).read_bytes()
                ).hexdigest()
            )
            assert frame["routing_max_procs"].eq(1).all()
        record = json.loads((workdir / "hydrology_execution.json").read_text(encoding="utf-8"))
        assert record["max_procs"] == 1
        assert _optional_file_state(settings) == original
        assert tool.exe_path == original_exe_path
        assert _optional_file_state(installed_settings) == installed_settings_original
        assert (
            hashlib.sha256(installed_binary.read_bytes()).hexdigest(),
            installed_binary.stat().st_mtime_ns,
        ) == installed_binary_original
        assert Path(installed_tool.exe_path) == installed_directory
    for arrays in snapshots[1:]:
        for first, second in zip(snapshots[0], arrays, strict=True):
            np.testing.assert_array_equal(first, second)


@pytest.mark.xdist_group("whitebox")
@pytest.mark.skipif(find_whitebox() is None, reason="WhiteboxTools executable unavailable")
def test_reproducible_hydrology_preserves_analytical_southward_plane(tmp_path):
    rows, _ = np.mgrid[:40, :40]
    values = (1200 - rows).astype("float32")
    source = _raster(tmp_path / "southward.tif", values)
    workdir = tmp_path / "routing"
    build_hydrology(
        source,
        workdir,
        wbt=find_whitebox(),
        params=HydrologyParams(stream_threshold_cells=5, min_basin_area_ha=0),
    )
    with rasterio.open(workdir / "dem_filled.tif") as dataset:
        np.testing.assert_array_equal(dataset.read(1), values)
    with rasterio.open(workdir / "d8_pointer.tif") as dataset:
        # Whitebox's documented clockwise power-of-two code 8 is south. A unit row
        # drop is steeper south than on either diagonal, independently of the solver.
        np.testing.assert_array_equal(dataset.read(1)[1:-1, 1:-1], np.full((38, 38), 8))
