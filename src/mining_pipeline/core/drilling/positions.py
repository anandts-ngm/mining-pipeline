"""Where a drilled interval actually is: collar and trajectory as distributions, not points.

A historical collar read off a scanned map, a collar that was set out but never surveyed and a
hole drilled without a downhole survey all have a position that is known only to within some
metres, and the error grows with depth. Each hole therefore carries its best collar estimate,
the standard deviation of that estimate, and a deviation model for the unsurveyed path; draws
from those give an ensemble of plausible positions for every logged or sampled depth.

Holes placed from one map share that map's offset: where it is known only from a declaration,
part of each hole's collar error is the same for all of them. That part is drawn once per draw
and applied to every such hole, so the holes move together and keep the layout the map gives
them; only the rest of each hole's error is drawn on its own. :func:`position_draws` is the
only way to draw holes, and it takes every hole of one set of draws at once, so no hole placed
from the map can be drawn apart from the others by accident.
"""

from __future__ import annotations

import dataclasses
import math
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

import numpy as np

from mining_pipeline.core.drilling.trajectories import (
    DeviationModel,
    desurvey,
    deviation_draws,
)
from mining_pipeline.core.spatial.control_correction import PlanarCorrection

__all__ = [
    "HolePosition",
    "axis_lengths",
    "control_matched_positions",
    "named_axes",
    "nominal_positions",
    "offset_name",
    "position_draws",
    "require_terrain_margin",
]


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
    #: The part of ``sd_easting_m`` and ``sd_northing_m`` that is the error of the map's offset,
    #: which every hole placed from the map shares (see :func:`position_draws`).
    map_offset_sd_m: tuple[float, float] = (0.0, 0.0)

    def __post_init__(self) -> None:
        values = (self.easting, self.northing, self.length_m)
        if not all(math.isfinite(v) for v in values) or self.length_m <= 0:
            raise ValueError(f"{self.hole_id}: a finite collar and positive length are required")
        sds = (self.sd_easting_m, self.sd_northing_m, self.sd_elevation_m)
        if not all(math.isfinite(v) and v >= 0 for v in sds):
            raise ValueError(
                f"{self.hole_id}: position standard deviations must be finite and not negative"
            )
        if not 0 < self.dip_deg <= 90:
            raise ValueError(f"{self.hole_id}: dip must be degrees below horizontal in (0, 90]")
        totals = (self.sd_easting_m, self.sd_northing_m)
        if not all(
            math.isfinite(part) and 0 <= part <= total * (1 + 1e-9)
            for part, total in zip(self.map_offset_sd_m, totals, strict=True)
        ):
            raise ValueError(
                f"{self.hole_id}: the map offset's share of the position error must lie between "
                f"zero and the error itself; got {self.map_offset_sd_m} of {totals}"
            )


