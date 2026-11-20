"""Independent fits solved side by side in worker processes."""

from __future__ import annotations

import multiprocessing
import os
from collections.abc import Callable, Sequence
from typing import Any

#: The thread pools the numerical libraries start, each sized from the environment when a
#: process starts: the BLAS pools, and the OpenMP and Numba pools beside them.
BLAS_LIMITS = ("MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS")
THREAD_LIMITS = ("OMP_NUM_THREADS", *BLAS_LIMITS, "NUMBA_NUM_THREADS")

_UNSHARED = object()
_shared: Any = _UNSHARED


def solve_side_by_side(
    solve: Callable,
    payloads: Sequence,
    workers: int,
    *,
    threads: int = 1,
    blas_threads: int | None = None,
    shared: Any = _UNSHARED,
) -> list:
    """``solve(payload)`` for every payload, in payload order, up to ``workers`` at once.

    The fits handed here are independent, so solving them side by side changes nothing but the
    wall time, provided a fit's numbers do not follow its thread pools. Each worker process is
    held to ``threads`` threads: several workers each starting a full thread pool would
    oversubscribe the cores they share. The limits are set in this process's environment while
    the workers start, which is where they read them, and taken back after. A fit whose numbers
    follow the size of its BLAS pool holds the pool itself, as the magnetic fits do
    (``core/magnetics/solver_resources.pinned_blas``), and passes that size as
    ``blas_threads``: a pool commits its threads' buffers when it starts, about 64 MB a thread
    for OpenBLAS, however few of them a fit then uses.

    With ``shared``, every call is ``solve(shared, payload)`` and ``shared`` reaches each worker
    once, when it starts, instead of with every payload: the pool pickles every queued payload
    at once, so inputs common to all fits, such as a licence's mesh, would otherwise be held
    once per fit.

    A process that is itself such a worker solves one after another: the cores are already
    shared out among its siblings (a line inverted beside other lines runs its ensemble's
    members this way).
    """

    sharing = shared is not _UNSHARED
    if workers <= 1 or len(payloads) <= 1 or multiprocessing.parent_process() is not None:
        return [solve(shared, payload) if sharing else solve(payload) for payload in payloads]
    from concurrent.futures import ProcessPoolExecutor

    saved = {name: os.environ.get(name) for name in THREAD_LIMITS}
    os.environ.update(dict.fromkeys(THREAD_LIMITS, str(threads)))
    if blas_threads is not None:
        os.environ.update(dict.fromkeys(BLAS_LIMITS, str(blas_threads)))
    try:
        if not sharing:
            with ProcessPoolExecutor(max_workers=min(workers, len(payloads))) as pool:
                return list(pool.map(solve, payloads))
        with ProcessPoolExecutor(
            max_workers=min(workers, len(payloads)), initializer=_share, initargs=(shared,)
        ) as pool:
            return list(pool.map(_solve_shared, [(solve, payload) for payload in payloads]))
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _share(value: Any) -> None:
    global _shared
    _shared = value


def _solve_shared(arguments):
    solve, payload = arguments
    return solve(_shared, payload)
