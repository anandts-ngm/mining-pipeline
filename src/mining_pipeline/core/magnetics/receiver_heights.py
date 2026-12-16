"""Receivers stand above the model's ground.

The prism response holds for a receiver outside the magnetised volume (Li & Oldenburg 1996;
Blakely 1995). An inversion mesh takes a cell as ground when its centre lies below the terrain,
so a ground cell can stand up to half its height above the terrain. A walked sensor two metres
above the terrain then lies inside it, where the cell's own response has the opposite sign: with
25 m cells that is four receivers in ten. A receiver inside a ground cell is raised to stand its
own height above the terrain over the top of that ground. Every other receiver keeps its
recorded position, which places it correctly against every source below the surface cells.

A fit of averaged bins places each bin at its readings' mean position, so a bin can stand above
the ground while one of its readings, recorded at or below the terrain inside a ground cell,
could not be placed by this rule. :func:`original_readings` applies the rule to every reading
behind the fitted observations and records those it would refuse, the readings the
original-response check (``response_validation``) refuses, and :func:`disposed` stops a fit
whose observations average such readings unless the scope declares what was decided about them.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from mining_pipeline.core.magnetics.contracts import MagneticCampaignError

#: How far past a cell's top face the search steps to land inside the cell above.
_STEP_M = 1e-3
#: A column holds far fewer cells than this between a receiver and the top of the mesh; the
#: search stops here rather than loop on a malformed mesh.
_MAXIMUM_STEPS = 4096


def inside_ground(mesh, active, locations) -> np.ndarray:
    """Whether each location lies inside an active cell of ``mesh``."""

    return _ground_cells(mesh, active, np.asarray(locations, float))[1]


def stand_above_ground(locations, terrain, mesh, active) -> tuple[np.ndarray, dict[str, Any]]:
    """``locations`` with every receiver that lay inside the model's ground raised above it, and
    a record of what was raised.

    ``terrain`` is the terrain elevation under each receiver. A raised receiver stands as far
    above the top of the ground cells it lay in as it was recorded above the terrain. One whose
    recorded height above the terrain is not positive cannot be placed, and the fit is refused.
    """

    placed = np.array(locations, dtype=float, copy=True)
    height = placed[:, 2] - np.asarray(terrain, dtype=float)
    inside = inside_ground(mesh, active, placed)
    rows = np.flatnonzero(inside)
    low = np.flatnonzero(_unplaceable(inside, height))
    if len(low):
        raise MagneticCampaignError(
            f"{len(low)} of {len(placed)} receivers lie inside the model's ground and are "
            f"recorded {float(-height[low].max()):.1f} to {float(-height[low].min()):.1f} m below "
            "the terrain, so they cannot be stood above it"
        )
    lift = _top_of_ground(mesh, active, placed[rows]) + height[rows] - placed[rows, 2]
    placed[rows, 2] += lift
    if inside_ground(mesh, active, placed).any():
        raise MagneticCampaignError("a raised receiver still lies inside the model's ground")
    return placed, {
        "rule": "a receiver inside a ground cell of the model is raised to stand its recorded "
        "height above the terrain over the top of that ground; the others keep their positions",
        "receivers": len(placed),
        "raised": len(rows),
        "lift_median_m": float(np.median(lift)) if len(rows) else 0.0,
        "lift_maximum_m": float(lift.max()) if len(rows) else 0.0,
    }


def original_readings(locations, terrain, membership, mesh, active, *, lines=None) -> dict:
    """The placement rule applied to every reading behind the fitted observations.

    ``locations`` and ``terrain`` are each original reading's position and the terrain under
    it, ``membership`` the observation each reading went into (-1 for one left out), and
    ``lines`` optionally each reading's line. A reading that lies inside the model's ground and
    is recorded at or below the terrain cannot be placed: :func:`stand_above_ground` refuses it.
    The record counts such readings, the observations that hold them and their lines, so a fit
    of averaged bins discloses what its bins' mean positions hide.
    """

    locations = np.asarray(locations, dtype=float)
    membership = np.asarray(membership)
    used = membership >= 0
    height = locations[used, 2] - np.asarray(terrain, dtype=float)[used]
    unplaceable = _unplaceable(inside_ground(mesh, active, locations[used]), height)
    finite = height[np.isfinite(height)]
    named = (
        sorted({str(line) for line in np.asarray(lines)[used][unplaceable]})
        if lines is not None
        else []
    )
    return {
        "rule": "each reading behind a fitted observation placed as stand_above_ground places a "
        "receiver; one inside the model's ground and recorded at or below the terrain cannot be "
        "placed, and the original-response check refuses it",
        "readings": int(used.sum()),
        "recorded_at_or_below_terrain": int((height <= 0).sum()),
        "not_placeable": int(unplaceable.sum()),
        "observations_holding_unplaceable_readings": len(np.unique(membership[used][unplaceable])),
        "lines_with_unplaceable_readings": named,
        "lowest_recorded_height_m": float(finite.min()) if finite.size else None,
        "status": "UNPLACEABLE_READINGS_AVERAGED" if unplaceable.any() else "ALL_PLACEABLE",
    }


def disposed(record: dict, disposition: str, basis: str | None) -> dict:
    """:func:`original_readings`'s record with the scope's ``disposition`` of its unplaceable
    readings: a fit whose observations average none needs none; one whose observations average
    some stops unless the disposition is ``accepted`` with a ``basis``
    (``contracts.UNPLACEABLE_DISPOSITIONS``)."""

    if record["status"] == "ALL_PLACEABLE":
        return {**record, "disposition": {"decision": "none needed"}}
    if disposition != "accepted" or not (basis and basis.strip()):
        count = record["not_placeable"]
        raise MagneticCampaignError(
            f"{count} reading{'s' if count != 1 else ''} recorded at or below the terrain inside "
            f"the model's ground {'are' if count != 1 else 'is'} averaged into "
            f"{record['observations_holding_unplaceable_readings']} fitted observations (lines "
            f"{', '.join(record['lines_with_unplaceable_readings']) or 'not recorded'}; lowest "
            f"{record['lowest_recorded_height_m']:.2f} m), whose mean positions stand above the "
            "ground although the placement rule refuses those readings. Review the campaign's "
            "vertical reference and declare inversion_unplaceable_readings 'accepted' with "
            "inversion_unplaceable_readings_basis, or correct the heights"
        )
    return {
        **record,
        "status": "UNPLACEABLE_READINGS_ACCEPTED",
        "disposition": {"decision": "accepted", "basis": basis.strip()},
    }


def _unplaceable(inside: np.ndarray, height: np.ndarray) -> np.ndarray:
    """Receivers inside the model's ground recorded at or below the terrain."""

    return inside & (height <= 0)


