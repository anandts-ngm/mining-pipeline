"""Depth of investigation of the magnetic models.

Two measures. The Oldenburg & Li (1999) reference-model pair re-runs the scalar inversion twice
and reads where the data, rather than the reference, decide the model. The sensitivity DOI
(``core/sensitivity_doi.py``) reads the same question from the data-weighted Jacobian the fit
already holds, so it costs nothing and applies to the MVI model as well. Each model is judged
against the pair where a usable pair exists and against the sensitivity DOI otherwise, and its
record says which.
"""

from __future__ import annotations

import functools
from typing import TypedDict

import numpy as np

from mining_pipeline.core.magnetics.model_quality import doi_pair_usable
from mining_pipeline.core.magnetics.solvers import _iterations, _scalar_inversion
from mining_pipeline.core.reference_doi import (
    PAIR_NRMS_TOLERANCE,
    pair_misfit,
    reference_pair_index,
    trade_off_at_target,
)
from mining_pipeline.core.sensitivity_doi import doi_agreement, sensitivity_doi_index

ASSESSMENT_REGION = "volume-weighted surveyed footprint within core depth; padding excluded"


def assessment_region(mesh, active, prepared, *, footprint, core_depth_m):
    """Depth below the surface of every active cell, and the core a DOI is assessed over.

    The core is the ground below the surface, within the core depth and under the surveyed
    footprint: padding cells describe the mesh, not the survey.
    """

    from scipy.interpolate import NearestNDInterpolator
    from shapely import contains_xy

    centres = mesh.cell_centers[active]
    topography = np.asarray(prepared["topography"], float)
    surface = NearestNDInterpolator(topography[:, :2], topography[:, 2])(centres[:, :2])
    depths = surface - centres[:, 2]
    core = np.isfinite(depths) & (depths >= 0) & (depths <= core_depth_m)
    if footprint is not None:
        core &= contains_xy(footprint, centres[:, 0], centres[:, 1])
    return depths, core


