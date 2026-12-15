"""Element ratios read with their censoring, and the intrusion-affinity screen.

**Censoring is the trap.** A ratio whose denominator was reported as below detection is not a
measurement, it is a bound: tantalum reported as ``<0.05`` means the true tantalum is smaller,
so the true Nb/Ta is *larger* than the number computed at the limit. Every ratio here therefore
carries whether it is measured or bounded and in which direction (:func:`ratio_table`), and only
measured ratios vote. Metal zonation ratios (``core.geochemistry.zonation_sources``) and the
intrusion-affinity screen read bounds through the same arithmetic.

**Intrusion affinity** (:func:`screen_intrusion_affinity`) places an intrusive sample on two
declared axes: how far its melt fractionated (low K/Rb, high Rb/Sr: the tin and tungsten side;
Blevin & Chappell 1992) and whether its Sr/Y is as high as in the hydrous arc magmas that form
porphyry copper-molybdenum deposits (Loucks 2014). The levels that split each ratio are
declared by the caller, because they are screening judgements rather than calibrated
boundaries.

Nothing here reads a file: the callers give the values as per-element tables
(:func:`wide_values`).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:  # pragma: no cover - import cost only matters at runtime
    import pandas as pd

__all__ = [
    "AFFINITY_CLASSES",
    "AffinityRatio",
    "AffinityScreen",
    "ratio_table",
    "screen_intrusion_affinity",
    "wide_values",
]


class Ratio(Protocol):
    """Any declared ratio: its name and the two elements it divides."""

    @property
    def name(self) -> str: ...
    @property
    def numerator(self) -> str: ...
    @property
    def denominator(self) -> str: ...


def wide_values(
    values: pd.DataFrame,
    censored: pd.DataFrame,
    *,
    over_limit: pd.DataFrame | None = None,
    missing: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """The four column groups :func:`ratio_table` reads, from per-element tables of one index.

    ``values`` holds each element's value, and for a censored entry its limit: a reading below
    detection is the bound it was reported against, never zero. ``missing`` (not analysed)
    defaults to wherever the value is absent; ``over_limit`` defaults to none.
    """

    import pandas as pd

    values = values.apply(pd.to_numeric, errors="coerce")
    flags = censored.reindex_like(values).fillna(False).astype(bool)
    above = (
        pd.DataFrame(False, index=values.index, columns=values.columns)
        if over_limit is None
        else over_limit.reindex_like(values).fillna(False).astype(bool)
    )
    absent = (
        values.isna()
        if missing is None
        else missing.reindex_like(values).fillna(True).astype(bool) | values.isna()
    )
    return pd.concat(
        {"value": values, "censored": flags, "over_limit": above, "missing": absent}, axis=1
    )


def ratio_table(wide: pd.DataFrame, ratios: Sequence[Ratio]) -> pd.DataFrame:
    """Per sample: each ratio, whether it is measured or a bound, from a :func:`wide_values` table.

    ``<ratio>_measured`` requires two exact values. ``<ratio>_bound`` records a safe upper or
    lower bound, including overrange measurements: a limit in the denominator or an overrange
    numerator makes the true ratio larger (``lower``), a limit in the numerator or an overrange
    denominator makes it smaller (``upper``). Two limits in the same direction leave the ratio
    indeterminate; no finite ratio is reported for that pair. A ratio with an element that was
    not analysed, or whose limit is unknown, is absent.
    """

    import numpy as np
    import pandas as pd

    value, censored = wide["value"], wide["censored"]
    over_limit, missing = wide["over_limit"], wide["missing"]
    table = pd.DataFrame(index=value.index)
    for spec in ratios:
        if spec.numerator not in value.columns or spec.denominator not in value.columns:
            continue
        top, bottom = value[spec.numerator], value[spec.denominator]
        valid = ~missing[spec.numerator] & ~missing[spec.denominator] & top.ge(0) & bottom.gt(0)
        ratio = (top / bottom.replace(0.0, np.nan)).where(valid)
        top_left, bottom_left = censored[spec.numerator], censored[spec.denominator]
        top_right, bottom_right = over_limit[spec.numerator], over_limit[spec.denominator]
        measured = valid & ~top_left & ~bottom_left & ~top_right & ~bottom_right
        bound = pd.Series(pd.NA, index=value.index, dtype="object")
        bound[valid & (top_right | bottom_left)] = "lower"
        bound[valid & (top_left | bottom_right)] = "upper"
        indeterminate = valid & ((top_left & bottom_left) | (top_right & bottom_right))
        bound[indeterminate] = "indeterminate"
        ratio = ratio.mask(indeterminate)
        table[spec.name] = ratio
        table[f"{spec.name}_measured"] = measured
        table[f"{spec.name}_bound"] = bound
    return table


#: Intrusion-affinity classes, in the order they are reported.
AFFINITY_CLASSES: tuple[str, ...] = ("Cu-Mo", "Sn-W", "mixed", "neither", "indeterminate")


@dataclass(frozen=True)
class AffinityRatio:
    """A ratio whose measured value on one ``side`` of ``level`` points to an affinity.

    On the other side the same measurement counts against that affinity. ``points_to`` is
    ``"Cu-Mo"`` (oxidised, hydrous, weakly fractionated porphyry magmas) or ``"Sn-W"``
    (strongly fractionated granites).
    """

    name: str
    numerator: str
    denominator: str
    points_to: Literal["Cu-Mo", "Sn-W"]
    side: Literal["above", "below"]
    level: float
    basis: str

    def __post_init__(self) -> None:
        if self.points_to not in ("Cu-Mo", "Sn-W") or self.side not in ("above", "below"):
            raise ValueError(f"{self.name}: points_to is Cu-Mo or Sn-W, side above or below")
        if not self.level > 0:
            raise ValueError(f"{self.name}: the level that splits a ratio must be positive")


@dataclass(frozen=True)
class AffinityScreen:
    """Per-sample affinity votes and classes, with the ratios behind them."""

    #: One row per sample: each ratio with its measured/bound flags, the votes and the class.
    table: pd.DataFrame
    #: Per ratio: measured and bounded counts, median and range of the measured, and how many
    #: measured values lie on the side that points to its affinity.
    summary: dict[str, dict[str, float | int | str | None]]
    classes: dict[str, int]
    verdict: str


def screen_intrusion_affinity(
    wide: pd.DataFrame, ratios: Sequence[AffinityRatio]
) -> AffinityScreen:
    """Each sample's Cu-Mo and Sn-W votes from its measured ratios, and the class they give.

    A measured ratio on its declared side votes for its affinity and on the other side against
    it; a bound or an indeterminate ratio does not vote, because a detection limit says which
    way the true ratio lies but not on which side of the level. An affinity is supported where
    its votes for outnumber its votes against. The class is ``Cu-Mo`` or ``Sn-W`` where only
    that affinity is supported, ``mixed`` where both are, ``neither`` where ratios were measured
    but support neither, and ``indeterminate`` where no ratio was measured.
    """

    import numpy as np
    import pandas as pd

    table = ratio_table(wide, ratios)
    votes = {
        (affinity, kind): pd.Series(0, index=table.index, dtype=int)
        for affinity in ("Cu-Mo", "Sn-W")
        for kind in ("for", "against")
    }
    summary: dict[str, dict[str, float | int | str | None]] = {}
    for spec in ratios:
        if spec.name not in table:
            summary[spec.name] = {"measured": 0, "status": "an element is not analysed"}
            continue
        measured = table[f"{spec.name}_measured"].astype(bool)
        value = table[spec.name]
        pointing = (value > spec.level) if spec.side == "above" else (value < spec.level)
        votes[(spec.points_to, "for")] += (measured & pointing).astype(int)
        votes[(spec.points_to, "against")] += (measured & ~pointing).astype(int)
        finite = value[measured].replace([np.inf, -np.inf], np.nan).dropna()
        bound = table[f"{spec.name}_bound"]
        summary[spec.name] = {
            "measured": len(finite),
            "lower_bounds": int(bound.eq("lower").sum()),
            "upper_bounds": int(bound.eq("upper").sum()),
            "indeterminate": int(bound.eq("indeterminate").sum()),
            "median": float(finite.median()) if len(finite) else None,
            "minimum": float(finite.min()) if len(finite) else None,
            "maximum": float(finite.max()) if len(finite) else None,
            "level": spec.level,
            "side": spec.side,
            "points_to": spec.points_to,
            f"pointing_to_{spec.points_to}": int((measured & pointing).sum()),
            "basis": spec.basis,
        }
    for (affinity, kind), series in votes.items():
        table[f"{affinity.replace('-', '_')}_votes_{kind}"] = series
    cu_mo = votes[("Cu-Mo", "for")] > votes[("Cu-Mo", "against")]
    sn_w = votes[("Sn-W", "for")] > votes[("Sn-W", "against")]
    voted = np.sum([series.to_numpy(int) for series in votes.values()], axis=0) > 0
    conditions = [~voted, (cu_mo & sn_w).to_numpy(bool), cu_mo.to_numpy(bool), sn_w.to_numpy(bool)]
    affinity = np.full(len(table), "neither", dtype=object)
    # The first condition that holds decides, as in a chain of if/elif.
    for condition, name in reversed(
        list(zip(conditions, ("indeterminate", "mixed", "Cu-Mo", "Sn-W"), strict=True))
    ):
        affinity[condition] = name
    table["affinity"] = affinity
    classes = {name: int(table["affinity"].eq(name).sum()) for name in AFFINITY_CLASSES}
    decided = {name: count for name, count in classes.items() if name != "indeterminate"}
    leading = max(decided, key=lambda name: decided[name]) if any(decided.values()) else None
    verdict = (
        f"no intrusive sample has a measured affinity ratio ({len(table)} screened)"
        if leading is None
        else f"{decided[leading]} of {sum(decided.values())} samples with measured ratios read "
        f"{leading}; " + ", ".join(f"{name} {count}" for name, count in classes.items())
    )
    return AffinityScreen(table=table, summary=summary, classes=classes, verdict=verdict)
