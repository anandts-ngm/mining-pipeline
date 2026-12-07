"""Sparse regularisation with a final data-misfit check, a fixed trade-off to convergence, and
the record of a cooling fit's path.

Each directive records why it ended its fit (``stop_reason``), so a fit's record can say whether
it settled or ran out of a budget (``solvers.stop_reason``).

The magnetic, DC/IP and radiometric inversions all use these directives, so they live outside
any one method: a method's code identity, which keys its checkpoints and numerical reuse, then
holds no module of another method.
"""

import numpy as np
from simpeg.directives import InversionDirective, UpdateIRLS

#: The ways a fit ends, as its record names them.
IRLS_CONVERGED = "irls_converged"
IRLS_CYCLE_LIMIT = "irls_cycle_limit"
OBJECTIVE_SETTLED = "objective_settled"
TARGET_MISFIT = "target_misfit"
ITERATION_LIMIT = "iteration_limit"
OPTIMIZER_TOLERANCE = "optimizer_tolerance"


class TargetMisfitIRLS(UpdateIRLS):
    """Freeze IRLS weights at its limit, then finish fitting within the optimizer budget.

    ``stop_reason`` is ``irls_converged`` once the sparse weights stopped changing at the target
    misfit, and ``irls_cycle_limit`` once the cycles ran out first: the weights were then frozen
    unsettled, whatever misfit the fit went on to reach. Allowed no cycles, the directive stops
    the fit where its smooth stage first reaches the target misfit, before any sparse weights
    apply, so its reason is ``target_misfit``.
    """

    stop_reason: str | None = None

    def stopping_criteria(self):
        stop = super().stopping_criteria()
        if stop:
            self.stop_reason = (
                TARGET_MISFIT
                if self.max_irls_iterations == 0
                else IRLS_CYCLE_LIMIT
                if self.metrics.irls_iteration_count == self.max_irls_iterations
                else IRLS_CONVERGED
            )
        return stop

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

    @property
    def irls_cycles(self) -> int:
        return int(self.metrics.irls_iteration_count)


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
    stop_reason: str | None = None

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
            self.stop_reason = OBJECTIVE_SETTLED
        self._last = (value, misfit)


class CoolingPath(InversionDirective):
    """What each iteration of a cooling fit was fitted at and what it reached: its trade-off,
    data misfit and model norm, and its model where ``keep_models`` asks for them.

    It stands before the directive that cools the trade-off, so it reads the trade-off the
    iteration used. A directive standing after reads the one already halved for the next
    iteration, which is what ``SaveOutputEveryIteration`` records beside the same misfit.
    """

    def __init__(self, *, keep_models: bool = False, **kwargs):
        super().__init__(**kwargs)
        self.keep_models = keep_models
        self.initialize()

    def initialize(self):
        self.beta: list[float] = []
        self.phi_d: list[float] = []
        self.phi_m: list[float] = []
        self.models: list[np.ndarray] = []

    def endIter(self):
        self.beta.append(float(self.invProb.beta))
        self.phi_d.append(float(self.invProb.phi_d))
        self.phi_m.append(float(self.invProb.phi_m))
        if self.keep_models:
            # Single precision: a path holds one model per iteration, and each is only the
            # starting point of a fit that settles in double precision.
            self.models.append(np.asarray(self.opt.xc, dtype=np.float32).copy())

    def record(self) -> dict[str, list[float]]:
        return {"beta": list(self.beta), "phi_d": list(self.phi_d), "phi_m": list(self.phi_m)}


def stop_reason(optimizer, schedule) -> dict:
    """Why a fit ended and how many IRLS cycles it ran: the iteration budget first, since a fit
    that spent it stopped whatever its directives were doing; then the reason its stopping
    directive recorded; a fit cooled to its target misfit stops there; else the optimizer's own
    tolerances ended it."""

    iterations = int(getattr(optimizer, "iter", 0))
    maximum = int(getattr(optimizer, "maxIter", 0))
    irls = next((item for item in schedule if isinstance(item, TargetMisfitIRLS)), None)
    recorded = next(
        (
            getattr(item, "stop_reason", None)
            for item in schedule
            if getattr(item, "stop_reason", None)
        ),
        None,
    )
    cooled = any(type(item).__name__ == "TargetMisfit" for item in schedule)
    if maximum and iterations >= maximum:
        reason = ITERATION_LIMIT
    elif recorded:
        reason = str(recorded)
    elif cooled:
        reason = TARGET_MISFIT
    else:
        reason = OPTIMIZER_TOLERANCE
    record = {"stop_reason": reason}
    if irls is not None:
        record.update(
            irls_cycles=irls.irls_cycles,
            maximum_irls_cycles=int(irls.max_irls_iterations),
            irls_started=irls.metrics.start_irls_iter is not None,
        )
    return record
