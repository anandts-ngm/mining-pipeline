import hashlib
import json
from pathlib import Path
from typing import Any, cast

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
import pyvista as pv
from rasterio.transform import from_origin
from shapely.geometry import LineString, Point, box

from mining_pipeline.engine.workflows.drill_programme import execute
from tests.helpers.rasters import write_raster as _write_test_raster


@pytest.fixture
def surface_scout_spec(tmp_path):
    extent = box(499000, 5399000, 504000, 5402000)
    area = gpd.GeoDataFrame(geometry=[extent], crs="EPSG:32649")  # ty: ignore[no-matching-overload]
    area.to_file(tmp_path / "licence.gpkg", layer="licence", driver="GPKG")
    area.to_file(tmp_path / "prospect.gpkg", layer="selected_prospect", driver="GPKG")
    survey = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[LineString([(500000, 5400000), (503000, 5400000)])], crs="EPSG:32649"
    )
    survey.to_file(tmp_path / "survey.gpkg", layer="lines", driver="GPKG")
    footprint = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"block_id": ["fixture"]}, geometry=[extent], crs="EPSG:32649"
    )
    footprint.to_file(tmp_path / "footprint.gpkg", layer="coverage", driver="GPKG")
    _write_test_raster(
        tmp_path / "terrain.tif",
        width=200,
        height=120,
        count=1,
        dtype="float32",
        crs="EPSG:32649",
        transform=from_origin(499000, 5402000, 25, 25),
        nodata=-9999,
        values=np.full((120, 200), 1000, dtype="float32"),
        indexes=1,
        descriptions=("Elevation",),
        units="m",
        tags={"vertical_datum": "synthetic local reference", "surface_type": "DTM"},
    )
    records = [
        (f"background-{index:02}", 500000 + index * 40, 5400000, 20 + index % 11)
        for index in range(60)
    ]
    records.extend(
        (
            f"screen-{cluster}-{offset}",
            500000 + cluster * 450 + offset * 10,
            5400500,
            400 + offset * 10,
        )
        for cluster in range(6)
        for offset in range(3)
    )
    samples = pd.DataFrame(records, columns=["sample_id", "easting", "northing", "cu"])
    samples["instrument"] = "Bruker"
    samples["sample_family"] = "soil"
    samples["control_kind"] = "field"
    samples.to_csv(tmp_path / "samples.csv", index=False)
    (tmp_path / "equipment.json").write_text(
        json.dumps(
            {"rigs": [{"name": "fixture rig", "capacities_m": {"HQ": 300}, "wireline_rope_m": 500}]}
        ),
        encoding="utf8",
    )
    spec = {
        "project": "Independent surface scenario fixture",
        "epsg": 32649,
        "planning_mode": "conceptual_surface",
        "boundary": "licence.gpkg",
        "planning_boundary": "prospect.gpkg",
        "terrain": "terrain.tif",
        "equipment": "equipment.json",
        "ip_lines": {"path": "survey.gpkg", "layer": "lines"},
        "magnetic_lines": {"path": "survey.gpkg", "layer": "lines"},
        "magnetic_footprints": {"path": "footprint.gpkg", "layer": "coverage"},
        "volumes": [],
        "geochemistry": [
            {
                "name": "one instrument soil",
                "path": "samples.csv",
                "epsg": 32649,
                "sample_id": "sample_id",
                "easting": "easting",
                "northing": "northing",
                "qaqc_columns": ["instrument", "sample_family", "control_kind"],
                "decision_use": "diagnostic_only",
                "elements": {"Cu": {"pxrf": "cu", "unit": "ppm"}},
            }
        ],
        "settings": {"initial_holes": 2, "reserve_holes": 1, "seed_spacing_m": 100},
        "surface_scout_assumptions": {
            "screening_use": "relative_field_screening",
            "target_depth_below_surface_m": 80,
            "planned_length_m": 200,
            "target_depth_basis": "Explicit 80 m scenario; no measured subsurface target",
            "azimuth_basis": "Explicit grid-north scenario; no observed geological strike",
            "inclination_basis": "Explicit 60 degree geometry scenario",
            "terrain_basis": "Synthetic 25 m DTM for independent straight-hole geometry",
            "vertical_datum": "unknown",
            "allowed_azimuths_deg": [0],
            "inclinations_deg": [60],
            "elements": ["Cu"],
            "population_groups": {
                "one instrument soil": {
                    "instrument": "Bruker",
                    "sample_family": "soil",
                    "sample_family_basis": "Synthetic soil field-screening fixture",
                    "routine_role": "field",
                    "routine_role_basis": "Fixture contains no controls",
                }
            },
        },
    }
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(spec), encoding="utf8")
    return path, spec


