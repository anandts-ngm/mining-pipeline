"""Indicator kriging of surface geochemistry onto the columns of a voxel grid.

Each element is read from one declared population, a pXRF campaign population or a laboratory
assay population (``assay_populations``), named per element with the basis for choosing it. A
soil sample assayed by the laboratory and also read by pXRF is one observation of an element,
not two, and the two methods share no calibration, so one population speaks for each element
and methods are never mixed within one.

An element may also declare pXRF populations that fill in where its population took no sample
(``infill``, :func:`calibrated_infill`). Each is converted to its element population's scale by
the samples both measured, and a converted reading enters the indicator as the chance it lies
above the element population's fence, allowing for the scatter of that conversion. The fence
stays the element population's own.

Each element's anomaly fence comes from its own population's values, readings below detection
entering as left-censored where their limits are known; the indicator interpolation then gives
each column the chance its soil exceeds that fence. Repeat readings and duplicates set the
measurement precision, and its misclassification variance at the fence is the floor of the
indicator nugget, so the interpolation never claims the data are more repeatable than their own
repeats. Columns the variogram says the data do not reach stay unsupported.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Self

import numpy as np
import pandas as pd
from pydantic import Field, model_validator

from mining_pipeline.core.geochemistry.geochem import FenceRule, median_ratio_conversion
from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import Contract
from mining_pipeline.core.geostatistics import Kind
from mining_pipeline.core.interpretation.volume_stack import VoxelGrid

__all__ = [
    "INFILL_PAIRS",
    "SurfaceSpec",
    "calibrated_infill",
    "surface_indicators",
    "surface_source_paths",
]

_KEY = r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$"


class SurfacePopulation(Contract):
    """One population the surface stage reads: a pXRF campaign's or a laboratory assay one."""

    pxrf_spec: str | None = None
    assay_spec: str | None = None
    input_root: str
    population: str

    @model_validator(mode="after")
    def one_method(self) -> Self:
        if (self.pxrf_spec is None) == (self.assay_spec is None):
            raise ValueError("a surface population names one of pxrf_spec and assay_spec")
        return self


class SurfaceInfill(Contract):
    """A pXRF population read where the element's own population took no sample.

    A reading within ``pair_distance_m`` of one of the element population's stations may be
    paired with it, as the surface block's ``infill_pairs`` says (:func:`calibrated_infill`),
    and the readings so paired convert this population to that one's scale (at least
    ``minimum_pairs`` pairs). A reading counts as infill only where no station of the
    element population, and no reading of an infill population listed before it, lies within
    ``gap_m``.
    """

    population: str
    pair_distance_m: float = Field(gt=0)
    gap_m: float = Field(gt=0)
    minimum_pairs: int = Field(gt=1)
    basis: str = Field(min_length=1)

    @model_validator(mode="after")
    def gap_covers_pairs(self) -> Self:
        if self.gap_m < self.pair_distance_m:
            raise ValueError("an infill's gap_m cannot be less than its pair_distance_m")
        return self


class SurfaceElement(Contract):
    population: str
    basis: str = Field(min_length=1)
    infill: list[SurfaceInfill] = Field(default_factory=list)


#: How an infill's readings are paired with the element population's stations for its
#: conversion (:func:`calibrated_infill`): every detected reading with its nearest station, the
#: method of record before 15 December 2026, or each station once, with the reading of its own sample where one lies
#: within the pair distance and otherwise with its nearest reading (audit CHEM-13).
INFILL_PAIRS = ("every_reading", "one_per_station")


class SurfaceSpec(Contract):
    """The ``surface`` block: its populations, the one population each element is read from, and
    how an infill's conversion pairs its readings (``infill_pairs``, :data:`INFILL_PAIRS`)."""

    populations: dict[str, SurfacePopulation]
    elements: dict[str, SurfaceElement]
    minimum_detections: int = Field(gt=0)
    pairs_per_bin: int = Field(gt=0)
    lag_m: float = Field(gt=0)
    max_distance_m: float = Field(gt=0)
    variogram: Kind
    support_relative_variance: float = Field(gt=0)
    infill_pairs: Literal["every_reading", "one_per_station"] = "one_per_station"
    basis: str | None = None

    @model_validator(mode="before")
    @classmethod
    def declared_per_element(cls, data: Any) -> Any:
        if isinstance(data, dict) and "pxrf_spec" in data:
            raise ValueError(
                "the surface block declares its populations under 'populations' and the one "
                "population each element is read from, with its basis, under 'elements'"
            )
        return data

    @model_validator(mode="after")
    def one_population_per_element(self) -> Self:
        import re

        if not self.elements:
            raise ValueError("the surface block declares no element")
        badly_named = sorted(key for key in self.populations if not re.match(_KEY, key))
        if badly_named:
            raise ValueError(f"surface population keys {badly_named} are not plain names")
        named = {item.population for item in self.elements.values()}
        named |= {fill.population for item in self.elements.values() for fill in item.infill}
        undeclared = sorted(named - set(self.populations))
        if undeclared:
            raise ValueError(f"surface elements name undeclared population(s) {undeclared}")
        unused = sorted(set(self.populations) - named)
        if unused:
            raise ValueError(f"surface population(s) {unused} speak for no element")
        for element, item in self.elements.items():
            fills = [fill.population for fill in item.infill]
            if item.population in fills or len(set(fills)) != len(fills):
                raise ValueError(
                    f"surface element {element}'s infill must name populations other than its "
                    "own, each once"
                )
            laboratory = [key for key in fills if self.populations[key].pxrf_spec is None]
            if laboratory:
                raise ValueError(f"surface element {element}'s infill {laboratory} is not pXRF")
        return self

    def elements_of(self, key: str) -> list[str]:
        """The elements a population is read for, as their own population or as infill."""

        return [
            element
            for element, item in self.elements.items()
            if item.population == key or key in {fill.population for fill in item.infill}
        ]


