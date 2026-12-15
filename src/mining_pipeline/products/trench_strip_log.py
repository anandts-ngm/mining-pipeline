"""A proposed trench's strip log: its plain summary at the top, then the ground along its
chainage with the stretches dug as trench, stepped trench and pits to their depth, at true scale,
and beneath it, aligned on the same chainage, a track for each thing the trench will cross.

Every track is drawn cell for cell (``core.drilling.trench_strip``): each stretch takes the value
of the grid cell, model cell, map unit or sample beneath it, a step at every cell edge, nothing
smoothed or joined between cells. A track with nothing along the trench says so in a word.
"""

from __future__ import annotations

import math
import textwrap
from typing import Any

import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.colors import Normalize
from matplotlib.patches import Rectangle
from matplotlib.ticker import MultipleLocator

from mining_pipeline.core.drilling.trench_strip import SOIL_BUFFER_M, StripLog
from mining_pipeline.core.interpretation.deposit_bands import factor_text
from mining_pipeline.products import color_ramps
from mining_pipeline.products.drill_package_plan import SOIL_CLASSES, ppm_text
from mining_pipeline.products.drill_package_sections import A4L, PackageDrawing
from mining_pipeline.products.drill_package_trenches import GROUND_WORDS
from mining_pipeline.products.map_sheets import fit_width
from mining_pipeline.products.trench_field_pages import (
    TRACE_STYLES,
    facts_line,
    soil_class,
)

__all__ = ["NONE", "TRACKS", "strip_log_figure", "strip_scale"]

#: What a track with nothing along the trench says.
NONE = "none"
#: The tracks beneath the ground profile, top to bottom, with their names on the page.
TRACKS = (
    ("samples", "Channel samples"),
    ("body", "Deposit body"),
    ("ip", "IP chargeability"),
    ("soil", "Soil"),
    ("magnetics", "Magnetics"),
    ("geology", "Geology"),
    ("crossings", "Veins, faults"),
    ("belief", "Belief"),
)
#: Each track's height on the page in inches; the soil track takes a row per element.
TRACK_INCHES = {
    "samples": 0.24,
    "body": 0.3,
    "ip": 0.6,
    "magnetics": 0.45,
    "geology": 0.3,
    "crossings": 0.3,
    "belief": 0.36,
}
SOIL_ROW_INCHES = 0.14
GAP_INCHES = 0.06
#: The tracks' left and right edges and the foot of the last track, as fractions of the A4
#: landscape page; the profile's top lies beneath the summary.
LEFT, RIGHT, FOOT = 0.13, 0.86, 0.07
#: The summary at the top of the page: where it starts, its size and line spacing, and how many
#: characters a line holds across the page.
SUMMARY_TOP, SUMMARY_SIZE, SUMMARY_SPACING, SUMMARY_CHARACTERS = 0.945, 7.0, 1.25, 190
#: The true scales a strip log is drawn at, the first at which the trench fits across the page
#: and its ground profile fits the height the tracks leave.
SCALES = (100, 200, 250, 500, 750, 1000, 1250, 1500, 2000, 2500, 3000, 4000, 5000, 7500, 10000)
#: The least height of the ground profile, so its labels have room on flat ground.
PROFILE_MIN_INCHES = 0.6
TICK_M = 25.0


def _track_height(name: str, log: StripLog, elements: list[str]) -> float:
    if name == "soil":
        return SOIL_ROW_INCHES * max(1, len(elements)) + 0.04
    return TRACK_INCHES[name]


def strip_scale(log: StripLog, width_in: float, height_in: float, depth_m: float) -> int:
    """The first of :data:`SCALES` at which the trench, with a little ground at each end, fits
    ``width_in`` and its ground profile (its relief, the depth dug ``depth_m`` and room above for
    its labels) fits ``height_in``."""

    span = float(log.edges[-1]) * 1.04 + 6.0
    relief = float(np.nanmax(log.ground_edges) - np.nanmin(log.ground_edges)) + depth_m + 8.0
    for scale in SCALES:
        if span <= width_in * 0.0254 * scale and relief <= height_in * 0.0254 * scale:
            return scale
    return SCALES[-1]