def control_matched_positions(
    map_positions: dict[str, tuple[float, float]],
    field_positions: dict[str, tuple[float, float, float]],
    correction: PlanarCorrection | None,
    *,
    identification_sd_m: float,
    sources: dict[str, str] | None = None,
    offset_sd_m: float = math.nan,
    scatter_sd_m: float = math.nan,
) -> dict[str, tuple[float, float, float, float, str, tuple[float, float]]]:
    """Best collar estimate per hole: the field fix where there is one, else the map position.

    ``field_positions`` maps a hole to ``(easting, northing, stated accuracy)``. A field fix is
    trusted to its stated accuracy combined with ``identification_sd_m``, the chance the point
    marks the hole site rather than its exact casing. Any other hole takes the map position
    corrected by ``correction`` with its prediction scatter per axis, of which the correction's
    ``shared_sd_m`` is the shared error of its offset. Without a correction it takes the map
    position as drawn, with the declared ``offset_sd_m`` of the map and ``scatter_sd_m`` of one
    hole about it combined on each axis, the offset being the shared part. ``sources`` names,
    per hole, the collar source its fix came from, and the basis says so. An uncertainty
    nothing declared is NaN; the caller refuses it for a hole it uses.

    Returns ``hole -> (easting, northing, sd_easting, sd_northing, basis, map offset sd)``.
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
                (0.0, 0.0),
            )
            continue
        if correction is None:
            sd = math.hypot(offset_sd_m, scatter_sd_m)
            out[hole] = (
                float(x),
                float(y),
                sd,
                sd,
                "map position, uncorrected: no correction control measures the map's offset "
                f"(declared map error {sd:.1f} m on each axis, {offset_sd_m:.1f} m of it the "
                "map's offset, which every map-placed hole shares)",
                (float(offset_sd_m), float(offset_sd_m)),
            )
            continue
        corrected = correction.apply([[x, y]])[0]
        sd_e, sd_n = correction.prediction_sd_m
        out[hole] = (
            float(corrected[0]),
            float(corrected[1]),
            float(sd_e),
            float(sd_n),
            _corrected_basis(correction),
            correction.shared_sd_m,
        )
    for hole, (fx, fy, accuracy) in field_positions.items():
        if hole not in out:
            sd = math.hypot(float(accuracy), identification_sd_m)
            out[hole] = (
                float(fx),
                float(fy),
                sd,
                sd,
                "field GPS fix without a map position",
                (0.0, 0.0),
            )
    return out


def named_axes(flags) -> str:
    """The axes whose flag is set, as ``E``, ``N`` or ``E and N``."""

    return " and ".join(axis for axis, flag in zip("EN", flags, strict=True) if flag)


def axis_lengths(values) -> str:
    """The non-zero per-axis lengths, as ``2.2 m E`` or ``10.0 m E and 9.9 m N``."""

    return " and ".join(
        f"{value:.1f} m {axis}" for axis, value in zip("EN", values, strict=True) if value
    )


def offset_name(correction: PlanarCorrection) -> str:
    """The offset whose error widens a declared scatter: a similarity's is the one at the
    centre of its controls, which its fitted rotation and scale leave unchanged."""

    if correction.model == "translation":
        return "offset"
    return "similarity's offset at the controls' centre"


def _corrected_basis(correction: PlanarCorrection) -> str:
    sd_e, sd_n = correction.prediction_sd_m
    holes = "hole" if correction.controls == 1 else "holes"
    lead = (
        f"map position corrected by the {correction.model} fitted to {correction.controls} "
        f"field-located {holes}"
    )
    if correction.case == "leave_one_out":
        detail = f"leave-one-out scatter {sd_e:.1f} m E, {sd_n:.1f} m N"
    elif correction.case == "floored":
        assert correction.loo_sd_m is not None
        loo_e, loo_n = correction.loo_sd_m
        detail = (
            f"leave-one-out scatter {loo_e:.1f} m E, {loo_n:.1f} m N, raised on "
            f"{named_axes(correction.declared_axes)} to the declared map scatter widened for the "
            f"{offset_name(correction)} averaged from {correction.controls} controls: "
            f"{sd_e:.1f} m E, {sd_n:.1f} m N"
        )
    else:
        lead += ", too few for leave-one-out"
        scatter = "the declared map scatter"
        if correction.controls > 1:
            scatter += ", or the controls' own where larger"
        detail = f"{sd_e:.1f} m E, {sd_n:.1f} m N from {scatter}"
    shared = correction.shared_sd_m
    if any(shared):
        detail += (
            f"; {axis_lengths(shared)} of it the error of the fitted offset, which every "
            "corrected hole shares"
        )
    return f"{lead} ({detail})"


#: How many standard deviations of collar error the terrain must cover around every collar
#: before any draw is made. A draw falls outside that ellipse with probability
#: exp(-k^2 / 2), about four in a million at five.
COLLAR_MARGIN_SD = 5.0
#: The spacing at which :func:`require_terrain_margin` checks a terrain that declares no cell
#: size of its own.
UNDECLARED_TERRAIN_SPACING_M = 1.0


def require_terrain_margin(
    holes: Iterable[HolePosition],
    terrain,
    *,
    sds: float = COLLAR_MARGIN_SD,
    spacing_m: float | None = None,
) -> None:
    """Refuse holes whose collar draws could fall where the terrain has no elevation.

    The terrain is checked over the whole ellipse ``sds`` standard deviations around each
    collar, at points no farther apart than ``spacing_m`` inside it and along its edge, so a
    gap anywhere within it is found, not only one that happens to lie on a few sampled rings.
    ``spacing_m`` defaults to the terrain's own cell size (``terrain.resolution_m``), so every
    cell inside the ellipse is read, or :data:`UNDECLARED_TERRAIN_SPACING_M` for a terrain
    that declares none. A run stops at its start, naming each hole and the margin it needs,
    instead of when a draw happens to land off the terrain.
    """

    spacing = float(
        spacing_m
        if spacing_m is not None
        else getattr(terrain, "resolution_m", UNDECLARED_TERRAIN_SPACING_M)
    )
    if not (math.isfinite(spacing) and spacing > 0):
        raise ValueError(f"the terrain margin is checked at a positive spacing; got {spacing}")
    short = []
    for hole in holes:
        reach_e, reach_n = sds * hole.sd_easting_m, sds * hole.sd_northing_m
        east, north = _ellipse_points(reach_e, reach_n, spacing)
        ground = np.asarray(terrain(hole.easting + east, hole.northing + north), dtype=float)
        if not np.isfinite(ground).all():
            gap = float(np.hypot(east, north)[~np.isfinite(ground)].min())
            short.append(
                f"{hole.hole_id} needs {reach_e:.0f} m east-west and {reach_n:.0f} m "
                f"north-south around {hole.easting:.0f} E, {hole.northing:.0f} N, and the "
                f"terrain has no elevation {gap:.0f} m from it"
            )
    if short:
        raise ValueError(
            f"the terrain must reach {sds:g} standard deviations of collar position around "
            "every hole, so that no position draw lands where it has no elevation, but "
            + "; ".join(short)
            + ". Extend the terrain, or fill its gaps, to that margin around them."
        )


def _ellipse_points(reach_e: float, reach_n: float, spacing: float):
    """Offsets covering the ellipse of the given semi-axes: a lattice no coarser than
    ``spacing`` inside it, and its edge at points no farther apart than ``spacing``."""

    def axis(reach):
        steps = math.ceil(reach / spacing)
        return np.linspace(-reach, reach, 2 * steps + 1), reach if reach > 0 else 1.0

    (along_e, scale_e), (along_n, scale_n) = axis(reach_e), axis(reach_n)
    east, north = (grid.ravel() for grid in np.meshgrid(along_e, along_n, indexing="ij"))
    inside = (east / scale_e) ** 2 + (north / scale_n) ** 2 <= 1.0
    count = max(4, math.ceil(2.0 * math.pi * max(reach_e, reach_n) / spacing))
    angles = np.linspace(0.0, 2.0 * math.pi, count, endpoint=False)
    return (
        np.concatenate((east[inside], reach_e * np.cos(angles))),
        np.concatenate((north[inside], reach_n * np.sin(angles))),
    )


def position_draws(
    holes: Iterable[tuple[HolePosition, Any]], *, terrain, draws: int, rng
) -> list[np.ndarray]:
    """Plausible positions of several holes' measured depths, for one set of draws.

    ``holes`` pairs each hole with the measured depths to place, in the order they are drawn;
    the result holds one (draws, len(depths), 3) array per pair, in the same order. Each collar
    is drawn horizontally from its standard deviations and placed on the terrain at that point
    plus a vertical error; the path then follows a deviation draw, or the nominal straight line
    when the hole was surveyed or no deviation model applies.

    The share of a collar's error that is the map's offset (``map_offset_sd_m``) is the same
    for every hole placed from the map. It is drawn once per draw and added to each such hole,
    so in every draw they move together and keep their layout, and only the rest of each
    hole's error is drawn on its own. A caller therefore passes every hole of one set of draws
    in one call. Where none of them carries a share nothing is drawn for it, so each hole is
    drawn exactly as it would be on its own.
    """

    pairs = [(hole, np.asarray(depths, dtype=float)) for hole, depths in holes]
    shared = (
        rng.standard_normal((draws, 2))
        if any(any(hole.map_offset_sd_m) for hole, _ in pairs)
        else None
    )
    return [
        _hole_draws(hole, depths, terrain=terrain, draws=draws, rng=rng, shared=shared)
        for hole, depths in pairs
    ]


def _hole_draws(
    hole: HolePosition, depths: np.ndarray, *, terrain, draws: int, rng, shared
) -> np.ndarray:
    centre = np.array([hole.easting, hole.northing])
    if any(hole.map_offset_sd_m):
        offset_sd = np.asarray(hole.map_offset_sd_m, dtype=float)
        total = np.array([hole.sd_easting_m, hole.sd_northing_m])
        own = np.sqrt(np.maximum(total**2 - offset_sd**2, 0.0))
        xy = centre + shared * offset_sd + rng.normal(0.0, own, (draws, 2))
    else:
        xy = centre + rng.normal(0.0, [hole.sd_easting_m, hole.sd_northing_m], (draws, 2))
    ground = np.asarray(terrain(xy[:, 0], xy[:, 1]), dtype=float)
    if not np.isfinite(ground).all():
        reach = float(np.hypot(*(xy[~np.isfinite(ground)] - centre).T).max())
        raise ValueError(
            f"{hole.hole_id}: terrain does not cover every collar draw; one lands {reach:.0f} m "
            "from the collar, where the terrain has no elevation (require_terrain_margin "
            "checks the margin before drawing)"
        )
    collars = np.column_stack((xy, ground + rng.normal(0.0, hole.sd_elevation_m, draws)))
    if hole.deviation is None:
        md = np.array([0.0])
        azimuth = np.full((draws, 1), hole.azimuth_deg)
        dip = np.full((draws, 1), hole.dip_deg)
    else:
        md, azimuth, dip = deviation_draws(
            hole.azimuth_deg, hole.dip_deg, hole.length_m, hole.deviation, draws=draws, rng=rng
        )
    return desurvey(collars, md, azimuth, dip, depths)


def nominal_positions(hole: HolePosition, depths, *, terrain) -> np.ndarray:
    """(len(depths), 3) positions on the hole's nominal path.

    It is the draw :func:`position_draws` makes when the hole has no uncertainty: the declared
    collar on ``terrain`` followed in the declared azimuth and dip, the path the plausible
    positions scatter around.
    """

    certain = dataclasses.replace(
        hole,
        sd_easting_m=0.0,
        sd_northing_m=0.0,
        sd_elevation_m=0.0,
        deviation=None,
        map_offset_sd_m=(0.0, 0.0),
    )
    (paths,) = position_draws(
        [(certain, depths)], terrain=terrain, draws=1, rng=np.random.default_rng(0)
    )
    return paths[0]
