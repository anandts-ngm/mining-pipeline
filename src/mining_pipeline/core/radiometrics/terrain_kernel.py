"""What an airborne gamma-ray reading sees of each cell of the ground surface.

Gamma rays come from the top few tens of centimetres of soil and rock, so the ground is a
surface: a grid of facets, each a plane through its cell centre at the terrain's elevation and
gradient there. A facet of uniform concentration ``c`` and surface area ``dA`` sends the detector
an unscattered flux proportional to

    c * cos(theta) / r**2 * exp(-mu * r) * dA

where ``r`` is the slant range, ``theta`` the angle between the facet's normal and the ray to the
detector, and ``mu`` the attenuation of air at the reading's air density (Minty & Brodie 2016;
Schwarz et al. 1992). The radiance leaving a semi-infinite emitter is the same in every
direction per unit of projected area, which is where the cosine comes from. With the facet's
gradient ``(gx, gy)``, its plan area ``a`` and ``v`` the vector from the facet to the detector,
``cos(theta) * dA / r**2`` is ``a * (v_z - gx v_x - gy v_y) / r**3``, so a steep facet facing the
detector counts its full surface area. A facet facing away (cosine at or below zero) or hidden
behind terrain (the line of sight passes below the ground) sends nothing.

Over flat ground at height ``h`` the integral is ``2 pi E2(mu h)``, the E2 law van der Veeke et
al. (2021) found right at drone heights. The onboard values come from Medusa's calibration for
a detector 80 cm above flat ground (the ``.a`` calibration file), so the kernel is divided by its
flat-ground integral at that height: a detector at the calibration height over an infinite flat
plane of unit concentration then reads one, and the kernel maps ground concentration to the value
the instrument reports at its real position. Cells are kept within a radius of each reading; the
flat-ground integral beyond it (``flat_response`` with a radius) is small at survey heights.

``mu`` here is an effective coefficient: photons scattered in the air still reach the detector
and are counted, so the measured response falls more slowly with height than the narrow-beam
attenuation says. Minty & Brodie fold that build-up into broad-source sensitivities fitted on
calibration flights; this survey has none, so ``calibrate_attenuation`` fits ``mu`` per quantity
on the take-off and landing climbs (``height.climbs``), each climb against its own level, so a
pad's difference from its surroundings does not enter the fit.

A facet close to the detector changes across its own width, and one value at its centre would
be a poor average (at 15 m clearance over 15 m cells the cell below the detector would be wrong
by about a quarter). Facets closer than ``_SUBCELL_FACTOR`` cell widths are therefore averaged
over a grid of points on the facet, finer the closer they are.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

import numba
import numpy as np
import pandas as pd
from scipy import sparse, special

from mining_pipeline.core.radiometrics.gridding import Frame, frame_for

# numba.prange is declared as a class but is a range at run time; typed as such so the loops
# type-check. Numba recognises the same object inside compiled functions.
_prange = cast(Callable[[int], range], numba.prange)

#: A facet whose centre lies within this many of its widths of the detector, in slant range, is
#: averaged over points on it; at most ``_SUBCELL_MAX`` a side.
_SUBCELL_FACTOR = 4.0
_SUBCELL_MAX = 8
#: Narrow-beam mass attenuation of air (NIST XCOM), cm2/g, at the lines each nuclide is measured
#: by. Reported beside the fitted effective coefficients, which scattered photons make smaller.
NARROW_BEAM_CM2_G = {"k40": 0.0525, "u238": 0.0476, "th232": 0.0385}


def flat_response(height_m, mu_per_m, radius_m: float | None = None) -> np.ndarray:
    """Unscattered flux over a flat uniform plane, over ``2 pi`` times its radiance.

    ``E2(mu h)`` for an infinite plane; within ``radius_m`` of the point below the detector the
    flux from beyond, ``(h / R') E2(mu R')`` with ``R'`` the slant range at the radius, is
    taken off.
    """

    height = np.asarray(height_m, dtype=float)
    mu = np.asarray(mu_per_m, dtype=float)
    out = special.expn(2, mu * height)
    if radius_m is not None:
        slant = np.hypot(height, radius_m)
        out = out - height / slant * special.expn(2, mu * slant)
    return out


def calibration_scale(mu_per_m: float, calibration_height_m: float) -> float:
    """The kernel's divisor: the flat-ground integral at the calibration height, ``2 pi E2``."""

    return float(2.0 * math.pi * flat_response(calibration_height_m, mu_per_m))


