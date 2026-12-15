"""The drillhole package's pages of core pXRF against the deposit models: a summary of every
hole and a page per hole, drawn from a deposit check read for the package
(``drill_model_agreement.DepositModels``).

A hole's page draws each element the check read in the hole reading by reading on the stretch the
strip logs draw composites on, with the check's fence and the readings above it, beside the
suites the check read, the model the hole's evidence favours, the verdict against the licence's
priors, the hypotheses its area or body held before drilling and whether the hole agrees with
them. Nothing here scores a model; the words come from ``drill_model_agreement``.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.values import finite_float
from mining_pipeline.products import color_ramps, drill_model_agreement, map_sheets, sheet_tables
from mining_pipeline.products.deposit_hypotheses import factor_text
from mining_pipeline.products.drill_database_layers import (
    element_ranges,
    hole_rows,
    lithology_column,
    lithology_names,
    rock_class_column,
)
from mining_pipeline.products.model_names import short_label

if TYPE_CHECKING:
    from mining_pipeline.products.drill_database_package import _Context

__all__ = ["facts", "fence_ranges", "hole_sheet", "summary_sheet"]


def fence_ranges(
    models: drill_model_agreement.DepositModels | None,
) -> dict[str, tuple[float, float]]:
    """Each element's stretch over every reading the deposit check judged, as the strip logs
    stretch the composites, widened where needed so the check's fence lies inside it."""

    if models is None:
        return {}
    ranges = {}
    for element, (low, high) in element_ranges(models.readings, models.elements).items():
        fence = models.fence(element)
        if math.isfinite(fence) and fence > 0:
            low, high = min(low, fence / 1.25), max(high, fence * 1.25)
        ranges[element] = (low, high)
    return ranges


def _models_line(models: drill_model_agreement.DepositModels) -> str:
    runs = f"Deposit check {models.check_run}"
    if models.hypotheses_run:
        runs += f", deposit hypotheses {models.hypotheses_run}"
    return runs + (f" | {models.population}" if models.population else "")


def _priors_line(models: drill_model_agreement.DepositModels) -> str:
    """The licence's priors in words, every deposit model named once where they share one."""

    barren = models.priors.get(models.barren, math.nan)
    others = {key: value for key, value in models.priors.items() if key != models.barren}
    if others and len(set(others.values())) == 1:
        return (
            f"barren ground {barren:.2f} and every deposit model {next(iter(others.values())):.2f}"
        )
    ranked = sorted(others.items(), key=lambda item: -item[1])[:3]
    return f"barren ground {barren:.2f}; " + ", ".join(
        f"{short_label(k, models.labels.get(k, k))} {v:.2f}" for k, v in ranked
    )


