"""The drill design package's standard outputs (``products.package_outputs``).

Beside its sheets the package writes a GeoPackage of every vector its plan and structure sheets
draw, each table carrying the style the sheets draw it in, a QGIS project of them grouped as the
sheets are, the tables behind the design pages, its sources and an index. Its report closes with
the Methods and Sources sheets every package ends with; the statements on the Methods sheet are
the conventions the pages are drawn by.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import matplotlib.colors
import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict
from shapely.geometry import LineString, MultiLineString, Point, box
from shapely.ops import substring

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.drilling.hole_tiers import TARGET
from mining_pipeline.core.drilling.package_models import num, vertical
from mining_pipeline.core.drilling.package_scene import (
    PackageScene,
    composite_words,
    region_footprint,
)
from mining_pipeline.products import color_ramps, package_outputs, sheet_package
from mining_pipeline.products.drill_package_ip import ip_reading_methods
from mining_pipeline.products.drill_package_joint import joint_methods
from mining_pipeline.products.drill_package_plan import SOIL_CLASSES, SOIL_SIZES, soil_ratios
from mining_pipeline.products.drill_package_sections import (
    CHI_DISPLAY_FLOOR_SI,
    DISPLAY_STEP_M,
    DOI_MEDIAN_MAG_CELLS,
    DOI_MEDIAN_STATIONS,
    OPTION_COLOUR,
    REGION_COLOUR,
    PackageDrawing,
    design_colour,
    palette_name,
)
from mining_pipeline.products.drill_package_structure import (
    CORROBORATED,
    LINE_STYLES,
    LOGGED_COLOUR,
)
from mining_pipeline.products.hole_value import rig_days_brief

__all__ = [
    "CLASS_NOTE",
    "RIG_DAYS_NOTE",
    "RIG_TIME_COLUMNS",
    "SourceSettings",
    "class_cell",
    "closing_sheets",
    "contingent_plan_lines",
    "contingent_role",
    "design_stage",
    "economics_record",
    "layers",
    "logged_trench_methods",
    "methods",
    "no_hole_methods",
    "plan_tables",
    "soil_method",
    "value_brief",
    "value_words",
    "volume_method",
    "write_outputs",
]

#: One typographic point in millimetres: the sheets size their marks in points, QGIS in mm.
POINT_MM = 25.4 / 72
#: Half the length of a trench attitude's strike line in the GeoPackage, and its dip tick.
STRIKE_HALF_M = 15.0
DIP_TICK_M = 7.0
#: Matplotlib's dashes as QGIS names them.
DASHES = {"-": "solid", "--": "dash", ":": "dot", "-.": "dash dot"}


class SourceSettings(BaseModel):
    """Where the package's Sources give archive paths from (``archive_root``) and the governance
    folders that say where on Drive each file came from (``provenance``).

    They are parameters of the invocation beside :class:`PackageSettings`, because the package's
    native specification is the drill calculation's own and must stay as the run recorded it.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    archive_root: str | None = None
    provenance: tuple[sheet_package.ProvenanceRegister, ...] = ()


#: A drawn hole's class and value as the design table and the collars name them, each from its
#: row of the ``drilling.hole-value`` run the package was given.
VALUE_COLUMNS = {
    "hole_class": "hole_class",
    "target_tested": "target",
    "target_value_mean_usd": "target_value_mean_usd",
    "target_value_p10_usd": "target_value_p10_usd",
    "target_value_p90_usd": "target_value_p90_usd",
    "value_of_information_usd": "value_of_information_usd",
    "information_target": "information_target",
    "hole_cost_usd": "hole_cost_usd",
}
#: A drawn hole's time on each of the company's rigs, in words and by rig (JSON), where the
#: hole-value run timed its holes from a drillhole database's shift reports; a package given a run
#: that timed none carries neither column.
RIG_TIME_COLUMNS = ("rig_time", "rig_time_by_rig")
#: ``VALUE_COLUMNS``, the rig times and the other drawn holes whose value of information is of
#: the same target (``package_scene.value_alternatives``).
VALUE_FIELDS = (*VALUE_COLUMNS, *RIG_TIME_COLUMNS, "value_alternatives")


#: The classes a package names; a hole the hole values class otherwise carries its value with no
#: class, as the package names no hole as not worth drilling.
NAMED_CLASSES = ("resource", "exploration")
#: What the design table page's class column holds, under its table.
CLASS_NOTE = (
    "Class: a resource hole tests a target valued as a go; an exploration hole will show more than "
    "it costs, or opens the economic contingent plan. The target's mean value with its P10-P90, "
    "the value of the hole's information with the target it is about and its cost, in USD M. The "
    "values of holes about the same target are alternatives, not a sum."
)
#: What the class column's days on each rig are, under the table, where the holes were timed.
RIG_DAYS_NOTE = (
    "Days on each rig: drilling at the rig's pooled rate measured from the company's shift "
    "reports, and moving onto the hole (Methods; the CSV gives the measured range)."
)


def value_of(d: dict) -> dict[str, Any]:
    """A drawn hole's class and value (``VALUE_FIELDS``), or nothing without hole values; the
    class is left empty unless it is one the package names (``NAMED_CLASSES``)."""

    value = d["row"].get("value")
    if not isinstance(value, dict):
        return {}
    found = {name: value.get(key) for name, key in VALUE_COLUMNS.items()}
    found |= {key: value[key] for key in RIG_TIME_COLUMNS if key in value}
    if found["hole_class"] not in NAMED_CLASSES:
        found["hole_class"] = ""
    return {**found, "value_alternatives": "; ".join(d.get("value_alternatives", ()))}


def _text(value) -> bool:
    """Whether a design-table cell holds text: the table's empty cells read back as NaN."""

    return isinstance(value, str) and bool(value)


def usd_m(value) -> str:
    number = num(value)
    return f"{number / 1e6:,.1f}" if np.isfinite(number) else "-"


def about(value) -> str:
    target = value.get("information_target")
    return f" about {target}" if isinstance(target, str) else ""


def value_words(value: dict[str, Any]) -> str:
    """A drawn hole's class and value: the target it tests with its value (mean, P10-P90), the
    value of what the hole will show about the target it learns about against its cost, and the
    other drawn holes whose value is of that target, which are its alternatives. A hole of no
    class the package names carries its value with no class."""

    tested = value.get("target_tested")
    target = (
        f"it tests {tested}, valued at a mean of USD {usd_m(value['target_value_mean_usd'])} M "
        f"(P10-P90 USD {usd_m(value['target_value_p10_usd'])}-"
        f"{usd_m(value['target_value_p90_usd'])} M)"
        if _text(tested)
        else "its predicted interval lies in no valued target"
    )
    learn = (
        f"the value of what it will show{about(value)} is USD "
        f"{usd_m(value['value_of_information_usd'])} M against its cost of USD "
        f"{num(value['hole_cost_usd']) / 1e3:,.0f} k"
    )
    others = [name for name in str(value.get("value_alternatives") or "").split("; ") if name]
    alternatives = (
        f" Its value and {'that' if len(others) == 1 else 'those'} of {', '.join(others)} are of "
        "the same target: they are alternatives, not a sum."
        if 0 < len(others) <= 3
        else f" Its value and those of the {len(others)} other drawn holes valued on the same "
        "target are alternatives, not a sum."
        if others
        else ""
    )
    label = {"resource": "Resource hole: ", "exploration": "Exploration hole: "}.get(
        str(value.get("hole_class") or ""), ""
    )
    sentence = f"{target}; {learn}."
    rigs = (
        f" Time on the company's rigs, at their rates measured from the shift reports: "
        f"{value['rig_time']}."
        if _text(value.get("rig_time"))
        else ""
    )
    return (label + sentence if label else sentence[0].upper() + sentence[1:]) + alternatives + rigs


def value_brief(value: dict[str, Any]) -> str:
    """A drawn option's class and value in a few words, for the summary's list of options."""

    kind = f"{value['hole_class']} hole, " if _text(value.get("hole_class")) else ""
    return (
        f"{kind}value of information USD {usd_m(value['value_of_information_usd'])} M{about(value)}"
    )


