"""Rock classes read from core pXRF chemistry, learnt from the holes a geologist logged.

A logged hole says which rock its core is and its pXRF says what that rock's chemistry is, so a
classifier learnt from the logged holes reads a rock class from the chemistry of any hole read
on the same scale, logged or not. The result interprets chemistry; it is never a geologist's
log, and it is reported with how well it named the rock of each logged hole it was not learnt
from.

The chemistry of a stretch of core is a composite of the reference-scale series over a fixed
length: per declared element the geometric mean of its readings there, a reading below detection
taken at half its limit. Rock-forming elements share one whole with the light elements the
instrument does not read, so only their ratios carry information: the classifier reads the
logarithm of each element's ratio to the first declared element. It is linear discriminant
analysis, each class a normal distribution with its own mean and the covariance pooled over
the classes, the prior of a class its share of the composites it was learnt from.

A composite of a logged hole takes the logged code that covers more than half of it, each code
counted over the union of its intervals and a stretch logged with two codes given to neither
(``drillholes.coded_spans``); a code no class names (a dyke or a rock logged in one hole only) trains nothing, and what the classifier
calls those composites is reported, because a rock it never learnt is still given one of the
classes it knows. Each logged hole is classified by a classifier learnt from the other logged
holes only, so its comparison with its own log is a test on unseen core; a hole nobody logged is
classified by the classifier learnt from every logged hole.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal, Self

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_validator

__all__ = ["LabelSource", "RockClassSpec", "RockClasses", "classify"]


class _Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class LabelSource(_Contract):
    """Where a logged hole's rock codes are read: a column of its geology or sampling table."""

    table: Literal["geology", "sampling"]
    column: str = Field(min_length=1)


class RockClassSpec(_Contract):
    """``rock_classes`` of a database specification.

    ``classes`` names each class with the logged codes it takes; ``labels`` names, per logged
    hole, the table and column its codes are read from. ``elements`` are read on the reference
    scale, the first the one every other is taken as a ratio to. A classifier is learnt only
    where every class has at least ``minimum_composites`` composites.

    Each logged hole is tested on a classifier learnt without it, but on composites whose
    instrument conversion was fitted on every hole's pairs, its own among them (the audit of 13
    December 2026, ML-01). ``fold_conversions``, an alternative off by default, fits the
    conversion without the tested hole too (``core_pxrf.CorePXRF.series_without``), so its test
    reads as a forecast for core never seen; off, the method of record.
    """

    classes: dict[str, list[str]]
    labels: dict[str, LabelSource] = Field(min_length=1)
    elements: list[str] = Field(min_length=3)
    composite_length_m: float = Field(gt=0)
    minimum_composites: int = Field(ge=2)
    basis: str = Field(min_length=1)
    fold_conversions: bool = False

    @model_validator(mode="after")
    def distinct(self) -> Self:
        if len(self.classes) < 2 or any(not codes for codes in self.classes.values()):
            raise ValueError("rock classes need at least two classes, each with its codes")
        codes = [_code(code) for codes in self.classes.values() for code in codes]
        if len(set(codes)) != len(codes):
            raise ValueError("a logged code belongs to one rock class only")
        if len(set(self.elements)) != len(self.elements):
            raise ValueError("an element is declared once")
        return self

    def class_of(self, code: str) -> str:
        return next((name for name, codes in self.classes.items() if code in map(_code, codes)), "")


@dataclass
class RockClasses:
    """The classified composites, the test on each logged hole and what untrained codes became,
    with each labelled hole's log as the stretches it covers (``logged``,
    :func:`logged_intervals`)."""

    composites: pd.DataFrame
    validation: pd.DataFrame
    untrained: pd.DataFrame
    summary: dict[str, Any] = field(default_factory=dict)
    logged: pd.DataFrame = field(default_factory=pd.DataFrame)


def _code(value) -> str:
    return str(value).strip().upper()


