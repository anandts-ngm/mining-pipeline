"""Decision eligibility does not imply a numerical inversion failure."""

from __future__ import annotations

from copy import deepcopy

import pytest
from pypdf import PdfReader

from mining_pipeline.products.scientific_report import write_run_report


@pytest.mark.parametrize("campaign_status", ["PROVISIONAL_NON_SCORING", "DATA_GAP"])
@pytest.mark.parametrize("representation", ["body", "zone"])
def test_public_report_preserves_successful_fit_and_depth_support_when_non_scoring(
    tmp_path, campaign_status, representation
):
    decision_basis = (
        "Fit target reached; depth of investigation computed. "
        f"Campaign {campaign_status}: acquisition support excludes decision use."
    )
    row = {
        "target_id": "B02-SCALAR-01" if representation == "body" else "L1-IP01",
        "source": "Measured-fit inversion",
        "decision_use": "diagnostic_only",
        "fit_status": "FIT_TARGET_REACHED",
        "doi_state": "computed",
        "decision_basis": decision_basis,
        "campaign_status": campaign_status,
        "line_id": "L1",
        "quantity": "susceptibility" if representation == "body" else "chargeability_mv_v",
        "unit": "SI" if representation == "body" else "mV/V",
    }
    processing = {
        "status": "loaded",
        "lines": [
            {
                **row,
                "processing_status": "loaded",
                "finite_model_cells": 4,
                "supported_model_cells": 4,
                "positive_zone_count": 1,
            }
        ],
        "body_coverage": [],
    }
    original = deepcopy((row, processing))
    report = write_run_report(
        tmp_path / "successful-fit-diagnostic.pdf",
        project_name="Measured numerical support",
        run_id="qualification",
        epsg=32649,
        phases=[],
        artifacts=[],
        facts=[
            {
                "bodies": [row] if representation == "body" else [],
                "zones": [row] if representation == "zone" else [],
                "ip_processing": processing if representation == "zone" else None,
            }
        ],
    )
    text = " ".join(" ".join(page.extract_text().split()) for page in PdfReader(report).pages)

    assert row["target_id"] in text
    assert decision_basis in text
    assert "Diagnostic only" in text
    assert "not a drill target" in text
    assert "missed its fit target" not in text
    assert "lost its requested depth of investigation" not in text
    assert "records no fit result" not in text
    assert (row, processing) == original
