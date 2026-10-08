"""Owned sensitivity files and temporary Numba thread settings for one magnetic fit."""

from __future__ import annotations

import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path

import numpy as np

from mining_pipeline.core.magnetics.contracts import MagneticCampaignError


class SolverResources:
    def __init__(self, storage, settings):
        self.storage = storage
        self.settings = settings
        self.simulations = []
        self.directory = None
        self.previous_threads = None
        self.parameters = {"store_sensitivities": storage["sensitivity_storage"]}

    def open(self):
        import numba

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
        if self.storage["sensitivity_storage"] == "disk":
            root = getattr(self.settings, "inversion_sensitivity_directory", None)
            if root is None:
                raise MagneticCampaignError(
                    "disk sensitivities require an explicit owned directory"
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
