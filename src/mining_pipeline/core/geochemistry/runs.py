"""The surface geochemistry a finished run wrote, read back as its populations.

A sealed ``pxrf.process`` run and a sealed ``assays.process`` run are read here, for the deposit
scoring, the 3-D view and the geochemistry package alike, so a package's presentation can never
change what the scoring reads. Nothing is recomputed: values, censoring, fences, verdicts,
controls and pairs are the runs' own.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pandas as pd

from mining_pipeline.core.datasets.run_folders import run_folder
from mining_pipeline.core.datasets.values import optional_finite

__all__ = [
    "NO_GATE",
    "STALE_CONTROLS",
    "Population",
    "read_assay_run",
    "read_pxrf_run",
    "read_table",
]

#: Why an element of a pXRF run that records no laboratory gate is held out.
NO_GATE = (
    "the run records no laboratory gate (it was made before pXRF elements were judged against "
    "the laboratory); run pxrf.process again"
)
#: Why an element of a pXRF run whose gate lists it without a verdict, or not at all, is held
#: out.
NO_VERDICT = "the run's laboratory gate gives no verdict for this element"


@dataclass
class Population:
    """One population as a run wrote it.

    ``values`` holds one row per sample and element reported: ``value_ppm`` (empty below
    detection), ``censored``, ``limit_ppm``, ``over_range`` (the value is then the method's
    ceiling, below the true one) and ``anomalous``, the run's verdict against its
    fence (``verdicts.written_verdicts``: true above it, false not above it, missing where the
    run could not judge the result) and, for a laboratory population, ``accepted_failure``:
    whether the result comes from a batch whose failed control the population accepted (a
    composite, where any of its intervals does). ``fences`` gives each element's
    ``threshold_ppm`` (empty where the run drew none) with its ``reason``. ``controls`` holds the
    reference-material and blank results (``kind``, ``code``, ``element``, ``measured_ppm``,
    ``certified_ppm``, ``bias_pct``, ``verdict``) and ``duplicates`` the paired results
    (``element``, ``original_ppm``, ``duplicate_ppm``, ``rpd_pct``, ``verdict``).
    """

    key: str
    name: str
    method: str
    run_id: str
    values: pd.DataFrame
    fences: pd.DataFrame
    controls: pd.DataFrame
    duplicates: pd.DataFrame
    #: A pXRF population against the laboratory populations of the same samples, one row per
    #: ``laboratory_population``, element and method (``pXRF_laboratory_accuracy.csv``); empty
    #: for a laboratory population.
    accuracy: pd.DataFrame = field(default_factory=pd.DataFrame)
    #: The id of the ``assays.process`` run ``accuracy`` was measured against.
    compared_with: str | None = None
    #: A pXRF population's laboratory gate, one row per element (``passes``, ``level``,
    #: ``pairs``, ``r``, ``r2``, the interval ``r_low`` to ``r_high``, ``marginal``, ``reason``,
    #: ``borrowed_from`` and the value ranges a borrowed verdict was checked on;
    #: ``pXRF_element_gate.csv``); empty for a laboratory population, whose results are the
    #: reference.
    gate: pd.DataFrame = field(default_factory=pd.DataFrame)
    #: What the run recorded of the population beside its tables, for the package's Table 1:
    #: the assay run's population facts (``Assay_Summary.json``), or the pXRF run's provenance
    #: of it (``pXRF_Provenance.json``) with its source files, control insertions and how its
    #: readings were located. Empty where the run wrote none.
    record: dict[str, Any] = field(default_factory=dict)
    #: Each batch's status for every element and method (``Assay_QC_Batches.csv``); empty for
    #: a pXRF population.
    batches: pd.DataFrame = field(default_factory=pd.DataFrame)
    #: Of a population of intervals along trenches or channel lines, whose results are its
    #: units' composites: each interval's sample id with the unit it lies along. Empty for a
    #: population of samples.
    units: dict[str, str] = field(default_factory=dict)
    #: The multiple of the detection limit above which the run failed a blank
    #: (``qc_controls.blank_contamination``), as it recorded it; ``None`` where it recorded none.
    blank_multiple: float | None = None
    #: Whether a pXRF run judged its controls by the rules before 9 December 2026
    #: (:data:`STALE_CONTROLS`); the package refuses to draw such a population.
    stale_controls: bool = False

    @property
    def samples(self) -> pd.DataFrame:
        return self.values.drop_duplicates("sample_id")[["sample_id", "easting", "northing"]]

    def counted(self, *, noun: bool = True) -> str:
        """How many results the population holds, as every sheet, table and layer states it:
        ``"798 samples"`` (``"798"`` without the ``noun``), and for a population of unit
        composites its composites with the intervals they were made from, ``"5 composites of
        46 intervals"``, since either number alone misstates what was sampled."""

        count = len(self.samples)
        if self.units:
            return (
                f"{count:,} composite{'s' if count != 1 else ''} of {len(self.units):,} "
                f"interval{'s' if len(self.units) != 1 else ''}"
            )
        return f"{count:,} sample{'s' if count != 1 else ''}" if noun else f"{count:,}"

    @property
    def excluded(self) -> dict[str, str]:
        """The elements the run keeps in its tables but holds out of fences, maps, indices and
        evidence, each with why: a pXRF element the laboratory results of the same samples do
        not support."""

        if self.gate.empty:
            return {}
        failing = self.gate[~_flag(self.gate.passes)]
        return dict(zip(failing.element.astype(str), failing.reason.astype(str), strict=True))

    @property
    def evidence(self) -> pd.DataFrame:
        """``values`` without the held-out elements: what a map, an index or evidence reads."""

        return self.values[~self.values.element.isin(set(self.excluded))]

    def reliability(self, *, explained: bool) -> dict[str, float | None]:
        """Each element the gate passes, with the fraction of a laboratory result a result of
        it counts as in deposit evidence (``pxrf_accuracy.element_weight``: its r2 where
        ``explained``, the deposit evidence's ``pxrf_explained_weight``; else the chance its
        correlation reaches the gate's, ``None`` where its gate records no interval). Empty for a laboratory population, whose results are the
        reference and count whole."""

        from mining_pipeline.core.geochemistry.pxrf_accuracy import element_weight, standard_rule

        passing = self.gate[_flag(self.gate.passes)] if len(self.gate) else self.gate
        if passing.empty:
            return {}
        rule = standard_rule()
        r = pd.to_numeric(passing.r, errors="coerce")
        low = pd.to_numeric(passing.r_low, errors="coerce")
        return {
            str(element): element_weight(float(a), float(b), rule, explained=explained)
            for element, a, b in zip(passing.element, r, low, strict=True)
        }

    def fence(self, element: str) -> float | None:
        """The element's fence where one method gives it; ``None`` where the run drew none or
        drew one per method (each result is then screened against its own method's fence)."""

        rows = self.fences[self.fences.element == element]
        if len(rows) != 1 or pd.isna(rows.threshold_ppm.iloc[0]):
            return None
        return float(rows.threshold_ppm.iloc[0])


