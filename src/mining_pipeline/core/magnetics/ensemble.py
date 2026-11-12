"""Sequential scalar/vector inversion sensitivity with fixed acquisition and mesh."""

from dataclasses import replace
from time import perf_counter
from typing import Any

import numpy as np

from .model_quality import mvi_model_stage, settings_fit_quality
from .solvers import _scalar_inversion, _vector_inversion


def run(mesh, active, prepared, settings, *, scalar, vector, baseline_quality, scalar_options):
    results = {"scalar": [], "mvi": []}
    records: list[dict[str, Any]] = []
    for noise in (0.75, 1.0, 1.5):
        for length in (0.5, 1.0, 2.0):
            start = perf_counter()
            member = replace(
                settings,
                inversion_sensitivity_ensemble=False,
                inversion_regularization_scale=settings.inversion_regularization_scale * length,
            )
            observations = dict(prepared, uncertainty=prepared["uncertainty"] * noise)
            quality = {}
            for kind in results:
                if kind == "mvi" and vector is None:
                    continue
                if noise == 1 and length == 1:
                    model = scalar if kind == "scalar" else vector
                    quality[kind] = baseline_quality[kind]
                else:
                    diagnostics = {}
                    solver = _scalar_inversion if kind == "scalar" else _vector_inversion
                    model, predicted, _ = solver(
                        mesh,
                        active,
                        observations,
                        settings=member,
                        diagnostics=diagnostics,
                        **(scalar_options if kind == "scalar" else {}),
                    )
                    quality[kind] = settings_fit_quality(
                        member,
                        observations["observed"],
                        predicted,
                        observations["uncertainty"],
                        diagnostics if kind == "scalar" else mvi_model_stage(diagnostics),
                    )
                if not np.isfinite(model).all():
                    quality[kind] = dict(quality[kind], status="NONFINITE_MODEL")
                results[kind].append(model)
            records.append(
                {
                    "error_scale_factor": noise,
                    "regularization_length_factor": length,
                    "fit": quality,
                    "elapsed_seconds": perf_counter() - start,
                }
            )
    fields = {}
    status = {}
    for kind, models in results.items():
        if not models:
            continue
        accepted = [r["fit"][kind]["status"] == "FIT_TARGET_REACHED" for r in records]
        status[kind] = {
            "accepted_members": sum(accepted),
            "total_members": len(records),
            "complete": all(accepted),
        }
        values = np.stack(models)
        if kind == "mvi":
            values = np.linalg.norm(values, axis=2)
        quantity = "susceptibility_si" if kind == "scalar" else "magnetization_amplitude_si"
        kept: dict[str, np.ndarray] = {}
        if all(accepted):
            kept = {
                f"{quantity}_ensemble_{label}": op(values, axis=0)
                for label, op in (("min", np.min), ("max", np.max), ("median", np.median))
            }
        # Every accepted member is kept whole so uncertainty can be propagated through complete
        # models; cell-wise extremes combine cells from different models.
        for number, (model_values, ok) in enumerate(zip(values, accepted, strict=True), start=1):
            if ok:
                kept[f"{quantity}_member_{number:02d}"] = model_values
        status[kind]["member_fields"] = [
            f"{quantity}_member_{number:02d}" for number, ok in enumerate(accepted, start=1) if ok
        ]
        if kept:
            fields[kind] = kept
    return fields, {
        "members": records,
        "outcomes": status,
        "interpretation": "Nine deterministic error-scale/regularization-length scenarios; not posterior uncertainty. Mesh, acquisition and forward physics fixed.",
        # The forward operator is linear and a member scales every uncertainty by one factor,
        # which the normalised index cancels, so no member needs its own DOI field.
        "depth_of_investigation": "Members are judged against the sensitivity DOI "
        "(sensitivity_doi_index), which is the same for every member as for the base model; "
        "the reference-model pair describes the base model only.",
    }
