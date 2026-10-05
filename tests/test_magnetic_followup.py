"""Magnetics-only trench and scout-hole proposals: geometry rules, files, atlas sheet, QGIS."""

from __future__ import annotations

import json
import math
import zipfile

import numpy as np
import pytest
from affine import Affine

from mining_pipeline.core.spatial import vector_io
from mining_pipeline.products import magnetic_atlas, magnetic_followup
from mining_pipeline.products import magnetics as magnetic_products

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
    frame["part_id"] = [magnetic_followup._part_id(r) for r in frame.to_dict("records")]
    return frame


def _picks(*points):
    """(anomaly_id, rank, x, y, footprint_m) tuples as a picks layer."""

    import geopandas as gpd
    from shapely.geometry import Point

    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "anomaly_id": [p[0] for p in points],
            "rank": [p[1] for p in points],
            "footprint_m": [p[4] for p in points],
            "residual_tmi_nt": [300.0 for _ in points],
            "strength": ["high" for _ in points],
        },
        geometry=gpd.GeoSeries(  # ty: ignore[no-matching-overload]
            [Point(p[2], p[3]) for p in points], crs=f"EPSG:{EPSG}"
        ),
        crs=f"EPSG:{EPSG}",
    )


def _square(size: float = 10_000.0):
    from shapely.geometry import box

    return box(0.0, 0.0, size, size)


def test_trenches_cross_the_halo_strike_and_skip_buried_picks():
    parts = _parts(
        {
            "percentile": 90.0,
            "depth_to_top_m": 8.0,
            "strike_azimuth_deg": 60.0,
            "top_easting_m": 1000.0,
            "top_northing_m": 1000.0,
            "centroid_easting_m": 1200.0,
            "centroid_northing_m": 1100.0,
        },
        {
            "body": "block_MAG_B01_mvi_amplitude_p97_Body_v01",
            "percentile": 97.0,
            "depth_to_top_m": 60.0,
            "top_easting_m": 5000.0,
            "top_northing_m": 5000.0,
            "centroid_easting_m": 5100.0,
            "centroid_northing_m": 5060.0,
        },
    )
    picks = _picks(("AN-001", 1, 1050.0, 1020.0, 600.0), ("AN-002", 2, 5000.0, 5000.0, 400.0))

    trenches, notes = magnetic_followup.propose_trenches(picks, parts, _square())

    assert list(trenches["trench_id"]) == ["MT-01"]
    trench = trenches.iloc[0]
    assert trench["target_basis"] == magnetic_followup.BASIS_ANOMALY
    assert trench["anomaly_id"] == "AN-001" and trench["source_part"] == "MAG-B01-MVI-p90-1"
    # Across the 60 deg halo strike at right angles, centred on the pick.
    assert trench["trend_azimuth_deg"] == 60.0 and trench["azimuth_deg"] == 150.0
    assert trench["crossing_angle_deg"] == 90.0
    centre = trench.geometry.centroid
    assert (round(centre.x), round(centre.y)) == (1050, 1020)
    assert trench["length_m"] == 180.0  # 0.3 x the 600 m footprint, inside the 60-200 m band
    # The halo's own shallowest point sits 54 m away, so it does not earn a second trench.
    assert trench["decision"] == magnetic_followup.MAGNETICS_ONLY
    assert trench["approval_status"] == "PENDING_APPROVAL"
    assert trench["access_condition"] == "PENDING_FIELD_VERIFICATION"
    assert "60 m down" in trench["reason_for_trench"] or "8 m down" in trench["reason_for_trench"]
    # AN-002 sits over a core whose halo never reaches the surface: a drill question, no trench.
    assert len(notes) == 1 and notes[0].startswith("AN-002")
    assert "60 m down" in notes[0] and "drill question" in notes[0]


