from __future__ import annotations

import geopandas as gpd
import pandas as pd
import pytest
from shapely.geometry import Point, Polygon, box

from mining_pipeline.config import DecisionBoundaryConfig
from mining_pipeline.core.spatial import decision_boundary
from mining_pipeline.engine.input_discovery import phase_input_candidates
from mining_pipeline.engine.input_snapshot import InputHashCache, build_input_snapshot
from mining_pipeline.phases.base import RunContext
from mining_pipeline.phases.phase10_integration import Phase10Integration
from mining_pipeline.phases.phase11_followup import Phase11DataError, Phase11Followup


def _frame(data=None, *, geometry=None, crs=32647) -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame(data, geometry=geometry, crs=crs)  # ty: ignore[no-matching-overload]


def _scope_context(project, outside_multiplier=1):
    config, register, root = project
    path = root / "decision.gpkg"
    _frame(geometry=[box(0, 0, 50, 100)], crs=32647).to_file(
        path, layer="working_area", driver="GPKG"
    )
    config = config.model_copy(
        update={"decision_boundary": DecisionBoundaryConfig(path=path, layer="working_area")}
    )
    ctx = RunContext(config=config, register=register, run_id="decision-scope")
    phase04 = ctx.phase_dir("04")
    phase04.mkdir(parents=True, exist_ok=True)
    _frame(
        [
            {
                "candidate_id": "PSP-0001",
                "rank": 1,
                "max_score": 80.0,
                "dominant_deposit_model": "skarn",
                "geometry": box(0, 0, 100, 100),
            }
        ],
        crs=32647,
    ).to_file(phase04 / "test_Prospect_Polygons.gpkg", layer="prospect_candidate_areas")
    _frame(geometry=[box(0, 0, 100, 100)], crs=32647).to_file(
        phase04 / "test_Evidence_Overlay.gpkg", layer="license_boundary"
    )
    phase07 = ctx.phase_dir("07")
    phase07.mkdir(parents=True, exist_ok=True)
    ids = [f"R{i:03d}" for i in range(54)]
    _frame(
        {"sample_id": ids},
        geometry=[Point(10 + i, 20) for i in range(24)]
        + [Point(70 + i / 2, 20) for i in range(30)],
        crs=32647,
    ).to_file(phase07 / "test_Sampling_Database.gpkg", layer="rockchip_sample_point")
    assays = pd.DataFrame(
        {
            "sample_id": [*ids, "QC-BLANK"],
            "element": "Cu",
            "value_ppm": [
                *range(1, 25),
                *[value * outside_multiplier for value in range(10000, 10030)],
                500000,
            ],
            "censored": False,
            "over_limit": False,
            "method": "independent fixture",
            "lab_certificate": "fixture",
        }
    )
    assays.to_excel(phase07 / "test_Assay_Import.xlsx", sheet_name="assay_import", index=False)
    return ctx, assays


@pytest.mark.parametrize("outside_multiplier", [1, 100])
def test_public_phase10_applies_decision_scope_before_assay_fences(project, outside_multiplier):
    ctx, assays = _scope_context(project, outside_multiplier)
    phase = Phase10Integration()
    phase.prepare(ctx)
    phase.run(ctx)
    thresholds = pd.read_excel(
        next(ctx.phase_dir("10").rglob("*Assay_QAQC_Log*.xlsx")),
        sheet_name="rock_assay_percentiles",
    )
    assert thresholds.iloc[0].n_values == 24
    assert thresholds.iloc[0].p90_ppm == pytest.approx(21.7)
    assert thresholds.iloc[0].p95_ppm == pytest.approx(22.85)
    evidence = next(ctx.phase_dir("10").rglob("*Final_Integrated_Evidence*.gpkg"))
    targets = gpd.read_file(evidence, layer="final_targets")
    assert targets.iloc[0].assay_score == 15
    assert targets.iloc[0].assayed_samples_inside == 24
    decision = gpd.read_file(evidence, layer="decision_boundary")
    assert targets.geometry.covered_by(decision.geometry.union_all()).all()
    assert gpd.read_file(evidence, layer="license_boundary").geometry.area.sum() == 10000
    confidence = next(ctx.phase_dir("10").rglob("*Assay_QAQC_Log*.xlsx"))
    retained = pd.read_excel(confidence, sheet_name="bound_assay_rows")
    assert set(retained.sample_id) == set(assays.sample_id)


