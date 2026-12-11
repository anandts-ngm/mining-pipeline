"""Shared synthetic fixtures for scenes tests."""

from __future__ import annotations

import base64

import numpy as np


def corner_cycles(points, faces) -> list:
    """Each triangle as its corners' positions, from whichever corner sorts first, so the same
    triangles compare equal whichever corner meshoptimizer's triangle codec starts each at; the
    way a triangle turns is kept, since only its corners' rotations are compared."""

    corners = [tuple(map(tuple, triangle)) for triangle in np.asarray(points)[faces]]
    return [min(c[k:] + c[:k] for k in range(3)) for c in corners]


def cube(centre, half):
    """A closed cube of side 2 x ``half`` about ``centre``: its corners and twelve triangles."""

    corners = np.array([[x, y, z] for z in (-1, 1) for y in (-1, 1) for x in (-1, 1)], float)
    faces = [[0, 2, 1], [1, 2, 3], [4, 5, 6], [5, 7, 6], [0, 1, 4], [1, 5, 4],
             [2, 6, 3], [3, 6, 7], [0, 4, 2], [2, 4, 6], [1, 3, 5], [3, 7, 5]]  # fmt: skip
    return np.asarray(centre) + half * corners, np.array(faces)


def sheet(centre, half):
    """An open, flat square piece of side 2 x ``half``: two triangles, no volume."""

    corners = np.array([[-1, -1, 0], [1, -1, 0], [1, 1, 0], [-1, 1, 0]], float)
    return np.asarray(centre) + half * corners, np.array([[0, 1, 2], [0, 2, 3]])


def with_cells(records, centres, quantities, cell: float) -> list:
    """``records`` (bodies as ``bodies.load_bodies`` reads them) each given the cells of its
    quantity's model (``quantities``, on the cells ``centres``, ``cell`` metres a side) that
    reach its level, as the 3-D view draws a body (``cell_mask``)."""

    from mining_pipeline.products.scene_compose import cell_record

    for record in records:
        held = np.asarray(quantities[record["quantity"]]) >= record["level"]
        record["cell_mask"] = cell_record(np.asarray(centres, dtype=float)[held], cell)
    return records


def record_doi_levels(shells, *, magnetic: float | None = None, ip: float | None = None) -> None:
    """Record beside each shell's model, as its run records it
    (``<scope>_Inversion_Metadata_v01.json``), the level its inversion judged its depth of
    investigation at, where the model's record states none: ``magnetic`` for a magnetic model's
    shells, ``ip`` for the others. The view judges a shell only at its run's recorded level
    (``scene_models.recorded_doi_level``)."""

    import json
    from pathlib import Path

    from mining_pipeline.core.drilling.package_models import MAGNETIC_DOI_FIELDS
    from mining_pipeline.products.scene_models import doi_fields, recorded_doi_level, shell_model

    levels: dict[Path, float] = {}
    for shell in shells:
        model = shell_model(shell)
        quantity = str(shell.get("quantity") or "").casefold()
        level = magnetic if doi_fields(quantity) is MAGNETIC_DOI_FIELDS else ip
        if model is None or level is None or recorded_doi_level(model, quantity) is not None:
            continue
        if levels.setdefault(Path(model).parent, level) != level:
            raise ValueError(f"{Path(model).parent} holds models judged at different levels")
    for scope, level in levels.items():
        path = scope / f"{scope.name}_Inversion_Metadata_v01.json"
        record = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        judged = record.get("depth_of_investigation") or {}
        record["depth_of_investigation"] = {**judged, "threshold": level}
        path.write_text(json.dumps(record), encoding="utf-8")


def rebased_links(scene: dict, source_parent, output_parent) -> dict:
    """``scene`` with every local link it holds pointed from ``output_parent`` at the file it
    named from ``source_parent``, as a scene written in another folder beside the same files
    holds them, walked as ``scene_update.copy_scene_links`` walks them (``_map_links``)."""

    import os
    from pathlib import Path

    from mining_pipeline.products.scene_update import _map_links

    def relink(relative: str, _kind: str) -> str:
        target = (Path(source_parent) / relative).resolve()
        return Path(os.path.relpath(target, output_parent)).as_posix()

    return _map_links(scene, relink)


def _scene():
    vertices = np.array(
        [[-100, -100, 0], [100, -100, 0], [100, 100, 0], [-100, 100, 0]], dtype="<f4"
    )
    faces = np.array([[0, 1, 2], [0, 2, 3]], dtype="<u4")
    return {
        "project": "Inspection test",
        "run_id": "fixture",
        "status": "TEST",
        "epsg": 32649,
        "origin": [0, 0, 0],
        "bounds": {"emin": -100, "emax": 100, "nmin": -100, "nmax": 100, "zmin": -100, "zmax": 100},
        "view_span_m": 350,
        "surface_elevation_m": 0,
        "surfaces": [],
        "terrain": None,
        "boundary": [],
        "overlays": [],
        "scene_notes": [],
        "geology": [
            {
                "name": "Granodiorite",
                "colour": [0.5, 0.5, 0.5],
                "visible_default": False,
                "vertices": base64.b64encode(vertices.tobytes()).decode(),
                "faces": base64.b64encode(faces.tobytes()).decode(),
            }
        ],
        "blocks": [],
        "bodies": [
            {
                "name": "Test IP body",
                "quantity": "chargeability",
                "level": 12.5,
                "unit": "mV/V",
                "colour": [0.6, 0.3, 0.9],
                "vertices": base64.b64encode(vertices.tobytes()).decode(),
                "faces": base64.b64encode(faces.tobytes()).decode(),
            }
        ],
        "drillholes": [
            {
                "id": "DDH-01",
                "label": "DDH-01",
                "title": "<img src=x onerror=alert(1)>",
                "e": 0,
                "n": 0,
                "z": 100,
                "e1": 0,
                "n1": 0,
                "z1": -100,
                "depth_m": 200,
                "azimuth_deg": 0,
                "dip_deg": -90,
                "kind": "proposed",
            }
        ],
    }
