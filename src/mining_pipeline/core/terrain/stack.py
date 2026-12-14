"""The structural terrain stack: hillshades, gradients, curvature, relief and ruggedness of one
elevation model, written in one bounded-memory pass across processes.

Used by ``terrain.process`` for the regional terrain models. Drone terrain products are made by
the drone photogrammetry pipeline with the same keys, and only adopted here.
"""

from __future__ import annotations

import math
import os
import tempfile
from collections.abc import Iterator
from multiprocessing import get_context
from pathlib import Path
from typing import Any

from mining_pipeline.core.spatial import raster_writers
from mining_pipeline.core.terrain import dem


class TerrainStackError(ValueError):
    """A terrain stack request the source or grid cannot satisfy."""


def _worker_count(requested: int | None = None) -> int:
    """Processes to use for per-window work, leaving the machine usable.

    The windows are independent, so they scale until disk becomes the limit. Two cores are held
    back because these runs share a machine with whatever else is reading the same sources.
    """

    if requested is not None and requested > 0:
        return requested
    return max(1, min(16, (os.cpu_count() or 2) - 2))


def _apply_tiling(profile: dict[str, Any], width: int, height: int, *, size: int = 512) -> None:
    """Tile a raster profile only where GDAL will accept it.

    GDAL requires tile dimensions to be multiples of 16, so a fixed tile size fails outright on a
    raster smaller than one tile. Survey mosaics are far larger than this and always tile; the
    small synthetic rasters the tests build do not.
    """

    if width >= size and height >= size:
        profile.update(tiled=True, blockxsize=size, blockysize=size)
        return
    profile.update(tiled=False)
    profile.pop("blockxsize", None)
    profile.pop("blockysize", None)


#: Illumination directions for the multi-azimuth hillshade set. A single azimuth hides every
#: lineament running parallel to it.
#:
#: These four are chosen to be four *independent* looks. Azimuths 180 degrees apart light the same
#: slope break from opposite sides and are one look between them, so the previous
#: 045/135/225/315 set spent four rasters to buy two axes: 045 with 225, and 135 with 315. Every
#: azimuth here folds to a distinct axis modulo 180, which doubles the corroborating evidence
#: available to lineament extraction at exactly the same cost.
#:
#: 315 is kept deliberately rather than replaced by 135. Illumination from the north-west is the
#: cartographic convention, and relief lit from the south-east reads inside-out to most people —
#: so the conventional view is retained and the redundancy is spent elsewhere.
TERRAIN_AZIMUTHS: tuple[float, ...] = (0.0, 45.0, 90.0, 315.0)
#: Local-relief windows in metres. Different structural features express at different scales;
#: a regional model names its own radii, since these suit a sub-metre grid.
LRM_RADII_M: tuple[float, ...] = (10.0, 25.0, 50.0)
#: Topographic position index window in metres, where no radius in cells is given.
TPI_RADIUS_M: float = 5.0


def tpi_cells(cell: float, tpi_radius_m: float, tpi_radius_cells: int | None) -> int:
    """The topographic position index's radius in cells: ``tpi_radius_cells`` where given (the
    processing standard states it so, since a radius in metres below one cell rounds to one on
    a 30 m grid and to several on a fine one), else ``tpi_radius_m`` over the cell, at least
    one."""

    if tpi_radius_cells is not None:
        if tpi_radius_cells < 1:
            raise TerrainStackError("a topographic position radius spans at least one cell")
        return int(tpi_radius_cells)
    return max(1, int(round(tpi_radius_m / cell)))


def terrain_stack_keys(
    *,
    azimuths: tuple[float, ...] = TERRAIN_AZIMUTHS,
    lrm_radii_m: tuple[float, ...] = LRM_RADII_M,
) -> tuple[str, ...]:
    """Product keys ``write_terrain_stack`` emits, in a stable order."""

    return (
        *(f"hillshade_{int(a):03d}" for a in azimuths),
        "slope",
        "aspect",
        "curvature_profile",
        "curvature_plan",
        "tpi",
        *(f"lrm_{int(r):02d}m" for r in lrm_radii_m),
        "tri",
        "roughness",
    )