def test_halo_trench_sits_on_the_shallowest_point_when_no_pick_claims_it():
    parts = _parts(
        {
            "depth_to_top_m": 8.0,
            "strike_azimuth_deg": 120.0,
            "across_strike_width_m": 500.0,
            "top_easting_m": 2000.0,
            "top_northing_m": 2000.0,
            "centroid_easting_m": 2300.0,
            "centroid_northing_m": 1800.0,
        },
        {"part": 2, "depth_to_top_m": 9.0, "strike_length_m": 40.0},  # too short to trench
        {"part": 3, "depth_to_top_m": 90.0},  # buried halo: not a trench
    )

    trenches, notes = magnetic_followup.propose_trenches(_picks(), parts, _square())

    assert list(trenches["trench_id"]) == ["MT-01"] and notes == ()
    trench = trenches.iloc[0]
    assert trench["target_basis"] == magnetic_followup.BASIS_HALO
    assert trench["target_id"] == "MAG-B01-MVI-p90-1"
    centre = trench.geometry.centroid
    assert (round(centre.x), round(centre.y)) == (2000, 2000)
    assert trench["azimuth_deg"] == 30.0  # (120 + 90) % 180
    assert trench["length_m"] == 200.0  # half the 500 m width, capped at the planning maximum


def test_trench_clipped_to_the_licence_is_dropped_when_too_short():
    from shapely.geometry import box

    parts = _parts({"depth_to_top_m": 8.0, "strike_azimuth_deg": 0.0})
    picks = _picks(("AN-001", 1, 1000.0, 1000.0, 600.0))
    # A licence 40 m wide across the trench direction leaves less than the 60 m minimum.
    trenches, notes = magnetic_followup.propose_trenches(
        picks, parts, box(980.0, 0.0, 1020.0, 5000.0)
    )
    assert trenches.empty and notes == (
        "AN-001: trench would fall outside the licence; not drawn.",
    )


def test_collars_aim_between_top_and_centroid_and_merge_the_twin_core():
    parts = _parts(
        {
            "body": "block_MAG_B01_mvi_amplitude_p97_Body_v01",
            "percentile": 97.0,
            "depth_to_top_m": 60.0,
            "strike_azimuth_deg": 60.0,
            "strike_length_m": 400.0,
            "across_strike_width_m": 150.0,
            "vertical_extent_m": 200.0,
            "top_easting_m": 1000.0,
            "top_northing_m": 1000.0,
            "centroid_easting_m": 1100.0,
            "centroid_northing_m": 1060.0,
            "centroid_elevation_m": GROUND - 150.0,
        },
        {
            "body": "block_MAG_B01_susceptibility_p97_Body_v01",
            "quantity": "susceptibility",
            "percentile": 97.0,
            "depth_to_top_m": 70.0,
            "strike_azimuth_deg": 65.0,
            "strike_length_m": 300.0,
            "across_strike_width_m": 100.0,
            "vertical_extent_m": 150.0,
            "top_easting_m": 1080.0,
            "top_northing_m": 1010.0,
            "centroid_easting_m": 1150.0,
            "centroid_northing_m": 1050.0,
            "centroid_elevation_m": GROUND - 140.0,
        },
        {
            "body": "block_MAG_B01_susceptibility_p97_Body_v01",
            "quantity": "susceptibility",
            "percentile": 97.0,
            "part": 2,
            "depth_to_top_m": 230.0,
            "top_easting_m": 6000.0,
            "top_northing_m": 6000.0,
            "centroid_easting_m": 6050.0,
            "centroid_northing_m": 6050.0,
            "centroid_elevation_m": GROUND - 260.0,
        },
    )

    collars, notes = magnetic_followup.propose_collars(parts, _square(), crs=f"EPSG:{EPSG}")

    assert list(collars["drill_hole_id"]) == ["MSC-01"]
    hole = collars.iloc[0]
    assert hole["source_part"] == "MAG-B01-MVI-p97-1"
    # The scalar core 81 m away is the same body seen by the other model: one hole, named twice.
    assert hole["companion_parts"] == "MAG-B01-SUS-p97-1 (top 70 m)"
    assert hole["aim_depth_m"] == 105.0  # halfway between the 60 m top and the 150 m centroid
    assert (hole["aim_easting"], hole["aim_northing"]) == (1050.0, 1030.0)
    # Across the 60 deg strike, in the sense that runs from the top toward the centroid.
    assert hole["dip_deg"] == -60.0 and hole["azimuth_deg"] == 330.0
    dx = math.sin(math.radians(hole["azimuth_deg"]))
    dy = math.cos(math.radians(hole["azimuth_deg"]))
    reach = 105.0 / math.tan(math.radians(60.0))
    # The collar stands off so the -60 deg hole passes through the aim point.
    assert math.isclose(hole["easting"] + dx * reach, 1050.0, abs_tol=0.2)
    assert math.isclose(hole["northing"] + dy * reach, 1030.0, abs_tol=0.2)
    assert hole["planned_depth_m"] == pytest.approx(105.0 / math.sin(math.radians(60.0)) + 100.0)
    assert hole["rl_m"] == GROUND and "no DEM" in hole["rl_basis"]
    assert hole["intercept_status"] == "UNAVAILABLE"
    assert hole["target_intercept_from_m"] is None
    assert hole["target_intervals_m"] == "[]"
    assert hole["drill_readiness"] == "HOLD"
    assert hole["decision"] == magnetic_followup.MAGNETICS_ONLY
    assert hole["permit_status"] == "PENDING_APPROVAL"
    assert notes == (
        "MAG-B01-SUS-p97-2: core top 230 m down exceeds the 200 m scout limit; not proposed.",
    )

    traces = magnetic_followup.drill_traces(collars)
    assert len(traces) == 1
    trace = traces.iloc[0].geometry
    assert trace.coords[0] == (hole["easting"], hole["northing"])
    assert trace.coords[-1] == (hole["end_easting"], hole["end_northing"])
    horizontal = hole["planned_depth_m"] * math.cos(math.radians(60.0))
    assert math.isclose(trace.length, horizontal, rel_tol=0.01)