def chemistry_composites(series: pd.DataFrame, spec: RockClassSpec) -> pd.DataFrame:
    """Per hole, the geometric mean of each element's readings in each fixed-length stretch.

    Only a stretch where every declared element is known is kept. A reading below detection
    whose limit the instrument did not state (a Bruker ``< LOD``) could lie anywhere below it, so
    it leaves its element unknown in that stretch rather than leaving the mean to the readings
    that were detected.
    """

    rows = series[series.element.isin(spec.elements)].copy()
    if "converted" not in rows:
        rows["converted"] = False
    length = spec.composite_length_m
    rows["bin"] = np.floor(rows.depth_m.to_numpy(float) / length).astype(int)
    censored = rows.censored.astype(bool).to_numpy()
    limit = rows.detection_limit_ppm.to_numpy(float)
    value = np.where(censored, limit / 2, rows.value_ppm.to_numpy(float))
    unknown = rows[censored & ~np.isfinite(limit)][["hole_id", "bin", "element"]]
    rows = rows.assign(log_ppm=np.log10(np.where(value > 0, value, np.nan)))
    rows = rows[np.isfinite(rows.log_ppm)]
    keys = ["hole_id", "bin"]
    chemistry = rows.pivot_table(index=keys, columns="element", values="log_ppm", aggfunc="mean")
    chemistry = chemistry.reindex(columns=spec.elements)
    for hole, stretch, element in unknown.drop_duplicates().itertuples(index=False):
        if (hole, stretch) in chemistry.index:
            chemistry.loc[(hole, stretch), element] = np.nan
    chemistry = chemistry.dropna()
    grouped = rows.groupby(keys)
    extra = pd.DataFrame(
        {
            "readings": grouped.reading_id.nunique(),
            "instruments": grouped.instrument.agg(lambda s: "; ".join(sorted(set(map(str, s))))),
            "converted_share": grouped.converted.agg(lambda s: float(np.mean(s.astype(bool)))),
        }
    )
    table = (10**chemistry).add_suffix("_ppm").join(extra).reset_index()
    table.insert(1, "from_m", table.pop("bin") * length)
    table.insert(2, "to_m", table.from_m + length)
    return table.sort_values(["hole_id", "from_m"], ignore_index=True)


def logged_codes(
    geology: pd.DataFrame, sampling: pd.DataFrame, spec: RockClassSpec
) -> pd.DataFrame:
    """Each labelled hole's logged intervals with their code and class."""

    parts = []
    for hole, source in spec.labels.items():
        table = geology if source.table == "geology" else sampling
        if table.empty or source.column not in table:
            raise ValueError(f"{hole}: the {source.table} table has no column {source.column!r}")
        rows = table[
            (table.hole_id == hole)
            & table.from_m.notna()
            & table.to_m.notna()
            & table[source.column].notna()
        ]
        codes = rows[source.column].map(_code)
        rows, codes = rows[codes != ""], codes[codes != ""]
        # A sampling sheet's field duplicates repeat their sample's interval and code; two
        # codes on one interval are a disagreement, kept for the labelling to withhold.
        kept = ~pd.DataFrame(
            {"from_m": rows.from_m.to_numpy(float), "to_m": rows.to_m.to_numpy(float),
             "code": codes.to_numpy()}
        ).duplicated().to_numpy()  # fmt: skip
        rows, codes = rows[kept], codes[kept]
        if rows.empty:
            raise ValueError(f"{hole} has no {source.table} intervals to read its rock codes from")
        parts.append(
            pd.DataFrame(
                {
                    "hole_id": hole,
                    "from_m": rows.from_m.to_numpy(float),
                    "to_m": rows.to_m.to_numpy(float),
                    "code": codes.to_numpy(),
                }
            )
        )
    return pd.concat(parts, ignore_index=True)


#: The columns of :func:`logged_intervals`.
LOGGED_COLUMNS = ("hole_id", "from_m", "to_m", "code", "logged_class", "conflict")


def logged_intervals(codes: pd.DataFrame, spec: RockClassSpec) -> pd.DataFrame:
    """Each labelled hole's log (:func:`logged_codes`) as disjoint stretches with one code each,
    a code counted once over the union of its intervals and a stretch logged with two codes kept
    as a ``conflict`` with no code (``drillholes.coded_spans``): the rock a geologist logged,
    whether or not its chemistry was read, which the deposit check takes before any class read
    from the chemistry (audit ML-03)."""

    from mining_pipeline.core.drilling.drillholes import CONFLICT, coded_spans

    rows = [
        (str(hole), start, stop, "" if code == CONFLICT else code, code == CONFLICT)
        for hole, own in codes.groupby("hole_id", sort=True)
        for start, stop, code in coded_spans(zip(own.from_m, own.to_m, own.code, strict=True))
    ]
    frame = pd.DataFrame(rows, columns=["hole_id", "from_m", "to_m", "code", "conflict"])
    frame.insert(4, "logged_class", [spec.class_of(code) if code else "" for code in frame.code])
    return frame[list(LOGGED_COLUMNS)]


