"""The pages a field crew takes to one proposed trench: a short plain summary of why it is there,
what it tests, what it would be worth and what it costs; a plan of it at a working scale; and a
sampling and logging sheet. The strip log along it is ``products.trench_strip_log``.

Everything is read from the drill calculation's run and the models its specification names
(``core.drilling.trench_strip``), and the words are plain: the calculation's measures and
conventions are stated on the Methods sheet (``products.trench_package.methods``).
"""

from __future__ import annotations

import math
import textwrap
from dataclasses import dataclass, replace
from typing import Any

import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from shapely.geometry import box

from mining_pipeline.core.datasets.values import finite_float
from mining_pipeline.core.drilling.body_holes import evidence_words
from mining_pipeline.core.drilling.trench_strip import (
    CHAINAGE_STEP_M,
    SOIL_BUFFER_M,
    GroundColumns,
    StripLog,
)
from mining_pipeline.core.interpretation.deposit_bands import factor_text
from mining_pipeline.products import color_ramps, geology_map, map_sheets, sheet_labels
from mining_pipeline.products.drill_package_plan import (
    SOIL_CLASSES,
    draw_relief,
    drilled_hole_layer,
    dug_trench_layer,
    ip_line_layer,
    soil_handles,
    soil_layer,
)
from mining_pipeline.products.drill_package_sections import A4L, PackageDrawing
from mining_pipeline.products.drill_package_structure import LINE_STYLES
from mining_pipeline.products.hole_value import NO_CHOICE_CHANGED

__all__ = [
    "FieldContext",
    "plain_summary",
    "plan_scale",
    "sample_runs",
    "sheet_lines",
    "trench_plan_figure",
]

#: The colour each crossed trace type is drawn in: the structure sheet's for faults and veins.
TRACE_STYLES = {
    "fault": LINE_STYLES["mapped fault"],
    "vein": LINE_STYLES["mapped quartz vein"],
    "dyke": ("#1b7837", 1.4, "-"),
}
#: The true scales a trench's plan is drawn at, the first at which the trench and
#: :data:`PLAN_MARGIN_M` around it fit its panel on an A4 page.
PLAN_SCALES = (500, 1000, 1500, 2000, 2500, 5000, 10000)
PLAN_MARGIN_M = 60.0
#: The plan's map panel on its A4 landscape page.
PLAN_PANEL = (0.05, 0.07, 0.6, 0.84)
#: The order the plan's names are placed in (``sheet_labels.Label.rank``): the trench's start,
#: its chainage, the stations, holes and trenches named, the IP lines, their stations' numbers,
#: the geological units.
START, CHAINAGE, NAMED, IP_LINES, IP_STATIONS, UNITS = range(6)


@dataclass
class FieldContext:
    """What the trench pages read beside the scene: the grounds' columns, the geological map
    and the mapped traces, each None where the run or its specification holds none."""

    grounds: GroundColumns
    geology: Any = None
    traces: Any = None


def _given(words: str, value) -> str:
    """``words`` with ``value`` set in its one field, or nothing where the run recorded no
    number, so a missing value drops its clause rather than printing ``nan``."""

    number = finite_float(value)
    return words.format(number) if math.isfinite(number) else ""


def _count(value) -> int:
    number = finite_float(value)
    return int(number) if math.isfinite(number) else 0


def ordinal(k: int) -> str:
    suffix = "th" if 10 <= k % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(k % 10, "th")
    return f"{k}{suffix}"


def usd(value: float) -> str:
    """A sum of money in plain words."""

    if not math.isfinite(value):
        return "-"
    if abs(value) >= 1e6:
        return f"USD {value / 1e6:,.1f} million"
    return f"USD {value:,.0f}"


def _metres(value: float) -> str:
    return f"{value:,.0f} m"


def _stretches(spans: list[tuple[float, float]]) -> str:
    return ", ".join(f"{a:.0f}-{b:.0f}" for a, b in spans) + " m"


