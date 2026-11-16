"""Bounded-memory terrain sampling (the containing cell, or bilinear between cell centres) with
explicit masked coverage."""

from functools import lru_cache
from pathlib import Path

import numpy as np
import rasterio
from pyproj import CRS, Transformer

from mining_pipeline.core.spatial.raster_writers import read_elevation, source_contract


class RasterTerrain:
    """Elevations of a DEM at points: the value of the cell holding each point or, with
    ``bilinear``, the value interpolated between the four cell centres around it.

    Cell values step at every cell edge. A ground drawn from them, or a model hung from it by
    depth, shows each step as a seam, so drawings read the bilinear surface. A point whose four
    surrounding cells are not all valid keeps its own cell's value.
    """

    def __init__(
        self, path, *, epsg, fallback, offset=0.0, cache_bytes=64 * 1024**2, bilinear=False
    ):
        self.path = Path(path)
        self.fallback, self.offset = float(fallback), float(offset)
        self.bilinear = bool(bilinear)
        with rasterio.open(self.path) as ds:
            if ds.crs is None:
                raise ValueError(f"terrain CRS is missing: {path}")
            self.height, self.width = ds.height, ds.width
            self.source_contract = source_contract(ds)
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
            #: One column and one row of the raster in the target CRS's metres, at its middle:
            #: a geographic raster's cell is narrower east to west than north to south.
            self.cell_xy_m = (
                float(np.hypot(xx[1] - xx[0], yy[1] - yy[0])),
                float(np.hypot(xx[2] - xx[0], yy[2] - yy[0])),
            )
            self.resolution_m = min(self.cell_xy_m)
            self.array = (
                read_elevation(ds).filled(np.nan)
                if ds.width * ds.height * 8 <= cache_bytes
                else None
            )

        @lru_cache(maxsize=max(1, cache_bytes // (256 * 256 * 8)))
        def block(row, col):
            with rasterio.open(self.path) as ds:
                return read_elevation(
                    ds,
                    window=(
                        (row, min(row + 256, self.height)),
                        (col, min(col + 256, self.width)),
                    ),
                ).filled(np.nan)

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
        row, col = row[valid], col[valid]
        sampled = self._cells(np.floor(row).astype(int), np.floor(col).astype(int))
        if self.bilinear:
            # Cell centres sit at half-integer pixel positions.
            u, v = col - 0.5, row - 0.5
            c0 = np.clip(np.floor(u), 0, max(self.width - 2, 0)).astype(int)
            r0 = np.clip(np.floor(v), 0, max(self.height - 2, 0)).astype(int)
            c1, r1 = np.minimum(c0 + 1, self.width - 1), np.minimum(r0 + 1, self.height - 1)
            fu, fv = np.clip(u - c0, 0.0, 1.0), np.clip(v - r0, 0.0, 1.0)
            top = (1 - fu) * self._cells(r0, c0) + fu * self._cells(r0, c1)
            bottom = (1 - fu) * self._cells(r1, c0) + fu * self._cells(r1, c1)
            blended = (1 - fv) * top + fv * bottom
            sampled = np.where(np.isfinite(blended), blended, sampled)
        finite = np.isfinite(sampled)
        output[indices[finite]] = sampled[finite] + self.offset
        return output.reshape(shape)

    def _cells(self, rows, cols):
        if self.array is not None:
            return self.array[rows, cols]
        values = np.full(rows.size, np.nan)
        blocks = np.column_stack((rows // 256 * 256, cols // 256 * 256))
        for r, c in np.unique(blocks, axis=0):
            keep = (blocks[:, 0] == r) & (blocks[:, 1] == c)
            values[keep] = self.block(int(r), int(c))[rows[keep] - r, cols[keep] - c]
        return values


class SceneRasterTerrain:
    def __init__(self, path, *, epsg, fallback, offset=0, bilinear=False):
        self.native = RasterTerrain(
            path, epsg=epsg, fallback=np.nan, offset=offset, bilinear=bilinear
        )
        self.fallback = float(fallback)
        self.source_metadata = [
            {
                "path": str(self.native.path.resolve()),
                "source_contract": self.source_contract,
                "processing_crs_epsg": epsg,
                "resolution_m": self.resolution_m,
                "elevation_shift_m": float(offset),
                "display_fallback_m": self.fallback,
                "resampling": (
                    "bilinear between source cell centres" if bilinear else "nearest source cell"
                ),
            }
        ]

    @property
    def source_contract(self):
        return self.native.source_contract

    @property
    def resolution_m(self):
        return self.native.resolution_m

    @property
    def cell_xy_m(self):
        return self.native.cell_xy_m

    def __call__(self, eastings, northings):
        values = self.native(eastings, northings)
        return np.where(np.isfinite(values), values, self.fallback)

    def sample_metadata(self, eastings, northings):
        values = self.native(eastings, northings)
        finite = np.isfinite(values)
        return {
            "elevation": values,
            "observed_valid": finite,
            "derived_interpolated": np.zeros_like(finite),
            "source_index": np.where(finite, 0, -1),
        }
