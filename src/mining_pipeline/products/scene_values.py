"""The values of a draped data image, carried beside its colours so the 3-D view can say the value
of the cell under the pointer.

A ground image (``scene_compose.ground_image``) holds only colours. Where an image draws a
quantity (a magnetic grid, a satellite index, a zonation surface, a deposit map), its cells'
values ride with it as one grid of the image's own pixels, north row first, so the page reads the
value of the cell holding the point under the pointer, never a value between cells.

Each value is a 16-bit step from the grid's least value (``offset``) in steps of ``step``, the
grid's range over 65,534 steps, so a value read back lies within half a step of the cell's own
(``NO_VALUE`` marks a cell without one); the steps are compressed with zlib's deflate (RFC 1950),
which the browser undoes with its ``DecompressionStream``. A grid whose record would exceed what
one asset of the page may hold (``scene_transport.MAX_SCENE_ASSET_PAYLOAD_BYTES``) is not carried,
so the page never fails for it; its image is then drawn as before, colours only.

A grid drawn on a logarithmic colour scale (a zonation P50) is cut into its steps as the log10 of
its values (``space`` ``log10``, offset and step in log10), so that a step is the same share of
every value, as the scale draws it, and not a fixed amount far coarser than its least values; a
cell not above zero has no logarithm and holds no value. The 3-D view draws such a surface from
these steps (``scene_value_drape``), interpolating them between the cell centres as the sheets
interpolate the log10 (``between_centres.fine``).
"""

from __future__ import annotations

import base64
import zlib
from typing import Any

import numpy as np

from mining_pipeline.core.datasets.scene_transport import MAX_SCENE_ASSET_PAYLOAD_BYTES

#: How the values are written: 16-bit steps, little-endian, deflated.
VALUE_ENCODING = "deflate_uint16"
#: The step that marks a cell without a value.
NO_VALUE = 65535
#: The most steps above the grid's least value: the steps a grid's range is cut into.
LARGEST_STEP = 65534
#: The spaces a grid's steps are cut in: its values, or their log10.
SPACES = ("linear", "log10")
#: Room left in one asset beside the deflated steps for the record's other fields and the
#: script around it.
_ENVELOPE_BYTES = 4096


def value_grid(values: np.ndarray, unit: str, *, space: str = "linear") -> dict[str, Any] | None:
    """``values`` (a 2-D grid, north row first, one cell a pixel of its image; NaN where a cell
    has none) as the record the page reads cell values from, in ``unit``, cut into steps in
    ``space`` (``linear``, or ``log10`` for a grid drawn on a logarithmic scale, where a cell not
    above zero holds none); ``None`` where no cell has a value or the record would not fit one of
    the page's assets."""

    if space not in SPACES:
        raise ValueError(
            f"a value grid is cut into steps of its values or their log10, not {space!r}"
        )
    grid = np.asarray(values, dtype=float)
    if grid.ndim != 2:
        raise ValueError("a value grid is one band of cells")
    if space == "log10":
        with np.errstate(divide="ignore", invalid="ignore"):
            grid = np.where(grid > 0, np.log10(np.where(grid > 0, grid, 1.0)), np.nan)
    held = np.isfinite(grid)
    if not held.any():
        return None
    low, high = float(grid[held].min()), float(grid[held].max())
    # A grid of one value has no range to cut into steps: every cell is its least value.
    step = (high - low) / LARGEST_STEP
    steps = np.full(grid.shape, NO_VALUE, dtype="<u2")
    scaled = (grid[held] - low) / step if step > 0 else np.zeros(int(held.sum()))
    steps[held] = np.clip(np.round(scaled), 0, LARGEST_STEP).astype("<u2")
    data = base64.b64encode(zlib.compress(steps.tobytes(), 6)).decode("ascii")
    if len(data) + _ENVELOPE_BYTES > MAX_SCENE_ASSET_PAYLOAD_BYTES:
        return None
    height, width = grid.shape
    return {
        "encoding": VALUE_ENCODING,
        "width": int(width),
        "height": int(height),
        "offset": low,
        "step": step,
        "unit": str(unit),
        "data": data,
        # A linear record says nothing of its space, as every record written before it did.
        **({"space": space} if space != "linear" else {}),
    }


def read_value_grid(record: dict[str, Any]) -> np.ndarray:
    """The values a record of :func:`value_grid` holds, north row first, NaN where a cell has
    none: each within half a step of the value it was written from (a step of its log10 in the
    ``log10`` space)."""

    if record.get("encoding") != VALUE_ENCODING:
        raise ValueError(f"unknown value grid encoding {record.get('encoding')!r}")
    width, height = int(record["width"]), int(record["height"])
    steps = np.frombuffer(zlib.decompress(base64.b64decode(record["data"])), dtype="<u2")
    if steps.size != width * height:
        raise ValueError("a value grid holds one value for each of its cells")
    grid = record["offset"] + steps.astype(float).reshape(height, width) * record["step"]
    if record.get("space", "linear") == "log10":
        grid = np.power(10.0, grid)
    grid[steps.reshape(height, width) == NO_VALUE] = np.nan
    return grid


def value_summary(record: dict[str, Any] | None) -> dict[str, Any] | None:
    """What the scene's facts say of a ground image's values: their unit, encoding, the step they
    are read to (of their log10 for a record in the ``log10`` space) and the range they span;
    ``None`` for an image that carries none."""

    if not isinstance(record, dict):
        return None
    lowest, highest = record["offset"], record["offset"] + LARGEST_STEP * record["step"]
    if record.get("space", "linear") == "log10":
        return {
            "unit": record["unit"],
            "encoding": record["encoding"],
            "space": "log10",
            "step_log10": record["step"],
            "minimum": 10.0**lowest,
            "maximum": 10.0**highest,
        }
    return {
        "unit": record["unit"],
        "encoding": record["encoding"],
        "step": record["step"],
        "minimum": lowest,
        "maximum": highest,
    }
