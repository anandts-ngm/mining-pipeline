"""What a deposit check says of each drilled hole, set beside the deposit hypotheses its area held
before drilling, as the drillhole package draws it on its core pXRF pages.

The drillhole package (``products.drill_database_package``) reads a ``drilling.deposit-check`` run
made on its own database run and, through it, the ``interpretation.deposit-hypotheses`` run the
check tested the holes against. Nothing here scores a model. The suites read from the core pXRF,
the model a hole's evidence favours with its Bayes factor against barren ground, the verdict
against the licence's priors, and the weights each area or body gave the models before drilling
and after the hole's evidence are the two runs' own; each reading is judged against the check's
own fence by the check's own rule (``deposit_check.judge_readings``), and refused where the counts
differ from the check's. What is added is the comparison in words: whether the hole favours its
area's leading deposit model (the same type), a model the catalogue lists with a commodity in
common (a related type) or another one, and whether the hole's evidence raises or lowers the
model the area ranks first, which for barren ground is whether the hole looks less or more barren
than the area expects.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

import pandas as pd

from mining_pipeline.core.drilling.deposit_check import judge_readings
from mining_pipeline.products.deposit_hypotheses import factor_text

__all__ = [
    "BARREN",
    "CAVEAT",
    "DIFFERENT",
    "NO_HYPOTHESIS",
    "RELATED",
    "SAME",
    "DepositModels",
    "HoleModels",
    "Hypothesis",
    "Ranked",
    "Suite",
    "agreement_table",
    "elements_table",
    "methods",
    "read_deposit_models",
    "short_label",
    "suites_table",
]

CAVEAT = (
    "Core pXRF is screening grade, not assay grade, and it reads no gold. An element below "
    "detection is not evidence that the element is absent."
)
#: How a hole's favoured model stands to the model its area or body led with before drilling.
SAME, RELATED, DIFFERENT, BARREN = (
    "same type",
    "related type",
    "different type",
    "favours barren ground",
)
#: A hole that no area or body of the hypotheses run holds is set against the licence's priors.
NO_HYPOTHESIS = "licence priors only"
#: The kinds a drill hole never shows (``deposit_check.UNSEEN``), left off the pages.
UNSEEN = ("shape", "size", "depth", "resistivity")
#: The kinds of evidence a hole shows, as the pages name them.
KIND_WORDS = {
    "host_rock": "Host rock",
    "intrusion_proximity": "Intrusion",
    "magnetic": "Magnetite (magnetic)",
    "ip": "Sulphides (chargeable)",
}


def level_words(text: str) -> str:
    """``text`` with each catalogue level written as words ("felsic_intrusive" becomes "felsic
    intrusive"); the check records the levels by their keys."""

    from mining_pipeline.core.interpretation.deposit_models import LEVELS

    keyed = sorted({level for levels in LEVELS.values() for level in levels if "_" in level})
    return re.sub(
        r"\b(" + "|".join(map(re.escape, keyed)) + r")\b",
        lambda found: found.group(1).replace("_", " "),
        str(text),
    )


@dataclass(frozen=True)
class Ranked:
    """One deposit model of a ranking: its Bayes factor against barren ground and its weight."""

    model: str
    label: str
    bayes_factor: float
    weight: float


@dataclass(frozen=True)
class Suite:
    """One model's pathfinder suite in a hole, as the check read it: its level (``None`` where
    the check could not read it), the elements read and those above their fence, and why."""

    model: str
    label: str
    level: str | None
    read: tuple[str, ...]
    above: tuple[str, ...]
    too_few: tuple[str, ...]
    reason: str


@dataclass(frozen=True)
class Hypothesis:
    """An area or body the hole tests, as the hypotheses run ranked it before drilling, and how
    the hole stands to it.

    ``first`` is the model the target ranks first (barren ground at every target of a licence
    whose priors give it half), ``first_before`` its weight there and ``first_after`` that
    weight once the check adds the hole's evidence. ``ranked`` holds the deposit models from the
    highest weight down, barren ground left out."""

    kind: str
    name: str
    ranked: tuple[Ranked, ...]
    barren_weight: float
    first: str
    first_before: float
    first_after: float
    agreement: str
    shared: tuple[str, ...]
    movement: str
    statement: str

    @property
    def leading(self) -> Ranked | None:
        return self.ranked[0] if self.ranked else None


@dataclass(frozen=True)
class HoleModels:
    """One hole on its core pXRF page: what the check read of it, the model its evidence
    favours, the verdict against the licence's priors and the areas and bodies it tests.

    ``counts`` gives each judged element's readings, readings judged and readings above the
    fence in the hole; ``read`` the elements the check read there (at least the declared share
    of their readings judged), ``anomalous`` those of them it found above the fence in at least
    the catalogue's share of the readings."""

    hole: str
    observed_kinds: int
    suites: tuple[Suite, ...]
    others: tuple[str, ...]
    favoured: tuple[Ranked, ...]
    hole_top: str
    verdict: dict[str, Any]
    verdict_statement: str
    hypotheses: tuple[Hypothesis, ...]
    counts: dict[str, tuple[int, int, int]]
    read: tuple[str, ...]
    anomalous: tuple[str, ...]

    @property
    def own_suite(self) -> Suite | None:
        """The pathfinder suite of the model the hole favours, if that model has one."""

        return next((suite for suite in self.suites if suite.model == self.hole_top), None)

    @property
    def before_drilling(self) -> Hypothesis | None:
        """The hypothesis the summary sets the hole against: its area, else the first body."""

        return next(iter(self.hypotheses), None)


@dataclass(frozen=True)
class DepositModels:
    """A deposit-check run and its hypotheses run, read for the drillhole package.

    ``readings`` are the database run's reference-scale readings of the elements the check drew
    a core pXRF fence for, each with ``fence_ppm`` and ``anomalous`` (true above the fence,
    false at or below it, missing where it cannot be judged); ``fences`` the check's fences of
    that population; ``elements`` the elements in the order the catalogue's suites name them."""

    check_run: str
    hypotheses_run: str | None
    reference: str | None
    population: str | None
    readings: pd.DataFrame
    fences: pd.DataFrame
    elements: tuple[str, ...]
    holes: dict[str, HoleModels]
    unusable: dict[str, str]
    unmeasured: tuple[str, ...]
    minimum_judged_share: float
    sample_share: float
    against_from_ratio: float
    priors: dict[str, float]
    barren: str
    labels: dict[str, str]

    def fence(self, element: str) -> float:
        rows = self.fences[self.fences["element"] == element]
        return float(rows["fence_ppm"].iloc[0]) if len(rows) else math.nan

    def fence_reason(self, element: str) -> str:
        """Why the check drew no fence for ``element``, as its fences table says."""

        rows = self.fences[self.fences["element"] == element]
        reason = rows["reason"].iloc[0] if len(rows) and "reason" in rows else None
        return str(reason) if isinstance(reason, str) and reason else "no fence"


def short_label(label: str) -> str:
    """A model's label without its parenthesised qualifier or its alternative ("vein or
    replacement" is "vein"), for a table cell or a sentence."""

    return label.split(" (", 1)[0].split(" or ", 1)[0]


def _measure(value) -> dict[str, Any]:
    if not isinstance(value, str) or not value.strip():
        return {}
    found = json.loads(value)
    return found if isinstance(found, dict) else {}


def _judged(readings: pd.DataFrame, fences: pd.DataFrame, population: str | None) -> pd.DataFrame:
    columns = ["hole_id", "depth_m", "element", "value_ppm", "censored", "detection_limit_ppm"]
    if readings.empty or fences.empty or population is None:
        return pd.DataFrame(columns=[*columns, "population", "fence_ppm", "anomalous"])
    kept = readings[readings["element"].isin(set(fences["element"].astype(str)))]
    kept = kept.assign(hole_id=kept["hole_id"].astype(str)).reset_index(drop=True)
    return judge_readings(kept, fences, population)


def _counts(judged: pd.DataFrame) -> dict[tuple[str, str], tuple[int, int]]:
    rows = judged[judged["anomalous"].notna()]
    if rows.empty:
        return {}
    counted = (
        rows.assign(anomalous=rows["anomalous"].astype(bool))
        .groupby(["hole_id", "element"])["anomalous"]
        .agg(judged="size", above="sum")
    )
    return {
        (str(hole), str(element)): (int(row["judged"]), int(row["above"]))
        for (hole, element), row in counted.iterrows()
    }


def _same_judgement(check, judged: pd.DataFrame) -> None:
    """Refuse a check that judged other readings than the database run holds: the pages would
    highlight readings the check never saw above its fence."""

    holes = set(judged["hole_id"].astype(str))
    recorded = check.table("readings_by_hole")
    theirs = {
        (str(row["hole_id"]), str(row["element"])): (int(row["judged"]), int(row["above_fence"]))
        for row in recorded.to_dict("records")
        if str(row["hole_id"]) in holes
    }
    mine = _counts(judged)
    if mine != theirs:
        differing = sorted(set(mine.items()) ^ set(theirs.items()))[:4]
        raise ValueError(
            f"{check.run_id} judged other core pXRF readings than its database run holds "
            f"(hole, element, (judged, above the fence): {differing}): make the check again"
        )


def read_deposit_models(
    check,
    hypotheses,
    compiled,
    readings: pd.DataFrame,
    reference: str | None,
    holes: Sequence[str],
) -> DepositModels:
    """``check`` (``deposit_check.CheckRun``) and ``hypotheses`` (``deposit_hypotheses
    .HypothesesRun``, or ``None`` where the check read none) for the ``holes`` of the database
    run whose reference-scale core pXRF ``readings`` (on the scale ``reference``) the check
    judged. ``compiled`` is the licence the check scored with (``CheckRun.check_licence``): its
    models' labels and commodities, barren ground and the catalogue's share of anomalous
    readings."""

    settings = check.facts.get("settings") or {}
    geochemistry = settings.get("geochemistry") or {}
    population = f"core pXRF on the {reference} scale" if reference else None
    fences = check.table("fences")
    if len(fences) and "population" in fences:
        fences = fences[fences["population"].astype(str) == population]
    fences = fences.assign(element=fences["element"].astype(str)) if len(fences) else fences
    judged = _judged(readings, fences.reset_index(drop=True), population)
    _same_judgement(check, judged)
    observations = check.table("observations")
    observations = observations.assign(hole_id=observations["hole_id"].astype(str))
    geochem = observations[observations["evidence"].astype(str).str.startswith("geochemistry:")]
    order: list[str] = []
    for value in geochem["measure"]:
        order += [e for e in _measure(value).get("elements", {}) if e not in order]
    fenced = [str(e) for e in fences["element"]] if len(fences) else []
    elements = tuple(
        [e for e in order if e in fenced] + sorted(e for e in fenced if e not in order)
    )
    unusable = {str(k): str(v) for k, v in (geochemistry.get("unusable") or {}).items()}
    suite_elements = {e for suite in compiled.suites.values() for e in suite}
    measured = set(judged["element"]) | set(fenced)
    found = DepositModels(
        check_run=check.run_id,
        hypotheses_run=check.hypotheses_run,
        reference=reference,
        population=population,
        readings=judged,
        fences=fences.reset_index(drop=True),
        elements=elements,
        holes={},
        unusable=unusable,
        unmeasured=tuple(sorted(suite_elements - measured - set(unusable))),
        minimum_judged_share=float(geochemistry.get("minimum_judged_share", math.nan)),
        sample_share=compiled.cut("geochemistry", "sample_share"),
        against_from_ratio=float(
            ((settings.get("verdicts") or {}).get("against_from_ratio") or {}).get(
                "value", math.nan
            )
        ),
        priors=dict(compiled.model.priors),
        barren=compiled.barren,
        labels={key: str(item["label"]) for key, item in compiled.model.hypotheses.items()},
    )
    verdicts = check.verdicts.assign(hole_id=check.verdicts["hole_id"].astype(str))
    rankings = check.table("hole_rankings")
    rankings = rankings.assign(hole_id=rankings["hole_id"].astype(str))
    commodities = {
        key: tuple(str(c) for c in item.get("commodities") or ())
        for key, item in compiled.model.hypotheses.items()
    }
    tested = verdicts["prediction_kind"].isin(("area", "body"))
    built = {}
    for hole in holes:
        mine = verdicts["hole_id"] == hole
        own = verdicts[mine & (verdicts["prediction_kind"] == "licence priors")]
        if own.empty:
            continue
        built[hole] = _hole(
            found,
            hole,
            own.iloc[0].to_dict(),
            verdicts[mine & tested],
            observations[observations["hole_id"] == hole],
            rankings[rankings["hole_id"] == hole],
            hypotheses,
            commodities,
        )
    return replace(found, holes=built)


def _ranked(models: DepositModels, factors: Mapping[str, float], weights: Mapping[str, float]):
    rows = [
        Ranked(key, models.labels.get(key, key), float(factors.get(key, math.nan)), weight)
        for key, weight in weights.items()
        if key != models.barren
    ]
    return tuple(sorted(rows, key=lambda item: -item.weight))


def _hole(models, hole, own, tested, observations, rankings, hypotheses, commodities):
    suites, read, above = [], [], []
    others: list[str] = []
    unread: dict[str, list[str]] = {}
    for row in observations.to_dict("records"):
        evidence = str(row["evidence"])
        measure = _measure(row.get("measure"))
        observed = row["status"] == "observed"
        if evidence.startswith("geochemistry:"):
            key = evidence.split(":", 1)[1]
            counted = [e for e, found in (measure.get("elements") or {}).items() if found]
            read += [e for e in counted if e not in read]
            above += [e for e in measure.get("anomalous_elements") or () if e not in above]
            suites.append(
                Suite(
                    key,
                    models.labels.get(key, key),
                    str(row["levels"]) if observed else None,
                    tuple(measure.get("observed_elements") or counted),
                    tuple(measure.get("anomalous_elements") or ()),
                    tuple(measure.get("too_few_judged") or ()),
                    str(row.get("reason") or ""),
                )
            )
        elif evidence.startswith("rock_geochemistry:") or evidence in UNSEEN:
            continue
        else:
            name = KIND_WORDS.get(evidence) or (
                f"{evidence.split(':', 1)[1].replace('_', ' ').capitalize()} alteration"
                if evidence.startswith("mineral_system:")
                else evidence.replace("_", " ").capitalize()
            )
            if observed:
                others.append(f"{name}: {level_words(row['levels'])}; {level_words(row['reason'])}")
            else:
                unread.setdefault(str(row.get("reason") or ""), []).append(name)
    others += [f"Not read: {', '.join(names)} ({why})" for why, names in unread.items()]
    weights = dict(zip(rankings["model"].astype(str), rankings["relative_weight"], strict=True))
    factors = dict(
        zip(rankings["model"].astype(str), rankings["bayes_factor_vs_barren"], strict=True)
    )
    favoured = tuple(
        sorted(
            (
                Ranked(key, models.labels.get(key, key), float(factors[key]), float(weights[key]))
                for key in factors
                if key != models.barren
            ),
            key=lambda item: -item.bayes_factor,
        )
    )
    hole_top = str(own["hole_top"])
    counts = {}
    readings = models.readings[models.readings["hole_id"] == hole]
    for element, block in readings.groupby("element"):
        judged = block["anomalous"].notna()
        counts[str(element)] = (
            len(block),
            int(judged.sum()),
            int(block.loc[judged, "anomalous"].astype(bool).sum()),
        )
    found = [
        _hypothesis(models, row, hypotheses, hole_top, factors, commodities)
        for row in tested.to_dict("records")
    ]
    return HoleModels(
        hole=hole,
        observed_kinds=int(own.get("observed_kinds") or 0),
        suites=tuple(suites),
        others=tuple(others),
        favoured=favoured,
        hole_top=hole_top,
        verdict=own,
        verdict_statement=_verdict_statement(models, own),
        # The area comes first, so the summary sets the hole against its area where it has one.
        hypotheses=tuple(sorted(found, key=lambda item: item.kind != "area")),
        counts=counts,
        read=tuple(e for e in models.elements if e in read),
        anomalous=tuple(e for e in models.elements if e in above),
    )


def _verdict_statement(models: DepositModels, row: Mapping[str, Any]) -> str:
    top = str(row["predicted_top"])
    first = "barren ground" if top == models.barren else models.labels.get(top, top)
    weight = float(row["predicted_weight"])
    verdict = str(row["type_verdict"])
    if verdict == "not tested":
        return "The check read nothing of the hole that the deposit models score."
    opening = f"The licence's priors rank {first} first ({weight:.2f})"
    if verdict == "supports":
        text = f"{opening}; the hole supports it: no model explains the hole's evidence better."
    else:
        best = models.labels.get(str(row["best_alternative"]), str(row["best_alternative"]))
        text = (
            f"{opening}; the hole counts {verdict} it: {best} explains the hole "
            f"{factor_text(float(row['alternative_ratio']))} times as well "
            f"({models.against_from_ratio:g} times or more counts against)."
        )
    return (
        f"{text} Of the {int(row['observed_kinds'])} kinds read, {int(row['agrees_kinds'])} "
        f"agree with the priors' prediction, {int(row['partly_kinds'])} partly and "
        f"{int(row['miss_kinds'])} miss."
    )


def _hypothesis(models, row, hypotheses, hole_top, factors, commodities) -> Hypothesis:
    kind, name = str(row["prediction_kind"]), str(row["prediction"])
    if hypotheses is None:
        raise ValueError(f"the check tested {name} without a deposit-hypotheses run")
    weights = hypotheses.posteriors(name, kind)
    if not weights:
        raise ValueError(f"{hypotheses.run_id} ranks no {kind} {name!r}")
    ranked = _ranked(models, hypotheses.bayes_factors(name, models.barren), weights)
    leading = ranked[0] if ranked else None
    shared: tuple[str, ...] = ()
    if hole_top == models.barren:
        agreement = BARREN
    elif leading is None or hole_top == leading.model:
        agreement = SAME
    else:
        theirs = set(commodities.get(leading.model, ()))
        shared = tuple(c for c in commodities.get(hole_top, ()) if c in theirs)
        agreement = RELATED if shared else DIFFERENT
    first = str(row["predicted_top"])
    before, after = float(row["predicted_weight"]), float(row["updated_weight_of_predicted"])
    # Weights are printed to two decimals, so a change that would not show is no change.
    steady = math.isclose(before, after, abs_tol=0.005)
    if first == models.barren:
        movement = "as barren" if steady else "less barren" if after < before else "more barren"
    else:
        movement = "as expected" if steady else "stronger" if after > before else "weaker"
    found = Hypothesis(
        kind=kind,
        name=name,
        ranked=ranked,
        barren_weight=float(weights.get(models.barren, math.nan)),
        first=first,
        first_before=before,
        first_after=after,
        agreement=agreement,
        shared=shared,
        movement=movement,
        statement="",
    )
    return replace(found, statement=_statement(models, found, hole_top, factors))


def _target(item: Hypothesis) -> str:
    return item.name if item.kind == "area" else f"the body {item.name}"


def _statement(models, item: Hypothesis, hole_top: str, factors) -> str:
    """Whether the hole agrees with ``item``, in two plain sentences: the type, then how the
    hole's evidence moves the model the target ranks first."""

    target = _target(item)
    leading = item.leading
    led = (
        f"{target} leads with {short_label(leading.label)} "
        f"({factor_text(leading.bayes_factor)} times before drilling)"
        if leading is not None
        else f"{target} ranks no deposit model"
    )
    favoured = short_label(models.labels.get(hole_top, hole_top))
    own = (
        f"{favoured} ({factor_text(float(factors.get(hole_top, math.nan)))} times likelier "
        "than under barren ground)"
    )
    if item.agreement == BARREN:
        first = f"The hole's own evidence favours no deposit model over barren ground; {led}."
    elif item.agreement == SAME:
        first = f"Same type: the hole favours {own}, and {led}."
    elif item.agreement == RELATED:
        first = (
            f"Related type: the hole favours {own}, and {led}; both are deposits of "
            f"{', '.join(item.shared)}."
        )
    else:
        first = f"Different type: the hole favours {own}, and {led}."
    name = (
        "Barren ground"
        if item.first == models.barren
        else short_label(models.labels.get(item.first, item.first))
    )
    before, after = item.first_before, item.first_after
    if item.movement in ("as barren", "as expected"):
        verb = f"stays at {before:.2f} with the hole's evidence"
    else:
        verb = f"{'falls' if after < before else 'rises'} to {after:.2f} with the hole's evidence"
    words = {
        "as barren": f"the hole looks as barren as {target} expects",
        "less barren": f"the hole looks less barren than {target} expects",
        "more barren": f"the hole looks more barren than {target} expects",
        "as expected": f"as {target} expects",
        "stronger": f"stronger than {target} expects",
        "weaker": f"weaker than {target} expects",
    }[item.movement]
    second = f"{name}, first in {target} at {before:.2f} before drilling, {verb}: {words}."
    return f"{first} {second}"


# ---- tables ----------------------------------------------------------------------------------
def agreement_table(models: DepositModels) -> pd.DataFrame:
    """One row per hole and area or body it tests (one row against the licence's priors only
    where it tests none): the hole's favoured model, the verdict against the licence's priors,
    the target's ranking before drilling and how the hole stands to it."""

    rows = []
    for hole, item in models.holes.items():
        top = next((r for r in item.favoured if r.model == item.hole_top), None)
        common = {
            "hole_id": hole,
            "observed_kinds": item.observed_kinds,
            "favoured_model": item.hole_top,
            "favoured_label": models.labels.get(item.hole_top, item.hole_top),
            "favoured_bayes_factor": top.bayes_factor if top else 1.0,
            "favoured_relative_weight": top.weight if top else math.nan,
            "favoured_suite_level": (
                "" if item.own_suite is None else item.own_suite.level or "not read"
            ),
            "licence_verdict": item.verdict.get("type_verdict"),
            "licence_first_model": item.verdict.get("predicted_top"),
            "licence_best_alternative": item.verdict.get("best_alternative"),
            "licence_alternative_ratio": item.verdict.get("alternative_ratio"),
            "suites_above_fence": "; ".join(
                f"{suite.model} {suite.level}"
                for suite in item.suites
                if suite.level in ("strong", "moderate", "weak")
            ),
        }
        if not item.hypotheses:
            rows.append({**common, "before_drilling_kind": "", "before_drilling": "",
                         "agreement": NO_HYPOTHESIS})  # fmt: skip
        for hypothesis in item.hypotheses:
            leading = hypothesis.leading
            rows.append(
                {
                    **common,
                    "before_drilling_kind": hypothesis.kind,
                    "before_drilling": hypothesis.name,
                    "leading_model": leading.model if leading else None,
                    "leading_label": leading.label if leading else None,
                    "leading_bayes_factor": leading.bayes_factor if leading else math.nan,
                    "leading_weight": leading.weight if leading else math.nan,
                    "barren_weight_before": hypothesis.barren_weight,
                    "first_model": hypothesis.first,
                    "first_weight_before": hypothesis.first_before,
                    "first_weight_after": hypothesis.first_after,
                    "agreement": hypothesis.agreement,
                    "shared_commodities": ", ".join(hypothesis.shared),
                    "movement": hypothesis.movement,
                    "statement": hypothesis.statement,
                }
            )
    columns = [
        "hole_id", "before_drilling_kind", "before_drilling", "observed_kinds",
        "suites_above_fence", "favoured_model", "favoured_label", "favoured_bayes_factor",
        "favoured_relative_weight", "favoured_suite_level", "licence_verdict", "licence_first_model",
        "licence_best_alternative", "licence_alternative_ratio", "leading_model", "leading_label",
        "leading_bayes_factor", "leading_weight", "barren_weight_before", "first_model",
        "first_weight_before", "first_weight_after", "agreement", "shared_commodities",
        "movement", "statement",
    ]  # fmt: skip
    return pd.DataFrame(rows, columns=columns)


def suites_table(models: DepositModels) -> pd.DataFrame:
    """One row per hole and suite: its level as the check read it, or why it could not."""

    rows = [
        {
            "hole_id": hole,
            "model": suite.model,
            "label": suite.label,
            "level": suite.level or "not read",
            "elements_read": ", ".join(suite.read),
            "elements_above_fence": ", ".join(suite.above),
            "elements_too_few_judged": ", ".join(suite.too_few),
            "reason": suite.reason,
        }
        for hole, item in models.holes.items()
        for suite in item.suites
    ]
    columns = ["hole_id", "model", "label", "level", "elements_read", "elements_above_fence",
               "elements_too_few_judged", "reason"]  # fmt: skip
    return pd.DataFrame(rows, columns=columns)


def elements_table(models: DepositModels) -> pd.DataFrame:
    """One row per hole and element the check drew a core pXRF fence for: the fence, the hole's
    readings, those judged against it and those above it, and whether the check read the
    element in the hole and found it anomalous there."""

    rows = []
    for hole, item in models.holes.items():
        for element in models.elements:
            total, judged, above = item.counts.get(element, (0, 0, 0))
            rows.append(
                {
                    "hole_id": hole,
                    "element": element,
                    "population": models.population,
                    "fence_ppm": models.fence(element),
                    "readings": total,
                    "judged": judged,
                    "above_fence": above,
                    "read_by_check": element in item.read,
                    "anomalous_in_hole": element in item.anomalous,
                }
            )
    columns = ["hole_id", "element", "population", "fence_ppm", "readings", "judged",
               "above_fence", "read_by_check", "anomalous_in_hole"]  # fmt: skip
    return pd.DataFrame(rows, columns=columns)


def methods(models: DepositModels) -> list[str]:
    """What the core pXRF pages draw and how, for the Methods sheet."""

    hypotheses = (
        f" and the deposit-hypotheses run {models.hypotheses_run} it tested the holes against"
        if models.hypotheses_run
        else " (made without a deposit-hypotheses run, so each hole is set against the licence's "
        "priors only)"
    )
    return [
        f"Core pXRF against the deposit models: the deposit-check run {models.check_run}, made "
        f"on this database run,{hypotheses}. The suites, the model each hole's evidence favours "
        "with its Bayes factor against barren ground and relative weight, and the verdict "
        "against the licence's priors are the check's; each area's and body's ranking before "
        "drilling is the hypotheses run's, and its weight after the hole's evidence the check's.",
        "Each element the check drew a core pXRF fence for, and read in the hole (at least "
        f"{models.minimum_judged_share:.0%} of its readings judged), is drawn reading by reading "
        "on the reference scale, coloured on the geochemistry palette with one logarithmic "
        "stretch per element over every reading of the run (the 1st to the 99.5th percentile "
        "of the detections, widened to show the fence). The dashed line is the check's fence "
        "(a Tukey upper fence on log values over the run's readings); a reading above it is "
        "drawn strong with a dark end, one at or below it faded, and one below detection as a "
        "grey tick at its limit. An element is anomalous in a hole where at least "
        f"{models.sample_share:.0%} of its judged readings there lie above the fence.",
        "A hole agrees with its area's (or body's) hypothesis in type where it favours the "
        "model the area leads with (its highest-ranked model other than barren ground); it "
        "favours a related type where the catalogue lists the two models with a commodity in "
        "common, and a different type otherwise. It looks less (more) barren than the area "
        "expects where the hole's evidence lowers (raises) the weight of barren ground, the "
        "model the area ranks first; where the area ranks a deposit model first, the hole is "
        "stronger (weaker) than the area expects where its evidence raises (lowers) that "
        "model's weight.",
        CAVEAT,
    ]
