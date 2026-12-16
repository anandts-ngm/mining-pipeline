"""Which bodies of two runs hold the same ground: each body's lineage from one run to the next.

A run numbers its bodies afresh (``IP3D-01`` is the largest body of its fit in every run), so an
identifier carried from one run to the next says nothing of whether the two bodies are the same
anomaly. Bodies are matched here by the cells each run sealed for them, never by identifier and
never by a drawn outline, and only within one family: the bodies drawn from one model, named by
its method and its key (``deposit_sources.body_target``: a magnetic scope's scalar or MVI model,
a joint 3-D model's chargeability fit). A magnetic body and a chargeable body holding the same
ground are therefore never matched, nor the bodies of a joint model's two chargeability fits.

Each cell is the cube of its size about its recorded centre. Two bodies match where their cubes
share volume, measured exactly (:class:`_Pieces`): bodies on one lattice share whole cells, and
bodies on lattices offset from each other (a model meshed again) share the volume their cubes
have in common, nothing being moved onto another lattice. The bodies of both runs joined by
shared volume form a lineage, whose status (:data:`STATUSES`) follows from the cell sets alone:
no intersection over union decides it (:data:`THRESHOLD_BASIS`), and the measured one is given
beside it. A match is shared cells, not a geological source shown to be the same
(:data:`MATCH_STATEMENT`).

Shared volume is shared ground only in one frame (:func:`common_frame`): one project and one
projected coordinate system, and elevations on one vertical reference. A run records that
reference only where every model that gave its bodies records the same one (older runs, and
runs with bodies from a magnetic inversion, record none), and two terrain models can place the
same ground tens of metres apart, so a match where either run records none is graded a
diagnostic (:data:`DIAGNOSTIC`) unless a reference is declared for it with its basis; only a
match on one recorded or declared reference is decision-grade (:data:`DECISION`).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, fields, replace
from functools import reduce
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.interpretation.body_stability import axial_change

__all__ = [
    "BEFORE",
    "AFTER",
    "DECISION",
    "DIAGNOSTIC",
    "FACE_TOLERANCE_M",
    "FAMILY_BASIS",
    "FRAME_BASIS",
    "LATTICE_BASIS",
    "MATCH_STATEMENT",
    "ROW_COLUMNS",
    "STATUSES",
    "STATUS_BASIS",
    "THRESHOLD_BASIS",
    "VERTICAL_UNRECORDED",
    "Body",
    "BodyLineage",
    "Lineage",
    "Link",
    "Overlap",
    "bodies",
    "common_frame",
    "families",
    "match",
    "rows",
]

BEFORE, AFTER = "before", "after"
SAME, CONTRACTED, EXPANDED, SHIFTED = "same cells", "contracted", "expanded", "shifted"
SPLIT, MERGED, SPLIT_AND_MERGED = "split", "merged", "split and merged"
NEW, GONE = "new", "gone"
#: Each status and what it means, every one decided by the two runs' cell sets alone.
STATUS_BASIS = {
    SAME: "one body in each run, occupying exactly the same volume: the same cells where both "
    "lie on one lattice",
    CONTRACTED: "one body in each run, the after body lying wholly inside the before body, "
    "which holds more",
    EXPANDED: "one body in each run, the after body holding the whole before body and more",
    SHIFTED: "one body in each run sharing volume, each holding volume the other does not",
    SPLIT: "one before body sharing volume with two or more after bodies, none of which shares "
    "volume with another before body",
    MERGED: "two or more before bodies sharing volume with one after body",
    SPLIT_AND_MERGED: "two or more before bodies and two or more after bodies joined by shared "
    "volume",
    NEW: "an after body sharing no volume with any before body of its family",
    GONE: "a before body sharing no volume with any after body of its family",
}
STATUSES = tuple(STATUS_BASIS)
MATCH_STATEMENT = (
    "A match means only that two bodies share cells: the same model family cut into the same "
    "ground in both runs. It does not show that they image the same geological source, which no "
    "inversion body proves, and a body is a geophysical anomaly cut from a smooth model at a "
    "threshold, not a deposit (an exploration result under the JORC Code)."
)
FAMILY_BASIS = (
    "a body is matched only with bodies of its own family: the model it was drawn from, named by "
    "its method and model key as the run recorded them (a magnetic scope's scalar or MVI model, "
    "a joint 3-D model's chargeability fit), never with another family's body in the same ground"
)
THRESHOLD_BASIS = (
    "no intersection over union decides a status: no recorded basis sets one (the body "
    "inventory's stability measures likewise decide nothing, body_stability.STABILITY_BASIS), so "
    "each status follows from the exact cell sets (identical, contained, containing, partly "
    "shared, joined to several) and the measured intersection over union is reported beside it"
)
LATTICE_BASIS = (
    "each cell is the cube of its recorded size about its recorded centre; shared volume is the "
    "exact volume the two bodies' cubes have in common, so bodies on one lattice share whole "
    "cells and bodies on lattices offset from each other (same_lattice false) share the part of "
    "each cube the other covers, with no cell moved onto another lattice; faces closer than "
    "FACE_TOLERANCE_M are one face"
)
FRAME_BASIS = (
    "both runs record one project and one horizontal coordinate system, projected with metre "
    "axes: shared volume in metres is shared ground only in one frame (equal coordinates in two "
    "UTM zones are far apart), and a body of another project neither persists nor disappears "
    "in this one; the runs' cells are never reprojected, which would need its own numerical "
    "check. The cells' elevations must be heights on one vertical reference: the one both runs "
    "record, or one declared for the comparison, with its basis, for a run that records none; a "
    "comparison on neither is a diagnostic, never a decision-grade match (audit GEO-10)"
)
#: What a comparison says where neither run records the vertical reference of its cells and none
#: is declared for it.
VERTICAL_UNRECORDED = (
    "not recorded by either run nor declared for the comparison: the elevations are compared as "
    "each run's source models gave them, on a reference nothing checks, so the statuses are a "
    "diagnostic and no match is decision-grade; declare the reference with its basis to compare "
    "them for a decision"
)
#: How a lineage grades its matches: on one checked vertical reference, or a diagnostic only.
DECISION, DIAGNOSTIC = "decision", "diagnostic"
#: Faces of two cells closer than this are one face. A numerical tolerance, not a scientific
#: one: the recorded centres are computed in metres to about a micrometre, and a millimetre lies
#: far below any model cell, so two lattices this close are one lattice, and no sliver of float
#: rounding between neighbouring cells counts as shared volume.
FACE_TOLERANCE_M = 1e-3
#: What a link carries of each of its bodies, from the run's sealed dimension table.
CARRIED = (
    "body",
    "area",
    "area_rank",
    "area_ranked",
    "leading_deposit_model",
    "leading_support_ratio",
    "evidence",
    "depth_to_top_m",
    "depth_to_base_m",
    "long_axis_bearing_deg",
)
#: The columns of the lineage table, one row per link.
ROW_COLUMNS = (
    "lineage",
    "family",
    "status",
    "before_body",
    "after_body",
    "iou",
    "centroid_shift_m",
    "volume_ratio",
    "before_volume_m3",
    "after_volume_m3",
    "shared_volume_m3",
    "kept_share_of_before",
    "share_of_after_in_before",
    "same_lattice",
    "lineage_iou",
    "lineage_volume_ratio",
    "lineage_centroid_shift_m",
    "before_depth_to_top_m",
    "after_depth_to_top_m",
    "before_depth_to_base_m",
    "after_depth_to_base_m",
    "before_long_axis_bearing_deg",
    "after_long_axis_bearing_deg",
    "bearing_change_deg",
    "before_area",
    "after_area",
    "before_area_rank",
    "after_area_rank",
    "before_area_ranked",
    "after_area_ranked",
    "before_leading_deposit_model",
    "after_leading_deposit_model",
    "before_leading_support_ratio",
    "after_leading_support_ratio",
    "before_evidence",
    "after_evidence",
    "before",
    "after",
    "match_grade",
)


@dataclass(frozen=True, eq=False)
class Body:
    """A body as its run sealed it: its ``key`` in the run (``<source run> <body id>``), its
    ``family`` (:func:`families`), its cell ``centres`` (easting, northing, elevation) and the
    size of its cells."""

    key: str
    family: str
    centres: np.ndarray
    cell_m: float

    @property
    def low(self) -> np.ndarray:
        return self.centres - self.cell_m / 2.0

    @property
    def high(self) -> np.ndarray:
        return self.centres + self.cell_m / 2.0

    def on_lattice_of(self, other: Body) -> bool:
        """Whether both bodies' cells lie on one lattice: one size, and the faces of every cell
        of either in step with each other. Every cell is checked, so a cell off the lattice
        answers no whichever cell is listed first."""

        if abs(self.cell_m - other.cell_m) > FACE_TOLERANCE_M:
            return False
        lows = np.vstack([self.low, other.low])
        offset = np.mod(lows - lows[0], self.cell_m)
        return bool(np.all(np.minimum(offset, self.cell_m - offset) <= FACE_TOLERANCE_M))


@dataclass(frozen=True)
class Link:
    """Two bodies of one lineage sharing volume, or a body of a lineage alone in its run (new or
    gone), with their own measures."""

    lineage: str
    family: str
    status: str
    before: str | None
    after: str | None
    before_volume_m3: float | None
    after_volume_m3: float | None
    shared_volume_m3: float | None = None
    iou: float | None = None
    kept_share_of_before: float | None = None
    share_of_after_in_before: float | None = None
    centroid_shift_m: float | None = None
    volume_ratio: float | None = None
    same_lattice: bool | None = None


@dataclass(frozen=True)
class Lineage:
    """The bodies of both runs joined by shared volume, within one family, and how the before
    bodies together compare with the after bodies together."""

    id: str
    family: str
    status: str
    before: tuple[str, ...]
    after: tuple[str, ...]
    before_volume_m3: float | None
    after_volume_m3: float | None
    shared_volume_m3: float | None = None
    iou: float | None = None
    volume_ratio: float | None = None
    centroid_shift_m: float | None = None

    def record(self) -> dict[str, Any]:
        found = {item.name: getattr(self, item.name) for item in fields(self)}
        return {**found, "before": list(self.before), "after": list(self.after)}


@dataclass(frozen=True)
class Overlap:
    """Two bodies of one run and family sharing volume: two models of one family over common
    ground, whose bodies then join one lineage."""

    side: str
    family: str
    first: str
    second: str
    shared_volume_m3: float


@dataclass(frozen=True)
class BodyLineage:
    lineages: tuple[Lineage, ...]
    links: tuple[Link, ...]
    overlaps: tuple[Overlap, ...]

    def counts(self) -> dict[str, dict[str, int]]:
        """How many lineages, and how many bodies of each run, each status holds."""

        found = {
            status: {"lineages": 0, BEFORE: 0, AFTER: 0}
            for status in STATUSES
            if any(item.status == status for item in self.lineages)
        }
        for item in self.lineages:
            found[item.status]["lineages"] += 1
            found[item.status][BEFORE] += len(item.before)
            found[item.status][AFTER] += len(item.after)
        return found


class _Pieces:
    """The boxes the faces of the given bodies' cells cut space into, along each axis, faces
    closer than :data:`FACE_TOLERANCE_M` taken as one. Every cell is a whole number of pieces,
    so the pieces a body holds measure its volume, and the pieces two bodies share their common
    volume, exactly, on one lattice or on several."""

    def __init__(self, bodies: Sequence[Body]) -> None:
        self._starts: list[np.ndarray] = []
        self._faces: list[np.ndarray] = []
        for axis in range(3):
            values = np.sort(
                np.concatenate([np.r_[body.low[:, axis], body.high[:, axis]] for body in bodies])
            )
            first = np.r_[0, np.flatnonzero(np.diff(values) > FACE_TOLERANCE_M) + 1]
            self._starts.append(values[first])
            self._faces.append(np.array([part.mean() for part in np.split(values, first[1:])]))
        self._shape = tuple(len(faces) - 1 for faces in self._faces)
        self._lengths = [np.diff(faces) for faces in self._faces]
        self._middles = [(faces[:-1] + faces[1:]) / 2.0 for faces in self._faces]

    def _face(self, axis: int, values: np.ndarray) -> np.ndarray:
        return np.searchsorted(self._starts[axis], values, side="right") - 1

    def of(self, body: Body) -> np.ndarray:
        """The pieces ``body`` holds, as sorted unique numbers."""

        first = np.column_stack([self._face(axis, body.low[:, axis]) for axis in range(3)])
        spans = np.column_stack([self._face(axis, body.high[:, axis]) for axis in range(3)]) - first
        counts = spans.prod(axis=1)
        cube = np.repeat(np.arange(len(first)), counts)
        within = np.arange(int(counts.sum())) - np.repeat(np.cumsum(counts) - counts, counts)
        across, up = spans[cube, 1], spans[cube, 2]
        x = first[cube, 0] + within // (across * up)
        y = first[cube, 1] + (within // up) % across
        z = first[cube, 2] + within % up
        _, ny, nz = self._shape
        return np.unique((x * ny + y) * nz + z)

    def _split(self, pieces: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        _, ny, nz = self._shape
        return pieces // (ny * nz), (pieces // nz) % ny, pieces % nz

    def _volumes(self, pieces: np.ndarray) -> np.ndarray:
        x, y, z = self._split(pieces)
        return self._lengths[0][x] * self._lengths[1][y] * self._lengths[2][z]

    def volume(self, pieces: np.ndarray) -> float:
        return float(self._volumes(pieces).sum())

    def centroid(self, pieces: np.ndarray) -> np.ndarray:
        weights = self._volumes(pieces)
        return np.array(
            [
                np.average(self._middles[axis][index], weights=weights)
                for axis, index in enumerate(self._split(pieces))
            ]
        )


def families(table: pd.DataFrame) -> dict[str, str]:
    """Each body's family, by its ``target``, from a run's dimension table (``method`` and
    ``model``, as the run recorded the model it drew the body from). A body of no recorded
    model is refused: it could not be kept apart from another family's body."""

    found = {}
    for row in table.to_dict("records"):
        method, model = (_text(row.get(name)) for name in ("method", "model"))
        if method is None or model is None:
            raise ValueError(
                f"{row['target']}: its run records no method or model for it, so no family"
            )
        found[str(row["target"])] = f"{method}: {model}"
    return found


