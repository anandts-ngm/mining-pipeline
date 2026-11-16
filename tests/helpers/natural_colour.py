"""A stand-in ``remote-sensing.process`` run holding Sentinel-2 natural colour."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from rasterio.transform import from_origin

from tests.helpers.rasters import write_raster

#: The October scene is clear; the September one is cloudy over half its cells.
CLEAR = "S2_L2A_20251011T040629_T49TCM"
CLOUDY = "S2_L2A_20250914T040629_T49TCM"
#: A tan ground's reflectance in bands B4, B3 and B2.
REFLECTANCE = (0.12, 0.09, 0.06)


def satellite_run(
    folder: Path, *, west: float, north: float, cells: int = 40, cell: float = 10.0
) -> Path:
    """A run whose two Sentinel-2 scenes cover ``cells`` by ``cells`` cells of ``cell`` metres in
    EPSG:32649 from (``west``, ``north``), the first four columns holding no value."""

    folder = Path(folder)
    transform = from_origin(west, north, cell, cell)
    layers = []
    for scene, cloudy in ((CLOUDY, cells * cells // 2), (CLEAR, 0)):
        rgb = np.stack([np.full((cells, cells), value, "float32") for value in REFLECTANCE])
        rgb[:, :, :4] = -9999.0
        write_raster(
            folder / scene / "NaturalRGB.tif", rgb, crs="EPSG:32649", transform=transform,
            nodata=-9999.0,
        )  # fmt: skip
        usable = np.ones((cells, cells), dtype="uint8")
        usable.reshape(-1)[:cloudy] = 0
        write_raster(
            folder / scene / "UsablePixelMask.tif", usable, crs="EPSG:32649",
            transform=transform, nodata=255,
        )  # fmt: skip
        layers += [
            {"scene_id": scene, "name": "NaturalRGB", "path": f"{scene}/NaturalRGB.tif",
             "bands": [1, 2, 3], "visible": True},
            {"scene_id": scene, "name": "UsablePixelMask",
             "path": f"{scene}/UsablePixelMask.tif", "bands": [1], "visible": False},
        ]  # fmt: skip
    (folder / "Satellite_Layer_Styles.json").write_text(
        json.dumps({"layers": layers}), encoding="utf-8"
    )
    return folder
