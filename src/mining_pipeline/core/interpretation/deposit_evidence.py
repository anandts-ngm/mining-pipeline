"""What each target shows of every kind of evidence, as the catalogue's levels, and its ranking.

A target is a declared detail area or a 3-D body: a plan footprint and the depths it spans. Its
evidence is read from inputs already put in a common form (``deposit_sources``, the form
``evidence_inputs`` defines): the cells of the magnetic and IP models with the ground each
interprets, the judged surface samples, the system rasters of a mineral-systems run and the
rock units of the declared maps. Every measurement is turned into a level by the cut values the
catalogue or the licence declares (``deposit_models.CompiledHypotheses.cuts``); nothing here
holds a number of its own.

A kind of evidence the target does not show is left out with the reason, never scored as absent:
an IP line that does not cross an area says nothing about its chargeability. Where a measurement
narrows the level only partly, the observation names every level it allows, and the scorer sums
their likelihoods.

Each kind of evidence is read by one reader, into the observation of the evidence contract
(:mod:`~mining_pipeline.core.interpretation.evidence_contract`) that every operation scoring an
observation reads through: the deposit hypotheses (areas and bodies) and the deposit maps (each
cell a window), the deposit check, the update after drilling, the stability of the ranking and
the value of information. The readers of the surface evidence and of a body's shape are here,
those of the magnetic and IP models in ``geophysical_levels``, and :func:`assemble` reads every
kind for one target.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

import numpy as np

from mining_pipeline.core.interpretation import deposit_hypotheses as hypotheses
from mining_pipeline.core.interpretation.deposit_models import LEVELS, SINGLE, CompiledHypotheses
from mining_pipeline.core.interpretation.detection_capability import (
    MISSING_RESPONSE_LEVELS,
    censored,
)
from mining_pipeline.core.interpretation.evidence_contract import (
    SATELLITE_SET_ASIDE,
    Observation,
    Support,
    unobserved,
)
from mining_pipeline.core.interpretation.evidence_inputs import (
    BODY,
    NOT_OBSERVED,
    Cells,
    EvidenceInputs,
    Geology,
    ReadingRule,
    SystemRaster,
    Target,
    inside_footprint,
)
from mining_pipeline.core.interpretation.geophysical_levels import (
    ip_level,
    magnetic_level,
    resistivity_level,
)

__all__ = [
    "assemble",
    "barren_from_map",
    "body_levels",
    "conditioned",
    "geochemistry_levels",
    "geology_levels",
    "given_selection",
    "judged_chips",
    "mapped_shares",
    "mineral_system_levels",
    "rock_levels",
    "rock_suite_levels",
    "suite_levels",
]


# --------------------------------------------------------------------------- surface


def geochemistry_levels(
    footprint,
    samples,
    suites: Mapping[str, Sequence[str]],
    cuts: Mapping[str, float],
    *,
    unjudged: Mapping[str, str] | None = None,
) -> dict[str, Observation]:
    """Each suite's strength from the judged samples inside ``footprint`` (:func:`suite_levels`).

    ``samples`` holds one row per sample and element with ``population``, ``easting``,
    ``northing``, ``element``, ``anomalous`` (true, false, or missing where the result cannot be
    judged against its fence, ``deposit_sources.judged_samples``) and ``reliability``.
    """

    inside = inside_footprint(
        footprint, samples["easting"].to_numpy(float), samples["northing"].to_numpy(float)
    )
    here = samples[inside & samples["anomalous"].notna().to_numpy()]
    return suite_levels(here, suites, cuts, unjudged=unjudged)


def _pooled(judged, flags: Sequence[str], *, separate: bool = False) -> dict[str, dict[str, Any]]:
    """Per element of ``judged`` (one row per judged result with ``element``, ``population``,
    the boolean columns ``flags`` and an optional ``reliability``, 1 where absent): its results,
    their reliability-weighted count (``weighted``) and weighted share of each flag, pooled over
    its populations, with each population's own counts. A result of reliability zero (an
    analysis its declaration does not admit) is set aside, as any evidence without a
    reliability is. Where some of the results rest on a batch whose failed control was
    accepted (``accepted_failure``), the element and each population say how many
    (``on_accepted_failure``).

    ``separate`` reads each flag over the results known at it (a flag may be missing): each
    flag's share is over its own known results (``weighted_<flag>``, ``results_<flag>``), and
    where the rows give the background share of their population at the flag
    (``<flag>_tail``), ``<flag>_expected`` is its weighted mean over those results, the share
    background would show there. Otherwise every flag of every row is known.

    Where ``sample_id`` is given, one sample read by several populations (another export or
    mode of the same samples: its id spelled alike by ``sample_ids.normalise`` at the same
    recorded position) is one result: its rows share its one count, so repeating samples adds
    no support. Two campaigns may number alike, so an id alone does not make two rows one
    sample (as in :func:`deposit_sources.prefer_laboratory`); the position, compared to the
    millimetre so that a coordinate's float rounding does not split one sample, must agree too.
    Each population still reports the rows it judged."""

    from mining_pipeline.core.geochemistry.sample_ids import normalise

    reliability = (
        judged["reliability"].astype(float).fillna(1.0).to_numpy(float)
        if "reliability" in judged
        else np.ones(len(judged), dtype=float)
    )
    keep = reliability > 0
    frame = judged[keep]
    reliability = reliability[keep]
    if "sample_id" in frame:
        sample = frame["sample_id"].map(lambda value: normalise(str(value)))
        if "easting" in frame and "northing" in frame:
            place = (
                frame["easting"].astype(float).round(3).astype(str)
                + ","
                + frame["northing"].astype(float).round(3).astype(str)
            )
            sample = sample + "@" + place
        copies = (
            frame.assign(_sample=sample.to_numpy())
            .groupby(["element", "_sample"])["_sample"]
            .transform("size")
            .to_numpy(float)
        )
        frame = frame.assign(_sample=sample.to_numpy())
    else:
        copies = np.ones(len(frame), dtype=float)
        frame = frame.assign(_sample=np.arange(len(frame)))
    reliability = reliability / copies
    frame = frame.assign(_weight=reliability, _share=1.0 / copies)
    accepted = (
        frame["accepted_failure"].fillna(False).to_numpy(bool)
        if "accepted_failure" in frame
        else np.zeros(len(frame), dtype=bool)
    )
    frame = frame.assign(_accepted=accepted)
    for flag in flags:
        known = frame[flag].notna().to_numpy() if separate else np.ones(len(frame), dtype=bool)
        frame[f"_{flag}"] = frame[flag].fillna(False).astype(bool).to_numpy(float) * reliability
        frame[f"_{flag}_known"] = known
        frame[f"_{flag}_weight"] = np.where(known, reliability, 0.0)
        if separate and f"{flag}_tail" in frame:
            tail = frame[f"{flag}_tail"].astype(float).fillna(0.0).to_numpy(float)
            frame[f"_{flag}_tail"] = np.where(known, tail * reliability, 0.0)
    found: dict[str, dict[str, Any]] = {}
    for (element, population), rows in frame.groupby(["element", "population"], sort=True):
        item = found.setdefault(
            str(element),
            {"results": 0, "weighted": 0.0, **dict.fromkeys(flags, 0.0), "populations": {}},
        )
        weighted = float(rows["_weight"].sum())
        item["weighted"] += weighted
        own: dict[str, Any] = {"judged": len(rows)}
        for flag in flags:
            hits = float(rows[f"_{flag}"].sum())
            item[flag] += hits
            own[flag] = int(rows[flag].fillna(False).astype(bool).sum())
            if separate:
                item[f"weighted_{flag}"] = item.get(f"weighted_{flag}", 0.0) + float(
                    rows[f"_{flag}_weight"].sum()
                )
                own[f"judged_{flag}"] = int(rows[f"_{flag}_known"].sum())
                if f"_{flag}_tail" in rows:
                    item[f"_{flag}_tail"] = item.get(f"_{flag}_tail", 0.0) + float(
                        rows[f"_{flag}_tail"].sum()
                    )
        shared = float(rows["_share"].sum())
        if not math.isclose(weighted, shared):
            own["reliability"] = weighted / shared
        if not math.isclose(shared, len(rows)):
            own["shared_with_other_populations"] = len(rows) - int(round(shared))
        if rows["_accepted"].any():
            own["on_accepted_failure"] = int(rows["_accepted"].sum())
        item["populations"][str(population)] = own
    for element, rows in frame.groupby("element", sort=True):
        item = found[str(element)]
        item["results"] = int(rows["_sample"].nunique())
        if rows["_accepted"].any():
            item["on_accepted_failure"] = int(rows.loc[rows["_accepted"], "_sample"].nunique())
        if separate:
            for flag in flags:
                item[f"results_{flag}"] = int(rows.loc[rows[f"_{flag}_known"], "_sample"].nunique())
    for item in found.values():
        for flag in flags:
            base = item[f"weighted_{flag}"] if separate else item["weighted"]
            item[f"{flag}_share"] = item[flag] / base if base > 0 else 0.0
            tail = item.pop(f"_{flag}_tail", None)
            if tail is not None:
                item[f"{flag}_expected"] = tail / base if base > 0 else math.nan
    return found


def _credibility(counts: Sequence[float], k: float, what: str) -> Support:
    """The support of a suite whose observed elements rest on ``counts`` judged results each
    (reliability-weighted): it counts as n / (n + k) of one observation, n their median.

    Under a Beta prior of strength k the posterior mean of a binomial share is the credibility
    mean, the observed share weighted by n / (n + k) (Buhlmann and Gisler 2005, ch. 2), and the
    observation is tempered by that weight as a general Bayesian update tempers a likelihood
    (Bissiri, Holmes and Walker 2016). k is the number of results in which background ground
    expects one past the threshold, so a share resting on fewer cannot be told from background:
    a judgement, taken from the catalogue's own threshold rather than a new number."""

    n = float(np.median(np.asarray(counts, dtype=float)))
    weight = n / (n + k)
    return Support(
        count=n,
        unit="judged results per element",
        weight=weight,
        basis=(
            f"{n:.1f} judged {what} per observed element (median); it counts as n / (n + k) = "
            f"{weight:.2f} of one observation, k = {k:g} the results in which background "
            "expects one past its threshold"
        ),
    )


