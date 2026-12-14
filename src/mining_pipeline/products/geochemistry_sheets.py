"""The geochemistry package's element and evidence sheets (``products.geochemistry_package``
reads the runs and draws them in its order): the levels each element is drawn against, those a
scoring run judged at or each run's own fence; a population's elements as small panels on one
frame; one element of every population on one colour scale; the deposit suites each population
observes; and each pXRF element's laboratory gate. With them, what every sheet of the package
draws with: a population's reader name, an element's colours, the map page over the samples and
the notes on the gate."""

from __future__ import annotations

import textwrap
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.values import finite_float
from mining_pipeline.core.geochemistry.runs import NO_GATE
from mining_pipeline.products import (
    color_ramps,
    geology_map,
    map_sheets,
    package_frame,
    sheet_package,
    sheet_tables,
)

if TYPE_CHECKING:
    from mining_pipeline.core.geochemistry.runs import Population
    from mining_pipeline.products.geochemistry_package import _Context

# ---- what every sheet of the package shares -------------------------------------------------
#: Characters on a line of a map page's key of populations (the plan's, an element's across
#: populations): the key stands in the side column, so a population's name is wrapped to stay
#: clear of the north arrow beside it.
PLAN_KEY_WIDTH = 34


def reader_name(name: str, method: str, medium: str = "soil") -> str:
    """A population as a reader's page names it, from what its run records: its run's ``name``,
    with its ``medium`` and the kind of its ``method`` (``pXRF``, ``laboratory``) added where
    the name does not say them. Never its key (``assay/soil_2025``).

    A pXRF run names a population by its area alone (``Urtiin Gol``), the same words as the
    laboratory soils of that area, so it reads ``Urtiin Gol soil, pXRF``, and Nudengiin Khar's
    ``Soil (Olympus Vanta, Geochem 3-beam)`` takes only the method. A laboratory run's name
    already gives the laboratory and its methods in brackets (``Urtiin Gol soil (SGS IC40A,
    IC40M and FAE303)``), which say how it was read, so it is kept whole."""

    words = name.casefold()
    kind = method.split("(", 1)[0].strip() or "laboratory"
    said = kind.casefold() in words or (kind == "laboratory" and "(" in name)
    return (
        name + ("" if medium.casefold() in words else f" {medium}") + ("" if said else f", {kind}")
    )


def element_scale(population: Population, element: str) -> color_ramps.ColorScale | None:
    """The colours an element of a population is drawn on: the geochemistry palette over the
    population's detected values, or ``None`` where none is detected."""

    rows = population.values[population.values.element == element]
    detected = rows[~rows.censored & rows.value_ppm.notna()].value_ppm.to_numpy(float)
    if not len(detected):
        return None
    return color_ramps.resolve_scale(
        color_ramps.quantity_style("concentration_ppm", unit="ppm"), detected
    )


def _frame(
    c: _Context, samples: pd.DataFrame, rect: tuple[float, ...] = sheet_package.MAP_RECT
) -> tuple[float, float, float, float]:
    """The samples' extent widened by the plan margin and by 6 % of its longer side (room for
    the scale bar), at the shape of ``rect``: a map page's map, or a small panel."""

    margin = c.spec.plan_margin_m
    xs, ys = samples.easting.to_numpy(float), samples.northing.to_numpy(float)
    frame = (xs.min() - margin, xs.max() + margin, ys.min() - margin, ys.max() + margin)
    return sheet_package.to_panel(sheet_package.padded(frame, 0.06), rect)


def package_page(
    c: _Context, title: str, samples: pd.DataFrame, *, place: str | None = None
) -> sheet_package.MapPage:
    """A map page of the package over ``samples`` titled ``title`` for ``place``
    (``map_sheets.sheet_title``): on the hillshade and the satellite background, with the
    geology's contacts, the licence and the areas."""

    frame = _frame(c, samples)
    return sheet_package.map_page(
        c.spec.project, title, frame, epsg=c.spec.epsg, place=place, relief=c.shade(frame),
        boundary=c.boundary, areas=c.areas, geology=geology_map.for_sheet(c.geology),
        geology_fill=False,
    )  # fmt: skip


#: What an element's panel says where the run screens against no fence, by a phrase of the run's
#: reason (its fence table gives the reason in full).
NO_FENCE_WORDS = (
    ("at or above the observed maximum", "fence above every result"),
    ("below detection", "no fence: quartiles below detection"),
    ("too few to describe a background", "too few detections to judge"),
)


