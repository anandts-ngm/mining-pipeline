"""Accepted geophysical ensemble members resampled onto the common voxel grid.

Each member keeps where it may be trusted: a 2.5-D section only beside its own line, between
its first and last electrode, above its depth of investigation and where the member is not held
at a limit its inversion was given by choice; a magnetic model only inside its core, its depth-of-investigation
threshold and its sensitivity floor. Ground no member can see stays unsupported. Members never
ran a reference-model pair of their own, so where a run wrote sensitivity DOIs a member is
judged against its sensitivity DOI, unless the specification declares that IP members take
the base model's judged DOI instead (``geophysics.ip.member_doi``).

Where the specification declares a ``body_test`` for a method, ground a member cannot see still
carries what the readings say against a target body there: each member gets a
:class:`~mining_pipeline.core.interpretation.body_detection.BodyBound` over those cells
(:mod:`~mining_pipeline.core.interpretation.body_detection`).

Where a model holds its linearised posterior and the specification reads it
(``geophysics.posterior``), each member also carries the readings' information in every cell,
which weighs the cells it supports (:mod:`~mining_pipeline.core.interpretation.posterior_weight`).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.interpretation.body_detection import BodyBound
from mining_pipeline.core.interpretation.posterior_weight import (
    IGNORED,
    NO_FIELD,
    cell_information,
    information_record,
    not_read,
    posterior_reading,
)
from mining_pipeline.core.interpretation.target_sources import GridMember
from mining_pipeline.core.interpretation.volume_stack import VoxelGrid
from mining_pipeline.core.ip.model_support import (
    BOUND_RELATIVE_TOLERANCE,
    ELECTRODE_SPAN_COLUMNS,
    at_bound,
    chargeability_electrode_span,
    member_bounds,
)
from mining_pipeline.core.ip.results import POSTERIOR_RATIO_CHARGEABILITY

__all__ = [
    "MEMBER_DOI_CHOICES",
    "cell_centres",
    "ground_of_cells",
    "ip_section_members",
    "magnetic_members",
    "within_line_ranks",
]

#: Which depth of investigation judges an IP section member: its own sensitivity DOI
#: (``member_sensitivity``, the default), or the DOI the run judged the base model by, the
#: reference pair where usable, either for chargeability and conductivity both
#: (``base_judged``) or for chargeability alone (``base_judged_ip``). A member contributes only
#: its chargeability, and the conductivity pair can call ground unconstrained that the
#: chargeability pair resolves, so a study may judge chargeability by its own DOI. The choices
#: can disagree widely on one line, and the sensitivity DOI's IP calibration is weak (kappa
#: 0.34), so a study declares which it trusts and tests the others as sensitivity variants.
MEMBER_DOI_CHOICES = ("member_sensitivity", "base_judged", "base_judged_ip")


def cell_centres(grid: VoxelGrid) -> np.ndarray:
    """(cells, 3) cell-centre coordinates in the grid's flat order."""

    return np.column_stack([axis.ravel() for axis in np.meshgrid(*grid.centres(), indexing="ij")])


def ground_of_cells(grid: VoxelGrid, ground: np.ndarray) -> np.ndarray:
    """(cells,) the ground elevation of each cell's column."""

    return np.repeat(np.asarray(ground).reshape(-1, 1), grid.shape[2], axis=1).ravel()


def within_line_ranks(values, supported, area):
    """Each value's rank among the supported values of its own line, in (0, 1].

    A cell's rank is the share of the supported section ``area`` whose values are at or below
    its own, so cells of equal value share a rank. A section's cells grow with depth and away
    from the electrodes, and each line's mesh mixes the sizes differently. Ranked by cell
    count, the many small cells near the surface would crowd the ranks, and the ground above
    one percentile would be a different share of the section on every line.
    """

    out = np.full(len(values), np.nan)
    ok = supported & np.isfinite(values)
    if ok.any():
        chosen, weight = values[ok], np.asarray(area, dtype=float)[ok]
        if not (weight > 0).all():
            raise ValueError("every supported section cell needs a positive area to be ranked by")
        order = np.argsort(chosen, kind="stable")
        below = np.cumsum(weight[order])
        last_equal = np.searchsorted(chosen[order], chosen, side="right") - 1
        out[ok] = below[last_equal] / below[-1]
    return out


