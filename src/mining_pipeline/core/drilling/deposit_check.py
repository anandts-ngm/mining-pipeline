"""The drafted deposit-model likelihoods tested against what the drill holes went through.

The catalogue (``config/methodology/deposit_models.json``) states, for every deposit model, how
likely each level of each kind of evidence is. A drill hole observes some of those kinds
directly, and this module reads them from a ``drilling.database`` run as the catalogue's levels:

- ``host_rock`` and ``intrusion_proximity``: each 2 m composite's logged rock code, or where no
  geologist logged the hole the rock class its core chemistry was read as, classed by the
  licence's rock-unit table (``deposit_sources.RockUnits``). A composite of intrusive rock is
  ``inside``; one within the catalogue's proximal distance of intrusive core along the hole is
  ``proximal`` (the distance along the hole can only overstate the distance to the intrusion);
  anything farther could be proximal, distal or remote. The proximity is scored given the host
  rock (the catalogue's ``given``): a composite of intrusive rock is both, so the two count once.
- ``magnetic`` and ``ip``: the logged magnetite and sulphides, which cause a magnetic and a
  chargeable response. Over the declared share of the logged metres at the declared intensity
  the hole is ``direct`` (magnetite) or chargeable (sulphides); otherwise it rules those out and
  allows every other level.
- ``mineral_system:<system>``: the logged alteration features, each mapped to the satellite
  alteration group it stands for. A logged interval reaches a system where it shows the
  system's minimum number of its groups; the hole's share of such intervals against the share
  over every hole of the run gives the catalogue's ratio levels. A group whose features a log
  never writes is unknown, and an interval it could decide is left out.
- ``geochemistry:<model>``: each model's pathfinder suite in the core pXRF readings on the
  reference instrument's scale, every reading judged against a fence drawn from all the run's
  readings of its element, the suite's level as the soils' (``deposit_evidence.suite_levels``).
  Elements the pXRF cannot measure (the declared ``unusable`` list) are left out of every suite.

Shape, size, depth to top and resistivity are not seen by a hole, and rock chips are not core.
A licence's historical holes are read into the same forms by ``historical_check`` (their rock
descriptions classed, their laboratory assays judged by method) and are tested alike.

The hole's levels are scored by the catalogue (``evidence_contract.score``) and set against a
prediction: the licence's priors, and where a deposit-hypotheses run is given, the relative
weights (its posterior) of the area holding the collar and of every body the trace crosses,
through the body's own cells where the run wrote them (``crossings.body_crossings``). The
hole's own evidence is reported as each model's weighted support ratio against barren ground and its
relative weight under the licence's priors, never as a probability of discovery. For each
prediction a kind of evidence *agrees* where the level it makes most likely is one the hole
shows, and is a *miss* where the levels the hole shows had less than the declared probability
under it (the prediction's weights times the drafted likelihoods), both as predicted and after
the hole's other evidence updates it. The predicted deposit type is *against* the hole where
another model explains the hole's evidence at least the declared ratio better (a support ratio
between the two). Few drilled intervals are mineralised, so the check mostly catches gross
misses.

The models are only ever compared with each other above, so a set in which every model reads
the holes badly still has a favourite. Each model is therefore also set against two references
that know no deposit at all (``reference_check``), hole by hole and summed over the holes in
drilling order: a uniform one, giving every level of each observed kind the same chance, and the
null, giving each level the share of the other holes that showed it. The null is the
structure-free hypothesis of Mern et al. (2024, "Intelligent prospector v2.0",
arXiv:2410.10610), which matches the data's histograms and nothing else; a model whose summed
log-likelihood falls below it is falsified in their sense. Where most holes show one level, a
model that merely favours that level beats the uniform reference however little it explains,
but not the null. Neither reference is a hypothesis: they take no prior and no weight.
"""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

import numpy as np
import pandas as pd
from pydantic import Field

from mining_pipeline.core.drilling.drillholes import OVERLAP_TOLERANCE_M
from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import Contract
from mining_pipeline.core.interpretation.deposit_evidence import (
    conditioned,
    suite_levels,
)
from mining_pipeline.core.interpretation.deposit_hypotheses import (
    conditional_likelihood,
    context_of,
    marginal_row,
    observation_likelihood,
)
from mining_pipeline.core.interpretation.deposit_models import LEVELS, CompiledHypotheses, Cut
from mining_pipeline.core.interpretation.deposit_sources import RockUnits
from mining_pipeline.core.interpretation.evidence_contract import (
    HOLE_PRESENT,
    HOLE_UNSEEN,
    Observation,
    Reliability,
    Support,
    score,
    support_ratios,
)

__all__ = [
    "BODY_CONTROL",
    "AlterationGroups",
    "BodyAllowance",
    "CheckSettings",
    "CoreGeochemistry",
    "FeatureProxy",
    "HoleEvidence",
    "Verdicts",
    "classify_rocks",
    "clip_spans",
    "compare",
    "drilling_order",
    "fences",
    "hole_evidence",
    "judge_readings",
    "reference_check",
    "spans_text",
    "system_intervals",
]

#: The references every deposit model is set against (``reference_check``).
REFERENCES = ("uniform", "null")
REFERENCE_COLUMNS = (
    "order",
    "hole_id",
    "observed_kinds",
    "effective_observations",
    "model",
    "label",
    "log_likelihood",
    "uniform_log_likelihood",
    "log_support_ratio_vs_uniform",
    "below_uniform",
    "null_log_likelihood",
    "log_support_ratio_vs_null",
    "below_null",
    "cumulative_log_likelihood",
    "cumulative_uniform_log_likelihood",
    "cumulative_log_support_ratio_vs_uniform",
    "cumulative_below_uniform",
    "cumulative_null_log_likelihood",
    "cumulative_log_support_ratio_vs_null",
    "cumulative_below_null",
)