def valued(S, t: dict) -> dict[str, Any] | None:
    """A deposit-body trench's row of the hole-value run's ``Trench_Values.csv``, or None."""

    values = getattr(S, "trench_values", None)
    if values is None or not len(values):
        return None
    found = values[values["trench_id"].astype(str) == str(t["row"].get("trench_id"))]
    return found.iloc[0].to_dict() if len(found) else None


def plain_summary(S, t: dict, log: StripLog | None = None) -> list[str]:
    """A programme trench in a few plain sentences: why it is there, what it tests, what it
    would be worth and what it costs."""

    row = t["row"]
    reach = finite_float(row.get("reach_m"))
    reach = reach if math.isfinite(reach) else 3.0
    record = next(
        (r for r in S.trench_record.get("regions") or [] if r.get("region_id") == t["region_id"]),
        {},
    )
    cells = _count(record.get("cells_in_reach"))
    length = float(row["length_m"])
    programme = sum(1 for other in S.trench_designs if other["programme"])
    out = []
    if t["kind"] == "deposit body":
        hole = row.get("body_hole")
        factor = finite_float(row.get("body_support_ratio"))
        why = (
            f"Why here: across deposit-hypothesis body {row.get('body_id')}, "
            f"{_count(row.get('body_area_rank'))} of {_count(row.get('body_area_ranked'))} "
            f"in {row.get('body_area')}. Its evidence fits its leading deposit model, "
            f"{str(row.get('body_model_label'))}, "
            f"{factor_text(factor)} times better than barren ground ({evidence_words(row)}), and "
            f"its top lies within {reach:g} m of the surface over {cells} grid cells"
            + (f"; hole {hole} tests it at depth." if isinstance(hole, str) and hole else ".")
        )
        crossed = [b for b in log.bodies if b["own"]] if log is not None else []
        tests = (
            f"What it tests: dug {_metres(length)} long and {reach:g} m deep, it crosses the "
            f"body's top over {finite_float(row.get('body_m')):,.0f} m"
            + (
                f" (at {_stretches([(b['from_m'], b['to_m']) for b in crossed])})"
                if crossed
                else ""
            )
            + ": its channel samples show whether the rock carries that model's minerals "
            "(the sampling sheet lists what to look for)."
        )
        found = valued(S, t)
        if finite_float(row.get("ground_trench")) > 1:
            worth = (
                "Worth: what a trench across the body would tell is valued once, with its first "
                f"trench, {record.get('programme_trench')}; this one is dug for what its samples "
                "add about whether the body continues along strike (the number is in the trench "
                "table)."
            )
        elif found is None:
            worth = "Worth: given by the drill calculation's hole-value run (Trench_Values.csv)."
        else:
            low = finite_float(found.get("value_of_information_usd_low"))
            high = finite_float(found.get("value_of_information_usd_high"))
            worth = (
                "Worth: what its samples would tell about the body is worth "
                + (
                    f"{usd(high)} at both the low and the high deposit density"
                    + (f" ({NO_CHOICE_CHANGED})" if usd(high) == usd(0.0) else "")
                    if usd(high) == usd(low)
                    else f"{usd(high)} at the high deposit density and {usd(low)} at the low"
                )
                + " (hole-value run, Trench_Values.csv)."
            )
    else:
        volume = S.volume_by_id.get(t["region_id"])
        if t["kind"] == "target":
            why = (
                f"Why here: across target volume {volume['name'] if volume else ''} "
                f"({t['region_id']}), which reaches the surface: {cells} of its cells lie within "
                f"{reach:g} m of the ground."
            )
        elif t["kind"] == "near miss":
            tier = S.tier_grounds.get(t["region_id"], {})
            why = (
                f"Why here: across {t['region_id']}, ground that came close to a target, {cells} "
                f"of its cells within {reach:g} m of the ground"
                + (
                    "; it lies too near the surface for a hole."
                    if tier.get("status") == "too shallow"
                    else "."
                )
            )
        else:
            families = str(record.get("families") or "the surface evidence").replace("; ", " and ")
            why = (
                f"Why here: across {t['region_id']}, where the {families} point to "
                f"mineralisation in the same {cells} grid columns."
            )
        expected = finite_float(row.get("expected_target_m"))
        tests = f"What it tests: dug {_metres(length)} long and {reach:g} m deep across it, " + (
            f"it is expected to cross {expected:.0f} m of target."
            if expected >= 0.5
            else "its channel samples show what rock and minerals lie under the anomaly."
        )
        rank = t.get("rank") or 1
        worth = (
            "Worth: the one trench proposed; what its samples would settle about which "
            "geological picture holds is in the trench table."
            if programme == 1
            else f"Worth: of the {programme} trenches proposed, its samples would settle the "
            + ("most" if rank == 1 else f"{ordinal(rank)} most")
            + (
                ", given the trenches chosen before it on its ground,"
                if finite_float(row.get("ground_trench")) > 1
                else ""
            )
            + " about which geological picture holds (the number is in the trench table)."
        )
    along = _along_strike(t, record)
    out += [why + (f" {along}" if along else ""), tests, worth, f"Cost: {_cost_words(row)}"]
    return out


