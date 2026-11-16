"""The magnetic models' per-cell standard deviations from their linearised posteriors."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import numpy as np

from mining_pipeline.core.ip.linear_solver import select_solver
from mining_pipeline.core.linearised_posterior import (
    MEMORY_SHARE,
    RATIO_READING,
    PosteriorSettings,
    SpreadEstimate,
    posterior_spread,
    prior_scale,
    simpeg_normal_operator,
    spread_summary,
)
from mining_pipeline.core.resource_budget import available_memory_bytes

#: The model fields holding the standard deviations, in the models' own SI units, and their
#: ratios to the regularisation's own read as a prior.
SUSCEPTIBILITY_SD = "posterior_sd_susceptibility_si"
AMPLITUDE_SD = "posterior_sd_magnetization_amplitude_si"
SUSCEPTIBILITY_RATIO = "posterior_sd_ratio_susceptibility"
AMPLITUDE_RATIO = "posterior_sd_ratio_magnetization_amplitude"

#: How the MVI amplitude's standard deviation follows from its cell's three components.
AMPLITUDE_BASIS = (
    "first order in the amplitude: sqrt(u^T B u), B the cell's 3 x 3 posterior covariance of "
    "its Cartesian components and u the unit vector of its magnetisation; sqrt(trace B) where "
    "the amplitude is zero. Where the amplitude is below that standard deviation the amplitude "
    "is far from linear in the components and the value is only a scale (counted)"
)


class PosteriorHook:
    """Called by a magnetic solver with its kept fit's problem and model
    (``solvers._scalar_inversion(on_fitted=...)``); keeps the fit's posterior estimate.

    ``held_of(model)`` marks the cells held at a bound in a model of ``components`` values per
    cell; they are fixed at the bound and left without a standard deviation. ``population``
    is the assessed core the estimate's check is drawn from.
    """

    def __init__(
        self,
        mesh,
        active,
        settings,
        *,
        held_of: Callable[[np.ndarray], np.ndarray],
        population=None,
        components: int = 1,
    ):
        self.centres = mesh.cell_centers[active]
        self.cell = mesh.h_gridded[active].min(axis=0)
        self.settings = PosteriorSettings(
            max_rank=int(settings.inversion_posterior_max_rank),
            period_cells=int(settings.inversion_posterior_period_cells),
            check_cells=int(settings.inversion_posterior_check_cells),
        )
        self.held_of = held_of
        self.population = population
        self.components = components
        self.estimate: SpreadEstimate | None = None
        self.beta: float | None = None

    def __call__(self, problem, model) -> None:
        values = np.asarray(model, dtype=float)
        cells = len(self.centres)
        shaped = values if self.components == 1 else values.reshape((cells, -1), order="F")
        operator = simpeg_normal_operator(problem, values)
        self.beta = float(problem.beta)
        self.estimate = posterior_spread(
            operator,
            self.centres,
            self.cell,
            components=self.components,
            held=self.held_of(shaped),
            population=self.population,
            settings=self.settings,
            solver=select_solver("auto", dimension=3),
            memory_bytes=MEMORY_SHARE * available_memory_bytes(),
        )


def amplitude_sd(blocks: np.ndarray, vector: np.ndarray) -> tuple[np.ndarray, int]:
    """The standard deviation of each cell's magnetisation amplitude (``AMPLITUDE_BASIS``)
    from its components' covariance ``blocks`` and its ``vector``, and the number of cells
    whose amplitude is below it."""

    vector = np.asarray(vector, dtype=float)
    amplitude = np.linalg.norm(vector, axis=1)
    direction = np.divide(
        vector, amplitude[:, None], out=np.zeros_like(vector), where=amplitude[:, None] > 0
    )
    along = np.einsum("ia,iab,ib->i", direction, blocks, direction)
    spread = np.where(amplitude > 0, along, np.trace(blocks, axis1=1, axis2=2))
    sd = np.sqrt(np.maximum(spread, 0.0))
    weak = int((np.isfinite(sd) & (amplitude < sd)).sum())
    return sd, weak


def scalar_fields(
    hook: PosteriorHook, core, span: float
) -> tuple[dict[str, np.ndarray], dict[str, Any]]:
    """The scalar model's posterior fields and what its scope records of them; ``span`` is the
    width of the susceptibility bounds the fit was given."""

    estimate = _estimate(hook)
    spread = np.sqrt(estimate.blocks[:, 0, 0])
    prior = estimate.prior_standard_deviation
    fields = {SUSCEPTIBILITY_SD: spread, SUSCEPTIBILITY_RATIO: spread / prior}
    record = _record(hook, (SUSCEPTIBILITY_SD, SUSCEPTIBILITY_RATIO), spread, prior, core, span)
    return fields, record


def vector_fields(
    hook: PosteriorHook, vector: np.ndarray, core, span: float
) -> tuple[dict[str, np.ndarray], dict[str, Any]]:
    """The MVI model's amplitude posterior fields and what its scope records of them; ``span``
    is the amplitude ceiling."""

    estimate = _estimate(hook)
    spread, weak = amplitude_sd(estimate.blocks, vector)
    prior, _ = amplitude_sd(estimate.prior, vector)
    fields = {AMPLITUDE_SD: spread, AMPLITUDE_RATIO: spread / prior}
    record = _record(hook, (AMPLITUDE_SD, AMPLITUDE_RATIO), spread, prior, core, span)
    record.update({"amplitude_basis": AMPLITUDE_BASIS, "amplitude_below_its_sd_cells": weak})
    return fields, record


def _estimate(hook: PosteriorHook) -> SpreadEstimate:
    if hook.estimate is None:
        raise ValueError("the fit's posterior was not estimated")
    return hook.estimate


def _record(hook, names, spread, prior, core, span) -> dict[str, Any]:
    field, ratio_field = names
    return {
        "field": field,
        "unit": "SI",
        "ratio_field": ratio_field,
        "ratio": RATIO_READING,
        "solved_scale": "susceptibility (SI)"
        if hook.components == 1
        else "Cartesian magnetisation components (SI)",
        "beta": hook.beta,
        "core": spread_summary(spread, core),
        "core_ratio": spread_summary(spread / prior, core),
        **prior_scale(prior, core, span),
        "estimate": _estimate(hook).record,
    }
