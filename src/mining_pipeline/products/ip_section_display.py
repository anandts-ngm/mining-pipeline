"""How a 2.5-D DC/IP section is drawn, for every product that draws one.

A section is drawn in its own (station, depth) frame: values are interpolated linearly between
the model's cell centres for the picture, the depth of investigation is one line per panel, read
from the model cells over each electrode station and smoothed along the line, and each line keeps
its own colour stretch over the cells that speak for the ground. The drill design package and the
IP package both draw sections this way. Nothing here changes a model value.
"""

from __future__ import annotations

from typing import Any

import matplotlib.patheffects as pe
import numpy as np
import pandas as pd

__all__ = [
    "CONTOUR_DASHES",
    "DOI_LINE",
    "DOI_MEDIAN_STATIONS",
    "HALO",
    "column_doi_depth",
    "interpolators",
    "kept_cells",
    "running_median",
    "station_doi_depths",
    "stretch_cells",
]

HALO = [pe.withStroke(linewidth=2.4, foreground="white")]
CONTOUR_DASHES = (0, (3.0, 1.6))
DOI_LINE: dict[str, Any] = {
    "color": "black",
    "lw": 0.8,
    "path_effects": [pe.withStroke(linewidth=1.9, foreground="white")],
}
DOI_MEDIAN_STATIONS = 5  # running median of the DOI depth over this many electrode stations
#: Fewer admitted cells than this give no stable percentiles, so the stretch then takes every
#: cell the line keeps.
MINIMUM_STRETCH_CELLS = 10


def interpolators(cells: pd.DataFrame) -> dict[str, Any]:
    """Linear interpolators between a section's cell centres in its (station, depth) frame.

    Chargeability and the DOI indices are interpolated linearly, resistivity in log10
    (``log_resistivity``). Each top-layer cell is repeated at depth 0 so the interpolation reaches
    the ground instead of stopping at the shallowest cell centre. A point outside the cell
    centres' hull reads NaN.
    """

    from scipy.interpolate import LinearNDInterpolator
    from scipy.spatial import Delaunay

    top = cells[(cells.depth_m - cells.cell_m / 2) <= 0.01]
    points = np.r_[np.c_[cells.along_m, cells.depth_m], np.c_[top.along_m, np.zeros(len(top))]]
    table = pd.concat([cells, top], ignore_index=True)
    triangulation = Delaunay(points)
    rho = np.log10(np.maximum(table.resistivity_ohm_m.to_numpy(float), 1e-6))
    return {
        "chargeability_mv_v": LinearNDInterpolator(
            triangulation, table.chargeability_mv_v.to_numpy(float)
        ),
        "log_resistivity": LinearNDInterpolator(triangulation, rho),
        "doi_ip_index": LinearNDInterpolator(triangulation, table.doi_ip_index.to_numpy(float)),
        "doi_dc_index": LinearNDInterpolator(triangulation, table.doi_dc_index.to_numpy(float)),
    }


def kept_cells(cells: pd.DataFrame, electrode_from: float, electrode_to: float, bounds):
    """The cells that may set a line's colours: inside its electrode spread and not held at a
    resistivity bound of its inversion (``bounds``, ``model_support.MemberBounds``, or ``None``
    where the section records none).

    A held cell is drawn with its model value but kept out of the stretch, so a limit such as
    0.1 ohm m saturates at the end of the scale instead of compressing it.
    """

    from mining_pipeline.core.ip.model_support import at_bound

    along = cells.along_m.to_numpy(float)
    keep = (along >= electrode_from) & (along <= electrode_to)
    if bounds is not None:
        keep &= ~np.asarray(at_bound(cells.resistivity_ohm_m, bounds.resistivity_ohm_m), bool)
    return keep


def stretch_cells(keep, admitted) -> np.ndarray:
    """The cells a line's colour stretch spans: those it keeps (inside the electrode spread and not
    held at an inversion bound) that the DOI admits, or every kept cell when the DOI admits too
    few for stable percentiles."""

    keep, admitted = np.asarray(keep, bool), np.asarray(admitted, bool)
    chosen = keep & admitted
    return chosen if chosen.sum() >= MINIMUM_STRETCH_CELLS else keep


def running_median(values, window: int) -> np.ndarray:
    values = np.asarray(values, float)
    half = window // 2
    out = []
    for i in range(len(values)):
        part = values[max(0, i - half) : i + half + 1]
        out.append(np.nanmedian(part) if np.isfinite(part).any() else np.nan)
    return np.array(out)


def column_doi_depth(column: pd.DataFrame, admitted, surface: str = "deepest") -> float:
    """One station's depth of investigation from the model cells over it (sorted shallow to deep).

    deepest: the base of the deepest admitted cell; top-down: the top of the shallowest cell not
    admitted (the base of the column where every cell is admitted); 0 where none is admitted.
    """

    admitted = np.asarray(admitted, bool)
    if not admitted.any():
        return 0.0
    if surface == "deepest":
        return float((column.depth_m + column.cell_m / 2)[admitted].max())
    failing = np.flatnonzero(~admitted)
    if not len(failing):
        return float((column.depth_m + column.cell_m / 2).max())
    return float(max(0.0, column.depth_m.iloc[failing[0]] - column.cell_m.iloc[failing[0]] / 2))


def station_doi_depths(
    cells: pd.DataFrame, admitted, stations, surface: str = "deepest"
) -> np.ndarray:
    """The depth of investigation at each station from the cells whose width covers it; NaN at a
    station no cell covers. ``admitted`` marks the cells the DOI rule admits."""

    order = np.argsort(cells.depth_m.to_numpy(float), kind="stable")
    cells = cells.iloc[order]
    admitted = np.asarray(admitted, bool)[order]
    along, half = cells.along_m.to_numpy(float), cells.cell_m.to_numpy(float) / 2
    out = []
    for s in np.asarray(stations, float):
        over = np.abs(along - s) <= half + 1e-6
        out.append(column_doi_depth(cells[over], admitted[over], surface) if over.any() else np.nan)
    return np.asarray(out, float)
