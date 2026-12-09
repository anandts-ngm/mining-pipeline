"""The geochemistry package: A4 sheets of finished surface geochemistry runs, one PNG per sheet and
one PDF of them all.

The sheets draw what a sealed ``pxrf.process`` run and a sealed ``assays.process`` run wrote, with
the shared colour standard as it is now: a summary of every population with its fences, a plan
of every sample, each population's elements as maps, one element to a map page
(``sheet_package.map_page``) in the package's order of elements, and each population's controls
and duplicates, given a zonation run its zonation section (``products.geochemistry_zonation``), and
closing with its Table 1 (``products.table1``) and the Methods and Sources sheets every package
ends with. Beside the sheets lie the package's standard outputs (``products.package_outputs``): every sample of each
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
from collections.abc import Callable, Sequence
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

__all__ = [
    "FOLDER",
    "AreaOutline",
    "PackageSpec",
    "Population",
    "read_assay_run",
    "read_pxrf_run",
    "reader_name",
    "write_package",
]

FOLDER = "package"
VERDICT_COLOURS = {"PASS": "#4d4d4d", "WARNING": "#f28e2b", "FAIL": "#d62728"}
#: Characters on a line of the plan sheet's key: the key stands in the map page's side column,
#: so a population's name and method are wrapped to stay clear of the north arrow beside it.
PLAN_KEY_WIDTH = 34


AreaOutline = sheet_package.AreaOutline


def reader_name(name: str, method: str, medium: str = "soil") -> str:
    """A population as a reader's page names it, from what its run records: its run's ``name``,
    with its ``medium`` and the kind of its ``method`` (``pXRF``, ``laboratory``) added where
    the name does not say them. Never its key (``assay/soil_2025``).

    A pXRF run names a population by its area alone (``Urtiin Gol``), the same words as the
    laboratory soils of that area, so it reads ``Urtiin Gol soil, pXRF``, and Nudengiin Khar's
    ``Soil (Olympus Vanta, Geochem 3-beam)`` takes only the method. A laboratory run's name
    already gives the laboratory and its methods in brackets (``Urtiin Gol soil (SGS IC40A,
    IC40M and FAE303)``), which say how it was read, so it is kept whole."""

    words = name.casefold()
    kind = method.split("(", 1)[0].strip() or "laboratory"
    said = kind.casefold() in words or (kind == "laboratory" and "(" in name)
    return (
        name + ("" if medium.casefold() in words else f" {medium}") + ("" if said else f", {kind}")
    )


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
    detection), ``censored``, ``limit_ppm`` and ``anomalous``. ``fences`` gives each element's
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
                _pxrf_crm(crm[crm.population == population]) if len(crm) else pd.DataFrame(),
                _pxrf_blanks(blanks[blanks.population == population])
                if len(blanks)
                else pd.DataFrame(),
            ],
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
            )
        )
    return populations


#: Why an element of a pXRF run that records no laboratory gate is held out.
NO_GATE = (
    "the run records no laboratory gate (it was made before pXRF elements were judged against "
    "the laboratory); run pxrf.process again"
)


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
                        "anomalous": _flag(rows.anomalous) & ~censored,
                    }
                ).reset_index(drop=True),
                fences=_fences(fences[fences.population == population]),
                controls=_controls(
                    mine.rename(columns={"value_ppm": "measured_ppm"}) if len(mine) else mine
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


def _pxrf_crm(frame: pd.DataFrame) -> pd.DataFrame:
    # Every pXRF reference reading is judged against its certificate where it has one.
    return frame.assign(kind="crm", judges=True).rename(columns={"value_ppm": "measured_ppm"})


def _pxrf_blanks(frame: pd.DataFrame) -> pd.DataFrame:
    return frame.assign(kind="blank", judges=True).rename(
        columns={"mean_detected_ppm": "measured_ppm", "certified_ceiling_ppm": "certified_ppm"}
    )


def _fences(frame: pd.DataFrame) -> pd.DataFrame:
    columns = ["element", "method", "threshold_ppm", "reason"]
    if frame.empty:
        return pd.DataFrame(columns=columns)
    return frame.reindex(columns=columns).reset_index(drop=True)


def _controls(frame: pd.DataFrame) -> pd.DataFrame:
    columns = [
        "kind", "code", "element", "measured_ppm", "certified_ppm", "bias_pct", "verdict", "judges"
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
    group ``Geology`` drawn so too. Returns the package's facts, also written beside
    it.
    """

    if not populations:
        raise ValueError("a geochemistry package needs at least one population")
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
    )
    makers: list[tuple[str, Callable[[], Any]]] = [
        ("Summary", lambda: _summary_sheet(context)),
        ("Plan", lambda: _plan_sheet(context)),
    ]
    for page, rows in enumerate(_accuracy_pages(context), start=1):
        makers.append(
            (
                "pXRF_vs_Laboratory" if page == 1 else f"pXRF_vs_Laboratory_{page}",
                lambda rows=rows: _accuracy_sheet(context, rows),
            )
        )
    for population in context.populations:
        stem = sheet_package.safe_name(population.key.replace("/", "_"), "Population")
        for element in context.elements(population):
            makers.append(
                (
                    f"{stem}_{element}",
                    lambda population=population, element=element: _element_sheet(
                        context, population, element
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
    "Element maps: one element of a population to a page, in the order the package's "
    "specification lists its elements; detected results coloured on the geochemistry palette "
    "over the population's own detected values; results below detection as hollow grey marks; a "
    "sample above the population's fence drawn larger and outlined. A fence is the Tukey upper "
    "fence of the population's logarithmic values.",
    "Controls: reference materials pass, warn or fail against their certified windows and blanks "
    "against what their material may hold, as the runs judged them; duplicates as the runs paired "
    "them. pXRF against the laboratory: the comparison the pXRF run measured between its "
    "populations and the laboratory results of the same samples.",
    "Laboratory gate: a pXRF element is fenced and mapped only where the pXRF run's comparison "
    "with the laboratory results of the same samples supports it as screening-level data (US EPA "
    "Method 6200: the correlation coefficient r of the least-squares line through enough pairs at "
    "least the company processing standard's level), or where its population declares that it "
    "takes the verdicts of another population read by the same instrument on the same medium. "
    "An element held out stays in the tables with the reason, and no sheet, layer or fence draws "
    "it.",
    "GeoPackage: every sample of each population with each element's value, censoring, detection "
    "limit and fence verdict; the QGIS project draws each mapped element on its sheet's colours.",
)


def element_scale(population: Population, element: str) -> color_ramps.ColorScale | None:
    """The colours an element of a population is drawn on: the geochemistry palette over the
    population's detected values, or ``None`` where none is detected."""

    rows = population.values[population.values.element == element]
    detected = rows[~rows.censored & rows.value_ppm.notna()].value_ppm.to_numpy(float)
    if not len(detected):
        return None
    return color_ramps.resolve_scale(
        color_ramps.quantity_style("concentration_ppm", unit="ppm"), detected
    )


def _wide(population: Population) -> pd.DataFrame:
    """One row per sample with each element's value, censoring, limit and fence verdict."""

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
        reference, blanks = _judged(population)
        summary.append(
            {
                "population": population.name, "method": population.method,
                "run_id": population.run_id, "samples": len(population.samples),
                "elements_mapped": len(elements),
                "elements_fenced": sum(population.fence(e) is not None for e in elements),
                "anomalous_samples": int(mapped[mapped.anomalous].sample_id.nunique()),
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

    return [
        package_outputs.Table("populations", pd.DataFrame(summary)),
        package_outputs.Table("fences", joined("fences")),
        package_outputs.Table("controls", joined("controls")),
        package_outputs.Table("duplicates", joined("duplicates")),
        package_outputs.Table("pxrf_vs_laboratory", joined("accuracy")),
        package_outputs.Table("pxrf_element_gate", joined("gate")),
    ]


# ---- summary ---------------------------------------------------------------------------------
#: A control verdict that judged its result, by what it said. A reference material passes, warns
#: or fails; a blank passes where it read within what its material may hold or below detection.
#: Every other verdict (no certificate, not certified, unassessable) judged nothing.
CRM_JUDGED = ("PASS", "WARNING", "FAIL")
BLANK_PASS = ("PASS", "WITHIN", "NON_DETECT")
BLANK_FAIL = ("FAIL", "ABOVE_CERTIFIED")


def _judged(population: Population) -> tuple[str, str]:
    controls = population.controls
    judging = controls[controls.judges.astype(bool)] if len(controls) else controls
    crm = judging[judging.kind == "crm"].verdict.astype(str)
    blank = judging[judging.kind == "blank"].verdict.astype(str)
    reference = map_sheets.MISSING
    if crm.isin(CRM_JUDGED).any():
        counts = crm.value_counts()
        reference = " / ".join(f"{int(counts.get(verdict, 0)):,}" for verdict in CRM_JUDGED)
    blanks = map_sheets.MISSING
    if blank.isin(BLANK_PASS + BLANK_FAIL).any():
        blanks = f"{int(blank.isin(BLANK_PASS).sum()):,} / {int(blank.isin(BLANK_FAIL).sum()):,}"
    return reference, blanks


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
         "CRM pass/warn/fail", "Blank pass/fail", "Duplicates")
    ]  # fmt: skip
    for population in c.populations:
        elements = c.elements(population)
        fenced = [element for element in elements if population.fence(element) is not None]
        mapped = population.values[population.values.element.isin(elements)]
        anomalous = mapped[mapped.anomalous].sample_id.nunique()
        reference, blanks = _judged(population)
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
    elements = [
        element
        for element in c.spec.elements
        if any(element in set(population.values.element) for population in c.populations)
    ]
    fence_rows: list[tuple[str, ...]] = [("Fence (ppm)", *elements)]
    for population in c.populations:
        held = set(population.values.element)
        fence_rows.append(
            (
                population.name,
                *(
                    map_sheets.format_value(population.fence(element)) if element in held else ""
                    for element in elements
                ),
            )
        )
    column = min(0.065, 0.66 / max(len(elements), 1))
    bottom = sheet_tables.table(
        figure, fence_rows, x=0.04, y=bottom - 0.04, widths=(0.25, *([column] * len(elements))),
        size=7.0,
    )  # fmt: skip
    notes = [
        "A population is one instrument calibration or one laboratory programme on one medium; "
        "each has its own colour stretch and fence, and none is pooled with another.",
        "A fence is the Tukey upper fence of the population's logarithmic values (results below "
        "detection enter as their limits where the run kept them); a sample above it is "
        "anomalous. '-' marks an element the run drew no fence for, the reason being in its "
        "fence table.",
        "Reference and blank columns count the control results a rule judged: a reference "
        "material passes, warns or fails against its certified window, a blank passes within what "
        "its material may hold or below detection. Results with no certified value for the element "
        "judge nothing and are not counted.",
    ]
    notes += [
        f"Held out of the fences and maps of {population.name} by the laboratory gate (kept in "
        f"the tables): {_held_out_note(population, held)}."
        for population in c.populations
        if (held := c.held_out(population))
    ]
    map_sheets.wrapped(figure, notes, x=0.04, y=bottom - 0.03, width=210, bottom=0.06, size=7.2)
    return figure


def _held_out_note(population: Population, held: dict[str, str]) -> str:
    """Each held-out element with the evidence against it, briefly; the reasons in full are in
    the run's gate table."""

    gate = population.gate.set_index("element") if len(population.gate) else pd.DataFrame()
    parts = []
    for element, reason in held.items():
        row = gate.loc[element] if element in gate.index else pd.Series(dtype=object)
        r, pairs = finite_float(row.get("r")), finite_float(row.get("pairs"))
        source = row.get("borrowed_from")
        taken = f" of {source}" if isinstance(source, str) and source else ""
        if not np.isnan(r):
            parts.append(f"{element} r {r:.2f} on {pairs:.0f} pairs{taken}")
        elif not np.isnan(pairs) and pairs > 0:
            parts.append(f"{element} {pairs:.0f} pairs")
        elif reason == NO_GATE:
            parts.append(f"{element} not judged (the run predates the gate)")
        else:
            parts.append(f"{element} no laboratory pair")
    return "; ".join(parts)


# ---- pXRF against the laboratory -------------------------------------------------------------
#: The pXRF-against-laboratory table's type and its columns' widths, as shares of the sheet's
#: width, and the height it may take above its notes, as a share of the sheet's: what 36 rows
#: of one line take under a heading of one.
ACCURACY_SIZE = 6.4
ACCURACY_WIDTHS = (0.18, 0.16, 0.05, 0.065, 0.045, 0.065, 0.07, 0.085, 0.085, 0.07, 0.06)
ACCURACY_ROOM = sheet_tables.table_line(ACCURACY_SIZE) * (1 + sheet_tables.HEADING_GAP + 36)
#: What follows an r whose confidence interval spans the gate's level (the run's ``marginal``).
MARGINAL_MARK = "*"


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
        held = population.excluded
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
                    "held out" if str(row["element"]) in held else "used",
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
        f"Within {WINDOW:.0%}", "After one factor", "Rank agreement", "r", "Element",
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
        _gate_note(c),
    ]
    map_sheets.wrapped(figure, notes, x=0.04, y=bottom - 0.02, width=215, bottom=0.06, size=6.8)
    return figure


def _gate_note(c: _Context) -> str:
    """The laboratory gate as the pXRF run applied it."""

    rule = next((g["rule"] for p in c.populations if (g := p.record.get("laboratory_gate"))), None)
    if not rule:
        return "Element: whether the pXRF run uses the element (no laboratory gate is recorded)."
    return (
        "r: the correlation coefficient of the least-squares line through the pairs, fitted to "
        f"logarithms ('log') where the laboratory results span more than "
        f"{float(rule['log_transform_span']):g} times (US EPA Method 6200, section 9.7). "
        "Element: the element is used, fenced and mapped, as screening-level data, only where a "
        f"comparison with at least {int(rule['minimum_pairs'])} pairs judges it and every such "
        f"comparison reaches r {float(rule['minimum_r']):g}; otherwise it is held out (the "
        "laboratory gate of the company processing standard). Definitive level is not claimed: "
        "the equivalence test Method 6200 asks for it is not run. "
        f"{MARGINAL_MARK} marks an r whose 95 % confidence interval (Fisher's z transform) spans "
        "that level: the pairs do not settle which side of it the element lies on, and the run's "
        "gate table gives the interval."
    )


# ---- maps ------------------------------------------------------------------------------------
def _frame(c: _Context, samples: pd.DataFrame) -> tuple[float, float, float, float]:
    """The samples' extent widened by the plan margin and by 6 % of its longer side (room for
    the scale bar), at the shape of a map page's map."""

    margin = c.spec.plan_margin_m
    xs, ys = samples.easting.to_numpy(float), samples.northing.to_numpy(float)
    frame = (xs.min() - margin, xs.max() + margin, ys.min() - margin, ys.max() + margin)
    return sheet_package.to_panel(sheet_package.padded(frame, 0.06), sheet_package.MAP_RECT)


def _page(
    c: _Context, title: str, samples: pd.DataFrame, *, place: str | None = None
) -> sheet_package.MapPage:
    """A map page of the package over ``samples`` titled ``title`` for ``place``
    (``map_sheets.sheet_title``): on the hillshade and the satellite background, with the
    geology's contacts, the licence and the areas."""

    frame = _frame(c, samples)
    return sheet_package.map_page(
        c.spec.project, title, frame, epsg=c.spec.epsg, place=place, relief=c.shade(frame),
        boundary=c.boundary, areas=c.areas, geology=geology_map.for_sheet(c.geology),
        geology_fill=False,
    )  # fmt: skip


def _plan_sheet(c: _Context):
    from matplotlib.lines import Line2D

    every = pd.concat([population.samples for population in c.populations], ignore_index=True)
    page = _page(c, "every sample", every, place="Surface geochemistry")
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


#: What an element's page says where the run screens against no fence, by a phrase of the run's
#: reason (its fence table gives the reason in full).
NO_FENCE_WORDS = (
    ("at or above the observed maximum", "fence above every result"),
    ("below detection", "no fence: quartiles below detection"),
)


def _fence_words(population: Population, element: str) -> str:
    """An element's fence as its page gives it: its value, "fence by method" where each method
    has its own (each result is then screened against its method's), or, where the run screens
    against none, why in a few words (:data:`NO_FENCE_WORDS`), else "no fence"."""

    fence = population.fence(element)
    if fence is not None:
        return f"fence {map_sheets.format_value(fence)}"
    rows = population.fences[population.fences.element == element]
    if rows.threshold_ppm.notna().any():
        return "fence by method"
    reasons = rows.reason.dropna().astype(str).tolist() if "reason" in rows else []
    for phrase, words in NO_FENCE_WORDS:
        if any(phrase in reason for reason in reasons):
            return words
    return "no fence"


#: The marks of an element's map, in points: a result below detection (a hollow circle's
#: diameter and line), a detected result and one above the fence (a filled circle's area, as
#: matplotlib's scatter sizes it, and the fence's outline).
BELOW_MS, BELOW_MEW = 3.0, 0.5
DETECTED_S, ABOVE_S, ABOVE_EDGE = 11.0, 26.0, 0.7


def _element_words(population: Population, element: str, detected: int, below: int,
                   above: int | None) -> list[str]:  # fmt: skip
    """What an element's page says beside its colour bar: its fence, or why it has none, with
    how many results lie above it, and the results detected and below detection."""

    fence = _fence_words(population, element)
    fence = fence[0].upper() + fence[1:]
    return [
        f"{fence} ppm" + (f", {above} above." if above is not None else ".")
        if population.fence(element) is not None
        else f"{fence}.",
        f"{detected} detected, {below} below detection.",
    ]


def _element_sheet(c: _Context, population: Population, element: str):
    """One element of a population on a map page: its detected results coloured by value, those
    above the fence larger and outlined, those below detection hollow, the fence and the counts
    beside the colour bar. Where every detected result reads one value (Nudengiin Khar's 2025
    soil Ag: one result of 798), a bar from that value to itself would label every tick alike,
    so the page draws none and gives the value in words."""

    page = _page(c, f"{element}, {population.method}", population.samples, place=population.name)
    axes = page.axes
    rows = population.values[population.values.element == element]
    detected = rows[~rows.censored & rows.value_ppm.notna()]
    below = rows[rows.censored]
    axes.plot(below.easting, below.northing, "o", ms=BELOW_MS, mfc="none",
              mec=map_sheets.BELOW_DETECTION, mew=BELOW_MEW, zorder=5)  # fmt: skip
    scale = element_scale(population, element)
    above = None
    if scale is not None:
        order = detected.sort_values("value_ppm")
        rgba = color_ramps.colourize(order.value_ppm.to_numpy(float), scale) / 255.0
        high = order.anomalous.to_numpy(bool)
        axes.scatter(order.easting, order.northing, s=np.where(high, ABOVE_S, DETECTED_S), c=rgba,
                     edgecolors=np.where(high, "black", "none"), linewidths=ABOVE_EDGE,
                     zorder=6)  # fmt: skip
        above = int(high.sum())
    values = np.unique(detected.value_ppm.to_numpy(float))
    stretch = []
    if scale is not None and len(values) > 1:
        stretch = [f"Stretch: {scale.limits_basis}."]
    elif len(values) == 1:
        stretch = [
            f"{'The detected result reads' if len(detected) == 1 else 'Every detected result reads'}"
            f" {map_sheets.format_value(values[0])} ppm, so no colour bar is drawn."
        ]
    sheet_package.side_column(
        page,
        colour_scale=scale if len(values) > 1 else None,
        scale_title=f"{element} (ppm)",
        scale_notes=[
            *_element_words(population, element, len(detected), len(below), above),
            *stretch,
        ],
        key=_symbol_handles(
            detected=bool(len(detected)), above=bool(above), below=bool(len(below))
        ),
    )
    return page.figure


def _symbol_handles(*, detected: bool, above: bool, below: bool) -> list:
    """The key's entries of the marks an element's map draws."""

    from matplotlib.lines import Line2D

    handles = []
    if detected:
        handles.append(
            Line2D(
                [],
                [],
                marker="o",
                ls="",
                ms=2 * (DETECTED_S / np.pi) ** 0.5,
                mfc="#fd8d3c",
                mec="none",
                label="Detected, coloured by value",
            )
        )
    if above:
        handles.append(
            Line2D(
                [],
                [],
                marker="o",
                ls="",
                ms=2 * (ABOVE_S / np.pi) ** 0.5,
                mfc="#fd8d3c",
                mec="black",
                mew=ABOVE_EDGE,
                label="Above the fence",
            )
        )
    if below:
        handles.append(
            Line2D(
                [],
                [],
                marker="o",
                ls="",
                ms=BELOW_MS,
                mfc="none",
                mec=map_sheets.BELOW_DETECTION,
                mew=BELOW_MEW,
                label="Below detection",
            )
        )
    return handles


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
    left = figure.add_axes((0.07, 0.17, 0.4, 0.66))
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

    right = figure.add_axes((0.58, 0.17, 0.36, 0.66))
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
    _, blanks = _judged(population)
    if blanks != map_sheets.MISSING:
        figure.text(0.07, 0.1, f"Blanks judged (pass / fail): {blanks}.", fontsize=7.5)
    return figure