def relative_response(
    height_m,
    mu_per_m,
    *,
    radius_m: float | None,
    calibration_height_m: float,
    calibration_mu_per_m: float | None = None,
) -> np.ndarray:
    """A reading at ``height_m`` over flat uniform ground relative to one at the calibration height.

    ``mu_per_m`` may be one value per height (each reading's own air density); the calibration
    reading is then in the air ``calibration_mu_per_m`` names, the same for every reading, as
    ``kernel`` divides every reading by ``calibration_scale`` at the reference density's
    coefficient. A single ``mu_per_m`` is its own calibration air. Several with none named are
    refused: taking one reading's air for the calibration would make each reading's response
    depend on which reading came first.
    """

    mu = np.asarray(mu_per_m, dtype=float)
    if calibration_mu_per_m is None:
        if mu.size != 1:
            raise ValueError(
                "relative_response: several attenuations need the calibration air named "
                "(calibration_mu_per_m)"
            )
        calibration_mu_per_m = float(mu.ravel()[0])
    return flat_response(height_m, mu, radius_m) / flat_response(
        calibration_height_m, calibration_mu_per_m
    )


def exponential_equivalent(
    height_m: float, mu_per_m: float, *, radius_m: float | None, step_m: float = 0.5
) -> float:
    """``-d ln(response) / dh`` at ``height_m``: the exponential height coefficient the kernel
    implies there, comparable with ``height.py``'s fitted coefficients."""

    above = flat_response(height_m + step_m, mu_per_m, radius_m)
    below = flat_response(height_m - step_m, mu_per_m, radius_m)
    return float(-(np.log(above) - np.log(below)) / (2 * step_m))


@dataclass(frozen=True)
class Surface:
    """The ground as facets on a north-up grid: row 0 at the north, as ``gridding.Frame``.

    ``elevation`` is in metres; ``slope_x`` and ``slope_y`` are dz/dx (east) and dz/dy (north).
    ``active`` marks the cells that are model parameters, numbered in ``number`` in the order
    of a ``discretize.TensorMesh`` over the frame (x fastest, from the south-west), or -1.
    """

    frame: Frame
    elevation: np.ndarray
    slope_x: np.ndarray
    slope_y: np.ndarray
    active: np.ndarray

    @property
    def number(self) -> np.ndarray:
        order = np.flipud(self.active).ravel()
        number = np.full(order.shape, -1, dtype=np.int64)
        number[order] = np.arange(int(order.sum()))
        return np.flipud(number.reshape(self.active.shape))

    @property
    def cells(self) -> int:
        return int(self.active.sum())

    def mesh(self):
        import discretize

        frame = self.frame
        return discretize.TensorMesh(
            [np.full(frame.columns, frame.cell_m), np.full(frame.rows, frame.cell_m)],
            origin=(frame.west, frame.north - frame.rows * frame.cell_m),
        )

    def mesh_active(self) -> np.ndarray:
        """``active`` in the mesh's cell order."""

        return np.flipud(self.active).ravel()

    def to_grid(self, values: np.ndarray) -> np.ndarray:
        """A model vector (mesh order, active cells) as a north-up grid, NaN elsewhere."""

        out = np.full(self.active.shape, np.nan)
        number = self.number
        out[self.active] = np.asarray(values, dtype=float)[number[self.active]]
        return out

    def sample(self, x, y) -> np.ndarray:
        """Elevation at points, bilinear between cell centres (edge values beyond them)."""

        from scipy import ndimage

        frame = self.frame
        column = (np.asarray(x, dtype=float) - frame.west) / frame.cell_m - 0.5
        row = (frame.north - np.asarray(y, dtype=float)) / frame.cell_m - 0.5
        return ndimage.map_coordinates(self.elevation, [row, column], order=1, mode="nearest")