def summary_sheet(c: _Context, models: drill_model_agreement.DepositModels):
    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, c.spec.project, "Core pXRF against the deposit models: every hole")
    figure.text(0.04, 0.875, _models_line(models), fontsize=7.5, va="top", color="#333333")
    rows: list[tuple[str, ...]] = [
        (
            "Hole",
            "Before drilling",
            "Suites above the fences (core pXRF)",
            "The hole favours (SR)",
            "Licence priors",
            "The area leads with (SR); barren",
            "Agreement",
        )
    ]
    counts: dict[str, int] = {}
    for hole in c.collars:
        item = models.holes.get(hole)
        if item is None:
            continue
        suites = ", ".join(
            f"{short_label(suite.model, suite.label)} {suite.level}"
            for suite in item.suites
            if suite.level in ("strong", "moderate", "weak")
        )
        top = next((r for r in item.favoured if r.model == item.hole_top), None)
        favoured = (
            f"{short_label(top.model, top.label)} {factor_text(top.support_ratio)}"
            if top
            else "barren ground"
        )
        if item.own_suite is not None and item.own_suite.level is None:
            favoured += " *"
        hypothesis = item.before_drilling
        if hypothesis is None:
            place, led, agreement = "-", "-", drill_model_agreement.NO_HYPOTHESIS
            counts[agreement] = counts.get(agreement, 0) + 1
        else:
            # A body is named by its run and its own id; the id alone fits the cell, and the
            # hole's page names the run.
            place = (
                hypothesis.name
                if hypothesis.kind == "area"
                else f"body {hypothesis.name.rsplit(' ', 1)[-1]}"
            )
            counts[hypothesis.agreement] = counts.get(hypothesis.agreement, 0) + 1
            leading = hypothesis.leading
            led = (
                f"{short_label(leading.model, leading.label)} {factor_text(leading.support_ratio)}; "
                f"{hypothesis.barren_weight:.2f}"
                if leading
                else "-"
            )
            agreement = f"{hypothesis.agreement}, {hypothesis.movement}"
        rows.append(
            (
                hole,
                place,
                suites or "none",
                favoured,
                str(item.verdict.get("type_verdict", "")),
                led,
                agreement,
            )
        )
    widths = (0.06, 0.08, 0.285, 0.155, 0.075, 0.165, 0.125)
    bottom = sheet_tables.table(figure, rows, x=0.04, y=0.84, widths=widths, size=6.1)
    tally = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    notes = [
        f"Of the {len(rows) - 1} holes: "
        + ", ".join(f"{count} {name}" for name, count in tally)
        + ".",
        "The hole favours: the deposit model under which the hole's own evidence (logged rock, "
        "magnetite, sulphides, alteration and the core pXRF suites) is likeliest, with its support "
        "ratio (SR) against barren ground, as the deposit check read it; * where the core pXRF "
        "could not read the model's own suite, so the hole favours it on its other evidence. "
        "Licence priors: the "
        "check's verdict on the model the licence's priors rank first "
        f"({_priors_line(models)}).",
        "Before drilling: the area holding the collar, else the first body the trace crosses, "
        "as the deposit-hypotheses run ranked it, with its leading deposit model's support ratio "
        "and barren ground's weight. Agreement: the same type, a related type (a commodity in "
        "common) or a different one, and whether the hole's evidence makes the area less or "
        "more barren than the area expects. Each hole's page gives the reasons.",
        drill_model_agreement.CAVEAT,
    ]
    map_sheets.wrapped(figure, notes, x=0.04, y=bottom - 0.02, width=215, bottom=0.06, size=6.8)
    return figure