class FeatureProxy(Contract):
    """Logged features that cause a geophysical response: present over a hole where one of
    ``features`` reaches ``level`` over at least ``minimum_share`` of its logged metres."""

    features: tuple[str, ...] = Field(min_length=1)
    level: int = Field(ge=1)
    minimum_share: float = Field(gt=0.0, le=1.0)
    basis: str = Field(min_length=1)


class AlterationGroups(Contract):
    """The logged features standing for each satellite alteration group of the mineral-systems
    library, the intensity from which a feature counts, and the fewest decided intervals a hole
    needs before its share of intervals reaching a system is read."""

    groups: dict[str, tuple[str, ...]] = Field(min_length=1)
    level: int = Field(ge=1)
    minimum_intervals: int = Field(ge=1)
    basis: str = Field(min_length=1)


class CoreGeochemistry(Contract):
    """The elements the core pXRF cannot measure, each with why, left out of every suite, and
    the share of a hole's readings of an element that must be judged for it to be observed: where
    most readings lie below a detection limit above the fence, only the detections are judged,
    and their share above it says nothing about the hole."""

    unusable: dict[str, str] = Field(default_factory=dict)
    minimum_judged_share: float = Field(gt=0.0, le=1.0)
    basis: str = Field(min_length=1)


class Verdicts(Contract):
    """``miss_below``: the probability a prediction gave the levels a hole shows below which the
    kind of evidence is a miss. ``against_from_ratio``: how many times better another model must
    explain a hole's evidence than the predicted type for the hole to count against it."""

    miss_below: Cut
    against_from_ratio: Cut


class BodyAllowance(Contract):
    """How far from a body's cells a stretch of a hole may lie and still be read as inside it,
    where each body is checked on its own stretch (``CheckSettings.body_stretch``): the body's
    position uncertainty as a standard deviation in its own cells, the unsurveyed path's
    spread of direction per 100 m (``trajectories.DeviationModel``), and the coverage factor
    that turns the combined standard deviation into the allowance (``crossings.body_windows``).
    The hole's collar uncertainty is the database's own record of it."""

    body_position_sd_cells: float = Field(ge=0.0)
    sd_azimuth_deg_per_100m: float = Field(ge=0.0)
    sd_dip_deg_per_100m: float = Field(ge=0.0)
    coverage_factor: float = Field(gt=0.0)


#: The prediction kind of a body's prediction set against the hole's out-of-body control.
BODY_CONTROL = "body control"


class CheckSettings(Contract):
    """What the check reads from the database run and how it judges it.

    Five alternatives are off by default, each a change of method awaiting the owner's approval
    (the processing standard's ``drilling.deposit-check`` gives their basis):

    - ``logged_rock_only`` (audit ML-02) reads a hole's host rock from its log alone: core
      nobody logged gives no host, where the method of record reads it from the class its
      chemistry was read as.
    - ``logged_support`` (audit VAL-14) counts a hole's logged magnetite and sulphides as the
      share of the drilled hole the log rates for them (:func:`_response`), the rest of the hole
      being neutral, where the method of record counts them as one whole observation however
      few metres the log rates.
    - ``interval_availability`` (audit VAL-15) takes an alteration group as observed in an
      interval only where the log writes it there (:func:`system_intervals`), where the method
      of record takes a blank as absent wherever the hole's log writes the group elsewhere.
    - ``checked_logs_only`` (audit VAL-13) sets aside what a log no geologist has checked says
      of the hole (``log_review``), so it neither counts nor replaces the surface's reading of
      the same evidence; the method of record reads every log, and records its status beside
      what it read either way.
    - ``body_stretch`` (audit VAL-05) checks each body a hole crosses on the stretches of the
      hole that could lie inside it, under the hole's and the body's position uncertainty
      (``body_allowance``), and sets the same prediction against the stretches that could lie
      inside no body (:data:`BODY_CONTROL`); the method of record checks every body against the
      whole hole, so the bodies one hole crosses share its observations."""

    rock_units: RockUnits
    magnetite: FeatureProxy
    sulphides: FeatureProxy
    alteration: AlterationGroups
    geochemistry: CoreGeochemistry
    verdicts: Verdicts
    logged_rock_only: bool = False
    logged_support: bool = False
    interval_availability: bool = False
    checked_logs_only: bool = False
    body_stretch: bool = False
    body_allowance: BodyAllowance | None = None


@dataclass(frozen=True)
class HoleEvidence:
    """One hole's observations as the catalogue's levels, and what the readings showed."""

    hole: str
    observations: dict[str, Observation]
    judged: pd.DataFrame


def _shares(weights: Mapping[str, float], minimum: float) -> tuple[str, ...]:
    total = sum(weights.values())
    shares = {key: value / total for key, value in weights.items()}
    allowed = tuple(key for key, share in shares.items() if share >= minimum)
    return allowed or (max(shares, key=shares.__getitem__),)


#: Where a stretch's code was read: a geologist's log, or the class the chemistry classifier
#: read from a composite.
LOGGED, INFERRED = "logged", "pXRF rock class"
#: The columns of :func:`classify_rocks`.
ROCK_COLUMNS = ("hole_id", "from_m", "to_m", "code", "code_source", "host", "intrusive", "metres")


