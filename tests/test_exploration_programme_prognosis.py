"""Delivered reports retain separate intervals and support of every model along a hole."""

import pandas as pd
from PIL import Image
from pypdf import PdfReader

from mining_pipeline.products.scientific_report import write_run_report


def test_rendered_report_keeps_secondary_intervals_and_their_qualification(tmp_path):
    Image.new("RGB", (400, 200), "white").save(tmp_path / "profile.png")
    holes = pd.DataFrame(
        [
            {
                "drill_hole_id": "H1",
                "stage": "INITIAL",
                "easting": 500000,
                "northing": 5400000,
                "rl_m": 900,
                "planned_depth_m": 100,
                "vertical_drop_m": 86.6,
                "azimuth_deg": 90,
                "azimuth_true_deg": 90,
                "dip_deg": -60,
                "rig": "test",
                "core_size": "HQ",
                "source_model": "IP",
                "target_intercept_from_m": 0,
                "target_intercept_to_m": 10,
                "expected_test": "Model test",
                "inclination_basis": "design assumption",
                "surface_anomaly_elements": "Cu",
                "nearby_historical_holes": "",
                "perturbation_hits": 1,
                "perturbation_cases": 1,
            }
        ]
    )
    pd.DataFrame(
        [
            {
                "source_model": model,
                "from_m": a,
                "to_m": b,
                "quantity": "chargeability_mv_v",
                "minimum": 20,
                "median": 20,
                "maximum": 20,
                "drill_hole_id": "H1",
                "decision_use": "diagnostic_only",
                "source_model_qualification": '{"decision_basis": "Independent electrode registration unresolved"}',
                "boundary_sampling_half_step_m": 2.5,
                "vertical_datum": "unknown",
            }
            for model, a, b in (("IP", 0, 10), ("IP", 30, 40), ("SECONDARY", 60, 70))
        ]
    ).to_csv(tmp_path / "Model_Prognosis.csv", index=False)
    report = write_run_report(
        tmp_path / "report.pdf",
        project_name="Independent interval fixture",
        run_id="prognosis",
        epsg=32649,
        phases=[],
        artifacts=[],
        facts=[
            {
                "title": "Qualified model prognosis",
                "source_path": "Model_Prognosis.csv",
                "interval_reference": "Measured downhole metres",
                "collars": holes.to_dict("records"),
                "prognosis": pd.read_csv(tmp_path / "Model_Prognosis.csv").to_dict("records"),
            }
        ],
    )
    text = " ".join(" ".join(page.extract_text() for page in PdfReader(report).pages).split())
    for expected in (
        "prognosis[1].from_m 0",
        "prognosis[1].to_m 10",
        "prognosis[2].from_m 30",
        "prognosis[2].to_m 40",
        "prognosis[3].source_model SECONDARY",
        "prognosis[3].from_m 60",
        "prognosis[3].to_m 70",
    ):
        assert expected in text
    assert "diagnostic_only" in text and "Independent electrode registration unresolved" in text
    assert "vertical_datum unknown" in text
    assert "Measured downhole metres" in text
    assert "boundary_sampling_half_step_m 2.5" in text
    assert "Modelled primary interval:" not in text
