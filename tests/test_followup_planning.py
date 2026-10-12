"""Follow-up execution geometry: orientation rule, gate honesty, quantities."""

from __future__ import annotations

import geopandas as gpd
import pandas as pd
import pytest
from shapely.geometry import Point, Polygon

from mining_pipeline.core.interpretation import followup_planning as fp
from mining_pipeline.phases.phase11_followup import Phase11Followup


def _targets() -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        [
            {
                "target_id": "BUD-TGT-0001",
                "decision": "GO",
                "final_rank": 1,
                "mineralized_observations": 5,
                "samples_inside": 4,
                "assayed_samples_inside": 4,
                "geology_score": 15.0,
                "structure_score": 10.0,
                "trench_candidate_inside": True,
                "geometry": Polygon([(0, 0), (1000, 0), (1000, 400), (0, 400)]),
            },
            {
                "target_id": "BUD-TGT-0002",
                "decision": "CONDITIONAL_GO",
                "final_rank": 2,
                "mineralized_observations": 0,
                "samples_inside": 0,
                "assayed_samples_inside": 0,
                "geology_score": 15.0,
                "structure_score": 0.0,
                "trench_candidate_inside": False,
                "geometry": Polygon([(2000, 0), (2600, 0), (2600, 400), (2000, 400)]),
            },
            {
                "target_id": "BUD-TGT-0003",
                "decision": "NO_GO",
                "final_rank": 3,
                "mineralized_observations": 0,
                "samples_inside": 0,
                "assayed_samples_inside": 0,
                "geology_score": 0.0,
                "structure_score": 0.0,
                "trench_candidate_inside": False,
                "geometry": Polygon([(4000, 0), (4400, 0), (4400, 400), (4000, 400)]),
            },
        ],
        geometry="geometry",
        crs="EPSG:32647",
    )


def _corridors() -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        [
            {
                "corridor_id": "COR-01",
                "element_suite": "Cu, As",
                "max_class": "very_strong",
                "sample_count": 5,
                "orientation_deg": 0.0,  # north-south trend
                "length_m": 400.0,
                "width_m": 80.0,
                "open_north": True,
                "open_south": False,
                "open_east": False,
                "open_west": False,
                "geometry": Point(500, 200).buffer(150),
            },
            {
                "corridor_id": "COR-02",
                "element_suite": "Pb",
                "max_class": "strong",
                "sample_count": 3,
                "orientation_deg": 45.0,
                "length_m": 200.0,
                "width_m": 50.0,
                "open_north": False,
                "open_south": False,
                "open_east": False,
                "open_west": False,
                # Sits inside the NO_GO target: must never earn a trench.
                "geometry": Point(4200, 200).buffer(100),
            },
        ],
        geometry="geometry",
        crs="EPSG:32647",
    )


def _boundary():
    return Polygon([(-1000, -1000), (6000, -1000), (6000, 2000), (-1000, 2000)])


def test_trenches_cross_the_trend_and_skip_no_go_ground():
    trenches = fp.propose_trenches(_corridors(), _targets(), _boundary())
    assert len(trenches) == 1
    trench = trenches.iloc[0]
    assert trench["target_id"] == "BUD-TGT-0001"
    # North-south trend -> east-west trench.
    assert trench["azimuth_deg"] == pytest.approx(90.0)
    assert trench["crossing_angle_deg"] == 90.0
    assert trench["length_m"] == pytest.approx(120.0)  # 1.5 x width, above the floor
    assert trench["hse_risk"] == fp.UNVERIFIED
    assert trench["approval_status"] == fp.PENDING_APPROVAL


