"""The shared report renders recorded scientific meaning without recomputation."""

from __future__ import annotations

import hashlib

import pytest
from pypdf import PdfReader
from pypdf.generic import DictionaryObject, StreamObject

from mining_pipeline.products import scientific_report as report


def _text(path):
    return "\n".join(page.extract_text() for page in PdfReader(path).pages)


def test_run_report_preserves_units_qualification_and_gaps_without_recomputing(
    tmp_path, monkeypatch
):
    from mining_pipeline.core.magnetics import anomalies

    monkeypatch.setattr(
        anomalies,
        "pick_with_ground_survey",
        lambda *_a, **_k: pytest.fail("Rendering recalculated anomalies"),
    )
    source = tmp_path / "qualified.json"
    source.write_text('{"evidence_kind":"design_assumption"}', encoding="utf8")
    before = source.read_bytes()
    path = report.write_run_report(
        tmp_path / "report.pdf",
        project_name="Example",
        run_id="run-123",
        epsg=32649,
        phases=[{"id": "11", "execution_status": "ok", "qaqc_pending": True}],
        artifacts=[
            {
                "path": source.name,
                "sha256": hashlib.sha256(before).hexdigest(),
                "size_bytes": len(before),
                "phase_id": "11",
            }
        ],
        facts=[
            {
                "title": "Qualified design",
                "depth_m": None,
                "chargeability_mv_v": 12.5,
                "uncertainty": "Reference-model sensitivity only",
                "decision_use": "diagnostic_only",
                "acquisition_relationship": "same_acquisition_consistency",
                "qualification": "Assumed depth; no surveyed elevation or interval grade.",
            }
        ],
        gaps=["Sensor calibration unavailable"],
    )
    text = _text(path)
    for fragment in (
        "run-123",
        "EPSG:32649",
        "depth_m",
        "unrecorded",
        "chargeability_mv_v",
        "12.5",
        "Reference-model sensitivity only",
        "diagnostic_only",
        "same_acquisition_consistency",
        "Assumed depth",
        "Sensor calibration unavailable",
        hashlib.sha256(before).hexdigest(),
    ):
        assert fragment in text
    assert source.read_bytes() == before


def test_report_table_paginates_and_preserves_every_row(tmp_path):
    rows = tuple(
        (f"TARGET-{index:03}", "Uncertainty and local model support remain unresolved. " * 5)
        for index in range(95)
    )
    path = report.write_report(
        report.Report(
            "Results",
            sections=(
                report.Section("Targets", (report.Table(("Identifier", "Qualification"), rows),)),
            ),
        ),
        tmp_path / "report.pdf",
    )
    reader = PdfReader(path)
    text = _text(path)
    assert len(reader.pages) > 2
    assert all(text.count(f"TARGET-{index:03}") == 1 for index in range(95))
    assert all("Identifier" in page.extract_text() for page in reader.pages)


@pytest.mark.parametrize("facts", [(), ({"title": "Empty phase", "result": {}},)])
def test_absent_facts_do_not_claim_an_empty_scientific_result(tmp_path, facts):
    path = report.write_run_report(
        tmp_path / "report.pdf",
        project_name="Example",
        run_id="empty",
        epsg=None,
        phases=[],
        artifacts=[],
        facts=facts,
    )
    text = _text(path)
    assert "No classified canonical scientific facts were supplied" in text
    assert "does not establish a scientific finding" in text
    assert "CRS unrecorded" in text


