"""The holes finished drill calculations designed, read for a licence's 3-D view.

``interpretation.scene`` draws each ``drilling.calculate`` run's proposed holes. Where the run
drew contingent plans (``package_plans.read_plans``) they are its programme holes and every design
a plan names, the holes a drill package gives section pages to: the Pareto-optimal options are
alternatives no one proposes to drill and stay in the package's tables. A ``drilling.hole-value``
run of the drill run then gives each its class and values as information and leaves none out,
as the package draws them while the economic inputs are provisional; a hole classed otherwise
than resource or exploration is drawn unclassed. A run without plans draws as before: the
programme, then the Pareto-optimal options (``design_records.design_tables`` and
``drawn_rows``), less those a hole-value run classes as not worth drilling. A near-miss,
deposit-body or best exploration hole, which a run proposes beside or in place of its target
holes (``hole_tiers``), is drawn whatever its class, unclassed where it is not worth drilling,
and carries its ``tier``; a deposit-body hole also carries the deposit-hypothesis body it is
aimed through (``deposit_body``) and its stretch through it as an interval. A run that designed
no hole, or none to draw, draws nothing and says so.

Nothing is recalculated. Each hole stands on its straight planned path from the run's collar
(``trajectories.straight_trace``); its entry, exit, hit fractions, predicted log and grade
intervals are the run's, and its class and values are the hole-value run's.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.renamed_keys import read_table
from mining_pipeline.core.datasets.values import optional_finite
from mining_pipeline.core.drilling.field_ids import field_id
from mining_pipeline.core.interpretation.deposit_bands import band_bounds
from mining_pipeline.products import color_ramps

__all__ = [
    "ELEVATION_BASIS",
    "PATH_BASIS",
    "POSITION_BASIS",
    "PROPOSED_NOTE",
    "SURVEY_RECORD",
    "TERRAIN_ELEVATION_BASIS",
    "proposed_holes",
]

#: The note behind About where the view draws proposed holes, the bound a deposit-body hole's
#: body glows from filled in from ``deposit_bands`` (``band_bounds``).
PROPOSED_NOTE = (
    "Proposed drill holes are the holes the drill calculations designed, as their drill packages "
    "draw them: each drawn in the colour its drill package draws it in, by its place in its "
    "calculation's programme (the first hole lime, the later ones orange, gold, dark orchid, "
    "chocolate, hot pink and slate blue in turn, a Pareto-optimal option deep sky blue), a "
    "continuous line along its planned straight path and a sleeve wider over its predicted "
    "target interval, from the run's median entry to its median exit, where the drilled holes "
    "are neon magenta and the historical holes sage green. "
    "A hole's class (a resource hole, an exploration hole or not worth drilling, as its "
    "hole-value run classes it at its base rate of record, its details giving its class and "
    "value at each published base rate; not classed where no hole-value run values it) is not "
    "its colour: its row in the list and its details name it. The "
    "best-ranked hole of each drill calculation is drawn wider. Where a calculation drew "
    "contingent plans, its programme holes and the holes the plans name are drawn, whatever "
    "their class; otherwise its programme and Pareto-optimal options, less the options and "
    "target holes a hole-value run classes as not worth drilling. A hole's value of "
    "information is about the target its "
    "details name as tested; the values of holes about the same target are alternatives, not a "
    "sum. A planned path is not a drilled one, and its intervals are predictions over the "
    "calculation's plausible models. Each hole carries its tier: a target hole is aimed at a "
    "target volume; a near-miss hole (its id carries NM) at ground whose persistence came near "
    "the bar without clearing it, at any depth, proposed beside the target holes or in their "
    "place; a "
    "deposit-body hole (DB) through a deposit-hypothesis body that glows, its leading deposit "
    "model's weighted support ratio against barren ground at least {positive_from}, brightest body first, "
    "where no hole proposed before it already runs through the body, drawn a sleeve wider over "
    "its stretch through the body, and its details name the body; a best exploration hole (EX) at the "
    "ground closest to being a target, only where the calculation proposes no target, "
    "near-miss or deposit-body hole. "
    "Near-miss, deposit-body and best exploration holes are not target holes, and their details "
    "say so. A calculation whose realisations are drawn from its deposit types without barren "
    "ground plans conditional on a deposit being present: its holes, their predicted "
    "intervals, chances and values are what they would be if a deposit of one of those types "
    "is there, and do not weigh the chance that none is."
).format_map(band_bounds())
CLASSES = ("resource", "exploration")
#: What a proposed hole's details say of where it stands and how it is drawn, the same for every
#: hole the view draws from a design (``scene_i18n.ts`` holds their Mongolian).
POSITION_BASIS = "the design's collar in drill calculation {run_id}"
ELEVATION_BASIS = "the design's collar RL in its run (rl_m)"
TERRAIN_ELEVATION_BASIS = "the view's terrain (the run records no collar RL)"
PATH_BASIS = "planned straight path at the design's grid azimuth and dip; not drilled"
SURVEY_RECORD = "planned design; no survey"


def proposed_holes(
    drill_runs: Sequence[Path],
    hole_value_runs: Sequence[Path] = (),
    *,
    epsg: int,
    areas: Sequence[tuple[str, Any]] = (),
    terrain=None,
) -> tuple[list[dict], list[dict]]:
    """The drawn holes of every run in ``drill_runs`` (scientific folders of ``drilling.calculate``
    runs) as the view's drill-hole records (``kind`` ``proposed``), and what each run drew.

    A run in ``hole_value_runs`` values one drill run's holes; one that values a run not in
    ``drill_runs``, or a second one for the same run, is refused. A hole stands where its run
    collars it (its ``rl_m``; the view's ``terrain`` where the run records none) and is listed
    under its drill programme's area (``design_records.programme_area``) where the view has that
    area, wherever its collar lies, else under the area holding its collar
    (``licence_scene.layer_area``)."""

    from shapely.geometry import Point

    from mining_pipeline.core.datasets.run_folders import run_folder
    from mining_pipeline.core.drilling.design_records import (
        design_tables,
        drawn_rows,
        programme_area,
        run_elements,
        sulphides,
    )
    from mining_pipeline.core.drilling.hole_tiers import TARGET, tier_of
    from mining_pipeline.products.hole_value import read_hole_values
    from mining_pipeline.products.licence_scene import layer_area

    valued: dict[str, Any] = {}
    for path in hole_value_runs:
        values = read_hole_values(Path(path))
        if values.drill_run in valued:
            raise ValueError(
                f"{values.run_id} and {valued[values.drill_run].run_id} both value the holes of "
                f"{values.drill_run}"
            )
        valued[values.drill_run] = values
    holes: list[dict] = []
    runs: list[dict] = []
    seen: set[str] = set()
    for path in drill_runs:
        folder, run_id = run_folder(Path(path), "drilling.calculate", "Operation_Native_Spec.json")
        if run_id in seen:
            raise ValueError(f"drill run {run_id} is given twice")
        seen.add(run_id)
        spec = json.loads((folder / "Operation_Native_Spec.json").read_text(encoding="utf-8"))
        if int(spec.get("epsg", 0)) != int(epsg):
            raise ValueError(f"{run_id} is drawn in EPSG:{spec.get('epsg')}, the view in {epsg}")
        values = valued.pop(run_id, None)
        tables = design_tables(folder / "06_designs")
        area = programme_area(folder)
        planned = _planned(folder / "06_designs")
        designed = (
            drawn_rows(tables.programme, _plan_options(folder / "06_designs", tables, planned))
            if planned
            else drawn_rows(tables.programme, tables.pareto)
        )
        record: dict[str, Any] = {
            "run": run_id,
            "value_run": values.run_id if values is not None else None,
            "designed": [_name(row, programme) for row, programme in designed],
            "drawn": [],
            "not_worth_drilling": [],
            "note": None,
        }
        runs.append(record)
        if not designed:
            record["note"] = "designed no hole"
            continue
        if values is not None:
            table = values.holes.set_index(values.holes["design_id"].astype(str))
            kept = []
            for row, programme in designed:
                design = str(row["design_id"])
                value = table.loc[design] if design in table.index else None
                if value is not None and value["hole_class"] in CLASSES:
                    kept.append((row, programme, value))
                elif planned or (programme and tier_of(row.get("tier")) != TARGET):
                    # A plan may drill it, and the run proposes its near-miss, deposit-body or
                    # best exploration holes whatever they are worth: drawn with the class and
                    # values the hole-value run gives them, not worth drilling among them.
                    kept.append((row, programme, value))
                else:
                    record["not_worth_drilling"].append(_name(row, programme))
            # The hole-value run's rank orders the holes it values: by class, then by the value
            # of their information less their cost, then by the share meeting the target. A plan
            # hole it does not value follows them in the run's order.
            kept.sort(key=lambda item: int(item[2]["rank"]) if item[2] is not None else 1 << 30)
            if not kept:
                record["note"] = (
                    f"no designed hole is a resource or exploration hole by {values.run_id}"
                )
                continue
            candidates = len(values.holes)
        else:
            kept = [(row, programme, None) for row, programme in designed]
            candidates = None
        minerals = sulphides(run_elements(spec))
        sites = _site_record(folder / "06_designs")
        for rank, (row, programme, value) in enumerate(kept, start=1):
            hole = _hole(
                row,
                programme,
                tables,
                terrain,
                run_id=run_id,
                rank=rank,
                drawn=len(kept),
                value=value,
                value_run=values.run_id if values is not None else None,
                base_rate=values.facts.get("base_rate") if values is not None else None,
                candidates=candidates,
                minerals=minerals,
                sites=sites,
            )
            hole["area"] = layer_area(areas, declared=area, start=Point(hole["e"], hole["n"]))
            holes.append(hole)
            record["drawn"].append(hole["id"])
    if valued:
        raise ValueError(
            "hole-value runs value drill runs the view is not given: "
            + ", ".join(f"{values.run_id} ({run})" for run, values in valued.items())
        )
    return holes, runs


def _site_record(designs: Path) -> dict[str, Any] | None:
    """The run's record of its collar sites (``Designs_Summary.json``'s ``collar_sites``), None
    for a run that recorded none."""

    path = designs / "Designs_Summary.json"
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8")).get("collar_sites") or None


def _planned(designs: Path) -> set[str]:
    """Every design the run's contingent plans name, empty where it drew none."""

    from mining_pipeline.core.drilling.package_plans import read_plans

    def read(name: str) -> pd.DataFrame:
        path = designs / name
        return pd.read_csv(path) if path.is_file() else pd.DataFrame()

    return read_plans(designs, read, [], declared=False).planned


