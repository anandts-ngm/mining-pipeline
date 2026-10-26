"""Accepted geophysical ensemble members resampled onto the common voxel grid.

Each member keeps where it may be trusted: a 2.5-D section only beside its own line, between
its first and last electrode, above its depth of investigation and where the member is not held
at a limit its inversion was given by choice; a magnetic model only inside its core, its depth-of-investigation
threshold and its sensitivity floor. Ground no member can see stays unsupported. Members never
ran a reference-model pair of their own, so where a run wrote sensitivity DOIs a member is
judged against its sensitivity DOI, unless the specification declares that IP members take
the base model's judged DOI instead (``geophysics.ip.member_doi``).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.interpretation.target_sources import GridMember
from mining_pipeline.core.interpretation.volume_stack import VoxelGrid
from mining_pipeline.core.ip.model_support import (
    BOUND_RELATIVE_TOLERANCE,
    ELECTRODE_SPAN_COLUMNS,
    at_bound,
    chargeability_electrode_span,
    member_bounds,
)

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


def within_line_ranks(values, supported):
    """Each value's rank among the supported values of its own line, in (0, 1]."""

    from scipy.stats import rankdata

    out = np.full(len(values), np.nan)
    ok = supported & np.isfinite(values)
    if ok.any():
        out[ok] = rankdata(values[ok]) / ok.sum()
    return out


#: Each bound rule, with the member field whose value it tests (also the name of the matching
#: :class:`~mining_pipeline.core.ip.model_support.MemberBounds` entry).
_BOUND_RULES = (
    ("at_resistivity_bound", "resistivity_ohm_m"),
    ("at_chargeability_bound", "chargeability_mv_v"),
)


def _listed(counts: list[int]) -> str:
    return "/".join(str(count) for count in counts)


def ip_section_members(
    spec: dict[str, Any],
    grid: VoxelGrid,
    ground: np.ndarray,
    *,
    resolve: Callable[[Any], Path],
    notes: list[str],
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
    replaced by its rank within the line and member among the cells left: lines whose
    instruments state no chargeability unit, or whose levels differ, are then compared on where
    a cell stands in its own line, not on absolute numbers. ``spec`` is the specification's
    ``geophysics.ip`` block; its ``member_doi`` (:data:`MEMBER_DOI_CHOICES`) says which depth of
    investigation judges the members.
    """

    import glob

    from scipy.spatial import KDTree
    from shapely import distance as shapely_distance
    from shapely import points as shapely_points
    from shapely.geometry import LineString

    centres = cell_centres(grid)
    below = (centres[:, 2] < ground_of_cells(grid, ground)).ravel()
    lateral_limit = float(spec["lateral_support_m"])
    doi_limit = float(spec["doi_threshold"])
    member_doi = str(spec.get("member_doi", "member_sensitivity"))
    if member_doi not in MEMBER_DOI_CHOICES:
        raise ValueError(f"geophysics.ip.member_doi must be one of {MEMBER_DOI_CHOICES}")
    per_line: list[tuple[np.ndarray, np.ndarray, list[np.ndarray], list[np.ndarray]]] = []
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
            accepted_members = [
                item
                for item in meta.get("sensitivity_ensemble", {}).get("members", [])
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
            near = shapely_distance(line, shapely_points(centres[:, 0], centres[:, 1])) <= (
                lateral_limit
            )
            near &= below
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
            ranks = [
                within_line_ranks(
                    model[f"chargeability_mv_v_{item['member_field_suffix']}"].to_numpy(float),
                    ok,
                )
                for item, ok in zip(accepted_members, supports, strict=True)
            ]
            cells = np.flatnonzero(near)[inside]
            picked = nearest[inside]
            per_line.append((cells, picked, ranks, supports))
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
                }
            )
    # Lines are independent inversions, so an option pairs one accepted member of every line;
    # a line with fewer accepted members cycles through them rather than dropping out.
    options = max((len(ranks) for _, _, ranks, _ in per_line), default=0)
    grid_members = []
    for number in range(options):
        value = np.full(grid.count, np.nan)
        support = np.zeros(grid.count, dtype=bool)
        for cells, picked, ranks, supports in per_line:
            chosen = ranks[number % len(ranks)]
            value[cells] = chosen[picked]
            support[cells] = supports[number % len(supports)][picked] & np.isfinite(chosen[picked])
        grid_members.append(GridMember(f"ip-option-{number + 1:02d}", value, support))
    return {"members": grid_members, "lines": lines_used, "footprints": footprints}


def magnetic_members(
    spec: dict[str, Any],
    grid: VoxelGrid,
    ground: np.ndarray,
    *,
    resolve: Callable[[Any], Path],
) -> dict[str, Any]:
    """Every accepted magnetic ensemble member resampled onto the grid with its support.

    A cell is supported where it lies inside the inversion's core, below ground, above the
    stated depth limit, inside the depth-of-investigation threshold and above the sensitivity
    floor. Every model is judged against its own DOI: members against the sensitivity DOI, a
    base model without members against the DOI its run judged it by. Runs from before the
    sensitivity DOI hold only the scalar reference-model DOI, which ``doi_from_replace`` lends
    to their vector models. ``spec`` is the specification's ``geophysics.magnetics`` block.
    """

    import glob

    import pyvista as pv

    centres = cell_centres(grid)
    depth = ground_of_cells(grid, ground) - centres[:, 2]
    merged: dict[tuple[str, str], tuple[np.ndarray, np.ndarray]] = {}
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
            sensitivity_field = item.get("sensitivity_field")
            if sensitivity_field and sensitivity_field in mesh.cell_data:
                sensitivity = np.asarray(mesh.cell_data[sensitivity_field], dtype=float)
                floor = np.nanpercentile(sensitivity, float(spec["sensitivity_percentile"]))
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
            for name in fields:
                values = np.where(
                    inside, np.asarray(mesh.cell_data[name], dtype=float)[safe], np.nan
                )
                ok = support & np.isfinite(values)
                # One realisation uses member n of every block, so blocks are merged per member;
                # where blocks overlap, the first block listed keeps its cells.
                value, kept = merged.setdefault(
                    (item["kind"], name),
                    (np.full(grid.count, np.nan), np.zeros(grid.count, dtype=bool)),
                )
                fresh = ok & ~kept
                value[fresh] = values[fresh]
                kept |= fresh
            scopes.append(
                {
                    "path": path,
                    "kind": item["kind"],
                    "members": len(fields),
                    "supported_cells": int(support.sum()),
                    "doi_field": doi_field,
                    "doi_borrowed": doi_mesh is not mesh,
                }
            )
    out: dict[str, list] = {"scalar": [], "mvi": []}
    for (kind, name), (value, kept) in sorted(merged.items()):
        out[kind].append(GridMember(f"{kind}:{name}", value, kept))
    return {"members": out, "scopes": scopes}
