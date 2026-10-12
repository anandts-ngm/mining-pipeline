"""The known external worker race can recover without hiding other failures."""

from __future__ import annotations

import hashlib
import json
import shutil
from contextlib import contextmanager
from pathlib import Path

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from mining_pipeline.core.terrain import hydrology
from tests.helpers.rasters import write_raster as _write_test_raster


@pytest.fixture
def valley(tmp_path):
    rows, cols = np.mgrid[:100, :100]
    values = (abs(cols - 50) * 2 + rows * 0.5).astype("float32")
    path = tmp_path / "valley.tif"
    _write_test_raster(
        path,
        height=100,
        width=100,
        count=1,
        dtype="float32",
        crs="EPSG:32647",
        transform=from_origin(300000, 5100000, 12.5, 12.5),
        values=values,
        indexes=1,
    )
    return path, values


def inject_fill(monkeypatch, failure, count, method="fill_depressions", success=None):
    original = hydrology._isolated_whitebox
    calls = []

    @contextmanager
    def wrapped(tool, workdir):
        with original(tool, workdir) as (isolated, execution):
            fill = getattr(isolated, method)

            def injected(source, destination):
                calls.append(
                    (source, destination, hashlib.sha256(Path(source).read_bytes()).hexdigest())
                )
                if len(calls) <= count:
                    return failure(isolated, Path(destination))
                if success is not None:
                    return success(source, destination)
                return fill(source, destination)

            setattr(isolated, method, injected)
            yield isolated, execution

    monkeypatch.setattr(hydrology, "_isolated_whitebox", wrapped)
    return calls


def known_race(tool, _destination):
    tool.default_callback(
        "thread 'main' panicked at whitebox-tools-app/fill_depressions.rs:368:23:"
    )
    tool.default_callback("Error unwrapping 'output'")
    return 101


def other_panic(tool, _destination):
    tool.default_callback("thread 'main' panicked at whitebox-tools-app/d8_pointer.rs:368:23:")
    tool.default_callback("Error unwrapping 'output'")
    return 101


@pytest.mark.xdist_group("whitebox")
@pytest.mark.skipif(
    hydrology.find_whitebox() is None, reason="WhiteboxTools executable unavailable"
)
def test_fill_worker_race_retries_identical_inputs_and_preserves_analytical_valley(
    monkeypatch, valley, tmp_path
):
    source, values = valley

    def analytical_fill(source, destination):
        # This valley has no pits, so its exact filled solution equals the input.
        # A real external call could hit the same race after both injected failures.
        shutil.copyfile(source, destination)
        return 0

    calls = inject_fill(monkeypatch, known_race, count=2, success=analytical_fill)
    work = tmp_path / "work"
    frames = hydrology.build_hydrology(
        source,
        work,
        wbt=hydrology.find_whitebox(),
        params=hydrology.HydrologyParams(stream_threshold_cells=50),
    )
    assert len(calls) == 3
    assert calls[0] == calls[1] == calls[2]
    with rasterio.open(work / "dem_filled.tif") as dataset:
        np.testing.assert_array_equal(dataset.read(1), values)
    assert all(len(frame) > 0 for frame in frames)
    record = json.loads((work / "hydrology_execution.json").read_text())
    fill_attempts = [
        entry for entry in record["tool_attempts"] if entry["tool"] == "FillDepressions"
    ]
    assert [entry["exit_code"] for entry in fill_attempts] == [101, 101, 0]
    assert all(
        "Error unwrapping 'output'" in "\n".join(entry["diagnostics"])
        for entry in fill_attempts[:2]
    )
    assert record["execution_outcome"] == "completed"


@pytest.mark.parametrize(
    "failure,count,expected_calls",
    [
        pytest.param(known_race, 5, 3, id="bounded-known-panic"),
        pytest.param(lambda tool, destination: 101, 1, 1, id="unidentified-panic"),
        pytest.param(lambda tool, destination: 1, 1, 1, id="ordinary-tool-error"),
        pytest.param(lambda tool, destination: 0, 1, 1, id="missing-success-output"),
        pytest.param(other_panic, 1, 1, id="different-panic-location"),
    ],
)
@pytest.mark.xdist_group("whitebox")
@pytest.mark.skipif(
    hydrology.find_whitebox() is None, reason="WhiteboxTools executable unavailable"
)
def test_fill_failures_remain_visible_and_bounded(
    monkeypatch, valley, tmp_path, failure, count, expected_calls
):
    source, _ = valley
    calls = inject_fill(monkeypatch, failure, count)
    work = tmp_path / "work"
    with pytest.raises(hydrology.HydrologyError, match="FillDepressions failed") as raised:
        hydrology.build_hydrology(source, work, wbt=hydrology.find_whitebox())
    assert len(calls) == expected_calls
    assert not (work / "dem_filled.tif").exists()
    record = json.loads((work / "hydrology_execution.json").read_text())
    assert record["execution_outcome"] == "failed"
    assert len(record["tool_attempts"]) == expected_calls
    if failure is known_race:
        assert str(raised.value).count("Error unwrapping 'output'") == expected_calls


@pytest.mark.xdist_group("whitebox")
@pytest.mark.skipif(
    hydrology.find_whitebox() is None, reason="WhiteboxTools executable unavailable"
)
def test_known_panic_with_existing_output_is_not_retried(monkeypatch, valley, tmp_path):
    def partial_output(tool, destination):
        destination.write_bytes(b"partial output")
        return known_race(tool, destination)

    source, _ = valley
    calls = inject_fill(monkeypatch, partial_output, count=1)
    with pytest.raises(hydrology.HydrologyError, match="output_present=True"):
        hydrology.build_hydrology(source, tmp_path / "work", wbt=hydrology.find_whitebox())
    assert len(calls) == 1


@pytest.mark.xdist_group("whitebox")
@pytest.mark.skipif(
    hydrology.find_whitebox() is None, reason="WhiteboxTools executable unavailable"
)
def test_fill_panic_text_from_another_tool_is_not_retried(monkeypatch, valley, tmp_path):
    source, _ = valley
    calls = inject_fill(monkeypatch, known_race, count=1, method="d8_pointer")
    with pytest.raises(hydrology.HydrologyError, match="D8Pointer failed"):
        hydrology.build_hydrology(source, tmp_path / "work", wbt=hydrology.find_whitebox())
    assert len(calls) == 1


@pytest.mark.xdist_group("whitebox")
@pytest.mark.skipif(
    hydrology.find_whitebox() is None, reason="WhiteboxTools executable unavailable"
)
def test_fill_sdk_exception_is_not_retried_and_is_recorded(monkeypatch, valley, tmp_path):
    def failed_sdk(_tool, _destination):
        raise OSError("external binary unavailable")

    source, _ = valley
    calls = inject_fill(monkeypatch, failed_sdk, count=1)
    work = tmp_path / "work"
    with pytest.raises(hydrology.HydrologyError, match="raised OSError"):
        hydrology.build_hydrology(source, work, wbt=hydrology.find_whitebox())
    assert len(calls) == 1
    record = json.loads((work / "hydrology_execution.json").read_text())
    assert record["execution_outcome"] == "failed"
    assert record["tool_attempts"][0]["error"] == "OSError: external binary unavailable"
