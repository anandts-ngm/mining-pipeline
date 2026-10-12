"""Adaptive display contours preserve support without claiming native resolution recovery."""

import json
from collections import Counter
from pathlib import Path

import numpy as np
import pytest
import pyvista as pv

from mining_pipeline.core.drilling.evidence import Volume
from mining_pipeline.core.drilling.surfaces import clean_surface_exact, supported_surface


def voxel_mesh(bounds):
    points, indices, cells = [], {}, []
    for low, high in bounds:
        cell = []
        for z in (low[2], high[2]):
            for y in (low[1], high[1]):
                for x in (low[0], high[0]):
                    point = (x, y, z)
                    if point not in indices:
                        indices[point] = len(points)
                        points.append(point)
                    cell.append(indices[point])
        cells.extend((8, *cell))
    return pv.UnstructuredGrid(cells, [pv.CellType.VOXEL] * len(bounds), np.asarray(points, float))


def adaptive_volume():
    bounds = [((-1, 0, 0), (0, 1, 1))]
    bounds.extend(
        ((x, y, z), (x + 0.5, y + 0.5, z + 0.5))
        for z in (0, 0.5)
        for y in (0, 0.5)
        for x in (0, 0.5)
    )
    mesh = voxel_mesh(bounds)
    mesh.cell_data["value"] = mesh.cell_centers().points @ np.array([1, 0.3, 0.7])
    return Volume(
        "adaptive affine",
        "magnetic",
        mesh,
        "value",
        np.ones(9, bool),
        0.4,
        False,
        Path("independent_adaptive_fixture.vtu"),
        unit="SI",
    )


def boundary_midpoints(surface):
    faces = surface.faces.reshape(-1, 4)[:, 1:]
    counts = Counter(
        tuple(sorted((int(a), int(b))))
        for face in faces
        for a, b in zip(face, np.roll(face, -1), strict=True)
    )
    edges = np.array([edge for edge, count in counts.items() if count == 1])
    return surface.points[edges].mean(axis=1)


def test_adaptive_affine_contour_has_no_internal_cracks_and_keeps_native_values():
    volume = adaptive_volume()
    original_points, original_values = volume.mesh.points.copy(), volume.values.copy()
    surface = supported_surface(volume)
    assert surface.connectivity().cell_data["RegionId"].max() == 0
    metadata = json.loads(surface.field_data["surface_reconstruction"][0])
    low = np.asarray(metadata["sample_origin"])
    high = low + (np.asarray(metadata["shape_xyz"]) - 1) * metadata["spacing"]
    edges = boundary_midpoints(surface)
    assert (
        np.isclose(edges[:, :, None], np.stack((low, high), axis=-1), atol=1e-7)
        .any(axis=(1, 2))
        .all()
    )
    # The reconstruction interpolates native cell means; it cannot restore a lost affine field.
    residual = abs(surface.points @ np.array([1, 0.3, 0.7]) - volume.threshold)
    assert residual.max() <= (1 + 0.3 + 0.7) / 2
    np.testing.assert_array_equal(volume.mesh.points, original_points)
    np.testing.assert_array_equal(volume.values, original_values)
    assert metadata["spacing"] == 0.5
    assert metadata["quantity_unit"] == "SI"
    np.testing.assert_allclose(surface.point_data["value"], volume.threshold, atol=1e-7)


def test_adaptive_contour_cannot_bridge_a_narrow_unsupported_native_cell():
    bounds = [((0, 0, 0), (1, 2, 2)), ((1, 0, 0), (1.1, 2, 2)), ((1.1, 0, 0), (3.1, 2, 2))]
    mesh = voxel_mesh(bounds)
    mesh.cell_data["value"] = [0.0, 999.0, 1.0]
    volume = Volume(
        "narrow unsupported gap",
        "ip",
        mesh,
        "value",
        np.array([True, False, True]),
        0.5,
        False,
        Path("narrow_gap.vtu"),
    )
    surface = supported_surface(volume)
    assert not ((surface.points[:, 0] > 1) & (surface.points[:, 0] < 1.1)).any()
    faces = surface.points[surface.faces.reshape(-1, 4)[:, 1:]]
    assert not ((faces[:, :, 0].min(1) < 1.1) & (faces[:, :, 0].max(1) > 1)).any()
    metadata = json.loads(surface.field_data["surface_reconstruction"][0])
    assert metadata["support_rule"].startswith("all eight")
    assert metadata["geometry_kind"] == "target_support_boundary_fallback"
    assert "not an isosurface or geological closure" in metadata["support_boundary"]


