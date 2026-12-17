"""Bounded-memory terrain sampling (the containing cell, or bilinear between cell centres) with
explicit masked coverage, and a terrain raster's own cells over an extent."""

import math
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
        self.epsg, self.cache_bytes = int(epsg), int(cache_bytes)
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
        return self.read(eastings, northings)[0]

    def read(self, eastings, northings):
        """The elevations at the points, as :meth:`__call__` gives them, and whether each was
        read between the cell centres around it (``bilinear``, its four cells valid and the
        point off a centre) rather than taken from a cell's own value."""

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
        between = np.zeros(x.size, dtype=bool)
        indices = np.flatnonzero(valid)
        row, col = row[valid], col[valid]
        sampled = self._cells(np.floor(row).astype(int), np.floor(col).astype(int))
        blended_at = np.zeros(sampled.size, dtype=bool)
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
            blended_at = np.isfinite(blended) & ((fu > 0) | (fv > 0))
        finite = np.isfinite(sampled)
        output[indices[finite]] = sampled[finite] + self.offset
        between[indices[finite & blended_at]] = True
        return output.reshape(shape), between.reshape(shape)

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
        self.epsg, self.offset = int(epsg), float(offset)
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
        """The elevations with how each was had: ``observed_valid`` where the raster covers the
        point, ``derived_interpolated`` where it was read between cell centres rather than
        being a cell's own value (``RasterTerrain.read``), and the source it came from."""

        values, between = self.native.read(eastings, northings)
        finite = np.isfinite(values)
        return {
            "elevation": values,
            "observed_valid": finite,
            "derived_interpolated": finite & between,
            "source_index": np.where(finite, 0, -1),
        }


class InsetTerrain:
    """A finer elevation raster laid over a base terrain: the inset's elevation wherever it holds
    one, the base terrain's elsewhere.

    ``inset`` is a :class:`RasterTerrain` read with a NaN fallback, so a point it does not cover
    reads NaN from it alone. ``resolution_m`` is the finer of the two surfaces', so a path
    checked against the ground is sampled at the inset's spacing.
    """

    def __init__(self, inset: RasterTerrain, base):
        self.inset, self.base = inset, base
        self.resolution_m = min(
            float(inset.resolution_m), float(getattr(base, "resolution_m", math.inf))
        )

    def covers(self, eastings, northings) -> np.ndarray:
        return np.isfinite(self.inset(eastings, northings))

    def __call__(self, eastings, northings):
        x, y = np.broadcast_arrays(np.asarray(eastings, float), np.asarray(northings, float))
        values = np.asarray(self.inset(x, y), float)
        missing = ~np.isfinite(values)
        if missing.any():
            values[missing] = np.asarray(self.base(x[missing], y[missing]), float)
        return values


def read_bilinear(terrain):
    """The same surface as ``terrain`` read bilinearly between its rasters' cell centres: a
    :class:`RasterTerrain` or :class:`SceneRasterTerrain` read again with ``bilinear``, an
    :class:`InsetTerrain` with both of its surfaces so read, and any other sampler (a fixed
    elevation, a function) as it is.

    Points read at a spacing near a raster's cell, each from the cell holding it, alias: two
    neighbours read one cell, or two cells a cell apart, so a steady slope reads as flat steps and
    risers up to a cell's width steeper than it is. A slope read between neighbouring points is
    read bilinearly to be the slope of the ground. A surface already so read is returned as it
    is."""

    if isinstance(terrain, InsetTerrain):
        inset, base = read_bilinear(terrain.inset), read_bilinear(terrain.base)
        if inset is terrain.inset and base is terrain.base:
            return terrain
        return InsetTerrain(inset, base)
    if isinstance(terrain, SceneRasterTerrain):
        native = terrain.native
        if native.bilinear:
            return terrain
        return SceneRasterTerrain(native.path, epsg=terrain.epsg, fallback=terrain.fallback,
                                  offset=terrain.offset, bilinear=True)  # fmt: skip
    if isinstance(terrain, RasterTerrain):
        if terrain.bilinear:
            return terrain
        return RasterTerrain(terrain.path, epsg=terrain.epsg, fallback=terrain.fallback,
                             offset=terrain.offset, cache_bytes=terrain.cache_bytes,
                             bilinear=True)  # fmt: skip
    return terrain


def terrain_cells(path, extent, epsg: int, *, bilinear: bool = False):
    """A terrain raster's own cells over ``extent`` (west, south, east, north): every cell the
    extent touches, whole, as elevations in metres (north row first, NaN where the raster holds
    none), with the cells' (west, south, east, north) and their size (east, north) in metres.

    A raster in another CRS is read through a warp to ``epsg`` at its own resolution by nearest
    neighbour, so each cell keeps one of the raster's values, or, with ``bilinear``, interpolated
    between the four cells around each new cell's centre, for a picture of the ground such as
    a hillshade, in which nearest neighbour's repeated rows show as flat seams."""

    from rasterio.enums import Resampling
    from rasterio.vrt import WarpedVRT
    from rasterio.windows import Window

    from mining_pipeline.core.spatial.raster_writers import elevation_unit_factor, read_physical
    from mining_pipeline.core.terrain.global_dem import validate_terrain_source

    west, south, east, north = (float(value) for value in extent)
    resampling = Resampling.bilinear if bilinear else Resampling.nearest
    with rasterio.open(path) as source:
        validate_terrain_source(source)
        same = source.crs is not None and source.crs.to_epsg() == int(epsg)
        dataset = (
            source if same else WarpedVRT(source, crs=f"EPSG:{int(epsg)}", resampling=resampling)
        )
        try:
            t = dataset.transform
            if t.b or t.d:
                raise ValueError(f"{path}: a rotated terrain grid has no cells along the axes")
            cell = (abs(t.a), abs(t.e))
            left = max(0, math.floor((west - t.c) / t.a + 1e-9))
            right = min(dataset.width, math.ceil((east - t.c) / t.a - 1e-9))
            top = max(0, math.floor((t.f - north) / cell[1] + 1e-9))
            bottom = min(dataset.height, math.ceil((t.f - south) / cell[1] - 1e-9))
            if right <= left or bottom <= top:
                return np.full((0, 0), np.nan), (west, south, east, north), cell
            window = Window(left, top, right - left, bottom - top)  # ty: ignore[too-many-positional-arguments]
            values = read_physical(dataset, 1, window=window) * elevation_unit_factor(source)
            bounds = (
                t.c + left * t.a,
                t.f - bottom * cell[1],
                t.c + right * t.a,
                t.f - top * cell[1],
            )
        finally:
            if dataset is not source:
                dataset.close()
    return np.ma.filled(values.astype(float), np.nan), bounds, cell


def terrain_sampler(
    dem_path: Path | None,
    *,
    epsg: int,
    fallback_elevation: float,
    vertical_offset_m: float = 0.0,
):
    """``terrain_of(eastings, northings)`` from a DEM, falling back to one elevation.

    ``vertical_offset_m`` is the campaign's DEM datum alignment (the inversion builds its mesh
    against DEM + offset); sampling the DEM without it would put the ground tens of metres off
    the model's own surface and misreport depth-to-top.
    """

    if dem_path is not None:
        return SceneRasterTerrain(
            dem_path, epsg=epsg, fallback=fallback_elevation, offset=vertical_offset_m
        )
    return lambda eastings, northings: np.full(
        np.broadcast_shapes(np.shape(eastings), np.shape(northings)), float(fallback_elevation)
    )
