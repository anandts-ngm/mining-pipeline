"""The deposit-hypothesis bodies a drill package's deposit-body holes and a trench package's
deposit-body trenches test: each body named with how deep it lies below the ground and how big it
is, and where each hole enters and leaves it or how many metres each trench exposes across it.

The bodies' dimensions are those of the deposit-hypotheses run the drill calculation's
deposit-body tier read, measured as that run's package measures them
(``products.deposit_hypotheses.dimension_table``, ``core.interpretation.body_dimensions``), read
when the package is drawn (``PackageScene.deposit_bodies``). Where a hole enters and leaves a body
and how far a trench runs across it are the drill calculation's own (``body_from_m``,
``body_to_m`` and ``bodies_crossed`` of its programme; ``body_m`` of its trench designs); nothing
is recalculated.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.field_ids import FIELD_ID
from mining_pipeline.core.drilling.hole_tiers import DEPOSIT_BODY
from mining_pipeline.core.drilling.package_models import num, text
from mining_pipeline.core.drilling.trajectories import vertical
from mining_pipeline.core.interpretation.body_dimensions import ANOMALY_STATEMENT
from mining_pipeline.core.interpretation.deposit_bands import factor_text

__all__ = [
    "BODY_SIZE_COLUMNS",
    "body_size",
    "crossing_lines",
    "dimensions_method",
    "hole_bodies",
    "hole_bodies_page",
    "trench_bodies",
    "trench_bodies_page",
]

#: A body's dimensions as the body tables give them, from the deposit-hypotheses run's table.
BODY_SIZE_COLUMNS = (
    "depth_to_top_m",
    "depth_to_base_m",
    "vertical_extent_m",
    "mean_vertical_thickness_m",
    "volume_m3",
    "cells",
    "cell_m",
    "plan_length_m",
    "plan_width_m",
    "long_axis_bearing_deg",
    "measured_on",
)


def body_size(S, target) -> dict[str, Any] | None:
    """The row of the deposit-hypotheses run's dimension table for the body ``target`` (its key
    in that run), ``None`` where the package was given none."""

    return (getattr(S, "deposit_bodies", None) or {}).get(str(target))


def _sized(S, target) -> dict[str, Any]:
    found = body_size(S, target) or {}
    return {name: found.get(name) for name in BODY_SIZE_COLUMNS}


def _round(value, digits: int = 1):
    number = num(value)
    return round(number, digits) if math.isfinite(number) else None


def crossing_lines(S, d: dict[str, Any], wrap) -> list[str]:
    """A drawn hole's design page lines naming every deposit-hypothesis body its planned path
    crosses (``PackageScene.body_crossings``), each by its own evidence
    (``body_holes.body_evidence``) with where the hole enters and leaves it, along the hole and
    vertically below the collar, or that it crosses none; nothing where the package reads no
    deposit-hypotheses run. ``wrap`` is the page's own line wrapping."""

    from mining_pipeline.core.drilling.body_holes import body_evidence

    found = getattr(S, "body_crossings", None)
    if found is None:
        return []
    heading = "DEPOSIT-HYPOTHESIS BODIES ON ITS PLANNED PATH"
    items = found.get(str(d["design_id"]), [])
    if not items:
        return [heading, *wrap(f"none: it passes through no body of {S.deposit_bodies_run}")]
    out = [heading]
    for item in items:
        named = body_evidence(
            {
                "body_id": item["body"],
                "body_model_label": item["model"],
                "body_support_ratio": item["factor"],
                "body_band": item["band"],
            }
        )
        start, end = float(item["from_m"]), float(item["to_m"])
        out += wrap(
            f"{named}: {start:.0f}-{end:.0f} m along the hole, "
            f"{vertical(start, d['dip']):.0f}-{vertical(end, d['dip']):.0f} m below the collar"
        )
    return out


