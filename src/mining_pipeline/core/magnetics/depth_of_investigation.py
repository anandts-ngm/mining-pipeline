"""Scalar reference-model depth-of-investigation analysis."""

from __future__ import annotations

import functools
from typing import TypedDict

import numpy as np

from mining_pipeline.core.magnetics.contracts import MagneticCampaignError
from mining_pipeline.core.magnetics.model_quality import doi_pair_usable
from mining_pipeline.core.magnetics.solvers import _iterations, _scalar_inversion


def estimate_scalar_doi(mesh, active, prepared, *, settings, lower, upper, footprint, core_depth_m):
    metadata = {
        "status": "NOT_ESTIMATED",
        "applies_to": "scalar susceptibility only",
        "available_proxy": "Jacobian sensitivity",
        "display_min_sensitivity_percentile": settings.voxel_min_sensitivity_percentile,
    }
    if not settings.depth_of_investigation:
        return {}, metadata
    diagnostics: dict = {}
    smooth = functools.partial(
        _doi_smooth_run,
        mesh,
        active,
        prepared,
        settings=settings,
        count=int(active.sum()),
        iterations=max(20, _iterations(settings, 8)),
        lower=lower,
        upper=upper,
        diagnostics=diagnostics,
    )
    first = smooth(0.0)
    reference = _doi_reference(first, settings)
    metadata["smooth_pair_convergence"] = diagnostics
    if reference is None:
        metadata["reason"] = "The smooth model provides no finite nonzero reference scale."
        return {}, metadata
    second = smooth(reference)
    metadata["reference_models_si"] = [0.0, reference]
    if not doi_pair_usable(diagnostics, len(prepared["observed"])):
        metadata["reason"] = (
            "The reference pair did not both fit the assigned uncertainties within NRMS 1.2 "
            "without exhausting the iteration budget; no DOI field is published."
        )
        return {}, metadata
    from scipy.interpolate import NearestNDInterpolator
    from shapely import contains_xy

    centres = mesh.cell_centers[active]
    topography = np.asarray(prepared["topography"], float)
    surface = NearestNDInterpolator(topography[:, :2], topography[:, 2])(centres[:, :2])
    depths = surface - centres[:, 2]
    core = np.isfinite(depths) & (depths >= 0) & (depths <= core_depth_m)
    if footprint is not None:
        core &= contains_xy(footprint, centres[:, 0], centres[:, 1])
    if not core.any():
        metadata["reason"] = "No active cell is inside the surveyed core."
        return {}, metadata
    index = depth_of_investigation_index(first, second, 0.0, reference)
    cell = float(np.min(mesh.h_gridded[active]))
    summary = doi_depth_summary(
        index[core],
        depths[core],
        threshold=settings.doi_threshold,
        bin_m=cell,
        weights=np.prod(mesh.h_gridded[active][core], axis=1),
    )
    metadata.update(
        {
            "status": "ESTIMATED",
            "method": "Two smooth scalar reference models (Oldenburg & Li 1999)",
            "reference_basis": "configured"
            if settings.doi_reference_susceptibility_si is not None
            else "p90 of smooth zero-reference model",
            "threshold": settings.doi_threshold,
            **summary,
            "assessment_region": "volume-weighted surveyed footprint within core depth; padding excluded",
            "depth_bin_m": cell,
            "reading": "Reference-model sensitivity, not a probability. Null depth means no threshold crossing within the assessed core; not unlimited depth resolution.",
        }
    )
    return {"doi_index": index, "depth_below_surface_m": depths}, metadata


def _doi_smooth_run(
    mesh,
    active,
    prepared,
    doi_reference: float,
    *,
    settings,
    count: int,
    iterations: int,
    lower: np.ndarray | float,
    upper: np.ndarray | float,
    diagnostics: dict,
) -> np.ndarray:
    """One smooth (L2) scalar inversion at a fixed reference, for the DOI pair.

    Short, unfocused and identical between the two runs apart from the reference, which is the
    only difference the index is entitled to attribute to the data.
    """

    run_diagnostics: dict[str, object] = {}
    model, _predicted, _sensitivity = _scalar_inversion(
        mesh,
        active,
        prepared,
        diagnostics=run_diagnostics,
        settings=settings,
        reference_model=np.full(count, doi_reference),
        initial_model=np.full(count, max(doi_reference, 1e-4)),
        norms=(2.0, 2.0, 2.0, 2.0),
        irls_iterations=0,
        max_iterations=iterations,
        lower=lower,
        upper=upper,
    )
    diagnostics[f"reference_{doi_reference:g}"] = run_diagnostics
    return model