def fence_words(population: Population, element: str) -> str:
    """An element's fence as the run drew it: its value, "fence by method" where each method
    has its own (each result is then screened against its method's), or, where the run screens
    against none, why in a few words (:data:`NO_FENCE_WORDS`), else "no fence"."""

    fence = population.fence(element)
    if fence is not None:
        return f"fence {map_sheets.format_value(fence)}"
    rows = population.fences[population.fences.element == element]
    if rows.threshold_ppm.notna().any():
        return "fence by method"
    reasons = rows.reason.dropna().astype(str).tolist() if "reason" in rows else []
    for phrase, words in NO_FENCE_WORDS:
        if any(phrase in reason for reason in reasons):
            return words
    return "no fence"


# ---- the levels drawn ------------------------------------------------------------------------
@dataclass(frozen=True)
class Drawn:
    """The levels one element of one population is drawn against, lowest first, each with its
    name; where they come from (``scoring``, the levels a scoring run judged at, or ``run``,
    the population's own run's fence); what its panel says of them; and whether it is judged
    by the run's own flags, as a fence drawn per method is, one level to each method."""

    source: str
    levels: tuple[tuple[str, float], ...]
    words: str
    flagged: bool = False

    def marks(self, values: np.ndarray, flags: np.ndarray) -> np.ndarray:
        """For each detected value, its mark (:data:`DETECTED_S`): 0 below every level; 2
        past the one level (a soil above its fence, as scoring compares) or past the higher of
        two (a rock chip at or above its 90th percentile); 1 at or above only the lower."""

        if self.flagged:
            return np.where(flags.astype(bool), 2, 0)
        if len(self.levels) == 1:
            return np.where(values > self.levels[0][1], 2, 0)
        past = np.zeros(len(values), dtype=int)
        for _, level in self.levels:
            past += values >= level
        return past

    def counts(self, marks: np.ndarray) -> str:
        """How many detected results lie past each level, as the panel heads them."""

        if self.flagged or len(self.levels) == 1:
            return f"{int((marks == 2).sum())} above"
        if len(self.levels) == 2:
            (low, _), (high, _) = self.levels
            return f"{int((marks >= 1).sum())} ≥ {low}, {int((marks == 2).sum())} ≥ {high}"
        return ""


def drawn_levels(c: _Context, population: Population, element: str) -> Drawn:
    """What ``element`` of ``population`` is drawn against: the scoring run's levels where the
    package read one that judged the population, else the run's own fence."""

    row = c.levels.row(population.key, element) if c.levels is not None else None
    if row is None:
        fence = population.fence(element)
        words = fence_words(population, element)
        if fence is not None:
            return Drawn("run", (("fence", fence),), words)
        return Drawn("run", (), words, flagged=words == "fence by method")
    rule = str(row.get("fence_rule") or "")
    reason = row.get("reason")
    unjudged = f"not judged: {reason}" if isinstance(reason, str) and reason else "not judged"
    if rule == "percentiles":
        moderate, strong = (
            finite_float(row.get("moderate_ppm")),
            finite_float(row.get("strong_ppm")),
        )
        if np.isnan(strong):
            return Drawn("scoring", (), unjudged)
        return Drawn(
            "scoring",
            (("P75", moderate), ("P90", strong)),
            f"P75 {map_sheets.format_value(moderate)}, P90 {map_sheets.format_value(strong)}",
        )
    fence = finite_float(row.get("fence_ppm"))
    if rule in ("run", "percentile", "run_per_method") and not np.isnan(fence):
        name = {"run": "fence", "percentile": "P95", "run_per_method": "lowest fence"}[rule]
        return Drawn("scoring", ((name, fence),), f"{name} {map_sheets.format_value(fence)}")
    if rule == "above_maximum":
        return Drawn("scoring", (), "fence above every result")
    return Drawn("scoring", (), unjudged)


def _levels_note(c: _Context) -> str:
    """Which levels the maps draw."""

    if c.levels is None:
        return (
            "Levels drawn: each population's own fence, as its run drew it; no scoring run was "
            "given, so a rock-chip population is drawn against its background fence, which "
            "mineralised outcrop can stand above whole."
        )
    return (
        f"Levels drawn: those scoring run {c.levels.run_id} judged at. A soil is judged against "
        "its run's fence, or its 95th percentile where the run drew none; a rock chip, taken "
        "from mineralised outcrop, against its own population's 75th and 90th percentiles. A "
        "population or element that run did not judge is drawn against its own run's fence."
    )


