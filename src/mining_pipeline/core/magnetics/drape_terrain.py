"""Terrain recovered from a survey that was flown draped over it.

An airborne inversion needs a terrain surface: the mesh has to know where rock stops and air
begins, and a depth quoted without it is a depth below nothing. Where a DEM covers the survey
that is the answer. Where one does not - and at Khetsuu Khutul the drone DEM reaches 11% of the
magnetic survey - the flight itself carries the topography, provided it was flown draped.

The test is whether the clearance is flatter than the ground. A draped survey holds a set height
above terrain, so the clearance is near-constant while the ground beneath it moves through the
full relief; a survey flown at a constant barometric or ellipsoidal height does the opposite, and
its altitude says nothing about the ground. :func:`measure_drape` reports both so the caller can
see which it has rather than assume.

This mirrors what the walking path already does. :func:`core.magnetics.numerical_inversion.ground_inversion_frame`
sets terrain to the GPS altitude less the carried sensor height when no DEM covers the walk; the
airborne case is the same statement with the drape clearance in place of the sensor height, and
the clearance measured from the overlap with a real DEM rather than taken on trust.

**What this surface is not.** It is sampled only where the aircraft flew, so between flight lines
it is interpolation, and its vertical accuracy is the spread of the clearance - tens of metres,
not the centimetres of a photogrammetric DEM. Both are written into the sidecar so that a depth
computed against it carries its own error bar. Where a real DEM is available it always wins.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = ["DrapeMeasurement", "DrapeTerrain", "measure_drape", "write_drape_terrain"]

#: A clearance whose spread exceeds this fraction of the relief beneath it is not a drape: the
#: aircraft was holding a height, not following the ground, and its altitude carries no terrain.
DRAPE_SPREAD_LIMIT = 0.35

#: Spread alone is not enough. Over gentle ground a constant-height flight can hold a clearance
#: whose spread is a modest fraction of the relief, yet its clearance is the terrain upside down:
#: fly level and the clearance falls exactly as the ground rises, a correlation of -1. A drape
#: leaves the clearance indifferent to the ground beneath it, so the correlation must be near zero
#: as well, or the recovered surface would invert the very topography it claims to measure.
DRAPE_CORRELATION_LIMIT = 0.5

#: A clearance steadier than this, in metres, is finer than either a GNSS altitude or a DEM
#: resolves. Its correlation with the ground then measures only rounding (or is undefined when
#: the clearance is exactly constant), so such a flight is the ideal drape and is accepted on its
#: spread alone.
STEADY_CLEARANCE_M = 0.01

#: Default grid cell, metres. Coarser than the flight line spacing would erase the along-line
#: detail; much finer only interpolates between lines and pretends to a resolution not flown.
DEFAULT_CELL_M = 25.0


@dataclass(frozen=True)
class DrapeMeasurement:
    """How steadily the aircraft held its height above the ground, and over what relief."""

    readings: int
    median_clearance_m: float
    spread_m: float
    relief_m: float
    correlation: float
    draped: bool
    reason: str


@dataclass(frozen=True)
class DrapeTerrain:
    """The recovered surface and everything a reader needs to judge it."""

    path: Path
    measurement: DrapeMeasurement
    cell_m: float
    cells_from_reference: int
    cells_from_drape: int
    cells_interpolated: int
    metadata: dict[str, Any]


def _horizontal_epsg(crs) -> int | None:
    """The horizontal EPSG code of a raster, including when it declares a compound CRS.

    A photogrammetric DEM often carries its vertical datum in the file, for example
    ``WGS 84 / UTM zone 46N + Baltic 1977 height``. That compound has no EPSG code of its own, so
    a plain ``to_epsg()`` returns ``None`` and a naive comparison rejects a raster that is in
    exactly the right projection. The horizontal component is what a plan-view comparison needs.
    """

    if crs is None:
        return None
    from pyproj import CRS

    try:
        parsed = CRS.from_user_input(crs.to_wkt() if hasattr(crs, "to_wkt") else crs)
    except Exception:  # noqa: BLE001 - an unparseable CRS is simply unusable here
        return None
    code = parsed.to_epsg()
    if code is not None:
        return int(code)
    for component in parsed.sub_crs_list or ():
        if component.is_projected or component.is_geographic:
            sub = component.to_epsg()
            if sub is not None:
                return int(sub)
    return None


def measure_drape(
    easting, northing, altitude_m, *, reference_dem_paths, target_epsg: int
) -> DrapeMeasurement:
    """Compare flight altitude against a real DEM wherever one covers the survey.

    Returns the clearance and, decisively, whether it is flat enough against the relief beneath it
    to count as a drape. A correlation near zero says the aircraft ignored the ground it was over
    only in the sense that it followed it; a correlation near one says it did not follow it at all.
    """

    import numpy as np
    import rasterio

    from mining_pipeline.core.terrain.terrain_sampling import RasterTerrain

    x = np.asarray(easting, dtype=float)
    y = np.asarray(northing, dtype=float)
    z = np.asarray(altitude_m, dtype=float)
    ground = np.full(x.shape, np.nan, dtype=float)

    for path in [Path(p) for p in reference_dem_paths]:
        if not path.is_file() or np.isfinite(ground).all():
            continue
        with rasterio.open(path) as raster:
            from mining_pipeline.core.terrain.global_dem import validate_terrain_source

            validate_terrain_source(raster)
            if raster.crs is not None and _horizontal_epsg(raster.crs) != target_epsg:
                continue
            left, bottom, right, top = raster.bounds
            inside = np.where(
                (x >= left) & (x <= right) & (y >= bottom) & (y <= top) & ~np.isfinite(ground)
            )[0]
            if inside.size == 0:
                continue
            terrain = RasterTerrain(path, epsg=target_epsg, fallback=np.nan)
            sampled = terrain(x[inside], y[inside])
            sampled[sampled < -500.0] = np.nan
            ground[inside] = sampled

    overlap = np.isfinite(ground) & np.isfinite(z)
    if int(overlap.sum()) < 100:
        return DrapeMeasurement(
            readings=int(overlap.sum()),
            median_clearance_m=float("nan"),
            spread_m=float("nan"),
            relief_m=float("nan"),
            correlation=float("nan"),
            draped=False,
            reason=(
                "no DEM overlaps enough of the flight to measure a clearance; the drape cannot "
                "be confirmed and terrain must come from a real elevation model"
            ),
        )

    clearance = z[overlap] - ground[overlap]
    relief = float(np.nanmax(ground[overlap]) - np.nanmin(ground[overlap]))
    spread = float(np.std(clearance))
    steady = spread <= STEADY_CLEARANCE_M
    correlation = float("nan") if steady else float(np.corrcoef(clearance, ground[overlap])[0, 1])
    draped = bool(
        relief > 0
        and spread < DRAPE_SPREAD_LIMIT * relief
        and (steady or (np.isfinite(correlation) and abs(correlation) < DRAPE_CORRELATION_LIMIT))
    )
    return DrapeMeasurement(
        readings=int(overlap.sum()),
        median_clearance_m=float(np.median(clearance)),
        spread_m=spread,
        relief_m=relief,
        correlation=correlation,
        draped=draped,
        reason=(
            f"clearance spread {spread:.0f} m against {relief:.0f} m of relief beneath the flight"
            if draped
            else f"clearance spread {spread:.0f} m against {relief:.0f} m of relief with a "
            f"clearance-to-terrain correlation of {correlation:+.2f}; the flight held a height "
            "rather than following the ground"
        ),
    )


def _grid_means(x, y, values, *, left, top, cell: float, width: int, height: int):
    """Mean of ``values`` per cell, and the count that produced each."""

    import numpy as np

    columns = np.clip(((x - left) / cell).astype("int64"), 0, width - 1)
    rows = np.clip(((top - y) / cell).astype("int64"), 0, height - 1)
    flat = rows * width + columns
    counts = np.bincount(flat, minlength=width * height).astype(float)
    totals = np.bincount(flat, weights=values, minlength=width * height)
    with np.errstate(invalid="ignore", divide="ignore"):
        means = np.where(counts > 0, totals / counts, np.nan)
    return means.reshape(height, width), counts.reshape(height, width)


def _fill_between(grid, limit_cells: int):
    """Fill the ground between flight lines, out to ``limit_cells``, and no further.

    Terrain is smooth, so the gap between two lines is interpolated linearly across the measured
    cells rather than copied from the nearest one. Nearest-neighbour fill would step the surface
    in blocks the width of the line spacing, and those steps are not in the ground: they would
    enter the mesh as topographic edges and the inversion would answer them with magnetisation.

    Cells outside the measured hull cannot be interpolated, only extended, so they fall back to
    the nearest measurement and stop at the distance limit. Beyond it nothing flew, and inventing
    ground there would put a surface under the inversion that was never observed.
    """

    import numpy as np
    from scipy.interpolate import LinearNDInterpolator
    from scipy.ndimage import distance_transform_edt

    known = np.isfinite(grid)
    if not known.any():
        return grid, np.zeros(grid.shape, dtype=bool)
    distance, (rows, columns) = distance_transform_edt(~known, return_indices=True)
    reachable = (~known) & (distance <= limit_cells)

    filled = grid.copy()
    measured = np.column_stack(np.nonzero(known)).astype(float)
    targets = np.column_stack(np.nonzero(reachable)).astype(float)
    rank = np.linalg.matrix_rank(measured - measured.mean(axis=0)) if len(measured) > 1 else 0
    if rank == 2 and len(targets):
        interpolator = LinearNDInterpolator(measured, grid[known])
        filled[reachable] = interpolator(targets)
    elif rank == 1 and len(targets):
        # Cells measured along one line (a single flight line, or a one-row grid) span no
        # triangle. Between them the ground is interpolated along that line; off it, as outside
        # any hull, it can only be extended from the nearest measurement below.
        direction = measured[-1] - measured[0]
        direction /= np.hypot(*direction)
        along = (measured - measured[0]) @ direction
        order = np.argsort(along)
        offset = targets - measured[0]
        position = offset @ direction
        on_line = (np.abs(offset @ np.array([-direction[1], direction[0]])) < 1e-9) & (
            (position >= along.min()) & (position <= along.max())
        )
        values = np.full(len(targets), np.nan)
        values[on_line] = np.interp(position[on_line], along[order], grid[known][order])
        filled[reachable] = values
    # Outside the hull the interpolator returns nothing; extend from the nearest measurement.
    outstanding = reachable & ~np.isfinite(filled)
    filled[outstanding] = grid[rows[outstanding], columns[outstanding]]
    return filled, reachable


def write_drape_terrain(
    easting,
    northing,
    altitude_m,
    output_path: Path,
    *,
    reference_dem_paths=(),
    target_epsg: int,
    cell_m: float = DEFAULT_CELL_M,
    clearance_m: float | None = None,
    fill_distance_m: float = 150.0,
    nodata: float = -9999.0,
) -> DrapeTerrain:
    """Write a terrain raster recovered from a draped flight, preferring a real DEM where present.

    ``clearance_m`` overrides the measured clearance, which is what a caller does when the survey
    was flown in areas with different clearances and each is handled separately. The reference
    DEMs are resampled onto the same grid and take precedence cell by cell, so the accurate
    surface is used wherever it exists and the recovered one only fills the rest.
    """

    import json

    import numpy as np
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.transform import from_origin
    from rasterio.warp import reproject

    x = np.asarray(easting, dtype=float)
    y = np.asarray(northing, dtype=float)
    z = np.asarray(altitude_m, dtype=float)
    good = np.isfinite(x) & np.isfinite(y) & np.isfinite(z)
    x, y, z = x[good], y[good], z[good]
    if x.size == 0:
        raise ValueError("no finite flight fix was given; terrain cannot be recovered")

    measurement = measure_drape(
        x, y, z, reference_dem_paths=reference_dem_paths, target_epsg=target_epsg
    )
    clearance = clearance_m if clearance_m is not None else measurement.median_clearance_m
    if not np.isfinite(clearance):
        raise ValueError(
            "the drape clearance could not be measured and none was supplied: " + measurement.reason
        )
    if clearance_m is None and not measurement.draped:
        raise ValueError("this survey was not flown draped: " + measurement.reason)

    left = float(np.floor((x.min() - cell_m) / cell_m) * cell_m)
    right = float(np.ceil((x.max() + cell_m) / cell_m) * cell_m)
    bottom = float(np.floor((y.min() - cell_m) / cell_m) * cell_m)
    top = float(np.ceil((y.max() + cell_m) / cell_m) * cell_m)
    width = max(1, int(round((right - left) / cell_m)))
    height = max(1, int(round((top - bottom) / cell_m)))
    transform = from_origin(left, top, cell_m, cell_m)

    recovered, counts = _grid_means(
        x, y, z - clearance, left=left, top=top, cell=cell_m, width=width, height=height
    )
    from_drape = int(np.isfinite(recovered).sum())

    # A real DEM, resampled onto the same grid, wins cell by cell.
    reference = np.full((height, width), np.nan, dtype=float)
    for path in [Path(p) for p in reference_dem_paths]:
        if not path.is_file():
            continue
        with rasterio.open(path) as raster:
            from mining_pipeline.core.terrain.global_dem import validate_terrain_source

            validate_terrain_source(raster)
            if raster.crs is not None and _horizontal_epsg(raster.crs) != target_epsg:
                continue
            block = np.full((height, width), np.nan, dtype=float)
            reproject(
                source=rasterio.band(raster, 1),
                destination=block,
                src_transform=raster.transform,
                src_crs=f"EPSG:{_horizontal_epsg(raster.crs) or target_epsg}",
                dst_transform=transform,
                dst_crs=f"EPSG:{target_epsg}",
                dst_nodata=np.nan,
                resampling=Resampling.average,
            )
            if raster.nodata is not None:
                block[np.isclose(block, raster.nodata)] = np.nan
            take = np.isfinite(block) & ~np.isfinite(reference)
            reference[take] = block[take]

    surface = np.where(np.isfinite(reference), reference, recovered)
    from_reference = int(np.isfinite(reference).sum())
    filled, interpolated = _fill_between(surface, int(round(fill_distance_m / cell_m)))

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    profile = {
        "driver": "GTiff",
        "width": width,
        "height": height,
        "count": 1,
        "dtype": "float32",
        "crs": f"EPSG:{target_epsg}",
        "transform": transform,
        "nodata": nodata,
        "compress": "DEFLATE",
        "predictor": 3,
        "tiled": True,
    }
    with rasterio.open(output_path, "w", **profile) as sink:
        sink.write(np.where(np.isfinite(filled), filled, nodata).astype("float32"), 1)

    metadata = {
        "derived_from": "draped airborne magnetic flight altitudes",
        "clearance_m": float(clearance),
        "clearance_measured": clearance_m is None,
        "vertical_uncertainty_m": float(measurement.spread_m),
        "drape_readings_compared": measurement.readings,
        "drape_relief_m": float(measurement.relief_m),
        "drape_clearance_correlation": float(measurement.correlation),
        "cell_m": float(cell_m),
        "cells_from_reference_dem": from_reference,
        "cells_from_drape": from_drape,
        "cells_interpolated": int(interpolated.sum()),
        "fill_distance_m": float(fill_distance_m),
        "reference_dems": [Path(p).name for p in reference_dem_paths if Path(p).is_file()],
        "caveat": (
            "recovered terrain is sampled only where the aircraft flew; between flight lines it "
            "is interpolation, and its vertical accuracy is the drape spread, not a DEM's"
        ),
    }
    output_path.with_suffix(".json").write_text(
        json.dumps(metadata, indent=2, default=str) + "\n", encoding="utf-8"
    )
    return DrapeTerrain(
        path=output_path,
        measurement=measurement,
        cell_m=float(cell_m),
        cells_from_reference=from_reference,
        cells_from_drape=from_drape,
        cells_interpolated=int(interpolated.sum()),
        metadata=metadata,
    )
