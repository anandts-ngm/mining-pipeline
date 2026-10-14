"""GPU execution preserves optical masks and original thermal arithmetic."""

import importlib
import os

import numpy as np
import pytest

from mining_pipeline.core.remote_sensing import aster_spectral, gpu


def _bands(dtype=np.float32):
    generator = np.random.default_rng(981)
    result = {
        key: generator.uniform(0.1, 0.4, size=(19, 23)).astype(dtype)
        for key in aster_spectral.BANDS
    }
    result["1"][0, :5] = [2, 0, -1, np.nan, np.inf]
    result["2"][0, :5] = [4, 3, 3, 3, 3]
    return result


def _equal(observed, expected):
    assert list(observed) == list(expected)
    for name in expected:
        assert observed[name][1:] == expected[name][1:]
        assert np.array_equal(observed[name][0], expected[name][0], equal_nan=True)


def _missing_cupy(monkeypatch):
    original = importlib.import_module

    def load(name, *args, **kwargs):
        if name == "cupy":
            raise ModuleNotFoundError("independent test environment has no CUDA extra")
        return original(name, *args, **kwargs)

    monkeypatch.setattr(gpu.importlib, "import_module", load)


def test_cpu_preserves_float64_arithmetic_without_importing_gpu(monkeypatch):
    _missing_cupy(monkeypatch)
    bands = _bands(np.float64)
    result, identity = gpu.compute_spectral_indices(
        bands, evaluator=aster_spectral.spectral_indices, backend="cpu"
    )
    _equal(result, aster_spectral.spectral_indices(bands))
    assert identity["selected_backend"] == "cpu"
    assert identity["gpu_telescopes"] == []
    assert "fallback_reason" not in identity


def test_auto_missing_gpu_records_supported_cpu_fallback(monkeypatch):
    _missing_cupy(monkeypatch)
    monkeypatch.setattr(gpu, "AUTO_MIN_OPTICAL_PIXELS", 0)
    bands = _bands()
    result, identity = gpu.compute_spectral_indices(
        bands, evaluator=aster_spectral.spectral_indices, backend="auto"
    )
    _equal(result, aster_spectral.spectral_indices(bands))
    assert identity["selected_backend"] == "cpu"
    assert identity["gpu_telescopes"] == []
    assert "ModuleNotFoundError" in identity["fallback_reason"]


def test_explicit_gpu_does_not_silently_fallback(monkeypatch):
    _missing_cupy(monkeypatch)
    with pytest.raises(gpu.GPUUnavailable, match="CUDA extra"):
        gpu.compute_spectral_indices(
            _bands(), evaluator=aster_spectral.spectral_indices, backend="gpu"
        )


@pytest.mark.parametrize("budget", [0, -1, True, 64.5])
def test_device_budget_requires_positive_integer(budget):
    with pytest.raises(ValueError, match="positive integer"):
        gpu.compute_spectral_indices(
            _bands(),
            evaluator=aster_spectral.spectral_indices,
            backend="cpu",
            device_budget_bytes=budget,
        )


@pytest.mark.parametrize("ordinal", [-1, True, 1.5])
def test_device_ordinal_requires_nonnegative_integer(ordinal):
    with pytest.raises(ValueError, match="nonnegative integer"):
        gpu.execution_identity("cpu", device_ordinal=ordinal)


def test_unknown_backend_does_not_mean_cpu():
    with pytest.raises(ValueError, match="cpu, auto or gpu"):
        gpu.execution_identity("unknown")


def test_cache_execution_policy_does_not_probe_transient_hardware(monkeypatch):
    _missing_cupy(monkeypatch)
    monkeypatch.setattr(
        gpu.resource_budget,
        "available_memory_bytes",
        lambda: pytest.fail("Free memory must not enter cache dependencies"),
    )
    policy = gpu.execution_policy("auto", device_ordinal=0)
    assert policy["requested_backend"] == "auto"
    assert policy["device_ordinal"] == 0
    assert "selected_backend" not in policy
    assert "fallback_reason" not in policy


@pytest.fixture
def cuda_runtime(monkeypatch):
    monkeypatch.setattr(gpu, "AUTO_MIN_OPTICAL_PIXELS", 0)
    try:
        identity = gpu.execution_identity("gpu")
    except gpu.GPUUnavailable as error:
        if os.environ.get("MINING_PIPELINE_REQUIRE_GPU") == "1":
            pytest.fail(f"GPU verification is required: {error}")
        pytest.skip(str(error))
    return importlib.import_module("cupy"), identity