# ---- the elements of a population as small multiples -----------------------------------------
#: Panels on a sheet of a population's elements: columns and rows. Six to an A4 sheet, each
#: about 75 mm square, since a smaller panel's dots could not be read once a population's 800
#: soils lay on it.
PANEL_GRID = (3, 2)
#: The left, bottom, width and height of the panels' area on the sheet, its key and notes right
#: of it.
PANELS_AREA = (0.035, 0.09, 0.74, 0.79)
PANEL_NOTES_X = 0.795
#: The characters of a line of the key and notes right of the panels, at their 6.5 pt type.
PANEL_KEY_CHARACTERS = 34
#: The marks of an element's map, in points: a result below detection (a hollow circle's
#: diameter and line), a detected result, one at or above the lower of two levels and one past
#: the only or the higher level (a filled circle's area, as matplotlib's scatter sizes it, and
#: its outline).
BELOW_MS, BELOW_MEW = 2.4, 0.4
DETECTED_S = (7.0, 14.0, 22.0)
PAST_EDGE = ("none", "#555555", "black")
PAST_WIDTH = 0.6
#: A panel's title type and the room above a panel for it: three lines, its levels (wrapped
#: within the panel, as a reason an element was not judged runs long) and its counts.
PANEL_TITLE_SIZE = 6.4
PANEL_TITLE_ROOM = 0.048


def _panel_rects(count: int) -> list[tuple[float, float, float, float]]:
    """The map rect of each of ``count`` panels, row by row from the top left, each leaving
    room above for its title and below for its colour bar."""

    columns, rows = PANEL_GRID
    left, bottom, width, height = PANELS_AREA
    cell_w, cell_h = width / columns, height / rows
    rects = []
    for number in range(count):
        row, column = divmod(number, columns)
        rects.append(
            (
                left + column * cell_w + 0.004,
                bottom + (rows - 1 - row) * cell_h + 0.05,
                cell_w - 0.012,
                cell_h - 0.05 - PANEL_TITLE_ROOM,
            )
        )
    return rects


def _element_panel(c: _Context, figure, rect, frame, population: Population, element: str):
    """One element of a population on a small map panel: its detected results coloured on the
    population's own stretch, those past a level drawn larger and outlined, those below
    detection hollow, with its levels and counts over it and its colour bar under it."""

    axes = map_sheets.base_map(
        figure, rect, frame, epsg=c.spec.epsg, relief=c.shade(frame), boundary=c.boundary,
        areas=c.areas, labels=False, furniture="panel",
        geology=geology_map.for_sheet(c.geology), geology_fill=False,
    )  # fmt: skip
    rows = population.values[population.values.element == element]
    detected = rows[~rows.censored & rows.value_ppm.notna()].sort_values("value_ppm")
    below = rows[rows.censored]
    axes.plot(below.easting, below.northing, "o", ms=BELOW_MS, mfc="none",
              mec=map_sheets.BELOW_DETECTION, mew=BELOW_MEW, zorder=5)  # fmt: skip
    drawn = drawn_levels(c, population, element)
    scale = element_scale(population, element)
    marks = np.zeros(len(detected), dtype=int)
    if scale is not None:
        values = detected.value_ppm.to_numpy(float)
        marks = drawn.marks(values, detected.anomalous.fillna(False).to_numpy(bool))
        rgba = color_ramps.colourize(values, scale) / 255.0
        axes.scatter(
            detected.easting, detected.northing, s=np.take(DETECTED_S, marks), c=rgba,
            edgecolors=np.take(PAST_EDGE, marks), linewidths=PAST_WIDTH, zorder=6,
        )  # fmt: skip
    distinct = np.unique(detected.value_ppm.to_numpy(float))
    counted = drawn.counts(marks)
    levels = package_frame.wrap_within(
        f"{element} (ppm): {drawn.words}" + (f", {counted}" if counted else ""),
        rect[2] * map_sheets.SHEET_SIZE_IN[0], PANEL_TITLE_SIZE,
    )  # fmt: skip
    axes.set_title(
        f"{levels}\n{len(detected)} detected, {len(below)} below detection",
        fontsize=PANEL_TITLE_SIZE, loc="left",
    )  # fmt: skip
    if scale is not None and len(distinct) > 1:
        map_sheets.ramp_bar(
            figure, scale, (rect[0] + 0.01, rect[1] - 0.032, rect[2] - 0.02, 0.01), title="",
            size=5.5, horizontal=True,
        )  # fmt: skip
    elif len(distinct) == 1:
        which = "the detected result reads" if len(detected) == 1 else "every detected result reads"
        figure.text(rect[0], rect[1] - 0.03,
                    f"{which} {map_sheets.format_value(distinct[0])} ppm, so no colour bar",
                    fontsize=5.5)  # fmt: skip
    used = {int(mark) for mark in np.unique(marks)} | ({BELOW} if len(below) else set())
    return drawn, used


