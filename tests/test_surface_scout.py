import json
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest
from shapely.geometry import LineString, box

from mining_pipeline.core.drilling.contracts import Rig, Settings
from mining_pipeline.core.drilling.planning import directions
from mining_pipeline.core.drilling.surface_scout import plan_surface_scout_holes


def _chemistry():
    rows = []
    for index in range(60):
        rows.append((f"background-{index:02}", 500000 + index * 40, 5400000, 20 + index % 11))
    for cluster in range(6):
        for offset in range(3):
            rows.append(
                (
                    f"screen-{cluster}-{offset}",
                    500000 + cluster * 450 + offset * 10,
                    5400500,
                    400 + offset * 10,
                )
            )
    return pd.DataFrame(
        [
            {
                "sample_id": sample,
                "easting": easting,
                "northing": northing,
                "element": "Cu",
                "method": "pxrf",
                "unit": "ppm",
                "value_ppm": value,
                "censored": False,
                "over_limit": False,
                "detection_limit_ppm": np.nan,
                "population": "one instrument soil",
                "qaqc": json.dumps({"instrument": "Bruker", "control_kind": "field"}),
                "source_id": "original-source",
                "source_contract_fingerprint": "diagnostic-source-contract",
                "original_record_locator": json.dumps({"sample_id": sample}),
                "decision_use": "diagnostic_only",
                "processing_crs": "EPSG:32649",
            }
            for sample, easting, northing, value in rows
        ]
    )


def _assumptions():
    return {
        "screening_use": "relative_field_screening",
        "target_depth_below_surface_m": 80,
        "planned_length_m": 200,
        "target_depth_basis": "explicit test scenario; no observed target depth",
        "azimuth_basis": "declared grid-north geometry scenario, not observed structure",
        "inclination_basis": "declared 60-degree scout scenario, not geological orientation",
        "terrain_basis": "synthetic flat display terrain for analytical geometry verification",
        "vertical_datum": "unknown",
        "allowed_azimuths_deg": [0],
        "inclinations_deg": [60],
        "population_groups": {
            "one instrument soil": {
                "instrument": "Bruker",
                "sample_family": "soil",
                "sample_family_basis": "analytical fixture soil declaration",
                "routine_role": "field",
                "routine_role_basis": "analytical fixture is routine; no controls",
            }
        },
    }


def _plan(
    chemistry=None,
    *,
    assumptions=None,
    terrain=None,
    boundary=None,
    settings=None,
    rigs=None,
    committed=(),
):
    return plan_surface_scout_holes(
        _chemistry() if chemistry is None else chemistry,
        terrain=terrain or (lambda e, n: np.full(np.broadcast_arrays(e, n)[0].shape, 1000.0)),
        boundary=box(499000, 5399000, 504000, 5402000) if boundary is None else boundary,
        epsg=32649,
        rigs=[Rig("declared rig", {"HQ": 300}, 500)] if rigs is None else rigs,
        settings=replace(Settings(), seed_spacing_m=100) if settings is None else settings,
        assumptions=_assumptions() if assumptions is None else assumptions,
        committed_holes=committed,
    )


def test_conceptual_scout_keeps_measurements_and_subsurface_assumptions_separate():
    chemistry = _chemistry()
    original = chemistry.copy(deep=True)
    holes, candidates, profiles, rejected = _plan(chemistry)
    pd.testing.assert_frame_equal(chemistry, original)
    assert len(holes) == len(candidates) == 6
    assert holes.stage.tolist() == ["INITIAL"] * 3 + ["RESERVE"] * 3
    assert holes.readiness.eq("HOLD").all()
    assert holes.decision_use.eq("diagnostic_only").all()
    assert holes.approval_status.eq("not_approved").all()
    assert holes.evidence_role.eq("design_assumption").all()
    assert holes.screening_support_samples.eq(3).all()
    assert holes.screening_support_stations.eq(3).all()
    assert (
        holes[
            [
                "rl_m",
                "aim_elevation_m",
                "end_elevation_m",
                "target_intercept_from_m",
                "target_intercept_to_m",
                "model_dip_deg",
                "model_strike_deg",
            ]
        ]
        .isna()
        .all()
        .all()
    )
    assert not rejected
    assert all("no subsurface target" in rationale for rationale in holes.target_rationale)
    for row in holes.to_dict("records"):
        profile = profiles[row["candidate_id"]]
        np.testing.assert_array_equal(profile.downhole_m.iloc[[0, -1]], [0, 200])
        np.testing.assert_allclose(
            profile[["easting", "northing", "elevation_m"]].to_numpy(),
            np.array([row["easting"], row["northing"], 1000])
            + profile.downhole_m.to_numpy()[:, None] * directions(0, 60),
            rtol=0,
            atol=1e-9,
        )
        assert profile.elevation_role.eq("design_assumption").all()
        assert profile.elevation_m.le(1000).all()
        assert box(499000, 5399000, 504000, 5402000).covers(
            LineString(profile[["easting", "northing"]].to_numpy())
        )
        assert row["azimuth_true_deg"] == pytest.approx(row["meridian_convergence_deg"] % 360)
        assert row["vertical_drop_m"] == pytest.approx(100 * np.sqrt(3))


