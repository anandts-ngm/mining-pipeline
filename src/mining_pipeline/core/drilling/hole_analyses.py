"""A drilled hole's analyses, from the values read to the composites a calculation takes.

Each analysis is a row of :data:`READING_COLUMNS`: a historical register's assay of a sample
interval (:func:`historical_analyses`) or a core pXRF reading at a depth on the reference
instrument's scale (:func:`core_pxrf_analyses`, :func:`series_analyses`). :func:`analysed` takes
them through the same steps whichever reading they come from: a reading below the bottom of its
hole is set aside, a point reading is given the stretch of core it stands for
(:func:`point_supported`), one method is kept per interval (:func:`preferred_analyses`), an
interval that cannot be composited is withheld (:func:`withheld_analyses`), and the rest are
composited with the range a reading below detection or a conversion leaves open
(:func:`censored_composites`, :func:`composite_range`). ``hole_evidence`` places the holes these
analyses belong to.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.logged_holes import sample_reliability

if TYPE_CHECKING:
    from mining_pipeline.core.drilling.core_pxrf import CorePXRF

__all__ = [
    "CONVERSION_RANGE_SD",
    "READING_COLUMNS",
    "SET_ASIDE",
    "SET_ASIDE_COLUMNS",
    "WITHHELD",
    "analysed",
    "censored_composites",
    "composite_columns",
    "composite_range",
    "core_pxrf_analyses",
    "historical_analyses",
    "method_precedence",
    "point_supported",
    "preferred_analyses",
    "series_analyses",
    "withheld_analyses",
    "withheld_counts",
]

#: Columns every analysis carries: a historical one (:func:`historical_analyses`) from the
#: start, a core pXRF reading (:func:`core_pxrf_analyses`, which adds its depth and conversion)
#: once :func:`point_supported` has given it its core.
READING_COLUMNS = [
    "hole_id",
    "sample_id",
    "from_m",
    "to_m",
    "element",
    "value",
    "unit",
    "method",
    "checked",
    "flagged",
    "reliability",
    "source",
    "censored",
    "detection_limit",
]


def method_precedence(analysis: dict[str, Any]) -> tuple[str, ...]:
    """The declared order in which analytical methods are preferred, checked against the columns.

    ``analysis`` is the ``holes.historical.analyses`` block. An element read from columns of more
    than one method needs every one of them in ``method_precedence``: which analysis of a sample
    counts must be a declared choice, never the order the columns happen to be listed in.
    """

    precedence = tuple(analysis.get("method_precedence", ()))
    for element, rule in analysis["elements"].items():
        methods = {item["method"] for item in rule["columns"]}
        missing = sorted(methods - set(precedence))
        if len(methods) > 1 and missing:
            raise ValueError(
                f"{element} is analysed by {sorted(methods)}; declare their order in "
                f"holes.historical.analyses.method_precedence (missing {missing})"
            )
    return precedence


def preferred_analyses(analyses: pd.DataFrame, precedence) -> pd.DataFrame:
    """One analysis per hole, element, source and interval: that of the most preferred method.

    A sample interval analysed by several methods (a chemical and a spectral reading of one
    pulp) keeps the method earliest in ``precedence``; another method's value enters only where
    the preferred one gave none. Methods not in ``precedence`` come after those that are. Within
    one method the first analysis in input order is kept, and the result is sorted by depth with
    a stable sort, so the choice never depends on how a sort happens to order equal depths.
    """

    if analyses.empty:
        return analyses
    rank = {method: index for index, method in enumerate(precedence)}
    ranked = analyses.assign(_rank=analyses.method.map(rank).fillna(len(rank)).to_numpy(float))
    ranked = ranked.sort_values(
        ["hole_id", "element", "source", "from_m", "to_m", "_rank"], kind="stable"
    )
    return ranked.drop_duplicates(["hole_id", "element", "source", "from_m", "to_m"]).drop(
        columns="_rank"
    )


def analysed(
    readings: pd.DataFrame,
    lengths: Mapping[str, float],
    spacing: Mapping[str, float],
    *,
    precedence: Sequence[str],
    composite_length_m: float,
    minimum_coverage: float,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, dict[str, Any]]:
    """``readings`` (:data:`READING_COLUMNS`) as the holes' analyses: those below the bottom of
    their hole (``lengths``) set aside, point readings given the core they stand for (each hole's
    widest reading ``spacing``), one method kept per interval (``precedence``), those that cannot
    be composited withheld, and the rest composited.

    Returns the analyses, each marked ``composited`` where it entered a composite, the
    composites, the samples set aside and withheld (:data:`SET_ASIDE_COLUMNS`) and their counts.
    """

    from mining_pipeline.core.drilling.drillholes import beyond_recorded_depth

    reasons = beyond_recorded_depth(
        readings, dict(lengths), point_column="depth_m" if "depth_m" in readings else None
    )
    set_aside = _set_aside_samples(readings[reasons.ne("")], reasons, lengths, SET_ASIDE)
    # Point readings are given the core they stand for only once those below the bottom of the
    # hole are gone, so no kept reading reaches halfway towards one that cannot be there.
    analyses = point_supported(readings[reasons.eq("")].reset_index(drop=True), dict(spacing))
    preferred = preferred_analyses(analyses[analyses.reliability > 0], precedence)
    unfit = withheld_analyses(preferred)
    entering = preferred[unfit.eq("")]
    analyses = analyses.assign(composited=analyses.index.isin(entering.index))
    composited = censored_composites(
        entering, length_m=composite_length_m, minimum_coverage=minimum_coverage
    )
    withheld = _set_aside_samples(preferred[unfit.ne("")], unfit, lengths, WITHHELD)
    counts = {
        "analyses": len(analyses),
        "withheld_analyses": int(analyses.flagged.sum()) if len(analyses) else 0,
        "superseded_analyses": int(len(analyses[analyses.reliability > 0]) - len(preferred)),
        "set_aside_analyses": int(reasons.ne("").sum()),
        "set_aside_samples": len(set_aside),
        "withheld_interval_analyses": int(unfit.ne("").sum()),
        "withheld_intervals": withheld_counts(unfit),
        "composites": len(composited),
    }
    return analyses, composited, pd.concat([set_aside, withheld], ignore_index=True), counts


def core_pxrf_analyses(core: CorePXRF, recents: Sequence[dict[str, Any]]) -> list[dict]:
    """The analyses each hole's ``pxrf_elements`` take from its core pXRF series.

    The series is the one :func:`~mining_pipeline.core.drilling.core_pxrf.read_core_pxrf`
    put on the reference instrument's scale. The readings are points (``depth_m``);
    :func:`point_supported` later gives each the core it stands for, so files read at
    different spacings and re-reads of the same core tile the hole instead of overlapping. A
    reading below detection is a measured low, kept as zero with its limit. A reading of
    another instrument converted to the reference's scale is its own method and carries its
    conversion's scatter (``conversion_log_sd``), which its composite turns into a range
    (:func:`censored_composites`). Every reading of the series is one ``series``, so it is drawn as
    one track whichever instrument read each depth.
    """

    declared = {str(recent["hole_id"]): recent for recent in recents if recent.get("core_pxrf")}
    return series_analyses(
        core.series,
        reference=core.reference,
        elements={hole: recent["pxrf_elements"] for hole, recent in declared.items()},
        sources={
            hole: recent.get("pxrf_source", "recent core pXRF") for hole, recent in declared.items()
        },
    )


def series_analyses(
    series: pd.DataFrame,
    *,
    reference: str | None,
    elements: Mapping[str, Mapping[str, Mapping[str, Any]]],
    sources: Mapping[str, str],
) -> list[dict]:
    """The analyses of a core pXRF series on the ``reference`` instrument's scale
    (``core_pxrf.CorePXRF.series``, or a database run's ``pXRF_Reference_Scale`` table): for each
    hole of ``elements``, the elements it declares (each with its ``unit``, the ``factor`` from
    ppm and the ``reliability``), with the hole's analysis ``sources``. Holes not in ``elements``
    are not read (:func:`core_pxrf_analyses`)."""

    wanted = {element for rules in elements.values() for element in rules}
    rows = []
    for row in series[series.element.isin(wanted)].to_dict("records"):
        hole = str(row["hole_id"])
        rule = elements.get(hole, {}).get(row["element"])
        if rule is None:
            continue
        factor = float(rule.get("factor", 1.0))
        censored = bool(row["censored"])
        value = 0.0 if censored else float(row["value_ppm"]) * factor
        if not math.isfinite(value):
            continue
        method = f"core pXRF {row['instrument']}"
        if bool(row["converted"]):
            method += f" on the {reference} scale"
        rows.append(
            {
                "hole_id": hole,
                "sample_id": row["sample_id"],
                "source_file": row["source_file"],
                # A point reading is given the core it stands for by :func:`point_supported`.
                "from_m": math.nan,
                "to_m": math.nan,
                "depth_m": float(row["depth_m"]),
                "element": row["element"],
                "value": value,
                "unit": rule["unit"],
                "method": method,
                "mode": row["mode"],
                "converted": bool(row["converted"]),
                "conversion_factor": float(row["conversion_factor"]),
                "conversion_log_sd": (
                    float(row["conversion_log_sd"]) if bool(row["converted"]) else 0.0
                ),
                "series": f"core pXRF on the {reference} scale",
                "checked": False,
                "flagged": False,
                "reliability": float(rule["reliability"]),
                "source": sources[hole],
                "censored": censored,
                "detection_limit": (
                    float(row["detection_limit_ppm"]) * factor if censored else float("nan")
                ),
            }
        )
    return rows


def censored_composites(
    analyses: pd.DataFrame,
    *,
    length_m: float,
    minimum_coverage: float,
    group: Sequence[str] = ("hole_id", "element", "source"),
    columns: Sequence[str] = ("value", "reliability"),
) -> pd.DataFrame:
    """Fixed-length composites of each ``group``, keeping the range readings below detection
    leave open.

    ``analyses`` hold interval rows (``from_m``, ``to_m``) with ``value``, ``censored`` and
    ``detection_limit``. A composite's ``censored`` is the share of its analysed length below
    detection and ``censored_bound`` that share times the limits, so its true value lies
    between ``value`` and ``value + censored_bound``; where part of it has no recorded limit
    the bound is left open (NaN).

    Analyses converted from another instrument's scale carry ``conversion_log_sd``, the scatter
    of their conversion, and are taken to lie within its central 90 %
    (:data:`CONVERSION_RANGE_SD` standard deviations of the log ratio either side). A composite of
    them then also carries ``conversion_below`` and ``conversion_above``, the length-weighted
    widening that range adds, so its true value lies between ``value - conversion_below`` and
    ``value + censored_bound + conversion_above`` (:func:`composite_range`).
    """

    from mining_pipeline.core.drilling.drillholes import composites

    converted = "conversion_log_sd" in analyses
    extra = ["conversion_below", "conversion_above"] if converted else []
    rows = []
    for keys, block in analyses.groupby(list(group)):
        censored = block.censored.astype(bool)
        block = block.assign(
            censored=censored.astype(float),
            censored_bound=block.detection_limit.where(censored, 0.0),
        )
        if converted:
            spread = 10 ** (CONVERSION_RANGE_SD * block.conversion_log_sd.fillna(0.0))
            high = block.value.where(~censored, block.detection_limit)
            block = block.assign(
                conversion_below=block.value * (1 - 1 / spread),
                conversion_above=high * (spread - 1),
            )
        table = composites(
            block,
            columns=[*columns, "censored", "censored_bound", *extra],
            length_m=length_m,
            minimum_coverage=minimum_coverage,
        )
        if table.empty:
            continue
        table = table[table.value.notna()]
        # A limit missing from part of a composite leaves its upper bound open, not lower.
        open_bound = table.censored_bound_coverage < table.value_coverage
        table = table.assign(censored_bound=table.censored_bound.where(~open_bound, np.nan)).drop(
            columns=[
                "censored_coverage",
                "censored_bound_coverage",
                *(f"{column}_coverage" for column in extra),
            ]
        )
        rows.append(table.assign(**dict(zip(group[1:], keys[1:], strict=True))))
    if not rows:
        return pd.DataFrame(columns=composite_columns(group, columns, converted=converted))
    return pd.concat(rows, ignore_index=True)


def composite_columns(
    group: Sequence[str] = ("hole_id", "element", "source"),
    columns: Sequence[str] = ("value", "reliability"),
    *,
    converted: bool = False,
) -> list[str]:
    """The columns of :func:`censored_composites`' table for the same ``group`` and
    ``columns``, which an empty table keeps."""

    extra = ["conversion_below", "conversion_above"] if converted else []
    averaged = [name for column in columns for name in (column, f"{column}_coverage")]
    return [group[0], "from_m", "to_m", *averaged, "censored", "censored_bound", *extra, *group[1:]]


#: A converted reading is taken to lie within this many standard deviations of its
#: conversion's log ratio either side of its value: the central 90 % of a normal scatter.
CONVERSION_RANGE_SD = 1.645


def composite_range(table: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    """Each composite's lower and upper bound on its true value (:func:`censored_composites`).

    The upper bound is NaN where part of the composite is below a limit nobody recorded.
    """

    value = table.value.to_numpy(float)
    zero = np.zeros(len(table))

    def column(name: str) -> np.ndarray:
        return table[name].to_numpy(float) if name in table else zero

    below = np.nan_to_num(column("conversion_below"))
    above = np.nan_to_num(column("conversion_above"))
    return value - below, value + column("censored_bound") + above


#: Columns of :attr:`~.hole_evidence.HoleEvidence.set_aside`, one row per sample left out.
SET_ASIDE_COLUMNS = [
    "hole_id",
    "source",
    "sample_id",
    "from_m",
    "to_m",
    "depth_m",
    "hole_length_m",
    "elements",
    "analyses",
    "reason",
    "treatment",
]
#: The two ways an analysis is left out (``treatment``): set aside before compositing, so it is
#: not among the analyses at all, or kept among them but withheld from the composites.
SET_ASIDE = "set aside"
WITHHELD = "withheld from composites"


def withheld_analyses(analyses: pd.DataFrame) -> pd.Series:
    """Why each analysis cannot enter a composite, or an empty string where it does.

    The compositing judges intervals within one hole, element and source
    (:func:`censored_composites`, ``drillholes.withheld_intervals``), so two elements of one
    sample never overlap each other, while two samples of one element that overlap are both
    withheld.
    """

    from mining_pipeline.core.drilling.drillholes import withheld_intervals

    reasons = pd.Series("", index=analyses.index, dtype=object)
    for _, block in analyses.groupby(["hole_id", "element", "source"], sort=False, dropna=False):
        reasons.loc[block.index] = withheld_intervals(block)
    return reasons


def withheld_counts(reasons: pd.Series) -> dict[str, int]:
    """How many analyses each kind of reason of :func:`withheld_analyses` withholds."""

    kinds = reasons[reasons.ne("")].str.split(":").str[0]
    return {str(kind): int(count) for kind, count in kinds.value_counts().sort_index().items()}


def _set_aside_samples(
    rows: pd.DataFrame, reasons: pd.Series, lengths, treatment: str
) -> pd.DataFrame:
    """One row per sample interval left out: its id, interval, hole depth, elements, reason and
    ``treatment``."""

    if rows.empty:
        return pd.DataFrame(columns=SET_ASIDE_COLUMNS)
    rows = rows.assign(
        reason=reasons.loc[rows.index],
        depth_m=rows.get("depth_m", np.nan),
        sample_id=rows["sample_id"].astype(str),
    )
    keys = ["hole_id", "source", "sample_id", "from_m", "to_m", "depth_m", "reason"]
    table = (
        rows.groupby(keys, dropna=False, sort=False)
        .agg(
            elements=("element", lambda values: ", ".join(dict.fromkeys(values))),
            analyses=("element", "size"),
        )
        .reset_index()
    )
    table["hole_length_m"] = table.hole_id.map(lengths)
    return table.assign(treatment=treatment)[SET_ASIDE_COLUMNS]


def point_supported(analyses: pd.DataFrame, spacing_by_hole: dict[str, float]) -> pd.DataFrame:
    """Point readings given the stretch of core each stands for; interval rows unchanged.

    A row with a ``depth_m`` is a point reading. Within each hole and element it reaches
    halfway to its neighbouring readings, whichever file they come from, and no farther than
    the hole's declared widest reading spacing (:func:`~.drillholes.point_supports`).
    """

    from mining_pipeline.core.drilling.drillholes import point_supports

    if analyses.empty or "depth_m" not in analyses:
        return analyses
    analyses = analyses.copy()
    points = analyses[analyses.depth_m.notna()]
    for (hole, _element), block in points.groupby(["hole_id", "element"], sort=False):
        starts, ends = point_supports(
            block.depth_m.to_numpy(float), maximum_spacing_m=spacing_by_hole[str(hole)]
        )
        analyses.loc[block.index, "from_m"] = starts
        analyses.loc[block.index, "to_m"] = ends
    return analyses


def historical_analyses(samples: pd.DataFrame, analysis: dict[str, Any]) -> list[dict]:
    """Historical values with their method weight and transcription verification."""

    tiers = analysis["verification_tiers"]
    rows = []
    for hole, block in samples.groupby("hole_id"):
        order = " ".join(str(v) for v in block.column_order.dropna().unique())
        for element, rule in analysis["elements"].items():
            columns = [c for c in rule["columns"] if c["column"] in block]
            if rule.get("requires_order_token") and not any(
                token in order for token in rule["requires_order_token"]
            ):
                continue
            # The register keeps one column per element. Where a hole's analysis order also names
            # a method the rule must not read (a spectral Ag, in per cent, beside a fire assay),
            # that one column may hold the other method's value, so the element is not read.
            if any(token in order for token in rule.get("excludes_order_token", ())):
                continue
            for item in columns:
                values = pd.to_numeric(block[item["column"]], errors="coerce") * float(
                    item.get("factor", 1.0)
                )
                for sample, value in zip(block.to_dict("records"), values, strict=True):
                    if not np.isfinite(value):
                        continue
                    note = str(sample.get("qa_note") or "")
                    checked_text = str(sample.get("checked") or "")
                    factor = float(tiers["default"])
                    flagged = any(token in note for token in tiers["withheld_tokens"])
                    for tier in tiers["notes"]:
                        if any(token in note for token in tier["tokens"]):
                            factor = min(factor, float(tier["factor"]))
                    checked = any(
                        token in checked_text or token in note for token in tiers["checked_tokens"]
                    )
                    reliability = sample_reliability(
                        float(item["method_weight"]) * (1.0 if checked else factor),
                        checked=True,
                        unchecked_factor=1.0,
                        flagged=flagged,
                    )
                    rows.append(
                        {
                            "hole_id": hole,
                            "sample_id": sample.get("sample_id"),
                            "from_m": sample.get("from_m"),
                            "to_m": sample.get("to_m"),
                            "element": element,
                            "value": float(value),
                            "unit": rule["unit"],
                            "method": item["method"],
                            "checked": checked,
                            "flagged": flagged,
                            "reliability": reliability,
                            "source": "historical analysis",
                            "censored": False,
                            "detection_limit": float("nan"),
                        }
                    )
    return rows
