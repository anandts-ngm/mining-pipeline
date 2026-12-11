"""Depth of investigation from the data-weighted Jacobian, cut relative to the model's core.

A cell is constrained by the data where the readings, each weighted by its own uncertainty, are
sensitive to it: ``||j|| = sqrt(sum_n (J_nj / sigma_n)^2)``. Divided by the cell's volume, the
measure describes the ground rather than the size of the cell that discretises it; on an octree
the coarse cells at depth would otherwise look more sensitive than the fine cells above them.

The cutoff follows the three modes of Mira Geoscience's simpeg-drivers sensitivity-cutoff
application. Each mode scores a cell from 0 (least sensitive) to 1 (most sensitive) against the
cells of the assessed core, and a cell is constrained when its score reaches ``cutoff`` percent:

- ``percentile``: the cell's rank among the core's values;
- ``percent``: its position between the core's smallest and largest value;
- ``log_percent``: the same position in log10 of the values, so the cutoff reads as a share
  of the decades the sensitivity spans.

The published index is the score turned round and placed on the reference-model DOI's scale:
0 most sensitive, 1 least, and the cutoff lands exactly on the threshold the reference-model
DOI uses. ``index <= threshold`` then means "constrained by the data" for either DOI, so every
consumer reads both the same way.

The index needs no inversion beyond the one it describes. It measures how strongly the data see
a cell, not how well the model there is resolved or whether another model would fit as well.

The measure, sensitivity weighted by each reading's uncertainty, is that of Christiansen & Auken
(2012, Geophysics 77(4), WB171-WB177). Their depth of investigation is not this one: they
cumulate the sensitivity upward from the bottom of the model and cut it at one absolute
threshold for every model, "contrary to defining a relative (such as 5%), sensitivity limit",
so that noisier data give a shallower depth. A cut relative to the core's own range has
neither property: scaling every uncertainty leaves the index unchanged, and the depth it gives
moves with the depth of the core it is scored against. It ranks the ground of one model; it
does not compare two models, or say how deep either sees in absolute terms.
"""

from __future__ import annotations

import math

import numpy as np

__all__ = [
    "DEFAULT_MODE",
    "DOI_METHODS",
    "ELECTRICAL_CUTOFF",
    "ELECTRICAL_DOI_THRESHOLD",
    "MAGNETIC_CUTOFF",
    "MAGNETIC_DOI_THRESHOLD",
    "METHOD",
    "SENSITIVITY_DOI_MODES",
    "doi_agreement",
    "model_core",
    "recorded_core",
    "sensitivity_doi_index",
    "sensitivity_floor",
    "validate_sensitivity_doi",
]

SENSITIVITY_DOI_MODES = ("percentile", "percent", "log_percent")
#: Which depth of investigation an inversion runs: the reference-model pair where its switch
#: enables it, the pair whatever the switch says, or the sensitivity DOI alone.
DOI_METHODS = ("reference_pair", "both", "sensitivity")
#: The default cuts, each calibrated against the reference-model DOI of its own method on
#: the Zuun surveys.
DEFAULT_MODE = "log_percent"
MAGNETIC_CUTOFF = 37.5
ELECTRICAL_CUTOFF = 62.5
#: The index at or under which a cell counts as constrained by the readings, on either index (the
#: reference pair's or the sensitivity's), each method's own: the default of its inversion
#: settings (``magnetics.contracts.CampaignSettings``, ``ip.contracts.InversionSettings``), and
#: what a reader takes for a record made without one. A run records the level it judged by, and
#: every reader of the run takes that. The basis of each is in the processing standard
#: (``magnetic_survey.inversion_settings.doi_threshold``,
#: ``ip_survey.inversion_settings.doi_threshold``): judgements, 0.2 the level the Zuun magnetic
#: models were judged and drawn at, 0.4 the level the IP sections were first drawn at.
MAGNETIC_DOI_THRESHOLD = 0.2
ELECTRICAL_DOI_THRESHOLD = 0.4
METHOD = (
    "Data-weighted Jacobian sensitivity per unit cell volume, cut relative to the range over "
    "the model's own core (the measure after Christiansen & Auken 2012; their threshold is "
    "absolute, this one is not)"
)


