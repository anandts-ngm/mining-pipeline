"""Physical model values along proposed holes, separate from chemical predictions."""

import numpy as np
import pandas as pd


def describe_intersections(holes, volumes, profiles):
    rows = []
    for hole in holes.itertuples():
        profile = profiles[hole.candidate_id]
        xyz = profile[["easting", "northing", "elevation_m"]].to_numpy(float)
        for volume in volumes:
            _, support, indices = volume.sample(xyz)
            interval = (
                (profile.downhole_m >= hole.target_intercept_from_m)
                & (profile.downhole_m <= hole.target_intercept_to_m)
                & support
            )
            if not interval.any():
                continue
            cell_indices = indices[interval]
            for quantity in (
                volume.quantity,
                "resistivity_ohm_m",
                "chargeability_sparse_mv_v",
                *[key for key in volume.mesh.cell_data if "_ensemble_" in key],
            ):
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
                        "quantity": quantity,
                        "from_m": hole.target_intercept_from_m,
                        "to_m": hole.target_intercept_to_m,
                        "minimum": float(values.min()),
                        "median": float(np.median(values)),
                        "maximum": float(values.max()),
                        "sample_step_m": float(np.median(np.diff(profile.downhole_m))),
                        "basis": "Model response along planned trajectory; not an assay or predicted grade",
                    }
                )
    return pd.DataFrame(rows)
