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

Nothing here reads a file: it takes the tidy results :mod:`core.assay_lab` produces, so the one
certificate parser in the repository stays the only one.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - import cost only matters at runtime
    import pandas as pd

__all__ = [
    "RATIOS",
    "FractionationScreen",
    "fractionation_table",
    "screen_pegmatites",
    "write_fractionation_screen",
]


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

    Where an element was measured by more than one analyte - gold by fire assay and by AAS, the
    lab's own replicates - the first non-censored measurement wins, because a replicate is there
    to be compared, not averaged into the thing it checks.
    """

    import numpy as np
    import pandas as pd

    frame = results[results["element"].notna()].copy()
    frame["value_ppm"] = pd.to_numeric(frame["value_ppm"], errors="coerce")
    if "over_limit" not in frame:
        frame["over_limit"] = False
    frame["not_analysed"] = frame["not_analysed"] | ~np.isfinite(frame["value_ppm"])
    frame["rank"] = frame["not_analysed"].astype(int) * 2 + (
        frame["censored"] | frame["over_limit"]
    ).astype(int)
    frame = frame.sort_values(["sample_id", "element", "rank"], kind="stable")
    # Keep one complete analytical row: groupby.first can combine one row's value with
    # another row's qualifier when any of its fields is missing.
    first = frame.drop_duplicates(["sample_id", "element"])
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


def fractionation_table(results: pd.DataFrame) -> pd.DataFrame:
    """Per sample: each ratio, whether it is measured or a bound, and the indicator contents.

    ``<ratio>_measured`` requires two exact values. ``<ratio>_bound`` records a safe upper or
    lower bound, including overrange measurements. Two limits in the same direction leave
    the ratio indeterminate; no finite ratio is reported for that pair.
    """

    import numpy as np
    import pandas as pd

    wide = _pivot(results)
    value, censored = wide["value"], wide["censored"]
    over_limit, missing = wide["over_limit"], wide["missing"]
    table = pd.DataFrame(index=value.index)
    for spec in RATIOS:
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
        if len(measured) and passing > len(measured) / 2:
            fertile_ratios += 1

    indicator_max: dict[str, float | None] = {}
    for element in INDICATORS:
        column = f"{element}_ppm"
        if column in table:
            measured_only = table.loc[
                ~table[f"{element}_censored"] & ~table[f"{element}_over_limit"], column
            ].dropna()
            indicator_max[element] = float(measured_only.max()) if len(measured_only) else None

    lithium = indicator_max.get("Li") or 0.0
    caesium = indicator_max.get("Cs") or 0.0
    tantalum = indicator_max.get("Ta") or 0.0
    # Rare-element grade needs contents an order of magnitude above these, so the ceiling the
    # samples reached is the statement, not the ratios on their own.
    rich = lithium >= 1000.0 or caesium >= 100.0 or tantalum >= 50.0
    if rich and fertile_ratios >= 2:
        verdict = "rare-element fertile: ratios and contents agree"
    elif fertile_ratios >= 2:
        verdict = (
            "fractionated but not rare-element fertile at the samples taken: the ratios evolved, "
            f"the contents did not (Li {lithium:,.0f}, Cs {caesium:,.0f}, Ta {tantalum:,.0f} ppm)"
        )
    elif rich:
        verdict = "rare-element contents without evolved ratios: check the sample population"
    else:
        verdict = "not fractionated and not rare-element bearing at the samples taken"
    return FractionationScreen(
        samples=int(len(table)),
        table=table,
        summary=summary,
        indicator_max_ppm=indicator_max,
        verdict=verdict,
    )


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

    import geopandas as gpd
    import pandas as pd

    from mining_pipeline.core.geochemistry import assay_lab

    harvest = assay_lab.read_certificates_under(lab_root)
    if not harvest.certificates:
        raise ValueError(f"no SGS certificate found under {lab_root}")
    # Jobs may disagree on an analytical contract for an element this screen never reads, so the
    # tidy rows are concatenated rather than merged through combine_certificates.
    results = pd.concat([c.results for c in harvest.certificates], ignore_index=True)

    points = None
    lithology: dict[str, str] = {}
    if samples is not None and Path(samples).is_file():
        points = gpd.read_file(samples, layer="rockchip_sample_point")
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
