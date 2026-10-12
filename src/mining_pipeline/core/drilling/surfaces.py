"""Support-constrained model display contours, without cosmetic smoothing."""

import json

import numpy as np


def _adaptive_boxes(mesh):
    import pyvista as pv

    if (
        not isinstance(mesh, pv.UnstructuredGrid)
        or not np.isin(mesh.celltypes, [pv.CellType.VOXEL, pv.CellType.HEXAHEDRON]).all()
    ):
        return None
    vertices = mesh.points[mesh.cells.reshape(-1, 9)[:, 1:]]
    low, high = vertices.min(axis=1), vertices.max(axis=1)
    widths = high - low
    tolerance = 64 * np.finfo(float).eps * max(1.0, float(abs(vertices).max()))
    if not (np.ptp(widths, axis=0) > tolerance).any():
        return None
    at_low = abs(vertices - low[:, None, :]) <= tolerance
    at_high = abs(vertices - high[:, None, :]) <= tolerance
    if not np.isfinite(vertices).all() or not (widths > tolerance).all():
        raise ValueError("adaptive contour requires finite positive native cell dimensions")
    if not (at_low | at_high).all():
        return None
    corners = (at_high * np.array([1, 2, 4])).sum(axis=2)
    if not (np.sort(corners, axis=1) == np.arange(8)).all():
        return None
    return low, high, widths, tolerance


def _require_nonoverlapping(mesh, low, high, tolerance):
    from vtkmodules.vtkCommonCore import vtkIdList
    from vtkmodules.vtkCommonDataModel import vtkStaticCellLocator

    locator = vtkStaticCellLocator()
    locator.SetDataSet(mesh)
    locator.BuildLocator()
    candidates = vtkIdList()
    for index, (a, b) in enumerate(zip(low, high, strict=True)):
        locator.FindCellsWithinBounds(
            np.column_stack((a + tolerance, b - tolerance)).ravel().tolist(), candidates
        )
        other = np.fromiter(
            (candidates.GetId(position) for position in range(candidates.GetNumberOfIds())),
            dtype=np.int64,
        )
        other = other[other > index]
        if ((np.minimum(b, high[other]) - np.maximum(a, low[other])) > tolerance).all(axis=1).any():
            raise ValueError("adaptive contour requires non-overlapping native cell support")


def _supported_boxes(low, high, *, origin, spacing, shape):
    """Test complete box coverage, including gaps too thin to contain a sample point."""
    coverage = np.zeros(shape, dtype=float)
    shape_xyz = np.asarray(shape[::-1])
    for a, b in zip(low, high, strict=True):
        start = np.maximum(0, np.floor((a - origin) / spacing).astype(int))
        stop = np.minimum(shape_xyz, np.ceil((b - origin) / spacing).astype(int))
        if (stop <= start).any():
            continue
        fractions = []
        for axis in range(3):
            cube_low = origin[axis] + np.arange(start[axis], stop[axis]) * spacing
            overlap = np.minimum(b[axis], cube_low + spacing) - np.maximum(a[axis], cube_low)
            fractions.append(np.maximum(overlap, 0) / spacing)
        x, y, z = fractions
        sx, sy, sz = start
        ex, ey, ez = stop
        coverage[sz:ez, sy:ey, sx:ex] += z[:, None, None] * y[None, :, None] * x[None, None, :]
    tolerance = (
        128
        * np.finfo(float).eps
        * (
            1
            + max(float(abs(low).max()), float(abs(high).max()), float(abs(origin).max())) / spacing
        )
    )
    return abs(coverage - 1) <= tolerance, tolerance


def _extract_lattice_cells(field, mask):
    import pyvista as pv
    from vtkmodules.vtkCommonExecutionModel import vtkAlgorithm
    from vtkmodules.vtkFiltersCore import vtkExtractCells

    indices = np.flatnonzero(mask.ravel())
    extract = vtkExtractCells()
    extract.SetInputData(field)
    extract.SetCellIds(indices.tolist(), len(indices))
    # Float32 output rounds metre-scale geometry at projected coordinate magnitudes.
    extract.SetOutputPointsPrecision(vtkAlgorithm.DOUBLE_PRECISION)
    extract.Update()
    return pv.wrap(extract.GetOutput())


def _lattice_contour(field, mask, quantity, threshold):
    import pyvista as pv
    from vtkmodules.vtkCommonExecutionModel import vtkAlgorithm
    from vtkmodules.vtkFiltersCore import vtkContourFilter

    contour = vtkContourFilter()
    contour.SetInputData(_extract_lattice_cells(field, mask))
    contour.SetInputArrayToProcess(0, 0, 0, 0, quantity)
    contour.SetValue(0, threshold)
    contour.ComputeNormalsOff()
    contour.ComputeGradientsOff()
    contour.SetOutputPointsPrecision(vtkAlgorithm.DOUBLE_PRECISION)
    contour.Update()
    return pv.wrap(contour.GetOutput()).triangulate()


