"""What a drill hole's results would be worth to the go/no-go decision on the targets it tests.

The value of information (Eidsvik, Mukerji and Bhattacharjya 2015, *Value of Information in the
Earth Sciences*, chapters 3 and 4) of a hole is how much better the decision on a target can be
made once the hole's result is known than now, averaged over the results the hole could have.

- **Targets and their value.** A target is an area or a body of a deposit-hypotheses run, valued
  by ``interpretation.deposit-value``: each deposit type has its relative weight (the run's
  posterior under the catalogue's drafted likelihoods), the mean value of a deposit of that type
  at this target and the share of its draws that pay (``TargetEconomics``). A target's value is
  the weighted mean, and the owner's go rule (``deposit_value.Decision``) decides it.
- **What a hole would show.** A hole that crosses a target logs the kinds of evidence a drilled
  hole shows, as ``drilling.deposit-check`` reads them (``hole_readings``): host rock, whether it
  is inside an intrusion, logged magnetite and sulphides, the alteration of each mineral system
  and each model's pathfinder suite in the core. Its possible results are drawn from the
  catalogue's own likelihood rows: a type drawn by its relative weight, then a level of each kind
  from that type's row. Each result updates the weights exactly as ``drilling.deposit-check``
  updates a prediction with a drilled hole (``deposit_hypotheses.posterior`` with the family
  weights), and the target's value and decision are recomputed with the updated weights.
- **The gain.** The go rule's minimum value is read as what pursuing a target costs: a target
  worth less is not worth pursuing, and pursuing one loses the difference. Where a result would
  turn a target that is not a go into a go, the hole gains the value the target then has above
  that minimum; where it would turn a go away because the target is then worth less than the
  minimum, the hole saves the shortfall. A result that leaves the decision as it is gains
  nothing, and so does one that turns a go away by the rule's probability floor while its value
  still clears the minimum: the floor is a screen on how the value is spread, not a payoff. The
  value of the hole's information about the target is the mean gain over the drawn results.
  With the value threshold alone and an exact Bayes update this is the textbook value of
  information, the expected value of deciding after the result less that of deciding now.
- **Crossing.** A hole learns about a target only where it crosses it, so the gain is taken
  times the weighted share of the drill calculation's plausible models in which the hole meets
  its target (its hit fraction, over the drilling deviation where the run forecast one). A miss
  logs ground beside the target, not in it, and leaves its weights as they are. The share is a
  frequency over the stated plausible models, not a probability of mineralisation.

Nothing here invents a tonnage or a grade: the values are the deposit-value run's, drawn from
the published grade-tonnage models of each type.
"""

from __future__ import annotations

import math
import zlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np

from mining_pipeline.core.economics.deposit_value import Decision

__all__ = [
    "CLASSES",
    "HOLE_PARTITIONS",
    "TargetEconomics",
    "classify",
    "hole_readings",
    "information_value",
    "tested_targets",
    "worth_drilling",
]

#: The classes a candidate hole falls in, in the order they are ranked.
CLASSES = ("resource", "exploration", "not worth drilling")

#: The levels a hole that logs no intrusive rock cannot tell apart: its distance along the hole
#: to intrusive core can only overstate the distance to the intrusion (``drilling.deposit-check``
#: reads such metres as proximal, distal or remote).
HOLE_PARTITIONS: dict[str, tuple[str, ...]] = {"intrusion_proximity": ("inside",)}


def hole_readings(compiled) -> dict[str, tuple[tuple[str, ...], ...]]:
    """Each kind of evidence a drilled hole shows, with the sets of levels it can tell apart:
    every kind the licence's models score except those ``drilling.deposit-check`` finds no hole
    showing (``deposit_check.UNSEEN``) and the rock chips, which are not core. The logged
    magnetite and sulphides show their present levels or rule them out (``deposit_check.PRESENT``),
    a hole is inside intrusive rock or not, and every other kind is read level by level."""

    from mining_pipeline.core.drilling.deposit_check import PRESENT, UNSEEN

    unseen = {*UNSEEN, "rock_geochemistry"}
    split = {**PRESENT, **HOLE_PARTITIONS}
    found: dict[str, tuple[tuple[str, ...], ...]] = {}
    for name in compiled.model.likelihoods:
        kind = name.split(":", 1)[0]
        if kind in unseen:
            continue
        levels = tuple(compiled.model.levels[name])
        if kind in split:
            shown = tuple(split[kind])
            found[name] = (shown, tuple(level for level in levels if level not in shown))
        else:
            found[name] = tuple((level,) for level in levels)
    return found


