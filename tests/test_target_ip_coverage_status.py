"""IP processing and local model support are independent of positive anomalies."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from pypdf import PdfReader

from mining_pipeline.engine.workflows import target_reports


def _render(path, **facts):
    from types import SimpleNamespace

    from mining_pipeline.products.scientific_report import write_run_report

    return SimpleNamespace(
        path=write_run_report(
            path,
            project_name="Coverage fixture",
            run_id="coverage-test",
            epsg=32649,
            phases=[],
            artifacts=[],
            facts=[facts],
        )
    )


def _text(path):
    return " ".join(" ".join(page.extract_text().split()) for page in PdfReader(path).pages)


def _line(line_id="L1", *, decision="eligible", positive="below_threshold"):
    return {
        "line_id": line_id,
        "processing_status": "loaded",
        "crs": "EPSG:32649",
        "quantity": "chargeability_mv_v",
        "unit": "mV/V",
        "threshold_mv_v": 10.0,
        "threshold_bracket_mv_v": [8.0, 12.0],
        "finite_model_cells": 4,
        "supported_model_cells": 4 if decision == "eligible" else 0,
        "above_threshold_cells": 0 if positive == "below_threshold" else 2,
        "supported_above_threshold_cells": 0,
        "positive_zone_count": 0 if positive == "below_threshold" else 1,
        "positive_status": positive,
        "decision_use": decision,
        "fit_status": "DC FIT_TARGET_REACHED; IP FIT_TARGET_REACHED"
        if decision == "eligible"
        else "DC ITERATION_LIMIT; IP FIT_TARGET_REACHED",
        "doi_state": "computed" if decision == "eligible" else "failed",
        "decision_basis": "Recorded conditional IP DOI qualifies four cells."
        if decision == "eligible"
        else "DC fit ITERATION_LIMIT; diagnostic only.",
        "acquisition_ids": [f"IP:{line_id}"],
    }


def _write(tmp_path, monkeypatch, processing, *, line_area=None):
    monkeypatch.setattr(target_reports, "_pick_areas", lambda *_a, **_k: {"north": [], "south": []})
    body = {"target_id": "B01-MVI-01", "decision_use": "eligible", "volume_m3": 1000}
    document = {"bodies": [body], "ip_zones": [], "overlaps": [], "per_model": {}}
    if processing is not None:
        document["ip_processing"] = processing
    geometry = tmp_path / "geometry.json"
    geometry.write_text(json.dumps(document), encoding="utf8")
    facts = target_reports.AreaFacts(
        areas=(("north", "North"), ("south", "South")),
        block_area={"B01": "north"},
        line_area=line_area if line_area is not None else {"L1": "north", "L2": "south"},
    )
    result = target_reports.write_target_facts(
        geometry,
        tmp_path / "sealed-inputs",
        tmp_path / "reports",
        facts=facts,
        data_prefix="Literal",
        project_title="Literal licence",
        licence_name="TEST",
    )
    records = json.loads(result.read_text(encoding="utf8"))["areas"]
    return {
        "whole_licence" if index == 0 else str(record["area"]).lower(): _text(
            _render(tmp_path / f"area-{index}.pdf", **record).path
        )
        for index, record in enumerate(records)
    }


@pytest.mark.parametrize(
    ("decision", "positive", "expected"),
    [
        ("eligible", "below_threshold", "below the stored positive threshold"),
        ("eligible", "zones_extracted", "no qualifying positive coincidence"),
        ("diagnostic_only", "below_threshold", "diagnostic only"),
    ],
)
def test_public_workflow_keeps_literal_crossing_model_coverage_with_no_positive_overlap(
    tmp_path, monkeypatch, decision, positive, expected
):
    line = _line(decision=decision, positive=positive)
    processing = {
        "status": "loaded",
        "lines": [line],
        "body_coverage": [
            {
                **line,
                "volume_target_id": "B01-MVI-01",
                "model_cells_inside_body": 4,
                "supported_cells_inside_body": 4 if decision == "eligible" else 0,
                "above_threshold_cells_inside_body": 0,
                "qualifying_overlap_count": 0,
            }
        ],
    }
    texts = _write(tmp_path, monkeypatch, processing)
    assert texts
    whole = next(text for name, text in texts.items() if "whole_licence" in name)
    assert expected in whole.lower()
    assert "No inverted IP line crosses this body" not in whole
    assert "No inverted induced-polarisation line covers this ground" not in whole
    north = next(text for name, text in texts.items() if "north" in name)
    south = next(text for name, text in texts.items() if "south" in name)
    assert "L1" in north and expected in north.lower()
    assert "L1" not in south


@pytest.mark.parametrize(
    "processing", [None, {"status": "unavailable", "lines": [], "body_coverage": []}]
)
def test_public_workflow_missing_or_legacy_inversion_does_not_invent_no_survey(
    tmp_path, monkeypatch, processing
):
    texts = _write(tmp_path, monkeypatch, processing)
    whole = next(text for name, text in texts.items() if "whole_licence" in name)
    assert "No inverted IP line crosses this body" not in whole
    assert "No inverted induced-polarisation line covers this ground" not in whole
    assert "field survey" in whole.lower()
    assert ("unrecorded" if processing is None else "unavailable") in whole.lower()


def test_public_unassessed_body_alignment_does_not_render_unknown_cell_counts_as_zero(tmp_path):

    line = _line()
    report = _render(
        tmp_path / "unknown.pdf",
        title="Unknown alignment",
        subtitle="No inferred counts",
        bodies=[{"target_id": "B01-MVI-01"}],
        ip_processing={
            "status": "loaded",
            "lines": [line],
            "body_coverage": [
                {
                    **line,
                    "volume_target_id": "B01-MVI-01",
                    "spatial_assessment": "unassessed",
                    "model_cells_inside_body": None,
                    "supported_cells_inside_body": None,
                }
            ],
        },
    )
    text = _text(report.path)
    assert "model/body alignment is unassessed" in text
    assert "Line L1: 0 finite model cell(s) inside this body" not in text


def test_actual_body_support_remains_visible_when_line_assignment_names_another_area(
    tmp_path, monkeypatch
):
    line = _line()
    processing = {
        "status": "loaded",
        "lines": [line],
        "body_coverage": [
            {
                **line,
                "volume_target_id": "B01-MVI-01",
                "model_cells_inside_body": 4,
                "supported_cells_inside_body": 4,
                "above_threshold_cells_inside_body": 0,
                "qualifying_overlap_count": 0,
            }
        ],
    }
    text = _write(tmp_path, monkeypatch, processing, line_area={"L1": "south"})["north"]
    assert "IP line L1: loaded 4 finite model cell(s), 4 locally supported" in text
    assert "IP inversion outputs are unavailable for this scope" not in text


def _canonical_inputs(root):
    import geopandas as gpd
    import pyvista as pv
    from shapely.geometry import LineString

    prefix = "Literal"
    scope = root / "inversion" / "block_B01"
    scope.mkdir(parents=True)
    grid = pv.ImageData(
        dimensions=(5, 3, 3), spacing=(25, 25, 25), origin=(600_000, 5_000_000, 600)
    )
    grid.cell_data["susceptibility_si"] = np.full(grid.n_cells, 0.02)
    grid.cell_data["depth_below_surface_m"] = np.full(grid.n_cells, 50.0)
    grid.cell_data["sensitivity"] = np.ones(grid.n_cells)
    grid.cell_data["doi_index"] = np.full(grid.n_cells, 0.1)
    grid.cast_to_unstructured_grid().save(scope / "block_B01_Scalar_Susceptibility_Model_v01.vtu")
    (scope / "block_B01_Inversion_Metadata_v01.json").write_text(
        json.dumps(
            {
                "mesh": {"depth_core_m": 250.0},
                "depth_of_investigation": {"status": "ESTIMATED", "threshold": 0.2},
                "model_quality": {"scalar": {"status": "FIT_TARGET_REACHED"}},
            }
        ),
        encoding="utf8",
    )
    records = []
    for identifier in ("L1", "L2", "L3"):
        along = np.array([12.5, 37.5, 62.5, 87.5])
        values = np.full(len(along), 2.0)
        if identifier == "L2":
            along = np.concatenate((along, np.arange(512.5, 1012.5, 25)))
            values = np.concatenate((values, np.full(20, 20.0)))
        cells = pd.DataFrame(
            {
                "line_id": identifier,
                "along_m": along,
                "easting": 600_000 + along,
                "northing": 5_000_012.5,
                "elevation_m": 612.5,
                "depth_m": 50.0,
                "cell_m": 25.0,
                "chargeability_mv_v": values,
                "resistivity_ohm_m": 100.0,
                "in_core": True,
                "doi_index": 0.1,
            }
        )
        base = root / f"{prefix}_Phase11_IP_Inversion_{identifier}"
        cells.to_parquet(f"{base}_Model_v01.parquet", index=False)
        pd.DataFrame({"line_id": [identifier], "r_ohm": [1.0]}).to_parquet(
            f"{base}_Data_v01.parquet", index=False
        )
        pair = {"usable": True, "method": "reference pair"}
        metadata = {
            "line_id": identifier,
            "array": "pole-pole",
            "dc": {"status": "FIT_TARGET_REACHED" if identifier != "L3" else "ITERATION_LIMIT"},
            "ip": {"status": "FIT_TARGET_REACHED"},
            "settings": {"doi": True},
            "depth_of_investigation": {"dc": pair, "ip": pair, "threshold": 0.4},
        }
        (root / f"{base.name}_Metadata_v01.json").write_text(json.dumps(metadata), encoding="utf8")
        records.append(
            {
                "line_id": identifier,
                "chargeable_threshold_mv_v": 10.0,
                "geometry": LineString([(600_000, 5_000_012.5), (601_100, 5_000_012.5)]),
            }
        )
    gpd.GeoDataFrame(records, geometry="geometry", crs=32649).to_file(  # ty: ignore[no-matching-overload]
        root / f"{prefix}_Phase11_IP_Inversion_v01.gpkg", layer="ip_inversion_line", driver="GPKG"
    )
    return prefix


def test_public_target_table_retains_loaded_zero_zone_lines_and_exact_local_model_coverage(
    tmp_path,
):
    from mining_pipeline.core.interpretation import target_table

    inputs = tmp_path / "inputs"
    prefix = _canonical_inputs(inputs)
    originals = {
        path: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in inputs.rglob("*")
        if path.is_file()
    }
    result = target_table.write_target_table(
        inputs, tmp_path / "derived", data_prefix=prefix, epsg=32649
    )
    document = json.loads(result.document.read_text(encoding="utf8"))
    processing = document["ip_processing"]
    lines = {item["line_id"]: item for item in processing["lines"]}
    assert set(lines) == {"L1", "L2", "L3"}
    assert lines["L1"]["finite_model_cells"] == lines["L1"]["supported_model_cells"] == 4
    assert lines["L1"]["positive_zone_count"] == 0
    assert lines["L1"]["positive_status"] == "below_threshold"
    assert lines["L2"]["positive_zone_count"] > 0
    assert lines["L3"]["decision_use"] == "diagnostic_only"
    assert lines["L3"]["supported_model_cells"] == 0
    assert all(
        item["crs"] == "EPSG:32649" and item["threshold_bracket_mv_v"] == [8.0, 12.0]
        for item in lines.values()
    )
    coverage = processing["body_coverage"]
    assert len(document["bodies"]) == 1
    assert {item["line_id"] for item in coverage} == set(lines)
    assert all(item["model_cells_inside_body"] == 4 for item in coverage)
    assert all(
        item["above_threshold_cells_inside_body"] == 0 and item["qualifying_overlap_count"] == 0
        for item in coverage
    )
    assert not document["overlaps"]
    for line in lines.values():
        for source in line["source_files"]:
            assert source["sha256"] == originals[Path(source["path"])]
    assert originals == {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in originals}
    assert len(target_table._section_targets_for(inputs, prefix)) == 3


@pytest.mark.parametrize(
    ("crs", "unlocated"), [(None, False), ("EPSG:4326", False), ("EPSG:32649", True)]
)
def test_body_model_coverage_abstains_when_coordinate_alignment_is_unknown(crs, unlocated):
    from mining_pipeline.core.interpretation import target_geometry as geometry

    body = geometry.VolumeTarget("B01-MVI-01", "literal", "magnetisation", "A/m")
    cells = pd.DataFrame(
        {
            "easting": [12.5],
            "northing": [12.5],
            "elevation_m": [12.5],
            "along_m": [12.5],
            "cell_m": [25.0],
            "chargeability_mv_v": [2.0],
            "decision_supported": [True],
        }
    )
    if unlocated:
        cells = cells.drop(columns="easting")
    records = geometry.section_model_coverage(
        [body],
        masks={body.target_id: np.ones((1, 1, 1), dtype=bool)},
        origin=(0, 0, 0),
        cell=25,
        shape=(1, 1, 1),
        line_models={"L1": cells},
        line_facts=[{"line_id": "L1", "crs": crs, "threshold_mv_v": 10.0}],
        comparison_crs="EPSG:32649",
    )
    assert records[0]["spatial_assessment"] == "unassessed"
    assert records[0]["model_cells_inside_body"] is None


@pytest.mark.parametrize("gap", ["unlocated", "cell_size", "nonfinite_xy", "partial_xy"])
def test_public_legacy_model_preserves_finite_section_values_without_complete_world_geometry(
    tmp_path, gap
):
    from mining_pipeline.core.interpretation import target_table
    from mining_pipeline.core.ip.workflow import load_ip_inversion

    inputs = tmp_path / "inputs"
    prefix = _canonical_inputs(inputs)
    model_path = inputs / f"{prefix}_Phase11_IP_Inversion_L1_Model_v01.parquet"
    model = pd.read_parquet(model_path)
    if gap == "unlocated":
        model = model.drop(columns=["easting", "northing"])
    elif gap == "cell_size":
        model = model.drop(columns="cell_m")
    else:
        model.loc[model.index if gap == "nonfinite_xy" else [0], "easting"] = np.nan
    model.to_parquet(model_path, index=False)
    originals = {
        path: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in inputs.rglob("*")
        if path.is_file()
    }
    support = load_ip_inversion(inputs, prefix)
    assert support is not None
    held = next(line.cells for line in support.lines if line.line_id == "L1")
    pd.testing.assert_frame_equal(held, model)

    result = target_table.write_target_table(
        inputs, tmp_path / "derived", data_prefix=prefix, epsg=32649
    )
    document = json.loads(result.document.read_text(encoding="utf8"))
    processing = document["ip_processing"]
    line = next(item for item in processing["lines"] if item["line_id"] == "L1")
    assert line["finite_model_cells"] == 4
    assert line["above_threshold_cells"] == 0
    assert line["supported_model_cells"] == (3 if gap == "partial_xy" else 0)
    assert line["model_geometry_status"] == "incomplete"
    assert line["model_domain"]["along_m"] == [12.5, 87.5]
    if gap == "cell_size":
        assert line["model_domain"]["cell_m"] is None
    elif gap != "partial_xy":
        assert line["model_domain"]["easting"] is None
    coverage = next(item for item in processing["body_coverage"] if item["line_id"] == "L1")
    assert coverage["spatial_assessment"] == "unassessed"
    assert coverage["model_cells_inside_body"] is None
    assert coverage["supported_cells_inside_body"] is None
    report = _render(
        tmp_path / "legacy.pdf",
        title="Legacy finite section values",
        subtitle="World geometry is incomplete",
        bodies=document["bodies"],
        ip_processing=processing,
    )
    text = _text(report.path)
    assert "IP line L1: loaded 4 finite model cell(s)" in text
    assert "Line L1: model/body alignment is unassessed" in text
    assert "Line L1: 0 finite model cell(s) inside this body" not in text
    assert len(target_table._section_targets_for(inputs, prefix)) == 3
    assert originals == {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in originals}


def test_loaded_unlocated_legacy_positive_values_are_not_reported_below_threshold(tmp_path):
    from mining_pipeline.core.interpretation import target_table
    from mining_pipeline.core.ip.workflow import load_ip_inversion

    inputs = tmp_path / "inputs"
    prefix = _canonical_inputs(inputs)
    model_path = inputs / f"{prefix}_Phase11_IP_Inversion_L1_Model_v01.parquet"
    model = pd.read_parquet(model_path).drop(columns=["easting", "northing"])
    model["chargeability_mv_v"] = 20.0
    model.to_parquet(model_path, index=False)
    support = load_ip_inversion(inputs, prefix)
    assert support is not None
    held = next(line.cells for line in support.lines if line.line_id == "L1")
    pd.testing.assert_frame_equal(held, model)
    processing = target_table._section_processing_for(inputs, prefix)
    line = next(item for item in processing.document["lines"] if item["line_id"] == "L1")
    assert line["above_threshold_cells"] == 4
    assert line["finite_model_cells"] == 4
    assert line["positive_status"] == "zones_extracted"
    assert line["positive_zone_count"] == 1
    assert line["supported_above_threshold_cells"] == 0
    assert line["model_geometry_status"] == "incomplete"


@pytest.mark.parametrize("threshold", [np.nan, np.inf, -np.inf])
def test_public_nonfinite_stored_threshold_keeps_positive_assessment_unknown(tmp_path, threshold):
    import geopandas as gpd

    from mining_pipeline.core.interpretation import target_table
    from mining_pipeline.core.ip.workflow import load_ip_inversion

    inputs = tmp_path / "inputs"
    prefix = _canonical_inputs(inputs)
    package = inputs / f"{prefix}_Phase11_IP_Inversion_v01.gpkg"
    layer = gpd.read_file(package, layer="ip_inversion_line")
    layer.loc[layer["line_id"] == "L1", "chargeable_threshold_mv_v"] = threshold
    layer.to_file(package, layer="ip_inversion_line", driver="GPKG")
    originals = {
        path: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in inputs.rglob("*")
        if path.is_file()
    }
    assert load_ip_inversion(inputs, prefix) is not None
    table = target_table.write_target_table(
        inputs, tmp_path / "derived", data_prefix=prefix, epsg=32649
    )
    document = json.loads(table.document.read_text(encoding="utf8"))
    processing = document["ip_processing"]
    line = next(item for item in processing["lines"] if item["line_id"] == "L1")
    assert line["above_threshold_cells"] is None
    assert line["supported_above_threshold_cells"] is None
    assert line["threshold_mv_v"] is None
    assert line["threshold_bracket_mv_v"] is None
    assert line["positive_status"] == "unassessed"
    assert line["positive_zone_count"] is None
    assert line["finite_model_cells"] == line["supported_model_cells"] == 4
    body = next(item for item in processing["body_coverage"] if item["line_id"] == "L1")
    assert body["model_cells_inside_body"] == body["supported_cells_inside_body"] == 4
    assert body["above_threshold_cells_inside_body"] is None
    assert body["supported_above_threshold_cells_inside_body"] is None
    assert body["qualifying_overlap_count"] is None
    assert any(item["line_id"] == "L2" for item in document["ip_zones"])
    report = _render(
        tmp_path / "unknown-threshold.pdf",
        title="Unknown positive threshold",
        subtitle="Coverage still known",
        bodies=document["bodies"],
        ip_processing=processing,
    )
    text = _text(report.path)
    assert "positive threshold is unrecorded or invalid" in text
    assert "supported model cells are below the stored positive threshold" not in text
    assert "covered model cells are below the stored positive threshold" not in text
    assert originals == {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in originals}


@pytest.mark.parametrize("duplicate_first", [False, True])
def test_public_duplicate_legacy_exports_abstain_without_mixing_models_or_source_ids(
    tmp_path, duplicate_first
):
    from mining_pipeline.core.interpretation import target_table
    from mining_pipeline.core.ip.workflow import load_ip_inversion

    inputs = tmp_path / "inputs"
    prefix = _canonical_inputs(inputs)
    original = inputs / f"{prefix}_Phase11_IP_Inversion_L1"
    duplicate = inputs / f"{prefix}_Phase11_IP_Inversion_{'A' if duplicate_first else 'Z'}_copy"
    for suffix in ("_Model_v01.parquet", "_Data_v01.parquet", "_Metadata_v01.json"):
        shutil.copy2(Path(f"{original}{suffix}"), Path(f"{duplicate}{suffix}"))
    path = Path(f"{duplicate}_Model_v01.parquet")
    copied = pd.read_parquet(path).iloc[:1].copy()
    copied["chargeability_mv_v"] = 20.0
    copied.to_parquet(path, index=False)
    originals = {
        item: hashlib.sha256(item.read_bytes()).hexdigest()
        for item in inputs.rglob("*")
        if item.is_file()
    }
    support = load_ip_inversion(inputs, prefix)
    assert support is not None
    assert sum(item.line_id == "L1" for item in support.lines) == 2
    table = target_table.write_target_table(
        inputs, tmp_path / "derived", data_prefix=prefix, epsg=32649
    )
    document = json.loads(table.document.read_text(encoding="utf8"))
    processing = document["ip_processing"]
    ambiguous = [item for item in processing["lines"] if item["line_id"] == "L1"]
    assert len(ambiguous) == 1
    line = ambiguous[0]
    assert line["processing_status"] == "ambiguous"
    assert line["positive_zone_count"] is None
    assert line["finite_model_cells"] is None
    assert line["positive_status"] == "unassessed"
    assert line["decision_use"] == "not_assessed"
    exports = line["source_exports"]
    assert len(exports) == 2
    models = [
        item
        for export in exports
        for item in export["source_files"]
        if item["path"].endswith("_Model_v01.parquet")
    ]
    assert {Path(item["path"]) for item in models} == {
        Path(f"{original}_Model_v01.parquet"),
        Path(f"{duplicate}_Model_v01.parquet"),
    }
    for export in exports:
        for item in export["source_files"]:
            assert item["sha256"] == originals[Path(item["path"])]
    body = next(item for item in processing["body_coverage"] if item["line_id"] == "L1")
    assert body["spatial_assessment"] == "unassessed"
    assert body["model_cells_inside_body"] is None
    assert body["qualifying_overlap_count"] is None
    assert not any(item["line_id"] == "L1" for item in document["ip_zones"] + document["overlaps"])
    assert any(item["line_id"] == "L2" for item in document["ip_zones"])
    report = _render(
        tmp_path / "ambiguous.pdf",
        title="Ambiguous exports",
        subtitle="Independent valid lines retained",
        bodies=document["bodies"],
        ip_processing=processing,
    )
    assert "ambiguous line identity" in _text(report.path)
    assert originals == {item: hashlib.sha256(item.read_bytes()).hexdigest() for item in originals}
