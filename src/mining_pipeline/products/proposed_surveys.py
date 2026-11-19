"""The surveys finished drill calculations valued, drawn on the ground of a licence's 3-D view.

``interpretation.scene`` draws each ``drilling.calculate`` run's surveyed options
(``06_designs/Survey_Options.csv``, written by ``engine.workflows.drill_surveys``): over every
ground that came close to a target, the best IP line, magnetic infill and soil infill, as ground
lines draped on the view's terrain. An IP line is drawn as its line, magnetic infill as its new
walked lines and soil infill as its block's outline, each in its kind's colour of
``color_ramps.PROPOSED_SURVEY_COLOURS`` and a legend entry of its own, in one layer per area
holding the survey's first point, as the proposed trenches are. A run that designed no hole
still draws its surveys, which is what they are for. Nothing is recalculated.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pandas as pd

__all__ = ["PROPOSED_SURVEY_NOTE", "SURVEY_LAYER", "proposed_surveys", "survey_layers"]

#: The name of the view's layer of proposed surveys, in its tree and legend.
SURVEY_LAYER = "Proposed surveys"
#: The note behind About where the view draws proposed surveys.
PROPOSED_SURVEY_NOTE = (
    "Proposed surveys are the surveys the drill calculations valued over ground that came close "
    "to a target: over each such ground, the best extra IP line, magnetic infill and soil infill, "
    "each labelled with its id and drawn in its kind's colour (maroon an IP line, jade the new "
    "walked lines of magnetic infill, salmon the outline of soil infill). Each is valued by the "
    "chance that it would change where and whether to drill: what it would read is drawn "
    "through its source's reliability on each plausible model, the models are re-weighted by "
    "the result and the target volumes are decided again. A proposed survey is not a surveyed "
    "one, and its chances are predictions over the calculation's plausible models."
)
#: The values of a survey its details show, as its run records them.
DETAIL_COLUMNS = (
    "survey_id",
    "kind",
    "focus_id",
    "focus_status",
    "amount",
    "unit",
    "p_focus_changes",
    "p_focus_target_after",
    "focus_peak_now",
    "information_gain_nats",
    "survey_cost_usd",
    "value_of_information_usd",
)


def _best(designs: Path) -> pd.DataFrame:
    """A run's best survey of each kind over each ground; none where it valued none, or was made
    before surveys were valued."""

    path = designs / "Survey_Options.csv"
    if not path.is_file():
        return pd.DataFrame()
    try:
        table = pd.read_csv(path, dtype={"survey_id": str, "focus_id": str})
    except pd.errors.EmptyDataError:
        return pd.DataFrame()
    if table.empty:
        return table
    return table[table["option_rank"] == 1].reset_index(drop=True)


def _value(value: Any) -> Any:
    if isinstance(value, float):
        return round(value, 3)
    return value.item() if hasattr(value, "item") else value


def _lines(row: dict) -> list:
    """The ground lines a survey is drawn as: an IP line, the new infill lines, or the soil
    infill's block outline."""

    from shapely import wkt

    if row["kind"] == "soil":
        block = wkt.loads(str(row["block_wkt"]))
        return [part.exterior for part in getattr(block, "geoms", [block])]
    geometry = wkt.loads(str(row["geometry_wkt"]))
    return list(getattr(geometry, "geoms", [geometry]))


def _place(folder: Path, run_id: str) -> str:
    """The place a drill run calculated, as its specification names its project after the
    licence ("Nudengiin Khar - Altan Jim" gives "Altan Jim"), else the run's id."""

    import json

    try:
        project = json.loads((folder / "Operation_Native_Spec.json").read_text(encoding="utf-8"))[
            "project"
        ]
    except OSError, ValueError, KeyError, TypeError:
        return run_id
    text = str(project).strip()
    return text.rsplit(" - ", 1)[-1].strip() or run_id


def proposed_surveys(
    drill_runs: Sequence[Path],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The best survey of each kind over each ground of every run in ``drill_runs`` (scientific
    folders of ``drilling.calculate`` runs), each with its lines, colour and values, and what
    each run drew. Each survey is labelled by its id; `survey_layers` tells apart the surveys of
    one area's layer that share an id."""

    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.sheet_package import run_folder

    surveys: list[dict[str, Any]] = []
    runs: list[dict[str, Any]] = []
    for path in drill_runs:
        folder, run_id = run_folder(Path(path), "drilling.calculate", "Operation_Native_Spec.json")
        best = _best(folder / "06_designs")
        place = _place(folder, run_id)
        runs.append({"run": run_id, "drawn": best["survey_id"].tolist() if len(best) else []})
        for row in best.to_dict("records"):
            surveys.append(
                {
                    "id": str(row["survey_id"]),
                    "run": run_id,
                    "place": place,
                    "lines": _lines(row),
                    "colour": list(
                        color_ramps.hex_to_rgb(color_ramps.PROPOSED_SURVEY_COLOURS[row["kind"]])
                    ),
                    "row": row,
                }
            )
    for survey in surveys:
        survey["label"] = survey["id"]
    return surveys, runs


def survey_layers(surveys: Sequence[dict[str, Any]], areas) -> list[dict[str, Any]]:
    """The surveys as one ground layer per area holding their first points (the surveys no
    area holds share one), each survey a class of its own in its kind's colour, opened shown."""

    from shapely.geometry import Point

    from mining_pipeline.products.licence_scene import layer_area

    groups: dict[str | None, list[dict[str, Any]]] = {}
    for survey in surveys:
        start = Point(survey["lines"][0].coords[0])
        groups.setdefault(layer_area(areas, start=start), []).append(survey)
    layers = []
    for area, group in groups.items():
        # Every drill run numbers its grounds from F01, so the same id comes up in every area;
        # each area's surveys are a layer of their own, so a label needs telling apart only where
        # two surveys of one layer share an id (surveys no area holds share the licence-wide
        # layer), and then by the place its run calculated, its run's id only where two runs of one place
        # share it.
        shared = Counter(survey["id"] for survey in group)
        placed = Counter((survey["id"], survey["place"]) for survey in group)
        for survey in group:
            if shared[survey["id"]] == 1:
                survey["label"] = survey["id"]
            elif placed[(survey["id"], survey["place"])] == 1:
                survey["label"] = f"{survey['id']} ({survey['place']})"
            else:
                survey["label"] = f"{survey['id']} ({survey['run']})"
        layer: dict[str, Any] = {
            "name": SURVEY_LAYER,
            "title": SURVEY_LAYER,
            "role": "interpretation",
            "category": "drilling",
            "classes": [],
            "rings": [],
            "visible_default": True,
        }
        for survey in group:
            key = f"{survey['run']}:{survey['id']}"
            row = survey["row"]
            layer["classes"].append(
                {"key": key, "label": survey["label"], "colour": survey["colour"], "count": 1}
            )
            attributes = {
                "drill_run": survey["run"],
                **{
                    name: _value(row[name])
                    for name in DETAIL_COLUMNS
                    if name in row and not pd.isna(row[name])
                },
            }
            # Infill is drawn as several lines; only the middle one carries the label, so the
            # view names each survey once.
            middle = len(survey["lines"]) // 2
            for k, line in enumerate(survey["lines"]):
                ring = {
                    "pts": [[float(x), float(y)] for x, y, *_ in line.coords],
                    "cls": key,
                    "title": f"{survey['id']}; run {survey['run']}",
                    "attributes": attributes,
                }
                if k == middle:
                    ring["label"] = survey["label"]
                layer["rings"].append(ring)
        if area is not None:
            layer["area"] = area
        layers.append(layer)
    return layers