def estimate_scalar_doi(mesh, active, prepared, *, settings, lower, upper, footprint, core_depth_m):
    metadata = {
        "status": "NOT_ESTIMATED",
        "applies_to": "scalar susceptibility only",
        "display_min_sensitivity_percentile": settings.voxel_min_sensitivity_percentile,
    }
    if not settings.reference_pair_requested:
        return {}, {**metadata, "status": "NOT_REQUESTED"}
    diagnostics: dict = {}
    # Twice a production fit's budget: at a fixed trade-off the bounded fit's misfit creeps
    # (``solvers._scalar_fit``), and on Skarn MAG_B01 most fits near the target still moved by
    # over 0.1 % an iteration after 25.
    smooth = functools.partial(
        _doi_smooth_run,
        mesh,
        active,
        prepared,
        settings=settings,
        count=int(active.sum()),
        iterations=max(50, 2 * _iterations(settings, 8)),
        lower=lower,
        upper=upper,
    )
    # Each fit of the pair converges at the trade-off that puts it at the target misfit; the
    # zero-reference fit starts from a cooled fit, the other from it (``core/reference_doi.py``).
    observations = len(prepared["observed"])
    cooled_diagnostics: dict = {}
    cooled = smooth(0.0, diagnostics=cooled_diagnostics)
    metadata["smooth_pair_convergence"] = diagnostics
    cooled_run = cooled_diagnostics["reference_0"]
    metadata["trade_off"] = {
        "cooled": {key: cooled_run.get(key) for key in ("beta", "iterations", "phi_d")}
    }
    if not doi_pair_usable({"cooled": cooled_run, "same": cooled_run}, observations):
        metadata["reason"] = (
            "The smooth fit that sets the pair's trade-off did not reach the target misfit "
            "within its iterations; no DOI field is published."
        )
        return {}, metadata

    def at_target(doi_reference, beta, initial):
        def converge(trial, model):
            run: dict = {}
            fitted = smooth(doi_reference, diagnostics=run, beta=trial, initial=model)
            record = run[f"reference_{doi_reference:g}"]
            settled = not record.get("iteration_limit_reached", False)
            return (record, fitted), record.get("phi_d", np.nan), fitted, settled

        return trade_off_at_target(converge, beta, initial, target_phi=observations)

    landed = cooled_run.get("trade_off", {})
    if landed.get("rule") == "l_curve_corner":
        # A search for the target past the corner would only shrink the trade-off until the
        # model fits the noise, and a pair off its target makes no reference-model DOI.
        metadata["trade_off"]["first"] = {
            "beta": landed["beta"],
            "reached": False,
            "fits": landed["fits"],
        }
        metadata["reason"] = (
            "The smooth fit's target lies past the corner of its L-curve, so no trade-off puts "
            "the pair at it; no DOI field is published."
        )
        return {}, metadata
    if landed.get("rule") == "landed_at_target":
        # The solver has already chosen the cooled fit's trade-off among settled fits
        # (``solvers._landed``).
        first_beta, fitted = landed["beta"], (cooled_run, cooled)
        search = {"reached": landed["reached"], "fits": landed["fits"]}
    else:
        first_beta, fitted, search = at_target(0.0, cooled_run.get("beta"), cooled)
    metadata["trade_off"]["first"] = {"beta": first_beta, **search}
    if not search["reached"] or fitted is None:
        metadata["reason"] = (
            "No trade-off brought the converged zero-reference fit to the target misfit; no DOI "
            "field is published."
        )
        return {}, metadata
    diagnostics["reference_0"], first = fitted
    reference = _doi_reference(first, settings)
    if reference is None:
        metadata["reason"] = "The smooth model provides no finite nonzero reference scale."
        return {}, metadata
    metadata["reference_models_si"] = [0.0, reference]
    second_beta, fitted, search = at_target(reference, first_beta, first)
    metadata["trade_off"]["second"] = {"beta": second_beta, **search}
    if not search["reached"] or fitted is None:
        metadata["reason"] = (
            "No trade-off brought the converged reference fit to the target misfit; no DOI "
            "field is published."
        )
        return {}, metadata
    diagnostics[f"reference_{reference:g}"], second = fitted
    nrms = [
        float(np.sqrt(max(float(run.get("phi_d") or np.nan), 0.0) / observations))
        for run in diagnostics.values()
    ]
    metadata["pair_misfit"] = pair_misfit(*nrms)
    if not doi_pair_usable(diagnostics, observations):
        metadata["reason"] = (
            "The reference pair did not both fit the assigned uncertainties within NRMS 1.2 "
            "without exhausting the iteration budget; no DOI field is published."
        )
        return {}, metadata
    if not metadata["pair_misfit"]["comparable"]:
        metadata["reason"] = (
            f"The two reference fits end at normalised misfits {nrms[0]:.2f} and {nrms[1]:.2f}, "
            f"more than {PAIR_NRMS_TOLERANCE} apart; no DOI field is published."
        )
        return {}, metadata
    depths, core = assessment_region(
        mesh, active, prepared, footprint=footprint, core_depth_m=core_depth_m
    )
    if not core.any():
        metadata["reason"] = "No active cell is inside the surveyed core."
        return {}, metadata
    centres = mesh.cell_centers[active]
    index, index_record = reference_pair_index(
        first,
        second,
        0.0,
        reference,
        centres=centres,
        widths=mesh.h_gridded[active],
        depths=depths,
        survey_columns=_under_footprint(centres, footprint),
        threshold=settings.doi_threshold,
    )
    usable = index_record.pop("usable")
    metadata.update(index_record)
    if not usable:
        return {}, metadata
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
            "method": (
                "Two smooth scalar reference models without sensitivity weighting, each "
                "converged at the target misfit, scaled to 1 at the bottom of the mesh and "
                "enveloped down each column (Oldenburg & Li 1999)"
            ),
            "reference_basis": "configured"
            if settings.doi_reference_susceptibility_si is not None
            else "p90 of smooth zero-reference model",
            "threshold": settings.doi_threshold,
            **summary,
            "assessment_region": ASSESSMENT_REGION,
            "depth_bin_m": cell,
            "reading": "Reference-model sensitivity, not a probability. Null depth means no threshold crossing within the assessed core; not unlimited depth resolution.",
        }
    )
    return {"doi_index": index, "depth_below_surface_m": depths}, metadata


def _under_footprint(centres, footprint):
    if footprint is None:
        return np.ones(len(centres), dtype=bool)
    from shapely import contains_xy

    return contains_xy(footprint, centres[:, 0], centres[:, 1])


def sensitivity_doi(mesh, active, sensitivity, *, settings, depths, core, applies_to):
    """A model's sensitivity DOI index and record, scaled and summarised over ``core``.

    ``sensitivity`` is the model's data-weighted Jacobian column norm per active cell.
    """

    record: dict = {"applies_to": applies_to}
    if not np.asarray(core, bool).any():
        index = np.full(int(np.asarray(active).sum()), np.nan)
        return index, {
            **record,
            "status": "NOT_ESTIMATED",
            "reason": "No active cell is inside the surveyed core.",
        }
    volumes = np.prod(mesh.h_gridded[active], axis=1)
    index, measured = sensitivity_doi_index(
        sensitivity,
        volumes,
        mode=settings.doi_sensitivity_mode,
        cutoff=settings.doi_sensitivity_cutoff,
        threshold=settings.doi_threshold,
        population=core,
    )
    record.update(measured)
    if record["status"] == "ESTIMATED":
        cell = float(np.min(mesh.h_gridded[active]))
        record.update(
            doi_depth_summary(
                index[core],
                depths[core],
                threshold=settings.doi_threshold,
                bin_m=cell,
                weights=volumes[core],
            ),
            assessment_region=ASSESSMENT_REGION,
            depth_bin_m=cell,
        )
    return index, record