def _runs(values: np.ndarray, keys: np.ndarray | None = None) -> list[tuple[int, int]]:
    """The runs of samples of one value (and one key), as (start, stop) index pairs."""

    values = np.asarray(values, float)
    same = np.isclose(values[1:], values[:-1], rtol=0, atol=1e-12) | (
        np.isnan(values[1:]) & np.isnan(values[:-1])
    )
    if keys is not None:
        same &= np.asarray(keys)[1:] == np.asarray(keys)[:-1]
    cut = np.r_[0, np.flatnonzero(~same) + 1, len(values)]
    return list(zip(cut[:-1].tolist(), cut[1:].tolist(), strict=True))


def _none(ax) -> None:
    ax.text(
        0.5, 0.5, NONE, transform=ax.transAxes, ha="center", va="center", fontsize=7.2,
        color="0.4", style="italic",
    )  # fmt: skip


def _gaps(ax, log: StripLog, read: np.ndarray) -> None:
    """Say none along a stretch of the trench a track holds nothing for, where the stretch is
    long enough to hold the word."""

    span = float(np.diff(ax.get_xlim())[0])
    for a, b in log.runs(~np.asarray(read, bool)):
        if b - a >= 0.06 * span:
            ax.text((a + b) / 2, 0.5, NONE, transform=ax.get_xaxis_transform(), ha="center",
                    va="center", fontsize=6.0, color="0.45", style="italic")  # fmt: skip


def _side(fig, ax, text: str, *, left: bool) -> None:
    box = ax.get_position()
    y = box.y0 + box.height / 2
    if left:
        # In a column of its own at the page's left, clear of a track's own row labels.
        fig.text(0.03, y, text, ha="left", va="center", fontsize=6.6, fontweight="bold")
    else:
        fig.text(RIGHT + 0.006, y, text, ha="left", va="center", fontsize=5.4, linespacing=1.1)


def _profile(ax, D: PackageDrawing, t: dict, log: StripLog, scale: int) -> None:
    S = D.scene
    settings = S.trench_record.get("settings") or {}
    colour = color_ramps.PROPOSED_TRENCH_COLOUR
    edges, ground = log.edges, log.ground_edges
    # The ground runs on past the trench's ends along its line, so the page shows the slope it is
    # dug into; the trench's own ground is drawn over it in black.
    left, right = ax.get_xlim()
    beyond = np.linspace(left, right, 400)
    e, n = log.at(beyond)
    ax.plot(beyond, S.ground(e, n), color="0.6", lw=0.7, zorder=3)
    ax.plot(edges, ground, color="black", lw=0.9, zorder=4)
    for a, b, kind in log.pieces:
        on = (edges >= a - 1e-6) & (edges <= b + 1e-6)
        ax.fill_between(
            edges[on], ground[on] - log.reach, ground[on], facecolor=colour, edgecolor="black",
            lw=0.4, alpha=0.85, zorder=5, hatch="////" if kind == "stepped trench" else None,
        )  # fmt: skip
    width = float(settings.get("pit_width_m", 1.0))
    depth = float(settings.get("pit_depth_m", 1.5))
    for at in log.pits:
        z = float(np.interp(at, edges, ground))
        ax.add_patch(
            Rectangle((at - width / 2, z - depth), width, depth, fc=colour, ec="black", lw=0.5,
                      zorder=6)
        )  # fmt: skip
    for at, words in ((0.0, "start"), (float(edges[-1]), "end")):
        z = float(np.interp(at, edges, ground))
        ax.annotate(
            words, (at, z), xytext=(0, 9), textcoords="offset points", ha="center",
            fontsize=6.4, arrowprops={"arrowstyle": "-", "lw": 0.6}, zorder=7,
        )  # fmt: skip
    ax.set_aspect("equal")
    ax.xaxis.tick_top()
    ax.tick_params(labelsize=5.8, pad=1.5)
    ax.set_ylabel("RL (m)", fontsize=5.6)
    ax.set_title(
        f"{t['shown']}: the ground and what is dug, true scale 1:{scale:,} (chainage and "
        f"elevation alike); dug {log.reach:g} m deep, hatched where stepped, pits as squares",
        fontsize=7.4,
        loc="left",
        pad=12,
    )