#: Columns holding identifiers, read as text: a sample written ``0123`` must stay ``0123``.
_IDS = (
    "population", "pxrf_population", "laboratory_population", "sample_id", "original_id",
    "duplicate_id", "unit_id",
)  # fmt: skip


def read_table(path: Path, ids: Sequence[str] = _IDS) -> pd.DataFrame:
    """A table a run wrote, its identifier columns ``ids`` read as text; empty where the run
    wrote none."""

    if not path.is_file():
        return pd.DataFrame()
    try:
        return pd.read_csv(path, low_memory=False, dtype=dict.fromkeys(ids, str))
    except pd.errors.EmptyDataError:
        return pd.DataFrame()


def _flag(series: pd.Series) -> pd.Series:
    return series.astype("string").str.strip().str.casefold().eq("true").fillna(False).astype(bool)


def read_pxrf_run(folder: Path) -> list[Population]:
    """The populations of a ``pxrf.process`` run's scientific folder."""

    from mining_pipeline.core.geochemistry.pxrf_campaign.workflow import sample_values

    folder, run_id = run_folder(folder, "pxrf.process", "pXRF_samples.csv")
    samples = read_table(folder / "pXRF_samples.csv")
    values = sample_values(samples)
    thresholds = read_table(folder / "pXRF_thresholds.csv")
    crm, blanks = read_table(folder / "pXRF_crm.csv"), read_table(folder / "pXRF_blanks.csv")
    duplicates = read_table(folder / "pXRF_duplicates.csv")
    accuracy = read_table(folder / "pXRF_laboratory_accuracy.csv")
    gates = read_table(folder / "pXRF_element_gate.csv")
    records = _pxrf_records(folder)
    blank_multiple = _recorded_multiple(folder / "pXRF_Campaign.json")
    gated = next((r["laboratory_gate"] for r in records.values() if r["laboratory_gate"]), {})
    compared_with = None if gated.get("assay_run") is None else str(gated["assay_run"])
    populations = []
    for population, group in samples.groupby("population", sort=False):
        instruments = sorted(
            {
                part.strip()
                for text in group.instrument.dropna().astype(str)
                for part in text.split(";")
            }
        )
        controls = pd.concat(
            [
                _pxrf_controls(frame[frame.population == population], kind)
                for frame, kind in ((crm, "crm"), (blanks, "blank"))
                if len(frame)
            ]
            or [pd.DataFrame()],
            ignore_index=True,
        )
        populations.append(
            Population(
                key=f"pxrf/{population}",
                name=str(group.area.iloc[0]),
                method=f"pXRF ({', '.join(instruments) or 'instrument unrecorded'})",
                run_id=run_id,
                values=values[values.population == population]
                .drop(columns="population")
                .reset_index(drop=True),
                fences=_fences(thresholds[thresholds.population == population])
                if len(thresholds)
                else _fences(pd.DataFrame()),
                controls=_controls(controls),
                duplicates=_pairs(duplicates[duplicates.population == population])
                if len(duplicates)
                else _pairs(pd.DataFrame()),
                accuracy=accuracy[accuracy.pxrf_population == population].reset_index(drop=True)
                if len(accuracy)
                else pd.DataFrame(),
                compared_with=compared_with,
                gate=_gate(gates, str(population), values[values.population == population]),
                record=records.get(str(population), {}),
                blank_multiple=blank_multiple,
                stale_controls=_stale(crm, blanks),
            )
        )
    return populations


