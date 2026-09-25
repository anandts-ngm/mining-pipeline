"""Independent located measurements paired with supported model cells."""

import numpy as np
import pandas as pd
from pyproj import Transformer
from scipy.stats import spearmanr


def validate_observations(specs, volumes, *, resolve, epsg, training_sample_ids):
    records, summaries = [], []
    lookup = {v.name: v for v in volumes}
    for spec in specs:
        source = resolve(spec["path"])
        measured = pd.read_csv(source)
        required = {"sample_id", "hole_id", "easting", "northing", "elevation_m", "observed_value"}
        if not required <= set(measured):
            raise ValueError(
                f"validation observations missing columns: {sorted(required - set(measured))}"
            )
        if measured.sample_id.duplicated().any():
            raise ValueError("validation sample identifiers must be unique")
        if set(measured.sample_id.astype(str)) & set(training_sample_ids):
            raise ValueError("validation observations overlap measurements used in planning")
        if not spec.get("units"):
            raise ValueError("validation observation units must be declared")
        model = lookup[spec["model"]]
        xyz = measured[["easting", "northing", "elevation_m"]].to_numpy(float)
        if not np.isfinite(xyz).all():
            raise ValueError("validation requires surveyed three-dimensional sample positions")
        xy = Transformer.from_crs(spec["epsg"], epsg, always_xy=True).transform(
            xyz[:, 0], xyz[:, 1]
        )
        xyz[:, 0], xyz[:, 1] = xy
        prediction, support, _ = model.sample(xyz)
        observed = measured.observed_value.to_numpy(float)
        valid = support & np.isfinite(observed) & np.isfinite(prediction)
        paired = measured.copy()
        paired["model"], paired["model_value"], paired["model_supported"] = (
            model.name,
            prediction,
            support,
        )
        paired["validation_set"] = spec["name"]
        records.append(paired)
        varying = valid.sum() >= 3 and np.ptp(observed[valid]) > 0 and np.ptp(prediction[valid]) > 0
        correlation = (
            float(spearmanr(observed[valid], prediction[valid]).statistic) if varying else None
        )
        summaries.append(
            {
                "name": spec["name"],
                "model": model.name,
                "quantity": model.quantity,
                "observed_units": spec["units"],
                "measurements": len(measured),
                "supported_pairs": int(valid.sum()),
                "holes": int(measured.loc[valid, "hole_id"].nunique()),
                "spearman_rho": correlation,
                "interpretation": "Descriptive association at independent surveyed sample positions. Within-hole samples are correlated; no independent-sample p-value or ore-grade prediction is asserted.",
            }
        )
    return (pd.concat(records, ignore_index=True) if records else pd.DataFrame()), {
        "status": "EVALUATED" if summaries else "NO_INDEPENDENT_LOCATED_VALIDATION_SUPPLIED",
        "datasets": summaries,
    }
