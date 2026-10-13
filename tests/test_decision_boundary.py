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
    assert "trench_candidate_inside" not in targets.columns
    assert not list(ctx.phase_dir("10").rglob("*Recommended_Next_Work*"))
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


def test_unscoped_public_phase10_binds_the_licence_as_its_decision_area(project):
    ctx, _ = _scope_context(project)
    ctx.config = ctx.config.model_copy(update={"decision_boundary": None})
    phase10 = Phase10Integration()
    phase10.prepare(ctx)
    phase10.run(ctx)
    path = next(ctx.phase_dir("10").rglob("*Final_Integrated_Evidence*.gpkg"))
    assert gpd.read_file(path, layer="decision_boundary").iloc[0].scope_kind == "licence"


def test_decision_boundary_is_in_public_input_snapshot(project):
    config, register, root = project
    scope_path = root / "decision.gpkg"
    geometry = box(0, 0, 2000, 1000).difference(box(650, 0, 900, 1000))
    _frame(geometry=[geometry], crs=32647).to_file(scope_path, layer="working_area")
    config = config.model_copy(
        update={"decision_boundary": DecisionBoundaryConfig(path=scope_path, layer="working_area")}
    )
    phase = Phase10Integration()
    candidates = phase_input_candidates(config, register, phase, raw_index={}, dry_run=False)
    with InputHashCache(config.base_dir / "scope-hashes.sqlite3") as cache:
        before = build_input_snapshot(phase.id, candidates, cache=cache)
    entry = next(
        record
        for record in before.entries
        if "decision_boundary:working_area" in record.source_keys
    )
    assert "decision_boundary:working_area" in entry.source_keys
    assert entry.sha256
    _frame(geometry=[box(0, 0, 2000, 1000)], crs=32647).to_file(scope_path, layer="working_area")
    with InputHashCache(config.base_dir / "scope-hashes.sqlite3") as cache:
        after = build_input_snapshot(phase.id, candidates, cache=cache)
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
