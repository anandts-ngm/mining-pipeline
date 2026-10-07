"""Phase 09 preserves unknown executed geometry separately from a proposed grid design."""

from __future__ import annotations

import hashlib
from types import SimpleNamespace
from typing import Any

import geopandas as gpd
import pandas as pd
import pytest
from shapely.geometry import Point, box

from mining_pipeline.core.geochemistry import soil_grid
from mining_pipeline.phases.phase09_soil_grid import Phase09SoilGrid


def _corridors(sample_count=2):
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "corridor_id": ["COR-01"],
            "element_suite": ["Cu, Mo"],
            "max_class": ["strong"],
            "sample_count": [sample_count],
            "open_north": [False],
            "open_south": [False],
            "open_east": [True],
            "open_west": [False],
            "length_m": [100.0],
            "orientation_deg": [90.0],
        },
        geometry=[box(450000, 5100000, 450100, 5100010)],
        crs="EPSG:32649",
    )


@pytest.mark.parametrize("observed", [None, "unknown", "unclassifiable"])
def test_unknown_observed_grid_is_not_reported_as_an_executed_recon_design(observed):
    row = soil_grid.infill_recommendations(_corridors(), current_grid_type=observed).iloc[0]
    assert row.current_grid == observed
    assert row.observed_grid_state == "unknown"
    assert row.design_start_grid == "recon"
    assert bool(row.design_start_assumed)
    assert "assumption" in row.design_start_basis
    assert "provisional" in row.recommendation
    assert "unknown" in row.reason


@pytest.mark.parametrize(
    ("observed", "recommendation"),
    [
        ("recon", "infill at target (100 x 25 m)"),
        ("target", "infill at infill (50 x 25 m)"),
        ("infill", "infill at vein_detail (25 x 10 m)"),
        ("vein_detail", "infill at vein_detail (25 x 10 m)"),
    ],
)
def test_known_observed_design_keeps_the_existing_refinement_policy(observed, recommendation):
    row = soil_grid.infill_recommendations(_corridors(), current_grid_type=observed).iloc[0]
    assert row.current_grid == observed
    assert row.recommendation == recommendation
    assert row.reason == "anomaly open at coverage edge"


@pytest.mark.parametrize("observed", [None, "recon", "target", "infill"])
def test_closed_corridor_review_does_not_claim_unobserved_grid_spacing_is_resolved(observed):
    corridors = _corridors(sample_count=6)
    corridors["open_east"] = False
    row = soil_grid.infill_recommendations(corridors, current_grid_type=observed).iloc[0]
    assert row.recommendation == "geological review before densifying"
    assert row.current_grid == observed
    if observed is None:
        assert "unknown" in row.reason
        assert "resolved at this spacing" not in row.reason
    else:
        assert row.reason == "closed, multi-station corridor: geometry is resolved at this spacing"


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
@pytest.mark.parametrize("product", ["xlsx", "gpkg"])
def test_phase09_next_action_workbook_and_geopackage_keep_unknown_grid(case, product, tmp_path):
    points = _stations(case)
    phase = Phase09SoilGrid()
    phase._grid = soil_grid.executed_grid(points)
    assert phase._grid.grid_type is None
    phase._corridors = _corridors(sample_count=len(points))
    original_geometry = phase._corridors.geometry.copy()
    context: Any = SimpleNamespace(
        run_id="unknown-grid-products",
        config=SimpleNamespace(
            target_epsg=32649,
            register_prefix="Observed",
            data_prefix="Observed",
            project=SimpleNamespace(project_code="EX", name="Observed", license_code="TEST"),
        ),
        data_name=lambda name, **kwargs: f"Observed_{name}.{kwargs['ext']}",
    )
    outputs = phase._write_next_actions(context, tmp_path)
    table = pd.read_excel(
        next(path for path in outputs if path.suffix == ".xlsx"),
        sheet_name="infill_recommendations",
    )
    if product == "xlsx":
        assert table.current_grid.isna().all()
    package = next(path for path in outputs if path.suffix == ".gpkg")
    delivered = gpd.read_file(package, layer="infill_recommendation")
    assert "current_grid" in delivered.columns
    assert delivered.current_grid.isna().all()
    assert delivered.observed_grid_state.tolist() == ["unknown"]
    assert delivered.design_start_grid.tolist() == ["recon"]
    assert delivered.design_start_assumed.astype(bool).all()
    for field in ("design_start_basis", "recommendation", "reason"):
        assert delivered[field].tolist() == table[field].tolist()
    assert delivered.crs.to_epsg() == 32649
    assert delivered.geometry.equals(original_geometry)


@pytest.mark.parametrize("case", ["single", "sparse", "balanced"])
def test_public_soil_only_phase09_keeps_unknown_grid_and_empty_analytical_actions(case, tmp_path):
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
    decisions = pd.read_excel(
        root / "08_Next_Actions" / "Observed_Next_Action_Decisions.xlsx",
        sheet_name="infill_recommendations",
    )
    assert decisions.empty
    assert "current_grid" in decisions.columns
    assert not list((root / "08_Next_Actions").glob("*.gpkg"))
    assert hashlib.sha256(source.read_bytes()).hexdigest() == source_hash
