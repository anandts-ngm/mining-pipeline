"""The IP source's members on the drill calculation's voxel grid: every accepted 2.5-D section
member beside its own line (:func:`ip_section_members`) and, where the specification lists joint
3-D models, theirs (``ip_volume_members``), as options of the one source (:func:`ip_members`).

Each is read under the rules every member reader shares
(:mod:`~mining_pipeline.core.interpretation.geophysical_members`): left out where its run records
it diagnostic only, judged by the depth of investigation the specification names, ranked within
its own line, held to its physical floor where the specification asks, and bounded by a body test
where it cannot see.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.interpretation.body_test_cache import BodyTestCache
from mining_pipeline.core.interpretation.body_tests import ip_line_test
from mining_pipeline.core.interpretation.geophysical_members import (
    ChargeableLeast,
    _admissions,
    _bounded_counts,
    _BoundPiece,
    _doi_fields,
    _held,
    _line_options,
    _line_posterior,
    _LineCells,
    _listed,
    _member_doi,
    _section_least,
    _states,
    ip_evidence,
    within_line_ranks,
)
from mining_pipeline.core.interpretation.ip_volume_members import ip_volume_members
from mining_pipeline.core.interpretation.posterior_weight import posterior_reading
from mining_pipeline.core.interpretation.section_cells import (
    RULES,
    read_electrode_span,
    set_aside,
)
from mining_pipeline.core.interpretation.target_model import cell_centres, ground_of_cells
from mining_pipeline.core.interpretation.volume_stack import VoxelGrid
from mining_pipeline.core.ip.model_support import (
    BOUND_RELATIVE_TOLERANCE,
    FIT_TARGET_REACHED,
    member_bounds,
)

__all__ = ["ip_members", "ip_section_members", "reading_shares"]


def ip_section_members(
    spec: dict[str, Any] | None,
    grid: VoxelGrid,
    ground: np.ndarray,
    *,
    resolve: Callable[[Any], Path],
    notes: list[str],
    active: np.ndarray | None = None,
    posterior: str = "information",
    cache: BodyTestCache | None = None,
    floored: bool = False,
    negatives: str = "value",
    posterior_unknown: str = "doi_only",
) -> dict[str, Any]:
    """Every accepted 2.5-D section member, lifted onto the grid beside its own line only.

    A section its run records as diagnostic only (``model_support.decision_use``) is not decision
    evidence: it is left out, noted, and listed under ``left_out`` with its run's reason, unless
    the specification admits it with a basis (``admit_diagnostic``, by line id), which its line's
    record then carries. A record without a complete decision state counts as diagnostic only.

    A section says nothing about ground away from its line, so cells farther than the declared
    lateral distance stay unsupported. Along the line, a section cell supports or opposes only
    between the first and last electrode of the readings its chargeability fit used, and a
    member's cell its inversion held at a resistivity bound or the chargeability ceiling is
    unknown in that member (:mod:`~mining_pipeline.core.interpretation.section_cells`, the rules
    every reader of section cells applies). Chargeability is
    replaced by its rank within the line and member among the cells left, by section area
    (``geophysical_members.within_line_ranks``): lines whose instruments state no chargeability
    unit, or whose levels differ, are then compared on where a cell stands in its own line, not
    on absolute numbers. Where the corridors of two lines overlap, a cell is read from the
    nearest line that sees it (``geophysical_members._line_options``). ``spec`` is the
    specification's ``geophysics.ip`` block, ``None`` for an area no IP line crosses, which
    declares none and has no member; its ``member_doi``
    (``geophysical_members.MEMBER_DOI_CHOICES``) says which depth of investigation judges the
    members.

    With a ``body_test`` block every member also bounds the cells beside its line it cannot see
    (within ``active``, where given): a cube ``body_test.body_size_m`` on a side under each
    section cell, at the cell's distance across the line, tested against the line's readings.
    With ``negatives`` ``detection`` (``detection_capability.NEGATIVE_SUPPORT``) the cells it reads are
    tested too, as its ``detection``.

    With ``posterior`` ``information`` (the specification's ``geophysics.posterior``) a section
    whose run estimated the base fit's posterior gives every member the information of each
    cell, and with ``verified_information`` only where its estimate's check verified it
    (``geophysical_members._line_posterior``); each line's record says whether it was read.

    ``cache`` is the drill calculation's :class:`BodyTestCache`, which keeps the body tests for
    its sensitivity variants; without one they are computed for this reading alone.
    """

    import glob

    from scipy.spatial import KDTree
    from shapely import distance as shapely_distance
    from shapely import points as shapely_points
    from shapely.geometry import LineString

    posterior_reading({"posterior": posterior})
    if spec is None:
        return {"members": [], "lines": [], "footprints": [], "left_out": []}
    cache = BodyTestCache() if cache is None else cache
    centres = cell_centres(grid)
    below = (centres[:, 2] < ground_of_cells(grid, ground)).ravel()
    lateral_limit = float(spec["lateral_support_m"])
    doi_limit = float(spec["doi_threshold"])
    member_doi = _member_doi(spec)
    admissions = _admissions(spec.get("admit_diagnostic"))
    body_test = spec.get("body_test")
    # Cubes are tested at every half body size across the line, out to the lateral limit.
    step = float(body_test["body_size_m"]) / 2.0 if body_test else 0.0
    offsets = np.arange(0.0, lateral_limit + step / 2.0, step) if body_test else np.zeros(0)
    corridors: list[_LineCells] = []
    lines_used: list[dict[str, Any]] = []
    left_out: list[dict[str, Any]] = []
    footprints = []
    for pattern in spec["section_models"]:
        for path in sorted(glob.glob(str(resolve(pattern)))):
            model = pd.read_parquet(path)
            line_id = str(model.line_id.iloc[0])
            meta = json.loads(
                Path(path.replace("_Model_v01.parquet", "_Metadata_v01.json")).read_text("utf-8")
            )
            if not meta.get("sensitivity_ensemble"):
                raise ValueError(
                    f"IP {line_id} ({Path(path).name}): its run made no sensitivity ensemble, and "
                    "a drill calculation reads only a section's accepted ensemble members; "
                    "invert the line again with sensitivity_ensemble on"
                )
            evidence = ip_evidence(meta, path, admissions, line_id=line_id)
            notes.extend(evidence.notes)
            if evidence.reason is not None:
                left_out.append(evidence.left_out)
                continue
            state, fit, accepted_members = evidence.state, evidence.fit, evidence.members
            # A line whose base model missed its target is diagnostic only, so it is read only
            # where the specification admits it: its members, fitted under a larger error scale,
            # say the assumed error was too small, not that the line carries no information.
            # Only accepted members are used.
            if any(status != FIT_TARGET_REACHED for status in fit.values()):
                notes.append(
                    f"IP {line_id}: base fit {fit}; {len(accepted_members)} accepted members used"
                )
            first, last = span = read_electrode_span(path)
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

            supports, judged_by, unbounded, admitted = [], set(), [], []
            unknown: dict[str, list[int]] = {rule: [] for rule in RULES}
            for item in accepted_members:
                suffix = item["member_field_suffix"]
                columns, label = _doi_fields(member_doi, suffix, model)
                judged_by.add(label)
                judged = section_ok(*columns)
                aside = set_aside(model, span, member_bounds(item), suffix)
                if not aside.bounded:
                    unbounded.append(suffix)
                # Each count is of cells the DOI admits; a cell outside the span and at a bound
                # is counted under both.
                admitted.append(int(judged.sum()))
                for rule, count in aside.counts(judged).items():
                    unknown[rule].append(count)
                supports.append(judged & ~aside.cells)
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
            charges = [
                model[f"chargeability_mv_v_{item['member_field_suffix']}"].to_numpy(float)
                for item in accepted_members
            ]
            ranks = [
                within_line_ranks(charge, ok, area)
                for charge, ok in zip(charges, supports, strict=True)
            ]
            chargeable = ChargeableLeast.of(meta)
            leasts = [
                _section_least(charge, ok, area, chargeable)
                for charge, ok in zip(charges, supports, strict=True)
            ]
            cells = np.flatnonzero(near)[inside]
            picked = nearest[inside]
            pieces: list[tuple[_BoundPiece, ...]] = []
            line_test = None
            if body_test:
                line_test = ip_line_test(path, body_test, offsets, cache)
                offset_index = np.abs(across[cells][:, None] - offsets[None, :]).argmin(axis=1)
                for value, ok, rank, least in zip(charges, supports, ranks, leasts, strict=True):
                    seen = ok & np.isfinite(value)
                    # Held to its floor, a cell it sees that may not be a target (under the
                    # floor, or above it without standing out) is bounded as one it cannot
                    # see: its value says it is no target, and only the readings say whether
                    # one is ruled out there.
                    open_ = (
                        np.ones(len(picked), dtype=bool)
                        if negatives == "detection"
                        else ~(least["positive"] if floored else ok)[picked]
                    )
                    if active is not None:
                        open_ &= np.asarray(active, dtype=bool)[cells]
                    if not seen.any() or not open_.any():
                        pieces.append(())
                        continue
                    order = np.argsort(rank[seen], kind="stable")
                    pieces.append(
                        (
                            _BoundPiece(
                                cells[open_],
                                float(np.median(value[seen])),
                                line_test["estimate"][offset_index[open_], picked[open_]],
                                line_test["information"][offset_index[open_], picked[open_]],
                                rank[seen][order],
                                value[seen][order],
                                across[cells][open_],
                                least["least"] if floored else -np.inf,
                            ),
                        )
                    )
            information, posterior_record = _line_posterior(
                model, supports, posterior, meta, unknown=posterior_unknown
            )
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
                    *_held(leasts, len(model), floored),
                )
            )
            lines_used.append(
                {
                    "line_id": line_id,
                    "members": len(ranks),
                    "fit": fit,
                    **state,
                    "member_doi": member_doi,
                    "judged_by": sorted(judged_by),
                    "base_doi_basis": (meta.get("depth_of_investigation") or {}).get("basis"),
                    "electrode_span_m": [first, last],
                    "bound_relative_tolerance": BOUND_RELATIVE_TOLERANCE,
                    "members_without_recorded_bounds": unbounded,
                    "doi_admitted_section_cells_per_member": admitted,
                    "unknown_section_cells_per_member": unknown,
                    "supported_section_cells_per_member": [int(ok.sum()) for ok in supports],
                    "physical_floor_applied": floored,
                    **chargeable.record(),
                    "background_mv_v_per_member": [least["background"] for least in leasts],
                    "least_target_mv_v_per_member": [least["least"] for least in leasts],
                    "section_cell_states_per_member": [
                        _states(ok, least["positive"], least["below"])
                        for ok, least in zip(supports, leasts, strict=True)
                    ],
                    "posterior": posterior_record,
                    **(
                        {
                            "body_test": {
                                **line_test["record"],
                                "bounded_grid_cells_per_member": _bounded_counts(pieces),
                            }
                        }
                        if line_test is not None
                        else {}
                    ),
                }
            )
    return {
        "members": _line_options(corridors, grid.count, negatives=negatives),
        "lines": lines_used,
        "footprints": footprints,
        "left_out": left_out,
    }


def reading_shares(counts: list[int]) -> list[float] | None:
    """Each option's share of the IP source's prior where the source holds options of both
    inversions of the readings (``counts``: the sections' options, then the joint models');
    ``None`` where it holds options of one, which all weigh the same.

    Judgement: the 2.5-D sections and the joint 3-D models invert the same readings under two
    models of the ground, one taking it to continue unchanged across each line and the other
    not, and neither is preferred, so each inversion takes half the source's prior and its
    options share that half equally. Counted per option instead, as the magnetic source counts
    its scalar and vector members, an inversion's share would be set by how many sensitivity
    scenarios its run made: a joint model of two chargeability fits can make none, and would
    weigh one part in ten beside nine section members.
    """

    filled = [count for count in counts if count]
    if len(filled) < 2:
        return None
    return [1.0 / (len(filled) * count) for count in counts for _ in range(count)]


def _note_unused_admissions(
    spec: dict[str, Any] | None, read: list[dict[str, Any]], notes: list[str]
) -> None:
    """Note each ``admit_diagnostic`` entry that admitted none of the ``read`` sections and joint
    models: a name no model bears, or one whose run records it eligible, admits nothing."""

    used = {
        str(record.get("line_id") or record.get("volume_id"))
        for record in read
        if "admitted_diagnostic" in record
    }
    unused = sorted(set(_admissions((spec or {}).get("admit_diagnostic"))) - used)
    if unused:
        notes.append(
            f"IP: geophysics.ip.admit_diagnostic names {', '.join(unused)}, which no section or "
            "joint model read here that its run records as diagnostic only bears; it admits "
            "nothing"
        )


def ip_members(
    spec: dict[str, Any] | None,
    grid: VoxelGrid,
    ground: np.ndarray,
    *,
    resolve: Callable[[Any], Path],
    notes: list[str],
    active: np.ndarray | None = None,
    posterior: str = "information",
    cache: BodyTestCache | None = None,
    floored: bool = False,
    negatives: str = "value",
    posterior_unknown: str = "doi_only",
) -> dict[str, Any]:
    """The IP source's members: the sections' options (:func:`ip_section_members`) and, where
    the specification lists joint 3-D models, theirs (``ip_volume_members.ip_volume_members``,
    recorded under ``volumes``).

    Both invert the same readings, so they are options of the one source, never two sources
    that Dempster's rule would let corroborate each other: each realisation draws one option of
    one inversion, and how often the realisations hold a cell as target (its persistence) says
    how far the inversions agree there. ``member_weights`` gives each option's share of the
    source's prior (:func:`reading_shares`). A specification without ``volume_models`` reads
    exactly the sections, as before. An entry of ``admit_diagnostic`` that admits no section or
    joint model read here is noted, since it admits nothing. ``cache`` (the drill calculation's
    :class:`BodyTestCache`) keeps both readings' body tests for its sensitivity variants.
    ``floored`` (``geophysical_members.physical_floor_reading``) holds both to their physical
    floors.
    """

    cache = BodyTestCache() if cache is None else cache
    sections = ip_section_members(
        spec,
        grid,
        ground,
        resolve=resolve,
        notes=notes,
        active=active,
        posterior=posterior,
        cache=cache,
        floored=floored,
        negatives=negatives,
        posterior_unknown=posterior_unknown,
    )
    if spec is None or "volume_models" not in spec:
        _note_unused_admissions(spec, [*sections["lines"], *sections["left_out"]], notes)
        return sections
    volumes = ip_volume_members(
        spec,
        grid,
        ground,
        resolve=resolve,
        notes=notes,
        active=active,
        posterior=posterior,
        cache=cache,
        floored=floored,
        negatives=negatives,
        posterior_unknown=posterior_unknown,
    )
    found = {
        **sections,
        "members": sections["members"] + volumes["members"],
        "volumes": volumes["volumes"],
        "left_out": sections["left_out"] + volumes["left_out"],
    }
    _note_unused_admissions(
        spec, [*sections["lines"], *volumes["volumes"], *found["left_out"]], notes
    )
    counts = [len(sections["members"]), len(volumes["members"])]
    shares = reading_shares(counts)
    if shares is not None:
        found["member_weights"] = shares
        notes.append(
            f"IP: the 2.5-D sections' {counts[0]} options and the joint 3-D models' {counts[1]} "
            "are options of one source, since both invert the same readings; each inversion "
            "takes half the source's prior, shared equally among its options"
        )
    return found