@dataclass(frozen=True)
class TargetEconomics:
    """One valued target of a deposit-value run: each type's relative weight, the mean value of a
    deposit of the type at this target (USD; zero for a type worth nothing or not valued) and the
    share of its draws that pay, which types are not valued, and the run's decision."""

    key: str
    kind: str
    weights: Mapping[str, float]
    value_given_type: Mapping[str, float]
    paying_given_type: Mapping[str, float]
    not_valued: frozenset[str]
    decision: str

    def row(self, weights: np.ndarray, keys: Sequence[str]) -> dict[str, np.ndarray]:
        """The target's value, its lower probability of being economic and the weight of the
        types not valued under ``weights`` (one row of relative weights per result, over
        ``keys``), as ``deposit_value.target_value`` computes them."""

        value = np.array([self.value_given_type.get(key, 0.0) for key in keys])
        paying = np.array([self.paying_given_type.get(key, 0.0) for key in keys])
        open_ = np.array([key in self.not_valued for key in keys], dtype=float)
        return {
            "value_mean_usd": weights @ value,
            "p_economic_low": weights @ paying,
            "weight_not_valued": weights @ open_,
        }


def information_value(
    compiled, target: TargetEconomics, rule: Decision, *, draws: int, seed: int
) -> dict[str, float]:
    """The value of a crossing hole's information about ``target`` (USD), with how often its
    result would change the decision and the spread of the value after it.

    ``compiled`` is the licence's compiled hypotheses (the catalogue's rows and levels) and
    ``rule`` the deposit-value run's go rule. The results are drawn from a generator seeded by
    ``seed`` and the target's key, so a target's value does not depend on which others are
    valued beside it.
    """

    from mining_pipeline.core.interpretation.deposit_evidence import Observation, family_weights

    keys = list(compiled.model.keys)
    prior = np.array([float(target.weights.get(key, 0.0)) for key in keys])
    if prior.sum() <= 0:
        raise ValueError(f"{target.key} gives no relative weight to any of the licence's models")
    prior = prior / prior.sum()
    readings = hole_readings(compiled)
    weights = family_weights({name: Observation(sets[0], "") for name, sets in readings.items()})
    rng = np.random.default_rng([int(seed), zlib.crc32(target.key.encode("utf-8"))])
    truth = rng.choice(len(keys), size=int(draws), p=prior)
    with np.errstate(divide="ignore"):
        score = np.tile(np.log(prior), (int(draws), 1))
        for name, sets in readings.items():
            rows = compiled.model.likelihoods[name]
            table = np.array([[sum(rows[key][level] for level in s) for s in sets] for key in keys])
            cumulative = np.cumsum(table[truth], axis=1)
            pick = rng.random(int(draws))[:, None] * cumulative[:, -1:]
            shown = np.minimum((pick > cumulative).sum(axis=1), len(sets) - 1)
            score += weights.get(name, 1.0) * np.log(table[:, shown].T)
    score -= score.max(axis=1, keepdims=True)
    updated = np.exp(score)
    updated /= updated.sum(axis=1, keepdims=True)
    after = target.row(updated, keys)
    before = target.row(prior[None, :], keys)
    minimum = rule.minimum_value_usd
    go_now = target.decision == "go"
    go_after = rule.is_go(after["p_economic_low"], after["value_mean_usd"])
    value = after["value_mean_usd"]
    if go_now:
        gain = np.where(~go_after, np.maximum(minimum - value, 0.0), 0.0)
    else:
        gain = np.where(go_after, value - minimum, 0.0)
    changed = go_after != go_now
    return {
        "value_of_information_given_crossing_usd": float(gain.mean()),
        "value_of_information_se_usd": float(gain.std(ddof=1) / math.sqrt(len(gain))),
        "share_changing_decision": float(changed.mean()),
        "value_mean_now_usd": float(before["value_mean_usd"][0]),
        "value_mean_after_p10_usd": float(np.quantile(value, 0.1)),
        "value_mean_after_p50_usd": float(np.quantile(value, 0.5)),
        "value_mean_after_p90_usd": float(np.quantile(value, 0.9)),
        "kinds_read": len(readings),
        "draws": int(draws),
    }