def common_frame(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    *,
    declared: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The coordinate frame two runs' body cells share, from what each run recorded of its
    ``project``, ``epsg`` and, where it records one, ``vertical_reference`` (a run's facts), or
    a refusal naming what is missing or differs (:data:`FRAME_BASIS`).

    ``declared`` (``reference`` and ``basis``, why the elevations are heights on it) names the
    vertical reference of a run that records none; it may not contradict a run that records one.
    The frame's ``match_grade`` is :data:`DECISION` where both runs' elevations are on one
    recorded or declared reference, else :data:`DIAGNOSTIC` (:data:`VERTICAL_UNRECORDED`): an
    older run records none, and its bodies are then compared but not matched for a decision."""

    from pyproj import CRS

    from mining_pipeline.core.terrain.global_dem import known_vertical_datum

    sides = {BEFORE: before, AFTER: after}
    for side, facts in sides.items():
        for name, words in (("project", "project"), ("epsg", "coordinate system")):
            if _text(facts.get(name)) is None:
                raise ValueError(f"the {side} run records no {words}, so no common frame")
    projects = {side: _text(facts["project"]) for side, facts in sides.items()}
    if projects[BEFORE] != projects[AFTER]:
        raise ValueError(
            f"the runs' projects differ ({projects[BEFORE]} and {projects[AFTER]}): a body of "
            "another project neither persists nor disappears in this one"
        )
    codes = {side: int(facts["epsg"]) for side, facts in sides.items()}
    if codes[BEFORE] != codes[AFTER]:
        raise ValueError(
            f"the runs' coordinate systems differ (EPSG:{codes[BEFORE]} and "
            f"EPSG:{codes[AFTER]}): their cells are not compared without a validated reprojection"
        )
    crs = CRS.from_epsg(codes[BEFORE])
    if not crs.is_projected or any(
        axis.unit_conversion_factor != 1.0 for axis in crs.axis_info[:2]
    ):
        raise ValueError(f"EPSG:{codes[BEFORE]} is not projected with metre axes")
    vertical = {
        side: known_vertical_datum(facts.get("vertical_reference")) for side, facts in sides.items()
    }
    if None not in vertical.values() and vertical[BEFORE] != vertical[AFTER]:
        raise ValueError(
            f"the runs' vertical references differ ({vertical[BEFORE]} and {vertical[AFTER]})"
        )
    frame = {"project": projects[BEFORE], "epsg": codes[BEFORE]}
    recorded = {name for name in vertical.values() if name is not None}
    unrecorded = [side for side in sides if vertical[side] is None]
    missing = (
        "neither run records one"
        if len(unrecorded) == 2
        else (f"the {unrecorded[0]} run records none" if unrecorded else "")
    )
    if declared is not None:
        reference = known_vertical_datum(declared.get("reference"))
        basis = _text(declared.get("basis"))
        if reference is None or basis is None:
            raise ValueError(
                "a vertical reference declared for a comparison names the reference and its "
                "basis, why the elevations of a run that records none are heights on it"
            )
        if recorded - {reference}:
            raise ValueError(
                f"a run records its cells' vertical reference as {', '.join(sorted(recorded))}, "
                f"not the {reference} declared for the comparison"
            )
        if unrecorded:
            return {
                **frame,
                "vertical_reference": reference,
                "vertical_basis": f"declared for the comparison, since {missing}: {basis}",
                "match_grade": DECISION,
            }
    if not unrecorded:
        return {
            **frame,
            "vertical_reference": vertical[BEFORE],
            "vertical_basis": "recorded by both runs",
            "match_grade": DECISION,
        }
    return {
        **frame,
        "vertical_reference": None,
        "vertical_basis": VERTICAL_UNRECORDED
        if not recorded
        else f"recorded as {next(iter(recorded))} by one run only, and {missing}, nor is one "
        "declared for the comparison, so the statuses are a diagnostic and no match is "
        "decision-grade",
        "match_grade": DIAGNOSTIC,
    }


def bodies(cells: pd.DataFrame, family_of: Mapping[str, str]) -> list[Body]:
    """Every body of a run's cell table (``target``, ``easting``, ``northing``, ``elevation_m``,
    ``cell_m``) in its family. A body with no cells, or cells with no body, is refused, and so
    is a body whose cells are not all of one size: its volume would depend on which row's size
    stood for the others (a run writes one size per body, so no sealed body is refused)."""

    groups = {str(target): part for target, part in cells.groupby(cells["target"].astype(str))}
    missing = sorted(set(family_of) - set(groups))
    unknown = sorted(set(groups) - set(family_of))
    if missing or unknown:
        raise ValueError(
            f"bodies without cells: {missing or 'none'}; cells of no listed body: "
            f"{unknown or 'none'}"
        )
    found = []
    for target in sorted(groups):
        part = groups[target]
        centres = part[["easting", "northing", "elevation_m"]].to_numpy(float)
        size = part["cell_m"].to_numpy(float)
        if not (np.isfinite(centres).all() and np.isfinite(size).all() and (size > 0).all()):
            raise ValueError(f"{target}: a cell has no finite centre or positive size")
        if np.unique(size).size != 1:
            raise ValueError(
                f"{target}: its cells are of {np.unique(size).size} sizes "
                f"({size.min():g} to {size.max():g} m), not one"
            )
        found.append(Body(target, family_of[target], centres, float(size[0])))
    return found


def _sharing(
    first: Sequence[Body], second: Sequence[Body], *, within: bool = False
) -> list[tuple[Body, Body, float]]:
    """Every pair of a body of ``first`` and a body of ``second`` whose cells share volume, with
    that volume. Only pairs whose bounding boxes meet are measured. ``within`` says both are one
    run's bodies, when a body is not paired with itself and each pair is measured once, the
    body of the smaller key first; across two runs every pair is measured, the very same body
    given as both runs' included."""

    if not first or not second:
        return []
    bounds = [
        (
            np.array([body.low.min(axis=0) for body in group]),
            np.array([body.high.max(axis=0) for body in group]),
        )
        for group in (first, second)
    ]
    low = np.maximum(bounds[0][0][:, None, :], bounds[1][0][None, :, :])
    high = np.minimum(bounds[0][1][:, None, :], bounds[1][1][None, :, :])
    found = []
    for i, j in np.argwhere(np.all(high - low > FACE_TOLERANCE_M, axis=2)):
        if within and i >= j:
            continue
        one, other = first[int(i)], second[int(j)]
        if within and other.key < one.key:
            one, other = other, one
        pieces = _Pieces((one, other))
        common = np.intersect1d(pieces.of(one), pieces.of(other), assume_unique=True)
        if common.size:
            found.append((one, other, pieces.volume(common)))
    return found


def _measures(pieces: _Pieces, before: np.ndarray, after: np.ndarray) -> dict[str, Any]:
    old, new = pieces.volume(before), pieces.volume(after)
    shared = pieces.volume(np.intersect1d(before, after, assume_unique=True))
    return {
        "before_volume_m3": old,
        "after_volume_m3": new,
        "shared_volume_m3": shared,
        "iou": shared / (old + new - shared),
        "volume_ratio": new / old,
        "centroid_shift_m": float(np.linalg.norm(pieces.centroid(after) - pieces.centroid(before))),
    }


def _relation(before: np.ndarray, after: np.ndarray) -> str:
    common = np.intersect1d(before, after, assume_unique=True).size
    if common == before.size == after.size:
        return SAME
    if common == after.size:
        return CONTRACTED
    if common == before.size:
        return EXPANDED
    return SHIFTED


def _status(
    before: Sequence[Body], after: Sequence[Body], held: dict[tuple[str, str], np.ndarray]
) -> str:
    if not after:
        return GONE
    if not before:
        return NEW
    if len(before) == len(after) == 1:
        return _relation(held[BEFORE, before[0].key], held[AFTER, after[0].key])
    if len(before) == 1:
        return SPLIT
    return MERGED if len(after) == 1 else SPLIT_AND_MERGED


def _lineage(
    family: str, before: Sequence[Body], after: Sequence[Body], linked: set[tuple[str, str]]
) -> tuple[Lineage, list[Link]]:
    pieces = _Pieces((*before, *after))
    # A body is known by its run and its key together: two interpretations of one source run
    # both name its bodies ``<source run> <body id>``, so a key alone would read one run's cells
    # as the other's.
    sides = ((BEFORE, before), (AFTER, after))
    held = {(side, body.key): pieces.of(body) for side, group in sides for body in group}
    status = _status(before, after, held)
    keys = (tuple(body.key for body in before), tuple(body.key for body in after))
    if not before or not after:
        (body,) = (*before, *after)
        volume = pieces.volume(held[BEFORE if before else AFTER, body.key])
        old, new = (volume, None) if before else (None, volume)
        link = Link(
            "",
            family,
            status,
            before=keys[0][0] if before else None,
            after=keys[1][0] if after else None,
            before_volume_m3=old,
            after_volume_m3=new,
        )
        return Lineage("", family, status, *keys, old, new), [link]
    union = [reduce(np.union1d, [held[side, body.key] for body in group]) for side, group in sides]
    lineage = Lineage("", family, status, *keys, **_measures(pieces, *union))
    links = []
    for old in before:
        for new in after:
            if (old.key, new.key) not in linked:
                continue
            found = _measures(pieces, held[BEFORE, old.key], held[AFTER, new.key])
            links.append(
                Link(
                    "",
                    family,
                    status,
                    old.key,
                    new.key,
                    **found,
                    kept_share_of_before=found["shared_volume_m3"] / found["before_volume_m3"],
                    share_of_after_in_before=found["shared_volume_m3"] / found["after_volume_m3"],
                    same_lattice=old.on_lattice_of(new),
                )
            )
    return lineage, links


def _components(
    before: Sequence[Body], after: Sequence[Body], linked: set[tuple[str, str]]
) -> list[tuple[list[Body], list[Body]]]:
    sides = ((BEFORE, before), (AFTER, after))
    parent = {(side, body.key): (side, body.key) for side, group in sides for body in group}

    def root(node):
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    for old, new in linked:
        parent[root((BEFORE, old))] = root((AFTER, new))
    groups: dict[Any, dict[str, list[Body]]] = {}
    for side, group in sides:
        for body in sorted(group, key=lambda item: item.key):
            groups.setdefault(root((side, body.key)), {BEFORE: [], AFTER: []})[side].append(body)
    return [(group[BEFORE], group[AFTER]) for group in groups.values()]


def match(before: Sequence[Body], after: Sequence[Body]) -> BodyLineage:
    """The lineages of two runs' bodies, family by family: every body of either run in exactly
    one lineage, the links between bodies sharing volume, and the bodies of one run and family
    that share volume with each other (:class:`Overlap`)."""

    for side, group in ((BEFORE, before), (AFTER, after)):
        keys = [body.key for body in group]
        if len(set(keys)) != len(keys):
            raise ValueError(f"the {side} run names a body twice")
    lineages: list[tuple[Lineage, list[Link]]] = []
    overlaps = []
    for family in sorted({body.family for body in (*before, *after)}):
        old = [body for body in before if body.family == family]
        new = [body for body in after if body.family == family]
        for side, group in ((BEFORE, old), (AFTER, new)):
            overlaps += [
                Overlap(side, family, first.key, second.key, volume)
                for first, second, volume in _sharing(group, group, within=True)
            ]
        linked = {(first.key, second.key) for first, second, _ in _sharing(old, new)}
        lineages += [_lineage(family, *pair, linked) for pair in _components(old, new, linked)]
    lineages.sort(key=lambda item: (item[0].family, item[0].before, item[0].after))
    overlaps.sort(key=lambda item: (item.family, item.side, item.first, item.second))
    width = max(3, len(str(len(lineages))))
    found, links = [], []
    for number, (lineage, own) in enumerate(lineages, start=1):
        name = f"L{number:0{width}d}"
        found.append(_named(lineage, name))
        links += [_named(link, name) for link in own]
    return BodyLineage(tuple(found), tuple(links), tuple(overlaps))


def _named(item, name: str):
    return replace(item, **{"id" if isinstance(item, Lineage) else "lineage": name})


def _text(value: Any) -> str | None:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    text = str(value).strip()
    return text or None


def _plain(value: Any) -> Any:
    """A table's value as JSON holds it: missing as ``None``, NumPy numbers as Python's."""

    if value is None or (isinstance(value, float | np.floating) and math.isnan(value)):
        return None
    if isinstance(value, np.bool_):
        return bool(value)
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, np.floating):
        return float(value)
    return value


