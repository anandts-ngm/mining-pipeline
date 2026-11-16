"""``drilling.hole-value``: every candidate hole of a finished drill calculation classed and ranked
by the value of what it would learn about the targets it tests, less what it costs.

The workflow only orchestrates. The candidates and their forecasts are the drill calculation's
(``06_designs``); the targets, their relative weights and values the deposit-value run's, read
back from its package (``products.deposit_value.read_results``), with the deposit-hypotheses run
it valued for the bodies' depths and for the evidence each target has already shown, which a
hole is not credited with again; the licence's compiled hypotheses give the likelihood rows a
hole's results are drawn from. The value of information is ``core.economics.information_value``'s
and the outputs ``products.hole_value``'s.

It is an operation of its own rather than a stage of ``drilling.calculate`` because it weighs
the calculation's finished designs against the economic inputs, which are proposals the owner
will revise: a revised price or cost revalues the holes in seconds, where the calculation takes
hours, and the calculation's evidence stays apart from the deposit models it does not read. It
designs and moves no hole.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from mining_pipeline.core.datasets.paths import beside

__all__ = ["HoleValueSpec", "candidates", "execute", "source_paths"]

DESIGNS = "06_designs"
#: How candidates of the same class and net value are ordered.
CANDIDATE_ORDER = ("programme", "declared", "option")


class HoleValueSpec(BaseModel):
    """The native specification: the licence's hypotheses (the file both runs were scored and
    valued with), the declared economic inputs (whose ``drilling`` block costs a hole), and how
    many results of a crossing hole are drawn per target with the seed they are drawn from."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    project: str = Field(min_length=1)
    epsg: int
    hypotheses: str = Field(min_length=1)
    economics: str = Field(min_length=1)
    draws: int = Field(ge=1000)
    seed: int


def source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """The licence's hypotheses with the catalogue and library behind them, and the economic
    inputs."""

    from mining_pipeline.engine.workflows import deposit_hypotheses

    found = deposit_hypotheses.source_paths({**spec, "detail_areas": []}, base)
    found.append(beside(spec["economics"], base))
    return [path for path in dict.fromkeys(found) if path.exists()]


def candidates(drill: Path) -> pd.DataFrame:
    """Every hole the drill calculation in ``drill`` forecast: its programme holes, its other
    searched options and its declared holes, each once, with the share of plausible models in
    which it meets its target (over its deviated paths where the run forecast them)."""

    folder = Path(drill) / DESIGNS

    def read(name: str) -> pd.DataFrame:
        path = folder / name
        return pd.read_csv(path, dtype={"design_id": str}) if path.is_file() else pd.DataFrame()

    programme, options, declared = (
        read("Drill_Programme.csv"),
        read("Design_Options.csv"),
        read("Declared_Designs.csv"),
    )
    frames = []
    if len(programme):
        frames.append(
            programme.assign(candidate="programme", hole_id=programme.drill_hole_id.astype(str))
        )
    taken = set(programme.design_id) if len(programme) else set()
    if len(options):
        rest = options[~options.design_id.isin(taken)]
        frames.append(rest.assign(candidate="option", hole_id=rest.design_id))
    if len(declared):
        evaluated = declared[declared.status.astype(str) == "evaluated"]
        frames.append(evaluated.assign(candidate="declared", hole_id=evaluated.design_id))
    if not frames:
        return pd.DataFrame()
    found = pd.concat(frames, ignore_index=True)
    planned = pd.to_numeric(found["hit_fraction"], errors="coerce")
    deviated = pd.to_numeric(
        found.get("deviated_hit_fraction", pd.Series(np.nan, index=found.index)), errors="coerce"
    )
    return found.assign(
        crossing_share=deviated.fillna(planned),
        crossing_basis=np.where(deviated.notna(), "deviated paths", "planned path"),
        entry_m=pd.to_numeric(found["entry_m_p50"], errors="coerce"),
        exit_m=pd.to_numeric(found["exit_m_p50"], errors="coerce"),
    )