def classify_rocks(
    classes: pd.DataFrame,
    units: RockUnits,
    *,
    logged: pd.DataFrame | None = None,
    depths: Mapping[str, float] | None = None,
    inferred: bool = True,
) -> pd.DataFrame:
    """Each stretch of core with its code, where the code was read (``code_source``), its unit's
    host class and whether it is intrusive; a code no unit matches is refused.

    With ``logged`` (``rock_classes.logged_intervals``, the database run's
    ``Logged_Rock_Intervals``), a hole's rock is its log wherever it was logged, whether or not
    its chemistry made a composite there, and the class a composite's chemistry was read as
    fills only what no log covers; a stretch logged with two codes is logged and
    uninterpretable, and nothing fills it. ``inferred`` false leaves the unlogged stretches out
    too, so no host is read for core nobody logged (audit ML-02, an alternative off by default).
    Without ``logged`` (a database run written before 15 December 2026) each composite takes its
    logged code, else its class, as such runs were read. Every stretch is clipped to its hole's
    drilled depth (``depths``), so a composite's nominal length never runs past the hole's end
    (audit ML-03)."""

    from mining_pipeline.core.drilling.drillholes import merged_spans

    holes = classes["hole_id"].astype(str) if len(classes) else pd.Series(dtype=str)
    if logged is None:
        code = classes.get("logged_code", pd.Series(np.nan, classes.index))
        source = np.where(code.notna(), LOGGED, INFERRED)
        frame = pd.DataFrame(
            {"hole_id": holes, "from_m": classes.get("from_m"), "to_m": classes.get("to_m"),
             "code": code.where(code.notna(), classes.get("rock_class")), "code_source": source}
        )  # fmt: skip
        if not inferred:
            frame = frame[frame.code_source == LOGGED]
    else:
        log = logged.assign(hole_id=logged["hole_id"].astype(str))
        conflict = log["conflict"].astype(str).str.lower() == "true"
        parts = [
            log.loc[~conflict, ["hole_id", "from_m", "to_m", "code"]].assign(code_source=LOGGED)
        ]
        if inferred and len(classes):
            covered = {
                hole: merged_spans(zip(own.from_m, own.to_m, strict=True))
                for hole, own in log.groupby("hole_id")
            }
            parts.append(
                pd.DataFrame(
                    [
                        (hole, start, stop, code, INFERRED)
                        for hole, low, high, code in zip(
                            holes, classes.from_m, classes.to_m, classes.rock_class, strict=True
                        )
                        for start, stop in _outside(float(low), float(high), covered.get(hole, ()))
                    ],
                    columns=["hole_id", "from_m", "to_m", "code", "code_source"],
                )
            )
        frame = pd.concat(parts, ignore_index=True)
    frame = frame.astype({"from_m": float, "to_m": float})
    if depths:
        deepest = frame["hole_id"].map(lambda hole: depths.get(hole, np.inf)).astype(float)
        frame["to_m"] = np.minimum(frame["to_m"].to_numpy(float), deepest.to_numpy(float))
    frame = frame[frame["to_m"] > frame["from_m"]].reset_index(drop=True)
    code = frame["code"].astype(str)
    found = [units.classify(value) for value in code]
    unmatched = sorted({value for value, unit in zip(code, found, strict=True) if unit is None})
    if unmatched:
        raise ValueError(f"no rock unit of the table matches the core codes {unmatched}")
    matched = [unit for unit in found if unit is not None]
    return frame.assign(
        code=code.to_numpy(),
        host=np.array([unit.host for unit in matched], dtype=object),
        intrusive=np.array([unit.intrusive for unit in matched], dtype=bool),
        metres=(frame["to_m"] - frame["from_m"]).to_numpy(float),
    )[list(ROCK_COLUMNS)]


def _outside(low: float, high: float, covered) -> list[tuple[float, float]]:
    """The parts of ``low`` to ``high`` that none of the merged spans ``covered`` holds."""

    parts, start = [], low
    for begin, end in covered:
        if end <= start or begin >= high:
            continue
        if begin > start:
            parts.append((start, begin))
        start = max(start, end)
    if start < high:
        parts.append((start, high))
    return parts


def _geology(
    rocks: pd.DataFrame, compiled: CompiledHypotheses, whole: pd.DataFrame | None = None
) -> dict[str, Observation]:
    """The host rock and intrusion proximity of ``rocks``. Where ``rocks`` is a stretch of the
    hole, ``whole`` is the hole's rock: the distance to intrusive core is measured to the
    hole's intrusive core wherever it lies, since core just outside the stretch is as near."""

    if rocks.empty:
        why = "no composite of the hole has a logged code or a rock class"
        return {"host_rock": Observation(None, why), "intrusion_proximity": Observation(None, why)}
    rock = rocks[rocks["host"].notna()]
    host_cut = compiled.cut("host_rock", "minimum_share")
    found: dict[str, Observation] = {}
    if rock.empty:
        found["host_rock"] = Observation(None, "only cover was logged")
    else:
        metres = {str(k): float(v) for k, v in rock.groupby("host")["metres"].sum().items()}
        sources = {str(k): float(v) for k, v in rock.groupby("code_source")["metres"].sum().items()}
        found["host_rock"] = Observation(
            _shares(metres, host_cut),
            ", ".join(f"{k} {v:.0f} m" for k, v in sorted(metres.items())),
            {"metres": metres, "codes_from": sources},
        )
        rock = rock.sort_values("from_m")
        middles = ((rock["from_m"] + rock["to_m"]) / 2).to_numpy(float)
        intrusive = rock["intrusive"].to_numpy(bool)
        near = compiled.cut("intrusion_proximity", "proximal_within_m")
        anchors = middles[intrusive]
        if whole is not None:
            hosted = whole[whole["host"].notna() & whole["intrusive"].astype(bool)]
            anchors = ((hosted["from_m"] + hosted["to_m"]) / 2).to_numpy(float)
        if len(anchors):
            gap = np.abs(middles[:, None] - anchors[None, :]).min(axis=1)
        else:
            gap = np.full(len(middles), np.inf)
        weights = rock["metres"].to_numpy(float)
        bands = {
            "inside": float(weights[intrusive].sum()),
            "proximal": float(weights[~intrusive & (gap <= near)].sum()),
            "unresolved": float(weights[~intrusive & (gap > near)].sum()),
        }
        allowed = _shares(
            {k: v for k, v in bands.items() if v > 0},
            compiled.cut("intrusion_proximity", "minimum_share"),
        )
        levels = tuple(
            dict.fromkeys(
                level
                for band in allowed
                for level in (("proximal", "distal", "remote") if band == "unresolved" else (band,))
            )
        )
        found["intrusion_proximity"] = Observation(
            levels,
            ", ".join(f"{k} {v:.0f} m" for k, v in bands.items() if v > 0)
            + " (distances along the hole)",
            {"metres": bands},
        )
    return found


