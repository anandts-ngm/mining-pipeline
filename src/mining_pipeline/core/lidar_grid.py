"""Grid a classified point cloud into a terrain and a surface model on one shared grid.

The delivered per-block rasters could not be used together. Each ``dem.tif`` covered two to three
times the area its point cloud spans, so only a quarter to a third of it carried data, and each
``dsm.tif`` arrived at its own resolution - 0.051 m, 0.071 m, 0.100 m across neighbouring blocks -
against a uniform 0.5 m DEM. Their elevations were sound, within about five centimetres of the
ground returns; what was wrong was coverage and gridding, which is not something a downstream
resample can repair. Subtracting one from the other yielded resampling artefacts rather than
object heights.

Deriving both from the cloud fixes that at the source: one resolution, one origin, one extent per
block, chosen here rather than inherited. The clouds already carry the classification that makes
it possible - ground is class 2 - so the terrain model is a selection, not an interpretation.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

#: ASPRS classification for bare-earth returns.
GROUND_CLASS = 2

#: Points are read in chunks so a block's 86 million returns never land in memory at once.
_CHUNK = 4_000_000


@dataclass(frozen=True)
class GridResult:
    """What one block's gridding produced, for the block register and QA/QC."""

    point_count: int
    ground_count: int
    resolution_m: float
    width: int
    height: int
    dtm_filled_cells: int
    dsm_filled_cells: int

    @property
    def dtm_coverage(self) -> float:
        cells = self.width * self.height
        return self.dtm_filled_cells / cells if cells else 0.0

    @property
    def dsm_coverage(self) -> float:
        cells = self.width * self.height
        return self.dsm_filled_cells / cells if cells else 0.0


def _snapped_bounds(minimum: float, maximum: float, resolution: float) -> tuple[float, float]:
    """Expand an extent to whole multiples of the cell size.

    Snapping to the grid rather than to the data means neighbouring blocks share cell edges, so
    the per-block rasters mosaic without resampling and without a half-pixel drift between them.
    """

    import math

    return (
        math.floor(minimum / resolution) * resolution,
        math.ceil(maximum / resolution) * resolution,
    )


def grid_point_cloud(
    cloud: Path,
    *,
    dtm_path: Path,
    dsm_path: Path,
    resolution: float,
    target_epsg: int,
    nodata: float = -9999.0,
) -> GridResult:
    """Write a bare-earth DTM and a surface DSM from one classified cloud, on one grid.

    The DTM takes the lowest ground return in each cell and the DSM the highest return of any
    class, which is the pair that makes ``DSM - DTM`` mean object height. Cells the cloud does not
    reach stay nodata rather than being interpolated: an empty cell is missing data, and filling
    it would invent terrain that was never measured.
    """

    import laspy
    import numpy as np
    import rasterio
    from rasterio.transform import from_origin

    cloud = Path(cloud)
    with laspy.open(cloud) as reader:
        header = reader.header
        left, right = _snapped_bounds(header.mins[0], header.maxs[0], resolution)
        bottom, top = _snapped_bounds(header.mins[1], header.maxs[1], resolution)
        width = max(1, int(round((right - left) / resolution)))
        height = max(1, int(round((top - bottom) / resolution)))

        # Accumulated flat, then reshaped once at the end: ``np.minimum.at`` needs an array it can
        # write through, and a reshaped view is only a view while the base stays contiguous.
        lowest_ground = np.full(height * width, np.inf, dtype="float64")
        highest_any = np.full(height * width, -np.inf, dtype="float64")
        total = ground_total = 0

        for chunk in reader.chunk_iterator(_CHUNK):
            x = np.asarray(chunk.x, dtype="float64")
            y = np.asarray(chunk.y, dtype="float64")
            z = np.asarray(chunk.z, dtype="float64")
            column = np.clip(((x - left) / resolution).astype("int64"), 0, width - 1)
            # Rows run north to south, matching the raster's own orientation.
            row = np.clip(((top - y) / resolution).astype("int64"), 0, height - 1)
            flat = row * width + column
            total += z.size

            np.maximum.at(highest_any, flat, z)

            ground = np.asarray(chunk.classification) == GROUND_CLASS
            if ground.any():
                ground_total += int(ground.sum())
                np.minimum.at(lowest_ground, flat[ground], z[ground])

    shape = (height, width)
    dtm = (
        np.where(np.isfinite(lowest_ground), lowest_ground, nodata).astype("float32").reshape(shape)
    )
    dsm = np.where(np.isfinite(highest_any), highest_any, nodata).astype("float32").reshape(shape)
    profile = {
        "driver": "GTiff",
        "width": width,
        "height": height,
        "count": 1,
        "dtype": "float32",
        "crs": f"EPSG:{target_epsg}",
        "transform": from_origin(left, top, resolution, resolution),
        "nodata": nodata,
        "compress": "DEFLATE",
        "predictor": 3,
        "tiled": True,
        "blockxsize": 256,
        "blockysize": 256,
    }
    for path, array in ((dtm_path, dtm), (dsm_path, dsm)):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with rasterio.open(path, "w", **profile) as writer:
            writer.write(array, 1)

    return GridResult(
        point_count=total,
        ground_count=ground_total,
        resolution_m=resolution,
        width=width,
        height=height,
        dtm_filled_cells=int(np.isfinite(lowest_ground).sum()),
        dsm_filled_cells=int(np.isfinite(highest_any).sum()),
    )