def clean_surface_exact(surface, *, declared_contour_quantity=None):
    """Remove only duplicate coordinates and exactly collapsed triangular facets."""
    import pyvista as pv

    points = np.asarray(surface.points)
    faces = np.asarray(surface.faces).reshape(-1, 4)
    if (
        not np.isfinite(points).all()
        or not (faces[:, 0] == 3).all()
        or len(faces) != surface.n_cells
    ):
        raise ValueError("exact surface cleanup requires finite points and triangular faces")
    # Source-level equality can reach one vertex along several contour edges. Exact welding
    # retains its coordinates; a positive tolerance would change the represented geometry.
    _, first, inverse = np.unique(points, axis=0, return_index=True, return_inverse=True)
    order = np.argsort(first)
    first = first[order]
    to_first_order = np.empty(len(order), dtype=np.int64)
    to_first_order[order] = np.arange(len(order))
    mapped = to_first_order[inverse]
    quantity_roundoff = None
    for name, array in surface.point_data.items():
        values = np.asarray(array)
        reference = values[first[mapped]]
        equal = np.array_equal(values, reference, equal_nan=values.dtype.kind in "fc")
        if not equal:
            if (
                name != declared_contour_quantity
                or values.dtype.kind != "f"
                or values.ndim != 1
                or not np.isfinite(values).all()
                or not (
                    (values >= np.nextafter(reference, -np.inf))
                    & (values <= np.nextafter(reference, np.inf))
                ).all()
            ):
                raise ValueError(
                    f"duplicate surface coordinates have conflicting point field {name}"
                )
            quantity_roundoff = {
                "field": name,
                "discarded_duplicate_rows_with_roundoff": int((values != reference).sum()),
                "maximum_absolute_difference": float(abs(values - reference).max()),
                "maximum_ulp_distance_allowed": 1,
                "retained_value_policy": "First original computed point scalar retained exactly; discarded alternatives remain in the immutable intermediate",
                "qualification": "Numerical interpolation roundoff; not sensor accuracy or scientific uncertainty",
            }
    triangles = mapped[faces[:, 1:]]
    xyz = points[first][triangles]
    cross = np.cross(xyz[:, 1] - xyz[:, 0], xyz[:, 2] - xyz[:, 0])
    zero_area = (cross == 0).all(axis=1)
    index_degenerate = (
        (triangles[:, 0] == triangles[:, 1])
        | (triangles[:, 0] == triangles[:, 2])
        | (triangles[:, 1] == triangles[:, 2])
    )
    keep = ~(zero_area | index_degenerate)
    used = np.zeros(len(first), dtype=bool)
    used[triangles[keep].ravel()] = True
    remap = np.cumsum(used) - 1
    surviving_faces = remap[triangles[keep]]
    result = pv.PolyData(
        points[first[used]],
        np.column_stack((np.full(len(surviving_faces), 3), surviving_faces)).ravel(),
    )
    for name, array in surface.point_data.items():
        result.point_data[name] = np.asarray(array)[first[used]]
    for name, array in surface.cell_data.items():
        result.cell_data[name] = np.asarray(array)[keep]
    for name, array in surface.field_data.items():
        result.field_data[name] = np.asarray(array).copy()
    metadata = (
        json.loads(surface.field_data["surface_reconstruction"][0])
        if "surface_reconstruction" in surface.field_data
        else {}
    )
    metadata["exact_cleanup"] = {
        "algorithm": "exact-xyz-weld-remove-zero-area/1",
        "coordinate_tolerance": 0,
        "area_tolerance": 0,
        "input_vertices": surface.n_points,
        "input_triangles": surface.n_cells,
        "output_vertices": result.n_points,
        "output_triangles": result.n_cells,
        "duplicate_vertices_removed": surface.n_points - len(first),
        "unused_unique_vertices_removed": int((~used).sum()),
        "zero_area_triangles_removed": int(zero_area.sum()),
        "index_degenerate_triangles_removed": int(index_degenerate.sum()),
        "declared_contour_quantity": declared_contour_quantity,
        "declared_contour_scalar_roundoff_maximum_ulps": 1 if declared_contour_quantity else 0,
        "quantity_roundoff": quantity_roundoff,
        "qualification": "Nonzero triangle coordinates and first-original point attribute rows retained exactly; no smoothing, coordinate tolerance merging or decimation",
    }
    result.field_data["surface_reconstruction"] = [json.dumps(metadata, allow_nan=False)]
    return result