def test_phase_summary_does_not_repeat_canonical_scientific_facts_or_inventories(tmp_path):
    fact = {
        "title": "Qualified model support",
        "chargeability_mv_v": 12.5,
        "qualification": "Unique recorded sensitivity qualification for this model.",
    }
    path = report.write_run_report(
        tmp_path / "report.pdf",
        project_name="Example",
        run_id="compact",
        epsg=32649,
        phases=[
            {
                "phase_id": "02",
                "name": "Supported processing",
                "status": "ok",
                "execution_status": "complete",
                "evidence_status": "provisional",
                "qaqc_passed": True,
                "qaqc_pending": True,
                "gate": {"decision": "supported", "reason": "Calibration remains unresolved"},
                "qualification": "Phase support qualification retained.",
                "outputs": ["private-output-one.json", "private-output-two.json"],
                "output_artifacts": [{"path": "private-artifact-inventory.json"}],
                "sealed_files": [{"path": "private-seal-inventory.json"}],
                "sources": [{"path": "private-source-inventory.json"}],
                "ingest_failures": [
                    {"source": "private-failed-input-one", "error": "Array geometry is invalid."},
                    {"source": "private-failed-input-two", "error": "Array geometry is invalid."},
                ],
                "facts": fact,
            }
        ],
        artifacts=[{"path": "data/02/qualified.json", "sha256": "a" * 64, "size_bytes": 40}],
        facts=[fact],
    )
    text = _text(path)
    assert text.count("Unique recorded sensitivity qualification for this model.") == 1
    assert "chargeability_mv_v" in text and "12.5" in text
    assert "Calibration remains unresolved" in text
    assert "Phase support qualification retained" in text
    assert "output_count 2" in text
    assert "qaqc_pending True" in text
    assert "ingest_failure_count 2" in text
    assert text.count("Array geometry is invalid.") == 1
    assert "private-" not in text
    assert "data/02/qualified.json" in text
    assert "a" * 64 in text


def test_failed_empty_facts_do_not_add_title_only_report_pages(tmp_path):
    path = report.write_run_report(
        tmp_path / "report.pdf",
        project_name="Example",
        run_id="failed-empty",
        epsg=32649,
        phases=[
            {
                "phase_id": "06",
                "name": "Acquisition",
                "execution_status": "failed",
                "evidence_status": "invalid",
                "error": "Required calibrated source is absent.",
                "outputs": [],
                "facts": {},
            }
        ],
        artifacts=[],
        facts=[
            {"title": "TITLE_ONLY_PHASE"},
            {"title": "EMPTY_LIST_PHASE", "results": []},
            {"title": "EMPTY_MAPPING_PHASE", "result": {}},
            {"title": "MISSING_PAYLOAD_PHASE", "result": None},
            {"title": "WHITESPACE_PHASE", "result": " "},
            {"title": "Observed zero", "observations": 0, "calibrated": False},
        ],
        gaps=["No qualifying input supports the failed acquisition."],
    )
    text = _text(path)
    assert "TITLE_ONLY_PHASE" not in text
    assert "EMPTY_LIST_PHASE" not in text
    assert "EMPTY_MAPPING_PHASE" not in text
    assert "MISSING_PAYLOAD_PHASE" not in text
    assert "WHITESPACE_PHASE" not in text
    assert "Required calibrated source is absent." in text
    assert "No qualifying input supports the failed acquisition." in text
    assert "observations 0" in text
    assert "calibrated False" in text
    assert len(PdfReader(path).pages) == 4


def test_report_distinguishes_partial_summary_from_complete_source(tmp_path):
    path = report.write_run_report(
        tmp_path / "report.pdf",
        project_name="Example",
        run_id="large",
        epsg=32649,
        phases=[],
        artifacts=[],
        facts=[
            {
                "title": "Targets",
                "source_path": "complete-targets.json",
                "targets": [{"id": f"T{i}"} for i in range(20)],
            }
        ],
    )
    text = _text(path)
    assert "Showing 12 of 20 records" in text
    assert "8 further records remain" in text
    assert "complete-targets.json" in text


def test_report_uses_verified_figure_reference_without_rewriting_it(tmp_path):
    from PIL import Image

    figure = tmp_path / "section.png"
    Image.new("RGB", (10, 5), (20, 50, 100)).save(figure)
    before = figure.read_bytes()
    path = report.write_run_report(
        tmp_path / "report.pdf",
        project_name="Example",
        run_id="figure",
        epsg=32649,
        phases=[],
        artifacts=[
            {
                "path": figure.name,
                "role": "figure",
                "caption": "Model support section; metres",
                "sha256": hashlib.sha256(before).hexdigest(),
                "size_bytes": len(before),
            }
        ],
    )
    reader = PdfReader(path)
    resources = [page["/Resources"] for page in reader.pages]
    assert any(
        "/XObject" in resource for resource in resources if isinstance(resource, DictionaryObject)
    )
    assert "Model support section; metres" in _text(path)
    assert figure.read_bytes() == before