def decided_regions(drill: Path) -> dict[str, bool]:
    """Whether each target region of the drill calculation in ``drill`` is decided: its cells'
    persistence reaches the bar at the lower end of their interval, in a group of at least the
    run's minimum cells (``target_model.PersistenceRule``). A run that drew its regions so says
    every region is; for an earlier run, which drew them on the persistence itself, each region
    is judged again from its persistence and the realisations it drew."""

    from mining_pipeline.core.drilling.package_scene import region_ranks
    from mining_pipeline.core.interpretation.target_model import persistence_rule
    from mining_pipeline.core.interpretation.volume_stack import target_components

    folder = Path(drill) / "05_targets"
    model = np.load(folder / "Target_Model.npz")
    try:
        table = pd.read_csv(folder / "Target_Regions.csv")
    except pd.errors.EmptyDataError:
        table = pd.DataFrame(columns=["region_id", "cells"])
    ids = [str(region) for region in table.get("region_id", [])]
    if "persistence_lower" in model.files:
        return dict.fromkeys(ids, True)
    spec = json.loads((Path(drill) / "Operation_Native_Spec.json").read_text(encoding="utf-8"))
    count = json.loads((folder / "Target_Summary.json").read_text(encoding="utf-8"))["realisations"]
    bar = float(spec["targets"]["persistence_threshold"])
    minimum = int(spec["targets"]["minimum_cells"])
    shape = tuple(int(v) for v in model["shape"])
    ranks = region_ranks(spec, model, table)
    lower, _ = persistence_rule().bounds(model["persistence"], int(count))
    found = {}
    for rank, region in enumerate(ids, start=1):
        _, kept = target_components(
            ((ranks == rank) & (lower >= bar)).reshape(shape), minimum_cells=minimum
        )
        found[region] = bool(kept)
    return found


def _same(a, b) -> bool:
    try:
        return math.isclose(float(a), float(b), rel_tol=1e-9, abs_tol=1e-9)
    except TypeError, ValueError:
        return str(a) == str(b)


def _check_economics(economics, value_run) -> None:
    """Refuse economic inputs other than those the value run valued with: the holes would be
    costed and the targets valued by two different files."""

    from mining_pipeline.products.deposit_value import economic_inputs

    valued = value_run.economic_inputs
    declared = economic_inputs(economics).set_index("input")["value"]
    changed = [
        name
        for name, value in zip(valued["input"], valued["value"], strict=True)
        if not str(name).startswith("drilling.")
        and (name not in declared or not _same(declared[name], value))
    ]
    if changed:
        raise ValueError(
            f"{value_run.run_id} valued with other economic inputs than the file given "
            f"({changed[:5]}): value the targets again with it first"
        )


def _evidence_held(hypotheses) -> dict[tuple[str, str], tuple[frozenset[str], dict]]:
    """What each target's relative weights already hold, by ``(kind, name)``: the evidence the
    deposit-hypotheses run observed at it, and for a body the kind of evidence it was drawn for
    with the levels that implies. A target the run observed nothing at is not listed."""

    from mining_pipeline.products.deposit_hypotheses import FOLDER

    try:
        table = pd.read_csv(hypotheses.folder / FOLDER / "tables" / "evidence_observed.csv")
    except pd.errors.EmptyDataError:
        table = pd.DataFrame(columns=["kind", "target", "evidence", "status"])
    observed = table[table["status"] == "observed"]
    names = {
        (str(kind), str(name)): frozenset(rows["evidence"].astype(str))
        for (kind, name), rows in observed.groupby(["kind", "target"])
    }
    selected = {}
    for body in hypotheses.facts["bodies"]:
        if "drawn_as" not in body:
            raise ValueError(
                f"{hypotheses.run_id} does not record what its bodies were drawn for, so a hole "
                "could be credited with it again: score the licence's hypotheses again first"
            )
        selected["body", str(body["name"])] = {
            kind: tuple(levels) for kind, levels in body["drawn_as"].items()
        }
    return {
        key: (names.get(key, frozenset()), selected.get(key, {})) for key in {*names, *selected}
    }


