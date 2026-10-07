"""Independent geometry and persistence contracts for magnetic scout proposals."""

import json
import math
from dataclasses import asdict
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.products import magnetic_followup as followup


def _parts(**overrides):
    row = {
        "body": "test_core",
        "part_id": "CORE-1",
        "part": 1,
        "quantity": "mvi_amplitude",
        "percentile": 97.0,
        "face_count": 500,
        "depth_to_top_m": 60.0,
        "strike_length_m": 400.0,
        "across_strike_width_m": 100.0,
        "vertical_extent_m": 200.0,
        "top_easting_m": 1000.0,
        "top_northing_m": 1000.0,
        "centroid_easting_m": 1000.0,
        "centroid_northing_m": 1000.0,
        "centroid_elevation_m": 1550.0,
        "ground_elevation_m": 1700.0,
        "strike_azimuth_deg": 0.0,
        "ply_path": None,
        "fit_status": "MVI FIT_TARGET_REACHED",
        "doi_state": "not_estimated",
        "decision_use": "eligible",
        "decision_basis": "Literal geometry fixture with a fitted model; vector depth support unassessed.",
    }
    return pd.DataFrame([{**row, **overrides}])


def _box_mesh(tmp_path):
    pv = pytest.importorskip("pyvista")
    path = tmp_path / "box.ply"
    pv.Box(bounds=(-10, 10, -10, 10, -150, -50)).triangulate().save(path)
    return path


@pytest.mark.parametrize(
    "start,end,expected",
    [
        ((0, 0, 0), (0, 0, -300), ((50.0, 150.0),)),
        ((0, 0, -100), (0, 0, -300), ((0.0, 50.0),)),
        ((0, 0, 0), (0, 0, -100), ((50.0, 100.0),)),
        ((0, 0, -75), (0, 0, -125), ((0.0, 50.0),)),
    ],
)
def test_closed_mesh_preserves_clipped_inside_intervals(tmp_path, start, end, expected):
    result = followup.hole_intercepts(_box_mesh(tmp_path), start, end)
    assert result.status == "HIT"
    np.testing.assert_allclose(result.intervals, expected, atol=1e-5)


def test_disconnected_solids_do_not_bridge_empty_space(tmp_path):
    pv = pytest.importorskip("pyvista")
    mesh = pv.Box(bounds=(-10, 10, -10, 10, -100, -50)).merge(
        pv.Box(bounds=(-10, 10, -10, 10, -250, -200))
    )
    path = tmp_path / "separate.ply"
    mesh.triangulate().save(path)
    result = followup.hole_intercepts(path, (0, 0, 0), (0, 0, -300))
    assert result.status == "HIT"
    np.testing.assert_allclose(result.intervals, [(50, 100), (200, 250)], atol=1e-5)


def test_long_interval_labels_point_to_complete_data_without_overflowing_atlas_columns():
    record = SimpleNamespace(
        intercept_status="HIT", target_intervals_m="[[100, 120], [180, 220], [250, 290]]"
    )
    assert followup.interval_label(record) == "3 spans (CSV)"
    assert json.loads(record.target_intervals_m) == [[100, 120], [180, 220], [250, 290]]


def test_ray_along_a_mesh_edge_does_not_claim_a_volume_intersection(tmp_path):
    result = followup.hole_intercepts(_box_mesh(tmp_path), (10, 10, 0), (10, 10, -300))
    assert result.status == "MISS" and result.intervals == ()