def _label(composites: pd.DataFrame, codes: pd.DataFrame, spec: RockClassSpec) -> pd.DataFrame:
    """Each composite's logged code: the one whose stretches (``drillholes.coded_spans``) cover
    more than half of it, with the metres of it logged with conflicting codes
    (``logged_conflict_m``), which count for no code (audit ML-04)."""

    from mining_pipeline.core.drilling.drillholes import CONFLICT, coded_spans

    spans = {
        str(hole): coded_spans(zip(own.from_m, own.to_m, own.code, strict=True))
        for hole, own in codes.groupby("hole_id")
    }
    logged, conflict = [], []
    starts, ends = composites.from_m.to_numpy(float), composites.to_m.to_numpy(float)
    for hole, start, end in zip(composites.hole_id, starts, ends, strict=True):
        by_code: dict[str, float] = {}
        for low, high, code in spans.get(str(hole), ()):
            metres = min(high, end) - max(low, start)
            if metres > 0:
                by_code[code] = by_code.get(code, 0.0) + metres
        disputed = by_code.pop(CONFLICT, 0.0)
        best = max(by_code, key=lambda code: (by_code[code], code), default="")
        logged.append(best if best and by_code[best] > (end - start) / 2 else "")
        conflict.append(disputed)
    return composites.assign(
        logged_code=logged,
        logged_class=[spec.class_of(code) if code else "" for code in logged],
        logged_conflict_m=conflict,
    )


@dataclass(frozen=True)
class _Model:
    classes: tuple[str, ...]
    means: np.ndarray
    precision: np.ndarray
    log_priors: np.ndarray


def _features(frame: pd.DataFrame, elements: list[str]) -> np.ndarray:
    logs = np.log10(frame[[f"{element}_ppm" for element in elements]].to_numpy(float))
    return logs[:, 1:] - logs[:, :1]


def _fit(features: np.ndarray, labels: np.ndarray, classes: tuple[str, ...]) -> _Model:
    means = np.vstack([features[labels == name].mean(axis=0) for name in classes])
    residuals = features - means[[classes.index(name) for name in labels]]
    covariance = residuals.T @ residuals / (len(features) - len(classes))
    if np.linalg.cond(covariance) > 1e10:
        raise ValueError("the declared elements' ratios are collinear in the logged composites")
    priors = np.array([np.mean(labels == name) for name in classes])
    return _Model(classes, means, np.linalg.inv(covariance), np.log(priors))


def _posterior(model: _Model, features: np.ndarray) -> np.ndarray:
    offsets = features[:, None, :] - model.means[None, :, :]
    distance = np.einsum("nkd,de,nke->nk", offsets, model.precision, offsets)
    score = model.log_priors - distance / 2
    score -= score.max(axis=1, keepdims=True)
    probability = np.exp(score)
    return probability / probability.sum(axis=1, keepdims=True)


def _learnt(
    features: np.ndarray,
    labels: np.ndarray,
    mask: np.ndarray,
    classes: tuple[str, ...],
    minimum: int,
    *,
    strict: bool = False,
) -> _Model | None:
    counts = [int(np.sum(mask & (labels == name))) for name in classes]
    if min(counts) < minimum:
        return None
    try:
        return _fit(features[mask], labels[mask], classes)
    except ValueError:
        # A fold whose ratios are collinear without one hole cannot be learnt: that hole
        # takes the classifier of every logged hole and is not counted in the test.
        if strict:
            raise
        return None


