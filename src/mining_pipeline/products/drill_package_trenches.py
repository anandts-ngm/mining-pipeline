"""The trenches a drill calculation designed, drawn for its trench package, and what its drill
package says where the run designed no hole.

The run's trench designs (``core.drilling.package_trenches``) are drawn on the plan, every
programme trench in the shared standard's one proposed-trench colour
(``color_ramps.PROPOSED_TRENCH_COLOUR``) and labelled with its id, and its other options dashed
in it, and listed in a trench table and a table of trench ends for the field. The trench package
(``products.trench_package``) draws them, with each programme trench's strip log, plan and
sampling sheet (``products.trench_strip_log``, ``products.trench_field_pages``), and the drill
package's summary names it and gives each programme trench one line.
The drill package's plan outlines the undecided volumes and, in a package of no hole, shades the
ground that came near a target (the columns whose persistence reaches the package's
``near_miss_persistence``), so a reader sees how close the area came. Its summary says why no
hole, or no target hole, was designed, from ``core.drilling.no_hole`` (:func:`why_lines`), and a
package of no hole also summarises the evidence its pages draw.
"""

from __future__ import annotations

import math
from typing import Any

import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.collections import PatchCollection

from mining_pipeline.core.drilling.information import information_words, narrowed
from mining_pipeline.core.drilling.package_scene import PackageScene, region_footprint
from mining_pipeline.core.drilling.package_tiers import expected_target, unsited_note
from mining_pipeline.products import color_ramps, sheet_labels
from mining_pipeline.products.drill_package_bodies import trench_bodies
from mining_pipeline.products.drill_package_sections import REGION_COLOUR, PackageDrawing
from mining_pipeline.products.hole_value import at_base_rates, information_usd

__all__ = [
    "GROUND_WORDS",
    "draw_near_miss",
    "evidence_lines",
    "draw_trenches",
    "near_miss_classes",
    "near_miss_key",
    "plan_handles",
    "trench_colour",
    "trench_handles",
    "trench_line",
    "trench_package_line",
    "trench_package_name",
    "trench_table",
    "trench_tables",
    "trench_words",
    "why_lines",
]

#: How the undecided volumes are outlined on the plan.
UNDECIDED_COLOUR, UNDECIDED_WIDTH, UNDECIDED_DASH = REGION_COLOUR, 1.1, ":"
#: The near-miss shading: each column in the class of the largest persistence down it, in steps
#: of a tenth, on the persistence palette of the shared standard.
NEAR_MISS_STEP = 0.1
NEAR_MISS_ALPHA = 0.55
#: An option whose region has no programme trench of its own.
OTHER_OPTION_COLOUR = "dimgray"
#: What a deposit body's further trench along its strike is worth: the hole-value run values one
#: crossing of a body, its first trench's (``hole_value_trenches``, its continuity trench class).
CONTINUITY_WORDS = (
    "a continuity trench: what a crossing tells about the body is valued with its first trench"
)
#: How the kind of ground a trench tests is named.
GROUND_WORDS = {
    "target": "target volume",
    "near miss": "near-miss ground",
    "deposit body": "deposit-hypothesis body",
    "shared anomaly": "shared surface anomaly",
}


def _persistence_colours():
    return color_ramps.colormap("persistence")


def trench_colour(S: PackageScene, t: dict) -> str:
    """A trench's colour: every programme trench the one proposed-trench colour, as an option of
    a region with a programme trench is (drawn dashed); an option of a region without one grey."""

    if t["programme"] or any(
        p["programme"] and p["region_id"] == t["region_id"] for p in S.trench_designs
    ):
        return color_ramps.PROPOSED_TRENCH_COLOUR
    return OTHER_OPTION_COLOUR


def _bar(S: PackageScene) -> float:
    return float(S.no_hole.get("persistence_threshold", 0.5))


def near_miss_classes(S: PackageScene) -> list[tuple[float, float]]:
    """The near-miss classes the plan draws, one after another from the package's floor up to the
    class of the largest persistence a column reached; the last closes at one."""

    floor = float(S.near_miss["floor"])
    values = np.asarray(S.near_miss["persistence"], float)
    if not len(values):
        return []
    steps = round(1.0 / NEAR_MISS_STEP)
    edges = sorted(
        {round(floor, 6)}
        | {
            round(k * NEAR_MISS_STEP, 6)
            for k in range(1, steps)
            if floor < k * NEAR_MISS_STEP <= float(values.max())
        }
    )
    return list(zip(edges, [*edges[1:], 1.0], strict=True))


