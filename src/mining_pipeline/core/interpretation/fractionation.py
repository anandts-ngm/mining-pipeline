"""Whether a pegmatite field fractionated far enough to carry rare elements.

A barren pegmatite and a fertile one can both assay near background for lithium, because the
rare-element minerals sit in internal zones a chip may miss entirely. What separates them is how
far the parent melt evolved, and three element ratios track that independently of which zone the
hammer happened to hit:

* **K/Rb** falls as the melt evolves, rubidium substituting into late K-feldspar and mica.
  Barren granites sit near 200-300; fertile pegmatites are usually below 100 and the most
  evolved below 30 (Trueman & Cerny 1982; Selway, Breaks & Tindle 2005).
* **Nb/Ta** falls the same way, tantalum being the heavier and later of the pair. Fertile
  systems are usually below about 8, strongly evolved near 1.
* **Zr/Hf** falls from the chondritic value near 38 towards 20 and below.

**Censoring is the trap.** A ratio whose denominator was reported as below detection is not a
measurement, it is a bound, and it points the wrong way for optimism: tantalum reported as
``<0.05`` means the true tantalum is smaller, so the true Nb/Ta is *larger* than the number
computed at the limit. Counting those as fertile manufactures fertility out of a detection
limit. Every ratio here therefore carries whether it is measured or bounded and in which
direction, and the fertile counts include measured ratios only.

The same censored-ratio arithmetic serves any element ratio (:func:`ratio_table`), so metal
zonation ratios and the intrusion-affinity screen read bounds exactly as the pegmatite screen
does. **Intrusion affinity** (:func:`screen_intrusion_affinity`) places an intrusive sample on
two declared axes: how far its melt fractionated (low K/Rb, high Rb/Sr: the tin and tungsten
side; Blevin & Chappell 1992) and whether its Sr/Y is as high as in the hydrous arc magmas that
form porphyry copper-molybdenum deposits (Loucks 2014). The levels that split each ratio are
declared by the caller, because they are screening judgements rather than calibrated
boundaries, and only measured ratios vote.

Nothing here reads a file: it takes the tidy results :mod:`core.assay_lab` produces, so the one
certificate parser in the repository stays the only one.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:  # pragma: no cover - import cost only matters at runtime
    import pandas as pd

__all__ = [
    "AFFINITY_CLASSES",
    "RATIOS",
    "AffinityRatio",
    "AffinityScreen",
    "FractionationScreen",
    "fractionation_table",
    "ratio_table",
    "screen_intrusion_affinity",
    "screen_pegmatites",
    "wide_values",
    "write_fractionation_screen",
]


class Ratio(Protocol):
    """Any declared ratio: its name and the two elements it divides."""

    @property
    def name(self) -> str: ...
    @property
    def numerator(self) -> str: ...
    @property
    def denominator(self) -> str: ...


@dataclass(frozen=True)
class RatioSpec:
    """One fractionation ratio: the pair, the fertile side, and where the threshold comes from."""

    name: str
    numerator: str
    denominator: str
    fertile_below: float
    basis: str


#: The three ratios, lower being more evolved in every case.
RATIOS: tuple[RatioSpec, ...] = (
    RatioSpec("K_Rb", "K", "Rb", 100.0, "Trueman & Cerny 1982; below 100 fertile, below 30 highly"),
    RatioSpec("Nb_Ta", "Nb", "Ta", 8.0, "below about 8 fertile, near 1 strongly evolved"),
    RatioSpec("Zr_Hf", "Zr", "Hf", 20.0, "chondritic near 38; below 20 evolved"),
)

#: Absolute contents worth carrying beside the ratios, all in ppm.
INDICATORS: tuple[str, ...] = ("Li", "Cs", "Ta", "Be", "Sn", "Rb", "Nb", "W")


@dataclass(frozen=True)
class FractionationScreen:
    """What the screen concluded, and on how much measured evidence."""

    samples: int
    table: pd.DataFrame
    #: Per ratio: measured count, bounded count, median of the measured, how many are fertile.
    summary: dict[str, dict[str, float | int | str | None]]
    #: Highest value seen for each indicator element, in ppm.
    indicator_max_ppm: dict[str, float | None]
    verdict: str


def _pivot(results: pd.DataFrame) -> pd.DataFrame:
    """One row per sample, one column per element, keeping the censoring flags beside it.

    The value is the one :func:`core.geochemistry.assay_lab.assay_selection` selects: a
    replicate is there to be compared, not to stand in for the thing it checks, and two methods
    without a declared preference leave the element unresolved (missing) for that sample, unless
    one is an ore-grade re-assay of a result over range.
    """

    import numpy as np
    import pandas as pd

    from mining_pipeline.core.geochemistry import assay_lab

    if "over_limit" not in results:
        results = results.assign(over_limit=False)
    first = assay_lab.selected_assays(results)
    first["value_ppm"] = pd.to_numeric(first["value_ppm"], errors="coerce")
    first["not_analysed"] = first["not_analysed"] | ~np.isfinite(first["value_ppm"])
    values = first.pivot(index="sample_id", columns="element", values="value_ppm")
    censored = first.pivot(index="sample_id", columns="element", values="censored")
    over_limit = first.pivot(index="sample_id", columns="element", values="over_limit")
    missing = first.pivot(index="sample_id", columns="element", values="not_analysed")
    return pd.concat(
        {
            "value": values,
            "censored": censored.fillna(False).astype(bool),
            "over_limit": over_limit.fillna(False).astype(bool),
            "missing": missing.fillna(True).astype(bool),
        },
        axis=1,
    ).sort_index()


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


def fractionation_table(results: pd.DataFrame) -> pd.DataFrame:
    """Per sample: each pegmatite ratio, whether it is measured or a bound, and the indicators.

    The ratios follow :func:`ratio_table`; the indicator contents keep their own flags.
    """

    wide = _pivot(results)
    value, censored = wide["value"], wide["censored"]
    over_limit, missing = wide["over_limit"], wide["missing"]
    table = ratio_table(wide, RATIOS)
    for element in INDICATORS:
        if element in value.columns:
            table[f"{element}_ppm"] = value[element].where(~missing[element])
            table[f"{element}_censored"] = censored[element]
            table[f"{element}_over_limit"] = over_limit[element]
    return table


def screen_pegmatites(results: pd.DataFrame) -> FractionationScreen:
    """Read the three ratios together and say whether the field reached rare-element grade.

    The verdict needs the ratios and the absolute contents to agree. Ratios alone can look
    evolved in a sample that is simply quartz-poor, and contents alone miss a fertile system
    sampled in its barren outer zone.
    """

    import numpy as np

    table = fractionation_table(results)
    summary: dict[str, dict[str, float | int | str | None]] = {}
    fertile_ratios = 0
    judged_ratios = 0
    for spec in RATIOS:
        if spec.name not in table:
            continue
        measured = (
            table[table[f"{spec.name}_measured"]][spec.name]
            .replace([np.inf, -np.inf], np.nan)
            .dropna()
        )
        bounded = int(table[f"{spec.name}_bound"].isin(("lower", "upper")).sum())
        passing = int((measured < spec.fertile_below).sum())
        summary[spec.name] = {
            "measured": len(measured),
            "bounded": bounded,
            "indeterminate": int(table[f"{spec.name}_bound"].eq("indeterminate").sum()),
            "median": float(measured.median()) if len(measured) else None,
            "minimum": float(measured.min()) if len(measured) else None,
            "fertile_below": spec.fertile_below,
            "fertile_count": passing,
            "basis": spec.basis,
        }
        judged_ratios += bool(len(measured))
        if len(measured) and passing > len(measured) / 2:
            fertile_ratios += 1

    indicator_max: dict[str, float | None] = {}
    reached: dict[str, float] = {}
    for element in INDICATORS:
        column = f"{element}_ppm"
        if column in table:
            measured_only = table.loc[
                ~table[f"{element}_censored"] & ~table[f"{element}_over_limit"], column
            ].dropna()
            indicator_max[element] = float(measured_only.max()) if len(measured_only) else None
            # An over-range result is at least its ceiling, so it shows a content was reached.
            at_least = table.loc[~table[f"{element}_censored"], column].dropna()
            if len(at_least):
                reached[element] = float(at_least.max())

    # Rare-element grade needs contents an order of magnitude above these, so the ceiling the
    # samples reached is the statement, not the ratios on their own. A content that was not
    # measured is unknown, never zero: only measured maxima of all three can say "not rich".
    grade = {"Li": 1000.0, "Cs": 100.0, "Ta": 50.0}
    rich = any(reached.get(element, 0.0) >= level for element, level in grade.items())
    untested = [element for element in grade if indicator_max.get(element) is None]
    contents = "rich" if rich else "poor" if not untested else "untested"
    # Two of the three ratios must be evolved. Ratios not measured could be either, so "not
    # evolved" needs enough measured ratios to rule two evolved ones out.
    unjudged = len(RATIOS) - judged_ratios
    ratios = (
        "evolved"
        if fertile_ratios >= 2
        else "not evolved"
        if fertile_ratios + unjudged < 2
        else "untested"
    )
    missing = (
        f"{', '.join(untested)} not measured" if untested else "the ratios not measured enough"
    )
    if contents == "rich" and ratios == "evolved":
        verdict = "rare-element fertile: ratios and contents agree"
    elif ratios == "evolved" and contents == "poor":
        lithium, caesium, tantalum = (indicator_max[element] or 0.0 for element in grade)
        verdict = (
            "fractionated but not rare-element fertile at the samples taken: the ratios evolved, "
            f"the contents did not (Li {lithium:,.0f}, Cs {caesium:,.0f}, Ta {tantalum:,.0f} ppm)"
        )
    elif ratios == "evolved":
        verdict = f"fractionated; rare-element contents not tested ({missing})"
    elif contents == "rich" and ratios == "not evolved":
        verdict = "rare-element contents without evolved ratios: check the sample population"
    elif contents == "rich":
        verdict = (
            "rare-element contents; whether the ratios evolved is not tested (fewer than two "
            "ratios measured)"
        )
    elif contents == "poor" and ratios == "not evolved":
        verdict = "not fractionated and not rare-element bearing at the samples taken"
    else:
        parts = [
            *([f"{', '.join(untested)} not measured"] if untested else []),
            *(["fewer than two ratios measured"] if ratios == "untested" else []),
        ]
        verdict = f"not tested: {'; '.join(parts)}"
    return FractionationScreen(
        samples=int(len(table)),
        table=table,
        summary=summary,
        indicator_max_ppm=indicator_max,
        verdict=verdict,
    )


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


def write_fractionation_screen(
    lab_root: Path,
    output_dir: Path,
    *,
    data_prefix: str,
    samples: Path | None = None,
    lithology_contains: str = "PEGMATITE",
) -> tuple[FractionationScreen, tuple[Path, ...]]:
    """Screen every certificate under ``lab_root`` and write the table, the summary and the points.

    ``samples`` is the located sampling database; when given, the screen is restricted to the
    lithology named by ``lithology_contains`` and the output carries geometry so the result can
    be read on a map. The certificates are never modified - the methodology requires the lab's
    bytes as delivered, and this writes a derived view beside them.
    """

    import json

    import pandas as pd

    from mining_pipeline.core.geochemistry import assay_lab
    from mining_pipeline.core.spatial.vector_io import read_layer_as_written

    harvest = assay_lab.read_certificates_under(lab_root)
    if not harvest.certificates:
        raise ValueError(f"no SGS certificate found under {lab_root}")
    # Jobs may disagree on an analytical contract for an element this screen never reads, so the
    # tidy rows are concatenated rather than merged through combine_certificates.
    results = pd.concat([c.results for c in harvest.certificates], ignore_index=True)

    points = None
    lithology: dict[str, str] = {}
    if samples is not None and Path(samples).is_file():
        points = read_layer_as_written(samples, "rockchip_sample_point")
        points["sample_id"] = points["sample_id"].astype(str).str.strip()
        lithology = dict(
            zip(
                points["sample_id"],
                points["lithology"].astype(str).str.upper().str.strip(),
                strict=False,
            )
        )
        chosen = {s for s, value in lithology.items() if lithology_contains in value}
        results = results[results["sample_id"].isin(chosen)]

    screen = screen_pegmatites(results)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{data_prefix}_Fractionation_Screen"

    table = screen.table.reset_index()
    if lithology:
        table["lithology"] = table["sample_id"].map(lithology)
    written: list[Path] = [output_dir / f"{stem}.csv"]
    table.to_csv(written[0], index=False)

    if points is not None:
        located = points.merge(table, on="sample_id", how="inner")
        if len(located):
            package = output_dir / f"{stem}.gpkg"
            if package.exists():
                package.unlink()
            located.to_file(package, layer="fractionation_sample", driver="GPKG")
            written.append(package)

    document = output_dir / f"{stem}.json"
    document.write_text(
        json.dumps(
            {
                "lab_root": str(lab_root),
                "certificates": [c.source.name for c in harvest.certificates],
                "unreadable": [p.name for p, _ in harvest.unreadable],
                "lithology_filter": lithology_contains if lithology else None,
                "samples": screen.samples,
                "verdict": screen.verdict,
                "ratios": screen.summary,
                "indicator_max_ppm": screen.indicator_max_ppm,
                "censoring_note": (
                    "only ratios of two exact results enter measured fertile counts; lower and "
                    "upper limits propagate to ratio bounds, and two limits in the same direction "
                    "leave the ratio indeterminate"
                ),
            },
            indent=2,
            default=str,
        )
        + "\n",
        encoding="utf-8",
    )
    written.append(document)
    return screen, tuple(written)
