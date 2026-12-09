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
        "min_strike_elongation": 2,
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
                "parts": [],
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