def terrain_stack_halo_cells(
    keys,
    cell: float,
    *,
    lrm_radii_m: tuple[float, ...] = LRM_RADII_M,
    tpi_radius_m: float = TPI_RADIUS_M,
    tpi_radius_cells: int | None = None,
) -> int:
    """Cells of surrounding terrain the widest requested product reads, plus one."""

    radii = [max(1, int(round(r / cell))) for r in lrm_radii_m if f"lrm_{int(r):02d}m" in keys]
    tpi = tpi_cells(cell, tpi_radius_m, tpi_radius_cells)
    return max([*radii, tpi if "tpi" in keys else 1]) + 1


def _grid_offset(source: Any, target: Any) -> tuple[int, int]:
    """Column and row of ``target``'s origin in ``source``; both grids must share one lattice."""

    from pyproj import CRS

    if (
        CRS(source.crs) != CRS(target.crs)
        or not all(math.isclose(a, b) for a, b in zip(source.res, target.res, strict=True))
        or source.transform.b
        or source.transform.d
        or target.transform.b
        or target.transform.d
    ):
        raise TerrainStackError("terrain context must share the delivered grid's CRS and cells")
    column = (target.transform.c - source.transform.c) / source.res[0]
    row = (source.transform.f - target.transform.f) / source.res[1]
    if not all(math.isclose(value, round(value), abs_tol=1e-6) for value in (column, row)):
        raise TerrainStackError("terrain context cells are not aligned with the delivered grid")
    return int(round(column)), int(round(row))


#: Set in each worker process by ``_open_terrain_source``. A window is 0.25 s of work and the
#: source is a COG, so reopening it 2,856 times would spend real time re-reading headers.
_TERRAIN_SOURCE: Any = None


def _open_terrain_source(path: str) -> None:
    import atexit

    import rasterio

    global _TERRAIN_SOURCE
    _TERRAIN_SOURCE = rasterio.open(path)
    # Left to the interpreter's own teardown, closing this dataset raises inside a half-torn-down
    # worker and every process prints a bodiless "Error in sys.excepthook" into the run log.
    atexit.register(_TERRAIN_SOURCE.close)