def _not_observed(
    elements: Sequence[str],
    pooled: Mapping[str, Mapping[str, Any]],
    observed: Sequence[str],
    cuts: Mapping[str, float],
    unjudged: Mapping[str, str] | None,
) -> dict[str, str]:
    """Why each element of a suite outside ``observed`` is not judged in the target."""

    found = {}
    for element in elements:
        if element in observed:
            continue
        results = int((pooled.get(element) or {}).get("results", 0))
        if results:
            found[element] = (
                f"{results} judged results inside, fewer than {cuts['minimum_samples']:g}"
            )
        else:
            found[element] = (unjudged or {}).get(element) or "no judged result inside"
    return found


def suite_levels(
    judged,
    suites: Mapping[str, Sequence[str]],
    cuts: Mapping[str, float],
    *,
    unjudged: Mapping[str, str] | None = None,
) -> dict[str, Observation]:
    """Each suite's strength from ``judged``: one row per judged result with ``element``,
    ``population``, ``anomalous`` (true or false) and, where a result counts as less than a
    laboratory result, its ``reliability`` (a pXRF element's, ``deposit_sources``), all from
    the one target.

    The surface samples inside a footprint and the core readings of one drill hole are judged
    alike. Each result was judged against its own population's fence; the judgements of an
    element are pooled over its populations, each result counted at its reliability, so a
    population's anomalous results are weighed against all the results of the element there
    rather than any one population deciding alone. An element is observed where it has
    ``minimum_samples`` judged results, anomalous where ``sample_share`` of them (weighted) are
    above their fences, and the suite's level is the share of its observed elements that are
    anomalous. The suite counts as the credibility of the results it rests on
    (:func:`_credibility`, k = 1 / ``sample_share``). ``unjudged`` gives, per element, why the
    licence's populations judge none of its results, which the observation records for an
    element with none inside.
    """

    pooled = _pooled(judged, ("anomalous",))
    k = 1.0 / cuts["sample_share"]
    found: dict[str, Observation] = {}
    for key, elements in suites.items():
        table = {element: pooled[element] for element in elements if element in pooled}
        observed = [
            element
            for element in elements
            if (table.get(element) or {}).get("results", 0) >= cuts["minimum_samples"]
        ]
        needed = min(int(cuts["minimum_elements"]), len(elements))
        measure: dict[str, Any] = {
            "elements": table,
            "elements_not_observed": _not_observed(elements, pooled, observed, cuts, unjudged),
        }
        if len(observed) < needed:
            found[key] = unobserved(
                f"elements with {cuts['minimum_samples']:g} judged results inside: "
                f"{len(observed)} of the {needed} needed",
                **measure,
            )
            continue
        anomalous = [
            element
            for element in observed
            if table[element]["anomalous_share"] >= cuts["sample_share"]
        ]
        share = len(anomalous) / len(observed)
        measure.update(anomalous_elements=anomalous, observed_elements=observed, share=share)
        if share >= cuts["strong_from"]:
            level = "strong"
        elif share >= cuts["moderate_from"]:
            level = "moderate"
        else:
            level = "weak" if anomalous else "absent"
        found[key] = Observation(
            (level,),
            f"{len(anomalous)} of {len(observed)} observed elements anomalous"
            + (f" ({', '.join(anomalous)})" if anomalous else ""),
            measure,
            support=_credibility([table[e]["weighted"] for e in observed], k, "results"),
            source=tuple(sorted({p for e in observed for p in table[e]["populations"]})),
        )
    return found


