"""Shared synthetic fixtures for sentinel tests."""

from __future__ import annotations

from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import numpy as np
from rasterio.transform import from_origin

from tests.helpers.rasters import write_raster as _write_test_raster


def _write_band(
    path: Path,
    value: int,
    *,
    scl: bool = False,
    bare: int | None = None,
    missing: tuple[int, int] | None = None,
) -> Path:
    data = np.full((12, 12), value, dtype="uint16" if not scl else "uint8")
    if bare is not None:
        data[6:] = bare
    if scl:
        data[3, 3] = 9
    if missing is not None:
        data[missing] = 0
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


def _safe_zip(
    tmp_path: Path,
    *,
    omit: str | None = None,
    vegetated: bool = False,
    missing: dict[str, tuple[int, int]] | None = None,
) -> Path:
    """A synthetic SAFE archive; ``missing`` gives a band's pixel (row, column) the value 0,
    which Sentinel-2 L2A reserves for no data."""
    archive = tmp_path / "synthetic.SAFE.zip"
    # The upper half is vegetation; the lower half is bare soil (SCL 5, NDVI 0.2), the ground the
    # geological products are read on.
    bare = {} if vegetated else {"B08": 2500, "SCL": 5}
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
            source = _write_band(
                tmp_path / f"{band}.tif",
                value,
                scl=band == "SCL",
                bare=bare.get(band),
                missing=(missing or {}).get(band),
            )
            bundle.write(
                source,
                f"SYNTHETIC.SAFE/GRANULE/G/IMG_DATA/R{resolution}/SYN_{band}_{resolution}.tif",
            )
    return archive
