"""Data rasters rendered to colour, so a GeoTIFF looks outside QGIS like it does inside it.

Every grid this pipeline writes is a single band of float: susceptibility in SI, a derivative
in nT/m, a slope in degrees. QGIS makes them legible by applying a ramp and a stretch at draw
time, and that styling lives in the project rather than in the file - so the same GeoTIFF
opened in an image viewer, pasted into a report, or sent to somebody without the project is a
flat grey rectangle, and usually a black one, because a float band stretched over the whole
float range has no contrast at all.

This writes the ramp into the pixels: a three-band uint8 GeoTIFF, georeferenced exactly as
its source, with nodata carried as an alpha band so transparent stays transparent. It is a
picture, not data - the values are gone and the original stays beside it - which is why the
stretch that produced it is written into the file's own metadata rather than left implicit.

Which ramp is not a choice made here: ``color_ramps.ROLES`` fixes one ramp per kind of
quantity across the whole project, so a magnitude is spectral wherever it appears and a signed
quantity is diverging, and a reader who has learnt one sheet can read the next.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from mining_pipeline.products import color_ramps

__all__ = [
    "RenderedRaster",
    "image_window",
    "render_rgb",
    "role_for",
]


def image_window(source, window, *, maximum_size=(1600, 1100)):
    """Read a source-map crop as RGB, preserving palette colours and byte intensities."""
    import rasterio
    from PIL import Image
    from rasterio.enums import ColorInterp, Resampling
    from rasterio.windows import Window

    with rasterio.open(source) as dataset:
        region = Window(*window)
        if region.width <= 0 or region.height <= 0 or min(maximum_size) <= 0:
            raise ValueError("image crop and maximum size must be positive")
        region = region.intersection(Window.from_slices((0, dataset.height), (0, dataset.width)))
        scale = min(1, maximum_size[0] / region.width, maximum_size[1] / region.height)
        width, height = max(1, round(region.width * scale)), max(1, round(region.height * scale))
        colour_bands = [
            dataset.colorinterp.index(c) + 1
            for c in (ColorInterp.red, ColorInterp.green, ColorInterp.blue)
            if c in dataset.colorinterp
        ]
        if len(colour_bands) != 3:
            colour_bands = [1, 2, 3] if dataset.count >= 3 else [1]
        data = dataset.read(
            colour_bands,
            window=region,
            out_shape=(len(colour_bands), height, width),
            resampling=Resampling.nearest,
        )
        valid = (
            dataset.dataset_mask(
                window=region, out_shape=(height, width), resampling=Resampling.nearest
            )
            > 0
        )
        valid &= np.all(np.isfinite(data), axis=0)
        if len(colour_bands) == 1 and dataset.colorinterp[0] == ColorInterp.palette:
            palette = dataset.colormap(1)
            lookup = np.zeros((max(palette) + 1, 4), dtype="uint8")
            for code, rgba in palette.items():
                lookup[code] = rgba
            indices = np.where(valid, data[0], 0).astype(int)
            rgba = lookup[indices]
            rgb, alpha = rgba[:, :, :3], rgba[:, :, 3].astype(float) / 255
        else:
            values = np.where(np.isfinite(data), data, 0).astype(float)
            if data.dtype != np.uint8:
                finite = values[:, valid]
                low, high = (
                    (float(finite.min()), float(finite.max())) if finite.size else (0.0, 1.0)
                )
                values = (
                    (values - low) * 255 / (high - low) if high > low else np.full_like(values, 127)
                )
            rgb = np.clip(values, 0, 255).astype("uint8").transpose(1, 2, 0)
            if len(colour_bands) == 1:
                rgb = np.repeat(rgb, 3, axis=2)
            alpha = np.ones((height, width))
        if ColorInterp.alpha in dataset.colorinterp:
            band = dataset.colorinterp.index(ColorInterp.alpha) + 1
            source_alpha = dataset.read(
                band, window=region, out_shape=(height, width), resampling=Resampling.nearest
            )
            limit = (
                np.iinfo(source_alpha.dtype).max
                if np.issubdtype(source_alpha.dtype, np.integer)
                else 1
            )
            alpha *= np.clip(source_alpha.astype(float) / limit, 0, 1)
        alpha *= valid
        # PDFs use a white page; composite source transparency without turning nodata black.
        rgb = np.round(rgb * alpha[:, :, None] + 255 * (1 - alpha[:, :, None])).astype("uint8")
        return Image.fromarray(rgb)


def _token(*words: str) -> str:
    r"""Match a whole acronym in a filename.

    ``\b`` cannot do this: an underscore is a word character, so ``\bdtm\b`` never matches
    ``Drone_DTM_0.5m`` and every terrain product fell through to the default ramp instead.
    The boundary that matters in these names is a letter, not a word character.
    """

    return "|".join(rf"(?<![a-z]){word}(?![a-z])" for word in words)


#: Filename fragment -> the kind of quantity it holds, and therefore its ramp. Ordered: the
#: first match wins, so the specific patterns come before the general ones.
_ROLE_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"hillshade|shaded_relief", "hillshade"),
    (r"aspect", "direction"),
    # Upward continuation is the residual field carried to height - still a signed field,
    # not a magnitude. Rendered as one it came out all-negative on a spectral ramp, which
    # reads as "weak everywhere" rather than as a polarity map.
    (
        r"reduced_to_pole|residual_tmi|first_vertical_derivative|tilt_derivative|upward",
        "signed",
    ),
    (rf"curvature|local_relief|topographic_position|{_token('lrm', 'tpi')}", "signed"),
    (r"remanent|induced", "signed"),
    (r"analytic_signal|horizontal_gradient|amplitude|susceptibility", "magnitude"),
    (rf"slope|roughness|{_token('tri')}", "magnitude"),
    (rf"elevation|terrain|{_token('dtm', 'dsm', 'dem')}", "elevation"),
)

#: Percentile stretch. A magnetic grid has outliers by construction - a pick is an outlier -
#: and stretching to the true min/max hands the whole ramp to a handful of pixels.
LOW_PERCENTILE = 2.0
HIGH_PERCENTILE = 98.0


@dataclass(frozen=True)
class RenderedRaster:
    """One rendered picture and the stretch that made it."""

    path: Path
    source: Path
    role: str
    ramp: str
    minimum: float
    maximum: float
    width: int
    height: int
    transparent_pixels: int


def role_for(path: str | Path) -> str:
    """The quantity kind a raster holds, from its name; ``magnitude`` when nothing matches."""

    name = Path(path).name.casefold()
    for pattern, role in _ROLE_PATTERNS:
        if re.search(pattern, name):
            return role
    return "magnitude"


def _limits(values: np.ndarray, role: str) -> tuple[float, float]:
    """The stretch: symmetric about zero for a signed quantity, percentile otherwise.

    A diverging ramp only reads correctly when its midpoint is zero. Stretching a signed
    grid to its own 2nd and 98th percentiles puts the colour break at whatever the data's
    middle happens to be, which draws a polarity boundary that is not there.
    """

    finite = values[np.isfinite(values)]
    if finite.size == 0:
        return (0.0, 1.0)
    low = float(np.percentile(finite, LOW_PERCENTILE))
    high = float(np.percentile(finite, HIGH_PERCENTILE))
    if role == "signed":
        bound = max(abs(low), abs(high))
        if bound <= 0:
            bound = 1.0
        return (-bound, bound)
    if role == "direction":
        # Aspect is a compass bearing; its range is the circle, not its own percentiles.
        return (0.0, 360.0)
    if high <= low:
        high = low + (abs(low) or 1.0) * 1e-6
    return (low, high)


def render_rgb(
    source: str | Path,
    destination: str | Path,
    *,
    role: str | None = None,
    minimum: float | None = None,
    maximum: float | None = None,
    band: int = 1,
    target_cell_m: float | None = None,
) -> RenderedRaster:
    """Write ``source``'s band as a colour GeoTIFF with the project's ramp for its quantity.

    ``target_cell_m`` resamples to a finer cell before colouring. It adds no information -
    an inversion slice on a 25 m mesh knows nothing at 5 m - but an 84 x 84 pixel image is
    unusable in a report or on a screen, and the alternative is somebody enlarging it in Word
    with nearest-neighbour and getting blocks. The values are interpolated first and coloured
    second: interpolating the colours instead would invent hues that are nowhere on the ramp,
    which on a rainbow reads as a value that was never measured. Both cells go in the tags.
    """

    import rasterio
    from rasterio.enums import ColorInterp, Resampling
    from rasterio.warp import reproject

    source = Path(source)
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    role = role or role_for(source)
    ramp = color_ramps.ROLES.get(role, "spectral") if role != "hillshade" else "greyscale"

    with rasterio.open(source) as reader:
        values = reader.read(band, masked=True).astype("float32").filled(np.nan)
        profile = reader.profile
        transform, crs = reader.transform, reader.crs
        native_cell = float(abs(reader.res[0]))
        source_unit = reader.units[band - 1]

    render_cell = native_cell
    if target_cell_m is not None and 0 < float(target_cell_m) < native_cell:
        render_cell = float(target_cell_m)
        scale = native_cell / render_cell
        height = int(round(values.shape[0] * scale))
        width = int(round(values.shape[1] * scale))
        fine = np.full((height, width), np.nan, dtype="float32")
        fine_transform = rasterio.Affine(
            transform.a / scale,
            transform.b,
            transform.c,
            transform.d,
            transform.e / scale,
            transform.f,
        )
        reproject(
            source=values,
            destination=fine,
            src_transform=transform,
            src_crs=crs,
            dst_transform=fine_transform,
            dst_crs=crs,
            # Bilinear, not cubic: cubic overshoots at a sharp edge and manufactures values
            # outside the data's own range, which then colour off the end of the stretch.
            resampling=Resampling.bilinear,
            src_nodata=np.nan,
            dst_nodata=np.nan,
        )
        values, transform = fine, fine_transform
        profile.update(width=width, height=height)

    low = minimum if minimum is not None else None
    high = maximum if maximum is not None else None
    if low is None or high is None:
        stretched = _limits(values, role)
        low = stretched[0] if low is None else low
        high = stretched[1] if high is None else high
    if not (math.isfinite(low) and math.isfinite(high)) or high <= low:
        low, high = 0.0, 1.0

    valid = np.isfinite(values)
    position = np.clip((values - low) / (high - low), 0.0, 1.0)
    position = np.where(valid, position, 0.0)

    if role == "hillshade":
        grey = np.round(position * 255.0).astype(np.uint8)
        rgb = np.stack([grey, grey, grey])
    else:
        table = color_ramps.lut(ramp, 256)
        index = np.round(position * 255.0).astype(np.uint8)
        rgb = np.transpose(table[index], (2, 0, 1))

    alpha = np.where(valid, 255, 0).astype(np.uint8)
    profile.update(
        driver="GTiff",
        dtype="uint8",
        count=4,
        nodata=None,
        photometric="RGB",
        alpha="unspecified",
        compress="deflate",
        predictor=2,
        tiled=True,
        blockxsize=512,
        blockysize=512,
        transform=transform,
        crs=crs,
        BIGTIFF="IF_SAFER",
    )
    with rasterio.open(destination, "w", **profile) as writer:
        writer.write(rgb[0], 1)
        writer.write(rgb[1], 2)
        writer.write(rgb[2], 3)
        writer.write(alpha, 4)
        writer.colorinterp = [
            ColorInterp.red,
            ColorInterp.green,
            ColorInterp.blue,
            ColorInterp.alpha,
        ]
        # The picture cannot be turned back into numbers, so it carries what made it.
        writer.update_tags(
            RENDERED_FROM=source.name,
            RENDER_ROLE=role,
            RENDER_RAMP=ramp,
            RENDER_SOURCE_BAND=band,
            RENDER_SOURCE_UNIT=source_unit or "unknown",
            RENDER_MIN=f"{low:.6g}",
            RENDER_MAX=f"{high:.6g}",
            RENDER_STRETCH=(
                f"p{LOW_PERCENTILE:g}-p{HIGH_PERCENTILE:g}"
                if role not in {"signed", "direction"}
                else ("symmetric about zero" if role == "signed" else "full circle")
            ),
            NATIVE_CELL_M=f"{native_cell:.6g}",
            RENDER_CELL_M=f"{render_cell:.6g}",
            RENDER_RESAMPLING=(
                "none"
                if render_cell == native_cell
                else f"bilinear {native_cell:.4g} m -> {render_cell:.4g} m; smoother, not finer"
            ),
            RENDER_NOTE="colour baked in; this is a picture, not data - use the source for values",
        )
    return RenderedRaster(
        path=destination,
        source=source,
        role=role,
        ramp=ramp,
        minimum=float(low),
        maximum=float(high),
        width=int(values.shape[1]),
        height=int(values.shape[0]),
        transparent_pixels=int((~valid).sum()),
    )