def validate_sensitivity_doi(mode: str, cutoff: float) -> None:
    if mode not in SENSITIVITY_DOI_MODES:
        raise ValueError(f"sensitivity DOI mode must be one of {', '.join(SENSITIVITY_DOI_MODES)}")
    if isinstance(cutoff, bool) or not math.isfinite(cutoff) or not 0 < cutoff < 100:
        raise ValueError("sensitivity DOI cutoff must be a percentage between zero and 100")


def sensitivity_doi_index(
    sensitivity,
    volumes,
    *,
    mode: str,
    cutoff: float,
    threshold: float,
    population=None,
) -> tuple[np.ndarray, dict]:
    """Per-cell sensitivity DOI index and the record of how it was formed.

    ``sensitivity`` is the data-weighted Jacobian column norm of each cell, combined over the
    cell's parameters (``sqrt`` of the diagonal of ``J.T W.T W J`` with ``W = diag(1 / sigma)``);
    ``volumes`` are the cell volumes (areas on a 2-D mesh). ``population`` selects the cells
    that set the scale, normally the assessed core: padding cells far outside the survey would
    otherwise move the percentile and the range with the mesh rather than with the data. Every
    cell is scored against that scale, and cells outside its range are clipped to 0 or 1.

    Cells with zero sensitivity are unconstrained (index 1), as in the reference application;
    non-finite inputs give NaN.
    """

    validate_sensitivity_doi(mode, cutoff)
    if not math.isfinite(threshold) or not 0 < threshold < 1:
        raise ValueError("sensitivity DOI threshold must be between zero and one")
    norm = np.asarray(sensitivity, dtype=float)
    volumes = np.asarray(volumes, dtype=float)
    if norm.shape != volumes.shape or norm.ndim != 1:
        raise ValueError("sensitivity and cell volumes must be matching vectors")
    if not (np.isfinite(volumes) & (volumes > 0)).all():
        raise ValueError("cell volumes must be positive and finite")
    selected = np.ones(norm.shape, bool) if population is None else np.asarray(population, bool)
    if selected.shape != norm.shape:
        raise ValueError("the scale population must select from the same cells")
    density = norm / volumes
    finite = np.isfinite(density)
    scale = density[selected & finite & (density > 0)]
    record = {
        "method": METHOD,
        "measure": "sqrt(sum over readings of (dF_n/dm_j / sigma_n)^2) / cell volume",
        "mode": mode,
        "cutoff_percent": float(cutoff),
        "threshold": float(threshold),
        "scale_cells": int(scale.size),
        "reading": (
            "0 most sensitive, 1 least; index <= threshold is constrained by the data. "
            "Sensitivity is not resolution: it says the data see a cell, not that its value "
            "is unique."
        ),
    }
    index = np.full(norm.shape, np.nan)
    if not scale.size:
        return index, {**record, "status": "NOT_ESTIMATED", "reason": "no cell is sensitive"}
    score = _score(density, scale, mode)
    fraction = float(cutoff) / 100.0
    index[finite] = np.where(
        score[finite] >= fraction,
        threshold * (1.0 - score[finite]) / (1.0 - fraction),
        threshold + (1.0 - threshold) * (fraction - score[finite]) / fraction,
    )
    return index, {
        **record,
        "status": "ESTIMATED",
        "cutoff_sensitivity_per_unit_volume": _cutoff_value(scale, mode, fraction),
    }


def _score(density, scale, mode):
    with np.errstate(invalid="ignore", divide="ignore"):
        if mode == "percentile":
            ordered = np.sort(scale)
            ranks = np.linspace(0.0, 1.0, ordered.size) if ordered.size > 1 else np.ones(1)
            # The inverse of numpy's linear percentile: a value equal to percentile(q) scores
            # exactly q / 100.
            score = np.interp(density, ordered, ranks)
        else:
            transform = np.log10 if mode == "log_percent" else np.asarray
            values = transform(np.where(density > 0, density, np.nan))
            low, high = transform(np.array([scale.min(), scale.max()]))
            score = (values - low) / (high - low) if high > low else np.ones_like(values)
            score = np.where(density > 0, score, 0.0)
    return np.where(np.isfinite(density), np.clip(score, 0.0, 1.0), np.nan)


def _cutoff_value(scale, mode, fraction):
    if mode == "percentile":
        return float(np.percentile(scale, fraction * 100.0))
    if mode == "log_percent":
        low, high = np.log10(scale.min()), np.log10(scale.max())
        return float(10 ** (low + fraction * (high - low)))
    return float(scale.min() + fraction * (scale.max() - scale.min()))


