"""Write processed gamma-ray records, lines, crossovers and grids: GeoPackages, Parquet and GeoTIFFs."""

from __future__ import annotations

import json
import tempfile
import warnings
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd

from mining_pipeline.core.spatial import raster_writers, vector_io

NODATA = -9999.0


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


def _write_grid(
    destination: Path,
    epsg: int,
    values: np.ndarray,
    transform,
    tags: dict,
    overview_resampling: str = "AVERAGE",
) -> Path:
    import rasterio

    array = np.asarray(values, dtype="float32").copy()
    array[~np.isfinite(array)] = NODATA
    with tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
        plain = Path(temporary) / "plain.tif"
        with rasterio.open(
            plain,
            "w",
            driver="GTiff",
            width=array.shape[1],
            height=array.shape[0],
            count=1,
            dtype="float32",
            crs=f"EPSG:{epsg}",
            transform=transform,
            nodata=NODATA,
        ) as dataset:
            dataset.write(array, 1)
            dataset.update_tags(**{key: str(value) for key, value in tags.items()})
        destination.unlink(missing_ok=True)
        raster_writers.write_cog(
            plain,
            destination,
            compress="DEFLATE",
            predictor="3",
            overview_resampling=overview_resampling,
        )
    return destination


def write_grids(
    output_dir: Path, prefix: str, grids, epsg: int, tags: dict[str, dict]
) -> list[Path]:
    """Each gridded quantity's estimate and uncertainty layers as Cloud-Optimised GeoTIFFs.

    ``<prefix>_Phase11_Radiometric_<quantity>_v01.tif`` holds the estimate and
    ``..._<quantity>_<layer>_v01.tif`` each uncertainty layer. ``..._block_v01.tif`` numbers
    the block every quantity's cell came from (``block_codes`` in its tags), with
    nearest-neighbour overviews so a code is never averaged. The blocks' reach is added to the
    lines GeoPackage as layer ``radiometric_coverage``.
    """

    from mining_pipeline.core.radiometrics.gridding import LAYERS

    output_dir = Path(output_dir)
    transform = grids.frame.transform()
    codes = {block: code for code, block in enumerate(sorted(grids.coverage.block_id), start=1)}
    outputs = []
    for quantity, layers in grids.layers.items():
        for layer in LAYERS:
            name = quantity if layer == "estimate" else f"{quantity}_{layer}"
            outputs.append(
                _write_grid(
                    output_dir / f"{prefix}_Phase11_Radiometric_{name}_v01.tif",
                    epsg,
                    layers[layer],
                    transform,
                    {**tags.get(quantity, {}), "layer": layer},
                )
            )
    if grids.owner.size:
        block = np.vectorize(lambda value: codes.get(value, np.nan), otypes=[float])(grids.owner)
        outputs.append(
            _write_grid(
                output_dir / f"{prefix}_Phase11_Radiometric_block_v01.tif",
                epsg,
                block,
                transform,
                {
                    "layer": "block",
                    "block_codes": json.dumps(codes, sort_keys=True),
                    "cell_rule": "nearest line where blocks overlap, one block for every quantity",
                },
                overview_resampling="NEAREST",
            )
        )
    lines_path = output_dir / f"{prefix}_Phase11_Radiometric_Lines.gpkg"
    if not grids.coverage.empty and lines_path.is_file():
        _write_layer(grids.coverage, lines_path, "radiometric_coverage", mode="a")
    return outputs


def write_ratio_grids(
    output_dir: Path, prefix: str, ratios: dict, frame, epsg: int, tags: dict[str, dict]
) -> list[Path]:
    """Each ratio's estimate (``..._<ratio>_v01.tif``) and relative sigma
    (``..._<ratio>_relative_sigma_v01.tif``) as Cloud-Optimised GeoTIFFs."""

    output_dir = Path(output_dir)
    outputs = []
    for name, layers in ratios.items():
        for layer, values in layers.items():
            stem = name if layer == "estimate" else f"{name}_{layer}"
            outputs.append(
                _write_grid(
                    output_dir / f"{prefix}_Phase11_Radiometric_{stem}_v01.tif",
                    epsg,
                    values,
                    frame.transform(),
                    {**tags.get(name, {}), "layer": layer},
                )
            )
    return outputs
