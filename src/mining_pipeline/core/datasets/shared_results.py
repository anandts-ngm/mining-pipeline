"""Results kept for reuse and shared between callers: computed once per key at a time, held in
storage nobody else can change, and counted by the storage they hold.

``SingleFlight`` serves the threads of one process (an in-memory cache's callers);
``producing`` serves every thread and process that writes one file (an on-disk cache's
producers). Both keep unrelated keys concurrent, wait as long as a legitimate producer takes,
look for the value again once they hold the key, and recover from a producer that fails: its
error goes to it, and a waiting caller computes in its place, so an error is never hidden behind
another caller's result (the audit of 13cc647d and its review of 31c3a68f, REP-03).

``freeze`` makes the copy of a result that a cache keeps: every array in storage of its own that
no flag can make writable (a ``bytes`` object), and every table, container and dataclass new, so
neither the producer, which may still hold what it returned, nor a caller can change what the
next caller reads. ``handed`` gives a caller its own containers, tables and object arrays around
the kept numeric arrays, which are shared (REP-04). ``retained_bytes`` is what a kept value holds
in storage, each storage counted once, so a cache's bound is on what it actually holds and not
on the views it was handed (REP-05). ``digest`` names what a kept result was computed from.
"""

from __future__ import annotations

import copy
import dataclasses
import datetime
import decimal
import enum
import fractions
import hashlib
import json
import math
import sys
import threading
from collections import OrderedDict
from collections.abc import Callable, Hashable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path, PurePath
from typing import Any, cast

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.directory_transaction import destination_lock

#: Values that cannot be changed in place, kept and handed out as they are. ``np.void`` (one
#: record of a structured array) is left out: it can be a view into its array.
_IMMUTABLE = (
    type(None),
    bool,
    int,
    float,
    complex,
    str,
    bytes,
    enum.Enum,
    PurePath,
    datetime.date,
    datetime.time,
    datetime.timedelta,
    decimal.Decimal,
    fractions.Fraction,
    np.dtype,
    range,
)


def digest(*parts: Any) -> str:
    """A SHA-256 digest of tables, arrays and JSON-like values, in order: a table by its
    columns' names and each row's hash, an array by its type, shape and bytes."""

    hasher = hashlib.sha256()
    for part in parts:
        if isinstance(part, pd.DataFrame):
            hasher.update(json.dumps([str(c) for c in part.columns]).encode())
            hasher.update(pd.util.hash_pandas_object(part, index=False).to_numpy().tobytes())
        elif isinstance(part, np.ndarray):
            hasher.update(str((part.dtype.str, part.shape)).encode())
            hasher.update(np.ascontiguousarray(part).tobytes())
        else:
            hasher.update(json.dumps(part, sort_keys=True, default=str).encode())
        hasher.update(b"|")
    return hasher.hexdigest()


@dataclass
class _Flight:
    done: threading.Event = field(default_factory=threading.Event)
    succeeded: bool = False
    value: Any = None