def _rounded(value: float | None, digits: int) -> float | None:
    return None if value is None else round(value, digits)


def rows(
    result: BodyLineage, before_table: pd.DataFrame, after_table: pd.DataFrame, *, grade: str
) -> list[dict[str, Any]]:
    """One row per link (:data:`ROW_COLUMNS`), carrying each body's depths, bearing, area, rank
    and leading deposit model from its run's sealed dimension table, and the turn of its long
    axis as a line; volumes to the cubic metre and lengths to the decimetre, as the dimension
    table gives them. Every row carries the comparison's ``grade``, :data:`DECISION` or
    :data:`DIAGNOSTIC` as :func:`common_frame` gives it."""

    if grade not in (DECISION, DIAGNOSTIC):
        raise ValueError(f"a lineage is graded {DECISION} or {DIAGNOSTIC}, not {grade!r}")

    tables = {
        side: {str(row["target"]): row for row in table.to_dict("records")}
        for side, table in ((BEFORE, before_table), (AFTER, after_table))
    }
    lineages = {item.id: item for item in result.lineages}
    found = []
    for link in result.links:
        lineage = lineages[link.lineage]
        row: dict[str, Any] = {
            "lineage": link.lineage,
            "family": link.family,
            "status": link.status,
            "before": link.before,
            "after": link.after,
            "iou": link.iou,
            "centroid_shift_m": _rounded(link.centroid_shift_m, 1),
            "volume_ratio": link.volume_ratio,
            "kept_share_of_before": link.kept_share_of_before,
            "share_of_after_in_before": link.share_of_after_in_before,
            "same_lattice": link.same_lattice,
            "lineage_iou": lineage.iou,
            "lineage_volume_ratio": lineage.volume_ratio,
            "lineage_centroid_shift_m": _rounded(lineage.centroid_shift_m, 1),
            "match_grade": grade,
        }
        for name in ("before_volume_m3", "after_volume_m3", "shared_volume_m3"):
            row[name] = _rounded(getattr(link, name), 0)
        for side, key in ((BEFORE, link.before), (AFTER, link.after)):
            record = tables[side].get(key, {}) if key is not None else {}
            for name in CARRIED:
                row[f"{side}_{name}"] = _plain(record.get(name))
        row["bearing_change_deg"] = _rounded(
            axial_change(row["before_long_axis_bearing_deg"], row["after_long_axis_bearing_deg"]),
            1,
        )
        found.append({name: row.get(name) for name in ROW_COLUMNS})
    return found