def _targets(value_run, rule, held) -> dict[tuple[str, str], Any]:
    """Each valued target's economics, checked against the run's own value and decision, with
    what its weights already hold (``held``, from ``_evidence_held``)."""

    from mining_pipeline.core.economics.information_value import TargetEconomics

    found = {}
    types = value_run.target_types
    for row in value_run.targets.to_dict("records"):
        key = (str(row["kind"]), str(row["target"]))
        observed, selected = held.get(key, (frozenset(), {}))
        mine = types[(types["kind"] == key[0]) & (types["target"].astype(str) == key[1])]
        if mine.empty:
            raise ValueError(f"{value_run.run_id} lists no deposit types for {key[1]}")
        weights = dict(zip(mine["type"], mine["relative_weight"].astype(float), strict=True))
        valued = mine["valued"] == "valued"
        target = TargetEconomics(
            key=f"{key[0]}:{key[1]}",
            kind=key[0],
            weights=weights,
            value_given_type=dict(
                zip(mine["type"][valued], mine["value_mean_given_type_usd"][valued], strict=True)
            ),
            paying_given_type=dict(
                zip(mine["type"][valued], mine["p_economic_given_type"][valued], strict=True)
            ),
            not_valued=frozenset(mine["type"][mine["valued"] == "not valued"]),
            decision=str(row["decision"]),
            observed=observed,
            selected=selected,
        )
        keys = list(weights)
        now = target.row(np.array([weights[k] for k in keys])[None, :], keys)
        row_now = {name: float(values[0]) for name, values in now.items()}
        if not (
            math.isclose(row_now["value_mean_usd"], row["value_mean_usd"], rel_tol=1e-6, abs_tol=1)
            and math.isclose(row_now["p_economic_low"], row["p_economic_low"], abs_tol=1e-6)
            and rule(row_now) == target.decision
        ):
            raise ValueError(
                f"{value_run.run_id}: the types of {key[1]} do not give its recorded value and "
                "decision"
            )
        found[key] = (target, row)
    return found


def _rank(holes: pd.DataFrame) -> pd.DataFrame:
    from mining_pipeline.core.economics.information_value import CLASSES

    order = holes.assign(
        _class=holes["hole_class"].map(CLASSES.index),
        _candidate=holes["candidate"].map(CANDIDATE_ORDER.index),
    ).sort_values(
        ["_class", "net_value_of_information_usd", "crossing_share", "_candidate", "hole_id"],
        ascending=[True, False, False, True, True],
        kind="stable",
    )
    return order.drop(columns=["_class", "_candidate"]).assign(rank=range(1, len(order) + 1))


def _information_groups(holes: pd.DataFrame) -> dict[tuple[str, str], pd.DataFrame]:
    """The ranked candidates ``holes`` whose value of information is of each target, by its
    ``(kind, name)``, best first: the largest value of information, then the run's rank.

    Their values are alternatives, not a sum: a second hole into a target reads the same kinds of
    evidence as the first, which the first's result would already hold (``new_readings``), so
    the drilling learns about the target what its best hole learns."""

    valued = holes[holes["information_target"].notna()]
    return {
        (str(kind), str(name)): group.sort_values(
            ["value_of_information_usd", "rank"], ascending=[False, True], kind="stable"
        )
        for (kind, name), group in valued.groupby(
            ["information_target_kind", "information_target"], sort=False
        )
    }


def _with_alternatives(
    holes: pd.DataFrame, groups: dict[tuple[str, str], pd.DataFrame]
) -> pd.DataFrame:
    """``holes`` with, for each, the other candidates whose value is of its target, in rank
    order."""

    others = {}
    for group in groups.values():
        ids = group.sort_values("rank")["hole_id"].astype(str).tolist()
        for hole in ids:
            others[hole] = "; ".join(other for other in ids if other != hole)
    return holes.assign(
        holes_sharing_information_target=[others.get(str(hole), "") for hole in holes["hole_id"]]
    )


def _programme_value(group: pd.DataFrame | None) -> dict[str, Any]:
    """A target's one value of information at programme level: its best hole's (``group``, from
    ``_information_groups``), with the holes whose value is of it in rank order."""

    if group is None or group.empty:
        return {
            "holes_valued_on_it": "",
            "best_hole": None,
            "programme_value_of_information_usd": math.nan,
            "programme_value_of_information_se_usd": math.nan,
        }
    best = group.iloc[0]
    return {
        "holes_valued_on_it": "; ".join(group.sort_values("rank")["hole_id"].astype(str)),
        "best_hole": best["hole_id"],
        "programme_value_of_information_usd": float(best["value_of_information_usd"]),
        "programme_value_of_information_se_usd": float(best["value_of_information_se_usd"]),
    }


