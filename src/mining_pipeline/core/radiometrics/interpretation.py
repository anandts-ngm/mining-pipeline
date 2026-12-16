"""Interpretation products of the gamma-ray grids: potassium deviation, F-parameter, ternary, Cs-137.

Every product here is formed from the unlevelled grids (``gridding.unlevelled_layers``), as the
ratios are: a product of two or three quantities needs them treated alike, and with one levelled
and another not it would carry the levelled one's flight offsets. Their uncertainties combine the
grids' relative kriging sigmas as if independent, for comparing places; the counting floors and a
level factor a flight's quantities share are common to a block and cancel between places.

- Potassium deviation (Saunders et al. 1987, 1993; Shives et al. 2000): ``K_d = (K - K_s) / K_s``
  with ``K_s = (mean K / mean eTh) * eTh``, the potassium the thorium predicts. It isolates
  potassium added or removed relative to what the rock's thorium implies: a potassic alteration
  zone reads positive, an argillic or propylitic halo negative. The prediction is survey-wide
  here, because the survey has no geological units to compare within; Shives et al. recommend
  comparing within each unit where the units are mapped.
- F-parameter (Efimov 1978; Gnojek and Prichystal 1985): ``F = K * eU / eTh``, potassium
  enrichment combined with uranium mobility. It contains eU, which is radon-uncorrected, so it is
  context only, and its published thresholds depend on the local baseline.
- Ternary image (Broome et al. 1987): red potassium, green thorium, blue uranium, each stretched
  between its 2nd and 98th percentile; the blue channel is radon-affected.
- Cs-137: the onboard value averaged over cells of ``cs137_cell_m`` as context for disturbed
  ground (pits, roads, workings). Its signal is weak and it is not height-normalised.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from mining_pipeline.core.radiometrics.gridding import (
    Frame,
    Grids,
    counting_cross_variance,
    unlevelled_layers,
)

#: Percentiles each ternary channel is stretched between.
TERNARY_PERCENTILES = (2.0, 98.0)
#: The ternary channels, red to blue.
TERNARY_CHANNELS = ("k_pct", "eth_ppm", "eu_ppm")


def _relative_kriging(layers: dict[str, np.ndarray]) -> np.ndarray:
    with np.errstate(divide="ignore", invalid="ignore"):
        return layers["kriging_sigma"] / layers["estimate"]


def potassium_deviation(
    grids: Grids, counting_correlation=None
) -> tuple[dict[str, np.ndarray], dict]:
    """``K_d`` and its sigma for comparing places, and how ``K_s`` was predicted; the sigma
    carries the nuclides' counting correlation where it is declared
    (``gridding.counting_cross_variance``)."""

    k, eth = unlevelled_layers(grids, "k_pct"), unlevelled_layers(grids, "eth_ppm")
    usable = (k["estimate"] > 0) & (eth["estimate"] > 0)
    if not usable.any():
        empty = np.full(k["estimate"].shape, np.nan)
        return {"estimate": empty, "sigma": empty.copy()}, {"cells": 0}
    factor = float(np.mean(k["estimate"][usable]) / np.mean(eth["estimate"][usable]))
    with np.errstate(divide="ignore", invalid="ignore"):
        deviation = k["estimate"] / (factor * eth["estimate"]) - 1.0
        relative = np.hypot(_relative_kriging(k), _relative_kriging(eth))
        if counting_correlation is not None:
            cross = counting_cross_variance(
                (("k_pct", k, 1.0), ("eth_ppm", eth, -1.0)), counting_correlation
            )
            relative = np.sqrt(np.maximum(relative**2 + cross, 0.0))
    estimate = np.where(usable, deviation, np.nan)
    sigma = np.where(usable, (1.0 + deviation) * relative, np.nan)
    return {"estimate": estimate, "sigma": sigma}, {
        "basis": "survey-wide: K_s = (mean K / mean eTh) * eTh over the gridded cells, from the "
        "unlevelled pair",
        "mean_k_over_mean_eth": factor,
        "cells": int(usable.sum()),
    }


def f_parameter(grids: Grids, counting_correlation=None) -> dict[str, np.ndarray]:
    """``F = K * eU / eTh`` and its relative sigma for comparing places, carrying the nuclides'
    counting correlation where it is declared (``gridding.counting_cross_variance``)."""

    k, eu, eth = (unlevelled_layers(grids, name) for name in ("k_pct", "eu_ppm", "eth_ppm"))
    usable = (k["estimate"] > 0) & (eu["estimate"] > 0) & (eth["estimate"] > 0)
    with np.errstate(divide="ignore", invalid="ignore"):
        estimate = k["estimate"] * eu["estimate"] / eth["estimate"]
        relative = np.sqrt(
            _relative_kriging(k) ** 2 + _relative_kriging(eu) ** 2 + _relative_kriging(eth) ** 2
        )
        if counting_correlation is not None:
            cross = counting_cross_variance(
                (("k_pct", k, 1.0), ("eu_ppm", eu, 1.0), ("eth_ppm", eth, -1.0)),
                counting_correlation,
            )
            relative = np.sqrt(np.maximum(relative**2 + cross, 0.0))
    return {
        "estimate": np.where(usable, estimate, np.nan),
        "relative_sigma": np.where(usable, relative, np.nan),
    }


def ternary(grids: Grids) -> tuple[np.ndarray, dict]:
    """An RGBA image (rows, columns, 4; uint8) and each channel's stretch limits.

    A cell is transparent where any channel is missing.
    """

    channels, limits = [], {}
    for name in TERNARY_CHANNELS:
        values = unlevelled_layers(grids, name)["estimate"]
        finite = values[np.isfinite(values)]
        low, high = (
            (float(value) for value in np.percentile(finite, TERNARY_PERCENTILES))
            if finite.size
            else (math.nan, math.nan)
        )
        limits[name] = {"low": low, "high": high, "percentiles": list(TERNARY_PERCENTILES)}
        span = high - low if high > low else 1.0
        channels.append(np.clip((values - low) / span, 0.0, 1.0))
    stack = np.stack(channels, axis=-1)
    valid = np.isfinite(stack).all(axis=-1)
    image = np.zeros((*stack.shape[:2], 4), dtype=np.uint8)
    image[..., :3] = np.round(np.nan_to_num(stack) * 255).astype(np.uint8)
    image[..., 3] = np.where(valid, 255, 0)
    return image, limits


def cs137_context(
    records: pd.DataFrame, frame: Frame, cell_m: float, min_records: int
) -> tuple[Frame, dict[str, np.ndarray], dict]:
    """The accepted records' onboard Cs-137 averaged over cells of ``cell_m`` covering ``frame``.

    Returns the coarse frame, the mean, its standard error and the record count per cell (a cell
    with fewer than ``min_records`` records is missing), and a summary.
    """

    west = math.floor(frame.west / cell_m) * cell_m
    north = math.ceil(frame.north / cell_m) * cell_m
    east = frame.west + frame.columns * frame.cell_m
    south = frame.north - frame.rows * frame.cell_m
    coarse = Frame(
        west,
        north,
        cell_m,
        max(1, math.ceil((east - west) / cell_m)),
        max(1, math.ceil((north - south) / cell_m)),
    )
    accepted = records[
        records.accepted.astype(bool)
        & np.isfinite(records.x)
        & np.isfinite(records.y)
        & np.isfinite(records.cs137_bq_kg)
    ]
    column = np.floor((accepted.x.to_numpy(dtype=float) - west) / cell_m).astype(int)
    row = np.floor((north - accepted.y.to_numpy(dtype=float)) / cell_m).astype(int)
    inside = (column >= 0) & (column < coarse.columns) & (row >= 0) & (row < coarse.rows)
    values = accepted.cs137_bq_kg.to_numpy(dtype=float)[inside]
    flat = row[inside] * coarse.columns + column[inside]
    size = coarse.rows * coarse.columns
    count = np.bincount(flat, minlength=size).astype(float)
    total = np.bincount(flat, weights=values, minlength=size)
    squares = np.bincount(flat, weights=values**2, minlength=size)
    with np.errstate(divide="ignore", invalid="ignore"):
        mean = total / count
        variance = np.maximum(squares / count - mean**2, 0.0) * count / (count - 1)
        error = np.sqrt(variance / count)
    kept = count >= min_records
    shape = (coarse.rows, coarse.columns)
    layers = {
        "estimate": np.where(kept, mean, np.nan).reshape(shape),
        "standard_error": np.where(kept, error, np.nan).reshape(shape),
        "records": np.where(kept, count, np.nan).reshape(shape),
    }
    summary = {
        "cell_m": cell_m,
        "min_records": min_records,
        "cells": int(kept.sum()),
        "median_bq_kg": float(np.median(mean[kept])) if kept.any() else None,
        "basis": "mean of the accepted records' onboard Cs-137 in each cell, at flight height, "
        "not height-normalised; context for disturbed ground only",
    }
    return coarse, layers, summary