def frame_around(x, y, cell_m: float, margin_m: float) -> Frame:
    """A north-up frame holding every point and ``margin_m`` around them, edges on cell multiples
    (``gridding.frame_for``)."""

    import geopandas as gpd
    from shapely.geometry import box

    bounds = box(
        float(np.min(x)) - margin_m,
        float(np.min(y)) - margin_m,
        float(np.max(x)) + margin_m,
        float(np.max(y)) + margin_m,
    )
    return frame_for(gpd.GeoSeries([bounds]), cell_m)


def cells_within(frame: Frame, x, y, radius_m: float) -> np.ndarray:
    """Cells whose centre lies within ``radius_m`` of any point, north-up."""

    from scipy.spatial import KDTree

    cx, cy = frame.centres()
    distance, _ = KDTree(np.column_stack((x, y))).query(
        np.column_stack((cx.ravel(), cy.ravel())), distance_upper_bound=radius_m * (1 + 1e-9)
    )
    return np.isfinite(distance).reshape(cx.shape)


def surface(frame: Frame, elevation: np.ndarray, active: np.ndarray) -> Surface:
    """Facets of an elevation grid, with Horn's gradients as the terrain stack takes them
    (``dem._horn_gradients``).

    Horn's 3 x 3 gradient needs every neighbour, so the frame's outer ring has none; a frame
    built by ``frame_around`` with a margin of a cell beyond the kernel radius keeps that ring
    outside every active cell, and it is set level.
    """

    from mining_pipeline.core.terrain.dem import _horn_gradients

    elevation = np.asarray(elevation, dtype=float)
    if not np.isfinite(elevation).all():
        raise ValueError("the terrain does not cover every cell of the inversion frame")
    east, south = _horn_gradients(elevation, frame.cell_m, frame.cell_m)
    # Raster rows run south, so the northward gradient is the negative of Horn's row gradient.
    return Surface(
        frame,
        elevation,
        np.nan_to_num(east, nan=0.0),
        np.nan_to_num(-south, nan=0.0),
        np.asarray(active, dtype=bool),
    )


def flat_surface(frame: Frame, active: np.ndarray) -> Surface:
    """A level plane at zero over the same cells: the flat-earth variant."""

    zero = np.zeros(active.shape)
    return Surface(frame, zero, zero, zero, np.asarray(active, dtype=bool))


def elevation_on_frame(dem_path: Path, frame: Frame, epsg: int) -> np.ndarray:
    """The terrain resampled bilinearly to the frame's cell centres, in metres.

    The stored values are scaled to physical units (GEDTM30 keeps decimetres with a 0.1 scale)
    and a declared elevation unit converted to metres. A compound source CRS is read through its
    horizontal part; the vertical datum is the source's own (the kernel uses only differences).
    """

    import rasterio
    from pyproj import CRS
    from rasterio.enums import Resampling
    from rasterio.vrt import WarpedVRT

    from mining_pipeline.core.spatial.raster_writers import elevation_unit_factor
    from mining_pipeline.core.terrain.global_dem import validate_terrain_source

    with rasterio.open(dem_path) as dataset:
        validate_terrain_source(dataset)
        source = CRS(dataset.crs)
        horizontal = source.sub_crs_list[0] if source.is_compound else source
        with WarpedVRT(
            dataset,
            src_crs=horizontal,
            crs=f"EPSG:{epsg}",
            transform=frame.transform(),
            width=frame.columns,
            height=frame.rows,
            resampling=Resampling.bilinear,
        ) as warped:
            stored = warped.read(1, masked=True).astype(float)
        scale, offset = dataset.scales[0], dataset.offsets[0]
        factor = elevation_unit_factor(dataset)
    return np.ma.filled(stored * scale + offset, np.nan) * factor