def _along_strike(t: dict, record: dict) -> str:
    """Where a trench stands among its ground's trenches along the strike, in plain words;
    nothing for a ground with one trench."""

    ids = [name for name in str(record.get("programme_trenches") or "").split("; ") if name]
    place = finite_float(t["row"].get("ground_trench"))
    if len(ids) < 2 or not math.isfinite(place):
        return ""
    together = (
        f"one of {len(ids)} trenches laid parallel along the strike of {t['region_id']} "
        f"({', '.join(ids)}), which together show whether it continues along strike"
    )
    if place == 1:
        return f"It is {together}."
    away = abs(finite_float(t["row"].get("along_strike_m")))
    return (
        f"It is {together}; it lies {away:.0f} m along strike from "
        f"{record.get('programme_trench')}."
    )


def facts_line(t: dict) -> str:
    """Where a trench runs and how it is dug, in one line."""

    row = t["row"]
    volume = finite_float(row.get("volume_m3"))
    return (
        f"{float(row['length_m']):.0f} m at azimuth {t['azimuth_grid']:.0f} grid "
        f"({t['azimuth_true']:.1f} true, {t['azimuth_magnetic']:.1f} magnetic) from E "
        f"{float(row['start_easting']):.1f} N {float(row['start_northing']):.1f} to E "
        f"{float(row['end_easting']):.1f} N {float(row['end_northing']):.1f}; "
        + (
            f"dug as {row['slope_handling']}; "
            if isinstance(row.get("slope_handling"), str)
            else ""
        )
        + (f"{volume:,.0f} m3; " if math.isfinite(volume) else "")
        + f"{_count(row.get('samples'))} channel samples."
    )


# ---- the plan --------------------------------------------------------------------------------
def plan_scale(width_m: float, height_m: float, panel_in: tuple[float, float]) -> int:
    """The first of :data:`PLAN_SCALES` at which ground ``width_m`` by ``height_m`` fits a panel
    ``panel_in`` inches wide and high."""

    for scale in PLAN_SCALES:
        if width_m <= panel_in[0] * 0.0254 * scale and height_m <= panel_in[1] * 0.0254 * scale:
            return scale
    return PLAN_SCALES[-1]


