"""Separated, supported physical-model intervals along complete proposed holes."""

import json

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.planning import intervals


def _point_at_depth(depth, depths, xyz):
    # Midpoint profiles omit collar/toe boundaries. Extend the adjacent planned segment
    # by at most the reported half-step, without treating that geometry as a survey.
    index = int(np.clip(np.searchsorted(depths, depth), 1, len(depths) - 1))
    fraction = (depth - depths[index - 1]) / (depths[index] - depths[index - 1])
    return xyz[index - 1] + fraction * (xyz[index] - xyz[index - 1])


def _quantity_unit(volume, quantity):
    if quantity == volume.quantity or (
        quantity == "chargeability_sparse_mv_v" and volume.quantity == "chargeability_mv_v"
    ):
        return volume.unit
    return "ohm m" if quantity == "resistivity_ohm_m" else None


def describe_intersections(holes, volumes, profiles):
    rows = []
    unavailable = []
    for hole in holes.itertuples():
        profile = profiles[hole.candidate_id]
        depths = profile.downhole_m.to_numpy(float)
        xyz = profile[["easting", "northing", "elevation_m"]].to_numpy(float)
        if len(depths) < 2:
            unavailable.append(
                {
                    "drill_hole_id": hole.drill_hole_id,
                    "reason": "Fewer than two trajectory samples; interval resolution unavailable",
                }
            )
            continue
        differences = np.diff(depths)
        step = float(np.median(differences))
        if (
            not np.isfinite(depths).all()
            or not np.isfinite(xyz).all()
            or (depths < 0).any()
            or step <= 0
            or not np.allclose(differences, step, rtol=1e-9, atol=1e-9)
        ):
            raise ValueError(
                "prognosis requires finite, increasing, regularly spaced trajectory samples"
            )
        end = float(getattr(hole, "planned_depth_m", depths[-1]))
        if not np.isfinite(end) or end <= 0:
            raise ValueError("prognosis planned downhole length must be finite and positive")
        keep = depths <= end
        sampled_depths, sampled_xyz = depths[keep], xyz[keep]
        for volume in volumes:
            value, support, indices = volume.sample(sampled_xyz)
            target = support & np.isfinite(value) & (value >= volume.threshold)
            spans = intervals(sampled_depths, target, step=step, end=end)
            quantities = tuple(
                dict.fromkeys(
                    (
                        volume.quantity,
                        "resistivity_ohm_m",
                        "chargeability_sparse_mv_v",
                        *[key for key in volume.mesh.cell_data if "_ensemble_" in key],
                    )
                )
            )
            for number, (start, finish) in enumerate(spans, 1):
                selected = target & (sampled_depths >= start) & (sampled_depths <= finish)
                cell_indices = indices[selected]
                entry = _point_at_depth(start, depths, xyz)
                exit_ = _point_at_depth(finish, depths, xyz)
                for quantity in quantities:
                    if quantity not in volume.mesh.cell_data:
                        continue
                    values = np.asarray(volume.mesh[quantity])[cell_indices]
                    values = values[np.isfinite(values)]
                    if not len(values):
                        continue
                    rows.append(
                        {
                            "drill_hole_id": hole.drill_hole_id,
                            "source_model": volume.name,
                            "interval_id": number,
                            "quantity": quantity,
                            "unit": _quantity_unit(volume, quantity),
                            "source_model_path": str(volume.source),
                            "source_model_sha256": (volume.scientific_metadata or {}).get(
                                "source_sha256"
                            ),
                            "native_model_cell_ids": json.dumps(np.unique(cell_indices).tolist()),
                            "from_m": start,
                            "to_m": finish,
                            "downhole_length_m": finish - start,
                            "entry_easting_m": float(entry[0]),
                            "entry_northing_m": float(entry[1]),
                            "entry_elevation_m": float(entry[2]),
                            "exit_easting_m": float(exit_[0]),
                            "exit_northing_m": float(exit_[1]),
                            "exit_elevation_m": float(exit_[2]),
                            "minimum": float(values.min()),
                            "median": float(np.median(values)),
                            "maximum": float(values.max()),
                            "sample_step_m": step,
                            "evaluated_from_m": max(0.0, float(sampled_depths[0] - step / 2)),
                            "evaluated_to_m": min(end, float(sampled_depths[-1] + step / 2)),
                            "boundary_sampling_half_step_m": step / 2,
                            "threshold": volume.threshold,
                            "threshold_quantity": volume.quantity,
                            "threshold_unit": volume.unit,
                            "decision_use": (volume.qualification or {}).get(
                                "decision_use", "not_assessed"
                            ),
                            "source_model_qualification": json.dumps(volume.qualification or {}),
                            "uncertainty": json.dumps(
                                (volume.scientific_metadata or {}).get(
                                    "uncertainty", {"state": "unknown"}
                                )
                            ),
                            "vertical_datum": (volume.scientific_metadata or {}).get(
                                "vertical_datum", "unknown"
                            ),
                            "interval_basis": "Contiguous supported above-threshold samples; midpoint boundaries clipped to the sampled planned path. Entry/exit interpolate the planned trajectory, extending an end segment by at most the reported half-step. Length is measured downhole, not true thickness; sampling half-step is numerical boundary resolution, not geological uncertainty.",
                            "basis": "Model response along planned trajectory; not an assay or predicted grade",
                        }
                    )
    result = (
        pd.DataFrame(rows)
        if rows
        else pd.DataFrame(
            columns=(
                "drill_hole_id",
                "source_model",
                "quantity",
                "from_m",
                "to_m",
                "minimum",
                "median",
                "maximum",
            )
        )
    )
    result.attrs["unavailable_trajectories"] = unavailable
    return result
