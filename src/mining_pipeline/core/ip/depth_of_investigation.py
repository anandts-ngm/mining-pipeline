"""Separate reference-model dependence for conductivity and chargeability."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from mining_pipeline.core.reference_doi import reference_pair_index


@dataclass(frozen=True)
class DoiGeometry:
    """Where an electrical model's depth of investigation is read, per active cell.

    ``core`` is the inverted core that sets the sensitivity DOI's scale, ``depths`` the depth
    below the surface and ``survey_columns`` the cells beneath the electrodes, whose deepest
    cells are where the reference pair must have fallen back to its references.
    """

    core: np.ndarray
    depths: np.ndarray
    survey_columns: np.ndarray

    @classmethod
    def whole(cls, mesh, active) -> DoiGeometry:
        """Every active cell, with depth measured from the top of the active mesh."""

        heights = mesh.cell_centers[active][:, -1]
        top = heights + mesh.h_gridded[active][:, -1] / 2.0
        everywhere = np.ones(int(np.asarray(active).sum()), dtype=bool)
        return cls(everywhere, float(top.max()) - heights, everywhere)


def reference_pair(
    low,
    high,
    reference_low,
    reference_high,
    *,
    quantity,
    geometry,
    centres,
    widths,
    threshold,
    trade_off=None,
):
    """The reference-model DOI of one quantity and its record.

    ``trade_off`` is the record of the fit cooled to the target misfit whose trade-off both
    fits of the pair converged at; a trade-off that never fitted the data makes no pair.
    """

    difference = abs(float(reference_high) - float(reference_low))
    usable = difference > 0 and all(
        r.metadata["status"] == "FIT_TARGET_REACHED" for r in (low, high)
    )
    reason = None
    if trade_off is not None and trade_off.get("status") != "FIT_TARGET_REACHED":
        usable = False
        reason = "the fit that set the pair's trade-off did not reach the target misfit"
    if usable:
        phi = [r.metadata["phi_d"] / r.metadata["target_phi_d"] for r in (low, high)]
        usable = abs(phi[0] - phi[1]) <= 0.75
    values = np.full_like(low.model, np.nan)
    index_record: dict = {}
    if usable:
        values, index_record = reference_pair_index(
            low.model,
            high.model,
            reference_low,
            reference_high,
            centres=centres,
            widths=widths,
            depths=geometry.depths,
            survey_columns=geometry.survey_columns,
            threshold=threshold,
        )
        usable = bool(index_record["usable"])
    record = {
        "quantity": quantity,
        "usable": bool(usable),
        "method": (
            "Two smooth reference inversions without sensitivity weighting at one trade-off; "
            "absolute model difference over reference difference, scaled to 1 at the bottom of "
            "the mesh and enveloped down each column (Oldenburg & Li 1999)."
        ),
        "reference_low": float(reference_low),
        "reference_high": float(reference_high),
        "runs": {"low": low.metadata, "high": high.metadata},
        "trade_off_beta": None if trade_off is None else trade_off.get("beta"),
        **({"reason": reason} if reason else {}),
        "limitation": "Reference-model dependence is not a resolution estimate or posterior uncertainty. IP DOI is conditional on the recovered conductivity.",
        **{key: value for key, value in index_record.items() if key != "usable"},
    }
    return values, record


def volume_fraction(index, mask, volumes, threshold):
    index, mask, volumes = np.asarray(index), np.asarray(mask, bool), np.asarray(volumes, float)
    if not mask.any() or not np.isfinite(index[mask]).any():
        return None
    supported = mask & np.isfinite(index) & (index <= threshold)
    return float(volumes[supported].sum() / volumes[mask].sum())