def _gate(gates: pd.DataFrame, population: str, values: pd.DataFrame) -> pd.DataFrame:
    """A pXRF population's gate as its run wrote it, with one verdict for each element it
    reports. A run made before the gate judged nothing, so each of its elements is held out
    with that reason.

    Only a single positive verdict of its own lets an element through: one the table does not
    list for this population, lists without a verdict or lists more than once is held out, for
    an absent or contradictory judgement shows no agreement with the laboratory, and an element
    that is neither excluded nor given a reliability would count as a whole laboratory result.
    """

    elements = list(dict.fromkeys(values.element.astype(str)))
    if not len(gates):
        return pd.DataFrame({"element": elements, "passes": False, "reason": NO_GATE})
    own = gates[gates.pxrf_population == population].reset_index(drop=True)
    own = own.assign(element=own.element.astype(str))
    stated = own.passes.astype("string").str.strip().str.casefold()
    unjudged = ~stated.isin(["true", "false"]).fillna(False).astype(bool)
    own["passes"] = _flag(own.passes) & ~unjudged
    own["reason"] = own.reason.astype(object).where(~unjudged, NO_VERDICT)
    counts = own.element.value_counts()
    own = own.drop_duplicates("element").reset_index(drop=True)
    repeated = own.element.map(counts).gt(1)
    own.loc[repeated, "passes"] = False
    own.loc[repeated, "reason"] = [
        f"the run's laboratory gate gives {counts[element]} verdicts for this element"
        for element in own.element[repeated]
    ]
    missing = [element for element in elements if element not in set(own.element)]
    absent = pd.DataFrame({"element": missing, "passes": False, "reason": NO_VERDICT})
    if not missing:
        return own
    return pd.concat([own, absent.reindex(columns=own.columns)], ignore_index=True)