#: The key's entry of a result below detection, beside the marks (:data:`DETECTED_S`).
BELOW = -1


def elements_sheet(c: _Context, population: Population, elements: Sequence[str], part: str):
    """A population's ``elements`` as small multiples, one panel each on one frame, each on the
    population's own stretch of that element."""

    from matplotlib.lines import Line2D
    from shapely.geometry import box

    figure = map_sheets.new_sheet()
    map_sheets.titles(
        figure, c.spec.project, f"{population.method}{part}", place=population.name
    )  # fmt: skip
    rects = _panel_rects(len(elements))
    frame = _frame(c, population.samples, rects[0])
    drawn_marks: set[int] = set()
    two_levels = False
    for rect, element in zip(rects, elements, strict=True):
        drawn, used = _element_panel(c, figure, rect, frame, population, element)
        drawn_marks |= used
        two_levels |= len(drawn.levels) == 2
    labels = {
        0: "Detected, coloured by value",
        1: "At or above the lower level (P75)",
        2: "At or above the higher level (P90)" if two_levels else "Above the level drawn",
    }
    handles = [
        Line2D([], [], marker="o", ls="", ms=2 * (DETECTED_S[mark] / np.pi) ** 0.5,
               mfc="#fd8d3c", mec=PAST_EDGE[mark], mew=PAST_WIDTH, label=labels[mark])
        for mark in (0, 1, 2) if mark in drawn_marks
    ]  # fmt: skip
    if BELOW in drawn_marks:
        handles.append(Line2D([], [], marker="o", ls="", ms=BELOW_MS * 1.5, mfc="none",
                              mec=map_sheets.BELOW_DETECTION, mew=BELOW_MEW,
                              label="Below detection"))  # fmt: skip
    handles += map_sheets.outline_handles(licence=bool(c.boundary), areas=bool(c.areas))
    ground = box(frame[0], frame[2], frame[1], frame[3])
    handles += [
        geology_map.contact_handle(layer, width=PANEL_KEY_CHARACTERS)
        for layer in geology_map.for_sheet(c.geology)
        if layer.units.intersects(ground).any()
    ]
    figure.legend(handles=handles, loc="upper left", bbox_to_anchor=(PANEL_NOTES_X - 0.005, 0.87),
                  fontsize=6.5, frameon=False)  # fmt: skip
    notes = [
        "Each panel colours its element over the population's own detected values, 2nd to "
        "98th percentile, on a logarithmic scale; the population's pages are drawn on one frame.",
        _levels_note(c),
    ]
    held = c.held_out(population)
    if held:
        notes.append(
            f"Held out by the laboratory gate and not drawn: {held_out_note(population, held)}."
        )
    map_sheets.wrapped(
        figure, notes, x=PANEL_NOTES_X, y=0.6, width=PANEL_KEY_CHARACTERS, bottom=0.17, size=6.4
    )
    map_sheets.north_arrow(figure, x=0.93, y=0.1, height=0.05)
    map_sheets.sheet_credit(figure, c.shade.credit, x=PANEL_NOTES_X, y=0.06)
    return figure


def element_chunks(elements: Sequence[str]) -> list[list[str]]:
    size = PANEL_GRID[0] * PANEL_GRID[1]
    return [list(elements[start : start + size]) for start in range(0, len(elements), size)]


# ---- one element across populations, on one scale -------------------------------------------
#: The marks of each population on a sheet of one element across populations, in turn.
POPULATION_MARKERS = ("o", "s", "^", "D", "v", "P", "X", "<", ">", "h", "p", "*")


