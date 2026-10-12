"""Shared synthetic fixtures for magnetic campaign tests."""

from __future__ import annotations

import json

import numpy as np
from affine import Affine

from mining_pipeline.core.interpretation import magnetic_followup as proposal_domain
from mining_pipeline.core.spatial import vector_io
from tests.helpers.rasters import write_raster as _write_test_raster

EPSG = 32649


SPACING = 10.0


TRANSFORM = Affine(SPACING, 0.0, 559_800.0, 0.0, -SPACING, 4_946_200.0)


SHAPE = (140, 60)  # rows (northings), columns (eastings)


BODY = (560_100.0, 4_945_500.0)


GROUND = 1700.0


def _parts(*rows):
    """A parts table in the shape ``bodies.write_scope_bodies`` writes, with overrides per row."""

    import pandas as pd

    defaults = {
        "body": "block_MAG_B01_mvi_amplitude_p90_Body_v01",
        "scope": "block_MAG_B01",
        "quantity": "mvi_amplitude",
        "percentile": 90.0,
        "part": 1,
        "volume_m3": np.nan,
        "closed": False,
        "face_count": 500,
        "depth_to_top_m": 8.0,
        "depth_to_base_m": 260.0,
        "strike_length_m": 500.0,
        "across_strike_width_m": 200.0,
        "vertical_extent_m": 250.0,
        "elongation": 2.5,
        "strike_azimuth_deg": 60.0,
        "elevation_top_m": GROUND - 8.0,
        "elevation_base_m": GROUND - 260.0,
        "centroid_easting_m": 1000.0,
        "centroid_northing_m": 1000.0,
        "centroid_elevation_m": GROUND - 150.0,
        "top_easting_m": 1000.0,
        "top_northing_m": 1000.0,
        "top_elevation_m": GROUND - 8.0,
        "ground_elevation_m": GROUND,
        "ply_path": None,
        "fit_status": "MVI FIT_TARGET_REACHED",
        "doi_state": "not_estimated",
        "decision_use": "eligible",
        "decision_basis": "Literal planning fixture with a fitted model; vector depth support unassessed.",
    }
    frame = pd.DataFrame([{**defaults, **row} for row in rows])
    frame["part_id"] = [proposal_domain._part_id(r) for r in frame.to_dict("records")]
    return frame


def _synthetic_grids() -> tuple[dict[str, np.ndarray], Affine]:
    rows, columns = SHAPE
    eastings = TRANSFORM.c + (np.arange(columns) + 0.5) * SPACING
    northings = TRANSFORM.f - rows * SPACING + (np.arange(rows) + 0.5) * SPACING
    xx, yy = np.meshgrid(eastings, northings)
    residual = 120.0 * np.exp(-((xx - BODY[0]) ** 2 + (yy - BODY[1]) ** 2) / 60_000.0)
    residual += 0.2 * np.sin(xx / 37.0) * np.cos(yy / 53.0)
    dy, dx = np.gradient(residual, SPACING)
    horizontal = np.hypot(dx, dy)
    vertical = np.gradient(np.gradient(residual, SPACING, axis=0), SPACING, axis=0) * 5.0
    analytic = np.sqrt(dx**2 + dy**2 + vertical**2)
    tilt = np.degrees(np.arctan2(vertical, horizontal + 1e-9))
    grids = {
        "residual_tmi": residual,
        "analytic_signal": analytic,
        "tilt_derivative": tilt,
        "first_vertical_derivative": vertical,
        "horizontal_gradient": horizontal,
    }
    for grid in grids.values():
        grid[:4, :] = np.nan
    return grids, TRANSFORM


def _write_raster(path, south_up: np.ndarray):

    data = np.flipud(south_up).astype("float32")
    data[~np.isfinite(data)] = -9999.0
    _write_test_raster(
        path,
        width=data.shape[1],
        height=data.shape[0],
        count=1,
        dtype="float32",
        crs=f"EPSG:{EPSG}",
        transform=TRANSFORM,
        nodata=-9999.0,
        values=data,
        indexes=1,
    )
    return path


