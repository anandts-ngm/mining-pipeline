"""Bounded-memory nearest-cell terrain sampling with explicit masked coverage."""

from functools import lru_cache
from pathlib import Path

import numpy as np
import rasterio
from pyproj import CRS, Transformer


class RasterTerrain:
    def __init__(self, path, *, epsg, fallback, offset=0.0, cache_bytes=64 * 1024**2):
        self.path = Path(path)
        self.fallback, self.offset = float(fallback), float(offset)
        with rasterio.open(self.path) as ds:
            if ds.crs is None:
                raise ValueError(f"terrain CRS is missing: {path}")
            self.height, self.width = ds.height, ds.width
            self.inverse = ~ds.transform
            self.transformer = Transformer.from_crs(epsg, ds.crs, always_xy=True)
            self.same_crs = CRS.from_epsg(epsg) == ds.crs
            target = Transformer.from_crs(ds.crs, epsg, always_xy=True)
            mid = np.array(ds.transform * (ds.width / 2, ds.height / 2))
            p = np.array(
                [
                    mid,
                    mid + [ds.transform.a, ds.transform.d],
                    mid + [ds.transform.b, ds.transform.e],
                ]
            )
            xx, yy = target.transform(p[:, 0], p[:, 1])
            self.resolution_m = float(
                min(
                    np.hypot(np.diff(xx[:2]), np.diff(yy[:2]))[0],
                    np.hypot(xx[2] - xx[0], yy[2] - yy[0]),
                )
            )
            self.array = (
                ds.read(1, masked=True).astype("float64").filled(np.nan)
                if ds.width * ds.height * 8 <= cache_bytes
                else None
            )

        @lru_cache(maxsize=max(1, cache_bytes // (256 * 256 * 8)))
        def block(row, col):
            with rasterio.open(self.path) as ds:
                return (
                    ds.read(
                        1,
                        window=(
                            (row, min(row + 256, self.height)),
                            (col, min(col + 256, self.width)),
                        ),
                        masked=True,
                    )
                    .astype("float64")
                    .filled(np.nan)
                )

        self.block = block

    def __call__(self, eastings, northings):
        x, y = np.broadcast_arrays(np.asarray(eastings, float), np.asarray(northings, float))
        shape = x.shape
        x, y = x.ravel(), y.ravel()
        if not self.same_crs:
            x, y = self.transformer.transform(x, y)
        col, row = self.inverse * (x, y)
        valid = (
            np.isfinite(row)
            & np.isfinite(col)
            & (row >= 0)
            & (col >= 0)
            & (row < self.height)
            & (col < self.width)
        )
        output = np.full(x.size, self.fallback, float)
        indices = np.flatnonzero(valid)
        rows, cols = np.floor(row[valid]).astype(int), np.floor(col[valid]).astype(int)
        if self.array is not None:
            sampled = self.array[rows, cols]
        else:
            sampled = np.full(indices.size, np.nan)
            blocks = np.column_stack((rows // 256 * 256, cols // 256 * 256))
            for r, c in np.unique(blocks, axis=0):
                keep = (blocks[:, 0] == r) & (blocks[:, 1] == c)
                sampled[keep] = self.block(int(r), int(c))[rows[keep] - r, cols[keep] - c]
        finite = np.isfinite(sampled)
        output[indices[finite]] = sampled[finite] + self.offset
        return output.reshape(shape)