def class_cell(S: PackageScene, r) -> str:
    """The design table page's class column for the design-table row ``r``: its class where it
    has one the package names, the target it tests with that target's mean and P10-P90, the
    value of its information with the target it is about and its alternatives, and its cost; a
    hole drawn because a contingent plan names it, with no value, says only that."""

    if not np.isfinite(num(r.get("value_of_information_usd"))):
        named = contingent_role(S, {"design_id": str(r["design_id"])})
        return "in the contingent plan" if named else ""
    tested = (
        f"{r['target_tested']} {usd_m(r['target_value_mean_usd'])} "
        f"({usd_m(r['target_value_p10_usd'])}-{usd_m(r['target_value_p90_usd'])}); "
        if _text(r.get("target_tested"))
        else ""
    )
    others = (
        str(r.get("value_alternatives") or "").split("; ")
        if _text(r.get("value_alternatives"))
        else []
    )
    # As on the design page, more than three alternatives are counted rather than named: valued
    # on the realisations every drawn hole shares one target, and naming them all filled pages.
    alternatives = (
        f", alternatives {', '.join(others)}"
        if 0 < len(others) <= 3
        else f", alternatives: {len(others)} other drawn holes of the same target"
        if others
        else ""
    )
    rigs = rig_days_brief(r.get("rig_time_by_rig"))
    return (
        (f"{r['hole_class']}; " if _text(r.get("hole_class")) else "")
        + f"{tested}information {usd_m(r['value_of_information_usd'])}{about(r)}{alternatives}"
        + f"; cost {num(r['hole_cost_usd']) / 1e6:,.2f}"
        + (f"; days {rigs}" if rigs else "")
    )


def design_stage(d: dict) -> str:
    """A programme hole's stage in the run (INITIAL or RESERVE for a target hole, NEAR MISS for
    a near-miss hole, DEPOSIT BODY for a deposit-body hole, BEST or ALTERNATIVE for a best
    exploration hole), 'option' for a Pareto-optimal design option."""

    return str(d["row"].get("stage", "INITIAL")) if d["programme"] else "option"


def _plan_amount(value, unit: str, se=None) -> str:
    """An expected value of the plan, with its Monte Carlo standard error where one is given,
    so a small or negative amount reads as what it is: not clearly different from zero."""

    if not np.isfinite(num(value)):
        return "-"
    spread = num(se) if se is not None else float("nan")
    if unit == "USD":
        error = f" ± {spread / 1e6:,.2f}" if np.isfinite(spread) else ""
        return f"USD {num(value) / 1e6:,.2f}{error} M"
    return f"{num(value):.2f}" + (f" ± {spread:.2f}" if np.isfinite(spread) else "")


def _plan_hole(S: PackageScene, design_id: str) -> str:
    """A design of a contingent plan by the name the package draws it under, if drawn."""

    drawn = {d["design_id"]: d["name"] for d in S.designs}
    name = drawn.get(design_id)
    return f"{name} (design {design_id})" if name and name != design_id else str(design_id)


def _plan_result(S: PackageScene, plan: pd.DataFrame, row) -> str:
    """The result that leads to a decision of the plan, in words: what the hole before it logs,
    how likely that is, and what it leaves (where the hole meets its target and, valued, the
    target's P(economic) and mean value)."""

    parent = plan[plan["branch"].astype(str) == str(row["branch"]).rsplit("/", 1)[0]].iloc[0]
    mineralised = row["logged_mineralised"]
    words = f"{_plan_hole(S, str(parent['hole']))} logs {row['logged_classes']}, " + (
        f"mineralised at {mineralised}"
        if isinstance(mineralised, str) and mineralised
        else "no mineralised interval"
    )
    left = (
        f"probability {num(row['result_probability']):.2f}; its target met in "
        f"{100 * num(row['target_met_after']):.0f} % of the models left"
    )
    if np.isfinite(num(row.get("value_mean_after_usd"))):
        left += (
            f", P(economic) {num(row['p_economic_after']):.2f}, mean USD "
            f"{num(row['value_mean_after_usd']) / 1e6:,.1f} M"
        )
    return f"{words} ({left})"


def _drawn_plans(S: PackageScene) -> list[tuple[str, pd.DataFrame, dict[str, Any]]]:
    """The run's plans as the package names them: each with its kind (``geological``,
    ``economic``) where the run drew two, else no kind, its table and its values."""

    plans = getattr(S, "plans", None)
    drawn = plans.drawn() if plans is not None else []
    return drawn if len(drawn) > 1 else [("", table, values) for _, table, values in drawn]


def plan_tables(S: PackageScene) -> dict[str, tuple[pd.DataFrame, str]]:
    """The tables of the run's contingent plans the package writes, by name."""

    return {
        f"{S.stem}_Contingent_Plan{'_Economic' if kind == 'economic' else ''}": (table, "utf-8-sig")
        for kind, table, _ in _drawn_plans(S)
    }


def contingent_plan_lines(S: PackageScene) -> list[str]:
    """The run's contingent plans in words for the summary page, the geological first: each
    one's first hole and, for each group of its results, the next hole or stop, with their
    probabilities and expected values (``Adaptive_Programme.csv``,
    ``Adaptive_Programme_Economic.csv``); nothing where the run made no plan."""

    out = []
    for kind, plan, values in _drawn_plans(S):
        out += _plan_lines(S, plan, values, kind)
    return out


def _plan_lines(S: PackageScene, plan: pd.DataFrame, values, kind: str) -> list[str]:
    import textwrap

    unit = str(plan["unit"].iloc[0])
    reward = (
        "value of information, USD"
        if unit == "USD"
        else "in the units of the hole search's score: information about the interpretations "
        "and target metres, less metres drilled"
    )
    first = plan[plan["step"] == 1].iloc[0]
    eced = "policy" in plan and str(first["policy"]) == "eced"
    table = f"{S.stem}_Contingent_Plan{'_Economic' if kind == 'economic' else ''}"
    out = [
        "",
        f"CONTINGENT PLAN{', ' + kind.upper() if kind else ''} ({'ECED policy; ' if eced else ''}"
        f"{reward}; the {table} table)",
    ]
    opening = (
        f"First hole {_plan_hole(S, str(first['hole']))}; "
        + (
            "then each next hole is chosen after the result of the one before (ECED, Chen, "
            f"Hassani and Krause 2017), {num(first['holes_drilled_mean']):.1f} holes on average; "
            "expected value of the policy "
            if eced
            else "expected value of the plan "
        )
        + _plan_amount(
            first["plan_value_given_result"], unit, first.get("plan_value_given_result_se")
        )
    )
    programme = values.get("fixed_programme")
    adapting = values.get("eced_over_programme" if eced else "adaptive_over_programme")
    if programme and adapting:
        opening += (
            f", against {_plan_amount(programme.get('mean'), unit, programme.get('se'))} for the "
            f"programme's first {len(programme.get('holes') or [])} holes drilled whatever they "
            f"log (choosing {'each' if eced else 'the'} next hole after the result adds "
            f"{_plan_amount(adapting.get('mean'), unit, adapting.get('se'))})"
        )
    lookahead, over = values.get("adaptive_plan"), values.get("eced_over_lookahead")
    if eced and lookahead and over:
        opening += (
            f"; the plan looking two or three holes ahead is worth "
            f"{_plan_amount(lookahead.get('mean'), unit, lookahead.get('se'))}, and the policy "
            f"adds {_plan_amount(over.get('mean'), unit, over.get('se'))} to it"
        )
    lines = [opening + "."]
    for _, row in plan[plan["step"] > 1].iterrows():
        share = (
            f" ({100 * num(row['share_taking_this_action']):.0f} % of these results)"
            if eced
            else ""
        )
        next_hole = (
            f"drill {_plan_hole(S, str(row['hole']))} next{share}, adding "
            f"{_plan_amount(row['hole_value'], unit, row.get('hole_value_se'))}"
            if row["hole"] != "stop"
            else f"stop{share}"
        )
        lines.append(
            "  " * (int(row["step"]) - 2) + f"If {_plan_result(S, plan, row)}: {next_hole}."
        )
    for line in lines:
        indent = "  " + " " * (len(line) - len(line.lstrip()))
        out += textwrap.wrap(
            line.strip(), 150, initial_indent=indent, subsequent_indent=indent + "  "
        )
    return out


