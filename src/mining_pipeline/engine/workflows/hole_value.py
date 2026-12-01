"""``drilling.hole-value``: every candidate hole of a finished drill calculation classed and ranked
by the value of what it would learn about the targets it tests, less what it costs.

The workflow only orchestrates. The candidates and their forecasts are the drill calculation's
(``06_designs``); the targets, their relative weights and values the deposit-value run's, read
back from its package (``products.deposit_value.read_results``), with the deposit-hypotheses run
it valued for the bodies' own cells (each body's prism of footprint, top and base where the run
records none) and for the evidence each target has already shown, which a hole is not credited
with again; the licence's compiled hypotheses give the likelihood rows a
hole's results are drawn from. The value of information is ``core.economics.information_value``'s
and the outputs ``products.hole_value``'s.

Where the drill calculation valued its own designs over its realisations (its deposit-type
link's economics on: ``06_designs/Design_Values.csv``), the holes take those values and nothing
is drawn here, so a hole's value is the one its economic contingent plan's first step gives it
and the two never differ; the classes then follow the go rule's decision on the linked target
over the same realisations (``CLASS_RULES_REALISED``). Without those values (no link, an earlier
run, or a value run that declared no drilling cost) the holes are valued by the targets they
test (``CLASS_RULES``), as before. A run whose link's economics is off values no hole.

A deposit-body hole, which the drill calculation aims through a deposit-hypothesis body that
glows in the 3-D view (``body_holes``), is valued on either basis by that body alone, as the
targets basis values a hole's information about a body: the calculation's realisations value its
target volumes, which such a hole is not aimed at. Its share meeting the body is the share of its
deviated paths that run the minimum target metres through the body's own cells.

Every target is valued with the chance that it holds a deposit at all, at a low and a high
published base rate (``mine_economics.BASE_RATES``): the holes are valued and classed at both,
and the class, value and rank of record are those at the base rate the deposit-value run decides
by (``ValueRun.base_rate``), the other's standing beside them. A crossing hole valued by the
targets it tests also logs whether its target is mineralised, which moves that chance as well as
the mix of types (``mineralised_log``: the chances of a mineralised log given a deposit and given
none, which the processing standard declares with their reasons; ``_log_record``).

Where the specification declares ``rig_time`` and the invocation gives a drillhole database run
(``database_run``), each hole also carries its time on each of the company's rigs, measured from
that run's shift reports (``core.drilling.rig_time``), and the programme its total on each rig;
without them nothing about rigs is written.

It is an operation of its own rather than a stage of ``drilling.calculate`` because it weighs
the calculation's finished designs against the economic inputs, which are proposals the owner
will revise: a revised price or cost revalues the holes in seconds, where the calculation takes
hours, and the calculation's evidence stays apart from the deposit models it does not read. It
designs and moves no hole.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.core.drilling.contracts import Rig
from mining_pipeline.core.drilling.rig_time import Measured, RigTimeSpec

__all__ = ["HoleValueSpec", "candidates", "execute", "source_paths"]

OPERATION = "drilling.hole-value"
DESIGNS = "06_designs"
#: How candidates of the same class and net value are ordered.
CANDIDATE_ORDER = ("programme", "declared", "option")


class MineralisedLogSpec(BaseModel):
    """How a crossing hole logs whether its target is mineralised
    (``information_value.MineralisedLog``): the chance of a mineralised log where the target
    holds a deposit and where it holds none. The processing standard declares both with their
    reasons; a specification changes one only under ``standard_exceptions``, with its own."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    given_deposit: float = Field(ge=0, le=1)
    given_no_deposit: float = Field(gt=0, lt=1)


class HoleValueSpec(BaseModel):
    """The native specification, read over the processing standard's section for the operation
    (``core.processing_standard``): the licence's hypotheses (the file both runs were scored and
    valued with), the declared economic inputs (whose ``drilling`` block costs a hole), how
    many results of a crossing hole are drawn per target with the seed they are drawn from, how
    a crossing hole logs whether its target is mineralised (``mineralised_log``, the standard's
    unless changed under ``standard_exceptions``) and, where declared, how each hole's time on
    the company's rigs is measured (``rig_time``, read with the drillhole database run given as
    the ``database_run`` input)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    project: str = Field(min_length=1)
    epsg: int
    hypotheses: str = Field(min_length=1)
    economics: str = Field(min_length=1)
    draws: int = Field(ge=1000)
    seed: int
    mineralised_log: MineralisedLogSpec
    rig_time: RigTimeSpec | None = None
    standard_exceptions: dict[str, str] = Field(default_factory=dict)


def source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """The licence's hypotheses with the catalogue and library behind them, the economic
    inputs and, where rig time is declared, the company's rig file."""

    from mining_pipeline.engine.workflows import deposit_hypotheses

    found = deposit_hypotheses.source_paths({**spec, "detail_areas": []}, base)
    found.append(beside(spec["economics"], base))
    if isinstance(spec.get("rig_time"), Mapping) and spec["rig_time"].get("equipment"):
        found.append(beside(spec["rig_time"]["equipment"], base))
    return [path for path in dict.fromkeys(found) if path.exists()]


def _shares_by_type(value) -> dict[str, float] | None:
    """A design's crossing shares by deposit type as the drill calculation wrote them (JSON),
    or ``None`` where it wrote none."""

    if not isinstance(value, str) or not value.strip():
        return None
    return {str(key): float(share) for key, share in json.loads(value).items()}


def candidates(drill: Path) -> pd.DataFrame:
    """Every hole the drill calculation in ``drill`` forecast: its programme holes, its other
    searched options and its declared holes, each once, with the share of plausible models in
    which it meets its target (over its deviated paths where the run forecast them) and, where
    the run's realisations carried deposit types, that share for each type
    (``crossing_share_by_type``, on the same paths)."""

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
        if len(evaluated):
            frames.append(evaluated.assign(candidate="declared", hole_id=evaluated.design_id))
    if not frames:
        return pd.DataFrame()
    found = pd.concat(frames, ignore_index=True)
    planned = pd.to_numeric(found["hit_fraction"], errors="coerce")
    deviated = pd.to_numeric(
        found.get("deviated_hit_fraction", pd.Series(np.nan, index=found.index)), errors="coerce"
    )
    nothing = pd.Series(None, index=found.index, dtype=object)
    by_type = [
        _shares_by_type(on_deviated) if deviated_known else _shares_by_type(on_planned)
        for deviated_known, on_deviated, on_planned in zip(
            deviated.notna(),
            found.get("deviated_hit_fraction_by_type", nothing),
            found.get("hit_fraction_by_type", nothing),
            strict=True,
        )
    ]
    found = found.assign(
        crossing_share=deviated.fillna(planned),
        crossing_basis=np.where(deviated.notna(), "deviated paths", "planned path"),
        crossing_share_by_type=pd.Series(by_type, index=found.index, dtype=object),
        entry_m=pd.to_numeric(found["entry_m_p50"], errors="coerce"),
        exit_m=pd.to_numeric(found["exit_m_p50"], errors="coerce"),
    )
    return _body_crossing(found)


#: How a deposit-body hole's share meeting the body it is aimed at was taken.
BODY_CROSSING = {
    True: "deviated paths through the body's own cells",
    False: "planned path through the body's own cells",
}


