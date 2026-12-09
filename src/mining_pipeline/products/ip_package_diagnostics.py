"""The IP package's diagnostic sheets: how far each line's fit can be trusted, the chargeable
ground the sections found, how two receivers' chargeability compares, and
each line's data fit.

The fit confidence sheet tabulates each line's fit as its run recorded it
(``ip_package_outputs.fit_confidence``). The chargeable ground sheets list each stretch of a
2.5-D section at its run's chargeable threshold (``ip_package_outputs.chargeable_stretches``).
The receivers sheet states the factor between two
chargeability definitions and their closest lines (``core.ip.receiver_comparison``). A line's
data fit sheet draws its readings, observed, predicted and misfit, as the run's own figure draws
them (``ip_fit_panels``), with the fits its run searched along the trade-off and its sensitivity
ensemble. The stretches are exploration information: none is a resource.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

import numpy as np

from mining_pipeline.products import (
    data_marks,
    ip_fit_panels,
    map_sheets,
    sheet_package,
    sheet_tables,
)
from mining_pipeline.products.ip_package_outputs import (
    FIT_SHORT,
    chargeable_below_doi,
    fit_confidence,
    line_title,
    threshold_rule_words,
)

if TYPE_CHECKING:
    from mining_pipeline.products.ip_package import _Context

__all__ = [
    "anomaly_sheets",
    "fit_confidence_sheet",
    "line_fit_sheet",
    "receiver_comparison",
    "receiver_sheet",
]

TABLE_SIZE = 6.3
#: Where a table starts below the sheet's title and how far down it may run, as fractions of
#: the sheet's height.
TABLE_TOP = 0.86
TABLE_ROOM = 0.62
NOTE_SIZE = 6.6


def _share(value) -> str:
    return f"{100 * value:.1f}%" if value is not None and math.isfinite(value) else "-"


def _number(value, digits: int = 2) -> str:
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return "-"
    return f"{value:.{digits}f}"


# ---- fit confidence ------------------------------------------------------------------------------
def fit_confidence_sheet(c: _Context):
    """Each line's fit as its run recorded it, one row a line."""

    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, c.project, "How far each line's fit can be trusted")
    rows = [
        (
            "Line", "DC nRMS", "DC robust", "DC > 3 unc.", "IP nRMS", "IP robust", "IP > 3 unc.",
            "Fit end DC / IP", "Ensemble", "DOI agree IP / DC", "Chargeable below DOI",
        )
    ]  # fmt: skip
    for line in c.lines:
        fit = fit_confidence(line)
        ensemble = (
            f"{fit['ensemble_accepted']} of {fit['ensemble_members']}"
            if fit["ensemble_members"]
            else "not run"
        )
        rows.append(
            (
                line.line_id,
                _number(fit["dc_nrms"]),
                _number(fit["dc_robust_nrms"]),
                _share(fit["dc_share_beyond_3"]),
                _number(fit["ip_nrms"]),
                _number(fit["ip_robust_nrms"]),
                _share(fit["ip_share_beyond_3"]),
                f"{_status(fit['dc_status'])} / {_status(fit['ip_status'])}",
                ensemble,
                f"{_share(fit['doi_agreement_ip'])} / {_share(fit['doi_agreement_dc'])}",
                str(chargeable_below_doi(c.sections[line.line_id])),
            )
        )
    widths = (0.08, 0.06, 0.06, 0.07, 0.06, 0.06, 0.07, 0.11, 0.07, 0.1, 0.1)
    y = sheet_tables.table(figure, rows, x=0.04, y=TABLE_TOP, widths=widths, size=TABLE_SIZE)
    notes = [
        "nRMS: the root mean square of each reading's misfit over its uncertainty. Robust: the "
        "same of the Huber loss the fit was held to, which weighs a misfit beyond 1.5 "
        "uncertainties by its size rather than its square; a fit is accepted where its robust "
        "nRMS is at most 1.2, and the trade-off is chosen where it reaches 1.0. A plain nRMS "
        "well above the robust one means a few readings far off, which the share beyond 3 "
        "uncertainties counts.",
        "Ensemble: the members of the line's sensitivity ensemble (its measurement errors and "
        "its smoothing length each scaled down and up, every pair fitted again) whose fits were "
        "accepted, of those run; 'not run' where the run fitted none. Its members' range is a "
        "sensitivity range, not a probability.",
        "DOI agree: the share of the line's cells on which its two depth-of-investigation "
        "indices, the reference-model pair and the sensitivity, agree whether the readings "
        "determine them; '-' where the run recorded no agreement for that quantity, which it "
        "then judged by its sensitivity index alone.",
        "Chargeable below DOI: the model's cells within the electrode spread at or above the "
        "run's chargeable threshold whose centres lie below the drawn chargeability DOI line. "
        "They are drawn in full colour like every cell, on the line's colour stretch, which is "
        "computed from the cells inside the DOI alone; the readings did not set them.",
    ]
    map_sheets.wrapped(figure, notes, x=0.04, y=y - 0.02, width=210, bottom=0.05, size=NOTE_SIZE)
    return figure