def _plan_options(designs: Path, tables, planned: set[str]) -> pd.DataFrame:
    """The designs the plans name that are not programme holes, from the Pareto-optimal options
    and the run's other design options, in the options' order."""

    path = designs / "Design_Options.csv"
    pool = read_table(path) if path.is_file() else tables.pareto
    ids = pool["design_id"].astype(str)
    held = set(tables.programme["design_id"].astype(str)) if len(tables.programme) else set()
    return pool[ids.isin(planned - held)].drop_duplicates("design_id")


def _name(row: dict, programme: bool) -> str:
    """A design's name in its run and its hole-value run: a programme hole's drill-hole id, an
    option's design id."""

    return str(row["drill_hole_id"] if programme else row["design_id"])


def _text(value) -> str | None:
    """A table's text cell, or ``None`` where it is empty (pandas reads an empty cell as NaN)."""

    return (value.strip() or None) if isinstance(value, str) else None


def _hole(
    row: dict,
    programme: bool,
    tables,
    terrain,
    *,
    run_id: str,
    rank: int,
    drawn: int,
    value,
    value_run: str | None,
    base_rate: str | None,
    candidates: int | None,
    minerals: list[str],
    sites: dict[str, Any] | None = None,
) -> dict:
    """One drawn design as the view's proposed hole record: where ``value``, its row of its
    hole-value run, values it, its class, values and rank at the run's base rate of record
    (``base_rate``) and its class and values at each base rate; where no site met the slope
    limit and the vehicle reach, its site flag and the footnote its asterisk refers to, worded
    from its run's collar-site record (``sites``)."""

    from mining_pipeline.core.drilling.collar_sites import (
        SITE_FLAG,
        beyond_limits,
        flagged,
        marked,
        site_footnote,
    )
    from mining_pipeline.core.drilling.hole_tiers import DEPOSIT_BODY, tier_of
    from mining_pipeline.core.drilling.trajectories import straight_trace
    from mining_pipeline.products.hole_value import at_base_rates

    name = _name(row, programme)
    e, n = float(row["easting"]), float(row["northing"])
    z = optional_finite(row.get("rl_m"))
    elevation_basis = ELEVATION_BASIS
    if z is None:
        ground = None if terrain is None else optional_finite(np.atleast_1d(terrain([e], [n]))[0])
        if ground is None:
            raise ValueError(
                f"{run_id} records no collar RL for {name}, and the view's terrain "
                "does not reach it"
            )
        z, elevation_basis = ground, TERRAIN_ELEVATION_BASIS
    azimuth = float(row["azimuth_deg"]) % 360.0
    dip = -abs(float(row["dip_deg"]))
    length = float(row["planned_depth_m"])
    _, east, north, rl = straight_trace(e, n, z, azimuth, dip, length)
    key = "drill_hole_id" if programme else "design_id"
    logs = _rows(tables.logs, key, name)
    grades = _rows(tables.grade_intervals, key, name)
    programme_rank = optional_finite(row.get("programme_rank")) if programme else None
    proposal: dict[str, Any] = {
        "drill_run": run_id,
        "field_id": field_id(run_id, name),
        "value_run": value_run,
        "design_id": str(row["design_id"]),
        "region_id": str(row.get("region_id", "")),
        "candidate": "programme" if programme else "option",
        # target, near miss, deposit body or best exploration: only the first is a target.
        "tier": tier_of(row.get("tier")),
        "deposit_body": _deposit_body(row) if tier_of(row.get("tier")) == DEPOSIT_BODY else None,
        "programme_rank": programme_rank,
        # The colour its drill package draws it in, by its programme rank in its run, which the
        # view draws it in too.
        "package_colour": color_ramps.proposed_hole_colour(
            None if programme_rank is None else int(programme_rank)
        ),
        "rank": rank,
        "drawn": drawn,
        "rank_basis": "value" if value is not None else "programme",
        # A run ranks its own designs only, so the ranks of two runs do not compare: the best
        # hole is the first of its drill calculation, whichever areas its holes are collared in.
        "best": rank == 1,
        "hole_class": str(value["hole_class"]) if value is not None else None,
        "hit_fraction": optional_finite(row.get("hit_fraction")),
        "deviated_hit_fraction": optional_finite(row.get("deviated_hit_fraction")),
        "expected_target_m": optional_finite(row.get("expected_target_m")),
        "intervals": _intervals(row, logs, grades, dip, minerals),
        "site_flag": row[SITE_FLAG] if flagged(row) else None,
        "site_note": site_footnote(sites, beyond=beyond_limits(row))
        if flagged(row) and sites
        else None,
        # Where its collar stands: the slope the search read there and, where a vehicle reaches
        # it, the route's length over the ground (site_reach), which its details give.
        "terrain_slope_deg": optional_finite(row.get("terrain_slope_deg")),
        "route_length_m": optional_finite(row.get("route_length_m")),
    }
    if value is not None:
        proposal |= {
            "hole_value_rank": int(value["rank"]),
            "candidates": candidates,
            "information_target": _text(value.get("information_target")),
            "value_of_information_usd": optional_finite(value.get("value_of_information_usd")),
            "value_of_information_se_usd": optional_finite(
                value.get("value_of_information_se_usd")
            ),
            "hole_cost_usd": optional_finite(value.get("hole_cost_usd")),
            "net_value_of_information_usd": optional_finite(
                value.get("net_value_of_information_usd")
            ),
            "base_rate": base_rate,
            "at_base_rates": at_base_rates(value, "hole_class"),
        }
    return {
        "id": name,
        "label": f"{marked(name, row)} · #{rank}",
        "kind": "proposed",
        "e": e,
        "n": n,
        "z": z,
        "e1": float(east[-1]),
        "n1": float(north[-1]),
        "z1": float(rl[-1]),
        "depth_m": length,
        "azimuth_deg": azimuth,
        "dip_deg": dip,
        "azimuth_reference": "grid",
        "position_basis": POSITION_BASIS.format(run_id=run_id),
        "elevation_basis": elevation_basis,
        "path_basis": PATH_BASIS,
        "survey_record": SURVEY_RECORD,
        "proposal": proposal,
    }