#: Each bound rule, with the member field whose value it tests (also the name of the matching
#: :class:`~mining_pipeline.core.ip.model_support.MemberBounds` entry).
_BOUND_RULES = (
    ("at_resistivity_bound", "resistivity_ohm_m"),
    ("at_chargeability_bound", "chargeability_mv_v"),
)


def _listed(counts: list[int]) -> str:
    return "/".join(str(count) for count in counts)


@dataclass(frozen=True, eq=False)
class _BoundPiece:
    """One line's or block's part of a member's body bound, before options pool them."""

    cells: np.ndarray
    background: float
    estimate: np.ndarray
    information: np.ndarray
    #: Ranks of the member's supported cells on the line and their chargeabilities, both
    #: rising, for turning a rank threshold into a chargeability; empty for magnetics.
    ranks: np.ndarray = field(default_factory=lambda: np.zeros(0))
    values: np.ndarray = field(default_factory=lambda: np.zeros(0))
    #: Each cell's horizontal distance from the line that tested it, which decides between
    #: two lines that both reach the cell; ``None`` where pieces are told apart by their order.
    distance: np.ndarray | None = None


def _pooled_bound(pieces: list[_BoundPiece], supported: np.ndarray) -> BodyBound | None:
    """One member's bound from its pieces, leaving out the cells it supports.

    A cell several pieces hold goes to the piece nearest it (``_BoundPiece.distance``), and
    between pieces as near, or without distances, to the earliest; a cell listed twice within
    one piece keeps its first entry.
    """

    if not pieces:
        return None
    lengths = [len(piece.cells) for piece in pieces]
    cells = np.concatenate([piece.cells for piece in pieces])
    distance = np.concatenate(
        [
            np.zeros(length) if piece.distance is None else piece.distance
            for piece, length in zip(pieces, lengths, strict=True)
        ]
    )
    # Entries sorted by cell, then nearest first, then in the order given: the first entry of
    # each cell is the one that keeps it.
    order = np.lexsort((np.arange(len(cells)), distance, cells))
    leads = np.ones(len(order), dtype=bool)
    leads[1:] = cells[order][1:] != cells[order][:-1]
    keeps = np.zeros(len(cells), dtype=bool)
    keeps[order[leads]] = True
    keeps &= ~np.asarray(supported, dtype=bool)[cells]
    kept = [
        (piece, fresh)
        for piece, fresh in zip(pieces, np.split(keeps, np.cumsum(lengths)[:-1]), strict=True)
        if fresh.any()
    ]
    if not kept:
        return None
    ranked = [piece for piece, _ in kept if len(piece.ranks)]
    if ranked and len(ranked) != len(kept):
        raise ValueError("a member's bound pieces must all or none map ranks to values")

    def absolute(threshold: float) -> np.ndarray:
        return np.concatenate(
            [
                np.full(int(fresh.sum()), np.interp(threshold, piece.ranks, piece.values))
                for piece, fresh in kept
            ]
        )

    return BodyBound(
        cells=np.concatenate([piece.cells[fresh] for piece, fresh in kept]),
        background=np.concatenate(
            [np.full(int(fresh.sum()), piece.background) for piece, fresh in kept]
        ),
        estimate=np.concatenate([piece.estimate[fresh] for piece, fresh in kept]),
        information=np.concatenate([piece.information[fresh] for piece, fresh in kept]),
        absolute=absolute if ranked else None,
    )


@dataclass(frozen=True, eq=False)
class _LineCells:
    """One IP line on the grid: the cells its corridor reaches and what its members say there."""

    #: The line's id and file, which order two lines exactly as near to a cell.
    key: tuple[str, str]
    #: The corridor's flat grid cells, the section cell nearest each, and each cell's
    #: horizontal distance from the line.
    cells: np.ndarray
    picked: np.ndarray
    across: np.ndarray
    #: Per accepted member, over the section's cells: chargeability ranks and support.
    ranks: list[np.ndarray]
    supports: list[np.ndarray]
    #: Per accepted member, its part of the body bound; empty without a body test.
    pieces: list[_BoundPiece]
    #: The readings' information in each section cell, from the base fit's posterior, which
    #: every member shares; ``None`` where the line's posterior is not read.
    information: np.ndarray | None = None


