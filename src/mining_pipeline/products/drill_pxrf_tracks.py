"""Core pXRF of a sealed ``drilling.database`` run as element tracks on the fixed element scales.

A track is one element down one hole: the database's fixed-length composites of its
reference-scale series, each placed in a class of the element's fixed scale
(``config/methodology/element_scales.json``), so a class is the same colour on every hole and
licence. Where no reading on the reference scale covers a composite but an instrument whose
conversion the database refused for that element and hole read it, the composite is kept as
that instrument read it, flagged as not converted and given no class, so it is never read on the
reference scale. Nothing is recalculated: the composites, the relation and the conversions are the
run's own.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pandas as pd

from mining_pipeline.core.drilling import core_pxrf
from mining_pipeline.core.drilling.drillholes import whole_share
from mining_pipeline.core.methodology import ElementScale, ElementScaleContract
from mining_pipeline.products import color_ramps

COMPOSITES = "pXRF_Composites.csv"
RELATION = "pXRF_Instrument_Relation.csv"
SUMMARY = "Drillhole_Database.json"
#: The most element tracks the page draws beside a hole at once.
MAXIMUM_TRACKS = 4
#: The element the page opens on where the view offers it.
OPENING_ELEMENT = "Cu"


def offered_elements(
    elements: Sequence[str], scales: ElementScaleContract
) -> tuple[list[str], dict[str, str]]:
    """The view's elements its core pXRF is drawn for, in the view's order, and why each other
    one is not: pXRF cannot measure it, or no scale is declared for it."""

    offered, refused = [], {}
    for element in dict.fromkeys(elements):
        reason = scales.offered(element)
        if reason is None:
            offered.append(element)
        else:
            refused[element] = reason
    return offered, refused


def scale_record(
    scales: ElementScaleContract,
    offered: Sequence[str],
    not_offered: Mapping[str, str],
    reference: str | None,
) -> dict[str, Any]:
    """What the page needs to draw and explain the tracks: the classes and their colours, each
    offered element's breaks, the element it opens on and why the others are not offered."""

    colours = color_ramps.class_colours(scales.palette, len(scales.classes))
    return {
        "unit": scales.unit,
        "palette": color_ramps.PALETTE_NAMES[scales.palette],
        "style_version": color_ramps.STYLE_VERSION,
        "classes": [
            {"label": label, "colour": list(colour)}
            for label, colour in zip(scales.classes, colours, strict=True)
        ],
        "elements": [
            {
                "element": element,
                "breaks": list(scales.elements[element].breaks_ppm),
                "basis": scales.elements[element].basis,
            }
            for element in offered
        ],
        "opening": [OPENING_ELEMENT if OPENING_ELEMENT in offered else offered[0]]
        if offered
        else [],
        "maximum_tracks": MAXIMUM_TRACKS,
        "not_offered": [
            {"element": element, "reason": reason} for element, reason in not_offered.items()
        ],
        "reference": reference,
        "rule": scales.rule,
    }


def database_reference(database_run: Path) -> str | None:
    """The instrument whose scale the run's reference series is on, as its summary records it."""

    path = database_run / SUMMARY
    if not path.is_file():
        return None
    summary = json.loads(path.read_text(encoding="utf-8"))
    return (summary.get("core_pxrf") or {}).get("reference")


def _table(path: Path) -> pd.DataFrame:
    return pd.read_csv(path) if path.is_file() else pd.DataFrame()


def _number(value) -> float | None:
    number = float(value) if value is not None else math.nan
    return number if math.isfinite(number) else None


def _reading(row: Mapping[Any, Any], *, converted: bool, reason: str = "") -> dict[str, Any]:
    """One series' composite as the page lists it: its value, the share of it below detection
    and the limits that share stands for (open where a limit was not stated)."""

    return {
        "instrument": str(row["series"]),
        "value_ppm": float(row["value_ppm"]),
        "censored_share": float(row["censored"]),
        "censored_bound_ppm": _number(row.get("censored_bound_ppm")),
        "coverage": whole_share(row["value_coverage"]),
        "converted": converted,
        "reason": reason,
    }


def class_range(
    scale: ElementScale, value: float, bound: float | None, censored: float
) -> tuple[int, int]:
    """The classes a composite's true value can fall in: its value counts the readings below
    detection as nothing, so the truth lies between it and it plus their limits (``bound``),
    open above where a limit was not stated."""

    low = scale.class_of(value)
    if censored <= 0:
        return low, low
    if bound is None:
        return low, len(scale.breaks_ppm)
    return low, scale.class_of(value + bound)


