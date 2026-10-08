"""Missing contractor tables cannot change the numeric scientific support schema."""

from __future__ import annotations

import sqlite3

import numpy as np
import pandas as pd
import pytest
from pandas.api.types import is_numeric_dtype

from mining_pipeline.core.ip.survey import (
    build_ip_line_support,
    discover_ip_lines,
    load_ip_support,
    read_readings,
)
from tests.test_ip_survey import _write_line

QUANTITIES = (
    "x_m",
    "plot_elevation_m",
    "resistivity_ohm_m",
    "conductivity_s_m",
    "chargeability_mv_v",
    "block_depth_m",
)


@pytest.mark.parametrize("missing_first", [True, False])
def test_public_mixed_support_keeps_numeric_sql_schema_and_original_values(tmp_path, missing_first):
    source = tmp_path / "source"
    missing_id, model_id = ("ZN-L1", "ZN-L2") if missing_first else ("ZN-L2", "ZN-L1")
    missing = _write_line(source / missing_id, missing_id, with_image=False)
    (missing / f"{missing_id}_data.xlsx").unlink()
    model = _write_line(source / model_id, model_id, with_image=False)
    pd.DataFrame(
        {
            "X": [-50, 25, 100],
            "Y": [975, 975.25, 980],
            "Resistivity": [100, np.nan, 0],
            "Conductivity": [0.01, np.nan, 0],
            "I.P.": [0, 1.5, np.nan],
        }
    ).to_excel(model / f"{model_id}_data.xlsx", index=False)
    support = build_ip_line_support(
        source, tmp_path / "out", data_prefix="Numeric", target_epsg=32649, station_source_crs=32649
    )
    assert support is not None and support.line_count == 2 and support.block_count == 3
    assert support.geopackage is not None
    with sqlite3.connect(f"file:{support.geopackage.as_posix()}?mode=ro", uri=True) as connection:
        schema = {
            row[1]: row[2]
            for row in connection.execute("PRAGMA table_info(ip_delivered_model_block)")
        }
        assert all(schema[name] in {"REAL", "INTEGER"} for name in QUANTITIES)
        values = connection.execute(
            "SELECT x_m,plot_elevation_m,resistivity_ohm_m,conductivity_s_m,chargeability_mv_v,block_depth_m "
            "FROM ip_delivered_model_block ORDER BY fid"
        ).fetchall()
    assert all(is_numeric_dtype(support.readings[name]) for name in QUANTITIES)
    assert values == [
        (-50, 975, 100, 0.01, 0, 27),
        (25, 975.25, None, None, 1.5, 29.75),
        (100, 980, 0, 0, None, 28),
    ]
    loaded = load_ip_support(tmp_path / "out", "Numeric")
    assert loaded is not None and loaded.readings.crs.to_epsg() == 32649
    assert loaded.line_count == 2 and set(loaded.readings["line_id"]) == {model_id}
    assert all(is_numeric_dtype(loaded.readings[name]) for name in QUANTITIES)
    for frame in (support.readings, loaded.readings):
        np.testing.assert_array_equal(frame["x_m"], [-50, 25, 100])
        np.testing.assert_array_equal(frame["resistivity_ohm_m"], [100, np.nan, 0])
        np.testing.assert_array_equal(frame["conductivity_s_m"], [0.01, np.nan, 0])
        np.testing.assert_array_equal(frame["chargeability_mv_v"], [0, 1.5, np.nan])


def test_absent_contractor_table_has_typed_empty_quantities(tmp_path):
    folder = _write_line(tmp_path / "raw", "ZN-L1", with_image=False)
    (folder / "ZN-L1_data.xlsx").unlink()
    delivery = discover_ip_lines(folder)[0]
    frame = read_readings(delivery)
    assert frame.empty
    assert all(is_numeric_dtype(frame[name]) for name in QUANTITIES[:-1])
    assert list(frame.columns) == ["line_id", *QUANTITIES[:-1]]


def test_all_absent_contractor_tables_retain_lines_without_fabricating_blocks(tmp_path):
    import pyogrio

    source = tmp_path / "source"
    for line_id in ("ZN-L1", "ZN-L2"):
        folder = _write_line(source / line_id, line_id, with_image=False)
        (folder / f"{line_id}_data.xlsx").unlink()
    support = build_ip_line_support(
        source, tmp_path / "out", data_prefix="Absent", target_epsg=32649, station_source_crs=32649
    )
    assert support is not None and support.line_count == 2 and support.block_count == 0
    assert all(is_numeric_dtype(support.readings[name]) for name in QUANTITIES)
    assert support.geopackage is not None
    assert {name for name, _kind in pyogrio.list_layers(support.geopackage)} == {
        "ip_line",
        "ip_station",
    }
    loaded = load_ip_support(tmp_path / "out", "Absent")
    assert loaded is not None and loaded.line_count == 2 and loaded.block_count == 0