def test_survey_lines_cross_the_target_trend_and_respect_decisions():
    ip_lines = fp.propose_survey_lines(
        _targets(),
        _boundary(),
        kind="IP",
        line_spacing_m=200.0,
        maximum_lines=3,
        decisions=("GO",),
    )
    assert set(ip_lines["target_id"]) == {"BUD-TGT-0001"}
    assert len(ip_lines) == 3
    # Target trend is east-west (long axis), so lines run north-south.
    assert all(abs(azimuth - 0.0) < 1e-6 for azimuth in ip_lines["azimuth_deg"] % 180)
    magnetics = fp.propose_survey_lines(
        _targets(),
        _boundary(),
        kind="MAG",
        line_spacing_m=100.0,
        maximum_lines=5,
        decisions=("GO", "CONDITIONAL_GO"),
    )
    assert set(magnetics["target_id"]) == {"BUD-TGT-0001", "BUD-TGT-0002"}


def test_infill_covers_open_corridors_with_qc_slots():
    infill = fp.propose_infill_points(_corridors(), _targets(), _boundary())
    assert len(infill)
    assert set(infill["corridor_id"]) == {"COR-01"}
    qc = infill[infill["qaqc_type"] != ""]
    assert len(qc) == len(infill) // 20


def test_collars_stand_off_and_stay_unapproved():
    targets = _targets()
    trenches = fp.propose_trenches(_corridors(), targets, _boundary())
    collars = fp.propose_drill_collars(trenches, targets, _boundary())
    assert len(collars) == 1
    collar = collars.iloc[0]
    assert collar["target_id"] == "BUD-TGT-0001"
    assert collar["dip_deg"] == -60.0
    assert 150.0 <= collar["planned_depth_m"] <= 250.0
    assert collar["permit_status"] == fp.PENDING_APPROVAL
    assert "PROPOSED" in collar["decision"]
    traces = fp.drill_traces(collars)
    assert len(traces) == 1 and traces.iloc[0].geometry.length > 0


def test_readiness_never_reads_drill_ready_before_the_ground_work():
    matrix = fp.readiness_matrix(_targets())
    assert set(matrix["target_id"]) == {"BUD-TGT-0001", "BUD-TGT-0002"}
    by_target = matrix.set_index("target_id")
    assert by_target.loc["BUD-TGT-0001", "drill_readiness"] == "CONDITIONAL_DRILL"
    assert by_target.loc["BUD-TGT-0002", "drill_readiness"] == "HOLD"
    assert (matrix["trench_complete"] == "PENDING").all()
    assert (matrix["permit"] == "PENDING").all()
    assert not (matrix["drill_readiness"] == "DRILL_READY").any()


def test_work_quantities_preserve_measured_design_quantities_and_dependencies():
    targets = _targets()
    trenches = fp.propose_trenches(_corridors(), targets, _boundary())
    ip_lines = fp.propose_survey_lines(
        targets,
        _boundary(),
        kind="IP",
        line_spacing_m=200.0,
        maximum_lines=3,
        decisions=("GO",),
    )
    magnetics = fp.propose_survey_lines(
        targets,
        _boundary(),
        kind="MAG",
        line_spacing_m=100.0,
        maximum_lines=5,
        decisions=("GO", "CONDITIONAL_GO"),
    )
    infill = fp.propose_infill_points(_corridors(), targets, _boundary())
    collars = fp.propose_drill_collars(trenches, targets, _boundary())
    quantities = fp.work_quantities(trenches, ip_lines, magnetics, infill, collars)
    by_type = quantities.set_index("work_type")
    assert by_type.loc["trench_excavation", "quantity"] == pytest.approx(120.0)
    assert by_type.loc["scout_drilling", "sequence"] == 4
    assert set(quantities.columns) == {"sequence", "work_type", "quantity", "unit", "dependency"}
    assert "trench_excavation" in str(by_type.loc["scout_drilling", "dependency"])


def test_proposals_are_clipped_or_filtered_to_boundary():
    targets = _targets()
    boundary = Polygon([(100, 50), (900, 50), (900, 350), (100, 350)])
    lines = fp.propose_survey_lines(
        targets,
        boundary,
        kind="IP",
        line_spacing_m=200.0,
        maximum_lines=3,
        decisions=("GO",),
    )
    infill = fp.propose_infill_points(_corridors(), targets, boundary)
    assert len(lines)
    assert lines.geometry.covered_by(boundary).all()
    assert infill.geometry.covered_by(boundary).all()


