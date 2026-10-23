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
from mining_pipeline.products import workbooks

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

    from mining_pipeline.core.radiometrics.gridding import CELL_RULE, LAYERS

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
                    "cell_rule": CELL_RULE,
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
    """Each product's layers as Cloud-Optimised GeoTIFFs: its estimate as ``..._<name>_v01.tif``
    and every other layer as ``..._<name>_<layer>_v01.tif``. The ratios carry a relative sigma;
    the potassium deviation, the F-parameter and the Cs-137 context are written the same way."""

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


def write_image(
    output_dir: Path, prefix: str, name: str, image: np.ndarray, frame, epsg: int, tags: dict
) -> Path:
    """An RGBA image (rows, columns, 4; uint8) as a four-band Cloud-Optimised GeoTIFF,
    ``<prefix>_Phase11_Radiometric_<name>_v01.tif``; the fourth band is the alpha mask."""

    import rasterio
    from rasterio.enums import ColorInterp

    destination = Path(output_dir) / f"{prefix}_Phase11_Radiometric_{name}_v01.tif"
    with tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
        plain = Path(temporary) / "plain.tif"
        with rasterio.open(
            plain,
            "w",
            driver="GTiff",
            width=image.shape[1],
            height=image.shape[0],
            count=4,
            dtype="uint8",
            crs=f"EPSG:{epsg}",
            transform=frame.transform(),
            photometric="RGB",
        ) as dataset:
            for band in range(4):
                dataset.write(image[..., band], band + 1)
            dataset.colorinterp = [
                ColorInterp.red,
                ColorInterp.green,
                ColorInterp.blue,
                ColorInterp.alpha,
            ]
            dataset.update_tags(**{key: str(value) for key, value in tags.items()})
        destination.unlink(missing_ok=True)
        raster_writers.write_cog(
            plain, destination, compress="DEFLATE", predictor="2", overview_resampling="AVERAGE"
        )
    return destination


#: Record checks proposed in the Phase 1 review (Q8) that the processing does not make yet.
OPEN_CHECKS = (
    "Stabilisation gain (A1) jumps between consecutive records: telling a jump from the gain "
    "tracking temperature needs A1's temperature response.",
    "GNSS height (HeightMSL) spikes: the height is not used until the terrain inversion.",
    "Cosmic channel filtered over 10-20 records as a QC covariate.",
    "A per-export flag when the climbs' height coefficient moves outside the pooled interval.",
)


def _text(value) -> object:
    """A cell value: lists and mappings as JSON, everything else as it is."""

    if isinstance(value, dict | list | tuple):
        return json.dumps(value, ensure_ascii=False, default=str)
    return value


def _rows(mapping: dict, key: str) -> pd.DataFrame:
    """One row per entry of ``mapping``, its name under ``key`` and its fields flattened."""

    rows = [
        {key: name, **(entry if isinstance(entry, dict) else {"value": entry})}
        for name, entry in mapping.items()
    ]
    frame = pd.json_normalize(rows, sep=".") if rows else pd.DataFrame({key: []})
    return frame.map(_text)


