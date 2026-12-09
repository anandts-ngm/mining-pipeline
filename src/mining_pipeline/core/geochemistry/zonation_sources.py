"""The geochemical populations a metal zonation reads, each through its existing adapter.

* **Surface portable XRF** comes through the pXRF campaign (:mod:`core.geochemistry.pxrf_campaign`),
  one population per instrument and sample medium, averaged per sample over its detected readings.
* **Drilled intervals** come through the drill-hole evidence adapter
  (:func:`core.drilling.hole_evidence.read_hole_evidence`): the historical register's analyses and
  recent core pXRF, each at the middle of its interval on the hole's nominal path.
* **Trench pXRF** comes through the raw Vanta reader, one channel sample per reading, numbered
  along its trench by the sample code.

Every population keeps values in ppm with the censoring its reader recorded; a value below
detection carries its limit and is never a zero.

**Calibration.** An instrument's recovery of certified reference material is read per element
from the campaign's control readings (:func:`crm_calibration`). A multiplicative bias moves every
reading of one instrument alike, so it shifts a ratio's level but not where the ratio rises or
falls. A recovery several times the certified value means the readings are dominated by
something other than the element (an interference or the instrument's own background), and then
the spatial pattern is not the element's either. Elements beyond the declared bias are therefore
not quantitative on that instrument, and nothing is mapped from them there.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.interpretation.fractionation import wide_values

__all__ = [
    "SurfacePopulation",
    "crm_calibration",
    "data_counts",
    "drill_intervals",
    "hole_traces",
    "interval_classes",
    "surface_population",
    "trench_readings",
]


@dataclass
class SurfacePopulation:
    """One instrument's surface samples: located values, their censoring and its control readings."""

    id: str
    samples: pd.DataFrame
    wide: pd.DataFrame
    crm: pd.DataFrame
    provenance: dict[str, Any]
    #: The instrument serial numbers its readings record, for a borrowed laboratory gate.
    serials: frozenset[str] = frozenset()


def _wide_from_columns(frame: pd.DataFrame, elements: Iterable[str]) -> pd.DataFrame:
    """A :func:`wide_values` table from ``<El>_ppm``, ``<El>_raw`` and limit columns.

    A sample whose every reading was below detection has no ``<El>_ppm`` and ``<LOD`` as its
    raw value; it takes its mean detection limit as the bound it lies under.
    """

    def column(name: str) -> pd.Series:
        if name not in frame:
            return pd.Series(np.nan, index=frame.index)
        return frame[name]

    values, censored = {}, {}
    for element in elements:
        value = pd.to_numeric(column(f"{element}_ppm"), errors="coerce")
        below = column(f"{element}_raw").astype(str).eq("<LOD")
        limit = pd.to_numeric(column(f"{element}_detection_limit_ppm"), errors="coerce")
        values[element] = value.where(~below, limit)
        censored[element] = below
    return wide_values(pd.DataFrame(values, index=frame.index), pd.DataFrame(censored))


def surface_population(
    campaign, population_id: str, elements: tuple[str, ...]
) -> SurfacePopulation:
    """Located samples of one campaign population with every requested element.

    The campaign's own element list is kept alongside, because its reference-sample check
    compares columns the campaign declared.
    """

    from mining_pipeline.core.geochemistry.pxrf_campaign.ingest import certificates, read_population
    from mining_pipeline.core.geochemistry.pxrf_campaign.workflow import (
        aggregate_samples,
        quality_tables,
        recorded_serials,
    )

    population = next((p for p in campaign.populations if p.id == population_id), None)
    if population is None:
        raise ValueError(f"the pXRF campaign has no population {population_id!r}")
    wanted = tuple(dict.fromkeys((*campaign.elements, *elements)))
    readings = read_population(campaign, population)
    samples = aggregate_samples(readings, wanted)
    _, crm, _, _, _ = quality_tables(
        readings, campaign.model_copy(update={"elements": wanted}), certificates(campaign), samples
    )
    samples = samples.set_index("sample_id", drop=False)
    provenance = {
        "population": population.id,
        "name": population.name,
        "readings": len(readings.primary.readings),
        "located_readings": readings.primary.georeferenced,
        "samples": len(samples),
        "sources": [
            {"id": source.id, "path": str(source.path), "role": source.role}
            for source in population.sources
        ],
    }
    return SurfacePopulation(
        population.id,
        samples,
        _wide_from_columns(samples, elements),
        crm.assign(population=population.id),
        provenance,
        frozenset(recorded_serials(readings)),
    )


