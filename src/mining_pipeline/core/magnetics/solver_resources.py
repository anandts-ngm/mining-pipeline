"""Owned sensitivity files and temporary thread settings for one magnetic fit."""

from __future__ import annotations

import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path

import numpy as np

from mining_pipeline.core.magnetics.contracts import MagneticCampaignError


def admit_sensitivity_memory(storage, *, available=None):
    if storage["sensitivity_storage"] == "forward_only":
        return
    from mining_pipeline.core.resource_budget import available_memory_bytes

    available = available_memory_bytes() if available is None else available
    allowance = int(0.6 * available)
    kernel = storage["sensitivity_kernel_bytes"]
    storage.update(
        available_physical_memory_gib=available / 2**30,
        sensitivity_kernel_exceeds_available_memory=kernel > available,
        sensitivity_live_memory_budget_gib=allowance / 2**30,
        sensitivity_live_memory_basis="60% of currently available physical memory; reserves 40% for other allocations, not a bound on total solver memory",
    )
    if storage["sensitivity_storage"] != "ram" or kernel <= allowance:
        return
    if storage["sensitivity_storage_requested"] != "auto":
        raise MagneticCampaignError(
            f"explicit RAM sensitivity kernel needs {kernel / 2**30:.2f} GiB; "
            f"current available memory allowance is {allowance / 2**30:.2f} GiB. "
            "Use disk sensitivities or free memory before retrying."
        )
    storage.update(
        sensitivity_storage="disk",
        sensitivity_storage_basis="Live RAM admission selected an owned float32 disk kernel; numerical precision is unchanged",
    )


def pinned_blas(threads: int):
    """Hold every BLAS pool loaded in this process to ``threads`` threads until the returned
    limit is restored (``threadpoolctl``).

    A magnetic fit's numbers follow the size of the BLAS pool its products run on, which
    splits their sums between its threads. On a synthetic block of 10,528 cells a scalar fit of
    the same readings took 6, 3, 3, 6 and 7 iterations on pools of 1, 2, 4, 8 and 24 threads
    and ended at normalised misfits of 1.02, 1.04, 0.89, 1.07 and 1.01, each repeatable bit for
    bit, while Numba's thread count changed nothing. Held to one size, a fit is the same in this
    process or in a worker beside others, on any machine. Only the pools already loaded are
    held, so PyPardiso, whose import loads the MKL that solves a fit's posterior, is loaded
    first where it is installed.
    """

    import importlib.util

    from threadpoolctl import threadpool_limits

    if importlib.util.find_spec("pypardiso") is not None:
        import pypardiso  # noqa: F401

    return threadpool_limits(limits=int(threads), user_api="blas")


class SolverResources:
    def __init__(self, storage, settings):
        self.storage = storage
        self.settings = settings
        self.simulations = []
        self.directory = None
        self.previous_threads = None
        self.blas = None
        self.parameters = {"store_sensitivities": storage["sensitivity_storage"]}

    def open(self):
        import numba

        admit_sensitivity_memory(self.storage)
        self.parameters["store_sensitivities"] = self.storage["sensitivity_storage"]
        self.previous_threads = numba.get_num_threads()
        requested = getattr(self.settings, "inversion_numba_threads", None)
        if requested is not None:
            if requested > getattr(numba.config, "NUMBA_NUM_THREADS", 0):
                raise MagneticCampaignError(
                    "requested Numba threads exceed NUMBA_NUM_THREADS for this interpreter"
                )
            numba.set_num_threads(requested)
        self.storage["numba_threads"] = numba.get_num_threads()
        self.storage["numba_thread_basis"] = (
            "explicit inversion setting" if requested is not None else "existing Numba thread mask"
        )
        blas = getattr(self.settings, "inversion_blas_threads", None)
        if blas is not None:
            self.blas = pinned_blas(blas)
        self.storage["blas_threads"] = blas
        if self.storage["sensitivity_storage"] == "disk":
            root = getattr(self.settings, "inversion_sensitivity_directory", None)
            if root is None:
                if self.storage["sensitivity_storage_requested"] != "auto":
                    raise MagneticCampaignError(
                        "disk sensitivities require an explicit owned directory"
                    )
                root = tempfile.gettempdir()
                self.storage["sensitivity_disk_directory_basis"] = (
                    "Owned temporary child of the system temporary directory"
                )
            else:
                self.storage["sensitivity_disk_directory_basis"] = (
                    "Owned temporary child of the configured sensitivity directory"
                )
            root = Path(root).resolve()
            root.mkdir(parents=True, exist_ok=True)
            if not root.is_dir():
                raise MagneticCampaignError("sensitivity directory is not a directory")
            reserve = float(getattr(self.settings, "inversion_sensitivity_disk_reserve_gib", 1.0))
            required = self.storage["sensitivity_kernel_bytes"] + int(reserve * 2**30)
            free = shutil.disk_usage(root).free
            if free < required:
                raise MagneticCampaignError(
                    f"insufficient sensitivity disk space: {required} bytes required; {free} free"
                )
            self.directory = tempfile.TemporaryDirectory(prefix="magnetic-sensitivity-", dir=root)
            self.parameters["sensitivity_path"] = str(Path(self.directory.name) / "kernel.dat")
            self.storage.update(
                sensitivity_disk_free_bytes_before=free,
                sensitivity_disk_reserve_bytes=int(reserve * 2**30),
                sensitivity_disk_lifetime="Owned ephemeral file; never reused as a cached model",
                sensitivity_disk_cleanup="PENDING",
            )

    def track(self, simulation):
        self.simulations.append(simulation)
        return simulation

    def close(self):
        errors = []
        closed = set()
        for simulation in self.simulations:
            matrix = getattr(simulation, "_G", None)
            if isinstance(matrix, np.memmap):
                try:
                    if id(matrix._mmap) not in closed:
                        matrix.flush()
                        matrix._mmap.close()
                        closed.add(id(matrix._mmap))
                    del simulation._G
                except BaseException as error:
                    errors.append(error)
        if self.directory is not None:
            try:
                self.directory.cleanup()
                self.storage["sensitivity_disk_cleanup"] = "COMPLETED"
            except BaseException as error:
                self.storage["sensitivity_disk_cleanup"] = "FAILED"
                errors.append(error)
        if self.previous_threads is not None:
            import numba

            numba.set_num_threads(self.previous_threads)
        if self.blas is not None:
            self.blas.restore_original_limits()
        if errors:
            raise BaseExceptionGroup("magnetic solver resource cleanup failed", errors)


@contextmanager
def solver_resources(storage, settings):
    resources = SolverResources(storage, settings)
    failure = None
    try:
        resources.open()
        yield resources
    except BaseException as error:
        failure = error
        raise
    finally:
        try:
            resources.close()
        except BaseException as cleanup_error:
            if failure is not None:
                raise BaseExceptionGroup(
                    "magnetic fit and resource cleanup failed", [failure, cleanup_error]
                ) from None
            raise