@dataclass
class _Population:
    """One population's stations of the elements it speaks for, in one shape for every method.

    ``observations`` has a row per station and element: ``value_ppm`` (none when censored),
    ``censored``, ``detection_limit_ppm`` and ``over_limit`` (the value is then a ceiling).
    ``pairs`` holds each element's repeat measurements of one sample as ``first`` and ``second``.
    ``rule`` is the background fence its own specification lays over the processing standard.
    """

    method: str
    rule: FenceRule
    observations: pd.DataFrame
    pairs: pd.DataFrame
    samples: pd.DataFrame
    tables: dict[str, pd.DataFrame]
    facts: dict[str, Any]


def surface_source_paths(spec: dict[str, Any], resolve: Callable[[Any], Path]) -> list[Path]:
    """Every file the ``surface`` block reads, its population specifications included."""

    from mining_pipeline.core.geochemistry.assay_populations import (
        assay_source_paths,
        load_assay_spec,
    )
    from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import load_spec
    from mining_pipeline.core.geochemistry.pxrf_campaign.ingest import campaign_source_paths

    plan = SurfaceSpec.model_validate(spec)
    found: list[Path] = []
    for declared in plan.populations.values():
        root = resolve(declared.input_root)
        if declared.pxrf_spec is not None:
            path = resolve(declared.pxrf_spec)
            campaign = load_spec(path, input_root=root)
            found.extend([path, *campaign_source_paths(campaign, {declared.population})])
        else:
            path = resolve(declared.assay_spec)
            assays = load_assay_spec(path, input_root=root)
            found.extend([path, *assay_source_paths(assays, [declared.population])])
    return found


def surface_indicators(
    spec: dict[str, Any], grid: VoxelGrid, *, resolve: Callable[[Any], Path]
) -> dict[str, Any]:
    """Per element: exceedance probability and support per grid column, plus every QC table.

    ``spec`` is the specification's ``surface`` block (:class:`SurfaceSpec`). Returns
    ``elements`` (every declared element, estimated or not), ``results`` (element -> probability
    and supported arrays shaped like the grid's columns, for the elements estimated),
    ``summary`` (``elements``: element -> report; ``populations``: population -> its facts),
    ``tables`` (name -> DataFrame, prefixed ``Surface_<population key>_`` for a population's
    own tables) and ``samples`` (population key -> its stations).
    """

    plan = SurfaceSpec.model_validate(spec)
    populations = {
        key: _population(declared, plan.elements_of(key), resolve)
        for key, declared in plan.populations.items()
    }
    tables = {
        f"Surface_{key}_{name}": table
        for key, population in populations.items()
        for name, table in population.tables.items()
    }
    xs, ys, _ = grid.centres()
    columns = np.column_stack([a.ravel() for a in np.meshgrid(xs, ys, indexing="ij")])
    results = {}
    reports = {}
    for element, declared in plan.elements.items():
        population = populations[declared.population]
        stations = population.observations[population.observations.element == element]
        pairs = population.pairs[population.pairs.element == element]
        infill = None
        if declared.infill:
            infill = calibrated_infill(
                stations,
                [
                    (
                        fill,
                        populations[fill.population].observations[
                            populations[fill.population].observations.element == element
                        ],
                    )
                    for fill in declared.infill
                ],
                pairing=plan.infill_pairs,
            )
            tables[f"Surface_{element}_Infill_Pairs"] = infill["pairs"]
            tables[f"Surface_{element}_Infill_Unresolved"] = infill["unresolved"]
        result, report, element_tables = _indicator(
            element,
            stations,
            pairs,
            columns,
            plan,
            rule=population.rule,
            infill=infill,
            source=declared.population,
        )
        reports[element] = {
            "population": declared.population,
            "method": population.method,
            "basis": declared.basis,
            **report,
        }
        tables.update(element_tables)
        if result is not None:
            results[element] = {
                "probability": result["probability"].reshape(grid.shape[:2]),
                "supported": result["supported"].reshape(grid.shape[:2]),
            }
    return {
        "elements": list(plan.elements),
        "results": results,
        "summary": {
            "elements": reports,
            "populations": {key: population.facts for key, population in populations.items()},
        },
        "tables": tables,
        "samples": {key: population.samples for key, population in populations.items()},
    }