#: The room below the near-miss key's bar for its tick marks and numbers, and a gap, in points.
NEAR_MISS_TICKS_PT = 11.0


def near_miss_key(ax, D: PackageDrawing) -> None:
    """The near-miss classes' key, a short colour bar in the lower right corner of the plan's
    overview, the persistence bar marked on it, above the scale bar's white ground there
    (``drill_package_plan.map_furniture``): drawn at a fixed height, the key lay under that
    ground, which hid its right end and its title (Nogoon Tolgoi's plan)."""

    from matplotlib.cm import ScalarMappable
    from matplotlib.colors import BoundaryNorm, ListedColormap

    S = D.scene
    classes = near_miss_classes(S)
    if not classes:
        return
    edges = [classes[0][0], *(high for _, high in classes)]
    cmap = _persistence_colours()
    colours = ListedColormap([cmap((low + high) / 2) for low, high in classes])
    bottom = 0.035
    ax.apply_aspect()
    to_axes = ax.transAxes.inverted()
    ticks = NEAR_MISS_TICKS_PT * ax.figure.dpi / 72.0 / ax.get_window_extent().height
    for patch in ax.patches:
        if patch.get_gid() == sheet_labels.FURNITURE:
            (west, _), (east, top) = to_axes.transform(patch.get_window_extent().get_points())
            if east > 0.56 and west < 0.96:
                bottom = max(bottom, float(top) + ticks)
    key = ax.inset_axes((0.56, bottom, 0.4, 0.03))
    bar = ax.figure.colorbar(
        ScalarMappable(BoundaryNorm(edges, len(classes)), colours), cax=key,
        orientation="horizontal", ticks=edges, alpha=NEAR_MISS_ALPHA,
    )  # fmt: skip
    bar.ax.tick_params(labelsize=5.0, length=2, pad=1)
    bar.ax.set_xticklabels([f"{edge:.1f}".rstrip("0").rstrip(".") for edge in edges])
    if edges[0] <= _bar(S) <= edges[-1]:
        bar.ax.axvline(_bar(S), color="black", lw=1.2)
    bar.ax.set_title(f"largest persistence down each column (bar {_bar(S):g})", fontsize=5.4, pad=2)


def draw_near_miss(ax, D: PackageDrawing, labels: list) -> None:
    """The columns that came near a target, shaded by the class of their largest persistence,
    and the undecided volumes outlined and named."""

    S = D.scene
    e, n, _ = S.grid.centres()
    half = S.grid.cell / 2
    values = np.asarray(S.near_miss["persistence"], float)
    cmap = _persistence_colours()
    for low, high in near_miss_classes(S):
        chosen = (values >= low) & ((values < high) | (high >= 1.0))
        if not chosen.any():
            continue
        squares = [
            plt.Rectangle((e[a] - half, n[b] - half), 2 * half, 2 * half)
            for a, b in zip(S.near_miss["i"][chosen], S.near_miss["j"][chosen], strict=True)
        ]
        ax.add_collection(
            PatchCollection(
                squares, facecolor=cmap(min(1.0, (low + high) / 2)), edgecolor="none",
                alpha=NEAR_MISS_ALPHA, zorder=3.5,
            )
        )  # fmt: skip
    for volume in S.undecided:
        footprint = region_footprint(S, volume["cells"])
        for part in getattr(footprint, "geoms", [footprint]):
            xs, ys = part.exterior.xy
            ax.plot(xs, ys, color=UNDECIDED_COLOUR, lw=UNDECIDED_WIDTH, ls=UNDECIDED_DASH, zorder=4)
        centre = footprint.centroid
        labels.append(
            (centre.x, centre.y, volume["region_id"], {"color": "darkmagenta", "fontsize": 6.2})
        )