def _top_of_ground(mesh, active, points: np.ndarray) -> np.ndarray:
    """The top face of the stack of active cells each of ``points`` lies in."""

    probes = points.copy()
    tops = np.asarray(mesh.cell_centers)[:, 2] + np.asarray(mesh.h_gridded)[:, 2] / 2.0
    ceiling = float(mesh.origin[2]) + float(np.sum(mesh.h[2]))
    top = np.full(len(probes), np.nan)
    rows = np.arange(len(probes))
    for _ in range(_MAXIMUM_STEPS):
        if not len(rows):
            return top
        cells, ground = _ground_cells(mesh, active, probes[rows])
        top[rows[ground]] = tops[cells[ground]]
        rows = rows[ground]
        probes[rows, 2] = top[rows] + _STEP_M
        rows = rows[probes[rows, 2] < ceiling]
    raise MagneticCampaignError("the top of the model's ground was not found over every receiver")


def _ground_cells(mesh, active, points: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The cell nearest each of ``points`` and whether the point lies inside it and it is active.

    A mesh answers a point outside it with its nearest cell, so the cell's own extent is checked.
    """

    cells = np.atleast_1d(np.asarray(mesh.point2index(points), dtype=np.int64))
    offset = np.abs(points - np.asarray(mesh.cell_centers)[cells])
    within = np.all(offset <= np.asarray(mesh.h_gridded)[cells] / 2.0, axis=1)
    return cells, within & np.asarray(active, bool)[cells]
