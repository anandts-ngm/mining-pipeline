"""Embed georeferenced raster displays with their colour scales into existing scenes."""

from __future__ import annotations

import numpy as np
import rasterio

from mining_pipeline.core.magnetics.bodies import _png_data_uri
from mining_pipeline.products import color_ramps
from mining_pipeline.products.ip_evidence import raster_preview


def raster_surface(
    path, *, name, epsg, minimum, maximum, units, ramp="spectral", note="", maximum_size=1600
):
    """Keep raster masks and bounds; the scene and raster must already share a projected CRS."""
    if not np.isfinite([minimum, maximum]).all() or maximum <= minimum:
        raise ValueError("raster display limits must be finite and increasing")
    with rasterio.open(path) as dataset:
        if dataset.crs is None or dataset.crs.to_epsg() != epsg:
            raise ValueError("raster and scene must use the same CRS")
    image, bounds = raster_preview(
        {
            "path": path,
            "minimum": minimum,
            "maximum": maximum,
            "units": units,
            "ramp": ramp,
        },
        maximum_size=maximum_size,
    )
    return {
        "name": name,
        "extent": list(bounds),
        "image": _png_data_uri(np.asarray(image)),
        "legend": {
            "minimum": float(minimum),
            "maximum": float(maximum),
            "units": units,
            "colours": [
                "#" + "".join(f"{int(round(channel * 255)):02x}" for channel in colour)
                for colour in color_ramps.sample_colours(ramp, 16)
            ],
            "note": note,
        },
    }