def _terrain_window_arrays(
    source: Any,
    bounds: tuple[int, int, int, int],
    halo: int,
    xres: float,
    yres: float,
    azimuths: tuple[float, ...],
    lrm_px: tuple[tuple[int, int], ...],
    tpi_px: int,
    keys: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Every terrain product for one window, masked and cast as it will be stored.

    Values retain their stored dtype across the process boundary. Separate masks preserve
    support, including observed zero illumination, without returning float64 intermediates.
    """

    from rasterio.windows import Window

    col_off, row_off, width, height = bounds
    padded = Window(
        col_off - halo,  # ty: ignore[too-many-positional-arguments]
        row_off - halo,
        width + 2 * halo,
        height + 2 * halo,
    )
    values = raster_writers.read_physical(
        source, window=padded, boundless=True
    ) * raster_writers.elevation_unit_factor(source)
    inner = (slice(halo, -halo), slice(halo, -halo))

    computed: dict[str, Any] = {}
    wanted = (
        set(keys)
        if keys is not None
        else set(
            terrain_stack_keys(azimuths=azimuths, lrm_radii_m=tuple(radius for radius, _ in lrm_px))
        )
    )
    for azimuth in azimuths:
        key = f"hillshade_{int(azimuth):03d}"
        if key in wanted:
            computed[key] = dem.hillshade(values, xres, yres, azimuth=azimuth)[inner]
    if "slope" in wanted:
        computed["slope"] = dem.slope_degrees(values, xres, yres)[inner]
    if "aspect" in wanted:
        computed["aspect"] = dem.aspect_degrees(values, xres, yres)[inner]
    if wanted & {"curvature_profile", "curvature_plan"}:
        profile_curvature, plan_curvature = dem.curvature(values, xres, yres)
        if "curvature_profile" in wanted:
            computed["curvature_profile"] = profile_curvature[inner]
        if "curvature_plan" in wanted:
            computed["curvature_plan"] = plan_curvature[inner]
    if "tpi" in wanted:
        computed["tpi"] = dem.local_relief(values, tpi_px)[inner]
    for radius, pixels in lrm_px:
        key = f"lrm_{int(radius):02d}m"
        if key in wanted:
            computed[key] = dem.local_relief(values, pixels)[inner]
    if "tri" in wanted:
        computed["tri"] = dem.terrain_ruggedness_index(values)[inner]
    if "roughness" in wanted:
        computed["roughness"] = dem.roughness(values)[inner]

    return computed


def _terrain_window_job(job: tuple[Any, ...]) -> tuple[tuple[int, int, int, int], dict[str, Any]]:
    """One window computed against this worker's own open source handle."""

    return job[0], _terrain_window_arrays(_TERRAIN_SOURCE, *job)


def write_terrain_stack(
    source_dem: Path,
    destinations: dict[str, Path],
    *,
    azimuths: tuple[float, ...] = TERRAIN_AZIMUTHS,
    lrm_radii_m: tuple[float, ...] = LRM_RADII_M,
    tpi_radius_m: float = TPI_RADIUS_M,
    tpi_radius_cells: int | None = None,
    workers: int | None = None,
    grid: Path | None = None,
) -> tuple[Path, ...]:
    """Derive the structural terrain stack from one DEM in a single bounded-memory pass.

    With ``grid``, the products are written on that elevation raster's cells and keep only its
    valid cells, while every neighbourhood is read from ``source_dem``, a wider surface on the same
    cell lattice. Cells near the edge of a delivered area then see the real terrain beyond it
    instead of losing every product whose window crosses the edge.

    Every product is computed per block from a halo-padded read, so peak memory follows the block
    size rather than the mosaic: the Buduunkhad DEM is 208 Mpx, which no whole-array derivation
    would survive. The halo is sized to the widest analysis window so a cell near a block edge sees
    the same neighbourhood it would in a whole-array computation.

    The windows are independent, so they are computed across processes and written by this one.
    Three things had to change together for that to be a gain rather than a rearrangement, and on
    the 732 Mpx Nergui Undur mosaic the pass fell from 19.3 minutes to a few:

    * **Submission is bounded.** ``Executor.map`` queues every task and holds each result until it
      is consumed; at 11 MB a window and a writer slower than sixteen workers, that is the whole
      raster in memory.
    * **The intermediates are ZSTD, not DEFLATE.** Compressing fourteen products per window was
      itself most of a single-threaded window's cost, so parallel compute alone would only have
      moved the bottleneck onto the writer. These files are deleted at the end of this function;
      the delivered COGs are DEFLATE as before.
    * **The COG conversions run in parallel too.** They are fourteen independent files and took
      16.5 minutes one after another.
    """

    from contextlib import nullcontext

    import numpy as np
    import rasterio
    from rasterio.windows import Window

    source_dem = Path(source_dem)
    with (
        rasterio.open(source_dem) as source,
        rasterio.open(grid) if grid is not None else nullcontext() as delivered,
        tempfile.TemporaryDirectory(prefix="terrain-stack-") as temp,
    ):
        from mining_pipeline.core.terrain.global_dem import validate_terrain_source

        # Verify the parent once, rather than rehashing its entire payload for each window.
        validate_terrain_source(source)
        # The gradients (`dem._horn_gradients`) take the row index as pointing south. A rotated
        # or south-up grid would turn every hillshade, aspect and curvature the wrong way round
        # while still looking plausible, so it is refused instead.
        affine = source.transform
        if affine.b != 0 or affine.d != 0 or affine.a <= 0 or affine.e >= 0:
            raise TerrainStackError(
                f"terrain derivatives need a north-up, unrotated grid: {source_dem.name} has "
                f"transform {tuple(affine)[:6]}"
            )
        target = source if delivered is None else delivered
        column0, row0 = (0, 0) if delivered is None else _grid_offset(source, delivered)
        xres, yres = abs(float(source.res[0])), abs(float(source.res[1]))
        cell = (xres + yres) / 2.0
        lrm_px = {r: max(1, int(round(r / cell))) for r in lrm_radii_m}
        tpi_px = tpi_cells(cell, tpi_radius_m, tpi_radius_cells)
        allowed = terrain_stack_keys(azimuths=azimuths, lrm_radii_m=lrm_radii_m)
        unknown = sorted(set(destinations) - set(allowed))
        if unknown:
            raise TerrainStackError(f"unknown terrain derivatives: {unknown}")
        keys = tuple(key for key in allowed if key in destinations)
        if not keys:
            return ()
        # Curvature and the relief windows read one cell size for both axes (a window of
        # radius r metres is r / cell pixels each way); slope, aspect and the hillshades use
        # each axis's own size, so only the former need square cells.
        windowed = sorted(
            key for key in keys if key.startswith(("curvature_", "lrm_")) or key == "tpi"
        )
        if windowed and not math.isclose(xres, yres, rel_tol=1e-9):
            raise TerrainStackError(
                f"{', '.join(windowed)} need square cells; {source_dem.name} has "
                f"{xres} x {yres} m cells"
            )
        halo = terrain_stack_halo_cells(
            keys,
            cell,
            lrm_radii_m=lrm_radii_m,
            tpi_radius_m=tpi_radius_m,
            tpi_radius_cells=tpi_radius_cells,
        )

        profile = target.profile.copy()
        profile.update(driver="GTiff", count=1)
        _apply_tiling(profile, target.width, target.height)
        # ZSTD at its fastest level, because these are scratch: they are read once by the COG
        # conversion below and deleted with the temporary directory. DEFLATE here cost more time
        # than the derivation it was storing.
        scratch = {"compress": "ZSTD", "zstd_level": 1}
        float_profile = dict(profile, dtype="float32", nodata=-9999.0, predictor=3, **scratch)
        shade_profile = dict(profile, dtype="uint8", nodata=0, **scratch)

        windows = [window for _index, window in target.block_windows(1)]
        lrm_items = tuple(lrm_px.items())
        shared = (halo, xres, yres, tuple(azimuths), lrm_items, tpi_px, keys)
        # Each job reads the window's place in the source; the writer maps it back to the grid.
        jobs = [
            ((w.col_off + column0, w.row_off + row0, w.width, w.height), *shared) for w in windows
        ]
        pool_size = min(_worker_count(workers), max(1, len(jobs)))
        from mining_pipeline.core.resource_budget import memory_limited_workers

        largest = max((int(w.width) + 2 * halo) * (int(w.height) + 2 * halo) for w in windows)
        pool_size = memory_limited_workers(pool_size, largest * 96 + 256 * 1024**2)

        plain = {key: Path(temp) / f"{key}.tif" for key in keys}
        handles = {
            key: rasterio.open(
                path,
                "w",
                **(shade_profile if key.startswith("hillshade_") else float_profile),
            )
            for key, path in plain.items()
        }
        valid_counts = dict.fromkeys(keys, 0)
        support_radii = {f"lrm_{int(radius):02d}m": pixels for radius, pixels in lrm_px.items()}
        support_radii["tpi"] = tpi_px
        try:
            for key, handle in handles.items():
                handle.update_tags(
                    source_raster_contract=raster_writers.source_contract(target),
                    terrain_support="complete_neighborhood"
                    if delivered is None
                    else "complete_neighborhood_including_terrain_beyond_the_delivered_cells",
                    support_radius_pixels=support_radii.get(key, 1),
                )
                unit = (
                    "degree"
                    if key in ("slope", "aspect")
                    else "1/m"
                    if key.startswith("curvature_")
                    else "m"
                    if key in ("tpi", "tri", "roughness") or key.startswith("lrm_")
                    else None
                )
                if unit:
                    handle.set_band_unit(1, unit)
            for bounds, arrays in _terrain_windows(source, source_dem, jobs, pool_size):
                column, row, width, height = bounds
                window = Window(column - column0, row - row0, width, height)  # ty: ignore[too-many-positional-arguments]
                outside = None if delivered is None else delivered.read_masks(1, window=window) == 0
                for key, array in arrays.items():
                    if outside is not None:
                        array = np.ma.array(array, mask=np.ma.getmaskarray(array) | outside)
                    raster_writers.write_masked(handles[key], array, window=window)
                    valid_counts[key] += int(array.count())
            for key, handle in handles.items():
                handle.update_tags(valid_output_cells=valid_counts[key])
        finally:
            for handle in handles.values():
                handle.close()

        written = _write_terrain_cogs(keys, plain, destinations, pool_size)
    return written


def _terrain_windows(
    source: Any, source_dem: Path, jobs: list[tuple[Any, ...]], pool_size: int
) -> Iterator[tuple[tuple[int, int, int, int], dict[str, Any]]]:
    """Each window's products, computed in ``pool_size`` processes and yielded for writing.

    At most ``2 * pool_size`` windows are in flight. Without that ceiling the pool outruns the
    writer - compressing fourteen products is slower than deriving them across sixteen cores -
    and every finished result waits in memory until the writer reaches it.
    """

    from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait

    if pool_size <= 1:
        for job in jobs:
            yield job[0], _terrain_window_arrays(source, *job)
        return

    pending: set[Any] = set()
    queue = iter(jobs)
    # Forking after GDAL has opened datasets can inherit locked native mutexes.
    with ProcessPoolExecutor(
        max_workers=pool_size,
        mp_context=get_context("spawn"),
        initializer=_open_terrain_source,
        initargs=(str(source_dem),),
    ) as pool:
        while True:
            while len(pending) < pool_size * 2:
                job = next(queue, None)
                if job is None:
                    break
                pending.add(pool.submit(_terrain_window_job, job))
            if not pending:
                return
            done, pending = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                yield future.result()


def _write_terrain_cogs(
    keys: tuple[str, ...], plain: dict[str, Path], destinations: dict[str, Path], pool_size: int
) -> tuple[Path, ...]:
    """Convert each scratch raster to its delivered COG, all of them at once."""

    from concurrent.futures import ThreadPoolExecutor

    for key in keys:
        destinations[key].parent.mkdir(parents=True, exist_ok=True)
    # Two GDAL threads per file rather than ALL_CPUS: fourteen conversions are already running,
    # and letting each of them claim every core turns the gain into contention.
    calls = [
        (
            plain[key],
            destinations[key],
            None if key.startswith("hillshade_") else "3",
            "2",
        )
        for key in keys
    ]
    if pool_size <= 1 or len(calls) == 1:
        for call in calls:
            _write_terrain_cog(call)
    else:
        # Each call opens distinct files; GDAL releases the GIL. Threads avoid another
        # process pool and its shutdown queue while keeping dataset handles separate.
        with ThreadPoolExecutor(max_workers=min(pool_size, len(calls))) as pool:
            for _ in pool.map(_write_terrain_cog, calls):
                pass
    return tuple(destinations[key] for key in keys)


def _write_terrain_cog(call: tuple[Path, Path, str | None, str]) -> Path:
    source, destination, predictor, num_threads = call
    return raster_writers.write_cog(
        source,
        destination,
        compress="DEFLATE",
        predictor=predictor,
        overview_resampling="AVERAGE",
        num_threads=num_threads,
    )