def test_report_rejects_figure_escape_and_non_pdf_output(tmp_path):
    with pytest.raises(ValueError, match="portable"):
        report.write_run_report(
            tmp_path / "report.pdf",
            project_name="Example",
            run_id="escape",
            epsg=32649,
            phases=[],
            artifacts=[{"path": "../outside.png", "role": "figure"}],
        )
    with pytest.raises(ValueError, match="PDF"):
        report.write_report(report.Report("Results"), tmp_path / "report.docx")


def test_nested_operation_facts_keep_target_eligibility(tmp_path):
    path = report.write_run_report(
        tmp_path / "report.pdf",
        project_name="Example",
        run_id="nested",
        epsg=32649,
        phases=[],
        artifacts=[],
        facts=[
            {
                "result": {
                    "counts": {"bodies": 1, "zones": 0},
                    "geometry": {
                        "bodies": [
                            {
                                "target_id": "M1",
                                "decision_use": "diagnostic_only",
                                "decision_basis": "Reference-level sensitivity unresolved",
                            }
                        ]
                    },
                }
            }
        ],
    )
    text = _text(path)
    assert "M1: Diagnostic only; not a drill target" in text
    assert "Reference-level sensitivity unresolved" in text


def test_report_keeps_figure_transparency_for_missing_spatial_support(tmp_path):
    from PIL import Image

    figure = tmp_path / "support.png"
    pixels = Image.new("RGBA", (2, 1), (80, 20, 10, 255))
    pixels.putpixel((0, 0), (80, 20, 10, 0))
    pixels.save(figure)
    path = report.write_run_report(
        tmp_path / "report.pdf",
        project_name="Example",
        run_id="masked",
        epsg=32649,
        phases=[],
        artifacts=[{"path": figure.name, "role": "figure"}],
    )
    resources = PdfReader(path).pages[-1]["/Resources"]
    assert isinstance(resources, DictionaryObject)
    images = resources["/XObject"]
    assert isinstance(images, DictionaryObject)
    image = next(iter(images.values())).get_object()
    assert isinstance(image, StreamObject)
    mask = image["/SMask"]
    assert isinstance(mask, StreamObject)
    assert mask.get_data() == b"\x00\xff"


def test_existing_scientific_figure_bundle_is_embedded_once_without_recalculation(
    tmp_path, monkeypatch
):
    from mining_pipeline.products import inversion_figures, pdf_map

    monkeypatch.setattr(
        inversion_figures,
        "inversion_qc_pages",
        lambda *_a, **_k: pytest.fail("Delivery recalculated figure inputs"),
    )
    image = pdf_map.PdfImage(2, 1, b"\x50\x14\x0a" * 2, b"\x00\xff")
    page = pdf_map.PdfPage(
        "\n".join(
            (
                pdf_map.pdf_text(48, 560, "Conditional DOI and partial terrain support", 12),
                pdf_map.pdf_text(750, 30, "Page 99", 8),
                "q 200 0 0 100 48 200 cm /Support Do Q",
            )
        ),
        {"Support": image},
    )
    files = pdf_map.write_figure_bundle(
        tmp_path / "Example_Scientific_Figures.json",
        [page],
        qualifications=["No geological uniqueness or surveyed body boundary is inferred."],
    )
    assert not list(tmp_path.glob("*.pdf"))
    assert pdf_map.figure_bundle_dependencies(files[0]) == (files[1].resolve(),)
    loaded, qualification = pdf_map.read_figure_bundle(files[0])
    assert loaded == (page,)
    assert qualification == ("No geological uniqueness or surveyed body boundary is inferred.",)
    before = {path: path.read_bytes() for path in files}
    path = report.write_run_report(
        tmp_path / "report.pdf",
        project_name="Example",
        run_id="bundled",
        epsg=32649,
        phases=[],
        artifacts=[
            {"path": files[0].name, "role": "scientific_figures"},
            {"path": files[1].relative_to(tmp_path).as_posix(), "role": "figure"},
        ],
    )
    reader = PdfReader(path)
    assert (
        sum(
            "Conditional DOI and partial terrain support" in page.extract_text()
            for page in reader.pages
        )
        == 1
    )
    assert "No geological uniqueness" in _text(path)
    assert "Page 99" not in _text(path)
    assert all(path.read_bytes() == content for path, content in before.items())
    assert list(tmp_path.glob("*.pdf")) == [path]