def test_collar_elevation_comes_from_the_dem_when_one_is_given():
    parts = _parts(
        {
            "percentile": 97.0,
            "depth_to_top_m": 60.0,
            "centroid_easting_m": 1100.0,
            "centroid_northing_m": 1060.0,
            "centroid_elevation_m": GROUND - 150.0,
        }
    )
    collars, _notes = magnetic_followup.propose_collars(
        parts,
        _square(),
        crs=f"EPSG:{EPSG}",
        terrain_of=lambda e, n: np.full(len(e), GROUND - 50.0),
        picks=_picks(("AN-007", 1, 1040.0, 1040.0, 300.0)),
    )
    hole = collars.iloc[0]
    assert hole["rl_m"] == GROUND - 50.0 and hole["rl_basis"] == "DEM at collar"
    # Lower ground means a shorter hole to the same aim point.
    aim_downhole = (GROUND - 50.0 - (GROUND - 105.0)) / math.sin(math.radians(60.0))
    assert hole["planned_depth_m"] == pytest.approx(max(150.0, aim_downhole + 100.0))
    assert hole["nearest_anomaly"] == "AN-007"
    assert hole["nearest_anomaly_distance_m"] == round(math.hypot(1050.0 - 1040.0, 1030.0 - 1040.0))


def test_hole_intercepts_are_read_off_the_mesh(tmp_path):
    pv = pytest.importorskip("pyvista")

    cube = pv.Cube(center=(0.0, 0.0, -100.0), x_length=100.0, y_length=100.0, z_length=100.0)
    ply = tmp_path / "body.ply"
    cube.triangulate().save(ply)

    hit = magnetic_followup.hole_intercepts(ply, (0.0, 0.0, 0.0), (0.0, 0.0, -300.0))
    assert hit.status == "HIT"
    assert hit.intervals[0] == pytest.approx((50.0, 150.0))
    assert (
        magnetic_followup.hole_intercepts(ply, (500.0, 0.0, 0.0), (500.0, 0.0, -300.0)).status
        == "MISS"
    )
    assert (
        magnetic_followup.hole_intercepts(tmp_path / "missing.ply", (0, 0, 0), (0, 0, -1)).status
        == "UNAVAILABLE"
    )
    assert magnetic_followup.hole_intercepts(None, (0, 0, 0), (0, 0, -1)).status == "UNAVAILABLE"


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
    import rasterio

    data = np.flipud(south_up).astype("float32")
    data[~np.isfinite(data)] = -9999.0
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=data.shape[1],
        height=data.shape[0],
        count=1,
        dtype="float32",
        crs=f"EPSG:{EPSG}",
        transform=TRANSFORM,
        nodata=-9999.0,
    ) as dataset:
        dataset.write(data, 1)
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


