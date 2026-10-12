"""Synthetic GeoTIFF fixtures."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np


def write_raster(
    path: str | Path,
    values: Any,
    *,
    crs: Any,
    transform: Any,
    width: int | None = None,
    height: int | None = None,
    count: int | None = None,
    indexes: int | Sequence[int] | None = None,
    nodata: float | None = None,
    dtype: Any = None,
    mask: Any = None,
    scales: Sequence[float] | None = None,
    offsets: Sequence[float] | None = None,
    units: str | Sequence[str] | None = None,
    descriptions: Sequence[str] | None = None,
    tags: Mapping[str, Any] | None = None,
    band_tags: Mapping[int, Mapping[str, Any]] | None = None,
    colorinterp: Sequence[Any] | None = None,
    **creation_options: Any,
) -> Path:
    """Write ``values`` (rows x columns, or bands x rows x columns) as a GeoTIFF and return it.

    Only what the caller states is written: no nodata, mask, unit, calibration or tag is added on
    its behalf, because several tests check that an undeclared property stays undeclared.
    """

    import rasterio

    data = np.asarray(values)
    if dtype is not None:
        data = data.astype(dtype)
    bands = data[np.newaxis] if data.ndim == 2 else data
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=bands.shape[2] if width is None else width,
        height=bands.shape[1] if height is None else height,
        count=bands.shape[0] if count is None else count,
        dtype=data.dtype,
        crs=crs,
        transform=transform,
        nodata=nodata,
        **creation_options,
    ) as dataset:
        dataset.write(bands if indexes is None else data, indexes=indexes)
        if mask is not None:
            dataset.write_mask(np.asarray(mask))
        if scales is not None:
            dataset.scales = tuple(scales)
        if offsets is not None:
            dataset.offsets = tuple(offsets)
        if units is not None:
            for band, unit in enumerate(
                [units] * dataset.count if isinstance(units, str) else units, 1
            ):
                dataset.set_band_unit(band, unit)
        for band, description in enumerate(descriptions or (), 1):
            dataset.set_band_description(band, description)
        if tags:
            dataset.update_tags(**tags)
        for band, values_by_name in (band_tags or {}).items():
            dataset.update_tags(band, **values_by_name)
        if colorinterp is not None:
            dataset.colorinterp = tuple(colorinterp)
    return path
