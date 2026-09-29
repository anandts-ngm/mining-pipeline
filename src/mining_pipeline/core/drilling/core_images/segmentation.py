"""Tiles and visible colour statistics within explicitly selected core regions."""

import numpy as np
from PIL import Image, ImageOps
from scipy import ndimage


def core_mask(image: Image.Image) -> np.ndarray:
    """Remove dark tray connected to crop borders, retaining dark grains within rock."""
    rgb = np.asarray(image.convert("RGB"))
    dark = rgb.max(axis=2) < 80
    edge = np.zeros(dark.shape, bool)
    edge[[0, -1], :] = True
    edge[:, [0, -1]] = True
    exterior = ndimage.binary_propagation(edge & dark, mask=dark)
    return ~exterior


def row_tiles(image: Image.Image, rectangle, *, overlap: float = 0.25):
    if not 0 <= overlap < 1:
        raise ValueError("tile overlap must be within [0, 1)")
    oriented = ImageOps.exif_transpose(image).convert("RGB")
    x0, y0, x1, y1 = rectangle
    if not 0 <= x0 < x1 <= 1 or not 0 <= y0 < y1 <= 1:
        raise ValueError("row rectangle is outside the image")
    width, height = oriented.size
    left, top, right, bottom = (
        round(x0 * width),
        round(y0 * height),
        round(x1 * width),
        round(y1 * height),
    )
    if right - left > bottom - top:
        raise ValueError(
            "tile regions must be vertical; use oriented row crops for horizontal rows"
        )
    size = right - left
    if size < 16:
        return
    stride = max(1, round(size * (1 - overlap)))
    positions = sorted(set(range(top, bottom - size + 1, stride)) | {bottom - size})
    for start in positions:
        bounds = (left, start, right, start + size)
        crop = oriented.crop(bounds)
        mask = core_mask(crop)
        if mask.mean() < 0.3:
            continue
        yield (
            crop,
            mask,
            tuple(v / d for v, d in zip(bounds, (width, height, width, height), strict=True)),
        )


def appearance_metrics(image: Image.Image, mask: np.ndarray) -> dict[str, float]:
    if mask.shape != (image.height, image.width) or not mask.any():
        raise ValueError("appearance metrics require a non-empty aligned core mask")
    hsv = np.asarray(image.convert("HSV"), dtype=float) / 255
    hue, saturation, brightness = hsv[mask].T
    return {
        "core_fraction": float(mask.mean()),
        "orange_brown_fraction": float(
            ((hue >= 0.03) & (hue <= 0.17) & (saturation >= 0.28) & (brightness > 0.2)).mean()
        ),
        "pale_neutral_fraction": float(((saturation < 0.22) & (brightness > 0.5)).mean()),
        "dark_fraction": float((brightness < 0.3).mean()),
        "median_brightness": float(np.median(brightness)),
    }