def test_survey_lines_are_topologically_inside_a_skewed_boundary():
    targets = _targets().iloc[[0]].copy()
    targets.geometry = [Point(322_700, 5_091_400).buffer(1_500, quad_segs=64)]
    boundary = Polygon(
        [
            (322_000.123456, 5_090_000.111111),
            (324_000.987654, 5_090_500.333333),
            (323_500.222222, 5_093_000.777777),
            (321_500.444444, 5_092_500.555555),
        ]
    )

    lines = fp.propose_survey_lines(
        targets,
        boundary,
        kind="IP",
        line_spacing_m=200.0,
        maximum_lines=10,
        decisions=("GO",),
    )

    assert len(lines) == 10
    assert lines.geometry.covered_by(boundary).all()


def test_phase11_product_contract_follows_available_proposal_evidence():
    phase = Phase11Followup()
    phase.omit_required_products(
        "Proposed trench locations",
        "Proposed geophysics lines",
    )

    labels = {requirement.label for requirement in phase.required_products}
    assert "Proposed trench locations" not in labels
    assert "Proposed geophysics lines" not in labels
    assert "Work quantities" in labels
    assert "Drill collar table" in labels
    assert "Execution-planning QGIS project" in labels

    advancing = Phase11Followup()
    assert advancing.required_products == Phase11Followup.required_products


def test_no_corridor_empty_schema_does_not_break_collar_generation():
    targets = _targets()
    trenches = fp.empty_trenches(targets.crs)
    assert "target_id" in trenches.columns
    collars = fp.propose_drill_collars(trenches, targets, _boundary())
    assert collars.empty
    assert "target_id" in collars.columns
    assert fp.drill_traces(collars).empty


@pytest.mark.parametrize("dip", [-45.0, -60.0, -75.0])
def test_the_downhole_intercept_crosses_the_assumed_body_at_the_holes_own_dip(dip):
    """Both ends of the interval are where the hole enters and leaves the assumed slab.

    The slab is the provisional body: a vertical plane spanning the anomaly's horizontal width
    ahead of the stand-off. Its crossing is measured here geometrically, in the hole's section.
    """

    import math

    from shapely.geometry import LineString, box

    standoff, trench_length = 50.0, 60.0
    width = trench_length / 1.5
    trenches = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        [
            {
                "trench_id": "TR-01",
                "target_id": "BUD-TGT-0001",
                "priority": 1,
                "azimuth_deg": 90.0,
                "length_m": trench_length,
                "reason_for_trench": "test",
                "expected_mineralization": "test",
                "geometry": LineString([(470.0, 200.0), (530.0, 200.0)]),
            }
        ],
        geometry="geometry",
        crs="EPSG:32647",
    )
    big = Polygon([(-5000, -5000), (5000, -5000), (5000, 5000), (-5000, 5000)])
    collars = fp.propose_drill_collars(trenches, _targets(), big, dip_deg=dip, standoff_m=standoff)
    assert len(collars) == 1
    planned = float(collars["planned_depth_m"].iloc[0])
    collar = collars.iloc[0]

    # Section coordinates: horizontal distance ahead of the collar, and depth below it.
    angle = math.radians(abs(dip))
    hole = LineString([(0.0, 0.0), (5000 * math.cos(angle), -5000 * math.sin(angle))])
    crossing = hole.intersection(box(standoff, -10_000, standoff + width, 0.0))
    entry, exit_ = sorted(hole.project(point) for point in map(Point, crossing.coords))

    assert collar["target_intercept_from_m"] == pytest.approx(round(entry), abs=0.5)
    assert collar["target_intercept_to_m"] == pytest.approx(round(min(exit_, planned)), abs=0.5)
    assert bool(collar["target_intercept_truncated"]) == (exit_ > planned)
    assert ("continues past the planned end" in fp.intercept_description(collar)) == (
        exit_ > planned
    )