def judged_doi(pair, sensitivity, *, settings, volumes, core, basis: str | None = None):
    """The DOI a model is judged against, with the record saying which.

    ``pair`` is the reference-pair fields and record (no ``doi_index`` field when the pair was
    not run or not usable) and ``sensitivity`` the sensitivity index and record. ``basis``
    (``settings.doi_basis`` unless given) chooses. Under ``usable_pair`` a usable pair is the
    stricter test of the model's own regularisation and wins, and the sensitivity DOI stands in
    wherever there is none. Under ``sensitivity`` every model is judged on its sensitivity DOI,
    and a usable pair's index is kept beside it (``reference_pair_doi_index``) with their
    agreement, so areas whose pairs did and did not hold are judged alike. Under
    ``reference_pair`` a model without a usable pair has no judged DOI, and its record says why.
    The record's top level is that of the DOI the model is judged against, as consumers have
    always read it, with ``basis`` naming it; the other one sits beside it, and so does their
    agreement when both exist.
    """

    basis = settings.doi_basis if basis is None else basis
    pair_fields, pair_record = pair
    index, sensitivity_record = sensitivity
    fields: dict[str, np.ndarray] = {}
    if sensitivity_record.get("status") == "ESTIMATED":
        fields["sensitivity_doi_index"] = index
    shared = {
        "doi_method": settings.doi_method,
        "declared_basis": basis,
        "sensitivity": sensitivity_record,
    }
    if basis == "sensitivity" and "sensitivity_doi_index" in fields:
        fields["doi_index"] = index
        record = {**sensitivity_record, "basis": "sensitivity", "reference_pair": pair_record}
        if "doi_index" in pair_fields:
            fields["reference_pair_doi_index"] = pair_fields["doi_index"]
            record["agreement"] = doi_agreement(
                pair_fields["doi_index"],
                index,
                threshold=settings.doi_threshold,
                weights=volumes,
                mask=core,
            )
        return fields, {**record, **shared}
    if basis == "reference_pair" and "doi_index" not in pair_fields:
        return fields, {
            "status": "NOT_ESTIMATED",
            "basis": None,
            "reason": "the declared DOI basis is the reference pair, and this model has no usable "
            "pair: " + str(pair_record.get("reason") or pair_record.get("status") or "not run"),
            "reference_pair": pair_record,
            **shared,
        }
    if "doi_index" in pair_fields:
        fields["doi_index"] = pair_fields["doi_index"]
        record = {**pair_record, "basis": "reference_pair", **shared}
        if "sensitivity_doi_index" in fields:
            record["agreement"] = doi_agreement(
                pair_fields["doi_index"],
                index,
                threshold=settings.doi_threshold,
                weights=volumes,
                mask=core,
            )
        return fields, record
    if "sensitivity_doi_index" in fields:
        fields["doi_index"] = index
    return fields, {
        **sensitivity_record,
        "basis": "sensitivity" if fields else None,
        "reference_pair": pair_record,
        **shared,
    }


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
    beta: float | None = None,
    initial: np.ndarray | None = None,
) -> np.ndarray:
    """One smooth (L2) scalar inversion at a fixed reference, for the DOI pair.

    Short, unfocused and identical between the two runs apart from the reference, which is the
    only difference the index is entitled to attribute to the data.

    It runs without sensitivity weighting. The weighting multiplies each cell's regularisation,
    and with it the reference model's pull, by that cell's sensitivity, so where the data are
    blind the reference is as weak as the data and the two runs stay together instead of
    falling back to their references. On a synthetic drone survey the weighted pair called 9 %
    of the top 50 m constrained and 55 % at 200-250 m, the reverse of what the data can see;
    Oldenburg & Li's index assumes a reference term that holds everywhere. ``beta`` fixes the
    trade-off the fit converges at; without it the fit cools to the target misfit.
    """

    run_diagnostics: dict[str, object] = {}
    model, _predicted, _sensitivity = _scalar_inversion(
        mesh,
        active,
        prepared,
        diagnostics=run_diagnostics,
        settings=settings,
        reference_model=np.full(count, doi_reference),
        initial_model=np.full(count, max(doi_reference, 1e-4)) if initial is None else initial,
        norms=(2.0, 2.0, 2.0, 2.0),
        irls_iterations=0,
        max_iterations=iterations,
        lower=lower,
        upper=upper,
        sensitivity_weighting=False,
        beta=beta,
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