def tested_targets(
    holes, areas, bodies, *, step_m: float = 2.0
) -> dict[str, list[tuple[str, str]]]:
    """The targets each hole tests, as ``(kind, name)``: the area holding the middle of its
    predicted target interval, and every body that interval passes through between its top and
    base below the collar, as ``drilling.deposit-check`` reads a drilled hole against bodies.

    ``holes`` gives each hole's ``hole_id``, collar ``easting``, ``northing`` and ``rl_m``,
    ``azimuth_deg``, ``dip_deg`` (negative down) and the interval's ``entry_m`` and ``exit_m``
    along the planned path; a hole without a finite interval tests nothing.
    """

    import pandas as pd
    import shapely

    from mining_pipeline.core.drilling.deposit_check import bodies_crossed
    from mining_pipeline.core.drilling.hole_database import trace_points
    from mining_pipeline.core.drilling.model_check import hole_samples

    found: dict[str, list[tuple[str, str]]] = {str(hole): [] for hole in holes["hole_id"]}
    entry = pd.to_numeric(holes["entry_m"], errors="coerce").to_numpy(float)
    exit_ = pd.to_numeric(holes["exit_m"], errors="coerce").to_numpy(float)
    known = np.isfinite(entry) & np.isfinite(exit_) & (exit_ > entry)
    if not known.any():
        return found
    collars = pd.DataFrame(
        {
            "hole_id": holes["hole_id"].astype(str).to_numpy()[known],
            "easting": holes["easting"].to_numpy(float)[known],
            "northing": holes["northing"].to_numpy(float)[known],
            "elevation_m": holes["rl_m"].to_numpy(float)[known],
            "azimuth_deg": holes["azimuth_deg"].to_numpy(float)[known],
            "dip_deg": np.abs(holes["dip_deg"].to_numpy(float)[known]),
            "length_m": exit_[known],
        }
    )
    ids = [str(hole) for hole in collars["hole_id"]]
    start = dict(zip(ids, entry[known], strict=True))
    middles = (entry[known] + exit_[known]) / 2.0
    columns = ("easting", "northing", "elevation_m", "azimuth_deg", "dip_deg")
    for hole, (e, n, z, azimuth, dip), middle in zip(
        ids, collars[list(columns)].to_numpy(float), middles, strict=True
    ):
        x, y, _ = trace_points((e, n, z), azimuth, dip, [middle])[0]
        point = shapely.Point(x, y)
        found[hole] += [
            ("area", name)
            for name, shape in zip(areas["target"].astype(str), areas.geometry, strict=True)
            if shape.contains(point)
        ]
    samples = hole_samples(collars, step_m)
    samples = samples[samples["to_m"] > samples["hole_id"].map(start)]
    ground = dict(zip(ids, collars["elevation_m"].to_numpy(float), strict=True))
    for hole, names in bodies_crossed(samples, ground, bodies).items():
        found[hole] += [("body", name) for name in names]
    return found


def classify(tests_go: bool, value_of_information_usd: float, cost_usd: float) -> str:
    """A hole testing a target that is a go is a resource hole; otherwise an exploration hole
    where what it would learn is worth more than it costs, and not worth drilling where not."""

    if tests_go:
        return CLASSES[0]
    return CLASSES[1] if value_of_information_usd > cost_usd else CLASSES[2]


def worth_drilling(values, run_id: str, holes, options):
    """The drill package's programme ``holes`` and Pareto-optimal ``options`` (each with its
    ``design_id``) less those the hole-value table ``values`` classes as not worth drilling, each
    with its row of that table under ``value``; refused where no hole of the programme is left,
    since a package's design pages are its programme's."""

    rows = {
        str(row["design_id"]): row
        for row in values.to_dict("records")
        if row["hole_class"] != CLASSES[2]
    }

    def kept(frame):
        if not len(frame):
            return frame
        frame = frame[frame["design_id"].astype(str).isin(rows)]
        return frame.assign(value=[rows[str(d)] for d in frame["design_id"]])

    holes, options = kept(holes), kept(options)
    if not len(holes):
        raise ValueError(
            f"no programme hole of {run_id} is a resource or exploration hole by its hole values"
            + (f"; the designs worth drilling are {sorted(rows)}" if rows else "")
        )
    return holes, options
