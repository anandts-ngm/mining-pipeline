"""DEM terrain derivatives (hillshade, slope, aspect, D8 flow accumulation).

Pure-numpy implementations (Horn's 3x3 method for gradients) so Phase 02 produces
real terrain layers with no heavy optional dependency. Flow accumulation is a
straightforward D8 (steepest-descent, processed in descending-elevation order, no
depression filling) - good for the foundation; use WhiteboxTools (the ``[dem]``
extra) for large production DEMs.

Operators return masked arrays. Local products require a complete observed
neighborhood; D8 counts are conditional on finite cells in the observed domain.
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np

# Above this many cells the Python D8 loop is too slow; skip with a note instead.
MAX_CELLS_FOR_FLOW = 4_000_000

_NBRS = [(-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)]
_SQRT2 = math.sqrt(2.0)
_NBR_DIST = [_SQRT2, 1.0, _SQRT2, 1.0, 1.0, _SQRT2, 1.0, _SQRT2]


def _elevation(values: np.ndarray) -> np.ndarray:
    return np.ma.masked_invalid(np.ma.asarray(values, dtype="float64")).filled(np.nan)


def _box_sum(values: np.ndarray, radius: int) -> np.ndarray:
    padded = np.pad(values, radius, mode="constant")
    integral = np.pad(padded.cumsum(0).cumsum(1), ((1, 0), (1, 0)))
    rows, cols = values.shape
    size = 2 * radius + 1
    return (
        integral[size : size + rows, size : size + cols]
        - integral[:rows, size : size + cols]
        - integral[size : size + rows, :cols]
        + integral[:rows, :cols]
    )


def neighborhood_support(valid: np.ndarray, radius: int) -> np.ndarray:
    """Complete square support, with outside-raster cells treated as unobserved."""
    if radius < 0:
        raise ValueError("neighborhood radius must be non-negative")
    return _box_sum(np.asarray(valid, dtype=bool), radius) == (2 * radius + 1) ** 2


def _horn_gradients(z: np.ndarray, xres: float, yres: float) -> tuple[np.ndarray, np.ndarray]:
    """Horn's 3x3 gradients where the complete neighborhood is observed."""
    z = _elevation(z)
    supported = neighborhood_support(np.isfinite(z), 1)
    zp = np.pad(z, 1, mode="constant", constant_values=np.nan)
    a, b, c = zp[:-2, :-2], zp[:-2, 1:-1], zp[:-2, 2:]
    d, f = zp[1:-1, :-2], zp[1:-1, 2:]
    g, h, i = zp[2:, :-2], zp[2:, 1:-1], zp[2:, 2:]
    dzdx = ((c + 2 * f + i) - (a + 2 * d + g)) / (8.0 * abs(xres))
    dzdy = ((g + 2 * h + i) - (a + 2 * b + c)) / (8.0 * abs(yres))
    return np.where(supported, dzdx, np.nan), np.where(supported, dzdy, np.nan)


def slope_degrees(
    z: np.ndarray, xres: float, yres: float, z_factor: float = 1.0
) -> np.ma.MaskedArray:
    dzdx, dzdy = _horn_gradients(z, xres, yres)
    rise_run = np.hypot(dzdx, dzdy) * z_factor
    return np.ma.masked_invalid(np.degrees(np.arctan(rise_run)).astype("float32"))


def aspect_degrees(z: np.ndarray, xres: float, yres: float) -> np.ma.MaskedArray:
    """Compass aspect in degrees (0=N, 90=E ...); flat cells -> -1."""
    dzdx, dzdy = _horn_gradients(z, xres, yres)
    aspect = np.degrees(np.arctan2(dzdy, -dzdx))
    aspect = np.where(
        aspect < 0, 90.0 - aspect, np.where(aspect > 90.0, 450.0 - aspect, 90.0 - aspect)
    )
    flat = (dzdx == 0) & (dzdy == 0)
    aspect = np.where(flat, -1.0, aspect)
    return np.ma.masked_invalid(aspect.astype("float32"))