def test_copied_exports_repeated_analytes_and_input_order_do_not_change_ranking():
    original = _chemistry()
    baseline = _plan(original)
    copied = original.assign(
        source_id="copied-export", source_contract_fingerprint="copied-contract"
    )
    repeated = pd.concat([original, copied, original]).sample(frac=1, random_state=42)
    current = _plan(repeated)
    columns = [
        "candidate_id",
        "drill_hole_id",
        "easting",
        "northing",
        "search_utility",
        "screening_support_samples",
        "screening_support_sample_ids",
    ]
    pd.testing.assert_frame_equal(baseline[0][columns], current[0][columns])
    candidate_columns = [column for column in columns if column != "drill_hole_id"]
    pd.testing.assert_frame_equal(baseline[1][candidate_columns], current[1][candidate_columns])


@pytest.mark.parametrize("column", ["value_ppm", "easting", "censored"])
def test_conflicting_copied_measurements_require_source_resolution(column):
    original = _chemistry()
    duplicate = original.iloc[[-1]].copy()
    duplicate[column] = True if column == "censored" else duplicate[column] + 1
    with pytest.raises(ValueError, match="conflicting copied screening"):
        _plan(pd.concat([original, duplicate]))


@pytest.mark.parametrize(
    "qa",
    [
        {"instrument": "Bruker", "control_kind": "CRM"},
        {"instrument": "Vanta", "control_kind": "field"},
    ],
)
def test_controls_and_other_instruments_cannot_supply_positive_support(qa):
    chemistry = _chemistry()
    chemistry.loc[chemistry.sample_id.str.startswith("screen"), "qaqc"] = json.dumps(qa)
    holes, _, _, rejected = _plan(chemistry)
    assert holes.empty
    assert rejected and any("enough independent" in record["reason"] for record in rejected)


@pytest.mark.parametrize(
    "column,value", [("unit", "unknown"), ("decision_use", "excluded"), ("over_limit", True)]
)
def test_excluded_or_unknown_scale_and_right_censored_records_cannot_rank_sites(column, value):
    chemistry = _chemistry()
    chemistry.loc[chemistry.sample_id.str.startswith("screen"), column] = value
    holes, _, _, rejected = _plan(chemistry)
    assert holes.empty and rejected


def test_unknown_detection_bounds_do_not_become_positive_or_zero_measurements():
    chemistry = _chemistry()
    mask = chemistry.sample_id.str.startswith("screen")
    chemistry.loc[mask, "censored"] = True
    chemistry.loc[mask, "value_ppm"] = np.nan
    holes, _, _, rejected = _plan(chemistry)
    assert holes.empty and rejected
    assert chemistry.loc[mask, "value_ppm"].isna().all()


@pytest.mark.parametrize("gap", [np.nan, 700.0])
def test_full_path_unknown_terrain_or_air_crossing_rejects_scenarios(gap):
    def terrain(e, n):
        return np.where((n > 5400480) & (n < 5400490), gap, 1000.0)

    holes, candidates, _, rejected = _plan(terrain=terrain)
    assert holes.empty and candidates.empty
    assert any("full-path containment" in record["reason"] for record in rejected)


def test_collar_and_toe_must_both_be_contained():
    holes, candidates, _, rejected = _plan(boundary=box(499000, 5399000, 504000, 5400530))
    assert holes.empty and candidates.empty
    assert rejected


