"""SimPEG inversion overheads removed without changing the arithmetic of a fit."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager

from simpeg import inverse_problem, maps, objective_function, regularization


class _NoCollection:
    @staticmethod
    def collect(generation: int = 2) -> int:
        return 0


_lock = threading.Lock()
_users = 0
_simpeg_gc = None


@contextmanager
def without_evaluation_gc() -> Iterator[None]:
    """Run SimPEG inversions without a full garbage collection at every objective evaluation.

    The evaluations leave only small cyclic garbage. Callers collect where a whole fit's problem
    graph and its solver state become garbage, at their stage boundaries. The original collector
    is restored when the last of any nested or concurrent uses exits, also on an exception.
    """

    global _users, _simpeg_gc
    with _lock:
        if _users == 0:
            _simpeg_gc = inverse_problem.gc
            # BaseInvProblem.evalFunction calls gc.collect() on every evaluation; with the
            # pipeline's large heap each call costs about 0.25 s, a quarter of a magnetic fit.
            inverse_problem.gc = _NoCollection  # ty: ignore[invalid-assignment]
        _users += 1
    try:
        yield
    finally:
        with _lock:
            _users -= 1
            if _users == 0:
                inverse_problem.gc = _simpeg_gc  # ty: ignore[invalid-assignment]
                _simpeg_gc = None


# Mappings whose derivative is one fixed matrix, whatever the model.
_LINEAR_MAPPINGS = (maps.IdentityMap, maps.Projection)


class _ConstantDerivative(regularization.BaseRegularization):
    """Keep ``f_m_deriv`` while the mapping and the gradient operator it came from are unchanged.

    SimPEG rebuilds ``f_m_deriv`` (the cell gradient times the mapping derivative, a sparse
    matrix product) on every ``deriv`` and ``deriv2`` call. Through a linear mapping it does not
    depend on the model, and IRLS and sensitivity updates only change the weights ``W``, which
    SimPEG keeps separately. The stored matrix is the one SimPEG would rebuild, so every product
    is computed exactly as before.
    """

    _constant_f_m_deriv: tuple | None = None

    def f_m_deriv(self, m):
        mapping = self.mapping
        if type(mapping) not in _LINEAR_MAPPINGS:
            return super().f_m_deriv(m)
        gradient = getattr(self, "cell_gradient", None)
        cached = self._constant_f_m_deriv
        if cached is None or cached[0] is not mapping or cached[1] is not gradient:
            cached = (mapping, gradient, super().f_m_deriv(m))
            self._constant_f_m_deriv = cached
        return cached[2]


class _Smallness(_ConstantDerivative, regularization.Smallness):
    pass


class _SmoothnessFirstOrder(_ConstantDerivative, regularization.SmoothnessFirstOrder):
    pass


class _SmoothnessSecondOrder(_ConstantDerivative, regularization.SmoothnessSecondOrder):
    pass


class _SparseSmallness(_ConstantDerivative, regularization.SparseSmallness):
    pass


class _SparseSmoothness(_ConstantDerivative, regularization.SparseSmoothness):
    pass


_CACHED_TERMS = {
    regularization.Smallness: _Smallness,
    regularization.SmoothnessFirstOrder: _SmoothnessFirstOrder,
    regularization.SmoothnessSecondOrder: _SmoothnessSecondOrder,
    regularization.SparseSmallness: _SparseSmallness,
    regularization.SparseSmoothness: _SparseSmoothness,
}


def cache_constant_derivatives(regularizer):
    """Let every SimPEG smallness and smoothness term of ``regularizer`` keep its ``f_m_deriv``.

    The terms keep the class SimPEG built them with as a base, so ``Sparse`` and
    ``WeightedLeastSquares`` still decide which terms exist and how they are weighted. Other
    term types are left unchanged.
    """

    pending = [regularizer]
    while pending:
        term = pending.pop()
        if isinstance(term, objective_function.ComboObjectiveFunction):
            pending.extend(term.objfcts)
        elif (cached := _CACHED_TERMS.get(type(term))) is not None:
            term.__class__ = cached
    return regularizer
