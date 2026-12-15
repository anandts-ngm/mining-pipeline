"""The drilled test's sheet of ``interpretation.deposit-maps``: the rule a hole reaches the cut
by, the cuts and the drilling read, one row per model with each AUC beside its two p-values
and interval, a sentence per model, and the places with each tested model's label and score;
and the sentence each model's own sheet gives of its test. The test itself is
``core.interpretation.deposit_map_validation``'s; nothing here computes a number."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from mining_pipeline.products import map_sheets, sheet_tables

__all__ = [
    "PAGE_FLOOR",
    "VERDICTS",
    "drilled_test_rules",
    "drilled_test_sheet",
    "drilled_test_text",
    "interval_text",
    "model_sentence",
    "p_text",
    "uncut_sentence",
]

#: The lowest a table on the test sheet reaches, in figure fractions: clear of the footer.
PAGE_FLOOR = 0.07


def _left_open(row: Mapping[str, Any]) -> str:
    places = row.get("open_places") or []
    if not places:
        return ""
    return f", {len(places)} left open and out of the test ({', '.join(places)})"


def drilled_test_text(row: Mapping[str, Any], unit: str) -> str:
    """What the drilled test found for one model and score, in a sentence or two."""

    if row.get("auc") is None:
        return f"Not tested on the drilled holes: {row.get('reason', 'no reason recorded')}."
    span = interval_text(row)
    return (
        f"Drilled test, each of the {row['places']} {unit} held out (see the test sheet): AUC "
        f"{row['auc']:.2f} over {row['reaching']} that reach the cut and {row['not_reaching']} "
        f"that do not{_left_open(row)} ({f'95 % interval {span}' if span else 'no 95 % interval'}), p "
        f"{p_text(row.get('permutation_p_value'))} against permuted labels and "
        f"{p_text(row.get('shift_p_value'))} against the map shifted. "
        f"{VERDICTS.get(row.get('verdict'), VERDICTS['undecided'])}"
    )


#: What each verdict of the drilled test (``deposit_map_validation._auc_test``) says, plainly.
VERDICTS = {
    "above chance": "Those that reach the cut score higher, more than chance explains.",
    "below chance": (
        "Those that reach the cut score lower, more than chance explains: the map points away "
        "from them."
    ),
    "undecided": (
        "Chance ranks them as well, so the test cannot decide: the drilling neither supports "
        "nor contradicts this map."
    ),
}


def p_text(value) -> str:
    """A p-value to two places, or to three below 0.01 (999 draws resolve 0.001)."""

    if value is None:
        return map_sheets.MISSING
    return f"{float(value):.3f}" if float(value) < 0.01 else f"{float(value):.2f}"


def interval_text(row: Mapping[str, Any]) -> str | None:
    """An AUC's 95 % interval as 'low to high', or ``None`` where no resample gave one."""

    low, high = row.get("interval") or [None, None]
    if low is None or high is None:
        return None
    return f"{float(low):.2f} to {float(high):.2f}"