def test_mesh_miss_missing_and_bad_mesh_have_distinct_outcomes(tmp_path):
    path = _box_mesh(tmp_path)
    assert followup.hole_intercepts(path, (100, 0, 0), (100, 0, -300)).status == "MISS"
    assert followup.hole_intercepts(None, (0, 0, 0), (0, 0, -300)).status == "UNAVAILABLE"
    assert (
        followup.hole_intercepts(tmp_path / "absent.ply", (0, 0, 0), (0, 0, -300)).status
        == "UNAVAILABLE"
    )
    bad = tmp_path / "bad.ply"
    bad.write_text("invalid mesh", encoding="utf-8")
    assert followup.hole_intercepts(bad, (0, 0, 0), (0, 0, -300)).status == "ERROR"
    pv = pytest.importorskip("pyvista")
    pv.Plane().triangulate().save(bad)
    result = followup.hole_intercepts(bad, (0, 0, 1), (0, 0, -1))
    assert result.status == "ERROR" and not result.intervals


def test_torus_miss_never_becomes_a_projected_interval(tmp_path):
    pv = pytest.importorskip("pyvista")
    path = tmp_path / "torus.ply"
    pv.ParametricTorus(ringradius=200, crosssectionradius=30).translate(
        (1000, 1000, 1550)
    ).triangulate().save(path)
    parts = _parts(
        top_easting_m=1200.0, depth_to_top_m=120.0, strike_azimuth_deg=90.0, ply_path=str(path)
    )
    collars, _ = followup.propose_collars(parts, None, crs=32649)
    row = collars.iloc[0]
    assert pd.isna(row.target_intercept_from_m) and pd.isna(row.target_intercept_to_m)
    assert row.intercept_status == "MISS"
    assert json.loads(row.target_intervals_m) == []
    assert "miss" in row.intercept_basis.lower() and "no mesh" not in row.intercept_basis


@pytest.mark.parametrize("slope", [0.0, 0.5, -0.5, 2.0])
def test_scout_collar_and_aim_obey_analytical_terrain_plane(slope):
    def terrain(e, n):
        return 1700 + slope * (np.asarray(e) - 1000)

    collars, _ = followup.propose_collars(_parts(), None, crs=32649, terrain_of=terrain)
    row = collars.iloc[0]
    # z_ground = 1700 + slope*(x-1000), aim=(1000,1000,1595).
    reach = 105 / (math.tan(math.radians(60)) + slope)
    assert row.easting == pytest.approx(1000 - reach, abs=1e-3)
    assert row.rl_m == pytest.approx(1700 - slope * reach, abs=1e-3)
    assert row.aim_elevation_m == 1595
    distance = np.linalg.norm(
        np.array(
            [
                row.aim_easting - row.easting,
                row.aim_northing - row.northing,
                row.aim_elevation_m - row.rl_m,
            ]
        )
    )
    assert row.aim_downhole_m == pytest.approx(distance, abs=1e-3)
    dz = row.planned_depth_m * math.sin(math.radians(60))
    assert row.end_elevation_m == pytest.approx(row.rl_m - dz, abs=1e-8)


@pytest.mark.parametrize(
    "terrain",
    [
        lambda e, n: np.full(len(e), np.nan),
        lambda e, n: 1700 - 2 * (np.asarray(e) - 1000),
        lambda e, n: np.full(len(e), 1500.0),
    ],
)
def test_unresolved_terrain_never_falls_back_to_a_fictitious_collar(terrain):
    collars, notes = followup.propose_collars(_parts(), None, crs=32649, terrain_of=terrain)
    assert collars.empty
    assert any("collar" in note.lower() for note in notes)


def test_vertical_hole_can_reach_the_aim():
    collars, _ = followup.propose_collars(
        _parts(), None, crs=32649, settings=followup.ProposalSettings(dip_deg=-90)
    )
    row = collars.iloc[0]
    assert row.easting == pytest.approx(1000)
    assert row.aim_downhole_m == pytest.approx(105)


def test_collar_inside_decision_boundary_cannot_send_trace_across_an_exclusion():
    from shapely.geometry import Point, box

    boundary = box(800, 800, 1400, 1200).difference(box(985, 900, 995, 1100))
    unbounded, _ = followup.propose_collars(_parts(), None, crs=32649)
    assert boundary.covers(Point(unbounded.iloc[0].easting, unbounded.iloc[0].northing))
    collars, notes = followup.propose_collars(_parts(), boundary, crs=32649)
    assert collars.empty
    assert any("planned drill trace" in note for note in notes)


