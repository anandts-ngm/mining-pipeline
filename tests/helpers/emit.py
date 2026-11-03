"""Synthetic EMIT L2A reflectance granules on a projected provider grid."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

#: Three visible bands for the essentials context product and one SWIR band, in nanometres.
WAVELENGTHS_NM = (470.0, 550.0, 650.0, 2200.0)
REFLECTANCE = 0.2


def emit_scene(
    path: Path,
    *,
    epsg: int = 32649,
    origin: tuple[float, float] = (600000.0, 5100000.0),
    pixel_m: float = 30.0,
    shape: tuple[int, int] = (2, 2),
    flagged: tuple[tuple[int, int], ...] = (),
) -> dict:
    """Write a reflectance granule whose GLT is the identity, and return its scene declaration.

    ``flagged`` pixels (row, column) carry a nonzero quality flag, so the declared quality mask
    removes them.
    """

    h5py = pytest.importorskip("h5py")
    rows, columns = shape
    path.parent.mkdir(parents=True, exist_ok=True)
    with h5py.File(path, "w") as file:
        file.attrs["spatial_ref"] = f"EPSG:{epsg}"
        file.attrs["geotransform"] = [origin[0], pixel_m, 0.0, origin[1], 0.0, -pixel_m]
        glt_y, glt_x = np.mgrid[1 : rows + 1, 1 : columns + 1]
        file["location/glt_x"] = glt_x
        file["location/glt_y"] = glt_y
        file["reflectance"] = np.full(
            (rows, columns, len(WAVELENGTHS_NM)), REFLECTANCE, dtype="float32"
        )
        file["sensor_band_parameters/wavelengths"] = list(WAVELENGTHS_NM)
        file["sensor_band_parameters/fwhm"] = [10.0] * len(WAVELENGTHS_NM)
        flags = np.zeros(shape, dtype="uint8")
        for row, column in flagged:
            flags[row, column] = 1
        file["quality"] = flags
    return {
        "sensor": "EMIT",
        "product": "L2A",
        "source": str(path),
        "quality": {"source": str(path), "dataset": "quality"},
    }
