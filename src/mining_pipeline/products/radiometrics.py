"""Write processed gamma-ray spectrometry records, lines and crossovers: GeoPackages for maps, Parquet for reuse."""

from __future__ import annotations

import warnings
from pathlib import Path

import geopandas as gpd
import pandas as pd

from mining_pipeline.core.spatial import vector_io


def write_records(
    output_dir: Path, prefix: str, records: pd.DataFrame, epsg: int
) -> tuple[Path, Path]:
    """Every record in Parquet; the positioned ones as points in the GeoPackage layer
    ``radiometric_records``."""

    output_dir = Path(output_dir)
    table = output_dir / f"{prefix}_Phase11_Radiometric_Records.parquet"
    records.to_parquet(table, index=False)
    positioned = records[records.x.notna() & records.y.notna()]
    points = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        positioned,
        geometry=gpd.points_from_xy(positioned.x, positioned.y),
        crs=epsg,
    )
    path = output_dir / f"{prefix}_Phase11_Radiometric_Records.gpkg"
    path.unlink(missing_ok=True)
    _write_layer(points, path, "radiometric_records")
    return table, path


def _write_layer(frame: gpd.GeoDataFrame, path: Path, layer: str, mode: str = "w") -> None:
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore",
            message="You will likely lose important projection information.*",
            category=UserWarning,
        )
        vector_io.write_layer(frame, path, layer, mode=mode)


def write_lines(
    output_dir: Path, prefix: str, lines: gpd.GeoDataFrame, crossovers: pd.DataFrame, epsg: int
) -> tuple[Path, Path]:
    """The survey lines (layer ``radiometric_lines``) and the crossovers as points (layer
    ``radiometric_crossovers``) in one GeoPackage, and the crossovers in Parquet."""

    output_dir = Path(output_dir)
    table = output_dir / f"{prefix}_Phase11_Radiometric_Crossovers.parquet"
    crossovers.to_parquet(table, index=False)
    points = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        crossovers, geometry=gpd.points_from_xy(crossovers.x, crossovers.y), crs=epsg
    )
    path = output_dir / f"{prefix}_Phase11_Radiometric_Lines.gpkg"
    path.unlink(missing_ok=True)
    _write_layer(lines, path, "radiometric_lines")
    _write_layer(points, path, "radiometric_crossovers", mode="a")
    return table, path
