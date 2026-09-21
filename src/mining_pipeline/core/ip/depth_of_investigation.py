"""Separate reference-model dependence for conductivity and chargeability."""

from __future__ import annotations

import numpy as np


def reference_pair(low, high, reference_low, reference_high, *, quantity):
    difference = abs(float(reference_high) - float(reference_low))
    usable = difference > 0 and all(
        r.metadata["status"] == "FIT_TARGET_REACHED" for r in (low, high)
    )
    if usable:
        phi = [r.metadata["phi_d"] / r.metadata["target_phi_d"] for r in (low, high)]
        usable = abs(phi[0] - phi[1]) <= 0.75
    values = (
        np.clip(np.abs(high.model - low.model) / difference, 0.0, 1.0)
        if usable
        else np.full_like(low.model, np.nan)
    )
    return values, {
        "quantity": quantity,
        "usable": bool(usable),
        "method": "Absolute model difference divided by reference difference; smooth reference inversions with the same data, errors and bounds.",
        "reference_low": float(reference_low),
        "reference_high": float(reference_high),
        "runs": {"low": low.metadata, "high": high.metadata},
        "limitation": "Reference-model dependence is not a resolution estimate or posterior uncertainty. IP DOI is conditional on the recovered conductivity.",
    }


def volume_fraction(index, mask, volumes, threshold):
    index, mask, volumes = np.asarray(index), np.asarray(mask, bool), np.asarray(volumes, float)
    if not mask.any() or not np.isfinite(index[mask]).any():
        return None
    supported = mask & np.isfinite(index) & (index <= threshold)
    return float(volumes[supported].sum() / volumes[mask].sum())