def _draw_trench(ax, log: StripLog) -> list[sheet_labels.Label]:
    """The trench on its plan: its dug stretches, stepped ones dashed, its pits, the ground left
    undug dotted, and a tick across it every :data:`CHAINAGE_STEP_M`. Returns each tick's
    chainage as a label at its end, to be placed beyond it with the plan's other names."""

    colour = color_ramps.PROPOSED_TRENCH_COLOUR
    line = log.line
    xs, ys = line.xy
    ax.plot(xs, ys, color=colour, lw=0.9, ls=":", zorder=12)
    stroke = [pe.withStroke(linewidth=5.6, foreground="black")]
    for a, b, kind in log.pieces:
        points = [line.interpolate(at) for at in (a, b)]
        px, py = [p.x for p in points], [p.y for p in points]
        ax.plot(px, py, color=colour, lw=3.8, solid_capstyle="butt", zorder=13, path_effects=stroke)
        if kind == "stepped trench":
            ax.plot(px, py, color="white", lw=1.2, ls=(0, (3, 3)), zorder=13.5)
    for at in log.pits:
        point = line.interpolate(at)
        ax.plot(point.x, point.y, "s", ms=4.6, mfc=colour, mec="black", mew=0.7, zorder=14)
    normal = np.array([-log.along[1], log.along[0]])
    end = float(log.edges[-1])
    # A regular tick that rounds to the end's own chainage (225 beside an end at 225.4) would print
    # the same number twice; the end's tick stands for it.
    regular = [at for at in np.arange(0.0, end, CHAINAGE_STEP_M) if f"{at:.0f}" != f"{end:.0f}"]
    ticks = [*regular, end]
    labels = []
    for at in ticks:
        e, n = log.at(at)
        size = 9.0 if (at % (2 * CHAINAGE_STEP_M) < 1e-6 or at == end) else 6.0
        ax.plot(
            [e - normal[0] * size, e + normal[0] * size],
            [n - normal[1] * size, n + normal[1] * size],
            color="black",
            lw=0.9,
            zorder=14,
        )
        tip = (float(e + normal[0] * size), float(n + normal[1] * size))
        labels.append(
            sheet_labels.Label(*tip, f"{at:.0f}", {"zorder": 15}, mark_pt=0.0, rank=CHAINAGE,
                             toward=(float(normal[0]), float(normal[1])))
        )  # fmt: skip
    return labels