def _body_crossing(found: pd.DataFrame) -> pd.DataFrame:
    """``found`` with each deposit-body hole's share meeting the body it is aimed at in place of
    its share meeting the calculation's target: the share of its deviated paths that run the
    minimum target metres through the body's own cells (``body_crossing_share``, a programme
    hole's), else one, since the calculation proposes only designs whose planned path does
    (an option's). Meeting a body does not depend on the deposit type, so no share is by type."""

    from mining_pipeline.core.drilling.hole_tiers import DEPOSIT_BODY, tier_of

    if "tier" not in found:
        return found.assign(tested_body=None)
    body = found["tier"].map(tier_of) == DEPOSIT_BODY
    if not body.any():
        return found.assign(tested_body=None)
    deviated = pd.to_numeric(
        found.get("body_crossing_share", pd.Series(np.nan, index=found.index)), errors="coerce"
    )
    found = found.copy()
    found.loc[body, "crossing_share"] = deviated[body].fillna(1.0)
    found.loc[body, "crossing_basis"] = np.where(
        deviated[body].notna(), BODY_CROSSING[True], BODY_CROSSING[False]
    )
    found.loc[body, "crossing_share_by_type"] = None
    found["tested_body"] = found["body_target"].astype(str).where(body, None)
    return found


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


#: A target's columns the value run writes at each base rate (``<name>_<rate>``), which a hole
#: valued at that rate reads as the target's own.
RATED_COLUMNS = (
    "decision",
    "decision_basis",
    "value_mean_usd",
    "value_p10_usd",
    "value_p50_usd",
    "value_p90_usd",
    "p_deposit",
)


def _targets(value_run, rule, held, rate: str) -> dict[tuple[str, str], Any]:
    """Each valued target's economics at the base rate ``rate`` (each type's chance of holding a
    deposit there), checked against the run's own value and decision at it, with what its
    weights already hold (``held``, from ``_evidence_held``). The row given with each is the
    run's, its value and decision those at ``rate``."""

    found = {}
    for row in value_run.targets.to_dict("records"):
        key = (str(row["kind"]), str(row["target"]))
        observed, selected = held.get(key, (frozenset(), {}))
        view = {**row, **{name: row[f"{name}_{rate}"] for name in RATED_COLUMNS}}
        target = value_run.target_economics(
            *key, rate, decision=str(view["decision"]), observed=observed, selected=selected
        )
        weights = dict(target.weights)
        keys = list(weights)
        now = target.row(np.array([weights[k] for k in keys])[None, :], keys)
        row_now = {name: float(values[0]) for name, values in now.items()}
        if not (
            math.isclose(row_now["value_mean_usd"], view["value_mean_usd"], rel_tol=1e-6, abs_tol=1)
            and math.isclose(row_now["p_economic_low"], row["p_economic_low"], abs_tol=1e-6)
            and rule(row_now) == target.decision
        ):
            raise ValueError(
                f"{value_run.run_id}: the types of {key[1]} do not give its recorded value and "
                f"decision at the {rate} base rate"
            )
        found[key] = (target, view)
    return found


#: A hole's and a target's columns repeated at each base rate (``<name>_<rate>``) beside those
#: of record.
HOLE_RATED = (
    "target_decision",
    "target_value_mean_usd",
    "value_of_information_usd",
    "net_value_of_information_usd",
    "hole_class",
)
TARGET_RATED = (
    "decision",
    "value_mean_usd",
    "value_of_information_given_crossing_usd",
    "programme_value_of_information_usd",
)


def _beside(by_rate: Mapping[str, tuple], base_rate: str) -> tuple:
    """The holes, targets and basis valued at the base rate of record (``base_rate``), with each
    base rate's value of information, class and target decision beside them."""

    holes, target_rows, basis = by_rate[base_rate]
    for rate, (others, rows, _basis) in by_rate.items():
        extra = others.set_index("hole_id")[list(HOLE_RATED)].add_suffix(f"_{rate}")
        holes = holes.join(extra, on="hole_id")
        if len(rows):
            keyed = rows.set_index(["kind", "target"])[list(TARGET_RATED)]
            target_rows = target_rows.join(keyed.add_suffix(f"_{rate}"), on=["kind", "target"])
    return holes, target_rows, {**basis, "base_rate": base_rate}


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


#: How a hole's value of information was taken: by whether its crossing shares are by type, by
#: the drill calculation's realisations, or by the body a deposit-body hole is aimed at.
INFORMATION_BASES = {
    False: "crossing share times the value of a crossing hole's information",
    True: "crossing shares by deposit type: a crossing and a miss both inform",
    "realisations": "realisations: the drill calculation's value of the hole drilled first and "
    "alone, its economic contingent plan's first step",
    "deposit body": "deposit body: the share of its paths through the body it is aimed at "
    "times the value of a crossing hole's information about that body",
}


def _information(item, rows, information, results, rule) -> dict[tuple[str, str], dict[str, Any]]:
    """The value of the hole ``item``'s information about each of its tested targets (``rows``)
    with its standard error: by its crossing shares by deposit type where the drill calculation
    recorded them (``information_value.crossing_value_by_type``), a type it drew no realisation
    of taking the hole's overall share, which says nothing about that type; else its crossing
    share times the target's value given crossing."""

    from mining_pipeline.core.economics.information_value import crossing_value_by_type

    share = float(item["crossing_share"]) if math.isfinite(item["crossing_share"]) else 0.0
    by_type = item.get("crossing_share_by_type")
    found = {}
    for key, target, _row in rows:
        if not by_type:
            given = information[key]
            found[key] = {
                "value": share * given["value_of_information_given_crossing_usd"],
                "se": share * given["value_of_information_se_usd"],
            }
            continue
        shares = {kind: float(by_type.get(kind, share)) for kind in target.weights}
        valued = crossing_value_by_type(results[key], target, rule, shares)
        found[key] = {
            "value": valued["value_of_information_usd"],
            "se": valued["value_of_information_se_usd"],
            "on_miss": valued["value_of_information_on_miss_usd"],
            "at_overall_share": sorted(kind for kind in target.weights if kind not in by_type),
        }
    return found


def _hole_row(
    item, tested, targets, information, results, rule, drilling, decided
) -> dict[str, Any]:
    from mining_pipeline.core.drilling.hole_tiers import tier_of
    from mining_pipeline.core.economics.information_value import classify

    share = float(item["crossing_share"]) if math.isfinite(item["crossing_share"]) else 0.0
    region_decided = bool(decided.get(str(item.get("region_id")), False))
    rows = [(key, *targets[key]) for key in tested if key in targets]
    # A hole aimed at a target volume the realisations do not decide may still learn something,
    # but it cannot be a resource hole: whether the volume is there is itself undecided.
    go = [(key, row) for key, _target, row in rows if row["decision"] == "go" and region_decided]
    learnt = _information(item, rows, information, results, rule)
    voi = {key: found["value"] for key, found in learnt.items()}
    by_type = item.get("crossing_share_by_type")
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
        # A near-miss or best exploration hole is never a target hole, whatever its class.
        "tier": tier_of(item.get("tier")),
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
        "crossing_share_by_type": json.dumps(by_type) if by_type else None,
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
        "value_of_information_se_usd": learnt[best]["se"] if best else 0.0,
        "information_basis": INFORMATION_BASES[
            "deposit body" if isinstance(item.get("tested_body"), str) else bool(by_type)
        ],
        "value_of_information_on_miss_usd": learnt[best].get("on_miss") if best else None,
        "types_at_overall_crossing_share": "; ".join(learnt[best].get("at_overall_share", []))
        if best and by_type
        else None,
        "hole_cost_usd": cost,
        "net_value_of_information_usd": value - cost,
        "hole_class": classify(bool(go), value, cost),
    }