def contingent_role(S: PackageScene, d: dict) -> str:
    """Where a drawn design stands in the run's contingent plans, in words, or nothing."""

    found = []
    for kind, plan, _ in _drawn_plans(S):
        rows = plan[plan["hole"].astype(str) == d["design_id"]]
        name = f"{kind} contingent plan" if kind else "contingent plan"
        if (rows["step"] == 1).any():
            found.append(f"The first hole of the run's {name}.")
            continue
        found += [
            f"Hole {int(row['step'])} of the {name} where {_plan_result(S, plan, row)}."
            for _, row in rows.iterrows()
        ]
    return " ".join(found)


def economics_record(S: PackageScene) -> dict[str, Any]:
    """Which economics the package was drawn with and why: the drill calculation's mode and
    reason, the hole-value run's basis and status, whether the hole values filter the drawn
    holes, and what the values rest on (the deposit types counted as worth nothing)."""

    plans = getattr(S, "plans", None)
    run = plans.economics if plans is not None else None
    facts = getattr(S, "hole_value_facts", None) or {}
    valued = getattr(S, "hole_values", None) is not None
    return {
        "drill_run_economics": (run or {}).get("mode"),
        "why": (run or {}).get("why"),
        "basis": facts.get("basis") if valued else None,
        "status": facts.get("status") if valued else None,
        "economics_filter": bool(S.settings.economics_filter) if valued else None,
        "types_counted_worth_nothing": (run or {}).get("types_counted_worth_nothing", {}),
    }


# ---- the GeoPackage ----------------------------------------------------------------------------
def layers(D: PackageDrawing, table: pd.DataFrame, survey: pd.DataFrame):
    """Every vector the plan and structure sheets draw, as GeoPackage tables in the run's EPSG,
    each with the style the sheets draw it in, in the order the QGIS project lists them."""

    S = D.scene
    frames = _design_frames(S, table, survey)
    frames.update(_context_frames(D))
    frames.update(_trench_frames(S))
    out = []
    for name, title, group, style, visible in _catalogue(S):
        frame = frames.get(name)
        if frame is not None and len(frame):
            out.append(
                package_outputs.Layer(
                    name=name,
                    frame=frame,
                    title=title,
                    group=group,
                    style=style(frame),
                    visible=visible,
                )  # fmt: skip
            )
    return out


def _catalogue(S: PackageScene):
    """(table, title, group, style, shown when the project opens), top of the project first."""

    colours = {d["design_id"]: design_colour(d) for d in S.designs}
    zones = {name: colour for T in S.trenches for _, _, name, colour in T["zones"]}
    other = S.sets
    return (
        ("collars", "Collars", "Drill designs",
         _designs(colours, lambda colour, programme: _marker(colour, 7.0 if programme else 3.0),
                  0), True),
        ("target_intervals", "Target along each hole", "Drill designs", _interval_style, True),
        ("traces", "Planned traces", "Drill designs",
         _designs(colours, lambda colour, programme: _line(colour, 2.6 if programme else 0.9),
                  1), True),
        ("survey_10m", "Planned survey every 10 m", "Drill designs",
         _designs(colours, lambda colour, programme: _marker(colour, 2.4), 0), False),
        ("proposed_trenches", "Proposed trenches", "Trench designs", _proposed_trench_style(S),
         True),
        ("trench_ends", "Proposed trench ends", "Trench designs", _proposed_trench_style(S, 0),
         True),
        ("historical_holes", "Drilled holes", "Drilled holes and trenches", _hole_style, True),
        ("trench_zones", "Trench logged zones", "Drilled holes and trenches",
         lambda frame: _by("zone", [(name, name, _line(colour, 4.2))
                                    for name, colour in zones.items()], 1), True),
        ("trenches", "Trenches", "Drilled holes and trenches", _trench_style, True),
        ("soil_stations", "Soil stations, laboratory", "Soil", _soil_style("circle"), True),
        ("soil_stations_pxrf", "Soil stations, pXRF infill", "Soil", _soil_style("diamond"),
         True),  # fmt: skip
        ("target_footprints", "Target volumes", "Target volumes", _footprint_style, True),
        ("target_spread", f"Target volume extent across the run's other {other}",
         "Target volumes", _spread_style, False),
        ("undecided_volumes", "Undecided volumes", "Target volumes",
         _outline(REGION_COLOUR, 1.1, ":"), True),
        ("near_miss_columns", "Columns near a target (largest persistence down each)",
         "Target volumes", _near_miss_style(S), True),  # fmt: skip
        ("ip_lines", "IP lines (electrode spread)", "Geophysics", _ip_style, True),
        ("survey_coverage", "Magnetic survey coverage", "Geophysics", _coverage_style, False),
        ("structure_corroborated", "Lines another source draws nearby, in the same strike",
         "Structure", _corroborated_style, True),  # fmt: skip
        ("structure_lines", "Structural lines by source", "Structure", _structure_style, True),
        ("trench_attitudes", "Trench attitudes (strike, tick to the dip direction)",
         "Structure", _attitude_style, True),  # fmt: skip
        ("euler_solutions", "Euler solutions", "Structure", _euler_style, True),
        ("logged_structure", "Crushed, brecciated or faulted core (drill log)", "Structure",
         _logged_style, True),  # fmt: skip
        ("licence", "Licence", package_outputs.OUTLINES, _outline("black", 1.8), True),
        ("areas", f"{S.settings.area} area", package_outputs.OUTLINES, _outline("darkgreen", 1.5, "--"), True),
        ("analysis_extent", "Drill-calculation analysis extent", package_outputs.OUTLINES,
         _outline("black", 0.9, ":"), True),
    )  # fmt: skip


def _frame(records, crs: str):
    """The records as a table in ``crs``; ``None`` where there are none, so no empty table is
    written."""

    import geopandas as gpd

    if not len(records):
        return None
    return gpd.GeoDataFrame(records, geometry="geometry", crs=crs)  # ty: ignore[no-matching-overload]


