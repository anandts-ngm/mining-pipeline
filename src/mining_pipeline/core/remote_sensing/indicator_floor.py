"""How noisy one grid cell's value of a mineral-system indicator is, and the floor an anomaly
must clear: the support pixel's noise scaled to the cell (``cell_noise``), or the provider's own
uncertainty where it records one and it is larger, and the larger of the indicator's percentile
and its featureless value plus a multiple of that noise (``indicator_floor``).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np


def native_noise(values: np.ndarray, lag: int = 1) -> float:
    """The noise of an indicator on its own pixels: the robust standard deviation of the
    differences between pixels ``lag`` apart horizontally and vertically, over the square root
    of two (the shift-difference estimate of Green et al. 1988).

    Neighbours share most of the ground, so their difference is mostly noise; where the ground
    itself changes between pixels the estimate is too high, never too low, which keeps the floor
    conservative. Exact repeats are left out: nearest-neighbour and GLT resampling copy a pixel
    into its neighbour (22 % of EMIT's neighbours at Nergui Undur), and a copied pair carries
    no noise. NaN where fewer than 30 differences remain.
    """

    values = np.asarray(values, dtype="float64")
    if values.ndim != 2 or min(values.shape) <= lag:
        return math.nan
    differences = np.concatenate(
        [(values[:, lag:] - values[:, :-lag]).ravel(), (values[lag:, :] - values[:-lag, :]).ravel()]
    )
    differences = differences[np.isfinite(differences) & (differences != 0)]
    if differences.size < 30:
        return math.nan
    spread = np.median(np.abs(differences - np.median(differences)))
    return float(1.4826 * spread / math.sqrt(2.0))


#: How much the noise measured on an interpolated product is raised to stand for its support
#: pixels'. Bilinear (or same-size area-average) resampling at an offset t along an axis gives
#: weights t and 1 - t to two support pixels, keeping t^2 + (1 - t)^2 of their noise variance,
#: whose mean over offsets is 2/3; in two dimensions (2/3)^2, so the noise is on average 2/3.
INTERPOLATED_NOISE_FACTOR = 1.5


@dataclass(frozen=True)
class Noise:
    """An indicator's noise: ``pixel``, that of one support pixel of ``support_m`` metres,
    measured on the product's own pixels; ``per_cell``, how many independent support pixels a
    grid cell averages (at least one); and ``cell``, the noise of a grid cell's value."""

    pixel: float
    support_m: float
    per_cell: float

    @property
    def cell(self) -> float:
        return self.pixel / math.sqrt(self.per_cell)


def cell_noise(
    values: np.ndarray, pixel_m: float, support_m: float | None, cell_m: float, *, smoothed: bool
) -> Noise:
    """The noise of an indicator's value in one ``cell_m`` grid cell, from its own pixels
    (``values``, of ``pixel_m``).

    A product's independent unit is its support pixel, the larger of its delivered pixel and
    the band sampling it records (``support_m``); a cell averages (cell / support)^2 of them, so
    its noise is a support pixel's over the square root of that number, and a product delivered
    at 10 m or at 20 m has the same floor. Differences are taken one support pixel apart. A
    ``smoothed`` product was resampled with an interpolating kernel, which mixes the support
    pixels within one support pixel of each delivered pixel, so its differences are taken two
    support pixels apart, where no input is shared, and raised by
    :data:`INTERPOLATED_NOISE_FACTOR`.
    """

    support = (
        max(pixel_m, support_m) if support_m is not None and math.isfinite(support_m) else pixel_m
    )
    step = max(1, math.ceil(support / pixel_m - 1e-6)) if math.isfinite(pixel_m) else 1
    pixel = native_noise(values, 2 * step if smoothed else step)
    if smoothed:
        pixel *= INTERPOLATED_NOISE_FACTOR
    return Noise(pixel, float(support), max(1.0, (cell_m / support) ** 2))


@dataclass
class Floor:
    """An indicator's physical floor: ``featureless`` (or the area median, ``baseline``, where
    the indicator has none or is not read from a surface quantity, ``basis`` saying which) plus
    ``multiple`` times the noise of one grid cell's value: the ``noise`` measured on the image,
    or, cell by cell, the standard deviation the provider's own uncertainty gives the value
    (``provider``, on the grid; none where the provider records none) where that is larger."""

    featureless: float | None
    baseline: float
    noise: Noise
    multiple: float
    basis: str = "featureless value"
    provider: np.ndarray | None = None

    @property
    def value(self) -> float:
        """The floor on the image's noise alone."""

        cell = self.noise.cell
        return self.baseline + self.multiple * cell if math.isfinite(cell) else math.inf

    @property
    def cells(self) -> np.ndarray | float:
        """The floor at each cell, the provider's uncertainty taken where it is the larger; the
        image's floor alone where the provider records none."""

        if self.provider is None:
            return self.value
        noise = np.fmax(self.provider, self.noise.cell)
        return np.where(np.isfinite(noise), self.baseline + self.multiple * noise, math.inf)


def indicator_floor(
    values: np.ndarray,
    featureless: float | None,
    noise: Noise,
    multiple: float,
    *,
    surface: bool = True,
    provider: np.ndarray | None = None,
) -> Floor:
    """The floor of an indicator over its values on the grid. The featureless value holds only
    for an indicator computed from surface reflectance or emissivity (``surface``); otherwise,
    and where it has none, the floor stands on the area median. An indicator whose noise cannot
    be measured has an infinite floor, so it calls nothing anomalous rather than everything,
    except where ``provider`` gives its value's uncertainty."""

    if featureless is not None and surface:
        return Floor(featureless, float(featureless), noise, multiple, provider=provider)
    finite = values[np.isfinite(values)]
    basis = (
        "area median: no featureless value"
        if featureless is None
        else "area median: read from top-of-atmosphere reflectance"
    )
    return Floor(None, float(np.median(finite)), noise, multiple, basis, provider)