def test_small_auto_workload_stays_cpu_without_loading_cuda(monkeypatch):
    _missing_cupy(monkeypatch)
    bands = _bands()
    result, identity = gpu.compute_spectral_indices(
        bands, evaluator=aster_spectral.spectral_indices, backend="auto"
    )
    _equal(result, aster_spectral.spectral_indices(bands))
    assert identity["requested_backend"] == "auto"
    assert identity["selected_backend"] == "cpu"
    assert "small" in identity["selection_reason"]
    assert "fallback_reason" not in identity


def test_selected_partial_telescope_uses_cuda_without_unrelated_thermal_inputs(cuda_runtime):
    from functools import partial

    bands = {
        key: np.full((19, 23), value, dtype="float32")
        for key, value in (("5", 0.4), ("6", 0.2), ("7", 0.4))
    }
    evaluator = partial(aster_spectral.spectral_indices, products=("SWIR_AlOH_Proxy",))
    result, identity = gpu.compute_spectral_indices(
        bands, evaluator=evaluator, backend="gpu", required_bands=tuple(bands)
    )
    _equal(result, evaluator(bands))
    assert identity["gpu_telescopes"] == ["SWIR"]


def test_cuda_tiles_obey_current_host_and_device_memory(cuda_runtime, monkeypatch):
    cp, _ = cuda_runtime
    monkeypatch.setattr(cp.cuda.runtime, "memGetInfo", lambda: (262144, 8388608))
    monkeypatch.setattr(gpu.resource_budget, "available_memory_bytes", lambda: 655360)
    bands = _bands()
    result, identity = gpu.compute_spectral_indices(
        bands, evaluator=aster_spectral.spectral_indices, backend="gpu", device_budget_bytes=1048576
    )
    _equal(result, aster_spectral.spectral_indices(bands))
    assert identity["device_pool_limit_bytes"] == 65536
    assert identity["available_device_memory_bytes"] == 262144
    assert identity["available_host_memory_bytes"] == 655360
    assert identity["acquired_pool_bytes"] <= 65536


def test_actual_cuda_row_tiles_preserve_values_masks_sources_and_allocator(cuda_runtime):
    cp, _ = cuda_runtime
    bands = _bands()
    original = {key: value.copy() for key, value in bands.items()}
    default_limit = cp.get_default_memory_pool().get_limit()
    result, identity = gpu.compute_spectral_indices(
        bands, evaluator=aster_spectral.spectral_indices, backend="gpu", device_budget_bytes=32768
    )
    _equal(result, aster_spectral.spectral_indices(bands))
    assert np.array_equal(
        result["VNIR_Ferric_Proxy"][0][0, :5], [2, np.nan, np.nan, np.nan, 0], equal_nan=True
    )
    assert identity["optical_row_tiles"] > 2
    assert 0 < identity["acquired_pool_bytes"] <= 32768
    assert identity["cpu_telescopes"] == ["TIR"]
    assert identity["gpu_telescopes"] == ["VNIR", "SWIR"]
    assert cp.get_default_memory_pool().get_limit() == default_limit
    for key, values in original.items():
        assert np.array_equal(bands[key], values, equal_nan=True)


def test_gpu_budget_failure_is_explicit_and_auto_recomputes_complete_cpu(cuda_runtime):
    bands = _bands()
    with pytest.raises(gpu.GPUUnavailable, match="one native optical row"):
        gpu.compute_spectral_indices(
            bands,
            evaluator=aster_spectral.spectral_indices,
            backend="gpu",
            device_budget_bytes=1024,
        )
    result, identity = gpu.compute_spectral_indices(
        bands, evaluator=aster_spectral.spectral_indices, backend="auto", device_budget_bytes=1024
    )
    _equal(result, aster_spectral.spectral_indices(bands))
    assert identity["selected_backend"] == "cpu"
    assert identity["gpu_telescopes"] == []
    assert "one native optical row" in identity["fallback_reason"]