def _pxrf_records(folder: Path) -> dict[str, dict[str, Any]]:
    """Each population's provenance as the pXRF run wrote it, with its source files, its control
    insertions and its located readings counted by the coordinates they carried."""

    path = folder / "pXRF_Provenance.json"
    if not path.is_file():
        return {}
    provenance = json.loads(path.read_text(encoding="utf-8"))
    readings = pd.DataFrame(columns=["population", "coordinate_source"])
    if (folder / "pXRF_readings.csv").is_file():
        readings = pd.read_csv(
            folder / "pXRF_readings.csv", usecols=list(readings.columns), dtype=str
        )
    insertion = read_table(folder / "pXRF_insertion.csv")
    records = {}
    for population, record in (provenance.get("populations") or {}).items():
        own = readings.coordinate_source[readings.population == population]
        located = own[own.notna() & (own != "none")]
        records[population] = {
            **record,
            "laboratory_gate": provenance.get("laboratory_gate") or {},
            "sources": [
                {"file": Path(str(item["path"])).name, "readings": item.get("readings")}
                for item in provenance.get("sources") or []
                if item.get("population") == population
            ],
            "coordinates": {str(k): int(v) for k, v in located.value_counts().items()},
            "insertion": insertion[insertion.population.astype(str) == population].to_dict(
                "records"
            )
            if len(insertion)
            else [],
        }
    return records


def read_assay_run(folder: Path) -> list[Population]:
    """The populations of an ``assays.process`` run's scientific folder."""

    from mining_pipeline.core.geochemistry.verdicts import written_verdicts

    folder, run_id = run_folder(folder, "assays.process", "Assay_Summary.json")
    summary = json.loads((folder / "Assay_Summary.json").read_text(encoding="utf-8"))
    observations = read_table(folder / "Assay_Observations.csv")
    composites = read_table(folder / "Assay_Unit_Composites.csv")
    fences = read_table(folder / "Assay_Fences.csv")
    controls = read_table(folder / "Assay_QC_Controls.csv")
    duplicates = read_table(folder / "Assay_QC_Duplicates.csv")
    batches = read_table(folder / "Assay_QC_Batches.csv")
    populations = []
    for population, facts in summary.get("populations", {}).items():
        rows = observations[observations.population == population]
        methods = sorted({str(value) for value in rows.method.dropna()})
        mine_batches = (
            batches[batches.population == population].reset_index(drop=True)
            if len(batches)
            else pd.DataFrame()
        )
        accepted = _on_accepted_failure(rows, mine_batches)
        units = {}
        if facts.get("support") == "unit composites":
            intervals = rows.drop_duplicates("sample_id")
            units = dict(
                zip(intervals.sample_id.astype(str), intervals.unit_id.astype(str), strict=True)
            )
            resting = set(
                zip(
                    rows.unit_id.astype(str)[accepted],
                    rows.element.astype(str)[accepted],
                    rows.method.astype(str)[accepted],
                    strict=True,
                )
            )
            rows = composites[composites.population == population].rename(
                columns={"unit_id": "sample_id"}
            )
            accepted = pd.Series(
                [
                    key in resting
                    for key in zip(
                        rows.sample_id.astype(str),
                        rows.element.astype(str),
                        rows.method.astype(str),
                        strict=True,
                    )
                ],
                index=rows.index,
                dtype=bool,
            )
        censored = _flag(rows.censored)
        mine = controls[controls.population == population] if len(controls) else controls
        populations.append(
            Population(
                key=f"assay/{population}",
                name=str(facts.get("name") or population),
                method=f"laboratory ({', '.join(methods)})",
                run_id=run_id,
                values=pd.DataFrame(
                    {
                        "sample_id": rows.sample_id.astype(str),
                        "easting": rows.easting.astype(float),
                        "northing": rows.northing.astype(float),
                        "element": rows.element.astype(str),
                        "value_ppm": pd.to_numeric(rows.value_ppm, errors="coerce").where(
                            ~censored
                        ),
                        "censored": censored.astype(bool),
                        "limit_ppm": pd.to_numeric(rows.detection_limit_ppm, errors="coerce"),
                        "over_range": _flag(rows.over_limit) if "over_limit" in rows else False,
                        "anomalous": written_verdicts(rows.anomalous),
                        "accepted_failure": accepted.to_numpy(bool),
                    }
                ).reset_index(drop=True),
                fences=_fences(fences[fences.population == population]),
                controls=_controls(
                    mine.rename(columns={"value_ppm": "measured_ppm"}).assign(
                        reading=mine.laboratory_id if "laboratory_id" in mine else mine.sample_id
                    )
                    if len(mine)
                    else mine
                ),
                duplicates=_pairs(
                    duplicates[duplicates.population == population]
                    if len(duplicates)
                    else duplicates
                ),
                record=facts,
                blank_multiple=optional_finite(
                    (facts.get("judging") or {}).get("blank_detection_multiple")
                ),
                batches=mine_batches,
                units=units,
            )
        )
    return populations


