"""How strongly a deposit-hypothesis body's evidence favours its leading deposit model over barren
ground, in the bands every reader of the bodies uses, and the rule read from them.

The rule is held here once (the owner's decisions of 30 November and 8 December 2026): a body
glows in the 3-D view by its leading deposit model's Bayes factor against barren ground alone
(:func:`glow_band`, :func:`glows_in_view`), whatever its run ranks first, and a deposit-body hole
aims at every body that glows (``core.drilling.body_holes``). A body whose run ranks barren ground
first (:func:`evidence_band` reads it ``barren``) glows where its factor is 3 or more, drawn solid
as every body is, its label saying barren ground is first (``products.scene_deposits``); its hole
is drilled on its evidence after the holes of the bodies whose run ranks a deposit model first,
and flagged as such (the owner's decision of 8 December 2026).

The deposit maps read the same bands for the same purpose, how strongly the evidence favours
the deposit models over barren ground: their map of the deposit model ranked first is drawn
faint where the factor of the deposit models together against barren ground falls below every
band (:func:`below_bands`).
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

__all__ = [
    "BARREN_BAND",
    "EVIDENCE_BANDS",
    "GLOWING_BANDS",
    "TIE",
    "WEAK_BAND",
    "WEAK_BELOW",
    "area_name",
    "band_bounds",
    "below_bands",
    "evidence_band",
    "factor_text",
    "glow_band",
    "glows_in_view",
    "ranked_bodies",
]

#: The bands of evidence a Bayes factor falls in, by its lower bound, on the scale of Kass and
#: Raftery (1995, Journal of the American Statistical Association 90: 773-795, section 3.2):
#: below 3 not worth more than a bare mention, 3 to 20 positive, 20 to 150 strong, 150 and more
#: very strong. A factor at a bound up to rounding (``TIE``) is in the band above it.
EVIDENCE_BANDS = ((150.0, "very strong"), (20.0, "strong"), (3.0, "positive"))
#: The bands a body glows in: every band of ``EVIDENCE_BANDS``, from positive evidence up.
GLOWING_BANDS = tuple(band for _, band in EVIDENCE_BANDS)
#: A body whose run ranks barren ground first, whatever its leading deposit model's factor.
BARREN_BAND = "barren"
#: A body whose leading deposit model's factor is below every band, or not recorded.
WEAK_BAND = "weak"
#: The factor below which evidence falls below every band (3): not worth more than a bare
#: mention.
WEAK_BELOW = min(bound for bound, _band in EVIDENCE_BANDS)
#: Two Bayes factors within a part in a billion are one: bodies whose evidence the run read at
#: the same levels score the same factor up to rounding, and share a rank; a factor recorded at
#: a band's bound up to rounding reaches it.
TIE = 1e-9


def band_bounds() -> dict[str, str]:
    """The bounds of the bands as a page prints them, by the name a text gives each: the lower
    bound of each band of :data:`EVIDENCE_BANDS` (``positive_from``, ``strong_from``,
    ``very_strong_from``) and the factor below which evidence is weak (``weak_below``). A text
    for readers takes its bounds from here rather than writing them, so it says what the code
    does."""

    bounds = {f"{band.replace(' ', '_')}_from": bound for bound, band in EVIDENCE_BANDS}
    bounds["weak_below"] = WEAK_BELOW
    return {name: f"{bound:g}" for name, bound in bounds.items()}


def area_name(value) -> str | None:
    """A body's recorded area, None where the run recorded none (blank or not a number)."""

    if value is None or (isinstance(value, float) and math.isnan(value)) or str(value) == "":
        return None
    return str(value)


def glow_band(factor: float | None) -> str:
    """The band of evidence (``EVIDENCE_BANDS``) a body's leading deposit model's Bayes factor
    against barren ground falls in, whatever its run ranks first: the band the 3-D view glows it
    by; ``weak`` below 3 or where no factor is recorded."""

    if factor is None or not math.isfinite(factor):
        return WEAK_BAND
    for bound, band in EVIDENCE_BANDS:
        if factor >= bound or math.isclose(factor, bound, rel_tol=TIE):
            return band
    return WEAK_BAND


def glows_in_view(factor: float | None) -> bool:
    """Whether a body glows in the 3-D view: its leading deposit model's Bayes factor against
    barren ground is at least 3, whatever its run ranks first."""

    return glow_band(factor) in GLOWING_BANDS


def below_bands(factors) -> np.ndarray:
    """Whether each Bayes factor of ``factors`` lies below every band (``WEAK_BELOW``), as
    :func:`glow_band` reads a finite factor, one at the bound up to rounding (``TIE``) reaching
    it: for a map of many cells at once. Unlike a body's factor, a map's has no 'not recorded':
    NaN (a cell nothing observes) is not below the bands, nor is an unbounded factor."""

    factors = np.asarray(factors, dtype=float)
    with np.errstate(invalid="ignore"):
        reaches = (factors >= WEAK_BELOW) | np.isclose(factors, WEAK_BELOW, rtol=TIE, atol=0.0)
    return ~reaches & ~np.isnan(factors)


def evidence_band(factor: float | None, barren_first: bool) -> str:
    """A body's band as the deposit-body holes read it: ``barren`` where its run ranks barren
    ground first, else the band its leading deposit model's factor falls in (:func:`glow_band`)."""

    return BARREN_BAND if barren_first else glow_band(factor)


def factor_text(value: float) -> str:
    """A Bayes factor for reading: two significant figures, never in scientific notation."""

    if not math.isfinite(value):
        return "unbounded" if value > 0 else "undefined"
    if value >= 100:
        return f"{value:,.0f}"
    if value >= 0.01:
        return f"{value:.2g}" if value < 10 else f"{value:.0f}"
    return "<0.01"


def ranked_bodies(bodies) -> dict[str, dict[str, Any]]:
    """Each body of a deposit-hypotheses run (its ``bodies`` layer: ``target``, ``area``,
    ``leading_bayes_factor``) with the area it is ranked in, its rank there and how many bodies
    it is ranked among: within each area (the bodies of no area form one group), by the Bayes
    factor against barren ground of the leading deposit model, highest first, equal factors up
    to ``TIE`` sharing a rank."""

    from mining_pipeline.core.datasets.values import optional_finite

    groups: dict[str | None, list[tuple[str, float]]] = {}
    for row in bodies.itertuples():
        factor = optional_finite(getattr(row, "leading_bayes_factor", None))
        groups.setdefault(area_name(row.area), []).append(
            (str(row.target), -math.inf if factor is None else factor)
        )
    ranked = {}
    for area, members in groups.items():
        for target, factor in members:
            rank = 1 + sum(
                other > factor and not math.isclose(other, factor, rel_tol=TIE)
                for _, other in members
            )
            ranked[target] = {"area": area, "rank": rank, "ranked": len(members)}
    return ranked
