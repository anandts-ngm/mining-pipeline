"""The surveys that would settle a drill package's near misses and undecided volumes.

The run's valued surveys (``core.drilling.package_surveys``) are listed in a table, "Surveys that
would settle it": each ground that came close to a target with its candidates, the recommended
one first, the chance each would change where and whether to drill, the spread of the ground's
most persistent cell after it, its information gain and, where declared, its cost and value. The
plan draws the best candidate of each kind over each ground, an IP line as a line, magnetic
infill as its new walked lines and soil infill as its new stations, each in its kind's colour of
the shared standard (``color_ramps.PROPOSED_SURVEY_COLOURS``), the recommended one bold and
labelled; the table's CSV holds every option.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from mining_pipeline.products import color_ramps

if TYPE_CHECKING:
    from mining_pipeline.core.drilling.package_scene import PackageScene
    from mining_pipeline.products.drill_package_sections import PackageDrawing

__all__ = [
    "SURVEY_TABLE_NOTE",
    "draw_surveys",
    "drawn_surveys",
    "plan_handles",
    "survey_colour",
    "survey_facts",
    "survey_lines",
    "survey_table",
    "survey_tables",
]

KIND_WORDS = {"ip": "IP line", "magnetics": "magnetic infill", "soil": "soil infill"}

SURVEY_TABLE_NOTE = (
    "A ground is a connected group of cells whose persistence reaches the survey floor. What a "
    "survey would read is drawn through its source's reliability on and off each realisation's "
    "target, the realisations re-weighted by the result and the volumes decided again. "
    "P(changes): the chance the ground's decision changes (a volume forms or falls below the "
    "bar). * marks the recommended survey, the likeliest to change it (bold and labelled on the "
    "plan). Costs are provisional; none is a probability of discovery. All options: "
    "tables/{stem}_Survey_Options.csv."
)


def survey_colour(kind: str) -> str:
    return color_ramps.PROPOSED_SURVEY_COLOURS[kind]


def drawn_surveys(S: PackageScene) -> list[dict]:
    """The surveys the plan draws: the best option of each kind over each ground."""

    return [s for s in S.survey_designs if s["option_rank"] == 1]


def _halo(colour: str) -> str:
    """A dark halo under a light colour and a light one under a dark colour, so each reads on
    the hillshade."""

    r, g, b = color_ramps.hex_to_rgb(colour)
    return "black" if 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.5 else "white"


def draw_surveys(ax, D: PackageDrawing, view, detail: bool, labels: list) -> None:
    """The best survey of each kind over each ground: IP lines as lines, magnetic infill as its
    new lines inside its block's outline, soil infill as its stations inside its block's
    outline; the recommended survey of each ground bold and labelled by its id."""

    for survey in drawn_surveys(D.scene):
        colour = survey_colour(survey["kind"])
        halo = [
            pe.withStroke(linewidth=3.6 if survey["recommended"] else 2.4, foreground=_halo(colour))
        ]
        width = (2.4 if detail else 1.8) if survey["recommended"] else (1.2 if detail else 0.9)
        geometry = survey["geometry"]
        if survey["block"] is not None:
            for part in getattr(survey["block"], "geoms", [survey["block"]]):
                xs, ys = part.exterior.xy
                ax.plot(xs, ys, color=colour, lw=0.8, ls="--", zorder=10.5)
        if survey["kind"] == "soil":
            points = np.asarray([(p.x, p.y) for p in geometry.geoms])
            ax.plot(
                points[:, 0], points[:, 1], "o", ms=2.6 if survey["recommended"] else 1.8,
                mfc=colour, mec=_halo(colour), mew=0.4, zorder=11,
            )  # fmt: skip
            anchor = geometry.centroid
        else:
            for line in getattr(geometry, "geoms", [geometry]):
                xs, ys = line.xy
                ax.plot(
                    xs, ys, color=colour, lw=width, zorder=11 if survey["recommended"] else 10.8,
                    solid_capstyle="butt", path_effects=halo,
                )  # fmt: skip
            anchor = (
                geometry.interpolate(0.5, normalized=True)
                if survey["kind"] == "ip"
                else geometry.centroid
            )
        if survey["recommended"] and view.contains(anchor):
            labels.append(
                (anchor.x, anchor.y, survey["name"],
                 {"fontsize": 6.6 if detail else 5.8, "fontweight": "bold", "color": "black"})
            )  # fmt: skip


def plan_handles(D: PackageDrawing) -> list[Any]:
    """The plan's key for the surveys, one entry per kind drawn."""

    drawn = drawn_surveys(D.scene)
    handles: list[Any] = []
    words = {
        "ip": "IP line (best over its ground)",
        "magnetics": "magnetic infill lines (dashed: block)",
        "soil": "soil infill stations (dashed: block)",
    }
    for kind in ("ip", "magnetics", "soil"):
        if not any(s["kind"] == kind for s in drawn):
            continue
        colour = survey_colour(kind)
        if kind == "soil":
            handles.append(
                plt.Line2D(
                    [], [], ls="", marker="o", ms=3.0, mfc=colour, mec=_halo(colour),
                    label=words[kind],
                )
            )  # fmt: skip
            continue
        handles.append(
            plt.Line2D(
                [], [], color=colour, lw=1.8, label=words[kind],
                path_effects=[pe.withStroke(linewidth=3.0, foreground=_halo(colour))],
            )
        )  # fmt: skip
    return handles


