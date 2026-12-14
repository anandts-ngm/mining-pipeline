"""How a smooth fit's trade-off between data misfit and model norm is chosen: among fits settled
at fixed trade-offs, searched from the smooth side. The DC/IP sections and joint models
(``core/ip/solvers``) and the magnetic models (``core/magnetics/solvers``) both choose theirs here.

A fit's cooling halves its trade-off every iteration until its misfit first falls to the target.
None of its iterates settles, so its misfit lags behind its trade-off and says little about
where a settled fit meets the target: the first models of the Nudengiin Khar lines, settled at
the trade-off their cooling stopped at, fitted anywhere from 0.12 to 1.0 of their target, and on
Buduunkhad's BT-1B-04 the cooling ran on to a trade-off of 1e-19 although settled fits of
BT-1B-06, on the same ground, met their target at 0.47. A search for the target that starts
where the cooling stopped can keep the first fit within tolerance many decades too low: from
there BT-1B-04 and BT-1A-01 kept 1e-19 and 2e-11, with 172 and 235 cells held at a resistivity
bound. So the cooling only finds where to start.

The search (:func:`smoothest_at_target`) starts at the cooling's first trade-off and lowers it a
decade at a time (``SEARCH_STEP``), each fit settled from the one before. Once a settled fit
falls under the target, the trade-off is refined between it and the fit above
(``reference_doi.trade_off_at_target``), each refining fit started from the nearest smoother
settled fit, since a nonlinear fit can settle elsewhere from a rougher start. The fit kept is
the smoothest settled fit at the target: the discrepancy principle as Occam's inversion applies
it (Constable, Parker and Constable 1987), which searches from the smooth side because a rough
model can meet the same target. Where the misfit falls across the target in a step and no fit
lands within the tolerance, it is the smoothest settled fit under the target, since the
principle asks for a misfit no larger than the target.

Where the settled fits turn flat above the target (:func:`turned`), no model the regularisation
allows fits the readings to their uncertainty: the rest of the misfit is noise or ground the
model cannot hold, and lowering the trade-off further only fits it with cells pushed to their
bounds. The fit kept is then the one at the corner of the settled fits' L-curve
(:func:`l_curve_corner`; Hansen 1992, Farquharson and Oldenburg 2004).

A fit that spent its iteration budget before it settled is still changing at its trade-off, so
its misfit and model norm are no point of the curve: it may guide the search, but it neither
turns a corner nor is kept while a settled fit can be. Where no fit of the search settled, the
fit kept says so (``settled`` false and ``unresolved`` in its record), and its own record
says it stopped at its iteration limit.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np

from mining_pipeline.core.reference_doi import TARGET_NRMS_TOLERANCE, trade_off_at_target

#: How far each step of the search from the smooth side lowers the trade-off: a decade, so the
#: settled fits sample the L-curve evenly in log trade-off, as Hansen (1992) samples it.
SEARCH_STEP = 10.0
#: The most decades the search goes below the cooling's first trade-off before it stops. The
#: lines of Nudengiin Khar and Buduunkhad met their targets within two decades of it where they
#: met them on the curve's falling arm.
SEARCH_DECADES = 10
#: The settled fits the search may spend refining the trade-off between a fit above the target
#: and one under it.
REFINE_FITS = 6
#: The L-curve's slope, the fall in log misfit for each unit of rise in log model norm between
#: two settled fits, below which the misfit has stopped paying for the model: each lowering of
#: the trade-off buys less than a tenth of the relative misfit it costs in model norm (the flat
#: arm of Hansen's L-curve).
FLAT_SLOPE = 0.1
#: The slope an earlier step must have shown for the curve to have turned a corner. Judgement:
#: on the four Nudengiin Khar joint models of 11 November 2026 the falling arm ran at 0.9 to
#: 3.3 and the flat arm under 0.1. A fit whose trade-off is still too large for its data to
#: move the model also shows a flat step, its model norm growing from nothing while its misfit
#: has yet to fall, and that fit has turned no corner.
STEEP_SLOPE = 0.5
#: The least distance, in the plane of log10 model norm and log10 misfit, between two fits the
#: corner is measured on. Judgement: about 5 % in either quantity. Once the trade-off no longer
#: holds the model, successive fits coincide to four digits, and the curvature of three nearly
#: coincident points is unbounded (Hansen, Jensen and Rodriguez 2007 prune such points before
#: they look for the corner).
MINIMUM_STEP = 0.02


@dataclass(frozen=True)
class Settled:
    """One fit at a fixed trade-off: its misfit and model norm, whether it settled before its
    iteration budget ran out, the solver's own record of the fit and the fit's model."""

    beta: float
    phi_d: float
    phi_m: float
    settled: bool
    fit: Any
    model: np.ndarray


#: ``settle(trade_off, start)`` fits once at a fixed trade-off from the model ``start``.
Settle = Callable[[float, np.ndarray], Settled]


def smoothest_at_target(
    settle: Settle, beta: float, model: np.ndarray, target: float
) -> tuple[Settled, dict] | None:
    """The settled fit kept and the record of how it was chosen (``rule``, ``searched_from``,
    ``reached``, ``beta``, every settled fit, and for a corner the ``reason``), searched from
    the trade-off ``beta`` and model ``model`` where the cooling started. ``None`` where no
    settled fit could be judged."""

    points: list[Settled] = []
    tolerance = TARGET_NRMS_TOLERANCE
    initial = model
    for _ in range(SEARCH_DECADES + 1):
        point = settle(beta, initial)
        if not np.isfinite(point.phi_d):
            break
        points.append(point)
        nrms = float(np.sqrt(point.phi_d / target))
        if turned(_settled(points)):
            return _corner(points, target)
        if point.settled and abs(nrms - 1.0) <= tolerance:
            # Every fit above it was above the target, so this is the smoothest settled fit
            # within the tolerance of it.
            return point, _record("landed_at_target", point, points, target, reached=True)
        if nrms < 1.0:
            break
        beta, initial = beta / SEARCH_STEP, point.model
    if not points:
        return None
    last = points[-1]
    if np.sqrt(last.phi_d / target) >= 1.0:
        return _corner(points, target)
    if len(points) == 1:
        # The cooling's first trade-off already fits under the target, so the trade-off at the
        # target lies above it.
        start, begin = last.beta * SEARCH_STEP, last.model
    else:
        above = points[-2]
        start, begin = float(np.sqrt(above.beta * last.beta)), above.model

    def converge(trial, begin):
        smoother = [p for p in points if p.settled and p.beta > trial]
        if smoother:
            begin = min(smoother, key=lambda p: p.beta).model
        point = settle(trial, begin)
        points.append(point)
        return point, point.phi_d, point.model, point.settled

    _beta, found, search = trade_off_at_target(
        converge, start, begin, target_phi=target, max_fits=REFINE_FITS
    )
    reached = found is not None and bool(search["reached"])
    if reached:
        chosen = found
    else:
        # The misfit can fall across the target in a step (on BT-1B-04 from 1.06 to 0.73 of it
        # between trade-offs of 0.302 and 0.291), so no fit lands within the tolerance. The
        # discrepancy principle asks for a misfit no larger than the target, so the fit kept is
        # the smoothest settled fit under it, not the closest fit above it.
        # Where every fit under the target ran out of its budget, the settled fit closest to it
        # from above is kept, the smoothest of equal misfits, and its own misfit says whether
        # it fits.
        settled = _settled(points)
        under = [p for p in settled if np.sqrt(p.phi_d / target) <= 1.0 + tolerance]
        chosen = (
            max(under, key=lambda p: p.beta)
            if under
            else min(settled, key=lambda p: (p.phi_d, -p.beta))
            if settled
            else last
        )
    # Refining may have crossed the corner: a target met only on the flat arm is not met on
    # the curve the regularisation allows.
    ordered = sorted(_settled(points), key=lambda p: -p.beta)
    if turned([p for p in ordered if p.beta >= chosen.beta]):
        return _corner(points, target)
    return chosen, _record("landed_at_target", chosen, points, target, reached=reached)


def step_slope(above: Settled, below: Settled) -> float:
    """The fall in log misfit per unit of rise in log model norm from a fit to the next one
    down; NaN where the norm did not rise or a value is not positive."""

    values = (above.phi_d, below.phi_d, above.phi_m, below.phi_m)
    if not all(np.isfinite(v) and v > 0 for v in values):
        return float("nan")
    rise = np.log(below.phi_m) - np.log(above.phi_m)
    return float((np.log(above.phi_d) - np.log(below.phi_d)) / rise) if rise > 0 else float("nan")


def turned(points: list[Settled]) -> bool:
    """Whether the settled fits, highest trade-off first, have reached the flat arm of their
    L-curve: the last step flatter than ``FLAT_SLOPE`` after an earlier one at ``STEEP_SLOPE``
    or steeper."""

    slopes = [step_slope(a, b) for a, b in zip(points, points[1:], strict=False)]
    return (
        len(slopes) >= 2
        and np.isfinite(slopes[-1])
        and slopes[-1] < FLAT_SLOPE
        and any(np.isfinite(s) and s >= STEEP_SLOPE for s in slopes[:-1])
    )


def l_curve_corner(betas, phi_d, phi_m) -> tuple[int, float] | None:
    """The fit at the corner of an L-curve and its trade-off: the point where the curve of log
    misfit against log model norm turns most sharply from falling to flat (the greatest signed
    Menger curvature of a point with its neighbours), over fits at least ``MINIMUM_STEP`` apart.
    ``None`` where fewer than three such fits remain or the curve never turns that way."""

    points = [
        (index, float(np.log10(m)), float(np.log10(d)), float(b))
        for index, (b, d, m) in enumerate(zip(betas, phi_d, phi_m, strict=False))
        if b > 0 and d > 0 and m > 0 and np.isfinite(b) and np.isfinite(d) and np.isfinite(m)
    ]
    apart = points[:1]
    for point in points[1:]:
        if np.hypot(point[1] - apart[-1][1], point[2] - apart[-1][2]) >= MINIMUM_STEP:
            apart.append(point)
    best, best_curvature = None, 0.0
    for (_i0, x0, y0, _b0), (i1, x1, y1, b1), (_i2, x2, y2, _b2) in zip(
        apart, apart[1:], apart[2:], strict=False
    ):
        sides = (np.hypot(x1 - x0, y1 - y0), np.hypot(x2 - x1, y2 - y1), np.hypot(x2 - x0, y2 - y0))
        # Positive where the curve turns anticlockwise: from the arm on which the misfit falls
        # to the one on which only the model norm grows. The turn the other way, where a fit
        # leaves a trade-off too large to move its model, is no corner to stop at.
        turn = (x1 - x0) * (y2 - y1) - (y1 - y0) * (x2 - x1)
        curvature = 2.0 * turn / (sides[0] * sides[1] * sides[2])
        if curvature > best_curvature:
            best, best_curvature = (i1, b1), curvature
    return best


def _settled(points: list[Settled]) -> list[Settled]:
    """The fits that settled within their iteration budget, in the order searched."""

    return [p for p in points if p.settled]


def _corner(points: list[Settled], target: float) -> tuple[Settled, dict]:
    ordered = sorted(_settled(points) or points, key=lambda p: -p.beta)
    corner = l_curve_corner(
        [p.beta for p in ordered], [p.phi_d for p in ordered], [p.phi_m for p in ordered]
    )
    if corner is None:
        # Too few fits apart to measure a curvature: the last fit before the flat step.
        slopes = [step_slope(a, b) for a, b in zip(ordered, ordered[1:], strict=False)]
        flat = next((k for k, s in enumerate(slopes) if np.isfinite(s) and s < FLAT_SLOPE), None)
        index = flat if flat is not None else 0
    else:
        index = corner[0]
    chosen = ordered[index]
    record = _record("l_curve_corner", chosen, points, target, reached=False)
    record["reason"] = (
        "the settled fits' misfit stopped falling above its target "
        f"(normalised RMS {np.sqrt(min(p.phi_d for p in ordered) / target):.3g} at the lowest "
        f"trade-off searched, {min(p.beta for p in ordered):.3g})"
    )
    return chosen, record


def _record(rule: str, chosen: Settled, points: list[Settled], target: float, *, reached) -> dict:
    return {
        "rule": rule,
        "searched_from": "the smooth side",
        "reached": bool(reached),
        "beta": float(chosen.beta),
        "settled": bool(chosen.settled),
        **(
            {}
            if chosen.settled
            else {
                "unresolved": "no fit of the search settled within its iteration budget, so the "
                "trade-off was not chosen on the settled fits' curve"
            }
        ),
        "fits": [
            {
                "beta": p.beta,
                "normalised_rms": float(np.sqrt(max(p.phi_d, 0.0) / target)),
                "phi_m": p.phi_m,
                "settled": p.settled,
            }
            for p in sorted(points, key=lambda p: -p.beta)
        ],
    }