def drilled_test_sheet(context):
    """The sheet of each map's test on the drilled holes, or of why the maps were not tested
    (``context`` as ``products.deposit_maps`` draws its sheets with)."""

    from mining_pipeline.core.interpretation.deposit_map_validation import SCORES

    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, context["project"], "The maps against the drilled holes")
    validation = context["validation"]
    results = validation.get("results", [])
    if not results:
        map_sheets.wrapped(
            figure, [f"Not yet tested on drilled holes: {context['validation_reason']}."],
            x=0.04, y=0.85, width=150, bottom=0.07, size=8,
        )  # fmt: skip
        return figure
    label = context["compiled"].model.hypotheses
    unit = validation.get("unit", "holes")
    y = _notes_down(figure, drilled_test_rules(context), x=0.04, y=0.86, width=200, size=6.8)
    by_model: dict[str, dict[str, Mapping[str, Any]]] = {}
    for row in results:
        by_model.setdefault(row["model"], {})[row["score"]] = row
    rows = [[
        "Model", f"{unit.capitalize()} that reach the cut", f"{unit.capitalize()} that do not",
        "AUC against the other models", "p, labels permuted", "p, map shifted", "95 % interval",
        "AUC against barren ground", "p, labels permuted", "p, map shifted", "95 % interval",
    ]]  # fmt: skip
    for model, scored in by_model.items():
        first = next(iter(scored.values()))
        cut = bool(first.get("elements"))
        cells = [
            label[model]["label"],
            str(first["reaching"]) if cut else map_sheets.MISSING,
            str(first["not_reaching"]) if cut else map_sheets.MISSING,
        ]
        for name in SCORES:
            row = scored.get(name, {})
            if row.get("auc") is None:
                cells += ["not tested", *[map_sheets.MISSING] * 3]
                continue
            cells += [
                f"{row['auc']:.2f}", p_text(row.get("permutation_p_value")),
                p_text(row.get("shift_p_value")), interval_text(row) or map_sheets.MISSING,
            ]  # fmt: skip
        rows.append(cells)
    y = sheet_tables.table(
        figure, rows, x=0.04, y=y - 0.005,
        widths=(0.255, 0.07, 0.075, 0.075, 0.055, 0.055, 0.07, 0.075, 0.055, 0.055, 0.07), size=6.8,
    )  # fmt: skip
    uncut = [model for model, scored in by_model.items()
             if not next(iter(scored.values())).get("elements")]  # fmt: skip
    sentences = [
        model_sentence(label[model]["label"], scored, unit)
        for model, scored in by_model.items()
        if model not in uncut
    ]
    if uncut:
        sentences.append(uncut_sentence(context, uncut))
    one = unit.removesuffix("s")
    sentences.append(
        f"Each {one} is scored by the mean of a model's map over its scored composites; the "
        f"map fits nothing on the holes. AUC: how often a {one} that reaches "
        f"the cut scores above one that does not (0.5 is chance, ties count half); its 95 % "
        f"interval resamples whole {unit}. p: the share of {validation.get('draws')} references "
        f"doing at least as well, the {unit}' labels permuted among them and the map shifted on "
        f"a torus off them; the test decides where both fall to "
        f"{validation.get('significance', 0.05):g} or below on the same side."
    )
    y = _notes_down(figure, sentences, x=0.04, y=y - 0.012, width=200, size=6.6)
    _place_table(figure, context, by_model, y=y - 0.005)
    return figure


def _notes_down(figure, notes: Sequence[str], *, x: float, y: float, width: int,
                size: float) -> float:  # fmt: skip
    """``notes`` from ``y`` down, wrapped to ``width`` characters, half a line apart, as
    ``map_sheets.wrapped`` sets them; returns the ``y`` below the last."""

    step = size * 1.45 / (map_sheets.SHEET_SIZE_IN[1] * 72)
    for note in notes:
        for line in map_sheets.wrap_note(note, width):
            figure.text(x, y, line, fontsize=size, va="top", color="#222222")
            y -= step
        y -= step * 0.5
    return y


def drilled_test_rules(context) -> list[str]:
    """The test sheet's opening notes: what reaching the cut means, the cuts, the drilling read
    and the holes counted as one place."""

    validation, drilling = context["validation"], context["drilling"]
    cuts = drilling.get("cuts") or {}
    depth = drilling.get("depth_m") or list(context["depth"])
    minimum = float(validation.get("minimum_intersection_m") or 0.0)
    rules = [
        f"A hole reaches the cut for a model where {validation.get('rule')}, between "
        f"{depth[0]:g} and {depth[1]:g} m below its collar (the depth the maps' geophysical "
        "evidence reads). Cuts: "
        + ", ".join(f"{element} {item['ppm']:g} ppm" for element, item in cuts.items())
        + ". This says only that core pXRF read the metal above a background fence; it is not "
        "an assayed intercept and implies no grade or tonnage (JORC Code)."
        + (f" {validation['open_rule']}" if validation.get("open_rule") else "")
    ]
    if drilling.get("read"):
        length = drilling.get("composite_m")

        def count(key: str) -> str:
            value = drilling.get(key)
            return f"{value:,}" if isinstance(value, int) else str(value)

        line = (
            f"Drilling: {drilling.get('run')}, {count('holes_with_intervals')} holes with "
            f"{count('intervals')} {f'{length:g} m ' if length else ''}composites of core "
            f"pXRF in that depth on the {drilling.get('reference_scale')} scale, made as the drill "
            f"calculation composites its analyses; {count('intervals_reaching_cut')} of "
            "them reach a cut"
        )
        if minimum > 0:
            line += (
                f", {count('intervals_in_intersections')} of them in runs of at least "
                f"{minimum:g} m without a break"
            )
        rules.append(f"{line}. {drilling.get('basis') or ''}".strip())
    places = validation.get("places", [])
    merged = [row["place"] for row in places if len(row["holes"]) > 1]
    if merged:
        rules.append(
            "Holes whose scored composites lie mostly in the same cells of the map (at least "
            f"{validation.get('place_overlap', 0.5):.0%} of each one's score) count as one "
            f"place, scored once and reaching the cut where any of them does: "
            f"{'; '.join(merged)}. The {sum(len(row['holes']) for row in places)} holes are "
            f"{len(places)} places."
        )
    return rules