def rock_levels(
    footprint,
    rocks,
    suites: Mapping[str, Sequence[str]],
    cuts: Mapping[str, float],
    *,
    unjudged: Mapping[str, str] | None = None,
    rule: ReadingRule | None = None,
) -> dict[str, Observation]:
    """Each suite's strength in the rock chips inside ``footprint``, at their own population's
    higher percentiles (:func:`rock_suite_levels`).

    ``rocks`` holds one row per chip and element with ``population``, ``easting``,
    ``northing``, ``element``, ``reliability`` and ``moderate`` and ``strong`` (at or above the
    population's moderate and strong percentiles; missing where the result cannot be judged,
    ``deposit_sources.judged_rocks``).
    """

    rule = rule or ReadingRule()

    inside = inside_footprint(
        footprint, rocks["easting"].to_numpy(float), rocks["northing"].to_numpy(float)
    )
    here = judged_chips(rocks[inside], rule)
    return rock_suite_levels(here, suites, cuts, unjudged=unjudged, rule=rule)


def judged_chips(rocks, rule: ReadingRule | None = None):
    """The rock chips of ``rocks`` the rock reader reads: those both levels know, or, where the
    chips are read level by level (``rule.rock_identified_tails``), those either level knows."""

    rule = rule or ReadingRule()

    moderate = rocks["moderate"].notna().to_numpy()
    strong = rocks["strong"].notna().to_numpy()
    return rocks[(moderate | strong) if rule.rock_identified_tails else (moderate & strong)]


