"""What a shell's level is a level of: the values contoured, the model they are taken from and
the cells a percentile is ranked over.

The run that writes a model's bodies (``bodies.write_scope_bodies``) and the 3-D view, which
draws the model's cells at each level (``scene_solids.shell_cells``), both take these rules from
here and from what each body records, so the two hold the same cells.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import numpy as np

#: The scales a quantity can be painted, smoothed, interpolated and contoured on. A quantity
#: spanning several decades, such as conductivity, is contoured on ``log10``: smoothed on its
#: own scale, one cell a thousand times its neighbours would lift them all past any level. The
#: levels are still stated in the quantity's own unit. Bodies recorded before the scale was
#: recorded were contoured on ``linear``.
CONTOUR_SCALES: tuple[str, ...] = ("linear", "log10")
#: Which model a body's level is of (``IsoBody.level_model``). A fixed level is of the model as
#: inverted: its shell wraps the model's own cells at or above the level, so it reads alike in
#: every model. A percentile level is of the model smoothed over ``smoothing_cells``, which it
#: is ranked and contoured on. A body recorded before the record existed has neither word and
#: was contoured on the smoothed model, whichever its level.
UNSMOOTHED_MODEL = "unsmoothed"
SMOOTHED_MODEL = "smoothed"
#: The cells a percentile level is ranked over (``IsoBody.percentile_population``): the core
#: inside the quantity's depth of investigation, or the whole core where the quantity has no
#: depth of investigation or it holds too few cells to rank.
POPULATION_INSIDE_DOI = "core inside the depth of investigation"
POPULATION_CORE = "core"
#: The fewest cells a quantity is contoured from or a percentile ranked over. Judgement: a
#: percentile of a handful of cells is the value of one or two of them, not a level of the
#: model, and eight is also the size under which a part of a shell is a speck
#: (``bodies.MIN_PART_CELLS``).
MIN_POPULATION_CELLS = 8

#: One level a quantity's shells are drawn at: its kind (``absolute`` or ``percentile``), its
#: percentile, the level in the quantity's unit and the same level on the contour scale.
LevelSpec = tuple[str, float | None, float, float]


def to_contour_scale(values, scale: str = "linear") -> np.ndarray:
    """``values``, in their quantity's own unit, on the scale its shells are contoured on. On
    ``log10`` a value that is not positive has no place and is blank."""

    values = np.asarray(values, dtype=float)
    if scale == "linear":
        return values
    if scale == "log10":
        positive = values > 0
        return np.where(positive, np.log10(np.where(positive, values, 1.0)), np.nan)
    raise ValueError(f"unknown contour scale {scale!r}; expected one of {CONTOUR_SCALES}")


def from_contour_scale(values, scale: str = "linear") -> np.ndarray:
    """The inverse of :func:`to_contour_scale`: contour-scale values back in the quantity's unit."""

    values = np.asarray(values, dtype=float)
    if scale == "linear":
        return values
    if scale == "log10":
        return np.power(10.0, values)
    raise ValueError(f"unknown contour scale {scale!r}; expected one of {CONTOUR_SCALES}")


def contour_values(values, *, scale: str = "linear", held=None) -> np.ndarray:
    """A model's values as its shells are contoured from them.

    ``held`` marks the cells the inversion held at a bound it was given (a resistivity floor or
    ceiling, a chargeability ceiling). Such a value is set by the limit, not by the readings, so
    the cell is blank: unknown, outside the percentile population, never inside a shell. The rest
    are put on ``scale``. The run that writes the bodies (``bodies.write_scope_bodies``) and the
    3-D view, which draws the model's cells at each level (``scene_solids.shell_cells``), both
    prepare the values here, from what the body records (``contour_scale``,
    ``held_at_bound_field``), so the two read the same cells on the same scale.
    """

    values = np.asarray(values, dtype=float)
    if held is not None:
        values = np.where(np.asarray(held, dtype=bool), np.nan, values)
    return to_contour_scale(values, scale)