def _crossing_record(drill: Path, hypotheses_run: str, found: pd.DataFrame) -> dict[str, Any]:
    """How the candidates' crossings were read: how many carry crossing shares by deposit type,
    and the drill calculation's deposit-type link where it declared one, with whether it drew
    its types from the deposit-hypotheses run read here."""

    summary = Path(drill) / "05_targets" / "Target_Summary.json"
    link = (
        json.loads(summary.read_text(encoding="utf-8")).get("deposit_types")
        if summary.is_file()
        else None
    )
    record: dict[str, Any] = {
        "holes_with_shares_by_type": int(found["crossing_share_by_type"].notna().sum()),
        "rule": METHOD_CROSSING,
        "drill_deposit_types": None,
    }
    if link:
        record["drill_deposit_types"] = {
            key: link.get(key)
            for key in ("hypotheses_run", "value_run", "target", "include_barren", "prior")
        }
        record["same_hypotheses_run"] = link.get("hypotheses_run") == hypotheses_run
    return record


def execute(
    spec_path: Path,
    output: Path,
    *,
    drill_run: Path,
    value_run: Path,
    hypotheses_run: Path,
    database_run: Path | None = None,
) -> dict[str, Any]:
    """Class and rank every candidate hole of ``drill_run`` and write the outputs into
    ``output``: by the drill calculation's own values of its designs where it recorded them (its
    deposit-type link's economics on), else by the targets each hole tests. A drill run that
    designed no hole is valued as empty, its record saying why (``core.drilling.no_hole``).
    Where the specification declares ``rig_time``, each hole's time on each company rig is
    measured from the shift reports of ``database_run`` (``core.drilling.rig_time``)."""

    from mining_pipeline.core.economics.deposit_value import Decision
    from mining_pipeline.core.economics.information_value import CLASSES, tested_targets
    from mining_pipeline.core.economics.mine_economics import BASE_RATES, load_economics
    from mining_pipeline.core.interpretation.deposit_models import load_licence
    from mining_pipeline.core.processing_standard import read_specification
    from mining_pipeline.products import hole_value as product
    from mining_pipeline.products import sheet_package
    from mining_pipeline.products.deposit_hypotheses import read_results as read_hypotheses
    from mining_pipeline.products.deposit_value import read_results as read_values

    spec_path = Path(spec_path).resolve()
    base = spec_path.parent
    spec = HoleValueSpec.model_validate(read_specification(spec_path, OPERATION))
    if (spec.rig_time is None) != (database_run is None):
        raise ValueError(
            "rig_time and the database_run input go together: the specification's rig_time "
            "says how the shift reports of the database run are read"
            if database_run is None
            else "a database_run is read only for rig time, which the specification does not "
            "declare (rig_time)"
        )
    compiled = load_licence(beside(spec.hypotheses, base))
    economics = load_economics(beside(spec.economics, base))
    drilling = economics.require_drilling()
    hypotheses = read_hypotheses(Path(hypotheses_run))
    hypotheses.check_licence(compiled)
    compiled = hypotheses.barren_rows(compiled)
    values = read_values(Path(value_run))
    if values.facts.get("hypotheses_run") != hypotheses.run_id:
        raise ValueError(
            f"{values.run_id} valued {values.facts.get('hypotheses_run')}, not {hypotheses.run_id}"
        )
    _check_economics(economics, values)
    base_rate = values.base_rate()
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
    unconfirmed = sorted(
        {*economics.unconfirmed(), *values.facts.get("economics", {}).get("unconfirmed", [])}
    )
    runs = {"drill_run": drill_id, "value_run": values.run_id, "hypotheses_run": hypotheses.run_id}
    rigs = (
        _rig_time(spec.rig_time, base, database_run, drill)
        if spec.rig_time is not None and database_run is not None
        else None
    )
    if rigs is not None:
        runs["database_run"] = rigs.run_id
    if found.empty:
        return _no_hole(
            Path(output), spec, drill, runs, values, compiled, drilling, decided, unconfirmed, rigs
        )
    common = _common_facts(spec, runs, values, compiled, drilling, decided, unconfirmed, drill)
    realised = realised_values(drill, drill_id)
    rule = Decision(**values.decision_rule())
    held = _evidence_held(hypotheses)
    targets = {rate: _targets(values, rule, held, rate) for rate in BASE_RATES}
    tested, crossings = tested_targets(
        found, hypotheses.areas, hypotheses.bodies, hypotheses.body_cells
    )
    _check_body_run(drill, drill_id, found, hypotheses.run_id)
    aimed = _bodies_tested(found, targets[base_rate], values.run_id)
    tested |= aimed
    reading = _body_reading(hypotheses, crossings)
    body = found["tested_body"].notna()
    if realised is None:
        holes, target_rows, basis = _beside(
            {
                rate: _by_targets(compiled, spec, found, tested, chosen, rule, drilling, decided)
                for rate, chosen in targets.items()
            },
            base_rate,
        )
        basis["crossing"] = _crossing_record(drill, hypotheses.run_id, found)
    else:
        _check_realised(realised, values.run_id, drilling, drill_id)
        holes, target_rows, basis = _by_realisations(
            found[~body], tested, targets[base_rate], realised, drilling, decided
        )
        basis["base_rate"] = base_rate
        if body.any():
            holes, target_rows = _with_body_holes(
                holes,
                target_rows,
                _beside(
                    {
                        rate: _by_targets(
                            compiled, spec, found[body], aimed, chosen, rule, drilling, decided
                        )
                        for rate, chosen in targets.items()
                    },
                    base_rate,
                ),
            )
    if body.any():
        basis["deposit_body_holes"] = {
            "holes": found.loc[body, "hole_id"].astype(str).tolist(),
            "rule": BODY_HOLES,
        }
    # On the realisations basis the drill calculation's own values are taken, and its logs do
    # not read the deposit: the log of mineralisation enters only where holes are valued here.
    logged = _log_record(spec, drill) if realised is None or body.any() else None
    facts = {
        **common,
        "not_worth_drilling": holes.loc[holes["hole_class"] == CLASSES[2], "hole_id"].tolist(),
        **basis,
        "method": [
            *basis["method"],
            *([BODY_HOLES] if body.any() else []),
            *([logged["statement"]] if logged else []),
            reading["statement"],
        ],
        "body_crossings": reading,
        **({"mineralised_log": logged} if logged else {}),
    }
    if rigs is not None:
        holes, facts["rig_time"] = rigs.timed(holes)
    return product.write_hole_values(Path(output), holes=holes, targets=target_rows, facts=facts)