@pytest.mark.parametrize("finite_invalid_gap", [False, True])
@pytest.mark.parametrize("spacing", [None, 0.5, 2.0])
def test_unsampled_gap_never_bridges_a_contour_triangle(finite_invalid_gap, spacing):
    bounds, valid, values = [], [], []
    strips = [(0, 1.7499, True), (1.7501, 4, True)]
    if finite_invalid_gap:
        strips.append((1.7499, 1.7501, False))
    for z in range(4):
        for y in range(4):
            for a, b, supported in strips:
                bounds.append(((a, y, z), (b, y + 1, z + 1)))
                valid.append(supported)
                values.append(z + 0.5)
    mesh = voxel_mesh(bounds)
    mesh.cell_data["value"] = values
    volume = Volume("gap", "ip", mesh, "value", np.asarray(valid), 1.5, False, Path("gap.vtu"))
    surface = supported_surface(volume, display_cell_size=spacing)
    faces = surface.points[surface.faces.reshape(-1, 4)[:, 1:]]
    assert not ((faces[:, :, 0].min(1) < 1.7501) & (faces[:, :, 0].max(1) > 1.7499)).any()
    metadata = json.loads(surface.field_data["surface_reconstruction"][0])
    assert metadata["smoothing"] == "none"


def test_overlapping_native_support_cannot_compensate_for_a_gap():
    volume = adaptive_volume()
    mesh = pv.merge([volume.mesh, volume.mesh.extract_cells([0])], merge_points=True)
    overlapping = Volume(
        "overlap", "ip", mesh, "value", np.ones(mesh.n_cells, bool), 0.4, False, Path("overlap.vtu")
    )
    with pytest.raises(ValueError, match="non-overlapping"):
        supported_surface(overlapping)


def test_adaptive_reconstruction_quantity_scale_and_coordinate_translation_are_invariant():
    reference = adaptive_volume()
    surface = supported_surface(reference)
    shifted = adaptive_volume()
    offset = np.array([500003.137, 5400007.311, -257.123])
    shifted.mesh.translate(offset, inplace=True)
    shifted.mesh.cell_data["value"] *= 100
    shifted.threshold *= 100
    actual = supported_surface(shifted)
    np.testing.assert_allclose(actual.points - offset, surface.points, atol=1e-6)
    np.testing.assert_array_equal(actual.faces, surface.faces)


def test_adaptive_lattice_budget_is_checked_before_allocating():
    with pytest.raises(ValueError, match="lattice.*budget"):
        supported_surface(adaptive_volume(), display_cell_size=0.01, max_lattice_points=1000)


@pytest.mark.parametrize("percentile", [65, 75, 85])
def test_native_percentile_equality_has_unique_points_and_nonzero_triangles(percentile):
    volume = adaptive_volume()
    volume.threshold = volume.percentile(percentile)
    assert volume.threshold in volume.values
    surface = supported_surface(volume)
    assert len(np.unique(surface.points, axis=0)) == surface.n_points
    triangles = surface.points[surface.faces.reshape(-1, 4)[:, 1:]]
    cross = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
    assert (cross != 0).any(axis=1).all()
    # VTK interpolates the scalar using a Float32 fraction even with Float64 point output.
    np.testing.assert_allclose(
        surface.point_data["value"],
        volume.threshold,
        rtol=0,
        atol=float(np.finfo(np.float32).eps * max(1, abs(volume.threshold))),
    )
    metadata = json.loads(surface.field_data["surface_reconstruction"][0])
    assert metadata["threshold"] == volume.threshold