def draw_trenches(ax, D: PackageDrawing, view, detail: bool, labels: list) -> None:
    """The run's trench designs: the options dashed beneath, each programme trench in the
    proposed-trench colour over them, labelled by its id."""

    S = D.scene
    for t in sorted(S.trench_designs, key=lambda t: t["programme"]):
        xs, ys = t["line"].xy
        colour = trench_colour(S, t)
        if t["programme"]:
            for a, b in _dug(t):
                piece = [t["line"].interpolate(at) for at in (a, b)]
                ax.plot(
                    [p.x for p in piece], [p.y for p in piece], color=colour,
                    lw=3.4 if detail else 2.6, solid_capstyle="butt", zorder=12,
                    path_effects=[pe.withStroke(linewidth=5.2 if detail else 4.0,
                                                foreground="black")],
                )  # fmt: skip
            for at in t["pits"] or []:
                point = t["line"].interpolate(float(at))
                ax.plot(point.x, point.y, "s", ms=4.0 if detail else 3.2, mfc=colour, mec="black",
                        mew=0.7, zorder=12.6)  # fmt: skip
            ax.plot(xs, ys, "o", ms=3.2, mfc="white", mec="black", mew=0.6, zorder=12.5)
            middle = t["line"].interpolate(0.5, normalized=True)
            if view.contains(middle):
                labels.insert(
                    0,
                    (middle.x, middle.y, t["shown"],
                     {"fontsize": 7.4 if detail else 6.4, "fontweight": "bold", "color": "black"}),
                )  # fmt: skip
        else:
            ax.plot(xs, ys, color=colour, lw=1.1 if detail else 0.8, ls="--", zorder=11)


def _dug(t: dict) -> list[tuple[float, float]]:
    """The stretches of a trench dug as trench, by chainage from its start; the whole line for a
    run that recorded none."""

    if t["pieces"] is None:
        return [(0.0, float(t["line"].length))]
    return [(float(a), float(b)) for a, b, _ in t["pieces"]]


#: What the kinds of ground a trench tests are called in the trench package, plainly: the
#: Methods sheet says that only target volumes are targets.
KIND_WORDS = {
    "target": "target volume",
    "near miss": "near-miss ground",
    "deposit body": "deposit-hypothesis body",
    "shared anomaly": "shared surface anomaly",
}


def body_words(S: PackageScene, t: dict) -> str:
    """A deposit-body trench's body, whether a hole tests it too, and its value and class where
    the package was given the hole-value run that valued it; nothing for another kind."""

    from mining_pipeline.core.drilling.body_holes import evidence_words

    if t["kind"] != "deposit body":
        return ""
    row = t["row"]
    hole = row.get("body_hole")
    beside = f"also drilled by {hole}" if isinstance(hole, str) and hole else "no hole tests it"
    text = (
        f"deposit-hypothesis body {row.get('body_id')} ({row.get('body_model_label')}, Bayes "
        f"factor {_fmt(row.get('body_bayes_factor'), '.3g')} against barren ground, "
        f"{evidence_words(row)}; {_fmt(row.get('body_area_rank'), '.0f')} of "
        f"{_fmt(row.get('body_area_ranked'), '.0f')} in its area), NOT A TARGET; it exposes "
        f"{_fmt(row.get('body_m'), '.0f')} m across the body; {beside}"
    )
    if _number(row, "ground_trench") > 1:
        return text + f"; {CONTINUITY_WORDS}"
    values = getattr(S, "trench_values", None)
    valued = (
        values[values["trench_id"].astype(str) == str(row.get("trench_id"))]
        if values is not None
        else None
    )
    if valued is None or valued.empty:
        return text + "; not valued: the package was given no hole-value run that valued it"
    return (
        text
        + "; its channel samples' information about the body is worth "
        + (trench_value_words(S, valued.iloc[0]))
    )


def trench_value_words(S: PackageScene, found) -> str:
    """A body trench's value of information and class, ``found`` its row of the hole-value run's
    ``Trench_Values.csv``: the value at the base rate the class is taken at, with the other base
    rate's beside it, against its cost or, where no trench price is declared, saying so (the
    review of 9 December 2026: 'not worth digging' read as a judgement of the ground)."""

    rate = (getattr(S, "hole_value_facts", None) or {}).get("base_rate")
    others = [
        f"{information_usd(item['value_of_information_usd'])} at the {item['rate']} base rate"
        for item in at_base_rates(found, "trench_class")
        if item["rate"] != rate
    ]
    cost = _number(found, "trench_cost_usd")
    return (
        information_usd(found.get("value_of_information_usd"))
        + (f" at the {rate} base rate of record" if rate else "")
        + (f" ({'; '.join(others)})" if others else "")
        + (
            f" against a cost of USD {cost:,.0f}"
            if math.isfinite(cost)
            else ", set against no cost as no trench price is declared"
        )
        + f": {found['trench_class']}"
    )


