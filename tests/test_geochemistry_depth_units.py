from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.geochemistry.orientation_geochem import read_soil_journal
from mining_pipeline.phases.phase08_orientation_geochem import Phase08OrientationGeochem


@pytest.mark.parametrize("depth", [0.15, 15.0])
def test_phase08_preserves_source_depth_units_without_guessing_numeric_scale(tmp_path, depth):
    journal = tmp_path / "soil.xlsx"
    with pd.ExcelWriter(journal) as workbook:
        pd.DataFrame(
            {
                "Master Sample ID": ["BK26-001S", "BK26-002S"],
                "QA_QC": ["Primary", "Primary"],
                "Depth from cm": [depth, depth],
                "Depth to cm": [2 * depth, 2 * depth],
                "Soil horizon": ["B", "B"],
                "Grid/Line": ["L1", "L1"],
            }
        ).to_excel(workbook, sheet_name="05_Soil_Хөрс", index=False)
        pd.DataFrame(columns=["Master Sample ID"]).to_excel(
            workbook, sheet_name="03_heavy_mineral", index=False
        )
    source_hash = sha256_file(journal)
    root = tmp_path / "outputs"
    context: Any = SimpleNamespace(
        dry_run=False,
        run_id="depth-declarations",
        phase_dir=lambda _: root,
        config=SimpleNamespace(
            phase08_journal_root=journal,
            phase08_pxrf_root=None,
            phase08_geochem_root=None,
            register_prefix="Observed",
            data_prefix="Observed",
            target_epsg=32649,
            project=SimpleNamespace(project_code="EX", name="Observed", license_code="Test"),
        ),
    )
    result = Phase08OrientationGeochem().run(context)
    assert result.status == "ok"
    path = root / "02_Depth_Horizon_Mesh" / "Observed_Depth_Horizon_Mesh_Tests.xlsx"
    records = pd.read_excel(path, sheet_name="sample_depth_records")
    assert records.depth_from.tolist() == [depth, depth]
    assert records.depth_to.tolist() == [2 * depth, 2 * depth]
    assert records.source_depth_from_header.tolist() == ["Depth from cm"] * 2
    assert records.source_depth_to_header.tolist() == ["Depth to cm"] * 2
    assert records.source_depth_from_unit.tolist() == ["cm"] * 2
    assert records.source_depth_to_unit.tolist() == ["cm"] * 2
    assert records.depth_unit_status.tolist() == ["source_declared_unvalidated"] * 2
    assert records.source_sha256.tolist() == [source_hash] * 2
    assert records.source_record.tolist() == [2, 3]
    policy = pd.read_excel(path, sheet_name="response_policy").iloc[0]
    assert "unvalidated" in policy.depth_unit_qualification
    assert "unconverted" in policy.depth_unit_qualification
    assert "field confirmation" in policy.depth_unit_qualification
    assert sha256_file(journal) == source_hash


def test_soil_csv_without_depth_declaration_preserves_unknown_units(tmp_path):
    path = tmp_path / "soil.csv"
    pd.DataFrame(
        {
            "sample_id": ["BK26-001S"],
            "easting": [600000.0],
            "northing": [5400000.0],
            "sample_type": ["soil"],
        }
    ).to_csv(path, index=False)
    journal = read_soil_journal(path)
    assert journal.depth_from.isna().all() and journal.depth_to.isna().all()
    assert journal.source_depth_from_header.isna().all()
    assert journal.source_depth_to_header.isna().all()
    assert journal.source_depth_from_unit.isna().all()
    assert journal.source_depth_to_unit.isna().all()
    assert journal.depth_unit_status.tolist() == ["unavailable"]