def hole_sheet(c: _Context, models: drill_model_agreement.DepositModels, hole: str):
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch

    item = models.holes[hole]
    collar = c.collars[hole]
    figure = map_sheets.new_sheet()
    map_sheets.titles(
        figure, c.spec.project, f"Drill hole {hole}: core pXRF against the deposit models"
    )
    figure.text(0.04, 0.875, _models_line(models), fontsize=7.5, va="top", color="#333333")
    readings = hole_rows(models.readings, hole)
    geology = hole_rows(c.run.table("Geology_Intervals"), hole)
    classified = hole_rows(c.run.table("pXRF_Rock_Classes"), hole)
    elements = [element for element in item.read if element in c.fence_ranges]
    deepest = readings.depth_m.astype(float).max() if len(readings) else math.nan
    length = max(finite_float(collar["length_m"]), finite_float(deepest), key=_finite_first)
    columns: list[tuple[str, float]] = []
    entries = 4 if elements else 0
    # A logged hole can write dozens of lithologies, more than this page's half has room to name;
    # they take the colours of the hole's strip log, whose legend names them, and the column
    # names every interval long enough to hold its name.
    if len(geology):
        columns.append(("lithology", 1.2))
    elif len(classified):
        columns.append(("rock_class", 0.55))
        entries += len(c.class_colours)
    columns += [(f"element:{element}", 0.62) for element in elements]
    legend: list[Any] = []
    # The notes take the foot of the page, the legend sits above them in rows of three, and the
    # columns end above the legend with room for their value labels.
    legend_top = 0.15 + 0.016 * math.ceil(entries / 3)
    if columns and math.isfinite(length):
        grid = figure.add_gridspec(
            1, len(columns), width_ratios=[w for _, w in columns], left=0.06, right=0.5,
            top=0.76, bottom=legend_top + 0.055, wspace=0.12,
        )  # fmt: skip
        first = None
        for index, (kind, _) in enumerate(columns):
            axes = figure.add_subplot(grid[0, index], sharey=first)
            first = first or axes
            axes.set_ylim(length, 0.0)
            axes.tick_params(labelsize=6, labelleft=index == 0)
            axes.grid(axis="y", alpha=0.3, lw=0.4)
            if kind == "lithology":
                lithology_column(axes, geology, lithology_names(geology), length)
                axes.set_title("Logged lithology\n(as on its strip log)", fontsize=6.5)
            elif kind == "rock_class":
                rock_class_column(axes, classified, c.class_colours)
                legend += [Patch(fc=colour, label=name) for name, colour in c.class_colours.items()]
            else:
                _fence_column(c, models, axes, readings, kind.split(":", 1)[1], item)
        if first is not None:
            first.set_ylabel("down-hole depth (m)", fontsize=7)
            sine = math.sin(math.radians(float(collar["dip_deg"]))) or 1.0
            right = figure.axes[-1].secondary_yaxis(
                "right", functions=(lambda d: d * sine, lambda v: v / sine)
            )
            right.set_ylabel("depth below the collar (m)", fontsize=7)
            right.tick_params(labelsize=6)
    else:
        figure.text(0.06, 0.74, "The deposit check read no element of this hole's core pXRF.",
                    fontsize=8, va="top")  # fmt: skip
    if elements:
        ramp = color_ramps.colormap("concentration")(0.75)
        legend += [
            Line2D([], [], color="black", ls="--", lw=0.8, label="the check's fence"),
            Patch(fc=ramp, label="reading above the fence"),
            Patch(fc=ramp, alpha=0.3, label="reading at or below it"),
            Line2D([], [], color=map_sheets.BELOW_DETECTION, marker="|", ls="", ms=5,
                   label="below detection, at its limit"),
        ]  # fmt: skip
    if legend:
        figure.legend(handles=legend, loc="upper left", bbox_to_anchor=(0.06, legend_top),
                      ncol=3, fontsize=6, frameon=False)  # fmt: skip
    map_sheets.wrapped(
        figure, _element_notes(models, item), x=0.06, y=0.14, width=122, bottom=0.04, size=6.2
    )
    _panel(figure, _model_blocks(models, item), x=0.54, y=0.82, width=98, bottom=0.04, size=6.9)
    return figure


def _finite_first(value: float) -> float:
    """Orders depths for ``max`` so that a missing one never wins."""

    return value if math.isfinite(value) else -math.inf


def _fence_column(
    c: _Context,
    models: drill_model_agreement.DepositModels,
    axes,
    readings: pd.DataFrame,
    element: str,
    item: drill_model_agreement.HoleModels,
) -> None:
    """One element's readings down the hole on its stretch: each reading a bar from the left of
    the stretch to its value, strong above the check's fence and faded at or below it, a reading
    below detection a grey tick at its limit, and the fence a dashed line."""

    from matplotlib.colors import LogNorm

    low, high = c.fence_ranges[element]
    norm = LogNorm(vmin=low, vmax=high)
    cmap = color_ramps.colormap("concentration")
    rows = readings[readings.element == element]
    censored = rows.censored.astype(bool).to_numpy()
    values = rows.value_ppm.to_numpy(float)
    depths = rows.depth_m.to_numpy(float)
    shown = ~censored & np.isfinite(values) & (values > 0) & np.isfinite(depths)
    above = rows.anomalous.fillna(False).astype(bool).to_numpy() & shown
    clipped = np.clip(values[shown], low, high)
    colours = cmap(norm(clipped))
    colours[~above[shown], 3] = 0.3
    axes.hlines(depths[shown], low, clipped, colors=colours, lw=0.9)
    ends = np.clip(values[above], low, high)
    axes.plot(ends, depths[above], "o", ms=1.4, mfc="#222222", mec="none", zorder=4)
    limits = rows.detection_limit_ppm.to_numpy(float)
    ticked = censored & np.isfinite(limits) & np.isfinite(depths)
    axes.plot(np.clip(limits[ticked], low, high), depths[ticked], ls="", marker="|", ms=2.5,
              mew=0.5, color=map_sheets.BELOW_DETECTION, zorder=3)  # fmt: skip
    fence = models.fence(element)
    if math.isfinite(fence):
        axes.axvline(fence, color="black", ls="--", lw=0.8, zorder=5)
    axes.set_xscale("log")
    axes.set_xlim(low, high)
    axes.tick_params(axis="x", labelsize=5, labelrotation=90)
    map_sheets.plain_log_ticks(axes.xaxis, low, high)
    _total, judged, count = item.counts.get(element, (0, 0, 0))
    anomalous = element in item.anomalous
    axes.set_title(
        f"{element} (ppm)\nfence {map_sheets.format_value(fence)}\n{count} of {judged}\nabove",
        fontsize=6,
        color="#b10026" if anomalous else "#222222",
        fontweight="bold" if anomalous else "normal",
    )