def rock_suite_levels(
    judged,
    suites: Mapping[str, Sequence[str]],
    cuts: Mapping[str, float],
    *,
    unjudged: Mapping[str, str] | None = None,
    rule: ReadingRule | None = None,
) -> dict[str, Observation]:
    """Each suite's strength from ``judged``: one row per rock chip and element with
    ``population``, ``element``, ``moderate`` and ``strong`` (true or false) and an optional
    ``reliability``, all from the one target.

    A percentile leaves a fixed share of its population above it, so an element is strong
    (moderate) only where its chips in the target, pooled over their populations and each at its
    reliability as the soils are (:func:`suite_levels`), reach the strong (moderate) percentile
    at ``rock_share_ratio`` times that share. The suite counts as the credibility of the chips it
    rests on, k = 1 / (1 - ``rock_strong_percentile`` / 100) (:func:`_credibility`).

    Where ``rule.rock_identified_tails`` holds (the audit's CHEM-02, off by default), a level may
    be unknown for a chip (``deposit_sources.judged_rocks``' ``tails``): each level's share is
    taken over the chips known at it, an element reaches a level only where at least
    ``minimum_samples`` of its chips are known there, and the share it must reach is
    ``rock_share_ratio`` times the share background shows there, each chip's population's own
    share at or above the level, ties included (``<level>_expected``), rather than the share the
    percentile nominally leaves. A population whose results all tie reaches its percentiles
    everywhere, so no target of it stands out."""

    rule = rule or ReadingRule()

    tails = rule.rock_identified_tails
    pooled = _pooled(judged, ("moderate", "strong"), separate=tails)
    ratio = cuts["rock_share_ratio"]
    need = {
        "strong": ratio * (1.0 - cuts["rock_strong_percentile"] / 100.0),
        "moderate": ratio * (1.0 - cuts["rock_moderate_percentile"] / 100.0),
    }
    k = 1.0 / (1.0 - cuts["rock_strong_percentile"] / 100.0)

    def reaches(item: Mapping[str, Any], level: str) -> bool:
        if not tails:
            return item[f"{level}_share"] >= need[level]
        expected = item.get(f"{level}_expected", math.nan)
        return (
            item.get(f"results_{level}", 0) >= cuts["minimum_samples"]
            and math.isfinite(expected)
            and item[f"{level}_share"] > 0
            and item[f"{level}_share"] >= ratio * expected
        )

    found: dict[str, Observation] = {}
    for key, elements in suites.items():
        table = {element: pooled[element] for element in elements if element in pooled}
        observed = [
            element
            for element in elements
            if (table.get(element) or {}).get("results", 0) >= cuts["minimum_samples"]
        ]
        needed = min(int(cuts["minimum_elements"]), len(elements))
        measure: dict[str, Any] = {
            "elements": table,
            "shares_needed": {
                element: {
                    level: ratio * table[element].get(f"{level}_expected", math.nan)
                    for level in ("strong", "moderate")
                }
                for element in table
            }
            if tails
            else need,
            "elements_not_observed": _not_observed(elements, pooled, observed, cuts, unjudged),
        }
        if len(observed) < needed:
            found[key] = unobserved(
                f"elements with {cuts['minimum_samples']:g} judged rock chips inside: "
                f"{len(observed)} of the {needed} needed",
                **measure,
            )
            continue

        reached = {
            level: [element for element in observed if reaches(table[element], level)]
            for level in ("strong", "moderate")
        }
        strong = reached["strong"]
        moderate = [e for e in observed if e in strong or e in reached["moderate"]]
        measure.update(
            strong_elements=strong, moderate_elements=moderate, observed_elements=observed
        )
        if len(strong) / len(observed) >= cuts["strong_from"]:
            level = "strong"
        elif len(moderate) / len(observed) >= cuts["moderate_from"]:
            level = "moderate"
        else:
            level = "weak" if moderate else "absent"
        found[key] = Observation(
            (level,),
            f"{len(strong)} of {len(observed)} observed elements strong and {len(moderate)} at "
            f"least moderate among the rock chips"
            + (f" ({', '.join(moderate)})" if moderate else ""),
            measure,
            support=_credibility([table[e]["weighted"] for e in observed], k, "rock chips"),
            source=tuple(sorted({p for e in observed for p in table[e]["populations"]})),
        )
    return found