def _doi_reference(smooth_zero_model: np.ndarray, settings) -> float | None:
    """The second DOI reference, on the scale of the smooth run it will be compared against.

    Oldenburg & Li ask for two references that are plausible alternatives for the model under
    test. Two ways to get that wrong, and this survey found both. A constant chosen without
    looking at the data sits above everything the model recovered - 0.02 SI against a median of
    0.00075 - so both runs are dragged further than the model ever goes and the index saturates
    at 1 whatever the data say. Taking it from the *sparse* production model is subtler but also
    wrong: focusing concentrates susceptibility, so its p90 overstates the scale of the smooth
    pair that actually parameterises the index.

    So the reference comes from the first smooth run, at zero reference, which is the same
    solver on the same data with the same regularisation as the run it will be differenced
    against. ``None`` means the smooth model recovered nothing to set a scale from, and a DOI
    computed against a reference near zero would divide solver noise by solver noise and report
    the whole block unconstrained - the very artefact this is here to avoid.
    """

    configured = settings.doi_reference_susceptibility_si
    if configured is not None:
        return float(configured)
    finite = np.asarray(smooth_zero_model, float)
    finite = finite[np.isfinite(finite)]
    if not finite.size:
        return None
    reference = float(np.percentile(finite, 90.0))
    # Below this the separation is not meaningfully above what the two runs differ by from
    # convergence alone, and the index would be noise normalised by noise.
    scale = float(np.max(np.abs(finite))) if finite.size else 0.0
    if reference <= 0.0 or reference < 0.01 * scale:
        return None
    return reference


def depth_of_investigation_index(
    model_a: np.ndarray,
    model_b: np.ndarray,
    reference_a: float,
    reference_b: float,
) -> np.ndarray:
    """Oldenburg & Li (1999) DOI index, clipped to [0, 1].

    Two inversions of the same data that differ only in their reference model agree where the
    data constrain the model and drift toward their references where they do not. The index is
    the recovered difference normalised by the reference difference: ~0 constrained, ~1 not.
    """

    denominator = abs(float(reference_a) - float(reference_b))
    if denominator <= 0.0:
        raise MagneticCampaignError("DOI needs two distinct reference models")
    index = np.abs(np.asarray(model_a, float) - np.asarray(model_b, float)) / denominator
    return np.clip(index, 0.0, 1.0)


class DoiSummary(TypedDict):
    constrained_fraction: float
    doi_depth_m: float | None
    bins: int


def doi_depth_summary(
    doi: np.ndarray,
    depth_below_surface_m: np.ndarray,
    *,
    threshold: float,
    bin_m: float,
    weights: np.ndarray | None = None,
) -> DoiSummary:
    """Summarise a DOI field: constrained fraction and the depth at which constraint is lost.

    The first bin with less than half its weighted volume below the threshold marks the
    crossing. None means no crossing was found inside the assessed core, not unlimited resolution.
    """

    doi = np.asarray(doi, float)
    depth = np.asarray(depth_below_surface_m, float)
    weights = np.ones_like(doi) if weights is None else np.asarray(weights, float)
    if not np.isfinite(bin_m) or bin_m <= 0:
        raise ValueError("DOI depth bins must have positive finite width")
    valid = (
        np.isfinite(doi) & np.isfinite(depth) & (depth >= 0) & np.isfinite(weights) & (weights > 0)
    )
    if not valid.any():
        return {"constrained_fraction": 0.0, "doi_depth_m": None, "bins": 0}
    doi, depth, weights = doi[valid], depth[valid], weights[valid]
    constrained = doi < threshold
    edges = np.arange(int(np.floor(depth.max() / bin_m)) + 2) * bin_m
    doi_depth: float | None = None
    for lower, upper in zip(edges[:-1], edges[1:], strict=False):
        in_bin = (depth >= lower) & (depth < upper)
        if in_bin.sum() == 0:
            continue
        if np.average(constrained[in_bin], weights=weights[in_bin]) < 0.5:
            doi_depth = float(lower)
            break
    return {
        "constrained_fraction": float(np.average(constrained, weights=weights)),
        "doi_depth_m": doi_depth,
        "bins": int(len(edges) - 1),
    }