def trench_plan_figure(D: PackageDrawing, t: dict, log: StripLog, context: FieldContext):
    """A programme trench's plan at a stated true scale: the ground's hillshade (under the
    package's satellite background where it draws one), the geological map, the deposit body it
    crosses, the trench with its chainage and dug stretches, soil stations by class, IP lines,
    mapped veins and faults, the trenches and holes already dug, a north arrow and a scale
    bar."""

    S = D.scene
    fig = plt.figure(figsize=A4L)
    rect = PLAN_PANEL
    panel = (rect[2] * A4L[0], rect[3] * A4L[1])
    start = log.start
    end = np.array(log.at(float(log.edges[-1]))).ravel()
    width = abs(end[0] - start[0]) + 2 * PLAN_MARGIN_M
    height = abs(end[1] - start[1]) + 2 * PLAN_MARGIN_M
    scale = plan_scale(width, height, panel)
    half_w, half_h = panel[0] * 0.0254 * scale / 2, panel[1] * 0.0254 * scale / 2
    cx, cy = (start[0] + end[0]) / 2, (start[1] + end[1]) / 2
    frame = (cx - half_w, cx + half_w, cy - half_h, cy + half_h)
    view = box(frame[0], frame[2], frame[1], frame[3])
    ax = fig.add_axes(rect)
    draw_relief(ax, D, frame, alpha=0.6)
    # Drawn before the names are placed, so that they keep clear of it.
    map_sheets.scale_bar(ax, frame)
    units: list[sheet_labels.Label] = []
    labels: list = []
    handles: list[Any] = []
    classes: dict[str, str] = {}
    if context.geology is not None:
        mapped = context.geology[context.geology.intersects(view)]
        for row in mapped.itertuples():
            colour = D.class_colours.get(row.rock_class, "#bdbdbd")
            classes.setdefault(row.rock_class or "unclassed", colour)
            part = row.geometry.intersection(view)
            for piece in getattr(part, "geoms", [part]):
                if piece.is_empty or piece.geom_type != "Polygon":
                    continue
                xs, ys = piece.exterior.xy
                ax.fill(xs, ys, color=colour, alpha=0.22, lw=0, zorder=1.5)
                ax.plot(xs, ys, color=colour, lw=0.6, zorder=1.6, gid=sheet_labels.WRITTEN_OVER)
                if piece.area > 0.01 * view.area:
                    point = piece.representative_point()
                    units.append(
                        sheet_labels.Label(point.x, point.y, geology_map.unit_label(str(row.code)),
                                         {"color": "0.2", "zorder": 2}, mark_pt=0.0, rank=UNITS)
                    )  # fmt: skip
        handles += [
            plt.Rectangle((0, 0), 1, 1, fc=colour, alpha=0.5, ec=colour,
                          label=f"mapped {name.replace('_', ' ')}")
            for name, colour in classes.items()
        ]  # fmt: skip
    footprints = getattr(S, "deposit_footprints", None) or {}
    bodies = {b["target"]: b for b in log.bodies}
    for target, body in bodies.items():
        geometry = footprints.get(str(target))
        colour = color_ramps.DEPOSIT_MODEL_COLOURS.get(str(body["model"]), "#888888")
        if geometry is not None:
            for piece in getattr(geometry, "geoms", [geometry]):
                xs, ys = piece.exterior.xy
                ax.fill(xs, ys, color=colour, alpha=0.1, lw=0, zorder=3)
                ax.plot(xs, ys, color=colour, lw=1.8, zorder=3.1,
                        path_effects=[pe.withStroke(linewidth=2.8, foreground="black")])  # fmt: skip
        columns = context.grounds.columns.get(body["ground_id"])
        for square in context.grounds.squares(columns if columns is not None else []):
            xs, ys = square.exterior.xy
            ax.plot(
                xs, ys, color=colour, lw=0.5, ls="--", zorder=3.2, gid=sheet_labels.WRITTEN_OVER
            )
        handles.append(
            plt.Rectangle((0, 0), 1, 1, fc=colour, alpha=0.4, ec="black",
                          label=f"deposit-hypothesis body {body['id']}: "
                          f"{body['model_label']} (footprint; dashed squares: its grid cells "
                          "within the trench's reach)")
        )  # fmt: skip
    if t["kind"] != "deposit body":
        columns = context.grounds.columns.get(t["region_id"])
        squares = context.grounds.squares(columns if columns is not None else [])
        for square in squares:
            xs, ys = square.exterior.xy
            ax.plot(
                xs, ys, color="magenta", lw=0.7, ls="--", zorder=3.2, gid=sheet_labels.WRITTEN_OVER
            )
        if squares:
            handles.append(
                plt.Line2D([], [], color="magenta", lw=0.7, ls="--",
                           label=f"{t['region_id']}: the grid cells of the ground it tests")
            )  # fmt: skip
    if context.traces is not None and len(context.traces):
        shown = context.traces[
            context.traces["type"].astype(str).isin(TRACE_STYLES) & context.traces.intersects(view)
        ]
        for row in shown.itertuples():
            colour, width_pt, dash = TRACE_STYLES[str(row.type)]
            for piece in getattr(row.geometry, "geoms", [row.geometry]):
                xs, ys = piece.xy
                ax.plot(xs, ys, color=colour, lw=width_pt, ls=dash, zorder=7)
        handles += [
            plt.Line2D([], [], color=TRACE_STYLES[kind][0], lw=TRACE_STYLES[kind][1],
                       label=f"mapped {kind}")
            for kind in TRACE_STYLES
            if (shown["type"].astype(str) == kind).any()
        ]  # fmt: skip
    soil_layer(ax, D, view, True, labels)
    stations: list[sheet_labels.Label] = []
    line_names = ip_line_layer(ax, S, view, True, stations)
    dug_trench_layer(ax, S, view, True, labels)
    drilled_hole_layer(ax, S, view, labels)
    for other in S.trench_designs:
        if not other["programme"] or other["name"] == t["name"]:
            continue
        if other["line"].intersects(view):
            xs, ys = other["line"].xy
            ax.plot(xs, ys, color=color_ramps.PROPOSED_TRENCH_COLOUR, lw=1.6, alpha=0.6,
                    zorder=11)  # fmt: skip
            middle = other["line"].interpolate(0.5, normalized=True)
            if view.contains(middle):
                labels.append((middle.x, middle.y, other["name"], {"fontsize": 6.0}))
    chainage = _draw_trench(ax, log)
    ax.set_xlim(frame[0], frame[1])
    ax.set_ylim(frame[2], frame[3])
    ax.set_aspect("equal")
    begin = (float(start[0]), float(start[1]), f"{t['name']} start")
    named = [
        sheet_labels.Label(float(x), float(y), str(text), dict(style), rank=rank)
        for rank, group in ((NAMED, labels), (IP_LINES, line_names))
        for x, y, text, style in group
    ]
    # The names keep off the trench, the body's outline, the soil stations and every other line
    # but the background (the geological contacts, the grid cells, the IP lines and their ticks,
    # ``sheet_labels.WRITTEN_OVER``): BT-1's plan wrote a unit's code under its trench and an IP
    # station's number on its body's outline (the documents re-audit of 5 December 2026).
    sheet_labels.place(
        ax,
        [sheet_labels.Label(*begin, {"fontsize": 7.4, "fontweight": "bold"}, rank=START),
         *chainage, *named, *(replace(label, rank=IP_STATIONS) for label in stations), *units],
        size=6.0, zorder=18, avoid_drawn=True,
    )  # fmt: skip
    ax.ticklabel_format(useOffset=False, style="plain")
    ax.tick_params(labelsize=5.6)
    # Beside the map, below its key: over the map the arrow hid what lay under it.
    map_sheets.north_arrow(fig, x=0.69, y=0.15, height=0.06)
    ax.set_title(
        f"{t['shown']}: plan at 1:{scale:,} on an A4 page (true scale), chainage every "
        f"{CHAINAGE_STEP_M:g} m from its start",
        fontsize=8,
        loc="left",
    )
    colour = color_ramps.PROPOSED_TRENCH_COLOUR
    handles = [
        plt.Line2D([], [], color=colour, lw=3.8,
                   path_effects=[pe.withStroke(linewidth=5.6, foreground="black")],
                   label=f"{t['shown']}, dug as trench (dashed white where stepped)"),
        plt.Line2D([], [], ls="none", marker="s", ms=4.6, mfc=colour, mec="black",
                   label="pit, where the ground is too steep for a trench"),
        plt.Line2D([], [], color=colour, lw=0.9, ls=":", label="ground not dug"),
        plt.Line2D([], [], color="black", lw=0.9, label=f"chainage tick every {CHAINAGE_STEP_M:g} m"),
        plt.Line2D([], [], color=colour, lw=1.6, alpha=0.6, label="another proposed trench"),
        plt.Line2D([], [], color="purple", lw=1.6, label="IP line (electrode spread; stations)"),
        *handles,
        *soil_handles(D),
    ]  # fmt: skip
    if S.trenches:
        handles.append(plt.Line2D([], [], color=color_ramps.TRENCH_COLOUR, lw=3.0,
                                  label="trench already dug"))  # fmt: skip
    if S.holes:
        handles.append(plt.Line2D([], [], ls="none", marker="s", mfc="white", mec="black",
                                  label="drilled hole (depth)"))  # fmt: skip
    for handle in handles:
        handle.set_label(textwrap.fill(handle.get_label(), 62))
    fig.legend(handles=handles, loc="upper left", bbox_to_anchor=(0.665, 0.92), fontsize=5.8,
               frameon=True)  # fmt: skip
    fig.text(
        0.665,
        0.05,
        "\n".join(
            textwrap.wrap(
                f"Coordinates EPSG:{S.epsg}; grid north up. Ground: the terrain's hillshade, a "
                "picture drawn bilinearly, not data. Geology: the mapped units in the "
                "calculation's rock classes. Soil stations by their strongest element over its "
                f"fence; those within {SOIL_BUFFER_M:g} m of the trench are on its strip log."
                + (f" {t['site_note']}" if t["site_note"] else ""),
                70,
            )
        ),
        fontsize=5.8,
        va="bottom",
    )
    title = fig.suptitle(f"{S.title}: trench {t['shown']}{S.of_run}, plan", fontsize=11,
                         fontweight="bold", x=0.04, ha="left", y=0.975)  # fmt: skip
    map_sheets.fit_width(fig, title, smallest=8.0)
    return fig


