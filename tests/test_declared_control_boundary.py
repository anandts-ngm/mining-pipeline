"""Declared control roles, material identities and report criteria cross boundaries intact."""

import pandas as pd
import pytest

from mining_pipeline.core.geochemistry import (
    pxrf,
)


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
    assert pxrf.classify_reading(label) is pxrf.ControlKind.UNKNOWN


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
