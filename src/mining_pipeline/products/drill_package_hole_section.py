"""The page of a hole's section in a drill design package: panels a. (chargeability) and b.
(resistivity) side by side with c. (susceptibility) below a., all at one true scale across the
page's whole width (``package_frame.SECTION_AREA``, ``drill_package_sections.SECTION_PANELS``),
and below b. (``SECTION_KEY``) the hole's own text (its collar and path, its predicted target
interval and toe spread, what it should cut) beside the key, the page's scale and which IP
lines it draws. What every hole section draws is said once on the package's notes page ahead
of the sections (:func:`hole_notes`, ``drill_package_long.notes_figure``)."""

from __future__ import annotations

import functools
import operator
import textwrap
from typing import Any

import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
import numpy as np

from mining_pipeline.core.drilling.package_models import num, vertical
from mining_pipeline.core.drilling.package_scene import fmt_q, quantiles
from mining_pipeline.core.drilling.package_tiers import (
    NO_TARGET_ALONG,
    expected_target,
    meets_no_target,
)
from mining_pipeline.products import package_frame as frame
from mining_pipeline.products.drill_package_section_marks import (
    body_key,
    draw_crossings,
    place_section_labels,
)
from mining_pipeline.products.drill_package_sections import (
    A4L,
    REGION_COLOUR,
    SECTION_KEY,
    SECTION_PANELS,
    SECTION_TITLE_LINES,
    TRENCH_COLOUR,
    PackageDrawing,
    PanelDrawn,
    Section,
    _drilled_key,
    annotate_intervals,
    annotate_value,
    design_colour,
    doi_caption,
    draw_panel,
    ip_note,
    no_model_key,
)
from mining_pipeline.products.ip_section_display import (
    CONTOUR_DASHES,
    DOI_LINE,
    scale_denominator,
)


def section_text(d: dict, width: int = 66) -> list[str]:
    """The text block beside a hole's section: its label, collar and path, its predicted target
    interval (one line where no plausible model makes a target along it) and what it should
    cut, wrapped to the block's ``width`` in characters. Its information gain in nats is the
    design page's, where the Methods say what it measures."""

    row = d["row"]
    e, n, z = d["collar"]
    dip = d["dip"]

    def w(text, indent=""):
        return textwrap.wrap(
            text, width, initial_indent=indent, subsequent_indent=" " * len(indent) + "  "
        )

    out = [
        *w(d["label"]),
        f"  collar E {e:.1f} N {n:.1f} RL {z:.1f}",
        f"  azimuth {d['azimuth_grid']:.1f} grid / {d['azimuth_true']:.1f} true /",
        f"          {d['azimuth_magnetic']:.1f} magnetic",
        f"  dip {dip:.0f}, {d['length']:.0f} m ({vertical(d['length'], dip):.0f} m vertical)",
    ]
    if meets_no_target(row):
        # The interval would be all dashes and noughts, so one line says there is none.
        out += ["", *w(f"PREDICTED TARGET INTERVAL: none - {NO_TARGET_ALONG}")]
    else:
        out += [
            *w(
                f"hit fraction {num(row.get('hit_fraction')):.2f}; "
                f"{expected_target(row.get('expected_target_m'), '.0f', 'in the target')}",
                "  ",
            ),
            "",
            "PREDICTED TARGET INTERVAL   p10 / p50 / p90",
            f"  entry along  {fmt_q(d['entry'], '.1f')} m",
            f"  entry vert.  {fmt_q(vertical(d['entry'], dip), '.1f')} m",
            f"  exit along   {fmt_q(d['exit'], '.1f')} m",
            f"  exit vert.   {fmt_q(vertical(d['exit'], dip), '.1f')} m",
            f"  target metres p50/p90 {fmt_q(d['target_m'][1:], '.1f')} m",
        ]
        if np.isfinite(num(row.get("deviated_hit_fraction"))):
            out += [
                f"  with deviation: hit {num(row['deviated_hit_fraction']):.2f}, entry",
                f"    {fmt_q(quantiles(row, 'deviated_entry_m'), '.1f')} m, exit "
                f"{fmt_q(quantiles(row, 'deviated_exit_m'), '.1f')} m",
            ]
            if np.isfinite(num(row.get("deviated_true_width_m_p50"))):
                out.append(
                    f"    true width {fmt_q(quantiles(row, 'deviated_true_width_m'), '.1f')} m"
                )
    spread = toe_spread(row)
    out += [*([f"  {spread}"] if spread else []), "", "WHAT IT SHOULD CUT"]
    for line in d["expect"][:5]:
        out += w(line, "- ")
    if d["nearest"]:
        out += ["", "NEAREST DRILLED HOLES"]
        for item in d["nearest"][:2]:
            h = item["hole"]
            out += w(
                f"{h['hole_id']}, {item['distance']:.0f} m {item['direction']}, {h['length']:.1f} m: {item['best']}",
                "  ",
            )
    return out


