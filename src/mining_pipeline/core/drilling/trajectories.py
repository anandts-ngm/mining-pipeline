"""Measured-depth trajectories in a metre-based grid; dip is positive down.

One minimum-curvature routine serves measured surveys, the display of logged holes and the
Monte Carlo draws that stand in for surveys a hole never had. A draw is a plausible path, not a
measurement: an unsurveyed hole's position at depth is uncertain, and the draws carry that.
"""

import math
from dataclasses import dataclass

import numpy as np


def _unit_vectors(azimuth_deg, dip_deg):
    azimuth, dip = np.deg2rad(azimuth_deg), np.deg2rad(dip_deg)
    return np.stack(
        (np.cos(dip) * np.sin(azimuth), np.cos(dip) * np.cos(azimuth), -np.sin(dip)), axis=-1
    )


def desurvey(collars, md, azimuth_deg, dip_deg, depths):
    """Minimum curvature for many paths that share station depths.

    ``collars`` is (D, 3); ``md`` is (S,) starting at zero; ``azimuth_deg`` and ``dip_deg`` are
    (D, S). Between stations each path follows the circular arc joining the two directions;
    beyond the last station it continues along the last direction. Returns (D, len(depths), 3).
    """

    origin = np.atleast_2d(np.asarray(collars, dtype=float))
    stations = np.asarray(md, dtype=float)
    directions = _unit_vectors(np.atleast_2d(azimuth_deg), np.atleast_2d(dip_deg))
    requested = np.asarray(depths, dtype=float)
    draws, count = directions.shape[:2]
    lengths = np.diff(stations)
    cosine = np.clip(np.sum(directions[:, :-1] * directions[:, 1:], axis=-1), -1.0, 1.0)
    angles = np.arccos(cosine)
    straight = angles < 1e-8
    safe = np.where(straight, 1.0, angles)
    perpendicular = (directions[:, 1:] - cosine[..., None] * directions[:, :-1]) / np.sin(safe)[
        ..., None
    ]

    def displacement(index, length):
        # ``index`` and ``length`` broadcast over draws; the last station continues straight.
        last = index >= count - 1
        clipped = np.minimum(index, count - 2) if count > 1 else np.zeros_like(index)
        t0 = np.take_along_axis(directions, index[..., None, None].repeat(3, -1), axis=1)[:, 0]
        if count == 1:
            return length[:, None] * t0
        angle = np.take_along_axis(angles, clipped[:, None], axis=1)[:, 0]
        bend = np.take_along_axis(perpendicular, clipped[:, None, None].repeat(3, -1), axis=1)[:, 0]
        swept = length / lengths[clipped] * angle
        radius = lengths[clipped] / np.where(angle < 1e-8, 1.0, angle)
        arc = radius[:, None] * (
            np.sin(swept)[:, None] * t0 + (1.0 - np.cos(swept))[:, None] * bend
        )
        line = length[:, None] * t0
        use_line = last | (angle < 1e-8)
        return np.where(use_line[:, None], line, arc)

    positions = np.empty((draws, count, 3))
    positions[:, 0] = origin
    for i in range(count - 1):
        index = np.full(draws, i)
        positions[:, i + 1] = positions[:, i] + displacement(index, np.full(draws, lengths[i]))
    result = np.empty((draws, len(requested), 3))
    segment = np.clip(np.searchsorted(stations, requested, side="right") - 1, 0, count - 1)
    for j, depth in enumerate(requested):
        index = np.full(draws, segment[j])
        result[:, j] = positions[:, segment[j]] + displacement(
            index, np.full(draws, depth - stations[segment[j]])
        )
    return result