def _deposit_body(row: dict) -> dict[str, Any]:
    """The deposit-hypothesis body a deposit-body hole is aimed through, as its run records it:
    its key and id, its area and rank there, its leading deposit model and that model's weighted support
    ratio against barren ground and band, where its run ranks barren ground first the flag its
    hole carries (``body_holes.BODY_FLAG``), the stretch of the planned path through its own
    cells, the share of the hole's deviated paths running the minimum target metres through it,
    and the other bodies the planned path crosses."""

    crossed = row.get("bodies_crossed")
    return {
        "target": _text(row.get("body_target")),
        "body": _text(row.get("body_id")),
        "area": _text(row.get("body_area")),
        "rank": optional_finite(row.get("body_rank")),
        "ranked": optional_finite(row.get("body_ranked")),
        "model": _text(row.get("body_model")),
        "model_label": _text(row.get("body_model_label")),
        "support_ratio": optional_finite(row.get("body_support_ratio")),
        "band": _text(row.get("body_band")),
        "flag": _text(row.get("body_flag")),
        "from_m": optional_finite(row.get("body_from_m")),
        "to_m": optional_finite(row.get("body_to_m")),
        "metres": optional_finite(row.get("body_m")),
        "crossing_share": optional_finite(row.get("body_crossing_share")),
        "crossed": json.loads(crossed) if isinstance(crossed, str) and crossed else [],
    }


