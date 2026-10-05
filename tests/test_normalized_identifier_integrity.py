from __future__ import annotations

import pandas as pd
import pytest

from mining_pipeline.core.datasets.tabular_normalization import normalize_table, table_frame


@pytest.mark.parametrize("suffix", [".csv", ".xlsx"])
def test_declared_identifiers_survive_numeric_and_null_inference(tmp_path, suffix):
    source = tmp_path / f"samples{suffix}"
    observations = pd.DataFrame(
        {
            "sample": ["001", "1", "NA", "NULL", None],
            "hole": ["0007", "7", "NA", "NULL", None],
            "copper_ppm": [10, 20, 30, 40, 50],
        }
    )
    if suffix == ".csv":
        observations.to_csv(source, index=False)
    else:
        observations.to_excel(source, index=False)
    data = normalize_table(
        source,
        family="identifier-integrity",
        declaration={"sample_id": "sample", "hole_id": "hole"},
        required_columns={"sample", "hole", "copper_ppm"},
        cache_root=tmp_path / "cache",
    )
    frame = table_frame(data)
    assert frame["sample"].iloc[:4].tolist() == ["001", "1", "NA", "NULL"]
    assert frame["hole"].iloc[:4].tolist() == ["0007", "7", "NA", "NULL"]
    assert pd.isna(frame["sample"].iloc[4])
    assert pd.isna(frame["hole"].iloc[4])
    assert frame["copper_ppm"].tolist() == [10, 20, 30, 40, 50]
    assert pd.api.types.is_numeric_dtype(frame["copper_ppm"])
    cached = normalize_table(
        source,
        family="identifier-integrity",
        declaration={"sample_id": "sample", "hole_id": "hole"},
        required_columns={"sample", "hole", "copper_ppm"},
        cache_root=tmp_path / "cache",
    )
    pd.testing.assert_series_equal(table_frame(cached)["sample"], frame["sample"])
