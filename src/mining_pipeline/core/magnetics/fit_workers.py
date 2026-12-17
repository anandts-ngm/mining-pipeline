"""How many of a scope's independent magnetic fits run at once, and with how many threads each."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import replace
from typing import Any

#: The fewest Numba threads a fit is given when ``inversion_ensemble_workers`` is ``auto``,
#: which runs at most as many fits at once as the threads one fit would take alone hold at this
#: many each. Most of a magnetic fit is single-threaded Python and sparse algebra, not Numba
#: kernels. Measured on a synthetic block of 10,528 cells and 441 readings (20 November 2026,
#: BLAS held to one thread, the laptop with an IP inversion on 24 of its 32 threads; the faster
#: of two fits each): a scalar fit took 6.6, 6.4, 9.5 and 8.4 s on 1, 2, 4 and 8 Numba threads,
#: an MVI fit 16.7, 17.2, 18.1 and 18.3 s. One thread is the fewest within 15 % of the fastest.
THREADS_PER_FIT = 1

AUTO = "auto"


#: What a worker is taken to need before any of a scope's fits has run (``estimated_bytes``),
#: and once its base fits have (``base_fits.fit``).
ESTIMATED = (
    "estimated: this process's private memory, which holds the mesh and the readings and more "
    "besides, and the most one of the fits adds to it, its kernel and its posterior's directions"
)
MEASURED = (
    "measured: the most private memory a process held that made the scope's base fits, a "
    "worker's own or, where they were made one after another, this process's"
)


def schedule(
    settings, fits: int, *, worker_bytes: Callable[[], int], memory_basis: str
) -> dict[str, Any]:
    """How many of ``fits`` independent fits run at once (``inversion_ensemble_workers``),
    with how many threads each.

    The threads one fit would take alone (``inversion_numba_threads``, else Numba's count) are
    shared out among the workers, so the cores are not oversubscribed. Each worker is taken to
    need ``worker_bytes()``, asked for only when a second worker is wanted, which
    ``memory_basis`` describes; workers start only within 60 % of the memory available
    (``resource_budget.memory_limited_workers``), and otherwise the fits run one after another.
    ``auto`` starts as many workers as the fits, the memory and the threads at
    ``THREADS_PER_FIT`` a fit allow, and records each of the three limits.
    """

    import numba

    from mining_pipeline.core import resource_budget

    requested = settings.inversion_ensemble_workers
    threads = settings.inversion_numba_threads or numba.get_num_threads()
    record: dict[str, Any] = {
        "workers_requested": requested,
        "workers": 1,
        "threads_per_worker": threads,
    }
    automatic = requested == AUTO
    wanted = min(fits, max(1, threads // THREADS_PER_FIT) if automatic else requested)
    if automatic:
        record["limits"] = {"fits": fits, "threads": threads // THREADS_PER_FIT}
        record["threads_per_fit"] = THREADS_PER_FIT
    if wanted <= 1:
        if automatic:
            record["basis"] = "auto: the fits or the threads allow no second worker"
        return record
    per_worker = worker_bytes()
    available = resource_budget.available_memory_bytes()
    try:
        allowed = resource_budget.memory_limited_workers(fits, per_worker, available=available)
    except MemoryError:
        allowed = 1
    workers = min(wanted, allowed)
    record.update(
        workers=workers,
        threads_per_worker=max(1, threads // workers) if workers > 1 else threads,
        memory_per_worker_gib=per_worker / 2**30,
        memory_basis=memory_basis,
        available_memory_gib=available / 2**30,
        basis="workers within 60 % of the memory available, each with its share of the "
        "threads one fit would take alone",
    )
    if automatic:
        record["limits"]["memory"] = allowed
        record["basis"] = (
            f"auto: the fewest of the fits, the threads at {THREADS_PER_FIT} a fit and the "
            "workers the memory holds; " + record["basis"]
        )
    return record


def worker_settings(settings, schedule: dict[str, Any]):
    """A fit's settings in a worker: the Numba threads the schedule gives it, which a worker's
    pool is started with (``parallel_fits.solve_side_by_side``) and a fit may not exceed."""

    if schedule["workers"] > 1:
        return replace(settings, inversion_numba_threads=schedule["threads_per_worker"])
    return settings


def estimated_bytes(mesh, active, prepared, settings, kinds: Iterable[str], *, posterior=()):
    """What a worker is taken to need before any fit has run (``ESTIMATED``)."""

    from mining_pipeline.core import resource_budget

    return resource_budget.private_memory_bytes() + fit_bytes(
        mesh, active, prepared, settings, kinds, posterior=posterior
    )


def fit_bytes(mesh, active, prepared, settings, kinds: Iterable[str], *, posterior=()) -> int:
    """The most memory a fit of one of ``kinds`` (``scalar`` or ``mvi``, the pair's fits being
    scalar ones) adds to a process that holds the mesh and the readings.

    That is its dense float32 kernel (``solvers.sensitivity_storage``), over the tiles where the
    fit is tiled, and, for a kind in ``posterior``, the directions its linearised posterior keeps
    while the kernel is held: eight bytes a parameter for each, at most one a reading and the
    rank cap. A kernel too large to keep, whose fit recomputes it instead, is still counted, so
    such a fit runs alone. A pooled fit also holds its readings, one block of their kernel and
    that block's projection onto the bins (``pooled_bins.workspace_bytes``).
    """

    from mining_pipeline.core.magnetics.pooled_bins import workspace_bytes
    from mining_pipeline.core.magnetics.solvers import _forward_plan

    _tiles, entries = _forward_plan(mesh, active, prepared, settings, 1)
    cells, readings = int(active.sum()), len(prepared["observed"])
    rank = min(int(settings.inversion_posterior_max_rank), readings)
    largest = 0
    for kind in kinds:
        components = 3 if kind == "mvi" else 1
        kernel = 4 * entries * components
        directions = 8 * cells * components * rank if kind in posterior else 0
        largest = max(largest, kernel + directions)
    return largest + workspace_bytes(prepared)