@numba.njit(cache=True)
def _bilinear(grid, west, north, cell, x, y):
    rows, columns = grid.shape
    fx = (x - west) / cell - 0.5
    fy = (north - y) / cell - 0.5
    fx = min(max(fx, 0.0), columns - 1.0)
    fy = min(max(fy, 0.0), rows - 1.0)
    c0 = min(int(fx), columns - 2) if columns > 1 else 0
    r0 = min(int(fy), rows - 2) if rows > 1 else 0
    tx = fx - c0
    ty = fy - r0
    c1 = min(c0 + 1, columns - 1)
    r1 = min(r0 + 1, rows - 1)
    top = grid[r0, c0] * (1 - tx) + grid[r0, c1] * tx
    bottom = grid[r1, c0] * (1 - tx) + grid[r1, c1] * tx
    return top * (1 - ty) + bottom * ty


@numba.njit(cache=True)
def _visible(grid, west, north, cell, xc, yc, zc, xd, yd, zd, tolerance):
    """Whether the line of sight from a facet's centre to the detector clears the terrain.

    The ray is sampled every half cell from three quarters of a cell out, so the facet's own
    curvature between cell centres does not hide it from itself.
    """

    dx = xd - xc
    dy = yd - yc
    distance = math.sqrt(dx * dx + dy * dy)
    step = 0.5 * cell
    along = 0.75 * cell
    while along < distance:
        t = along / distance
        ground = _bilinear(grid, west, north, cell, xc + t * dx, yc + t * dy)
        if ground > zc + t * (zd - zc) + tolerance:
            return False
        along += step
    return True


@numba.njit(cache=True)
def _window(x, y, i, west, north, cell, radius, rows, columns):
    """The rows and columns of the cells that may lie within ``radius`` of any of reading
    ``i``'s positions."""

    low_x = x[i, 0]
    high_x = x[i, 0]
    low_y = y[i, 0]
    high_y = y[i, 0]
    for s in range(1, x.shape[1]):
        low_x = min(low_x, x[i, s])
        high_x = max(high_x, x[i, s])
        low_y = min(low_y, y[i, s])
        high_y = max(high_y, y[i, s])
    first_column = max(int(math.floor((low_x - radius - west) / cell)), 0)
    last_column = min(int(math.floor((high_x + radius - west) / cell)) + 1, columns)
    first_row = max(int(math.floor((north - high_y - radius) / cell)), 0)
    last_row = min(int(math.floor((north - low_y + radius) / cell)) + 1, rows)
    return first_row, last_row, first_column, last_column


@numba.njit(cache=True)
def _near(x, y, i, xc, yc, radius):
    """Whether a cell centre lies within ``radius`` of any of reading ``i``'s positions."""

    for s in range(x.shape[1]):
        if (xc - x[i, s]) ** 2 + (yc - y[i, s]) ** 2 <= radius * radius:
            return True
    return False


@numba.njit(parallel=True, cache=True)
def _count(x, y, west, north, cell, number, radius):
    rows, columns = number.shape
    counts = np.zeros(x.shape[0], dtype=np.int64)
    for i in _prange(x.shape[0]):
        first_row, last_row, first_column, last_column = _window(
            x, y, i, west, north, cell, radius, rows, columns
        )
        found = 0
        for row in range(first_row, last_row):
            yc = north - (row + 0.5) * cell
            for column in range(first_column, last_column):
                xc = west + (column + 0.5) * cell
                if number[row, column] >= 0 and _near(x, y, i, xc, yc, radius):
                    found += 1
        counts[i] = found
    return counts