def _status(status) -> str:
    return FIT_SHORT.get(str(status), str(status or "-").replace("_", " ").lower())


# ---- chargeable ground ---------------------------------------------------------------------------
ANOMALY_HEADING = (
    "Line", "From m", "To m", "Top m", "Peak at m", "Base m", "Peak mV/V", "Median mV/V",
    "Threshold mV/V", "Open at depth",
)  # fmt: skip
ANOMALY_WIDTHS = (0.1, 0.07, 0.07, 0.07, 0.08, 0.07, 0.09, 0.09, 0.1, 0.09)


def anomaly_sheets(c: _Context, stretches: Sequence[dict]) -> list[sheet_package.Sheet]:
    """The chargeable ground the package's sections found: each stretch of a line where its
    section reaches its run's chargeable threshold inside its IP depth of investigation
    (``ip_package_outputs.chargeable_stretches``), with its depths below ground to its top, peak
    and base, its peak and median value, the threshold and whether it reaches the depth of
    investigation, in as many sheets as the rows take."""

    rows: list[tuple[str, ...]] = [ANOMALY_HEADING]
    for item in stretches:
        rows.append(
            (
                item["line_id"], f"{item['from_m']:.0f}", f"{item['to_m']:.0f}",
                _number(item["top_depth_m"], 0), _number(item["peak_depth_m"], 0),
                _number(item["base_depth_m"], 0), _number(item["peak_mv_v"], 1),
                _number(item["median_mv_v"], 1), _number(item["threshold_mv_v"], 1),
                "yes" if item["open_at_depth"] else "no",
            )
        )  # fmt: skip
    if len(rows) == 1:
        rows.append(("none", *["-"] * (len(ANOMALY_HEADING) - 1)))
    notes = [
        "Chargeable ground: where a section's cells reach the chargeable threshold its run "
        f"recorded ({threshold_rule_words(c.lines)}), between the ground and the IP depth of "
        "investigation; From and To: along the line, in its station chainage. Depths are below "
        "the ground, to the shallowest, the peak and the deepest value at or above the "
        "threshold; the median is by area of the ground at or above it. Open at depth: that "
        "ground reaches the depth of investigation, so the readings do not see where it ends.",
        "A chargeability is a number under its own definition only, so the values of lines "
        "measured by different receivers are not compared with one another. The joint 3-D "
        "models' bodies, with the same depths and values and the lines beside each, are in the "
        "body inventory.",
        "These are exploration results: no stretch is a resource, and none has a tonnage or a "
        "grade.",
    ]
    pages = sheet_tables.table_pages(
        rows, widths=ANOMALY_WIDTHS, size=TABLE_SIZE, room=TABLE_ROOM + 0.1, first=TABLE_ROOM
    )
    heading = sheet_tables.table_rows([ANOMALY_HEADING], widths=ANOMALY_WIDTHS, size=TABLE_SIZE)
    sheets = []
    for index, page in enumerate(pages):

        def draw(page=page, index=index):
            figure = map_sheets.new_sheet()
            part = f" ({index + 1} of {len(pages)})" if len(pages) > 1 else ""
            map_sheets.titles(figure, c.project, f"Chargeable ground of the sections{part}")
            y = sheet_tables.table(
                figure, [*heading, *page], x=0.04, y=TABLE_TOP, widths=ANOMALY_WIDTHS,
                size=TABLE_SIZE,
            )  # fmt: skip
            if index == 0:
                map_sheets.wrapped(
                    figure, notes, x=0.04, y=y - 0.02, width=210, bottom=0.05, size=NOTE_SIZE
                )
            return figure

        sheets.append(sheet_package.Sheet(f"Chargeable_Ground_{index + 1:02d}", draw))
    return sheets


