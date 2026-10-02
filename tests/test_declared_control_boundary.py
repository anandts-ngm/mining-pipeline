"""Declared control roles, material identities and report criteria cross boundaries intact."""

from types import SimpleNamespace
from typing import Any
from xml.etree import ElementTree
from zipfile import ZipFile

import pandas as pd
import pytest

from mining_pipeline.core.geochemistry import (
    assay_lab,
    orientation_geochem,
    pxrf,
    qc_controls,
    soil_grid,
)
from mining_pipeline.phases.phase09_soil_grid import Phase09SoilGrid
from mining_pipeline.products import soil_reporting


@pytest.mark.parametrize(
    "label", ["Certified reference material", " CERTIFIED REFERENCE MATERIAL "]
)
def test_explicit_material_role_is_crm(label):
    assert pxrf.classify_reading(label) is pxrf.ControlKind.CRM


@pytest.mark.parametrize(
    "label",
    [
        None,
        "",
        "ordinary rock notes",
        "reference material",
        "uncertified reference material",
        "not a certified reference material",
    ],
)
def test_unresolved_or_negative_declarations_remain_unknown(label):
    kind = pxrf.classify_reading(label)
    assert kind is pxrf.ControlKind.UNKNOWN
    assert qc_controls.routine_mask(pd.Series([kind])).tolist() == [True]


@pytest.mark.parametrize(
    ("labels", "expected"),
    [
        (("Routine sample", "CRM"), "field"),
        (("CRM", "Routine sample"), "crm"),
        (("Field duplicate CRM",), "field_duplicate"),
        (("Calibration standard",), "calibration"),
        (("Blank standard",), "blank"),
        (("Oreos 502d",), "crm"),
        (("24d",), "crm"),
        (("Dub",), "field_duplicate"),
    ],
)
def test_existing_alias_and_label_priority_is_preserved(labels, expected):
    assert pxrf.classify_reading(*labels).value == expected


def test_journal_population_preserves_source_identity_and_declared_role(tmp_path):
    raw = pd.DataFrame(
        {
            "Master Sample ID": ["TE26-001-SS", "TE26-002-SS", "TE26-003-SS"],
            "QA_QC": ["Routine sample", "Certified reference material", "Routine sample"],
            "Soil horizon": ["B", "B", "B"],
        }
    )
    path = tmp_path / "journal.xlsx"
    raw.to_excel(path, sheet_name="05_Soil_Хөрс", index=False)
    frame = orientation_geochem.read_soil_journal(path)
    assert frame.qa_qc.tolist() == raw.QA_QC.tolist()
    assert frame.sample_id_raw.tolist() == raw["Master Sample ID"].tolist()
    assert frame.control_kind.tolist() == ["field", "crm", "field"]
    assert qc_controls.routine_mask(frame.control_kind).tolist() == [True, False, True]
    assert qc_controls.control_counts(frame.control_kind) == {"crm": 1}


def test_normalized_pxrf_excludes_control_from_screening_but_keeps_observation(tmp_path):
    path = tmp_path / "screening.xlsx"
    pd.DataFrame(
        {
            "Sample_ID": ["TE26-001-SS", "TE26-002-SS", "unlabelled"],
            "QA_Type": ["Routine sample", "Certified reference material", None],
            "Cu_ppm": [10.0, 5000.0, 20.0],
        }
    ).to_excel(path, index=False)
    export = pxrf.read_pxrf(path, cache_root=tmp_path / "cache")
    assert export.readings.qa_type.iloc[1] == "Certified reference material"
    assert export.readings.control_kind.tolist() == ["field", "crm", "unknown"]
    assert export.screenable_readings.sample_code.tolist() == ["TE26-001-SS", "unlabelled"]
    assert sorted(export.results.concentration_ppm) == [10.0, 20.0, 5000.0]
    assert export.unclassified_readings == 1


@pytest.mark.parametrize("declaration", ["CRM", "Standard", "Certified reference material"])
def test_journal_role_and_independent_team_identity_preserve_separate_authority(
    monkeypatch, declaration
):
    phase = Phase09SoilGrid()
    monkeypatch.setattr(phase, "_team_qaqc_workbook", lambda ctx: ({"C1": "OREAS 24d"}, set()))
    grid = pd.DataFrame({"sample_id": ["C1"], "qa_qc": [declaration], "control_kind": ["crm"]})
    ctx: Any = SimpleNamespace()
    key = phase._qc_key(ctx, grid, None).iloc[0]
    assert key["kind"] == "crm"
    assert key["typing_source"] == "journal"
    assert key["code"] == "OREAS 24d"
    assert key["code_source"] == "team_qaqc_workbook"
    assert grid.qa_qc.iloc[0] == declaration