def _population(declared: SurfacePopulation, elements: list[str], resolve) -> _Population:
    if declared.pxrf_spec is not None:
        return _pxrf_population(declared, elements, resolve)
    return _assay_population(declared, elements, resolve)


def _pxrf_population(declared: SurfacePopulation, elements: list[str], resolve) -> _Population:
    from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import load_spec
    from mining_pipeline.core.geochemistry.pxrf_campaign.ingest import (
        certificates,
        read_population,
    )
    from mining_pipeline.core.geochemistry.pxrf_campaign.workflow import (
        aggregate_samples,
        quality_tables,
    )

    path = resolve(declared.pxrf_spec)
    campaign = load_spec(path, input_root=resolve(declared.input_root))
    population = campaign.population(declared.population)
    unread = sorted(set(elements) - set(campaign.elements))
    if unread:
        raise ValueError(f"the pXRF campaign does not read {unread}")
    readings = read_population(campaign, population)
    samples = aggregate_samples(readings, tuple(elements))
    _, crm_table, blank_table, duplicate_table, insertion_table = quality_tables(
        readings, campaign, certificates(campaign), samples
    )
    observations = pd.concat(
        [
            pd.DataFrame(
                {
                    "sample_id": samples.sample_id,
                    "easting": samples.easting.astype(float),
                    "northing": samples.northing.astype(float),
                    "element": element,
                    "value_ppm": pd.to_numeric(samples[f"{element}_ppm"], errors="coerce"),
                    "censored": samples[f"{element}_raw"].astype(str).eq("<LOD"),
                    "detection_limit_ppm": pd.to_numeric(
                        samples[f"{element}_detection_limit_ppm"], errors="coerce"
                    ),
                    "over_limit": False,
                }
            )
            for element in elements
        ],
        ignore_index=True,
    )
    # Precision from field duplicates (resampled beside the original, so they carry the sampling
    # scatter too) and from stations read twice: the first two readings of each.
    keyed = readings.primary.readings[["reading_key", "canonical_sample_id"]]
    frames = []
    for element in elements:
        tidy = readings.primary.results[readings.primary.results.element == element]
        tidy = tidy.merge(keyed, on="reading_key")
        tidy = tidy[~tidy.censored & ~tidy.missing & tidy.concentration_ppm.notna()]
        repeats = (
            tidy.groupby("canonical_sample_id")["concentration_ppm"]
            .apply(lambda s: s.to_numpy()[:2] if len(s) >= 2 else None)
            .dropna()
        )
        duplicates = duplicate_table[duplicate_table.element == element][
            ["original_ppm", "duplicate_ppm"]
        ].dropna()
        frames.append(
            pd.DataFrame(
                {
                    "element": element,
                    "first": [p[0] for p in repeats] + duplicates.original_ppm.tolist(),
                    "second": [p[1] for p in repeats] + duplicates.duplicate_ppm.tolist(),
                }
            )
        )
    facts = {
        "kind": "pXRF",
        "campaign": str(path),
        "population": population.id,
        "name": population.name,
        "samples": len(samples),
        "instruments": sorted(set(readings.primary.readings.instrument.astype(str))),
    }
    return _Population(
        method="pXRF",
        rule=campaign.fence_rule,
        observations=observations,
        pairs=pd.concat(frames, ignore_index=True),
        samples=samples,
        tables={
            "QC_CRM": crm_table,
            "QC_Blanks": blank_table,
            "QC_Duplicates": duplicate_table,
            "QC_Insertion": insertion_table,
            "Samples": samples,
        },
        facts=facts,
    )