# ---- receivers -----------------------------------------------------------------------------------
def receiver_comparison(lines: Sequence[Any]) -> tuple[list, list[dict]]:
    """The definition factors among ``lines`` and their closest pairs
    (``core.ip.receiver_comparison``)."""

    from mining_pipeline.core.ip.receiver_comparison import closest_pairs, definition_factors

    factors = definition_factors(lines)
    return factors, closest_pairs(lines, factors)


def receiver_sheet(c: _Context, factors: Sequence[Any], pairs: Sequence[dict]):
    """How the chargeability of the package's two receivers compares: the factor their decay
    windows give one decay, and where their lines come closest, how far their models differ."""

    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, c.project, "Chargeability measured by two receivers")
    notes = []
    for factor in factors:
        notes.append(
            f"One decay reads {factor.median:.2f} times as high as {factor.source} as it does "
            f"as {factor.target} (median of {factor.readings:,} readings in the lines' IP fits; "
            f"10th-90th percentiles {factor.p10:.2f}-{factor.p90:.2f}; "
            f"{min(factor.by_line.values()):.2f} to {max(factor.by_line.values()):.2f} line by "
            "line): each reading's own chargeability over the mean of its stored decay windows "
            "across the other definition's interval. The factor is that of the windows and the "
            "receiver's normalisation alone; it is why each definition has its own chargeable "
            "floor."
        )
    rows = [
        (
            "Lines", "Closest m", "Cells", "Chargeability medians mV/V", "Ratio of medians", "Factor",
            "Unexplained", "Resistivity medians ohm m", "Rank corr. M / rho",
        )
    ]  # fmt: skip
    for pair in pairs:
        rows.append(
            (
                " / ".join(pair["lines"]), f"{pair['closest_m']:.0f}", str(pair["matched_cells"]),
                " / ".join(f"{value:.2f}" for value in pair["chargeability_median_mv_v"]),
                _number(pair.get("chargeability_ratio")), _number(pair.get("definition_factor")),
                _number(pair.get("unexplained_ratio")),
                " / ".join(f"{value:.0f}" for value in pair["resistivity_median_ohm_m"]),
                f"{pair['chargeability_rank_correlation']:.2f} / "
                f"{pair['resistivity_rank_correlation']:.2f}",
            )
        )  # fmt: skip
    widths = (0.14, 0.06, 0.05, 0.14, 0.06, 0.06, 0.08, 0.14, 0.12)
    below = sheet_tables.table(figure, rows, x=0.04, y=TABLE_TOP, widths=widths, size=TABLE_SIZE)
    words = [
        *notes,
        "Closest lines: where a line of one definition comes within two electrode spacings of a "
        "line of the other, each cell of the finer line inside its IP depth of investigation "
        "and electrode spread is matched to the nearest such cell of the other (depth counted "
        "twice), within their closest approach plus an electrode spacing. Ratio of medians: "
        "that of the line of the definition the factor is taken from over that of the other's; "
        "unexplained: that ratio over the factor. The resistivity, one quantity whatever the receiver, is the "
        "check that the matched cells see alike ground.",
        "What the factor does not explain lies in the ground between the lines, the arrays and "
        "the receivers' calibration; it is not corrected for, and no model of one definition "
        "is compared with or cut at a level of the other.",
    ]
    map_sheets.wrapped(
        figure, words, x=0.04, y=below - 0.02, width=210, bottom=0.05, size=NOTE_SIZE
    )
    return figure