# ---- the sampling and logging sheet ----------------------------------------------------------
def sample_runs(samples: pd.DataFrame) -> list[dict[str, Any]]:
    """The channel samples in runs of one length, kind of digging and ground, in order along
    the trench: the first and last sample of each, where it runs and how many it holds."""

    runs: list[dict[str, Any]] = []
    for row in samples.to_dict("records"):
        nominal = round(float(row["length_m"]))
        key = (row["dug_as"], row["ground"])
        if (
            runs
            and runs[-1]["key"] == key
            and row["dug_as"] != "pit"
            and abs(runs[-1]["to_m"] - row["from_m"]) < 1e-6
            and (runs[-1]["nominal"] == nominal or nominal < runs[-1]["nominal"])
        ):
            runs[-1].update(last=row["sample_id"], to_m=row["to_m"], count=runs[-1]["count"] + 1)
            continue
        runs.append(
            {
                "key": key,
                "first": row["sample_id"],
                "last": row["sample_id"],
                "from_m": row["from_m"],
                "to_m": row["to_m"],
                "count": 1,
                "nominal": max(1, nominal),
                "dug_as": row["dug_as"],
                "ground": row["ground"],
            }
        )
    return runs


def _cost_words(row: dict[str, Any]) -> str:
    cost = finite_float(row.get("cost_usd"))
    if math.isfinite(cost):
        return f"{usd(cost)} at the declared prices ({row.get('cost_basis')})."
    return "not costed until trench prices are declared."