def toe_spread(row: dict) -> str:
    """The run's spread of a hole's toe: the 90th percentile of how far in plan the ends of its
    deviated paths lie from their mean end (``planning.deviation_intervals``,
    ``toe_lateral_spread_p90_m``); nothing for a run that forecast no deviated paths. The
    package's own deviation paths only draw the envelope: they are the run's model drawn again
    with other random numbers, so their spread differs from the run's by chance alone, and the
    run's figure is the one quoted, the same on the design page and beside the section."""

    spread = num(row.get("toe_lateral_spread_p90_m"))
    return f"toe spread p90 {spread:.1f} m in plan" if np.isfinite(spread) else ""


def section_key(D: PackageDrawing, d: dict, drawn: PanelDrawn) -> list:
    """The symbols of a hole section: the hole ``d`` and its deviation envelope, then of what
    the page's panels draw (``drawn``, :func:`draw_panel`) alone, so the page names no other
    designed hole, campaign of drilled holes, target volume, chargeable threshold or trench that
    it does not show."""

    S = D.scene
    stroke = [pe.withStroke(linewidth=3.4, foreground="black")]
    thick = " (thick = p50 target entry to exit)" if thick_interval(d) else ""
    handles: list[Any] = [
        plt.Line2D(
            [],
            [],
            color=design_colour(d),
            lw=2.0,
            path_effects=stroke,
            label=f"{d['name']}, this section{thick}",
        ),
        plt.Rectangle((0, 0), 1, 1, fc="0.45", alpha=0.35, label="its deviation envelope (p5-p95)"),
    ]
    handles += [
        plt.Line2D(
            [],
            [],
            color=design_colour(o),
            lw=2.0,
            ls=(0, (4, 2)),
            path_effects=stroke,
            label=f"{o['name']}, projected with its distance off"
            + (" (best hole, drawn on top)" if o["best"] else ""),
        )
        for o in S.designs
        if o["programme"] and o is not d and o["name"] in drawn.designs
    ]
    handles += _drilled_key(S, "with its {composites}", drawn.campaigns)
    if drawn.volumes:
        handles.append(
            plt.Line2D([], [], color=REGION_COLOUR, lw=1.6, label=f"target volume{S.at}")
        )
    handles += body_key(S, drawn)
    handles.append(plt.Line2D([], [], label="depth of investigation", **DOI_LINE))
    if drawn.contour:
        handles.append(
            plt.Line2D(
                [], [], color="black", lw=0.6, ls=CONTOUR_DASHES, label="chargeable threshold (a.)"
            )
        )
    handles += no_model_key(based=drawn.based, hatched=drawn.hatched)
    if drawn.trenches:
        handles.append(
            plt.Line2D([], [], color=TRENCH_COLOUR, lw=3.0, label="trench (logged zones in colour)")
        )
    return handles


def thick_interval(d: dict) -> bool:
    """Whether a hole's section draws its p50 target entry to exit thick: where the run
    predicts both."""

    entry, exit_ = d["entry"][1], d["exit"][1]
    return bool(np.isfinite(entry) and np.isfinite(exit_) and exit_ > entry)


#: DejaVu Sans Mono advances every character 1233/2048 of an em.
MONO_EM = 0.602


