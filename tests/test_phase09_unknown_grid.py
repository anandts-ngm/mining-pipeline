"""Phase 09 keeps an unclassifiable executed grid unknown and proposes no follow-up work."""

from __future__ import annotations

import hashlib
from types import SimpleNamespace
from typing import Any

import geopandas as gpd
import pandas as pd
import pytest
from shapely.geometry import Point

from mining_pipeline.core.geochemistry import soil_grid
from mining_pipeline.phases.phase09_soil_grid import Phase09SoilGrid


def _stations(case):
    if case == "single":
        xy, lines = [(0, 0)], ["L1"]
    elif case == "sparse":
        xy, lines = [(0, 0), (0, 25), (0, 50)], ["L1"] * 3
    else:
        xy, lines = [(0, 0), (0, 25), (100, 0), (125, 0)], ["N", "N", "E", "E"]
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"line_id": lines},
        geometry=[Point(450000 + x, 5100000 + y) for x, y in xy],
        crs="EPSG:32649",
    )


@pytest.mark.parametrize("case", ["single", "sparse", "balanced"])
def test_public_soil_only_phase09_keeps_unknown_grid_without_follow_up_products(case, tmp_path):
    from pypdf import PdfReader

    from mining_pipeline.products.scientific_report import write_run_report

    stations = _stations(case)
    source = tmp_path / "journal.xlsx"
    pd.DataFrame(
        {
            "Master Sample ID": [f"BK26-{index + 1:03d}S" for index in range(len(stations))],
            "QA_QC": ["Primary"] * len(stations),
            "Grid/Line": stations.line_id,
            "Easting": stations.geometry.x,
            "Northing": stations.geometry.y,
        }
    ).to_excel(source, sheet_name="05_Soil_Хөрс", index=False)
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    root = tmp_path / "products"
    context: Any = SimpleNamespace(
        dry_run=False,
        run_id="unknown-grid-public",
        phase_dir=lambda _: root,
        optional_phase_dir=lambda _: None,
        config=SimpleNamespace(
            phase09_journal_root=source,
            phase09_lab_root=None,
            phase09_geochem_root=None,
            phase09_soil_grid=SimpleNamespace(series_pattern=soil_grid.DEFAULT_GRID_SERIES_PATTERN),
            target_epsg=32649,
            register_prefix="Observed",
            data_prefix="Observed",
            project=SimpleNamespace(project_code="EX", name="Observed", license_code="TEST"),
        ),
        data_name=lambda name, **kwargs: f"Observed_{name}.{kwargs['ext']}",
    )
    phase = Phase09SoilGrid()
    result = phase.run(context)
    assert result.status == "ok"
    assert phase._grid is not None and phase._grid.grid_type is None
    assert phase._grid.station_count == len(stations)
    assert not (root / "08_Next_Actions").exists()
    for path in root.rglob("*.gpkg"):
        assert not {"trench_candidate", "infill_recommendation"} & set(gpd.list_layers(path).name)
    assert hashlib.sha256(source.read_bytes()).hexdigest() == source_hash
    report_path = write_run_report(
        tmp_path / "report.pdf",
        project_name="Executed grid",
        run_id=context.run_id,
        epsg=32649,
        phases=[],
        artifacts=[],
        facts=[result.facts],
    )
    text = " ".join(" ".join(page.extract_text() for page in PdfReader(report_path).pages).split())
    assert f"executed_grid.station_count {len(stations)}" in text
    assert "executed_grid.grid_type unrecorded" in text
    if case == "sparse":
        assert "executed_grid.median_station_spacing_m 25" in text
    assert "Grid geometry is reconstructed from executed stations" in text
