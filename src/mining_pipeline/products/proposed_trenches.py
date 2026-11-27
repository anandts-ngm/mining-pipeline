"""The trenches finished drill calculations designed, drawn on the ground of a licence's 3-D view.

``interpretation.scene`` draws each ``drilling.calculate`` run's programme trenches, the best
trench of each ground that reaches the surface (``06_designs/Trench_Designs.csv``, rows with
``programme`` true, written by ``engine.workflows.drill_trenches``), as ground ribbons draped on
the view's terrain: one outline layer per area holding the trenches' first points, each trench a
class of its own in one colour of ``color_ramps.PROPOSED_TRENCH_COLOURS``, taken in its run's
programme order. Each carries its record (``proposed_trench``): the ground it tests and its kind
(a target volume, a near miss or a shared surface anomaly, the last two not targets), how it is
dug, its volume, samples, cost and what it would settle, which its details show. A run that
designed no hole still draws its trenches. Nothing is recalculated: every value is the run's.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pandas as pd

__all__ = ["PROPOSED_TRENCH_NOTE", "TRENCH_LAYER", "proposed_trenches", "trench_layers"]

#: The name of the view's layer of proposed trenches, in its tree and legend.
TRENCH_LAYER = "Proposed trenches"
#: The note behind About where the view draws proposed trenches.
PROPOSED_TRENCH_NOTE = (
    "Proposed trenches are the programme trenches the drill calculations designed, one for each "
    "ground that reaches the surface: a target volume, a near miss (its id carries NM; ground "
    "that came near a target without becoming one, a near miss too shallow for a hole among "
    "them) or a shared surface anomaly (SA; shallow ground where at least two kinds of surface "
    "evidence argue for a target). Near misses and shared anomalies are not targets. Each is a "
    "straight planned line on the ground from end to end, in one colour of its own and labelled "
    "with its id, laid across the strike of the structure near it where one is known, and dug "
    "as the terrain allows: a trench on gentle ground, a stepped trench on steeper ground, pits "
    "where it is too steep for a trench, nothing where it is too steep for pits. The calculation "
    "ranks the trenches by what they would settle, the information their channel samples would "
    "give about its competing interpretations, and its details give each one's volume to dig, "
    "channel samples and, where prices are declared, cost. A planned trench is not a dug one, "
    "and its target metres are predictions over the calculation's plausible models."
)
#: What a trench's details show, as its run records it.
RECORD_COLUMNS = (
    "design_id", "region_id", "ground_kind", "programme_rank", "length_m", "azimuth_deg",
    "strike_deg", "strike_source", "angle_to_strike_deg", "trench_m", "stepped_m", "pits",
    "undug_m", "shortened_m", "volume_m3", "samples", "cost_usd", "information_gain_nats",
    "information_gain_se_nats", "expected_target_m", "target_m_p10", "target_m_p90",
    "crossing_fraction", "slope_max_deg",
)  # fmt: skip
#: The values of a trench its details show, as its run records them.
DETAIL_COLUMNS = (
    "trench_id",
    "region_id",
    "length_m",
    "azimuth_deg",
    "expected_target_m",
    "target_m_p10",
    "target_m_p50",
    "target_m_p90",
    "expected_target_m_per_m",
    "regions_crossed",
    "slope_max_deg",
)


def _programme(designs: Path) -> pd.DataFrame:
    """A run's programme trenches in their programme order; none where it designed none, or was
    made before trenches were designed."""

    path = designs / "Trench_Designs.csv"
    if not path.is_file():
        return pd.DataFrame()
    table = pd.read_csv(path, dtype={"trench_id": str, "design_id": str})
    if table.empty:
        return table
    chosen = table[table["programme"].astype(str).str.lower().eq("true")]
    return chosen.sort_values("programme_rank", kind="stable").reset_index(drop=True)


def _value(value: Any) -> Any:
    if isinstance(value, float):
        return round(value, 1)
    return value.item() if hasattr(value, "item") else value


def _grounds(designs: Path) -> dict[str, dict[str, Any]]:
    """Each trenched ground's record (``Trench_Grounds.csv``) by its id; none for a run made
    before it was written."""

    path = designs / "Trench_Grounds.csv"
    if not path.is_file():
        return {}
    try:
        table = pd.read_csv(path, dtype={"ground_id": str})
    except pd.errors.EmptyDataError:
        return {}
    return {
        str(row["ground_id"]): {str(key): value for key, value in row.items()}
        for row in table.to_dict("records")
    }


def _record(row: dict, ground: dict[str, Any], run_id: str, drawn: int) -> dict:
    """A trench's details as the view shows them: its run's values, NaN as null, the agreeing
    evidence of a shared anomaly and the persistence of its ground within reach."""

    def plain(value):
        if value is None or (isinstance(value, float) and value != value):
            return None
        return value.item() if hasattr(value, "item") else value

    record = {name: plain(row.get(name)) for name in RECORD_COLUMNS}
    record["ground_kind"] = record["ground_kind"] or "target"
    families = ground.get("families")
    return {
        "id": str(row["trench_id"]),
        "run": run_id,
        "drawn": drawn,
        **record,
        "families": [f for f in str(families).split("; ") if f]
        if isinstance(families, str)
        else [],
        "persistence_max_in_reach": plain(ground.get("persistence_max_in_reach")),
    }


def proposed_trenches(
    drill_runs: Sequence[Path],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The programme trenches of every run in ``drill_runs`` (scientific folders of
    ``drilling.calculate`` runs), each with its line, colour and values, and what each run drew.

    Two runs whose trenches share an id are told apart by their run's id beside it."""

    from shapely.geometry import LineString

    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.sheet_package import run_folder

    trenches: list[dict[str, Any]] = []
    runs: list[dict[str, Any]] = []
    for path in drill_runs:
        folder, run_id = run_folder(Path(path), "drilling.calculate", "Operation_Native_Spec.json")
        programme = _programme(folder / "06_designs")
        grounds = _grounds(folder / "06_designs")
        runs.append(
            {"run": run_id, "drawn": programme["trench_id"].tolist() if len(programme) else []}
        )
        for rank, row in enumerate(programme.to_dict("records")):
            colour = color_ramps.PROPOSED_TRENCH_COLOURS[
                rank % len(color_ramps.PROPOSED_TRENCH_COLOURS)
            ]
            trenches.append(
                {
                    "id": str(row["trench_id"]),
                    "run": run_id,
                    "geometry": LineString(
                        [
                            (float(row["start_easting"]), float(row["start_northing"])),
                            (float(row["end_easting"]), float(row["end_northing"])),
                        ]
                    ),
                    "colour": list(color_ramps.hex_to_rgb(colour)),
                    "row": row,
                    "record": _record(
                        row, grounds.get(str(row["region_id"]), {}), run_id, len(programme)
                    ),
                }
            )
    ids = Counter(trench["id"] for trench in trenches)
    for trench in trenches:
        trench["label"] = (
            trench["id"] if ids[trench["id"]] == 1 else f"{trench['id']} · {trench['run']}"
        )
    return trenches, runs