def _design_frames(S: PackageScene, table: pd.DataFrame, survey: pd.DataFrame) -> dict[str, Any]:
    """The drill designs for the field and GIS: collars, traces, 10 m survey stations, target
    intervals, target footprints, the drilled holes, the IP lines and trenches."""

    crs = f"EPSG:{S.epsg}"
    by_id = {r["design_id"]: r for r in table.to_dict("records")}

    def ids(d):
        return {
            "drill_hole_id": d["name"] if d["programme"] else "",
            "run_hole_id": d["run_hole_id"],
            "design_id": d["design_id"],
            "stage": design_stage(d),
            "tier": d["tier"],
            "target_id": d["region_id"],
            "target_volume": d["volume"]["name"] if d["volume"] else "",
        }

    collar_fields = [
        "easting", "northing", "rl_m", "longitude", "latitude", "azimuth_grid_deg",
        "azimuth_true_deg", "azimuth_magnetic_deg", "dip_deg", "planned_depth_m",
        "end_vertical_depth_m", "terrain_slope_deg", "hit_fraction", "expected_target_m",
        *[f"{k}_{w}_m_p{q}" for k in ("entry", "exit") for w in ("along", "vertical")
          for q in (10, 50, 90)],
    ]  # fmt: skip
    collars, traces, intervals = [], [], []
    for d in S.designs:
        r = by_id[d["design_id"]]
        record = {
            **ids(d),
            **{k: r.get(k) for k in collar_fields},
            **{k: r.get(k) for k in VALUE_FIELDS if k in r},
            "expected_minerals": d["minerals_short"],
            "rig": str(d["row"].get("rig", "")),
            "pareto_optimal": bool(d["pareto"]),
        }
        record["longitude"], record["latitude"] = (
            round(float(d["lon"]), 7),
            round(float(d["lat"]), 7),
        )
        collars.append({**record, "geometry": Point(d["collar"][0], d["collar"][1])})
        traces.append(
            {
                **ids(d),
                "planned_depth_m": d["length"],
                "dip_deg": d["dip"],
                "azimuth_grid_deg": round(d["azimuth_grid"], 1),
                "geometry": LineString(np.c_[d["e"], d["n"], d["z"]]),
            }
        )
        entry, exit_ = d["entry"][1], d["exit"][1]
        if d["zone"].sum() >= 2:
            sel = (d["md"] >= entry) & (d["md"] <= exit_)
            v = d["values"]
            values: dict[str, Any] = {
                "from_m": entry,
                "to_m": exit_,
                "vertical_from_m": round(float(vertical(entry, d["dip"])), 1),
                "vertical_to_m": round(float(vertical(exit_, d["dip"])), 1),
                "rl_from_m": round(d["collar"][2] - float(vertical(entry, d["dip"])), 1),
                "rl_to_m": round(d["collar"][2] - float(vertical(exit_, d["dip"])), 1),
            }
            for key, name in (
                ("chargeability_mv_v", "charge_q"),
                ("resistivity_ohm_m", "rho_q"),
                ("susceptibility_si", None),
                ("persistence", "persistence"),
            ):
                data = d["chi_in_doi"][sel] if name is None else v[name][sel]
                values[f"{key}_min"] = float(np.nanmin(data)) if np.isfinite(data).any() else None
                values[f"{key}_max"] = float(np.nanmax(data)) if np.isfinite(data).any() else None
            for el, s in d["soil"].items():
                values.update(
                    {
                        f"soil_{el}_ppm_min": s["min"],
                        f"soil_{el}_ppm_median": s["median"],
                        f"soil_{el}_ppm_max": s["max"],
                        f"soil_{el}_stations": s["stations"],
                    }
                )
            values["values"] = "; ".join(d["zone_values"])
            intervals.append(
                {
                    **ids(d),
                    **values,
                    "geometry": LineString(np.c_[d["e"][sel], d["n"][sel], d["z"][sel]]),
                }
            )
    stations = (
        survey.merge(
            pd.DataFrame([{**ids(d), "design": d["name"]} for d in S.designs]),
            on=["design", "run_hole_id"],
        )
        if S.designs
        else pd.DataFrame(columns=["easting", "northing", "rl_m"])
    )
    # A run with no programme and no options writes an evidence-only GeoPackage: no collar, trace
    # or survey table.
    frames: dict[str, Any] = {
        "collars": _frame(collars, crs) if collars else None,
        "traces": _frame(traces, crs) if traces else None,
        "survey_10m": _frame(
            stations.assign(
                geometry=[
                    Point(e, n, z)
                    for e, n, z in zip(
                        stations.easting, stations.northing, stations.rl_m, strict=True
                    )
                ]
            ).to_dict("records"),
            crs,
        )
        if len(stations)
        else None,
        "target_intervals": _frame(intervals, crs) if intervals else None,
    }
    footprints, spread = [], []
    e_c, n_c, _ = S.grid.centres()
    for volume in S.volumes:
        r = volume["row"]
        i, j, k = np.unravel_index(volume["cells"], S.grid.shape)
        z = S.grid.origin[2] + (k + 0.5) * S.grid.cell
        ground = S.ground(e_c[i], n_c[j])
        footprint = region_footprint(S, volume["cells"])
        for part, polygon in enumerate(getattr(footprint, "geoms", [footprint]), start=1):
            footprints.append(
                {
                    "target_id": volume["region_id"],
                    "target_volume": volume["name"],
                    "part": part,
                    "cells": len(volume["cells"]),
                    "volume_m3": float(r["volume_m3"]),
                    "centroid_easting": round(float(r["centroid_easting"]), 1),
                    "centroid_northing": round(float(r["centroid_northing"]), 1),
                    "centroid_rl_m": round(float(r["centroid_elevation_m"]), 1),
                    "rl_top_m": round(float(z.max() + S.grid.cell / 2), 1),
                    "rl_base_m": round(float(z.min() - S.grid.cell / 2), 1),
                    "depth_from_m": round(
                        float(max(0.0, np.nanmin(ground - z - S.grid.cell / 2))), 1
                    ),
                    "depth_to_m": round(float(np.nanmax(ground - z + S.grid.cell / 2)), 1),
                    "persistence_mean": float(r["persistence_mean"]),
                    "persistence_max": float(r["persistence_max"]),
                    "belief_mean": float(r["belief_mean"]),
                    "sources_supporting": ", ".join(volume["sources"]),
                    "ip_line": volume["line"].line_id if volume["line"] else "",
                    "ip_station": round(volume["station"], 0) if volume["line"] else None,
                    "targets_at": S.variant_label or "base run",
                    "geometry": polygon,
                }
            )
        union = region_footprint(S, volume["union"])
        if union is not None and not union.equals(footprint):
            spread += [
                {"target_id": volume["region_id"], "target_volume": volume["name"],
                 "cells": len(volume["union"]), "geometry": polygon}
                for polygon in getattr(union, "geoms", [union])
            ]  # fmt: skip
    frames["target_footprints"] = _frame(footprints, crs) if footprints else None
    frames["target_spread"] = _frame(spread, crs) if spread else None
    holes = S.holes_table.set_index("hole_id")
    drilled = []
    for h in S.holes:
        row = holes.loc[h["hole_id"]]
        best = S.hole_facts[h["hole_id"]]["best"]
        drilled.append(
            {
                "hole_id": h["hole_id"],
                "role": h["role"],
                "depth_m": h["length"],
                "easting": round(h["e"], 1),
                "northing": round(h["n"], 1),
                "ground_rl_m": round(h["z"], 1),
                "position_source": str(row.get("position_source", "")),
                "sd_easting_m": num(row.get("sd_easting_m")),
                "sd_northing_m": num(row.get("sd_northing_m")),
                "field_controlled": bool(row.get("field_controlled", False)),
                "position_basis": str(row.get("position_basis", "")),
                "best_composites": "; ".join(
                    f"{el} {b['value']:.3g} {S.element_units.get(el, '')} at "
                    f"{b['from_m']:.0f}-{b['to_m']:.0f} m"
                    for el, b in best.items()
                ),
                "geometry": Point(h["e"], h["n"]),
            }
        )
    frames["historical_holes"] = _frame(drilled, crs) if drilled else None
    lines = []
    for L in S.ip_lines:
        s = np.r_[np.arange(L.electrode_from, L.electrode_to, 5.0), L.electrode_to]
        e, n = L.line.xy(s)
        lines.append(
            {
                "line_id": L.line_id,
                "first_station_m": L.electrode_from,
                "last_station_m": L.electrode_to,
                "ip_run": L.run,
                "chargeable_threshold_mv_v": round(L.chargeable, 2),
                "lateral_support_m": S.lateral,
                "geometry": LineString(np.c_[e, n]),
            }
        )
    frames["ip_lines"] = _frame(lines, crs) if lines else None
    trenches, zones = [], []
    for T in S.trenches:
        geometry = T["geometry"]
        trenches.append(
            {
                "trench_id": T["id"],
                "name": T["name"],
                "length_m": round(float(T["length"]), 1),
                "azimuth_grid_deg": round(float(T["azimuth"]), 1),
                "start_easting": round(geometry.coords[0][0], 1),
                "start_northing": round(geometry.coords[0][1], 1),
                "end_easting": round(geometry.coords[-1][0], 1),
                "end_northing": round(geometry.coords[-1][1], 1),
                "logged_zones": T["zone_text"],
                "geometry": geometry,
            }
        )
        # The logged length runs along the drawn trench, as the plan lays each zone.
        scale = geometry.length / T["length"]
        for a, b, name, _ in T["zones"]:
            part = substring(geometry, a * scale, b * scale)
            if part.length > 0:
                zones.append({"trench_id": T["id"], "zone": name, "from_m": a, "to_m": b,
                              "geometry": part})  # fmt: skip
    frames["trenches"] = _frame(trenches, crs) if trenches else None
    frames["trench_zones"] = _frame(zones, crs) if zones else None
    return frames


