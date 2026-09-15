"""Build VRT mosaics with relative sources and rebase them for portable delivery."""

from __future__ import annotations

import copy
import math
import os
from collections.abc import Mapping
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


class VrtMosaicError(RuntimeError):
    """A VRT cannot be made portable without losing a declared source."""


def build_vrt_mosaic(sources: tuple[Path, ...], destination: Path) -> VrtResult | None:
    """Write a VRT covering ``sources`` at the finest resolution any of them uses.

    Returns ``None`` when there is nothing to mosaic. Sources must share a CRS, band count and
    dtype; they are the per-block exports of one campaign, so they do.
    """

    import rasterio
    from rasterio.enums import MaskFlags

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
                        any(MaskFlags.per_dataset in flags for flags in reader.mask_flag_enums),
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
        if nodata is not None and not any(item[10] for item in readable):
            ET.SubElement(vrt_band, "NoDataValue").text = f"{nodata:g}"
        for path, bounds, _res, w, h, _c, dt, nd, _crs, blocksize, masked in readable:
            source = ET.SubElement(vrt_band, "ComplexSource", {"resampling": _RESAMPLING})
            try:
                source_name = os.path.relpath(path, destination.parent).replace("\\", "/")
                relative = "1"
            except ValueError:
                source_name = str(path)
                relative = "0"
            name = ET.SubElement(source, "SourceFilename", {"relativeToVRT": relative})
            name.text = source_name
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
            if masked:
                ET.SubElement(source, "UseMaskBand").text = "true"
            elif nd is not None:
                ET.SubElement(source, "NODATA").text = f"{nd:g}"

    if any(item[10] for item in readable):
        mask_band = ET.SubElement(
            ET.SubElement(root, "MaskBand"), "VRTRasterBand", {"dataType": "Byte"}
        )
        for original_source in root.findall("VRTRasterBand[@band='1']/ComplexSource"):
            mask_source = copy.deepcopy(original_source)
            band_node = mask_source.find("SourceBand")
            if band_node is not None:
                band_node.text = "mask,1"
            properties = mask_source.find("SourceProperties")
            if properties is not None:
                properties.set("DataType", "Byte")
            for tag in ("NODATA", "UseMaskBand"):
                for node in mask_source.findall(tag):
                    mask_source.remove(node)
            ET.SubElement(mask_source, "NODATA").text = "0"
            mask_band.append(mask_source)
    ET.indent(root)
    destination.write_bytes(ET.tostring(root, encoding="utf-8", xml_declaration=False))
    return VrtResult(
        path=destination,
        source_count=len(readable),
        resolution_m=resolution,
        width=width,
        height=height,
    )


def copy_vrt_rebased(
    source: Path,
    destination: Path,
    *,
    copied_sources: Mapping[Path, Path],
    require_mapped_sources: bool = True,
) -> Path:
    """Copy a VRT while rebasing its sources onto their curated destinations."""

    source = Path(source).resolve()
    destination = Path(destination)
    try:
        root = ET.parse(source).getroot()
    except (OSError, ET.ParseError) as exc:
        raise VrtMosaicError(f"VRT cannot be parsed: {source}") from exc
    references = list(root.iter("SourceFilename"))
    if not references:
        raise VrtMosaicError(f"VRT has no source files: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    for reference in references:
        raw = (reference.text or "").strip()
        if not raw:
            raise VrtMosaicError(f"VRT has an empty source filename: {source}")
        original = Path(raw)
        if reference.get("relativeToVRT") == "1":
            original = source.parent / original
        original = original.resolve()
        target = copied_sources.get(original)
        if target is None:
            if require_mapped_sources:
                raise VrtMosaicError(f"VRT source has no curated copy: {original}")
            continue
        try:
            relative = os.path.relpath(Path(target).resolve(), destination.parent.resolve())
        except ValueError as exc:
            raise VrtMosaicError(f"VRT source cannot be made relative: {target}") from exc
        reference.text = relative.replace("\\", "/")
        reference.set("relativeToVRT", "1")
    ET.indent(root)
    destination.write_bytes(ET.tostring(root, encoding="utf-8", xml_declaration=False))
    return destination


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
