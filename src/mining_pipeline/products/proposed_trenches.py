"""The trenches finished drill calculations designed, cut into the ground of a licence's 3-D view.

``interpretation.scene`` draws each ``drilling.calculate`` run's programme trenches, the best
trench of each ground that reaches the surface (``06_designs/Trench_Designs.csv``, rows with
``programme`` true, written by ``engine.workflows.drill_trenches``), as channels cut into the
ground the page draws, as a dug trench is (``dug_trenches.cut_channel``), at the dimensions its
design states (:func:`trench_channels`, :func:`dimensions`): each stretch dug as a trench a
channel to the run's reach, its floor level and the run's width, its walls upright for their
lowest 1.52 m and sloped above that at the run's wall slope; each stretch dug as a stepped trench
the same channel in level benches (``BENCH_M``) with an upright riser between them; each pit a
square pit of the run's pit size; and the stretches of the line dug neither way (too steep for a
pit, or between pits) left as ground. Walls and floor are one colour,
``color_ramps.PROPOSED_TRENCH_COLOUR``, rimmed in it, so a planned trench never reads as a dug and
logged one. Each carries its record (``proposed``): the ground it tests and its kind (a target
volume, a near miss or a shared surface anomaly, the last two not targets), how it is dug, its
dimensions, volume, samples, cost and what it would settle, which its details show. A run that
designed no hole still draws its trenches. Nothing is recalculated: every value is the run's.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.renamed_keys import read_record, read_table
from mining_pipeline.core.datasets.values import optional_finite
from mining_pipeline.core.drilling.field_ids import field_id
from mining_pipeline.core.interpretation.deposit_bands import band_bounds

__all__ = [
    "BENCH_M",
    "PROPOSED_TRENCH_NOTE",
    "TRENCH_LAYER",
    "dimensions",
    "proposed_trenches",
    "trench_channels",
]

#: The heading the view's tree and legend list the proposed trenches under.
TRENCH_LAYER = "Proposed trenches"
#: The length of the level benches the view draws a stepped trench in. A judgement, not the
#: design's: the design records only which of a trench's dug stretches are stepped, not its
#: benches; 5 m is room for an excavator to stand on one bench and dig the next.
BENCH_M = 5.0
#: The note behind About where the view draws proposed trenches, the bound a deposit body glows
#: from filled in from ``deposit_bands`` (``band_bounds``).
PROPOSED_TRENCH_NOTE = (
    "Proposed trenches are the programme trenches the drill calculations designed across each "
    "ground that reaches the surface: a target volume, a near miss (its id carries NM; ground "
    "that came near a target without becoming one, trenched whether or not a hole is also "
    "proposed into it), a shared surface anomaly (SA; shallow ground where at least two kinds "
    "of surface "
    "evidence argue for a target) or a deposit-hypothesis body that glows and comes within a "
    "trench's depth of the ground (DB; its leading deposit model's weighted support ratio against barren "
    "ground at least {positive_from}, trenched whether or not a hole is also proposed through "
    "it). Near misses, shared anomalies and deposit bodies are not targets. Each is laid "
    "as a straight line across the strike of the structure near it where one is known, and dug "
    "as the terrain allows: a trench on gentle ground, a stepped trench on steeper ground, pits "
    "where it is too steep for a trench, nothing where it is too steep for pits. A ground whose "
    "strike is known may have several, laid parallel along it at the spacing of the stage of work "
    "while each adds enough to what the ones chosen before it tell; they are named after the "
    "first, with -2, -3 and so on in their order along the strike, and together test whether the "
    "ground continues along strike. The view cuts "
    "each into the ground as its design states it, in one brown, labelled with its id: every "
    "stretch dug as a trench a channel to the design's depth, its floor level and the design's "
    "width, its walls upright for their lowest 1.52 m and sloped above that as the design slopes "
    f"them; every stretch dug as a stepped trench the same channel in level benches {BENCH_M:g} m "
    "long with an upright step between them; every pit a square pit of the design's size; and "
    "the stretches dug neither way left as ground. Far off, where a channel is too narrow to "
    "see, a line along it in the same brown keeps its dug stretches in sight, ticked across at each "
    "bench and squared at each pit, over a wider band in a deposit body's colour where it opens "
    "that body. Hiding a trench gives the ground back. The calculation ranks the trenches by what they "
    "would settle, the information their channel samples would give about its competing "
    "interpretations, and its details give each one's dimensions, volume to dig, channel "
    "samples and, where prices are declared, cost. A deposit-body trench is proposed for what its "
    "channel samples would tell about its body's deposit models; where a hole-value run has "
    "valued it, its details give its class and value at the run's base rate of record and at "
    "each published base rate, and its cost, as a deposit-body hole's do. A planned trench is "
    "not a dug one: the brown "
    "channel is a plan, not a logged wall, and its target metres are predictions over the "
    "calculation's plausible models."
).format_map(band_bounds())
#: What a trench's details show, as its run records it.
RECORD_COLUMNS = (
    "design_id", "region_id", "ground_kind", "programme_rank", "length_m", "azimuth_deg",
    "strike_deg", "strike_source", "angle_to_strike_deg", "trench_m", "stepped_m", "pits",
    "undug_m", "shortened_m", "volume_m3", "samples", "cost_usd", "information_gain_nats",
    "information_gain_se_nats", "expected_target_m", "target_m_p10", "target_m_p90",
    "crossing_fraction", "slope_max_deg", "site_flag", "route_length_m", "ground_trench",
    "along_strike_m", "added_information_nats", "added_information_se_nats",
)  # fmt: skip
#: What a deposit-body trench's details show beside them: its body, from its run, and where a
#: hole-value run valued it, its value, class and the base rate they are taken at.
BODY_COLUMNS = (
    "body_target", "body_id", "body_model_label", "body_support_ratio", "body_band", "body_flag",
    "body_area_rank", "body_area_ranked", "body_m", "body_hole",
)  # fmt: skip
VALUE_COLUMNS = ("trench_class", "value_of_information_usd", "net_value_of_information_usd")


def _programme(designs: Path) -> pd.DataFrame:
    """A run's programme trenches in their programme order; none where it designed none, or was
    made before trenches were designed."""

    path = designs / "Trench_Designs.csv"
    if not path.is_file():
        return pd.DataFrame()
    table = read_table(path, dtype={"trench_id": str, "design_id": str})
    if table.empty:
        return table
    chosen = table[table["programme"].astype(str).str.lower().eq("true")]
    return chosen.sort_values("programme_rank", kind="stable").reset_index(drop=True)


def _grounds(designs: Path) -> dict[str, dict[str, Any]]:
    """Each trenched ground's record (``Trench_Grounds.csv``) by its id; none for a run made
    before it was written."""

    path = designs / "Trench_Grounds.csv"
    if not path.is_file():
        return {}
    try:
        table = read_table(path, dtype={"ground_id": str})
    except pd.errors.EmptyDataError:
        return {}
    return {
        str(row["ground_id"]): {str(key): value for key, value in row.items()}
        for row in table.to_dict("records")
    }


def _trench_record(designs: Path) -> dict[str, Any]:
    """What the run's designs stage recorded of its trench search (``Designs_Summary.json``'s
    ``trenches``); empty where it recorded none."""

    path = designs / "Designs_Summary.json"
    if not path.is_file():
        return {}
    return read_record(path).get("trenches") or {}


def recorded_settings(record: dict[str, Any]) -> tuple[dict[str, float], str]:
    """The trench search's dimensions the run recorded (its trench ``record``'s ``settings``)
    and where they came from; the standard's defaults (``TrenchSearch``) where it recorded
    none."""

    from mining_pipeline.core.drilling.trench_settings import TrenchSearch

    keys = ("reach_m", "width_m", "wall_slope_h_per_v", "pit_width_m", "pit_depth_m")
    default = TrenchSearch()
    recorded = record.get("settings") or {}
    values = {key: optional_finite(recorded.get(key)) for key in keys}
    if all(value is not None for value in values.values()):
        return {key: float(value) for key, value in values.items() if value is not None}, (
            "the run's trench settings"
        )
    return {key: float(getattr(default, key)) for key in keys}, (
        "the standard's trench defaults: the run recorded no trench settings"
    )


def dimensions(row: dict, settings: dict[str, float], source: str) -> dict[str, Any]:
    """A programme trench's channel as the view draws it: dug to its ``reach_m`` (the row's,
    else the run's), its floor level and the run's ``width_m`` wide (``floor_width_m``), its
    walls upright for their lowest ``vertical_wall_m`` and sloped ``wall_slope_h_per_v`` above
    that up to the ground, so ``top_width_m`` wide at the ground; each pit ``pit_width_m`` square
    and ``pit_depth_m`` deep, its walls upright.

    The walls are upright for the lowest 1.52 m (``PROTECTIVE_DEPTH_M``), so a trench no deeper
    than that is a rectangle in section and a deeper one is sloped above it: 3.96 m wide at the
    ground at the 3 m reach, 1 m floor and walls 1 to 1. That is this function's reading of the
    owner's request of 8 December 2026, walls vertical up to 1.52 m deep and sloped where deeper,
    and it is read here alone, so another reading changes only this function. It is a picture,
    not an excavation design: the shape resembles a sloped excavation with a vertically sided
    lower portion (US OSHA 29 CFR 1926 Subpart P, Appendix B), which that appendix allows in
    Type B ground only shielded or supported to 18 inches above the vertical side, and nothing
    here assesses the ground. The section drawn (:func:`drawn_section_m2`, 5.19 m2 a metre at
    those dimensions) differs from the one the design's volume is costed with
    (``TrenchSearch.section_m2``, sloped over the whole depth: 12 m2); neither bounds the
    other's ground."""

    from mining_pipeline.core.drilling.trench_settings import PROTECTIVE_DEPTH_M

    depth = optional_finite(row.get("reach_m")) or settings["reach_m"]
    slope = settings["wall_slope_h_per_v"] if depth > PROTECTIVE_DEPTH_M else 0.0
    vertical = min(depth, PROTECTIVE_DEPTH_M)
    floor = settings["width_m"]
    return {
        "depth_m": depth,
        "floor_width_m": floor,
        "vertical_wall_m": vertical,
        "wall_slope_h_per_v": slope,
        "top_width_m": floor + 2.0 * slope * (depth - vertical),
        "pit_width_m": settings["pit_width_m"],
        "pit_depth_m": settings["pit_depth_m"],
        "source": source,
    }