def common_elements(c: _Context) -> list[str]:
    """The package's elements two or more populations map: each gets a sheet of its own across
    them."""

    return [
        element
        for element in c.spec.elements
        if sum(element in c.elements(p) for p in c.populations) >= 2
    ]


def common_sheet(c: _Context, element: str):
    """One element of every population that maps it on one map and one colour scale, each
    population its own mark, so the campaigns read against each other; results below detection
    hollow."""

    from matplotlib.lines import Line2D

    mapping = [p for p in c.populations if element in c.elements(p)]
    detected = {
        p.key: p.values[(p.values.element == element) & ~p.values.censored
                        & p.values.value_ppm.notna()]
        for p in mapping
    }  # fmt: skip
    every = pd.concat([p.samples for p in mapping], ignore_index=True)
    page = package_page(
        c, f"{element} across populations, one scale", every, place="Surface geochemistry"
    )
    values = [frame.value_ppm.to_numpy(float) for frame in detected.values()]
    scale = color_ramps.resolve_scale(
        color_ramps.quantity_style("concentration_ppm", unit="ppm"), values[0],
        comparison_values=values[1:],
    )  # fmt: skip
    handles = []
    for number, population in enumerate(mapping):
        marker = POPULATION_MARKERS[number % len(POPULATION_MARKERS)]
        rows = population.values[population.values.element == element]
        below = rows[rows.censored]
        page.axes.scatter(below.easting, below.northing, s=8, marker=marker, facecolors="none",
                          edgecolors=map_sheets.BELOW_DETECTION, linewidths=0.4, zorder=5)  # fmt: skip
        found = detected[population.key].sort_values("value_ppm")
        rgba = color_ramps.colourize(found.value_ppm.to_numpy(float), scale) / 255.0
        page.axes.scatter(found.easting, found.northing, s=14, marker=marker, c=rgba,
                          edgecolors="#333333", linewidths=0.25, zorder=6)  # fmt: skip
        name = reader_name(population.name, population.method, medium="")
        handles.append(
            Line2D([], [], marker=marker, ls="", mfc="#bbbbbb", mec="#333333", mew=0.4,
                   label=textwrap.fill(name, PLAN_KEY_WIDTH))
        )  # fmt: skip
    handles.append(Line2D([], [], marker="o", ls="", mfc="none", mec=map_sheets.BELOW_DETECTION,
                          label="Below detection, hollow"))  # fmt: skip
    sheet_package.side_column(
        page,
        colour_scale=scale,
        scale_title=f"{element} (ppm)",
        scale_notes=[
            f"One stretch over every population's detected {element}: {scale.limits_basis}.",
            "Populations differ in medium, method and digestion; a pXRF population reads as "
            "its laboratory comparison allows. Colours compare the campaigns' levels, not their "
            "calibrations.",
        ],
        key=handles,
    )  # fmt: skip
    return page.figure


# ---- the deposit suites each population observes ---------------------------------------------
def suite_rows(c: _Context) -> pd.DataFrame:
    """Per deposit model of the catalogue and population: the suite's elements the population
    observes, judged by the scoring run where the package read one, else mapped and detected,
    and whether that run scored the model for its licence (empty where no run says)."""

    scored = c.levels.scored_models if c.levels is not None else None
    rows = []
    for key, model in _catalogue().models.items():
        elements = list(model.suite.elements) if model.suite is not None else []
        if not elements:
            continue
        for population in c.populations:
            observed = [e for e in elements if _observes(c, population, e)]
            rows.append(
                {
                    "model": key,
                    "label": model.label,
                    "suite": " ".join(elements),
                    "scored_for_licence": None if scored is None else key in scored,
                    "population": population.name,
                    "population_key": population.key,
                    "observed": " ".join(observed),
                    "not_observed": " ".join(e for e in elements if e not in observed),
                }
            )
    return pd.DataFrame(rows)


def _catalogue():
    from mining_pipeline.core.interpretation.deposit_models import load_catalogue
    from mining_pipeline.core.methodology import methodology_resource_path

    return load_catalogue(methodology_resource_path("deposit_models.json"))[0]


