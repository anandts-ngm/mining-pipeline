"""Where a drilled interval actually is: collar and trajectory as distributions, not points.

A historical collar read off a scanned map, a collar that was set out but never surveyed and a
hole drilled without a downhole survey all have a position that is known only to within some
metres, and the error grows with depth. Each hole therefore carries its best collar estimate,
the standard deviation of that estimate, and a deviation model for the unsurveyed path; draws
from those give an ensemble of plausible positions for every logged or sampled depth.
"""

from __future__ import annotations

import dataclasses
import math
from dataclasses import dataclass

import numpy as np

from mining_pipeline.core.drilling.trajectories import (
    DeviationModel,
    desurvey,
    deviation_draws,
)
from mining_pipeline.core.spatial.control_correction import PlanarCorrection

__all__ = ["HolePosition", "control_matched_positions", "nominal_positions", "position_draws"]


@dataclass(frozen=True)
class HolePosition:
    hole_id: str
    easting: float
    northing: float
    sd_easting_m: float
    sd_northing_m: float
    sd_elevation_m: float
    #: Nominal direction (dip positive down) and drilled length used for every draw.
    azimuth_deg: float
    dip_deg: float
    length_m: float
    deviation: DeviationModel | None
    basis: str

    def __post_init__(self) -> None:
        values = (self.easting, self.northing, self.length_m)
        if not all(math.isfinite(v) for v in values) or self.length_m <= 0:
            raise ValueError(f"{self.hole_id}: a finite collar and positive length are required")
        if min(self.sd_easting_m, self.sd_northing_m, self.sd_elevation_m) < 0:
            raise ValueError(f"{self.hole_id}: position standard deviations cannot be negative")
        if not 0 < self.dip_deg <= 90:
            raise ValueError(f"{self.hole_id}: dip must be degrees below horizontal in (0, 90]")


def control_matched_positions(
    map_positions: dict[str, tuple[float, float]],
    field_positions: dict[str, tuple[float, float, float]],
    correction: PlanarCorrection,
    *,
    identification_sd_m: float,
    sources: dict[str, str] | None = None,
) -> dict[str, tuple[float, float, float, float, str]]:
    """Best collar estimate per hole: the field fix where there is one, else the corrected map.

    ``field_positions`` maps a hole to ``(easting, northing, stated accuracy)``. A field fix is
    trusted to its stated accuracy combined with ``identification_sd_m``, the chance the point
    marks the hole site rather than its exact casing. Any other hole takes the map position
    corrected by ``correction`` with its leave-one-out scatter per axis. ``sources`` names, per
    hole, the collar source its fix came from, and the basis says so.

    Returns ``hole -> (easting, northing, sd_easting, sd_northing, basis)``.
    """

    sources = sources or {}
    out = {}
    for hole, (x, y) in map_positions.items():
        if hole in field_positions:
            fx, fy, accuracy = field_positions[hole]
            sd = math.hypot(float(accuracy), identification_sd_m)
            origin = f" from {sources[hole]}" if hole in sources else ""
            out[hole] = (
                float(fx),
                float(fy),
                sd,
                sd,
                f"field GPS fix{origin} ({float(accuracy):g} m stated accuracy, "
                f"{identification_sd_m:g} m site identification)",
            )
            continue
        corrected = correction.apply([[x, y]])[0]
        sd_e, sd_n = correction.prediction_sd_m
        out[hole] = (
            float(corrected[0]),
            float(corrected[1]),
            float(sd_e),
            float(sd_n),
            f"map position corrected by the {correction.model} fitted to "
            f"{correction.controls} field-located holes (leave-one-out scatter "
            f"{sd_e:.1f} m E, {sd_n:.1f} m N)",
        )
    for hole, (fx, fy, accuracy) in field_positions.items():
        if hole not in out:
            sd = math.hypot(float(accuracy), identification_sd_m)
            out[hole] = (float(fx), float(fy), sd, sd, "field GPS fix without a map position")
    return out


def position_draws(hole: HolePosition, depths, *, terrain, draws: int, rng) -> np.ndarray:
    """(draws, len(depths), 3) plausible positions of the given measured depths.

    The collar is drawn horizontally from its standard deviations and placed on the terrain at
    that point plus a vertical error; the path then follows a deviation draw, or the nominal
    straight line when the hole was surveyed or no deviation model applies.
    """

    centre = np.array([hole.easting, hole.northing])
    xy = centre + rng.normal(0.0, [hole.sd_easting_m, hole.sd_northing_m], (draws, 2))
    ground = np.asarray(terrain(xy[:, 0], xy[:, 1]), dtype=float)
    if not np.isfinite(ground).all():
        raise ValueError(f"{hole.hole_id}: terrain does not cover every collar draw")
    collars = np.column_stack((xy, ground + rng.normal(0.0, hole.sd_elevation_m, draws)))
    requested = np.asarray(depths, dtype=float)
    if hole.deviation is None:
        md = np.array([0.0])
        azimuth = np.full((draws, 1), hole.azimuth_deg)
        dip = np.full((draws, 1), hole.dip_deg)
    else:
        md, azimuth, dip = deviation_draws(
            hole.azimuth_deg, hole.dip_deg, hole.length_m, hole.deviation, draws=draws, rng=rng
        )
    return desurvey(collars, md, azimuth, dip, requested)


def nominal_positions(hole: HolePosition, depths, *, terrain) -> np.ndarray:
    """(len(depths), 3) positions on the hole's nominal path.

    It is the draw :func:`position_draws` makes when the hole has no uncertainty: the declared
    collar on ``terrain`` followed in the declared azimuth and dip, the path the plausible
    positions scatter around.
    """

    certain = dataclasses.replace(
        hole, sd_easting_m=0.0, sd_northing_m=0.0, sd_elevation_m=0.0, deviation=None
    )
    paths = position_draws(certain, depths, terrain=terrain, draws=1, rng=np.random.default_rng(0))
    return paths[0]
