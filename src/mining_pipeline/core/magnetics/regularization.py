"""Sparse regularisation with a final data-misfit check."""

import numpy as np
from simpeg.directives import UpdateIRLS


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
