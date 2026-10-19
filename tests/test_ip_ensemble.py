import json

import numpy as np
import pytest

from mining_pipeline.core.ip.ensemble import summarize


def test_ensemble_range_requires_every_member_and_preserves_units():
    models = [
        {
            "chargeability_mv_v": np.array([i, 2 * i]),
            "resistivity_ohm_m": np.array([100 + i, 200 + i]),
        }
        for i in range(9)
    ]
    records = [{"accepted": True} for _ in models]
    fields, metadata = summarize(models, records)
    np.testing.assert_array_equal(fields["chargeability_mv_v_ensemble_min"], [0, 0])
    np.testing.assert_array_equal(fields["resistivity_ohm_m_ensemble_max"], [108, 208])
    assert metadata["complete"]
    np.testing.assert_array_equal(fields["chargeability_mv_v_member_04"], [3, 6])
    records[3]["accepted"] = False
    fields, metadata = summarize(models, records)
    assert not [key for key in fields if "_ensemble_" in key]
    assert "chargeability_mv_v_member_04" not in fields
    assert len([key for key in fields if key.startswith("resistivity_ohm_m_member_")]) == 8
    assert records[3]["member_field_suffix"] is None
    assert not metadata["complete"]
    assert metadata["accepted_members"] == 8


def test_parallel_ensemble_members_reproduce_the_serial_members(tmp_path):
    import pandas as pd

    from mining_pipeline.core.ip.contracts import InversionSettings
    from mining_pipeline.core.ip.inversion_2d import invert_line

    rows = [
        {
            "x_a": a,
            "x_b": 1e9,
            "x_m": a + separation,
            "x_n": 1e9,
            "remote_b": True,
            "remote_n": True,
            "z_a": 0.0,
            "z_b": 0.0,
            "z_m": 0.0,
            "z_n": 0.0,
            "r_ohm": 100 / (2 * np.pi * separation),
            "m_mv_v": 20.0,
            "q": 0.0,
            "vp_mv": 1000.0,
            "iab_ma": 1000.0,
        }
        for a in (0.0, 50.0, 100.0, 150.0)
        for separation in (50.0, 100.0, 150.0)
    ]
    frame = pd.DataFrame(rows)
    frame["reading"] = np.arange(1, len(frame) + 1)
    topography = np.column_stack((np.arange(0.0, 301.0, 50.0), np.zeros(7)))
    cells = {}
    for workers in (1, 3):
        settings = InversionSettings(
            cell_fraction=0.25,
            min_depth_m=100,
            padding_m=400,
            doi=False,
            sensitivity_ensemble=True,
            linear_solver="scipy",
            ensemble_workers=workers,
        )
        result = invert_line(
            frame,
            topography,
            line_id="SYN",
            settings=settings,
            checkpoint_dir=tmp_path / f"workers_{workers}",
        )
        cells[workers] = result.cells

    # Two models and, because each member's Jacobian follows the conductivity it recovered, a
    # DC and an IP sensitivity DOI per member.
    members = [column for column in cells[1] if "_member_" in column]
    assert len(members) == 4 * 9
    assert {column.rsplit("_member_", 1)[0] for column in members} == {
        "chargeability_mv_v",
        "resistivity_ohm_m",
        "sensitivity_doi_ip_index",
        "sensitivity_doi_dc_index",
    }
    for column in members:
        assert np.allclose(cells[1][column], cells[3][column], rtol=1e-10, equal_nan=True)