def mineral_system_levels(
    footprint, systems: Mapping[str, SystemRaster], cuts: Mapping[str, float]
) -> dict[str, Observation]:
    """Each system's expression inside ``footprint`` against its run's own share.

    The levels are recorded and set aside (:data:`SATELLITE_SET_ASIDE`): no reliability has
    been fitted or declared for a system raster, so none enters a score."""

    from rasterio.features import geometry_mask

    found: dict[str, Observation] = {}
    masks: dict[tuple, np.ndarray] = {}
    for system, raster in systems.items():
        key = (tuple(raster.transform), raster.counts.shape)
        if key not in masks:
            masks[key] = geometry_mask(
                [footprint], out_shape=raster.counts.shape, transform=raster.transform, invert=True
            )
        observed = masks[key] & (raster.counts != NOT_OBSERVED)
        cells = int(observed.sum())
        if cells < cuts["minimum_cells"]:
            found[system] = unobserved(
                f"{cells} {raster.coverage} cells of the mineral-systems run inside; "
                f"{cuts['minimum_cells']:g} needed"
            )
            continue
        share = float(np.mean(raster.counts[observed] >= raster.minimum_groups))
        # A run whose every cell falls short of the minimum has no share to compare against; any
        # cell reaching it in the target then stands out without bound.
        ratio = (
            share / raster.run_share if raster.run_share > 0 else (math.inf if share > 0 else 0.0)
        )
        measure = {"cells": cells, "share": share, "run_share": raster.run_share, "ratio": ratio}
        if ratio >= cuts["expressed_from_ratio"]:
            level = "expressed"
        elif ratio >= cuts["weak_from_ratio"]:
            level = "weak"
        else:
            level = "not_expressed"
        found[system] = Observation(
            (level,),
            f"{100 * share:.0f} % of {cells} cells reach {raster.minimum_groups} of its groups, "
            f"{ratio:.1f} times the run's {100 * raster.run_share:.0f} %",
            measure,
            source=(raster.source,),
            reliability=SATELLITE_SET_ASIDE,
        )
    return found


def geology_levels(
    footprint,
    geology: Geology,
    proximity: Mapping[str, float],
    host: Mapping[str, float],
    *,
    by_support: bool = False,
) -> dict[str, Observation]:
    """``intrusion_proximity`` and ``host_rock`` of ``footprint`` from the governing map
    (``Geology.governing``: each detail area's maps where they cover, the licence maps
    elsewhere), the host classes from its classed rock and the intrusions from its intrusive
    units, so both kinds read the same polygons wherever the footprint lies.

    Each observation records how much of the footprint the maps draw (``mapped_share``), draw
    as classed rock (``classified_share``) and draw as cover (``cover_share``): the shares are
    of what is drawn, so a sliver of mapped rock reads as the whole footprint's host, and these
    say how much of it that is (audit HYP-06; they change no level or weight). ``by_support``
    (an alternative off by default, ``ReadingRule.geology_support_weight``) counts the host rock
    as the share of the footprint drawn as classed rock and the intrusion proximity as the share
    drawn at all, each the weight of a power prior as the geophysical support is.
    """

    found: dict[str, Observation] = {}
    rock = geology.host_units()
    # Only the polygons the footprint meets can share ground with it; taking them in their own
    # order keeps every share summed exactly as over the whole map.
    rock = rock.iloc[np.sort(rock.sindex.query(footprint, predicate="intersects"))]
    clipped = rock.geometry.intersection(footprint).area.to_numpy(float)
    total = float(clipped.sum())
    covered = footprint.intersection(geology.coverage)
    plan = float(footprint.area)
    drawn = {
        "mapped_share": covered.area / plan if plan > 0 else 0.0,
        "classified_share": total / plan if plan > 0 else 0.0,
        "cover_share": max(covered.area - total, 0.0) / plan if plan > 0 else 0.0,
    }
    if total <= 0:
        found["host_rock"] = unobserved("no mapped rock other than cover lies under it")
    else:
        shares: dict[str, float] = {}
        for name, value in zip(rock["host"], clipped, strict=True):
            shares[str(name)] = shares.get(str(name), 0.0) + float(value) / total
        allowed = tuple(
            level
            for level in LEVELS["host_rock"]
            if shares.get(level, 0.0) >= host["minimum_share"]
        ) or (max(shares, key=shares.__getitem__),)
        maps = sorted({str(name) for name in rock["map"]})
        found["host_rock"] = Observation(
            allowed,
            ", ".join(f"{name} {100 * share:.0f} %" for name, share in sorted(shares.items())),
            {"shares": shares, "maps": maps, **drawn},
            source=tuple(maps),
            support=_drawn_support(drawn["classified_share"], "classed rock")
            if by_support
            else None,
        )
    if covered.area <= 0:
        found["intrusion_proximity"] = unobserved("no declared map covers it")
        return found
    bands = _bands(covered, geology, proximity)
    allowed = tuple(
        level for level, share in bands.items() if share >= proximity["minimum_share"]
    ) or (max(bands, key=bands.__getitem__),)
    found["intrusion_proximity"] = Observation(
        allowed,
        ", ".join(f"{level} {100 * share:.0f} %" for level, share in bands.items() if share > 0),
        {"shares": bands, **drawn},
        support=_drawn_support(drawn["mapped_share"], "mapped ground") if by_support else None,
    )
    return found


