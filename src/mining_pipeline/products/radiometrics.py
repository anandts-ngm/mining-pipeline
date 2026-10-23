"""Write processed gamma-ray spectrometry records: a GeoPackage for maps and a Parquet table for reuse."""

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
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore",
            message="You will likely lose important projection information.*",
            category=UserWarning,
        )
        vector_io.write_layer(points, path, "radiometric_records")
    return table, path
