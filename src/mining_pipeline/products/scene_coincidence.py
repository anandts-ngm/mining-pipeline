"""The ground a magnetic body and a chargeable body both hold, drawn in a licence's 3-D view as
solids of their own (``core.interpretation.body_coincidence`` counts the cells).

The view reads each magnetic run's susceptibility models and each joint 3-D IP run's chargeability
fits as the body inventory reads them, intersects the bodies on the inventory's lattice and
contours each coincidence as a shell at a fixed level is contoured: on its cells as the models
hold them, on samples ``isosurfaces.CONTOUR_REFINE`` times finer interpolated linearly between the
cell centres, neither the field nor the surface smoothed.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

__all__ = [
    "COINCIDENCE_METHOD",
    "COINCIDENCE_NOTE",
    "COINCIDENCE_TAGS",
    "cell_surface",
    "coincidence_layers",
]

#: The magnetic models whose bodies are compared with the chargeable ones: the susceptibility,
#: which the drill calculation reads (``package_models.sample_magnetics``) and the view opens
#: on. Judgement: the magnetisation amplitude's bodies lie over mostly the same ground and would
#: draw each coincidence twice; where remanence matters its own shells are drawn beside them.
COINCIDENCE_TAGS = ("SCALAR",)
#: How the layer tree heads the coincidence volumes of an area.
COINCIDENCE_METHOD = "magnetic and chargeable coincidence"
COINCIDENCE_NOTE = (
    "Magnetic and chargeable coincidence volumes (sky blue) are the 25 m cells of the body "
    "inventory's lattice that a magnetic body and a chargeable body both hold. A magnetic body is "
    "the body inventory's: the susceptibility model inside its judged depth of investigation, its "
    "sensitivity above the model's 25th percentile, cut at the 90th percentile of that ground or "
    "at the model's floor (the lowest fixed level its run was given, 0.01 SI) where that is "
    "higher, the level the drill calculation reads. A chargeable body is the joint 3-D IP model's "
    "chargeability at or above the chargeable threshold its run recorded, inside the same kind of "
    "ground. Pieces of fewer than 8 cells are left out. Each is contoured as a shell at a fixed "
    "level is: on its cells, on a grid twice as fine interpolated linearly between their centres, "
    "where the first of the two models falls below its level, neither the model nor the surface "
    "smoothed. They open shown and are drawn solid whatever the shell opacity, so lowering Shell "
    "opacity, under Display, shows them inside the shells."
)


def _support(*supports) -> dict[str, str]:
    """One qualification for a coincidence: eligible only where both models are."""

    from mining_pipeline.core.model_support import DECISION_ELIGIBLE, DIAGNOSTIC_ONLY

    eligible = all(item.eligible for item in supports)
    return {
        "fit_status": "; ".join(item.fit_status for item in supports),
        "doi_state": "; ".join(item.doi_state for item in supports),
        "decision_use": DECISION_ELIGIBLE if eligible else DIAGNOSTIC_ONLY,
        "decision_basis": " ".join(item.decision_basis for item in supports),
    }


def _magnetic(runs: Sequence[tuple[str, Path]], notes: list[str]) -> list:
    """Each magnetic run's susceptibility models (``COINCIDENCE_TAGS``) painted as the body
    inventory paints them, with its bodies."""

    from mining_pipeline.core.interpretation import body_inventory as inventory
    from mining_pipeline.core.interpretation.body_coincidence import PaintedModel
    from mining_pipeline.core.interpretation.target_table import block_models

    found = []
    for run_id, run in runs:
        try:
            scopes = block_models(Path(run))
        except (OSError, ValueError, KeyError) as error:
            notes.append(f"{run_id}: its magnetic models could not be read ({error}).")
            continue
        for scope, paths, metadata in scopes:
            try:
                for model in inventory.magnetic_models(scope, paths, metadata):
                    if model.tag in COINCIDENCE_TAGS:
                        result = inventory.volume_inventory(model, variants=False)
                        found.append(PaintedModel(f"{run_id}: {scope}", model, result))
            except (ValueError, KeyError) as error:
                notes.append(f"{run_id}: {scope} was not compared ({error}).")
    return found


def _chargeable(runs: Sequence[tuple[str, Path]], notes: list[str]) -> list:
    """Each joint 3-D IP run's chargeability fits painted as the body inventory paints them,
    each with the chargeable threshold its run recorded and its chargeable bodies at it."""

    from mining_pipeline.core.interpretation import body_inventory as inventory
    from mining_pipeline.core.interpretation.body_coincidence import (
        PaintedModel,
        chargeable_bodies,
    )
    from mining_pipeline.core.ip.contracts import IP3D_SCOPE, chargeability_views

    found = []
    for run_id, run in runs:
        scope = Path(run) / "inversion" / IP3D_SCOPE
        record = scope / f"{IP3D_SCOPE}_Inversion_Metadata_v01.json"
        model_path = scope / f"{IP3D_SCOPE}_Chargeability_Model_v01.vtu"
        if not (record.is_file() and model_path.is_file()):
            notes.append(f"{run_id}: its joint 3-D model or its record is not at hand.")
            continue
        metadata = json.loads(record.read_text(encoding="utf-8"))
        models = inventory.ip_volume_models(model_path, metadata)
        if not models:
            notes.append(f"{run_id}: its model holds no chargeability with depths below ground.")
        for model, view in zip(models, chargeability_views(metadata), strict=True):
            threshold = view.get("chargeable_threshold_mv_v")
            if threshold is None:
                notes.append(f"{run_id}: {model.scope} records no chargeable threshold.")
                continue
            try:
                result = inventory.volume_inventory(model, variants=False)
                painted = PaintedModel(f"{run_id}: {model.scope}", model, result)
                found.append(
                    (painted, float(threshold), chargeable_bodies(painted, float(threshold)))
                )
            except ValueError as error:
                notes.append(f"{run_id}: {model.scope} was not compared ({error}).")
    return found


def _plan_overlap(left, right) -> bool:
    """Whether two painted models' lattices cover common ground in plan."""

    boxes = []
    for painted in (left, right):
        lattice = painted.result.lattice
        nz, ny, nx = lattice.shape
        x, y = lattice.origin[0], lattice.origin[1]
        boxes.append((x, y, x + nx * lattice.cell, y + ny * lattice.cell))
    (a, b) = boxes
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _nearest_gap(magnetic, chargeable) -> float | None:
    """The least distance between the faces of a magnetic and a chargeable body's cells, taken
    over each magnetic cell and the chargeable cell whose centre lies nearest it: zero where
    cells of the two touch at a face, an edge or a corner without either holding the other's.
    The chargeable cells are counted on the magnetic model's lattice, as their coincidences are
    (``body_coincidence.reframed``)."""

    from scipy.spatial import KDTree

    from mining_pipeline.core.interpretation.body_coincidence import reframed

    if not magnetic or not chargeable:
        return None
    cell = magnetic[0].painted.cell
    anchor = magnetic[0].painted.anchor
    charged = np.vstack([reframed(body, anchor) for body in chargeable])
    own = np.vstack([body.index for body in magnetic])
    _, nearest = KDTree(charged).query(own, k=1)
    apart = np.maximum(np.abs(own - charged[nearest]) - 1, 0) * cell
    return float(np.linalg.norm(apart, axis=1).min())