def _assay_population(declared: SurfacePopulation, elements: list[str], resolve) -> _Population:
    from mining_pipeline.core.geochemistry.assay_populations import (
        load_assay_spec,
        read_assay_population,
    )

    spec = load_assay_spec(resolve(declared.assay_spec), input_root=resolve(declared.input_root))
    data = read_assay_population(spec, spec.population(declared.population))
    unread = sorted(set(elements) - set(data.facts["elements"]))
    if unread:
        raise ValueError(f"assay population {declared.population!r} reports no {unread}")
    pairs = data.pairs.dropna(subset=["original_ppm", "duplicate_ppm"])
    return _Population(
        method="laboratory assay",
        rule=spec.fence_rule,
        observations=data.observations[data.observations.element.isin(elements)],
        pairs=pd.DataFrame(
            {
                "element": pairs.element,
                "first": pairs.original_ppm.astype(float),
                "second": pairs.duplicate_ppm.astype(float),
            }
        ),
        samples=data.tables["Samples"],
        tables=data.tables,
        facts=data.facts,
    )


def calibrated_infill(
    stations: pd.DataFrame, fills, *, pairing: str = "one_per_station"
) -> dict[str, Any]:
    """pXRF readings converted to an element population's scale where it took no sample.

    ``stations`` are the element population's observations of one element; ``fills`` pairs each
    :class:`SurfaceInfill` with its population's observations of that element, in the declared
    order. Only detected readings are converted: a pXRF result below detection carries no limit
    here, so it could lie on either side of the fence.

    With ``pairing`` ``every_reading`` (:data:`INFILL_PAIRS`) a reading is paired with the
    nearest station with a detected value within ``pair_distance_m``: a neighbour on the ground,
    which may or may not be the same sample, and a station near several readings is paired with
    each. With ``one_per_station`` (:func:`_one_per_station`, the processing standard's since 15
    December 2026) each physical station is paired once, with the reading of its own sample where
    one lies within the distance and otherwise with the nearest reading whose own nearest station
    it is, so every pair is a separate comparison and the minimum counts independent stations;
    what an identity or a tie leaves unresolved is withheld and listed in ``unresolved`` (side,
    sample_id, position, value_ppm, reason and population). Each pair says
    whether the two ids name the same sample (``same_sample``, by ``sample_ids.normalise``) and
    whether its station is paired with more than one reading (``shared_station``), and each
    record counts its distinct stations. The conversion factor is the median ratio of station to
    reading over the pairs, and its scatter (``log_sd``, in log10 units) the median absolute
    deviation of the log ratio scaled to a standard deviation. Returns ``stations`` (sample_id,
    easting, northing, population, value_ppm as read, converted_ppm, log_sd), ``pairs`` and per
    population a ``records`` entry.
    """

    from scipy.spatial import KDTree

    from mining_pipeline.core.geochemistry.sample_ids import normalise

    if pairing not in INFILL_PAIRS:
        raise ValueError(f"an infill pairs its readings by one of {INFILL_PAIRS}, not {pairing!r}")
    located = np.isfinite(stations.easting) & np.isfinite(stations.northing)
    own_xy = stations.loc[located, ["easting", "northing"]].to_numpy(float)
    measured = stations[
        located
        & ~stations.censored.astype(bool)
        & ~stations.over_limit.astype(bool)
        & np.isfinite(stations.value_ppm)
        & (stations.value_ppm > 0)
    ]
    if not len(measured):
        raise ValueError("infill needs measured stations of the element's own population")
    measured_tree = KDTree(measured[["easting", "northing"]].to_numpy(float))
    accepted = [own_xy]
    converted, pair_frames, records, unresolved_frames = [], [], [], []
    for fill, observations in fills:
        readings = observations[
            ~observations.censored.astype(bool)
            & np.isfinite(observations.value_ppm)
            & (observations.value_ppm > 0)
            & np.isfinite(observations.easting)
            & np.isfinite(observations.northing)
        ]
        xy = readings[["easting", "northing"]].to_numpy(float)
        distance, nearest = measured_tree.query(xy) if len(xy) else (np.zeros(0), np.zeros(0, int))
        paired = np.flatnonzero(distance <= fill.pair_distance_m)
        reading_at, station_at, apart = paired, nearest[paired], distance[paired]
        unresolved = pd.DataFrame(columns=list(UNRESOLVED_COLUMNS))
        if pairing == "one_per_station":
            reading_at, station_at, apart, unresolved = _one_per_station(
                readings, xy, measured, fill.pair_distance_m
            )
        unresolved_frames.append(unresolved.assign(population=fill.population))
        pair = pd.DataFrame(
            {
                "population": fill.population,
                "sample_id": readings.sample_id.to_numpy()[reading_at],
                "reading_ppm": readings.value_ppm.to_numpy(float)[reading_at],
                "station_id": measured.sample_id.to_numpy()[station_at],
                "station_ppm": measured.value_ppm.to_numpy(float)[station_at],
                "distance_m": apart,
            }
        )
        pair = pair.assign(
            same_sample=[
                normalise(str(a)) == normalise(str(b))
                for a, b in zip(pair.sample_id, pair.station_id, strict=True)
            ],
            shared_station=pair.station_id.duplicated(keep=False).to_numpy(),
        )
        if len(pair) < fill.minimum_pairs:
            raise ValueError(
                f"infill {fill.population}: {len(pair)} paired samples, fewer than the "
                f"{fill.minimum_pairs} its conversion needs"
            )
        conversion = median_ratio_conversion(pair.station_ppm, pair.reading_ppm)
        centre, log_sd = conversion.log10_factor, conversion.log_sd
        pair_frames.append(
            pair.assign(log10_ratio=np.log10(pair.station_ppm / pair.reading_ppm).to_numpy())
        )
        # Infill only where no station of the element population, nor an earlier infill
        # reading, lies within the gap.
        taken = np.vstack(accepted)
        gap = KDTree(taken).query(xy)[0] if len(taken) else np.full(len(xy), np.inf)
        use = gap > fill.gap_m
        chosen = readings[use]
        accepted.append(xy[use])
        converted.append(
            pd.DataFrame(
                {
                    "sample_id": chosen.sample_id.to_numpy(),
                    "easting": chosen.easting.to_numpy(float),
                    "northing": chosen.northing.to_numpy(float),
                    "population": fill.population,
                    "value_ppm": chosen.value_ppm.to_numpy(float),
                    "converted_ppm": chosen.value_ppm.to_numpy(float) * 10**centre,
                    "log_sd": log_sd,
                }
            )
        )
        records.append(
            {
                "population": fill.population,
                "pairing": pairing,
                "pairs": len(pair),
                "stations_paired": int(pair.station_id.nunique()),
                "pairs_same_sample": int(pair.same_sample.sum()),
                "readings_withheld": int(unresolved[unresolved.side == "reading"].sample_id.size),
                "stations_withheld": int(unresolved[unresolved.side == "station"].sample_id.size),
                "factor": 10**centre,
                "scatter_factor": 10**log_sd,
                "detected_readings": len(readings),
                "infill_readings": int(use.sum()),
                "basis": fill.basis,
            }
        )
    return {
        "stations": pd.concat(converted, ignore_index=True),
        "pairs": pd.concat(pair_frames, ignore_index=True),
        "unresolved": pd.concat(unresolved_frames, ignore_index=True),
        "records": records,
    }