@pytest.mark.parametrize(("kind", "code"), [("crm", "Oreos 502d"), ("blank", "Blank")])
def test_team_material_cannot_overwrite_a_concrete_journal_code_or_role(monkeypatch, kind, code):
    phase = Phase09SoilGrid()
    monkeypatch.setattr(phase, "_team_qaqc_workbook", lambda ctx: ({"C1": "OREAS 24d"}, set()))
    grid = pd.DataFrame({"sample_id": ["C1"], "qa_qc": [code], "control_kind": [kind]})
    ctx: Any = SimpleNamespace()
    key = phase._qc_key(ctx, grid, None).iloc[0]
    assert key["kind"] == kind
    assert key["code"] == code
    assert key["typing_source"] == key["code_source"] == "journal"
    assert "OREAS 24d" in key["code_conflict"]
    assert "journal" in key["code_conflict"].lower()
    assert phase._notes


def test_generic_role_without_independent_identity_does_not_invent_a_certificate(monkeypatch):
    phase = Phase09SoilGrid()
    monkeypatch.setattr(phase, "_team_qaqc_workbook", lambda ctx: None)
    grid = pd.DataFrame(
        {"sample_id": ["C1"], "qa_qc": ["Certified reference material"], "control_kind": ["crm"]}
    )
    ctx: Any = SimpleNamespace()
    key = phase._qc_key(ctx, grid, None).iloc[0]
    assert key["kind"] == "crm" and key["typing_source"] == "journal"
    assert pd.isna(key["code"]) and pd.isna(key["code_source"])
    assessment = qc_controls.crm_assessment(
        pd.DataFrame([{**key.to_dict(), "element": "Cu", "value_ppm": 100.0}]), ()
    )
    assert assessment.iloc[0].verdict == "NOT_CERTIFIED"
    assert pd.isna(assessment.iloc[0].certified_ppm)


@pytest.mark.parametrize("control_ppm", [1000.0, 10_000_000.0])
def test_declared_extreme_control_cannot_change_the_routine_thresholds(
    tmp_path, monkeypatch, control_ppm
):
    identifiers = [f"TE26-{n:03d}-SS" for n in range(1, 102)]
    journal = tmp_path / "journal.xlsx"
    pd.DataFrame(
        {
            "Master Sample ID": identifiers,
            "QA_QC": ["Routine sample"] * 100 + ["Certified reference material"],
        }
    ).to_excel(journal, sheet_name="05_Soil_Хөрс", index=False)
    certificate = tmp_path / "UB123456.csv"
    certificate.write_text(
        '"UB123456 3 42"\nReceived 1-Jan-26,\nReported 2-Jan-26,\n'
        '"batch","Cu"\n"METHOD","ICP"\n"LDETECTION","0.5"\n'
        '"UDETECTION","100000000"\n"UNITS","PPM"\n'
        + "".join(
            f'"{sample_id}",{value}\n'
            for sample_id, value in zip(identifiers, [*range(1, 101), control_ppm], strict=True)
        ),
        encoding="cp1252",
    )
    grid = orientation_geochem.read_soil_journal(journal)
    lab = assay_lab.read_sgs_certificate(certificate)
    phase = Phase09SoilGrid()
    phase._grid_rows = len(grid)
    monkeypatch.setattr(phase, "_team_qaqc_workbook", lambda ctx: None)
    ctx: Any = SimpleNamespace()
    key = phase._qc_key(ctx, grid, lab)
    grid = phase._apply_qc_key(grid, key)
    wide, tidy = phase._validate(grid, lab)
    assert phase._primaries == 100
    assert phase._controls == {"crm": 1}
    assert len(wide) == 100 and len(tidy) == 101
    assert tidy.loc[~tidy.routine, "value_ppm"].tolist() == [control_ppm]
    thresholds = soil_grid.percentile_thresholds(tidy[tidy.routine]).iloc[0]
    assert thresholds.n_values == 100
    assert thresholds.p75_ppm == 75.25
    assert thresholds.p98_ppm == 98.02


