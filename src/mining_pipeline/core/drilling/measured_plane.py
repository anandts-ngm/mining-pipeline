"""The mineralisation's plane from measured attitudes, and its uncertainty drawn as planes.

A drill specification may declare the plane its designs should cross (``designs.geometry.plane``)
as numbers, or as ``measured``: the Fisher (1953) mean of the attitudes of the declared
``types`` (veins, say) that the ``geology.structures`` declaration measured inside the analysis
grid. The mean is taken of the poles, each first turned into the hemisphere of the principal
eigenvector (``orientation_statistics.fisher_mean``), with its concentration k and its 95 %
cone of confidence alpha95 (Fisher, Lewis and Embleton 1987). The record also gives the spread
of the attitudes about the mean and Woodcock's K, which says whether they cluster (K > 1) or
spread along a girdle (K < 1), so a mean of planes that are not one set is not mistaken for one.

The mean is an estimate, so the designs' crossing angle is not measured against one fixed
plane: each realisation crosses a plane drawn from a Fisher distribution about the mean whose
95 % cone is alpha95 (``plane_draws``), the plausible positions of the mean plane. A plane
declared as numbers is drawn the same way where it declares its own ``alpha95_deg``.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

from mining_pipeline.core.geology import orientation_statistics as stats

__all__ = ["declared_plane", "fisher_draws", "measured_plane", "plane_draws", "specified_plane"]


def measured_plane(measured, *, types, extent=None) -> dict[str, Any]:
    """The Fisher mean plane of the ``types`` attitudes in ``measured`` (inside ``extent``,
    xmin, ymin, xmax, ymax, where given), with alpha95, k, the spread and Woodcock's K."""

    chosen = measured[measured["type"].astype(str).isin(list(types))]
    if extent is not None:
        chosen = chosen[
            chosen["easting"].between(extent[0], extent[2])
            & chosen["northing"].between(extent[1], extent[3])
        ]
    if len(chosen) < 2:
        raise ValueError(f"a measured plane needs two or more {'/'.join(types)} attitudes")
    poles = stats.pole_vectors(chosen["dip_direction_deg"], chosen["dip_deg"])
    mean = stats.fisher_mean(poles)
    axis = stats.line_vectors(mean.trend, mean.plunge)[0]
    direction, dip = stats.plane_from_pole(axis)
    off = np.degrees(np.arccos(np.clip(np.abs(poles @ axis), 0.0, 1.0)))
    return {
        "dip_azimuth_deg": round(float(direction), 3),
        "dip_deg": round(float(dip), 3),
        "alpha95_deg": None if mean.alpha95 is None else round(float(mean.alpha95), 3),
        "kappa": None if mean.k is None else round(float(mean.k), 4),
        "count": int(len(chosen)),
        "spread_deg_median": round(float(np.median(off)), 2),
        "spread_deg_max": round(float(off.max()), 2),
        "woodcock_k": round(float(mean.shape_k), 3),
        "measurements": [str(v) for v in chosen.get("measurement_id", [])],
        "types": list(types),
    }


def declared_plane(plane: dict[str, Any] | None, *, measured, extent) -> dict[str, Any] | None:
    """``designs.geometry.plane`` as the planning takes it: as declared, or its ``measured``
    form resolved to the mean of the measured attitudes (``measured_plane``), with the declared
    ``basis`` and ``regions`` kept."""

    if plane is None or "measured" not in plane:
        return plane
    if measured is None:
        raise ValueError(
            "designs.geometry.plane.measured reads the attitudes of geology.structures; declare it"
        )
    spec = plane["measured"]
    found = measured_plane(measured, types=spec.get("types", ["vein"]), extent=extent)
    alpha = found["alpha95_deg"]
    basis = (
        f"Fisher (1953) mean of {found['count']} measured {'/'.join(found['types'])} attitudes "
        f"in the grid: {found['dip_deg']:.0f} deg dip towards {found['dip_azimuth_deg']:03.0f}, "
        f"alpha95 {alpha if alpha is None else round(alpha, 1)} deg, k {found['kappa']}, median "
        f"spread {found['spread_deg_median']:.0f} deg, Woodcock K {found['woodcock_k']:.2f}"
    )
    out = {
        **{key: value for key, value in plane.items() if key != "measured"},
        **found,
        "draws": bool(spec.get("draws", True)),
        "basis": f"{basis}. {plane.get('basis', '')}".strip(),
    }
    return out


def specified_plane(spec: dict[str, Any], *, resolve, grid, seed: int) -> dict[str, Any] | None:
    """A drill specification's ``designs.geometry.plane``: a ``measured`` one resolved from the
    attitudes of its ``geology.structures`` inside the analysis ``grid``'s plan extent, its
    drawn planes seeded by ``seed``; any other as declared."""

    plane = spec["designs"].get("geometry", {}).get("plane")
    if plane is None or "measured" not in plane:
        return plane
    from mining_pipeline.core.geology.drill_ensemble import measured_structures

    measured = measured_structures(
        spec["geology"].get("structures"), resolve=resolve, epsg=int(spec["epsg"])
    )
    x0, y0, _ = grid.origin
    extent = (x0, y0, x0 + grid.shape[0] * grid.cell, y0 + grid.shape[1] * grid.cell)
    resolved = declared_plane(plane, measured=measured, extent=extent)
    return None if resolved is None else {"seed": int(seed), **resolved}


def fisher_draws(mean, kappa: float, count: int, rng) -> np.ndarray:
    """``count`` unit vectors from a Fisher distribution of concentration ``kappa`` about
    ``mean`` (Fisher 1953): the cosine of the angle from the mean is drawn by inverting its
    distribution, the azimuth about the mean uniformly."""

    mean = np.asarray(mean, dtype=float)
    mean = mean / np.linalg.norm(mean)
    u = rng.random(count)
    cosine = 1.0 + np.log(u + (1.0 - u) * np.exp(-2.0 * kappa)) / kappa
    sine = np.sqrt(np.clip(1.0 - cosine**2, 0.0, None))
    turn = rng.uniform(0.0, 2.0 * math.pi, count)
    helper = np.array([1.0, 0.0, 0.0]) if abs(mean[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
    first = np.cross(mean, helper)
    first /= np.linalg.norm(first)
    second = np.cross(mean, first)
    return cosine[:, None] * mean + sine[:, None] * (
        np.cos(turn)[:, None] * first + np.sin(turn)[:, None] * second
    )


def plane_draws(declared: dict[str, Any], count: int, *, seed: int = 0) -> np.ndarray | None:
    """Upward unit normals of ``count`` planes drawn about a declared plane, or None where it
    states no ``alpha95_deg`` or asks for no draws.

    The draws follow a Fisher distribution whose 95 % cone is alpha95: its concentration is
    ln(20) / (1 - cos alpha95), the term exp(-2 kappa) of the exact cone being negligible at
    any alpha95 under 60 degrees.
    """

    from mining_pipeline.core.interpretation.target_sources import plane_normal

    alpha = declared.get("alpha95_deg")
    if alpha is None or not declared.get("draws", True):
        return None
    kappa = math.log(20.0) / (1.0 - math.cos(math.radians(float(alpha))))
    normal = plane_normal(float(declared["dip_azimuth_deg"]), float(declared["dip_deg"]))
    drawn = fisher_draws(normal, kappa, count, np.random.default_rng(seed))
    return np.where(drawn[:, 2:3] < 0, -drawn, drawn)