def trench_layers(trenches: Sequence[dict[str, Any]], areas) -> list[dict[str, Any]]:
    """The trenches as one ground layer per area holding their first points (the trenches no
    area holds share one), each trench a class of its own in its colour, opened shown and named
    at its first point whatever its size on the screen (``label_role``)."""

    from shapely.geometry import Point

    from mining_pipeline.products.licence_scene import layer_area

    groups: dict[str | None, list[dict[str, Any]]] = {}
    for trench in trenches:
        start = Point(trench["geometry"].coords[0])
        groups.setdefault(layer_area(areas, start=start), []).append(trench)
    layers = []
    for area, group in groups.items():
        layer: dict[str, Any] = {
            "name": TRENCH_LAYER,
            "title": TRENCH_LAYER,
            "role": "interpretation",
            "category": "drilling",
            "label_role": "trench",
            "classes": [],
            "rings": [],
            "visible_default": True,
        }
        for trench in group:
            key = f"{trench['run']}:{trench['id']}"
            row = trench["row"]
            layer["classes"].append(
                {"key": key, "label": trench["label"], "colour": trench["colour"], "count": 1}
            )
            layer["rings"].append(
                {
                    "pts": [[float(x), float(y)] for x, y in trench["geometry"].coords],
                    "cls": key,
                    "label": trench["label"],
                    "title": (
                        f"{trench['id']}, {float(row['length_m']):.0f} m at azimuth "
                        f"{float(row['azimuth_deg']):.0f}; run {trench['run']}"
                    ),
                    "proposed_trench": trench["record"],
                    "attributes": {
                        "drill_run": trench["run"],
                        **{
                            name: _value(row[name])
                            for name in DETAIL_COLUMNS
                            if name in row and not pd.isna(row[name])
                        },
                    },
                }
            )
        if area is not None:
            layer["area"] = area
        layers.append(layer)
    return layers
