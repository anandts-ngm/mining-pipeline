"""Shared triangle geometry for GIS and scene products; numerical model cells stay authoritative."""

from __future__ import annotations

import base64
import hashlib

import numpy as np


def triangle_arrays(points, faces):
    points = np.asarray(points, dtype=float)
    faces = np.asarray(faces)
    if points.ndim != 2 or points.shape[1] != 3 or not np.isfinite(points).all():
        raise ValueError("surface vertices must be finite XYZ coordinates")
    if faces.ndim != 2 or faces.shape[1] != 3:
        raise ValueError("surface faces must be triangle indices")
    if not np.issubdtype(faces.dtype, np.integer):
        raise ValueError("surface triangle indices must be integers")
    if faces.size and (faces.min() < 0 or faces.max() >= len(points)):
        raise ValueError("surface triangle index is outside the vertices")
    return points, faces.astype(np.int64, copy=False)


def surface_geometry(points, faces):
    import shapely

    points, faces = triangle_arrays(points, faces)
    if not faces.size:
        return shapely.MultiPolygon()
    return shapely.multipolygons(shapely.polygons(points[faces]))


def decode_surface(record):
    points = base64.b64decode(record["vertices"], validate=True)
    faces = base64.b64decode(record["faces"], validate=True)
    expected = record.get("geometry_sha256")
    if expected and expected != hashlib.sha256(points + faces).hexdigest():
        raise ValueError("surface geometry hash differs from its encoded arrays")
    return triangle_arrays(
        np.frombuffer(points, dtype="<f4").reshape(-1, 3),
        np.frombuffer(faces, dtype="<u4").reshape(-1, 3),
    )


def read_surface(path):
    import pyvista as pv

    surface = pv.read(path).triangulate()
    return triangle_arrays(surface.points, np.asarray(surface.faces).reshape(-1, 4)[:, 1:])