def _samples(ax, log: StripLog) -> str:
    """The channel samples, alternating light and dark so each sample's ends show; the key
    names only the shades drawn."""

    shades = {
        "in the ground tested": ("#525252", "#bdbdbd"),
        "background": ("#2171b5", "#9ecae1"),
        "ground not recorded by the run": ("#525252", "#bdbdbd"),
    }
    drawn = set()
    for k, row in enumerate(log.samples.to_dict("records")):
        if row["dug_as"] == "pit":
            ax.plot((row["from_m"] + row["to_m"]) / 2, 0.5, "s", ms=4.2, mfc="black", mec="black")
            continue
        colour = shades[row["ground"]][k % 2]
        ax.add_patch(Rectangle((row["from_m"], 0.15), row["length_m"], 0.7, fc=colour, lw=0))
        drawn.add(row["ground"])
    if not len(log.samples):
        _none(ax)
    words = [
        text
        for ground, text in (
            ("in the ground tested", "grey in the ground tested"),
            ("ground not recorded by the run", "grey where the run recorded no ground"),
            ("background", "blue in background"),
        )
        if ground in drawn
    ] + (["squares from pits"] if log.pits else [])
    return textwrap.fill(
        f"{len(log.samples)} samples" + (": " + ", ".join(words) if words else ""), 34
    )


def _bodies(ax, log: StripLog) -> str:
    if not log.bodies:
        _none(ax)
        return ""
    keys = []
    for b in log.bodies:
        colour = color_ramps.DEPOSIT_MODEL_COLOURS.get(str(b["model"]), "#888888")
        ax.add_patch(
            Rectangle((b["from_m"], 0.1), b["to_m"] - b["from_m"], 0.8, fc=colour,
                      ec="black" if b["own"] else colour, lw=0.6, alpha=1.0 if b["own"] else 0.55)
        )  # fmt: skip
        word = f"{b['id']}: {b['model_label']}"
        factor = float(b["support_ratio"]) if b["support_ratio"] is not None else math.nan
        if math.isfinite(factor):
            word += f", {factor_text(factor)} times likelier than barren ground"
        if word not in keys:
            keys.append(word)
    longest = max(log.bodies, key=lambda b: b["to_m"] - b["from_m"])
    ax.text(
        (longest["from_m"] + longest["to_m"]) / 2, 0.5, longest["id"], ha="center", va="center",
        fontsize=6.2, fontweight="bold", path_effects=[pe.withStroke(linewidth=2, foreground="white")],
    )  # fmt: skip
    return "\n".join(textwrap.fill(word, 34) for word in keys)


def _bars(ax, log: StripLog, values: np.ndarray, keys, cmap, top: float) -> None:
    norm = Normalize(0.0, top)
    for a, b in _runs(values, keys):
        value = float(values[a])
        if not math.isfinite(value):
            continue
        ax.add_patch(
            Rectangle((log.edges[a], 0.0), log.edges[b] - log.edges[a], value,
                      fc=cmap(norm(value)), ec="none")
        )  # fmt: skip


