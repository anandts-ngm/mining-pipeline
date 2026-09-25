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


def _height_reference(source, target):
    """Normalize height units without changing the source vertical datum."""
    import math

    from pyproj import CRS
    from pyproj.crs import CompoundCRS

    axes = source.axis_info
    tags = {"source_crs_wkt": source.to_wkt()}
    if len(axes) == 2:
        if not source.is_projected or any(axis.unit_conversion_factor != 1 for axis in axes):
            raise ValueError("LAS height units are ambiguous without a declared vertical CRS")
        # Legacy metre-based LAS exports omit the vertical CRS; retain that assumption explicitly.
        return (
            1.0,
            target,
            dict(
                tags,
                height_unit_basis="assumed metres from projected CRS; vertical axis not declared",
                vertical_datum="unspecified",
            ),
        )
    if len(axes) != 3 or axes[2].direction != "up":
        raise ValueError("LAS vertical coordinates must declare an upward height axis")
    scale = axes[2].unit_conversion_factor
    if not math.isfinite(scale) or scale <= 0:
        raise ValueError("LAS height unit conversion must be positive and finite")
    vertical = next((part for part in source.sub_crs_list if part.is_vertical), None)
    if vertical is not None:
        authority = vertical.to_authority(min_confidence=100)
        if authority is not None:
            canonical = CRS.from_authority(*authority)
            if canonical == vertical:
                vertical = canonical
        vertical_datum = vertical.datum
        if vertical_datum is None:
            raise ValueError("LAS vertical datum is missing")
        datum = vertical_datum.name
        if scale != 1:
            definition = vertical.to_json_dict()
            definition.pop("id", None)
            definition["datum"] = vertical_datum.to_json_dict()
            definition["datum"].pop("$schema", None)
            definition["name"] = f"{datum} height (m)"
            definition["coordinate_system"]["axis"][0]["unit"] = "metre"
            vertical = CRS(definition)
        output = CompoundCRS(f"{target.name} + {vertical.name}", [target, vertical])
    else:
        if source.geodetic_crs.to_2d() != target.geodetic_crs.to_2d():
            raise ValueError(
                "ellipsoidal height requires the same source and target geodetic datum"
            )
        datum = f"ellipsoidal height: {source.geodetic_crs.datum.name}"
        output = target.to_3d()
    return (
        scale,
        output,
        dict(
            tags,
            height_unit_basis="declared vertical axis",
            source_height_unit=axes[2].unit_name,
            height_scale_to_m=str(scale),
            vertical_datum=datum,
            vertical_operation="unit conversion only; source vertical datum retained",
        ),
    )


def grid_point_cloud(
    cloud: Path,
    *,
    dtm_path: Path,
    dsm_path: Path,
    resolution: float,
    target_epsg: int,
    source_crs: str | None = None,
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
    from pyproj import CRS, Transformer
    from rasterio.transform import from_origin

    cloud = Path(cloud)
    if not np.isfinite(resolution) or resolution <= 0:
        raise ValueError("grid resolution must be positive and finite")
    target = CRS.from_epsg(target_epsg)
    if (
        not target.is_projected
        or len(target.axis_info) != 2
        or any(axis.unit_conversion_factor != 1 for axis in target.axis_info[:2])
    ):
        raise ValueError("target CRS must use two-dimensional projected metre coordinates")
    with laspy.open(cloud) as reader:
        header = reader.header
        declared = header.parse_crs()
        supplied = CRS.from_user_input(source_crs) if source_crs is not None else None
        if declared is not None and supplied is not None and declared != supplied:
            raise ValueError("supplied source CRS conflicts with the LAS header")
        source = declared or supplied
        if source is None:
            raise ValueError("LAS source CRS is missing; a documented source CRS is required")
        height_scale, output_crs, height_tags = _height_reference(source, target)
        transform = Transformer.from_crs(source.to_2d(), target, always_xy=True)
        bounds = transform.transform_bounds(
            *header.mins[:2], *header.maxs[:2], densify_pts=101, errcheck=True
        )
        if not np.isfinite(bounds).all():
            raise ValueError("LAS bounds cannot be transformed into the target CRS")
        left, right = _snapped_bounds(bounds[0], bounds[2], resolution)
        bottom, top = _snapped_bounds(bounds[1], bounds[3], resolution)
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
            z = np.asarray(chunk.z, dtype="float64") * height_scale
            x, y = transform.transform(x, y, errcheck=True)
            if not (np.isfinite(x).all() and np.isfinite(y).all() and np.isfinite(z).all()):
                raise ValueError("LAS coordinates contain nonfinite values")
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
        "crs": output_crs.to_wkt(),
        "transform": from_origin(left, top, resolution, resolution),
        "nodata": nodata,
        "compress": "DEFLATE",
        "predictor": 3,
        "tiled": True,
        "blockxsize": 256,
        "blockysize": 256,
        "GEOTIFF_VERSION": "1.1",
    }
    for path, array in ((dtm_path, dtm), (dsm_path, dsm)):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with rasterio.open(path, "w", **profile) as writer:
            writer.write(array, 1)
            writer.set_band_unit(1, "m")
            writer.update_tags(**height_tags)

    return GridResult(
        point_count=total,
        ground_count=ground_total,
        resolution_m=resolution,
        width=width,
        height=height,
        dtm_filled_cells=int(np.isfinite(lowest_ground).sum()),
        dsm_filled_cells=int(np.isfinite(highest_any).sum()),
    )
