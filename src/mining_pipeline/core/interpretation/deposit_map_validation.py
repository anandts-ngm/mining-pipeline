"""The deposit maps against drilled holes: each model's map tested on the drilled places.

The holes are read on the support the drill back-test reads them on: the drilling database's
reference-scale core pXRF series composited as the drill calculation composites its holes'
analyses (``hole_evidence.database_evidence``), at the composite length the database run
declared. A composite reaches the cut in an element where the lower end of the range its
readings leave open (``hole_analyses.composite_range``) is at or above the declared cut. The
composites that reach the cut in one of a model's commodities make the hole's intersections for
that model, merged and measured as the back-test measures its own (``drillholes.intersections``).
A hole reaches the cut for a model where one of its intersections within the depth the map's
evidence reads (the catalogue's ``area_depth_m``) is at least the declared
``minimum_intersection_m`` long (zero: a single composite), and does not where its composites
of those commodities are judged and no such intersection is found. The label says only that
core pXRF read the metal above a background fence over that length of core: it is not an
assayed intercept and implies no grade or tonnage, which the JORC Code governs, so the outputs
never call such a hole mineralised.

Holes that read the same cells of the map are one place (:func:`drilled_places`): scored once,
over the cells of all of them, and reaching the cut where any of them does, so that a pair of
holes drilled into the same ground does not count its evidence twice.

A map fits nothing on the holes (its evidence and weights are the area ranking's, read before
any hole), so each place is scored by the mean of the map over its traces. The test is the area
under the ROC curve
over the places (how often a place reaching the cut scores above one that does not, ties
counting half), with a 95 % interval from resampling whole places
(``validation.grouped_auc_interval``), against two references that know nothing of the map's
alignment with the holes: the places' labels permuted among them, and the map shifted on a torus
the size of its grid (Upton and Fingleton 1985), which keeps its patches' size and clustering and
moves them off the holes.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.interpretation.deposit_maps import MapGrid, Scores

__all__ = [
    "MINIMUM_HOLES",
    "NAMED",
    "PLACE_OVERLAP",
    "REACHES",
    "SCORES",
    "SIGNIFICANCE",
    "drilled_intervals",
    "drilled_places",
    "evaluation_domains",
    "hole_labels",
    "reaching",
    "open_text",
    "rule_text",
    "validate",
]

#: Judgement: a model's map is tested only where at least three places reach the cut and at
#: least three do not, as the model check asks of its holes. With one or two of an outcome the
#: AUC is the rank of that place, or of those two, among the others, so one hole decides it:
#: Nergui Undur's first test rested on one hole that did not reach the cut (documents
#: audit of 5 December 2026).
MINIMUM_HOLES = 3
#: Judgement: two holes are one place where at least half of each one's score comes from cells
#: the other's score reads with the same weight (the overlap of the shares of their scored
#: composites in each cell, one less their total-variation distance). Their scores are then
#: mostly the same cells counted twice, as for Nergui Undur's DTDH2605 and DTDH2607, collared
#: about 105 m apart and drilled towards each other. Holes in neighbouring cells still share part
#: of their windows' evidence; that weaker dependence is not removed.
PLACE_OVERLAP = 0.5
#: Judgement: the test decides where both references (labels permuted, map shifted) put the AUC
#: among their outer 5 % on the same side, the one-sided level the back-test calls an order
#: distinguishable from chance (``backtest.SIGNIFICANCE``); otherwise it cannot tell the map's
#: ranking of the places from chance.
SIGNIFICANCE = 0.05
#: How many places of the smaller outcome a reason names; more are counted only.
NAMED = 5
#: The scores a model's map is tested by: its support ratio against the other models together,
#: the map's own question, and against barren ground.
SCORES = ("against_others", "against_barren")
#: The column that says whether a composite reaches the cut of any element.
REACHES = "reaches_cut"


def drilled_intervals(
    collars: pd.DataFrame,
    composites: pd.DataFrame,
    cuts: Mapping[str, float],
    *,
    depth_from_m: float,
    depth_to_m: float,
) -> pd.DataFrame:
    """One row per hole and composite whose middle, on the hole's straight trace, lies between
    ``depth_from_m`` and ``depth_to_m`` below its collar, with its plan position there and, per
    element of ``cuts`` (ppm), whether it reaches its cut.

    ``composites`` are the holes' composites in ppm as the drill calculation composites its
    analyses (``hole_analyses.censored_composites``: ``hole_id``, ``element``, ``from_m``,
    ``to_m``, ``value``, ``censored_bound`` and, for readings converted from another
    instrument's scale, ``conversion_below`` and ``conversion_above``). A composite is judged by
    the range its readings leave open (``hole_analyses.composite_range``), as the drill
    back-test judges its own: it reaches the cut where the range's lower end does, does not
    where its upper end lies below the cut, and is missing where the range straddles the cut or
    has no upper end. ``reaches_cut`` is any element reaching its cut, and missing where none
    does and an element of ``cuts`` is not judged there (:func:`_flags`)."""

    from mining_pipeline.core.drilling.hole_analyses import composite_range
    from mining_pipeline.core.drilling.trajectories import trace_points

    columns = [
        "hole_id", "depth_m", "from_m", "to_m", "easting", "northing", "vertical_m", *cuts,
        REACHES,
    ]  # fmt: skip
    composites = composites[composites["element"].isin(list(cuts))]
    if composites.empty or collars.empty:
        return pd.DataFrame(columns=columns)
    placed = {str(row["hole_id"]): row for row in collars.to_dict("records")}
    cut = composites["element"].map(cuts).to_numpy(float)
    lower, upper = composite_range(composites)
    reached = pd.array([pd.NA] * len(composites), dtype="boolean")
    reached[lower >= cut] = True
    reached[upper < cut] = False
    judged = (
        composites.assign(hole_id=composites["hole_id"].astype(str), reached=reached)
        .groupby(["hole_id", "from_m", "to_m", "element"])["reached"]
        .max()
        .unstack("element")
    )
    frames = []
    for hole, rows in judged.groupby(level="hole_id"):
        collar = placed.get(str(hole))
        if collar is None:
            continue
        starts = rows.index.get_level_values("from_m").to_numpy(float)
        ends = rows.index.get_level_values("to_m").to_numpy(float)
        depths = (starts + ends) / 2
        top = (float(collar["easting"]), float(collar["northing"]), float(collar["elevation_m"]))
        points = trace_points(top, float(collar["azimuth_deg"]), float(collar["dip_deg"]), depths)
        frames.append(
            pd.DataFrame(
                {
                    "hole_id": hole,
                    "depth_m": depths,
                    "from_m": starts,
                    "to_m": ends,
                    "easting": points[:, 0],
                    "northing": points[:, 1],
                    "vertical_m": top[2] - points[:, 2],
                    **{element: rows[element].to_numpy() for element in rows.columns},
                }
            )
        )
    if not frames:
        return pd.DataFrame(columns=columns)
    found = pd.concat(frames, ignore_index=True)
    found = found[(found["vertical_m"] >= depth_from_m) & (found["vertical_m"] <= depth_to_m)]
    for element in cuts:
        found[element] = found.get(element, pd.Series(pd.NA, index=found.index)).astype("boolean")
    found[REACHES] = _flags(found, list(cuts))
    return found[columns].reset_index(drop=True)


def _required(intervals: pd.DataFrame, elements: Sequence[str]) -> pd.DataFrame:
    """Each interval's judgement of every element in ``elements`` (true, false or missing), an
    element no column holds judged nowhere."""

    return pd.DataFrame(
        {
            element: intervals[element]
            if element in intervals.columns
            else pd.Series(pd.NA, index=intervals.index)
            for element in elements
        },
        index=intervals.index,
    ).astype("boolean")


def _flags(intervals: pd.DataFrame, elements: Sequence[str]):
    """Per interval, whether one of ``elements`` reaches its cut, and missing where none does
    and one of them is not judged there.

    ``elements`` are the ones the outcome requires, fixed before any hole is read (a model's
    commodities with a declared cut). Whether an element was judged in another hole, or
    anywhere, does not decide whether its absence here is a negative: a Cu-negative interval
    whose Zn was not judged stays open for a Cu-or-Zn outcome whatever other holes hold."""

    flags = _required(intervals, elements)
    hit = flags.fillna(False).any(axis=1).to_numpy(bool)
    known = flags.notna().all(axis=1).to_numpy(bool)
    found = pd.array(hit, dtype="boolean")
    found[~hit & ~known] = pd.NA
    return found


def evaluation_domains(
    collars: pd.DataFrame, *, depth_from_m: float, depth_to_m: float, composite_m: float
) -> dict[str, tuple[float, float]]:
    """Each hole's along-hole stretch the test reads, from its collar and drilled length alone,
    so it is fixed before any composite is judged: from the top of the first composite whose
    middle lies between ``depth_from_m`` and ``depth_to_m`` below the collar on the hole's
    straight trace (the composites :func:`drilled_intervals` keeps, ``composite_m`` long from
    the collar down) to the bottom of the last, cut at the hole's drilled length. A hole with no
    such composite has no stretch."""

    from mining_pipeline.core.drilling.trajectories import trace_points

    if not composite_m > 0:
        raise ValueError("the composite length must be positive")
    found: dict[str, tuple[float, float]] = {}
    for collar in collars.to_dict("records"):
        length = float(collar["length_m"])
        if not length > 0:
            continue
        tops = np.arange(0.0, length, composite_m)
        middles = tops + composite_m / 2
        top = (float(collar["easting"]), float(collar["northing"]), float(collar["elevation_m"]))
        points = trace_points(top, float(collar["azimuth_deg"]), float(collar["dip_deg"]), middles)
        vertical = top[2] - points[:, 2]
        inside = np.flatnonzero((vertical >= depth_from_m) & (vertical <= depth_to_m))
        if len(inside):
            found[str(collar["hole_id"])] = (
                float(tops[inside[0]]),
                min(float(tops[inside[-1]] + composite_m), length),
            )
    return found


def reaching(
    intervals: pd.DataFrame, elements: Sequence[str], minimum_intersection_m: float = 0.0
) -> pd.arrays.BooleanArray:
    """Per interval, whether it lies in an intersection at least ``minimum_intersection_m``
    long of intervals at which one of ``elements`` reaches its cut (``drillholes.intersections``);
    missing where none of them reaches its cut there and one is not judged there
    (:func:`_flags`). With a minimum of zero an interval reaches where one of its composites
    does."""

    from mining_pipeline.core.drilling.drillholes import intersections

    read = list(elements)
    found = pd.array([pd.NA] * len(intervals), dtype="boolean")
    if not read or not len(intervals):
        return found
    flags = _flags(intervals, read)
    hit = flags.fillna(False).to_numpy(bool)
    found[~np.asarray(flags.isna(), dtype=bool)] = False
    holes = intervals["hole_id"].astype(str).to_numpy()
    starts, ends = intervals["from_m"].to_numpy(float), intervals["to_m"].to_numpy(float)
    middle = (starts + ends) / 2
    for hole in np.unique(holes[hit]):
        rows = np.flatnonzero((holes == hole) & hit)
        runs = intersections(np.column_stack([starts[rows], ends[rows]]), minimum_intersection_m)
        for start, stop in runs:
            inside = rows[(middle[rows] >= start) & (middle[rows] <= stop)]
            found[inside] = True
    return found


def hole_labels(
    intervals: pd.DataFrame,
    commodities: Mapping[str, Sequence[str]],
    *,
    minimum_intersection_m: float = 0.0,
    domains: Mapping[str, tuple[float, float]] | None = None,
) -> dict[str, dict[str, bool | None]]:
    """Per model, each hole reaching the cut (true), not reaching it (false) or left open
    (``None``) in the model's commodities that have a cut (:func:`reaching`); a hole none of
    whose composites of them can be judged is open, and a model with no such commodity is left
    out. Every commodity listed is required (:func:`_flags`), so a hole's label never depends
    on which metals the other holes were judged in.

    A hole reaches the cut where its composites at the cut run along at least
    ``minimum_intersection_m`` without a break. It does not reach it only where no stretch that
    could still hold such a run is left: its composites at the cut, those left open (a metal
    not judged there, or a range straddling the cut), the gaps between its composites and,
    given its ``domains`` entry (the along-hole stretch the test reads,
    :func:`evaluation_domains`), the ground of that stretch above its first composite and below
    its last, taken together never run that long, and without a minimum where none is open at
    all. Otherwise its outcome depends on what was not judged, and it is open: a judged barren
    stretch cannot speak for an unjudged one beside it."""

    from mining_pipeline.core.drilling.drillholes import OVERLAP_TOLERANCE_M, merged_spans

    found: dict[str, dict[str, bool | None]] = {}
    holes = intervals["hole_id"].astype(str).to_numpy()
    starts, ends = intervals["from_m"].to_numpy(float), intervals["to_m"].to_numpy(float)
    for model, elements in commodities.items():
        read = list(elements)
        if not read:
            continue
        reached = reaching(intervals, read, minimum_intersection_m).fillna(False).to_numpy(bool)
        barren = np.asarray(_flags(intervals, read).fillna(True), dtype=bool) == False  # noqa: E712
        judged = _required(intervals, read).notna().any(axis=1).to_numpy(bool)
        labels: dict[str, bool | None] = {}
        for hole in dict.fromkeys(holes):
            own = holes == hole
            if reached[own].any():
                labels[hole] = True
                continue
            if not judged[own].any():
                labels[hole] = None
                continue
            spans = merged_spans(np.column_stack([starts[own], ends[own]]))
            gaps = [(stop, start) for (_, stop), (start, _) in zip(spans, spans[1:], strict=False)]
            if domains is not None and hole in domains:
                top, bottom = domains[hole]
                gaps += [(top, spans[0][0]), (spans[-1][1], bottom)]
                gaps = [(a, b) for a, b in gaps if b - a > OVERLAP_TOLERANCE_M]
            unjudged = own & ~barren
            possible = merged_spans(
                [*np.column_stack([starts[unjudged], ends[unjudged]]).tolist(), *gaps]
            )
            longest = max((stop - start for start, stop in possible), default=0.0)
            if minimum_intersection_m > 0:
                labels[hole] = (
                    None if longest >= minimum_intersection_m - OVERLAP_TOLERANCE_M else False
                )
            else:
                labels[hole] = None if possible else False
        found[model] = labels
    return found


def drilled_places(
    intervals: pd.DataFrame, grid: MapGrid, *, overlap: float = PLACE_OVERLAP
) -> list[tuple[str, ...]]:
    """The holes on the grid grouped into places: two holes are one place where the shares of
    their scored composites in each cell overlap by at least ``overlap`` (:data:`PLACE_OVERLAP`),
    and a place holds every hole linked to another of it so. Holes are in natural order, and the
    places by their first hole."""

    from mining_pipeline.core.datasets.values import natural_key

    positions = grid.positions()
    rows, columns = grid.cell_of(intervals["easting"], intervals["northing"])
    place = np.where(rows >= 0, positions[np.maximum(rows, 0), np.maximum(columns, 0)], -1)
    holes = intervals["hole_id"].astype(str).to_numpy()
    shares: dict[str, dict[int, float]] = {}
    for hole in sorted(set(holes[place >= 0]), key=natural_key):
        cells, counts = np.unique(place[(holes == hole) & (place >= 0)], return_counts=True)
        shares[hole] = dict(zip(cells.tolist(), (counts / counts.sum()).tolist(), strict=True))
    names = list(shares)
    parent = list(range(len(names)))

    def root(k: int) -> int:
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    for a in range(len(names)):
        for b in range(a + 1, len(names)):
            first, second = shares[names[a]], shares[names[b]]
            common = sum(
                min(share, second[cell]) for cell, share in first.items() if cell in second
            )
            # A share summed over cells is exact only to rounding.
            if common >= overlap - 1e-9:
                parent[root(b)] = root(a)
    groups: dict[int, list[str]] = {}
    for k, name in enumerate(names):
        groups.setdefault(root(k), []).append(name)
    return [tuple(members) for members in groups.values()]


def rule_text(minimum_intersection_m: float, composite_m: float | None = None) -> str:
    """What reaching the cut means: one composite, or an intersection of at least the minimum,
    in composites ``composite_m`` long where that is known."""

    composites = f"{composite_m:g} m composites" if composite_m else "composites"
    if minimum_intersection_m <= 0:
        return (
            f"one of its {composites} of core pXRF reaches the declared cut of one of the model's "
            "commodities"
        )
    return (
        "core pXRF reaches the declared cut of one of the model's commodities along at least "
        f"{minimum_intersection_m:g} m of {composites} without a break"
    )


def open_text(minimum_intersection_m: float) -> str:
    """When a hole does not reach the cut, and when it is left open (:func:`hole_labels`)."""

    stretch = (
        f"together run {minimum_intersection_m:g} m"
        if minimum_intersection_m > 0
        else "hold any metre"
    )
    return (
        "A hole does not reach it only where its composites at the cut, those left open (a "
        "commodity not read there, or a reading straddling the cut) and the gaps between its "
        f"composites never {stretch}; otherwise its result depends on what was not judged, and it "
        "is left open and out of the test, as is a place with an open hole that no hole of it "
        "reaches."
    )


def _auc_test(scores: np.ndarray, labels: np.ndarray, nulls: Mapping[str, np.ndarray], places):
    from mining_pipeline.core.drilling.validation import grouped_auc_interval, roc_auc

    auc = roc_auc(scores, labels)
    record: dict[str, Any] = {"auc": auc}
    if auc is None:
        return record
    record["interval"] = grouped_auc_interval(scores, labels, np.zeros(len(scores)), places)[
        "interval"
    ]
    sides = []
    for name, values in nulls.items():
        values = values[np.isfinite(values)]
        record[f"{name}_median"] = float(np.median(values)) if values.size else None
        record[f"{name}_p95"] = float(np.percentile(values, 95)) if values.size else None
        above = float((1 + np.sum(values >= auc)) / (1 + values.size)) if values.size else None
        below = float((1 + np.sum(values <= auc)) / (1 + values.size)) if values.size else None
        record[f"{name}_p_value"] = above
        record[f"{name}_p_value_below"] = below
        sides.append(
            "above" if above is not None and above <= SIGNIFICANCE
            else "below" if below is not None and below <= SIGNIFICANCE
            else None
        )  # fmt: skip
    record["verdict"] = (
        f"{sides[0]} chance" if sides and sides[0] is not None and len(set(sides)) == 1
        else "undecided"
    )  # fmt: skip
    return record


def _counted(count: int, names: Sequence[str], unit: str | None, verb: tuple[str, str]) -> str:
    """'16 places reach the cut' or, with no ``unit``, '1 does not (ZHDH2605)': a count with
    its verb (plural, singular), the places named where there are few."""

    noun = "" if unit is None else f" {unit if count != 1 else unit.removesuffix('s')}"
    text = f"{count}{noun} {verb[0] if count != 1 else verb[1]}"
    if 0 < count <= NAMED:
        text += f" ({', '.join(names)})"
    return text


def validate(
    scores: Scores,
    grid: MapGrid,
    intervals: pd.DataFrame,
    commodities: Mapping[str, Sequence[str]],
    *,
    cuts: Sequence[str],
    minimum_intersection_m: float = 0.0,
    composite_m: float | None = None,
    domains: Mapping[str, tuple[float, float]] | None = None,
    draws: int = 999,
    seed: int = 0,
) -> dict[str, Any]:
    """Each model's map tested on the held-out places (see the module's docstring).

    ``commodities`` gives each deposit model's commodities and ``cuts`` the elements with a
    declared cut; a model none of whose commodities has one is not tested, and says so.
    ``composite_m`` is the length of the composites the intervals are, for the rule's words, and
    ``domains`` each hole's stretch the test reads (:func:`evaluation_domains`), whose ground
    no composite judges can still hold an intersection (:func:`hole_labels`).
    Returns per place its holes, intervals, those on the scored grid, its score per model and
    whether it reaches the
    cut for each, and per model and score (``SCORES``) the places of each outcome, the AUC with
    its interval, and each reference's median, 95th percentile and the p-values of the AUC
    against it above and below, with the verdict, or the reason it is not tested."""

    from mining_pipeline.core.drilling.validation import roc_auc

    positions = grid.positions()
    rows, columns = grid.cell_of(intervals["easting"], intervals["northing"])
    on = rows >= 0
    place = np.where(on, positions[np.maximum(rows, 0), np.maximum(columns, 0)], -1)
    groups = drilled_places(intervals, grid)
    names = [" + ".join(members) for members in groups]
    unit = "places" if any(len(members) > 1 for members in groups) else "holes"
    rng = np.random.default_rng(seed)
    height, width = grid.shape
    shifts = []
    while len(shifts) < draws:
        shift = (int(rng.integers(0, height)), int(rng.integers(0, width)))
        if shift != (0, 0):
            shifts.append(shift)
    total = scores.log_likelihood()
    maps = {
        name: np.nan_to_num(values, nan=0.0, posinf=0.0, neginf=0.0)
        for name, values in (
            ("against_others", scores.against_others(total)),
            ("against_barren", scores.against_barren(total)),
        )
    }
    observed = {name: np.full((len(groups), len(scores.models)), np.nan) for name in SCORES}
    shifted = {name: np.zeros((draws, len(groups), len(scores.models))) for name in SCORES}
    hole_ids = intervals["hole_id"].astype(str).to_numpy()
    folds: list[dict[str, Any]] = []
    for k, members in enumerate(groups):
        mine = np.isin(hole_ids, members)
        own = mine & (place >= 0)
        cells = place[own]
        for name in SCORES:
            values = maps[name]
            observed[name][k] = values[:, cells].mean(axis=1)
            for draw, (down, across) in enumerate(shifts):
                moved = positions[(rows[own] + down) % height, (columns[own] + across) % width]
                # Ground off the licence holds no evidence: its score is a support ratio of one.
                taken = np.where(moved >= 0, values[:, np.maximum(moved, 0)], 0.0)
                shifted[name][draw, k] = taken.mean(axis=1)
        folds.append(
            {
                "place": names[k],
                "holes": list(members),
                "intervals": int(mine.sum()),
                "intervals_scored": int(own.sum()),
            }
        )
    cut = {
        model: [element for element in elements if element in cuts]
        for model, elements in commodities.items()
    }
    labels = hole_labels(
        intervals,
        {model: elements for model, elements in cut.items() if elements},
        minimum_intersection_m=minimum_intersection_m,
        domains=domains,
    )
    reached: dict[str, list[bool | None]] = {}
    for model, held in labels.items():
        reached[model] = []
        for members in groups:
            known = [held[hole] for hole in members if hole in held]
            # A place reaches the cut where one of its holes does; it does not only where every
            # hole judged is known not to, so one left open leaves the place open.
            reached[model].append(
                True if any(known) else (None if not known or None in known else False)
            )
    over = "" if minimum_intersection_m <= 0 else f" over at least {minimum_intersection_m:g} m"
    results = []
    for model, elements in commodities.items():
        if model not in scores.models:
            continue
        index = scores.models.index(model)
        if not cut[model]:
            why = (
                f"none of its commodities ({', '.join(elements) or 'none named'}) has a declared "
                f"cut; cuts are declared for {', '.join(cuts) or 'no element'}"
            )
            results += [
                {"model": model, "score": name, "places": 0, "holes": 0, "reaching": 0,
                 "not_reaching": 0, "reaching_places": [], "not_reaching_places": [],
                 "open_places": [], "elements": [], "auc": None, "reason": why}
                for name in SCORES
            ]  # fmt: skip
            continue
        outcome = reached[model]
        tested = [k for k, value in enumerate(outcome) if value is not None]
        label = np.array([bool(outcome[k]) for k in tested], dtype=bool)
        yes = [names[k] for k in tested if outcome[k]]
        no = [names[k] for k in tested if not outcome[k]]
        held = labels.get(model, {})
        open_places = [
            names[k]
            for k, members in enumerate(groups)
            if outcome[k] is None and any(held.get(hole, False) is None for hole in members)
        ]
        base = {
            "places": len(tested),
            "holes": sum(len(groups[k]) for k in tested),
            "reaching": len(yes),
            "not_reaching": len(no),
            "reaching_places": yes,
            "not_reaching_places": no,
            "open_places": open_places,
            "elements": cut[model],
        }
        enough = len(yes) >= MINIMUM_HOLES and len(no) >= MINIMUM_HOLES
        for name in SCORES:
            row: dict[str, Any] = {"model": model, "score": name, **base}
            if not enough:
                row["auc"] = None
                row["reason"] = (
                    f"{_counted(len(yes), yes, unit, (f'reach the cut{over}', f'reaches the cut{over}'))} and "
                    f"{_counted(len(no), no, None, ('do not', 'does not'))}; the test needs at "
                    f"least {MINIMUM_HOLES} of each"
                )
                results.append(row)
                continue
            values = observed[name][tested, index]
            permuted = np.array(
                [roc_auc(values, rng.permutation(label)) for _ in range(draws)], dtype=float
            )
            moved = np.array(
                [roc_auc(shifted[name][draw, tested, index], label) for draw in range(draws)],
                dtype=float,
            )
            ids = np.array([names[k] for k in tested])
            row.update(_auc_test(values, label, {"permutation": permuted, "shift": moved}, ids))
            results.append(row)
    place_rows = []
    for k, fold in enumerate(folds):
        place_rows.append(
            {
                **fold,
                **{
                    f"{name}:{model}": float(observed[name][k, index])
                    for name in SCORES
                    for index, model in enumerate(scores.models)
                },
                **{f"reaches:{model}": outcome[k] for model, outcome in reached.items()},
            }
        )
    return {
        "places": place_rows,
        "results": results,
        "unit": unit,
        "rule": rule_text(minimum_intersection_m, composite_m),
        "open_rule": open_text(minimum_intersection_m),
        "minimum_intersection_m": float(minimum_intersection_m),
        "composite_m": composite_m,
        "intervals": int(len(intervals)),
        "intervals_off_grid": int((place < 0).sum()),
        "draws": int(draws),
        "seed": int(seed),
        "minimum_holes": MINIMUM_HOLES,
        "place_overlap": PLACE_OVERLAP,
        "significance": SIGNIFICANCE,
    }