def _ip(ax, log: StripLog) -> str:
    values = np.asarray(log.ip, float)
    if not np.isfinite(values).any() and not log.ip_unresolved.any():
        _none(ax)
        return ""
    high = max([v[1] for v in log.ip_thresholds.values()] or [0.0])
    top = max(float(np.nanmax(values)) if np.isfinite(values).any() else 0.0, high) * 1.15
    top = top if top > 0 else 1.0
    _bars(ax, log, values, log.ip_source, color_ramps.colormap("chargeability"), top)
    for a, b in log.runs(log.ip_unresolved):
        ax.add_patch(
            Rectangle((a, 0.0), b - a, top, fc="0.9", ec="0.5", hatch="xx", lw=0.3)
        )  # fmt: skip
    for value in sorted({v[1] for v in log.ip_thresholds.values()}):
        ax.axhline(value, color="black", lw=0.7, ls=(0, (4, 2)))
    span = float(np.diff(ax.get_xlim())[0])
    placed = -math.inf
    for a, b in _runs(np.zeros(len(log.chainage)), log.ip_source):
        name = str(log.ip_source[a])
        # A model's name stands at the start of its stretch, where the stretch is long enough
        # to hold it and clear of the name before.
        label = name.removesuffix(" 2.5-D") if name.endswith(" 2.5-D") else "joint 3-D"
        # A character of the 5 pt label is about 3 pt wide, a 0.0048 share of the track's width.
        room = (len(label) + 2) * 0.0048 * span
        if name and log.edges[b] - log.edges[a] >= room and log.edges[a] >= placed:
            placed = float(log.edges[a]) + room
            ax.text(
                log.edges[a] + 0.5, top * 0.97, label, ha="left", va="top", fontsize=5.0,
                color="0.15", clip_on=True,
                path_effects=[pe.withStroke(linewidth=1.6, foreground="white")],
            )  # fmt: skip
    ax.set_ylim(0.0, top)
    ax.set_yticks([0.0, round(top / 1.15, 1)])
    _gaps(ax, log, np.isfinite(values) | log.ip_unresolved)
    thresholds = ", ".join(f"{v[1]:g}" for v in dict.fromkeys(log.ip_thresholds.values()))
    return (
        "mV/V, the largest cell\nwithin the trench's reach;\n"
        f"dashed: chargeable ({thresholds})"
        + ("\nhatched: not resolved" if log.ip_unresolved.any() else "")
    )


def _magnetics(ax, D: PackageDrawing, log: StripLog) -> str:
    values = np.asarray(log.chi, float) * 1000.0
    if not np.isfinite(values).any():
        _none(ax)
        return ""
    top = max(5.0, float(np.nanmax(values))) * 1.1
    _bars(ax, log, values, None, color_ramps.colormap("susceptibility"), top)
    ax.set_ylim(0.0, top)
    ax.set_yticks([0.0, round(top / 1.1, 1)])
    _gaps(ax, log, np.isfinite(values))
    return "susceptibility, SI \u00d7 10\u207b\u00b3,\nin the model's depth of\ninvestigation"


def _soil(ax, D: PackageDrawing, log: StripLog, elements: list[str]) -> str:
    S = D.scene
    if not len(log.soil):
        _none(ax)
        return f"within {SOIL_BUFFER_M:g} m"
    for k, element in enumerate(elements):
        y = len(elements) - 1 - k
        rows = log.soil[log.soil.element == element]
        fence = S.soil_fences.get(element, math.nan)
        ax.text(-0.004, y, f"{element} ({ppm_text(fence)})", transform=ax.get_yaxis_transform(),
                ha="right", va="center", fontsize=5.4)  # fmt: skip
        if not len(rows):
            ax.text(0.5, y, NONE, transform=ax.get_yaxis_transform(), ha="center", va="center",
                    fontsize=5.6, color="0.45", style="italic")  # fmt: skip
            continue
        for row in rows.to_dict("records"):
            ratio = float(row["fence_ratio"])
            colour = SOIL_CLASSES[soil_class(ratio)][2]
            ax.plot(row["chainage_m"], y, "D" if row["infill"] else "s", ms=4.4, mfc=colour,
                    mec="black", mew=0.4)  # fmt: skip
            if ratio >= 1.0:
                ax.text(row["chainage_m"], y + 0.32, ppm_text(row["value_ppm"]),
                        ha="center", va="bottom", fontsize=4.8, color="#7f0000")  # fmt: skip
    ax.set_ylim(-0.6, len(elements) - 0.4)
    ax.set_yticks([])
    handles = [
        plt.Line2D([], [], ls="none", marker="s", ms=4.0, mfc=colour, mec="black", mew=0.4,
                   label=text)
        for _low, _high, colour, text in SOIL_CLASSES[::-1]
    ]  # fmt: skip
    ax.legend(
        handles=handles, loc="center left", bbox_to_anchor=(1.003, 0.5), fontsize=5.0,
        frameon=False, handletextpad=0.3, borderaxespad=0.0, labelspacing=0.25,
        title=f"ppm, stations within {SOIL_BUFFER_M:g} m;\nfence in brackets", title_fontsize=5.0,
        alignment="left",
    )  # fmt: skip
    return ""