def _check_body_run(drill: Path, drill_id: str, found: pd.DataFrame, run_id: str) -> None:
    """Refuse a deposit-hypotheses run other than the one the drill calculation drilled its
    deposit-body holes through (``hole_tiers.deposit_bodies.hypotheses_run`` in its
    ``Designs_Summary.json``, from its deposit-type link or from ``designs.tiers.deposit_bodies``):
    each such hole was chosen by that run's ranking of its body, and is valued by that run's
    valuation of it, which the value run of this run gives."""

    if not found["tested_body"].notna().any():
        return
    path = Path(drill) / DESIGNS / "Designs_Summary.json"
    summary = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    drilled = ((summary.get("hole_tiers") or {}).get("deposit_bodies") or {}).get("hypotheses_run")
    if drilled and drilled != run_id:
        raise ValueError(
            f"{drill_id} drilled its deposit-body holes through the bodies of {drilled}, not "
            f"{run_id}: value them against {drilled} and the deposit-value run that valued it"
        )


def _bodies_tested(found: pd.DataFrame, targets, value_run: str) -> dict[str, list]:
    """The one target each deposit-body hole tests: the body it is aimed at. Refused where the
    value run does not value that body: the hole would be valued against another run's bodies
    than the one its drill calculation drilled."""

    tested = {}
    for hole, body in zip(found["hole_id"], found["tested_body"], strict=True):
        if not isinstance(body, str):
            continue
        if ("body", body) not in targets:
            raise ValueError(
                f"{value_run} does not value the body {body}, which the deposit-body hole {hole} "
                "is aimed at: value the holes against the deposit-value run of the "
                "deposit-hypotheses run the drill calculation's deposit-type link read"
            )
        tested[str(hole)] = [("body", body)]
    return tested


def _with_body_holes(holes: pd.DataFrame, target_rows: pd.DataFrame, valued) -> tuple:
    """The holes valued over the drill calculation's realisations together with the deposit-body
    holes valued by their bodies (``valued``, ``_beside``'s result), ranked together, each
    hole's alternatives found again, and the bodies added to the targets."""

    body_holes, body_targets, _ = valued
    columns = ["rank", "holes_sharing_information_target"]
    merged = _rank(
        pd.concat(
            [frame.drop(columns=columns, errors="ignore") for frame in (holes, body_holes)],
            ignore_index=True,
        )
    )
    merged = _with_alternatives(merged, _information_groups(merged))
    return merged, pd.concat([target_rows, body_targets], ignore_index=True)


def _body_reading(hypotheses, crossings: pd.DataFrame) -> dict[str, Any]:
    """How the deposit-hypotheses run's bodies were read against the candidates' predicted
    intervals (``deposit_check.body_crossings``): the stretches crossed through cells and through
    prisms, the bodies read as prisms, and a statement of it for the method."""

    from mining_pipeline.core.drilling.deposit_check import crossing_counts

    counts = crossing_counts(hypotheses.bodies, hypotheses.body_cells, crossings)
    if not len(hypotheses.bodies):
        statement = f"{hypotheses.run_id} drew no body, so no hole tests one."
    elif hypotheses.body_cells is None:
        statement = (
            f"{hypotheses.run_id} records no body cells (a run written before 20 November 2026), "
            "so every body is read as the prism of its plan footprint between its top and base "
            "below the collar, which holds far more ground than a dipping or bent body: a hole "
            "passing beside such a body inside the prism is taken to test it."
        )
    elif counts["bodies_without_cells"]:
        statement = (
            "Bodies are read through their own cells, except those that record none ("
            f"{', '.join(counts['bodies_without_cells'])}), read as the prism of their plan "
            "footprint between their top and base below the collar."
        )
    else:
        statement = (
            "Every body is read through its own cells: a hole tests a body only where its "
            "predicted interval passes through one of them."
        )
    return {"basis": BODY_READING, **counts, "statement": statement}


def _common_facts(
    spec, runs, values, compiled, drilling, decided, unconfirmed, drill: Path
) -> dict[str, Any]:
    """What every valuation records, whatever its basis: the runs, the economic inputs' status,
    the go rule, the drilling costs, the licence, which target volumes are decided and what the
    drilled holes say of the drill calculation's target model (``target_model_test``, ``None``
    where it tested none)."""

    from mining_pipeline.core.drilling.no_hole import attainability
    from mining_pipeline.products.drill_model_test import facts, read_target_test

    status = (
        f"PROVISIONAL: {len(unconfirmed)} economic inputs await the owner's confirmation"
        if unconfirmed
        else "Every economic input is confirmed by the owner"
    )
    return {
        "project": spec.project,
        "epsg": spec.epsg,
        "status": status,
        "unconfirmed": unconfirmed,
        "runs": runs,
        "decision": values.facts["settings"]["decision"],
        "existence": values.facts["settings"]["existence"],
        "base_rate": values.base_rate(),
        "drilling": {
            name: getattr(drilling, name).model_dump()
            for name in ("cost_per_m", "mobilisation_per_hole")
        },
        "licence": {"path": compiled.paths.get("licence"), "barren": compiled.barren},
        "target_volumes_decided": decided,
        "target_model_test": facts(read_target_test(Path(drill) / "07_holdout")),
        "target_attainability": attainability(Path(drill)),
    }


def _no_hole(output, spec, drill, runs, values, compiled, drilling, decided, unconfirmed, rigs):
    """The valuation of a drill calculation that designed no hole: its tables empty with their
    columns, and its facts and summary saying why no hole was designed, so a chain that values
    every area's holes goes on past an area without one. Measured rig rates are recorded all
    the same."""

    from mining_pipeline.core.drilling.no_hole import why_no_hole
    from mining_pipeline.core.economics.information_value import CLASSES
    from mining_pipeline.products import hole_value as product

    why = why_no_hole(Path(drill))
    facts = {
        **_common_facts(spec, runs, values, compiled, drilling, decided, unconfirmed, drill),
        "not_worth_drilling": [],
        "basis": "no hole",
        "method": [
            f"{runs['drill_run']} designed no hole, so no hole is valued. {why['statement']}",
            *why["reasons"],
        ],
        "classes": dict(zip(CLASSES, CLASS_RULES, strict=True)),
        "no_hole": {key: why[key] for key in ("statement", "reasons", "regions", "trenches")},
    }
    holes = pd.DataFrame(columns=list(product.HOLE_COLUMNS))
    if rigs is not None:
        holes, facts["rig_time"] = rigs.timed(holes)
    return product.write_hole_values(
        output,
        holes=holes,
        targets=pd.DataFrame(columns=list(product.TARGET_COLUMNS)),
        facts=facts,
    )


