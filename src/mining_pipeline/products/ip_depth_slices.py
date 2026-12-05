"""Which of a joint 3-D model's depth slices the IP 3-D package draws a page for.

A slice that lies wholly beyond the model's depth of investigation draws only ground the model
does not resolve, the same picture at every depth below it, and a slice whose resolved ground
repeats the slice drawn above it shows a reader nothing new; neither gets a page. The package's
rasters keep both, and the model's record in the package's notes names them and why
(:func:`left_out_words`).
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
#: cells the model resolves at its depth (DOI index at most the model's level) change, in
#: chargeability and in resistivity alike, where a cell changes when its value moves by at least
#: ``REPEAT_SCALE_SHARE`` of the colour scale (in decades for the logarithmic resistivity). A
#: twentieth of the scale is about the smallest step of colour the eye tells apart on these
#: continuous scales, and a page on which four resolved cells in five look as on the page above
#: adds little: judgement, not a published value.
#:
#: Ground beyond the depth of investigation is left out of the comparison. There the model's
#: values are set by its reference model and smoothing, not by the readings (the meaning of the
#: DOI index), and they drift slowly with depth, so counting them, or counting cells that only
#: cross the DOI, kept pages that look alike: Nergui Undur's Khargant model changes on 68 % of its
#: chargeability cells from 200 to 250 m but on 7 % of all its cells where the model resolves
#: them. Judged over resolved ground, from 200 to 250 m its Sant model changes on 6 % of its
#: resolved chargeability cells, its resistivity resolved at neither depth, and its Urtiin Gol
#: model from 150 to 200 m on 16 %, each a page repeating the one above (Urtiin Gol's 250 m
#: slice, 42 % changed from the 150 m page drawn above it, keeps its page); its Zuun and
#: Khargant models change on 20 % and 37 % of their resolved chargeability cells from 200 to
#: 250 m, where a chargeable high weakens, and keep their pages.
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
    colour ``scales`` (by quantity; :data:`REPEAT_CELL_SHARE`), over the cells the model
    resolves at ``depth``. A quantity resolved nowhere at ``depth`` shows nothing new; one
    without its DOI index is judged over every cell both slices hold."""

    own, upper = volume.slices[depth], volume.slices[above]
    for name, index in _QUANTITIES:
        if name not in own or name not in upper:
            return False
        values, previous = read_slice_values(own[name]), read_slice_values(upper[name])
        both = np.isfinite(values) & np.isfinite(previous)
        if values.shape != previous.shape or not both.any():
            return False
        if index in own:
            both &= read_slice_values(own[index]) <= volume.doi_threshold
        moved = np.abs(on_scale(values, scales[name]) - on_scale(previous, scales[name]))
        if both.any() and (moved[both] >= REPEAT_SCALE_SHARE).mean() >= REPEAT_CELL_SHARE:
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
            f"fewer than {REPEAT_CELL_SHARE:.0%} of the cells the model resolves at its depth "
            f"(DOI index at most {volume.doi_threshold:g}) changing by "
            f"{REPEAT_SCALE_SHARE:.0%} of the colour scale, in chargeability and resistivity "
            "alike. Ground beyond the depth of investigation is not compared: there the "
            "model's values follow its reference model and smoothing, not the readings."
        )
    if words:
        many = len(depths) + len(repeated) > 1
        words.append(f"The package's rasters hold {'them' if many else 'it'}.")
    return " ".join(words)