def test_team_fallback_roles_remain_available_for_routine_and_lab_only_ids(monkeypatch):
    phase = Phase09SoilGrid()
    monkeypatch.setattr(phase, "_team_qaqc_workbook", lambda ctx: ({"R1": "24d"}, {"L1"}))
    grid = pd.DataFrame(
        {"sample_id": ["R1"], "qa_qc": ["Routine sample"], "control_kind": ["field"]}
    )
    ctx: Any = SimpleNamespace()
    lab = SimpleNamespace(results=pd.DataFrame({"sample_id": ["R1", "L1", "untyped"]}))
    key = phase._qc_key(ctx, grid, lab).set_index("sample_id")
    assert [key.at["R1", name] for name in ["kind", "code", "typing_source", "code_source"]] == [
        "crm",
        "24d",
        "team_qaqc_workbook",
        "team_qaqc_workbook",
    ]
    assert [key.at["L1", name] for name in ["kind", "code"]] == ["field_duplicate", "dub"]
    assert phase._untyped_inserts == ("untyped",)


def test_equivalent_duplicate_roles_do_not_create_a_material_conflict(monkeypatch):
    phase = Phase09SoilGrid()
    monkeypatch.setattr(phase, "_team_qaqc_workbook", lambda ctx: ({}, {"D1"}))
    grid = pd.DataFrame(
        {"sample_id": ["D1"], "qa_qc": ["Field duplicate"], "control_kind": ["field_duplicate"]}
    )
    ctx: Any = SimpleNamespace()
    row = phase._qc_key(ctx, grid, None).iloc[0]
    assert row["kind"] == "field_duplicate" and row["typing_source"] == "journal"
    assert pd.isna(row["code_conflict"])
    assert not phase._notes


def test_missing_team_workbook_is_scoped_to_the_configured_source(tmp_path):
    phase = Phase09SoilGrid()
    ctx: Any = SimpleNamespace(config=SimpleNamespace(phase09_lab_root=tmp_path))
    assert phase._team_qaqc_workbook(ctx) is None
    note = " ".join(phase._notes)
    assert "configured" in note and str(tmp_path) in note
    assert "workbook held" not in note


def _document_text(path):
    with ZipFile(path) as archive:
        root = ElementTree.fromstring(archive.read("word/document.xml"))
    return " ".join(
        element.text or ""
        for element in root.iter("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t")
    )


@pytest.mark.parametrize(
    "criterion",
    [
        "±30% bias (campaign convention; certificate states no 2SD)",
        "certified upper bound 1 ppm (blank contamination)",
        "no certified value for this element on this standard",
    ],
)
def test_crm_report_uses_the_supplied_criterion(tmp_path, criterion):
    path = soil_reporting.write_qaqc_report(
        tmp_path / "report.docx",
        subtitle="Literal criterion",
        crm=pd.DataFrame([{"verdict": "NOT_CERTIFIED", "criterion": criterion}]),
        duplicates=None,
        lab_repeats=None,
        blank_note="not assessed",
        gold_note="not assessed",
        untyped_inserts=(),
        notes=(),
    )
    text = _document_text(path)
    assert criterion in text
    assert "inside 3SD warns" not in text


def test_crm_report_marks_missing_criterion_metadata(tmp_path):
    path = soil_reporting.write_qaqc_report(
        tmp_path / "report.docx",
        subtitle="Legacy result",
        crm=pd.DataFrame([{"verdict": "PASS"}]),
        duplicates=None,
        lab_repeats=None,
        blank_note="not assessed",
        gold_note="not assessed",
        untyped_inserts=(),
        notes=(),
    )
    text = _document_text(path).lower()
    assert "criterion" in text and "not supplied" in text
    assert "inside 3sd" not in text


def test_crm_report_preserves_mixed_certification_and_missing_criteria(tmp_path):
    criteria = [
        "certificate 2SD window; 2-3SD warning, beyond 3SD failure",
        "±30% bias (campaign convention; certificate states no 2SD)",
        None,
    ]
    path = soil_reporting.write_qaqc_report(
        tmp_path / "mixed.docx",
        subtitle="Mixed assessment rules",
        crm=pd.DataFrame({"verdict": ["PASS", "FAIL", "NOT_CERTIFIED"], "criterion": criteria}),
        duplicates=None,
        lab_repeats=None,
        blank_note="not assessed",
        gold_note="not assessed",
        untyped_inserts=(),
        notes=(),
    )
    text = _document_text(path)
    assert all(criterion in text for criterion in criteria if criterion is not None)
    assert "not supplied" in text