def model_core(in_core, depths, core_depth_m: float) -> np.ndarray:
    """The cells of a model's core, the ground under its readings: the cells the model file
    marks (``in_core`` 1) where it marks any, else every cell within ``core_depth_m`` below the
    surface. A model written before its run marked the core has only its depths."""

    if in_core is not None:
        marked = np.asarray(in_core, dtype=float)
        return np.isfinite(marked) & (marked == 1)
    depths = np.asarray(depths, dtype=float)
    return np.isfinite(depths) & (depths >= 0.0) & (depths <= float(core_depth_m))


def recorded_core(fields, record) -> np.ndarray | None:
    """The core (:func:`model_core`) of a model read from its file: ``fields`` holds its cell
    fields and ``record`` the inversion record written beside it, which states the core depth.
    ``None`` where the file marks no core and either holds no depths or its record no core
    depth, so every cell counts."""

    if "in_core" in fields:
        return model_core(fields["in_core"], None, 0.0)
    depth = record.get("depth_core_m") or (record.get("mesh") or {}).get("depth_core_m")
    if depth is None or "depth_below_surface_m" not in fields:
        return None
    return model_core(None, fields["depth_below_surface_m"], float(depth))


def sensitivity_floor(sensitivity, volumes, percentile: float, core=None) -> float:
    """The sensitivity under which the least-seen ``percentile`` percent of a model's core lies,
    by volume. Cells below it are left out of what is drawn from the model.

    The share is of the ground, not of the cells. An octree holds many small cells where it is
    refined and a few large ones elsewhere, and the padding around the core holds the least
    sensitive cells of all, so a percentile by cell count over the whole mesh moves with how the
    mesh was built: with little padding it cuts into the core, with much it cuts nothing there.
    ``core`` selects the cells that set the floor (:func:`model_core`; every cell where none is
    given) and ``volumes`` weights each by the ground it stands for.

    The floor is the lowest sensitivity whose cells, with every less sensitive core cell, hold
    more than that share of the core's volume, so the cells below it hold at most the share and
    a cell split into children of the same value leaves it where it was. It is ``-inf`` for a
    percentile of zero or less (nothing is cut) and ``inf`` where no core cell has a
    sensitivity (nothing passes).
    """

    if not percentile > 0:
        return -math.inf
    values = np.asarray(sensitivity, dtype=float)
    weights = np.asarray(volumes, dtype=float)
    chosen = np.isfinite(values) & np.isfinite(weights) & (weights > 0)
    if core is not None:
        chosen &= np.asarray(core, dtype=bool)
    if not chosen.any():
        return math.inf
    order = np.argsort(values[chosen], kind="stable")
    ordered = values[chosen][order]
    held = np.cumsum(weights[chosen][order])
    index = int(np.searchsorted(held, held[-1] * float(percentile) / 100.0, side="right"))
    return float(ordered[min(index, ordered.size - 1)])


def doi_agreement(reference, sensitivity, *, threshold: float, weights=None, mask=None) -> dict:
    """How far two DOI indices on the same threshold agree about which cells are constrained.

    Shares are of the weighted cells (volumes, normally) where both indices are finite.
    """

    reference = np.asarray(reference, dtype=float)
    sensitivity = np.asarray(sensitivity, dtype=float)
    weights = np.ones_like(reference) if weights is None else np.asarray(weights, dtype=float)
    valid = np.isfinite(reference) & np.isfinite(sensitivity) & (weights > 0)
    if mask is not None:
        valid &= np.asarray(mask, bool)
    if not valid.any():
        return {"assessed_cells": 0}
    a = reference[valid] <= threshold
    b = sensitivity[valid] <= threshold
    w = weights[valid] / weights[valid].sum()
    return {
        "assessed_cells": int(valid.sum()),
        "agreeing_fraction": float(w[a == b].sum()),
        "reference_pair_constrained_fraction": float(w[a].sum()),
        "sensitivity_constrained_fraction": float(w[b].sum()),
        "constrained_by_reference_pair_only_fraction": float(w[a & ~b].sum()),
        "constrained_by_sensitivity_only_fraction": float(w[b & ~a].sum()),
    }