def test_public_surface_workflow_keeps_hold_source_lineage_and_assumed_elevations(
    surface_scout_spec,
):
    spec_path, _ = surface_scout_spec
    output = spec_path.parent / "output"
    source = spec_path.parent / "samples.csv"
    source_digest = hashlib.sha256(source.read_bytes()).hexdigest()
    holes = execute(spec_path, output, render=False)
    assert len(holes) == 3
    assert holes.stage.tolist() == ["INITIAL", "INITIAL", "RESERVE"]
    assert holes.readiness.eq("HOLD").all()
    assert holes.approval_status.eq("not_approved").all()
    assert holes.decision_use.eq("diagnostic_only").all()
    assert holes.evidence_role.eq("design_assumption").all()
    assert holes[["rl_m", "aim_elevation_m", "end_elevation_m"]].isna().all().all()
    assert holes[["target_intercept_from_m", "target_intercept_to_m"]].isna().all().all()
    assert holes.display_rl_m.eq(1000).all()
    assert holes.screening_support_stations.eq(3).all()
    assert not (output / "Model_Prognosis.csv").exists()
    metadata = json.loads((output / "Drill_Programme.json").read_text(encoding="utf8"))
    assert metadata["planning_mode"] == "conceptual_surface"
    assert metadata["readiness"] == "HOLD"
    assert metadata["readiness_gates"]
    assert metadata["model_thresholds"] == []
    assert (
        metadata["scientific_validation"]["status"] == "NO_INDEPENDENT_LOCATED_VALIDATION_SUPPLIED"
    )
    assert metadata["scoring_policy"]["subsurface_model_contribution"] is False
    assert metadata["scoring_policy"]["independent_assay_confirmation"] is False
    assert any(record["sha256"] == source_digest for record in metadata["sources"])
    observations = pd.read_csv(output / "Geochemistry_Results.csv")
    assert observations.sample_id.nunique() == 78
    assert observations.decision_use.eq("diagnostic_only").all()
    assert observations.original_record_locator.notna().all()
    threshold = metadata["screening_thresholds"][0]
    assert threshold["element"] == "Cu"
    assert threshold["instrument"] == "Bruker"
    assert threshold["sample_family"] == "soil"
    assert threshold["readings"] == threshold["detections"] == 78
    assert threshold["usable"] is True
    delivered_thresholds = pd.read_csv(output / "Geochemistry_Thresholds.csv")
    assert len(delivered_thresholds) == 1
    assert delivered_thresholds.iloc[0].readings == 78
    assert delivered_thresholds.iloc[0].fence_ppm == pytest.approx(threshold["fence_ppm"])
    for row in holes.itertuples():
        profile = pd.read_csv(output / f"{row.drill_hole_id}_Model_Profile.csv")
        assert profile.elevation_role.eq("design_assumption").all()
        assert profile.readiness.eq("HOLD").all()
        np.testing.assert_allclose(profile.downhole_m.to_numpy()[[0, -1]], [0, 200])
        np.testing.assert_allclose(
            profile.elevation_m,
            1000 - profile.downhole_m * np.sqrt(3) / 2,
            rtol=0,
            atol=1e-9,
        )
        assert row.northing == round(row.aim_northing - 80 / np.sqrt(3))
        lineage = json.loads(row.source_scientific_metadata)
        assert len(lineage["original_records"]) == 3
        assert all(record["source_id"] for record in lineage["original_records"])
    assert hashlib.sha256(source.read_bytes()).hexdigest() == source_digest