def hole_notes(D: PackageDrawing) -> str:
    """What every hole section draws, for the notes page ahead of the sections: the plane, the
    deviation envelope and the marks along the hole, where the IP is drawn and how the panels
    show the depth of investigation. Each page gives its own scale and the IP lines it draws."""

    S = D.scene
    search = S.spec["designs"]["search"]
    depth = doi_caption(D)
    marks = (
        "Thick part = p50 target entry to exit; black bars = p10 and p90 entry and exit; dots "
        "every 50 m. "
        if any(thick_interval(d) for d in S.designs)
        else "Dots every 50 m. "
    )
    bodies = (
        "Each deposit-hypothesis body a hole is aimed at or passes through is outlined where the "
        "section cuts its cells, in its leading deposit model's colour, and named. "
        if getattr(S, "deposit_body_cells", None)
        else ""
    )
    return (
        "Each hole's section is the vertical plane along its azimuth from behind its collar past "
        "its end, its three panels at one true scale with no vertical exaggeration, each as far "
        "along and as deep as the panel reaches at that scale. Grey band = drilling deviation "
        f"envelope (p5-p95 of {int(search.get('deviation_draws', 64))} paths: "
        f"{search.get('sd_azimuth_deg_per_100m', 2.0)} deg/100 m azimuth, "
        f"{search.get('sd_dip_deg_per_100m', 1.0)} deg/100 m dip, "
        f"{search.get('setout_sd_m', 2.0)} m set-out). {marks}"
        + (f"Magenta = target volume{S.at}. " if S.volumes else "")
        + bodies
        + (
            "Where a joint 3-D IP model holds the hole's plane, panels a. and b. draw it "
            "continuously wherever it does, each 2.5-D line crossing it a thin dotted vertical "
            "named with its id; elsewhere they draw "
            if S.joint_models
            else "Panels a. and b. draw "
        )
        + f"each 2.5-D line's model within its electrode spread and {S.lateral:.0f} m of it, "
        "the ground no model reaches hatched between; where the plane passes several models, "
        "each strip is named over the ground, all on one colour stretch over the 2nd to 98th "
        "percentiles of the values the panel draws above the depth of investigation (values "
        "beyond take the end colours), each model's chargeable threshold is listed beside the "
        "key, and the depth of investigation stops at each seam. The values a hole's text "
        "quotes are the drill calculation's readings along the hole, each named with the model "
        "it is read from: a 2.5-D line's within its electrode spread"
        + (", the joint 3-D model's elsewhere" if S.joint_models else "")
        + f". {depth[0].upper()}{depth[1:]}."
    )