def test_undulating_terrain_uses_the_nearest_valid_collar():
    def terrain(e, n):
        distance = (1000 - np.asarray(e)) / 0.5
        return (
            1595
            + distance * math.sin(math.radians(60))
            + (60 - distance) * (120 - distance) * (180 - distance) / (60 * 120 * 180 / 105)
        )

    collars, _ = followup.propose_collars(_parts(), None, crs=32649, terrain_of=terrain)
    row = collars.iloc[0]
    assert row.aim_downhole_m == pytest.approx(60, abs=1e-3)
    assert row.easting == pytest.approx(970, abs=1e-3)


def test_planned_extension_cannot_emerge_above_the_terrain():
    def terrain(e, n):
        return 1700 - 20 * np.maximum(np.asarray(e) - 1000, 0)

    collars, notes = followup.propose_collars(_parts(), None, crs=32649, terrain_of=terrain)
    assert collars.empty
    assert any("terrain" in note for note in notes)


def test_disconnected_intervals_survive_proposal_serialization_and_rendering(tmp_path):
    pv = pytest.importorskip("pyvista")
    from mining_pipeline.core.spatial import vector_io

    origin = np.array([1000 - 105 / math.tan(math.radians(60)), 1000, 1700])
    vector = np.array([0.5, 0, -math.sin(math.radians(60))])
    mesh = pv.Cube(center=origin + 60 * vector, x_length=10, y_length=10, z_length=10).merge(
        pv.Cube(center=origin + 160 * vector, x_length=10, y_length=10, z_length=10)
    )
    mesh_path = tmp_path / "separated.ply"
    mesh.triangulate().save(mesh_path)
    collars, notes = followup.propose_collars(_parts(ply_path=str(mesh_path)), None, crs=32649)
    row = collars.iloc[0]
    intervals = json.loads(row.target_intervals_m)
    half = 5 / math.sin(math.radians(60))
    np.testing.assert_allclose(
        intervals, [[60 - half, 60 + half], [160 - half, 160 + half]], atol=0.001
    )
    assert pd.isna(row.target_intercept_from_m) and pd.isna(row.target_intercept_to_m)
    proposal = followup.FollowupProposal(
        followup._empty_frame(followup._trench_columns(), 32649),
        collars,
        followup.drill_traces(collars),
        notes,
    )
    followup._write_proposal_files(tmp_path, "T", proposal)
    loaded = followup.load_proposal(tmp_path, "T")
    assert loaded is not None
    reloaded = next(loaded.collars.itertuples())
    assert json.loads(reloaded.target_intervals_m) == intervals
    assert followup.interval_label(reloaded) == "54-66; 154-166"
    assert (
        "target_intervals_m"
        in (tmp_path / "T_Phase11_Magnetic_Proposed_Collars_v01.csv").read_text()
    )
    # An older row with no typed status cannot establish whether its span was a mesh hit.
    legacy = collars.drop(columns=["intercept_status", "target_intervals_m"])
    vector_io.write_layer(
        legacy, followup.proposal_path(tmp_path, "L"), layer=followup.COLLAR_LAYER
    )
    old = followup.load_proposal(tmp_path, "L")
    assert old is not None and old.collars.iloc[0].intercept_status == "LEGACY_UNVERIFIED"
    assert followup.interval_label(next(old.collars.itertuples())) == "unverified"