def test_reused_surface_search_preserves_screening_thresholds_and_readiness(surface_scout_spec):
    spec_path, spec = surface_scout_spec
    spec["readiness_gates"] = [
        "Survey the collar and confirm analytical results before any drilling."
    ]
    spec_path.write_text(json.dumps(spec), encoding="utf8")
    output = spec_path.parent / "output"
    first = execute(spec_path, output, render=False)
    before = json.loads((output / "Drill_Programme.json").read_text(encoding="utf8"))
    threshold_bytes = (output / "Geochemistry_Thresholds.csv").read_bytes()
    reused = execute(spec_path, output, render=False, reuse_search=True)
    after = json.loads((output / "Drill_Programme.json").read_text(encoding="utf8"))
    pd.testing.assert_frame_equal(
        first[["drill_hole_id", "easting", "northing", "planned_depth_m", "readiness"]],
        reused[["drill_hole_id", "easting", "northing", "planned_depth_m", "readiness"]],
    )
    assert after["screening_thresholds"] == before["screening_thresholds"]
    assert after["readiness_gates"] == spec["readiness_gates"]
    assert (output / "Geochemistry_Thresholds.csv").read_bytes() == threshold_bytes
    assert reused.rl_m.isna().all()


def test_generated_planning_spec_retains_the_original_relative_input_base(surface_scout_spec):
    spec_path, _ = surface_scout_spec
    generated = spec_path.parent / "staging" / "Planning_Spec.json"
    generated.parent.mkdir()
    generated.write_bytes(spec_path.read_bytes())
    source = spec_path.parent / "samples.csv"
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    output = generated.parent / "scientific"
    holes = execute(generated, output, render=False, input_base=spec_path.parent)
    assert len(holes) == 3 and holes.readiness.eq("HOLD").all()
    assert holes.rl_m.isna().all()
    metadata = json.loads((output / "Drill_Programme.json").read_text())
    assert any(record["path"] == str(source) for record in metadata["sources"])
    assert hashlib.sha256(source.read_bytes()).hexdigest() == digest


def test_registered_surface_operation_preserves_qualified_design_facts(surface_scout_spec, project):
    from mining_pipeline.engine.workflows.operations import resolve_operation
    from mining_pipeline.phases.base import RunContext

    cfg, register, work = project
    spec_path, _ = surface_scout_spec
    invocation = work / "operation.json"
    invocation.write_text(
        json.dumps(
            {
                "source_spec": str(spec_path),
                "parameters": {"render": False},
            }
        )
    )
    operation = resolve_operation("drilling.plan", invocation)
    operation.bind_context(cfg, register)
    assert spec_path.parent / "samples.csv" in {item.path for item in operation.input_candidates()}
    ctx = RunContext(cfg, register, "surface-operation", run_isolated=True, active_phase_id="11")
    result = operation.run(ctx)
    recorded_facts = cast(dict[str, Any], result.facts["result"])
    artifacts = {
        row["path"].rsplit("/", 1)[-1]: row["data"] for row in recorded_facts["qualified_artifacts"]
    }
    assert artifacts["Drill_Programme.json"]["readiness"] == "HOLD"
    assert artifacts["Drill_Collars.csv"]["total_rows"] == 3
    assert all(
        row["evidence_role"] == "design_assumption"
        for row in artifacts["Drill_Collars.csv"]["rows"]
    )
    assert "Model_Prognosis.csv" not in artifacts
    assert operation.qaqc(ctx).passed