def _campaign_folder(tmp_path):
    """A processed campaign folder: rasters, campaign package with picks, one inversion scope."""

    import geopandas as gpd
    from shapely.geometry import LineString, box

    prefix = "XV022954_Test"
    grids, transform = _synthetic_grids()
    boundary = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["licence"]},
        geometry=[box(559_850.0, 4_944_850.0, 560_350.0, 4_946_150.0)],
        crs=f"EPSG:{EPSG}",
    )
    lines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"line_id": ["L001"], "block_id": ["B01"]},
        geometry=[LineString([(560_000.0, 4_945_000.0), (560_000.0, 4_946_000.0)])],
        crs=f"EPSG:{EPSG}",
    )
    coverage = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"block_id": ["B01"]}, geometry=[boundary.geometry.iloc[0]], crs=f"EPSG:{EPSG}"
    )
    from mining_pipeline.core.magnetics.anomalies import pick_anomalies

    picks = pick_anomalies(grids, transform, boundary, epsg=EPSG, coverage=coverage)
    assert len(picks) >= 1
    for name in ("residual_tmi", "analytic_signal", "tilt_derivative", "first_vertical_derivative"):
        _write_raster(tmp_path / f"{prefix}_Phase11_Magnetic_{name}_v01.tif", grids[name])
    gpkg = tmp_path / f"{prefix}_Phase11_Magnetic_Campaign_Data_v01.gpkg"
    vector_io.write_layer(lines, gpkg, "flight_lines")
    vector_io.write_layer(coverage, gpkg, "survey_coverage", mode="a")
    vector_io.write_layer(picks, gpkg, "magnetic_anomaly_picks", mode="a")
    (tmp_path / f"{prefix}_Phase11_Magnetic_Campaign_Manifest_v01.json").write_text(
        json.dumps(
            {
                "run_id": "followup-test",
                "status": "PROVISIONAL_NON_SCORING",
                "stage": "INTERPRETATION_READY",
                "settings": {"grid_spacing_m": SPACING},
            }
        ),
        encoding="utf-8",
    )
    # An inversion scope: a halo that reaches the surface under the pick and a core beneath it.
    x, y = float(picks.geometry.iloc[0].x), float(picks.geometry.iloc[0].y)
    scope_dir = tmp_path / "inversion" / "block_MAG_B01"
    scope_dir.mkdir(parents=True)
    parts = _parts(
        {
            "depth_to_top_m": 6.0,
            "strike_azimuth_deg": 20.0,
            "top_easting_m": x + 30.0,
            "top_northing_m": y - 20.0,
            "centroid_easting_m": x,
            "centroid_northing_m": y,
            "centroid_elevation_m": GROUND - 120.0,
        },
        {
            "body": "block_MAG_B01_mvi_amplitude_p97_Body_v01",
            "percentile": 97.0,
            "depth_to_top_m": 55.0,
            "strike_azimuth_deg": 20.0,
            "top_easting_m": x,
            "top_northing_m": y,
            "centroid_easting_m": x + 20.0,
            "centroid_northing_m": y + 60.0,
            "centroid_elevation_m": GROUND - 160.0,
        },
    ).drop(columns=["ply_path", "part_id"])
    bodies_gpkg = scope_dir / "block_MAG_B01_Inversion_Bodies_v01.gpkg"
    surfaces = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "body": [
                "block_MAG_B01_mvi_amplitude_p90_Body_v01",
                "block_MAG_B01_mvi_amplitude_p97_Body_v01",
            ],
            "ply": ["p90.ply", "p97.ply"],
        },
        geometry=[box(x - 50.0, y - 50.0, x + 50.0, y + 50.0)] * 2,
        crs=f"EPSG:{EPSG}",
    )
    vector_io.write_layer(surfaces, bodies_gpkg, "inversion_bodies")
    vector_io.write_attribute_table(parts, bodies_gpkg, "inversion_body_parts", mode="a")
    (scope_dir / "block_MAG_B01_Inversion_Metadata_v01.json").write_text(
        json.dumps(
            {
                "base_cell_m": 24.8,
                "model_quality": {"mvi": {"status": "FIT_TARGET_REACHED"}},
            }
        ),
        encoding="utf-8",
    )
    return prefix, boundary