def _geology(ax, D: PackageDrawing, log: StripLog) -> str:
    if not log.geology:
        _none(ax)
        return ""
    span = float(log.edges[-1])
    shown = {}
    for g in log.geology:
        colour = D.class_colours.get(g["rock_class"], "#bdbdbd")
        shown.setdefault(g["rock_class"] or "unclassed", colour)
        ax.add_patch(Rectangle((g["from_m"], 0.1), g["to_m"] - g["from_m"], 0.8, fc=colour,
                               ec="black", lw=0.3, alpha=0.85))  # fmt: skip
        if g["to_m"] - g["from_m"] >= 0.07 * span:
            ax.text((g["from_m"] + g["to_m"]) / 2, 0.5, str(g["code"]), ha="center",
                    va="center", fontsize=5.8,
                    path_effects=[pe.withStroke(linewidth=2, foreground="white")])  # fmt: skip
    return "mapped units:\n" + "\n".join(name.replace("_", " ") for name in shown)


def _crossings(ax, log: StripLog) -> str:
    if not log.crossings:
        _none(ax)
        return ""
    for c in log.crossings:
        colour, width, _dash = TRACE_STYLES.get(c["type"], ("black", 1.0, "-"))
        ax.axvline(c["at_m"], color=colour, lw=width + 0.4)
        ax.text(c["at_m"] + 0.6, 0.5, c["type"], ha="left", va="center", fontsize=5.6,
                color=colour)  # fmt: skip
    return "mapped traces it crosses"


def _belief(ax, log: StripLog) -> str:
    persistence, belief = np.asarray(log.persistence, float), np.asarray(log.belief, float)
    if not (np.isfinite(persistence).any() or np.isfinite(belief).any()):
        _none(ax)
        return ""
    for values, style in ((persistence, "fill"), (belief, "line")):
        for a, b in _runs(values):
            value = float(values[a])
            if not math.isfinite(value):
                continue
            if style == "fill":
                ax.add_patch(Rectangle((log.edges[a], 0), log.edges[b] - log.edges[a], value,
                                       fc="0.7", lw=0))  # fmt: skip
            else:
                ax.plot([log.edges[a], log.edges[b]], [value, value], color="black", lw=0.9)
    ax.set_ylim(0.0, 1.0)
    ax.set_yticks([0.0, 1.0])
    return (
        "the calculation's mean belief\n(line) and persistence\n(shaded), per grid cell;\n"
        f"largest {np.nanmax(belief):.2f} and {np.nanmax(persistence):.2f}"
    )


