"""Quantities derived from a 2.5-D section's model, its class section and its plan-map strips.

Normalized chargeability and the metal factor rescale the recovered chargeability by the
recovered conductivity of the same cell. The class section screens each cell by two thresholds.
The depth strips cut each section at fixed depths below its own ground. Every value is read
from one model cell as inverted: nothing is interpolated between cells or between lines.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

import numpy as np

NORMALIZED_CHARGEABILITY = {
    "field": "normalized_chargeability_ms_m",
    "unit": "mS/m",
    "definition": (
        "MN = M / rho: the intrinsic chargeability M in mV/V divided by the resistivity rho in "
        "ohm m, equivalently M as a fraction times the conductivity."
    ),
    "reference": (
        "Slater, L. and Lesmes, D. (2002). IP interpretation in environmental investigations. "
        "Geophysics 67(1), 77-88."
    ),
    "meaning": (
        "Chargeability scaled by conductivity tracks the polarisable interface per volume rather "
        "than the bulk conduction that dilutes M; a conductive, chargeable cell stands out more "
        "than in M alone."
    ),
}
METAL_FACTOR = {
    "field": "metal_factor",
    "unit": "1000 (mV/V)/(ohm m), numerically uS/m",
    "definition": (
        "MF = 1000 M / rho with M in mV/V and rho in ohm m (time-domain convention); "
        "numerically the normalized chargeability expressed in uS/m."
    ),
    "conventions": (
        "Conventions differ. The frequency-domain metal factor is "
        "2 pi 10^5 (rho_dc - rho_ac) / (rho_dc rho_ac) (Marshall, D.J. and Madden, T.R. (1959). "
        "Induced polarization, a study of its causes. Geophysics 24(4), 790-816), and time-domain "
        "reports scale M in ms, mV/V or percent by 1000 or 10^5. Metal factors from different "
        "reports compare only after conversion to one definition."
    ),
}

#: Class keys and legend labels of the resistivity-chargeability class section, in legend order.
#: Each names the recovered properties only: what rock or mineral gives them is the
#: interpretation's to weigh among its alternatives (the record's ``limitation``).
IP_CLASSES = (
    ("chargeable_conductive", "Chargeable and conductive"),
    ("chargeable_resistive", "Chargeable and resistive"),
    ("weakly_chargeable", "Weakly chargeable"),
    ("low_chargeability", "Low chargeability"),
    ("unconstrained", "Unconstrained (outside the depth of investigation)"),
)
#: Keys runs wrote before a class was renamed, each with the class it is drawn as.
HISTORICAL_CLASSES = {"low_barren": "low_chargeability"}
CLASS_FIELD = "ip_class"
STRIP_FIELDS = (
    "chargeability_mv_v",
    "resistivity_ohm_m",
    "normalized_chargeability_ms_m",
    "metal_factor",
    CLASS_FIELD,
    "doi_index",
    "doi_dc_index",
)


def add_conductivity_scaled(cells) -> None:
    """Normalized chargeability and metal factor of every cell, in place."""

    resistivity = cells["resistivity_ohm_m"].to_numpy(float)
    chargeability = cells["chargeability_mv_v"].to_numpy(float)
    with np.errstate(divide="ignore", invalid="ignore"):
        normalized = np.where(resistivity > 0, chargeability / resistivity, np.nan)
    cells[NORMALIZED_CHARGEABILITY["field"]] = normalized
    cells[METAL_FACTOR["field"]] = 1000.0 * normalized


def doi_constrained(cells, doi_threshold: float, *, quantities=("ip", "dc")) -> np.ndarray:
    """Cells within every named depth of investigation; an unassessed DOI constrains nothing."""

    columns = {"ip": "doi_index", "dc": "doi_dc_index"}
    inside = np.ones(len(cells), bool)
    for quantity in quantities:
        column = columns[quantity]
        index = cells[column].to_numpy(float) if column in cells else np.full(len(cells), np.nan)
        inside &= np.isfinite(index) & (index <= doi_threshold)
    return inside


def weighted_percentile(values: np.ndarray, weights: np.ndarray, percentile: float) -> float:
    """The smallest value at or below which ``percentile`` percent of the weight lies.

    A model cell holds one value over its whole area or volume, so with each cell weighted by
    its size this is the level that share of the ground lies at or below, however the mesh is
    refined. It is always a cell's own value: nothing is interpolated between two cells.
    """

    order = np.argsort(values, kind="stable")
    cumulative = np.cumsum(weights[order])
    index = int(np.searchsorted(cumulative, percentile / 100.0 * cumulative[-1]))
    return float(values[order][min(index, len(order) - 1)])


def chargeable_level(values: np.ndarray, sizes: np.ndarray, minimum: float) -> float:
    """The chargeable-zone rule on the cells given: ``minimum``, or their P90 if that is higher.

    ``sizes`` are the cells' areas (a section) or volumes (a joint 3-D model). The P90 is the
    level nine tenths of that ground lies at or below, because a mesh refined towards the
    electrodes has many small cells there: by cell count they would set the threshold of ground
    they are a small part of.
    """

    values, sizes = np.asarray(values, dtype=float), np.asarray(sizes, dtype=float)
    good = np.isfinite(values) & np.isfinite(sizes) & (sizes > 0)
    if not good.any():
        return float(minimum)
    return float(max(minimum, weighted_percentile(values[good], sizes[good], 90.0)))


def chargeable_threshold(cells, settings, definition: str = "") -> float:
    """The chargeable-zone rule: the floor of the line's chargeability ``definition`` (its label,
    ``InversionSettings.chargeable_floor``) or the line's P90 by area if that is higher
    (:func:`chargeable_level`).

    The P90 is taken over cells within the IP depth of investigation when it was assessed, and
    over every cell otherwise, leaving out the cells the fit held at its chargeability ceiling
    (``eta_upper``): their value is the limit's, and a line with many of them would otherwise
    take the ceiling itself as its threshold, as the 3-D models already leave them out.
    """

    from .model_support import at_bound

    assessed = "doi_index" in cells and np.isfinite(cells["doi_index"]).any()
    good = cells[cells["doi_index"] <= settings.doi_threshold] if assessed else cells
    values = good["chargeability_mv_v"].to_numpy(float)
    free = ~at_bound(values, (settings.eta_upper * 1000.0,))
    areas = good["cell_m"].to_numpy(float) ** 2
    return chargeable_level(values[free], areas[free], settings.chargeable_floor(definition))


def resistivity_split(sections: Iterable[tuple[str, Any]], settings) -> dict[str, Any]:
    """The resistivity dividing conductive from resistive chargeable cells, and its basis.

    A declared ``resistivity_split_ohm_m`` is used as given. Otherwise it is the median
    resistivity of the cells inside the resistivity depth of investigation of every section
    supplied, each cell weighted by its area so the finely meshed ground near the electrodes
    does not outvote the deeper section. Lines inverted together share the value.
    """

    if settings.resistivity_split_ohm_m is not None:
        return {
            "resistivity_split_ohm_m": float(settings.resistivity_split_ohm_m),
            "basis": "declared resistivity_split_ohm_m",
            "lines": [],
        }
    values, weights, lines = [], [], []
    for line_id, cells in sections:
        inside = doi_constrained(cells, settings.doi_threshold, quantities=("dc",))
        resistivity = cells["resistivity_ohm_m"].to_numpy(float)
        inside &= np.isfinite(resistivity) & (resistivity > 0)
        if inside.any():
            values.append(resistivity[inside])
            weights.append(cells["cell_m"].to_numpy(float)[inside] ** 2)
            lines.append(str(line_id))
    if not values:
        return {
            "resistivity_split_ohm_m": None,
            "basis": "unavailable: no section has cells inside its resistivity DOI",
            "lines": [],
        }
    return {
        "resistivity_split_ohm_m": weighted_percentile(
            np.concatenate(values), np.concatenate(weights), 50.0
        ),
        "basis": (
            "area-weighted median model resistivity of the cells inside the resistivity DOI of "
            "the lines inverted together"
        ),
        "lines": lines,
    }


def weakly_chargeable(threshold_mv_v: float, settings) -> dict[str, Any]:
    """The weakly chargeable threshold that goes with a chargeable threshold, the settings'
    ``weakly_chargeable_fraction`` of it, with its basis, as a section's class rule and a joint
    3-D fit's record both state it."""

    return {
        "weakly_chargeable_threshold_mv_v": settings.weakly_chargeable_fraction * threshold_mv_v,
        "weakly_chargeable_basis": (
            f"{settings.weakly_chargeable_fraction:g} of the chargeable threshold"
        ),
    }


