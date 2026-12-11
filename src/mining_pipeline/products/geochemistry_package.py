"""The geochemistry package: A4 sheets of finished surface geochemistry runs, one PNG per sheet and
one PDF of them all.

The sheets draw what a sealed ``pxrf.process`` run and a sealed ``assays.process`` run wrote, with
the shared colour standard as it is now: a summary of every population with its fences, a plan
of every sample, the levels drawn, the deposit suites observed and the pXRF laboratory gate,
each element across populations on one scale, each population's elements as small panels and its
controls and duplicates (those sheets drawn by ``products.geochemistry_sheets``), given a zonation
run its zonation section (``products.geochemistry_zonation``), and closing with its Table 1
(``products.table1``) and the Methods and Sources sheets every package ends with. Beside the sheets lie the package's standard outputs (``products.package_outputs``): every sample of each
population with its values in a GeoPackage, the tables behind the sheets, a QGIS project drawing
each element on its sheet's colours, the sources list and the index. A population is one instrument calibration or one laboratory programme on one
medium, so each keeps its own colour stretch and fence and none is pooled with another. Nothing
here computes a scientific quantity: values, censoring, fences, verdicts and pairs are the
runs' own.
"""

from __future__ import annotations

import itertools
import json
import textwrap
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from pydantic import Field

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.values import finite_float
from mining_pipeline.products import (
    color_ramps,
    geochemistry_zonation,
    geology_map,
    map_sheets,
    package_outputs,
    sheet_package,
    sheet_tables,
    table1,
)
from mining_pipeline.products.geochemistry_sheets import (
    MARGINAL_MARK,
    NO_GATE,
    PLAN_KEY_WIDTH,
    common_elements,
    common_sheet,
    drawn_levels,
    element_chunks,
    element_scale,
    elements_sheet,
    gate_note,
    gate_pages,
    gate_sheet,
    gate_state,
    held_out_note,
    levels_sheet,
    package_page,
    suite_rows,
    suites_sheet,
)

__all__ = [
    "FOLDER",
    "AreaOutline",
    "PackageSpec",
    "Population",
    "read_assay_run",
    "read_pxrf_run",
    "write_package",
]

FOLDER = "package"
VERDICT_COLOURS = {"PASS": "#4d4d4d", "WARNING": "#f28e2b", "FAIL": "#d62728"}


AreaOutline = sheet_package.AreaOutline


class PackageSpec(sheet_package.PresentationSpec):
    """What a geochemistry package draws beside its runs.

    ``elements`` are the elements mapped, in order, wherever a population reports them;
    ``terrain`` is the hillshade under every map, ``boundary`` the licence and ``areas`` the named
    outlines. ``plan_margin_m`` widens each map around its samples. The processing standard
    (``geochemistry.package``) sets the elements and the margin; ``standard_exceptions`` names
    a licence's departures from it.
    """

    plan_margin_m: float = Field(default=150.0, ge=0.0)
    standard_exceptions: dict[str, str] = Field(default_factory=dict)


@dataclass
class Population:
    """One population as a run wrote it.

    ``values`` holds one row per sample and element reported: ``value_ppm`` (empty below
    detection), ``censored``, ``limit_ppm``, ``over_range`` (the value is then the method's
    ceiling, below the true one) and ``anomalous``, the run's verdict against its
    fence (``verdicts.written_verdicts``: true above it, false not above it, missing where the
    run could not judge the result). ``fences`` gives each element's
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
    #: Whether a pXRF run judged its controls by the rules before 9 December 2026
    #: (:data:`STALE_CONTROLS`); the package refuses to draw such a population.
    stale_controls: bool = False

    @property
    def samples(self) -> pd.DataFrame:
        return self.values.drop_duplicates("sample_id")[["sample_id", "easting", "northing"]]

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

    def reliability(self) -> dict[str, float | None]:
        """Each element the gate passes, with the fraction of a laboratory result a result of
        it counts as in deposit evidence (``pxrf_accuracy.element_reliability``; ``None`` where
        its gate records no interval). Empty for a laboratory population, whose results are the
        reference and count whole."""

        from mining_pipeline.core.geochemistry.pxrf_accuracy import (
            element_reliability,
            standard_rule,
        )

        if self.gate.empty:
            return {}
        rule = standard_rule()
        passing = self.gate[_flag(self.gate.passes)]
        r = pd.to_numeric(passing.r, errors="coerce")
        low = pd.to_numeric(passing.r_low, errors="coerce")
        return {
            str(element): element_reliability(float(a), float(b), rule)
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


def _csv(path: Path) -> pd.DataFrame:
    if not path.is_file():
        return pd.DataFrame()
    try:
        return pd.read_csv(path, low_memory=False, dtype=dict.fromkeys(_IDS, str))
    except pd.errors.EmptyDataError:
        return pd.DataFrame()


def _flag(series: pd.Series) -> pd.Series:
    return series.astype("string").str.strip().str.casefold().eq("true").fillna(False).astype(bool)


def read_pxrf_run(folder: Path) -> list[Population]:
    """The populations of a ``pxrf.process`` run's scientific folder."""

    from mining_pipeline.core.geochemistry.pxrf_campaign.workflow import sample_values

    folder, run_id = sheet_package.run_folder(folder, "pxrf.process", "pXRF_samples.csv")
    samples = _csv(folder / "pXRF_samples.csv")
    values = sample_values(samples)
    thresholds = _csv(folder / "pXRF_thresholds.csv")
    crm, blanks = _csv(folder / "pXRF_crm.csv"), _csv(folder / "pXRF_blanks.csv")
    duplicates = _csv(folder / "pXRF_duplicates.csv")
    accuracy = _csv(folder / "pXRF_laboratory_accuracy.csv")
    gates = _csv(folder / "pXRF_element_gate.csv")
    records = _pxrf_records(folder)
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
                stale_controls=_stale(crm, blanks),
            )
        )
    return populations