def test_scientific_figure_bundle_rejects_unverified_parent_escape(tmp_path):
    import json

    from mining_pipeline.products.pdf_map import figure_bundle_dependencies

    path = tmp_path / "Example_Scientific_Figures.json"
    path.write_text(
        json.dumps(
            {
                "format": "scientific-figures/1",
                "qualifications": [],
                "pages": [{"content": "", "images": {"Image": "../outside.png"}}],
            }
        ),
        encoding="utf8",
    )
    with pytest.raises(ValueError, match="portable"):
        figure_bundle_dependencies(path)


def _qualified_row(identifier, **values):
    return {"target_id": identifier, **values}


def test_every_recorded_qualification_field_reaches_the_report(tmp_path):
    ordinary = [_qualified_row(f"B01-{index:02}", decision_use="eligible") for index in range(14)]
    bodies = [
        *ordinary,
        _qualified_row(
            "BODYX",
            decision_use="eligible",
            decision_basis="BASISX fit reached",
            fit_status="FITX",
            doi_state="DOIX",
            ip_line_relation="between_lines",
            ip_line_distance_m=212.4,
            ip_line_relation_note="RELNOTEX",
            qualification=["QUALLISTX"],
        ),
    ]
    facts = {
        "title": "Contract",
        "bodies": bodies,
        "zones": [_qualified_row("ZONEX", decision_use="diagnostic_only", qualification="QZX")],
        "ip_zones": [_qualified_row("IPZX", ip_line_relation="on_line", ip_line_distance_m=0)],
        "targets": [_qualified_row("TARGX", decision_use="diagnostic_only", doi_state="DOIT")],
        "limitations": ["LIMITTOPX"],
        "qualifications": ["QUALTOPX"],
        "result": {
            "limitations": ["LIMITNESTX"],
            "qualification": [
                {
                    "fit_status": "ITERATION_LIMIT",
                    "doi_state": "computed",
                    "decision_use": "diagnostic_only",
                    "decision_basis": "MODELBASISX",
                }
            ],
        },
    }
    path = report.write_run_report(
        tmp_path / "report.pdf",
        project_name="Example",
        run_id="contract",
        epsg=32649,
        phases=[],
        artifacts=[],
        facts=[facts],
    )
    text = _text(path)
    for fragment in (
        "BODYX",
        "BASISX",
        "FITX",
        "DOIX",
        "between_lines",
        "212 m",
        "RELNOTEX",
        "QUALLISTX",
        "ZONEX: Diagnostic only",
        "QZX",
        "IPZX",
        "on_line",
        "TARGX",
        "DOIT",
        "LIMITTOPX",
        "QUALTOPX",
        "LIMITNESTX",
        "ITERATION_LIMIT",
        "MODELBASISX",
    ):
        assert fragment in text, fragment


def test_every_target_keeps_its_sources_beyond_the_summary_row_limit(tmp_path):
    target_sources = [
        {"target_id": f"TV-{index:02}", "supporting_sources": f"survey-{index:02}.gpkg"}
        for index in range(15)
    ]
    path = report.write_run_report(
        tmp_path / "report.pdf",
        project_name="Sources",
        run_id="all-targets",
        epsg=32649,
        phases=[],
        artifacts=[],
        facts=[{"target_sources": target_sources}],
    )
    text = " ".join(_text(path).split())
    for row in target_sources:
        assert f"{row['target_id']} supporting sources: {row['supporting_sources']}." in text


def test_depth_to_top_convention_is_stated_once_for_every_body(tmp_path):
    meaning = "DEPTHMEANINGX top is a smoothed-threshold crossing, not outcrop"
    bodies = [
        _qualified_row(f"B{index}", decision_use="eligible", depth_to_top_meaning=meaning)
        for index in range(3)
    ]
    path = report.write_run_report(
        tmp_path / "report.pdf",
        project_name="Example",
        run_id="depth",
        epsg=32649,
        phases=[],
        artifacts=[],
        facts=[{"title": "Bodies", "bodies": bodies}],
    )
    text = " ".join(_text(path).split())
    assert text.count("Depth to top: DEPTHMEANINGX") == 1