def _access_words(row: dict[str, Any]) -> str:
    from mining_pipeline.core.drilling.collar_sites import site_words

    return site_words(row) or "not declared in the specification"


def sheet_lines(
    S, t: dict, log: StripLog, models: list[dict[str, Any]], points: pd.DataFrame, stem: str
) -> list[str]:
    """The sampling and logging sheet of a programme trench, as lines of a fixed-width page."""

    row = t["row"]
    settings = S.trench_record.get("settings") or {}
    wrap = textwrap.TextWrapper(width=170, subsequent_indent="    ")
    reach = finite_float(row.get("reach_m"))
    dug = "; ".join(f"{kind} {a:.1f}-{b:.1f} m" for a, b, kind in log.pieces) or "none"
    out = [
        "SETTING OUT AND DIGGING",
        *wrap.wrap(
            f"  {t['shown']}: {float(row['length_m']):.1f} m long"
            + _given(" (along the ground {:.0f} m)", row.get("ground_length_m"))
            + f" at azimuth {t['azimuth_grid']:.1f} grid, {t['azimuth_true']:.1f} true, "
            f"{t['azimuth_magnetic']:.1f} magnetic (declination of "
            f"{S.settings.declination_date.isoformat()})."
        ),
        *wrap.wrap(
            "  "
            + "; ".join(
                part
                for part in (
                    _given("Depth {:g} m (the trench's reach)", reach)
                    + _given(", {:g} m wide at its floor", settings.get("width_m"))
                    + _given(
                        ", walls sloped {:g} to 1 below 1.52 m", settings.get("wall_slope_h_per_v")
                    ),  # fmt: skip
                    _given("pits {:g} m square", settings.get("pit_width_m"))
                    + _given(" and {:g} m deep", settings.get("pit_depth_m")),
                )
                if part
            )
            + _given(". Volume {:,.0f} m3", row.get("volume_m3"))
            + "."
        ),
        *wrap.wrap(
            f"  Dug: {dug}"
            + (f"; pits at {', '.join(f'{at:.1f}' for at in log.pits)} m" if log.pits else "")
            + _given(". Steepest ground {:.0f} degrees", row.get("slope_max_deg"))
            + "."
        ),
        *wrap.wrap(f"  Access: {_access_words(row)}."),
        *wrap.wrap(f"  {t['site_note']}" if t["site_note"] else ""),
        *wrap.wrap(f"  Cost: {_cost_words(row)}"),
        "",
        f"POINTS ALONG THE TRENCH (every {CHAINAGE_STEP_M:g} m and its end; EPSG:{S.epsg} and "
        "WGS 84)",
        "  chainage (m)    easting       northing     RL (m)    longitude     latitude",
    ]
    for p in points.itertuples():
        out.append(
            f"  {p.chainage_m:>10.1f}  {p.easting:>11.2f}  {p.northing:>12.2f}  {p.rl_m:>8.1f}  "
            f"{p.longitude:>12.7f}  {p.latitude:>11.7f}"
        )
    samples = log.samples
    out += [
        "",
        f"CHANNEL SAMPLES ({len(samples)}; each sample with columns to log in "
        f"tables/{stem}_Trench_Samples.csv)",
        "  samples                              from-to (m)        number  length   dug as"
        "            where",
    ]
    for run in sample_runs(samples):
        ids = run["first"] if run["count"] == 1 else f"{run['first']} to {run['last']}"
        out.append(
            f"  {ids:<36} {run['from_m']:>7.1f}-{run['to_m']:<7.1f}  {run['count']:>6}  "
            f"{run['nominal']:>4} m   {run['dug_as']:<16}  {run['ground']}"
        )
    out += ["", "WHAT TO LOOK FOR"]
    if t["kind"] == "deposit body" and models:
        out += wrap.wrap(
            f"  Body {row.get('body_id')}: its deposit models in the order its run ranks them, "
            "with the minerals that carry each one's elements and the alteration that goes with "
            "it (the deposit catalogue)."
        )
        for k, model in enumerate(models, start=1):
            factor = model["support_ratio"]
            out += wrap.wrap(
                f"  {k}. {model['label']}"
                + (
                    f" ({factor_text(factor)} times likelier than barren ground)"
                    if math.isfinite(factor)
                    else ""
                )
            )
            if model["minerals"]:
                out += wrap.wrap(f"     Minerals: {', '.join(model['minerals'])}.")
            if model["alteration"]:
                out += wrap.wrap(f"     Alteration: {'; '.join(model['alteration'])}.")
            if model["elements"]:
                out += wrap.wrap(
                    f"     Elements: {model['elements']} Setting: {model['setting']}".rstrip()
                )
    elif models:
        out += wrap.wrap(
            "  The minerals that carry the elements the calculation reads: "
            f"{', '.join(models[0]['minerals'])}."
        )
    out += [*wrap.wrap("  Where along it: " + where_words(log, settings) + ".")]
    return out