def test_rig_capacity_uses_assumed_length_and_rope_limit():
    with pytest.raises(ValueError, match="no declared rig"):
        _plan(rigs=[Rig("too short", {"HQ": 300}, 190)])


@pytest.mark.parametrize(
    "field", ["screening_use", "target_depth_basis", "terrain_basis", "population_groups"]
)
def test_no_implicit_screening_or_subsurface_declaration(field):
    assumptions = _assumptions()
    del assumptions[field]
    with pytest.raises(ValueError, match="requires|requires declared"):
        _plan(assumptions=assumptions)


def test_committed_ids_and_physical_spacing_are_respected():
    initial = _plan()[0]
    committed = initial.iloc[[0]].to_dict("records")
    holes, _, _, _ = _plan(committed=committed)
    assert len(holes) == 5
    assert holes.drill_hole_id.tolist() == [f"DDH-{index:02}" for index in range(2, 7)]
    for row in holes.to_dict("records"):
        assert (
            np.linalg.norm(
                np.array([row["easting"], row["northing"]])
                - initial.iloc[0][["easting", "northing"]].to_numpy(float)
            )
            >= 250
        )


def test_group_fields_do_not_merge_instrument_backgrounds():
    chemistry = _chemistry()
    second = chemistry.assign(
        population="second instrument soil",
        sample_id=lambda frame: "second-" + frame.sample_id,
        qaqc=json.dumps({"instrument": "Vanta", "control_kind": "field"}),
        value_ppm=lambda frame: frame.value_ppm * 100,
    )
    assumptions = _assumptions()
    assumptions["population_groups"]["second instrument soil"] = {
        **assumptions["population_groups"]["one instrument soil"],
        "instrument": "Vanta",
    }
    holes, _, _, _ = _plan(pd.concat([chemistry, second]), assumptions=assumptions)
    assert len(holes) == 6
    assert holes.screening_support_stations.eq(3).all()
    metadata = json.loads(holes.iloc[0].source_scientific_metadata)
    fences = [record for record in metadata["screening_thresholds"] if record["element"] == "Cu"]
    assert len(fences) == 2
    assert fences[1]["fence_ppm"] / fences[0]["fence_ppm"] == pytest.approx(100)


def test_conflicting_processing_crs_cannot_place_canonical_records_in_wrong_zone():
    chemistry = _chemistry().assign(processing_crs="EPSG:4326")
    with pytest.raises(ValueError, match="processing CRS differs"):
        _plan(chemistry)


def test_recorded_matrix_conflict_cannot_be_overwritten_by_a_population_declaration():
    chemistry = _chemistry()
    chemistry.loc[chemistry.sample_id.str.startswith("screen"), "qaqc"] = json.dumps(
        {"instrument": "Bruker", "control_kind": "field", "sample_family": "rock"}
    )
    holes, _, _, rejected = _plan(chemistry)
    assert holes.empty and any("matrix" in record["reason"] for record in rejected)


def test_copied_export_aliases_remain_traceable_after_deduplication():
    original = _chemistry()
    copied = original.assign(
        source_id="copied-export", source_contract_fingerprint="copied-contract"
    )
    holes, _, _, _ = _plan(pd.concat([original, copied]))
    records = json.loads(holes.iloc[0].source_scientific_metadata)["original_records"]
    assert {record["source_id"] for record in records} == {"original-source", "copied-export"}


def test_collar_solver_agrees_with_an_independent_affine_terrain_solution():
    gradient = 0.1

    def terrain(e, n):
        return 1000 + gradient * (np.asarray(n) - 5400500)

    holes, _, profiles, _ = _plan(
        terrain=terrain, settings=replace(Settings(), initial_holes=1, reserve_holes=0)
    )
    row = holes.iloc[0]
    aim_depth = 80
    measured_depth_to_aim = aim_depth / (np.sin(np.radians(60)) + gradient * np.cos(np.radians(60)))
    expected_northing = round(row.aim_northing - measured_depth_to_aim * np.cos(np.radians(60)))
    assert row.northing == expected_northing
    assert row.display_rl_m == pytest.approx(terrain([row.easting], [row.northing])[0])
    assert row.terrain_slope_deg == pytest.approx(np.degrees(np.arctan(gradient)))
    profile = profiles[row.candidate_id]
    assert np.all(profile.elevation_m <= terrain(profile.easting, profile.northing) + 1e-6)