def _observes(c: _Context, population: Population, element: str) -> bool:
    """Whether ``population`` observes ``element``: judged in it by the scoring run where the
    package read one (so nothing in a population that run did not read), else mapped and
    detected."""

    if c.levels is not None:
        row = c.levels.row(population.key, element)
        return row is not None and finite_float(row.get("judged")) > 0
    rows = population.evidence[population.evidence.element == element]
    return bool((~rows.censored & rows.value_ppm.notna()).any())


def _scored(c: _Context, population: Population) -> bool:
    """Whether the scoring run read ``population`` (as a soil or a rock chip) at all."""

    return c.levels is not None and bool((c.levels.table.population == population.key).any())


#: How the suites sheet marks a catalogue model the scoring run did or did not score.
SCORED = "scored"
NOT_SCORED = "not scored for this licence"


def suites_sheet(c: _Context):
    """Each deposit model's suite across, the populations down, each cell the suite's elements
    the population observes."""

    figure = map_sheets.new_sheet()
    map_sheets.titles(
        figure, c.spec.project, "deposit suites observed", place="Surface geochemistry"
    )
    table = suite_rows(c)
    models = table.drop_duplicates("model")
    rows: list[tuple[str, ...]] = [
        ("Population", *models.label.astype(str)),
        ("Suite", *models.suite.astype(str)),
    ]
    scored = c.levels.scored_models if c.levels is not None else None
    if scored is not None:
        rows.append(
            (
                "Scoring",
                *(
                    SCORED if flag else NOT_SCORED
                    for flag in models.scored_for_licence.astype(bool)
                ),
            )
        )
    unread = {p.name for p in c.populations if c.levels is not None and not _scored(c, p)}
    for name, block in table.groupby("population", sort=False):
        observed = dict(zip(block.model, block.observed, strict=True))
        if name in unread:
            rows.append((str(name), "not read by scoring", *[""] * (len(models) - 1)))
            continue
        rows.append((str(name), *(observed[m] or map_sheets.MISSING for m in models.model)))
    found = {
        model: {e for text in block.observed for e in str(text).split()}
        for model, block in table.groupby("model", sort=False)
    }
    rows.append(
        (
            "Observed nowhere",
            *(
                " ".join(e for e in str(suite).split() if e not in found[model])
                or map_sheets.MISSING
                for model, suite in zip(models.model, models.suite, strict=True)
            ),
        )
    )
    width = min(0.075, 0.76 / max(len(models), 1))
    bottom = sheet_tables.table(figure, rows, x=0.03, y=0.86,
                                widths=(0.17, *([width] * len(models))), size=6.2)  # fmt: skip
    notes = [
        "Each cell: the suite's elements the population observes, where "
        + (
            f"scoring run {c.levels.run_id} judged at least one of its results"
            if c.levels is not None
            else "it maps the element and detects it at least once (no scoring run was given)"
        )
        + (
            "; a population the scoring run does not read observes none"
            if c.levels is not None
            else ""
        )
        + ". "
        + (_scored_note(c.levels.run_id, scored, models) if c.levels and scored else "")
        + "A suite's element a population does not observe neither supports nor counts "
        "against the suite there; an element below its detection limit in almost every sample "
        "(soil Ag at a 2 ppm limit, for one) leaves the suites that hold it to their other "
        "elements.",
    ]
    map_sheets.wrapped(figure, notes, x=0.03, y=bottom - 0.03, width=215, bottom=0.06, size=7.0)
    return figure


def _scored_note(run_id: str, scored: Sequence[str], models: pd.DataFrame) -> str:
    """Which models the Scoring row marks, as scoring run ``run_id`` recorded them."""

    labels = {key: model.label for key, model in _catalogue().models.items()}
    beyond = [labels.get(key, key) for key in scored if key not in set(models.model)]
    count = int(models.scored_for_licence.astype(bool).sum())
    return (
        f"Scoring: scoring run {run_id} scored {count} of these {len(models)} models for this "
        "licence, those its licence's priors name"
        + (f", and also {', '.join(beyond)} (no suite, so not listed)" if beyond else "")
        + f"; a model marked {NOT_SCORED} is listed with its suite and was not weighed for "
        "this licence. "
    )