def _drawn_support(share: float, what: str) -> Support:
    """A geological observation counted as the share of the footprint its maps draw as
    ``what`` (``geology_levels``' ``by_support``)."""

    return Support(
        count=share,
        unit="share of the plan",
        weight=min(1.0, share),
        covered_share=share,
        basis=(
            f"the governing map draws {100 * share:.0f} % of its plan as {what}, and it counts as "
            "that share of one observation"
        ),
    )


def mapped_shares(
    geology: Geology, proximity: Mapping[str, float], within=None
) -> dict[str, dict[str, float]]:
    """The share of the governing map's classed rock (cover left out) on each host class, and
    of all its drawn ground in each intrusion band, inside the licence outline ``within`` (all
    the ground the maps draw where it is ``None``), read by the rules a target is read by
    (:func:`geology_levels`): the chance that ground drawn from the licence with no deposit in
    it shows each level, which barren ground scores where the catalogue takes its rows from the
    map (``deposit_models.barren_from_shares``). An intrusion outside the outline still sets
    the bands of the ground beside it."""

    found: dict[str, dict[str, float]] = {}
    rock = geology.host_units()
    shapes = rock.geometry if within is None else rock.geometry.intersection(within)
    areas = shapes.area.to_numpy(float)
    total = float(areas.sum())
    if total > 0:
        shares: dict[str, float] = {}
        for name, value in zip(rock["host"], areas, strict=True):
            if value > 0:
                shares[str(name)] = shares.get(str(name), 0.0) + float(value) / total
        found["host_rock"] = shares
    covered = geology.coverage if within is None else geology.coverage.intersection(within)
    if covered is not None and covered.area > 0:
        found["intrusion_proximity"] = _bands(covered, geology, proximity)
    return found


def barren_from_map(
    compiled: CompiledHypotheses, geology: Geology, within=None
) -> CompiledHypotheses:
    """``compiled`` with barren ground's host-rock and intrusion-proximity rows taken from
    ``geology``'s governing map inside the licence outline ``within`` (all the ground the maps
    draw where it is ``None``; :func:`mapped_shares`), where the catalogue declares the rule."""

    from mining_pipeline.core.interpretation.deposit_models import barren_from_shares

    rock = geology.host_units().geometry
    covered = geology.coverage
    if within is not None:
        rock, covered = rock.intersection(within), covered.intersection(within)
    ground = "inside the licence outline" if within is not None else "over all the ground drawn"
    return barren_from_shares(
        compiled,
        mapped_shares(geology, compiled.kind_cuts("intrusion_proximity"), within),
        source=(
            f"the governing map {ground}, {float(rock.area.sum()) / 1e6:.1f} km² of classed "
            f"rock in {float(covered.area) / 1e6:.1f} km² mapped"
        ),
    )


def _bands(covered, geology: Geology, cuts: Mapping[str, float]) -> dict[str, float]:
    area = covered.area
    intrusive = geology.intrusive
    if intrusive is None or intrusive.is_empty:
        return {"inside": 0.0, "proximal": 0.0, "distal": 0.0, "remote": 1.0}
    near = geology.intrusions_within(cuts["proximal_within_m"])
    far = geology.intrusions_within(cuts["distal_within_m"])
    inside = covered.intersection(intrusive).area
    proximal = covered.intersection(near).area - inside
    distal = covered.intersection(far).area - inside - proximal
    remote = area - inside - proximal - distal
    return {
        level: max(0.0, float(value) / area)
        for level, value in zip(
            LEVELS["intrusion_proximity"], (inside, proximal, distal, remote), strict=True
        )
    }