def _trench_frames(S: PackageScene) -> dict[str, Any]:
    """The trench designs as lines and as their ends for the field, the undecided volumes and the
    columns that came near a target."""

    crs = f"EPSG:{S.epsg}"
    lines, ends = [], []
    for trench in S.trench_designs:
        row = trench["row"]
        fields = {
            "trench": trench["name"],
            "design_id": trench["design_id"],
            "programme": trench["programme"],
            "target_id": trench["region_id"],
            "azimuth_grid_deg": round(trench["azimuth_grid"], 1),
            "azimuth_true_deg": round(trench["azimuth_true"], 2),
            "azimuth_magnetic_deg": round(trench["azimuth_magnetic"], 2),
            "length_m": round(float(row["length_m"]), 1),
        }
        lines.append(
            {
                **fields,
                **{key: row.get(key) for key in TRENCH_FIELDS},
                "geometry": trench["line"],
            }
        )
        ends += [
            {
                **fields,
                "end": end["end"],
                "easting": round(end["e"], 2),
                "northing": round(end["n"], 2),
                "rl_m": round(end["z"], 2),
                "longitude": round(float(end["lon"]), 7),
                "latitude": round(float(end["lat"]), 7),
                "geometry": Point(end["e"], end["n"]),
            }
            for end in trench["ends"]
        ]
    footprints = [(volume, region_footprint(S, volume["cells"])) for volume in S.undecided]
    undecided = [
        {
            "region_id": volume["region_id"],
            "cells": len(volume["cells"]),
            "persistence_max": num(volume["row"].get("persistence_max")),
            "geometry": polygon,
        }
        for volume, footprint in footprints
        for polygon in getattr(footprint, "geoms", [footprint])
    ]
    e, n, _ = S.grid.centres()
    half = S.grid.cell / 2
    near = [
        {
            "persistence_max": round(float(value), 4),
            "geometry": box(e[a] - half, n[b] - half, e[a] + half, n[b] + half),
        }
        for a, b, value in zip(
            S.near_miss["i"], S.near_miss["j"], S.near_miss["persistence"], strict=True
        )
    ]
    return {
        "proposed_trenches": _frame(lines, crs),
        "trench_ends": _frame(ends, crs),
        "undecided_volumes": _frame(undecided, crs),
        "near_miss_columns": _frame(near, crs),
    }


#: The trench design columns the proposed trenches' table carries.
TRENCH_FIELDS = (
    "orientation", "ground_length_m", "expected_target_m", "target_m_p10", "target_m_p50",
    "target_m_p90", "crossing_fraction", "expected_target_m_per_m", "regions_crossed",
    "slope_max_deg", "reach_m", "background_margin_m",
)  # fmt: skip


def _proposed_trench_style(S: PackageScene, geometry_type: int = 1):
    """One category per trench in the colour the plan gives it, a programme trench drawn wide and
    an option dashed; their ends as dots of the same colour."""

    from mining_pipeline.products.drill_package_trenches import trench_colour

    def style(frame) -> str:
        categories = []
        for trench in S.trench_designs:
            colour = trench_colour(S, trench)
            symbol = (
                _marker(colour, 3.2 if trench["programme"] else 2.0)
                if geometry_type == 0
                else _line(colour, 2.6, "-")
                if trench["programme"]
                else _line(colour, 0.9, "--")
            )
            label = trench["name"] + ("" if trench["programme"] else " (option)")
            categories.append((trench["name"], label, symbol))
        return _by("trench", categories, geometry_type)

    return style


def _near_miss_style(S: PackageScene):
    """The plan's classes of a column's largest persistence, on the persistence palette."""

    from mining_pipeline.products.drill_package_trenches import NEAR_MISS_ALPHA, near_miss_classes
    from mining_pipeline.products.qgis_project import graduated_qml, polygon_fill

    def style(frame) -> str:
        classes = near_miss_classes(S)
        cmap = color_ramps.colormap("persistence")
        symbols = [
            polygon_fill(
                _rgba(matplotlib.colors.to_hex(cmap(min(1.0, (low + high) / 2))), NEAR_MISS_ALPHA),
                _rgba("white", 0.0),
                0.0,
            )
            for low, high in classes
        ]
        edges = [classes[0][0], *(high for _, high in classes)]
        return graduated_qml("persistence_max", edges, symbols, geometry_type=2, label_precision=1)

    return style


def _context_frames(D: PackageDrawing) -> dict[str, Any]:
    """The soil stations, the outlines and the structure the sheets draw around the designs."""

    S = D.scene
    crs = f"EPSG:{S.epsg}"
    frames: dict[str, Any] = {}
    stations = soil_ratios(D)
    if len(stations):
        soil = stations.assign(
            fence_ppm=stations.element.map(S.soil_fences),
            fence_ratio=stations.ratio,
            geometry=[Point(e, n) for e, n in zip(stations.easting, stations.northing, strict=True)],
        )[["population", "sample_id", "element", "value_ppm", "fence_ppm", "fence_ratio",
           "infill", "easting", "northing", "geometry"]]  # fmt: skip
        frames["soil_stations"] = _frame(soil[~soil.infill].to_dict("records"), crs)
        frames["soil_stations_pxrf"] = _frame(soil[soil.infill].to_dict("records"), crs)
    if S.licence is not None:
        frames["licence"] = _frame([{"geometry": g} for g in S.licence.geometry], crs)
    frames["areas"] = _frame(
        [{"name": name, "geometry": g} for name, frame in S.areas for g in frame.geometry], crs
    )
    frames["analysis_extent"] = _frame([{"geometry": g} for g in S.extent.geometry], crs)
    frames["survey_coverage"] = _frame(
        [{"geometry": g} for frame in S.coverage for g in frame.geometry], crs
    )
    if S.structure is not None:
        frames.update(_structure_frames(S, crs))
    return frames


def _structure_frames(S: PackageScene, crs: str) -> dict[str, Any]:
    M = S.structure
    frames: dict[str, Any] = {}
    lines = []
    for row in M.lines.to_dict("records") if len(M.lines) else []:
        for part in getattr(row["geometry"], "geoms", [row["geometry"]]):
            if isinstance(part, LineString) and not part.is_empty:
                lines.append({"source": row["source"], "geometry": part})
    frames["structure_lines"] = _frame(lines, crs)
    if len(M.pieces):
        shared = M.pieces[M.pieces.corroborated_by.astype(str) != ""]
        frames["structure_corroborated"] = _frame(
            [{"source": r.source, "strike_deg": round(float(r.strike_deg), 1),
              "corroborated_by": str(r.corroborated_by), "geometry": r.geometry}
             for r in shared.itertuples()],
            crs,
        )  # fmt: skip
    if len(M.euler):
        frames["euler_solutions"] = _frame(
            [{"structural_index": float(r.structural_index), "kind": _euler_kind(r.structural_index),
              "geometry": Point(r.easting, r.northing)} for r in M.euler.itertuples()],
            crs,
        )  # fmt: skip
    attitudes = []
    for r in M.attitudes.itertuples() if len(M.attitudes) else []:
        strike = math.radians(r.dip_direction_deg - 90.0)
        dx, dy = math.sin(strike) * STRIKE_HALF_M, math.cos(strike) * STRIKE_HALF_M
        toward = math.radians(r.dip_direction_deg)
        tick = (
            r.easting + math.sin(toward) * DIP_TICK_M,
            r.northing + math.cos(toward) * DIP_TICK_M,
        )
        attitudes.append(
            {"trench": r.trench, "at_m": float(r.at_m), "dip_direction_deg": float(r.dip_direction_deg),
             "dip_deg": float(r.dip_deg), "easting": float(r.easting), "northing": float(r.northing),
             "geometry": MultiLineString([[(r.easting - dx, r.northing - dy), (r.easting + dx, r.northing + dy)],
                                          [(r.easting, r.northing), tick]])}
        )  # fmt: skip
    frames["trench_attitudes"] = _frame(attitudes, crs)
    frames["logged_structure"] = _frame(
        [{"hole_id": r.hole_id, "from_m": float(r.from_m), "to_m": float(r.to_m), "text": r.text,
          "geometry": Point(r.easting, r.northing)}
         for r in (M.logged.itertuples() if len(M.logged) else [])],
        crs,
    )  # fmt: skip
    return frames