def test_folder_round_trip_reaches_the_atlas_and_the_qgis_project(tmp_path):
    prefix, boundary = _campaign_folder(tmp_path)

    outputs = magnetic_followup.write_followup_proposal(tmp_path, boundary=boundary, epsg=EPSG)

    assert [path.name for path in outputs] == [
        f"{prefix}_Phase11_Magnetic_Followup_Proposal_v01.gpkg",
        f"{prefix}_Phase11_Magnetic_Proposed_Trenches_v01.csv",
        f"{prefix}_Phase11_Magnetic_Proposed_Collars_v01.csv",
        f"{prefix}_Phase11_Magnetic_Followup_Proposal_v01.json",
    ]
    summary = json.loads(outputs[-1].read_text(encoding="utf-8"))
    assert summary["trenches"] == 1 and summary["scout_holes"] == 1
    assert summary["settings"]["surface_tolerance_m"] == 24.8  # one base cell from the metadata
    assert summary["decision"].startswith("MAGNETICS_ONLY_PROPOSAL")
    header = outputs[1].read_text(encoding="utf-8").splitlines()[0]
    assert header.startswith("trench_id,target_id,target_basis,anomaly_id,")
    assert header.endswith(",priority,approval_status,decision")

    proposal = magnetic_followup.load_proposal(tmp_path, prefix)
    assert proposal is not None and not proposal.is_empty
    assert len(proposal.trenches) == 1 and len(proposal.collars) == 1 and len(proposal.traces) == 1
    assert proposal.trenches.crs.to_epsg() == EPSG
    assert magnetic_followup.load_proposal(tmp_path, "other_prefix") is None

    # The atlas closes with the proposal's map sheet and schedule, before the anomaly table.
    atlas_outputs = magnetic_atlas.build_atlas_from_deliverables(
        tmp_path, boundary=boundary, epsg=EPSG, project_name="Test"
    )
    data = atlas_outputs[0].read_bytes()
    assert b"Terrain reference: assumed flat" in data
    assert b"(Proposed trenches and scout holes from the magnetics" in data
    assert b"(Proposed trenches and scout holes: schedule)" in data
    assert b"(MT-01)" in data and b"(MSC-01)" in data
    assert b"(Proposed trench \\(MT-nn\\))" in data  # legend entry for the overlay
    sidecar = json.loads(atlas_outputs[2].read_text(encoding="utf-8"))
    assert sidecar["followup_trenches"] == 1 and sidecar["followup_scout_holes"] == 1

    # The QGIS project lists the proposal in its own group, styled and read-only.
    project = magnetic_products.rebuild_qgis_from_deliverables(
        tmp_path, project_name="Test", epsg=EPSG
    )
    with zipfile.ZipFile(project) as archive:
        xml = b"".join(archive.read(n) for n in archive.namelist() if n.endswith(".qgs"))
    assert magnetic_products.FOLLOWUP_GROUP.encode() in xml
    assert b"Proposed trench (MT-nn)" in xml and b"Proposed scout collar (MSC-nn)" in xml
    assert b"Proposed scout hole trace" in xml
    assert b"reason_for_trench" in xml  # the reasoning rides along as the map tip