def qaqc_tables(
    *,
    ingest: dict,
    inventory: pd.DataFrame,
    operator: dict,
    corrections: dict,
    lines: gpd.GeoDataFrame,
    crossovers: pd.DataFrame,
    levelling: dict,
    grids: dict,
) -> dict[str, pd.DataFrame]:
    """The QA/QC workbook's sheets from the run's reports, one table per subject."""

    summary = [
        {"metric": key, "value": _text(value)}
        for key, value in ingest.items()
        if not isinstance(value, dict) or key in {"files_by_status"}
    ]
    checks = []
    for name, segment in operator.get("segments", {}).items():
        checks.append(
            {
                "check": f"onboard analysis reproduced, segment {name}",
                "passed": segment.get("status") == "reproduced",
                "basis": f"held-out R2 at least {operator['acceptance']['min_r2']} and median "
                "residual within the limit for K-40, U-238 and Th-232",
            }
        )
    for name, entry in levelling.get("quantities", {}).items():
        for block in entry.get("blocks", []):
            checks.append(
                {
                    "check": f"levelling misfit within tolerance, {name} {block['block_id']}",
                    "passed": block.get("verdict") != "rejected",
                    "basis": f"verdict {block.get('verdict')}; {block.get('crossovers')} "
                    "crossovers",
                }
            )
    for block, record in grids.get("blocks", {}).items():
        for quantity, entry in record.get("quantities", {}).items():
            validation = entry.get("validation") if isinstance(entry, dict) else None
            if not validation:
                continue
            value = validation.get("rms_standardised_error")
            checks.append(
                {
                    "check": f"grid sigma holds when lines are left out, {block} {quantity}",
                    "passed": value is not None and 0.5 <= value <= 2.0,
                    "basis": f"RMS standardised error {value:.2f}, accepted between 0.5 and 2"
                    if value is not None
                    else "not computed",
                }
            )
    for pair in grids.get("block_agreement", []):
        for quantity, entry in pair.get("quantities", {}).items():
            interval = entry.get("interval_95")
            checks.append(
                {
                    "check": f"blocks share a level on shared ground, {'/'.join(pair['blocks'])} "
                    f"{quantity}",
                    "passed": bool(interval) and interval[0] <= 1.0 <= interval[1],
                    "basis": f"median ratio {entry['median_ratio']:.3f}, 95% interval {interval}",
                }
            )
    flights = []
    for name, entry in levelling.get("quantities", {}).items():
        errors = entry.get("offset_standard_errors") or {}
        for flight, offset in (entry.get("offsets") or {}).items():
            flights.append(
                {
                    "quantity": name,
                    "flight": flight,
                    "offset": offset,
                    "standard_error": errors.get(flight),
                    "applied": entry.get("applied"),
                }
            )
    levelling_rows = [
        {
            "quantity": name,
            **{
                key: _text(value)
                for key, value in entry.items()
                if key not in {"offsets", "offset_standard_errors", "offset_covariance"}
            },
        }
        for name, entry in levelling.get("quantities", {}).items()
    ]
    agreement = [
        {
            "blocks": "/".join(pair["blocks"]),
            "pairs": pair.get("pairs"),
            "lines": pair.get("lines"),
            "median_clearance_difference_m": pair.get("median_clearance_difference_m"),
            "quantity": quantity,
            "median_ratio": entry.get("median_ratio"),
            "interval_95": _text(entry.get("interval_95")),
        }
        for pair in grids.get("block_agreement", [])
        for quantity, entry in pair.get("quantities", {}).items()
    ]
    grid_rows = [
        {"block": block, "quantity": quantity, **(entry if isinstance(entry, dict) else {})}
        for block, record in grids.get("blocks", {}).items()
        for quantity, entry in (record.get("quantities") or {"": record}).items()
    ]
    frame_of = pd.json_normalize(grid_rows, sep=".").map(_text) if grid_rows else pd.DataFrame()
    return {
        "summary": pd.DataFrame(summary),
        "checks": pd.DataFrame(checks, columns=["check", "passed", "basis"]),
        "recordings": inventory.map(_text),
        "operator": _rows(operator.get("segments", {}), "segment"),
        "corrections_ledger": pd.DataFrame(corrections.get("ledger", [])).map(_text),
        "height_response": _rows(corrections.get("height_response", {}), "quantity"),
        "record_checks": _rows(corrections.get("records", {}).get("failed_checks", {}), "check"),
        "lines": pd.DataFrame(lines.drop(columns="geometry", errors="ignore")).map(_text),
        "crossovers": pd.DataFrame(crossovers).map(_text),
        "levelling": pd.DataFrame(levelling_rows),
        "flight_offsets": pd.DataFrame(
            flights, columns=["quantity", "flight", "offset", "standard_error", "applied"]
        ),
        "lag_test": _rows(levelling.get("lag_test", {}).get("blocks", {}), "block"),
        "grids": frame_of,
        "block_agreement": pd.DataFrame(agreement),
        "open_checks": pd.DataFrame({"check_not_made": list(OPEN_CHECKS)}),
    }


def write_qaqc_workbook(output_dir: Path, prefix: str, tables: dict[str, pd.DataFrame]) -> Path:
    """``<prefix>_Phase11_Radiometric_QAQC_v01.xlsx`` from :func:`qaqc_tables`."""

    return workbooks.write_workbook(
        Path(output_dir) / f"{prefix}_Phase11_Radiometric_QAQC_v01.xlsx",
        tables,
        widths={"basis": 70, "check_not_made": 110, "check": 60},
        wrapped=frozenset({"basis", "check_not_made", "value"}),
        check_sheets=frozenset({"checks"}),
    )