#: Numerical judgement: two distances that differ by less than this (a thousandth of a
#: millimetre, far below any difference a recorded field coordinate expresses and far above the
#: rounding of a distance computed from them) are the same distance, so neither station nor
#: reading is the nearer and the pairing is left unresolved rather than settled by file order.
DISTANCE_TIE_M = 1e-6
#: Why a reading or station is withheld from the one-per-station pairing (``Unresolved`` table).
WITHHELD_VALUES = "one sample recorded with different values at one place"
WITHHELD_PLACES = "its id is recorded at more than one place"
WITHHELD_FAR = "its id names a sample of the other population beyond the pair distance"
WITHHELD_TIE = "equidistant from two or more candidates"
UNRESOLVED_COLUMNS = ("side", "sample_id", "easting", "northing", "value_ppm", "reason")


@dataclass(frozen=True)
class _Sample:
    """One physical sample of a population: the rows naming it at one place."""

    key: str | None
    rows: tuple[int, ...]
    xy: np.ndarray
    row: int
    values_agree: bool
    places: int = 1


def _identity(value) -> str | None:
    from mining_pipeline.core.geochemistry.sample_ids import normalise

    if value is None or pd.isna(value):
        return None
    key = normalise(str(value))
    return key or None


def _samples(frame: pd.DataFrame, xy: np.ndarray, reach: float) -> list[_Sample]:
    """The physical samples of ``frame``: rows of one id (``sample_ids.normalise``) within
    ``reach`` of one another are one sample, at the mean of their positions; a row without an id
    claims no identity and is a sample of its own. Rows of one sample are repeats of one record
    only where their values agree."""

    ids = frame.sample_id.to_numpy(dtype=object)
    values = frame.value_ppm.to_numpy(float)
    found: list[_Sample] = []
    by_key: dict[str, list[int]] = {}
    for row, value in enumerate(ids):
        key = _identity(value)
        if key is None:
            found.append(_Sample(None, (row,), xy[row], row, True))
        else:
            by_key.setdefault(key, []).append(row)
    for key in sorted(by_key):
        rows = by_key[key]
        # Single-linkage groups of the id's rows within the reach of one another.
        group = list(range(len(rows)))
        for a in range(len(rows)):
            for b in range(a + 1, len(rows)):
                if np.hypot(*(xy[rows[a]] - xy[rows[b]])) <= reach:
                    old, new = group[b], group[a]
                    group = [new if g == old else g for g in group]
        places = sorted(set(group))
        for place in places:
            members = tuple(rows[k] for k in range(len(rows)) if group[k] == place)
            row = min(members, key=lambda r: (str(ids[r]), r))
            found.append(
                _Sample(
                    key,
                    members,
                    xy[list(members)].mean(axis=0),
                    row,
                    bool(np.all(values[list(members)] == values[members[0]])),
                    len(places),
                )
            )
    return found