def drawn_section_m2(shape: dict[str, Any]) -> float:
    """The cross-section, in m2 a metre, of the channel :func:`dimensions` draws: its floor width
    over its depth, and the two sloped walls above the upright ones."""

    sloped = shape["depth_m"] - shape["vertical_wall_m"]
    return shape["floor_width_m"] * shape["depth_m"] + shape["wall_slope_h_per_v"] * sloped**2


def _plain(value):
    if value is None or (isinstance(value, float) and value != value):
        return None
    return value.item() if hasattr(value, "item") else value


def _body(row: dict, valued: dict | None, values) -> dict[str, Any]:
    """A deposit-body trench's body and, where a hole-value run valued it (``valued``, its row of
    ``Trench_Values.csv``, ``values`` the run), its value and class at the run's base rate of
    record and at each base rate; nothing for another kind."""

    if row.get("ground_kind") != "deposit body":
        return {}
    found = {name: _plain(row.get(name)) for name in BODY_COLUMNS}
    found["body_hole"] = found["body_hole"] or None
    from mining_pipeline.products.hole_value import at_base_rates

    if valued is None:
        return (
            found
            | dict.fromkeys(VALUE_COLUMNS)
            | {"value_run": None, "base_rate": None, "at_base_rates": []}
        )
    return (
        found
        | {name: _plain(valued.get(name)) for name in VALUE_COLUMNS}
        | {
            "value_run": values.run_id,
            "base_rate": values.facts.get("base_rate"),
            "at_base_rates": at_base_rates(valued, "trench_class"),
        }
    )