def cell_surface(grid: np.ndarray, origin, cell: float):
    """The surface at 1 of a field of whole lattice cells (``body_coincidence``'s ``field``), on
    samples ``isosurfaces.contour_refine`` times finer interpolated linearly between the cell
    centres, as a shell is contoured, so it closes at the face of the last cell it wraps, neither
    the field nor the surface smoothed, or ``None`` where nothing reaches 1; with how many times
    finer it was contoured."""

    from mining_pipeline.core.magnetics import isosurfaces

    refine = isosurfaces.contour_refine(grid)
    fine, fine_origin, fine_cell = isosurfaces.contour_samples(grid, origin, cell, refine)
    return isosurfaces.extract_isosurface(fine, fine_origin, fine_cell, 1.0, smooth=False), refine


def cell_record(centres, cell: float) -> dict[str, Any]:
    """A body's cells as the 3-D view draws it on their faces (its Display > Bodies switch,
    ``SceneLook.cellBody``): the lower corner of the box of whole cells round them, the cell, the
    cells along x, y and z, and which of them the body holds, one bit each in x fastest, then y,
    then z (``numpy.packbits`` little-endian), in base64. ``centres`` are the cells' centres."""

    import base64

    centres = np.asarray(centres, dtype=float).reshape(-1, 3)
    low = centres.min(axis=0) - cell / 2
    index = np.rint((centres - low) / cell - 0.5).astype(np.int64)
    shape = index.max(axis=0) + 1
    held = np.zeros((int(shape[2]), int(shape[1]), int(shape[0])), dtype=bool)
    held[index[:, 2], index[:, 1], index[:, 0]] = True
    packed = np.packbits(held.ravel(), bitorder="little")
    return {
        "origin": [float(v) for v in low],
        "cell": float(cell),
        "shape": [int(v) for v in shape],
        "held": base64.b64encode(packed.tobytes()).decode("ascii"),
    }


def _body(body, heading: Mapping[str, Any], unit: str) -> dict[str, Any]:
    return {
        "id": body.body_id,
        "model": body.painted.label,
        "heading": heading,
        "level": body.level,
        "unit": unit,
        "level_basis": body.level_basis,
        "cells": body.cells,
        "volume_m3": body.cells * body.painted.cell**3,
    }