def _on_accepted_failure(rows: pd.DataFrame, batches: pd.DataFrame) -> pd.Series:
    """Whether each of a population's results (``Assay_Observations.csv`` rows) comes from a
    batch whose failed control of its element and method the population accepted
    (``assay_populations.FAILURE_ACCEPTED``): such a result is kept and counts in every fence,
    map and evidence, so the evidence says how many it holds."""

    from mining_pipeline.core.geochemistry.assay_populations import FAILURE_ACCEPTED

    if not len(rows) or not len(batches) or "job" not in rows:
        return pd.Series(False, index=rows.index, dtype=bool)
    accepted = batches[batches.status.astype(str) == FAILURE_ACCEPTED]
    keys = set(
        zip(
            accepted.job.astype(str),
            accepted.element.astype(str),
            accepted.method.astype(str),
            strict=True,
        )
    )
    return pd.Series(
        [
            key in keys
            for key in zip(
                rows.job.astype(str), rows.element.astype(str), rows.method.astype(str), strict=True
            )
        ],
        index=rows.index,
        dtype=bool,
    )


def _recorded_multiple(path: Path) -> float | None:
    """The blank multiple of the campaign specification a pXRF run recorded beside its tables."""

    if not path.is_file():
        return None
    return optional_finite(
        json.loads(path.read_text(encoding="utf-8")).get("blank_detection_multiple")
    )


def _pxrf_controls(frame: pd.DataFrame, kind: str) -> pd.DataFrame:
    """A pXRF run's reference-material or blank readings, one row a reading and element, each
    judged against its certificate where it has one."""

    reading = frame.reading_key if "reading_key" in frame else pd.Series(pd.NA, frame.index)
    return frame.assign(kind=kind, judges=True, reading=reading).rename(
        columns={"value_ppm": "measured_ppm"}
    )


#: Why a pXRF run is refused: it judged its controls before 9 December 2026, its reference
#: materials against the certificates' laboratory windows and its blanks without a multiple of
#: the detection limit, so its verdicts are not those the Methods sheet states.
STALE_CONTROLS = (
    "judged its reference materials against the certificates' laboratory 2SD windows and its "
    "blanks without a multiple of the detection limit (pxrf.process before 9 December 2026); "
    "run pxrf.process again"
)


def _stale(crm: pd.DataFrame, blanks: pd.DataFrame) -> bool:
    windowed = "criterion" in crm and crm.criterion.astype(str).str.contains("2SD window").any()
    return bool(windowed or "certified_ceiling_ppm" in blanks)


def _fences(frame: pd.DataFrame) -> pd.DataFrame:
    columns = ["element", "method", "threshold_ppm", "reason"]
    if frame.empty:
        return pd.DataFrame(columns=columns)
    return frame.reindex(columns=columns).reset_index(drop=True)


def _controls(frame: pd.DataFrame) -> pd.DataFrame:
    columns = [
        "kind", "code", "element", "reading", "measured_ppm", "certified_ppm", "bias_pct",
        "verdict", "judges",
    ]  # fmt: skip
    if frame.empty:
        return pd.DataFrame(columns=columns)
    table = frame.reindex(columns=columns).reset_index(drop=True)
    # A control the run says judges nothing (a certified level within the detection limit's
    # reach) is shown but never counted.
    table["judges"] = _flag(table.judges.fillna(True))
    return table


def _pairs(frame: pd.DataFrame) -> pd.DataFrame:
    columns = [
        "comparison_kind", "original_id", "duplicate_id", "element", "original_ppm",
        "duplicate_ppm", "rpd_pct", "verdict",
    ]  # fmt: skip
    if frame.empty:
        return pd.DataFrame(columns=columns)
    table = frame.reindex(columns=columns).reset_index(drop=True)
    table["comparison_kind"] = table.comparison_kind.fillna("field_duplicate")
    return table