def _record(row: dict, ground: dict[str, Any], run_id: str, drawn: int, size: dict,
            body: dict | None = None, *, footnote: str | None = None) -> dict:  # fmt: skip
    """A trench's details as the view shows them: its run's values, NaN as null, the agreeing
    evidence of a shared anomaly, its ground's programme trenches in their order along its
    strike (``ground_trenches``) and the first of them, the persistence of its ground within
    reach, its channel's dimensions, for a deposit-body trench its body, value and class
    (``body``), and where no vehicle reaches it its site flag and the footnote its asterisk
    refers to (``site_note``)."""

    record = {name: _plain(row.get(name)) for name in RECORD_COLUMNS}
    record["ground_kind"] = record["ground_kind"] or "target"
    families = ground.get("families")
    named = ground.get("programme_trenches")
    return {
        "id": str(row["trench_id"]),
        "run": run_id,
        "field_id": field_id(run_id, str(row["trench_id"])),
        "drawn": drawn,
        **record,
        **(body or {}),
        "families": [f for f in str(families).split("; ") if f]
        if isinstance(families, str)
        else [],
        "ground_trenches": [n for n in named.split("; ") if n] if isinstance(named, str) else [],
        "first_trench": _plain(ground.get("programme_trench")),
        "persistence_max_in_reach": _plain(ground.get("persistence_max_in_reach")),
        "site_note": footnote,
        **{
            key: (round(value, 3) if isinstance(value, float) else value)
            for key, value in size.items()
        },
    }