def _line_options(lines: list[_LineCells], count: int) -> list[GridMember]:
    """One grid member per option over ``count`` grid cells, each cell read from one line.

    Lines are independent inversions, so an option pairs one accepted member of every line; a
    line with fewer accepted members cycles through them rather than dropping out.

    Where the corridors of two lines overlap, a cell is read from the nearest line whose member
    sees it there, so a line that cannot see a cell never hides what another sees. A cell no
    line sees is bounded by the nearest line that tested it. Two lines exactly as near go to
    the one whose id sorts first: the result does not depend on the order the specification
    lists the lines in. A cell's information is that of the line it is read from, and 1 from a
    line whose posterior is not read; an option has none where no line's is.
    """

    options = max((len(line.ranks) for line in lines), default=0)
    ordered = sorted(lines, key=lambda line: line.key)
    weighed = any(line.information is not None for line in lines)
    members = []
    for number in range(options):
        value = np.full(count, np.nan)
        support = np.zeros(count, dtype=bool)
        distance = np.full(count, np.inf)
        weight = np.ones(count) if weighed else None
        for line in ordered:
            rank = line.ranks[number % len(line.ranks)][line.picked]
            seen = line.supports[number % len(line.supports)][line.picked] & np.isfinite(rank)
            held = support[line.cells]
            take = (seen & ~held) | ((seen == held) & (line.across < distance[line.cells]))
            chosen = line.cells[take]
            value[chosen], support[chosen] = rank[take], seen[take]
            distance[chosen] = line.across[take]
            if weight is not None:
                weight[chosen] = (
                    1.0 if line.information is None else line.information[line.picked][take]
                )
        pieces = [line.pieces[number % len(line.pieces)] for line in ordered if line.pieces]
        bound = _pooled_bound(pieces, support)
        members.append(
            GridMember(f"ip-option-{number + 1:02d}", value, support, bound, weight=weight)
        )
    return members


def _line_posterior(
    model: pd.DataFrame, supports: list[np.ndarray], posterior: str
) -> tuple[np.ndarray | None, dict[str, Any]]:
    """A section's information per cell from its base fit's chargeability posterior, and the
    line's record of it; no information where the posterior is ignored or was not estimated."""

    field = POSTERIOR_RATIO_CHARGEABILITY
    if posterior == "ignore":
        return None, not_read(IGNORED)
    if field not in model:
        return None, not_read(NO_FIELD.format(field=field))
    ratio = model[field].to_numpy(float)
    seen = np.logical_or.reduce(supports) if supports else np.zeros(len(model), dtype=bool)
    return cell_information(ratio), information_record(field, ratio, seen)


#: Fitted line and block tests, keyed by their inputs, so sensitivity variants that rebuild the
#: geophysics do not refit what they did not change. It lives as long as the process: one run.
_TESTS: dict[tuple, dict[str, Any]] = {}


def _ip_line_test(path: str, body_test: dict[str, Any], offsets: np.ndarray) -> dict[str, Any]:
    """Every section cell's body estimate at each offset across the line, for one line."""

    from mining_pipeline.core.interpretation.body_detection import fit_background
    from mining_pipeline.core.ip.body_response import cube_responses, line_sensitivity

    size = float(body_test["body_size_m"])
    key = ("ip", path, size, tuple(offsets.tolist()))
    if key not in _TESTS:
        line = line_sensitivity(path)
        readings = line.readings
        pseudo_depth = readings["pseudo_depth_m"].to_numpy(float)
        background = fit_background(
            readings[["pseudo_x_m", "pseudo_depth_m"]].to_numpy(float),
            readings["m_mv_v"].to_numpy(float),
            readings["m_uncertainty_mv_v"].to_numpy(float),
            np.column_stack([np.ones(len(readings)), pseudo_depth / 100.0]),
            anisotropic=True,
        )
        rows = np.arange(len(line.core_cells))
        responses = cube_responses(line, rows, size_m=size, offsets_m=offsets)
        estimates = [background.estimates(responses[k]) for k in range(len(offsets))]
        _TESTS[key] = {
            "estimate": np.stack([e for e, _ in estimates]),
            "information": np.stack([i for _, i in estimates]),
            "record": {
                **background.record(),
                "body_size_m": size,
                "offsets_m": offsets.tolist(),
                "rebuilt_section_cells_matched": line.matched,
                "section_cells": len(rows),
            },
        }
    return _TESTS[key]


