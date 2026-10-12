"""Raster previews and a field atlas for IP reconnaissance evidence and alternatives."""

from __future__ import annotations

import base64
import io
from contextlib import ExitStack

import numpy as np
import rasterio
from PIL import Image
from rasterio.enums import ColorInterp, Resampling

from mining_pipeline.products import color_ramps


def raster_preview(item, *, maximum_size=1600):
    from rasterio.vrt import WarpedVRT

    from mining_pipeline.core.spatial.raster_writers import read_physical, warp_source

    if maximum_size < 1:
        raise ValueError("raster preview size must be positive")
    with ExitStack() as stack:
        source = stack.enter_context(rasterio.open(item["path"]))
        ds = source
        target_crs = item.get("target_crs")
        if target_crs is not None:
            if source.crs is None:
                raise ValueError("raster display reprojection requires a declared source CRS")
            if source.crs != rasterio.crs.CRS.from_user_input(target_crs) or not (
                source.transform.b == 0
                and source.transform.d == 0
                and source.transform.a > 0
                and source.transform.e < 0
            ):
                masked = stack.enter_context(warp_source(source))
                ds = stack.enter_context(
                    WarpedVRT(
                        masked,
                        crs=target_crs,
                        add_alpha=ColorInterp.alpha not in source.colorinterp,
                        resampling=Resampling.nearest,
                    )
                )
        scale = min(1.0, maximum_size / max(ds.width, ds.height))
        shape = (max(1, round(ds.height * scale)), max(1, round(ds.width * scale)))
        read = read_physical if item.get("physical") else lambda dataset, **kw: dataset.read(**kw)
        if item.get("kind") == "rgb":
            bands = tuple(item.get("bands", (1, 2, 3)))
            if len(bands) != 3 or any(band not in source.indexes for band in bands):
                raise ValueError("RGB display requires three available source band indices")
            rgb = read(
                ds,
                indexes=bands,
                out_shape=(3, *shape),
                **({} if item.get("physical") else {"masked": True}),
                resampling=Resampling.nearest,
            )
            valid = ~np.any(np.ma.getmaskarray(rgb), axis=0) & np.isfinite(np.ma.getdata(rgb)).all(
                axis=0
            )
            alpha = np.asarray(valid, dtype="uint8") * np.uint8(255)
            if ColorInterp.alpha in ds.colorinterp:
                source_alpha = ds.read(
                    ds.colorinterp.index(ColorInterp.alpha) + 1,
                    out_shape=shape,
                    resampling=Resampling.nearest,
                )
                alpha = np.minimum(alpha, source_alpha)
            limits = item.get("band_limits")
            if limits:
                if len(limits) != 3:
                    raise ValueError("RGB display limits require three pairs")
                channels = []
                for band, (low, high) in zip(rgb, limits, strict=True):
                    if not np.isfinite([low, high]).all() or high <= low:
                        raise ValueError("raster display limits must be finite and increasing")
                    values = np.nan_to_num((band.filled(np.nan) - low) / (high - low))
                    channels.append(np.clip(np.rint(values * 255), 0, 255).astype("uint8"))
                pixels = np.stack(channels, axis=-1)
            else:
                pixels = rgb.filled(0).transpose(1, 2, 0)
            return Image.fromarray(np.dstack((pixels, alpha))), tuple(ds.bounds)
        band = int(item.get("band", 1))
        if band not in source.indexes:
            raise ValueError("raster display band is unavailable")
        a = read(
            ds,
            indexes=band,
            out_shape=shape,
            **({} if item.get("physical") else {"masked": True}),
            resampling=Resampling.nearest,
        )
        a = a.astype("float64")
        valid = ~np.ma.getmaskarray(a) & np.isfinite(a.filled(np.nan))
        if ColorInterp.alpha in ds.colorinterp:
            valid &= (
                ds.read(
                    ds.colorinterp.index(ColorInterp.alpha) + 1,
                    out_shape=shape,
                    resampling=Resampling.nearest,
                )
                > 0
            )
        declared = item.get("color_scale")
        if declared is not None:
            display = color_ramps.color_scale_from_dict(declared)
        else:
            style = color_ramps.quantity_style(
                item.get("quantity", "magnitude"),
                unit=item.get("units", "unrecorded"),
                signed=True if item.get("ramp") == "diverging" else None,
            )
            if item.get("ramp") is not None:
                from dataclasses import replace

                style = replace(style, ramp=item["ramp"])
            display = color_ramps.resolve_scale(
                style, a, limits=(float(item["minimum"]), float(item["maximum"]))
            )
        normalized = color_ramps.normalize(a, display)
        valid &= ~np.ma.getmaskarray(normalized)
        norm = normalized.filled(0)
        if item.get("kind") == "gray":
            pixels = np.repeat(np.clip(norm * 255, 0, 255).astype("uint8")[..., None], 3, axis=2)
        else:
            pixels = color_ramps.colourize(a, display)[..., :3]
        rgba = np.dstack((pixels, valid.astype("uint8") * 255))
        return Image.fromarray(rgba), tuple(ds.bounds)


def previews(evidence):
    result = []
    for item in evidence["rasters"]:
        if item["group"] == "ASTER calibrated bands":
            continue
        image, bounds = raster_preview(item)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG", optimize=True)
        result.append(
            {
                "name": item["name"],
                "bounds": bounds,
                "uri": "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode(),
                "minimum": item["minimum"],
                "maximum": item["maximum"],
                "units": item["units"],
                "kind": item.get("kind", "pseudocolor"),
                "legend": item.get("legend"),
            }
        )
    return result