def _hole_row(item, tested, targets, information, drilling, decided) -> dict[str, Any]:
    from mining_pipeline.core.economics.information_value import classify

    share = float(item["crossing_share"]) if math.isfinite(item["crossing_share"]) else 0.0
    region_decided = bool(decided.get(str(item.get("region_id")), False))
    rows = [(key, *targets[key]) for key in tested if key in targets]
    # A hole aimed at a target volume the realisations do not decide may still learn something,
    # but it cannot be a resource hole: whether the volume is there is itself undecided.
    go = [(key, row) for key, _target, row in rows if row["decision"] == "go" and region_decided]
    voi = {
        key: share * information[key]["value_of_information_given_crossing_usd"] for key, *_ in rows
    }
    if go:
        shown, row = max(go, key=lambda pair: pair[1]["value_mean_usd"])
    elif rows:
        shown = max(voi, key=lambda key: (voi[key], targets[key][1]["value_mean_usd"]))
        row = targets[shown][1]
    else:
        shown, row = None, {}
    value = max(voi.values(), default=0.0)
    best = max(voi, key=voi.__getitem__) if voi else None
    cost = drilling.hole_cost(float(item["planned_depth_m"]))
    return {
        "hole_id": item["hole_id"],
        "candidate": item["candidate"],
        "design_id": item["design_id"],
        "region_id": item.get("region_id"),
        "region_decided": region_decided,
        "easting": item["easting"],
        "northing": item["northing"],
        "rl_m": item["rl_m"],
        "azimuth_deg": item["azimuth_deg"],
        "dip_deg": item["dip_deg"],
        "planned_depth_m": item["planned_depth_m"],
        "hit_fraction": item.get("hit_fraction"),
        "deviated_hit_fraction": item.get("deviated_hit_fraction"),
        "crossing_share": share,
        "crossing_basis": item["crossing_basis"],
        "entry_m_p50": item["entry_m"],
        "exit_m_p50": item["exit_m"],
        "information_gain_nats": item.get("information_gain_nats"),
        "targets_tested": "; ".join(f"{kind}:{name}" for kind, name in tested),
        "go_targets_tested": "; ".join(name for (_kind, name), _row in go),
        "target": shown[1] if shown else None,
        "target_kind": shown[0] if shown else None,
        "target_decision": row.get("decision"),
        "target_value_mean_usd": row.get("value_mean_usd"),
        "target_value_p10_usd": row.get("value_p10_usd"),
        "target_value_p50_usd": row.get("value_p50_usd"),
        "target_value_p90_usd": row.get("value_p90_usd"),
        "target_p_economic_low": row.get("p_economic_low"),
        "target_p_economic_high": row.get("p_economic_high"),
        "information_target": best[1] if best else None,
        "information_target_kind": best[0] if best else None,
        "value_of_information_usd": value,
        "value_of_information_se_usd": share * information[best]["value_of_information_se_usd"]
        if best
        else 0.0,
        "hole_cost_usd": cost,
        "net_value_of_information_usd": value - cost,
        "hole_class": classify(bool(go), value, cost),
    }


