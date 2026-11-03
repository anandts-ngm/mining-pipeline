import base64
import hashlib

import numpy as np
import pytest


def _encoded(points, faces):
    """A surface record in the packed float32/uint32 layout that ``decode_surface`` reads."""

    packed_points = np.asarray(points).astype("<f4").tobytes()
    packed_faces = np.asarray(faces).astype("<u4").tobytes()
    return {
        "vertices": base64.b64encode(packed_points).decode("ascii"),
        "faces": base64.b64encode(packed_faces).decode("ascii"),
        "geometry_sha256": hashlib.sha256(packed_points + packed_faces).hexdigest(),
    }


def test_surface_encodings_validate_geometry_and_preserve_triangles():
    from mining_pipeline.core.spatial.model_surfaces import decode_surface, surface_geometry

    points = np.array(
        [
            [600000.125, 5000000.25, 900.5],
            [600010.125, 5000000.25, 900.5],
            [600000.125, 5000010.25, 910.5],
        ]
    )
    faces = np.array([[0, 1, 2]])
    encoded = _encoded(points, faces)
    recovered, topology = decode_surface(encoded)
    np.testing.assert_array_equal(recovered, points.astype("float32"))
    np.testing.assert_array_equal(topology, faces)
    polygon = surface_geometry(points, faces).geoms[0]
    np.testing.assert_array_equal(np.asarray(polygon.exterior.coords)[:3], points)
    damaged = dict(encoded, geometry_sha256="0" * 64)
    with pytest.raises(ValueError, match="hash"):
        decode_surface(damaged)


@pytest.mark.parametrize(
    "points,faces",
    [
        ([[0, 0, float("nan")], [1, 0, 0], [0, 1, 0]], [[0, 1, 2]]),
        ([[0, 0, 0], [1, 0, 0], [0, 1, 0]], [[0, 1, 3]]),
        ([[0, 0, 0], [1, 0, 0], [0, 1, 0]], [[-1, 1, 2]]),
        ([[0, 0, 0], [1, 0, 0], [0, 1, 0]], [[0, 1.5, 2]]),
    ],
)
def test_invalid_meshes_are_rejected(points, faces):
    from mining_pipeline.core.spatial.model_surfaces import triangle_arrays

    with pytest.raises(ValueError):
        triangle_arrays(points, faces)