def levels_sheet(c: _Context):
    """Every population's level drawn per element, and where the levels come from."""

    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, c.spec.project, "levels drawn", place="Surface geochemistry")
    elements = [
        element
        for element in c.spec.elements
        if any(element in set(population.values.element) for population in c.populations)
    ]
    rows: list[tuple[str, ...]] = [("Level drawn (ppm)", *elements)]
    for population in c.populations:
        mapped = set(c.elements(population))
        rows.append(
            (
                population.name,
                *(level_cell(c, population, element) if element in mapped else ""
                  for element in elements),
            )
        )  # fmt: skip
    column = min(0.065, 0.68 / max(len(elements), 1))
    bottom = sheet_tables.table(
        figure, rows, x=0.04, y=0.86, widths=(0.24, *([column] * len(elements))), size=7.0
    )
    notes = [
        _levels_note(c),
        "Two values are a rock-chip population's 75th and 90th percentiles (P75 / P90); one is a "
        "soil's fence, or its 95th percentile (P95) where its run drew none. '-' marks an element "
        "with no level, its reason in the levels table; a blank cell an element the population "
        "does not map. Levels are screening levels, not grades.",
    ]
    map_sheets.wrapped(figure, notes, x=0.04, y=bottom - 0.03, width=210, bottom=0.06, size=7.2)
    return figure


def level_cell(c: _Context, population: Population, element: str) -> str:
    drawn = drawn_levels(c, population, element)
    if drawn.source == "run":
        fence = population.fence(element)
        return map_sheets.format_value(fence) if fence is not None else map_sheets.MISSING
    if not drawn.levels:
        return map_sheets.MISSING
    if len(drawn.levels) == 1:
        name, level = drawn.levels[0]
        return map_sheets.format_value(level) + ("" if name == "fence" else f" ({name})")
    return " / ".join(map_sheets.format_value(level) for _, level in drawn.levels)


# ---- the pXRF laboratory gate ----------------------------------------------------------------
def gate_state(row: Mapping[Any, Any]) -> str:
    """An element's laboratory gate as a reader names it, from its run's gate row: screening,
    below screening or held out, marginal where its r's interval spans the gate's level,
    borrowed from another population, too few pairs, no laboratory pair, or not judged."""

    from mining_pipeline.core.geochemistry.pxrf_accuracy import BELOW_SCREENING

    if str(row.get("reason") or "") == NO_GATE:
        return "not judged (the run predates the gate)"
    r, pairs = finite_float(row.get("r")), finite_float(row.get("pairs"))
    borrowed = row.get("borrowed_from")
    taken = f", borrowed from {borrowed}" if isinstance(borrowed, str) and borrowed else ""
    if np.isnan(r):
        if not np.isnan(pairs) and pairs > 0 and not taken:
            return f"too few pairs ({pairs:.0f})"
        return ("held out" + taken) if taken else "no laboratory pair"
    passes = str(row.get("passes")).strip().casefold() == "true"
    state = (
        "screening"
        if passes
        else "below screening"
        if row.get("level") == BELOW_SCREENING
        else "held out"
    )
    marginal = str(row.get("marginal")).strip().casefold() == "true"
    return state + (", marginal" if marginal else "") + taken


def gate_fit(row: Mapping[Any, Any]) -> tuple[str, str]:
    """An element's r and its 95 % interval as the gate sheet prints them."""

    r, low, high = (finite_float(row.get(key)) for key in ("r", "r_low", "r_high"))
    if np.isnan(r):
        return map_sheets.MISSING, map_sheets.MISSING
    interval = map_sheets.MISSING if np.isnan(low) or np.isnan(high) else f"{low:.2f} to {high:.2f}"
    return f"{r:.2f}", interval


#: The gate sheet's type and columns' widths, its population's name kept to one line, and the
#: height its table may take under its title, as a fraction of the sheet's, leaving its notes
#: their room above the footer.
GATE_SIZE = 6.6
GATE_WIDTHS = (0.3, 0.06, 0.2, 0.06, 0.06, 0.1, 0.11)
GATE_ROOM = 0.68
GATE_HEADER = ("pXRF population", "Element", "State", "Pairs", "r", "95 % interval",
               "Comparisons judging")  # fmt: skip


#: What follows an r whose confidence interval spans the gate's level (the run's ``marginal``).
MARGINAL_MARK = "*"