def test_body_caveats_from_the_target_table_are_stated_once_as_bullets(tmp_path):
    import json

    import numpy as np

    from mining_pipeline.core.interpretation import target_geometry as tg
    from mining_pipeline.core.interpretation import target_table
    from mining_pipeline.engine.workflows.operations import _result_facts

    # Three separate one-cell peaks, each with a low tail that joins it at the loose level:
    # tails of 20 and 12 cells make the body unresolved, a tail of 3 does not.
    grid = np.full((5, 5, 24), np.nan)
    for row, tail in ((0, 20), (2, 12), (4, 3)):
        grid[2, row, :tail] = 0.5
        grid[2, row, 0] = 1.0
    bodies = tg.volume_targets(
        grid,
        origin=(1000.0, 2000.0, 0.0),
        cell=10.0,
        level=0.9,
        quantity="susceptibility",
        unit="SI",
        source="Analytical connected-cell fixture",
        level_basis="Independent constructed levels",
        bracket=(0.1, 0.95),
        min_cells=1,
    )
    unresolved = {
        body.target_id: body.threshold_volume_ratio
        for body in bodies
        if body.threshold_extent_status == "unresolved"
    }
    resolved = [body.target_id for body in bodies if body.target_id not in unresolved]
    assert set(unresolved.values()) == {12, 20} and len(resolved) == 1
    assert all(body.depth_caveat == tg.MAGNETIC_DEPTH_CAVEAT for body in bodies)

    output = tmp_path / "scientific"
    output.mkdir()
    document = output / "Test_Target_Geometry.json"
    document.write_text(
        json.dumps(
            {
                "magnetic_depth_caveat": tg.MAGNETIC_DEPTH_CAVEAT,
                "bodies": [target_table.target_row(body) for body in bodies],
            },
            default=str,
        ),
        encoding="utf8",
    )
    facts = _result_facts(
        "interpretation.target-table",
        target_table.TargetTableResult(output, document, len(bodies), 0, 0, ()),
        output,
    )
    path = report.write_run_report(
        tmp_path / "report.pdf",
        project_name="Example",
        run_id="caveats",
        epsg=32649,
        phases=[],
        artifacts=[],
        facts=[{"title": "Phase 11: Target table", "result": facts}],
    )
    text = " ".join(_text(path).split())
    assert text.count(f"- Depth: {tg.MAGNETIC_DEPTH_CAVEAT}") == 1
    assert text.count("- Not separable at this threshold:") == 1
    statement = text.split("- Not separable at this threshold:")[1].split("Across the")[0]
    for target_id, ratio in unresolved.items():
        assert f"{target_id} ({ratio:,.0f}x)" in statement
    assert resolved[0] not in statement
    assert tg.THRESHOLD_EXTENT_READING in text


def test_summarised_row_tables_keep_qualifications_and_name_the_full_record(tmp_path):
    rows = [_qualified_row(f"T{index}", decision_use="eligible") for index in range(19)]
    rows.append(_qualified_row("DIAGX", decision_use="diagnostic_only", decision_basis="LOWDOI"))
    path = report.write_run_report(
        tmp_path / "report.pdf",
        project_name="Example",
        run_id="summary",
        epsg=32649,
        phases=[],
        artifacts=[],
        facts=[
            {
                "title": "Bodies",
                "record_location": "provenance/run-1/run_manifest.json",
                "result": {"bodies": {"total_rows": 260, "omitted_rows": 240, "rows": rows}},
            }
        ],
    )
    text = _text(path)
    assert "DIAGX: Diagnostic only" in text and "LOWDOI" in text
    assert "240" in text and "provenance/run-1/run_manifest.json" in text
    assert "result.bodies.rows" in text


def test_report_figures_are_downsampled_while_the_packaged_file_is_unchanged(tmp_path):
    from PIL import Image

    figure = tmp_path / "large.png"
    Image.new("RGB", (3200, 1600), (20, 50, 100)).save(figure)
    before = figure.read_bytes()
    path = report.write_run_report(
        tmp_path / "report.pdf",
        project_name="Example",
        run_id="large-figure",
        epsg=32649,
        phases=[],
        artifacts=[{"path": figure.name, "role": "figure"}],
    )
    resources = PdfReader(path).pages[-1]["/Resources"]
    assert isinstance(resources, DictionaryObject)
    images = resources["/XObject"]
    assert isinstance(images, DictionaryObject)
    image = next(iter(images.values())).get_object()
    assert isinstance(image, StreamObject)
    assert max(int(image["/Width"]), int(image["/Height"])) <= 1600
    assert figure.read_bytes() == before
