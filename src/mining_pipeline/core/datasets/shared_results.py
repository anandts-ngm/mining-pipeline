"""Results kept for reuse and shared between callers: computed once per key at a time, and
handed out so no caller can change what the next one gets.

``SingleFlight`` serves the threads of one process (an in-memory cache's callers);
``producing`` serves every thread and process that writes one file (an on-disk cache's
producers). Both keep unrelated keys concurrent, wait as long as a legitimate producer takes, and
recover from a producer that fails: its error goes to it, and a waiting caller computes in its
place, so an error is never hidden behind another caller's result (the audit of 13cc647d,
REP-03).

``freeze`` makes a kept result's arrays read-only, so they can be shared, and ``handed`` gives a
caller its own containers, tables and dataclasses around those shared arrays: a caller that
writes into a shared array is refused, and one that changes its own copy changes nothing kept
(REP-04).
"""

from __future__ import annotations

import copy
import dataclasses
import math
import threading
from collections.abc import Callable, Hashable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.directory_transaction import destination_lock


@dataclass
class _Flight:
    done: threading.Event = field(default_factory=threading.Event)
    succeeded: bool = False
    value: Any = None


class SingleFlight:
    """In-process: the first caller of a key computes, the others wait and take its value.

    ``waited`` counts the callers that took another's value instead of computing."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._flights: dict[Hashable, _Flight] = {}
        self.waited = 0

    def run[T](self, key: Hashable, compute: Callable[[], T]) -> T:
        while True:
            with self._lock:
                flight = self._flights.get(key)
                owner = flight is None
                if owner:
                    flight = self._flights[key] = _Flight()
            assert flight is not None
            if not owner:
                flight.done.wait()
                if flight.succeeded:
                    with self._lock:
                        self.waited += 1
                    return flight.value
                # The producer failed and has its error; this caller tries in its place.
                continue
            try:
                flight.value = compute()
                flight.succeeded = True
                return flight.value
            finally:
                with self._lock:
                    self._flights.pop(key, None)
                flight.done.set()


@contextmanager
def producing(destination: Path) -> Iterator[None]:
    """Hold the right to produce ``destination`` for as long as it takes. Another thread or
    process waits here until the holder finishes, then looks again for what it made. The lock is
    the operating system's, so a holder that dies releases it."""

    with destination_lock(Path(f"{destination}.producing"), wait_seconds=math.inf):
        yield


def freeze[T](value: T) -> T:
    """``value`` with every array it holds made read-only, through containers and dataclasses."""

    _freeze(value, set())
    return value


def _freeze(value: Any, seen: set[int]) -> None:
    if id(value) in seen:
        return
    seen.add(id(value))
    if isinstance(value, np.ndarray):
        value.setflags(write=False)
    elif isinstance(value, dict):
        for item in value.values():
            _freeze(item, seen)
    elif isinstance(value, list | tuple | set | frozenset):
        for item in value:
            _freeze(item, seen)
    elif dataclasses.is_dataclass(value) and not isinstance(value, type):
        for item in dataclasses.fields(value):
            _freeze(getattr(value, item.name), seen)


def handed[T](value: T) -> T:
    """A caller's own copy of a kept ``value``: new containers, tables and dataclasses (a
    dataclass's fields that take no argument start afresh), sharing the frozen arrays."""

    return cast(T, _handed(value))


def _handed(value: Any) -> Any:
    if isinstance(value, np.ndarray):
        return value
    if isinstance(value, pd.DataFrame | pd.Series):
        return value.copy(deep=True)
    if isinstance(value, dict):
        return type(value)((key, _handed(item)) for key, item in value.items())
    if isinstance(value, list):
        return [_handed(item) for item in value]
    if isinstance(value, tuple) and not hasattr(value, "_fields"):
        return tuple(_handed(item) for item in value)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        changes = {
            item.name: _handed(getattr(value, item.name))
            for item in dataclasses.fields(value)
            if item.init
        }
        return dataclasses.replace(value, **changes)
    if isinstance(value, set):
        return copy.copy(value)
    return value
