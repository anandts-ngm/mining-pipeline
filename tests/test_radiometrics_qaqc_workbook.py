"""The gamma-ray QA/QC workbook: one sheet per subject, checks coloured, long texts kept whole."""

import geopandas as gpd
import openpyxl
import pandas as pd
from shapely.geometry import LineString

from mining_pipeline.products import radiometrics, workbooks


def _tables(**changes):
    levelling = {
        "lag_test": {"blocks": {"RAD-B01": {"pairs": 4, "lag_s": -0.3}}},
        "quantities": {
            "eth": {
                "applied": True,
                "omega": 0.02,
                "offsets": {"F1": 0.01, "F2": -0.01},
                "offset_standard_errors": {"F1": 0.005, "F2": 0.006},
                "offset_covariance": {"F1": {"F1": 1.0}},
                "blocks": [{"block_id": "RAD-B01", "verdict": "rejected", "crossovers": 9}],
            }
        },
    }
    grids = {
        "blocks": {
            "RAD-B01": {
                "gridded": True,
                "quantities": {
                    "k_pct": {"gridded": True, "validation": {"rms_standardised_error": 0.97}}
                },
            },
            "RAD-B02": {"gridded": False, "reason": "1 production lines, fewer than 3"},
        },
        "block_agreement": [
            {
                "blocks": ["RAD-B01", "RAD-B02"],
                "pairs": 40,
                "lines": 4,
                "quantities": {"k_pct": {"median_ratio": 1.2, "interval_95": [1.1, 1.3]}},
            }
        ],
    }
    arguments = {
        "ingest": {"recordings": 2, "settings": {"grid_cell_m": 20.0}, "sheets": ["a.png"]},
        "inventory": pd.DataFrame({"path": ["a.json"], "status": ["normalized"]}),
        "operator": {
            "acceptance": {"min_r2": 0.98},
            "segments": {"S01": {"status": "reproduced", "metrics": {"r2": 0.99}}},
        },
        "corrections": {
            "ledger": [{"step": "live time", "state": "applied", "parameters": {"a": 1}}],
            "height_response": {"k40": {"mu_per_m": 0.01}},
            "records": {"failed_checks": {"speed": 10}},
        },
        "lines": gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"line_id": ["L1"]}, geometry=[LineString([(0, 0), (1, 1)])], crs=32646
        ),
        "crossovers": pd.DataFrame({"line_id": ["L1"], "residual": [0.1]}),
        "levelling": levelling,
        "grids": grids,
    }
    arguments.update(changes)
    return radiometrics.qaqc_tables(**arguments)


def test_the_workbook_has_a_sheet_per_subject_and_judges_its_checks(tmp_path):
    tables = _tables()

    path = radiometrics.write_qaqc_workbook(tmp_path, "T", tables)

    book = openpyxl.load_workbook(path)
    assert path.name == "T_Phase11_Radiometric_QAQC_v01.xlsx"
    assert set(tables) <= set(book.sheetnames)
    checks = {row[0]: row[1] for row in book["checks"].iter_rows(min_row=2, values_only=True)}
    assert checks["onboard analysis reproduced, segment S01"] is True
    assert checks["levelling misfit within tolerance, eth RAD-B01"] is False
    assert checks["grid sigma holds when lines are left out, RAD-B01 k_pct"] is True
    assert checks["blocks share a level on shared ground, RAD-B01/RAD-B02 k_pct"] is False
    offsets = list(book["flight_offsets"].iter_rows(min_row=2, values_only=True))
    assert ("eth", "F2", -0.01, 0.006, True) in offsets
    assert book["open_checks"].max_row == len(radiometrics.OPEN_CHECKS) + 1


def test_a_text_too_long_for_a_cell_is_kept_whole(tmp_path):
    long = "x" * (workbooks.EXCEL_CELL_CHARACTERS + 10)
    tables = _tables(inventory=pd.DataFrame({"path": [long], "status": ["normalized"]}))

    path = radiometrics.write_qaqc_workbook(tmp_path, "T", tables)

    book = openpyxl.load_workbook(path)
    parts = [
        row[-1] for row in book[workbooks.LONG_TEXT_SHEET].iter_rows(min_row=2, values_only=True)
    ]
    assert "".join(parts) == long