def strip_log_figure(D: PackageDrawing, t: dict, log: StripLog, summary: list[str]):
    """A programme trench's strip log page: its plain ``summary`` at the top, the ground and
    what is dug at a true scale, and every track beneath it on the same chainage."""

    S = D.scene
    settings = S.trench_record.get("settings") or {}
    elements = list(S.soil_fences)
    fig = plt.figure(figsize=A4L)
    page_h = A4L[1]
    kind = GROUND_WORDS.get(t["kind"], t["kind"])
    title = fig.suptitle(
        f"{S.title}: trench {t['shown']}{S.of_run}, across {kind} {t['region_id']}"
        + (f" ({t['row'].get('body_id')})" if t["kind"] == "deposit body" else ""),
        fontsize=11, fontweight="bold", x=0.04, ha="left", y=0.978,
    )  # fmt: skip
    fit_width(fig, title, smallest=8.0)
    lines = [
        line
        for text in [facts_line(t), *summary]
        for line in textwrap.wrap(text, SUMMARY_CHARACTERS, subsequent_indent="    ")
    ]
    fig.text(0.04, SUMMARY_TOP, "\n".join(lines), fontsize=SUMMARY_SIZE, va="top",
             linespacing=SUMMARY_SPACING)  # fmt: skip
    # The profile's title and its chainage labels stand above it, beneath the summary.
    top = SUMMARY_TOP - len(lines) * SUMMARY_SIZE * SUMMARY_SPACING / 72 / page_h - 0.06
    width_in = (RIGHT - LEFT) * A4L[0]
    tracks = [(name, _track_height(name, log, elements)) for name, _ in TRACKS]
    room = (top - FOOT) * page_h - sum(h + GAP_INCHES for _, h in tracks) - GAP_INCHES - 0.05
    depth = max(log.reach, float(settings.get("pit_depth_m", 1.5)))
    scale = strip_scale(log, width_in, max(PROFILE_MIN_INCHES, room), depth)
    metres_per_inch = 0.0254 * scale
    end = float(log.edges[-1])
    x0 = end / 2 - width_in * metres_per_inch / 2
    x1 = end / 2 + width_in * metres_per_inch / 2
    low = float(np.nanmin(log.ground_edges)) - depth - 1.5
    high = float(np.nanmax(log.ground_edges)) + 6.0
    profile_in = max(PROFILE_MIN_INCHES, (high - low) / metres_per_inch)
    # What the profile leaves of the page goes to the tracks drawn as values, up to half again
    # their height, so a short trench's page is not left empty below its tracks.
    held = {
        "ip": bool(np.isfinite(log.ip).any() or log.ip_unresolved.any()),
        "soil": bool(len(log.soil)),
        "magnetics": bool(np.isfinite(log.chi).any()),
    }
    spare = room - profile_in
    growing = sum(h for name, h in tracks if held.get(name))
    grow = min(1.5, 1.0 + max(0.0, spare) / growing) if growing else 1.0
    tracks = [(name, h * grow if held.get(name) else h) for name, h in tracks]
    middle = (low + high) / 2
    z0, z1 = middle - profile_in * metres_per_inch / 2, middle + profile_in * metres_per_inch / 2
    profile = fig.add_axes((LEFT, top - profile_in / page_h, RIGHT - LEFT, profile_in / page_h))
    profile.set_gid("profile")
    profile.set_xlim(x0, x1)
    profile.set_ylim(z0, z1)
    _profile(profile, D, t, log, scale)
    profile.xaxis.set_major_locator(MultipleLocator(TICK_M))
    top -= (profile_in + GAP_INCHES + 0.05) / page_h
    axes: dict[str, Any] = {}
    for name, height in tracks:
        ax = fig.add_axes((LEFT, top - height / page_h, RIGHT - LEFT, height / page_h))
        ax.set_xlim(x0, x1)
        ax.set_ylim(0.0, 1.0)
        ax.set_yticks([])
        ax.xaxis.set_major_locator(MultipleLocator(TICK_M))
        ax.grid(axis="x", color="0.85", lw=0.4, zorder=0)
        ax.tick_params(labelsize=5.4, pad=1.0, length=2.0)
        ax.tick_params(axis="x", labelbottom=False)
        for side in ("top", "right"):
            ax.spines[side].set_linewidth(0.4)
        ax.set_gid(f"track:{name}")
        axes[name] = ax
        top -= (height + GAP_INCHES) / page_h
    keys = {
        "samples": _samples(axes["samples"], log),
        "body": _bodies(axes["body"], log),
        "ip": _ip(axes["ip"], log),
        "soil": _soil(axes["soil"], D, log, elements),
        "magnetics": _magnetics(axes["magnetics"], D, log),
        "geology": _geology(axes["geology"], D, log),
        "crossings": _crossings(axes["crossings"], log),
        "belief": _belief(axes["belief"], log),
    }
    for name, words in TRACKS:
        _side(fig, axes[name], words, left=True)
        if keys[name]:
            _side(fig, axes[name], keys[name], left=False)
    last = axes[TRACKS[-1][0]]
    last.tick_params(axis="x", labelbottom=True)
    last.set_xlabel("Chainage from the trench's start (m)", fontsize=6.6, labelpad=1.5)
    note = (
        "Every track is drawn on the trench's own chainage, cell for cell: each stretch is the "
        "grid cell, model cell, map unit or sample beneath it, unsmoothed. Elevations "
        f"{S.vertical_datum}; the ground beyond the trench is drawn grey. Its plan and sampling "
        "sheet follow; how each track is read is on the Methods sheet."
    )
    fig.text(0.04, 0.008, "\n".join(textwrap.wrap(note, 230)), fontsize=5.8, va="bottom")
    return fig
