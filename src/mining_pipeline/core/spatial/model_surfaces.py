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


#: A scene record's vertices stored as 16-bit steps within the mesh's bounding box
#: (``scientific_scene.encode_display_surface``), where its other encodings store float32.
QUANTIZED_VERTICES = "quantized_uint16"
#: A scene record's triangle indices stored as varints of the change from the index before
#: (``pack_indices``); a record without ``face_encoding`` stores them as uint32.
DELTA_VARINT_FACES = "delta_varint"
#: A scene record's vertices and triangles held in meshoptimizer's codecs
#: (``scientific_scene.compressed_surface``), as every scene document and page holds them: its
#: ``vertex_count`` vertices, each its stored numbers (three 16-bit steps and two bytes of zeros
#: where it is ``QUANTIZED_VERTICES``, else three float32) in the vertex codec, and its
#: ``triangle_count`` triangles in the triangle codec.
MESHOPT_GEOMETRY = "meshopt"
#: A uint32 index changes by less than 2^32 either way, which zigzag makes less than 2^33, or
#: five bytes of seven bits.
_VARINT_BYTES = 5


def pack_indices(indices) -> bytes:
    """Triangle indices as their changes from the index before (the first from zero), each
    zigzagged to an unsigned number (0, -1, 1, -2 to 0, 1, 2, 3) and written as an unsigned
    LEB128 varint: seven bits a byte, low bits first, the high bit set on every byte but a
    number's last. A surface's neighbouring triangles share vertices numbered close together, so
    most changes take one byte where a uint16 takes two and a uint32 four."""

    values = np.asarray(indices, dtype=np.int64).ravel()
    if values.size and (values.min() < 0 or values.max() > np.iinfo(np.uint32).max):
        raise ValueError("triangle indices must fit in uint32")
    delta = np.diff(values, prepend=0)
    zigzag = np.where(delta >= 0, 2 * delta, -2 * delta - 1).astype(np.uint64)
    sizes = np.ones(len(zigzag), dtype=np.int64)
    for byte in range(1, _VARINT_BYTES):
        sizes += zigzag >= np.uint64(1 << (7 * byte))
    starts = np.cumsum(sizes) - sizes
    out = np.zeros(int(sizes.sum()), dtype=np.uint8)
    for byte in range(_VARINT_BYTES):
        held = sizes > byte
        part = (zigzag[held] >> np.uint64(7 * byte)) & np.uint64(0x7F)
        more = np.where(sizes[held] > byte + 1, 0x80, 0)
        out[starts[held] + byte] = part.astype(np.uint8) | more.astype(np.uint8)
    return out.tobytes()


def unpack_indices(data: bytes) -> np.ndarray:
    """The triangle indices ``pack_indices`` wrote, refusing a truncated or overlong varint and an
    index outside uint32."""

    raw = np.frombuffer(data, dtype=np.uint8)
    if not raw.size:
        return np.zeros(0, dtype=np.int64)
    ends = np.flatnonzero(raw < 0x80)
    if not ends.size or ends[-1] != raw.size - 1:
        raise ValueError("triangle indices end inside a varint")
    starts = np.concatenate([[0], ends[:-1] + 1])
    if (ends - starts).max() >= _VARINT_BYTES:
        raise ValueError("a triangle index varint is longer than a uint32 needs")
    position = np.arange(raw.size) - np.repeat(starts, ends - starts + 1)
    bits = (raw & 0x7F).astype(np.uint64) << (np.uint64(7) * position.astype(np.uint64))
    zigzag = np.add.reduceat(bits, starts).astype(np.int64)
    indices = np.cumsum(np.where(zigzag & 1, -(zigzag >> 1) - 1, zigzag >> 1))
    if indices.min() < 0 or indices.max() > np.iinfo(np.uint32).max:
        raise ValueError("a triangle index lies outside uint32")
    return indices


def has_triangles(record) -> bool:
    """Whether the scene record ``record`` holds a surface with at least one triangle, in any
    encoding a scene has held. A surface in meshoptimizer's codecs is read by its triangle count:
    the codecs write a header even for a surface with no triangle, so its encoded text is never
    empty, where the earlier encodings' text of an empty surface is."""

    if not isinstance(record, dict) or not isinstance(record.get("faces"), str):
        return False
    if record.get("geometry_codec") == MESHOPT_GEOMETRY:
        return int(record.get("triangle_count") or 0) > 0
    return bool(record["faces"])


def decode_surface(record):
    """A scene record's stored positions (float32 coordinates, or 16-bit steps where it is
    ``QUANTIZED_VERTICES``) and its triangles, in meshoptimizer's codecs
    (``MESHOPT_GEOMETRY``), as delta-coded or as plain uint32 triangles, checked against its
    geometry hash."""

    points = base64.b64decode(record["vertices"], validate=True)
    faces = base64.b64decode(record["faces"], validate=True)
    expected = record.get("geometry_sha256")
    if expected and expected != hashlib.sha256(points + faces).hexdigest():
        raise ValueError("surface geometry hash differs from its encoded arrays")
    if record.get("geometry_codec") == MESHOPT_GEOMETRY:
        from mining_pipeline.core.spatial import meshopt

        quantized = record.get("encoding") == QUANTIZED_VERTICES
        rows = meshopt.decode_vertices(points, int(record["vertex_count"]), 8 if quantized else 12)
        stored = rows.view("<u2")[:, :3] if quantized else rows.view("<f4")
        indices = meshopt.decode_triangles(faces, 3 * int(record["triangle_count"]))
        return triangle_arrays(stored, indices.reshape(-1, 3))
    face_encoding = record.get("face_encoding", "uint32")
    if face_encoding == DELTA_VARINT_FACES:
        indices = unpack_indices(faces)
    elif face_encoding == "uint32":
        indices = np.frombuffer(faces, dtype="<u4")
    else:
        raise ValueError(f"unsupported scene triangle encoding: {face_encoding}")
    vertex_type = "<u2" if record.get("encoding") == QUANTIZED_VERTICES else "<f4"
    return triangle_arrays(
        np.frombuffer(points, dtype=vertex_type).reshape(-1, 3), indices.reshape(-1, 3)
    )


def read_surface(path):
    import pyvista as pv

    surface = pv.read(path).triangulate()
    return triangle_arrays(surface.points, np.asarray(surface.faces).reshape(-1, 4)[:, 1:])