def _proxy(features: pd.DataFrame, proxy: FeatureProxy) -> tuple[float, float] | None:
    """The hole's logged metres where one of the proxy's features reaches its level, and the
    metres where the log writes any of them; None where it writes none."""

    rows = features[features["feature"].isin(proxy.features)]
    if rows.empty:
        return None
    peak = rows.groupby(["from_m", "to_m"])["intensity"].max().reset_index()
    metres = (peak["to_m"] - peak["from_m"]).to_numpy(float)
    return float(metres[peak["intensity"].to_numpy(float) >= proxy.level].sum()), float(
        metres.sum()
    )


def _response(
    features: pd.DataFrame,
    proxy: FeatureProxy,
    present: tuple[str, ...],
    kind: str,
    drilled_m: float | None = None,
    stretch: bool = False,
) -> Observation:
    """The level the hole's logged proxy features show, judged on the metres the log rates.

    The share is of the metres the log rates for one of the features, not of the hole: core the
    log leaves unrated counts neither way, so without ``drilled_m`` a few rated metres decide a
    long hole as one whole observation (audit VAL-14), and the words say so. With
    ``drilled_m`` (the check's ``logged_support``) the observation counts as the share of the
    drilled hole the log rates, at most one, and the unrated rest of the hole is neutral: the
    rule by which a level read from model cells counts as the share of a target's plan the
    cells see (``geophysical_levels``; a power prior, Ibrahim and Chen 2000). ``stretch`` says
    that ``features`` and ``drilled_m`` are those of a stretch of the hole, not the whole hole."""

    found = _proxy(features, proxy)
    if found is None:
        return Observation(None, f"the log writes none of {', '.join(proxy.features)}")
    reached, logged = found
    share = reached / logged if logged > 0 else 0.0
    levels = (
        present
        if share >= proxy.minimum_share
        else tuple(level for level in LEVELS[kind] if level not in present)
    )
    words = (
        f"{', '.join(proxy.features)} at intensity {proxy.level} or more over {reached:.0f} of "
        f"the {logged:.0f} m the log rates for {'it' if len(proxy.features) == 1 else 'them'} "
        f"({100 * share:.0f} %; core left unrated is not counted)"
    )
    measure = {"metres": reached, "logged_m": logged, "share": share}
    if drilled_m is None:
        return Observation(levels, words, measure)
    # The rated metres are a sum of interval lengths, which can fall short of the drilled length
    # in their last places (Nergui Undur's DTDH2605: 200.39999999999998 of 200.4 m); such a log
    # rates the whole hole.
    rated = 1.0 if logged >= drilled_m - OVERLAP_TOLERANCE_M else logged / drilled_m
    whose, drilled, rest = (
        ("the stretch's", "read", "the stretch")
        if stretch
        else ("the hole's", "drilled", "the hole")
    )
    if rated <= 0.0 or logged <= 0.0:
        return Observation(None, f"the log rates none of {whose} {drilled_m:.0f} m", measure)
    return Observation(
        levels,
        f"{words}; the log rates {100 * rated:.1f} % of the {drilled_m:.0f} m {drilled}, and it "
        "counts as that share of one observation",
        {**measure, "drilled_m": drilled_m, "rated_share": rated},
        support=Support(
            count=logged,
            unit="logged metres",
            weight=rated,
            basis=(
                f"the log rates {logged:.1f} of {whose} {drilled_m:.1f} m for "
                f"{', '.join(proxy.features)}, and the rest of {rest} says nothing either way"
            ),
        ),
    )


def system_intervals(
    features: pd.DataFrame,
    alteration: AlterationGroups,
    systems: Mapping[str, tuple[tuple[str, ...], int]],
    *,
    per_interval: bool = False,
) -> pd.DataFrame:
    """Per hole, logged interval and system: whether the interval reaches the system's minimum
    groups (true, false, or missing where a group not observed could decide it).

    A group is observed in an interval where the hole's log writes it anywhere: a blank cell of
    a written column then reads as absent, which holds only where the log's template makes a
    blank mean inspected and absent (audit VAL-15). ``per_interval`` (the check's
    ``interval_availability``, off by default) observes a group only in the intervals where
    the log writes one of its features, so a blank stays unknown."""

    group_of = {f: g for g, names in alteration.groups.items() for f in names}
    rows = features[features["feature"].isin(group_of)].assign(
        group=lambda frame: frame["feature"].map(group_of)
    )
    by = ["hole_id", "from_m", "to_m"] if per_interval else ["hole_id"]
    written = rows.groupby(by)["group"].agg(lambda groups: set(groups)).to_dict()
    shown = (
        rows[rows["intensity"] >= alteration.level]
        .groupby(["hole_id", "from_m", "to_m"])["group"]
        .agg(lambda groups: set(groups))
    )
    intervals = rows[["hole_id", "from_m", "to_m"]].drop_duplicates()
    out = []
    for hole, start, end in intervals.itertuples(index=False):
        present = shown.get((hole, start, end), set())
        for system, (groups, minimum) in systems.items():
            have = len(present & set(groups))
            seen = written.get((hole, start, end) if per_interval else hole, set())
            unknown = len(set(groups) - seen)
            reaches = True if have >= minimum else (False if have + unknown < minimum else None)
            out.append((hole, start, end, system, reaches))
    return pd.DataFrame(out, columns=["hole_id", "from_m", "to_m", "system", "reaches"])


