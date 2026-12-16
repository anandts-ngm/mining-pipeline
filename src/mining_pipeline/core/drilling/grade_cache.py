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
into them. A fit and its products are kept as ``shared_results.freeze`` copies them, in storage
of their own that no one can write to, and every model, summary and product handed out is the
caller's own copy around that storage (``shared_results.handed``), so neither the producer nor a
caller can change what another caller reads, and the kriging systems a caller builds inside a
model are neither kept by the cache nor shared. The cache never holds more than its byte limit,
counted by the storage its fits and their products retain (``shared_results.retained_bytes``):
the least recently used fits are dropped, with their products, to make room, and a dropped fit
is simply fitted again; a fit larger than the whole limit, or a product that would take its fit
past it, is handed over but not kept. Callers asking for one fit or product at once compute it
once (``shared_results.SingleFlight``).
"""

from __future__ import annotations

import copy
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from mining_pipeline.core.datasets.shared_results import (
    SingleFlight,
    digest,
    freeze,
    handed,
    retained_bytes,
)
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

    def _found(self, key: Any) -> Any | None:
        with self._cache._lock:
            return self._entry.products.get(key)

    def kept(self, key: Any) -> Any:
        """The caller's copy of the product kept under ``key``, or None."""

        found = self._found(key)
        return None if found is None else handed(found)

    def product(self, key: Any, make: Callable[[], Any]) -> Any:
        """What ``make`` computes from this fit, computed once while the fit is kept. ``key``
        must name everything besides the fit that the product depends on."""

        def make_and_keep() -> Any:
            made = freeze(make())
            self._cache._keep_product(self, key, made)
            return made

        value, _ = self._cache._flight.run((self.key, key), lambda: self._found(key), make_and_keep)
        return handed(value)


class GradeFitCache:
    """The grade-model fits of one drill calculation (see the module), holding at most
    ``limit_bytes``. Hold-out folds may ask from several threads at once. ``held_bytes`` is what
    the kept fits and products retain now and ``peak_bytes`` the most they have retained at
    once; ``dropped`` counts the fits dropped to make room and ``declined`` the fits and
    products handed over without being kept."""

    def __init__(self, limit_bytes: int = FIT_CACHE_BYTES) -> None:
        self.limit_bytes = int(limit_bytes)
        self._entries: OrderedDict[str, _Entry] = OrderedDict()
        self._lock = threading.Lock()
        self.fitted = 0
        self.reused = 0
        self.dropped = 0
        self.declined = 0
        self.held_bytes = 0
        self.peak_bytes = 0
        self._flight = SingleFlight()

    def _admit(self, size: int, owner: str | None = None) -> bool:
        """Make room for ``size`` more bytes, beside the kept fit ``owner`` if one is named, by
        dropping the least recently used other fits; or, where they would take the cache past
        its bound even alone with ``owner``, decline them and drop nothing. The caller holds
        the lock."""

        if (self._entries[owner].size if owner is not None else 0) + size > self.limit_bytes:
            self.declined += 1
            return False
        while self.held_bytes + size > self.limit_bytes:
            oldest = next(key for key in self._entries if key != owner)
            self.held_bytes -= self._entries.pop(oldest).size
            self.dropped += 1
        return True

    def _held(self, size: int) -> None:
        self.held_bytes += size
        self.peak_bytes = max(self.peak_bytes, self.held_bytes)

    def _keep_product(self, fit: CachedFit, key: Any, made: Any) -> None:
        size = retained_bytes(made)
        with self._lock:
            # A fit already dropped keeps nothing more: its products would be held outside the
            # bound for as long as a caller held the fit.
            if self._entries.get(fit.key) is not fit._entry or not self._admit(size, fit.key):
                return
            fit._entry.products[key] = made
            fit._entry.size += size
            self._entries.move_to_end(fit.key)
            self._held(size)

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

        def find() -> _Entry | None:
            with self._lock:
                entry = self._entries.get(key)
                if entry is not None:
                    self._entries.move_to_end(key)
                return entry

        def make() -> _Entry:
            models, summary = freeze(
                fit_composites(settings, data, units, exclude_holes=excluded, seed=seed)
            )
            made = _Entry(models, summary, size=retained_bytes((models, summary)))
            with self._lock:
                self.fitted += 1
                if self._admit(made.size):
                    self._entries[key] = made
                    self._held(made.size)
            return made

        entry, computed = self._flight.run(key, find, make)
        if not computed:
            with self._lock:
                self.reused += 1
        return CachedFit(
            {element: handed(model) for element, model in entry.models.items()},
            copy.deepcopy(entry.summary),
            key,
            entry,
            self,
        )