def test_exact_cleanup_preserves_nonzero_coordinates_and_every_retained_quantity():
    points = np.array(
        [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 0.0], [2.0, 0.0, 0.0]]
    )
    faces = np.array([[3, 0, 1, 2], [3, 3, 1, 2], [3, 0, 3, 2], [3, 0, 1, 4]])
    surface = pv.PolyData(points, faces.ravel())
    surface.point_data["quantity"] = [2.0, 4.0, 8.0, 2.0, 16.0]
    surface.cell_data["native_locator"] = [11, 22, 33, 44]
    surface.field_data["source"] = ["original model"]
    original = surface.copy(deep=True)
    cleaned = clean_surface_exact(surface)
    np.testing.assert_array_equal(
        cleaned.points[cleaned.faces.reshape(-1, 4)[:, 1:]], points[faces[:2, 1:]]
    )
    np.testing.assert_array_equal(cleaned.point_data["quantity"], [2.0, 4.0, 8.0])
    np.testing.assert_array_equal(cleaned.cell_data["native_locator"], [11, 22])
    np.testing.assert_array_equal(cleaned.field_data["source"], original.field_data["source"])
    np.testing.assert_array_equal(surface.points, original.points)
    np.testing.assert_array_equal(surface.faces, original.faces)
    cleanup = json.loads(cleaned.field_data["surface_reconstruction"][0])["exact_cleanup"]
    assert cleanup["coordinate_tolerance"] == cleanup["area_tolerance"] == 0
    assert cleanup["duplicate_vertices_removed"] == 1
    assert cleanup["zero_area_triangles_removed"] == 2


def test_exact_coordinate_welding_rejects_conflicting_point_quantities():
    points = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 0.0]])
    surface = pv.PolyData(points, [3, 0, 1, 2, 3, 3, 1, 2])
    surface.point_data["quantity"] = [0.0, 1.0, 1.0, 2.0]
    with pytest.raises(ValueError, match="conflicting point field quantity"):
        clean_surface_exact(surface)


def test_exact_maximum_tangency_uses_the_qualified_support_boundary_fallback():
    volume = adaptive_volume()
    volume.threshold = volume.values.max()
    surface = supported_surface(volume)
    metadata = json.loads(surface.field_data["surface_reconstruction"][0])
    assert metadata["geometry_kind"] == "target_support_boundary_fallback"
    assert metadata["exact_cleanup"]["zero_area_triangles_removed"] == 0
    assert surface.n_cells == 12
    np.testing.assert_allclose(surface.volume, 0.5**3)


@pytest.mark.parametrize("quantity", [2.0, -2.0])
def test_declared_isocontour_one_ulp_keeps_the_first_original_scalar(quantity):
    points = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 0.0]])
    surface = pv.PolyData(points, [3, 0, 1, 2, 3, 3, 1, 2])
    surface.point_data["quantity"] = [quantity, quantity, quantity, np.nextafter(quantity, np.inf)]
    with pytest.raises(ValueError, match="conflicting point field quantity"):
        clean_surface_exact(surface)
    cleaned = clean_surface_exact(surface, declared_contour_quantity="quantity")
    np.testing.assert_array_equal(cleaned.point_data["quantity"], np.full(3, quantity))
    cleanup = json.loads(cleaned.field_data["surface_reconstruction"][0])["exact_cleanup"]
    assert cleanup["quantity_roundoff"]["discarded_duplicate_rows_with_roundoff"] == 1
    assert cleanup["quantity_roundoff"]["maximum_absolute_difference"] == abs(
        np.nextafter(quantity, np.inf) - quantity
    )
    surface.point_data["quantity"][-1] = np.nextafter(np.nextafter(quantity, np.inf), np.inf)
    with pytest.raises(ValueError, match="conflicting point field quantity"):
        clean_surface_exact(surface, declared_contour_quantity="quantity")
