from __future__ import annotations

from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from shapely.geometry import box

from mining_pipeline.core.interpretation import processed_geophysics


def _boundary() -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["licence"]},
        geometry=[box(499_900, 5_499_900, 500_200, 5_500_200)],
        crs="EPSG:32647",
    )


def _write_tmi_sources(root: Path, *, mismatch: bool = False) -> None:
    root.mkdir(parents=True, exist_ok=True)
    columns = ["X", "Y", "TMI_raw", "TMI_diurnal_corrected", "Elevation"]
    rows = [
        [500_000.0, 5_500_000.0, 59_000.0, 58_999.0, 1_500.0],
        [500_000.0, 5_500_000.0, 59_000.0, 58_999.0, 1_500.0],
        [500_010.0, 5_500_010.0, 59_010.0, 59_009.0, 1_510.0],
        [500_020.0, 5_500_020.0, 59_020.0, 59_019.0, 0.0],
    ]
    full = pd.DataFrame(rows, columns=columns)
    # A repeated embedded header is a source row and must be counted as a non-numeric rejection.
    repeated = pd.DataFrame([columns], columns=columns)
    pd.concat([full.iloc[:2], repeated, full.iloc[2:]], ignore_index=True).to_csv(
        root / "SYN_Magnetic_TMI.txt", sep="\t", index=False
    )
    full.iloc[:2].to_csv(root / "SYN_Magnetic_TMI_Part1.csv", sep=";", index=False)
    part2 = full.iloc[2:].copy()
    if mismatch:
        part2.at[part2.index[0], "TMI_raw"] = 59_011.0
    part2.to_csv(root / "SYN_Magnetic_TMI_Part2.csv", sep=";", index=False)


def test_tmi_redundant_exports_are_reconciled_and_non_scoring(tmp_path: Path):
    source = tmp_path / "source"
    _write_tmi_sources(source)

    result = processed_geophysics.build_tmi_support(
        source,
        tmp_path / "output",
        data_prefix="SYN",
        register_prefix="SYN",
        target_epsg=32647,
        boundary=_boundary(),
    )

    assert result is not None
    assert result.observation_count == 2
    assert result.numeric_rejected_count == 1
    assert result.physical_rejected_count == 1
    assert result.rejected_count == 2
    assert result.exact_duplicate_count == 1
    assert result.inside_licence_count == 2
    assert all(path.is_file() and path.stat().st_size for path in result.outputs)
    accepted = gpd.read_parquet(result.cleaned_observations)
    assert accepted.crs.to_epsg() == 32647
    assert not accepted["scoring_eligible"].any()
    assert set(accepted["product_state"]) == {"PROVISIONAL_SUPPORT"}


def test_tmi_redundant_export_disagreement_is_rejected(tmp_path: Path):
    source = tmp_path / "source"
    _write_tmi_sources(source, mismatch=True)

    with pytest.raises(
        processed_geophysics.ProcessedGeophysicsError,
        match="disagree semantically",
    ):
        processed_geophysics.build_tmi_support(
            source,
            tmp_path / "output",
            data_prefix="SYN",
            register_prefix="SYN",
            target_epsg=32647,
            boundary=_boundary(),
        )


def test_ddip_cells_are_validated_mapped_and_kept_provisional(tmp_path: Path):
    source = tmp_path / "source"
    source.mkdir()
    for index, site in enumerate(("NogoonTolgoi", "TsagaanDel", "UlaanDel")):
        resistivity = pd.Series([100.0 + index, 1_000.0 + index])
        frame = pd.DataFrame(
            {
                "Easting": [500_000.0 + index * 20, 500_010.0 + index * 20],
                "Northing": [5_500_000.0, 5_500_010.0],
                "Elevation": [1_500.0, 1_500.0],
                "Depth": [-25.0, -50.0],
                "Station": [1, 2],
                "Line": [1, 1],
                "Res_Data": resistivity,
                "log10(Res_Data)": np.log10(resistivity.to_numpy(dtype=float)),
                "IP_Data": [5.0 + index, 20.0 + index],
            }
        )
        frame.to_csv(source / f"SYN_{site}_DDIP_Inversion.csv", sep=";", index=False)
    (source / "SYN_IP_L-1-5.gdb").write_bytes(b"MsRcf\x00\x00\x00")

    result = processed_geophysics.build_ddip_support(
        source,
        tmp_path / "output",
        data_prefix="SYN",
        register_prefix="SYN",
        target_epsg=32647,
        boundary=_boundary(),
    )

    assert result is not None
    assert result.cell_count == 6
    assert result.inside_licence_count == 6
    assert not result.production_accepted
    assert not result.cells["scoring_eligible"].any()
    assert set(gpd.list_layers(result.geopackage)["name"]) == {
        "ddip_inversion_cell",
        "ddip_high_chargeability_cell",
        "ddip_survey_footprint",
    }
    assert all(path.is_file() and path.stat().st_size for path in result.outputs)