@dataclass(frozen=True)
class RigTime:
    """What a hole-value run times its holes with: the drillhole database run its rates are
    measured from, the company's rigs (``contracts.Rig``, from the equipment file), the core
    size the drill calculation sized its holes for and the rates measured."""

    spec: RigTimeSpec
    run_id: str
    equipment: Path
    equipment_record: Mapping[str, Any]
    rigs: tuple[Rig, ...]
    core_size: str | None
    measured: Measured

    def timed(self, holes: pd.DataFrame) -> tuple[pd.DataFrame, dict[str, Any]]:
        """``holes`` with each one's time on each rig (``rig_time_by_rig``, JSON, and
        ``rig_time``, in words), and the run's record of how they were timed, with the
        programme's totals."""

        from mining_pipeline.core.drilling.rig_time import METHOD, hole_time, programme_totals
        from mining_pipeline.products import hole_value as product

        measured = self.measured
        times = []
        for item in holes.to_dict("records"):
            by_rig = {
                rig.name: hole_time(
                    float(item["planned_depth_m"]),
                    -float(item["dip_deg"]),
                    self.core_size,
                    rig,
                    measured.rates.get(rig.name),
                    measured.shifts_per_day,
                )
                for rig in self.rigs
            }
            times.append((str(item["hole_id"]), by_rig))
        programme = [
            pair
            for pair, candidate in zip(times, holes["candidate"], strict=True)
            if candidate == "programme"
        ]
        names = [rig.name for rig in self.rigs]
        holes = holes.assign(
            rig_time=[product.rig_time_words(by_rig) for _, by_rig in times],
            rig_time_by_rig=[json.dumps(by_rig, ensure_ascii=False) for _, by_rig in times],
        )
        record = {
            "database_run": self.run_id,
            "equipment": {"path": str(self.equipment), **self.equipment_record},
            "shift_table": self.spec.shift_table,
            "shifts": list(self.spec.shifts),
            "shifts_per_day": measured.shifts_per_day,
            "rig_names": {rig: list(found) for rig, found in self.spec.rigs.items()},
            "left_out_names": dict(self.spec.left_out),
            "names_basis": self.spec.basis,
            "core_size": self.core_size,
            "core_size_basis": (
                "the drill calculation's designs.search.core_size"
                if self.core_size
                else "the drill calculation declares no core size, so each rig's most "
                "conservative capacity stands"
            ),
            "rows": {
                "drilling_shifts": measured.rows,
                "read": measured.rows - len(measured.left_out),
                "left_out": len(measured.left_out),
                "left_out_by_reason": measured.left_out_by_reason(),
                "other_tables": measured.other_tables,
            },
            "left_out": measured.left_out.to_dict("records"),
            "rates": {
                rig: rate.record(measured.shifts_per_day) for rig, rate in measured.rates.items()
            },
            "holes_measured": measured.holes.drop(columns=["first_slot", "last_slot"]).to_dict(
                "records"
            ),
            "moves": measured.moves.to_dict("records"),
            "programme": {
                "holes": [hole for hole, _ in programme],
                "by_rig": programme_totals(programme, names),
            },
            "method": list(METHOD),
        }
        record["statement"] = product.rig_time_statement(record)
        return holes, record


def _rig_time(spec: RigTimeSpec, base: Path, database_run: Path, drill: Path) -> RigTime:
    """The rates measured from ``database_run``'s shift reports as ``spec`` reads them, with the
    company's rigs from its equipment file and the drill calculation's core size. A rig the
    specification names that the equipment file does not hold is refused."""

    from mining_pipeline.core.drilling.rig_time import measure
    from mining_pipeline.products import sheet_package
    from mining_pipeline.strict_json import load_json

    folder, run_id = sheet_package.run_folder(
        Path(database_run), "drilling.database", "Drillhole_Database.json"
    )
    table = folder / "csv" / "Shift_Reports.csv"
    if not table.is_file():
        raise ValueError(f"{run_id} records no shift reports (csv/Shift_Reports.csv)")
    collars = pd.read_csv(folder / "csv" / "Collars.csv", dtype={"hole_id": str})
    lengths = dict(
        zip(collars["hole_id"], pd.to_numeric(collars["length_m"], errors="coerce"), strict=True)
    )
    equipment = beside(spec.equipment, base)
    loaded = load_json(equipment)
    if not isinstance(loaded, dict) or not isinstance(loaded.get("rigs"), list):
        raise ValueError(f"{equipment} is not a rig file: it lists no rigs")
    document = cast(dict[str, Any], loaded)
    rigs = tuple(Rig(**item) for item in document["rigs"])
    unknown = sorted(set(spec.rigs) - {rig.name for rig in rigs})
    if unknown:
        raise ValueError(f"rig_time names the rigs {unknown}, which {equipment.name} does not hold")
    native = json.loads((Path(drill) / "Operation_Native_Spec.json").read_text(encoding="utf-8"))
    core_size = ((native.get("designs") or {}).get("search") or {}).get("core_size")
    return RigTime(
        spec=spec,
        run_id=run_id,
        equipment=equipment,
        equipment_record={
            key: document[key] for key in ("source", "capacity_basis") if key in document
        },
        rigs=rigs,
        core_size=str(core_size) if core_size else None,
        measured=measure(pd.read_csv(table, low_memory=False), spec, lengths),
    )


