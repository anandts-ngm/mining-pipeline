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


def assert_same_surface(points, faces, expected_points, expected_faces, atol) -> None:
    """``points`` and ``faces``, a surface as a page holds it, are the surface ``expected_points``
    and ``expected_faces``. The page holds its vertices and triangles in the order
    meshoptimizer's codecs give them, each triangle perhaps started at another corner, and only
    the vertices its triangles use: so there is a point for each vertex a triangle uses, and each
    of the page's triangles is matched to its own expected one, whose corners lie within
    ``atol`` (one number, or one an axis) of its corners on every axis, in the same turn.
    Triangles are matched by place rather than vertices by number, since two vertices closer
    than the page's step may each be stored at the other's nearest step."""

    from scipy.spatial import KDTree

    page = np.asarray(points, dtype=float)[np.asarray(faces).reshape(-1, 3)]
    expected = np.asarray(expected_points, dtype=float)[np.asarray(expected_faces).reshape(-1, 3)]
    assert page.shape == expected.shape
    assert len(points) == len(np.unique(expected_faces))
    if not len(page):
        return
    scale = np.broadcast_to(np.asarray(atol, dtype=float), (3,))
    centres = KDTree(expected.mean(axis=1) / scale)
    taken = np.zeros(len(expected), dtype=bool)
    for triangle in page:
        _, candidates = centres.query(
            triangle.mean(axis=0) / scale, k=min(8, len(expected)), p=np.inf
        )
        fits = (
            index
            for index in np.atleast_1d(candidates)
            if not taken[index]
            and any(
                (np.abs(np.roll(expected[index], turn, axis=0) - triangle) <= scale).all()
                for turn in range(3)
            )
        )
        index = next(fits, None)
        assert index is not None, f"no triangle of the surface lies where {triangle.tolist()} does"
        taken[index] = True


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
