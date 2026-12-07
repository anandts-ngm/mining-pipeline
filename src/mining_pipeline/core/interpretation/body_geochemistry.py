"""Which elements the drilled composites near a body carry above their declared fences.

The composites are the ones ``drilling.calculate`` builds from the drilling specification's
holes (:func:`read_hole_evidence`), each placed at the middle of its interval on the hole's
nominal path. A composite speaks for a body when it lies within the declared reach of the
body's cells. The result is categorical by design: an element is anomalous near the body, below
its fence there, open (a reading below detection whose limit lies above the fence), or not
analysed nearby. No grade is carried into the inventory, only which elements crossed their
fences and in which drilled intervals.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import numpy as np

__all__ = ["association_text", "composite_points", "element_evidence", "element_states"]


def composite_points(evidence, terrain):
    """Every composite with its unit and the position of its middle on the nominal path."""

    import pandas as pd

    from mining_pipeline.core.drilling.positions import nominal_positions

    composites = evidence.composites
    columns = [
        "hole_id",
        "from_m",
        "to_m",
        "element",
        "source",
        "value",
        "censored_bound",
        "unit",
        "easting",
        "northing",
        "elevation_m",
    ]
    if composites is None or not len(composites):
        return pd.DataFrame(columns=columns)
    analyses = evidence.analyses
    units = (
        analyses.groupby(["element", "source"])["unit"].first().to_dict() if len(analyses) else {}
    )
    positions = evidence.positions()
    frames = []
    for hole_id, block in composites.groupby("hole_id"):
        position = positions.get(str(hole_id))
        if position is None:
            continue
        middle = ((block["from_m"] + block["to_m"]) / 2.0).to_numpy(float)
        try:
            xyz = nominal_positions(position, middle, terrain=terrain)
        except ValueError:
            continue
        frames.append(
            block.assign(
                unit=[
                    units.get((element, source))
                    for element, source in zip(block["element"], block["source"], strict=True)
                ],
                easting=xyz[:, 0],
                northing=xyz[:, 1],
                elevation_m=xyz[:, 2],
            )
        )
    if not frames:
        return pd.DataFrame(columns=columns)
    table = pd.concat(frames, ignore_index=True)
    for column in ("censored_bound", "conversion_below", "conversion_above"):
        if column not in table:
            table[column] = 0.0
    return table[[*columns, "conversion_below", "conversion_above"]]


def _intervals(rows) -> list[str]:
    """Consecutive composites of one hole joined into ``hole from-to m`` statements."""

    found: list[str] = []
    for hole_id, block in rows.sort_values(["hole_id", "from_m"]).groupby("hole_id"):
        start = end = None
        for low, high in block[["from_m", "to_m"]].to_numpy(float):
            if start is not None and end is not None and low <= end + 1e-6:
                end = max(end, high)
                continue
            if start is not None:
                found.append(f"{hole_id} {start:g}-{end:g} m")
            start, end = low, high
        if start is not None:
            found.append(f"{hole_id} {start:g}-{end:g} m")
    return found


def element_states(
    composites,
    body_points: np.ndarray,
    cell: float,
    *,
    reach_m: float,
    fences: Mapping[str, Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    """For each fenced element, whether the composites within reach of the body cross it.

    ``fences`` maps an element to ``{"threshold": value, "unit": unit}``; a composite in another
    unit is refused rather than converted, because the drilling specification states the unit
    every analysis was read in.
    """

    from scipy.spatial import KDTree

    from mining_pipeline.core.drilling.hole_analyses import composite_range

    states: dict[str, dict[str, Any]] = {}
    if composites is None or not len(composites) or not len(body_points):
        return {element: {"state": None, "holes": [], "intervals": []} for element in fences}
    tree = KDTree(np.asarray(body_points, dtype=float))
    xyz = composites[["easting", "northing", "elevation_m"]].to_numpy(float)
    distance, _index = tree.query(xyz, k=1, distance_upper_bound=reach_m + cell / 2.0)
    near = composites[np.isfinite(distance)]
    for element, fence in fences.items():
        rows = near[near["element"] == element]
        if not len(rows):
            states[element] = {"state": None, "holes": [], "intervals": []}
            continue
        wrong = sorted({str(unit) for unit in rows["unit"] if unit != fence["unit"]})
        if wrong:
            raise ValueError(
                f"{element} composites are in {', '.join(wrong)}, its fence in {fence['unit']}"
            )
        threshold = float(fence["threshold"])
        lower, upper = composite_range(rows)
        upper = np.where(np.isfinite(upper), upper, np.inf)
        anomalous = lower >= threshold
        open_ = ~anomalous & (upper >= threshold)
        state = "anomalous" if anomalous.any() else "open" if open_.any() else "below"
        states[element] = {
            "state": state,
            "holes": sorted({str(hole) for hole in rows["hole_id"]}),
            "intervals": _intervals(rows[anomalous]) if anomalous.any() else [],
            "threshold": threshold,
            "unit": fence["unit"],
        }
    return states


def element_evidence(states: Mapping[str, Mapping[str, Any]]) -> dict[str, bool | None]:
    """``True`` anomalous, ``False`` below the fence, ``None`` open or not analysed nearby."""

    return {
        element: True
        if item.get("state") == "anomalous"
        else False
        if item.get("state") == "below"
        else None
        for element, item in states.items()
    }


def association_text(states: Mapping[str, Mapping[str, Any]]) -> str:
    """One line naming the elements above their fences and where they were drilled."""

    parts = [
        f"{element} above {item['threshold']:g} {item['unit']} in {'; '.join(item['intervals'])}"
        for element, item in states.items()
        if item.get("state") == "anomalous"
    ]
    below = sorted(element for element, item in states.items() if item.get("state") == "below")
    if below:
        parts.append(f"below fence: {', '.join(below)}")
    return "; ".join(parts) if parts else "no analysed composite within reach"
