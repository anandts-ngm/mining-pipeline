"""The body tests of one drill calculation, kept so a sensitivity variant reuses what it does
not change.

A drill calculation reads its geophysical members (:mod:`geophysical_members`) once for the run
and again for every sensitivity variant whose overrides touch ``geophysics``. Each reading with
a declared ``body_test`` tests bodies (:mod:`body_detection`) beside every IP line, joint 3-D
model and magnetic block it reads, against a background fitted to their readings by REML, and
the tests took most of the time a variant spent on its geophysics (profiles of 2 December
2026). Each test is a pure function of the files it reads and the settings it is given, so the
tests (:mod:`body_tests`) keep each in the run's :class:`BodyTestCache` under a key naming all
of them, and a reading whose key is kept is handed the result computed before, the same bit for
bit as computing it again:

- a background's covariance, the REML fit of :func:`body_detection.fit_background`, by a digest
  of the readings' positions, values, uncertainties and trend and the fit's settings, so a test
  of other cells or other cubes against the same readings fits nothing again;
- a section's estimates at one distance across its line, by the content of the section's
  model, readings and record files, the cube's size and the distance, so a variant reading the
  lines farther out tests only the distances the run did not;
- a joint 3-D model's test, by the content of its model, record and fitted-readings files, the
  cube's size and the tested cells' centres;
- a magnetic block's test, by the content of its readings and record files, its kind, the cube's
  size and the tested cells' indices, centres and ground.

What the tests are computed from is not kept: a line's or a model's sensitivity and a
background's factorised covariance are large, and are rebuilt where a test must be computed
again. Entries are dropped, least recently used first, once together they hold more than the
cache's byte limit; a dropped result is simply computed again. A kept result's arrays are
read-only and each caller is handed its own containers around them (``shared_results.freeze``
and ``handed``), so no caller changes what another reads; callers asking :meth:`remember` for
one key at once compute it once (``shared_results.SingleFlight``).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any, TypeVar

import numpy as np

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.shared_results import SingleFlight, freeze, handed

__all__ = ["BODY_TEST_CACHE_BYTES", "BodyTestCache", "digest", "files_digest"]

#: The default bound on what one calculation's cache holds, as the grade fits' cache
#: (``core/drilling/grade_cache.py``). A section's estimates take two numbers per section cell
#: and distance, a joint model's three per tested cell, and a magnetic block's two per tested
#: cell, or twelve for a vector model.
BODY_TEST_CACHE_BYTES = 512 * 1024 * 1024

Value = TypeVar("Value")


def digest(*parts: Any) -> str:
    """A SHA-256 digest of arrays and JSON-like values, in order."""

    hasher = hashlib.sha256()
    for part in parts:
        if isinstance(part, np.ndarray):
            hasher.update(str((part.dtype.str, part.shape)).encode())
            hasher.update(np.ascontiguousarray(part).tobytes())
        else:
            hasher.update(json.dumps(part, sort_keys=True, default=str).encode())
        hasher.update(b"|")
    return hasher.hexdigest()


def files_digest(paths: Iterable[Path]) -> str:
    """A digest of the content of ``paths``, in order: the data a test reads, wherever it is."""

    return digest([sha256_file(Path(path)) for path in paths])


def _nbytes(value: Any) -> int:
    if isinstance(value, np.ndarray):
        return int(value.nbytes)
    if isinstance(value, Mapping):
        return sum(_nbytes(item) for item in value.values())
    if isinstance(value, list | tuple):
        return sum(_nbytes(item) for item in value)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return sum(_nbytes(getattr(value, item.name)) for item in dataclasses.fields(value))
    return 0


class BodyTestCache:
    """The body tests of one drill calculation (see the module), at most ``limit_bytes`` of
    them. A key is a tuple whose first item names the kind of test; ``counts`` gives, per kind,
    how many results were computed and how many were reused."""

    def __init__(self, limit_bytes: int = BODY_TEST_CACHE_BYTES) -> None:
        self.limit_bytes = int(limit_bytes)
        self._entries: OrderedDict[tuple, tuple[Any, int]] = OrderedDict()
        self._lock = threading.Lock()
        self._flight = SingleFlight()
        self.counts: dict[str, dict[str, int]] = {}

    def _count(self, key: tuple, outcome: str) -> None:
        kind = self.counts.setdefault(str(key[0]), {"computed": 0, "reused": 0})
        kind[outcome] += 1

    def get(self, key: tuple) -> Any | None:
        """The caller's copy of the result kept under ``key``, or ``None``."""

        with self._lock:
            found = self._entries.get(key)
            if found is None:
                return None
            self._entries.move_to_end(key)
            self._count(key, "reused")
        return handed(found[0])

    def keep(self, key: tuple, value: Value) -> Value:
        """Keep ``value``, just computed, under ``key`` and hand back the caller's copy."""

        freeze(value)
        with self._lock:
            self._entries[key] = (value, _nbytes(value))
            self._entries.move_to_end(key)
            self._count(key, "computed")
            total = sum(size for _, size in self._entries.values())
            # Down to no result at all: one larger than the whole bound is handed back but not
            # kept (REP-05).
            while total > self.limit_bytes and self._entries:
                _, (_, size) = self._entries.popitem(last=False)
                total -= size
        return handed(value)

    def remember(self, key: tuple, make: Callable[[], Value]) -> Value:
        """The result kept under ``key``, or ``make()`` kept there."""

        found = self.get(key)
        if found is not None:
            return found
        computed: list[bool] = []

        def compute() -> Value:
            computed.append(True)
            return self.keep(key, make())

        result = self._flight.run(key, compute)
        if not computed:
            with self._lock:
                self._count(key, "reused")
        return handed(result)