def _one_per_station(
    readings: pd.DataFrame,
    xy: np.ndarray,
    measured: pd.DataFrame,
    reach: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, pd.DataFrame]:
    """The pairs of ``one_per_station`` (:data:`INFILL_PAIRS`): each physical station once and
    each physical reading once, as (reading rows, station rows, distances), and the readings
    and stations left unresolved with the reason.

    Rows are first gathered into physical samples (:func:`_samples`), so a station or reading
    listed twice is one comparison. A reading and a station of the same id within ``reach`` are
    the same sample and are paired first. Every other reading is paired with its nearest
    station within ``reach`` where that station is not already paired with its own sample and
    the reading is the nearest of the readings so placed, which makes every pair a separate
    comparison and the minimum count independent stations.

    Nothing an identity cannot settle is settled another way: a sample whose rows disagree in
    value, an id recorded at more than one place (unless one place is paired with its own
    sample), an id that names a sample of the other population beyond ``reach`` (the
    coordinates of one sample disagree, and which is wrong is not known here), and a reading
    equidistant from two stations or a station equidistant from two readings (within
    :data:`DISTANCE_TIE_M`) are withheld and listed. No value and no file order breaks a tie, so
    reordering the readings or the stations pairs them alike.
    """

    from scipy.spatial import KDTree

    station_xy = measured[["easting", "northing"]].to_numpy(float)
    found_readings = _samples(readings, xy, reach)
    found_stations = _samples(measured, station_xy, reach)
    withheld: dict[tuple[str, int], str] = {}

    def distance(r: _Sample, s: _Sample) -> float:
        return float(np.hypot(*(r.xy - s.xy)))

    reading_keys: dict[str, list[int]] = {}
    station_keys: dict[str, list[int]] = {}
    for k, sample in enumerate(found_readings):
        if sample.key is not None:
            reading_keys.setdefault(sample.key, []).append(k)
    for k, sample in enumerate(found_stations):
        if sample.key is not None:
            station_keys.setdefault(sample.key, []).append(k)
    for side, samples in (("reading", found_readings), ("station", found_stations)):
        for k, sample in enumerate(samples):
            if not sample.values_agree:
                withheld[(side, k)] = WITHHELD_VALUES

    pairs: list[tuple[int, int, float]] = []
    taken_readings: set[int] = set()
    taken_stations: set[int] = set()
    for key in sorted(set(reading_keys) & set(station_keys)):
        near = [
            (r, s, distance(found_readings[r], found_stations[s]))
            for r in reading_keys[key]
            for s in station_keys[key]
        ]
        within = [item for item in near if item[2] <= reach]
        if len(within) == 1:
            r, s, apart = within[0]
            if ("reading", r) not in withheld and ("station", s) not in withheld:
                pairs.append((r, s, apart))
                taken_readings.add(r)
                taken_stations.add(s)
                continue
        for r, s, _ in within if len(within) > 1 else ():
            withheld.setdefault(("reading", r), WITHHELD_PLACES)
            withheld.setdefault(("station", s), WITHHELD_PLACES)
        if not within:
            for r in reading_keys[key]:
                withheld.setdefault(("reading", r), WITHHELD_FAR)
            for s in station_keys[key]:
                withheld.setdefault(("station", s), WITHHELD_FAR)
    for side, samples, taken in (
        ("reading", found_readings, taken_readings),
        ("station", found_stations, taken_stations),
    ):
        for k, sample in enumerate(samples):
            if sample.places > 1 and k not in taken:
                withheld.setdefault((side, k), WITHHELD_PLACES)

    open_stations = [k for k in range(len(found_stations)) if ("station", k) not in withheld]
    candidates: dict[int, list[tuple[int, float]]] = {}
    if open_stations:
        tree = KDTree(np.array([found_stations[k].xy for k in open_stations]))
        for r, sample in enumerate(found_readings):
            if r in taken_readings or ("reading", r) in withheld:
                continue
            reached = tree.query_ball_point(sample.xy, reach + DISTANCE_TIE_M)
            if not reached:
                continue
            apart = {
                open_stations[i]: distance(sample, found_stations[open_stations[i]])
                for i in reached
            }
            nearest = min(apart.values())
            if nearest > reach:
                continue
            tied = [s for s, d in apart.items() if d - nearest <= DISTANCE_TIE_M]
            if len(tied) > 1:
                withheld[("reading", r)] = WITHHELD_TIE
                continue
            if tied[0] not in taken_stations:
                candidates.setdefault(tied[0], []).append((r, nearest))
    for s, near in candidates.items():
        nearest = min(d for _, d in near)
        tied = [(r, d) for r, d in near if d - nearest <= DISTANCE_TIE_M]
        if len(tied) > 1:
            withheld[("station", s)] = WITHHELD_TIE
            continue
        pairs.append((tied[0][0], s, tied[0][1]))
    pairs.sort(key=lambda item: (found_readings[item[0]].row, found_stations[item[1]].row))
    rows = []
    for (side, k), reason in sorted(withheld.items()):
        frame = readings if side == "reading" else measured
        sample = (found_readings if side == "reading" else found_stations)[k]
        for row in sample.rows:
            rows.append(
                {
                    "side": side,
                    "sample_id": frame.sample_id.to_numpy(dtype=object)[row],
                    "easting": float(frame.easting.to_numpy(float)[row]),
                    "northing": float(frame.northing.to_numpy(float)[row]),
                    "value_ppm": float(frame.value_ppm.to_numpy(float)[row]),
                    "reason": reason,
                }
            )
    return (
        np.array([found_readings[r].row for r, _, _ in pairs], dtype=int),
        np.array([found_stations[s].row for _, s, _ in pairs], dtype=int),
        np.array([apart for _, _, apart in pairs], dtype=float),
        pd.DataFrame(rows, columns=list(UNRESOLVED_COLUMNS)),
    )