def uncut_sentence(context, models: Sequence[str]) -> str:
    """One sentence for every model none of whose commodities has a declared cut, naming each
    model's commodities, rather than a sentence each that repeats the cuts."""

    compiled = context["compiled"]
    label = compiled.model.hypotheses
    named = "; ".join(
        f"{label[model]['label']}, with {', '.join(compiled.catalogue.models[model].commodities)}"
        for model in models
    )
    cuts = ", ".join(context["drilling"].get("cuts") or {})
    return (
        f"Not tested, since no cut is declared for any of their commodities: {named}. Cuts are "
        f"declared for {cuts}."
    )


def model_sentence(name: str, scored: Mapping[str, Mapping[str, Any]], unit: str) -> str:
    """One model's result in words: why it is not tested, or its AUCs with their p-values and
    what they decide."""

    first = next(iter(scored.values()))
    if first.get("auc") is None:
        return f"{name} is not tested: {first.get('reason', 'no reason recorded')}."
    parts = []
    for score, title in (("against_others", "against the other models"),
                         ("against_barren", "against barren ground")):  # fmt: skip
        row = scored.get(score)
        if row is not None and row.get("auc") is not None:
            parts.append(
                f"AUC {row['auc']:.2f} {title} (p {p_text(row.get('permutation_p_value'))} and "
                f"{p_text(row.get('shift_p_value'))})"
            )
    verdicts = {row.get("verdict", "undecided") for row in scored.values()}
    verdict = verdicts.pop() if len(verdicts) == 1 else "undecided"
    return (
        f"{name}: {' and '.join(parts)} over {first['reaching']} {unit} that reach the cut and "
        f"{first['not_reaching']} that do not. {VERDICTS.get(verdict, VERDICTS['undecided'])}"
    )


def _place_table(figure, context, by_model, *, y: float) -> None:
    """Each place's holes, composites scored and, per model with a cut, whether it reaches the
    cut and its map's score against the other models, as many as the sheet holds."""

    validation = context["validation"]
    places = validation.get("places", [])
    models = [model for model, scored in by_model.items()
              if next(iter(scored.values())).get("elements")]  # fmt: skip
    if not places or not models:
        return
    label = context["compiled"].model.hypotheses
    unit = validation.get("unit", "holes")
    rows = [[
        unit.removesuffix("s").capitalize(), "Composites scored",
        *(f"{label[model]['label']}: reaches the cut; log10 support ratio against the others"
          for model in models),
    ]]  # fmt: skip
    for place in places:
        cells = [place["place"], str(place["intervals_scored"])]
        for model in models:
            reached = place.get(f"reaches:{model}")
            word = map_sheets.MISSING if reached is None else ("reaches" if reached else "does not")
            cells.append(f"{word}; {place[f'against_others:{model}']:+.2f}")
        rows.append(cells)
    size = 6.4
    widths = (0.14, 0.07, *([min(0.2, 0.72 / len(models))] * len(models)))
    # A line is kept under the table for the word on the places it leaves out.
    room = y - PAGE_FLOOR - sheet_tables.table_line(size)
    heading = sheet_tables.table_rows(rows[:1], widths=widths, size=size)
    shown = sheet_tables.table_pages(rows, widths=widths, size=size, room=room)[0]
    if shown and sheet_tables.table_height([*heading, shown[0]], size=size) > room:
        shown = []
    bottom = sheet_tables.table(figure, [*heading, *shown], x=0.04, y=y, widths=widths, size=size)
    if len(rows) - 1 > len(shown):
        figure.text(
            0.04, bottom, f"and {len(rows) - 1 - len(shown)} more {unit} in the drilled test's "
            "table that comes with the package", fontsize=size, va="top", style="italic",
        )  # fmt: skip