# ---- a line's data fit ---------------------------------------------------------------------------
#: The panels' places on the sheet: two columns (resistivity, chargeability), three rows
#: (observed, predicted, misfit), each slot's left, top, width and height in figure fractions.
PANEL_LEFTS = (0.05, 0.53)
PANEL_TOPS = (0.855, 0.66, 0.465)
PANEL_WIDTH, PANEL_HEIGHT = 0.37, 0.145
#: The lower band: the two trade-off plots and the ensemble's matrix.
LOWER = ((0.07, 0.1, 0.23, 0.15), (0.38, 0.1, 0.23, 0.15), (0.70, 0.1, 0.24, 0.15))


def line_fit_sheet(c: _Context, line):
    """A line's readings as its run's figure draws them (``ip_fit_panels``): apparent
    resistivity and chargeability observed, predicted and their misfit, every reading a mark of
    its own; under them, the fits its run searched along each trade-off and its sensitivity
    ensemble's members."""

    figure = map_sheets.new_sheet()
    area = c.area_of(line.line_id)
    map_sheets.titles(
        figure, c.project,
        f"{line_title(line.line_id)}{f' ({area})' if area else ''}: data fit, run {line.run_id}",
    )  # fmt: skip
    fitted = ip_fit_panels.fit_panels(line.readings)
    marks = fitted.marks
    x0, d0, x1, d1 = marks.bounds()
    width_in, height_in = map_sheets.SHEET_SIZE_IN
    room = (PANEL_WIDTH * width_in * 72, PANEL_HEIGHT * height_in * 72)
    across, up = data_marks.true_scale(x1 - x0, d1 - d0, *room, level=float(marks.height[0]))
    scaled = data_marks.scale_statement(across, up)
    panel_w = (x1 - x0) * across / 72 / width_in
    panel_h = (d1 - d0) * up / 72 / height_in
    for index, panel in enumerate(fitted.panels):
        left, top = PANEL_LEFTS[index // 3], PANEL_TOPS[index % 3]
        axes = figure.add_axes((left, top - panel_h, panel_w, panel_h))
        data_marks.fill_axes(axes, marks, panel.colours(), across=across, up=up)
        axes.set_xlim(x0, x1)
        axes.set_ylim(d1, d0)
        axes.tick_params(labelsize=5.5, length=2)
        axes.set_title(f"{'abcdef'[index]}. {panel.title}", fontsize=7, loc="left", pad=2)
        map_sheets.ramp_bar(
            figure, panel.scale, (left + panel_w + 0.006, top - panel_h, 0.007, panel_h),
            title="", size=5.5,
        )  # fmt: skip
    meta = line.metadata
    fit = fit_confidence(line)
    facts = (
        f"Along the line (m) against pseudo-depth (m), {scaled}; each reading its own mark at "
        "its pseudo-location, readings at one place side by side in the order taken. Observed "
        "and predicted share each quantity's 2nd-98th percentile stretch; misfit is (observed "
        f"- predicted) / uncertainty, on +-{ip_fit_panels.MISFIT_LIMIT:g}. DC: nRMS "
        f"{_number(fit['dc_nrms'])}, robust {_number(fit['dc_robust_nrms'])}, "
        f"{_share(fit['dc_share_beyond_3'])} beyond 3; IP: nRMS {_number(fit['ip_nrms'])}, "
        f"robust {_number(fit['ip_robust_nrms'])}, {_share(fit['ip_share_beyond_3'])} beyond 3."
    )
    map_sheets.wrapped(figure, [facts], x=0.05, y=0.3, width=230, bottom=0.27, size=6.3)
    for (name, key), rect in zip((("DC", "dc"), ("IP", "ip")), LOWER[:2], strict=True):
        _trade_off(figure.add_axes(rect), name, meta.get(key) or {})
    _ensemble(figure.add_axes(LOWER[2]), meta.get("sensitivity_ensemble") or {})
    return figure


def _trade_off(axes, name: str, fit: dict) -> None:
    """The fits a run searched along one quantity's trade-off: each fit's robust nRMS against
    its trade-off parameter, the one kept marked, the target 1.0 dashed."""

    from matplotlib.ticker import NullFormatter

    record = fit.get("trade_off") or {}
    fits = sorted(record.get("fits") or [], key=lambda item: item["beta"])
    axes.tick_params(labelsize=5.5, length=2)
    axes.set_title(f"{name} trade-off", fontsize=7, loc="left", pad=2)
    if not fits:
        axes.text(0.5, 0.5, "no trade-off search recorded", ha="center", va="center", fontsize=6.5,
                  transform=axes.transAxes)  # fmt: skip
        axes.set_xticks([])
        axes.set_yticks([])
        return
    beta = np.array([item["beta"] for item in fits], float)
    nrms = np.array([item["normalised_rms"] for item in fits], float)
    settled = np.array([bool(item.get("settled")) for item in fits])
    axes.plot(beta, nrms, color="#555555", lw=0.8)
    axes.scatter(beta[settled], nrms[settled], s=10, color="#555555", zorder=3)
    axes.scatter(beta[~settled], nrms[~settled], s=10, facecolor="white", edgecolor="#555555",
                 zorder=3)  # fmt: skip
    kept = record.get("beta")
    if kept is not None:
        chosen = int(np.argmin(np.abs(beta - kept)))
        axes.scatter([beta[chosen]], [nrms[chosen]], s=28, color="black", zorder=4)
    axes.axhline(1.0, color="black", lw=0.6, ls=(0, (3, 2)))
    axes.set_xscale("log")
    # A log axis labels its minor ticks too where it spans less than a decade, at the default
    # size, which crowds a small plot; its major ticks alone are named.
    axes.xaxis.set_minor_formatter(NullFormatter())
    axes.tick_params(which="both", labelsize=5.5, length=2)
    axes.set_xlabel("trade-off parameter (beta)", fontsize=6)
    axes.set_ylabel("robust nRMS", fontsize=6)
    rule = str(record.get("rule") or "").replace("_", " ")
    searched = record.get("searched_from")
    axes.text(
        0.02, 0.97, f"{rule}{f', from {searched}' if searched else ''}; kept: black",
        transform=axes.transAxes, fontsize=5.5, va="top",
    )  # fmt: skip


def _ensemble(axes, ensemble: dict) -> None:
    """A run's sensitivity ensemble: its members by measurement-error scale (rows) and
    smoothing-length scale (columns), each with its DC and IP robust nRMS, those not accepted
    shaded."""

    members = ensemble.get("members") or []
    accepted_words = (
        f": {ensemble.get('accepted_members')} of {ensemble.get('total_members')} accepted"
        if members
        else ""
    )
    axes.set_title(f"Sensitivity ensemble{accepted_words}", fontsize=7, loc="left", pad=2)
    if not members:
        axes.text(0.5, 0.5, "the run fitted no sensitivity ensemble", ha="center", va="center",
                  fontsize=6.5, transform=axes.transAxes)  # fmt: skip
        axes.set_xticks([])
        axes.set_yticks([])
        return
    errors = sorted({member["error_scale_factor"] for member in members})
    lengths = sorted({member["regularization_length_factor"] for member in members})
    for member in members:
        row = errors.index(member["error_scale_factor"])
        column = lengths.index(member["regularization_length_factor"])
        accepted = bool(member.get("accepted"))
        axes.add_patch(_cell(column, row, "white" if accepted else "#d9d9d9"))
        words = "\n".join(
            f"{name} {_number((member.get(f'{key}_fit') or {}).get('objective_normalised_rms'))}"
            for name, key in (("DC", "dc"), ("IP", "ip"))
        )
        axes.text(column + 0.5, row + 0.5, words if accepted else f"{words}\nnot accepted",
                  ha="center", va="center", fontsize=5.5)  # fmt: skip
    axes.set_xlim(0, len(lengths))
    axes.set_ylim(len(errors), 0)
    axes.set_xticks(np.arange(len(lengths)) + 0.5, [f"x{value:g}" for value in lengths])
    axes.set_yticks(np.arange(len(errors)) + 0.5, [f"x{value:g}" for value in errors])
    axes.tick_params(labelsize=5.5, length=0)
    axes.set_xlabel("smoothing length", fontsize=6)
    axes.set_ylabel("measurement error", fontsize=6)


def _cell(column: int, row: int, colour: str):
    from matplotlib.patches import Rectangle

    return Rectangle((column, row), 1, 1, facecolor=colour, edgecolor="#7f7f7f", lw=0.5)