def _systems(
    intervals: pd.DataFrame,
    hole: str,
    compiled: CompiledHypotheses,
    minimum: int,
    spans: Sequence[tuple[float, float]] | None = None,
) -> dict[str, Observation]:
    """Each mineral system's level in ``hole``: its share of decided logged metres reaching the
    system against the share over every hole of the run. With ``spans`` the hole's share is
    that of its intervals cut to the spans (:func:`clip_spans`), and the run's stays the whole
    run's, the population the level is judged against."""

    cuts = compiled.kind_cuts("mineral_system")
    found: dict[str, Observation] = {}
    for system in compiled.systems:
        mine = intervals[intervals["system"] == system]
        decided = mine[mine["reaches"].notna()]
        own = decided[decided["hole_id"] == hole]
        if spans is not None:
            own = clip_spans(own, spans)
        metres = own["to_m"] - own["from_m"]
        if len(own) < minimum:
            found[f"mineral_system:{system}"] = Observation(
                None, f"{len(own)} logged intervals decide the system; {minimum} needed"
            )
            continue
        everyone = decided["to_m"] - decided["from_m"]
        share = float(metres[own["reaches"].astype(bool)].sum() / metres.sum())
        run_share = float(everyone[decided["reaches"].astype(bool)].sum() / everyone.sum())
        ratio = share / run_share if run_share > 0 else (math.inf if share > 0 else 0.0)
        level = (
            "expressed"
            if ratio >= cuts["expressed_from_ratio"]
            else "weak"
            if ratio >= cuts["weak_from_ratio"]
            else "not_expressed"
        )
        found[f"mineral_system:{system}"] = Observation(
            (level,),
            f"{100 * share:.0f} % of {metres.sum():.0f} decided logged m reach the system, "
            f"{ratio:.1f} times the {100 * run_share:.0f} % of every hole",
            {"share": share, "run_share": run_share, "ratio": ratio, "intervals": len(own)},
        )
    return found


def fences(readings: pd.DataFrame, unusable: Mapping[str, str]) -> pd.DataFrame:
    """Each usable element's fence over every reading of the run (``geochem.element_thresholds``:
    a Tukey upper fence on log values, readings below detection at their limits where known)."""

    from mining_pipeline.core.geochemistry.geochem import element_thresholds

    usable = sorted(set(readings["element"]) - set(unusable))
    if not usable:
        return pd.DataFrame(columns=["element", "fence_ppm", "readings", "reason"])
    table = element_thresholds(readings, elements=tuple(usable))
    return table[["element", "fence_ppm", "readings", "detections", "reason"]]


def judge_readings(readings: pd.DataFrame, table: pd.DataFrame, population: str) -> pd.DataFrame:
    """Each reading above its element's fence (true), at or below it, or below a detection limit
    at or below it (false), or unknown: no fence, a limit above the fence, or over range at a
    ceiling not above it (``verdicts.screen``, with ``over_limit`` where the readings carry it)."""

    from mining_pipeline.core.geochemistry.verdicts import screen

    fence = readings["element"].map(dict(zip(table["element"], table["fence_ppm"], strict=True)))
    fence = pd.to_numeric(fence, errors="coerce")
    anomalous = screen(
        readings["value_ppm"].astype(float),
        fence,
        censored=readings["censored"].astype(bool),
        limits=pd.to_numeric(readings["detection_limit_ppm"], errors="coerce"),
        over_range=readings["over_limit"].astype(bool) if "over_limit" in readings else None,
    )
    return readings.assign(population=population, fence_ppm=fence, anomalous=anomalous)


def _reviewed(
    found: dict[str, Observation], rocks: pd.DataFrame, status: str, gate: bool
) -> dict[str, Observation]:
    """``found`` with the log's review ``status`` beside each observation read from the log:
    the logged mineral intensities and alteration, and the host rock and intrusion proximity
    where any of their metres are the log's codes. With ``gate`` (the check's
    ``checked_logs_only``) each of them is set aside unless the log is checked: recorded with
    its levels, never scored, so it replaces no surface reading either (``drilled_update``)."""

    from mining_pipeline.core.drilling.log_review import CHECKED

    from_log = {"magnetic", "ip"} | {name for name in found if name.startswith("mineral_system:")}
    if (rocks["code_source"] == LOGGED).any():
        from_log |= {"host_rock", "intrusion_proximity"}
    aside = Reliability(
        None,
        f"set aside: read from a geology log whose review status is {status}, and only a log a "
        "geologist has checked counts (audit VAL-13, an alternative off by default)",
    )
    out = dict(found)
    for name in from_log & set(found):
        item = found[name]
        if not item.observed:
            continue
        out[name] = replace(
            item,
            measure={**item.measure, "log_review": status},
            reliability=aside if gate and status != CHECKED else item.reliability,
        )
    return out


def clip_spans(frame: pd.DataFrame, spans: Sequence[tuple[float, float]]) -> pd.DataFrame:
    """``frame``'s intervals (``from_m`` to ``to_m``) cut to ``spans`` (disjoint stretches
    along one hole): the part of each interval inside a span it overlaps, as its own row with
    the interval's other values, and nothing outside every span. An interval's values are taken
    to hold all along it, as its log or composite states them; ``metres``, where the frame has
    it, is measured again."""

    if frame.empty:
        return frame
    parts = []
    starts, stops = frame["from_m"].to_numpy(float), frame["to_m"].to_numpy(float)
    for top, base in spans:
        start, stop = np.maximum(starts, float(top)), np.minimum(stops, float(base))
        keep = stop > start
        parts.append(frame[keep].assign(from_m=start[keep], to_m=stop[keep]))
    out = pd.concat(parts, ignore_index=True) if parts else frame.iloc[0:0]
    if "metres" in out:
        out = out.assign(metres=(out["to_m"] - out["from_m"]).to_numpy(float))
    return out


def _within(readings: pd.DataFrame, spans: Sequence[tuple[float, float]]) -> pd.DataFrame:
    """The ``readings`` that lie in one of ``spans``: a point reading by its depth, an assay of
    an interval (a historical hole's) by its interval's middle."""

    if readings.empty:
        return readings
    depth = (
        pd.to_numeric(readings["depth_m"], errors="coerce")
        if "depth_m" in readings
        else pd.Series(np.nan, index=readings.index)
    )
    if "from_m" in readings and "to_m" in readings:
        middle = (
            pd.to_numeric(readings["from_m"], errors="coerce")
            + pd.to_numeric(readings["to_m"], errors="coerce")
        ) / 2
        depth = depth.fillna(middle)
    where = depth.to_numpy(float)
    inside = np.zeros(len(readings), bool)
    for top, base in spans:
        inside |= (where >= float(top)) & (where <= float(base))
    return readings[inside]


