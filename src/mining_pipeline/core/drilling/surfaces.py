"""Native-mesh contours with no cosmetic smoothing or mesh decimation."""

import numpy as np


def supported_surface(volume):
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