def _chainages(value: Any) -> list | None:
    """A JSON list the run recorded (``pieces``, ``pit_chainages_m``); None where it recorded
    none."""

    if not isinstance(value, str) or not value.strip():
        return None
    return json.loads(value)


def proposed_trenches(
    drill_runs: Sequence[Path], hole_value_runs: Sequence[Path] = ()
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The programme trenches of every run in ``drill_runs`` (scientific folders of
    ``drilling.calculate`` runs), each with its line, colour, dug pieces, pits, dimensions and
    values, and what each run drew. A deposit-body trench carries its body and, where one of
    ``hole_value_runs`` values its drill run's trenches (``Trench_Values.csv``), its value and
    class. Each records its drill programme's area (``programme_area``,
    ``design_records.programme_area``), None where its run names none.

    Two runs whose trenches share an id are told apart by their run's id beside it."""

    from shapely.geometry import LineString

    from mining_pipeline.core.datasets.run_folders import run_folder
    from mining_pipeline.core.drilling.collar_sites import flagged, marked, site_footnote
    from mining_pipeline.core.drilling.design_records import programme_area
    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.hole_value import read_hole_values

    colour = list(color_ramps.hex_to_rgb(color_ramps.PROPOSED_TRENCH_COLOUR))
    valued = {}
    for item in hole_value_runs:
        values = read_hole_values(Path(item))
        if values.trenches is not None:
            valued[values.drill_run] = values
    trenches: list[dict[str, Any]] = []
    runs: list[dict[str, Any]] = []
    for path in drill_runs:
        folder, run_id = run_folder(Path(path), "drilling.calculate", "Operation_Native_Spec.json")
        values = valued.get(run_id)
        rows = (
            {str(r["trench_id"]): r for r in values.trenches.to_dict("records")}
            if values is not None and values.trenches is not None
            else {}
        )
        programme = _programme(folder / "06_designs")
        grounds = _grounds(folder / "06_designs")
        record = _trench_record(folder / "06_designs")
        settings, source = recorded_settings(record)
        area = programme_area(folder)
        runs.append(
            {"run": run_id, "drawn": programme["trench_id"].tolist() if len(programme) else []}
        )
        for row in programme.to_dict("records"):
            line = LineString(
                [
                    (float(row["start_easting"]), float(row["start_northing"])),
                    (float(row["end_easting"]), float(row["end_northing"])),
                ]
            )
            size = dimensions(row, settings, source)
            pieces = _chainages(row.get("pieces"))
            trenches.append(
                {
                    "id": str(row["trench_id"]),
                    "run": run_id,
                    "programme_area": area,
                    "geometry": line,
                    "colour": colour,
                    "row": row,
                    "pieces": [(float(a), float(b), str(kind)) for a, b, kind in pieces]
                    if pieces is not None
                    else [(0.0, float(line.length), "trench")],
                    "pits": [float(at) for at in _chainages(row.get("pit_chainages_m")) or []],
                    "dimensions": size,
                    "record": _record(
                        row,
                        grounds.get(str(row["region_id"]), {}),
                        run_id,
                        len(programme),
                        size,
                        _body(row, rows.get(str(row["trench_id"])), values),
                        footnote=site_footnote(record, trench=True) if flagged(row) else None,
                    ),  # fmt: skip
                }
            )
    ids = Counter(trench["id"] for trench in trenches)
    for trench in trenches:
        shown = marked(trench["id"], trench["row"])
        trench["label"] = shown if ids[trench["id"]] == 1 else f"{shown} · {trench['run']}"
    return trenches, runs


def _coords(line) -> list[list[float]]:
    return [[round(float(x), 3), round(float(y), 3)] for x, y, *_ in line.coords]