def hillshade(
    z: np.ndarray,
    xres: float,
    yres: float,
    *,
    azimuth: float = 315.0,
    altitude: float = 45.0,
    z_factor: float = 1.0,
) -> np.ma.MaskedArray:
    """Shaded relief (masked 0-255 uint8); dark zero is a valid illumination value."""
    shaded = illumination_cosine(
        z, xres, yres, azimuth=azimuth, altitude=altitude, z_factor=z_factor
    ).filled(np.nan)
    return np.ma.array(
        np.clip(np.nan_to_num(shaded, nan=0.0) * 255.0, 0, 255).astype("uint8"),
        mask=~np.isfinite(shaded),
    )


def illumination_cosine(
    z: np.ndarray,
    xres: float,
    yres: float,
    *,
    azimuth: float,
    altitude: float,
    z_factor: float = 1.0,
) -> np.ma.MaskedArray:
    """Local surface-normal dot solar direction; not a reflectance correction or cast-shadow map."""
    if not (math.isfinite(azimuth) and 0 <= azimuth < 360 and 0 < altitude <= 90):
        raise ValueError("solar azimuth must be [0,360) and altitude (0,90] degrees")
    if not math.isfinite(z_factor) or z_factor <= 0:
        raise ValueError("vertical scale must be finite and positive")
    dzdx, dzdy = _horn_gradients(z, xres, yres)
    dzdx, dzdy = dzdx * z_factor, dzdy * z_factor
    bearing, elevation = math.radians(azimuth), math.radians(altitude)
    # Raster rows increase southward; the upward normal has north component +dz/drow.
    values = (
        (-dzdx * math.sin(bearing) + dzdy * math.cos(bearing)) * math.cos(elevation)
        + math.sin(elevation)
    ) / np.sqrt(1.0 + dzdx**2 + dzdy**2)
    return np.ma.masked_invalid(values)


def flow_accumulation_d8(z: np.ndarray) -> np.ma.MaskedArray:
    """Conditional observed-domain D8 counts, with no routing through missing cells.

    Missing or external terrain contributes nothing to this graph. This does not
    establish real catchment connectivity or completeness, and does not fill sinks.
    """
    rows, cols = z.shape
    zf = _elevation(z)
    valid = np.isfinite(zf)
    acc = valid.astype("float64")
    observed = np.flatnonzero(valid)
    order = observed[np.argsort(zf.flat[observed])[::-1]]
    for flat in order:
        r, c = divmod(int(flat), cols)
        here = zf[r, c]
        best_slope = 0.0
        best: tuple[int, int] | None = None
        for k, (dr, dc) in enumerate(_NBRS):
            rr, cc = r + dr, c + dc
            if 0 <= rr < rows and 0 <= cc < cols and valid[rr, cc] and zf[rr, cc] < here:
                s = (here - zf[rr, cc]) / _NBR_DIST[k]
                if s > best_slope:
                    best_slope = s
                    best = (rr, cc)
        if best is not None:
            acc[best] += acc[r, c]
    return np.ma.array(acc.astype("float32"), mask=~valid)


def terrain_ruggedness_index(z: np.ndarray) -> np.ma.MaskedArray:
    """Riley (1999) Terrain Ruggedness Index: sqrt(sum of squared 8-neighbour diffs)."""
    zp = np.pad(_elevation(z), 1, mode="constant", constant_values=np.nan)
    rows, cols = z.shape
    center = zp[1:-1, 1:-1]
    ss = np.zeros_like(center)
    for dr, dc in _NBRS:
        nb = zp[1 + dr : 1 + dr + rows, 1 + dc : 1 + dc + cols]
        ss += (nb - center) ** 2
    return np.ma.masked_invalid(np.sqrt(ss).astype("float32"))


def _box_mean(z: np.ndarray, radius: int) -> np.ma.MaskedArray:
    """Mean over a square window of side ``2 * radius + 1``.

    Uses a summed-area table so cost is independent of the window size: the structural windows the
    methodology asks for reach 100 px at 0.5 m, where a naive per-cell loop is unusable.
    """

    values = _elevation(z)
    valid = np.isfinite(values)
    supported = neighborhood_support(valid, radius)
    # Zero is only an arithmetic placeholder; incomplete windows remain masked.
    total = _box_sum(np.where(valid, values, 0.0), radius)
    return np.ma.array(total / float((2 * radius + 1) ** 2), mask=~supported)