def _euler_kind(index: float) -> str:
    return "index 1: thin dyke or sill edge" if float(index) == 1.0 else "index 0: contact"


# ---- styles: each table as the sheets draw it ---------------------------------------------------
def _rgba(colour: str, alpha: float = 1.0) -> str:
    from matplotlib.colors import to_rgb

    red, green, blue = (round(value * 255) for value in to_rgb(colour))
    return f"{red},{green},{blue},{round(alpha * 255)}"


def _marker(colour: str, size_pt: float, shape: str = "circle", outline: str = "black"):
    from mining_pipeline.products.qgis_project import point_symbol

    kind, props = point_symbol(_rgba(colour), size_pt * POINT_MM)
    return kind, {**props, "name": shape, "outline_color": _rgba(outline)}


def _line(colour: str, width_pt: float, dash: str = "-", alpha: float = 1.0):
    from mining_pipeline.products.qgis_project import line_symbol

    kind, props = line_symbol(_rgba(colour, alpha), width_pt * POINT_MM)
    return kind, {**props, "line_style": DASHES[dash]}


def _single(symbol, geometry_type: int) -> str:
    from mining_pipeline.products.qgis_project import single_symbol_qml

    return single_symbol_qml(symbol, geometry_type=geometry_type)


def _by(column: str, categories, geometry_type: int) -> str:
    from mining_pipeline.products.qgis_project import categorized_qml

    return categorized_qml(column, list(categories), geometry_type=geometry_type)


def _designs(colours: dict[str, str], symbol, geometry_type: int):
    """One category per design in the colour the sheets give it: the first programme hole green,
    the others in turn, the Pareto-optimal options sky blue."""

    def style(frame) -> str:
        categories = [
            (row.design_id, row.drill_hole_id or f"{row.design_id} (option)",
             symbol(colours.get(row.design_id, OPTION_COLOUR), bool(row.drill_hole_id)))
            for row in frame.drop_duplicates("design_id").itertuples()
        ]  # fmt: skip
        return _by("design_id", categories, geometry_type)

    return style


def _interval_style(frame) -> str:
    return _single(_line(REGION_COLOUR, 4.5, alpha=0.6), 1)


def _hole_style(frame) -> str:
    roles = sorted(set(frame.role.astype(str)))
    return _by("role", [(role, f"drilled hole ({role})",
                         _marker(color_ramps.hole_colour(role == "historical"), 7.0, "square"))
                        for role in roles], 0)  # fmt: skip


def _trench_style(frame) -> str:
    return _single(_line(color_ramps.TRENCH_COLOUR, 3.0, alpha=0.85), 1)


def _soil_style(shape: str):
    """The plan's four classes of a station's strongest element over its fence."""

    def style(frame) -> str:
        from mining_pipeline.products.qgis_project import graduated_qml

        # A ratio on a class edge belongs to the higher class on the plan; QGIS gives it to the
        # lower, so each inner edge sits a hair below its value.
        top = max(2.0 + 1e-6, float(frame.fence_ratio.max()) + 1e-6)
        edges = [min(0.0, float(frame.fence_ratio.min())), 0.5 - 1e-6, 1.0 - 1e-6, 2.0 - 1e-6, top]
        scale = 0.85 if shape == "diamond" else 1.0
        symbols = [_marker(colour, SOIL_SIZES[low] * 1.35 * scale, shape)
                   for low, _, colour, _ in SOIL_CLASSES]  # fmt: skip
        return graduated_qml("fence_ratio", edges, symbols, geometry_type=0, label_precision=2)

    return style


def _footprint_style(frame) -> str:
    from mining_pipeline.products.qgis_project import polygon_fill

    return _single(
        polygon_fill(_rgba(REGION_COLOUR, 0.25), _rgba(REGION_COLOUR), 1.2 * POINT_MM), 2
    )


def _spread_style(frame) -> str:
    return _outline(REGION_COLOUR, 0.8, "--")(frame)


def _ip_style(frame) -> str:
    return _single(_line("purple", 1.6), 1)


def _coverage_style(frame) -> str:
    from mining_pipeline.products.qgis_project import polygon_fill

    kind, props = polygon_fill(_rgba("teal", 0.07), _rgba("teal"), 1.0 * POINT_MM)
    return _single((kind, {**props, "outline_style": DASHES["-."]}), 2)


def _outline(colour: str, width_pt: float, dash: str = "-"):
    def style(frame) -> str:
        from mining_pipeline.products.qgis_project import polygon_outline

        kind, props = polygon_outline(_rgba(colour), width_pt * POINT_MM)
        return _single((kind, {**props, "outline_style": DASHES[dash]}), 2)

    return style


def _structure_style(frame) -> str:
    present = set(frame.source)
    return _by("source", [(source, source, _line(colour, width, dash))
                          for source, (colour, width, dash) in LINE_STYLES.items()
                          if source in present], 1)  # fmt: skip


def _corroborated_style(frame) -> str:
    return _single(_line(CORROBORATED, 5.0, alpha=0.45), 1)


def _attitude_style(frame) -> str:
    return _single(_line("black", 1.1), 1)


def _euler_style(frame) -> str:
    return _by("kind", [(_euler_kind(1.0), _euler_kind(1.0), _marker("#006d2c", 3.2, "cross")),
                        (_euler_kind(0.0), _euler_kind(0.0), _marker("#525252", 3.2, "cross2"))],
               0)  # fmt: skip


def _logged_style(frame) -> str:
    return _single(_marker(LOGGED_COLOUR, 4.5, "diamond"), 0)


# ---- the files ---------------------------------------------------------------------------------
def write_outputs(
    D: PackageDrawing,
    folder: Path,
    stem: str,
    *,
    table: pd.DataFrame,
    survey: pd.DataFrame,
    tables: dict[str, tuple[pd.DataFrame, str]],
    files: Sequence[Any],
    title: str = "drill designs",
) -> list[str]:
    """The GeoPackage, the QGIS project titled ``title`` after the area, the sources list and the
    tables behind the design pages, in ``folder``; returns the GeoPackage's tables with their
    feature counts.

    The tables keep the names the design pages give them and the encoding a spreadsheet opens
    them in: a byte-order mark where they hold text beyond ASCII, such as rock-unit names.
    """

    S = D.scene
    drawn = layers(D, table, survey)
    package_outputs.write_outputs(
        folder, stem, title=f"{S.title}: {title}", epsg=S.epsg, layers=drawn, files=files,
        background=D.background,
    )  # fmt: skip
    for name, (frame, encoding) in tables.items():
        path = folder / "tables" / f"{name}.csv"
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_bytes(path, frame.to_csv(index=False, lineterminator="\n").encode(encoding))
    return [f"{layer.name} ({len(layer.frame)})" for layer in drawn]


# ---- the closing sheets ------------------------------------------------------------------------
def closing_sheets(
    D: PackageDrawing, provenance, stem: str, statements: Sequence[str] | None = None
) -> list[sheet_package.Sheet]:
    """The Methods and Sources sheets every report ends with; ``statements`` are the Methods
    sheet's, the drill package's (:func:`methods`) where none are given.

    The runs are listed without the statements their facts record: the package's own statements
    describe what each page draws, and a drill design package carries no statement of limits.
    """

    from dataclasses import replace

    S = D.scene
    runs, files = provenance
    statements = methods(D) if statements is None else list(statements)
    return package_outputs.provenance_sheets(
        S.title, statements=statements, runs=[replace(run, qualification="") for run in runs],
        files=files, epsg=S.epsg, terrain=S.terrain_path, sources_name=f"{stem}_Sources.csv",
        background=D.background,
    )  # fmt: skip


