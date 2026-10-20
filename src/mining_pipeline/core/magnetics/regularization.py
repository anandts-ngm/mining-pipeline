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
    """Stop a fit at a fixed trade-off once an iteration changes its objective by under 0.1 %
    and its data misfit by under ``misfit_change`` (1 % unless set).

    Each fit of a reference-model DOI pair converges at a fixed trade-off, chosen so that the
    converged fit sits at the target misfit, instead of cooling to that misfit and stopping
    there unsettled (``core/reference_doi.py``). The search for that trade-off reads the
    converged data misfit, and the objective alone does not show it: where the regularisation
    is most of the objective, as in the Skarn MAG_B01 pair at 25 to 100 times the misfit, the
    objective settles to 0.1 % while the misfit still moves by a third from one iteration to
    the next. A tighter objective tolerance kept the DC pairs of the Zuun lines iterating to
    the budget of 40 for changes far below what the index can resolve.
    """

    relative_change = 1e-3

    def __init__(self, misfit_change: float = 1e-2, **kwargs):
        super().__init__(**kwargs)
        self.misfit_change = misfit_change

    def initialize(self):
        self._last = None

    def endIter(self):
        value = float(self.invProb.phi_d + self.invProb.beta * self.invProb.phi_m)
        misfit = float(self.invProb.phi_d)
        if (
            self._last is not None
            and abs(self._last[0] - value) <= self.relative_change * abs(self._last[0])
            and abs(self._last[1] - misfit) <= self.misfit_change * abs(misfit)
        ):
            self.opt.stopNextIteration = True
        self._last = (value, misfit)