def plan_handles(D: PackageDrawing) -> list[Any]:
    """The plan's key for the near-miss shading, the undecided volumes and the trenches."""

    S = D.scene
    handles: list[Any] = []
    classes = near_miss_classes(S)
    if classes:
        handles.append(
            plt.Rectangle(
                (0, 0), 1, 1, fc=_persistence_colours()(0.5), alpha=NEAR_MISS_ALPHA, ec="none",
                label=f"column whose persistence reaches {classes[0][0]:g} (key on the overview)",
            )
        )  # fmt: skip
    if S.undecided:
        handles.append(
            plt.Line2D(
                [], [], label=f"undecided volume (could reach {_bar(S):g}, not decided)",
                color=UNDECIDED_COLOUR, lw=UNDECIDED_WIDTH, ls=UNDECIDED_DASH,
            )
        )  # fmt: skip
    return handles + trench_handles(D)


def trench_handles(D: PackageDrawing) -> list[Any]:
    """The key's entries for the trench designs: each programme trench, and the options."""

    S = D.scene
    handles: list[Any] = []
    for t in S.trench_designs:
        if t["programme"]:
            row = t["row"]
            handles.append(
                plt.Line2D(
                    [], [], color=trench_colour(S, t), lw=2.6,
                    path_effects=[pe.withStroke(linewidth=4.0, foreground="black")],
                    label=f"{t['shown']} (programme trench"
                    + ("" if t["kind"] == "target" else f"; {KIND_WORDS.get(t['kind'], t['kind'])}")
                    + "): "
                    f"{float(row['length_m']):.0f} m at az {t['azimuth_grid']:.0f}, "
                    f"{expected_target(row['expected_target_m'], '.0f')}",
                )
            )  # fmt: skip
    if any(t["programme"] and t["pits"] for t in S.trench_designs):
        handles.append(
            plt.Line2D([], [], ls="none", marker="s", ms=4.0, mfc="white", mec="black",
                       label="pit, where the ground is too steep for a trench")
        )  # fmt: skip
    if any(not t["programme"] for t in S.trench_designs):
        handles.append(
            plt.Line2D(
                [],
                [],
                color=color_ramps.PROPOSED_TRENCH_COLOUR,
                lw=0.8,
                ls="--",
                label="trench option, not in the programme",
            )
        )
    return handles


def _fmt(value, spec=".1f") -> str:
    try:
        number = float(value)
    except TypeError, ValueError:
        return "-"
    return format(number, spec) if math.isfinite(number) else "-"


def _number(row: dict, key: str) -> float:
    from mining_pipeline.core.drilling.package_models import num

    return num(row.get(key))


def _crossed(row: dict) -> str:
    """The grounds a trench crosses target in, or a dash where it crosses none."""

    value = row.get("regions_crossed")
    return value if isinstance(value, str) and value else "-"


def cost_words(row: dict) -> str:
    """A trench's cost, or that none is declared."""

    cost = _number(row, "cost_usd")
    if math.isfinite(cost):
        return f"USD {cost:,.0f} ({row.get('cost_basis')})"
    return "no cost declared"


def _narrowing(nats) -> str:
    """A trench table's cell for how far a trench's samples narrow the competing
    interpretations, with its expected information gain."""

    value = _number({"nats": nats}, "nats")
    if not math.isfinite(value):
        return "-"
    return f"{narrowed(value) if round(value, 3) > 0 else 'nothing'} ({value:.3f} nats)"


def dig_words(t: dict) -> str:
    """How a trench is dug, what it digs and samples, what it costs and what it would settle."""

    row = t["row"]
    if not isinstance(row.get("slope_handling"), str):
        return ""
    return (
        f"dug as {row['slope_handling']}; {_number(row, 'volume_m3'):,.0f} m3 to dig "
        f"({_number(row, 'trench_volume_m3'):,.0f} trench, {_number(row, 'pit_volume_m3'):,.0f} "
        f"pits); {int(_number(row, 'samples'))} channel samples "
        f"({int(_number(row, 'trench_samples'))} along the trench, "
        f"{int(_number(row, 'pit_samples'))} from pits); {cost_words(row)}; its samples are "
        + information_words(
            row.get("information_gain_nats"), error=row.get("information_gain_se_nats")
        )
    )


