"""A small real ``terrain.process`` invocation for tests that need an operation to run end to end."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from rasterio.transform import from_origin

from tests.helpers.rasters import write_raster


def terrain_operation(work: Path, epsg: int, *, name: str = "terrain") -> Path:
    """Write a 20 x 20 GEDTM30 raster, its native terrain spec and an invocation; return the
    invocation's path."""

    rows, columns = np.mgrid[:20, :20]
    raster = work / f"{name}-gedtm30.tif"
    write_raster(
        raster,
        (900.0 + 3.0 * columns + 6.0 * rows).astype("float32"),
        crs=f"EPSG:{epsg}",
        transform=from_origin(314_000, 5_096_000, 30.0, 30.0),
        units="m",
    )
    native = work / f"{name}-native.json"
    native.write_text(
        json.dumps(
            {
                "target_crs": f"EPSG:{epsg}",
                "workers": 1,
                "sources": [
                    {
                        "id": "ground",
                        "path": str(raster),
                        "product_id": "GEDTM30",
                        "declaration": {
                            "product_id": "GEDTM30",
                            "product_version": "test-v1",
                            "source_record_locator": "band 1",
                            "surface_type": "estimated_DTM",
                            "vertical_datum": "EGM2008",
                            "elevation_unit": "m",
                            "native_resolution_m": 30.0,
                        },
                    }
                ],
            }
        ),
        encoding="utf8",
    )
    invocation = work / f"{name}-operation.json"
    invocation.write_text(json.dumps({"source_spec": str(native)}), encoding="utf8")
    return invocation
