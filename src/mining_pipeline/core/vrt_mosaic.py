"""A virtual mosaic over per-block rasters, at full source detail and near-zero build cost.

The full-resolution orthomosaic was never built because merging 79 blocks at their delivered
~3.7 cm would decompress 92 GB into a raster around 80 GB that nobody opens. What ships instead is
a 0.10 m preview - honest about being one, but a sixfold decimation, and the wrong thing to look at
when the question is whether a quartz vein reaches the surface.

A VRT answers that without producing pixels. It is an XML file naming the blocks and where each one
sits, so a viewer reads only the tiles currently on screen, at whatever the source holds. Build
cost is the time to read 79 headers.

There is no single native resolution to build it at: the blocks arrive on 47 different grids
between 0.0254 m and 0.0511 m, each processed independently. The mosaic therefore adopts the finest
of them, which upsamples the coarser blocks rather than downsampling the finer ones. Upsampling
adds no information; downsampling would destroy some, and the point of this product is that
nothing is lost.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree as ET

#: Nearest neighbour, so an upsampled block reproduces its own pixels rather than blending them.
_RESAMPLING = "nearest"

_COLOUR_INTERP = ("Red", "Green", "Blue", "Alpha")


@dataclass(frozen=True)
class VrtResult:
    path: Path
    source_count: int
    resolution_m: float
    width: int
    height: int

    @property
    def gigapixels(self) -> float:
        return self.width * self.height / 1e9


def build_vrt_mosaic(sources: tuple[Path, ...], destination: Path) -> VrtResult | None:
    """Write a VRT covering ``sources`` at the finest resolution any of them uses.

    Returns ``None`` when there is nothing to mosaic. Sources must share a CRS, band count and
    dtype; they are the per-block exports of one campaign, so they do.
    """

    import rasterio

    readable = []
    for path in sources:
        try:
            with rasterio.open(path) as reader:
                readable.append(
                    (
                        Path(path),
                        reader.bounds,
                        abs(float(reader.res[0])),
                        reader.width,
                        reader.height,
                        reader.count,
                        reader.dtypes[0],
                        reader.nodata,
                        reader.crs,
                        reader.block_shapes[0],
                    )
                )
        except Exception:  # noqa: BLE001 - an unreadable block is reported by the survey register
            continue
    if not readable:
        return None

    resolution = min(item[2] for item in readable)
    left = min(item[1].left for item in readable)
    right = max(item[1].right for item in readable)
    bottom = min(item[1].bottom for item in readable)
    top = max(item[1].top for item in readable)
    width = max(1, int(math.ceil((right - left) / resolution)))
    height = max(1, int(math.ceil((top - bottom) / resolution)))
    bands, dtype, nodata, crs = readable[0][5], readable[0][6], readable[0][7], readable[0][8]

    root = ET.Element("VRTDataset", {"rasterXSize": str(width), "rasterYSize": str(height)})
    if crs is not None:
        ET.SubElement(root, "SRS").text = crs.to_wkt()
    ET.SubElement(
        root, "GeoTransform"
    ).text = f"{left:.10f}, {resolution:.10f}, 0.0, {top:.10f}, 0.0, {-resolution:.10f}"

    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    for band in range(1, bands + 1):
        vrt_band = ET.SubElement(
            root, "VRTRasterBand", {"dataType": _gdal_type(dtype), "band": str(band)}
        )
        if band <= len(_COLOUR_INTERP):
            ET.SubElement(vrt_band, "ColorInterp").text = _COLOUR_INTERP[band - 1]
        if nodata is not None:
            ET.SubElement(vrt_band, "NoDataValue").text = f"{nodata:g}"
        for path, bounds, _res, w, h, _c, dt, nd, _crs, blocksize in readable:
            source = ET.SubElement(vrt_band, "ComplexSource", {"resampling": _RESAMPLING})
            name = ET.SubElement(source, "SourceFilename", {"relativeToVRT": "0"})
            name.text = str(path)
            ET.SubElement(source, "SourceBand").text = str(band)
            ET.SubElement(
                source,
                "SourceProperties",
                {
                    "RasterXSize": str(w),
                    "RasterYSize": str(h),
                    "DataType": _gdal_type(dt),
                    "BlockXSize": str(blocksize[1] if isinstance(blocksize, tuple) else 256),
                    "BlockYSize": str(blocksize[0] if isinstance(blocksize, tuple) else 256),
                },
            )
            ET.SubElement(
                source, "SrcRect", {"xOff": "0", "yOff": "0", "xSize": str(w), "ySize": str(h)}
            )
            ET.SubElement(
                source,
                "DstRect",
                {
                    "xOff": f"{(bounds.left - left) / resolution:.6f}",
                    "yOff": f"{(top - bounds.top) / resolution:.6f}",
                    "xSize": f"{(bounds.right - bounds.left) / resolution:.6f}",
                    "ySize": f"{(bounds.top - bounds.bottom) / resolution:.6f}",
                },
            )
            if nd is not None:
                ET.SubElement(source, "NODATA").text = f"{nd:g}"

    ET.indent(root)
    destination.write_bytes(ET.tostring(root, encoding="utf-8", xml_declaration=False))
    return VrtResult(
        path=destination,
        source_count=len(readable),
        resolution_m=resolution,
        width=width,
        height=height,
    )


def _gdal_type(dtype: str) -> str:
    return {
        "uint8": "Byte",
        "int8": "Int8",
        "uint16": "UInt16",
        "int16": "Int16",
        "uint32": "UInt32",
        "int32": "Int32",
        "float32": "Float32",
        "float64": "Float64",
    }.get(str(dtype), "Byte")


def worker_count(requested: int | None = None) -> int:
    """Processes to use for per-block work, leaving the machine usable.

    Gridding and warping are per-block and independent, so they scale until disk becomes the
    limit. Two cores are held back because these runs share a machine with whatever else is
    reading the same campaign.
    """

    if requested is not None and requested > 0:
        return requested
    return max(1, min(16, (os.cpu_count() or 2) - 2))