def section_figure(D: PackageDrawing, d: dict, sec: Section):
    """A hole's section page in the packages' page frame (``package_frame``): panels a.
    (chargeability) and b. (resistivity) side by side and c. (susceptibility) below a., all at
    one true scale across the page's whole width (``SECTION_PANELS``), and below b. the hole's
    text beside the key, the page's scale and the IP lines its panels draw. Where no IP model
    reaches the section, c. and the text and key take the top of the page."""

    S = D.scene
    fig = plt.figure(figsize=A4L)
    picks = np.asarray(sec.fine_pick)
    ip_names = (
        ", ".join(
            S.ip_lines[k].line_id
            for k in sorted(set(picks[(picks >= 0) & (picks < len(S.ip_lines))].tolist()))
        )
        or "IP"
    )
    titles = {
        "charge": f"a. Chargeability (mV/V), {ip_names} 2.5-D model; DOI: {S.ip_doi_label}",
        "rho": f"b. Resistivity (ohm m, log10), {ip_names} 2.5-D model; DOI: DC index",
        "chi": f"c. Susceptibility (SI, linear), 3-D model ({', '.join(S.mag_names)})",
        "note": "; ".join(ip_note(D, sec)),
    } | sec.ip_words
    frame.heading(
        fig,
        f"{S.title}: {d['label']}{S.at} - vertical section along the hole, no vertical "
        f"exaggeration; azimuth {d['azimuth_grid']:.0f} grid, dip {d['dip']:.0f}, "
        f"{d['length']:.0f} m",
    )
    missing = {"chi": "" if S.mag_paths else f"no magnetic survey covers {S.title}"}
    if not (np.asarray(sec.fine_pick) >= 0).any():
        why = (
            f"no IP model reaches this section ({titles['note']})"
            if titles["note"]
            else "no IP model reaches this section"
            if S.ip_lines or S.joint_models
            else f"no IP survey covers {S.title}"
        )
        missing |= {"charge": why, "rho": why}
        titles["note"] = ""
    words = {
        "charge": "a. Chargeability",
        "rho": "b. Resistivity",
        "chi": "c. Magnetic susceptibility",
    }
    # Where no model reaches the section at all, panel a. still draws the hole on its ground,
    # with no colour bar, so the page shows where the hole runs.
    bare = all(missing.get(kind) for kind in words)
    # A section no IP model reaches draws panel c. in a.'s place at the top of the page, with
    # the hole's text and key beside it, and says once in the page's text why a. and b. are not
    # drawn, so the page does not open on an empty half.
    no_ip = bool(missing.get("charge")) and not bare
    slots = dict(zip(("charge", "rho", "chi"), SECTION_PANELS, strict=True))
    key_slot = SECTION_KEY
    if no_ip:
        slots["chi"] = SECTION_PANELS[0]
        raised = SECTION_PANELS[0][1] - SECTION_PANELS[2][1]
        key_slot = (SECTION_KEY[0], SECTION_KEY[1] + raised, *SECTION_KEY[2:])
    past = []
    crossed = False
    for kind, position in slots.items():
        if missing.get(kind) and not (bare and kind == "charge"):
            # A quantity no model gives here has nothing to draw: its slot says so in a line
            # rather than holding an empty panel whose colour bar would read as data.
            if not no_ip or kind == "chi":
                frame.fit_text(fig, f"{words[kind]}: {missing[kind]}.", position, size=6.4)
            continue
        ax = fig.add_axes(position)
        past.append(
            draw_panel(
                ax, D, sec, kind, window=S.settings.section_window_m, own=d, bar=not bare,
            )
        )  # fmt: skip
        if kind != "chi" and not bare:
            crossed |= draw_crossings(ax, sec)
        # A title may run over its panel's colour bar, never past it.
        across = (position[2] + frame.x_room(frame.BAR_IN)) * A4L[0]
        title = (
            f"a. The hole on its ground: {missing['charge']}, so no chargeability is drawn"
            if bare
            else titles[kind]
        )
        frame.fit_title(ax, title, across, SECTION_TITLE_LINES)
        ax.set_xlabel(
            f"distance along azimuth {d['azimuth_grid']:.0f} from the collar (m)", fontsize=6.0
        )
        if kind == "charge":
            charge = [x for x in d["zone_values"] if x.startswith("chargeability")]
            annotate_value(ax, sec, d, f"target zone {charge[0]}" if charge else "", (0.98, 0.10))
        elif kind == "rho":
            # Panel b. stands level with a. at the same scale and elevations, so a.'s elevation
            # labels serve both.
            ax.tick_params(labelleft=False)
            ax.set_ylabel("")
            annotate_intervals(ax, sec, d)
        else:
            chi = [x for x in d["zone_values"] if x.startswith("susceptibility")]
            annotate_value(ax, sec, d, f"target zone {chi[0]}" if chi else "", (0.98, 0.04))
        place_section_labels(ax, sec)
    key = section_key(D, d, functools.reduce(operator.or_, past, PanelDrawn()))
    if crossed:
        key.append(
            plt.Line2D([], [], color="black", lw=0.6, ls=":", label="2.5-D IP line crossing, named")
        )
    scale = scale_denominator(sec.limits[:2], SECTION_PANELS[0], A4L)
    page = (
        (f"{words['charge']} and {words['rho']}: {missing['charge']}. " if no_ip else "")
        + f"Scale 1:{scale:,.0f} on A4, no vertical exaggeration; EPSG:{S.epsg}, elevations "
        f"{S.vertical_datum}."
        + (f" IP of a. and b.: {titles['note']}." if titles["note"] else "")
        + (
            " The values quoted beside the hole are the drill calculation's readings along it, "
            "each named with its model."
            if not missing.get("charge")
            else ""
        )
        + (f" {sec.threshold_note}" if sec.threshold_note else "")
    )
    # The slot below b. holds the hole's text on its left and the key on its right.
    left, bottom, width, height = key_slot
    half = (width - frame.x_room(0.15)) / 2
    across = half * A4L[0] * 72.0

    def text(size: float) -> str:
        return "\n".join(section_text(d, int(across / (size * MONO_EM * frame.HINTING_MARGIN))))

    frame.stack(
        fig, (left, bottom, half, height), [frame.text_block(text, 5.6, family="DejaVu Sans Mono")]
    )
    frame.stack(
        fig, (left + width - half, bottom, half, height),
        [frame.legend_block(key, 6.0, title="Key", frameon=False), frame.text_block(page, 5.8)],
    )  # fmt: skip
    return fig
