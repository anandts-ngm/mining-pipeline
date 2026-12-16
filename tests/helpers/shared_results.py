"""Interleave two callers of a kept result (``core/datasets/shared_results``) at a chosen point."""

from __future__ import annotations

import sys
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from mining_pipeline.core.datasets.shared_results import SingleFlight


def paused_on_entry[T](call: Callable[[], T]) -> tuple[T, T]:
    """``call()`` twice: the first caller is held where it enters ``SingleFlight.run``, after
    any lookup its cache made beforehand, while the second runs to the end; then the first goes
    on. A cache that looked before ``run`` and found nothing computes the value twice (the
    review of 31c3a68f, REP-03); returns the second caller's result, then the first's."""

    entered, finish = threading.Event(), threading.Event()

    def trace(frame, event, _arg) -> Any:
        if frame.f_code is SingleFlight.run.__code__ and event == "call" and not entered.is_set():
            entered.set()
            assert finish.wait(timeout=60)
        return None

    def first() -> T:
        sys.settrace(trace)
        try:
            return call()
        finally:
            sys.settrace(None)

    with ThreadPoolExecutor(max_workers=1) as pool:
        held = pool.submit(first)
        try:
            assert entered.wait(timeout=60), "the first caller never reached SingleFlight.run"
            second = call()
        finally:
            finish.set()
        return second, held.result(timeout=60)