def minimum_curvature(collar, stations, depths):
    """Integrate spherical arcs between measured directions, then the last tangent.

    Stations contain depth_m, azimuth_deg (grid north) and dip_deg_below_horizontal.
    A station at zero is required: no unmeasured collar direction is invented.
    """
    origin = np.asarray(collar, dtype=float)
    requested = np.asarray(depths, dtype=float)
    if origin.shape != (3,) or not np.isfinite(origin).all():
        raise ValueError("collar must contain three finite grid coordinates")
    if requested.ndim != 1 or not np.isfinite(requested).all() or (requested < 0).any():
        raise ValueError("measured depths must be finite and nonnegative")
    values = np.asarray(
        [[s[k] for k in ("depth_m", "azimuth_deg", "dip_deg_below_horizontal")] for s in stations],
        dtype=float,
    )
    if not len(values) or not np.isfinite(values).all():
        raise ValueError("at least one finite survey station is required")
    md, azimuth, dip = values.T
    if md[0] != 0 or (np.diff(md) <= 0).any():
        raise ValueError("survey depths must start at zero and strictly increase")
    if (np.abs(dip) > 90).any() or ((azimuth < 0) | (azimuth >= 360)).any():
        raise ValueError("survey angles are outside their declared range")
    directions = _unit_vectors(azimuth, dip)
    angles = np.arccos(np.clip(np.sum(directions[:-1] * directions[1:], axis=1), -1, 1))
    if (angles > math.pi - 1e-6).any():
        raise ValueError("opposed survey directions do not define a unique spherical arc")
    return desurvey(origin[None, :], md, azimuth[None, :], dip[None, :], requested)[0]


@dataclass(frozen=True)
class DeviationModel:
    """A random walk of direction for a hole with no downhole survey.

    Azimuth and dip each take independent normal steps whose standard deviation grows with the
    square root of drilled length, so ``sd_*_per_100m`` is the spread after 100 m. Azimuth is
    undefined for a vertical hole, so near-vertical draws take their azimuth uniformly at random
    rather than inheriting a nominal value the hole never had.
    """

    sd_azimuth_deg_per_100m: float
    sd_dip_deg_per_100m: float
    station_m: float = 10.0

    def __post_init__(self) -> None:
        if min(self.sd_azimuth_deg_per_100m, self.sd_dip_deg_per_100m) < 0:
            raise ValueError("deviation spreads must be nonnegative")
        if not self.station_m > 0:
            raise ValueError("deviation station spacing must be positive")


def deviation_draws(azimuth_deg, dip_deg, length_m, model: DeviationModel, *, draws, rng):
    """Station depths and (draws, stations) azimuth and dip for a nominal straight hole."""

    if not (math.isfinite(float(length_m)) and float(length_m) > 0):
        raise ValueError("a deviation draw needs a positive finite hole length")
    md = np.r_[np.arange(0.0, float(length_m), model.station_m), float(length_m)]
    steps = np.diff(md)
    scale = np.sqrt(steps / 100.0)
    azimuth_steps = rng.normal(0.0, model.sd_azimuth_deg_per_100m, (draws, len(steps))) * scale
    dip_steps = rng.normal(0.0, model.sd_dip_deg_per_100m, (draws, len(steps))) * scale
    dip = float(dip_deg) + np.concatenate((np.zeros((draws, 1)), np.cumsum(dip_steps, 1)), axis=1)
    azimuth = float(azimuth_deg) + np.concatenate(
        (np.zeros((draws, 1)), np.cumsum(azimuth_steps, 1)), axis=1
    )
    # A walk past vertical turns the hole over: reflect it, swinging the azimuth half a turn.
    over = dip > 90.0
    dip = np.where(over, 180.0 - dip, dip)
    azimuth = np.where(over, azimuth + 180.0, azimuth)
    if float(dip_deg) >= 89.999:
        azimuth = azimuth - float(azimuth_deg) + rng.uniform(0.0, 360.0, (draws, 1))
    return md, np.mod(azimuth, 360.0), np.clip(dip, -90.0, 90.0)


def collar_draws(easting, northing, sd_xy_m, *, draws, rng, alternatives=None):
    """Horizontal collar positions: normal about the recorded point, or a weighted mixture.

    ``alternatives`` is a sequence of ``(easting, northing, weight)`` for a hole whose sources
    place it in more than one spot; each draw first picks a spot by weight, then adds the same
    normal positional error. Nothing averages two conflicting positions into a third.
    """

    if alternatives:
        spots = np.asarray([(a[0], a[1]) for a in alternatives], dtype=float)
        weights = np.asarray([a[2] for a in alternatives], dtype=float)
        if (weights < 0).any() or weights.sum() <= 0:
            raise ValueError("alternative collar weights must be nonnegative with a positive sum")
        chosen = rng.choice(len(spots), size=draws, p=weights / weights.sum())
        centre = spots[chosen]
    else:
        centre = np.tile([float(easting), float(northing)], (draws, 1))
    return centre + rng.normal(0.0, float(sd_xy_m), (draws, 2))
