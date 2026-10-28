"""Optional bounded CUDA evaluation of the existing optical spectral formulas."""

from __future__ import annotations

import importlib
from collections.abc import Callable
from importlib.metadata import PackageNotFoundError, version
from numbers import Integral
from typing import Any

import numpy as np

from mining_pipeline.core import resource_budget

Indices = dict[str, tuple[np.ndarray, str, str]]
_PACKAGES = ("cupy-cuda13x", "cuda-pathfinder", "nvidia-cuda-runtime", "nvidia-cuda-nvrtc")
_GROUPS = (("VNIR", ("1", "2")), ("SWIR", ("4", "5", "6", "7", "8", "9")))
AUTO_MIN_OPTICAL_PIXELS = 262144


class GPUUnavailable(RuntimeError):
    """The explicitly requested CUDA calculation cannot be supported."""


def execution_policy(backend: str = "auto", *, device_ordinal: int = 0) -> dict:
    """Stable cache dependencies; device availability and free memory are execution facts."""
    if backend not in ("cpu", "auto", "gpu"):
        raise ValueError("spectral backend must be cpu, auto or gpu")
    if (
        isinstance(device_ordinal, bool)
        or not isinstance(device_ordinal, Integral)
        or device_ordinal < 0
    ):
        raise ValueError("spectral CUDA device ordinal must be a nonnegative integer")
    return {
        "requested_backend": backend,
        "packages": {name: _package_version(name) for name in _PACKAGES},
        "device_ordinal": int(device_ordinal),
        "auto_min_optical_pixels": AUTO_MIN_OPTICAL_PIXELS,
        "memory_policy": "configured cap, half available VRAM, one tenth available host RAM",
    }


def execution_identity(backend: str = "auto", *, device_ordinal: int = 0) -> dict:
    """Record backend availability and dedicated device capabilities for this execution."""
    identity: dict[str, Any] = execution_policy(backend, device_ordinal=device_ordinal) | {
        "selected_backend": "cpu",
        "gpu_telescopes": [],
        "cpu_telescopes": ["VNIR", "SWIR", "TIR"],
    }
    if backend == "cpu":
        return identity
    try:
        cp = importlib.import_module("cupy")
        if device_ordinal >= cp.cuda.runtime.getDeviceCount():
            raise GPUUnavailable("requested CUDA device is unavailable")
        with cp.cuda.Device(int(device_ordinal)):
            props = cp.cuda.runtime.getDeviceProperties(int(device_ordinal))
            identity.update(
                selected_backend="cuda_optical_cpu_thermal",
                gpu_telescopes=["VNIR", "SWIR"],
                cpu_telescopes=["TIR"],
                device_ordinal=int(device_ordinal),
                device_name=props["name"].decode(),
                compute_capability=str(cp.cuda.Device().compute_capability),
                cuda_driver_version=int(cp.cuda.runtime.driverGetVersion()),
                cuda_runtime_version=int(cp.cuda.runtime.runtimeGetVersion()),
                nvrtc_version=list(cp.cuda.nvrtc.getVersion()),
                cupy_version=str(cp.__version__),
            )
    except (ImportError, OSError, RuntimeError) as error:
        if backend == "gpu":
            raise GPUUnavailable(f"CUDA spectral calculation unavailable: {error}") from error
        identity.update(selected_backend="cpu", fallback_reason=f"{type(error).__name__}: {error}")
    return identity