def _loo_scores(cv: pd.DataFrame, converted: np.ndarray) -> dict[str, Any]:
    """The indicator's leave-one-out scores: a Brier score only over the stations the
    laboratory measured, each a yes or no against the fence, and the squared error over every
    row kriged, converted readings included.

    A converted reading is the chance it lies above the fence, not an outcome, so its squared
    error is no Brier score and a predictable one would flatter the indicator (audit VAL-12).
    Each score has its constant beside it: for the measured stations the share of the other
    measured stations above the fence, as a constant fitted without the held-out station would
    give, and for every row the mean of all rows, as before."""

    predicted = np.clip(cv["predicted"].to_numpy(float), 0.0, 1.0)
    observed = cv["observed"].to_numpy(float)
    if len(converted) != len(observed):
        raise ValueError("the cross-validation rows do not match the rows kriged")
    measured = ~converted
    count = int(measured.sum())
    events = observed[measured]
    record: dict[str, Any] = {
        "loo_rows": {"measured": count, "converted": int(converted.sum())},
        "loo_brier_measured": None,
        "loo_brier_measured_constant": None,
        "loo_squared_error_all_rows": float(np.mean((predicted - observed) ** 2)),
        "loo_squared_error_all_rows_constant": float(np.mean((observed.mean() - observed) ** 2)),
        "loo_basis": (
            "Brier score over the laboratory's stations only, each predicted by kriging from "
            "every other row, converted readings included; the fence, the conversion and the "
            "variogram were fitted with the held-out station, and neighbouring stations are not "
            "independent, so it is a diagnostic of the interpolation, not an independent test "
            "of skill. The all-rows squared error scores converted readings, which are chances, "
            "not outcomes."
        ),
    }
    if count >= 2:
        constant = (events.sum() - events) / (count - 1)
        record["loo_brier_measured"] = float(np.mean((predicted[measured] - events) ** 2))
        record["loo_brier_measured_constant"] = float(np.mean((constant - events) ** 2))
    return record


