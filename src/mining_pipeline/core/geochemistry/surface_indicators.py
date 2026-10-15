"""Indicator kriging of surface screening geochemistry onto the columns of a voxel grid.

Each element's anomaly fence comes from its own detected values; the indicator interpolation
then gives each column the chance its soil exceeds that fence. Repeat readings set the
measurement precision, and its misclassification variance at the fence is the floor of the
indicator nugget, so the interpolation never claims the screening is more repeatable than its
own repeats. Columns the variogram says the data do not reach stay unsupported.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.interpretation.volume_stack import VoxelGrid

__all__ = ["surface_indicators"]


def surface_indicators(
    spec: dict[str, Any], grid: VoxelGrid, *, resolve: Callable[[Any], Path]
) -> dict[str, Any]:
    """Per element: exceedance probability and support per grid column, plus every QC table.

    ``spec`` is the specification's ``surface`` block. Returns ``results`` (element →
    probability and supported arrays shaped like the grid's columns), ``summary`` (element →
    report), ``tables`` (name → DataFrame for the record) and ``samples`` (the aggregated
    stations with their coordinates).
    """

    from mining_pipeline.core.geochemistry import geochem
    from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import load_spec
    from mining_pipeline.core.geochemistry.pxrf_campaign.ingest import (
        certificates,
        read_population,
    )
    from mining_pipeline.core.geochemistry.pxrf_campaign.workflow import (
        aggregate_samples,
        quality_tables,
    )
    from mining_pipeline.core.geochemistry.qc_controls import repeat_precision
    from mining_pipeline.core.geostatistics import (
        censored_indicator,
        cross_validate,
        experimental_variogram,
        fit_variogram,
        krige,
    )

    campaign = load_spec(resolve(spec["pxrf_spec"]), input_root=resolve(spec["input_root"]))
    population = next(p for p in campaign.populations if p.id == spec["population"])
    readings = read_population(campaign, population)
    samples = aggregate_samples(readings, campaign.elements)
    _, crm_table, blank_table, duplicate_table, insertion_table = quality_tables(
        readings, campaign, certificates(campaign)
    )
    tables = {
        "Surface_QC_CRM": crm_table,
        "Surface_QC_Blanks": blank_table,
        "Surface_QC_Duplicates": duplicate_table,
        "Surface_QC_Insertion": insertion_table,
        "Surface_Samples": samples,
    }
    xs, ys, _ = grid.centres()
    columns = np.column_stack([a.ravel() for a in np.meshgrid(xs, ys, indexing="ij")])
    results = {}
    reports = {}
    for element in spec["elements"]:
        values = pd.to_numeric(samples[f"{element}_ppm"], errors="coerce")
        censored = samples[f"{element}_raw"].astype(str).eq("<LOD").to_numpy()
        limits = pd.to_numeric(samples[f"{element}_detection_limit_ppm"], errors="coerce")
        detected = values.dropna()
        fence, reason = geochem.background_fence(detected)
        if fence is None or len(detected) < int(spec["minimum_detections"]):
            reports[element] = {"status": "unsupported", "reason": reason or "too few detections"}
            continue
        # Precision from field duplicates (resampled beside the original, so they carry the
        # sampling scatter too) and from stations read twice: the first two readings of each.
        tidy = readings.primary.results[readings.primary.results.element == element]
        keyed = readings.primary.readings[["reading_key", "canonical_sample_id"]]
        tidy = tidy.merge(keyed, on="reading_key")
        tidy = tidy[~tidy.censored & ~tidy.missing & tidy.concentration_ppm.notna()]
        repeats = (
            tidy.groupby("canonical_sample_id")["concentration_ppm"]
            .apply(lambda s: s.to_numpy()[:2] if len(s) >= 2 else None)
            .dropna()
        )
        duplicates = duplicate_table[duplicate_table.element == element][
            ["original_ppm", "duplicate_ppm"]
        ].dropna()
        frame = pd.DataFrame(
            {
                "first": [p[0] for p in repeats] + duplicates.original_ppm.tolist(),
                "second": [p[1] for p in repeats] + duplicates.duplicate_ppm.tolist(),
            }
        )
        frame.attrs["element"] = element
        precision = repeat_precision(frame, pairs_per_bin=int(spec["pairs_per_bin"]))
        precision_pairs = len(frame)
        indicator = censored_indicator(
            values.to_numpy(float),
            fence,
            detection_limits=limits.to_numpy(float),
            censored=censored,
        )
        keep = np.isfinite(indicator)
        xy = samples.loc[keep, ["easting", "northing"]].to_numpy(float)
        z = indicator[keep]
        noise = 0.0
        if precision is not None:
            flips = precision.misclassification(values[keep].fillna(0.0).to_numpy(float), fence)
            noise = float(np.mean(flips * (1.0 - flips)))
        experimental = experimental_variogram(
            xy, z, lag_m=float(spec["lag_m"]), max_distance_m=float(spec["max_distance_m"])
        )
        model = fit_variogram(experimental, kind=spec["variogram"], nugget_floor=noise)
        estimate = krige(xy, z, columns, model)
        probability = np.clip(estimate.estimate, 0.0, 1.0)
        supported = estimate.relative_variance < float(spec["support_relative_variance"])
        cv = cross_validate(xy, z, model)
        tables[f"Surface_{element}_Indicator_CV"] = cv
        tables[f"Surface_{element}_Variogram"] = experimental
        results[element] = {
            "probability": probability.reshape(grid.shape[:2]),
            "supported": supported.reshape(grid.shape[:2]),
        }
        reports[element] = {
            "status": "estimated",
            "fence_ppm": fence,
            "fence_basis": reason,
            "samples": int(keep.sum()),
            "above_fence": int(z.sum()),
            "variogram": {
                "kind": model.kind,
                "nugget": model.nugget,
                "sill": model.sill,
                "range_m": model.range_m,
                "nugget_floor_from_precision": noise,
            },
            "precision": {"pairs_available": precision_pairs, "status": "too few pairs"}
            if precision is None
            else {"s0_ppm": precision.s0_ppm, "k": precision.k, "pairs": precision.pairs},
            "loo_brier": float(np.mean((np.clip(cv.predicted, 0, 1) - cv.observed) ** 2)),
            "loo_brier_climatology": float(np.mean((z.mean() - z) ** 2)),
            "supported_columns_fraction": float(supported.mean()),
        }
    return {"results": results, "summary": reports, "tables": tables, "samples": samples}