def _gate(gates: pd.DataFrame, population: str, values: pd.DataFrame) -> pd.DataFrame:
    """A pXRF population's gate as its run wrote it. A run made before the gate judged nothing,
    so each of its elements is held out with that reason."""

    if len(gates):
        return gates[gates.pxrf_population == population].reset_index(drop=True)
    elements = list(dict.fromkeys(values.element.astype(str)))
    return pd.DataFrame({"element": elements, "passes": False, "reason": NO_GATE})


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
    insertion = _csv(folder / "pXRF_insertion.csv")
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

    folder, run_id = sheet_package.run_folder(folder, "assays.process", "Assay_Summary.json")
    summary = json.loads((folder / "Assay_Summary.json").read_text(encoding="utf-8"))
    observations = _csv(folder / "Assay_Observations.csv")
    composites = _csv(folder / "Assay_Unit_Composites.csv")
    fences = _csv(folder / "Assay_Fences.csv")
    controls = _csv(folder / "Assay_QC_Controls.csv")
    duplicates = _csv(folder / "Assay_QC_Duplicates.csv")
    batches = _csv(folder / "Assay_QC_Batches.csv")
    populations = []
    for population, facts in summary.get("populations", {}).items():
        rows = observations[observations.population == population]
        methods = sorted({str(value) for value in rows.method.dropna()})
        units = {}
        if facts.get("support") == "unit composites":
            intervals = rows.drop_duplicates("sample_id")
            units = dict(
                zip(intervals.sample_id.astype(str), intervals.unit_id.astype(str), strict=True)
            )
            rows = composites[composites.population == population].rename(
                columns={"unit_id": "sample_id"}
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
                batches=batches[batches.population == population].reset_index(drop=True)
                if len(batches)
                else pd.DataFrame(),
                units=units,
            )
        )
    return populations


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


#: Where a scoring run writes the levels it judged each population's elements at
#: (``deposit_sources.judged_levels``), under its scientific folder.
LEVELS_TABLE = Path("package") / "tables" / "geochemistry_levels.csv"
#: The operations whose runs write :data:`LEVELS_TABLE`.
LEVEL_OPERATIONS = ("interpretation.deposit-hypotheses", "interpretation.deposit-maps")


@dataclass(frozen=True)
class Levels:
    """The levels a scoring run judged each surface population's elements at: one row per role
    (``soil``, ``rock chip``), population key and element, with ``fence_rule`` and
    ``fence_ppm`` (a soil), ``moderate_ppm`` and ``strong_ppm`` (a rock chip, its own
    percentiles), ``judged``, ``results``, ``below_detection`` and ``reason`` where none was
    judged."""

    run_id: str
    table: pd.DataFrame

    def row(self, key: str, element: str) -> Mapping[Any, Any] | None:
        rows = self.table[(self.table.population == key) & (self.table.element == element)]
        return None if rows.empty else rows.iloc[0].to_dict()


def read_levels(folder: Path) -> Levels:
    """The levels of a finished deposit-hypotheses or deposit-maps run (its scientific
    folder)."""

    folder = Path(folder)
    facts = folder / "Operation_Facts.json"
    operation = (
        json.loads(facts.read_text(encoding="utf-8")).get("operation")
        if facts.is_file()
        else LEVEL_OPERATIONS[0]
    )
    if operation not in LEVEL_OPERATIONS:
        raise ValueError(f"{folder} is a {operation} run, not one that scores the geochemistry")
    folder, run_id = sheet_package.run_folder(folder, operation, str(LEVELS_TABLE))
    return Levels(run_id, _csv(folder / LEVELS_TABLE))


@dataclass
class _Context:
    spec: PackageSpec
    populations: list[Population]
    boundary: list
    areas: list[tuple[str, Any]]
    shade: sheet_package.FrameShade
    colours: dict[str, str]
    created: str
    geology: tuple = ()
    levels: Levels | None = None

    def elements(self, population: Population) -> list[str]:
        """The package's elements the population reports and does not hold out: those it
        maps."""

        held = set(population.evidence.element)
        return [element for element in self.spec.elements if element in held]

    def held_out(self, population: Population) -> dict[str, str]:
        """The package's elements the population reports but holds out, each with why."""

        reported, excluded = set(population.values.element), population.excluded
        return {e: excluded[e] for e in self.spec.elements if e in reported and e in excluded}