def trench_words(t: dict) -> str:
    """A trench in one clause: its length, azimuths and ends, how it is dug, and what it is
    expected to cross."""

    row = t["row"]
    dug = dig_words(t)
    track = _number(row, "track_distance_m")
    if np.isfinite(track):
        dug = "; ".join(part for part in (dug, f"{track:,.0f} m from the nearest track") if part)
    return (
        f"{float(row['length_m']):.0f} m (along the ground {float(row['ground_length_m']):.0f} m) "
        f"at azimuth {t['azimuth_grid']:.0f} grid ({t['azimuth_true']:.1f} true, "
        f"{t['azimuth_magnetic']:.1f} magnetic), {row['orientation']}; from E "
        f"{float(row['start_easting']):.1f} N {float(row['start_northing']):.1f} to E "
        f"{float(row['end_easting']):.1f} N {float(row['end_northing']):.1f}; "
        f"{expected_target(row['expected_target_m'])} (P10/P50/P90 "
        f"{_fmt(row['target_m_p10'], '.0f')}/{_fmt(row['target_m_p50'], '.0f')}/"
        f"{_fmt(row['target_m_p90'], '.0f')} m), {float(row['expected_target_m_per_m']):.2f} m "
        f"per metre dug; crosses target in {float(row['crossing_fraction']):.0%} of the plausible "
        f"models; steepest ground {float(row['slope_max_deg']):.0f} degrees; crosses "
        f"{_crossed(row)}" + (f"; {dug}" if dug else "")
    )


def trench_package_name(S: PackageScene) -> str:
    """The stem of the area's trench package's files, which its drill package names."""

    return f"{S.stem}_Trench_Package"


def trench_package_line(S: PackageScene, wrap) -> list[str]:
    """What the drill package's summary says of the run's trenches: a heading saying once what
    they share (they are in the area's trench package, a deposit-body trench is no target, and
    whether the package was given a hole-value run to value them), then one line per programme
    trench (:func:`trench_line`). ``S`` is the scene as loaded, with its trench designs; nothing
    where the run designed no trench."""

    trenches = [t for t in S.trench_designs if t["programme"]]
    if not trenches:
        return []
    bodies = [t for t in trenches if t["kind"] == "deposit body"]
    shared = [f"in the area's trench package, {trench_package_name(S)}"]
    if bodies:
        shared.append(
            "NOT TARGETS" if len(bodies) == len(trenches) else "deposit-body trenches NOT TARGETS"
        )
        if getattr(S, "trench_values", None) is None:
            shared.append("not valued: the package was given no hole-value run")
    out = ["", *wrap(f"TRENCHES ({'; '.join(shared)})", "")]
    for t in trenches:
        out += wrap(trench_line(S, t))
    footnote = unsited_note(trenches)
    return out + (wrap(footnote) if footnote else [])


def trench_line(S: PackageScene, t: dict) -> str:
    """A programme trench in the summary's one line: its id and the ground it tests. A
    deposit-body trench names its body by its leading deposit model, the metres of the body it
    exposes, the hole that also drills the body if any, and, where the package was given the
    hole-value run that valued it, its value of information and class; the body's evidence is
    the trench package's."""

    row = t["row"]
    if t["kind"] != "deposit body":
        return f"{t['shown']}: {GROUND_WORDS.get(t['kind'], t['kind'])} {t['region_id']}."
    hole = row.get("body_hole")
    words = [
        f"{t['shown']}: body {row.get('body_id')} ({row.get('body_model_label')}), "
        f"{_fmt(row.get('body_m'), '.0f')} m of it exposed",
        f"also drilled by {hole}" if isinstance(hole, str) and hole else "no hole drills it",
    ]
    values = getattr(S, "trench_values", None)
    if _number(row, "ground_trench") > 1:
        words.append(CONTINUITY_WORDS)
    elif values is not None:
        valued = values[values["trench_id"].astype(str) == str(row.get("trench_id"))]
        if valued.empty:
            words.append("not valued")
        else:
            words.append("value of information " + trench_value_words(S, valued.iloc[0]))
    return "; ".join(words) + "."