def body_levels(target: Target, compiled: CompiledHypotheses) -> dict[str, Observation]:
    """Shape, size and depth to top of a body; an area shows none of them. The size is read on
    the body's longest principal span in three dimensions (``length_m``), which for a steep body
    is longer than its length in plan (``body_dimensions``' ``plan_length_m``)."""

    if target.kind != BODY:
        why = "an area is a declared outline, not a body"
        return {kind: unobserved(why) for kind in ("shape", "size", "depth")}
    geometry = target.geometry
    shape = hypotheses.shape_level(
        str(geometry.get("shape")),
        str(geometry.get("shape_class", "")),
        geometry.get("dip_deg"),
        compiled.kind_cuts("shape"),
    )
    size = hypotheses.level_of("size", geometry.get("length_m"), compiled.kind_cuts("size"))
    depth = hypotheses.level_of("top", geometry.get("depth_to_top_m"), compiled.kind_cuts("depth"))

    def observed(level, reason, measured):
        return (
            Observation((level,), reason, measured)
            if level is not None
            else unobserved(reason, **measured)
        )

    return {
        "shape": observed(
            shape,
            f"{geometry.get('shape')} ({geometry.get('shape_class')}), dip {geometry.get('dip_deg')}",
            {"shape": geometry.get("shape"), "dip_deg": geometry.get("dip_deg")},
        ),
        "size": observed(
            size,
            f"longest principal span in 3-D {geometry.get('length_m')} m",
            {"length_m": geometry.get("length_m")},
        ),
        "depth": observed(
            depth,
            f"top {geometry.get('depth_to_top_m')} m below ground",
            {"depth_to_top_m": geometry.get("depth_to_top_m")},
        ),
    }


# --------------------------------------------------------------------------- assembly


def assemble(
    target: Target,
    inputs: EvidenceInputs,
    compiled: CompiledHypotheses,
    *,
    surface: tuple[Any, Any] | None = None,
) -> dict[str, Observation]:
    """Every kind of evidence the compiled hypotheses score, as ``target`` shows it.

    The soils and rock chips are those inside the target's footprint (a body's widened by
    ``body_reach_m``), unless ``surface`` gives the judged soils and rock chips the caller read
    for it (the deposit maps read each population within its own reach of a cell,
    ``deposit_maps.surface_reach``; ``None`` for a frame the inputs do not hold). Either way
    they are judged by the same readers (:func:`suite_levels`, :func:`rock_suite_levels`).

    Under the reading rule's ``negative_support`` ``detection`` a magnetic or IP level that
    rests on a missing response is censored (``detection_capability.censored``)."""

    found: dict[str, Observation] = dict(body_levels(target, compiled))

    def absent(kind: str, default: str) -> Observation:
        return unobserved(inputs.missing.get(kind, default))

    body = target.kind == BODY

    def windowed(kind: str, models: Sequence[Cells], read) -> Observation:
        if not models:
            return absent(kind, f"no model was read for the {kind} evidence")
        cuts = compiled.kind_cuts(kind)
        # An area is read from the ground down to the depth its kind of evidence declares; a
        # body between its own top and base.
        window = target if body else replace(target, depth_to_m=cuts["area_depth_m"])
        return read(window, models, cuts)

    rule = inputs.rule
    found["magnetic"] = windowed(
        "magnetic",
        inputs.magnetic,
        lambda window, models, cuts: magnetic_level(window, models, cuts, inputs.cache, rule=rule),
    )
    found["ip"] = windowed(
        "ip",
        inputs.ip,
        lambda window, models, cuts: ip_level(window, models, cuts, adjacency=body, rule=rule),
    )
    if rule.negative_support == "detection":
        # No detection test of a deposit target exists yet (BACKLOG), so no target carries a
        # capability record and every level resting on a missing response is inconclusive.
        for kind in MISSING_RESPONSE_LEVELS:
            found[kind] = censored(found[kind], kind, compiled.model.levels[kind], None)
    found["resistivity"] = windowed(
        "resistivity",
        inputs.resistivity,
        lambda window, models, cuts: resistivity_level(window, models, cuts, rule=rule),
    )
    suites = {key: compiled.suites[key] for key in compiled.suites}
    cuts = compiled.kind_cuts("geochemistry")
    reach = cuts["body_reach_m"] if body else 0.0
    footprint = target.footprint.buffer(reach) if reach else target.footprint
    soils_why = inputs.unjudged.get("geochemistry")
    rocks_why = inputs.unjudged.get("rock_geochemistry")
    if surface is not None and surface[0] is not None:
        read = suite_levels(surface[0], suites, cuts, unjudged=soils_why)
    elif surface is None and inputs.samples is not None and len(inputs.samples):
        read = geochemistry_levels(footprint, inputs.samples, suites, cuts, unjudged=soils_why)
    else:
        read = None
    if read is not None:
        for key, item in read.items():
            found[f"geochemistry:{key}"] = item
    else:
        for key in suites:
            found[f"geochemistry:{key}"] = absent("geochemistry", "no geochemistry run was read")
    if surface is not None and surface[1] is not None:
        read = rock_suite_levels(surface[1], suites, cuts, unjudged=rocks_why, rule=rule)
    elif surface is None and inputs.rocks is not None and len(inputs.rocks):
        read = rock_levels(footprint, inputs.rocks, suites, cuts, unjudged=rocks_why, rule=rule)
    else:
        read = None
    if read is not None:
        for key, item in read.items():
            found[f"rock_geochemistry:{key}"] = item
    else:
        for key in suites:
            found[f"rock_geochemistry:{key}"] = absent(
                "rock_geochemistry", "no rock-chip population was declared"
            )
    systems = {key: inputs.systems[key] for key in compiled.systems if key in inputs.systems}
    cuts = compiled.kind_cuts("mineral_system")
    reach = cuts["body_reach_m"] if body else 0.0
    footprint = target.footprint.buffer(reach) if reach else target.footprint
    expressed = mineral_system_levels(footprint, systems, cuts) if systems else {}
    for key in compiled.systems:
        found[f"mineral_system:{key}"] = expressed.get(key) or absent(
            "mineral_system", f"the mineral-systems run read maps no {key} system"
        )
    if inputs.geology is not None:
        found.update(
            geology_levels(
                target.footprint,
                inputs.geology,
                compiled.kind_cuts("intrusion_proximity"),
                compiled.kind_cuts("host_rock"),
                by_support=rule.geology_support_weight,
            )
        )
    else:
        for kind in ("intrusion_proximity", "host_rock"):
            found[kind] = absent("geology", "no geological map was declared")
    for kind, levels in target.selected.items():
        found[kind] = given_selection(found[kind], kind, levels)
    found = conditioned(found, compiled.model)
    expected = set(SINGLE) | set(compiled.model.likelihoods)
    return {name: found[name] for name in sorted(expected, key=_order) if name in found}


