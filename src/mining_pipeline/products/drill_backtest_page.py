"""The blind back-test page of a drill package: the discovery curves of the calculation's order,
its re-weighted order and the order the holes were drilled in, against random orders, with the
result in plain sentences and the measures in a table.

It reads the tables a drill calculation's back-test wrote in ``07_holdout``
(``Backtest_Summary.json``, ``Backtest_Curves.csv``, ``Backtest_Order.csv``); a run without them
has no page.
"""

from __future__ import annotations

import json
import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import matplotlib.pyplot as plt
import pandas as pd
from matplotlib.ticker import MaxNLocator
from matplotlib.transforms import Bbox

from mining_pipeline.products import package_frame as frame
from mining_pipeline.products.drill_package_sections import A4L

__all__ = ["Backtest", "backtest_figure", "read_backtest"]

SUMMARY_FILE = "Backtest_Summary.json"
CURVES_FILE = "Backtest_Curves.csv"
ORDER_FILE = "Backtest_Order.csv"
#: The calculation's own plan against the drilling, where the back-test designed one.
PLAN_FILE = "Backtest_Plan.csv"
PLAN_INTERSECTIONS_FILE = "Backtest_Plan_Intersections.csv"

#: Each order's label, colour and line width: the two orders of the calculation in the first
#: two categorical hues, the order drilled in ink, the random orders a grey dashed median in a
#: grey band. The calculation's order is drawn wide under the narrower re-weighted one, because
#: the two often drill the same holes first and one would otherwise hide the other.
ORDER_STYLE = {
    "model": ("Calculation's order", "#2a78d6", 3.4),
    "sequential": ("Re-weighted after each log", "#eb6834", 1.5),
    "drilled": ("Order drilled", "#0b0b0b", 1.8),
}
RANDOM_LINE, RANDOM_BAND = "#52514e", "#dcdcd8"
#: Characters per line of the sentences, which run the width of the page.
WRAP = 175
#: The measures tabled, with their words.
TABLED = (
    ("holes_to_first", "Holes to the first mineralised hole", "{:g}"),
    ("holes_to_50pct", "Holes to half the mineralised metres", "{:g}"),
    ("holes_to_80pct", "Holes to 80 % of the mineralised metres", "{:g}"),
    ("drilled_m_to_first", "Metres drilled to the first mineralised hole", "{:,.0f}"),
    ("drilled_m_to_50pct", "Metres drilled to half the mineralised metres", "{:,.0f}"),
    ("roc_auc", "ROC-AUC (mineralised before barren; 0.5 random)", "{:.2f}"),
)


@dataclass(frozen=True)
class Backtest:
    """A run's back-test as written: its summary, discovery curves and hole order."""

    summary: dict[str, Any]
    curves: pd.DataFrame
    order: pd.DataFrame
    plan: pd.DataFrame | None = None
    plan_intersections: pd.DataFrame | None = None

    def tables(self, stem: str) -> dict[str, tuple[pd.DataFrame, str]]:
        """The back-test's tables as package outputs, by the names the package gives them."""

        found = {
            f"{stem}_Backtest_Order": (self.order, "utf-8-sig"),
            f"{stem}_Backtest_Curves": (self.curves, "utf-8-sig"),
        }
        if self.plan is not None and self.plan_intersections is not None:
            found[f"{stem}_Backtest_Plan"] = (self.plan, "utf-8-sig")
            found[f"{stem}_Backtest_Plan_Intersections"] = (self.plan_intersections, "utf-8-sig")
        return found


def read_backtest(folder: Path) -> Backtest | None:
    """The back-test in a run's ``07_holdout`` folder, or ``None`` where the run wrote none."""

    folder = Path(folder)
    if not (folder / SUMMARY_FILE).is_file():
        return None
    summary = json.loads((folder / SUMMARY_FILE).read_text(encoding="utf-8"))
    order = pd.read_csv(folder / ORDER_FILE, keep_default_na=False, na_values=[""])
    plans = [folder / PLAN_FILE, folder / PLAN_INTERSECTIONS_FILE]
    plan, crossed = (
        (pd.read_csv(path, keep_default_na=False, na_values=[""]) for path in plans)
        if all(path.is_file() for path in plans)
        else (None, None)
    )
    return Backtest(summary, pd.read_csv(folder / CURVES_FILE), order, plan, crossed)


def _cell(value, form: str) -> str:
    return "-" if value is None else form.format(value)


def _random_cell(band: dict[str, Any], form: str) -> str:
    if band.get("median") is None:
        return "-"
    return f"{form.format(band['median'])} ({form.format(band['p05'])}-{form.format(band['p95'])})"