def evidence_lines(S: PackageScene, wrap) -> list[str]:
    """The summary of a package of no hole: the evidence each page shows. ``wrap`` is the
    summary's own line wrapping."""

    out = ["", "IP LINES"]
    for L in S.ip_lines:
        out += wrap(
            f"{L.line_id}: 2.5-D model {L.path.name}; electrodes from station {L.electrode_from:.0f} to "
            f"{L.electrode_to:.0f} m; weakly chargeable at {L.weak:.1f} mV/V, chargeable at {L.chargeable:.1f} mV/V; depth "
            "of investigation where the IP index (chargeability) and the DC index (resistivity) "
            f"are at or below its run's level, {L.doi_threshold:g}."
        )
    out += ["", "MAGNETICS"]
    out += wrap(
        f"3-D susceptibility model {', '.join(S.mag_names)}; depth of investigation where the sensitivity index is at or "
        f"below {S.mag_doi_level:g}."
    )
    out += ["", f"DRILLED HOLES IN THE ANALYSIS EXTENT ({len(S.holes)})"]
    for h in sorted(S.holes, key=lambda h: h["e"]):
        out += wrap(f"{h['hole_id']}: E {h['e']:.0f} N {h['n']:.0f}, {h['length']:.1f} m.")
    if S.trenches:
        out += ["", f"TRENCHES ({len(S.trenches)})"]
        for T in S.trenches:
            zones = f"; logged zones: {T['zone_text']}." if T["zone_text"] else "."
            out += wrap(f"{T['id']}: {T['length']:.0f} m at azimuth {T['azimuth']:.0f} grid{zones}")
    out += ["", "PAGES"]
    out += wrap(
        "Plan on terrain hillshade with the ground that came near a target; "
        "a long section along every IP line, on a page of chargeability, one of "
        "resistivity and one of magnetic susceptibility, each with the drilled holes and their composites; logs of "
        "the drilled holes in the analysis extent with their composites."
    )
    return out


def why_lines(S: PackageScene, heading: str, wrap) -> list[str]:
    """The summary's section saying why the run designed no hole, or no target hole, under
    ``heading``: the run's statement, then each of its reasons in plain words (how far the most
    persistent cell came short of the bar, what became of each target volume, each undecided
    volume). Whether a target could be reached at all is the summary's own section before it,
    so it is not said again here. ``wrap`` is the summary's line wrapping."""

    record = S.no_hole
    attained = (record.get("attainability") or {}).get("statement")
    out = ["", heading, *wrap(record["statement"])]
    for reason in record["reasons"]:
        if reason != attained:
            out += wrap(reason)
    return out


#: What the trench table page says above its rows.
TRENCH_TABLE_NOTE = (
    "Every trench the drill calculation designed, its programme first, ranked by what its "
    "channel samples would settle; each crosses the near-surface footprint of the ground it "
    "tests (a target volume, near-miss ground, a glowing deposit-hypothesis body or a shared "
    "surface anomaly) and runs into background at both ends where the ground allows. A ground "
    "with a strike may have several, laid parallel along it at the spacing of the stage of work "
    "and named after its first (-2, -3, ... along the strike); each further one is ranked by what "
    "it adds to those chosen before it on its ground. Expected "
    "target metres are over the calculation's plausible models, with their P10/P50/P90. Volumes "
    "are dug to the trench's reach with sloped walls; a cost is given where the specification "
    "declares prices. The Methods sheet says how each number is read. Ends with WGS 84 longitude "
    "and latitude in tables/{stem}_Trench_Ends.csv; every column in "
    "tables/{stem}_Trench_Table.csv."
)