def write_package(
    output: Path,
    spec: PackageSpec,
    populations: Sequence[Population],
    *,
    boundary=None,
    areas: Sequence[tuple[str, Any]] = (),
    terrain: Path | None = None,
    provenance: tuple[Sequence[Any], Sequence[Any]] = ((), ()),
    zonation: geochemistry_zonation.ZonationRun | None = None,
    geology: Sequence[Any] = (),
    background=None,
    levels: Levels | None = None,
) -> dict[str, Any]:
    """Draw ``populations`` into ``output/package`` with the package's standard outputs.
    ``background``, a ``satellite_background.Background``, lies faded under every map and at the
    bottom of the QGIS project.

    ``boundary`` is the licence as a GeoDataFrame and ``areas`` the named outlines (name,
    geometry), both in ``spec.epsg``. ``provenance`` is the package's lineage, its run records
    and source files (``package_layers.package_lineage``). ``zonation``, a sealed zonation run
    (``geochemistry_zonation.read_zonation_run``), adds its section after the populations'
    sheets, with its grids, layers and tables in the QGIS group ``Zonation``. ``geology``, the
    declared geological maps (``geology_map.GeologyLayer``), are drawn as their units' contacts
    over every map, so the samples' colours read through them, and written as layers of the
    group ``Geology`` drawn so too. ``levels``, a scoring run's (:func:`read_levels`), are
    the levels each population's elements are drawn against; without them each run's own fence
    is. Returns the package's facts, also written beside it.
    """

    if not populations:
        raise ValueError("a geochemistry package needs at least one population")
    stale = sorted(p.key for p in populations if p.stale_controls)
    if stale:
        raise ValueError(f"the pXRF run of {', '.join(stale)} {STALE_CONTROLS}")
    keys = [population.key for population in populations]
    if len(set(keys)) != len(keys):
        raise ValueError(f"populations are listed more than once: {keys}")
    # The comparison names its laboratory populations after the ones drawn, so they must be
    # the run it was measured against.
    drawn = {p.run_id for p in populations if p.key.startswith("assay/")}
    for population in populations:
        if len(population.accuracy) and drawn and population.compared_with not in drawn:
            raise ValueError(
                f"{population.key} was compared with assay run {population.compared_with}, but "
                f"the package draws assay run {', '.join(sorted(drawn))}"
            )
    # The zonation section and the element maps must hold the same elements out.
    gated = {p.compared_with for p in populations if p.key.startswith("pxrf/")}
    if zonation is not None and gated:
        zoned = (zonation.summary.get("laboratory_gate") or {}).get("assay_run")
        if zoned not in gated:
            raise ValueError(
                f"the zonation run {zonation.run_id} judged its pXRF against assay run {zoned}, "
                f"but the pXRF run against {', '.join(sorted(map(str, gated)))}"
            )
    colours = color_ramps.categorical_colours(len(populations))
    context = _Context(
        spec=spec,
        populations=list(populations),
        boundary=[] if boundary is None else [g for g in boundary.geometry if g is not None],
        areas=list(areas),
        shade=sheet_package.FrameShade(terrain, spec.epsg, background),
        colours=dict(zip(keys, colours, strict=True)),
        created=datetime.now(UTC).strftime("%Y-%m-%d"),
        geology=tuple(geology),
        levels=levels,
    )
    makers: list[tuple[str, Callable[[], Any]]] = [
        ("Summary", lambda: _summary_sheet(context)),
        ("Levels", lambda: levels_sheet(context)),
        ("Suites", lambda: suites_sheet(context)),
        ("Plan", lambda: _plan_sheet(context)),
    ]
    for page, rows in enumerate(gate_pages(context), start=1):
        makers.append(
            (
                "pXRF_Gate" if page == 1 else f"pXRF_Gate_{page}",
                lambda rows=rows: gate_sheet(context, rows),
            )
        )
    for page, rows in enumerate(_accuracy_pages(context), start=1):
        makers.append(
            (
                "pXRF_vs_Laboratory" if page == 1 else f"pXRF_vs_Laboratory_{page}",
                lambda rows=rows: _accuracy_sheet(context, rows),
            )
        )
    for element in common_elements(context):
        makers.append(
            (
                f"All_{element}",
                lambda element=element: common_sheet(context, element),
            )
        )
    for population in context.populations:
        stem = sheet_package.safe_name(population.key.replace("/", "_"), "Population")
        chunks = element_chunks(context.elements(population))
        for number, chunk in enumerate(chunks, start=1):
            part = f", elements {number} of {len(chunks)}" if len(chunks) > 1 else ", elements"
            makers.append(
                (
                    f"{stem}_Elements" + (f"_{number}" if len(chunks) > 1 else ""),
                    lambda population=population, chunk=chunk, part=part: elements_sheet(
                        context, population, chunk, part
                    ),
                )
            )
        if len(population.controls) or len(population.duplicates):
            makers.append(
                (f"{stem}_QAQC", lambda population=population: _quality_sheet(context, population))
            )

    folder = Path(output) / FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    stem = sheet_package.safe_name(spec.project, "Package")
    package_stem = f"{stem}_Geochemistry_Package"
    lineage_runs, lineage_files = provenance
    sheets = [sheet_package.Sheet(name, make) for name, make in makers]
    statements = METHODS + geology_map.statement(context.geology, drawn=GEOLOGY_DRAWN)
    if zonation is not None:
        furniture = geochemistry_zonation.zonation_layout(
            spec.project, epsg=spec.epsg, run=zonation, boundary=context.boundary,
            areas=context.areas, shade=context.shade,
            geology=geology_map.for_sheet(context.geology), credit=context.shade.credit,
        )  # fmt: skip
        sheets += geochemistry_zonation.zonation_sheets(zonation, furniture, project=spec.project)
        statements = statements + geochemistry_zonation.methods(zonation)
    rows = table1.geochemistry(
        context.populations, epsg=spec.epsg, elements=spec.elements, stem=package_stem,
        files=lineage_files, geology=context.geology, zonation=zonation,
    )  # fmt: skip
    sheets += package_outputs.provenance_sheets(
        spec.project, statements=statements, runs=lineage_runs, files=lineage_files,
        epsg=spec.epsg, terrain=terrain, sources_name=f"{package_stem}_Sources.csv",
        background=background,
    )  # fmt: skip
    pdf_path = folder / f"{package_stem}.pdf"
    runs = sorted(
        {population.run_id for population in populations}
        | {population.compared_with for population in populations if population.compared_with}
        | ({zonation.run_id} if zonation is not None else set())
        | ({levels.run_id} if levels is not None else set())
    )
    pages = sheet_package.write_sheets(
        sheets,
        folder,
        pdf_path,
        file_name=sheet_package.numbered(stem),
        title=f"{spec.project}: surface geochemistry",
        footer=lambda file: (
            f"Runs {', '.join(runs)} | EPSG:{spec.epsg} | colour standard "
            f"{color_ramps.STYLE_VERSION} | generated {context.created} | {file}"
        ),
    )
    facts = {
        "runs": runs,
        "pdf": pdf_path.name,
        "pdf_pages": len(pages),
        "pages": pages,
        "populations": {
            population.key: {
                "name": population.name,
                "method": population.method,
                "run_id": population.run_id,
                "samples": len(population.samples),
                "elements_mapped": context.elements(population),
                "elements_held_out": context.held_out(population),
            }
            for population in populations
        },
        "elements": list(spec.elements),
        "levels_drawn": f"scoring run {levels.run_id}" if levels is not None else "runs' fences",
        "colour_standard": color_ramps.STYLE_VERSION,
        "created": context.created,
    }
    if zonation is not None:
        facts["zonation"] = geochemistry_zonation.zonation_facts(zonation)
    if background is not None:
        facts["background"] = background.record()
    atomic_bytes(
        folder / f"{package_stem}_Facts.json",
        (json.dumps(facts, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8"),
    )
    layers, views = _layers(context)
    layers += package_outputs.geology_layers(context.geology, fill=False)
    table1.write(folder, package_stem, rows)
    tables = _tables(context)
    if zonation is None:
        package_outputs.write_outputs(
            folder, package_stem, title=f"{spec.project}: surface geochemistry", epsg=spec.epsg,
            layers=layers, views=views, tables=tables, files=lineage_files, background=background,
        )  # fmt: skip
    else:
        zonation_layers, zonation_views = geochemistry_zonation.zonation_layers(zonation, spec.epsg)
        package_outputs.write_outputs(
            folder, package_stem, title=f"{spec.project}: surface geochemistry", epsg=spec.epsg,
            layers=[*layers, *zonation_layers], views=[*views, *zonation_views],
            tables=[*tables, *geochemistry_zonation.zonation_tables(zonation)],
            files=lineage_files,
            rasters=geochemistry_zonation.zonation_rasters(zonation, folder),
            # The contacts lie over the zonation's grids, as on the sheets: beneath, the grids
            # would hide them.
            groups=[*dict.fromkeys(p.name for p in context.populations), geology_map.GROUP,
                    geochemistry_zonation.GROUP, package_outputs.OUTLINES],
            background=background,
        )  # fmt: skip
    package_outputs.write_index(folder, package_stem, project=spec.project, package="geochemistry")
    return facts


#: How the Methods sheet says the package draws the geological maps: filled, they hid the
#: samples' colours (Nudengiin Khar's soil maps, 7 December 2026).
GEOLOGY_DRAWN = (
    "as their units' contacts, not filled, so the samples' and the surfaces' colours read "
    "through them, on the sheets and in the QGIS project"
)
#: What the package does, for its Methods sheet.
METHODS = (
    "Each population is one instrument calibration or one laboratory programme on one medium, "
    "drawn as its run wrote it: values, censoring, detection limits, fences, control verdicts and "
    "duplicate pairs are the runs' own, nothing is pooled across populations and nothing is "
    "recalculated.",
    "Element maps: a population's elements as small panels on one frame, in the order the "
    "package's specification lists its elements, each coloured on the geochemistry palette over "
    "the population's own detected values; results below detection as hollow grey marks; a "
    "result past a level drawn larger and outlined. The levels are those the scoring run judged "
    "at, where one is given (a soil's fence, or its 95th percentile where its run drew none; a "
    "rock chip's own 75th and 90th percentiles, since chips of mineralised outcrop stand above "
    "any background), else each run's own fence, the Tukey upper fence of the population's "
    "logarithmic values. Levels are screening levels, not grades. An element two or more "
    "populations map also has a sheet of its own across them, on one colour scale.",
    "Controls: a laboratory's reference materials pass, warn or fail against their certified "
    "windows; a pXRF reference reading passes within 20 % of its certified value (US EPA Method "
    "6200, sections 9.4 and 10.2.1), whatever the certificate's laboratory window; a blank, "
    "laboratory or pXRF, fails above both what its material may hold and three times the "
    "detection limit (for pXRF without a recorded limit, the smallest value the population's "
    "samples detect). Counts are of results of the mapped elements, one per element and "
    "reading. Duplicates as the runs paired them. pXRF against the laboratory: the comparison "
    "the pXRF run measured between its populations and the laboratory results of the same "
    "samples.",
    "Laboratory gate: a pXRF element is fenced and mapped only where the pXRF run's comparison "
    "with the laboratory results of the same samples supports it as screening-level data (US EPA "
    "Method 6200: the correlation coefficient r of the least-squares line through enough pairs at "
    "least the company processing standard's level), or where its population declares that it "
    "takes the verdicts of another population read by the same instrument on the same medium. "
    "An element held out stays in the tables with the reason, and no sheet, layer or fence draws "
    "it. Each element's state is screening, below screening, marginal where the 95 % interval "
    "of r (Fisher's z) spans the level, borrowed from another population, or too few pairs.",
    "GeoPackage: every sample of each population with each element's value, censoring, detection "
    "limit and fence verdict; the QGIS project draws each mapped element on its sheet's colours.",
)


def _wide(population: Population) -> pd.DataFrame:
    """One row per sample with each element's value, censoring, limit and fence verdict, the
    verdict true, false or missing (written as null) where the run could not judge it."""

    values = population.values
    samples = population.samples.reset_index(drop=True)
    out = samples.assign(
        population=population.name, method=population.method, run_id=population.run_id
    )
    for element in dict.fromkeys(values.element):
        rows = values[values.element == element].drop_duplicates("sample_id").set_index("sample_id")
        for column, key in (("ppm", "value_ppm"), ("censored", "censored"), ("limit_ppm", "limit_ppm"),
                            ("anomalous", "anomalous")):  # fmt: skip
            if key in rows:
                out[f"{element}_{column}"] = out.sample_id.map(rows[key])
    return out


def _layers(c: _Context) -> tuple[list, list]:
    import geopandas as gpd

    crs = f"EPSG:{c.spec.epsg}"
    layers, views = [], []
    for order, population in enumerate(c.populations):
        table = "samples_" + sheet_package.safe_name(population.key.replace("/", "_"), "population")
        wide = _wide(population)
        frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            wide, geometry=gpd.points_from_xy(wide.easting, wide.northing), crs=crs
        )
        styled = []
        for element in c.elements(population):
            scale = element_scale(population, element)
            if scale is None:
                continue
            style = package_outputs.scale_qml(f"{element}_ppm", scale, wide[f"{element}_ppm"])
            styled.append(style)
            views.append(
                package_outputs.View(
                    table=table,
                    title=f"{element} (ppm)",
                    group=population.name,
                    style=style,
                    visible=order == 0 and len(styled) == 1,
                    label="sample_id",
                    label_scale=package_outputs.DETAIL_LABEL_SCALE,
                )  # fmt: skip
            )
        layers.append(
            package_outputs.Layer(
                name=table,
                frame=frame,
                title=f"{population.name}: samples",
                group=population.name,
                style=styled[0] if styled else None,
            )  # fmt: skip
        )
    layers += package_outputs.outline_layers(c.boundary, c.areas, epsg=c.spec.epsg)
    return layers, views


def _tables(c: _Context) -> list:
    summary = []
    for population in c.populations:
        elements = c.elements(population)
        mapped = population.values[population.values.element.isin(elements)]
        reference, blanks = _judged(population, elements)
        summary.append(
            {
                "population": population.name, "method": population.method,
                "run_id": population.run_id, "samples": len(population.samples),
                "elements_mapped": len(elements),
                "elements_fenced": sum(population.fence(e) is not None for e in elements),
                "anomalous_samples": _above(mapped),
                "crm_pass_warn_fail": reference, "blank_pass_fail": blanks,
                "duplicate_samples": _duplicate_samples(population),
            }
        )  # fmt: skip

    def joined(attribute: str) -> pd.DataFrame:
        parts = [
            getattr(population, attribute).assign(population=population.name)
            for population in c.populations
            if len(getattr(population, attribute))
        ]
        return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()

    gates = joined("gate")
    if len(gates):
        gates["state"] = [gate_state(row) for row in gates.to_dict("records")]
    levels = [
        {"population": p.name, "population_key": p.key, "element": element,
         "source": (drawn := drawn_levels(c, p, element)).source, "levels": drawn.words,
         **{f"{name}_ppm": level for name, level in drawn.levels}}
        for p in c.populations
        for element in c.elements(p)
    ]  # fmt: skip
    materials = [
        _by_material(p, c.elements(p)).assign(population=p.name)
        for p in c.populations
        if len(p.controls)
    ]
    return [
        package_outputs.Table("populations", pd.DataFrame(summary)),
        package_outputs.Table("fences", joined("fences")),
        package_outputs.Table("levels_drawn", pd.DataFrame(levels)),
        package_outputs.Table("controls", joined("controls")),
        package_outputs.Table(
            "controls_by_material",
            pd.concat(materials, ignore_index=True) if materials else pd.DataFrame(),
        ),
        package_outputs.Table("duplicates", joined("duplicates")),
        package_outputs.Table("pxrf_vs_laboratory", joined("accuracy")),
        package_outputs.Table("pxrf_element_gate", gates),
        package_outputs.Table("suites_observed", suite_rows(c)),
    ]


# ---- summary ---------------------------------------------------------------------------------
#: A control verdict that judged its result, by what it said. A reference material passes, warns
#: or fails; a blank passes or fails. Every other verdict (not certified, unassessable) judged
#: nothing.
CRM_JUDGED = ("PASS", "WARNING", "FAIL")
BLANK_PASS = ("PASS",)
BLANK_FAIL = ("FAIL",)


def _judged(population: Population, elements: Sequence[str]) -> tuple[str, str]:
    """The population's control results of ``elements`` a rule judged, as the summary counts
    them: reference results passing, warning and failing, and blank results passing and failing
    with how many blank readings they come from (one result per element and reading)."""

    controls = population.controls
    mine = controls[controls.element.isin(elements)] if len(controls) else controls
    judging = mine[mine.judges.astype(bool)] if len(mine) else mine
    crm = judging[judging.kind == "crm"].verdict.astype(str)
    blank = judging[judging.kind == "blank"].verdict.astype(str)
    reference = map_sheets.MISSING
    if crm.isin(CRM_JUDGED).any():
        counts = crm.value_counts()
        reference = " / ".join(f"{int(counts.get(verdict, 0)):,}" for verdict in CRM_JUDGED)
    blanks = map_sheets.MISSING
    if blank.isin(BLANK_PASS + BLANK_FAIL).any():
        readings = mine[mine.kind == "blank"].reading.dropna().nunique()
        blanks = (
            f"{int(blank.isin(BLANK_PASS).sum()):,} / {int(blank.isin(BLANK_FAIL).sum()):,}"
            + (f" ({readings} reading{'s' if readings != 1 else ''})" if readings else "")
        )
    return reference, blanks


def _by_material(population: Population, elements: Sequence[str]) -> pd.DataFrame:
    """Per control material and element of ``elements``: the results a rule judged, how many
    passed, warned and failed, and the median bias of a reference material's readings."""

    controls = population.controls
    if controls.empty:
        return pd.DataFrame(
            columns=[
                "kind",
                "code",
                "element",
                "judged",
                "pass",
                "warning",
                "fail",
                "median_bias_pct",
            ]
        )
    mine = controls[controls.element.isin(elements) & controls.judges.astype(bool)]
    mine = mine[mine.verdict.astype(str).isin(CRM_JUDGED)]
    rows = []
    for (kind, code, element), block in mine.groupby(["kind", "code", "element"], sort=True):
        verdicts = block.verdict.astype(str)
        bias = pd.to_numeric(block.bias_pct, errors="coerce").dropna()
        rows.append(
            {
                "kind": kind, "code": code, "element": element, "judged": len(block),
                "pass": int(verdicts.eq("PASS").sum()),
                "warning": int(verdicts.eq("WARNING").sum()),
                "fail": int(verdicts.eq("FAIL").sum()),
                "median_bias_pct": float(bias.median()) if len(bias) else None,
            }
        )  # fmt: skip
    return pd.DataFrame(rows)


def _above(values: pd.DataFrame) -> int:
    """How many samples have a result their fence judged above it."""

    return int(values[values.anomalous.eq(True).fillna(False).to_numpy(bool)].sample_id.nunique())


def _duplicate_samples(population: Population) -> int:
    """How many duplicate samples were paired with their originals, whatever their elements."""

    pairs = population.duplicates[["original_id", "duplicate_id"]].dropna()
    return len(pairs.drop_duplicates())


def _summary_sheet(c: _Context):
    figure = map_sheets.new_sheet()
    map_sheets.titles(
        figure, c.spec.project, "populations and fences", place="Surface geochemistry"
    )
    rows: list[tuple[str, ...]] = [
        ("Population", "Method", "Samples", "Elements", "Fences", "Anomalous",
         "Reference results pass/warn/fail", "Blank results pass/fail", "Duplicates")
    ]  # fmt: skip
    for population in c.populations:
        elements = c.elements(population)
        fenced = [element for element in elements if population.fence(element) is not None]
        mapped = population.values[population.values.element.isin(elements)]
        anomalous = _above(mapped)
        reference, blanks = _judged(population, elements)
        duplicates = _duplicate_samples(population)
        rows.append(
            (
                population.name,
                population.method,
                f"{len(population.samples):,}",
                str(len(elements)),
                str(len(fenced)),
                f"{anomalous:,}",
                reference,
                blanks,
                f"{duplicates:,}" if duplicates else map_sheets.MISSING,
            )
        )
    widths = (0.23, 0.2, 0.055, 0.06, 0.05, 0.065, 0.12, 0.09, 0.065)
    bottom = sheet_tables.table(figure, rows, x=0.04, y=0.86, widths=widths, size=7.0)
    notes = [
        "A population is one instrument calibration or one laboratory programme on one medium; "
        "each has its own colour stretch and fence, and none is pooled with another.",
        "A fence is the Tukey upper fence of the population's logarithmic values (results below "
        "detection enter as their limits where the run kept them); a sample above it is "
        "anomalous. The levels each element is drawn against follow on the next sheet.",
        "Reference and blank columns count, over the mapped elements only, the control results a "
        "rule judged, one per element and reading: a laboratory reference material passes, warns "
        "or fails against its certified window and a pXRF one passes within 20 % of its certified "
        "value (US EPA Method 6200); a blank passes below both what its material may hold and "
        "three times the detection limit. Results with no certified value for the element judge "
        "nothing and are not counted.",
    ]
    notes += [
        f"Held out of the fences and maps of {population.name} by the laboratory gate (kept in "
        f"the tables): {held_out_note(population, held)}."
        for population in c.populations
        if (held := c.held_out(population))
    ]
    map_sheets.wrapped(figure, notes, x=0.04, y=bottom - 0.03, width=210, bottom=0.06, size=7.2)
    return figure


# ---- pXRF against the laboratory -------------------------------------------------------------
#: The pXRF-against-laboratory table's type and its columns' widths, as shares of the sheet's
#: width, and the height it may take above its notes, as a share of the sheet's: what 36 rows
#: of one line take under a heading of one.
ACCURACY_SIZE = 6.4
ACCURACY_WIDTHS = (0.16, 0.14, 0.05, 0.065, 0.045, 0.065, 0.07, 0.085, 0.085, 0.07, 0.1)
ACCURACY_ROOM = sheet_tables.table_line(ACCURACY_SIZE) * (1 + sheet_tables.HEADING_GAP + 36)


def _accuracy_blocks(c: _Context) -> list[list[tuple[str, ...]]]:
    """The table rows of each laboratory and pXRF population compared, in the package's element
    order."""

    # A pXRF population and a laboratory one may share an id (both "urtiin_gol"), so the names
    # are looked up among the laboratory populations alone.
    names = {
        population.key.split("/", 1)[1]: population.name
        for population in c.populations
        if population.key.startswith("assay/")
    }
    order = {element: index for index, element in enumerate(c.spec.elements)}

    def share(value) -> str:
        number = finite_float(value)
        return map_sheets.MISSING if np.isnan(number) else f"{number:.0%}"

    def ratio(value) -> str:
        number = finite_float(value)
        return map_sheets.MISSING if np.isnan(number) else f"{number:.2f}"

    def fit(row) -> str:
        number = finite_float(row.get("r"))
        if np.isnan(number):
            return map_sheets.MISSING
        # A run made before the interval was recorded has no such column, and marks nothing.
        marginal = str(row.get("marginal")).strip().casefold() == "true"
        return (
            f"{number:.2f}"
            + (MARGINAL_MARK if marginal else "")
            + (" (log)" if row.get("regression_scale") == "log10" else "")
        )

    blocks = []
    for population in c.populations:
        if population.accuracy.empty:
            continue
        states = (
            {str(row["element"]): gate_state(row) for row in population.gate.to_dict("records")}
            if len(population.gate)
            else {}
        )
        for laboratory, block in population.accuracy.groupby("laboratory_population", sort=False):
            block = block[block.element.isin(order)]
            block = block.sort_values(
                "element", key=lambda column: column.map(order), kind="stable"
            )
            rows: list[tuple[str, ...]] = [
                (
                    names.get(str(laboratory), str(laboratory)),
                    population.name,
                    str(row["element"]),
                    row["method"] if isinstance(row.get("method"), str) else map_sheets.MISSING,
                    str(int(row["pairs"])),
                    ratio(row.get("pxrf_over_laboratory")),
                    share(row.get("within_window")),
                    share(row.get("within_window_after_factor")),
                    ratio(row.get("rank_correlation")),
                    fit(row),
                    states.get(str(row["element"]), map_sheets.MISSING),
                )
                for row in block.to_dict("records")
            ]
            if rows:
                blocks.append(rows)
    return blocks


def _accuracy_header() -> tuple[str, ...]:
    from mining_pipeline.core.geochemistry.pxrf_accuracy import WINDOW

    return (
        "Laboratory population", "pXRF population", "Element", "Method", "Pairs", "pXRF / lab",
        f"Within {WINDOW:.0%}", "After one factor", "Rank agreement", "r", "Gate state",
    )  # fmt: skip


def _accuracy_height(header: tuple[str, ...], rows: Sequence[tuple[str, ...]]) -> float:
    return sheet_tables.table_height([header, *_spanned(rows)], size=ACCURACY_SIZE)


def _accuracy_pages(c: _Context) -> list[list[tuple[str, ...]]]:
    """The comparison's rows, as ``sheet_tables.table_rows`` sets them, split into sheets of at
    most :data:`ACCURACY_ROOM` each, a pair of populations starting a sheet of its own where it
    would fit there whole but not on the sheet before."""

    header, *rows = sheet_tables.table_rows(
        [_accuracy_header(), *(row for block in _accuracy_blocks(c) for row in block)],
        widths=ACCURACY_WIDTHS, size=ACCURACY_SIZE,
    )  # fmt: skip
    pages: list[list[tuple[str, ...]]] = [[]]
    for _names, run in itertools.groupby(rows, key=lambda row: row[:2]):
        block = list(run)
        if (
            pages[-1]
            and _accuracy_height(header, [*pages[-1], *block]) > ACCURACY_ROOM
            and _accuracy_height(header, block) <= ACCURACY_ROOM
        ):
            pages.append([])
        for row in block:
            if pages[-1] and _accuracy_height(header, [*pages[-1], row]) > ACCURACY_ROOM:
                pages.append([])
            pages[-1].append(row)
    return [page for page in pages if page]


def _spanned(rows: Sequence[tuple[str, ...]]) -> list[tuple[str, ...]]:
    """``rows`` with the two population names a run of them shares written once, down the run:
    each name's lines one to a row from the run's first, as a cell merged across the run would
    be, so the names stand whole without making every row as tall as them. ``rows`` are set
    by ``sheet_tables.table_rows``."""

    out: list[tuple[str, ...]] = []
    for _names, run in itertools.groupby(rows, key=lambda row: row[:2]):
        block = list(run)
        names = [cell.split("\n") for cell in block[0][:2]]
        for index, row in enumerate(block):
            if index == len(block) - 1:
                cells = ["\n".join(lines[index:]) for lines in names]
            else:
                cells = [lines[index] if index < len(lines) else "" for lines in names]
            out.append((*cells, *row[2:]))
    return out


def _accuracy_sheet(c: _Context, rows: Sequence[tuple[str, ...]]):
    """Each laboratory population against the pXRF populations that read the same samples."""

    from mining_pipeline.core.geochemistry.pxrf_accuracy import WINDOW

    figure = map_sheets.new_sheet()
    map_sheets.titles(
        figure, c.spec.project, "the same samples", place="pXRF against the laboratory"
    )
    bottom = sheet_tables.table(
        figure, [_accuracy_header(), *_spanned(rows)], x=0.04, y=0.86, widths=ACCURACY_WIDTHS,
        size=ACCURACY_SIZE,
    )  # fmt: skip
    notes = [
        "Pairs are samples that both the field pXRF and the laboratory measured, element by "
        "element and laboratory method; a result below detection or beyond the method's range on "
        "either side carries no value to compare. pXRF / lab is the median ratio of the pXRF "
        "reading to the laboratory result.",
        f"Within {WINDOW:.0%}: the share of pairs whose pXRF reading lies within {WINDOW:.0%} of "
        "the laboratory result, the window US EPA Method 6200 sets for pXRF calibration checks. "
        "After one factor: the same share once each pair is divided by the median ratio of the "
        "other pairs, what a single correction factor per population achieves on a sample it was "
        "not fitted to. Rank agreement is the Spearman correlation: whether the pXRF orders the "
        "samples as the laboratory does.",
        gate_note(c),
    ]
    map_sheets.wrapped(figure, notes, x=0.04, y=bottom - 0.02, width=215, bottom=0.06, size=6.8)
    return figure


# ---- maps ------------------------------------------------------------------------------------
def _plan_sheet(c: _Context):
    from matplotlib.lines import Line2D

    every = pd.concat([population.samples for population in c.populations], ignore_index=True)
    page = package_page(c, "every sample", every, place="Surface geochemistry")
    handles: list[Any] = []
    for population in c.populations:
        samples = population.samples
        colour = c.colours[population.key]
        page.axes.plot(samples.easting, samples.northing, "o", ms=2.6, mfc=colour, mec="white",
                       mew=0.3, zorder=5)  # fmt: skip
        handles.append(
            Line2D(
                [],
                [],
                marker="o",
                ls="",
                mfc=colour,
                mec="white",
                label=textwrap.fill(f"{population.name} ({len(samples)})", PLAN_KEY_WIDTH)
                + "\n"
                + textwrap.fill(population.method, PLAN_KEY_WIDTH),
            )  # fmt: skip
        )
    sheet_package.side_column(page, key=handles)
    return page.figure


# ---- quality control -------------------------------------------------------------------------
def _quality_sheet(c: _Context, population: Population):
    """A population's reference materials of the mapped elements beside its duplicate pairs.

    The bias axis spans the bulk of the readings; a reading beyond it is drawn as an arrow at
    the edge with its value, so no failure leaves the sheet. A control that judges nothing is
    drawn hollow. Field duplicates and laboratory replicates take their own markers, and a pair
    the run could not compare is not drawn.
    """

    from matplotlib.lines import Line2D

    figure = map_sheets.new_sheet()
    map_sheets.titles(
        figure, c.spec.project, f"controls and duplicates ({population.method})",
        place=population.name,
    )  # fmt: skip
    mapped = set(c.elements(population))
    controls = population.controls
    crm = controls[
        (controls.kind == "crm") & controls.bias_pct.notna() & controls.element.isin(mapped)
    ]
    left = figure.add_axes((0.07, 0.47, 0.4, 0.36))
    if len(crm):
        elements = list(dict.fromkeys(e for e in c.spec.elements if e in set(crm.element)))
        position = {element: index for index, element in enumerate(elements)}
        bias = crm.bias_pct.astype(float).to_numpy()
        limit = max(float(np.nanpercentile(np.abs(bias), 98)) * 1.15, 10.0)
        jitter = np.linspace(-0.25, 0.25, 5)
        readings = zip(
            crm.element.astype(str), bias, crm.verdict.astype(str), crm.judges.astype(bool),
            strict=True,
        )  # fmt: skip
        for index, (element, value, verdict, judges) in enumerate(readings):
            x = position[element] + jitter[index % len(jitter)]
            colour = VERDICT_COLOURS.get(verdict, "#bbbbbb")
            face = colour if judges else "none"
            if abs(value) <= limit:
                left.plot(x, value, "o", ms=4, mfc=face, mec=colour if not judges else "white",
                          mew=0.6)  # fmt: skip
                continue
            edge = limit if value > 0 else -limit
            left.plot(x, edge * 0.97, "^" if value > 0 else "v", ms=5, mfc=face, mec=colour,
                      mew=0.6)  # fmt: skip
            left.text(x, edge * 0.9, f"{value:+.0f}%", fontsize=5.5, ha="center",
                      va="top" if value > 0 else "bottom", color=colour)  # fmt: skip
        left.axhline(0.0, color="black", lw=0.8)
        left.set_xticks(range(len(elements)))
        left.set_xticklabels(elements, fontsize=7.5)
        left.set_ylim(-limit, limit)
    left.set_ylabel("reference material: reading against certified value (%)", fontsize=7.5)
    left.tick_params(labelsize=7)
    left.set_title(
        "Reference materials of the mapped elements, by their verdict", fontsize=8.5, loc="left"
    )
    handles = [
        Line2D([], [], marker="o", ls="", mfc=colour, mec="white", label=verdict.lower())
        for verdict, colour in VERDICT_COLOURS.items()
    ]
    handles += [
        Line2D([], [], marker="o", ls="", mfc="none", mec="#777777", label="judges nothing"),
        Line2D([], [], marker="^", ls="", mfc="#777777", mec="#777777", label="beyond the axis"),
    ]
    left.legend(handles=handles, fontsize=6.8, loc="upper right", frameon=False)

    right = figure.add_axes((0.58, 0.47, 0.36, 0.36))
    pairs = population.duplicates.dropna(subset=["original_ppm", "duplicate_ppm"])
    pairs = pairs[
        (pairs.original_ppm > 0)
        & (pairs.duplicate_ppm > 0)
        & pairs.element.isin(mapped)
        & pairs.verdict.astype(str).ne("NOT_COMPARABLE")
    ]
    markers = {"field_duplicate": "o", "laboratory_replicate": "s"}
    if len(pairs):
        names = list(dict.fromkeys(e for e in c.spec.elements if e in set(pairs.element)))
        colours = dict(zip(names, color_ramps.categorical_colours(len(names)), strict=True))
        for (kind, element), group in pairs.groupby(["comparison_kind", "element"], sort=False):
            right.plot(group.original_ppm, group.duplicate_ppm, markers.get(str(kind), "D"), ms=3.5,
                       mfc=colours[str(element)], mec="white", mew=0.3)  # fmt: skip
        low = float(min(pairs.original_ppm.min(), pairs.duplicate_ppm.min())) / 1.5
        high = float(max(pairs.original_ppm.max(), pairs.duplicate_ppm.max())) * 1.5
        span = np.geomspace(low, high, 50)
        right.plot(span, span, color="black", lw=0.8)
        for factor in (1.5, 1 / 1.5):
            right.plot(span, span * factor, color="#777777", lw=0.6, ls=":")
        right.set_xscale("log")
        right.set_yscale("log")
        right.set_xlim(low, high)
        right.set_ylim(low, high)
        legend = [
            Line2D([], [], marker="o", ls="", mfc=colour, mec="white", label=name)
            for name, colour in colours.items()
        ]
        legend += [
            Line2D(
                [],
                [],
                marker=markers.get(str(kind), "D"),
                ls="",
                mfc="#999999",
                mec="white",
                label=str(kind).replace("_", " "),
            )  # fmt: skip
            for kind in dict.fromkeys(pairs.comparison_kind)
        ]
        right.legend(handles=legend, fontsize=6.5, ncol=2, loc="upper left", frameon=False)
    right.set_xlabel("original (ppm)", fontsize=7.5)
    right.set_ylabel("duplicate (ppm)", fontsize=7.5)
    right.tick_params(labelsize=7)
    samples = len(pairs[["original_id", "duplicate_id"]].drop_duplicates()) if len(pairs) else 0
    right.set_title(
        f"Duplicates: {samples} pairs ({len(pairs)} results); 1:1 line, dotted x1.5",
        fontsize=8.5,
        loc="left",
    )
    _material_tables(figure, _by_material(population, c.elements(population)),
                     [e for e in c.spec.elements if e in mapped])  # fmt: skip
    return figure


def _material_tables(figure, table: pd.DataFrame, elements: Sequence[str]) -> None:
    """Each control material's results of the mapped elements: passed of judged, with a
    reference material's median bias."""

    if table.empty:
        figure.text(0.07, 0.38, "No control result of a mapped element was judged.", fontsize=7.5)
        return
    shown = [e for e in elements if e in set(table.element)]
    keyed = {(row["kind"], row["code"], row["element"]): row for row in table.to_dict("records")}
    rows: list[tuple[str, ...]] = [("Material", *shown)]
    for (kind, code), _ in table.groupby(["kind", "code"], sort=True):
        cells = []
        for element in shown:
            item = keyed.get((kind, code, element))
            if item is None:
                cells.append("")
                continue
            bias = finite_float(item["median_bias_pct"])
            cells.append(f"{int(item['pass'])}/{int(item['judged'])}"
                         + ("" if np.isnan(bias) else f", {bias:+.0f}%"))  # fmt: skip
        rows.append((f"{'reference' if kind == 'crm' else 'blank'} {code}", *cells))
    column = min(0.1, 0.72 / max(len(shown), 1))
    bottom = sheet_tables.table(figure, rows, x=0.07, y=0.39, widths=(0.16, *([column] * len(shown))),
                                size=6.6)  # fmt: skip
    figure.text(
        0.07, bottom - 0.02,
        "Each cell: results passing of those judged, one per reading, and a reference "
        "material's median bias against its certified value.",
        fontsize=6.6,
    )  # fmt: skip
