"""An acceptance test of the linearised posterior's ratio on the cells near a body's level,
against the dense inverse of a small problem whose answer is known (audit finding NUM-03).

The estimate's own check solves 16 sampled cells again and says the estimate is verified where
every reference solve converged. That shows the error's typical size, not its largest, and not
its size on the cells whose weight decides something: the cells between a body's cutoffs, whose
membership of the body moves with the cutoff and whose committed mass the information scales.
Here the whole posterior is known (the dense inverse of the Hessian and of the prior), so the
estimate's ratio, the information it gives and the drill calculation's reading of a member
weighed by it are compared with the reference on exactly those cells. The acceptance levels
are recorded in ``design/audit_13cc647d_resolution/owner_decisions_20261215/stats_geometry/
NUM-03/criteria.md``, written before the results were seen.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from mining_pipeline.core.interpretation.posterior_weight import cell_information
from mining_pipeline.core.interpretation.target_sources import GridMember, geophysical_source
from mining_pipeline.core.interpretation.target_table import BRACKET_PERCENTILES, LEVEL_PERCENTILE
from mining_pipeline.core.linearised_posterior import PosteriorSettings, posterior_spread
from tests.helpers.posterior import linear_problem_with_readings

#: The acceptance levels of criteria.md: the largest ratio error (A1) and information error (A2)
#: on near-threshold cells, and the largest change of committed target mass there as a share of
#: the reliability (A4). A3 asks the cells of largest committed target mass to be the same set.
RATIO_TOLERANCE = 0.01
INFORMATION_TOLERANCE = 0.02
MASS_TOLERANCE = 0.01
RELIABILITY = 0.3
WIDTH_FRACTION = 0.25


def fitted_problem(seed: int = 3) -> dict[str, Any]:
    """The 800-cell problem with a known answer: a compact body of value 1 in a background of
    zero, 10 to 40 m deep, read by the 60 sensors with unit noise and fitted by the regularised
    least squares whose posterior is ``(H + P)^-1``."""

    centres, operator, hessian, jacobian = linear_problem_with_readings(seed=seed)
    inside = (
        (centres[:, 0] > 30.0)
        & (centres[:, 0] < 70.0)
        & (centres[:, 1] > 30.0)
        & (centres[:, 1] < 70.0)
        & (centres[:, 2] < -10.0)
        & (centres[:, 2] > -40.0)
    )
    truth = inside.astype(float)
    readings = jacobian @ truth + np.random.default_rng(seed).normal(size=len(jacobian))
    model = np.linalg.solve(hessian, jacobian.T @ readings)
    prior_variance = np.diag(np.linalg.inv(operator.prior.toarray()))
    reference = np.sqrt(np.diag(np.linalg.inv(hessian)) / prior_variance)
    return {
        "centres": centres,
        "operator": operator,
        "model": model,
        "truth": truth,
        "reference_ratio": reference,
    }


def near_threshold(model: np.ndarray) -> np.ndarray:
    """The cells between a body's cutoffs: valued from the lower bracket percentile to the
    upper (``target_table.BRACKET_PERCENTILES`` about the body level ``LEVEL_PERCENTILE``)."""

    low, high = (float(np.percentile(model, q)) for q in BRACKET_PERCENTILES)
    return (model >= low) & (model <= high)


def committed_target(model: np.ndarray, information: np.ndarray) -> np.ndarray:
    """The target mass one member of ``model`` commits per cell when weighed by
    ``information``, averaged over its options at the body level and its bracket, as the drill
    calculation reads a geophysical member (``target_sources.geophysical_source``)."""

    member = GridMember("model", model, np.ones(len(model), bool), weight=information)
    source = geophysical_source(
        "model",
        [member],
        threshold_percentiles=sorted((LEVEL_PERCENTILE, *BRACKET_PERCENTILES)),
        reliability=RELIABILITY,
        width_fraction=WIDTH_FRACTION,
    )
    return np.mean([source.layer(i).target for i in range(len(source.options))], axis=0)


def acceptance(model, estimated_ratio, reference_ratio) -> dict[str, Any]:
    """The estimate against the reference on the near-threshold cells of ``model``: the largest
    ratio and information errors, the largest change of committed target mass, whether the
    cells of largest committed mass (as many as reach the body level) are the same, and
    whether every criterion holds."""

    near = near_threshold(model)
    estimated, reference = cell_information(estimated_ratio), cell_information(reference_ratio)
    mass_estimated = committed_target(model, estimated)
    mass_reference = committed_target(model, reference)
    count = int((model >= np.percentile(model, LEVEL_PERCENTILE)).sum())
    top_estimated = set(np.argsort(-mass_estimated, kind="stable")[:count].tolist())
    top_reference = set(np.argsort(-mass_reference, kind="stable")[:count].tolist())
    found = {
        "near_threshold_cells": int(near.sum()),
        "largest_ratio_error": float(np.abs(estimated_ratio - reference_ratio)[near].max()),
        "largest_information_error": float(np.abs(estimated - reference)[near].max()),
        "largest_mass_change": float(np.abs(mass_estimated - mass_reference)[near].max()),
        "top_cells": count,
        "top_cells_shared": len(top_estimated & top_reference),
    }
    found["accepted"] = bool(
        found["largest_ratio_error"] <= RATIO_TOLERANCE
        and found["largest_information_error"] <= INFORMATION_TOLERANCE
        and found["top_cells_shared"] == count
        and found["largest_mass_change"] <= MASS_TOLERANCE * RELIABILITY
    )
    return found


def test_the_estimate_of_record_is_accepted_on_the_cells_near_a_body_s_level():
    problem = fitted_problem()
    spread = posterior_spread(problem["operator"], problem["centres"], 10.0)
    found = acceptance(problem["model"], spread.ratio, problem["reference_ratio"])
    assert spread.record["check"]["verified"] is True
    # The near-threshold cells are the 15 % of the model between the 80th and 95th percentiles.
    assert found["near_threshold_cells"] == 120
    assert found["accepted"], found


def test_a_verified_check_is_no_acceptance_of_the_ratio_near_the_level():
    """A rank cap of eight directions leaves out much of the variance the readings remove. The
    16-cell check's reference solves converge, so the estimate says it is verified, yet on the
    near-threshold cells its ratio misses the reference by up to 0.72 and nine of the 80 cells
    of largest committed mass change."""

    problem = fitted_problem()
    capped = posterior_spread(
        problem["operator"],
        problem["centres"],
        10.0,
        settings=PosteriorSettings(max_rank=8, block=4),
    )
    found = acceptance(problem["model"], capped.ratio, problem["reference_ratio"])
    assert capped.record["check"]["verified"] is True
    assert capped.record["data_directions"]["stopped"] == "rank cap"
    assert not found["accepted"]
    assert found["largest_ratio_error"] > RATIO_TOLERANCE
    assert found["top_cells_shared"] < found["top_cells"]


def test_the_acceptance_holds_the_reference_to_itself_and_refuses_a_flat_ratio():
    """Degenerate cases: the reference accepts itself with no error, and a ratio of one
    everywhere (a posterior that says the readings fix nothing) is refused."""

    problem = fitted_problem()
    model, reference = problem["model"], problem["reference_ratio"]
    itself = acceptance(model, reference, reference)
    assert itself["accepted"] and itself["largest_ratio_error"] == 0.0
    assert itself["top_cells_shared"] == itself["top_cells"]
    assert not acceptance(model, np.ones_like(reference), reference)["accepted"]