def core_cells(centres, terrain_of, max_depth_m: float | None, footprint) -> np.ndarray | None:
    """The cells whose centres lie in the core the bodies are contoured within
    (``bodies.mask_above_terrain``, ``bodies.mask_outside_core``): below the ground, no deeper
    than ``max_depth_m`` and under ``footprint``. ``None`` where neither limit is given, so
    every cell counts."""

    bounded = footprint is not None and not footprint.is_empty
    if max_depth_m is None and not bounded:
        return None
    centres = np.asarray(centres, dtype=float)
    core = np.ones(len(centres), dtype=bool)
    if max_depth_m is not None:
        ground = np.asarray(terrain_of(centres[:, 0], centres[:, 1]), dtype=float)
        depth = ground - centres[:, 2]
        # A cell with no ground above it is kept, as the two masks keep it.
        core &= ~(depth < 0.0) & ~(depth > float(max_depth_m))
    if bounded:
        from shapely import contains_xy

        core &= contains_xy(footprint, centres[:, 0], centres[:, 1])
    return core


def inside_doi(doi_grid, threshold: float) -> np.ndarray | None:
    """The grid cells the data constrain, ``None`` for a quantity with no depth of
    investigation: an index in 0-1 at or under ``threshold``, the rule
    ``model_support.doi_supported_fraction`` counts a body's constrained share by."""

    if doi_grid is None:
        return None
    index = np.asarray(doi_grid, dtype=float)
    return np.isfinite(index) & (index >= 0) & (index <= threshold)


def level_specs(
    models: Mapping[str, np.ndarray],
    resolved: np.ndarray | None,
    levels: Sequence[float],
    absolute_levels: Sequence[float],
    scale: str,
    *,
    wrap_most: bool = False,
) -> tuple[list[LevelSpec], str]:
    """The levels a quantity's shells are drawn at and the cells its percentiles were ranked
    over.

    ``models`` holds the grid each kind of level is contoured from, on the contour ``scale``:
    the model as painted for a fixed level (``absolute``) and its smoothed copy for a
    ``percentile``. A spec's level is in the quantity's own unit, which every record states,
    and its contour the same level on the scale, which the grid is contoured at.

    A percentile is ranked over the cells inside the depth of investigation (``resolved``).
    Ranked over the whole core it is a level of ground the data do not constrain wherever most
    of the core lies beyond the depth of investigation, as it does in a joint DC/IP model.
    Where the quantity has no depth of investigation, or it holds fewer than
    ``MIN_POPULATION_CELLS`` cells, the whole core is ranked and the record says so.

    A fixed level above the model's highest cell wraps nothing and is not drawn. Nor is one at
    or under its median, which would wrap most of the model and outline no body in it, unless
    ``wrap_most``: a quantity that exists only in its own kind of ground (a chargeable class of
    a joint IP model, blank everywhere else) is outlined by its level however much of that
    ground reaches it.
    """

    specs: list[LevelSpec] = []
    smoothed = models["percentile"]
    finite = np.isfinite(smoothed)
    inside = finite if resolved is None else finite & resolved
    if resolved is not None and inside.sum() >= MIN_POPULATION_CELLS:
        ranked, population = smoothed[inside], POPULATION_INSIDE_DOI
    else:
        ranked, population = smoothed[finite], POPULATION_CORE
    for percentile in levels:
        contour = float(np.percentile(ranked, percentile))
        specs.append(
            ("percentile", float(percentile), float(from_contour_scale(contour, scale)), contour)
        )
    painted = models["absolute"][np.isfinite(models["absolute"])]
    for cutoff in absolute_levels:
        contour = float(to_contour_scale(float(cutoff), scale))
        a_body = painted.min() < contour and float((painted >= contour).mean()) < 0.5
        if contour < painted.max() and (wrap_most or a_body):
            specs.append(("absolute", None, float(cutoff), contour))
    return specs, population
