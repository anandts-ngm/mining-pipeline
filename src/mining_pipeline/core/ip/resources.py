"""Admit float64 Jacobian storage without changing the DC/IP physical problem."""

from __future__ import annotations

import shutil
import tempfile
from dataclasses import replace
from pathlib import Path

from mining_pipeline.core import resource_budget


def admit_sensitivities(mesh, active, survey, ip_survey, settings, *, solved_on=None):
    """The settings with their sensitivity storage resolved, and the record of why.

    The Jacobian has a column per active cell of the model's ``mesh``; the fields its rows are
    assembled from live on the nodes of the mesh the potential is solved on, ``solved_on``
    where that is a finer mesh than the model's."""

    if mesh.dim != 3:
        return settings, {}
    available = resource_budget.available_memory_bytes()
    allowance = int(0.6 * available)
    count = int(active.sum())
    observations = max(survey.nD, ip_survey.nD)
    dense_bytes = observations * count * 8
    requested = settings.sensitivity_mode
    selected = (
        ("dense" if dense_bytes <= allowance else "bounded") if requested == "auto" else requested
    )
    if selected == "dense" and dense_bytes > allowance:
        raise MemoryError(
            f"Explicit dense IP Jacobian requires {dense_bytes / 2**30:.2f} GiB; "
            f"current allowance is {allowance / 2**30:.2f} GiB. "
            "Use auto or bounded sensitivities, or free memory before retrying."
        )
    rows = settings.sensitivity_batch_rows
    storage = {
        "sensitivity_storage_requested": requested,
        "sensitivity_storage": selected,
        "sensitivity_dtype": "float64",
        "sensitivity_kernel_bytes": dense_bytes,
        "available_physical_memory_bytes": available,
        "sensitivity_memory_allowance_bytes": allowance,
        "sensitivity_memory_basis": "60% of currently available physical memory; remaining memory is reserved for other allocations",
        "sensitivity_batch_rows_requested": rows,
        "factorization_memory_bound": None,
        "memory_estimate_scope": "Jacobian storage and estimated row-assembly arrays only; excludes sparse factorization fill-in, solved source fields, mesh, optimizer and other process memory. Bounded sensitivities do not bound the full solver peak.",
    }
    if selected == "bounded":
        # Adjoint assembly retains source/adjoint arrays as well as the result block.
        # This working estimate cannot predict the sparse factorization's fill-in.
        nodes = (mesh if solved_on is None else solved_on).nN
        bytes_per_row = 8 * (2 * count + 3 * nodes)
        maximum_rows = allowance // bytes_per_row if bytes_per_row else 0
        if maximum_rows < 1:
            raise MemoryError(
                "Available IP Jacobian workspace cannot hold one bounded sensitivity row"
            )
        rows = min(rows, int(maximum_rows))
        directory = Path(settings.sensitivity_directory or tempfile.gettempdir())
        free = shutil.disk_usage(directory).free
        if free < dense_bytes:
            raise OSError(
                f"Insufficient disk space for bounded IP sensitivities: {dense_bytes} bytes required, {free} free"
            )
        storage.update(
            sensitivity_row_working_bytes=bytes_per_row,
            sensitivity_block_working_bytes=rows * bytes_per_row,
            sensitivity_disk_free_bytes=free,
            sensitivity_disk_directory=str(directory),
            sensitivity_disk_lifetime="Owned temporary directory, deleted on completion or failure; not a model checkpoint",
        )
    storage["sensitivity_batch_rows"] = rows
    resolved = replace(settings, sensitivity_mode=selected, sensitivity_batch_rows=rows)
    return resolved, storage