def _magnetic_block_test(
    path: str,
    kind: str,
    body_test: dict[str, Any],
    centres: np.ndarray,
    ground: np.ndarray,
    cells: np.ndarray,
) -> dict[str, Any]:
    """The body estimate of every listed cell for one magnetic block's readings.

    ``ground`` is each cell's ground elevation, where its body is cut off. A body whose signature
    is undefined at some reading (a reading on its edge) is left untested: no information.
    """

    from mining_pipeline.core.interpretation.body_detection import fit_background
    from mining_pipeline.core.magnetics.body_response import block_readings, cube_anomalies

    size = float(body_test["body_size_m"])
    # The cells' indices alone would let another grid's cells with the same indices reuse this
    # block's estimates, so the key holds where each cell's body stands and where it is cut off.
    digest = hashlib.sha1()
    for values in (
        np.asarray(cells, dtype=np.int64),
        np.asarray(centres, dtype=float)[cells],
        np.asarray(ground, dtype=float)[cells],
    ):
        digest.update(np.ascontiguousarray(values).tobytes())
    key = ("magnetics", path, kind, size, digest.hexdigest())
    if key not in _TESTS:
        readings = block_readings(path, kind)
        xy = readings.receivers[:, :2]
        centred = (xy - xy.mean(axis=0)) / 1000.0
        background = fit_background(
            xy,
            readings.observed_nt,
            readings.uncertainty_nt,
            np.column_stack([np.ones(len(xy)), centred]),
        )
        vector = kind == "mvi"
        estimates, information = [], []
        untested = 0
        for start in range(0, len(cells), 2000):
            chosen = cells[start : start + 2000]
            responses = cube_anomalies(
                readings, centres[chosen], size, tops=ground[chosen], vector=vector
            )
            broken = ~np.isfinite(responses).all(
                axis=tuple(i for i in range(responses.ndim) if i != 1)
            )
            responses[:, broken] = 0.0
            untested += int(broken.sum())
            estimate, info = background.estimates(responses)
            estimates.append(estimate)
            information.append(info)
        shape = (0, 3) if vector else (0,)
        _TESTS[key] = {
            "estimate": np.concatenate(estimates) if estimates else np.zeros(shape),
            "information": np.concatenate(information)
            if information
            else np.zeros(shape + shape[1:]),
            "record": {
                **background.record(),
                "body_size_m": size,
                "magnetisation": "in any direction (remanence allowed)"
                if vector
                else "along the inducing field",
                "tested_cells": len(cells),
                "untested_cells": untested,
            },
        }
    return _TESTS[key]