#: How a hole's class and value were taken, by what the hole-value run's values rest on.
VALUE_METHODS = {
    "targets": "Class and value: each hole's row of the drilling.hole-value run drawn with the "
    "package. A resource hole's predicted target interval lies in an area or passes through a "
    "body the deposit-value run values as a go; an exploration hole's value of information "
    "(Eidsvik, Mukerji and Bhattacharjya 2015: what the go rule's decision on the target it "
    "learns about pays after each of its possible results less what the decision now pays, "
    "averaged over the results by the target's relative weights and taken times its hit "
    "fraction) exceeds its cost, its length at the declared cost per metre and its cost per "
    "hole. Target values are the mean and P10-P90 of the deposit-value run, from published "
    "grade-tonnage models. Each hole's value of information is of one target, named with it; "
    "the values of holes whose value is of the same target are alternatives, not a sum, since "
    "a second hole into a target reads the same kinds of evidence as the first, and each hole "
    "names the other drawn holes valued on its target.",
    "realisations": "Class and value: each hole's row of the drilling.hole-value run drawn with "
    "the package, which takes the drill calculation's own value of each design: the value of "
    "the hole's information drilled first and alone, as the run's economic contingent plan "
    "values its first hole (Eidsvik, Mukerji and Bhattacharjya 2015: what the go rule's "
    "decision on the linked target pays after the hole's log less what it pays now, averaged "
    "over the logs the hole could read in the run's realisations, each worth its deposit "
    "type's mean value from published grade-tonnage models where it holds the target in a "
    "target volume), set against its cost, its length at the declared cost per metre and its "
    "cost per hole. A resource hole is aimed at a decided target volume of a target the go rule "
    "decides a go over the realisations; an exploration hole's value exceeds its cost, or it is "
    "the first hole of the economic plan. The target each hole's predicted interval lies in is "
    "given with the deposit-value run's mean and P10-P90. Every hole's value is of the one "
    "linked target, so the values of holes are alternatives, not a sum.",
}


def _value_methods(S: PackageScene) -> list[str]:
    """The statements of how the drawn holes' classes and values were taken and of which
    economics the package was drawn with, and why."""

    record = economics_record(S)
    if record["drill_run_economics"] == "off":
        return [
            "Economics: the drill calculation is geological alone (its deposit-type link's "
            f"economics is off: {record['why']}); no hole is valued or classed."
        ]
    if getattr(S, "hole_values", None) is None:
        return (
            [
                "Economics: the drill calculation values its designs and draws an economic "
                "contingent plan (its deposit-type link's economics is on); the package was given "
                "no hole-value run, so it draws no class or value."
            ]
            if record["drill_run_economics"] == "on"
            else []
        )
    found = [VALUE_METHODS.get(str(record["basis"]), VALUE_METHODS["targets"])]
    worthless = record["types_counted_worth_nothing"]
    why = f"the economic inputs stand as the hole-value run gives them ({record['status']})" + (
        "; deposit types the deposit-value run does not value count as worth nothing ("
        + ", ".join(f"{name}, {share:.0%} of the realisations" for name, share in worthless.items())
        + "), so every value is a lower bound by their share"
        if worthless
        else ""
    )
    if record["economics_filter"]:
        found.append(
            "Economics filters the drawn holes (economics_filter on): only the programme holes "
            "and Pareto-optimal options the hole-value run classes as resource or exploration "
            "holes are drawn, with the contingent plans' holes among them. The values rest on "
            f"what follows: {why}."
        )
    else:
        found.append(
            "Economics informs and chooses nothing (economics_filter off): every programme "
            "hole, Pareto-optimal option and design of a contingent plan is drawn whatever its "
            "value, and a hole whose value does not exceed its cost carries its value with no "
            f"class. The values are shown and not acted on because {why}."
        )
    rigs = (getattr(S, "hole_value_facts", None) or {}).get("rig_time")
    if rigs:
        found.append(
            "Time on the rigs: each drawn hole's days on each of the company's rigs are the "
            f"hole-value run's. {rigs['statement']} The days drilling are at the rig's pooled "
            "rate with the range of its slowest and fastest measured hole, and each hole adds "
            "the rig's mean move; the hole-value run's facts give the method in full."
        )
    return found


def _plan_methods(S: PackageScene) -> list[str]:
    """The statements of how the run's contingent plans were drawn."""

    drawn = _drawn_plans(S)
    if not drawn:
        return []
    plans = [table for _, table, _ in drawn]
    eced = any("policy" in plan and (plan["policy"] == "eced").any() for plan in plans)
    files = (
        "Adaptive_Programme.csv and Adaptive_Programme_Economic.csv"
        if len(drawn) > 1
        else "Adaptive_Programme.csv"
    )
    found = []
    if len(drawn) > 1:
        found.append(
            "Contingent plans: the run draws two with one machinery on the same scenarios, the "
            "geological plan on the hole search's own score (information about the "
            "interpretations and target metres, less metres drilled) and the economic plan on "
            "the value of information in USD under the go rule; the geological plan is given "
            "first, and the economics chooses neither the programme nor it."
        )
    if eced:
        found.append(
            f"Contingent plan: the run's own ({files}), by ECED (Chen, Hassani and Krause 2017): "
            "after each result the hole that best settles the decision per unit of cost, given "
            "the run's realisations re-weighted by Bayes' rule with the logging channel the "
            "designs were scored with, until the decision is settled, no hole is worth its cost "
            "or the hole limit is reached. It is valued by playing it out on scenarios its "
            "choices did not read, beside the lookahead plan; the table gives its first hole "
            "and, for each group of that hole's results, the next action most of the group "
            "takes."
        )
    else:
        found.append(
            f"Contingent plan: the run's own ({files}). A first hole and, for each group of its "
            "possible results, the next hole or none, chosen by looking ahead over the run's "
            "realisations re-weighted by Bayes' rule with the logging channel the designs were "
            "scored with (Mern et al. 2024, arXiv:2410.10610); results are grouped by the "
            "weights they leave. Probabilities and values are taken on scenarios apart from "
            "those the holes were chosen on."
        )
    return found


def volume_method(S: PackageScene) -> str:
    """How the target volumes are drawn, in the words of the Methods sheet."""

    return (
        "Target volumes: the run's regions rebuilt from Target_Model.npz (26-connected cells whose "
        "persistence is decided at or above the run's threshold, the lower end of its 95 % "
        "interval over the run's realisations reaching it, at least its minimum cells, ranked "
        "largest first, checked cell for cell against Target_Regions.csv), each named by the "
        "nearest IP line and station (line@station) where a line passes within twice its lateral "
        f"support, else by its centre; its dashed extent is the union of the regions of the run's "
        f"other {S.sets} that share a cell with it."
    )