def _element_notes(
    models: drill_model_agreement.DepositModels, item: drill_model_agreement.HoleModels
) -> list[str]:
    """What the tracks leave out: the elements the check could not read in this hole, those it
    leaves out of every suite, and those the pXRF does not report."""

    notes = [
        f"Fences on the {models.reference} scale over every reading of the run; an element is "
        f"anomalous in a hole where at least {models.sample_share:.0%} of its judged readings "
        "there lie above the fence (title in red)."
    ]
    unread, unfenced = [], []
    for element in models.elements:
        total, judged, _ = item.counts.get(element, (0, 0, 0))
        if element in item.read or not total:
            continue
        if math.isfinite(models.fence(element)):
            unread.append(f"{element} {judged} of {total}")
        else:
            unfenced.append(f"{element} ({models.fence_reason(element)})")
    if unread:
        notes.append(
            f"Not read in this hole, fewer than {models.minimum_judged_share:.0%} of its readings "
            "judged (the others lie below a detection limit above the fence): "
            f"{', '.join(unread)} readings judged."
        )
    if unfenced:
        notes.append(f"No fence drawn: {'; '.join(unfenced)}.")
    left = []
    if models.unusable:
        left.append(f"Unusable on this pXRF, so in no suite: {', '.join(sorted(models.unusable))}.")
    if models.unmeasured:
        left.append(f"Not reported by the pXRF: {', '.join(models.unmeasured)}.")
    return [*notes, " ".join(left)] if left else notes


def _model_blocks(
    models: drill_model_agreement.DepositModels, item: drill_model_agreement.HoleModels
) -> list[tuple[str, list[str]]]:
    """The page's right-hand text: what the check read, the model the hole favours, the verdict
    against the licence's priors, the hypotheses before drilling and whether the hole agrees."""

    suites = []
    # The suites the check read come first, so the levels lead and the reasons follow.
    for suite in sorted(item.suites, key=lambda suite: suite.level is None):
        if suite.level is None:
            suites.append(f"{suite.label}: not read ({suite.reason}).")
            continue
        above = " and ".join(suite.above) if suite.above else "no element"
        suites.append(
            f"{suite.label}: {suite.level} ({above} above the fence, of "
            f"{', '.join(suite.read)} read)."
        )
    top = next((r for r in item.favoured if r.model == item.hole_top), None)
    if top is None:
        favoured = ["Barren ground: no deposit model explains the hole's evidence better."]
    else:
        favoured = [
            f"{top.label}: {factor_text(top.support_ratio)} times likelier than under barren "
            f"ground (relative weight {top.weight:.2f} under the licence's priors)."
        ]
        own = item.own_suite
        if own is not None and own.level is None:
            favoured.append(
                "The core pXRF could not read its own suite, so the hole favours it on its other "
                "evidence."
            )
        elif own is not None:
            favoured.append(f"Its own suite reads {own.level} in the core pXRF.")
    after = [r for r in item.favoured if r.model != item.hole_top][:2]
    if after:
        favoured.append(
            "Next: "
            + ", ".join(
                f"{short_label(r.model, r.label)} {factor_text(r.support_ratio)}" for r in after
            )
            + "."
        )
    blocks = [
        ("What the deposit check read of the core pXRF", suites or ["No suite."]),
        ("Other evidence the check read", list(item.others) or ["None."]),
        ("The model the hole's evidence favours", favoured),
        ("Against the licence's priors", [item.verdict_statement]),
    ]
    if not item.hypotheses:
        where = (
            "No area or body of the deposit-hypotheses run holds the hole"
            if models.hypotheses_run
            else "The check read no deposit-hypotheses run"
        )
        blocks += [
            (
                "Before drilling",
                [f"{where}; only the licence's priors weigh the models: {_priors_line(models)}."],
            ),
            (
                "Does the hole agree with its area?",
                ["There is no area hypothesis to compare the hole with."],
            ),
        ]
    else:
        before = []
        for hypothesis in item.hypotheses:
            ranked = ", ".join(
                f"{short_label(r.model, r.label)} {factor_text(r.support_ratio)} ({r.weight:.2f})"
                for r in hypothesis.ranked[:3]
            )
            place = (
                f"{hypothesis.name} (area)"
                if hypothesis.kind == "area"
                else f"Body {hypothesis.name}"
            )
            before.append(
                f"{place}: {ranked}; barren ground {hypothesis.barren_weight:.2f}. Weighted support ratios "
                "against barren ground, relative weights in brackets."
            )
        blocks += [
            ("Before drilling", before),
            (
                "Does the hole agree with its area?",
                [hypothesis.statement for hypothesis in item.hypotheses],
            ),
        ]
    blocks.append(("Core pXRF", [drill_model_agreement.CAVEAT]))
    return blocks