@pytest.mark.parametrize("mutation", ["partial", "unknown_version", "invalid_dip", "malformed"])
def test_invalid_serialized_settings_are_not_silently_defaulted(tmp_path, mutation):
    collars, _ = followup.propose_collars(_parts(), None, crs=32649)
    proposal = followup.FollowupProposal(
        followup._empty_frame(followup._trench_columns(), 32649),
        collars,
        followup.drill_traces(collars),
    )
    followup._write_proposal_files(tmp_path, "T", proposal)
    path = tmp_path / f"T{followup.PROPOSAL_SUFFIX}.json"
    document = json.loads(path.read_text())
    if mutation == "partial":
        document["settings"].pop("dip_deg")
    elif mutation == "unknown_version":
        document["format_version"] = "999"
    elif mutation == "invalid_dip":
        document["settings"]["dip_deg"] = 0
    path.write_text("not JSON" if mutation == "malformed" else json.dumps(document))
    loaded = followup.load_proposal(tmp_path, "T")
    assert loaded is not None and loaded.settings is None


@pytest.mark.parametrize("dip", [0.0, 10.0, -100.0, float("nan")])
def test_non_downward_dip_is_rejected(dip):
    with pytest.raises(ValueError):
        followup.ProposalSettings(dip_deg=dip)


def test_modelled_target_unit_uses_the_explicit_aim_xyz(monkeypatch):
    import geopandas as gpd
    from shapely.geometry import Point

    from mining_pipeline.core.geology import geological_model

    collars = gpd.GeoDataFrame(
        {
            "rl_m": [1700.0],
            "aim_depth_m": [105.0],
            "aim_easting": [1200.0],
            "aim_northing": [1000.0],
            "aim_elevation_m": [1595.0],
        },
        geometry=[Point(900, 1000)],
        crs=32649,
    )  # ty: ignore[no-matching-overload]
    calls = []

    def lookup(x, y, z):
        calls.extend(zip(x, y, z, strict=True))
        return [
            SimpleNamespace(code="EAST" if xx > 1000 and zz < 1600 else "WEST")
            for xx, zz in zip(x, z, strict=True)
        ]

    monkeypatch.setattr(geological_model, "unit_lookup", lambda _: lookup)
    # A model without alternative-assumption scenarios has nothing to compare the aim against.
    monkeypatch.setattr(
        geological_model, "scenario_lookup", lambda _: lambda x, y, z: [[] for _ in x]
    )
    result = followup._with_modelled_units(collars, object())
    assert result.iloc[0].modelled_unit_target == "EAST"
    assert calls[-1] == (1200.0, 1000.0, 1595.0)
    legacy = followup._with_modelled_units(collars.drop(columns="aim_elevation_m"), object())
    assert legacy.iloc[0].modelled_unit_target == ""


def test_all_proposal_settings_round_trip_and_missing_metadata_is_unavailable(tmp_path):
    settings = followup.ProposalSettings(
        surface_tolerance_m=15.0,
        halo_search_m=350.0,
        trench_spacing_m=280.0,
        trench_min_m=50.0,
        trench_max_m=190.0,
        min_halo_strike_length_m=90.0,
        dip_deg=-45.0,
        max_holes=3,
        max_target_depth_m=180.0,
        merge_distance_m=240.0,
        hole_through_m=80.0,
        hole_min_m=140.0,
        hole_max_m=340.0,
        min_core_faces=90,
    )
    collars, notes = followup.propose_collars(_parts(), None, settings, crs=32649)
    proposal = followup.FollowupProposal(
        followup._empty_frame(followup._trench_columns(), 32649),
        collars,
        followup.drill_traces(collars),
        notes,
        settings,
    )
    followup._write_proposal_files(tmp_path, "T", proposal)
    loaded = followup.load_proposal(tmp_path, "T")
    assert loaded is not None and loaded.settings is not None
    assert asdict(loaded.settings) == asdict(settings)
    assert loaded.collars.iloc[0].intercept_status == "UNAVAILABLE"
    summary = tmp_path / f"T{followup.PROPOSAL_SUFFIX}.json"
    summary.unlink()
    legacy = followup.load_proposal(tmp_path, "T")
    assert legacy is not None and legacy.settings is None
    assert any(
        "settings" in note.lower() and "unavailable" in note.lower() for note in legacy.notes
    )