def _adaptive_field(volume, boxes, *, display_cell_size, max_lattice_points):
    import pyvista as pv

    from mining_pipeline.core.magnetics.bodies import build_regular_grid

    low, high, widths, geometry_tolerance = boxes
    valid = np.asarray(volume.valid, bool) & np.isfinite(volume.values)
    if not valid.any():
        raise ValueError(f"{volume.name}: no finite supported model cells")
    spacing = float(widths[valid].min() if display_cell_size is None else display_cell_size)
    if not np.isfinite(spacing) or spacing <= 0:
        raise ValueError("display cell size must be finite and positive")
    if (
        isinstance(max_lattice_points, bool)
        or not isinstance(max_lattice_points, int)
        or max_lattice_points <= 0
    ):
        raise ValueError("lattice point budget must be a positive integer")
    origin = low[valid].min(axis=0)
    extent = (high[valid].max(axis=0) - origin) / spacing
    shape_xyz = np.maximum(1, np.ceil(extent - geometry_tolerance / spacing).astype(int))
    count = int(np.prod(shape_xyz, dtype=object))
    if count > max_lattice_points:
        raise ValueError(
            f"display lattice needs {count} points; budget is {max_lattice_points}; declare a coarser display cell size"
        )
    _require_nonoverlapping(volume.mesh, low, high, geometry_tolerance)
    values = np.where(valid, volume.values, np.nan)
    grid, _, _ = build_regular_grid(
        volume.centres, widths, values, cell=spacing, lattice=(origin, shape_xyz[::-1])
    )
    sample_origin = origin + spacing / 2
    cube_shape = tuple(int(value) for value in np.maximum(shape_xyz[::-1] - 1, 0))
    supported, coverage_tolerance = _supported_boxes(
        low[valid], high[valid], origin=sample_origin, spacing=spacing, shape=cube_shape
    )
    minimum, maximum = np.full(cube_shape, np.inf), np.full(cube_shape, -np.inf)
    for z in (0, 1):
        for y in (0, 1):
            for x in (0, 1):
                samples = grid[z : z + cube_shape[0], y : y + cube_shape[1], x : x + cube_shape[2]]
                supported &= np.isfinite(samples)
                np.minimum(minimum, samples, out=minimum)
                np.maximum(maximum, samples, out=maximum)
    crossing = (
        supported
        & (minimum <= volume.threshold)
        & (maximum >= volume.threshold)
        & (maximum > minimum)
    )
    field = pv.ImageData(dimensions=tuple(shape_xyz), spacing=(spacing,) * 3, origin=sample_origin)
    field.point_data[volume.quantity] = grid.ravel()
    surface = (
        _lattice_contour(field, crossing, volume.quantity, volume.threshold)
        if crossing.any()
        else pv.PolyData()
    )
    surface = clean_surface_exact(surface, declared_contour_quantity=volume.quantity)
    cleanup = json.loads(surface.field_data["surface_reconstruction"][0])["exact_cleanup"]
    metadata = {
        "algorithm": "native-cell-shared-lattice/1",
        "role": "display_reconstruction_of_model_prediction",
        "sampling": "piecewise-constant native cell values at half-open containing-cell sample centres; linear contour interpolation on shared lattice",
        "sample_origin": sample_origin.tolist(),
        "cell_origin": origin.tolist(),
        "shape_xyz": shape_xyz.tolist(),
        "spacing": spacing,
        "spacing_unit": "native coordinate unit",
        "native_width_min_xyz": widths[valid].min(axis=0).tolist(),
        "native_width_max_xyz": widths[valid].max(axis=0).tolist(),
        "support_rule": "all eight finite supported samples and complete non-overlapping native valid-cell volume coverage",
        "support_boundary": "uncapped; exterior interpolation support shrinks by half a display cell; incomplete cubes are omitted",
        "coverage_tolerance_fraction": coverage_tolerance,
        "supported_samples": int(np.isfinite(grid).sum()),
        "supported_interpolation_cubes": int(supported.sum()),
        "native_valid_support_volume": float(np.prod(widths[valid], axis=1).sum()),
        "display_interpolation_support_volume": int(supported.sum()) * spacing**3,
        "support_volume_unit": "native coordinate unit cubed",
        "threshold_crossing_cubes": int(crossing.sum()),
        "quantity": volume.quantity,
        "quantity_unit": volume.unit,
        "threshold": float(volume.threshold),
        "max_lattice_points": max_lattice_points,
        "conservative_peak_allocation_estimate_bytes": count * 256,
        "smoothing": "none",
        "decimation": "none",
        "resolution_qualification": "Display spacing does not increase native model resolution or recover unknown inter-cell values",
        "exact_cleanup": cleanup,
    }
    method = "Shared conforming-lattice model contour; native support constrained; no smoothing, padding, caps or decimation"
    if not surface.n_cells:
        target = np.isfinite(grid) & (grid >= volume.threshold)
        fully_supported, _ = (
            _supported_boxes(
                low[valid & (volume.values >= volume.threshold)],
                high[valid & (volume.values >= volume.threshold)],
                origin=origin,
                spacing=spacing,
                shape=grid.shape,
            )
            if (valid & (volume.values >= volume.threshold)).any()
            else (np.zeros_like(target), 0)
        )
        target &= fully_supported
        if not target.any():
            raise ValueError(f"{volume.name}: no supported target cells at {volume.threshold}")
        cells = pv.ImageData(dimensions=tuple(shape_xyz + 1), spacing=(spacing,) * 3, origin=origin)
        surface = (
            _extract_lattice_cells(cells, target)
            .extract_surface(algorithm="dataset_surface")
            .triangulate()
        )
        surface = clean_surface_exact(surface)
        metadata["exact_cleanup"] = json.loads(surface.field_data["surface_reconstruction"][0])[
            "exact_cleanup"
        ]
        method = "Boundary of supported target display cells; contour unavailable; no smoothing or decimation"
        metadata.update(
            geometry_kind="target_support_boundary_fallback",
            support_boundary="Faces bound fully supported display target cells, including outer and unknown-support limits; not an isosurface or geological closure",
            target_display_cells=int(target.sum()),
        )
    else:
        metadata["geometry_kind"] = "uncapped_interpolated_isocontour"
    surface.field_data["surface_reconstruction"] = [json.dumps(metadata, allow_nan=False)]
    return surface, method