def hole_bodies(S) -> pd.DataFrame:
    """One row for each body a drawn deposit-body hole passes through: the body it is aimed at,
    then every other body its planned path crosses, each with where the hole enters and leaves it
    along the hole and vertically below the collar, and the body's dimensions."""

    rows = []
    for d in S.designs:
        if not d["programme"] or d["tier"] != DEPOSIT_BODY:
            continue
        row, dip = d["row"], d["dip"]
        crossed = (
            json.loads(row["bodies_crossed"]) if isinstance(row.get("bodies_crossed"), str) else []
        )
        stretches = [
            {
                "role": "aimed at",
                "target": row.get("body_target"),
                "body": row.get("body_id"),
                "area": row.get("body_area"),
                "area_rank": row.get("body_rank"),
                "area_ranked": row.get("body_ranked"),
                "leading_label": row.get("body_model_label"),
                "support_ratio": row.get("body_support_ratio"),
                "evidence": row.get("body_band"),
                "from_m": row.get("body_from_m", row.get("ground_from_m")),
                "to_m": row.get("body_to_m", row.get("ground_to_m")),
            },
            *(
                {
                    "role": "also crosses",
                    "target": item.get("target"),
                    "body": item.get("body"),
                    "leading_label": item.get("model"),
                    "evidence": item.get("band"),
                    "from_m": item.get("from_m"),
                    "to_m": item.get("to_m"),
                }
                for item in crossed
            ),
        ]
        for stretch in stretches:
            start, end = num(stretch.pop("from_m")), num(stretch.pop("to_m"))
            size = body_size(S, stretch["target"]) or {}
            rows.append(
                {
                    "drill_hole_id": d["name"],
                    FIELD_ID: d["field_id"],
                    "design_id": d["design_id"],
                    **{
                        key: stretch.get(key, size.get(key))
                        for key in ("role", "target", "body", "area", "area_rank", "area_ranked")
                    },
                    "leading_label": stretch.get("leading_label") or size.get("leading_label"),
                    "support_ratio": stretch.get(
                        "support_ratio", size.get("leading_support_ratio")
                    ),
                    "evidence": stretch.get("evidence") or size.get("evidence"),
                    "enters_m": _round(start),
                    "leaves_m": _round(end),
                    "metres_inside": _round(end - start),
                    "enters_vertical_m": _round(vertical(start, dip)),
                    "leaves_vertical_m": _round(vertical(end, dip)),
                    "dip_deg": dip,
                    **_sized(S, stretch["target"]),
                }
            )
    return pd.DataFrame(rows)


def trench_bodies(S) -> pd.DataFrame:
    """One row for each programme deposit-body trench: the body it is laid across, the metres
    of its own cells the trench exposes, the trench's length, the hole that tests the body too,
    and the body's dimensions."""

    rows = []
    for t in S.trench_designs:
        if not t["programme"] or t["kind"] != DEPOSIT_BODY:
            continue
        row = t["row"]
        hole = row.get("body_hole")
        rows.append(
            {
                "trench": t["name"],
                FIELD_ID: t["field_id"],
                "design_id": row.get("design_id"),
                "target": row.get("body_target"),
                "body": row.get("body_id"),
                "area": row.get("body_area"),
                "area_rank": row.get("body_area_rank"),
                "area_ranked": row.get("body_area_ranked"),
                "leading_label": row.get("body_model_label"),
                "support_ratio": row.get("body_support_ratio"),
                "evidence": row.get("body_band"),
                "metres_across": _round(row.get("body_m")),
                "trench_length_m": _round(row.get("length_m")),
                "also_drilled_by": hole if isinstance(hole, str) and hole else None,
                **_sized(S, row.get("body_target")),
            }
        )
    return pd.DataFrame(rows)


def dimensions_method(S, kind: str) -> list[str]:
    """The Methods statement on the bodies' dimensions, where the package draws a deposit-body
    hole or trench (``kind``, ``holes`` or ``trenches``) and was given their dimensions."""

    drawn = (
        any(d["programme"] and d["tier"] == DEPOSIT_BODY for d in S.designs)
        if kind == "holes"
        else any(t["programme"] and t["kind"] == DEPOSIT_BODY for t in S.trench_designs)
    )
    if not drawn or not getattr(S, "deposit_bodies", None):
        return []
    where = (
        "where each hole enters and leaves it (the run's own, along the planned path and "
        "vertically below the collar)"
        if kind == "holes"
        else "how many metres of its own cells each trench exposes (the run's own)"
    )
    return [
        f"Deposit bodies tested: each body is named with its depth below ground and size, "
        f"measured on its own cells as the deposit-hypotheses package of "
        f"{S.deposit_bodies_run} measures them (its body dimensions table: top and base depth "
        "below the model's ground, height, mean vertical thickness as the volume over the plan "
        "area, volume, and the plan length, width and long-axis bearing of its footprint along "
        f"the principal axes of its columns), and {where}. {ANOMALY_STATEMENT}"
    ]


def _number(value, spec: str = ",.0f") -> str:
    number = num(value)
    return format(number, spec) if math.isfinite(number) else "-"


