"""Evaluate fitted magnetic models at original receivers without storing a dense Jacobian."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from numbers import Integral
from pathlib import Path

import numpy as np

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.magnetics.contracts import MagneticCampaignError
from mining_pipeline.core.magnetics.receiver_heights import stand_above_ground
from mining_pipeline.core.magnetics.solver_resources import solver_resources
from mining_pipeline.core.magnetics.units import field_unit_vector


@dataclass
class ResponseValidation:
    summary: dict
    original: object
    aggregates: object


def _locators(frame):
    for names in (("source_id", "source_record"), ("source_file", "source_line")):
        if not all(name in frame for name in names):
            continue
        values = frame.loc[:, list(names)]
        if (
            values.isna().any().any()
            or values.astype(str).apply(lambda s: s.str.strip().eq("")).any().any()
        ):
            raise MagneticCampaignError("original magnetic record locator is missing")
        if values.duplicated().any():
            raise MagneticCampaignError("original magnetic record locators must be unique")
        return names
    raise MagneticCampaignError("original magnetic record locators are required")


def original_observation_identity(frame, *, require_locators=False):
    """Bind original fitted-frame coordinates, measurements, errors and record locators."""
    if require_locators:
        _locators(frame)
    names = tuple(
        name
        for name in (
            "source_id",
            "source_record",
            "source_file",
            "source_line",
            "line_id",
            "block_id",
        )
        if name in frame
    )
    digest = hashlib.sha256()
    digest.update(str(frame.crs).encode())
    for name, values in (
        ("x", frame.geometry.x),
        ("y", frame.geometry.y),
        ("gps_altitude_m", frame["gps_altitude_m"]),
        ("levelled_nt", frame["levelled_nt"]),
        ("uncertainty_nt", frame.get("uncertainty_nt", np.full(len(frame), np.nan))),
        ("terrain_m", frame.get("terrain_m", np.full(len(frame), np.nan))),
        (
            "gps_altitude_recorded_m",
            frame.get("gps_altitude_recorded_m", np.full(len(frame), np.nan)),
        ),
    ):
        array = np.asarray(values, dtype="<f8")
        digest.update(name.encode())
        digest.update(str(array.shape).encode())
        digest.update(array.tobytes())
    for name in names:
        digest.update(name.encode())
        for value in frame[name]:
            encoded = str(value).encode("utf8")
            digest.update(len(encoded).to_bytes(8, "little"))
            digest.update(encoded)
    return digest.hexdigest()


def predict_response(
    mesh,
    active,
    model,
    locations,
    field,
    *,
    model_type="scalar",
    batch_size=256,
    components=("tmi",),
    cell_size_m=None,
    numba_threads=None,
):
    """Linear prism response in nT at supplied east/north/up metre coordinates.

    Vector models contain Cartesian effective susceptibility, ordered x/y/z in grid axes.
    Each batch uses SimPEG's direct Choclo forward kernel; no receiver-by-cell matrix is kept.
    ``cell_size_m`` applies the same node-plane convention used by the fitted public solver.
    """
    from simpeg import maps
    from simpeg.potential_fields import magnetics

    if isinstance(batch_size, bool) or not isinstance(batch_size, Integral) or batch_size < 1:
        raise MagneticCampaignError("response batch size must be a positive integer")
    positions = np.asarray(locations, dtype=float)
    active = np.asarray(active)
    if positions.ndim != 2 or positions.shape[1] != 3 or not np.isfinite(positions).all():
        raise MagneticCampaignError("original receivers require finite east/north/up coordinates")
    if active.dtype != bool or active.shape != (mesh.n_cells,) or not active.any():
        raise MagneticCampaignError("response active cells must match the fitted mesh")
    if model_type not in {"scalar", "vector"}:
        raise MagneticCampaignError("response model must be scalar or Cartesian vector")
    count = int(active.sum())
    values = np.asarray(model, dtype=float)
    expected_shape = (count,) if model_type == "scalar" else (count, 3)
    if values.shape != expected_shape or not np.isfinite(values).all():
        raise MagneticCampaignError("response model dimensions must match active fitted cells")
    values = values.reshape(-1, order="F")
    amplitude, inclination, declination = np.asarray(field, dtype=float)
    if (
        not np.isfinite([amplitude, inclination, declination]).all()
        or amplitude <= 0
        or abs(inclination) > 90
    ):
        raise MagneticCampaignError("response inducing field must be finite and physically defined")
    if (
        not components
        or len(set(components)) != len(components)
        or not set(components) <= {"tmi", "bx", "by", "bz"}
    ):
        raise MagneticCampaignError("response components must be unique TMI or Cartesian fields")
    if cell_size_m is not None:
        if not np.isfinite(cell_size_m) or cell_size_m <= 0:
            raise MagneticCampaignError("receiver node-plane cell size must be positive and finite")
        positions = off_node_planes(positions, mesh, cell_size_m)
    output = np.empty((len(positions), len(components)), dtype=float)
    from types import SimpleNamespace

    storage = {"sensitivity_storage": "forward_only"}
    with solver_resources(storage, SimpleNamespace(inversion_numba_threads=numba_threads)):
        for start in range(0, len(positions), batch_size):
            receiver = magnetics.receivers.Point(
                positions[start : start + batch_size], components=list(components)
            )
            source = magnetics.sources.UniformBackgroundField(
                receiver_list=[receiver],
                amplitude=amplitude,
                inclination=inclination,
                declination=declination,
            )
            simulation = magnetics.simulation.Simulation3DIntegral(
                mesh=mesh,
                active_cells=active,
                chiMap=maps.IdentityMap(nP=len(values)),
                survey=magnetics.survey.Survey(source),
                model_type=model_type,
                engine="choclo",
                store_sensitivities="forward_only",
            )
            predicted = simulation.dpred(values).reshape(-1, len(components))
            if not np.isfinite(predicted).all():
                raise MagneticCampaignError("original-receiver prediction is nonfinite")
            output[start : start + len(predicted)] = predicted
    return output


def _stats(values):
    values = np.asarray(values, dtype=float)
    if not len(values):
        return None
    return {
        "count": len(values),
        "mean": float(np.mean(values)),
        "rmse": float(np.sqrt(np.mean(values * values))),
        "minimum": float(np.min(values)),
        "maximum": float(np.max(values)),
        "absolute_p50_p90_p95_p99_max": np.quantile(
            np.abs(values), [0.5, 0.9, 0.95, 0.99, 1]
        ).tolist(),
    }


def _require_metric_frame(frame, prepared):
    from pyproj import CRS

    if frame.crs is None:
        raise MagneticCampaignError(
            "original receivers require a declared projected or engineering metre CRS"
        )
    crs = CRS(frame.crs)
    axes = crs.axis_info
    if (
        not (crs.is_projected or crs.is_engineering)
        or len(axes) < 2
        or any(axis.unit_conversion_factor != 1.0 for axis in axes[:2])
        or [axis.direction for axis in axes[:2]] != ["east", "north"]
    ):
        raise MagneticCampaignError(
            "original receivers require a declared projected or engineering metre CRS with easting/northing axes"
        )
    field_crs = prepared.get("field_metadata", {}).get("crs")
    if field_crs is not None and crs != CRS(field_crs):
        raise MagneticCampaignError(
            "original receiver CRS differs from the fitted inducing-field CRS"
        )


def validate_original_response(
    mesh,
    active,
    model,
    frame,
    prepared,
    *,
    model_type="scalar",
    batch_size=256,
    original_indices=None,
    selection_basis=None,
    centroid_predicted=None,
    cell_size_m=None,
    numba_threads=None,
    aggregation_tolerance_sigma=0.1,
    include_total_field_diagnostic=False,
    bin_operator="centre",
):
    """Compare exact original-member means with the fitted aggregate-location response.

    Individual residuals and aggregate approximation errors use the fitted removed median and
    unchanged errors. Partial inspection compares only bins whose every original member was
    evaluated; it cannot qualify unevaluated records or promote acquisition/model support.
    ``bin_operator`` is the fit's (``inversion_bin_operator``): a pooled fit's prediction is
    already its readings' pooled response, so its centroid-minus-pooled error is rounding.
    """
    import pandas as pd

    _require_metric_frame(frame, prepared)
    names = _locators(frame)
    identity = original_observation_identity(frame, require_locators=True)
    if prepared.get("original_observation_sha256", identity) != identity:
        raise MagneticCampaignError("original observation identity changed since preparation")
    if prepared.get("source_observation_count", len(frame)) != len(frame):
        raise MagneticCampaignError("original observation count changed since preparation")
    membership = np.asarray(prepared.get("source_row_to_observation"))
    weights = np.asarray(prepared.get("source_weights"), dtype=float)
    count = len(prepared["observed"])
    if membership.shape != (len(frame),) or not np.issubdtype(membership.dtype, np.integer):
        raise MagneticCampaignError("exact original-row to observation membership is required")
    if weights.shape != membership.shape or not np.isfinite(weights).all() or (weights < 0).any():
        raise MagneticCampaignError("original aggregation weights must be finite and non-negative")
    if (
        (membership < -1).any()
        or (membership >= count).any()
        or (weights[membership == -1] != 0).any()
    ):
        raise MagneticCampaignError("original aggregation membership is invalid")
    mapped = membership >= 0
    weight_sums = np.bincount(membership[mapped], weights=weights[mapped], minlength=count)
    if not np.allclose(weight_sums, 1.0, rtol=1e-12, atol=1e-12):
        raise MagneticCampaignError("original aggregation weights must sum to one per observation")
    measured = frame["levelled_nt"].to_numpy(float)
    median = float(prepared["removed_median_nt"])
    if not np.isfinite(measured).all() or not np.isfinite(median):
        raise MagneticCampaignError("original field and fitted removed median must be finite")
    pooled_observed = (
        np.bincount(membership[mapped], weights=weights[mapped] * measured[mapped], minlength=count)
        - median
    )
    if not np.allclose(pooled_observed, prepared["observed"], rtol=1e-10, atol=1e-8):
        raise MagneticCampaignError(
            "original measurements do not reproduce the fitted observations"
        )
    selected = np.arange(len(frame)) if original_indices is None else np.asarray(original_indices)
    if (
        selected.ndim != 1
        or not np.issubdtype(selected.dtype, np.integer)
        or not len(selected)
        or (selected < 0).any()
        or (selected >= len(frame)).any()
        or len(np.unique(selected)) != len(selected)
    ):
        raise MagneticCampaignError(
            "validation selection must contain unique valid original row ordinals"
        )
    if len(selected) != len(frame) and not (selection_basis and selection_basis.strip()):
        raise MagneticCampaignError("partial validation requires an explicit selection basis")
    tolerance = float(aggregation_tolerance_sigma)
    if not np.isfinite(tolerance) or tolerance <= 0:
        raise MagneticCampaignError("aggregation tolerance must be positive and finite")
    field = tuple(float(prepared[name]) for name in ("amplitude", "inclination", "declination"))
    locations = np.column_stack(
        (
            frame.geometry.x.iloc[selected],
            frame.geometry.y.iloc[selected],
            frame["gps_altitude_m"].iloc[selected],
        )
    )
    locations, _raised = placed_receivers(
        locations, frame["terrain_m"].iloc[selected].to_numpy(float), mesh, active, cell_size_m
    )
    components = ("tmi", "bx", "by", "bz") if include_total_field_diagnostic else ("tmi",)
    predictions = predict_response(
        mesh,
        active,
        model,
        locations,
        field,
        model_type=model_type,
        batch_size=batch_size,
        components=components,
        numba_threads=numba_threads,
    )
    predicted = predictions[:, 0]
    fitted = (
        predict_response(
            mesh,
            active,
            model,
            prepared["locations"],
            field,
            model_type=model_type,
            batch_size=batch_size,
            numba_threads=numba_threads,
        )[:, 0]
        if centroid_predicted is None
        else np.asarray(centroid_predicted, dtype=float)
    )
    # The aggregation error is measured against the readings' own uncertainty: a block-averaged
    # bin's uncertainty also carries its representation error (``reading_uncertainty`` beside
    # ``uncertainty``), which is the very error this test measures and would hide it.
    uncertainty = np.asarray(
        prepared.get("reading_uncertainty", prepared["uncertainty"]), dtype=float
    )
    if (
        fitted.shape != (count,)
        or not np.isfinite(fitted).all()
        or uncertainty.shape != (count,)
        or not np.isfinite(uncertainty).all()
        or (uncertainty <= 0).any()
    ):
        raise MagneticCampaignError(
            "fitted predictions and observation errors must match prepared data"
        )
    member_counts = np.bincount(membership[mapped], minlength=count)
    chosen_members = membership[selected]
    eligible = chosen_members >= 0
    selected_counts = np.bincount(chosen_members[eligible], minlength=count)
    complete = np.flatnonzero((selected_counts == member_counts) & (member_counts > 0))
    pooled = np.bincount(
        chosen_members[eligible],
        weights=weights[selected][eligible] * predicted[eligible],
        minlength=count,
    )
    error = fitted[complete] - pooled[complete]
    normalized = error / uncertainty[complete]
    original = (
        frame.iloc[selected]
        .loc[
            :,
            list(
                dict.fromkeys(
                    [
                        *names,
                        *[
                            name
                            for name in ("line_id", "block_id", "gps_altitude_recorded_m")
                            if name in frame
                        ],
                    ]
                )
            ),
        ]
        .copy()
    )
    original["source_row_ordinal"] = selected
    original["observation_ordinal"] = chosen_members
    original["aggregation_weight"] = weights[selected]
    original["model_easting_m"], original["model_northing_m"], original["model_altitude_m"] = (
        locations.T
    )
    original["observed_nt"] = measured[selected] - median
    original["predicted_nt"] = predicted
    original["residual_nt"] = original["observed_nt"] - predicted
    original_sigma = frame.get("uncertainty_nt")
    if original_sigma is not None:
        original["original_declared_uncertainty_nt"] = np.asarray(original_sigma, dtype=float)[
            selected
        ]
        original_sigma = np.maximum(np.asarray(original_sigma, dtype=float)[selected], 0.25)
        if prepared.get("noise_floor_nt") is not None:
            original_sigma = np.maximum(original_sigma, float(prepared["noise_floor_nt"]))
        if not np.isfinite(original_sigma).all() or (original_sigma <= 0).any():
            raise MagneticCampaignError("original errors must be finite and positive")
        original["effective_model_uncertainty_nt"] = original_sigma
        original["normalized_residual"] = original["residual_nt"] / original_sigma
    aggregates = pd.DataFrame(
        {
            "observation_ordinal": complete,
            "original_member_count": member_counts[complete],
            "observed_nt": np.asarray(prepared["observed"])[complete],
            "centroid_predicted_nt": fitted[complete],
            "pooled_predicted_nt": pooled[complete],
            "centroid_minus_pooled_nt": error,
            "uncertainty_nt": uncertainty[complete],
            "aggregation_error_sigma": normalized,
            "pooled_residual_nt": np.asarray(prepared["observed"])[complete] - pooled[complete],
            "bin_uncertainty_nt": np.asarray(prepared["uncertainty"], dtype=float)[complete],
        }
    )
    # Whether the error the fit adds to a bin allows for its centre's bias on this model. The
    # representation term is the readings' scatter about a plane fitted to them, which a bias
    # shared by every reading of the bin (a bin set symmetrically about a peak) leaves at nil.
    representation = prepared.get("representation_uncertainty")
    if representation is not None:
        representation = np.asarray(representation, dtype=float)[complete]
        aggregates["representation_uncertainty_nt"] = representation
    against_bin_errors = {
        "complete_bins": len(complete),
        "beyond_representation_term": None
        if representation is None
        else int((np.abs(error) > representation).sum()),
        "beyond_bin_uncertainty": int(
            (np.abs(error) > aggregates["bin_uncertainty_nt"].to_numpy()).sum()
        ),
        "basis": "bins whose centre's response misses their readings' pooled response by more "
        "than the representation term the fit adds to them, and by more than their whole "
        "uncertainty; the representation term is the readings' scatter about a plane fitted to "
        "them, so a bias every reading of a bin shares is not in it",
    }
    summary = {
        "status": "COMPLETED",
        "model_type": model_type,
        "validation_scope": "ALL_ORIGINAL_OBSERVATIONS"
        if len(selected) == len(frame)
        else "PARTIAL_ORIGINAL_OBSERVATIONS",
        "selection_basis": selection_basis or "all original rows",
        "source_observations": len(frame),
        "original_rows_evaluated": len(selected),
        "complete_aggregate_rows_evaluated": len(complete),
        "fitted_observations": count,
        "original_observation_sha256": identity,
        "removed_median_nt": median,
        "inducing_field_nt_inclination_declination": list(field),
        "forward_operator": "SimPEG Choclo float64 direct linear prism TMI; arithmetic original-member pooling",
        "centroid_prediction_basis": _fitted_basis(centroid_predicted, bin_operator),
        "coordinate_axes": "grid easting, grid northing, elevation up; metres",
        "crs": str(frame.crs),
        "receiver_node_plane_cell_size_m": cell_size_m,
        "source_elevation_basis": frame.attrs.get(
            "observation_elevation_basis",
            "supplied fitted-frame elevations; absolute vertical datum not established here",
        ),
        "original_residual_nt": _stats(original["residual_nt"]),
        "original_error_basis": "Declared source errors preserved separately; effective errors use the existing 0.25 nT minimum and configured floor",
        "configured_noise_floor_nt": prepared.get("noise_floor_nt"),
        "original_normalized_residual": _stats(original["normalized_residual"])
        if original_sigma is not None
        else None,
        "centroid_minus_pooled_nt": _stats(error),
        "aggregation_error_sigma": _stats(normalized),
        "centroid_error_against_bin_errors": against_bin_errors,
        "aggregation_adequacy": {
            "status": "NOT_EVALUATED"
            if not len(complete)
            else "EXCEEDS_TOLERANCE"
            if (np.abs(normalized) > tolerance).any()
            else "WITHIN_TESTED_TOLERANCE",
            "maximum_allowed_error_sigma": tolerance,
            "applies_to": "this fitted model and evaluated complete bins only",
        },
        "qualification": "Does not validate acquisition uncertainty, geological uniqueness, vector DOI, self-demagnetization or linear-TMI adequacy; does not promote scoring eligibility.",
    }
    if include_total_field_diagnostic:
        direction = field_unit_vector(field[1], field[2])
        total = np.linalg.norm(field[0] * direction + predictions[:, 1:], axis=1) - field[0]
        original["exact_total_field_anomaly_nt"] = total
        original["total_field_minus_linear_nt"] = total - predicted
        original["total_field_residual_nt"] = original["observed_nt"] - total
        summary["total_field_minus_linear_nt"] = _stats(total - predicted)
        summary["total_field_residual_nt"] = _stats(original["total_field_residual_nt"])
        summary["total_field_diagnostic_basis"] = (
            "Norm of imposed ambient field plus fitted prism vector response; same model, without self-demagnetization or a nonlinear refit"
        )
    return ResponseValidation(summary, original, aggregates)


def _fitted_basis(centroid_predicted, bin_operator: str) -> str:
    """What the record's ``centroid_predicted_nt`` holds."""

    if centroid_predicted is None:
        return "independently re-evaluated float64 centroid response"
    if bin_operator == "pooled":
        return (
            "actual fitted prediction, the pooled response of each bin's readings "
            "(inversion_bin_operator pooled), so centroid_minus_pooled is the fit's rounding"
        )
    return "actual fitted prediction"