@numba.njit(parallel=True, cache=True)
def _fill(
    x,
    y,
    z,
    density_ratio,
    west,
    north,
    cell,
    elevation,
    slope_x,
    slope_y,
    number,
    radius,
    mu,
    occlusion,
    tolerance,
    offsets,
    columns_out,
    values_out,
    pairs_out,
    hidden_out,
    facing_away_out,
    hidden_weight_out,
    weight_out,
):
    rows, columns = number.shape
    area = cell * cell
    positions = x.shape[1]
    for i in _prange(x.shape[0]):
        first_row, last_row, first_column, last_column = _window(
            x, y, i, west, north, cell, radius, rows, columns
        )
        position = offsets[i]
        part = np.zeros(len(mu))
        for row in range(first_row, last_row):
            yc = north - (row + 0.5) * cell
            for column in range(first_column, last_column):
                xc = west + (column + 0.5) * cell
                if number[row, column] < 0 or not _near(x, y, i, xc, yc, radius):
                    continue
                columns_out[position] = number[row, column]
                zc = elevation[row, column]
                gx = slope_x[row, column]
                gy = slope_y[row, column]
                # A reading sums spectra taken along the track; each of its positions sees the
                # cells within the radius of it and adds its share of the reading.
                for s in range(positions):
                    vx = x[i, s] - xc
                    vy = y[i, s] - yc
                    if vx * vx + vy * vy > radius * radius:
                        continue
                    pairs_out[i] += 1
                    vz = z[i, s] - zc
                    slant = math.sqrt(vx * vx + vy * vy + vz * vz)
                    seen = True
                    if occlusion:
                        seen = _visible(
                            elevation,
                            west,
                            north,
                            cell,
                            xc,
                            yc,
                            zc,
                            x[i, s],
                            y[i, s],
                            z[i, s],
                            tolerance,
                        )
                    for k in range(len(mu)):
                        part[k] = 0.0
                    if slant > 0:
                        points = int(math.ceil(_SUBCELL_FACTOR * cell / slant))
                        points = min(max(points, 1), _SUBCELL_MAX)
                        for a in range(points):
                            offset_x = ((a + 0.5) / points - 0.5) * cell
                            for b in range(points):
                                offset_y = ((b + 0.5) / points - 0.5) * cell
                                px = vx - offset_x
                                py = vy - offset_y
                                pz = z[i, s] - (zc + gx * offset_x + gy * offset_y)
                                facing = pz - gx * px - gy * py
                                if facing <= 0:
                                    continue
                                r = math.sqrt(px * px + py * py + pz * pz)
                                base = facing / (r * r * r) * area / (points * points)
                                for k in range(len(mu)):
                                    part[k] += base * math.exp(-mu[k] * density_ratio[i] * r)
                    # A hidden facet's weight is measured, so the share of the signal the
                    # terrain hides is known, and then left out of the kernel.
                    weight_out[i] += part[0] / positions
                    if not seen:
                        hidden_out[i] += 1
                        hidden_weight_out[i] += part[0] / positions
                    elif part[0] == 0.0:
                        facing_away_out[i] += 1
                    else:
                        for k in range(len(mu)):
                            values_out[position, k] += part[k] / positions
                position += 1


@dataclass(frozen=True)
class Kernel:
    """One sparse sensitivity matrix per attenuation coefficient: readings by active cells."""

    matrices: tuple[sparse.csr_matrix, ...]
    #: The share of (position, cell) pairs within the radius hidden by terrain, and facing away.
    hidden_share: float
    facing_away_share: float
    #: Each reading's share of its unhidden kernel weight (first coefficient) that terrain hides.
    hidden_weight_share: np.ndarray = field(default_factory=lambda: np.zeros(0))