def _size_cells(row: Mapping[Any, Any]) -> dict[str, str]:
    bearing = num(row.get("long_axis_bearing_deg"))
    measured = np.isfinite(num(row.get("plan_length_m")))
    return {
        "depth": f"{_number(row.get('depth_to_top_m'), '.1f')}-"
        f"{_number(row.get('depth_to_base_m'), '.1f')}",
        "height": f"{_number(row.get('vertical_extent_m'))}; "
        f"{_number(row.get('mean_vertical_thickness_m'))}",
        "plan": (
            f"{_number(row.get('plan_length_m'))} x {_number(row.get('plan_width_m'))}; "
            + (f"{bearing:.0f}" if math.isfinite(bearing) else "round")
            if measured
            else "not given"
        ),
        "volume": _number(row.get("volume_m3")),
    }


def _body_cell(row: Mapping[Any, Any]) -> str:
    rank, ranked = num(row.get("area_rank")), num(row.get("area_ranked"))
    placed = (
        f", {rank:.0f} of {ranked:.0f}" if math.isfinite(rank) and math.isfinite(ranked) else ""
    )
    factor = num(row.get("support_ratio"))
    evidence = text(row.get("evidence"))
    return (
        f"{text(row.get('body')) or '-'}{placed}: {text(row.get('leading_label')) or '-'}"
        + (f", SR {factor_text(factor)}" if math.isfinite(factor) else "")
        + (f", {evidence}" if evidence else "")
    )


#: The columns of the size cells every body table page shares.
SIZE_PAGE_COLUMNS = [
    ("Depth below ground (m)", 0.09, "depth"),
    ("Height; mean vertical thickness (m)", 0.1, "height"),
    ("Plan length x width (m); long-axis bearing", 0.13, "plan"),
    ("Volume (m3)", 0.08, "volume"),
]


def hole_bodies_page(S, table: pd.DataFrame) -> tuple[str, list, list[dict], str] | None:
    """The page of the bodies the deposit-body holes pass through: its title, columns, rows and
    note, for ``package_pages.table_pages``; ``None`` where no deposit-body hole is drawn."""

    if table.empty:
        return None
    rows = [
        {
            "hole": f"{row['drill_hole_id']} ({row['role']})",
            "body": _body_cell(row),
            "through": f"{_number(row['enters_m'])}-{_number(row['leaves_m'])} "
            f"({_number(row['enters_vertical_m'])}-{_number(row['leaves_vertical_m'])} vertical)",
            **_size_cells(row),
        }
        for row in table.to_dict("records")
    ]
    columns = [
        ("Hole", 0.12, "hole"),
        ("Body, rank in its area: leading deposit model, support ratio, evidence", 0.26, "body"),
        ("Enters-leaves along the hole (m)", 0.13, "through"),
        *SIZE_PAGE_COLUMNS,
    ]
    return (
        f"{S.title}: deposit bodies the deposit-body holes test (run {S.run_id})",
        columns,
        rows,
        _page_note(
            S,
            "the hole enters and leaves each body along its planned path and "
            "vertically below its collar, as the drill calculation recorded it",
        ),
    )


def trench_bodies_page(S, table: pd.DataFrame) -> tuple[str, list, list[dict], str] | None:
    """The page of the bodies the deposit-body trenches are laid across; ``None`` where none is
    drawn."""

    if table.empty:
        return None
    rows = [
        {
            "trench": row["trench"]
            + (f" (also drilled by {hole})" if (hole := text(row["also_drilled_by"])) else ""),
            "body": _body_cell(row),
            "across": f"{_number(row['metres_across'])} of {_number(row['trench_length_m'])}",
            **_size_cells(row),
        }
        for row in table.to_dict("records")
    ]
    columns = [
        ("Trench", 0.14, "trench"),
        ("Body, rank in its area: leading deposit model, support ratio, evidence", 0.26, "body"),
        ("Metres across the body, of the trench's length", 0.11, "across"),
        *SIZE_PAGE_COLUMNS,
    ]
    return (
        f"{S.title}: deposit bodies the deposit-body trenches test (run {S.run_id})",
        columns,
        rows,
        _page_note(
            S, "the metres of each body's own cells the trench exposes are the drill calculation's"
        ),
    )


def _page_note(S, where: str) -> str:
    """What a body table page says above its rows. That the sizes are a geophysical anomaly's,
    with no tonnage, is said once, in the Methods (:func:`dimensions_method`)."""

    source = (
        f"measured on its own cells as the deposit-hypotheses package of {S.deposit_bodies_run} "
        "measures them"
        if getattr(S, "deposit_bodies", None)
        else "not given: the package could not read the deposit-hypotheses run"
    )
    return (
        f"Each body's depth below ground and size are {source}; {where}. Long-axis bearing "
        "clockwise from grid north, 'round' where the footprint has no long axis."
    )
