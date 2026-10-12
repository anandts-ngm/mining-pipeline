"""Coverage-masked tilt derivative from an existing measured-field grid."""

from __future__ import annotations

import numpy as np
import rasterio
import xarray as xr
from scipy.ndimage import distance_transform_edt

from mining_pipeline.core.magnetics.interpretation import derivative_products
from mining_pipeline.core.spatial.raster_writers import write_index_raster


def tilt_grid(source, destination, *, edge_cells=2):
    if not isinstance(edge_cells, int) or edge_cells < 1:
        raise ValueError("tilt edge exclusion must be a positive integer")
    with rasterio.open(source) as ds:
        from pyproj import CRS

        crs = CRS(ds.crs)
        if not crs.is_projected or any(axis.unit_conversion_factor != 1 for axis in crs.axis_info):
            raise ValueError("tilt requires a projected CRS in metres")
        if ds.transform.b or ds.transform.d or ds.transform.e >= 0:
            raise ValueError("tilt requires a north-up metric raster")
        masked, profile = ds.read(1, masked=True), ds.profile.copy()
        array = masked.filled(np.nan).astype(float)
        valid = np.isfinite(array)
        if valid.sum() < 25 or np.nanstd(array) == 0:
            raise ValueError("magnetic grid has insufficient varying data for tilt")
        nearest = distance_transform_edt(~valid, return_distances=False, return_indices=True)
        filled = array[tuple(nearest)]
        x = ds.transform.c + (np.arange(ds.width) + 0.5) * ds.transform.a
        y = ds.transform.f + (np.arange(ds.height) + 0.5) * ds.transform.e
    grid = xr.DataArray(
        filled[::-1], coords={"northing": y[::-1], "easting": x}, dims=("northing", "easting")
    )
    derived = derivative_products(grid)
    tilt = derived["tilt_derivative"].values[::-1].copy()
    # Explicit padding makes the raster's outer border count as an unsupported edge too.
    distance = distance_transform_edt(np.pad(valid, 1))[1:-1, 1:-1]
    supported = valid & (distance > edge_cells)
    gradient = derived["analytic_signal"].values[::-1]
    supported &= gradient > max(1e-12, float(np.nanmax(gradient)) * 1e-10)
    tilt[~supported] = np.nan
    if not np.isfinite(tilt).any():
        raise ValueError("no tilt pixels remain after coverage-edge exclusion")
    write_index_raster(tilt, profile, destination)
    return {
        "path": str(destination),
        "name": "MagArrow tilt derivative (upward-positive, degrees)",
        "group": "Magnetic derivatives",
        "minimum": -90.0,
        "maximum": 90.0,
        "units": "degrees",
        "visible": True,
        "pixel_m": abs(profile["transform"].a),
        "valid_pixels": int(supported.sum()),
        "notes": f"atan2(dT/dup, horizontal gradient); padded FFT. Nearest valid values fill gaps only for the transform; output retains survey mask with {edge_cells}-cell edge exclusion. Zero contours are contact hypotheses; derivative sign is opposite a downward-positive convention.",
    }