def _panel(figure, blocks, *, x: float, y: float, width: int, bottom: float, size: float) -> None:
    """Headed blocks of wrapped text from ``y`` down, set smaller until they fit above
    ``bottom``, as ``map_sheets.wrapped`` sets notes."""

    import textwrap

    for scale in (1.0, 0.93, 0.86, 0.8, 0.74):
        step = size * scale * 1.45 / (figure.get_figheight() * 72)
        lines: list[tuple[str, bool, float]] = []
        for heading, paragraphs in blocks:
            lines.append((heading, True, step * 1.35))
            for paragraph in paragraphs:
                wrapped = textwrap.wrap(paragraph, round(width / scale)) or [""]
                lines += [
                    (text, False, step * (1.3 if index == len(wrapped) - 1 else 1.0))
                    for index, text in enumerate(wrapped)
                ]
            lines[-1] = (lines[-1][0], lines[-1][1], lines[-1][2] + step * 0.6)
        if y - sum(height for _, _, height in lines) >= bottom:
            break
    for text, heading, height in lines:
        if y - step < bottom:
            break
        figure.text(
            x, y, text, fontsize=size * scale * (1.08 if heading else 1.0), va="top",
            fontweight="bold" if heading else "normal", color="#222222",
        )  # fmt: skip
        y -= height


def facts(
    models: drill_model_agreement.DepositModels, pages: list[dict[str, Any]]
) -> dict[str, Any]:
    """What the facts record of the core pXRF pages: the runs, the pages, and per hole the model
    it favours, the verdict against the licence's priors and how it stands to its area."""

    def plain(value: float) -> float | None:
        value = finite_float(value)
        return value if math.isfinite(value) else None

    holes = {}
    for hole, item in models.holes.items():
        top = next((r for r in item.favoured if r.model == item.hole_top), None)
        hypothesis = item.before_drilling
        holes[hole] = {
            "favoured": item.hole_top,
            "support_ratio": plain(top.support_ratio) if top else 1.0,
            "licence_verdict": item.verdict.get("type_verdict"),
            "before_drilling": None if hypothesis is None else hypothesis.name,
            "before_drilling_kind": None if hypothesis is None else hypothesis.kind,
            "leading": None
            if hypothesis is None or hypothesis.leading is None
            else hypothesis.leading.model,
            "agreement": drill_model_agreement.NO_HYPOTHESIS
            if hypothesis is None
            else hypothesis.agreement,
            "movement": None if hypothesis is None else hypothesis.movement,
            "first_weight_before": None if hypothesis is None else plain(hypothesis.first_before),
            "first_weight_after": None if hypothesis is None else plain(hypothesis.first_after),
        }
    return {
        "check_run": models.check_run,
        "hypotheses_run": models.hypotheses_run,
        "population": models.population,
        "elements": list(models.elements),
        "pages": [page["sheet"] for page in pages if str(page["sheet"]).startswith("Models_")],
        "agreement": holes,
    }