@pytest.mark.parametrize("change", ["unchanged", "input", "settings"])
def test_registered_drill_search_reuse_checks_native_inputs_and_preserves_the_source(
    surface_scout_spec,
    project,
    monkeypatch,
    change,
):
    from mining_pipeline.core.datasets.fingerprints import sha256_file
    from mining_pipeline.core.drilling import surface_scout
    from mining_pipeline.engine.workflows.operations import resolve_operation
    from mining_pipeline.phases.base import RunContext

    cfg, register, work = project
    spec_path, specification = surface_scout_spec
    previous = spec_path.parent / "previous-programme"
    first = execute(spec_path, previous, render=False)
    frozen = {
        path.relative_to(previous): sha256_file(path)
        for path in previous.rglob("*")
        if path.is_file()
    }
    if change == "input":
        path = spec_path.parent / "samples.csv"
        samples = pd.read_csv(path)
        samples.loc[0, "cu"] = 21.0
        samples.to_csv(path, index=False)
    elif change == "settings":
        specification["settings"]["initial_holes"] = 1
        spec_path.write_text(json.dumps(specification))
    invocation = work / "reuse.json"
    invocation.write_text(
        json.dumps(
            {
                "inputs": {"previous_delivery": str(previous)},
                "source_spec": str(spec_path),
                "parameters": {"reuse_search": True, "render": False},
            }
        )
    )
    operation = resolve_operation("drilling.plan", invocation)
    operation.bind_context(cfg, register)
    ctx = RunContext(cfg, register, "drill-reuse", run_isolated=True, active_phase_id="11")
    monkeypatch.setattr(
        surface_scout,
        "plan_surface_scout_holes",
        lambda *args, **kwargs: pytest.fail("unchanged cache must avoid a new search"),
    )
    if change == "unchanged":
        result = operation.run(ctx)
        reused = pd.read_csv(ctx.phase_dir("11") / "scientific" / "Drill_Collars.csv")
        columns = ["drill_hole_id", "easting", "northing", "planned_depth_m", "readiness"]
        pd.testing.assert_frame_equal(first[columns], reused[columns])
        assert operation.qaqc(ctx).passed
        assert cast(dict[str, Any], result.facts["result"])["summary"]["total_rows"] == 3
    else:
        expected = (
            "planning input changed" if change == "input" else "planning specification changed"
        )
        with pytest.raises(ValueError, match=expected):
            operation.run(ctx)
    assert {
        path.relative_to(previous): sha256_file(path)
        for path in previous.rglob("*")
        if path.is_file()
    } == frozen


def test_default_workflow_still_requires_supported_subsurface_models(surface_scout_spec):
    spec_path, spec = surface_scout_spec
    del spec["planning_mode"]
    spec_path.write_text(json.dumps(spec), encoding="utf8")
    output = spec_path.parent / "model_required"
    with pytest.raises(ValueError, match="none of the model volumes meets"):
        execute(spec_path, output, render=False)
    assert not (output / "Drill_Collars.csv").exists()


def test_conceptual_workflow_requires_explicit_depth_basis(surface_scout_spec):
    spec_path, spec = surface_scout_spec
    del spec["surface_scout_assumptions"]["target_depth_basis"]
    spec_path.write_text(json.dumps(spec), encoding="utf8")
    with pytest.raises(ValueError, match="explicit target_depth_basis"):
        execute(spec_path, spec_path.parent / "missing_declaration", render=False)


def test_conceptual_workflow_cannot_issue_model_intersection_comparisons(surface_scout_spec):
    spec_path, spec = surface_scout_spec
    spec["comparison_designs"] = [{"design_id": "unsupported comparison"}]
    spec_path.write_text(json.dumps(spec), encoding="utf8")
    with pytest.raises(ValueError, match="comparisons require model_supported"):
        execute(spec_path, spec_path.parent / "unsupported_comparison", render=False)


def test_structured_readiness_gates_keep_recorded_basis_and_readable_hold_notes(surface_scout_spec):
    spec_path, spec = surface_scout_spec
    recorded_gate = {
        "gate": "collar_survey",
        "state": "unverified",
        "basis": "No independently surveyed collar coordinates or absolute vertical datum.",
    }
    spec["readiness_gates"] = [recorded_gate, "Confirm field screening with returned assays."]
    spec_path.write_text(json.dumps(spec), encoding="utf8")
    output = spec_path.parent / "structured_gates"
    holes = execute(spec_path, output, render=False)
    metadata = json.loads((output / "Drill_Programme.json").read_text(encoding="utf8"))
    assert metadata["readiness_gate_records"] == spec["readiness_gates"]
    assert len(metadata["readiness_gates"]) == 2
    note = metadata["readiness_gates"][0]
    assert isinstance(note, str)
    assert "collar survey" in note and "unverified" in note
    assert recorded_gate["basis"] in note
    assert metadata["readiness_gates"][1] == spec["readiness_gates"][1]
    assert metadata["readiness"] == "HOLD"
    assert holes.rl_m.isna().all()