def coincidence_layers(
    magnetics_runs: Sequence[tuple[str, Path]],
    ip_volume_runs: Sequence[tuple[str, Path]],
    terrain: Callable,
    headings: Mapping[str, Mapping[str, Any]],
    cells: list[tuple[dict, np.ndarray]] | None = None,
) -> tuple[list[dict], dict[str, Any]]:
    """The coincidence volumes of the view's magnetic and joint 3-D IP runs (each given as its
    run id and its scientific folder) as shells the scene writer draws, and what the view records
    of them: the models compared, with their levels, how many bodies each drew, how many
    coincidences they make and how far apart their nearest bodies lie, and each volume's facts.
    ``headings`` name each inversion as the view heads it (``scope_area``, ``scope_method``),
    keyed by the view's scope (``<run id>: <scope>``); a volume is listed under its chargeable
    model's area, else its magnetic model's. Each volume drawn is characterised as a geophysical
    anomaly body (``body_characteristics.of_cells``, with its depth to base by
    ``body_dimensions.of_cells``), and added with its cells to ``cells`` where given, which the
    view reads every model in."""

    from mining_pipeline.core.interpretation.body_characteristics import ANOMALY_BODY
    from mining_pipeline.core.interpretation.body_characteristics import of_cells as characterise
    from mining_pipeline.core.interpretation.body_coincidence import (
        coincidences,
        inventory_bodies,
    )
    from mining_pipeline.core.interpretation.body_dimensions import of_cells as measure
    from mining_pipeline.products.scene_compose import surface_smoothing

    notes: list[str] = []
    magnetic = _magnetic(magnetics_runs, notes) if ip_volume_runs else []
    chargeable = _chargeable(ip_volume_runs, notes) if magnetic else []
    records: list[dict] = []
    compared: list[dict] = []
    volumes: list[dict] = []
    for left in magnetic:
        own_magnetic = inventory_bodies(left)
        for right, threshold, own_chargeable in chargeable:
            if not _plan_overlap(left, right):
                continue
            found = coincidences(own_magnetic, own_chargeable)
            compared.append(
                {
                    "magnetic": left.label,
                    "chargeable": right.label,
                    "magnetic_level": left.result.level,
                    "magnetic_level_set_by": left.result.facts.get("level_set_by"),
                    "chargeable_threshold_mv_v": threshold,
                    "magnetic_bodies": len(own_magnetic),
                    "chargeable_bodies": len(own_chargeable),
                    "coincidences": len(found),
                    "nearest_gap_m": _nearest_gap(own_magnetic, own_chargeable),
                }
            )
            magnetic_heading = dict(headings.get(left.label) or {})
            chargeable_heading = dict(headings.get(right.label) or {})
            area = chargeable_heading.get("scope_area") or magnetic_heading.get("scope_area")
            for item in found:
                facts = {
                    **item.facts(terrain),
                    "magnetic_body": _body(item.magnetic, magnetic_heading, left.model.unit),
                    "chargeable_body": _body(item.chargeable, chargeable_heading, "mV/V"),
                }
                volumes.append(facts)
                grid, origin, cell = item.field()
                surface, refine = cell_surface(grid, origin, cell)
                facts["drawn"] = surface is not None
                if surface is None:
                    continue
                centres = item.centres
                facts["depth_to_base_m"] = measure(centres, cell, terrain_of=terrain).record()[
                    "depth_to_base_m"
                ]
                facts["characteristics"] = {
                    "kind": ANOMALY_BODY,
                    **characterise(centres, cell),
                    "inside_doi_share": facts["inside_both_doi_share"],
                    "doi_basis": "both",
                }
                if cells is not None:
                    cells.append((facts["characteristics"], centres))
                name = f"{item.magnetic.body_id} × {item.chargeable.body_id}"
                records.append(
                    {
                        "surface": (
                            np.asarray(surface.points, float),
                            surface.faces.reshape(-1, 4)[:, 1:],
                        ),
                        "node_id": f"coincidence:{left.label}:{item.magnetic.body_id}:"
                        f"{right.label}:{item.chargeable.body_id}",
                        "stem": f"{item.magnetic.body_id}_x_{item.chargeable.body_id}",
                        "label": name,
                        "quantity": "coincidence",
                        "unit": "",
                        "level_kind": "absolute",
                        "level_tag": "coincidence",
                        # Where a magnetic and a chargeable body overlap is the view's sharpest
                        # pointer to a target, so it opens shown (owner, 27 November 2026).
                        "visible_default": True,
                        "leading": True,
                        "scope": f"Coincidence: {area or ''}",
                        **({"scope_area": area} if area else {}),
                        "scope_method": COINCIDENCE_METHOD,
                        "depth_to_top_m": facts["depth_to_top_m"],
                        "volume_m3": facts["volume_m3"],
                        "coincidence": facts,
                        "drawn_surface": surface_smoothing(
                            0.0, smoothed_surface=False, refine=refine
                        ),
                        "description": f"The ground the magnetic body {item.magnetic.body_id} "
                        f"({left.label}) and the chargeable body {item.chargeable.body_id} "
                        f"({right.label}) both hold: {facts['cells']} cells of {cell:g} m.",
                        **_support(left.model.support, right.model.support),
                    }
                )
    return records, {
        "rule": COINCIDENCE_NOTE,
        "compared": compared,
        "volumes": volumes,
        "notes": notes,
    }