@pytest.mark.parametrize("failed_scenario", [False, True])
def test_ensemble_can_recover_a_homogeneous_halfspace(tmp_path, failed_scenario):
    import geopandas as gpd
    import pandas as pd
    from pypdf import PdfReader
    from shapely.geometry import LineString

    from mining_pipeline.core.ip.contracts import InversionSettings, IpInversionSupport
    from mining_pipeline.core.ip.inversion_2d import invert_line
    from mining_pipeline.core.ip.survey import IpLineSupport
    from mining_pipeline.products.ip import write_delivery
    from mining_pipeline.products.scientific_report import write_run_report

    # The pole-pole half-space response is analytical and independent of the solver.
    rows = []
    for a in (0.0, 50.0, 100.0, 150.0):
        for separation in (50.0, 100.0, 150.0):
            rows.append(
                {
                    "x_a": a,
                    "x_b": 1e9,
                    "x_m": a + separation,
                    "x_n": 1e9,
                    "remote_b": True,
                    "remote_n": True,
                    "z_a": 0.0,
                    "z_b": 0.0,
                    "z_m": 0.0,
                    "z_n": 0.0,
                    "r_ohm": 100 / (2 * np.pi * separation),
                    "m_mv_v": 20.0,
                    "q": 0.0,
                    "vp_mv": 1000.0,
                    "iab_ma": 1000.0,
                }
            )
    frame = pd.DataFrame(rows)
    frame["reading"] = np.arange(1, len(frame) + 1)
    settings = InversionSettings(
        cell_fraction=0.125,
        min_depth_m=100,
        padding_m=400,
        doi=False,
        sensitivity_ensemble=True,
        max_iterations=40,
        linear_solver="auto",
    )
    result = invert_line(
        frame,
        np.column_stack((np.arange(0.0, 301.0, 50.0), np.zeros(7))),
        line_id="SYN",
        settings=settings,
        checkpoint_dir=tmp_path,
    )
    metadata = result.metadata["sensitivity_ensemble"]
    assert metadata["total_members"] == 9
    assert metadata["complete"], metadata["members"]
    assert result.cells.chargeability_mv_v.median() == pytest.approx(20.0, rel=0.2)
    assert result.cells.resistivity_ohm_m.median() == pytest.approx(100.0, rel=0.2)
    if failed_scenario:
        metadata["members"][0]["accepted"] = False
        metadata["members"][0]["dc_fit"]["status"] = "MISFIT_ABOVE_TARGET"
        metadata["accepted_members"] = 8
        metadata["complete"] = False
        result.cells.drop(columns=[c for c in result.cells if "_ensemble_" in c], inplace=True)
    support = IpLineSupport(
        gpd.GeoDataFrame(
            {"line_id": ["SYN"]},
            geometry=[LineString([(600000, 5000000), (600300, 5000000)])],
            crs="EPSG:32649",
        ),  # ty: ignore[no-matching-overload]
        gpd.GeoDataFrame(),
        gpd.GeoDataFrame(),
    )
    outputs = write_delivery(
        tmp_path,
        prefix="Synthetic",
        project_name="Analytical halfspace",
        epsg=32649,
        support=support,
        sections=IpInversionSupport((result,)),
    )
    assert all(path.is_file() for path in outputs)
    assert not any(path.suffix.lower() in {".pdf", ".docx"} for path in outputs)
    facts = next(path for path in outputs if path.name.endswith("_IP_Interpretation_Facts.json"))
    figures = next(path for path in outputs if path.name.endswith("_Scientific_Figures.json"))
    report = write_run_report(
        tmp_path / "report.pdf",
        project_name="Analytical halfspace",
        run_id="halfspace",
        epsg=32649,
        phases=[],
        artifacts=[
            {"path": figures.relative_to(tmp_path).as_posix(), "role": "scientific_figures"}
        ],
        facts=[json.loads(facts.read_text(encoding="utf-8"))],
    )
    text = " ".join(" ".join(page.extract_text() for page in PdfReader(report).pages).split())
    assert (
        "sensitivity scenarios 8/9 accepted" in text
        if failed_scenario
        else "sensitivity scenarios 9/9 accepted" in text
    )
    assert "not posterior uncertainty or probabilities" in text
    assert ("complete fit-qualified model range is unavailable" in text) == failed_scenario
    assert "IP inversion QC: line SYN" in text
    assert "IP inversion models: line SYN" in text
    diagnostics = next(path for path in outputs if path.name.endswith("_Sensitivity_Scenarios.csv"))
    table = pd.read_csv(diagnostics)
    assert len(table) == 9
    assert table["accepted"].sum() == (8 if failed_scenario else 9)
    assert set(table["scope"]) == {"SYN"}