def supported_surface(volume, *, display_cell_size=None, max_lattice_points=8_000_000):
    boxes = _adaptive_boxes(volume.mesh)
    if boxes is not None:
        surface, method = _adaptive_field(
            volume,
            boxes,
            display_cell_size=display_cell_size,
            max_lattice_points=max_lattice_points,
        )
    else:
        if display_cell_size is not None:
            raise ValueError(
                "display lattice reconstruction requires adaptive axis-aligned voxel cells"
            )
        supported = volume.mesh.extract_cells(volume.valid)
        field = supported.cell_data_to_point_data(pass_cell_data=False)
        surface = field.contour([volume.threshold], scalars=volume.quantity).triangulate()
        method = "Native mesh contour; no smoothing or decimation"
    if not surface.n_cells:
        mask = volume.valid & np.isfinite(volume.values) & (volume.values >= volume.threshold)
        if not mask.any():
            raise ValueError(f"{volume.name}: no supported target cells at {volume.threshold}")
        surface = (
            volume.mesh.extract_cells(mask)
            .extract_surface(algorithm="dataset_surface")
            .triangulate()
        )
        method = (
            "Boundary of supported target cells; contour unavailable; no smoothing or decimation"
        )
    if not np.isfinite(surface.points).all():
        raise ValueError(f"{volume.name}: nonfinite contour vertices")
    surface.field_data["render_method"] = [method]
    return surface


def intersection_sensitivity(
    holes, volumes, *, terrain, step_m=5, elevation_offsets_m=(-25, 0, 25)
):
    from mining_pipeline.core.drilling.planning import directions, intervals

    rows = []
    lookup = {v.name: v for v in volumes}
    for row in holes.itertuples():
        volume = lookup[row.source_model]
        depths = np.arange(step_m / 2, row.planned_depth_m, step_m)
        xyz = np.array([row.easting, row.northing, row.rl_m]) + depths[:, None] * directions(
            row.azimuth_deg, abs(row.dip_deg)
        )
        for percentile in (85, 90, 95):
            threshold = volume.percentile(percentile)
            for elevation_offset in elevation_offsets_m:
                shifted = xyz.copy()
                shifted[:, 2] += elevation_offset
                values, support, _ = volume.sample(shifted)
                spans = intervals(
                    depths, support & (values >= threshold), step=step_m, end=row.planned_depth_m
                )
                rows.append(
                    {
                        "drill_hole_id": row.drill_hole_id,
                        "model": volume.name,
                        "threshold_percentile": percentile,
                        "threshold": threshold,
                        "threshold_basis": "physical-volume-weighted inverse CDF of supported cells",
                        "relative_elevation_scenario_m": elevation_offset,
                        "intersection_m": sum(b - a for a, b in spans),
                        "first_entry_m": spans[0][0] if spans else None,
                        "last_exit_m": spans[-1][1] if spans else None,
                        "basis": "Threshold and vertical-reference scenarios; not a probability",
                    }
                )
    return rows
