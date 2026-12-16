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
again. A result is kept as ``shared_results.freeze`` copies it, in storage of its own that no one
can write to, and each caller is handed its own containers around it (``shared_results.handed``),
so neither the producer nor a caller changes what another reads. The cache never holds more than
its byte limit, counted by the storage its results retain (``shared_results.retained_bytes``):
the least recently used are dropped to make room, a dropped result is simply computed again, and
a result larger than the whole limit is handed back but not kept. Callers asking :meth:`remember`
for one key at once compute it once (``shared_results.SingleFlight``).
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, TypeVar

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.shared_results import (
    SingleFlight,
    digest,
    freeze,
    handed,
    retained_bytes,
)

__all__ = ["BODY_TEST_CACHE_BYTES", "BodyTestCache", "digest", "files_digest"]

#: The default bound on what one calculation's cache holds, as the grade fits' cache
#: (``core/drilling/grade_cache.py``). A section's estimates take two numbers per section cell
#: and distance, a joint model's three per tested cell, and a magnetic block's two per tested
#: cell, or twelve for a vector model.
BODY_TEST_CACHE_BYTES = 512 * 1024 * 1024

Value = TypeVar("Value")


def files_digest(paths: Iterable[Path]) -> str:
    """A digest of the content of ``paths``, in order: the data a test reads, wherever it is."""

    return digest([sha256_file(Path(path)) for path in paths])


class BodyTestCache:
    """The body tests of one drill calculation (see the module), holding at most
    ``limit_bytes``. A key is a tuple whose first item names the kind of test; ``counts`` gives,
    per kind, how many results were computed and how many were reused. ``held_bytes`` is what
    the kept results retain now and ``peak_bytes`` the most they have retained at once;
    ``dropped`` counts the results dropped to make room and ``declined`` those handed back
    without being kept, each larger than the whole limit."""

    def __init__(self, limit_bytes: int = BODY_TEST_CACHE_BYTES) -> None:
        self.limit_bytes = int(limit_bytes)
        self._entries: OrderedDict[tuple, tuple[Any, int]] = OrderedDict()
        self._lock = threading.Lock()
        self._flight = SingleFlight()
        self.counts: dict[str, dict[str, int]] = {}
        self.held_bytes = 0
        self.peak_bytes = 0
        self.dropped = 0
        self.declined = 0

    def _count(self, key: tuple, outcome: str) -> None:
        kind = self.counts.setdefault(str(key[0]), {"computed": 0, "reused": 0})
        kind[outcome] += 1

    def _find(self, key: tuple) -> Any | None:
        with self._lock:
            found = self._entries.get(key)
            if found is None:
                return None
            self._entries.move_to_end(key)
            return found[0]

    def get(self, key: tuple) -> Any | None:
        """The caller's copy of the result kept under ``key``, or ``None``."""

        found = self._find(key)
        if found is None:
            return None
        with self._lock:
            self._count(key, "reused")
        return handed(found)

    def _keep(self, key: tuple, value: Any) -> Any:
        kept = freeze(value)
        size = retained_bytes(kept)
        with self._lock:
            self._count(key, "computed")
            replaced = self._entries.pop(key, None)
            if replaced is not None:
                self.held_bytes -= replaced[1]
            if size > self.limit_bytes:
                self.declined += 1
                return kept
            while self.held_bytes + size > self.limit_bytes:
                _, (_, dropped) = self._entries.popitem(last=False)
                self.held_bytes -= dropped
                self.dropped += 1
            self._entries[key] = (kept, size)
            self.held_bytes += size
            self.peak_bytes = max(self.peak_bytes, self.held_bytes)
        return kept

    def keep(self, key: tuple, value: Value) -> Value:
        """Keep ``value``, just computed, under ``key`` and hand back the caller's copy."""

        return handed(self._keep(key, value))

    def remember(self, key: tuple, make: Callable[[], Value]) -> Value:
        """The result kept under ``key``, or ``make()`` kept there."""

        value, computed = self._flight.run(
            key, lambda: self._find(key), lambda: self._keep(key, make())
        )
        if not computed:
            with self._lock:
                self._count(key, "reused")
        return handed(value)