def classify(cells, *, threshold_mv_v: float, split_ohm_m: float | None, settings) -> dict:
    """Write the class of every cell into ``ip_class`` and return the rule that set it.

    A cell outside the IP or the resistivity depth of investigation is unconstrained, whatever
    its values: its class would describe the reference model rather than the data.
    """

    weakly = weakly_chargeable(threshold_mv_v, settings)
    weak = weakly["weakly_chargeable_threshold_mv_v"]
    chargeability = cells["chargeability_mv_v"].to_numpy(float)
    resistivity = cells["resistivity_ohm_m"].to_numpy(float)
    constrained = doi_constrained(cells, settings.doi_threshold)
    constrained &= np.isfinite(chargeability) & np.isfinite(resistivity)
    if split_ohm_m is None:
        constrained[:] = False
    split = float(split_ohm_m) if split_ohm_m is not None else np.inf
    chargeable = chargeability >= threshold_mv_v
    classes = np.select(
        [
            ~constrained,
            chargeable & (resistivity < split),
            chargeable,
            chargeability >= weak,
        ],
        ["unconstrained", "chargeable_conductive", "chargeable_resistive", "weakly_chargeable"],
        default="low_chargeability",
    )
    cells[CLASS_FIELD] = classes
    keys, counts = np.unique(classes, return_counts=True)
    found = dict(zip(keys.tolist(), counts.tolist(), strict=True))
    return {
        "field": CLASS_FIELD,
        "classes": dict(IP_CLASSES),
        "chargeable_threshold_mv_v": threshold_mv_v,
        "chargeable_threshold_basis": (
            "the floor of the line's chargeability definition (chargeable_min_by_definition_mv_v, "
            "else chargeable_min_mv_v) or the P90 by area of the line's cells inside its IP DOI, "
            "whichever is higher (the chargeable-zone rule)"
        ),
        **weakly,
        "resistivity_split_ohm_m": split_ohm_m,
        "constrained": (
            f"IP and resistivity DOI indices both at or below {settings.doi_threshold:g}; "
            "every other cell is unconstrained"
        ),
        "cells": {key: int(found.get(key, 0)) for key, _label in IP_CLASSES},
        "limitation": (
            "A screening of the smooth model by two thresholds, not a lithological or "
            "mineralogical identification; the classes name the recovered properties only. "
            "Chargeable ground can be disseminated or massive sulphide, graphite or clay, "
            "mineralised or not; low chargeability does not exclude oxide, sparse, "
            "non-polarisable, deep or unresolved mineralisation."
        ),
    }