def _rows(table: pd.DataFrame, key: str, value: str) -> pd.DataFrame:
    return table[table[key].astype(str) == value] if len(table) and key in table else pd.DataFrame()


def _intervals(row: dict, logs: pd.DataFrame, grades: pd.DataFrame, dip: float, minerals):
    """A design's predicted intervals, as its package states them from the run's records: a
    deposit-body hole's stretch through its body, the target zone (the median entry to the
    median exit, with their 10th and 90th percentiles), the target ground and rock of a
    programme hole's predicted log, and the run's grade intervals. Each carries its depths along
    the hole and below the collar."""

    from mining_pipeline.core.drilling.design_records import merged_rocks, predicted_log
    from mining_pipeline.core.drilling.trajectories import vertical

    def span(kind: str, a, b, **values) -> dict:
        return {
            "kind": kind,
            "from_m": round(float(a), 1),
            "to_m": round(float(b), 1),
            "vertical_from_m": round(float(vertical(a, dip)), 1),
            "vertical_to_m": round(float(vertical(b, dip)), 1),
            **values,
        }

    found = []
    start, end = optional_finite(row.get("body_from_m")), optional_finite(row.get("body_to_m"))
    if _text(row.get("body_id")) and start is not None and end is not None and end > start:
        # A deposit-body hole's stretch through the body it is aimed at, drawn as a sleeve as a
        # target zone is.
        found.append(
            span(
                "deposit body",
                start,
                end,
                body=_text(row.get("body_id")),
                model=_text(row.get("body_model_label")),
                support_ratio=optional_finite(row.get("body_support_ratio")),
                band=_text(row.get("body_band")),
            )
        )
    entry = [optional_finite(row.get(f"entry_m_p{q}")) for q in (10, 50, 90)]
    exit_ = [optional_finite(row.get(f"exit_m_p{q}")) for q in (10, 50, 90)]
    if entry[1] is not None and exit_[1] is not None and exit_[1] > entry[1]:
        found.append(
            span(
                "target zone",
                entry[1],
                exit_[1],
                region_id=str(row.get("region_id", "")),
                minerals=list(minerals),
                entry_m=entry,
                exit_m=exit_,
                hit_fraction=optional_finite(row.get("hit_fraction")),
                expected_target_m=optional_finite(row.get("expected_target_m")),
            )
        )
    if len(logs):
        rocks, targets = predicted_log(logs.sort_values("from_m"))
        for a, b, low, high in targets:
            found.append(span("target ground", a, b, share=[float(low), float(high)]))
        for a, b, rock, low, high in merged_rocks(rocks):
            found.append(span("rock", a, b, rock=rock, share=[float(low), float(high)]))
    for r in grades.itertuples() if len(grades) else []:
        found.append(
            span(
                "grade",
                r.from_m,
                r.to_m,
                element=str(r.element),
                cutoff=optional_finite(r.cutoff),
                unit=str(r.unit),
                expected_share=optional_finite(r.expected_share),
                probability_min=optional_finite(r.probability_min),
                expected_grade=optional_finite(r.expected_grade),
            )
        )
    return found