@pytest.mark.parametrize(
    "gates",
    [
        {"gate": "collar_survey", "state": "unverified", "basis": "No survey"},
        [42],
        [{"gate": "collar_survey", "state": "unverified", "basis": 42}],
    ],
    ids=["container-is-not-list", "entry-is-not-a-record", "record-basis-is-not-text"],
)
def test_invalid_readiness_gate_types_fail_before_any_programme_is_written(
    surface_scout_spec, gates
):
    spec_path, spec = surface_scout_spec
    spec["readiness_gates"] = gates
    spec_path.write_text(json.dumps(spec), encoding="utf8")
    output = spec_path.parent / "invalid_gates"
    with pytest.raises(ValueError, match="readiness_gate|readiness gate"):
        execute(spec_path, output, render=False)
    assert not (output / "Drill_Programme.json").exists()
    assert not (output / "Drill_Collars.csv").exists()


def test_all_background_screening_records_produce_evidenced_abstention_without_holes(
    surface_scout_spec,
):
    spec_path, _ = surface_scout_spec
    source = spec_path.parent / "samples.csv"
    samples = pd.read_csv(source)
    samples.loc[samples.sample_id.str.startswith("screen-"), "cu"] = 25
    samples.to_csv(source, index=False)
    source_digest = hashlib.sha256(source.read_bytes()).hexdigest()
    output = spec_path.parent / "no_screening_anomalies"
    with pytest.raises(ValueError, match="completed processing and abstention evidence") as failure:
        execute(spec_path, output, render=False)
    receipt = output / "Conceptual_Planning_Abstention.json"
    assert str(receipt) in str(failure.value)
    evidence = json.loads(
        receipt.read_text(encoding="utf8"),
        parse_constant=lambda token: pytest.fail(f"Abstention contains nonfinite JSON: {token}"),
    )
    assert evidence["processing_completed"] is True
    assert evidence["planning_mode"] == "conceptual_surface"
    assert evidence["readiness"] == "HOLD"
    assert evidence["qualified_proposals"] == 0
    assert evidence["located_screening_samples"] == 78
    threshold = evidence["screening_thresholds"][0]
    assert threshold["readings"] == threshold["detections"] == 78
    assert threshold["usable"] is False
    assert threshold["fence_ppm"] is None
    assert "no reading could exceed it" in threshold["reason"]
    assert any(
        "enough independent located screening anomalies" in reason["reason"]
        for reason in evidence["rejected_candidates"]
    )
    assert any(record["sha256"] == source_digest for record in evidence["sources"])
    assert evidence["computation_identity"]
    assert not (output / "Drill_Programme.json").exists()
    assert not (output / "Drill_Collars.csv").exists()
    assert not list(output.glob("*_Model_Profile.csv"))
    assert hashlib.sha256(source.read_bytes()).hexdigest() == source_digest