def ip_section_members(
    spec: dict[str, Any] | None,
    grid: VoxelGrid,
    ground: np.ndarray,
    *,
    resolve: Callable[[Any], Path],
    notes: list[str],
    active: np.ndarray | None = None,
    posterior: str = "information",
) -> dict[str, Any]:
    """Every accepted 2.5-D section member, lifted onto the grid beside its own line only.

    A section says nothing about ground away from its line, so cells farther than the declared
    lateral distance stay unsupported. Along the line, a section cell supports or opposes only
    between the first and last electrode of the readings its chargeability fit used: the core
    the inversion wrote reaches two electrode spacings past either end, where nothing was
    measured. A member's cell whose resistivity the inversion held at either bound, or whose
    chargeability it held at the ceiling, is unknown in that member too, because a chosen limit
    set it, not the readings. A cell held at zero chargeability keeps its evidence: zero is the
    physical floor, and the readings asked for no chargeability there. Chargeability is
    replaced by its rank within the line and member among the cells left, by section area
    (:func:`within_line_ranks`): lines whose instruments state no chargeability unit, or whose
    levels differ, are then compared on where a cell stands in its own line, not on absolute
    numbers. Where the corridors of two lines overlap, a cell is read from the nearest line
    that sees it (:func:`_line_options`). ``spec`` is the specification's
    ``geophysics.ip`` block, ``None`` for an area no IP line crosses, which declares none and has
    no member; its ``member_doi`` (:data:`MEMBER_DOI_CHOICES`) says which depth of investigation
    judges the members.

    With a ``body_test`` block every member also bounds the cells beside its line it cannot see
    (within ``active``, where given): a cube ``body_test.body_size_m`` on a side under each
    section cell, at the cell's distance across the line, tested against the line's readings.

    With ``posterior`` ``information`` (the specification's ``geophysics.posterior``) a section
    whose run estimated the base fit's posterior gives every member the information of each
    cell (:func:`_line_posterior`); each line's record says whether it was read.
    """

    import glob

    from scipy.spatial import KDTree
    from shapely import distance as shapely_distance
    from shapely import points as shapely_points
    from shapely.geometry import LineString

    posterior_reading({"posterior": posterior})
    if spec is None:
        return {"members": [], "lines": [], "footprints": []}
    centres = cell_centres(grid)
    below = (centres[:, 2] < ground_of_cells(grid, ground)).ravel()
    lateral_limit = float(spec["lateral_support_m"])
    doi_limit = float(spec["doi_threshold"])
    member_doi = str(spec.get("member_doi", "member_sensitivity"))
    if member_doi not in MEMBER_DOI_CHOICES:
        raise ValueError(f"geophysics.ip.member_doi must be one of {MEMBER_DOI_CHOICES}")
    body_test = spec.get("body_test")
    # Cubes are tested at every half body size across the line, out to the lateral limit.
    step = float(body_test["body_size_m"]) / 2.0 if body_test else 0.0
    offsets = np.arange(0.0, lateral_limit + step / 2.0, step) if body_test else np.zeros(0)
    corridors: list[_LineCells] = []
    lines_used = []
    footprints = []
    for pattern in spec["section_models"]:
        for path in sorted(glob.glob(str(resolve(pattern)))):
            model = pd.read_parquet(path)
            line_id = str(model.line_id.iloc[0])
            meta = json.loads(
                Path(path.replace("_Model_v01.parquet", "_Metadata_v01.json")).read_text("utf-8")
            )
            fit = {quantity: meta[quantity]["status"] for quantity in ("dc", "ip")}
            ensemble = meta.get("sensitivity_ensemble")
            if not ensemble:
                raise ValueError(
                    f"IP {line_id} ({Path(path).name}): its run made no sensitivity ensemble, and "
                    "a drill calculation reads only a section's accepted ensemble members; "
                    "invert the line again with sensitivity_ensemble on"
                )
            accepted_members = [
                item
                for item in ensemble.get("members", [])
                if item.get("accepted") and item.get("member_field_suffix")
            ]
            # A line whose base model misses its target under the assumed error can still be
            # fitted by members with a larger error scale: that says the assumed error was too
            # small, not that the line carries no information. Only accepted members are used.
            if not accepted_members:
                notes.append(f"IP {line_id}: no ensemble member reached its fit; not used")
                continue
            if any(status != "FIT_TARGET_REACHED" for status in fit.values()):
                notes.append(
                    f"IP {line_id}: base fit {fit}; {len(accepted_members)} accepted members used"
                )
            first, last = chargeability_electrode_span(
                pd.read_parquet(
                    path.replace("_Model_v01.parquet", "_Data_v01.parquet"),
                    columns=list(ELECTRODE_SPAN_COLUMNS),
                )
            )
            along = model.along_m.to_numpy(float)
            spanned = (along >= first) & (along <= last)
            line = LineString(model.sort_values("along_m")[["easting", "northing"]].to_numpy())
            footprints.append(line)
            across = shapely_distance(line, shapely_points(centres[:, 0], centres[:, 1]))
            near = (across <= lateral_limit) & below
            tree = KDTree(model[["easting", "northing", "elevation_m"]].to_numpy(float))
            gap, nearest = tree.query(centres[near])
            # A cell farther from every section cell than one section cell width is outside the
            # section's own extent (below its depth or past its ends), not merely beside the line.
            inside = (
                gap <= np.maximum(model.cell_m.to_numpy(float)[nearest], 1.0) * 1.5 + lateral_limit
            )
            in_core = model.in_core.astype(bool).to_numpy()

            def section_ok(ip_column, dc_column, model=model, in_core=in_core):
                ok = in_core & (model[ip_column].to_numpy(float) <= doi_limit)
                if dc_column is not None:
                    ok &= model[dc_column].to_numpy(float) <= doi_limit
                return ok

            # With member_sensitivity a member is judged against its own sensitivity DOI where
            # the run wrote one; older runs hold only the base model's DOI, which every member
            # then shares. With base_judged every member takes the DOI the run judged the base
            # model by (the reference pair where usable), and with base_judged_ip only that
            # DOI's chargeability index.
            supports, judged_by, unbounded, admitted = [], set(), [], []
            unknown: dict[str, list[int]] = {
                "outside_electrode_span": [],
                **{rule: [] for rule, _ in _BOUND_RULES},
            }
            for item in accepted_members:
                suffix = item["member_field_suffix"]
                own = (f"sensitivity_doi_ip_index_{suffix}", f"sensitivity_doi_dc_index_{suffix}")
                if member_doi == "base_judged_ip":
                    columns, label = ("doi_ip_index", None), "base model's judged chargeability DOI"
                elif member_doi == "member_sensitivity" and all(c in model for c in own):
                    columns, label = own, "member sensitivity DOI"
                else:
                    columns, label = ("doi_ip_index", "doi_dc_index"), "base model's judged DOI"
                judged_by.add(label)
                judged = section_ok(*columns)
                bounds = member_bounds(item)
                if bounds is None:
                    unbounded.append(suffix)
                held = {
                    rule: np.zeros(len(model), dtype=bool)
                    if bounds is None
                    else at_bound(model[f"{field}_{suffix}"], getattr(bounds, field))
                    for rule, field in _BOUND_RULES
                }
                # Each count is of cells the DOI admits; a cell outside the span and at a bound
                # is counted under both.
                admitted.append(int(judged.sum()))
                unknown["outside_electrode_span"].append(int((judged & ~spanned).sum()))
                for rule, mask in held.items():
                    unknown[rule].append(int((judged & mask).sum()))
                supports.append(judged & spanned & ~np.logical_or.reduce(list(held.values())))
            notes.append(
                f"IP {line_id}: section cells count only between the first and last electrode "
                f"with chargeability readings ({first:g} to {last:g} m along) and where a member "
                "is not held at a resistivity bound or the chargeability ceiling (within "
                f"{BOUND_RELATIVE_TOLERANCE:.0%} of it; zero chargeability stays evidence). Per "
                f"member, the DOI admits {_listed(admitted)} cells, of which "
                f"{_listed(unknown['outside_electrode_span'])} lie outside that span, "
                f"{_listed(unknown['at_resistivity_bound'])} at a resistivity bound and "
                f"{_listed(unknown['at_chargeability_bound'])} at the chargeability ceiling"
            )
            if unbounded:
                notes.append(
                    f"IP {line_id}: {', '.join(unbounded)} record no inversion bounds, so no cell "
                    "of theirs is set aside for sitting at one"
                )
            # The section's cells are squares ``cell_m`` on a side.
            area = model.cell_m.to_numpy(float) ** 2
            ranks = [
                within_line_ranks(
                    model[f"chargeability_mv_v_{item['member_field_suffix']}"].to_numpy(float),
                    ok,
                    area,
                )
                for item, ok in zip(accepted_members, supports, strict=True)
            ]
            cells = np.flatnonzero(near)[inside]
            picked = nearest[inside]
            pieces: list[_BoundPiece] = []
            line_test = None
            if body_test:
                line_test = _ip_line_test(path, body_test, offsets)
                offset_index = np.abs(across[cells][:, None] - offsets[None, :]).argmin(axis=1)
                for item, ok, rank in zip(accepted_members, supports, ranks, strict=True):
                    value = model[f"chargeability_mv_v_{item['member_field_suffix']}"]
                    value = value.to_numpy(float)
                    seen = ok & np.isfinite(value)
                    open_ = ~ok[picked]
                    if active is not None:
                        open_ &= np.asarray(active, dtype=bool)[cells]
                    if not seen.any() or not open_.any():
                        pieces.append(_BoundPiece(np.zeros(0, int), 0.0, np.zeros(0), np.zeros(0)))
                        continue
                    order = np.argsort(rank[seen], kind="stable")
                    pieces.append(
                        _BoundPiece(
                            cells[open_],
                            float(np.median(value[seen])),
                            line_test["estimate"][offset_index[open_], picked[open_]],
                            line_test["information"][offset_index[open_], picked[open_]],
                            rank[seen][order],
                            value[seen][order],
                            across[cells][open_],
                        )
                    )
            information, posterior_record = _line_posterior(model, supports, posterior)
            corridors.append(
                _LineCells(
                    (line_id, path),
                    cells,
                    picked,
                    across[cells],
                    ranks,
                    supports,
                    pieces,
                    information,
                )
            )
            lines_used.append(
                {
                    "line_id": line_id,
                    "members": len(ranks),
                    "fit": fit,
                    "member_doi": member_doi,
                    "judged_by": sorted(judged_by),
                    "base_doi_basis": (meta.get("depth_of_investigation") or {}).get("basis"),
                    "electrode_span_m": [first, last],
                    "bound_relative_tolerance": BOUND_RELATIVE_TOLERANCE,
                    "members_without_recorded_bounds": unbounded,
                    "doi_admitted_section_cells_per_member": admitted,
                    "unknown_section_cells_per_member": unknown,
                    "supported_section_cells_per_member": [int(ok.sum()) for ok in supports],
                    "posterior": posterior_record,
                    **(
                        {
                            "body_test": {
                                **line_test["record"],
                                "bounded_grid_cells_per_member": [len(p.cells) for p in pieces],
                            }
                        }
                        if line_test is not None
                        else {}
                    ),
                }
            )
    return {
        "members": _line_options(corridors, grid.count),
        "lines": lines_used,
        "footprints": footprints,
    }