def where_words(log: StripLog, settings: dict[str, Any]) -> str:
    """Where along a trench its strip log shows something to look at, in chainage."""

    parts = []
    own = [(b["from_m"], b["to_m"]) for b in log.bodies if b["own"]]
    if own:
        parts.append(f"the body's top at {_stretches(own)}")
    others = sorted({b["id"] for b in log.bodies if not b["own"]})
    for body in others:
        spans = [(b["from_m"], b["to_m"]) for b in log.bodies if b["id"] == body]
        parts.append(f"body {body} at {_stretches(spans)}")
    chargeable = np.zeros(len(log.chainage), bool)
    for name, (_weak, high) in log.ip_thresholds.items():
        chargeable |= (log.ip_source == name) & (np.nan_to_num(log.ip, nan=-1.0) >= high)
    spans = log.runs(chargeable)
    if spans:
        parts.append(f"chargeable IP at {_stretches(spans)}")
    if len(log.soil):
        high = log.soil[log.soil.fence_ratio >= 1.0]
        for element, rows in high.groupby("element"):
            at = ", ".join(f"{c:.0f}" for c in rows.chainage_m)
            parts.append(f"soil {element} over its fence at {at} m")
    for kind in ("vein", "fault", "dyke"):
        found = [c["at_m"] for c in log.crossings if c["type"] == kind]
        if found:
            parts.append(f"mapped {kind}{'s' if len(found) > 1 else ''} at "
                         + ", ".join(f"{at:.0f}" for at in found) + " m")  # fmt: skip
    contacts = [g["from_m"] for g in log.geology[1:]]
    if contacts:
        parts.append("mapped contacts at " + ", ".join(f"{at:.0f}" for at in contacts) + " m")
    return "; ".join(parts) if parts else "the whole trench, as its strip log shows"


def soil_class(ratio: float) -> int:
    """The class of :data:`drill_package_plan.SOIL_CLASSES` a value over its fence falls in."""

    for k, (low, high, _colour, _words) in enumerate(SOIL_CLASSES):
        if low <= ratio < high:
            return k
    return 0 if ratio < 0 else len(SOIL_CLASSES) - 1