def kernel(
    ground: Surface,
    x,
    y,
    z,
    *,
    mu_per_m,
    density_ratio=None,
    radius_m: float,
    calibration_height_m: float,
    occlusion: bool = True,
    occlusion_tolerance_m: float = 0.5,
) -> Kernel:
    """The sensitivity of each reading at ``(x, y, z)`` to every active cell within ``radius_m``.

    ``x``, ``y`` and ``z`` hold one position per reading, or one row of positions per reading
    (the spectra a reading sums, taken along the track): the reading's row is then the mean of
    its positions' rows, over the cells within ``radius_m`` of any of them. ``mu_per_m`` is one
    or more effective attenuation coefficients at the reference air density; a reading's own is
    scaled by ``density_ratio`` (its air density over the reference). Each matrix is divided by
    its coefficient's flat-ground integral at ``calibration_height_m``.
    """

    x, y, z = (
        np.ascontiguousarray(np.asarray(value, dtype=float).reshape(len(value), -1))
        for value in (x, y, z)
    )
    readings = x.shape[0]
    mu = np.atleast_1d(np.asarray(mu_per_m, dtype=float))
    ratio = (
        np.ones(readings)
        if density_ratio is None
        else np.ascontiguousarray(density_ratio, dtype=float)
    )
    frame = ground.frame
    number = np.ascontiguousarray(ground.number)
    counts = _count(x, y, frame.west, frame.north, frame.cell_m, number, float(radius_m))
    offsets = np.concatenate([[0], np.cumsum(counts)]).astype(np.int64)
    columns = np.zeros(int(offsets[-1]), dtype=np.int64)
    values = np.zeros((int(offsets[-1]), len(mu)))
    pairs = np.zeros(readings, dtype=np.int64)
    hidden = np.zeros(readings, dtype=np.int64)
    facing_away = np.zeros(readings, dtype=np.int64)
    hidden_weight = np.zeros(readings)
    weight = np.zeros(readings)
    _fill(
        x,
        y,
        z,
        ratio,
        frame.west,
        frame.north,
        frame.cell_m,
        np.ascontiguousarray(ground.elevation, dtype=float),
        np.ascontiguousarray(ground.slope_x, dtype=float),
        np.ascontiguousarray(ground.slope_y, dtype=float),
        number,
        float(radius_m),
        mu,
        bool(occlusion),
        float(occlusion_tolerance_m),
        offsets,
        columns,
        values,
        pairs,
        hidden,
        facing_away,
        hidden_weight,
        weight,
    )
    total = max(int(pairs.sum()), 1)
    matrices = []
    for index, coefficient in enumerate(mu):
        matrix = sparse.csr_matrix(
            (
                values[:, index] / calibration_scale(coefficient, calibration_height_m),
                columns,
                offsets,
            ),
            shape=(readings, ground.cells),
        )
        matrix.eliminate_zeros()
        matrices.append(matrix)
    return Kernel(
        tuple(matrices),
        float(hidden.sum()) / total,
        float(facing_away.sum()) / total,
        np.divide(hidden_weight, weight, out=np.zeros(readings), where=weight > 0),
    )


#: The attenuations at which the repeated passes' kernel row sums are computed (one kernel build
#: takes them all); ln(row sum) is interpolated linearly in ln mu between them.
PASS_MU_GRID = tuple(float(value) for value in np.geomspace(2e-4, 2e-2, 25))


def fit_cell_attenuation(
    row_sums: np.ndarray,
    log_values: np.ndarray,
    cells,
    *,
    mu_grid=PASS_MU_GRID,
    samples: int,
    seed: int,
) -> dict:
    """The effective attenuation that makes the kernel follow readings repeated over ground cells.

    ``row_sums`` holds each reading's kernel row sum (its response to uniform ground of unit
    value) at every ``mu_grid`` value. Readings of one cell share their ground, so with each
    cell's level free the differences of ``log_values`` within a cell are what the kernel must
    reproduce: the change of each reading's height and of the ground it sees. The fit
    minimises the within-cell squared residual of ``log_values - ln(row sum)`` over ``ln mu``
    inside the grid; a 5-95% interval comes from resampling cells.
    """

    from scipy.optimize import minimize_scalar

    grid = np.log(np.asarray(mu_grid, dtype=float))
    log_sums = np.log(np.asarray(row_sums, dtype=float))
    log_values = np.asarray(log_values, dtype=float)
    labels, groups = np.unique(np.asarray(cells).astype(str), return_inverse=True)

    def modelled(log_mu: float) -> np.ndarray:
        place = float(np.interp(log_mu, grid, np.arange(len(grid))))
        low = min(int(place), len(grid) - 2)
        weight = place - low
        return (1 - weight) * log_sums[:, low] + weight * log_sums[:, low + 1]

    def centred(values: np.ndarray, index: np.ndarray, local: np.ndarray) -> np.ndarray:
        sums = np.bincount(local, weights=values[index], minlength=len(labels))
        sizes = np.bincount(local, minlength=len(labels))
        return values[index] - (sums / np.maximum(sizes, 1))[local]

    def fit(index: np.ndarray, local: np.ndarray) -> float:
        result = minimize_scalar(
            lambda log_mu: float(np.sum(centred(log_values - modelled(log_mu), index, local) ** 2)),
            bounds=(grid[0], grid[-1]),
            method="bounded",
            options={"xatol": 1e-4},
        )
        return math.exp(float(result.x))

    everything = np.arange(len(log_values))
    mu = fit(everything, groups)
    rng = np.random.default_rng(seed)
    members = [np.flatnonzero(groups == label) for label in range(len(labels))]
    draws = []
    for _ in range(samples):
        picked = rng.integers(0, len(labels), len(labels))
        index = np.concatenate([members[label] for label in picked])
        # Each drawn cell is its own group, so a cell drawn twice keeps two levels.
        local = np.repeat(np.arange(len(picked)), [len(members[label]) for label in picked])
        draws.append(fit(index, local))
    spread = centred(log_values, everything, groups)
    residual = centred(log_values - modelled(math.log(mu)), everything, groups)
    return {
        "mu_per_m": mu,
        "interval": [float(np.percentile(draws, 5)), float(np.percentile(draws, 95))]
        if draws
        else [None, None],
        "cells": len(labels),
        "records": len(log_values),
        "at_grid_edge": bool(math.log(mu) <= grid[0] + 1e-3 or math.log(mu) >= grid[-1] - 1e-3),
        "within_cell_variance_explained": float(1 - np.sum(residual**2) / np.sum(spread**2))
        if np.sum(spread**2) > 0
        else None,
        "residual_rms_ln": float(np.sqrt(np.mean(residual**2))),
    }