def _number(value, spec: str) -> str:
    try:
        number = float(value)
    except TypeError, ValueError:
        return "-"
    return format(number, spec) if math.isfinite(number) else "-"


def survey_table(S: PackageScene, stem: str) -> tuple[str, list, list[dict], str]:
    """The survey table page's title, columns, rows and note."""

    rows = []
    for survey in S.survey_designs:
        row = survey["row"]
        value = row.get("value_of_information_usd")
        money = (
            f"{_number(value / 1e6, '.2f')} ± {_number((row.get('value_of_information_se_usd') or 0) / 1e6, '.2f')}"
            if value is not None
            else "-"
        )
        net = row.get("net_value_usd")
        rows.append(
            {
                "survey": survey["name"] + (" *" if survey["recommended"] else ""),
                "ground": f"{survey['focus_id']} ({row.get('focus_status')})",
                "kind": f"{KIND_WORDS[survey['kind']]}; {row.get('orientation')}, az "
                f"{_number(row.get('azimuth_deg'), '.0f')}",
                "size": f"{_number(row.get('amount'), '.2f')} {row.get('unit')}; "
                f"{int(row.get('readings') or 0)} readings to {_number(row.get('depth_m'), '.0f')} m",
                "changes": f"{_number(row.get('p_focus_changes'), '.2f')} ± "
                f"{_number(row.get('p_focus_changes_se'), '.2f')}",
                "after": f"{'held' if str(row.get('focus_target_now')).lower() == 'true' else 'none'}"
                f" now; {_number(row.get('p_focus_target_after'), '.2f')} after",
                "peak": f"{_number(row.get('focus_peak_now'), '.2f')}: "
                f"{_number(row.get('focus_peak_after_p10'), '.2f')}/"
                f"{_number(row.get('focus_peak_after_p50'), '.2f')}/"
                f"{_number(row.get('focus_peak_after_p90'), '.2f')}",
                "information": _number(row.get("information_gain_nats"), ".3f"),
                "cost": _number(row.get("survey_cost_usd"), ",.0f"),
                "value": money + (f"; net {_number(net / 1e6, '.2f')}" if net is not None else ""),
            }
        )  # fmt: skip
    columns = [
        ("Survey", 0.07, "survey"),
        ("Ground", 0.07, "ground"),
        ("Kind; laid", 0.17, "kind"),
        ("Size; readings to depth", 0.13, "size"),
        ("P(changes) ± se", 0.07, "changes"),
        ("Target volume now; P(after)", 0.09, "after"),
        ("Peak persistence now: P10/P50/P90 after", 0.11, "peak"),
        ("Information (nats)", 0.06, "information"),
        ("Cost (USD, provisional)", 0.07, "cost"),
        ("Value of information (USD M) ± se; net", 0.11, "value"),
    ]
    title = (
        f"{S.title}: surveys that would settle it (run {S.run_id}"
        f"{', ' + S.variant_label if S.variant else ''})"
    )
    return title, columns, rows, SURVEY_TABLE_NOTE.format(stem=stem)


def survey_tables(S: PackageScene) -> dict[str, tuple[pd.DataFrame, str]]:
    """Every surveyed option as the run valued it, for the package's tables."""

    if not S.survey_designs:
        return {}
    table = pd.DataFrame(
        [
            {key: value for key, value in s["row"].items() if key not in ("block_wkt",)}
            for s in S.survey_designs
        ]
    )
    return {f"{S.stem}_Survey_Options": (table, "utf-8")}


def survey_lines(S: PackageScene, wrap) -> list[str]:
    """The summary's account of the surveys: the recommended survey of each ground."""

    chosen = [s for s in S.survey_designs if s["recommended"]]
    if not chosen:
        return []
    out = ["", "SURVEYS THAT WOULD SETTLE IT"]
    for survey in chosen:
        row = survey["row"]
        cost = row.get("survey_cost_usd")
        value = row.get("value_of_information_usd")
        money = (f"; provisional cost USD {_number(cost, ',.0f')}" if cost is not None else "") + (
            f"; value of information USD {_number(value / 1e6, '.2f')} M"
            if value is not None
            else ""
        )
        out += wrap(
            f"{survey['focus_id']} ({row.get('focus_status')}, peak persistence "
            f"{_number(row.get('focus_peak_now'), '.2f')}): {survey['name']}, "
            f"{KIND_WORDS[survey['kind']]} {row.get('orientation')}, "
            f"{_number(row.get('amount'), '.2f')} {row.get('unit')}, changes its decision with "
            f"chance {_number(row.get('p_focus_changes'), '.2f')} ± "
            f"{_number(row.get('p_focus_changes_se'), '.2f')}{money}."
        )
    return out


def survey_facts(S: PackageScene) -> list[dict[str, Any]]:
    """The surveys as the package's facts record them, without their geometry."""

    return [
        {
            "name": s["name"],
            **{k: v for k, v in s["row"].items() if k not in ("geometry_wkt", "block_wkt")},
        }
        for s in S.survey_designs
    ]
