"""How certain each body of a licence's 3-D view is: how many members of its model's sensitivity
ensemble draw it.

A magnetic or IP run that inverts its sensitivity ensemble keeps each accepted member whole
(``<field>_member_NN``: nine deterministic error-scale and regularisation-length scenarios, not a
posterior) and, where every member was accepted, their least and greatest value in each cell
(``<field>_ensemble_min`` and ``_max``). A cell is in every member's body where the least value
is at or above the body's level, and in some member's where the greatest is. So a shell's
certain core is its model's least member value contoured at the shell's level, and its widest
extent the greatest, each made by the steps that make the shell's own solid
(``scene_solids.doi_solids``): the same cells, masks, depth of investigation, smoothing and
surface pass. The members are judged against the base model's depth of investigation, as the
body inventory judges them, since a magnetic member's sensitivity index is the base model's.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np

__all__ = ["CERTAINTY_KINDS", "CERTAINTY_NOTE", "certainty_shells", "finish_certainty"]

#: The two shells drawn for each body, and the member value each is contoured from.
CERTAINTY_KINDS = (("core", "min"), ("widest", "max"))
#: How the view draws them (the owner's decision of 3 December 2026): a choice of the extent each
#: such shell is drawn to, one at a time and each solid in the shell's own colour, never nested
#: shells of which the outer ones are see-through.
CERTAINTY_NOTE = (
    "How certain each body is (under Geophysics): for a shell whose model holds its sensitivity "
    "ensemble, nine deterministic inversions with the readings' errors and the regularisation "
    "length scaled (not a posterior), the certain core is the ground every member puts at or "
    "above the shell's level and the widest extent the ground any member does, each contoured "
    "from the members' least and greatest value in each cell exactly as the shell's own solid is: "
    "the same cells and depth of investigation, a fixed level on the model as inverted and not "
    "smoothed, a percentile level on the model smoothed by one cell with the shell's surface "
    "pass. The reader chooses what every such shell is drawn as: the shell, its certain core or "
    "its widest extent, one at a time, each solid in the shell's colour; the page opens on the "
    "shell. Each shell's details give the share of its volume every member holds and the mean "
    "share of members agreeing, counted on the model's cells."
)
#: What a certainty shell takes of its shell: what contouring its solid reads, how the view
#: heads and qualifies it, and its colour's inputs. Its parts are not taken: it is no new body.
_COPIED = (
    "path",
    "authoritative_vtu",
    "quantity",
    "unit",
    "level",
    "level_kind",
    "level_tag",
    "percentile",
    "rank",
    "label",
    "contour_scale",
    "held_at_bound_field",
    "level_model",
    "smoothing_cells",
    "display_cell_m",
    "core_depth_m",
    "footprint_wkt",
    "drawn_within_wkt",
    "drawn_within_basis",
    "licence_wide",
    "sensitivity_floor",
    "category",
    "scope",
    "scope_area",
    "scope_method",
    "scope_lines",
    "run_id",
    "fit_status",
    "doi_state",
    "decision_use",
    "decision_basis",
)


def _agreement(
    mesh, shell: dict, model: Path, field: str, members: Sequence[str]
) -> dict[str, Any]:
    """How many members hold each of the model's cells that its shell's solid can wrap: a value
    at or above the shell's level in a cell inside the model's core and depth core, inside the
    depth of investigation the shell is judged by and the run's footprint (a licence-wide
    model's less the ground the view's area models cover, as its solid is drawn), at or above its
    sensitivity floor, not held at a bound. Volumes and shares are of the cells' own volumes."""

    from shapely import contains_xy, wkt

    from mining_pipeline.products.scene_models import (
        above_sensitivity_floor,
        doi_fields,
        recorded_doi_level,
    )

    quantity = str(shell.get("quantity") or "").casefold()
    level = float(shell["level"])
    data = mesh.cell_data
    values = np.asarray(data[field], float)
    keep = np.isfinite(values)
    if "in_core" in data:
        keep &= np.asarray(data["in_core"], float) > 0.5
    depth, core = data.get("depth_below_surface_m"), shell.get("core_depth_m")
    if depth is not None:
        depth = np.asarray(depth, float)
        keep &= np.isfinite(depth) & (depth >= 0) & (depth <= (core if core else np.inf))
    doi_level = recorded_doi_level(model, quantity)
    index = next((name for name in doi_fields(quantity) if name in data), None)
    if doi_level is not None and index is not None:
        found = np.asarray(data[index], float)
        keep &= np.isfinite(found) & (found <= doi_level)
    held = shell.get("held_at_bound_field")
    if held and held in data:
        keep &= np.asarray(data[held], float) <= 0.5
    seen = above_sensitivity_floor(shell, data)
    if seen is not None:
        keep &= seen
    centres = np.asarray(mesh.cell_centers().points, float)
    outline = shell.get("drawn_within_wkt") or shell.get("footprint_wkt")
    if outline:
        keep &= contains_xy(wkt.loads(outline), centres[:, 0], centres[:, 1])
    volume = np.abs(
        np.asarray(mesh.compute_cell_sizes(length=False, area=False, volume=True)["Volume"], float)
    )
    stack = np.stack([np.asarray(data[name], float) for name in members])
    agreeing = (stack >= level).sum(axis=0) / len(members)
    base = keep & (values >= level)
    body = float(volume[base].sum())
    return {
        "members": len(members),
        "level": level,
        "volume_m3": body,
        "core_volume_m3": float(volume[keep & (agreeing == 1.0)].sum()),
        "widest_volume_m3": float(volume[keep & (agreeing > 0)].sum()),
        "all_members_share": float(volume[base & (agreeing == 1.0)].sum()) / body if body else None,
        "mean_agreement": float((volume * agreeing)[base].sum()) / body if body else None,
        "basis": f"cells of {model.name} inside "
        + (f"{index} at most {doi_level:g}" if doi_level is not None and index else "the model")
        + ", each weighted by its volume",
    }