def trench_table(S: PackageScene, stem: str) -> tuple[str, list, list[dict], str]:
    """The trench table page's title, columns, rows and note: every trench design, the programme
    first."""

    rows = []
    programme = sum(1 for t in S.trench_designs if t["programme"])
    for t in S.trench_designs:
        row = t["row"]
        strike = _number(row, "strike_deg")
        cost = _number(row, "cost_usd")
        rows.append(
            {
                "trench": t["shown"] + ("" if t["programme"] else " (option)"),
                "region": f"{t['region_id']} ({KIND_WORDS.get(t['kind'], t['kind'])}"
                + (f" {row.get('body_id')}" if t["kind"] == "deposit body" else "")
                + f"); crosses {_crossed(row)}",
                "azimuth": f"{t['azimuth_grid']:.0f} grid / {t['azimuth_true']:.1f} true / "
                f"{t['azimuth_magnetic']:.1f} mag; {row['orientation']}"
                + (f"; strike {strike:.0f} ({row.get('strike_source')})" if math.isfinite(strike) else ""),
                "ends": f"E {float(row['start_easting']):.1f} N {float(row['start_northing']):.1f} "
                f"to E {float(row['end_easting']):.1f} N {float(row['end_northing']):.1f}",
                "length": f"{float(row['length_m']):.0f} ({float(row['ground_length_m']):.0f} along ground)",
                "dug": f"{row.get('slope_handling') if isinstance(row.get('slope_handling'), str) else 'trench'}; "
                f"steepest {float(row['slope_max_deg']):.0f} deg",
                "volume": f"{_fmt(row.get('volume_m3'), ',.0f')}; {_fmt(row.get('samples'), '.0f')}",
                "cost": f"{cost:,.0f}" if math.isfinite(cost) else "not costed",
                "information": (f"{t['rank']} of {programme}; " if t["programme"] else "")
                + (
                    "adds " + _narrowing(row.get("added_information_nats"))
                    if _number(row, "ground_trench") > 1
                    else _narrowing(row.get("information_gain_nats"))
                ),
                "target": f"{float(row['expected_target_m']):.1f}; "
                f"{_fmt(row['target_m_p10'], '.0f')}/{_fmt(row['target_m_p50'], '.0f')}/"
                f"{_fmt(row['target_m_p90'], '.0f')}",
                "crossing": f"{float(row['crossing_fraction']):.2f}",
            }
        )  # fmt: skip
    # The settling column is wide enough for "interpretations" whole and for its cell's share
    # and nats on two lines ("1 of 9; about 95%", "(2.991 nats)").
    columns = [
        ("Trench", 0.07, "trench"),
        ("Ground tested; grounds crossed", 0.11, "region"),
        ("Azimuth; orientation; strike", 0.13, "azimuth"),
        (f"Ends (EPSG:{S.epsg})", 0.13, "ends"),
        ("Length (m)", 0.06, "length"),
        ("How dug", 0.13, "dug"),
        ("Volume (m3); samples", 0.07, "volume"),
        ("Cost (USD)", 0.06, "cost"),
        ("Settles: rank; narrows the interpretations by", 0.09, "information"),
        ("Expected target m; P10/P50/P90", 0.09, "target"),
        ("Share crossing target", 0.06, "crossing"),
    ]
    title = f"{S.title}: trench table (run {S.run_id}{', ' + S.variant_label if S.variant else ''})"
    note = TRENCH_TABLE_NOTE.format(stem=stem)
    footnote = unsited_note(S.trench_designs)
    return title, columns, rows, f"{note} {footnote}" if footnote else note


def trench_tables(S: PackageScene) -> dict[str, tuple[pd.DataFrame, str]]:
    """The trench table and the trench ends for the field, as the trench pages name them."""

    if not S.trench_designs:
        return {}
    table = pd.DataFrame(
        [
            {
                "trench": t["name"], "programme": t["programme"],
                **{k: t["row"].get(k) for k in t["row"] if k not in ("trench_id",)},
                "azimuth_true_deg": round(t["azimuth_true"], 2),
                "azimuth_magnetic_deg": round(t["azimuth_magnetic"], 2),
            }
            for t in S.trench_designs
        ]
    )  # fmt: skip
    ends = pd.DataFrame(
        [
            {
                "trench": t["name"], "programme": t["programme"], "region_id": t["region_id"],
                "end": end["end"], "easting": round(end["e"], 2), "northing": round(end["n"], 2),
                "rl_m": round(end["z"], 2), "longitude": round(float(end["lon"]), 7),
                "latitude": round(float(end["lat"]), 7),
                "azimuth_grid_deg": round(t["azimuth_grid"], 2),
                "azimuth_true_deg": round(t["azimuth_true"], 2),
                "azimuth_magnetic_deg": round(t["azimuth_magnetic"], 2),
                "length_m": round(float(t["row"]["length_m"]), 1),
            }
            for t in S.trench_designs
            for end in t["ends"]
        ]
    )  # fmt: skip
    found = {
        f"{S.stem}_Trench_Table": (table, "utf-8"),
        f"{S.stem}_Trench_Ends": (ends, "utf-8"),
    }
    bodies = trench_bodies(S)
    if len(bodies):
        found[f"{S.stem}_Trench_Deposit_Bodies"] = (bodies, "utf-8-sig")
    return found