def _fold_posterior(
    series: pd.DataFrame, hole: str, codes, spec: RockClassSpec, own: pd.DataFrame
) -> tuple[np.ndarray, np.ndarray] | None:
    """The posterior of ``hole``'s composites ``own`` from a classifier learnt on the other
    logged holes, every composite read from ``series`` (one whose conversions were fitted
    without ``hole``), and which of ``own`` it reaches: a composite the fold's series does
    not form alike (an element left unconverted) is not reached. ``None`` where the fold
    cannot be learnt."""

    classes = tuple(spec.classes)
    fold = _label(chemistry_composites(series, spec), codes, spec)
    features = _features(fold, spec.elements)
    labels = fold.logged_class.to_numpy()
    rows = (fold.hole_id.astype(str) == str(hole)).to_numpy()
    model = _learnt(features, labels, (labels != "") & ~rows, classes, spec.minimum_composites)
    if model is None:
        return None
    spans = {
        (round(float(a), 6), round(float(b), 6)): index
        for index, (a, b) in enumerate(zip(fold.from_m[rows], fold.to_m[rows], strict=True))
    }
    found = [
        spans.get((round(float(a), 6), round(float(b), 6)))
        for a, b in zip(own.from_m, own.to_m, strict=True)
    ]
    reached = np.array([index is not None for index in found], bool)
    probability = np.full((len(own), len(classes)), math.nan)
    if reached.any():
        held = features[rows][[index for index in found if index is not None]]
        probability[reached] = _posterior(model, held)
    return probability, reached


def classify(
    series: pd.DataFrame,
    geology: pd.DataFrame,
    sampling: pd.DataFrame,
    spec: RockClassSpec,
    *,
    refit: Callable[[str], pd.DataFrame] | None = None,
) -> RockClasses:
    """Classify every composite of every hole and test the classifier on each logged hole.

    ``refit`` gives, for a tested hole, every hole's series with the conversions fitted
    without it (``RockClassSpec.fold_conversions``): the hole is then tested on a classifier
    learnt from that series, and a composite of it the series does not form alike takes the
    classifier of every logged hole and is not counted in the test."""

    classes = tuple(spec.classes)
    codes = logged_codes(geology, sampling, spec)
    composites = _label(chemistry_composites(series, spec), codes, spec)
    features = _features(composites, spec.elements)
    trained = (composites.logged_class != "").to_numpy()
    labels = composites.logged_class.to_numpy()
    holes = composites.hole_id.to_numpy()

    def learnt(mask: np.ndarray, *, strict: bool = False) -> _Model | None:
        return _learnt(features, labels, mask, classes, spec.minimum_composites, strict=strict)

    every = learnt(trained, strict=True)
    if every is None:
        raise ValueError(
            f"the logged holes hold fewer than {spec.minimum_composites} composites of a class"
        )
    probability = np.full((len(composites), len(classes)), math.nan)
    held_out = np.zeros(len(composites), bool)
    learnt_from = np.full(len(composites), "", dtype=object)
    logged_holes = sorted(set(holes[trained]))
    for hole in sorted(set(holes)):
        rows = holes == hole
        model, sources = every, logged_holes
        others = [name for name in logged_holes if name != hole]
        if hole in spec.labels and refit is not None:
            probability[rows] = _posterior(every, features[rows])
            learnt_from[rows] = ", ".join(sources)
            fold = _fold_posterior(refit(hole), hole, codes, spec, composites[rows])
            if fold is not None:
                where = np.flatnonzero(rows)[fold[1]]
                probability[where] = fold[0][fold[1]]
                held_out[where] = True
                learnt_from[where] = ", ".join(others)
            continue
        if hole in spec.labels:
            own = learnt(trained & ~rows)
            if own is not None:
                model, sources = own, others
                held_out[rows] = True
        probability[rows] = _posterior(model, features[rows])
        learnt_from[rows] = ", ".join(sources)
    for index, name in enumerate(classes):
        composites[f"p_{name}"] = probability[:, index]
    composites["rock_class"] = np.asarray(classes)[probability.argmax(axis=1)]
    composites["held_out"] = held_out
    composites["learnt_from"] = learnt_from
    tested = composites[held_out & trained]
    validation = (
        tested.groupby(["hole_id", "logged_class", "rock_class"]).size().rename("composites")
    ).reset_index()
    untrained = composites[(composites.logged_code != "") & ~trained]
    called = (
        untrained.groupby(["logged_code", "rock_class"]).size().unstack(fill_value=0)
        if len(untrained)
        else pd.DataFrame()
    )
    called = called.reindex(columns=list(classes), fill_value=0).add_prefix("called_")
    called.insert(0, "composites", called.sum(axis=1))
    summary = _summary(composites, tested, spec, classes, every)
    if refit is not None:
        summary["held_out_test"]["conversions"] = "fitted without the tested hole"
        summary["held_out_test"]["composites_not_reached"] = int(
            np.sum(np.isin(holes, list(spec.labels)) & trained & ~held_out)
        )
    return RockClasses(
        composites=composites,
        validation=validation,
        untrained=called.reset_index(),
        summary=summary,
        logged=logged_intervals(codes, spec),
    )