def execute(
    spec_path: Path, output: Path, *, drill_run: Path, value_run: Path, hypotheses_run: Path
) -> dict[str, Any]:
    """Class and rank every candidate hole of ``drill_run`` and write the outputs into
    ``output``."""

    from mining_pipeline.core.economics.deposit_value import Decision
    from mining_pipeline.core.economics.information_value import (
        CLASSES,
        hole_readings,
        information_value,
        tested_targets,
    )
    from mining_pipeline.core.economics.mine_economics import load_economics
    from mining_pipeline.core.interpretation.deposit_models import load_licence
    from mining_pipeline.products import hole_value as product
    from mining_pipeline.products import sheet_package
    from mining_pipeline.products.deposit_hypotheses import read_results as read_hypotheses
    from mining_pipeline.products.deposit_value import read_results as read_values
    from mining_pipeline.strict_json import load_json

    spec_path = Path(spec_path).resolve()
    base = spec_path.parent
    spec = HoleValueSpec.model_validate(load_json(spec_path))
    compiled = load_licence(beside(spec.hypotheses, base))
    economics = load_economics(beside(spec.economics, base))
    drilling = economics.require_drilling()
    hypotheses = read_hypotheses(Path(hypotheses_run))
    hypotheses.check_licence(compiled)
    values = read_values(Path(value_run))
    if values.facts.get("hypotheses_run") != hypotheses.run_id:
        raise ValueError(
            f"{values.run_id} valued {values.facts.get('hypotheses_run')}, not {hypotheses.run_id}"
        )
    _check_economics(economics, values)
    drill, drill_id = sheet_package.run_folder(
        Path(drill_run), "drilling.calculate", "Operation_Native_Spec.json"
    )
    epsg = json.loads((drill / "Operation_Native_Spec.json").read_text(encoding="utf-8")).get(
        "epsg"
    )
    if epsg != spec.epsg:
        raise ValueError(f"{drill_id} is in EPSG:{epsg}, not EPSG:{spec.epsg}")
    for name, layer in (("areas", hypotheses.areas), ("bodies", hypotheses.bodies)):
        if len(layer) and layer.crs is not None and layer.crs.to_epsg() != spec.epsg:
            raise ValueError(f"{hypotheses.run_id}'s {name} are in {layer.crs}")
    found = candidates(drill)
    decided = decided_regions(drill)
    if found.empty:
        raise ValueError(f"{drill_id} designed no hole, so there is no candidate to value")
    rule = Decision(**values.decision_rule())
    targets = _targets(values, rule, _evidence_held(hypotheses))
    tested = tested_targets(found, hypotheses.areas, hypotheses.bodies)
    wanted = sorted({key for keys in tested.values() for key in keys if key in targets})
    information = {
        key: information_value(compiled, targets[key][0], rule, draws=spec.draws, seed=spec.seed)
        for key in wanted
    }
    holes = _rank(
        pd.DataFrame(
            [
                _hole_row(item, tested[item["hole_id"]], targets, information, drilling, decided)
                for item in found.to_dict("records")
            ]
        )
    )
    groups = _information_groups(holes)
    holes = _with_alternatives(holes, groups)
    target_rows = pd.DataFrame(
        [
            {
                "target": key[1],
                "kind": key[0],
                "decision": targets[key][1]["decision"],
                "value_mean_usd": targets[key][1]["value_mean_usd"],
                "value_p10_usd": targets[key][1].get("value_p10_usd"),
                "value_p90_usd": targets[key][1].get("value_p90_usd"),
                "p_economic_low": targets[key][1]["p_economic_low"],
                "p_economic_high": targets[key][1].get("p_economic_high"),
                **information[key],
                **_programme_value(groups.get(key)),
            }
            for key in wanted
        ]
    )
    unconfirmed = sorted(
        {*economics.unconfirmed(), *values.facts.get("economics", {}).get("unconfirmed", [])}
    )
    status = (
        f"PROVISIONAL: {len(unconfirmed)} economic inputs await the owner's confirmation"
        if unconfirmed
        else "Every economic input is confirmed by the owner"
    )
    facts = {
        "project": spec.project,
        "epsg": spec.epsg,
        "status": status,
        "unconfirmed": unconfirmed,
        "runs": {
            "drill_run": drill_id,
            "value_run": values.run_id,
            "hypotheses_run": hypotheses.run_id,
        },
        "method": METHOD,
        "classes": dict(zip(CLASSES, CLASS_RULES, strict=True)),
        "decision": values.facts["settings"]["decision"],
        "drilling": {
            name: getattr(drilling, name).model_dump()
            for name in ("cost_per_m", "mobilisation_per_hole")
        },
        "draws": spec.draws,
        "seed": spec.seed,
        "readings": {
            name: [list(s) for s in sets] for name, sets in hole_readings(compiled).items()
        },
        "licence": {"path": compiled.paths.get("licence"), "barren": compiled.barren},
        "not_worth_drilling": holes.loc[holes["hole_class"] == CLASSES[2], "hole_id"].tolist(),
        "target_volumes_decided": decided,
    }
    return product.write_hole_values(Path(output), holes=holes, targets=target_rows, facts=facts)