def local_relief(z: np.ndarray, radius: int) -> np.ma.MaskedArray:
    """Elevation minus its neighbourhood mean.

    At a small radius this is the topographic position index; at a larger one the same measure is
    the local relief model, which is why both are computed here. Positive is locally high (ridge,
    scarp crest, resistant outcrop), negative locally low (gully, valley, recessive unit).
    """

    return (_elevation(z) - _box_mean(z, radius)).astype("float32")


def roughness(z: np.ndarray) -> np.ma.MaskedArray:
    """Wilson (2007) roughness: the elevation range across the 3x3 neighbourhood."""

    padded = np.pad(_elevation(z), 1, mode="constant", constant_values=np.nan)
    rows, cols = z.shape
    stack = np.stack(
        [
            padded[1 + dr : 1 + dr + rows, 1 + dc : 1 + dc + cols]
            for dr in (-1, 0, 1)
            for dc in (-1, 0, 1)
        ]
    )
    return np.ma.masked_invalid((stack.max(axis=0) - stack.min(axis=0)).astype("float32"))


def curvature(
    z: np.ndarray, xres: float, yres: float
) -> tuple[np.ma.MaskedArray, np.ma.MaskedArray]:
    """Zevenbergen-Thorne (1987) profile and plan curvature (float32, flat cells -> 0)."""
    cell = (abs(xres) + abs(yres)) / 2.0
    z = _elevation(z)
    supported = neighborhood_support(np.isfinite(z), 1)
    zp = np.pad(z, 1, mode="constant", constant_values=np.nan)
    z1, z2, z3 = zp[:-2, :-2], zp[:-2, 1:-1], zp[:-2, 2:]
    z4, z5, z6 = zp[1:-1, :-2], zp[1:-1, 1:-1], zp[1:-1, 2:]
    z7, z8, z9 = zp[2:, :-2], zp[2:, 1:-1], zp[2:, 2:]
    d = ((z4 + z6) / 2.0 - z5) / cell**2
    e = ((z2 + z8) / 2.0 - z5) / cell**2
    f = (-z1 + z3 + z7 - z9) / (4.0 * cell**2)
    g = (-z4 + z6) / (2.0 * cell)
    h = (z2 - z8) / (2.0 * cell)
    denom = g**2 + h**2
    with np.errstate(divide="ignore", invalid="ignore"):
        prof = np.where(denom > 0, -2.0 * (d * g**2 + e * h**2 + f * g * h) / denom, 0.0)
        plan = np.where(denom > 0, 2.0 * (d * h**2 + e * g**2 - f * g * h) / denom, 0.0)
    return (
        np.ma.array(prof.astype("float32"), mask=~supported),
        np.ma.array(plan.astype("float32"), mask=~supported),
    )


# --------------------------------------------------------------------------- #
# raster IO orchestration
# --------------------------------------------------------------------------- #


def _read_elevation(path: Path):
    import rasterio

    from mining_pipeline.core.spatial.raster_writers import read_elevation, source_contract

    with rasterio.open(path) as ds:
        band = read_elevation(ds).filled(np.nan)
        xres, yres = ds.res
        profile = ds.profile.copy()
        profile["source_raster_contract"] = source_contract(ds)
    return band, xres, yres, profile


