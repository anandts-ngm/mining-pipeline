"""How clear an EMIT acquisition is over an area, from its own mask, and a quick spectral look.

The mask granule (about 50 MB) is fetched before the reflectance (about 1.8 GB) so that scenes
are chosen by the clear ground they show over the area, not by scene-wide cloud statistics. A
pixel is clear when the mask flags the processing screens on (``EMIT_QUALITY_BANDS``: cloud,
cirrus, water, spacecraft, dilated cloud and the aggregate flag) are all zero.

The spectral look is an optional screening report, not a processed product: over the clear
pixels of the area it gives the median NDVI and, for each declared EMIT absorption feature, the
share of pixels whose three-band continuum depth reaches 2 %, the depth chosen and computed as
the processed feature computes it (``spectral_features.feature_bands``, ``continuum_depth``), so
a pixel without a usable depth (a missing or negative reflectance, a continuum not above zero)
is left out of the share and counted. Dry grass and green vegetation also absorb near 2.3 um,
so a common feature with a high NDVI is not mineral evidence.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.remote_sensing.catalogue import SearchArea
from mining_pipeline.core.remote_sensing.download_specs import (
    EMIT_L2A_FEATURES,
    EMIT_QUALITY_BANDS,
)
from mining_pipeline.core.remote_sensing.spectral_features import continuum_depth, feature_bands

#: EMIT's nominal ground sampling distance. The swath is not resampled, so the area's clear
#: share is the clear pixel count times this pixel's area over the area's own size.
EMIT_PIXEL_M = 60.0
DEPTH_THRESHOLD = 0.02


@dataclass(frozen=True)
class MaskCover:
    mask: str
    pixels_in_area: int
    clear_pixels: int
    clear_of_observed: float | None
    clear_of_area: float


def _clear(handle, area: SearchArea) -> tuple[np.ndarray, np.ndarray]:
    import shapely

    mask = handle["mask"][...]
    inside = shapely.contains_xy(
        area.geometry, handle["location/lon"][...], handle["location/lat"][...]
    )
    flags = [band - 1 for band in EMIT_QUALITY_BANDS]
    return inside, inside & np.all(mask[..., flags] == 0, axis=-1)


def mask_cover(mask: Path, area: SearchArea) -> MaskCover:
    """The share of the area an EMIT L2A MASK granule shows clear."""

    import h5py

    with h5py.File(mask, "r") as handle:
        inside, clear = _clear(handle, area)
    observed, clear_count = int(inside.sum()), int(clear.sum())
    return MaskCover(
        mask=Path(mask).name,
        pixels_in_area=observed,
        clear_pixels=clear_count,
        clear_of_observed=round(clear_count / observed, 4) if observed else None,
        clear_of_area=round(min(1.0, clear_count * EMIT_PIXEL_M**2 / area.area_m2), 4),
    )


def spectral_look(reflectance: Path, mask: Path, area: SearchArea) -> dict[str, Any]:
    """NDVI and absorption-feature occurrence over the clear pixels of the area."""

    import h5py

    with h5py.File(mask, "r") as handle:
        _, clear = _clear(handle, area)
    report: dict[str, Any] = {"reflectance": Path(reflectance).name, "clear_pixels": 0}
    if not clear.any():
        report["note"] = "no clear pixel over the area"
        return report
    rows, columns = np.nonzero(clear)
    top, bottom, left, right = rows.min(), rows.max() + 1, columns.min(), columns.max() + 1
    with h5py.File(reflectance, "r") as handle:
        wavelengths = handle["sensor_band_parameters/wavelengths"][:] / 1000.0
        good = handle["sensor_band_parameters/good_wavelengths"][:].astype(bool)
        cube = handle["reflectance"][top:bottom, left:right, :]
    pixels = cube[clear[top:bottom, left:right]].astype(float)
    pixels = pixels[(pixels[:, good] > -0.01).all(axis=1)]
    report["clear_pixels"] = len(pixels)
    if not len(pixels):
        return report

    def band(micrometres: float) -> int:
        return int(np.argmin(np.abs(wavelengths - micrometres)))

    red, nir = pixels[:, band(0.66)], pixels[:, band(0.86)]
    with np.errstate(divide="ignore", invalid="ignore"):
        ndvi = (nir - red) / (nir + red)
    report["ndvi_median"] = round(float(np.nanmedian(ndvi)), 3)
    report["features"] = []
    for feature in EMIT_L2A_FEATURES:
        entry: dict[str, Any] = {"name": feature["name"], "center_um": feature["center_um"]}
        report["features"].append(entry)
        try:
            (left, centre, right), fraction = feature_bands(wavelengths, good, feature)
        except ValueError:
            entry["note"] = "no good band within the feature's tolerance"
            continue
        depth = continuum_depth(pixels[:, left], pixels[:, centre], pixels[:, right], fraction)
        usable = depth[np.isfinite(depth)]
        entry["pixels_with_depth"] = int(len(usable))
        entry["pixels_without_depth"] = int(len(depth) - len(usable))
        if not len(usable):
            entry["note"] = "no clear pixel has a usable depth"
            continue
        entry["share_at_least_2pct"] = round(float(np.mean(usable >= DEPTH_THRESHOLD)), 4)
        entry["median_depth"] = round(float(np.median(usable)), 4)
    return report