def gate_note(c: _Context) -> str:
    """The laboratory gate as the pXRF run applied it."""

    rule = next((g["rule"] for p in c.populations if (g := p.record.get("laboratory_gate"))), None)
    if not rule:
        return "Element: whether the pXRF run uses the element (no laboratory gate is recorded)."
    return (
        "r: the correlation coefficient of the least-squares line through the pairs, fitted to "
        f"logarithms ('log') where the laboratory results span more than "
        f"{float(rule['log_transform_span']):g} times (US EPA Method 6200, section 9.7). "
        "Element: the element is used, fenced and mapped, as screening-level data, only where a "
        f"comparison with at least {int(rule['minimum_pairs'])} pairs judges it and every such "
        f"comparison reaches r {float(rule['minimum_r']):g}; otherwise it is held out (the "
        "laboratory gate of the company processing standard). Definitive level is not claimed: "
        "the equivalence test Method 6200 asks for it is not run. "
        f"{MARGINAL_MARK} marks an r whose 95 % confidence interval (Fisher's z transform) spans "
        "that level: the pairs do not settle which side of it the element lies on, and the run's "
        "gate table gives the interval."
    )


def held_out_note(population: Population, held: dict[str, str]) -> str:
    """Each held-out element with the evidence against it, briefly; the reasons in full are in
    the run's gate table."""

    gate = population.gate.set_index("element") if len(population.gate) else pd.DataFrame()
    parts = []
    for element, reason in held.items():
        row = gate.loc[element] if element in gate.index else pd.Series(dtype=object)
        r, pairs = finite_float(row.get("r")), finite_float(row.get("pairs"))
        source = row.get("borrowed_from")
        taken = f" of {source}" if isinstance(source, str) and source else ""
        if not np.isnan(r):
            parts.append(f"{element} r {r:.2f} on {pairs:.0f} pairs{taken}")
        elif not np.isnan(pairs) and pairs > 0:
            parts.append(f"{element} {pairs:.0f} pairs")
        elif reason == NO_GATE:
            parts.append(f"{element} not judged (the run predates the gate)")
        else:
            parts.append(f"{element} no laboratory pair")
    return "; ".join(parts)


def _gate_rows(c: _Context) -> list[tuple[str, ...]]:
    """Each pXRF population's package elements with their gate state, pairs, r and interval."""

    rows = []
    for population in c.populations:
        if population.gate.empty:
            continue
        gate = population.gate.set_index("element")
        for element in c.spec.elements:
            if element not in gate.index:
                continue
            row = gate.loc[element].to_dict()
            pairs = finite_float(row.get("pairs"))
            r, interval = gate_fit(row)
            judging = finite_float(row.get("judging_comparisons"))
            rows.append(
                (
                    population.name,
                    element,
                    gate_state(row),
                    map_sheets.MISSING if np.isnan(pairs) else f"{pairs:.0f}",
                    r,
                    interval,
                    map_sheets.MISSING if np.isnan(judging) else f"{judging:.0f}",
                )
            )
    return rows


def gate_pages(c: _Context) -> list[list[tuple[str, ...]]]:
    """The gate's rows as the table sets them, in sheets of as many whole rows as fit
    :data:`GATE_ROOM`; none where no population is pXRF."""

    rows = _gate_rows(c)
    if not rows:
        return []
    return sheet_tables.table_pages(
        [GATE_HEADER, *rows], widths=GATE_WIDTHS, size=GATE_SIZE, room=GATE_ROOM
    )


def gate_sheet(c: _Context, rows: Sequence[tuple[str, ...]]):
    """Each pXRF population's elements with the state its laboratory gate left them in."""

    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, c.spec.project, "the laboratory gate", place="pXRF elements")
    bottom = sheet_tables.table(figure, [GATE_HEADER, *rows], x=0.04, y=0.86, widths=GATE_WIDTHS,
                                size=GATE_SIZE)  # fmt: skip
    notes = [
        gate_note(c),
        "State: screening where every judging comparison reaches the level, below screening "
        "where one does not, marginal where the 95 % interval of r spans the level so the pairs "
        "do not settle the side (two elements either side of it, Zn at r 0.70 and Cu at 0.69, "
        "cannot be told apart); borrowed where the population takes another's verdicts; too few "
        "pairs where no comparison has enough. Only a screening element is fenced, mapped and "
        "scored; scoring counts it at the chance its r reaches the level.",
    ]
    map_sheets.wrapped(figure, notes, x=0.04, y=bottom - 0.02, width=215, bottom=0.06, size=6.8)
    return figure