def backtest_figure(found: Backtest, title: str):
    """The back-test page: the mineralised holes and the share of the mineralised metres found
    against the holes drilled for each order and the random band, the sentences and the table
    of measures."""

    summary, curves = found.summary, found.curves
    fig = plt.figure(figsize=A4L)
    # The page frame's margins and heading (``package_frame``); its charts keep their key inside
    # them, so they run across the whole page rather than leaving a column for it.
    grid = fig.add_gridspec(
        2, 2, height_ratios=(2.7, 2.3), hspace=0.25,
        left=frame.LEFT + frame.x_room(0.55), right=frame.RIGHT,
        top=frame.CONTENT_TOP - frame.title_room(1), bottom=frame.BOTTOM,
    )  # fmt: skip
    frame.heading(fig, title)
    panels = (
        (fig.add_subplot(grid[0, 0]), "mineralised_holes", "Mineralised holes found"),
        (fig.add_subplot(grid[0, 1]), "mineralised_share", "Share of the mineralised metres found"),
    )
    for axis, column, label in panels:
        random = {
            name: curves[curves.order == f"random_{name}"].sort_values("holes_drilled")
            for name in ("p05", "median", "p95")
        }
        steps = random["median"].holes_drilled.to_numpy(float)
        axis.fill_between(
            steps,
            random["p05"][column].to_numpy(float),
            random["p95"][column].to_numpy(float),
            step="post",
            color=RANDOM_BAND,
            linewidth=0,
            label="Random orders, 5-95 %",
        )
        axis.step(
            steps,
            random["median"][column].to_numpy(float),
            where="post",
            color=RANDOM_LINE,
            linestyle=(0, (4, 3)),
            linewidth=1.2,
            label="Random orders, median",
        )
        for name, (words, colour, width) in ORDER_STYLE.items():
            line = curves[curves.order == name].sort_values("holes_drilled")
            axis.step(
                line.holes_drilled.to_numpy(float),
                line[column].to_numpy(float),
                where="post",
                color=colour,
                linewidth=width,
                label=words,
            )
        axis.set_xlabel("Holes drilled", fontsize=8)
        axis.set_ylabel(label, fontsize=8)
        axis.set_xlim(0, max(1.0, float(steps.max()) if len(steps) else 1.0))
        axis.xaxis.set_major_locator(MaxNLocator(integer=True))
        axis.tick_params(labelsize=7, colors="#52514e")
        axis.grid(color="#ececea", linewidth=0.6)
        axis.set_axisbelow(True)
        for side in ("top", "right"):
            axis.spines[side].set_visible(False)
    panels[0][0].yaxis.set_major_locator(MaxNLocator(integer=True))
    # The curves rise to the right, so the upper left is where they leave room.
    panels[0][0].legend(fontsize=7, loc="upper left", frameon=False)

    lower = fig.add_subplot(grid[1, :])
    lower.axis("off")
    paragraphs = [*summary.get("sentences", []), ""]
    if summary.get("mineralised_definition"):
        paragraphs.append(summary["mineralised_definition"])
    paragraphs.append(f"Order drilled: {summary.get('drilled_order_basis', '')}.")
    left_out = summary.get("without_known_result") or []
    if left_out:
        paragraphs.append(
            f"Not back-tested, no analysis deciding the outcome level: {', '.join(left_out)}."
        )
    lines = [
        line
        for paragraph in paragraphs
        for line in (textwrap.wrap(paragraph, WRAP, break_on_hyphens=False) or [""])
    ]
    lower.text(0.0, 1.0, "\n".join(lines), fontsize=7.4, va="top", ha="left", family="DejaVu Sans")

    orders, random = summary.get("orders", {}), summary.get("random", {})
    rows = [
        [
            words,
            *(_cell(orders.get(name, {}).get(key), form) for name in ORDER_STYLE),
            _random_cell(random.get(key, {}), form),
        ]
        for key, words, form in TABLED
    ]
    table = lower.table(
        cellText=rows,
        colLabels=["", *(words for words, _, _ in ORDER_STYLE.values()), "Random (5-95 %)"],
        colWidths=[0.36, 0.15, 0.17, 0.12, 0.2],
        cellLoc="left",
        colLoc="left",
        bbox=Bbox.from_bounds(0.0, 0.0, 1.0, 0.4),
    )
    table.auto_set_font_size(False)
    table.set_fontsize(7)
    for (row, _), cell in table.get_celld().items():
        cell.set_edgecolor("#dcdcd8")
        if row == 0:
            cell.set_text_props(weight="bold")
    return fig
