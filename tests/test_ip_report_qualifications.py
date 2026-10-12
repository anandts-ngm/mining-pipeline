"""Saved terrain declarations and qualifications survive the public IP report."""

from __future__ import annotations

import json

import geopandas as gpd
import pandas as pd
import pytest
from pypdf import PdfReader
from shapely.geometry import LineString

from mining_pipeline.core.ip.contracts import IpInversionSupport, LineInversion
from mining_pipeline.core.ip.survey import IpLineSupport
from mining_pipeline.products.ip import write_delivery
from mining_pipeline.products.scientific_report import write_run_report


@pytest.mark.parametrize(
    "terrain_source",
    ["surveyed station elevations, interpolated; extrapolation uses nearest station", None],
)
def test_public_ip_report_retains_recorded_terrain_and_qualification(tmp_path, terrain_source):
    cells = pd.DataFrame(
        {
            "along_m": [0.0, 0.0, 100.0, 100.0],
            "elevation_m": [95.0, 75.0, 95.0, 75.0],
            "depth_m": [5.0, 25.0, 5.0, 25.0],
            "cell_m": [10.0] * 4,
            "resistivity_ohm_m": [100.0, 200.0, 100.0, 200.0],
            "chargeability_mv_v": [1.0, 10.0, 1.0, 10.0],
        }
    )
    readings = pd.DataFrame(
        {
            "pseudo_x_m": [25.0, 75.0],
            "pseudo_depth_m": [10.0, 10.0],
            "rho_a_ohm_m": [100.0, 200.0],
            "rho_a_predicted_ohm_m": [100.0, 200.0],
            "dc_normalised_residual": [0.0, 0.0],
            "m_mv_v": [1.0, 10.0],
            "m_predicted_mv_v": [1.0, 10.0],
            "ip_normalised_residual": [0.0, 0.0],
        }
    )
    fit = {
        "status": "FIT_TARGET_REACHED",
        "normalised_rms": 1.0,
        "objective_normalised_rms": 1.0,
        "iterations": 2,
    }
    metadata = {
        "dc": fit,
        "ip": fit,
        "terrain_source": terrain_source,
        "interpretation_limits": ["Recorded qualification: station-height uncertainty is unknown."],
    }
    line = LineInversion("L1", "pole-pole", readings, cells, pd.DataFrame(), metadata)
    support = IpLineSupport(
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"line_id": ["L1"]},
            geometry=[LineString([(600_000, 5_000_000), (600_100, 5_000_000)])],
            crs=32649,
        ),
        gpd.GeoDataFrame(),
        gpd.GeoDataFrame(),
    )
    facts = write_delivery(
        tmp_path,
        prefix="Test",
        project_name="Recorded terrain fixture",
        epsg=32649,
        support=support,
        sections=IpInversionSupport((line,)),
    )[0]
    report = write_run_report(
        tmp_path / "report.pdf",
        project_name="Recorded terrain fixture",
        run_id="ip-qualification",
        epsg=32649,
        phases=[],
        artifacts=[],
        facts=[json.loads(facts.read_text(encoding="utf8"))],
    )
    text = " ".join(" ".join(page.extract_text() for page in PdfReader(report).pages).split())
    assert f"L1: model terrain basis: {terrain_source or 'unrecorded'}." in text
    assert "Recorded qualification: station-height uncertainty is unknown." in text
    assert "Elevation datum: unknown." in text
    assert "IP DOI is conditional on conductivity" in text
