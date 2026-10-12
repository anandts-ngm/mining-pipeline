"""Shared synthetic fixtures for sentinel tests."""

from __future__ import annotations

from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import numpy as np
import rasterio
from rasterio.transform import from_origin

from mining_pipeline.core.remote_sensing import sentinel
from tests.helpers.rasters import write_raster as _write_test_raster


def _write_band(path: Path, value: int, *, scl: bool = False) -> Path:
    data = np.full((12, 12), value, dtype="uint16" if not scl else "uint8")
    if scl:
        data[3, 3] = 9
    _write_test_raster(
        path,
        width=12,
        height=12,
        count=1,
        dtype=data.dtype,
        crs="EPSG:32647",
        transform=from_origin(300000, 5100000, 10, 10),
        nodata=0,
        values=data,
        indexes=1,
    )
    return path


def _safe_zip(tmp_path: Path, *, omit: str | None = None) -> Path:
    archive = tmp_path / "synthetic.SAFE.zip"
    values = {
        "B02": 2000,
        "B03": 2500,
        "B04": 2000,
        "B05": 2400,
        "B06": 2600,
        "B07": 2800,
        "B08": 4000,
        "B8A": 3600,
        "B11": 3000,
        "B12": 2500,
        "SCL": 4,
    }
    metadata = """<?xml version="1.0" encoding="UTF-8"?>
    <Level2A_User_Product>
      <BOA_QUANTIFICATION_VALUE>10000</BOA_QUANTIFICATION_VALUE>
      <BOA_ADD_OFFSET_VALUES_LIST>
        {offsets}
      </BOA_ADD_OFFSET_VALUES_LIST>
    </Level2A_User_Product>
    """.format(
        offsets="\n".join(
            f'<BOA_ADD_OFFSET band_id="{band_id}">-1000</BOA_ADD_OFFSET>' for band_id in range(13)
        )
    )
    with ZipFile(archive, "w", ZIP_DEFLATED) as bundle:
        bundle.writestr("SYNTHETIC.SAFE/MTD_MSIL2A.xml", metadata)
        for band, value in values.items():
            if band == omit:
                continue
            resolution = "10m" if band in {"B02", "B03", "B04", "B08"} else "20m"
            source = _write_band(tmp_path / f"{band}.tif", value, scl=band == "SCL")
            bundle.write(
                source,
                f"SYNTHETIC.SAFE/GRANULE/G/IMG_DATA/R{resolution}/SYN_{band}_{resolution}.tif",
            )
    return archive


def declared_product(product, path, source, source_hash, *, epsg, resolution, grids):
    """Bind a constructed interpretation fixture; real SAFE processing is tested separately."""
    digest = sentinel._sha256(path)
    contract = sentinel._product_contract(
        source,
        source_hash,
        product,
        path,
        digest,
        source_grids=grids,
        target_epsg=epsg,
        target_resolution_m=resolution,
        code_hashes={},
        software={},
    )
    with rasterio.open(path) as dataset:
        values = dataset.read(masked=True)
        return sentinel.SentinelOutputIdentity(
            product=product,
            path=path.name,
            sha256=digest,
            size_bytes=path.stat().st_size,
            band_count=dataset.count,
            dtype=dataset.dtypes[0],
            finite_pixels=int(np.count_nonzero(~np.any(np.ma.getmaskarray(values), axis=0))),
            scientific_contract=contract,
            scientific_contract_sha256=contract.fingerprint(),
        )
