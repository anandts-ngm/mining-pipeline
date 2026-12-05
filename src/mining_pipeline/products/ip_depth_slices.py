"""Which of a joint 3-D model's depth slices the IP 3-D package draws a page for.

A slice that lies wholly beyond the model's depth of investigation draws only ground the model
does not resolve, the same picture at every depth below it, and a slice that repeats the slice
drawn above it shows a reader nothing new; neither gets a page. The package's rasters keep
both, and the model's record in the package's notes names them and why (:func:`left_out_words`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

import numpy as np

from mining_pipeline.products import color_ramps

__all__ = [
    "REPEAT_CELL_SHARE",
    "REPEAT_SCALE_SHARE",
    "beyond_doi",
    "left_out",
    "left_out_words",
    "on_scale",
    "read_slice_values",
    "repeats",
]

#: When a depth slice repeats the slice drawn above it: fewer than ``REPEAT_CELL_SHARE`` of the
#: cells both hold change, in chargeability and in resistivity alike, where a cell changes when
#: its value moves by at least ``REPEAT_SCALE_SHARE`` of the colour scale (in decades for the
#: logarithmic resistivity) or it crosses the model's depth of investigation. A twentieth of the
#: scale is about the smallest step of colour the eye tells apart on these continuous scales,
#: and a page on which four cells in five look as on the page above adds little: judgement, not
#: a published value. From 200 to 250 m, Nergui Undur's Urtiin Gol model changes on 11 % of its
#: chargeability cells and none of its resistivity cells, a page repeating the one above; its
#: Zuun, Sant and Khargant models change on 21 to 68 % of their chargeability cells, where a
#: chargeable high moves or ends.
REPEAT_CELL_SHARE, REPEAT_SCALE_SHARE = 0.2, 0.05
_QUANTITIES = (("chargeability", "doi_ip"), ("resistivity", "doi_dc"))


def read_slice_values(path: Path) -> np.ndarray:
    import rasterio

    with rasterio.open(path) as source:
        return source.read(1, masked=True).astype(float).filled(np.nan)


def beyond_doi(volume, depth: float) -> bool:
    """Whether the volume's slice at ``depth`` lies wholly beyond its depth of investigation:
    no cell of its chargeability or of its resistivity holds a value whose DOI index (IP or DC)
    is at most the model's threshold. A slice without the DOI index of a quantity it draws
    cannot be judged, and keeps its page."""

    held = volume.slices[depth]
    for name, index in _QUANTITIES:
        if index not in held:
            return False
        values = read_slice_values(held[name])
        doi = read_slice_values(held[index])
        if (np.isfinite(values) & (doi <= volume.doi_threshold)).any():
            return False
    return True


def repeats(
    volume, depth: float, above: float, scales: Mapping[str, color_ramps.ColorScale]
) -> bool:
    """Whether the volume's slice at ``depth`` repeats its slice at ``above`` on the model's
    colour ``scales`` (by quantity; :data:`REPEAT_CELL_SHARE`)."""

    own, upper = volume.slices[depth], volume.slices[above]
    for name, index in _QUANTITIES:
        if name not in own or name not in upper:
            return False
        values, previous = read_slice_values(own[name]), read_slice_values(upper[name])
        both = np.isfinite(values) & np.isfinite(previous)
        if values.shape != previous.shape or not both.any():
            return False
        moved = np.abs(on_scale(values, scales[name]) - on_scale(previous, scales[name]))
        moved = moved >= REPEAT_SCALE_SHARE
        if index in own and index in upper:
            level = volume.doi_threshold
            moved |= (read_slice_values(own[index]) <= level) != (
                read_slice_values(upper[index]) <= level
            )
        if moved[both].mean() >= REPEAT_CELL_SHARE:
            return False
    return True


def on_scale(values: np.ndarray, scale: color_ramps.ColorScale) -> np.ndarray:
    """Where ``values`` lie along ``scale``, 0 at its minimum and 1 at its maximum, unclipped."""

    if scale.normalization == "log":
        low, high = np.log10(scale.minimum), np.log10(scale.maximum)
        with np.errstate(divide="ignore", invalid="ignore"):
            return (np.log10(values) - low) / (high - low)
    return (values - scale.minimum) / (scale.maximum - scale.minimum)


def left_out(
    volume, scales: Mapping[str, color_ramps.ColorScale]
) -> tuple[tuple[float, ...], tuple[float, ...]]:
    """The volume's slices beyond its depth of investigation and those, from the top down,
    that repeat the last slice drawn above them."""

    beyond = tuple(depth for depth in volume.slices if beyond_doi(volume, depth))
    repeated, above = [], None
    for depth in sorted(volume.slices):
        if depth in beyond:
            continue
        if above is not None and repeats(volume, depth, above, scales):
            repeated.append(depth)
        else:
            above = depth
    return beyond, tuple(repeated)


def left_out_words(volume, depths: Sequence[float], repeated: Sequence[float] = ()) -> str:
    """The sentences naming a model's depth slices drawn on no page, and why: beyond its depth
    of investigation (``depths``) or repeating the slice drawn above (``repeated``)."""

    def listed(items: Sequence[float]) -> str:
        said = [f"{depth:g}" for depth in items]
        return said[0] if len(said) == 1 else f"{', '.join(said[:-1])} and {said[-1]}"

    words = []
    if depths:
        many = len(depths) > 1
        words.append(
            f"No page draws the slice{'s' if many else ''} at {listed(depths)} m below ground: "
            f"{'they lie' if many else 'it lies'} wholly beyond the model's depth of "
            f"investigation, every cell's DOI index (IP and DC) above {volume.doi_threshold:g}, "
            "so a page would show only ground the model does not resolve."
        )
    if repeated:
        many = len(repeated) > 1
        words.append(
            f"No page draws the slice{'s' if many else ''} at {listed(repeated)} m below "
            f"ground: {'each repeats' if many else 'it repeats'} the slice drawn above it, "
            f"fewer than {REPEAT_CELL_SHARE:.0%} of the cells changing by "
            f"{REPEAT_SCALE_SHARE:.0%} of the colour scale or crossing the depth of "
            "investigation, in chargeability and resistivity alike."
        )
    if words:
        many = len(depths) + len(repeated) > 1
        words.append(f"The package's rasters hold {'them' if many else 'it'}.")
    return " ".join(words)