def _write_cog(
    path: Path,
    array: np.ndarray,
    base_profile: dict,
    *,
    dtype: str,
    nodata,
    predictor: str | None,
    overview_resampling: str,
    invalid_mask: np.ndarray | None = None,
    unit: str | None = None,
    tags: dict | None = None,
) -> Path:
    """Write ``array`` as a COG. The profile is built **fresh** (crs/transform/size only)
    so a source DEM's compression/predictor can never leak onto a derivative."""
    import tempfile

    import rasterio

    from mining_pipeline.core.spatial import raster_writers

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    prof = {
        k: base_profile[k] for k in ("crs", "transform", "width", "height") if k in base_profile
    }
    prof.update(count=1, dtype=dtype, driver="GTiff", nodata=nodata)
    with tempfile.TemporaryDirectory() as tmp:
        tmpf = Path(tmp) / "deriv.tif"
        out_arr = np.ma.masked_invalid(array)
        if invalid_mask is not None:
            out_arr = np.ma.array(out_arr, mask=np.ma.getmaskarray(out_arr) | invalid_mask)
        with rasterio.open(tmpf, "w", **prof) as ds:
            raster_writers.write_masked(ds, out_arr)
            ds.update_tags(valid_output_cells=int(out_arr.count()), **(tags or {}))
            if unit:
                ds.set_band_unit(1, unit)
            if "source_raster_contract" in base_profile:
                ds.update_tags(source_raster_contract=base_profile["source_raster_contract"])
        raster_writers.write_cog(
            tmpf,
            path,
            compress="DEFLATE",
            predictor=predictor,
            overview_resampling=overview_resampling,
        )
    return path


def derive_terrain(dem_path: Path, outputs: dict[str, Path]) -> tuple[list[Path], list[str]]:
    """Compute terrain derivatives from a (clipped, reprojected) DEM and write COGs.

    ``outputs`` maps derivative keys to destination paths. Supported keys:
    ``hillshade`` (az 315), ``hillshade_az<NNN>`` (e.g. ``hillshade_az045``), ``slope``,
    ``aspect``, ``tri``, ``profile_curvature``, ``plan_curvature``, ``flow``.
    Local derivatives require complete observed neighborhoods. Flow is conditional
    on the observed domain and never routes through missing elevations.
    Returns ``(written_paths, skipped_notes)`` - ``flow`` is skipped (and noted, never
    silently) for DEMs above :data:`MAX_CELLS_FOR_FLOW`.
    """
    z, xres, yres, profile = _read_elevation(dem_path)
    written: list[Path] = []
    skipped: list[str] = []
    _curv: tuple[np.ndarray, np.ndarray] | None = None

    def _float(path: Path, arr: np.ndarray) -> None:
        written.append(
            _write_cog(
                path,
                arr,
                profile,
                dtype="float32",
                nodata=-9999.0,
                predictor="3",
                overview_resampling="AVERAGE",
                tags=(
                    {
                        "flow_domain": "finite_observed_cells",
                        "catchment_completeness": "unknown",
                        "missing_elevation_policy": "no contribution or routing; connectivity unknown",
                        "flow_method": "steepest descent D8; no depression filling",
                        "observed_input_cells": int(np.isfinite(z).sum()),
                    }
                    if key == "flow"
                    else {"terrain_support": "complete_neighborhood", "support_radius_pixels": 1}
                ),
                unit=(
                    "degree"
                    if key in ("slope", "aspect")
                    else "m"
                    if key == "tri"
                    else "1/m"
                    if "curvature" in key
                    else "cell"
                    if key == "flow"
                    else None
                ),
            )
        )

    for key, path in outputs.items():
        if key == "hillshade" or key.startswith("hillshade_az"):
            az = 315.0 if key == "hillshade" else float(key.rsplit("az", 1)[1])
            written.append(
                _write_cog(
                    path,
                    hillshade(z, xres, yres, azimuth=az),
                    profile,
                    dtype="uint8",
                    nodata=0,
                    predictor=None,
                    overview_resampling="NEAREST",
                    tags={"terrain_support": "complete_neighborhood", "support_radius_pixels": 1},
                )
            )
        elif key == "slope":
            _float(path, slope_degrees(z, xres, yres))
        elif key == "aspect":
            _float(path, aspect_degrees(z, xres, yres))
        elif key == "tri":
            _float(path, terrain_ruggedness_index(z))
        elif key in ("profile_curvature", "plan_curvature"):
            if _curv is None:
                _curv = curvature(z, xres, yres)
            _float(path, _curv[0] if key == "profile_curvature" else _curv[1])
        elif key == "flow":
            if z.size <= MAX_CELLS_FOR_FLOW:
                _float(path, flow_accumulation_d8(z))
            else:
                skipped.append(f"flow skipped: {z.size} cells > {MAX_CELLS_FOR_FLOW}")
    return written, skipped
