"""The trenches a drill calculation designed, drawn for its trench package, and what its drill
package says where the run designed no hole.

The run's trench designs (``core.drilling.package_trenches``) are drawn on the plan, every
programme trench in the shared standard's one proposed-trench colour
(``color_ramps.PROPOSED_TRENCH_COLOUR``) and labelled with its id, and its other options dashed
in it;
listed in a trench table and a table of trench ends for the field; and given a profile each
along the programme trench, through the run's cells and the terrain at true scale. The trench
package (``products.trench_package``) draws them, and the drill package names it in one line.
The drill package's plan outlines the undecided volumes and, in a package of no hole, shades the
ground that came near a target (the columns whose persistence reaches the package's
``near_miss_persistence``), so a reader sees how close the area came; such a package also gets a
page saying why no hole was designed, from ``core.drilling.no_hole``, and a summary of the
evidence its pages draw.
"""

from __future__ import annotations

import math
import textwrap
from typing import Any

import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.collections import PatchCollection
from matplotlib.colors import Normalize

from mining_pipeline.core.drilling.package_scene import PackageScene, region_footprint
from mining_pipeline.core.drilling.package_trenches import trench_profile
from mining_pipeline.products import color_ramps, sheet_package
from mining_pipeline.products.drill_package_bodies import trench_bodies
from mining_pipeline.products.drill_package_sections import A4L, REGION_COLOUR, PackageDrawing

__all__ = [
    "draw_near_miss",
    "evidence_lines",
    "draw_trenches",
    "near_miss_classes",
    "near_miss_key",
    "no_hole_lines",
    "plan_handles",
    "profile_figure",
    "trench_colour",
    "trench_handles",
    "trench_package_line",
    "trench_package_name",
    "trench_table",
    "trench_tables",
    "trench_words",
]

#: How the undecided volumes are outlined on the plan.
UNDECIDED_COLOUR, UNDECIDED_WIDTH, UNDECIDED_DASH = REGION_COLOUR, 1.1, ":"
#: The near-miss shading: each column in the class of the largest persistence down it, in steps
#: of a tenth, on the persistence palette of the shared standard.
NEAR_MISS_STEP = 0.1
NEAR_MISS_ALPHA = 0.55
#: An option whose region has no programme trench of its own.
OTHER_OPTION_COLOUR = "dimgray"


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


