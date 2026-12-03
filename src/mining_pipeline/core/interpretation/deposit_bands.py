"""How strongly a deposit-hypothesis body's evidence favours its leading deposit model over barren
ground, in the bands every reader of the bodies uses, and the two rules read from them.

The rule has two named parts, held here once (the owner's decisions of 30 November 2026):

- A body glows in the 3-D view by its leading deposit model's Bayes factor against barren ground
  alone (:func:`glow_band`, :func:`glows_in_view`), whatever its run ranks first, so a body whose
  run ranks barren ground first and whose factor is 3 or more glows too, a second-tier candidate
  drawn solid as every body is, its label saying barren ground is first
  (``products.scene_deposits``).
- A deposit-body hole aims at a body only where its run ranks a deposit model above barren ground
  and that model's factor is 3 or more (:func:`aimed_at`, on :func:`evidence_band`), the glowing
  bodies whose run ranks a deposit model first (``core.drilling.body_holes``); the glowing bodies
  whose run ranks barren ground first are listed, not drilled.
"""

from __future__ import annotations

import math
from typing import Any

__all__ = [
    "BARREN_BAND",
    "EVIDENCE_BANDS",
    "GLOWING_BANDS",
    "TIE",
    "WEAK_BAND",
    "aimed_at",
    "evidence_band",
    "factor_text",
    "glow_band",
    "glows_in_view",
    "ranked_bodies",
]

#: The bands of evidence a Bayes factor falls in, by its lower bound, on the scale of Kass and
#: Raftery (1995, Journal of the American Statistical Association 90: 773-795, section 3.2):
#: below 3 not worth more than a bare mention, 3 to 20 positive, 20 to 150 strong, above 150 very
#: strong. A factor at a bound up to rounding (``TIE``) is in the band above it.
EVIDENCE_BANDS = ((150.0, "very strong"), (20.0, "strong"), (3.0, "positive"))
#: The bands a body glows in: every band of ``EVIDENCE_BANDS``, from positive evidence up.
GLOWING_BANDS = tuple(band for _, band in EVIDENCE_BANDS)
#: A body whose run ranks barren ground first, whatever its leading deposit model's factor.
BARREN_BAND = "barren"
#: A body whose leading deposit model's factor is below every band, or not recorded.
WEAK_BAND = "weak"
#: Two Bayes factors within a part in a billion are one: bodies whose evidence the run read at
#: the same levels score the same factor up to rounding, and share a rank; a factor recorded at
#: a band's bound up to rounding reaches it.
TIE = 1e-9


def _area(value) -> str | None:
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


def aimed_at(band: str) -> bool:
    """Whether a deposit-body hole aims at a body of ``band`` (:func:`evidence_band`): its run
    ranks a deposit model above barren ground and that model's Bayes factor against barren ground
    is at least 3: a body that glows in the 3-D view, its run ranking a deposit model first."""

    return band in GLOWING_BANDS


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
        groups.setdefault(_area(row.area), []).append(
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
