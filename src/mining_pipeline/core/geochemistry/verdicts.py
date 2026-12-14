"""Every verdict a result is given against a fence, and verdicts read back as a run wrote them.

A verdict is true (above the fence), false (not above it) or unknown (the result cannot settle
which side it lies on). The rule is in one place so the runs, the deposit scoring, the drill
readings and the kriged indicators cannot judge one result differently. Nothing here depends on
how a fence was drawn (``geochem.background_fence``) or on geostatistics, which reads it.
"""

from __future__ import annotations

__all__ = ["screen", "written_verdicts"]


def screen(
    values,
    fence,
    *,
    censored=None,
    limits=None,
    over_range=None,
    below_limit_judged: bool = True,
):
    """Each result against ``fence`` (one level, or one per result) as a nullable boolean: true
    above it, false not above it, and missing where the result cannot settle which side of the
    fence it lies on. Every verdict against a fence is given here.

    A measured result is above the fence or not. An over-range result (``over_range``) is known
    only to exceed its ceiling, its value: it is above where its ceiling is at or above the
    fence (it exceeds the ceiling, so it exceeds a fence equal to it), and unknown otherwise,
    since its true value may lie on either side. A result below detection
    (``censored``) is known not to be above where its detection limit (``limits``) is at or
    below the fence, and unknown where the limit lies above the fence or was not recorded;
    ``below_limit_judged=False`` leaves every result below detection unknown. A result without
    a value, or without a fence, is unknown.
    """

    import numpy as np
    import pandas as pd

    index = values.index if isinstance(values, pd.Series) else None
    value = np.asarray(values, dtype=float)
    shape = value.shape
    level = np.broadcast_to(np.asarray(np.nan if fence is None else fence, dtype=float), shape)
    below = np.zeros(shape, bool) if censored is None else np.asarray(censored, dtype=bool)
    over = np.zeros(shape, bool) if over_range is None else np.asarray(over_range, dtype=bool)
    limit = np.full(shape, np.nan) if limits is None else np.asarray(limits, dtype=float)
    fenced = ~np.isnan(level)
    with np.errstate(invalid="ignore"):
        above = value > level
        exceeds = value >= level
        cleared = limit <= level
    verdict = pd.array(np.full(shape, None), dtype="boolean")
    measured = fenced & ~below & ~over & ~np.isnan(value)
    verdict[measured] = above[measured]
    verdict[fenced & over & exceeds] = True
    if below_limit_judged:
        verdict[fenced & below & cleared] = False
    return pd.Series(verdict, index=index)


def written_verdicts(series):
    """Verdicts against a fence as a run wrote them (``True``, ``False`` or empty, in any case)
    read back as true, false and missing, a nullable boolean. A missing verdict is a result its
    fence could not judge, which is not a result at or below its fence, so it stays missing."""

    import pandas as pd

    text = pd.Series(series).astype("string").str.strip().str.casefold()
    out = pd.Series(pd.NA, index=text.index, dtype="boolean")
    out[text.eq("true").fillna(False).to_numpy(bool)] = True
    out[text.eq("false").fillna(False).to_numpy(bool)] = False
    return out