def near_miss_key(ax, D: PackageDrawing) -> None:
    """The near-miss classes' key, a short colour bar in the corner of the plan's overview, the
    persistence bar marked on it."""

    from matplotlib.cm import ScalarMappable
    from matplotlib.colors import BoundaryNorm, ListedColormap

    S = D.scene
    classes = near_miss_classes(S)
    if not classes:
        return
    edges = [classes[0][0], *(high for _, high in classes)]
    cmap = _persistence_colours()
    colours = ListedColormap([cmap((low + high) / 2) for low, high in classes])
    key = ax.inset_axes((0.56, 0.035, 0.4, 0.03))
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
                    (middle.x, middle.y, t["name"],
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


#: What the kinds of ground a trench tests are called in the package.
KIND_WORDS = {
    "target": "target volume",
    "near miss": "near miss, NOT A TARGET",
    "deposit body": "deposit-hypothesis body, NOT A TARGET",
    "shared anomaly": "shared surface anomaly, NOT A TARGET",
}


def body_words(S: PackageScene, t: dict) -> str:
    """A deposit-body trench's body, whether a hole tests it too, and its value and class where
    the package was given the hole-value run that valued it; nothing for another kind."""

    if t["kind"] != "deposit body":
        return ""
    row = t["row"]
    hole = row.get("body_hole")
    beside = f"also drilled by {hole}" if isinstance(hole, str) and hole else "no hole tests it"
    text = (
        f"deposit-hypothesis body {row.get('body_id')} ({row.get('body_model_label')}, Bayes "
        f"factor {_fmt(row.get('body_bayes_factor'), '.3g')} against barren ground, "
        f"{row.get('body_band')} evidence; {_fmt(row.get('body_area_rank'), '.0f')} of "
        f"{_fmt(row.get('body_area_ranked'), '.0f')} in its area), NOT A TARGET; it exposes "
        f"{_fmt(row.get('body_m'), '.0f')} m across the body; {beside}"
    )
    values = getattr(S, "trench_values", None)
    valued = (
        values[values["trench_id"].astype(str) == str(row.get("trench_id"))]
        if values is not None
        else None
    )
    if valued is None or valued.empty:
        return text + "; not valued: the package was given no hole-value run that valued it"
    found = valued.iloc[0]
    cost = _number(found, "trench_cost_usd")
    return text + (
        f"; its channel samples' information about the body is worth USD "
        f"{_number(found, 'value_of_information_usd'):,.0f}"
        + (f" against a cost of USD {cost:,.0f}" if math.isfinite(cost) else "")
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
                    label=f"{t['name']} (programme trench"
                    + ("" if t["kind"] == "target" else f"; {KIND_WORDS.get(t['kind'], t['kind'])}")
                    + "): "
                    f"{float(row['length_m']):.0f} m at az {t['azimuth_grid']:.0f}, expected "
                    f"{float(row['expected_target_m']):.0f} m of target",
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
        f"expected to tell {_fmt(row.get('information_gain_nats'), '.3f')} nats "
        f"(standard error {_fmt(row.get('information_gain_se_nats'), '.3f')}) about the "
        "competing interpretations"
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
        f"{float(row['end_easting']):.1f} N {float(row['end_northing']):.1f}; expected "
        f"{float(row['expected_target_m']):.1f} m of target (P10/P50/P90 "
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
    """The drill package's one line on the run's trenches: they are in the area's trench
    package. ``S`` is the scene as loaded, with its trench designs; nothing where the run
    designed no trench."""

    names = [t["name"] for t in S.trench_designs if t["programme"]]
    if not names:
        return []
    one = len(names) == 1
    listed = names[0] if one else f"{', '.join(names[:-1])} and {names[-1]}"
    bodies = [
        f"{t['name']} across {body_words(S, t)}"
        for t in S.trench_designs
        if t["programme"] and t["kind"] == "deposit body"
    ]
    return [""] + wrap(
        f"TRENCHES: the run's proposed {'trench' if one else 'trenches'} {listed} "
        f"{'is' if one else 'are'} in the area's trench package, {trench_package_name(S)}."
        + (f" Deposit-body trenches: {'; '.join(bodies)}." if bodies else ""),
        "",
    )


def evidence_lines(S: PackageScene, wrap) -> list[str]:
    """The summary of a package of no hole: the evidence each page shows. ``wrap`` is the
    summary's own line wrapping."""

    out = ["", "IP LINES"]
    verb = "are" if "indices" in S.ip_doi_label else "is"
    for L in S.ip_lines:
        out += wrap(
            f"{L.line_id}: 2.5-D model {L.path.name}; electrodes from station {L.electrode_from:.0f} to "
            f"{L.electrode_to:.0f} m; weakly chargeable at {L.weak:.1f} mV/V, chargeable at {L.chargeable:.1f} mV/V; depth "
            f"of investigation where {S.ip_doi_label} {verb} at or below {S.ip_doi_level:g}."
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
        "Why no hole was designed; plan on terrain hillshade with the ground that came near a target; "
        "a long section along every IP line, on a page of chargeability, one of "
        "resistivity and one of magnetic susceptibility, each with the drilled holes and their composites; logs of "
        "the drilled holes in the analysis extent with their composites."
    )
    return out


def no_hole_lines(S: PackageScene) -> list[str]:
    """The page saying why the run designed no hole, in plain words, and what the plan shows of
    how near the area came."""

    record = S.no_hole
    wrap = _wrapper(100)
    out = [*wrap(record["statement"], ""), ""]
    for reason in record["reasons"]:
        out += wrap(f"- {reason}", "")
    out += [""]
    out += wrap(
        "On the plan, every column whose persistence reaches "
        f"{S.near_miss['floor']:g} somewhere down it is shaded by the largest it reaches, in steps "
        f"of {NEAR_MISS_STEP:g}, so the ground that came closest to the bar of {_bar(S):g} shows; "
        "undecided volumes are outlined dotted.",
        "",
    )
    return out


def _wrapper(width: int):
    def wrap(text: str, indent: str = "  ") -> list[str]:
        return textwrap.wrap(text, width, initial_indent=indent, subsequent_indent=indent + "  ")

    return wrap


#: What the trench table page says above its rows.
TRENCH_TABLE_NOTE = (
    "Every trench the drill calculation designed, its programme first, ranked by the information "
    "its channel samples would give; each crosses the near-surface footprint of the ground it "
    "tests (a target volume, a near miss, a glowing deposit-hypothesis body or a shared surface "
    "anomaly; all but the first are NOT TARGETS) and runs into background at both ends where the "
    "ground allows. Expected target "
    "metres are over the calculation's plausible models, with their P10/P50/P90. Volumes are "
    "dug to the trench's reach with sloped walls (an upper bound); a cost is given only where "
    "the specification declares prices. Ends with WGS 84 longitude and latitude in "
    "tables/{stem}_Trench_Ends.csv; every column in tables/{stem}_Trench_Table.csv."
)


def trench_table(S: PackageScene, stem: str) -> tuple[str, list, list[dict], str]:
    """The trench table page's title, columns, rows and note: every trench design, the programme
    first."""

    rows = []
    for t in S.trench_designs:
        row = t["row"]
        strike = _number(row, "strike_deg")
        cost = _number(row, "cost_usd")
        rows.append(
            {
                "trench": t["name"] + ("" if t["programme"] else " (option)"),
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
                "cost": f"{cost:,.0f}" if math.isfinite(cost) else "none declared",
                "information": _fmt(row.get("information_gain_nats"), ".3f"),
                "target": f"{float(row['expected_target_m']):.1f}; "
                f"{_fmt(row['target_m_p10'], '.0f')}/{_fmt(row['target_m_p50'], '.0f')}/"
                f"{_fmt(row['target_m_p90'], '.0f')}",
                "crossing": f"{float(row['crossing_fraction']):.2f}",
            }
        )  # fmt: skip
    columns = [
        ("Trench", 0.07, "trench"),
        ("Ground tested; grounds crossed", 0.11, "region"),
        ("Azimuth; orientation; strike", 0.15, "azimuth"),
        (f"Ends (EPSG:{S.epsg})", 0.14, "ends"),
        ("Length (m)", 0.06, "length"),
        ("How dug", 0.13, "dug"),
        ("Volume (m3); samples", 0.07, "volume"),
        ("Cost (USD)", 0.06, "cost"),
        ("Information (nats)", 0.06, "information"),
        ("Expected target m; P10/P50/P90", 0.09, "target"),
        ("Share crossing target", 0.06, "crossing"),
    ]
    title = f"{S.title}: trench table (run {S.run_id}{', ' + S.variant_label if S.variant else ''})"
    return title, columns, rows, TRENCH_TABLE_NOTE.format(stem=stem)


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


#: Where a trench profile's panel stands on its A4 landscape page, and its colour bar.
PROFILE_PANEL = (0.07, 0.38, 0.8, 0.5)
PROFILE_BAR = (0.9, 0.38, 0.012, 0.5)
#: The deepest a trench's profile is drawn below its lowest ground.
PROFILE_DEPTH_M = 150.0


def profile_figure(D: PackageDrawing, t: dict):
    """A programme trench's profile: the run's persistence in the cells it crosses, each pixel
    its containing cell's value with each column's uppermost ground cell drawn up to the ground,
    the target volumes outlined, the terrain and the trench to its reach, at true scale."""

    S = D.scene
    row = t["row"]
    colour = trench_colour(S, t)
    profile = trench_profile(S, t)
    s, ground, length = profile["s"], profile["ground"], profile["length"]
    reach = float(row["reach_m"])
    # Down to the target volumes the trench crosses, at least two and a half cells below the
    # ground and at most PROFILE_DEPTH_M.
    low = float(np.nanmin(ground))
    bottom = max(
        low - PROFILE_DEPTH_M,
        min(low - 2.5 * S.grid.cell, float(np.nan_to_num(profile["region_bottom"], nan=np.inf))),
    )
    top = float(np.nanmax(ground)) + 10.0
    bounds = sheet_package.to_panel(
        (-0.05 * length, 1.05 * length, bottom, top), PROFILE_PANEL, A4L
    )
    fig = plt.figure(figsize=A4L)
    ax = fig.add_axes(PROFILE_PANEL)
    z = np.arange(math.floor(bounds[2]), math.ceil(bounds[3]), 1.0) + 0.5
    extent = (s[0] - 0.5, s[-1] + 0.5, z[0] - 0.5, z[-1] + 0.5)
    norm = Normalize(0.0, 1.0)
    image = ax.imshow(
        profile["persistence"](z), extent=extent, origin="lower", cmap=_persistence_colours(),
        norm=norm, interpolation="nearest", zorder=1,
    )  # fmt: skip
    inside = (profile["region"](z) > 0).astype(float)
    if inside.any():
        ax.contour(s, z, inside, levels=[0.5], colors=REGION_COLOUR, linewidths=1.2, zorder=3)
    ax.plot(s, ground, color="black", lw=0.9, zorder=4)
    stepped = {(float(a), float(b)) for a, b, kind in t["pieces"] or [] if kind == "stepped trench"}
    for a, b in _dug(t):
        on = (s >= a - 1e-9) & (s <= b + 1e-9)
        ax.fill_between(
            s[on], ground[on] - reach, ground[on], facecolor=colour, edgecolor="black", alpha=0.9,
            lw=0, zorder=5, hatch="////" if (a, b) in stepped else None,
        )  # fmt: skip
        ax.plot(s[on], ground[on], color=colour, lw=2.4, zorder=6)
    pit_depth = float((S.trench_record.get("settings") or {}).get("pit_depth_m", 1.5))
    pit_width = float((S.trench_record.get("settings") or {}).get("pit_width_m", 1.0))
    for at in t["pits"] or []:
        k = int(np.argmin(np.abs(s - float(at))))
        ax.add_patch(
            plt.Rectangle((float(at) - pit_width / 2, ground[k] - pit_depth), pit_width,
                          pit_depth, fc=colour, ec="black", lw=0.6, zorder=6)
        )  # fmt: skip
    for at, words in ((0.0, "start"), (length, "end")):
        k = int(np.argmin(np.abs(s - at)))
        ax.annotate(
            words, (at, ground[k]), xytext=(0, 12), textcoords="offset points", ha="center",
            fontsize=7, arrowprops={"arrowstyle": "-", "lw": 0.6}, zorder=7,
        )  # fmt: skip
    ax.set_xlim(bounds[0], bounds[1])
    ax.set_ylim(bounds[2], bounds[3])
    ax.set_aspect("equal")
    ax.set_xlabel(
        f"Chainage from the start (m), along azimuth {t['azimuth_grid']:.0f} grid", fontsize=7
    )
    ax.set_ylabel(f"Elevation (m, {S.vertical_datum})", fontsize=7)
    ax.tick_params(labelsize=6)
    ax.set_title(
        f"{t['name']}: persistence along the trench (true scale; {S.grid.cell:.0f} m cells)",
        fontsize=8, loc="left",
    )  # fmt: skip
    bar = fig.add_axes(PROFILE_BAR)
    colorbar = fig.colorbar(image, cax=bar)
    colorbar.ax.axhline(_bar(S), color="black", lw=1.0)
    colorbar.set_label(
        "persistence: share of the plausible models\nin which the cell is target "
        f"(bar {_bar(S):g})",
        fontsize=6.5,
    )
    colorbar.ax.tick_params(labelsize=6)
    notes = [
        f"{t['name']} across {t['region_id']}: {trench_words(t)}.",
        f"Drawn: each pixel is the persistence of the run's grid cell that contains it, read along "
        f"the trench every metre; each column's uppermost ground cell is drawn up to the ground, "
        f"because a trench reads it as the ground from the surface down, the model holding "
        f"nothing above it. Magenta: the target volumes' cells. The trench is drawn in its colour "
        f"from the ground to its reach of {reach:g} m where it is dug (hatched where stepped), "
        "and its pits as squares to their depth where the ground is too steep for a trench; it "
        f"runs up to {float(row['background_margin_m']):g} m past the footprint into background "
        "at each end where the ground allows. Terrain: the package's ground.",
    ]
    if isinstance(row.get("purpose"), str):
        notes.insert(1, f"Why and what it would settle: {row['purpose']}")
    fig.text(
        PROFILE_PANEL[0], 0.04,
        "\n".join(line for note in notes for line in textwrap.wrap(note, 175)),
        fontsize=6.6, va="bottom",
    )  # fmt: skip
    fig.suptitle(
        f"{S.title}: trench {t['name']} profile{S.at}", fontsize=11, fontweight="bold", x=0.04,
        ha="left", y=0.975,
    )  # fmt: skip
    return fig