def conditioned(
    observations: Mapping[str, Observation], model: hypotheses.HypothesisModel
) -> dict[str, Observation]:
    """``observations`` with every kind the model scores given another (``model.conditionals``)
    left out where its levels are impossible given the conditioning kind's: the declared link
    fixes a level the observation does not allow, or forbids every level it does (an intrusive
    host read where less than the minimum share of the ground lies inside an intrusion, the two
    shares being taken over slightly different ground). The conditioning kind, read directly,
    is kept, and the other is left out with the reason rather than scored as impossible."""

    found = dict(observations)
    for name, link in model.conditionals.items():
        item, basis = found.get(name), found.get(link.given)
        if item is None or not item.observed or basis is None or not basis.observed:
            continue
        if hypotheses.contradicts(model, name, item.levels, basis.levels):
            found[name] = unobserved(
                f"{' or '.join(item.levels or ())} ({item.reason}) cannot go with the "
                f"{link.given} {' or '.join(basis.levels or ())}: the map's link fixes one by "
                f"the other, so the {name} is left out and the {link.given} kept",
                **item.measure,
            )
    return found


def given_selection(item: Observation, kind: str, selection: tuple[str, ...]) -> Observation:
    """A body's observation of the kind of evidence it was drawn for, scored given its
    selection.

    The likelihood rows say how often a target in general shows each level. A body cut at its
    model's threshold (a magnetic body at the 90th percentile, a chargeable body at its run's
    chargeable threshold) shows its selection whatever the deposit model: every magnetic body
    is magnetic and every chargeable body chargeable, so scoring that would credit the body with
    the property that defined it, once for each body. The observation is instead scored given
    the levels its selection implies (``posterior(..., given=...)``), so only a finer level
    counts: whether a chargeable body is conductive or resistive. A magnetic body's level is its
    selection, so it scores alike under every model.

    Where the evidence, reading the body's cells by its own rule, finds a level outside the
    selection (the cut the inventory drew the body at and the threshold the evidence reads lie a
    little apart), the kind is left out rather than scored against the selection.
    """

    if not item.observed:
        return item
    assert item.levels is not None
    drawn = " or ".join(selection)
    if not set(item.levels) <= set(selection):
        return unobserved(
            f"drawn as {drawn}, yet its cells read {' or '.join(item.levels)} ({item.reason}); "
            f"the {kind} evidence it was drawn for is left out",
            **item.measure,
        )
    if set(item.levels) == set(selection):
        reason = f"{item.reason}; drawn as {drawn}, so this says nothing more of the model"
    else:
        reason = f"{item.reason}; scored given that it was drawn as {drawn}"
    return replace(item, reason=reason, given=tuple(selection))


def _order(name: str) -> tuple[int, str]:
    kinds = (*SINGLE[:6], "geochemistry", "rock_geochemistry", "mineral_system", *SINGLE[6:])
    return kinds.index(name.split(":", 1)[0]), name