def spans_text(spans: Sequence[tuple[float, float]]) -> str:
    """``spans`` in words: '110-160 m and 170-172 m down the hole'."""

    parts = [f"{top:g}-{base:g} m" for top, base in spans]
    joined = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + f" and {parts[-1]}"
    return f"{joined} down the hole" if parts else "no stretch of the hole"


def hole_evidence(
    hole: str,
    *,
    rocks: pd.DataFrame,
    features: pd.DataFrame,
    intervals: pd.DataFrame,
    judged: pd.DataFrame,
    settings: CheckSettings,
    compiled: CompiledHypotheses,
    unusable: Collection[str] | None = None,
    drilled_m: float | None = None,
    log_review: str | None = None,
    spans: Sequence[tuple[float, float]] | None = None,
) -> HoleEvidence:
    """Every kind of evidence the compiled hypotheses score, as ``hole`` shows it.

    ``unusable`` names the elements left out of every suite: by default the core pXRF's
    (``settings.geochemistry.unusable``). A historical hole's laboratory assays are not the
    pXRF's, so it is read with none (``historical_check``). ``drilled_m`` is the hole's drilled
    length, which ``settings.logged_support`` weighs the logged minerals by; ``log_review`` its
    log's review status (``log_review.STATES``), recorded beside what the log shows and, under
    ``settings.checked_logs_only``, setting aside what an unchecked log shows. ``None`` for a
    hole whose log has no review record (a historical hole).

    ``spans`` (disjoint stretches along the hole; ``None`` for the whole hole) reads the hole's
    evidence from those stretches alone (``settings.body_stretch``): its rock, logged
    minerals and alteration cut to them (:func:`clip_spans`) and its readings inside them
    (:func:`_within`). What the evidence is judged against stays the run's: the pXRF fences,
    the alteration shares of every hole and the distance to the hole's intrusive core wherever
    it lies. The logged share then counts against the stretches' length, and every reason says
    which stretches it was read in."""

    found: dict[str, Observation] = {
        kind: Observation(None, why) for kind, why in HOLE_UNSEEN.items()
    }
    mine = rocks[rocks["hole_id"] == hole]
    whole = None
    if spans is not None:
        whole, mine = mine, clip_spans(mine, spans)
        drilled_m = float(sum(base - top for top, base in spans))
    found.update(_geology(mine, compiled, whole))
    own = features[features["hole_id"] == hole]
    if spans is not None:
        own = clip_spans(own, spans)
    length = drilled_m if settings.logged_support else None
    if own.empty:
        for kind in ("magnetic", "ip"):
            found[kind] = Observation(None, "the hole has no logged mineral intensities")
    elif settings.logged_support and not (
        length is not None and math.isfinite(length) and length > 0
    ):
        for kind in ("magnetic", "ip"):
            found[kind] = Observation(
                None,
                "the hole's drilled length is unknown, so what share of it the log rates "
                "cannot be measured",
            )
    else:
        stretch = spans is not None
        found["magnetic"] = _response(
            own, settings.magnetite, HOLE_PRESENT["magnetic"], "magnetic", length, stretch
        )
        found["ip"] = _response(own, settings.sulphides, HOLE_PRESENT["ip"], "ip", length, stretch)
    if own.empty:
        for system in compiled.systems:
            found[f"mineral_system:{system}"] = Observation(None, "no logged alteration")
    else:
        found.update(
            _systems(intervals, hole, compiled, settings.alteration.minimum_intervals, spans)
        )
    if log_review is not None:
        found = _reviewed(found, mine, log_review, settings.checked_logs_only)
    readings = judged[judged["hole_id"] == hole]
    if spans is not None:
        readings = _within(readings, spans)
    shares = readings.groupby("element")["anomalous"].agg(lambda values: values.notna().mean())
    enough = set(shares.index[shares >= settings.geochemistry.minimum_judged_share])
    mine = readings[readings["anomalous"].notna() & readings["element"].isin(enough)]
    mine = mine.assign(anomalous=mine["anomalous"].astype(bool))
    unusable = set(settings.geochemistry.unusable if unusable is None else unusable)
    cuts = compiled.kind_cuts("geochemistry")
    for key, elements in compiled.suites.items():
        usable = tuple(element for element in elements if element not in unusable)
        name = f"geochemistry:{key}"
        if not usable:
            found[name] = Observation(None, "every element of the suite is unusable on pXRF")
        elif mine.empty:
            found[name] = Observation(None, "no core pXRF reading of the hole can be judged")
        else:
            item = suite_levels(mine, {key: usable}, cuts)[key]
            sparse = sorted(set(usable) & (set(shares.index) - enough))
            found[name] = (
                replace(item, measure={**item.measure, "too_few_judged": sparse})
                if sparse
                else item
            )
        found[f"rock_geochemistry:{key}"] = Observation(None, "drill core is not a rock chip")
    if spans is not None:
        where = spans_text(spans)
        found = {
            name: replace(item, reason=f"in {where}: {item.reason}") for name, item in found.items()
        }
    return HoleEvidence(hole, conditioned(found, compiled.model), mine)


def _likelihood(
    compiled, name: str, levels: Sequence[str], others: Mapping[str, Observation]
) -> dict[str, float]:
    """Each model's probability of the observed ``levels`` of ``name`` given the hole's other
    observed kinds, as far as the link between two kinds makes them depend: a conditioned kind
    (intrusion proximity) is scored given its conditioning kind's levels in ``others``, and a
    conditioning kind (the host rock) given the levels of the kind conditioned on it, by Bayes'
    rule over the joint the chain rule defines. Any other kind is its row summed over the
    levels."""

    model = compiled.model
    seen = {key: tuple(item.levels or ()) for key, item in others.items() if item.scored}
    if name in model.conditionals:
        return observation_likelihood(model, name, levels, None, context_of(model, name, seen))
    dependent = [
        (kind, seen[kind])
        for kind, link in model.conditionals.items()
        if link.given == name and kind in seen
    ]
    rows = model.likelihoods[name]
    plain = {key: sum(rows[key][level] for level in levels) for key in model.keys}
    if not dependent:
        return plain
    kind, shown = dependent[0]
    joint = conditional_likelihood(model, kind, shown, tuple(levels))
    marginal = conditional_likelihood(model, kind, shown)
    return {
        key: plain[key] * joint[key] / marginal[key] if marginal[key] > 0 else 0.0
        for key in model.keys
    }