def write_response_validation(result, prefix: Path, *, model_path: Path, prepared_sha256: str):
    paths = (
        prefix.with_name(prefix.name + "_Original_Data_Residuals_v01.parquet"),
        prefix.with_name(prefix.name + "_Aggregate_Response_Validation_v01.parquet"),
        prefix.with_name(prefix.name + "_Original_Response_Validation_v01.json"),
    )
    result.original.to_parquet(paths[0], index=False, compression="zstd")
    result.aggregates.to_parquet(paths[1], index=False, compression="zstd")
    summary = {
        **result.summary,
        "prepared_sha256": prepared_sha256,
        "fitted_model": {"path": model_path.name, "sha256": sha256_file(model_path)},
        "artifacts": [{"path": path.name, "sha256": sha256_file(path)} for path in paths[:2]],
    }
    atomic_bytes(paths[2], (json.dumps(summary, indent=2, allow_nan=False) + "\n").encode())
    return paths, summary


def placed_receivers(locations, terrain, mesh, active, cell_size_m=None):
    """Original readings placed where a model is evaluated at them, and the record of what was
    raised (``receiver_heights.stand_above_ground``).

    The readings are placed by the rule the fitted bins were, so a reading's prediction and its
    bin's are made above the same ground: off the node planes of cells of ``cell_size_m`` where
    one is given, raised above the ground where they lie inside a ground cell, and off the node
    planes again, since a raised receiver can land on one.
    """

    if cell_size_m is not None:
        locations = off_node_planes(locations, mesh, cell_size_m)
    placed, record = stand_above_ground(locations, terrain, mesh, active)
    if cell_size_m is not None:
        placed = off_node_planes(placed, mesh, cell_size_m)
    return placed, record


def off_node_planes(locations, mesh, cell: float):
    """Receivers nudged off the mesh's node planes, where the prism kernel is undefined.

    The analytic response of a prism has a logarithm of the distance to each corner, and a
    receiver that sits exactly on a corner makes it log(0): the forward response is NaN and the
    inversion cannot start. Flown readings never land there, but a walked block on flat ground
    has every sensor at the same height and the bin centres on a 25 m lattice, so its receivers
    sit on the mesh nodes by construction. Each coordinate on a node plane moves by a
    thousandth of a cell (2.5 cm at 25 m), far below any positioning accuracy.
    """

    nudged = np.array(locations, dtype=float, copy=True)
    step = max(cell * 1e-3, 1e-3)
    for axis in range(3):
        planes = np.unique(np.round(mesh.nodes[:, axis], 6))
        on_plane = np.isin(np.round(nudged[:, axis], 6), planes)
        nudged[on_plane, axis] += step
    return nudged