def test_proposal_without_picks_layer_proposes_nothing_and_says_so(tmp_path):
    import geopandas as gpd
    from shapely.geometry import LineString, box

    prefix = "XV022954_Test"
    (tmp_path / f"{prefix}_Phase11_Magnetic_Campaign_Manifest_v01.json").write_text(
        "{}", encoding="utf-8"
    )
    lines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"line_id": ["L001"]},
        geometry=[LineString([(0.0, 0.0), (1.0, 1.0)])],
        crs=f"EPSG:{EPSG}",
    )
    vector_io.write_layer(
        lines, tmp_path / f"{prefix}_Phase11_Magnetic_Campaign_Data_v01.gpkg", "flight_lines"
    )
    boundary = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["licence"]}, geometry=[box(0.0, 0.0, 10.0, 10.0)], crs=f"EPSG:{EPSG}"
    )
    outputs = magnetic_followup.write_followup_proposal(tmp_path, boundary=boundary, epsg=EPSG)
    assert [path.suffix for path in outputs] == [".csv", ".csv", ".json"]  # nothing to draw
    summary = json.loads(outputs[-1].read_text(encoding="utf-8"))
    assert summary["trenches"] == 0 and summary["scout_holes"] == 0
    assert "No anomaly pick in the campaign package: no anomaly-based trench." in summary["notes"]
    assert "No inversion bodies on disk; no hole proposed." in summary["notes"]


def test_run_followup_refreshes_the_campaign_and_hands_over_to_phase11(tmp_path):
    import fiona

    prefix, boundary = _campaign_folder(tmp_path)

    proposal, outputs = magnetic_followup.run_followup(
        tmp_path, boundary=boundary, epsg=EPSG, project_name="Test"
    )

    names = [path.name for path in outputs]
    assert names[0] == f"{prefix}_Phase11_Magnetic_Followup_Proposal_v01.gpkg"
    assert any(name.endswith("_Anomaly_Atlas_v01.pdf") for name in names)
    assert names[-1] == f"{prefix}_Phase11_Magnetic_Interpretation.qgz"
    assert not proposal.is_empty and magnetic_followup.all_stamped(proposal)
    # The refreshed atlas carries the proposal sheet; the folder's own copy of the proposal lives
    # in the campaign so the atlas and project can read it back.
    atlas = next(path for path in outputs if path.name.endswith("_Anomaly_Atlas_v01.pdf"))
    assert b"(Proposed trenches and scout holes: schedule)" in atlas.read_bytes()

    phase_root = tmp_path / "phase11"
    products = magnetic_followup.write_phase11_products(phase_root, prefix, proposal)
    assert [path.relative_to(phase_root).as_posix() for path in products] == [
        f"01_Trench_Planning/{prefix}_Proposed_Magnetic_Trenches_v01.gpkg",
        f"01_Trench_Planning/{prefix}_Proposed_Magnetic_Trenches_v01.csv",
        f"04_Scout_Drilling/{prefix}_Proposed_Magnetic_Scout_Collars_v01.gpkg",
        f"04_Scout_Drilling/{prefix}_Proposed_Magnetic_Scout_Collars_v01.csv",
    ]
    assert fiona.listlayers(products[0]) == ["proposed_magnetic_trench"]
    assert fiona.listlayers(products[2]) == ["proposed_magnetic_collar", "proposed_magnetic_trace"]

    layers = magnetic_followup.map_layers(proposal)
    assert [layer.name for layer in layers] == [
        "Proposed trenches (magnetics only)",
        "Proposed scout holes (magnetics only)",
        "Proposed collars (magnetics only)",
    ]
    assert magnetic_followup.map_layers(None) == () and magnetic_followup.frames(None) == ()
    assert len(magnetic_followup.frames(proposal)) == 3
    notes = magnetic_followup.phase_notes(proposal)
    assert notes[0].startswith("magnetics-only proposal: 1 trench(es)")
    assert "drill readiness stays HOLD" in notes[0]

    # Quantities count both provenances; an absent side leaves the other untouched.
    trenches = proposal.trenches
    assert len(magnetic_followup.combined(None, trenches)) == 1
    assert len(magnetic_followup.combined(trenches.iloc[:0], trenches)) == 1
    assert magnetic_followup.combined(trenches, trenches.iloc[:0]) is trenches
    assert len(magnetic_followup.combined(trenches, trenches)) == 2