def test_a_steep_scout_hole_that_stops_before_the_body_has_no_intercept():
    from shapely.geometry import LineString

    trenches = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        [
            {
                "trench_id": "TR-01",
                "target_id": "BUD-TGT-0001",
                "priority": 1,
                "azimuth_deg": 90.0,
                "length_m": 60.0,
                "reason_for_trench": "test",
                "expected_mineralization": "test",
                "geometry": LineString([(470.0, 200.0), (530.0, 200.0)]),
            }
        ],
        geometry="geometry",
        crs="EPSG:32647",
    )
    big = Polygon([(-5000, -5000), (5000, -5000), (5000, 5000), (-5000, 5000)])
    collars = fp.propose_drill_collars(trenches, _targets(), big, dip_deg=-80.0)
    collar = collars.iloc[0]
    assert pd.isna(collar["target_intercept_from_m"])
    assert pd.isna(collar["target_intercept_to_m"])
    assert collar["target_intercept_status"] == "NO_INTERSECTION"
    assert "does not reach" in fp.intercept_description(collar)


@pytest.mark.parametrize(
    "dip,standoff", [(0.0, 50.0), (5.0, 50.0), (-90.0, 50.0), (float("nan"), 50.0), (-60.0, -1.0)]
)
def test_scout_design_rejects_invalid_dips_and_standoffs(dip, standoff):
    with pytest.raises(ValueError):
        fp.propose_drill_collars(
            fp.empty_trenches(_targets().crs),
            _targets(),
            _boundary(),
            dip_deg=dip,
            standoff_m=standoff,
        )


@pytest.mark.parametrize("exclusion", ["diagnostic_only", "unsupported", "canonical_quality"])
def test_explicit_diagnostic_go_target_cannot_generate_designs_or_positive_readiness(exclusion):
    targets = _targets().iloc[[0]].copy()
    legacy_trenches = fp.propose_trenches(_corridors(), targets, _boundary())
    if exclusion == "canonical_quality":
        targets["canonical_quality"] = [{"decision_qualification": "unsupported"}]
    else:
        targets["decision_use"] = exclusion
    proposed = {
        "trenches": fp.propose_trenches(_corridors(), targets, _boundary()),
        "survey": fp.propose_survey_lines(
            targets, _boundary(), kind="IP", line_spacing_m=200, maximum_lines=3
        ),
        "infill": fp.propose_infill_points(_corridors(), targets, _boundary()),
        "collars": fp.propose_drill_collars(legacy_trenches, targets, _boundary()),
    }
    assert {name: frame.empty for name, frame in proposed.items()} == dict.fromkeys(proposed, True)
    readiness = fp.readiness_matrix(targets)
    assert not readiness.drill_readiness.isin(["CONDITIONAL_DRILL", "DRILL_READY"]).any()