def test_public_workflow_binds_original_canonical_vector_and_native_model_metadata(
    surface_scout_spec,
):
    from mining_pipeline.core.datasets.scientific_contract import (
        OriginalRecordLocator,
        QualityDeclaration,
        QuantityDeclaration,
        ScientificDeclaration,
        SpatialDeclaration,
    )
    from mining_pipeline.core.datasets.tabular_normalization import normalize_table

    spec_path, spec = surface_scout_spec
    original = spec_path.parent / "original_journal.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"source_locator": ["journal:17"], "depth_cm": [10]},
        geometry=[Point(500050, 5400100)],
        crs=32649,
    ).to_file(original, layer="field")
    data = normalize_table(
        original,
        family="field_journal",
        declaration={"layer": "field"},
        required_columns={"source_locator", "depth_cm"},
        cache_root=spec_path.parent / "canonical",
    )
    contract = data.scientific_contract(
        ScientificDeclaration(
            family=data.family,
            representation="vector",
            evidence_kind="observation",
            quantities=(
                QuantityDeclaration(
                    name="sample_depth", field="depth_cm", table="records", unit="cm"
                ),
            ),
            spatial=SpatialDeclaration(
                source_crs="EPSG:32649",
                processing_crs="EPSG:32649",
                coordinate_convention="easting,northing; always_xy",
                horizontal_unit="m",
                support_kind="point",
            ),
            quality=QualityDeclaration(
                support_status="recorded",
                decision_qualification="diagnostic_only",
                limitations=("Synthetic field metadata fixture; no independent assay",),
            ),
            original_record_locators=(
                OriginalRecordLocator(
                    table="records", fields=("source_locator",), basis="Original journal record"
                ),
            ),
        )
    )
    scientific = data.directory / "scientific_contract.json"
    scientific.write_text(contract.model_dump_json(indent=2), encoding="utf8")
    records = data.tables["records"]
    view = spec_path.parent / "journal_view.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        records.drop(columns="geometry"),
        geometry=gpd.GeoSeries.from_wkb(records.geometry, crs=32649),
        crs=32649,
    ).to_file(view, layer="field")
    spec["context_vectors"] = [
        {
            "name": "Canonical journal view",
            "path": view.name,
            "layer": "field",
            "role": "observation",
            "scientific_metadata": {
                "input_journals": [{"dataset_manifest": str(data.directory / "dataset.json")}]
            },
        }
    ]
    model = spec_path.parent / "diagnostic_native.vtu"
    mesh = pv.ImageData(
        dimensions=(2, 2, 2), spacing=(25, 25, 25), origin=(500000, 5400000, 900)
    ).cast_to_unstructured_grid()
    mesh.cell_data["chargeability_mvv"] = np.array([10.0])
    mesh.save(model)
    producer = spec_path.parent / "native_producer.json"
    producer.write_text(
        json.dumps({"method": "Synthetic constant cell", "independent_validation": False}),
        encoding="utf8",
    )
    qualification = spec_path.parent / "native_qualification.json"
    qualification.write_text(
        json.dumps(
            {
                "decision_use": "diagnostic_only",
                "quantity": "chargeability",
                "unit": "mV/V",
                "support": "one 25 m synthetic cell",
                "vertical_datum": "unknown",
            }
        ),
        encoding="utf8",
    )
    spec["native_models"] = [
        {
            "name": "Diagnostic native fixture",
            "path": model.name,
            "role": "model_prediction",
            "scientific_metadata": {
                "producer_metadata": {"path": producer.name},
                "source_and_qualification_manifest": {"path": qualification.name},
            },
        }
    ]
    spec_path.write_text(json.dumps(spec), encoding="utf8")
    expected = {
        path.resolve(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in (
            view,
            data.directory / "dataset.json",
            *(data.directory / item["file"] for item in data.manifest["tables"].values()),
            scientific,
            model,
            producer,
            qualification,
        )
    }
    output = spec_path.parent / "canonical_dependencies"
    holes = execute(spec_path, output, render=False)
    programme_bytes = (output / "Drill_Programme.json").read_bytes()
    metadata = json.loads(programme_bytes)
    bound = {Path(item["path"]).resolve(): item["sha256"] for item in metadata["sources"]}
    assert {path: bound.get(path) for path in expected} == expected
    assert holes.readiness.eq("HOLD").all()
    assert holes.rl_m.isna().all()
    assert metadata["model_thresholds"] == []
    assert pd.read_csv(output / "Geochemistry_Results.csv").sample_id.nunique() == 78
    producer.write_text(
        json.dumps({"method": "Revised synthetic constant cell", "independent_validation": False}),
        encoding="utf8",
    )
    with pytest.raises(ValueError, match="planning input changed.*native_producer"):
        execute(spec_path, output, render=False, reuse_search=True)
    assert (output / "Drill_Programme.json").read_bytes() == programme_bytes
