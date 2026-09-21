"""Robust measurement loss for optional SimPEG inversions."""

from __future__ import annotations

import numpy as np
from simpeg import data_misfit


class HuberDataMisfit(data_misfit.L2DataMisfit):
    """Huber loss in units of the supplied measurement standard deviations."""

    def __init__(self, *args, threshold=1.5, **kwargs):
        super().__init__(*args, **kwargs)
        self.threshold = threshold

    def __call__(self, m, f=None):  # ty: ignore[invalid-method-override] -- SimPEG L2DataMisfit itself renames BaseObjectiveFunction.x to m.
        r = np.abs(self.W @ self.residual(m, f=f))
        c = self.threshold
        return float(np.sum(np.where(r <= c, r**2, 2 * c * r - c**2)))

    def deriv(self, m, f=None):
        f = self.simulation.fields(m) if f is None else f
        r = self.W @ self.residual(m, f=f)
        return 2 * self.simulation.Jtvec(
            m, self.W.T @ np.clip(r, -self.threshold, self.threshold), f=f
        )

    def deriv2(self, m, v=None, f=None):
        if v is None:
            from typing import Any, cast

            from scipy.sparse.linalg import LinearOperator

            # scipy dispatches this constructor through __new__; its static signature is narrower.
            return cast(Any, LinearOperator)(
                (len(m), len(m)), matvec=lambda vector: self.deriv2(m, vector, f=f)
            )
        f = self.simulation.fields(m) if f is None else f
        r = np.abs(self.W @ self.residual(m, f=f))
        weights = np.minimum(1.0, self.threshold / np.maximum(r, 1e-30))
        jv = self.W @ self.simulation.Jvec_approx(m, v, f=f)
        return 2 * self.simulation.Jtvec_approx(m, self.W.T @ (weights * jv), f=f)