def crm_calibration(crm: pd.DataFrame, *, maximum_bias_pct: float) -> pd.DataFrame:
    """Per population and element: the median recovery bias on certified material and its verdict.

    ``maximum_bias_pct`` is judged on the recovery factor, the reading over the certified value,
    both ways: a limit of 100 % is the factor 2, so ``quantitative`` is True where the median
    recovery lies between a half and twice the certified value, False beyond either, and
    missing where no certified value of the element was read. A bias in per cent cannot fall
    below -100, so the same number of per cent on the low side would never hold an element out.
    """

    factor = 1.0 + maximum_bias_pct / 100.0

    columns = [
        "population",
        "element",
        "crm_readings",
        "crm_codes",
        "median_bias_pct",
        "recovery_factor",
        "verdicts",
        "quantitative",
        "basis",
    ]
    if crm.empty or "bias_pct" not in crm:
        return pd.DataFrame(columns=columns)
    rows = []
    for (population, element), group in crm.groupby(["population", "element"]):
        bias = pd.to_numeric(group["bias_pct"], errors="coerce").dropna()
        median = float(bias.median()) if len(bias) else None
        recovery = None if median is None else 1.0 + median / 100.0
        rows.append(
            {
                "population": population,
                "element": element,
                "crm_readings": len(bias),
                "crm_codes": ";".join(sorted(group.loc[bias.index, "code"].astype(str).unique())),
                "median_bias_pct": median,
                "recovery_factor": recovery,
                "verdicts": ";".join(sorted(group["verdict"].astype(str).unique())),
                "quantitative": None if recovery is None else 1.0 / factor <= recovery <= factor,
                "basis": "no certified value read"
                if recovery is None
                else f"median bias {median:+.0f}% (recovery {recovery:.2f}) against a declared "
                f"limit of {maximum_bias_pct:g}%: between {1.0 / factor:.3g} and {factor:.3g} "
                "times the certified value",
            }
        )
    return pd.DataFrame(rows, columns=columns)


def _ppm(value: pd.Series, unit: pd.Series) -> pd.Series:
    from mining_pipeline.core.geochemistry.units import ppm_per_unit

    factors = {text: ppm_per_unit(text) for text in unit.astype(str).str.strip().unique()}
    unknown = sorted(text for text, factor in factors.items() if factor is None)
    if unknown:
        raise ValueError(f"analysis units that do not convert to ppm: {unknown}")
    return pd.to_numeric(value, errors="coerce") * unit.astype(str).str.strip().map(factors)