def depth_strips(
    cells,
    ground_of: Callable[[np.ndarray], np.ndarray],
    *,
    chainage_range: tuple[float, float],
    depths_m: Iterable[float],
):
    """The section at fixed depths below its ground, as runs of chainage along the line.

    Each depth is followed along the line at a quarter of the finest cell; consecutive samples
    in the same model cell form one strip carrying that cell's values, so a strip is exactly as
    wide as the stretch of line over which the cut passes through one cell. Depths below the
    modelled core give no strip.
    """

    import pandas as pd

    columns = ["depth_m", "along_from_m", "along_to_m", *STRIP_FIELDS]
    present = [name for name in STRIP_FIELDS if name in cells]
    if not len(cells):
        return pd.DataFrame(columns=columns)
    start, end = (float(value) for value in chainage_range)
    half = cells["cell_m"].to_numpy(float) / 2.0
    step = float(np.min(half)) / 2.0
    samples = np.arange(start + step / 2.0, end, step)
    if not samples.size:
        return pd.DataFrame(columns=columns)
    along = cells["along_m"].to_numpy(float)
    elevation = cells["elevation_m"].to_numpy(float)
    rows = []
    for depth in depths_m:
        z = np.asarray(ground_of(samples), dtype=float) - float(depth)
        owner = np.full(len(samples), -1)
        for first in range(0, len(samples), 256):
            part = slice(first, first + 256)
            inside = (np.abs(samples[part, None] - along[None, :]) <= half[None, :]) & (
                np.abs(z[part, None] - elevation[None, :]) <= half[None, :]
            )
            found = inside.any(axis=1)
            owner[part] = np.where(found, inside.argmax(axis=1), -1)
        breaks = np.flatnonzero(np.diff(owner)) + 1
        for run in np.split(np.arange(len(samples)), breaks):
            cell = int(owner[run[0]])
            if cell < 0:
                continue
            record = cells.iloc[cell]
            rows.append(
                {
                    "depth_m": float(depth),
                    "along_from_m": max(start, float(samples[run[0]]) - step / 2.0),
                    "along_to_m": min(end, float(samples[run[-1]]) + step / 2.0),
                    **{name: record[name] for name in present},
                }
            )
    return pd.DataFrame(rows, columns=columns)


def strip_geometries(strips, mapper, station_chainages):
    """Each strip as a polyline along the surveyed line, bending at the stations it passes."""

    from shapely.geometry import LineString

    chain = np.sort(np.asarray(station_chainages, dtype=float))
    geometries = []
    for start, end in zip(strips["along_from_m"], strips["along_to_m"], strict=True):
        positions = np.r_[start, chain[(chain > start) & (chain < end)], end]
        east, north, _z = mapper(positions)
        geometries.append(LineString(np.c_[east, north]))
    return geometries