def methods(D: PackageDrawing) -> list[str]:
    """What the package draws and how, in the words of its Methods sheet."""

    S = D.scene
    settings = S.settings
    deepest = settings.doi_surface == "deepest"
    drawn = (
        f"the declared holes {', '.join(settings.declared)} in that order"
        if settings.declared
        else "its programme and Pareto-optimal options"
    )
    designs = (
        f"Drawn from drill calculation run {S.run_id}{S.at}: its target volumes and {drawn}, with "
        "entry, exit and hit fraction as the run's design tables give them. The first drawn hole "
        "is green and lies over every other hole on every page."
    )
    if settings.renumber_by == "hit":
        designs += (
            " Programme holes are numbered by deviated hit fraction; the run's ids are kept in "
            "run_hole_id."
        )
    statements = [designs, volume_method(S)]
    if S.variant:
        statements.append(
            f"Targets and designs at {S.variant_label} from {S.design_root.name}; holes, geology, "
            "soil and geophysics from the base run."
        )
    statements += _value_methods(S) + _plan_methods(S)
    geophysics = (
        "Geophysics: the nearest declared 2.5-D IP section within its lateral support, at its "
        "own elevations shifted per station to the package's terrain, between the line's first "
        "and last electrode; the declared scalar susceptibility models, the finest cell where "
        f"several reach a point. Drawn on a {DISPLAY_STEP_M:g} m section grid, interpolated "
        "linearly for display between the centres of the model cells: an IP line's cells in its "
        "station and elevation (resistivity in log10), the magnetic models' cells the section "
        "cuts, each model among its own, so chargeability, resistivity and susceptibility are "
        "drawn alike and every value, peak and low drawn is a cell's; the half-cell beyond the "
        "outermost centres takes its containing cell's value, each column's uppermost cell is "
        "drawn up to the ground (the cells follow the terrain only in steps of a cell), and "
        "nothing is smoothed. The colour "
        "stretches, the chargeable threshold, the depths of investigation and every value quoted "
        "are the cells' own, read as the drill calculation reads the models."
    )
    ip_rule = (
        "the base of the deepest admitted cell"
        if deepest
        else "the top of the shallowest cell not admitted"
    )
    magnetic_rule = (
        "deepest depth at which the cells' sensitivity index is still at or below"
        if deepest
        else "depth at which the cells' sensitivity index first exceeds"
    )
    mag_core = D.mag_core_m if np.isfinite(D.mag_core_m) else 25.0
    doi = (
        "Depth of investigation: one surface per IP line by the run's own rule "
        f"(geophysics.ip.member_doi = {S.ip_member_doi}: a cell is admitted where its "
        f"{S.ip_doi_words} at or below {S.ip_doi_level:g}), at every electrode station "
        f"{ip_rule}, a running median over {DOI_MEDIAN_STATIONS} stations; for magnetics the "
        f"{magnetic_rule} {S.mag_doi_level:g} in every section column, a running median over "
        f"{DOI_MEDIAN_MAG_CELLS * mag_core:.0f} m. "
    )
    if settings.doi_fade_floor >= 1.0:
        doi += "The models are drawn in full colour throughout, the surface as a thin line."
    else:
        doi += (
            f"Full colour above it; below, the opacity falls linearly to "
            f"{settings.doi_fade_floor:g} at the same surface taken at the threshold + "
            f"{settings.doi_fade_band:g}."
        )
    statements += [
        "Sections: vertical planes along each hole's grid azimuth at true scale "
        f"({settings.section_window_m:.0f} m window); long sections along each IP line and along "
        "the long axis of each target volume no line passes over, where a drawn hole passes within "
        f"the long section's window ({settings.long_window_m:.0f} m; the nearest where none does, "
        "every one in a package of no hole), each drawn at true scale across a page of its own "
        "for chargeability, for resistivity and for magnetic susceptibility. Holes within the "
        "window are projected with their distance"
        + (f"; drilled holes carry their {composite_words(S)}." if S.holes else "."),
        geophysics,
        doi,
        f"Colours: chargeability {palette_name('chargeability')}, linear per IP line from the "
        "2nd to the 98th percentile of its admitted cells inside the electrode spread, with a "
        "dashed contour at the line's chargeable threshold; resistivity "
        f"{palette_name('resistivity')}, per line in log10 over the same percentiles, cells held "
        "at a resistivity bound left out of the stretch; susceptibility "
        f"{palette_name('susceptibility')}, linear from 0 to {D.chi_top:g} SI (the larger of "
        f"{CHI_DISPLAY_FLOOR_SI:g} SI and the 98th percentile, {D.chi_p98:.4g} SI, of the drawn "
        f"cells inside the magnetic DOI; {D.chi_display_share:.1%} of them lie above it); "
        f"composites {palette_name('concentration')}, log10 from the 5th percentile to the "
        "maximum of each element's composites.",
        "Quoted values: every value in the text, tables and GeoPackage is the model's own cell "
        "value along the planned path, sampled every 2.5 m. IP values come from the cells the "
        "drill calculation counts, inside the electrode span and clear of the inversion bounds "
        "the base model records (model_support.at_bound); an interval with none reads 'not "
        "resolved'. Rock: the most likely class of the run's weighted geological models.",
        "Holes: deviation envelope p5-p95 of the run's deviation model, seeded from the "
        "specification's seed and the design id; vertical depth = along-hole depth x sin(dip) on "
        "the planned path; RL = collar RL minus vertical depth. Azimuths: grid from the run; true "
        "= grid + convergence; magnetic = true - IGRF-14 declination at the collar on "
        f"{settings.declination_date.isoformat()}.",
        soil_method(
            "a design quotes the stations within 75 m of its target zone's plan trace or its "
            "volume's footprint"
        ),
    ]
    statements += joint_methods(D) + ip_reading_methods(S)
    statements += logged_trench_methods(S) + no_hole_methods(S)
    held = [
        *(["collars with WGS 84 longitude and latitude, planned traces, the 10 m survey, the "
           "target along each hole"] if S.designs else []),
        *(["the undecided volumes and the columns that came near a target"]
          if S.undecided or len(S.near_miss["persistence"]) else []),
        *(["target volumes"] if S.volumes else []),
        *(["drilled holes"] if S.holes else []),
        *(["IP lines"] if S.ip_lines else []),
        *(["trenches and their logged zones"] if S.trenches else []),
        *(["soil stations"] if S.soil is not None and S.soil_fences else []),
        "outlines",
        *(["the structure sheet's lines and points"] if S.structure is not None else []),
    ]  # fmt: skip
    outputs = (
        f"GeoPackage: {', '.join(held[:-1])} and {held[-1]}, each table styled as the sheets "
        "draw it; the QGIS project groups them as the sheets do."
    )
    if S.designs:
        outputs += (
            " Tables: the design table, the planned survey, the values along each hole and the "
            "expected intervals."
        )
    statements.append(outputs)
    return statements


def soil_method(quoted: str = "") -> str:
    """How the soil stations are read and drawn; ``quoted`` says which a page quotes."""

    return (
        "Soil: the stations the run's surface stage used (04_surface/Surface_<element>_Stations"
        ".csv), laboratory assays as reported and pXRF converted to the laboratory scale where "
        "the laboratory took no sample"
        + (f"; {quoted}." if quoted else ".")
        + " On the plan each station takes the class of its strongest element over that "
        "element's fence."
    )


def logged_trench_methods(S: PackageScene) -> list[str]:
    """How the trenches already dug and logged are drawn, where the package draws any."""

    if not S.trenches:
        return []
    zones = "; ".join(f"{T['id']}: {T['zone_text'] or 'no named zone'}" for T in S.trenches)
    return [
        "Trenches: logged zones from the trench interval tables, laid along the trench by the "
        f"logged length; {zones}."
    ]


def no_hole_methods(S: PackageScene) -> list[str]:
    """The Methods statements on the undecided volumes, the near-miss ground, why no (target)
    hole was designed and how the near-miss or best exploration holes were chosen."""

    out = [
        "Undecided volumes (cells whose persistence interval could reach the bar but does not "
        "decide it, 26-connected, at least the run's minimum cells, rebuilt from Target_Model.npz "
        "and checked against Undecided_Regions.csv) are outlined dotted"
        + (
            f"; every column whose persistence reaches {S.near_miss['floor']:g} somewhere down it "
            "is shaded on the plan by the largest it reaches, in steps of a tenth, on the "
            "persistence palette, to show how near the area came to a target."
            if len(S.near_miss["persistence"])
            else "."
        )
    ]
    if not S.no_hole["designed"]:
        out.append(f"No {'target ' if S.designs else ''}hole: {S.no_hole['statement']} From the "
                   "run's own records (Search_Coverage.csv, Target_Summary.json, Target_Model.npz).")  # fmt: skip
    if S.tier_record.get("method") and any(d["tier"] != TARGET for d in S.designs):
        out.append(f"Hole tiers (Hole_Tier_Grounds.csv): {S.tier_record['method']}")
    bodies = (S.tier_record.get("deposit_bodies") or {}).get("rule")
    if bodies and any(d["tier"] == "deposit body" for d in S.designs):
        out.append(f"Deposit-body holes (Deposit_Body_Holes.csv): {bodies}")
    return out


def inputs(S: PackageScene) -> list[dict[str, str]]:
    """Every file the package read, with what it was read as."""

    from mining_pipeline.core.datasets.fingerprints import sha256_file

    out = []
    for label, path, digest in dict.fromkeys(S.inputs):
        path = Path(path)
        record = {"input": label, "path": str(path)}
        if digest and path.is_file():
            record["sha256"] = sha256_file(path)
        if record not in out:
            out.append(record)
    return out


def read_files(S: PackageScene) -> list[Path]:
    """The files the package read itself, for its lineage."""

    return [Path(path) for _, path, _ in dict.fromkeys(S.inputs) if Path(path).is_file()]