def drill_intervals(
    holes, *, terrain, sources: Mapping[str, Mapping[str, Any]]
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """One row per analysed interval: its hole, depth, position and each element's value.

    ``holes`` is a :class:`~mining_pipeline.core.drilling.hole_evidence.HoleEvidence`;
    ``sources`` names, for each analysis source it carries, a ``label`` and the ``instrument``
    whose calibration judges it (none for a laboratory). Returns the intervals and their
    :func:`wide_values` table in ppm, where a censored value is its detection limit and an
    element the interval was not analysed for is absent. Withheld (flagged) analyses are left
    out. Two readings of one depth in one source (a re-read of the core) stay two rows. Each
    row sits at the middle of its interval on the hole's nominal path.
    """

    from mining_pipeline.core.drilling.positions import nominal_positions

    analyses = holes.analyses
    if analyses.empty:
        return pd.DataFrame(), pd.DataFrame()
    unknown = sorted(set(analyses.source) - set(sources))
    if unknown:
        raise ValueError(f"analysis sources without a declared label and instrument: {unknown}")
    table = analyses[~analyses.flagged.astype(bool)].copy()
    table["value_ppm"] = _ppm(table["value"], table["unit"])
    censored = table["censored"].astype(bool)
    limit = _ppm(table["detection_limit"], table["unit"])
    table["value_ppm"] = table["value_ppm"].where(~censored, limit)
    table["censored"] = censored
    table["sample_id"] = table["sample_id"].astype(str)
    # A core pXRF reading is a point at its own depth; the stretch of core it stands for depends
    # on its neighbours of each element, so readings are keyed by depth, not by that stretch.
    depth = table["depth_m"] if "depth_m" in table else pd.Series(np.nan, index=table.index)
    table["mid_m"] = depth.fillna((table.from_m + table.to_m) / 2.0)
    keys = ["hole_id", "source", "sample_id", "mid_m"]
    table["reread"] = table.groupby([*keys, "element"]).cumcount()
    index = [*keys, "reread"]
    # Values and their censoring come from one grouping, so a reading whose every value is
    # unknown (each below a limit no one recorded) keeps its row in both tables and they stay
    # aligned row for row; pivoting them apart dropped such a reading from the values alone and
    # shifted every later reading's censoring onto its neighbour.
    grouped = table.groupby([*index, "element"], sort=True)
    values = grouped.value_ppm.first().unstack("element")
    flags = (
        grouped.censored.first()
        .unstack("element")
        .reindex(index=values.index, columns=values.columns)
    )
    spans = table.groupby(index).agg(from_m=("from_m", "min"), to_m=("to_m", "max"))
    intervals = values.index.to_frame(index=False)
    intervals["from_m"] = spans.from_m.reindex(values.index).to_numpy(float)
    intervals["to_m"] = spans.to_m.reindex(values.index).to_numpy(float)
    intervals["label"] = intervals.source.map(lambda s: sources[s].get("label", s))
    intervals["instrument"] = intervals.source.map(lambda s: sources[s].get("instrument"))
    positions = holes.positions()
    xyz = np.full((len(intervals), 3), np.nan)
    for hole, rows in intervals.groupby("hole_id").indices.items():
        position = positions.get(str(hole))
        if position is not None:
            xyz[rows] = nominal_positions(
                position, intervals.mid_m.to_numpy(float)[rows], terrain=terrain
            )
    intervals["easting"], intervals["northing"], intervals["elevation"] = xyz.T
    wide = wide_values(
        values.reset_index(drop=True),
        flags.reset_index(drop=True).astype("boolean").fillna(False).astype(bool),
    )
    return intervals, wide


def hole_traces(holes, *, terrain, step_m: float = 10.0) -> pd.DataFrame:
    """Each hole's nominal path as plan coordinates every ``step_m`` metres, collar first."""

    from mining_pipeline.core.drilling.positions import nominal_positions

    rows = []
    for record in holes.records:
        position = record["position"]
        depths = np.append(np.arange(0.0, position.length_m, step_m), position.length_m)
        path = nominal_positions(position, depths, terrain=terrain)
        rows.append(
            {
                "hole_id": position.hole_id,
                "role": record.get("role", ""),
                "length_m": position.length_m,
                "azimuth_deg": position.azimuth_deg,
                "dip_deg": position.dip_deg,
                "collar_easting": position.easting,
                "collar_northing": position.northing,
                "path": path[:, :2].tolist(),
            }
        )
    return pd.DataFrame(rows)


def interval_classes(intervals: pd.DataFrame, classes: pd.DataFrame) -> pd.Series:
    """The logged class at the middle of each interval, ``unlogged`` where no log covers it."""

    result = pd.Series("unlogged", index=intervals.index, dtype=object)
    if classes.empty:
        return result
    for hole, rows in intervals.groupby("hole_id").groups.items():
        logged = classes[classes.hole_id == hole]
        if logged.empty:
            continue
        mids = intervals.loc[rows, "mid_m"].to_numpy(float)
        start = logged.from_m.to_numpy(float)
        end = logged.to_m.to_numpy(float)
        names = logged.class_name.to_numpy(object)
        for row, mid in zip(rows, mids, strict=True):
            inside = np.flatnonzero((start <= mid) & (mid < end))
            if len(inside):
                result.loc[row] = names[inside[0]]
    return result


_SAMPLE_NUMBER = re.compile(r"CH-?(\d+)", re.IGNORECASE)


def trench_readings(
    declared: Iterable[Mapping[str, Any]], *, resolve: Callable[[Any], Path], elements
) -> tuple[pd.DataFrame, pd.DataFrame, list[str]]:
    """Channel readings of the declared trench files, in trench sample order.

    Each entry names a ``trench_id``, a raw Vanta export ``path`` and the ``instrument``. Control
    readings are left out. The sample number comes from the sample code (``...-CH-012``); it
    orders the readings along the trench but is not a surveyed chainage. Returns the readings,
    their :func:`wide_values` table and notes on files or readings that could not be used.
    """

    from mining_pipeline.core.geochemistry.pxrf_readers import (
        CONTROL_KINDS,
        PXRFError,
        read_vanta_export,
    )

    rows, parts, notes = [], [], []
    controls = {kind.value for kind in CONTROL_KINDS}
    elements = list(elements)
    for item in declared:
        path = resolve(item["path"])
        try:
            export = read_vanta_export(path)
        except PXRFError as exc:
            notes.append(f"{item['trench_id']} {path.name}: {exc}")
            continue
        readings = export.readings[~export.readings.control_kind.isin(controls)]
        number = readings.sample_code.astype(str).str.extract(_SAMPLE_NUMBER)[0]
        if number.isna().any():
            notes.append(
                f"{item['trench_id']} {path.name}: {int(number.isna().sum())} reading(s) "
                "without a sample number left out"
            )
        readings = readings[number.notna()]
        results = export.results[
            export.results.reading_key.isin(readings.reading_key)
            & export.results.element.isin(elements)
        ]
        value = results.concentration_ppm.where(
            ~results.censored.astype(bool), results.detection_limit_ppm
        )
        shaped = {
            name: results.assign(value=value)
            .pivot(index="reading_key", columns="element", values=name)
            .reindex(index=readings.reading_key, columns=elements)
            .reset_index(drop=True)
            for name in ("value", "censored", "missing")
        }
        parts.append(shaped)
        rows.append(
            pd.DataFrame(
                {
                    "trench_id": item["trench_id"],
                    "sample_code": readings.sample_code.astype(str).str.strip().to_numpy(),
                    "sample_number": number.dropna().astype(int).to_numpy(),
                    "instrument": item["instrument"],
                    "source_file": path.name,
                }
            )
        )
    if not rows:
        return pd.DataFrame(), pd.DataFrame(), notes

    def stacked(name: str) -> pd.DataFrame:
        return pd.concat([part[name] for part in parts], ignore_index=True)

    wide = wide_values(
        stacked("value"),
        stacked("censored").astype("boolean").fillna(False).astype(bool),
        missing=stacked("missing").astype("boolean").fillna(True).astype(bool),
    )
    return pd.concat(rows, ignore_index=True), wide, notes


def data_counts(wide: pd.DataFrame, *, source: str, kind: str, elements) -> list[dict[str, Any]]:
    """Per element: how many of a source's samples are measured, below detection or absent.

    ``limit_unknown`` counts the readings below detection whose limit was not recorded: they are
    below detection, but no interval can be formed from them, so nothing uses them.
    """

    rows = []
    value, censored, missing = wide["value"], wide["censored"], wide["missing"]
    for element in elements:
        if element not in value.columns:
            rows.append(
                {"source": source, "kind": kind, "element": element, "samples": len(wide),
                 "measured": 0, "below_detection": 0, "limit_unknown": 0, "absent": len(wide)}
            )  # fmt: skip
            continue
        below = censored[element].astype(bool)
        empty = missing[element].astype(bool) | value[element].isna()
        rows.append(
            {
                "source": source,
                "kind": kind,
                "element": element,
                "samples": len(wide),
                "measured": int((~empty & ~below).sum()),
                "below_detection": int(below.sum()),
                "limit_unknown": int((below & value[element].isna()).sum()),
                "absent": int((empty & ~below).sum()),
            }
        )
    return rows