def _indicator(
    element: str,
    stations: pd.DataFrame,
    pairs: pd.DataFrame,
    columns,
    plan,
    *,
    rule: FenceRule,
    infill: dict[str, Any] | None = None,
    source: str = "",
):
    """One element's indicator surface, its report and its tables, or why it has none, against
    the background fence ``rule`` of the population's own specification.

    ``infill`` (:func:`calibrated_infill`) adds converted pXRF readings, each as the chance it
    lies above the fence the element's own stations draw.
    """

    from mining_pipeline.core.geochemistry import geochem
    from mining_pipeline.core.geochemistry.qc_controls import repeat_precision
    from mining_pipeline.core.geostatistics import (
        censored_indicator,
        cross_validate,
        experimental_variogram,
        fit_variogram,
        krige,
    )

    values = stations.value_ppm.to_numpy(float)
    censored = stations.censored.to_numpy(bool)
    limits = stations.detection_limit_ppm.to_numpy(float)
    over = stations.over_limit.to_numpy(bool)
    detected = ~censored & ~over & np.isfinite(values)
    # An over-range result is at least its ceiling. It ranks among the quartiles at that
    # ceiling, which leaves a quartile below the ceiling exact and one above it a lower bound,
    # but it is not a detection.
    ranked = values[(detected | over) & np.isfinite(values)]
    censored_limits = limits[censored]
    known_limits = bool(
        censored.any() and np.isfinite(censored_limits).all() and (censored_limits > 0).all()
    )
    fence, reason = geochem.background_fence(
        ranked, detection_limits=censored_limits if known_limits else (), rule=rule
    )
    counts = {
        "stations": len(stations),
        "detected": int(detected.sum()),
        "below_detection": int(censored.sum()),
        "over_range": int(over.sum()),
    }
    if fence is None or detected.sum() < plan.minimum_detections:
        return (
            None,
            {"status": "unsupported", "reason": reason or "too few detections", **counts},
            {},
        )
    frame = pairs[["first", "second"]].reset_index(drop=True)
    frame.attrs["element"] = element
    precision = repeat_precision(frame, pairs_per_bin=plan.pairs_per_bin)
    indicator = censored_indicator(
        values, fence, detection_limits=limits, censored=censored, over_range=over
    )
    keep = np.isfinite(indicator)
    xy = stations.loc[keep, ["easting", "northing"]].to_numpy(float)
    z = indicator[keep]
    flips = np.zeros(len(z))
    if precision is not None:
        flips = precision.misclassification(np.nan_to_num(values[keep], nan=0.0), fence)
    used = pd.DataFrame(
        {
            "sample_id": stations.sample_id.to_numpy()[keep],
            "easting": xy[:, 0],
            "northing": xy[:, 1],
            "population": source,
            "value_ppm": values[keep],
            "indicator": z,
            "infill": False,
        }
    )
    soft = np.zeros(0)
    if infill is not None and len(infill["stations"]):
        from scipy.stats import norm

        fills = infill["stations"]
        spread = np.maximum(fills.log_sd.to_numpy(float), 1e-6)
        soft = norm.cdf((np.log10(fills.converted_ppm.to_numpy(float)) - np.log10(fence)) / spread)
        xy = np.vstack([xy, fills[["easting", "northing"]].to_numpy(float)])
        z = np.concatenate([z, soft])
        # A converted reading's own uncertainty is its chance of lying on the other side.
        flips = np.concatenate([flips, np.minimum(soft, 1.0 - soft)])
        used = pd.concat(
            [
                used,
                pd.DataFrame(
                    {
                        "sample_id": fills.sample_id.to_numpy(),
                        "easting": fills.easting.to_numpy(float),
                        "northing": fills.northing.to_numpy(float),
                        "population": fills.population.to_numpy(),
                        "value_ppm": fills.converted_ppm.to_numpy(float),
                        "indicator": soft,
                        "infill": True,
                    }
                ),
            ],
            ignore_index=True,
        )
    noise = float(np.mean(flips * (1.0 - flips))) if precision is not None or len(soft) else 0.0
    experimental = experimental_variogram(
        xy, z, lag_m=plan.lag_m, max_distance_m=plan.max_distance_m
    )
    model = fit_variogram(experimental, kind=plan.variogram, nugget_floor=noise)
    estimate = krige(xy, z, columns, model)
    probability = np.clip(estimate.estimate, 0.0, 1.0)
    supported = estimate.relative_variance < plan.support_relative_variance
    cv = cross_validate(xy, z, model)
    basis = "Tukey upper fence of the log detected values"
    if known_limits:
        basis += (
            f", with {int(censored.sum())} results below detection left-censored at their limits"
        )
    report = {
        "status": "estimated",
        "fence_ppm": fence,
        "fence_basis": basis,
        **counts,
        "samples": int(keep.sum()),
        "above_fence": int(np.nansum(indicator[keep])),
        "variogram": {
            "kind": model.kind,
            "nugget": model.nugget,
            "sill": model.sill,
            "range_m": model.range_m,
            "nugget_floor_from_precision": noise,
        },
        "precision": {"pairs_available": len(frame), "status": "too few pairs"}
        if precision is None
        else {"s0_ppm": precision.s0_ppm, "k": precision.k, "pairs": precision.pairs},
        **_loo_scores(cv, used["infill"].to_numpy(bool)),
        "supported_columns_fraction": float(supported.mean()),
    }
    if infill is not None:
        report["infill"] = {
            "populations": infill["records"],
            "readings": len(soft),
            "likely_above_fence": int((soft >= 0.5).sum()),
            "basis": (
                "each converted reading enters as the chance it lies above the fence, from its "
                "population's conversion scatter; the fence is drawn from the element's own "
                "stations only"
            ),
        }
    tables = {
        f"Surface_{element}_Indicator_CV": cv,
        f"Surface_{element}_Variogram": experimental,
        f"Surface_{element}_Stations": used,
    }
    return {"probability": probability, "supported": supported}, report, tables