def _channel(trench: dict[str, Any], terrain):
    """A trench's channels and pits as one mesh (points, triangles and each vertex's class,
    all of one class), its openings in the ground (each a centre-line and half its width at the
    ground, the page's ground cut), and its dug stretches and pits as drawn, by chainage along its
    line (each stretch from, to and ``trench`` or ``stepped``; each pit's centre)."""

    from shapely.geometry import LineString
    from shapely.ops import substring

    from mining_pipeline.products.dug_trenches import cut_channel

    line, size, name = trench["geometry"], trench["dimensions"], trench["label"]
    length = float(line.length)
    points: list[np.ndarray] = []
    faces: list[np.ndarray] = []
    openings: list[dict[str, Any]] = []
    pieces: list[list[Any]] = []
    pits: list[float] = []

    def add(mesh) -> None:
        base = sum(len(block) for block in points)
        points.append(np.asarray(mesh[0], float))
        faces.append(np.asarray(mesh[1], np.int64) + base)

    for a, b, kind in trench["pieces"]:
        a, b = max(0.0, a), min(length, b)
        if b - a <= 0:
            continue
        # The design calls a stretch with any stepped metre in it a stepped trench.
        stepped = "stepped" in kind
        add(
            cut_channel(
                name, line, terrain, span=(a, b), marks=[],
                dimensions=lambda _m: (size["depth_m"], size["top_width_m"]),
                wall=lambda _m, _side: 0, floor=0, batter=size["wall_slope_h_per_v"],
                vertical_m=size["vertical_wall_m"], level=True,
                bench_m=BENCH_M if stepped else None,
            )
        )  # fmt: skip
        openings.append(
            {"line": _coords(substring(line, a, b)), "half_width_m": size["top_width_m"] / 2}
        )
        pieces.append([round(a, 2), round(b, 2), "stepped" if stepped else "trench"])
    (x0, y0), (x1, y1) = line.coords[0][:2], line.coords[-1][:2]
    along = np.array([x1 - x0, y1 - y0]) / length
    half = size["pit_width_m"] / 2
    for at in trench["pits"]:
        at = float(np.clip(at, 0.0, length))
        centre = np.asarray(line.interpolate(at).coords[0][:2])
        pit = LineString([centre - along * half, centre + along * half])
        add(
            cut_channel(
                name, pit, terrain, span=(0.0, 2 * half), marks=[],
                dimensions=lambda _m: (size["pit_depth_m"], size["pit_width_m"]),
                wall=lambda _m, _side: 0, floor=0,
            )
        )  # fmt: skip
        openings.append({"line": _coords(pit), "half_width_m": half})
        pits.append(round(at, 2))
    if not points:
        raise ValueError(f"{name} has no stretch dug as trench and no pit")
    mesh = np.vstack(points), np.vstack(faces)
    return mesh, openings, pieces, pits


def trench_channels(
    trenches: Sequence[dict[str, Any]], terrain, areas
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Every programme trench (:func:`proposed_trenches`) as a channel cut into ``terrain`` (the
    ground the page draws), a textured mesh in the drilling category under its drill programme's
    area where the view has that area, else under the area holding its first point, shown when
    the page opens, carrying its trench record (``trench``: its id, start, end, line, openings,
    dug stretches (``pieces``) and pits by chainage, the length of a stepped stretch's benches
    (``bench_m``), colour and details, ``proposed``); and what the facts record of each. A trench
    off the view's terrain is recorded with the reason and not drawn."""

    from shapely.geometry import Point

    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.dug_trenches import channel_layer
    from mining_pipeline.products.licence_scene import layer_area

    colour = color_ramps.PROPOSED_TRENCH_COLOUR
    table = [{"key": "planned", "label": "Proposed trench: planned, not dug", "colour": colour}]
    layers, facts = [], []
    for trench in trenches:
        size, line = trench["dimensions"], trench["geometry"]
        fact = {"id": trench["id"], "run": trench["run"], "dimensions": size}
        try:
            (points, faces), openings, pieces, pits = _channel(trench, terrain)
        except ValueError as exc:
            facts.append({**fact, "drawn": False, "reason": str(exc)})
            continue
        (x0, y0), (x1, y1) = line.coords[0][:2], line.coords[-1][:2]
        start_z = float(np.asarray(terrain(np.array([x0]), np.array([y0])), float)[0])
        area = layer_area(areas, declared=trench.get("programme_area"), start=Point(x0, y0))
        layer = channel_layer(
            trench["label"],
            points,
            faces,
            np.zeros(len(points), int),
            table,
            group=f"{TRENCH_LAYER}: {trench['label']}",
        )
        layer["legend"] = {"palette": "proposed trench", "classes": table}
        layer.update(
            {
                "category": "drilling",
                "trench": {
                    "id": trench["label"],
                    "start": [round(x0, 2), round(y0, 2), round(start_z, 2)],
                    "end": [round(x1, 2), round(y1, 2)],
                    "line": _coords(line),
                    "openings": openings,
                    "pieces": pieces,
                    "pits": pits,
                    "bench_m": BENCH_M,
                    "outline_rgb": trench["colour"],
                    "proposed": trench["record"],
                },
                **({"area": area} if area else {}),
            }
        )
        layers.append(layer)
        facts.append(
            {**fact, "drawn": True, "area": area, "pieces": len(pieces), "pits": len(pits)}
        )
    return layers, facts
