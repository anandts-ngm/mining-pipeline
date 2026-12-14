"""Grade-model fits of one drill calculation, kept so a fit that would repeat one reuses it.

A drill calculation fits its grade model (:mod:`~mining_pipeline.core.drilling.grade_model`)
for the main run, for every hold-out fold and blind test, and again for each of these under
every sensitivity variant, though a variant that leaves the ``grade_model`` block alone fits
exactly the same models. A fit is a pure function of the ``grade_model`` settings (its sampling
among them), the specification's seed, the composites it reads and the units their sources
report, so :class:`GradeFitCache` keys each fit by a digest of all of them and of the withheld
and kept holes besides: a fold is only ever handed a fit made from the holes it keeps, and a
variant that changes the grade model has its own fits.

Beside each fit the cache keeps what its callers compute from it and ask to keep
(:meth:`CachedFit.product`), such as the grid's evidence, keyed by everything else that went
into them. Entries are dropped, least recently used first, once together they hold more than
the cache's byte limit; a dropped fit is simply fitted again. A kept fit's arrays and products'
arrays are read-only (``shared_results.freeze``), and every model, summary and product handed
out is the caller's own copy around them (``shared_results.handed``), so a caller can change
nothing another caller reads, and the kriging systems a caller builds inside a model are neither
kept by the cache nor shared. Callers asking for one fit or product at once compute it once
(``shared_results.SingleFlight``).
"""

from __future__ import annotations

import copy
import hashlib
import json
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.shared_results import SingleFlight, freeze, handed
from mining_pipeline.core.drilling.grade_model import (
    DRAW_STREAM,
    ElementModel,
    fit_composites,
    grade_inputs,
)
from mining_pipeline.core.drilling.hole_evidence import HoleEvidence

__all__ = ["FIT_CACHE_BYTES", "CachedFit", "GradeFitCache", "digest"]

#: The default bound on what one calculation's cache holds. A Zuun fold's fit and its evidence
#: took about 5 MB on the composites of 3 November 2026 and the main run's, with its grid
#: description, about 25 MB, so the 28 fits of the Zuun blind-test specification, and those of
#: a variant that changes the grade model, fit well within it.
FIT_CACHE_BYTES = 512 * 1024 * 1024


def digest(*parts: Any) -> str:
    """A SHA-256 digest of arrays, tables and JSON-like values, in order."""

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


def _nbytes(value: Any) -> int:
    if isinstance(value, np.ndarray):
        return int(value.nbytes)
    if isinstance(value, pd.DataFrame):
        return int(value.memory_usage(deep=False).sum())
    if isinstance(value, dict):
        return sum(_nbytes(v) for v in value.values())
    if isinstance(value, list | tuple):
        return sum(_nbytes(v) for v in value)
    if isinstance(value, ElementModel):
        arrays = [value.xyz, value.scores, value.error_variance, value.hole, value.score_bounds]
        drawn = [array for draw in value.draws for array in (draw.latent, draw.structure)]
        return sum(_nbytes(a) for a in [*arrays, *drawn]) + _nbytes(value.variograms)
    return 0


@dataclass
class _Entry:
    models: dict[str, ElementModel]
    summary: dict[str, Any]
    products: dict[Any, Any] = field(default_factory=dict)
    size: int = 0


@dataclass
class CachedFit:
    """One fit as a caller holds it: fresh copies of the models and the summary, and the
    products its callers keep beside the fit."""

    models: dict[str, ElementModel]
    summary: dict[str, Any]
    key: str
    _entry: _Entry
    _cache: GradeFitCache

    def kept(self, key: Any) -> Any:
        """The caller's copy of the product kept under ``key``, or None."""

        with self._cache._lock:
            found = self._entry.products.get(key)
        return None if found is None else handed(found)

    def product(self, key: Any, make: Callable[[], Any]) -> Any:
        """What ``make`` computes from this fit, computed once while the fit is kept. ``key``
        must name everything besides the fit that the product depends on."""

        found = self.kept(key)
        if found is not None:
            return found

        def make_and_keep() -> Any:
            made = freeze(make())
            with self._cache._lock:
                if key not in self._entry.products:
                    self._entry.products[key] = made
                    self._entry.size += _nbytes(made)
                    self._cache._shrink()
                return self._entry.products[key]

        return handed(self._cache._flight.run((self.key, key), make_and_keep))


class GradeFitCache:
    """The grade-model fits of one drill calculation (see the module), at most ``limit_bytes``
    of them. Hold-out folds may ask from several threads at once."""

    def __init__(self, limit_bytes: int = FIT_CACHE_BYTES) -> None:
        self.limit_bytes = int(limit_bytes)
        self._entries: OrderedDict[str, _Entry] = OrderedDict()
        self._lock = threading.Lock()
        self.fitted = 0
        self.reused = 0
        self.dropped = 0
        self._flight = SingleFlight()

    def _shrink(self) -> None:
        # Down to no fit at all: a fit larger than the whole bound is handed to its caller but
        # not kept, since the bound is what a long calculation counts on (REP-05).
        total = sum(entry.size for entry in self._entries.values())
        while total > self.limit_bytes and self._entries:
            _, dropped = self._entries.popitem(last=False)
            total -= dropped.size
            self.dropped += 1

    def fit(
        self,
        settings: dict[str, Any],
        holes: HoleEvidence,
        *,
        terrain,
        exclude_holes: Iterable[str] = (),
        seed: int,
    ) -> CachedFit:
        """The grade models fitted without ``exclude_holes`` (as
        :func:`~mining_pipeline.core.drilling.grade_model.fit_grade_models`), reused when kept."""

        excluded = sorted({str(h) for h in exclude_holes})
        data, units = grade_inputs(settings, holes, terrain=terrain, exclude_holes=excluded)
        key = digest(
            settings,
            [int(seed), DRAW_STREAM],
            units,
            {"withheld": excluded, "kept": sorted({str(h) for h in data.hole_id})},
            data,
        )
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None:
                self._entries.move_to_end(key)
                self.reused += 1

        fitting: list[bool] = []

        def make() -> _Entry:
            fitting.append(True)
            models, summary = fit_composites(
                settings, data, units, exclude_holes=excluded, seed=seed
            )
            made = _Entry(freeze(models), summary, size=_nbytes(models))
            with self._lock:
                kept = self._entries.setdefault(key, made)
                self._entries.move_to_end(key)
                self.fitted += 1
                self._shrink()
            return kept

        if entry is None:
            entry = self._flight.run(key, make)
            if not fitting:
                # Another caller fitted it while this one waited.
                with self._lock:
                    self.reused += 1
        return CachedFit(
            {element: handed(model) for element, model in entry.models.items()},
            copy.deepcopy(entry.summary),
            key,
            entry,
            self,
        )