def test_eligible_followup_design_retains_distinct_source_uncertainty_and_support(tmp_path):
    import json

    targets = _targets().iloc[[0]].copy()
    target_metadata = {
        "source_id": "target-source",
        "acquisition_id": "soil-campaign",
        "uncertainty": {"kind": "absolute_bound", "value": 2.0, "unit": "ppm"},
        "native_support": {"kind": "point", "resolution_m": 25.0},
    }
    targets["decision_use"] = "eligible"
    targets["role"] = "interpretation"
    targets["scientific_metadata"] = [target_metadata]
    corridors = _corridors().iloc[[0]].copy()
    corridor_metadata = {
        "source_id": "corridor-source",
        "acquisition_id": "structural-map",
        "uncertainty": {"kind": "absolute_bound", "value": 5.0, "unit": "m"},
        "support_mask": [True, False, True],
    }
    corridors["decision_use"] = "eligible"
    corridors["scientific_metadata"] = [corridor_metadata]
    trenches = fp.propose_trenches(corridors, targets, _boundary())
    collars = fp.propose_drill_collars(trenches, targets, _boundary())
    traces = fp.drill_traces(collars)
    expected = {"target": target_metadata, "corridor": corridor_metadata}
    for frame in (trenches, collars, traces):
        row = frame.iloc[0]
        context = json.loads(row["source_context_json"])
        assert context[0]["metadata"]["role"] == "interpretation"
        assert {
            item["kind"]: item["metadata"]["scientific_metadata"] for item in context
        } == expected
        assert row["role"] == "planned_design"
        assert row["qualification_state"] == "qualified_evidence"
        assert row["decision_use"] == "eligible"
        assert json.loads(row["design_assumptions_json"])
    assert (
        json.loads(collars.iloc[0]["design_assumptions_json"])["target_geometry_basis"]
        == "Assumed vertical slab inferred from trench plan width; no measured subsurface body."
    )
    output = tmp_path / "proposals.gpkg"
    traces.to_file(output, layer="proposed_trace", driver="GPKG")
    restored = gpd.read_file(output, layer="proposed_trace")
    assert restored.iloc[0]["source_context_json"] == traces.iloc[0]["source_context_json"]
    survey = fp.propose_survey_lines(
        targets, _boundary(), kind="IP", line_spacing_m=200, maximum_lines=3
    )
    infill = fp.propose_infill_points(corridors, targets, _boundary())
    for frame, kinds in ((survey, {"target"}), (infill, {"target", "corridor"})):
        assert len(frame)
        assert set(frame.role) == {"planned_design"}
        contexts = json.loads(frame.iloc[0]["source_context_json"])
        assert {item["kind"] for item in contexts} == kinds
        assert contexts[0]["metadata"]["scientific_metadata"] == target_metadata


def test_legacy_handoff_is_explicit_and_duplicate_indices_do_not_bypass_exclusion():
    targets = _targets().iloc[[0, 1]].copy()
    targets.index = [7, 7]
    targets["decision_use"] = [pd.NA, "diagnostic_only"]
    survey = fp.propose_survey_lines(
        targets,
        _boundary(),
        kind="MAG",
        line_spacing_m=100,
        maximum_lines=3,
        decisions=("GO", "CONDITIONAL_GO"),
    )
    assert set(survey.target_id) == {"BUD-TGT-0001"}
    assert set(survey.qualification_state) == {"legacy_staged_handoff"}
    assert set(survey.role) == {"planned_design"}


def test_explicit_corridor_trench_and_collar_exclusions_remain_enforced():
    targets = _targets().iloc[[0]].copy()
    corridors = _corridors().iloc[[0]].copy()
    trenches = fp.propose_trenches(corridors, targets, _boundary())
    collars = fp.propose_drill_collars(trenches, targets, _boundary())
    corridors["scientific_metadata"] = [{"qualification": {"decision_use": "diagnostic_only"}}]
    assert fp.propose_trenches(corridors, targets, _boundary()).empty
    assert fp.propose_infill_points(corridors, targets, _boundary()).empty
    trenches["decision_use"] = "unsupported"
    assert fp.propose_drill_collars(trenches, targets, _boundary()).empty
    collars["planning_excluded"] = True
    assert fp.drill_traces(collars).empty


@pytest.mark.parametrize("as_json", [False, True])
def test_inline_canonical_quality_exclusion_overrides_go(as_json):
    import json

    from mining_pipeline.core.datasets.scientific_contract import (
        HashedAsset,
        QualityDeclaration,
        ScientificDatasetContract,
        ScientificProvenance,
    )

    contract = ScientificDatasetContract(
        family="target_inputs",
        representation="vector",
        evidence_kind="interpretation",
        quality=QualityDeclaration(decision_qualification="diagnostic_only"),
        provenance=ScientificProvenance(
            source_id="a" * 64,
            source_components=(HashedAsset(name="input", sha256="b" * 64),),
            payloads=(HashedAsset(name="targets", sha256="c" * 64),),
        ),
    )
    targets = _targets().iloc[[0]].copy()
    targets["decision_use"] = "eligible"
    targets["dataset_manifest"] = [
        json.dumps(contract.model_dump(mode="json")) if as_json else contract
    ]
    assert fp.propose_trenches(_corridors(), targets, _boundary()).empty
    assert fp.readiness_matrix(targets).iloc[0]["drill_readiness"] == "HOLD"