def _scored(compiled, observations: Mapping[str, Observation], prior: Mapping[str, float]):
    return score(compiled, observations, priors=prior)


def compare(
    evidence: HoleEvidence,
    prediction: Mapping[str, float],
    compiled: CompiledHypotheses,
    verdicts: Verdicts,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The hole's evidence against one prediction (a relative weight per model: the licence's
    priors, or a deposit-hypotheses run's posterior): the deposit-type verdict, the hole's own
    relative weights under the licence's priors and weighted support ratios against barren ground, and
    each observed kind's verdict."""

    model = compiled.model
    observed = {name: item for name, item in evidence.observations.items() if item.scored}
    prior = {key: float(prediction.get(key, 0.0)) for key in model.keys}
    licence = _scored(compiled, observed, model.priors)
    updated = _scored(compiled, observed, prior) if observed else {"probabilities": prior}
    # The hole's own likelihood of each model is its posterior under the licence's priors over
    # those priors; only the ratios between models are used.
    weight = {
        key: licence["probabilities"][key] / model.priors[key] if model.priors[key] > 0 else 0.0
        for key in model.keys
    }
    top = max(prior, key=prior.__getitem__)
    best_other = max((k for k in model.keys if k != top), key=weight.__getitem__)
    ratio = weight[best_other] / weight[top] if weight[top] > 0 else math.inf
    against = verdicts.against_from_ratio.value
    if not observed:
        type_verdict = "not tested"
    elif ratio <= 1.0:
        type_verdict = "supports"
    else:
        type_verdict = "against" if ratio >= against else "weakly against"
    hole_top = max(weight, key=weight.__getitem__)
    factors = support_ratios(licence["log_likelihood"], compiled.barren)
    summary = {
        "predicted_top": top,
        "predicted_weight": prior[top],
        "hole_top": hole_top,
        "hole_top_support_ratio": factors[hole_top],
        "best_alternative": best_other,
        "alternative_ratio": ratio,
        "type_verdict": type_verdict,
        "updated_top": max(updated["probabilities"], key=updated["probabilities"].__getitem__),
        "updated_weight_of_predicted": updated["probabilities"][top],
        "observed_kinds": len(observed),
        "hole_weights": licence["probabilities"],
        "hole_support_ratios": factors,
        "updated_weights": updated["probabilities"],
    }
    rows = []
    miss = verdicts.miss_below.value
    for name, item in observed.items():
        if name not in model.likelihoods:
            continue
        levels = tuple(item.levels or ())
        rows_of = {k: marginal_row(model, name, k) for k in model.keys}
        predicted = {
            level: sum(prior[k] * rows_of[k][level] for k in model.keys)
            for level in model.levels[name]
        }
        mode = max(predicted, key=predicted.__getitem__)
        shown = sum(predicted[level] for level in levels)
        others = {key: value for key, value in observed.items() if key != name}
        held = _scored(compiled, others, prior)["probabilities"] if others else prior
        likelihood = _likelihood(compiled, name, levels, others)
        held_out = sum(held[k] * likelihood[k] for k in model.keys)
        rows.append(
            {
                "evidence": name,
                "observed": " or ".join(levels),
                "reason": item.reason,
                "predicted_mode": mode,
                "p_mode": predicted[mode],
                "p_observed": shown,
                "p_observed_held_out": held_out,
                "expected_by_predicted_top": max(rows_of[top], key=rows_of[top].__getitem__),
                "p_observed_by_predicted_top": likelihood[top],
                "verdict": "agrees"
                if mode in levels
                else ("miss" if min(shown, held_out) < miss else "partly"),
                "predicted_top_verdict": "miss" if likelihood[top] < miss else "fits",
            }
        )
    return summary, rows


def drilling_order(collars: pd.DataFrame) -> tuple[list[str], str]:
    """The holes in the order they were finished, and that order's basis in words.

    The order is by the collar sheets' ``finished`` date read as an ISO date (the form the
    database writes). Holes finished the same day keep the database's order between them, and
    holes with no readable finish date (still drilling, or never recorded) follow in the
    database's order. Without any finish date the order is the database's.
    """

    holes = collars["hole_id"].astype(str).reset_index(drop=True)
    finished = pd.to_datetime(
        collars["finished"].astype("string").reset_index(drop=True)
        if "finished" in collars
        else pd.Series(pd.NA, index=holes.index, dtype="string"),
        format="ISO8601",
        errors="coerce",
    )
    if finished.isna().all():
        return list(holes), "the database run's collar order: no hole records when it was finished"
    order = finished.sort_values(kind="stable", na_position="last").index
    basis = "the date each hole was finished (the collar sheets' finished date), holes finished "
    basis += "the same day in the database run's collar order"
    undated = int(finished.isna().sum())
    if undated:
        basis += f"; {undated} without a readable finish date last, in that order"
    return [holes[i] for i in order], basis


def _reference_log_likelihood(
    model, contributions: Mapping[str, Mapping[str, Any]], others: Sequence[Mapping[str, Any]]
) -> float:
    """A hole's weighted log-likelihood under level counts that start with one count shared
    evenly by the kind's levels and add each of ``others``' observations of the kind, spread
    evenly over the levels it allows.

    With no other hole this is the uniform reference; with them, the null."""

    def counts_of(name: str) -> dict[str, float]:
        levels = model.levels[name]
        counts = dict.fromkeys(levels, 1.0 / len(levels))
        for other in others:
            seen = other.get(name)
            if seen is None:
                continue
            for level in seen["observed"]:
                counts[level] += 1.0 / len(seen["observed"])
        return counts

    total = 0.0
    for name, item in contributions.items():
        counts = counts_of(name)
        link = model.conditionals.get(name)
        if link is None:
            shown = sum(counts[level] for level in item["observed"]) / sum(counts.values())
        else:
            # The references keep the map's link as the models do: a conditioning level that
            # fixes this kind's level fixes it for them too, and under any other the levels the
            # link leaves free share the counts, so no model gains on a reference for the link.
            fixed = set(link.implies.values())
            free = sum(value for level, value in counts.items() if level not in fixed)
            observed = set(item["observed"])
            within = sum(counts[level] for level in observed - fixed) / free if free > 0 else 0.0
            condition = counts_of(link.given)
            allowed = item.get("given_levels") or list(condition)
            weight = sum(condition[h] for h in allowed)
            shown = (
                sum(
                    condition[h]
                    * (float(link.implies[h] in observed) if h in link.implies else within)
                    for h in allowed
                )
                / weight
            )
        total += float(item["weight"]) * math.log(shown)
    return total


def reference_check(evidence: Sequence[HoleEvidence], compiled: CompiledHypotheses) -> pd.DataFrame:
    """Each catalogue model's log-likelihood (nats) of each hole's observations against a uniform
    reference's and the null's, per hole and summed over the holes in the order given.

    The models' log-likelihoods are those ``compare`` reads the hole's support ratios from: the
    same observed kinds, each raised to its weight (``evidence_contract.weights``),
    the priors left out. Both references score an observation the way a model's row does: one
    that allows several levels (a hole that rules out direct magnetics allows ``halo``,
    ``adjacent`` and ``absent``) by the sum of the probabilities of the levels it allows, raised
    to the observation's weight. So every log support ratio against a reference is a
    difference of commensurable sums, and an observation allowing every level scores one under
    every model and both references, and tests nothing.

    The uniform reference gives each of a kind's n levels probability 1/n, so m allowed levels
    score m/n. It is weak where most holes show the same level: a model that favours that level
    beats it whatever else it gets wrong.

    The null gives each level its share among the other holes' observations of the kind (the
    structure-free hypothesis of Mern et al. 2024, which matches the data's histograms; the hole
    itself is left out, as the geology ensemble's structure-free forecast leaves it out). Another
    hole's observation that allows m levels counts 1/m to each, since it cannot say which, so
    every hole counts once. Before the other holes are counted the levels share one count
    between them, 1/n each (Perks' prior, a Dirichlet prior of total weight one; Perks 1947,
    Journal of the Institute of Actuaries 73, 285-334), so with N other holes a level is
    (count + 1/n) / (N + 1). A level no other hole showed keeps
    1 / (n (N + 1)) instead of zero, and a kind no other hole observed falls back to the uniform
    reference exactly.

    Laplace's rule of succession, one count to every level, is not used: its prior weighs as n
    holes (seven for host rock), so beside the ten or so holes of a licence it pulls the null
    most of the way back to uniform and the null is no longer the holes' histogram. With ten
    other holes all felsic it would give felsic host rock 11/17, below the 0.80 the catalogue's
    greisen row gives it, where Perks' rule gives 71/77. That the doubt about a level no hole
    showed is worth one hole is a judgement. The null learns from every other hole, before or
    after this one in the order, so the order only decides when a sum first falls below it.

    A model is ``below_uniform`` (``below_null``) on a hole where its log support ratio against
    that reference is negative, and ``cumulative_below_uniform`` (``cumulative_below_null``)
    where the sum over the holes up to and including that one is. A model still below the null
    after the last hole explains the holes worse than their histograms do and is falsified in
    Mern et al.'s sense. A hole with no observed kind adds nothing. A model whose rows give a
    level a hole shows probability zero has minus infinity on that hole and from then on.
    """

    model = compiled.model
    labels = {key: model.hypotheses[key].get("label", key) for key in model.keys}
    scored = []
    for item in evidence:
        observed = {name: found for name, found in item.observations.items() if found.scored}
        if observed:
            result = _scored(compiled, observed, model.priors)
            scored.append((result["log_likelihood"], result["contributions"]))
        else:
            scored.append((dict.fromkeys(model.keys, 0.0), {}))
    everyone = [contributions for _, contributions in scored]
    totals = dict.fromkeys(model.keys, 0.0)
    reference_totals = dict.fromkeys(REFERENCES, 0.0)
    rows = []
    for index, (item, (own, contributions)) in enumerate(zip(evidence, scored, strict=True)):
        others = everyone[:index] + everyone[index + 1 :]
        reference = {
            "uniform": _reference_log_likelihood(model, contributions, ()),
            "null": _reference_log_likelihood(model, contributions, others),
        }
        for name in REFERENCES:
            reference_totals[name] += reference[name]
        for key in model.keys:
            totals[key] += own[key]
            row: dict[str, Any] = {
                "order": index + 1,
                "hole_id": item.hole,
                "observed_kinds": len(contributions),
                "effective_observations": sum(
                    float(found["weight"]) for found in contributions.values()
                ),
                "model": key,
                "label": labels[key],
                "log_likelihood": own[key],
                "cumulative_log_likelihood": totals[key],
            }
            for name in REFERENCES:
                factor = own[key] - reference[name]
                cumulative = totals[key] - reference_totals[name]
                row |= {
                    f"{name}_log_likelihood": reference[name],
                    f"log_support_ratio_vs_{name}": factor,
                    f"below_{name}": factor < 0.0,
                    f"cumulative_{name}_log_likelihood": reference_totals[name],
                    f"cumulative_log_support_ratio_vs_{name}": cumulative,
                    f"cumulative_below_{name}": cumulative < 0.0,
                }
            rows.append(row)
    return pd.DataFrame(rows, columns=list(REFERENCE_COLUMNS))