def calibrate_attenuation(
    climb_records: pd.DataFrame,
    column: str,
    *,
    window_m: tuple[float, float],
    reference_density: float,
    radius_m: float,
    calibration_height_m: float,
    reference_clearance_m: float,
    samples: int,
    seed: int,
    bounds: tuple[float, float] = (1e-5, 0.05),
    levels_at: float | None = None,
) -> dict:
    """The effective attenuation that makes the flat-ground kernel follow the climbs.

    Each climb's readings within ``window_m`` (laser clearance) are compared with the flat-ground
    response at their clearance and air density, relative to the calibration height. Every climb
    keeps its own level (the mean log residual), so only the shape of the response with height
    fits ``mu``; a 5-95% interval comes from resampling climbs. The level, at ``levels_at`` (the
    attenuation the inversion applies) or else at the fitted ``mu``, is reported against the
    climb's on-ground reading as ``ln(surroundings / pad)``: the ground the detector sees from
    the air against the few metres of pad it sees on the ground. Each climb's value is listed
    with its pad's position (``pads``), and its spread over climbs is the pad-to-surroundings
    spread that judges the take-off spots. ``bins`` gives, by clearance, the mean of each reading
    over its own climb's on-ground reading beside the kernel at the same attenuation as the
    levels. Readings are compared with a calibration reading in the reference density's air.
    """

    from scipy.optimize import minimize_scalar

    empty = {
        "mu_per_m": None,
        "interval": [None, None],
        "climbs": 0,
        "records": 0,
    }
    if climb_records.empty or column not in climb_records:
        return empty
    inside = climb_records[
        climb_records.clearance_m.between(*window_m)
        & np.isfinite(climb_records.air_density_kg_m3)
        & (climb_records[column] > 0)
        & (climb_records[f"{column}_ground"] > 0)
    ]
    if inside.climb.nunique() < 3:
        return {**empty, "climbs": int(inside.climb.nunique())}
    log_values = np.log(inside[column].to_numpy(dtype=float))
    heights = inside.clearance_m.to_numpy(dtype=float)
    ratio = inside.air_density_kg_m3.to_numpy(dtype=float) / reference_density
    ground = np.log(inside[f"{column}_ground"].to_numpy(dtype=float))
    labels, groups = np.unique(inside.climb.to_numpy(), return_inverse=True)

    def residual(mu: float, index: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        model = np.log(
            relative_response(
                heights[index],
                mu * ratio[index],
                radius_m=radius_m,
                calibration_height_m=calibration_height_m,
                calibration_mu_per_m=mu,
            )
        )
        left = log_values[index] - model
        local = groups[index]
        sums = np.bincount(local, weights=left, minlength=len(labels))
        sizes = np.bincount(local, minlength=len(labels))
        level = np.where(sizes > 0, sums / np.maximum(sizes, 1), np.nan)
        return left - level[local], level

    def fit(index: np.ndarray) -> float:
        result = minimize_scalar(
            lambda log_mu: float(np.sum(residual(math.exp(log_mu), index)[0] ** 2)),
            bounds=(math.log(bounds[0]), math.log(bounds[1])),
            method="bounded",
            options={"xatol": 1e-4},
        )
        return math.exp(float(result.x))

    everything = np.arange(len(log_values))
    mu = fit(everything)
    rng = np.random.default_rng(seed)
    members = [np.flatnonzero(groups == label) for label in range(len(labels))]
    draws = []
    for _ in range(samples):
        picked = rng.integers(0, len(labels), len(labels))
        index = np.concatenate([members[label] for label in picked])
        draws.append(fit(index))
    left, _level = residual(mu, everything)
    applied = levels_at or mu
    _left, level = residual(applied, everything)
    sizes = np.array([len(member) for member in members])
    # A climb's on-ground reading is one value repeated on each of its records; averaged per
    # climb, the pad is the climb's own whatever order its records come in.
    pad = level - np.bincount(groups, weights=ground, minlength=len(labels)) / sizes
    pads = [
        {
            "climb": str(label),
            "x": float(np.median(inside.x.to_numpy(dtype=float)[member])),
            "y": float(np.median(inside.y.to_numpy(dtype=float)[member])),
            "ln_surroundings_over_pad": float(value),
        }
        for label, member, value in zip(labels, members, pad, strict=True)
    ]
    bins = []
    for low, high in ((8, 12), (12, 18), (18, 24), (24, 30), (30, 40), (40, 60)):
        chosen = (heights >= low) & (heights < high)
        if chosen.sum() < 3:
            continue
        # Each reading aloft over its own climb's on-ground reading, beside the kernel at the
        # attenuation the pads were levelled at, so both columns describe one attenuation.
        kernel = relative_response(
            heights[chosen],
            applied * ratio[chosen],
            radius_m=radius_m,
            calibration_height_m=calibration_height_m,
            calibration_mu_per_m=applied,
        )
        bins.append(
            {
                "clearance_m": f"{low:g}-{high:g}",
                "records": int(chosen.sum()),
                "measured_relative_to_ground": float(
                    np.mean(np.exp(log_values[chosen] - ground[chosen]))
                ),
                "kernel_relative_to_ground": float(np.mean(kernel * np.exp(pad[groups[chosen]]))),
                "kernel_mu_per_m": float(applied),
            }
        )
    return {
        "mu_per_m": mu,
        "interval": [float(np.percentile(draws, 5)), float(np.percentile(draws, 95))]
        if draws
        else [None, None],
        "climbs": len(labels),
        "records": len(log_values),
        "residual_rms_ln": float(np.sqrt(np.mean(left**2))),
        "exponential_equivalent_at_reference_per_m": exponential_equivalent(
            reference_clearance_m, mu, radius_m=radius_m
        ),
        "relative_response_at_reference": float(
            relative_response(
                reference_clearance_m,
                mu,
                radius_m=radius_m,
                calibration_height_m=calibration_height_m,
            )
        ),
        "pad_to_surroundings": {
            "median_ratio": float(np.exp(np.median(pad))),
            "spread_ln": float(np.std(pad, ddof=1)) if len(pad) > 1 else None,
            "climbs_with_at_least_three_records": int(np.sum(sizes >= 3)),
            "levels_at_mu_per_m": float(levels_at or mu),
            "basis": "each climb's level from the kernel at the attenuation given against its "
            "on-ground reading, ln(surroundings / pad)",
        },
        "pads": pads,
        "bins": bins,
    }