def test_a_pick_far_along_a_long_halo_still_sits_on_it():
    """The halo's centroid may be a kilometre away; what matters is the part's own plan extent."""

    parts = _parts(
        {
            "depth_to_top_m": 8.0,
            "strike_azimuth_deg": 90.0,  # east-west halo, 3 km long, 400 m wide
            "strike_length_m": 3000.0,
            "across_strike_width_m": 400.0,
            "centroid_easting_m": 5000.0,
            "centroid_northing_m": 5000.0,
            "top_easting_m": 6400.0,
            "top_northing_m": 5050.0,
        }
    )
    on_the_halo = _picks(("AN-001", 1, 3700.0, 5100.0, 500.0))  # 1.3 km west of the centroid
    beside_it = _picks(("AN-002", 1, 5000.0, 5700.0, 500.0))  # 500 m north of its edge

    trenches, notes = magnetic_followup.propose_trenches(on_the_halo, parts, _square())
    # The pick earns its trench; the halo's shallowest point, 2.7 km away, still earns its own.
    assert list(trenches["target_basis"]) == [
        magnetic_followup.BASIS_ANOMALY,
        magnetic_followup.BASIS_HALO,
    ]
    assert trenches.iloc[0]["anomaly_id"] == "AN-001" and notes == ()
    assert trenches.iloc[0]["azimuth_deg"] == 0.0  # across an east-west strike

    trenches, notes = magnetic_followup.propose_trenches(beside_it, parts, _square())
    # The halo's own trench is still drawn at its shallowest point; the pick earns none.
    assert list(trenches["target_basis"]) == [magnetic_followup.BASIS_HALO]
    assert len(notes) == 1 and notes[0].startswith("AN-002: no surface-reaching magnetisation")
    assert magnetic_followup._plan_excess(parts.to_dict("records")[0], 5000.0, 5700.0) == 500.0
    assert magnetic_followup._plan_excess(parts.to_dict("records")[0], 3700.0, 5100.0) == 0.0


def test_magnetic_lows_are_noted_not_trenched_and_round_halos_borrow_the_dominant_strike():
    import geopandas as gpd
    from shapely.geometry import Point

    parts = _parts(
        {  # the long halo that sets the dominant strike
            "depth_to_top_m": 8.0,
            "strike_azimuth_deg": 40.0,
            "strike_length_m": 1200.0,
            "centroid_easting_m": 6000.0,
            "centroid_northing_m": 6000.0,
            "top_easting_m": 6400.0,
            "top_northing_m": 6300.0,
        },
        {  # a small round shallow blob under a positive pick: no strike of its own
            "part": 2,
            "depth_to_top_m": 18.0,
            "strike_azimuth_deg": None,
            "elongation": 1.1,
            "strike_length_m": 86.0,
            "across_strike_width_m": 76.0,
            "centroid_easting_m": 1000.0,
            "centroid_northing_m": 1000.0,
            "top_easting_m": 1000.0,
            "top_northing_m": 1010.0,
        },
    )
    picks = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "anomaly_id": ["AN-001", "AN-002"],
            "rank": [1, 2],
            "footprint_m": [300.0, 300.0],
            "residual_tmi_nt": [210.0, -294.0],
            "polarity": ["positive", "negative"],
            "strength": ["moderate", "moderate"],
        },
        geometry=[Point(1020.0, 1030.0), Point(3000.0, 3000.0)],
        crs=f"EPSG:{EPSG}",
    )

    trenches, notes = magnetic_followup.propose_trenches(picks, parts, _square())

    by_id = {row["trench_id"]: row for row in trenches.to_dict("records")}
    first = trenches.iloc[0]
    assert first["anomaly_id"] == "AN-001" and first["trend_azimuth_deg"] == 40.0
    assert first["azimuth_deg"] == 130.0  # across the borrowed dominant strike
    assert first["trend_source"].startswith("dominant surface halo strike (40 deg)")
    assert "MT-02" in by_id and by_id["MT-02"]["trend_source"] == magnetic_followup.OWN_STRIKE
    assert len(notes) == 1
    assert notes[0].startswith("AN-002: magnetic low (-294 nT)") and "no trench" in notes[0]


def test_all_round_surface_halos_give_no_halo_trench():
    parts = _parts({"depth_to_top_m": 8.0, "strike_azimuth_deg": None, "elongation": 1.05})
    trenches, notes = magnetic_followup.propose_trenches(_picks(), parts, _square())
    assert trenches.empty and notes == ()
