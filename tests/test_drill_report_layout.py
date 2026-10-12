"""Recorded conceptual scoring policies remain distinct from model support."""

import pytest

from mining_pipeline.products.scientific_report import pxrf_scoring_description


@pytest.mark.parametrize("marker", ["planning_mode", "policy_purpose"])
def test_conceptual_priority_does_not_infer_pxrf_exclusion_from_absent_integrated_model(marker):
    metadata = {"integrated_evidence": False}
    if marker == "planning_mode":
        metadata["planning_mode"] = "conceptual_surface"
    else:
        metadata["scoring_policy"] = {"purpose": "conceptual_surface"}
    description = pxrf_scoring_description(metadata)
    assert "pXRF" in description
    assert "distinct anomalous XY stations" in description
    assert "element coverage and anomaly strength" in description
    assert "HOLD" in description
    assert "does not enter the score" not in description
    assert "saturating" not in description
    assert "up to 10" not in description and "up to 20" not in description