def _reasons(relation: pd.DataFrame) -> dict[tuple[str, str, str], str]:
    if relation.empty:
        return {}
    return {
        (
            str(row["instrument"]),
            str(row["element"]),
            core_pxrf.relation_hole(row.get("hole_id")),
        ): ("" if pd.isna(row.get("reason")) else str(row.get("reason")))
        for row in relation.to_dict("records")
    }


def database_tracks(
    database_run: Path,
    offered: Sequence[str],
    scales: ElementScaleContract,
    lengths: Mapping[str, float],
) -> dict[str, list[dict[str, Any]]]:
    """Each hole's element tracks, in the order of ``offered``, from the run's composites.

    ``lengths`` are the holes drawn and their lengths: a composite is drawn only down to its
    hole's length, as the database's own log channels end it.
    """

    composites = _table(database_run / "csv" / COMPOSITES)
    if composites.empty or not offered:
        return {}
    reference = database_reference(database_run)
    series_names = set(composites.series.astype(str))
    if reference is None:
        # Every hole was read by one instrument: its own series is the scale.
        if len(series_names) != 1:
            raise ValueError(
                f"{database_run.name}: core pXRF of several instruments names no reference scale"
            )
        reference = next(iter(series_names))
    scale_series = f"{reference} scale" if f"{reference} scale" in series_names else reference
    relation = _table(database_run / "csv" / RELATION)
    conversions = core_pxrf.accepted_conversions(relation) if not relation.empty else {}
    reasons = _reasons(relation)
    order = {element: index for index, element in enumerate(offered)}
    tracks: dict[str, list[dict[str, Any]]] = {}
    chosen = composites[composites.element.astype(str).isin(order)]
    for (hole, element), block in chosen.groupby(["hole_id", "element"], sort=True):
        hole, element = str(hole), str(element)
        if hole not in lengths:
            continue
        length = float(lengths[hole])
        block = block[block.from_m < length]
        scale = scales.elements[element]
        on_scale = {
            (float(row["from_m"]), float(row["to_m"])): row
            for row in block[block.series == scale_series].to_dict("records")
        }
        others: dict[tuple[float, float], list[dict[str, Any]]] = {}
        converted_by: dict[tuple[float, float], list[str]] = {}
        for row in block[~block.series.isin([scale_series, reference])].to_dict("records"):
            instrument = str(row["series"])
            key = (float(row["from_m"]), float(row["to_m"]))
            if core_pxrf.conversion_of(conversions, instrument, element, hole) is not None:
                converted_by.setdefault(key, []).append(instrument)
                continue
            reason = reasons.get((instrument, element, hole)) or reasons.get(
                (instrument, element, ""), ""
            )
            others.setdefault(key, []).append(_reading(row, converted=False, reason=reason))
        intervals = []
        for key in sorted(set(on_scale) | set(others)):
            start, end = key[0], min(key[1], length)
            row = on_scale.get(key)
            if row is None:
                intervals.append(
                    {
                        "from_m": start,
                        "to_m": end,
                        "status": "not_converted",
                        "value_ppm": None,
                        "class_index": None,
                        "instrument": ", ".join(item["instrument"] for item in others[key]),
                        "converted_from": [],
                        "converted_share": 0.0,
                        "coverage": max(item["coverage"] for item in others[key]),
                        "censored_share": 0.0,
                        "censored_bound_ppm": None,
                        "readings": others[key],
                    }
                )
                continue
            value = float(row["value_ppm"])
            censored = float(row["censored"])
            bound = _number(row.get("censored_bound_ppm"))
            low, high = class_range(scale, value, bound, censored)
            share = float(row["converted_share"])
            intervals.append(
                {
                    "from_m": start,
                    "to_m": end,
                    "status": "value" if low == high else "below_detection",
                    "value_ppm": value,
                    "class_index": low if low == high else None,
                    "instrument": reference,
                    "converted_from": sorted(converted_by.get(key, [])) if share > 0 else [],
                    "converted_share": share,
                    "coverage": whole_share(row["value_coverage"]),
                    "censored_share": censored,
                    "censored_bound_ppm": bound,
                    "readings": others.get(key, []),
                }
            )
        if intervals:
            tracks.setdefault(hole, []).append(
                {
                    "element": element,
                    "unit": scales.unit,
                    "reference": reference,
                    "intervals": intervals,
                }
            )
    for items in tracks.values():
        items.sort(key=lambda item: order[item["element"]])
    return tracks