def _by_targets(compiled, spec, found, tested, targets, rule, drilling, decided):
    """Every candidate valued by what it would learn about the deposit-value run's targets it
    tests, with the targets' table and the facts of this basis."""

    from mining_pipeline.core.economics.information_value import (
        CLASSES,
        crossing_results,
        hole_readings,
        information_value,
    )

    wanted = sorted({key for keys in tested.values() for key in keys if key in targets})
    log = _mineralised_log(spec)
    # Each target's results are drawn once and read by every hole into it, whether the hole's
    # value is taken by its crossing shares by type or by one share.
    results = {
        key: crossing_results(compiled, targets[key][0], draws=spec.draws, seed=spec.seed, log=log)
        for key in wanted
    }
    information = {
        key: information_value(
            compiled,
            targets[key][0],
            rule,
            draws=spec.draws,
            seed=spec.seed,
            log=log,
            results=results[key],
        )
        for key in wanted
    }
    holes = _rank(
        pd.DataFrame(
            [
                _hole_row(
                    item,
                    tested[item["hole_id"]],
                    targets,
                    information,
                    results,
                    rule,
                    drilling,
                    decided,
                )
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
    basis = {
        "basis": BASES[0],
        "method": METHOD,
        "classes": dict(zip(CLASSES, CLASS_RULES, strict=True)),
        "draws": spec.draws,
        "seed": spec.seed,
        "readings": {
            name: [list(s) for s in sets] for name, sets in hole_readings(compiled).items()
        },
    }
    return holes, target_rows, basis


#: What a run's values rest on: the targets each hole tests, or the drill calculation's
#: realisations.
BASES = ("targets", "realisations")


def _mineralised_log(spec: HoleValueSpec):
    from mining_pipeline.core.economics.information_value import MineralisedLog

    return MineralisedLog(spec.mineralised_log.given_deposit, spec.mineralised_log.given_no_deposit)


#: Why the drill calculation's logging channel is not the log of mineralisation, as the facts
#: and the method state it.
DRILL_CHANNEL = (
    "The drill calculation's logging channel (designs.search) is a different quantity and is "
    "not read: it gives the chance that one 10 m bin is logged mineralised where a "
    "realisation's modelled target is in the bin (on_target) and where it is not (off_target), "
    "whether or not the realisation holds a deposit, while this log is a whole intersection "
    "through a target and turns on whether the target holds a deposit. The body or area a hole "
    "tests is a target whether it holds a deposit or not, so the calculation's chance on target, "
    "most targets holding none, lies nearer the chance given no deposit, and its chance off "
    "target is that of ground no target holds, which this log does not read."
)


def _log_record(spec: HoleValueSpec, drill: Path) -> dict[str, Any]:
    """How the run reads a crossing hole's log of mineralisation, for the facts: the two
    chances, each with its basis (the processing standard's reason, or the specification's own
    where it changes the value under ``standard_exceptions``), their likelihood ratios, what
    counts as mineralised by the drill calculation's own minimum target length and follow-up
    level, the drill calculation's logging channel beside them with why it is not read
    (``DRILL_CHANNEL``), and a statement of it all."""

    from mining_pipeline.core.drilling.contracts import TrajectorySearch
    from mining_pipeline.core.interpretation.evidence_sources import outcome_level
    from mining_pipeline.core.processing_standard import processing_standard

    reasons = processing_standard()["operations"][OPERATION]["basis"]
    log = _mineralised_log(spec)
    basis = {
        name: spec.standard_exceptions.get(f"mineralised_log.{name}")
        or reasons[f"mineralised_log.{name}"]
        for name in ("given_deposit", "given_no_deposit")
    }
    native = json.loads((Path(drill) / "Operation_Native_Spec.json").read_text(encoding="utf-8"))
    search = (native.get("designs") or {}).get("search") or {}
    length = float(search.get("minimum_target_m", TrajectorySearch().minimum_target_m))
    level = outcome_level(native.get("targets") or {})
    summary = Path(drill) / DESIGNS / "Designs_Summary.json"
    recorded = json.loads(summary.read_text(encoding="utf-8")) if summary.is_file() else {}
    channel = (recorded.get("information") or {}).get("logging_channel")
    mineralised, unmineralised = log.ratios
    drill_channel = (
        {key: channel.get(key) for key in ("on_target", "off_target", "target_reading", "basis")}
        if channel
        else None
    )
    beside = (
        f" ({drill_channel['on_target']:.3f} on target and {drill_channel['off_target']:.3f} off "
        f"it in this drill calculation, {drill_channel['target_reading']})"
        if drill_channel
        else ""
    )
    statement = (
        f"A crossing hole also logs whether its target is mineralised: an intersection of at "
        f"least {length:g} m (the drill calculation's minimum target length) at its follow-up "
        f"level (favour {level:g} of the strongest target metal). It logs one with probability "
        f"{log.given_deposit:g} where the target holds a deposit of the type that explains it "
        f"and {log.given_no_deposit:g} where it holds none, so a mineralised log is "
        f"{mineralised:.2f} times and an unmineralised one {unmineralised:.2f} times as likely "
        "where a deposit lies there. The hidden state is the deposit type and whether the "
        "target holds a deposit of it, and each result updates the type weights and each "
        "type's chance of a deposit together by Bayes' rule: a mineralised log raises the "
        "chance, an unmineralised one lowers it, and a hole's other evidence depends on the "
        "type alone. Given a deposit: "
        f"{basis['given_deposit']} Given none: {basis['given_no_deposit']} "
        f"{DRILL_CHANNEL.removesuffix('.')}{beside}."
    )
    return {
        "given_deposit": log.given_deposit,
        "given_no_deposit": log.given_no_deposit,
        "likelihood_ratio_mineralised": mineralised,
        "likelihood_ratio_unmineralised": unmineralised,
        "basis": basis,
        "minimum_intersection_m": length,
        "follow_up_favour": level,
        "drill_logging_channel": drill_channel,
        "drill_channel_not_read": DRILL_CHANNEL,
        "statement": statement,
    }


def realised_values(drill: Path, drill_id: str) -> dict[str, Any] | None:
    """The drill calculation's own values of its designs and what they rest on, where it
    recorded them (``06_designs/Design_Values.csv``, with its deposit-type link's economics on);
    ``None`` for a run without the link, made before the calculation valued its designs, or
    whose value run declared no drilling cost. A run whose link's economics is off is refused:
    it is geological alone and values no hole."""

    folder = Path(drill) / DESIGNS
    path = folder / "Designs_Summary.json"
    record = (
        json.loads(path.read_text(encoding="utf-8")).get("economics") if path.is_file() else None
    )
    if not record:
        return None
    if record.get("mode") == "off":
        raise ValueError(
            f"{drill_id} declares its economics off ({record.get('why')}): it is geological "
            "alone and values no hole; turn targets.deposit_types.economics on and run it again "
            "to value its holes"
        )
    table = folder / "Design_Values.csv"
    if not record.get("values") or not table.is_file():
        return None
    values = pd.read_csv(table, dtype={"design_id": str})
    summary = json.loads((Path(drill) / "05_targets" / "Target_Summary.json").read_text("utf-8"))
    link = summary.get("deposit_types") or {}
    target = link.get("target") or {}
    plan = record.get("economic_plan") or {}
    return {
        "record": record,
        "values": {str(row["design_id"]): row for row in values.to_dict("records")},
        "target": (str(target.get("kind", "")), str(target.get("name", ""))),
        "go_now": record["now"]["decision_now"] == "go",
        "go_now_by_rate": {
            str(rate): now["decision_now"] == "go"
            for rate, now in (record.get("now_by_base_rate") or {}).items()
        },
        "base_rate": record.get("base_rate"),
        "plan_first": plan.get("first_hole") if plan.get("drill_first_hole") else None,
        "drill_run": drill_id,
    }


def _check_realised(realised, value_run: str, drilling, drill_id: str) -> None:
    """Refuse a value run or drilling costs other than those the drill calculation valued its
    designs with: its values and this run's targets and costs would rest on two files."""

    record = realised["record"]
    if record.get("value_run") != value_run:
        raise ValueError(
            f"{drill_id} valued its designs against {record.get('value_run')}, not {value_run}: "
            "value its holes against that run"
        )
    now = record["now"]
    declared = (drilling.cost_per_m.value, drilling.mobilisation_per_hole.value)
    costed = (now["cost_per_m_usd"], now["cost_per_hole_usd"])
    if not all(_same(a, b) for a, b in zip(costed, declared, strict=True)):
        raise ValueError(
            f"{drill_id} costed its designs at USD {now['cost_per_m_usd']} a metre and "
            f"{now['cost_per_hole_usd']} a hole, not at the declared {declared[0]} and "
            f"{declared[1]}"
        )


def _by_realisations(found, tested, targets, realised, drilling, decided):
    """Every candidate valued as the drill calculation valued it, over its realisations, and
    classed by the go rule's decision on the linked target over the same realisations, with
    the linked target's row and the facts of this basis."""

    from mining_pipeline.core.economics.information_value import CLASSES

    holes = _rank(
        pd.DataFrame(
            [
                _realised_row(item, tested[item["hole_id"]], targets, realised, decided)
                for item in found.to_dict("records")
            ]
        )
    )
    groups = _information_groups(holes)
    holes = _with_alternatives(holes, groups)
    kind, name = realised["target"]
    now = realised["record"]["now"]
    target_rows = pd.DataFrame(
        [
            {
                "target": name,
                "kind": kind,
                "decision": now["decision_now"],
                "value_mean_usd": now["value_mean_usd"],
                "p_economic_low": now["p_economic_low"],
                "weight_not_valued": now["weight_not_valued"],
                "basis": TARGET_REALISED,
                **_programme_value(groups.get((kind, name))),
            }
        ]
    )
    record = realised["record"]
    basis = {
        "basis": BASES[1],
        "method": METHOD_REALISED,
        "classes": dict(zip(CLASSES, CLASS_RULES_REALISED, strict=True)),
        "economics": record,
        "realised": {
            "drill_values": f"{DESIGNS}/Design_Values.csv",
            "target": {"kind": kind, "name": name},
            "decision_now": now["decision_now"],
            "economic_plan_first_hole": realised["plan_first"],
            "types_counted_worth_nothing": record.get("types_counted_worth_nothing", {}),
        },
    }
    return holes, target_rows, basis


def _realised_row(item, tested, targets, realised, decided) -> dict[str, Any]:
    """A candidate's row by the drill calculation's own value of it: its value of information
    drilled first and alone and its cost, and its class by the go rule's decision now over the
    calculation's realisations. The targets it tests, with their values from the deposit-value
    run, are given as they are by the other basis, for context; they decide nothing here."""

    from mining_pipeline.core.drilling.hole_tiers import tier_of
    from mining_pipeline.core.economics.information_value import classify

    design = str(item["design_id"])
    value = realised["values"].get(design)
    if value is None:
        raise ValueError(f"{realised['drill_run']} recorded no value of its design {design}")
    share = float(item["crossing_share"]) if math.isfinite(item["crossing_share"]) else 0.0
    region_decided = bool(decided.get(str(item.get("region_id")), False))
    rows = [(key, targets[key][1]) for key in tested if key in targets]
    shown, row = max(rows, key=lambda pair: pair[1]["value_mean_usd"]) if rows else (None, {})
    kind, name = realised["target"]
    # A hole tests the linked target where it meets it in some plausible model; it is a
    # resource hole only where the realisations decide the target a go and its volume is decided.
    resource = realised["go_now"] and region_decided and share > 0
    gain, cost = float(value["value_of_information_usd"]), float(value["hole_cost_usd"])
    opens = design == realised["plan_first"]
    by_type = item.get("crossing_share_by_type")
    rated: dict[str, Any] = {}
    for rate, go_now in realised["go_now_by_rate"].items():
        worth = value.get(f"value_of_information_usd_{rate}")
        if worth is None or not math.isfinite(float(worth)):
            continue
        # The economic plan is drawn at the base rate of record alone, so only there does
        # opening it make a hole worth drilling.
        rated |= {
            f"value_of_information_usd_{rate}": float(worth),
            f"net_value_of_information_usd_{rate}": float(worth) - cost,
            f"hole_class_{rate}": classify(
                go_now and region_decided and share > 0,
                float(worth),
                cost,
                opens_plan=opens and rate == realised["base_rate"],
            ),
        }
    return {
        "hole_id": item["hole_id"],
        "candidate": item["candidate"],
        "tier": tier_of(item.get("tier")),
        "design_id": design,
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
        "crossing_share_by_type": json.dumps(by_type) if by_type else None,
        "entry_m_p50": item["entry_m"],
        "exit_m_p50": item["exit_m"],
        "information_gain_nats": item.get("information_gain_nats"),
        "targets_tested": "; ".join(f"{k}:{n}" for k, n in tested),
        "go_targets_tested": name if resource else "",
        "target": shown[1] if shown else None,
        "target_kind": shown[0] if shown else None,
        "target_decision": row.get("decision"),
        "target_value_mean_usd": row.get("value_mean_usd"),
        "target_value_p10_usd": row.get("value_p10_usd"),
        "target_value_p50_usd": row.get("value_p50_usd"),
        "target_value_p90_usd": row.get("value_p90_usd"),
        "target_p_economic_low": row.get("p_economic_low"),
        "target_p_economic_high": row.get("p_economic_high"),
        "information_target": name,
        "information_target_kind": kind,
        "value_of_information_usd": gain,
        "value_of_information_se_usd": float(value["value_of_information_se_usd"]),
        "information_basis": INFORMATION_BASES["realisations"],
        "value_of_information_on_miss_usd": None,
        "types_at_overall_crossing_share": None,
        "first_hole_of_economic_plan": opens,
        "hole_cost_usd": cost,
        "net_value_of_information_usd": gain - cost,
        "hole_class": classify(resource, gain, cost, opens_plan=opens),
        **rated,
    }


#: How a hole's meeting its target enters the value of its information.
METHOD_CROSSING = (
    "A hole learns about a target's evidence only where it meets the target. Where the drill "
    "calculation's realisations carry no deposit type, meeting it is no likelier under one type "
    "than another: the value is the mean gain given crossing times the share of the plausible "
    "models in which the hole meets its target (over its deviated paths where the run forecast "
    "them), and a miss, logging ground beside the target, leaves the weights and the chances of "
    "a deposit as they are. Where "
    "they carry types, the hole meets the target with the share of its true type's "
    "realisations (crossing_share_by_type): in each drawn result the type is drawn by the "
    "target's relative weight, a crossing hole reads the evidence, its log of mineralisation "
    "and that it crossed, a hole that misses reads that it missed, and the weights over the "
    "types are updated by both, the crossing by each type's share and the miss by one less it; "
    "the expectation over crossing and missing is taken exactly in each draw. A type the "
    "calculation drew no realisation of "
    "(types_at_overall_crossing_share) takes the hole's overall share, which says nothing about "
    "it. Where every type shares one share this is that share times the value given crossing."
)
#: How a deposit-body hole is valued, as the facts state it.
BODY_HOLES = (
    "A deposit-body hole (tier deposit body), aimed by the drill calculation through a "
    "deposit-hypothesis body that glows in the 3-D view, is valued by that body alone and on "
    "the targets basis whatever the basis of the other holes: the value of a crossing hole's "
    "information about the body, times the share of its deviated paths that run the minimum "
    "target metres through the body's own cells (on its planned path, which does, for a design "
    "option). It is aimed at no target volume, so it is at most an exploration hole."
)
#: How a predicted interval is read against the deposit-hypotheses run's bodies.
BODY_READING = (
    "a hole's predicted interval, sampled every 2 m along its planned path, crosses a body where "
    "a sample lies in one of the body's own cells (the deposit-hypotheses run's body cells); a "
    "body that records no cells is read as the prism of its plan footprint between its top and "
    "base below the collar"
)
#: The method as the facts and the summary state it.
METHOD = (
    "Value of information (Eidsvik, Mukerji and Bhattacharjya 2015): how much better the go/no-go "
    "decision on a target is made once a hole's result is known, averaged over the results the "
    "hole could have.",
    "A hole tests the area holding the middle of its predicted target interval (the drill "
    "calculation's median entry to median exit along the planned path) and every body of the "
    "deposit-hypotheses run that interval passes through, read as drilling.deposit-check reads "
    "a drilled hole (body_crossings).",
    "A crossing hole's results are drawn from the catalogue's likelihood rows for the kinds of "
    "evidence a drilled hole shows (host rock, inside an intrusion or not, logged magnetite and "
    "sulphides, the alteration of each mineral system, each model's suite in the core), under a "
    "deposit type drawn by the target's relative weight; each result updates the weights as the "
    "deposit-hypotheses scorer does. Each result also holds the hole's log of whether the "
    "target is mineralised, taken both ways, mineralised and not, each with its chance under "
    "the drawn type (the type's chance of a deposit times the chance of a mineralised log given "
    "a deposit, plus the rest times the chance given none), rather than drawn, so a deposit too "
    "rare to turn up in the draws still counts (mineralised_log).",
    "A hole counts only the evidence its target's relative weights do not already hold: a kind "
    "the deposit-hypotheses run observed at the target is not read again (nor any suite or "
    "system once one of them was observed, since each family counts as one kind), and a body's "
    "reading of the kind it was drawn for is taken given that selection, so the logged "
    "magnetite of a magnetic body says nothing more. Each target's row names the evidence a "
    "hole reads (evidence_read).",
    "The results are drawn with every suite and system independent and applied with each "
    "weighted one over its family, so the updated weights do not average back to the weights "
    "now as an exact Bayes update's would; the largest difference over the deposit types is "
    "recorded with each target (largest_weight_drift). The log of mineralisation is taken and "
    "scored by one model and adds no drift of its own.",
    "The target's value and decision are recomputed after each result with the deposit-value "
    "run's mean value, share paying and chance of a deposit of each type and its go rule, at "
    "each base rate (the low and the high published deposit density): each type is worth its "
    "mean value times its chance of holding a deposit given that it explains the target, and "
    "the rule's floors read the share paying over the weights. The hidden state is the deposit "
    "type and whether the target holds a deposit of it (a worthless type never does), so a "
    "result updates the type weights and each type's chance of a deposit together: the log of "
    "mineralisation raises the chance where mineralised and lowers it where not, and moves the "
    "weights towards the types whose chance of a deposit makes the log likelier. Each target "
    "records its chance of a deposit now and after either log alone, with its mean value after "
    "a mineralised log (p_deposit_now, p_deposit_after_mineralised_log, "
    "value_mean_after_mineralised_log_usd). The decision of record, the class and the rank are "
    "those at the base rate the deposit-value run decides by, and the other base rate's value "
    "of information and class stand beside them (value_of_information_usd_<rate>, "
    "hole_class_<rate>). The rule's minimum "
    "value is read as the cost of pursuing a target, so a go pays the target's value less that "
    "minimum and an undecided or no-go pays nothing. A result gains what the rule's decision "
    "after it pays less what the rule's decision now pays, both at the value the result leaves, "
    "and a crossing hole's value of information is the mean gain over the drawn results, each "
    "the gains after its two logs by their chances, with its standard error.",
    "The rule's decisions are taken as they are, now and after a result, though its floor on "
    "P(economic) makes it more than a rule of expected value. A target the floor alone holds "
    "back now (held_back_by_probability_floor_alone) is not pursued, and gains the payoff of "
    "each result that lifts it over the floor. A go target gives up its payoff on each result "
    "that takes its P(economic) below the floor while its value stays above the minimum; that "
    "loss is recorded (payoff_lost_to_floor_usd) and kept in the mean, which is negative where "
    "it outweighs the shortfalls the other results save: following the rule after such a hole "
    "is expected to pay less than following it now. Where the floor decides nothing, now or "
    "after any result, no gain is negative.",
    "The value of a hole's information is the largest over its tested targets of its value "
    "about each (information_basis); the largest, not the sum, because an area and the bodies "
    "in it are framings of the same ground. The target it is of is named with it "
    "(information_target).",
    METHOD_CROSSING,
    "The values of holes whose value is of the same target are alternatives, not a sum: a "
    "second hole into a target reads the same kinds of evidence as the first, which the first's "
    "result would already hold, so it adds nothing to what is learnt about the target's deposit "
    "type. Each hole lists the other candidates whose value is of its target "
    "(holes_sharing_information_target), and each target has one value at programme level, its "
    "best hole's (best_hole, programme_value_of_information_usd); nothing adds the values of "
    "holes. What a second hole adds by meeting a target the first misses is not valued, since "
    "the crossing shares of two holes are not known together, and neither is what its own log "
    "of mineralisation adds to the first's about whether a deposit is there.",
    "A hole costs its mobilisation plus its planned length at the cost per metre.",
)
#: The linked target's row of the targets table on the realisations basis, in words.
TARGET_REALISED = (
    "The linked target as the drill calculation's realisations hold it: each realisation worth "
    "its deposit type's mean value times the type's chance of holding a deposit at the target, "
    "where it holds the target in a target volume, nothing elsewhere; the decision is the go "
    "rule's on that value and lower P(economic) now."
)
#: The method on the realisations basis, as the facts and the summary state it.
METHOD_REALISED = (
    "Value of information (Eidsvik, Mukerji and Bhattacharjya 2015) over the drill "
    "calculation's own realisations: how much better the go rule's decision on the linked "
    "target is made once the hole's log is known, averaged over the logs the hole could read.",
    "The values are the drill calculation's (06_designs/Design_Values.csv), each that of the "
    "hole drilled first and alone, given no result before it, as its economic contingent plan's "
    "first step values it, with its Monte Carlo standard error; this run computes none, so a "
    "hole's value here and in the plan are one number. Each realisation, drawn as a deposit "
    "type by the deposit-type link, holds a deposit only with its type's chance of holding one "
    "at the linked target, and is worth its type's mean value over the deposit-value run's "
    "draws times that chance where it holds the target in one of the run's target volumes and "
    "nothing elsewhere; types the value run does not value count as worth nothing. The values "
    "and the class of record are at the base rate the deposit-value run decides by; where the "
    "calculation recorded the other base rate's values too, they stand beside them. A scenario "
    "is a realisation "
    "drawn by its weight and the log the hole reads there through the logging channel the "
    "designs were scored with; the log re-weights the realisations by Bayes' rule, and the gain "
    "is what the go rule's decision pays after the log less what it pays now, both at the value "
    "the log leaves (information_value.decision_gains). The calculation's logs read a bin "
    "mineralised by whether the realisation's target is there, not by whether it holds a "
    "deposit, so on this basis no log moves the chance of a deposit; a deposit-body hole, "
    "valued here by its body, reads it (mineralised_log).",
    "The go rule's decision now is taken on the linked target over the same realisations, and "
    "classes the holes. The targets each hole's predicted interval lies in, with their values "
    "from the deposit-value run, are given for context and decide nothing.",
    "The values of holes are alternatives, not a sum: every hole's value is of the one linked "
    "target, and what two holes are worth together is what the contingent plan values them at.",
    "A hole costs its mobilisation plus its planned length at the cost per metre, as the drill "
    "calculation costed it from the same inputs.",
)
CLASS_RULES_REALISED = (
    "the go rule decides the linked target a go now over the drill calculation's realisations, "
    "the hole is aimed at a decided target volume, and it meets the target in at least one "
    "plausible model; a deposit-body hole, valued by its body, is at most an exploration hole.",
    "is no resource hole, and the value of what it would learn drilled first and alone exceeds "
    "its cost, or it is the first hole of the calculation's economic contingent plan, which "
    "drills it where the plan is worth more than nothing.",
    "neither; listed here only, never in a drill package.",
)
CLASS_RULES = (
    "tests a target whose deposit-value decision is go: its predicted target interval lies in "
    "the area or passes through the body valued as a go, and the drill calculation's target "
    "volume it is aimed at is decided (its cells' persistence reaches the bar at the lower end "
    "of their interval); a hole aimed at an undecided volume, or a deposit-body hole, aimed at "
    "no target volume, is at most an exploration hole.",
    "tests no go target, and the value of what it would learn exceeds its cost.",
    "tests no go target, and the value of what it would learn does not exceed its cost; listed "
    "here only, never in a drill package.",
)