def _against_class_shares(trained, tested, classes) -> dict[str, Any]:
    """Each logged hole's test beside a forecast without chemistry: its composites called by the
    class shares of the other logged holes' composites (audit ML-05; a tie of shares goes to the
    class declared first). Per hole, how many of its logged composites were tested and how many
    were not (no classifier could be learnt without it, or its fold's series did not form them),
    and the accuracy and Brier score of both; the holes, not the composites, are the independent
    units, and the pooled baseline is given only to set beside the pooled test."""

    def brier(block, probability) -> float:
        truth = block.logged_class.to_numpy()
        observed = np.column_stack([truth == name for name in classes]).astype(float)
        return float(np.mean(np.sum((probability - observed) ** 2, axis=1)))

    by_hole: dict[str, Any] = {}
    hits = squares = scored = 0.0
    for hole, block in trained.groupby("hole_id"):
        own = tested[tested.hole_id == hole]
        others = trained.logged_class[trained.hole_id != hole]
        counts = np.array([np.sum(others == name) for name in classes], dtype=float)
        entry: dict[str, Any] = {
            "logged_composites": len(block),
            "tested_composites": len(own),
            "not_tested": len(block) - len(own),
        }
        if len(own) and counts.sum() > 0:
            shares = counts / counts.sum()
            accuracy = float(np.mean(own.logged_class == classes[int(np.argmax(shares))]))
            baseline = brier(own, np.broadcast_to(shares, (len(own), len(classes))))
            entry |= {
                "accuracy": round(float(np.mean(own.rock_class == own.logged_class)), 3),
                "brier_score": round(brier(own, own[[f"p_{n}" for n in classes]].to_numpy()), 4),
                "class_shares_accuracy": round(accuracy, 3),
                "class_shares_brier_score": round(baseline, 4),
            }
            hits += accuracy * len(own)
            squares += baseline * len(own)
            scored += len(own)
        by_hole[str(hole)] = entry
    return {
        "holes_tested": int(tested.hole_id.nunique()),
        "by_hole": by_hole,
        "class_shares": {
            "accuracy": round(hits / scored, 3) if scored else None,
            "brier_score": round(squares / scored, 4) if scored else None,
            "basis": "each tested hole's composites called by the class shares of the other "
            "logged holes' composites, with no chemistry: the forecast a classifier must beat "
            "to show the chemistry adds anything",
        },
    }


def _summary(composites, tested, spec: RockClassSpec, classes, every: _Model) -> dict[str, Any]:
    truth = tested.logged_class.to_numpy()
    called = tested.rock_class.to_numpy()
    observed = np.column_stack([truth == name for name in classes]).astype(float)
    brier = (
        float(np.mean(np.sum((tested[[f"p_{n}" for n in classes]].to_numpy() - observed) ** 2, 1)))
        if len(tested)
        else None
    )
    trained = composites[composites.logged_class != ""]
    return {
        "classes": {name: list(codes) for name, codes in spec.classes.items()},
        "elements": list(spec.elements),
        "ratio_to": spec.elements[0],
        "composite_length_m": spec.composite_length_m,
        "basis": spec.basis,
        "training_composites": {
            str(hole): {str(k): int(v) for k, v in block.logged_class.value_counts().items()}
            for hole, block in trained.groupby("hole_id")
        },
        "priors_learnt_from_every_logged_hole": {
            name: round(float(math.exp(value)), 3)
            for name, value in zip(classes, every.log_priors, strict=True)
        },
        "held_out_test": {
            "composites": len(tested),
            "recall": {
                name: (
                    round(float(np.mean(called[truth == name] == name)), 3)
                    if np.any(truth == name)
                    else None
                )
                for name in classes
            },
            "accuracy_by_hole": {
                str(hole): round(float(np.mean(block.rock_class == block.logged_class)), 3)
                for hole, block in tested.groupby("hole_id")
            },
            "brier_score": None if brier is None else round(brier, 4),
            **_against_class_shares(trained, tested, classes),
        },
        "classified_composites": {
            str(hole): {str(k): int(v) for k, v in block.rock_class.value_counts().items()}
            for hole, block in composites.groupby("hole_id")
        },
    }