def test_public_phase10_retains_qa_when_all_routine_assays_are_outside(project):
    ctx, assays = _scope_context(project)
    _frame(geometry=[box(45, 0, 50, 100)]).to_file(
        ctx.config.decision_boundary_path, layer="working_area"
    )
    phase = Phase10Integration()
    phase.prepare(ctx)
    phase.run(ctx)
    log = next(ctx.phase_dir("10").rglob("*Assay_QAQC_Log*.xlsx"))
    assert pd.read_excel(log, sheet_name="rock_assay_percentiles").empty
    assert set(pd.read_excel(log, sheet_name="bound_assay_rows").sample_id) == set(assays.sample_id)
    path = next(ctx.phase_dir("10").rglob("*Final_Target_Polygons*.gpkg"))
    target = gpd.read_file(path, layer="final_target").iloc[0]
    assert target.assay_score == 0
    assert target.assayed_samples_inside == 0


def test_unscoped_public_phase10_to_phase11_preserves_existing_domain(project):
    ctx, _ = _scope_context(project)
    ctx.config = ctx.config.model_copy(update={"decision_boundary": None})
    phase10 = Phase10Integration()
    phase10.prepare(ctx)
    phase10.run(ctx)
    path = next(ctx.phase_dir("10").rglob("*Final_Integrated_Evidence*.gpkg"))
    assert gpd.read_file(path, layer="decision_boundary").iloc[0].scope_kind == "licence"
    phase11 = Phase11Followup()
    phase11.prepare(ctx)
    phase11.run(ctx)


def _followup_context(project):
    config, register, root = project
    official = _frame(geometry=[box(-500, -500, 2500, 1500)], crs=32647)
    scope_path = root / "decision.gpkg"
    geometry = box(0, 0, 2000, 1000).difference(box(650, 0, 900, 1000))
    _frame(geometry=[geometry], crs=32647).to_file(scope_path, layer="working_area")
    _frame(geometry=[geometry], crs=32647).to_file(scope_path, layer="same_geometry")
    config = config.model_copy(
        update={"decision_boundary": DecisionBoundaryConfig(path=scope_path, layer="working_area")}
    )
    ctx = RunContext(config=config, register=register, run_id="planning-scope")
    phase10 = ctx.phase_dir("10")
    phase10.mkdir(parents=True, exist_ok=True)
    targets = _frame(
        [
            {
                "target_id": "TGT-0001",
                "final_rank": 1,
                "decision": "GO",
                "mineralized_observations": 5,
                "samples_inside": 4,
                "assayed_samples_inside": 4,
                "geology_score": 15.0,
                "structure_score": 10.0,
                "trench_candidate_inside": True,
                "geometry": box(100, 100, 600, 900),
            }
        ],
        crs=32647,
    )
    targets.to_file(phase10 / "test_Final_Target_Polygons.gpkg", layer="final_target")
    evidence_path = phase10 / "test_Final_Integrated_Evidence.gpkg"
    official.to_file(evidence_path, layer="license_boundary")
    resolved = decision_boundary.resolve_decision_boundary(
        official, epsg=32647, path=scope_path, layer="working_area"
    )
    resolved.to_file(evidence_path, layer="decision_boundary")
    phase09 = ctx.phase_dir("09")
    phase09.mkdir(parents=True, exist_ok=True)
    _frame(
        [
            {
                "corridor_id": "COR-1",
                "element_suite": "Cu, As",
                "max_class": "very_strong",
                "sample_count": 5,
                "orientation_deg": 0.0,
                "length_m": 500.0,
                "width_m": 160.0,
                "open_north": True,
                "open_south": False,
                "open_east": False,
                "open_west": False,
                "geometry": Point(470, 500).buffer(230),
            }
        ],
        crs=32647,
    ).to_file(phase09 / "test_Soil_Anomaly_Database.gpkg", layer="anomaly_corridor")
    return ctx, geometry, official


