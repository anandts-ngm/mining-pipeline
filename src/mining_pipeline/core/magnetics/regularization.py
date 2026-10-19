"""Sparse regularisation with a final data-misfit check, and a fixed trade-off to convergence."""

import numpy as np
from simpeg.directives import InversionDirective, UpdateIRLS


class TargetMisfitIRLS(UpdateIRLS):
    """Freeze IRLS weights at its limit, then finish fitting within the optimizer budget."""

    def endIter(self):
        super().endIter()
        target = self.misfit_from_chi_factor(self.chifact_target)
        if (
            self.opt.stopNextIteration
            and np.isfinite(self.invProb.phi_d)
            and self.invProb.phi_d > target * (1.0 + self.misfit_tolerance)
        ):
            self.opt.stopNextIteration = False
            # UpdateIRLS returns before applying its cooling factor when its cycle limit is met.
            self.invProb.beta /= max(1.0, self.cooling_factor)


class ObjectiveSettled(InversionDirective):
    """Stop a fit at a fixed trade-off once its objective changes by under 1 % an iteration.

    The reference-model DOI pairs converge at one trade-off instead of cooling to a misfit
    target (``core/reference_doi.py``). A tighter tolerance kept the DC pairs of the Zuun
    lines iterating to the budget of 40 for changes far below what the index can resolve.
    """

    relative_change = 1e-3

    def initialize(self):
        self._last = None

    def endIter(self):
        value = float(self.invProb.phi_d + self.invProb.beta * self.invProb.phi_m)
        if self._last is not None and abs(self._last - value) <= self.relative_change * abs(
            self._last
        ):
            self.opt.stopNextIteration = True
        self._last = value