def certainty_shells(shells: Sequence[dict]) -> tuple[list[dict], list[str]]:
    """For each shell whose model holds its ensemble's least and greatest values and its members,
    the record of its body's agreement (``member_agreement``) and two shells for
    ``scene_solids.doi_solids`` to contour: its certain core from the least member value and
    its widest extent from the greatest (``certainty``, ``certainty_of`` its shell's
    ``node_id``, which this names where the shell has none). Also the inversions (``scope``)
    whose models hold no complete ensemble, so the view can say no certainty is drawn for them.
    """

    import pyvista as pv

    from mining_pipeline.products.scene_models import QUANTITY_FIELDS, shell_model

    candidates: list[dict] = []
    without: dict[str, None] = {}
    by_model: dict[Path, list[dict]] = {}
    for shell in shells:
        model = shell_model(shell)
        if model is not None and shell.get("level") is not None:
            by_model.setdefault(model, []).append(shell)
    for model, group in by_model.items():
        mesh = pv.read(model)
        for shell in group:
            quantity = str(shell.get("quantity") or "").casefold()
            field = shell.get("quantity_field") or QUANTITY_FIELDS.get(quantity)
            members = sorted(name for name in mesh.cell_data if name.startswith(f"{field}_member_"))
            reduced = {kind: f"{field}_ensemble_{reduce}" for kind, reduce in CERTAINTY_KINDS}
            if field is None or not members or not set(reduced.values()) <= set(mesh.cell_data):
                without.setdefault(str(shell.get("scope") or ""))
                continue
            candidates += _candidates(shell, mesh, model, field, members, reduced)
        del mesh
    return candidates, list(without)


def _candidates(shell: dict, mesh, model: Path, field: str, members, reduced) -> list[dict]:
    """A shell's agreement record, and its certain core and widest extent to be contoured."""

    shell.setdefault("node_id", f"body:{shell.get('scope') or ''}:{Path(shell['path']).stem}")
    shell["member_agreement"] = _agreement(mesh, shell, model, field, members)
    candidates = []
    for kind, values in reduced.items():
        candidates.append(
            {
                **{key: shell[key] for key in _COPIED if key in shell},
                "authoritative_vtu": {"path": str(model)},
                "quantity_field": values,
                "certainty": kind,
                "certainty_of": shell["node_id"],
                "node_id": f"{shell['node_id']}:certainty:{kind}",
                "stem": f"{Path(shell['path']).stem}_{kind}",
                "member_agreement": shell["member_agreement"],
            }
        )
    return candidates


def finish_certainty(candidates: Sequence[dict]) -> list[dict]:
    """The certainty shells ``scene_solids.doi_solids`` gave a solid that is not empty, each
    drawn as that solid (``surface``, made as ``drawn_surface`` says) and hidden when the page
    opens. The model field it was contoured from is dropped, since the scene checks a shell's
    field against its model's quantities."""

    from mining_pipeline.core.magnetics.bodies import body_label

    finished = []
    for candidate in candidates:
        solid = candidate.pop("doi_solid", None)
        if solid is None or not len(solid[1]):
            continue
        candidate.pop("quantity_field", None)
        which = "every" if candidate["certainty"] == "core" else "any"
        named = candidate.get("label") or body_label(candidate)
        candidate.update(
            label=f"{named} ({'certain core' if which == 'every' else 'widest extent'})",
            surface=solid,
            drawn_surface=candidate.pop("doi_solid_surface"),
            visible_default=False,
            leading=False,
            description=f"The ground {which} member of its sensitivity ensemble puts at or above "
            f"{candidate.get('level')} {candidate.get('unit') or ''} of "
            f"{candidate.get('quantity')} in inversion {candidate.get('scope') or ''}, inside the "
            "depth of investigation its shell is judged by.",
        )
        finished.append(candidate)
    return finished