#: The method as the facts and the summary state it.
METHOD = (
    "Value of information (Eidsvik, Mukerji and Bhattacharjya 2015): how much better the go/no-go "
    "decision on a target is made once a hole's result is known, averaged over the results the "
    "hole could have.",
    "A hole tests the area holding the middle of its predicted target interval (the drill "
    "calculation's median entry to median exit along the planned path) and every body of the "
    "deposit-hypotheses run that interval passes through.",
    "A crossing hole's results are drawn from the catalogue's likelihood rows for the kinds of "
    "evidence a drilled hole shows (host rock, inside an intrusion or not, logged magnetite and "
    "sulphides, the alteration of each mineral system, each model's suite in the core), under a "
    "deposit type drawn by the target's relative weight; each result updates the weights as the "
    "deposit-hypotheses scorer does.",
    "A hole counts only the evidence its target's relative weights do not already hold: a kind "
    "the deposit-hypotheses run observed at the target is not read again (nor any suite or "
    "system once one of them was observed, since each family counts as one kind), and a body's "
    "reading of the kind it was drawn for is taken given that selection, so the logged "
    "magnetite of a magnetic body says nothing more. Each target's row names the evidence a "
    "hole reads (evidence_read).",
    "The results are drawn with every suite and system independent and applied with each "
    "weighted one over its family, so the updated weights do not average back to the weights "
    "now as an exact Bayes update's would; the largest difference over the deposit types is "
    "recorded with each target (largest_weight_drift).",
    "The target's value and decision are recomputed from the updated weights with the deposit-"
    "value run's mean value and share paying of each type and its go rule. The rule's minimum "
    "value is read as the cost of pursuing a target, so a go pays the target's value less that "
    "minimum and an undecided or no-go pays nothing. A result gains what the rule's decision "
    "after it pays less what the rule's decision now pays, both at the value the result leaves, "
    "and a crossing hole's value of information is the mean gain over the drawn results, with "
    "its standard error.",
    "The rule's decisions are taken as they are, now and after a result, though its floor on "
    "P(economic) makes it more than a rule of expected value. A target the floor alone holds "
    "back now (held_back_by_probability_floor_alone) is not pursued, and gains the payoff of "
    "each result that lifts it over the floor. A go target gives up its payoff on each result "
    "that takes its P(economic) below the floor while its value stays above the minimum; that "
    "loss is recorded (payoff_lost_to_floor_usd) and kept in the mean, which is negative where "
    "it outweighs the shortfalls the other results save: following the rule after such a hole "
    "is expected to pay less than following it now. Where the floor decides nothing, now or "
    "after any result, no gain is negative.",
    "The value of a hole's information is the largest over its tested targets of the mean gain "
    "times the share of the drill calculation's plausible models in which the hole meets its "
    "target (over its deviated paths where the run forecast them), since a hole that misses logs "
    "ground beside the target; the largest, not the sum, because an area and the bodies in it "
    "are framings of the same ground. The target it is of is named with it "
    "(information_target).",
    "The values of holes whose value is of the same target are alternatives, not a sum: a "
    "second hole into a target reads the same kinds of evidence as the first, which the first's "
    "result would already hold, so it adds nothing to what is learnt about the target's deposit "
    "type. Each hole lists the other candidates whose value is of its target "
    "(holes_sharing_information_target), and each target has one value at programme level, its "
    "best hole's (best_hole, programme_value_of_information_usd); nothing adds the values of "
    "holes. What a second hole adds by meeting a target the first misses is not valued, since "
    "the crossing shares of two holes are not known together.",
    "A hole costs its mobilisation plus its planned length at the cost per metre.",
)
CLASS_RULES = (
    "tests a target whose deposit-value decision is go: its predicted target interval lies in "
    "the area or passes through the body valued as a go, and the drill calculation's target "
    "volume it is aimed at is decided (its cells' persistence reaches the bar at the lower end "
    "of their interval); a hole aimed at an undecided volume is at most an exploration hole.",
    "tests no go target, and the value of what it would learn exceeds its cost.",
    "tests no go target, and the value of what it would learn does not exceed its cost; listed "
    "here only, never in a drill package.",
)