def test_public_phase11_contains_all_design_geometry_and_keeps_licence(project):
    ctx, geometry, official = _followup_context(project)
    phase = Phase11Followup()
    phase.prepare(ctx)
    result = phase.run(ctx)
    proposed = []
    for path in result.outputs:
        if path.suffix == ".gpkg" and "Planning_Boundaries" not in path.name:
            for layer in gpd.list_layers(path)["name"]:
                frame = gpd.read_file(path, layer=layer)
                if len(frame):
                    assert frame.geometry.covered_by(geometry).all(), (path, layer)
                    proposed.append(str(layer))
    assert "proposed_trench" in proposed
    assert "proposed_collar" in proposed
    assert "proposed_trace" in proposed
    boundaries = next(ctx.phase_dir("11").rglob("*Planning_Boundaries*.gpkg"))
    assert (
        gpd.read_file(boundaries, layer="license_boundary")
        .geometry.union_all()
        .equals(official.geometry.union_all())
    )


@pytest.mark.parametrize(
    "changed", ["omitted", "changed_geometry", "changed_layer", "missing_predecessor"]
)
def test_public_phase11_rejects_decision_area_changes_or_bypass(project, changed):
    ctx, _, _ = _followup_context(project)
    if changed == "omitted":
        ctx.config = ctx.config.model_copy(update={"decision_boundary": None})
    elif changed == "changed_geometry":
        _frame(geometry=[box(0, 0, 2000, 1000)], crs=32647).to_file(
            ctx.config.decision_boundary_path, layer="working_area"
        )
    elif changed == "changed_layer":
        path = ctx.config.decision_boundary_path
        ctx.config = ctx.config.model_copy(
            update={"decision_boundary": DecisionBoundaryConfig(path=path, layer="same_geometry")}
        )
    else:
        path = next(ctx.phase_dir("10").rglob("*Final_Integrated_Evidence*.gpkg"))
        frame = gpd.read_file(path, layer="license_boundary")
        path.unlink()
        frame.to_file(path, layer="license_boundary")
    phase = Phase11Followup()
    phase.prepare(ctx)
    with pytest.raises(Phase11DataError, match="rerun Phase 10"):
        phase.run(ctx)


@pytest.mark.parametrize("phase", [Phase10Integration, Phase11Followup])
def test_decision_boundary_is_in_public_input_snapshot(project, phase):
    ctx, _, _ = _followup_context(project)
    candidates = phase_input_candidates(
        ctx.config, ctx.register, phase(), raw_index={}, dry_run=False
    )
    with InputHashCache(ctx.config.base_dir / "scope-hashes.sqlite3") as cache:
        before = build_input_snapshot(phase().id, candidates, cache=cache)
    entry = next(
        record
        for record in before.entries
        if "decision_boundary:working_area" in record.source_keys
    )
    assert "decision_boundary:working_area" in entry.source_keys
    assert entry.sha256
    path = ctx.config.decision_boundary_path
    _frame(geometry=[box(0, 0, 2000, 1000)], crs=32647).to_file(path, layer="working_area")
    with InputHashCache(ctx.config.base_dir / "scope-hashes.sqlite3") as cache:
        after = build_input_snapshot(phase().id, candidates, cache=cache)
    assert after.snapshot_sha256 != before.snapshot_sha256


@pytest.mark.parametrize("case", ["no_crs", "invalid", "point", "outside", "ambiguous"])
def test_requested_boundary_rejects_unsupported_geometry(tmp_path, case):
    official = _frame(geometry=[box(0, 0, 100, 100)], crs=32647)
    path = tmp_path / "mask.gpkg"
    geometry = {
        "no_crs": box(0, 0, 50, 50),
        "invalid": Polygon([(0, 0), (50, 50), (0, 50), (50, 0)]),
        "point": Point(20, 20),
        "outside": box(1000, 1000, 1050, 1050),
        "ambiguous": box(0, 0, 50, 50),
    }[case]
    _frame(geometry=[geometry], crs=None if case == "no_crs" else 32647).to_file(path, layer="mask")
    if case == "ambiguous":
        official.to_file(path, layer="other")
    with pytest.raises(ValueError):
        decision_boundary.resolve_decision_boundary(official, epsg=32647, path=path)


def test_polygon_intersection_retains_area_and_discards_boundary_contact_lines(tmp_path):
    from shapely.geometry import MultiPolygon

    official = _frame(geometry=[box(0, 0, 100, 100)])
    requested = MultiPolygon([box(0, 0, 50, 50), box(100, 0, 150, 100)])
    path = tmp_path / "mask.gpkg"
    _frame(geometry=[requested]).to_file(path, layer="mask")
    resolved = decision_boundary.resolve_decision_boundary(official, epsg=32647, path=path)
    assert resolved.geometry.iloc[0].equals(box(0, 0, 50, 50))