def compute_spectral_indices(
    bands: dict[str, np.ndarray],
    *,
    evaluator: Callable[..., Indices],
    backend: str = "auto",
    device_budget_bytes: int = 64 * 1024**2,
    device_ordinal: int = 0,
    required_bands: tuple[str, ...] | None = None,
) -> tuple[Indices, dict]:
    """Evaluate native optical row tiles on CUDA while preserving CPU thermal arithmetic."""
    if (
        isinstance(device_budget_bytes, bool)
        or not isinstance(device_budget_bytes, Integral)
        or device_budget_bytes <= 0
    ):
        raise ValueError("spectral CUDA device budget must be a positive integer")
    groups = (
        _GROUPS
        if required_bands is None
        else tuple(
            (group, tuple(key for key in keys if key in bands))
            for group, keys in _GROUPS
            if any(key in bands for key in keys)
        )
    )
    optical_pixels = sum(
        bands[keys[0]].size for _, keys in groups if all(key in bands for key in keys)
    )
    small = backend == "auto" and optical_pixels < AUTO_MIN_OPTICAL_PIXELS
    identity = execution_identity("cpu" if small else backend, device_ordinal=device_ordinal)
    identity.update(requested_backend=backend, optical_pixels=optical_pixels)
    if small:
        identity["selection_reason"] = (
            "small optical workload avoids CUDA transfer and startup overhead"
        )
    present = [group for group, keys in groups if all(key in bands for key in keys)] + (
        ["TIR"]
        if required_bands is None or any(key in bands for key in ("10", "11", "12", "13", "14"))
        else []
    )
    if identity["selected_backend"] == "cpu":
        return evaluator(bands), identity | {"cpu_telescopes": present}
    # Selecting a subset of telescopes must not bypass the original default
    # formula's required VNIR pair and complete thermal band set.
    for key in (
        required_bands if required_bands is not None else ("2", "1", "11", "10", "12", "13", "14")
    ):
        if key not in bands:
            raise KeyError(key)
    identity["gpu_telescopes"] = [group for group in present if group != "TIR"]
    for group, keys in groups:
        if not all(key in bands for key in keys):
            continue
        arrays = [bands[key] for key in keys]
        if any(array.dtype != np.float32 or array.ndim != 2 for array in arrays) or any(
            array.shape != arrays[0].shape for array in arrays
        ):
            reason = f"{group} CUDA requires aligned float32 two-dimensional arrays"
            if backend == "gpu":
                raise GPUUnavailable(reason)
            return evaluator(bands), _cpu_fallback(identity, reason, present)
    cp = importlib.import_module("cupy")
    retained_bytes = 0
    tiles = 0
    output = evaluator(bands, telescopes=("TIR",))
    try:
        pool = cp.cuda.MemoryPool()
        # CuPy pool limits apply to the current device; bind the limit to the
        # configured device even when a caller already has another device active.
        with cp.cuda.Device(int(device_ordinal)):
            available_device, _ = cp.cuda.runtime.memGetInfo()
            available_host = resource_budget.available_memory_bytes()
            tile_budget = min(
                int(device_budget_bytes), int(available_device) // 2, int(available_host) // 10
            )
            identity.update(
                configured_device_budget_bytes=int(device_budget_bytes),
                available_device_memory_bytes=int(available_device),
                available_host_memory_bytes=int(available_host),
                device_pool_limit_bytes=tile_budget,
            )
            if tile_budget < 1:
                raise GPUUnavailable("available memory cannot hold one native optical row")
            pool.set_limit(size=tile_budget)
        with cp.cuda.Device(int(device_ordinal)), cp.cuda.using_allocator(pool.malloc):
            for group, keys in groups:
                if not all(key in bands for key in keys):
                    continue
                height, width = bands[keys[0]].shape
                # Float32 optical formulas need at most six inputs, three outputs and
                # temporary arithmetic/mask arrays. The private pool enforces the limit;
                # extra headroom covers its 512-byte allocation granularity.
                row_bytes = width * 80
                if row_bytes == 0:
                    continue
                rows = min(512, (tile_budget - 16384) // row_bytes)
                if rows < 1:
                    raise GPUUnavailable("spectral CUDA budget cannot hold one native optical row")
                for start in range(0, height, rows):
                    device = {key: cp.asarray(bands[key][start : start + rows]) for key in keys}
                    chunk = evaluator(device, array_module=cp, telescopes=(group,))
                    for name, (values, formula, telescope) in chunk.items():
                        if name not in output:
                            output[name] = (
                                np.empty((height, width), dtype=np.float32),
                                formula,
                                telescope,
                            )
                        output[name][0][start : start + rows] = cp.asnumpy(values)
                    retained_bytes = max(retained_bytes, int(pool.total_bytes()))
                    tiles += 1
                    del device, chunk, values
                pool.free_all_blocks()
    except _gpu_errors(cp) as error:
        if backend == "gpu":
            raise GPUUnavailable(f"CUDA spectral calculation failed: {error}") from error
        return evaluator(bands), _cpu_fallback(
            identity, f"{type(error).__name__}: {error}", present
        )
    identity.update(
        acquired_pool_bytes=retained_bytes,
        optical_row_tiles=tiles,
        memory_scope="Private CuPy array pool; excludes CUDA context/compiler/driver allocations and host arrays.",
        thermal_arithmetic="Original CPU power and division order; GPU powers are not substituted.",
    )
    order = (
        "VNIR_Ferric_Proxy",
        "TIR_Quartz_Index",
        "TIR_Carbonate_Index",
        "TIR_Mafic_Index",
        "SWIR_AlOH_Proxy",
        "SWIR_Argillic_Proxy",
        "SWIR_MgOH_Carbonate_Proxy",
        "SWIR_Alunite_Index",
        "SWIR_Kaolinite_Index",
        "SWIR_Calcite_Index",
    )
    return {name: output[name] for name in order if name in output}, identity


def _package_version(name: str) -> str:
    try:
        return version(name)
    except PackageNotFoundError:
        return "not-installed"


def _cpu_fallback(identity: dict, reason: str, telescopes: list[str]) -> dict:
    return identity | {
        "selected_backend": "cpu",
        "gpu_telescopes": [],
        "cpu_telescopes": telescopes,
        "fallback_reason": reason,
    }


def _gpu_errors(cp: Any) -> tuple[type[Exception], ...]:
    return (
        GPUUnavailable,
        cp.cuda.runtime.CUDARuntimeError,
        cp.cuda.driver.CUDADriverError,
        cp.cuda.memory.OutOfMemoryError,
        cp.cuda.compiler.CompileException,
        cp.cuda.nvrtc.NVRTCError,
    )