def test_float64_cuda_request_preserves_cpu_support_without_casting(cuda_runtime):
    bands = _bands(np.float64)
    with pytest.raises(gpu.GPUUnavailable, match="float32"):
        gpu.compute_spectral_indices(
            bands, evaluator=aster_spectral.spectral_indices, backend="gpu"
        )
    result, identity = gpu.compute_spectral_indices(
        bands, evaluator=aster_spectral.spectral_indices, backend="auto"
    )
    _equal(result, aster_spectral.spectral_indices(bands))
    assert identity["selected_backend"] == "cpu"
    assert "float32" in identity["fallback_reason"]


def test_scientific_prerequisite_error_is_not_gpu_unavailability(cuda_runtime):
    def rejected(*args, **kwargs):
        raise ValueError("missing physical radiometric prerequisite")

    with pytest.raises(ValueError, match="physical radiometric prerequisite"):
        gpu.compute_spectral_indices(_bands(), evaluator=rejected, backend="auto")


def test_optical_scientific_runtime_error_is_not_gpu_unavailability(cuda_runtime):
    calls = []

    def rejected(bands, *, telescopes=("VNIR", "SWIR", "TIR"), **kwargs):
        calls.append(telescopes)
        if telescopes != ("TIR",):
            raise RuntimeError("optical physical prerequisite failed")
        return aster_spectral.spectral_indices(bands, telescopes=telescopes)

    with pytest.raises(RuntimeError, match="optical physical prerequisite"):
        gpu.compute_spectral_indices(_bands(), evaluator=rejected, backend="auto")
    assert calls == [("TIR",), ("VNIR",)]


def test_actual_cuda_supports_sensor_without_swir(cuda_runtime):
    bands = {
        key: values for key, values in _bands().items() if key not in ("4", "5", "6", "7", "8", "9")
    }
    result, identity = gpu.compute_spectral_indices(
        bands, evaluator=aster_spectral.spectral_indices, backend="gpu"
    )
    _equal(result, aster_spectral.spectral_indices(bands))
    assert not any(name.startswith("SWIR") for name in result)
    assert identity["gpu_telescopes"] == ["VNIR"]


def test_cuda_failure_after_partial_optical_results_recomputes_complete_cpu(cuda_runtime):
    cp, _ = cuda_runtime
    bands = _bands()
    calls = []
    original_allocator = cp.cuda.get_allocator()

    def interrupted(values, *, telescopes=("VNIR", "SWIR", "TIR"), **kwargs):
        calls.append(telescopes)
        if telescopes == ("SWIR",):
            raise cp.cuda.runtime.CUDARuntimeError(2)
        return aster_spectral.spectral_indices(values, telescopes=telescopes, **kwargs)

    result, identity = gpu.compute_spectral_indices(bands, evaluator=interrupted, backend="auto")
    _equal(result, aster_spectral.spectral_indices(bands))
    assert calls == [("TIR",), ("VNIR",), ("SWIR",), ("VNIR", "SWIR", "TIR")]
    assert identity["selected_backend"] == "cpu"
    assert identity["gpu_telescopes"] == []
    assert "CUDARuntimeError" in identity["fallback_reason"]
    assert cp.cuda.get_allocator() is original_allocator


def test_cuda_resource_setup_failure_supports_auto_fallback(cuda_runtime, monkeypatch):
    cp, _ = cuda_runtime

    def failed_pool():
        raise cp.cuda.runtime.CUDARuntimeError(2)

    monkeypatch.setattr(cp.cuda, "MemoryPool", failed_pool)
    bands = _bands()
    result, identity = gpu.compute_spectral_indices(
        bands, evaluator=aster_spectral.spectral_indices, backend="auto"
    )
    _equal(result, aster_spectral.spectral_indices(bands))
    assert identity["selected_backend"] == "cpu"
    assert "CUDARuntimeError" in identity["fallback_reason"]
    with pytest.raises(gpu.GPUUnavailable, match="CUDA spectral calculation failed"):
        gpu.compute_spectral_indices(
            bands, evaluator=aster_spectral.spectral_indices, backend="gpu"
        )


@pytest.mark.parametrize("missing", ["1", "2", "10", "14"])
def test_cuda_telescope_dispatch_preserves_required_band_prerequisites(cuda_runtime, missing):
    bands = _bands()
    del bands[missing]
    with pytest.raises(KeyError, match=missing):
        aster_spectral.spectral_indices(bands)
    with pytest.raises(KeyError, match=missing):
        gpu.compute_spectral_indices(
            bands, evaluator=aster_spectral.spectral_indices, backend="gpu"
        )