def magnetic_members(
    spec: dict[str, Any],
    grid: VoxelGrid,
    ground: np.ndarray,
    *,
    resolve: Callable[[Any], Path],
    active: np.ndarray | None = None,
    posterior: str = "information",
) -> dict[str, Any]:
    """Every accepted magnetic ensemble member resampled onto the grid with its support.

    A cell is supported where it lies inside the inversion's core, below ground, above the
    stated depth limit, inside the depth-of-investigation threshold and above the sensitivity
    floor. Every model is judged against its own DOI: members against the sensitivity DOI, a
    base model without members against the DOI its run judged it by. Runs from before the
    sensitivity DOI hold only the scalar reference-model DOI, which ``doi_from_replace`` lends
    to their vector models. ``spec`` is the specification's ``geophysics.magnetics`` block.

    With a ``body_test`` block every member also bounds the cells inside its model and above the
    depth limit that it cannot see (within ``active``, where given): a cube
    ``body_test.body_size_m`` on a side centred on each, magnetised along the inducing field for
    a scalar model and in any direction for a vector one, tested against the block's readings.

    With ``posterior`` ``information`` (the specification's ``geophysics.posterior``) a model
    holding its base fit's posterior ratio (the susceptibility's, or the MVI amplitude's) gives
    every member of it the information of each cell; each scope's record says whether it was
    read.
    """

    import glob

    import pyvista as pv

    from mining_pipeline.core.magnetics.bodies import scope_metadata
    from mining_pipeline.core.magnetics.model_quality import IN_CORE
    from mining_pipeline.core.magnetics.posterior import AMPLITUDE_RATIO, SUSCEPTIBILITY_RATIO
    from mining_pipeline.core.sensitivity_doi import recorded_core, sensitivity_floor

    posterior_reading({"posterior": posterior})
    ratio_fields = {"scalar": SUSCEPTIBILITY_RATIO, "mvi": AMPLITUDE_RATIO}
    centres = cell_centres(grid)
    depth = ground_of_cells(grid, ground) - centres[:, 2]
    merged: dict[tuple[str, str], tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
    weighed: set[tuple[str, str]] = set()
    body_test = spec.get("body_test")
    tested: dict[tuple[str, str], list[_BoundPiece]] = {}
    scopes = []
    for item in spec["models"]:
        for path in sorted(glob.glob(str(resolve(item["pattern"])))):
            mesh = pv.read(path)
            if item["quantity"] not in mesh.cell_data:
                continue
            index = np.asarray(mesh.find_containing_cell(centres)).reshape(-1)
            inside = index >= 0
            safe = np.maximum(index, 0)
            support = inside & (depth > 0) & (depth <= float(spec["maximum_depth_m"]))
            doi_mesh = mesh
            own_doi = {"doi_index", "sensitivity_doi_index"} & set(mesh.cell_data.keys())
            if item.get("doi_from_replace") and not own_doi:
                old, new = item["doi_from_replace"]
                doi_path = Path(path.replace(old, new))
                doi_mesh = pv.read(doi_path) if doi_path.is_file() else mesh
            doi_masks = {
                name: np.where(
                    inside,
                    np.asarray(doi_mesh.cell_data[name], dtype=float)[safe]
                    <= float(spec["doi_threshold"]),
                    False,
                )
                for name in ("doi_index", "sensitivity_doi_index")
                if name in doi_mesh.cell_data
            }
            # A model that marks its core is read inside it alone: the padding of its mesh is not
            # ground its readings cover.
            if IN_CORE in mesh.cell_data:
                in_core = np.asarray(mesh.cell_data[IN_CORE], dtype=float) > 0
                support &= np.where(inside, in_core[safe], False)
            sensitivity_field = item.get("sensitivity_field")
            if sensitivity_field and sensitivity_field in mesh.cell_data:
                sensitivity = np.asarray(mesh.cell_data[sensitivity_field], dtype=float)
                sizes = mesh.compute_cell_sizes(length=False, area=False, volume=True)
                # The floor is a share of the model's core by volume, as every other reader of
                # the model takes it, so the padding cannot move it.
                floor = sensitivity_floor(
                    sensitivity,
                    np.abs(np.asarray(sizes.cell_data["Volume"], dtype=float)),
                    float(spec["sensitivity_percentile"]),
                    recorded_core(mesh.cell_data, scope_metadata(Path(path).parent)),
                )
                support &= np.where(inside, sensitivity[safe] >= floor, False)
            # A block whose ensemble kept no member still has its base model: one reading, not
            # none.
            fields = sorted(
                name for name in mesh.cell_data if name.startswith(f"{item['quantity']}_member_")
            ) or [item["quantity"]]
            # The base model is judged against its own DOI (the reference pair where one was
            # usable). No member had a reference pair of its own, so members are judged against
            # the sensitivity DOI, which a linear inversion shares with every member.
            members = fields != [item["quantity"]]
            preference = (
                ("sensitivity_doi_index", "doi_index")
                if members
                else ("doi_index", "sensitivity_doi_index")
            )
            doi_field = next((name for name in preference if name in doi_masks), None)
            if doi_field is not None:
                support = support & doi_masks[doi_field]
            block_test = None
            if body_test:
                open_ = inside & (depth > 0) & (depth <= float(spec["maximum_depth_m"])) & ~support
                if active is not None:
                    open_ &= np.asarray(active, dtype=bool)
                open_cells = np.flatnonzero(open_)
                block_test = _magnetic_block_test(
                    path, item["kind"], body_test, centres, centres[:, 2] + depth, open_cells
                )
                for name in fields:
                    tested.setdefault((item["kind"], name), []).append(
                        _BoundPiece(
                            open_cells, 0.0, block_test["estimate"], block_test["information"]
                        )
                    )
            ratio_field = ratio_fields.get(item["kind"], "")
            information = None
            if posterior == "ignore":
                posterior_record = not_read(IGNORED)
            elif ratio_field in mesh.cell_data:
                ratio = np.where(
                    inside, np.asarray(mesh.cell_data[ratio_field], dtype=float)[safe], np.nan
                )
                information = cell_information(ratio)
                posterior_record = information_record(ratio_field, ratio, support)
            else:
                posterior_record = not_read(NO_FIELD.format(field=ratio_field))
            for name in fields:
                values = np.where(
                    inside, np.asarray(mesh.cell_data[name], dtype=float)[safe], np.nan
                )
                ok = support & np.isfinite(values)
                # One realisation uses member n of every block, so blocks are merged per member;
                # where blocks overlap, the first block listed keeps its cells.
                value, kept, weight = merged.setdefault(
                    (item["kind"], name),
                    (
                        np.full(grid.count, np.nan),
                        np.zeros(grid.count, dtype=bool),
                        np.ones(grid.count),
                    ),
                )
                fresh = ok & ~kept
                value[fresh] = values[fresh]
                if information is not None:
                    weight[fresh] = information[fresh]
                    weighed.add((item["kind"], name))
                kept |= fresh
            scopes.append(
                {
                    "path": path,
                    "kind": item["kind"],
                    "members": len(fields),
                    "supported_cells": int(support.sum()),
                    "doi_field": doi_field,
                    "doi_borrowed": doi_mesh is not mesh,
                    "posterior": posterior_record,
                    **({"body_test": block_test["record"]} if block_test is not None else {}),
                }
            )
    out: dict[str, list] = {"scalar": [], "mvi": []}
    for (kind, name), (value, kept, weight) in sorted(merged.items()):
        bound = None
        if body_test and kept.any():
            # The body's contrast is measured from the member's typical value where it can see.
            typical = float(np.median(value[kept]))
            bound = _pooled_bound(
                [
                    _BoundPiece(piece.cells, typical, piece.estimate, piece.information)
                    for piece in tested.get((kind, name), [])
                ],
                kept,
            )
        member_weight = weight if (kind, name) in weighed else None
        out[kind].append(GridMember(f"{kind}:{name}", value, kept, bound, weight=member_weight))
    return {"members": out, "scopes": scopes}