class SingleFlight:
    """In-process: the first caller of a key computes, the others wait and take its value."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._flights: dict[Hashable, _Flight] = {}

    def run[T](
        self, key: Hashable, find: Callable[[], T | None], compute: Callable[[], T]
    ) -> tuple[T, bool]:
        """The value of ``key`` and whether this caller computed it: what ``find`` finds kept,
        else what ``compute`` makes. ``find`` is asked again once this caller holds the key, so
        a value another caller kept between this caller's first look and its claim is taken,
        not computed again."""

        found = find()
        if found is not None:
            return found, False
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
                    return flight.value, False
                # The producer failed and has its error; this caller tries in its place.
                continue
            try:
                found = find()
                computed = found is None
                flight.value = compute() if computed else found
                flight.succeeded = True
                return flight.value, computed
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
    """The copy of ``value`` a cache keeps (see the module). Each numeric array is copied into
    immutable storage holding only its own elements, in the same memory order, so a
    computation reading it rounds as one reading the original; an array already in such
    storage, whole, is shared rather than copied. An array that appears twice in ``value`` is
    one array in the copy. Raises ``TypeError`` for a value it cannot copy or make immutable."""

    return cast(T, _frozen(value, {}))


def _frozen(value: Any, arrays: dict[int, Any]) -> Any:
    if isinstance(value, np.ndarray | pd.DataFrame | pd.Series):
        made = arrays.get(id(value))
        if made is None:
            made = arrays[id(value)] = _frozen_storage(value)
        return made
    if isinstance(value, _IMMUTABLE) or (
        isinstance(value, np.generic) and not isinstance(value, np.void)
    ):
        return value
    if type(value) in (dict, OrderedDict):
        return type(value)((key, _frozen(item, arrays)) for key, item in value.items())
    if type(value) is list:
        return [_frozen(item, arrays) for item in value]
    if type(value) is tuple:
        return tuple(_frozen(item, arrays) for item in value)
    if isinstance(value, tuple) and hasattr(value, "_fields"):
        return type(value)._make(_frozen(item, arrays) for item in value)
    if type(value) in (set, frozenset):
        return type(value)(_frozen(item, arrays) for item in value)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return _rebuilt(value, lambda item: _frozen(item, arrays))
    raise TypeError(f"cannot keep a {type(value).__name__}: it can be changed by whoever holds it")


def _frozen_storage(value: np.ndarray | pd.DataFrame | pd.Series) -> Any:
    if isinstance(value, pd.DataFrame | pd.Series):
        # Kept tables are never handed out themselves (``handed`` copies them), so a private
        # copy of their own is out of everyone else's reach.
        return value.copy(deep=True)
    if type(value) is not np.ndarray:
        raise TypeError(f"cannot keep a {type(value).__name__}: only plain arrays are copied")
    if value.dtype.hasobject:
        kept = copy.deepcopy(value)
        kept.setflags(write=False)
        return kept
    owner = _owner(value)
    if isinstance(owner, bytes) and len(owner) == value.nbytes:
        return value
    # Copy along the axes in the order they lie in memory, so a Fortran-ordered or transposed
    # array keeps its strides.
    order = np.argsort([-abs(stride) for stride in value.strides], kind="stable")
    laid = value.transpose(order)
    storage = np.frombuffer(laid.tobytes(order="C"), dtype=value.dtype).reshape(laid.shape)
    return storage.transpose(np.argsort(order))


def _owner(array: np.ndarray) -> Any:
    owner: Any = array
    while isinstance(owner, np.ndarray):
        if owner.base is None:
            return owner
        owner = owner.base
    return owner


def _rebuilt(value: Any, part: Callable[[Any], Any]) -> Any:
    """A new ``value`` of its own dataclass from ``part`` of each field it is made from; a field
    made afresh by the class (one that takes no argument, such as a cache of kriging systems)
    starts afresh."""

    changes = {
        item.name: part(getattr(value, item.name))
        for item in dataclasses.fields(value)
        if item.init
    }
    return dataclasses.replace(value, **changes)


def handed[T](value: T) -> T:
    """A caller's own copy of a kept ``value``: new containers, tables, object arrays and
    dataclasses (a dataclass's fields that take no argument start afresh), sharing the kept
    numeric arrays, which no caller can write to."""

    return cast(T, _handed(value))


def _handed(value: Any) -> Any:
    if isinstance(value, np.ndarray):
        return copy.deepcopy(value) if value.dtype.hasobject else value
    if isinstance(value, pd.DataFrame | pd.Series):
        return value.copy(deep=True)
    if isinstance(value, dict):
        return type(value)((key, _handed(item)) for key, item in value.items())
    if isinstance(value, list):
        return [_handed(item) for item in value]
    if type(value) is tuple:
        return tuple(_handed(item) for item in value)
    if isinstance(value, tuple) and hasattr(value, "_fields"):
        return type(value)._make(_handed(item) for item in value)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return _rebuilt(value, _handed)
    if isinstance(value, set):
        return copy.copy(value)
    return value


def retained_bytes(value: Any) -> int:
    """The bytes a kept ``value`` (one ``freeze`` made) holds: each array's storage, each table
    and each string, every storage counted once however many arrays view it. The Python objects
    around them (containers, dataclasses, numbers) are small and are not counted."""

    return _retained(value, set())


def _retained(value: Any, seen: set[int]) -> int:
    if isinstance(value, np.ndarray):
        owner = _owner(value)
        if id(owner) in seen:
            return 0
        seen.add(id(owner))
        if isinstance(owner, bytes):
            size = len(owner)
        elif isinstance(owner, np.ndarray):
            size = owner.nbytes
        else:
            raise TypeError(f"cannot count an array held by a {type(owner).__name__}")
        if value.dtype.hasobject:
            size += sum(_retained(item, seen) for item in value.reshape(-1))
        return size
    if isinstance(value, pd.DataFrame | pd.Series):
        if id(value) in seen:
            return 0
        seen.add(id(value))
        return int(np.sum(value.memory_usage(deep=True, index=True)))
    if isinstance(value, str | bytes):
        if id(value) in seen:
            return 0
        seen.add(id(value))
        return sys.getsizeof(value)
    if isinstance(value, dict):
        return sum(_retained(item, seen) for item in value.values())
    if isinstance(value, list | tuple | set | frozenset):
        return sum(_retained(item, seen) for item in value)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return sum(_retained(getattr(value, item.name), seen) for item in dataclasses.fields(value))
    return 0
