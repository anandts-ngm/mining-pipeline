"""What the 3-D view draws of a surface it draws from its values (``scene_value_drape``), computed
as its shader computes it, for tests to compare with the packages' colours and the legend's."""

from __future__ import annotations

import base64
import io

import numpy as np


def ramp(drape: dict) -> np.ndarray:
    """The palette's table the page colours with, ``(256, 3)`` bytes."""

    data = base64.b64decode(drape["value_drape"]["ramp"])
    return np.frombuffer(data, np.uint8).reshape(-1, 3)


def positions(drape: dict, values) -> np.ndarray:
    """Where ``values`` fall on the drape's colour stretch, 0 to 1, as the shader places them."""

    record = drape["value_drape"]
    values = np.asarray(values, dtype=float)
    low, high = record["minimum"], record["maximum"]
    if record["normalization"] == "log":
        with np.errstate(divide="ignore", invalid="ignore"):
            values, low, high = np.log10(values), np.log10(low), np.log10(high)
    return np.clip((values - low) / (high - low), 0.0, 1.0)


def colours_at(drape: dict, values) -> np.ndarray:
    """The colours the page draws ``values`` in: the palette's table read linearly between its
    entries, as the graphics card reads it, in red, green and blue from 0 to 255."""

    table = ramp(drape).astype(float)
    place = positions(drape, values) * (len(table) - 1)
    place = np.nan_to_num(place)
    low = np.floor(place).astype(int)
    high = np.minimum(low + 1, len(table) - 1)
    share = (place - low)[..., None]
    return table[low] * (1 - share) + table[high] * share


def centre_colours(drape: dict) -> np.ndarray:
    """The colour the page draws at each cell centre, a pixel a cell, north row first: the cell's
    value coloured through the palette's table, clear where the cell has none."""

    from mining_pipeline.products.scene_values import read_value_grid

    values = read_value_grid(drape["values"])
    rgb = np.round(colours_at(drape, values)).astype(np.uint8)
    alpha = np.where(np.isfinite(values), 255, 0).astype(np.uint8)
    return np.concatenate((rgb, alpha[..., None]), axis=-1)


def image_of(drape: dict) -> np.ndarray:
    """The colours a ground image draws, a pixel a cell: its picture, or for a surface drawn from
    its values the colours of its cell centres."""

    if "image" not in drape and "value_drape" in drape:
        return centre_colours(drape)
    from PIL import Image

    data = base64.b64decode(drape["image"].split(",", 1)[1])
    return np.asarray(Image.open(io.BytesIO(data)).convert("RGBA"))
