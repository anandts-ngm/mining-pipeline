"""Metal zonation and intrusion affinity from the configured geochemistry.

The registered operation ``interpretation.geochemical-zonation`` reads a native specification
(``config/geochemistry/<project>_zonation.json``) and only orchestrates:

* each population is read by its core adapter (:mod:`core.geochemistry.zonation_sources`):
  surface pXRF through the pXRF campaign, drilled intervals through the drill-hole evidence
  adapter and trench channel readings through the Vanta reader;
* each instrument's recovery of certified material decides which elements are quantitative on
  it (:func:`~mining_pipeline.core.geochemistry.zonation_sources.crm_calibration`);
* every surface population is mapped and vectored on its own grid
  (:mod:`core.geochemistry.zonation`); drilled and trench intervals are tabulated and summarised
  per hole and trench, never interpolated into a surface;
* logged intrusive core is screened for Cu-Mo and Sn-W affinity
  (:func:`~mining_pipeline.core.interpretation.fractionation.screen_intrusion_affinity`);
* :mod:`products.geochemical_zonation` writes the GeoPackage, the map sheets and the summary.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_validator

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.core.geochemistry.zonation import (
    PopulationZonation,
    Quantity,
    SurfaceSettings,
    grid_axes,
    map_quantity,
    nearest_spacing,
    population_extent,
    proximal_vector,
    proximity_index,
    quantity_bounds,
    vector_lattice,
)
from mining_pipeline.core.geostatistics import DeclusteringPlacement
from mining_pipeline.core.processing_standard import read_specification

__all__ = [
    "DatabaseHoles",
    "HistoricalRegister",
    "ZonationHoles",
    "ZonationSpec",
    "execute",
    "load_spec",
    "source_paths",
]

#: The operation whose section of the processing standard the specification is laid over.
STANDARD = "interpretation.geochemical-zonation"
#: Top-level keys of the native specification; the operation layer rejects any other.
SPEC_KEYS = frozenset(
    {
        "affinity",
        "boundary",
        "calibration",
        "epsg",
        "grid",
        "hole_sources",
        "holes",
        "hypothesis",
        "input_root",
        "limits",
        "log_classes",
        "project",
        "pxrf_spec",
        "quantities",
        "standard_exceptions",
        "surface",
        "terrain",
        "trenches",
    }
)


class _Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class QuantitySpec(_Contract):
    name: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_]*$")
    numerator: str | None = None
    denominator: str | None = None
    element: str | None = None
    proximal: Literal["high", "low"] | None = None
    level_ppm: float | None = Field(default=None, gt=0)
    basis: str = Field(min_length=1)

    def quantity(self) -> Quantity:
        return Quantity(**self.model_dump())


class GridSpec(_Contract):
    """How every surface population is gridded, as rules on its own measured station spacing
    (``zonation.nearest_spacing``, the median distance from a sample to its nearest neighbour):
    the cell, the reach, the variogram's lag and longest lag and the declustering cell are each
    a declared multiple of it, so two licences sampled at different spacings are gridded alike.
    The longest lag also stops at a declared fraction of the population's extent
    (``zonation.population_extent``), whichever is the shorter. The processing standard sets
    them; ``basis`` may add a licence's own words."""

    cell_spacing_fraction: float = Field(default=0.25, gt=0)
    reach_spacing_factor: float = Field(default=1.5, gt=0)
    lag_spacing_factor: float = Field(default=1.0, gt=0)
    max_lag_spacing_factor: float = Field(default=15.0, gt=0)
    max_lag_extent_fraction: float = Field(default=0.5, gt=0, le=1)
    #: None leaves the samples undeclustered.
    declustering_spacing_factor: float | None = Field(default=2.0, gt=0)
    declustering_placement: DeclusteringPlacement = "origin"
    informed_relative_variance: float = Field(default=0.75, gt=0, lt=1)
    variogram: Literal["spherical", "exponential", "gaussian"] = "spherical"
    minimum_pairs: int = Field(default=30, ge=1)
    minimum_measured: int = Field(default=30, ge=3)
    vector_step_cells: int = Field(default=4, ge=1)
    minimum_index_quantities: int = Field(default=2, ge=1)
    minimum_index_skill: float = Field(default=0.1, ge=0, lt=1)
    index_skill_gate: Literal["conditional", "spatial_folds"] = "conditional"
    minimum_fold_samples: int = Field(default=30, ge=1)
    basis: str = ""

    def longest_lag(self, spacing_m: float, extent_m: float) -> tuple[float, str]:
        """The longest variogram lag of a population and which rule set it: its ``station
        spacing`` (``max_lag_spacing_factor`` spacings) or its ``extent`` (the whole lags within
        ``max_lag_extent_fraction`` of the longest distance between two of its samples),
        whichever is the shorter."""

        lag = self.lag_spacing_factor * spacing_m
        by_spacing = self.max_lag_spacing_factor * spacing_m
        by_extent = math.floor(self.max_lag_extent_fraction * extent_m / lag) * lag
        if by_spacing <= by_extent:
            return by_spacing, "station spacing"
        # A variogram is fitted to three lags or more, so a population whose extent holds
        # fewer than two keeps two: its settings stay valid and no variogram is fitted to it.
        return max(by_extent, 2.0 * lag), "extent"

    def settings(self, spacing_m: float, extent_m: float) -> SurfaceSettings:
        """The settings of one population whose station spacing is ``spacing_m`` and whose
        samples lie at most ``extent_m`` apart."""

        return SurfaceSettings(
            cell_m=self.cell_spacing_fraction * spacing_m,
            reach_m=self.reach_spacing_factor * spacing_m,
            informed_relative_variance=self.informed_relative_variance,
            lag_m=self.lag_spacing_factor * spacing_m,
            max_lag_m=self.longest_lag(spacing_m, extent_m)[0],
            variogram=self.variogram,
            minimum_pairs=self.minimum_pairs,
            minimum_measured=self.minimum_measured,
            declustering_cell_m=None
            if self.declustering_spacing_factor is None
            else self.declustering_spacing_factor * spacing_m,
            declustering_placement=self.declustering_placement,
            vector_step_cells=self.vector_step_cells,
            skill_gate=self.index_skill_gate,
            minimum_fold_samples=self.minimum_fold_samples,
        )


class SurfaceSpec(_Contract):
    population: str
    label: str
    medium: str
    instrument: str


class CalibrationSpec(_Contract):
    maximum_crm_bias_pct: float = Field(default=100.0, gt=0)
    instruments: dict[str, str] = Field(min_length=1)
    basis: str = Field(min_length=1)


class HoleSource(_Contract):
    label: str
    kind: Literal["laboratory", "pxrf"]
    instrument: str | None = None

    @model_validator(mode="after")
    def instrument_for_pxrf(self) -> HoleSource:
        if self.kind == "pxrf" and not self.instrument:
            raise ValueError("a pXRF hole source names the instrument whose calibration judges it")
        return self


class TrenchLines(_Contract):
    path: Path
    sheet: str
    header: int = Field(default=0, ge=0)
    columns: dict[
        Literal["trench_id", "start_easting", "start_northing", "end_easting", "end_northing"], str
    ]


class TrenchFile(_Contract):
    trench_id: str
    instrument: str
    path: Path


class TrenchSpec(_Contract):
    lines: TrenchLines
    readings: tuple[TrenchFile, ...] = Field(min_length=1)
    basis: str = Field(min_length=1)


class AffinityRatioSpec(_Contract):
    name: str
    numerator: str
    denominator: str
    points_to: Literal["Cu-Mo", "Sn-W"]
    side: Literal["above", "below"]
    level: float = Field(gt=0)
    basis: str = Field(min_length=1)


class AffinitySpec(_Contract):
    classes: tuple[str, ...] = Field(min_length=1)
    ratios: tuple[AffinityRatioSpec, ...] = Field(min_length=1)
    basis: str = Field(min_length=1)


class HistoricalRegister(_Contract):
    """The licence's historical holes, read from its register of record.

    ``spec`` names the specification whose ``historical`` block
    (``historical_check.HistoricalHoles``, the deposit check's) holds the register and the drill
    specifications that place its holes, so the zonation reads the holes the deposit check tests
    and the 3-D view draws, each standing where its own map sheet's placement puts it.
    ``analyses`` replaces that block's analyses (the ``holes.historical.analyses`` form): a ratio
    takes one analytical method per source, and every element is read in ppm.
    """

    spec: Path
    analyses: dict[str, Any]


class DatabaseHoles(_Contract):
    """How the holes of the drillhole database run (the operation's ``database_run``) are read.

    The run's core pXRF is read on its reference scale, which must be ``reference``, the scale
    the hole source's instrument calibration judges; ``pxrf_elements`` gives each element read
    its unit, factor and reliability (every element in ppm), and ``source`` names the
    ``hole_sources`` entry the readings fall under. Only the logs of ``checked_logs`` are
    classed: a log no geologist has checked labels nothing (the owner's rule of 11 November
    2026), so a hole whose log is an unchecked transcription enters the downhole sheets and
    hole medians but not the intrusion-affinity screen.
    """

    reference: str = Field(min_length=1)
    source: str = Field(min_length=1)
    pxrf_elements: dict[str, dict[str, Any]] = Field(min_length=1)
    checked_logs: tuple[str, ...] = ()


class ZonationHoles(_Contract):
    """The holes the zonation reads: the historical holes of a register of record, the holes
    of a drillhole database run, or both."""

    historical: HistoricalRegister | None = None
    database: DatabaseHoles | None = None
    basis: str = Field(min_length=1)

    @model_validator(mode="after")
    def _some(self) -> ZonationHoles:
        if self.historical is None and self.database is None:
            raise ValueError("holes declares neither historical holes nor a database's holes")
        return self


class ZonationSpec(_Contract):
    project: str
    epsg: int = Field(gt=0)
    boundary: Path
    terrain: Path | None = None
    pxrf_spec: Path
    input_root: Path
    hypothesis: str = ""
    calibration: CalibrationSpec
    surface: tuple[SurfaceSpec, ...] = Field(min_length=1)
    quantities: tuple[QuantitySpec, ...] = Field(min_length=1)
    grid: GridSpec
    holes: ZonationHoles | None = None
    hole_sources: dict[str, HoleSource] = Field(default_factory=dict)
    #: The classes every hole's logged intervals are read in (``hole_evidence.class_rules``).
    log_classes: tuple[dict[str, Any], ...] = ()
    trenches: TrenchSpec | None = None
    affinity: AffinitySpec | None = None
    limits: tuple[str, ...] = ()
    standard_exceptions: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def consistent(self) -> ZonationSpec:
        names = [q.name for q in self.quantities]
        if len(names) != len(set(names)):
            raise ValueError("zonation quantity names must be unique")
        for item in self.quantities:
            item.quantity()
        instruments = {s.instrument for s in self.surface}
        instruments |= {s.instrument for s in self.hole_sources.values() if s.instrument}
        if self.trenches is not None:
            instruments |= {t.instrument for t in self.trenches.readings}
        undeclared = sorted(instruments - set(self.calibration.instruments))
        if undeclared:
            raise ValueError(f"instruments without a calibration population: {undeclared}")
        if self.holes is None:
            return self
        if not self.log_classes:
            raise ValueError("holes need log_classes to classify their logged intervals")
        if self.affinity is not None:
            names = {str(item["name"]) for item in self.log_classes}
            unknown = sorted(set(self.affinity.classes) - names)
            if unknown:
                raise ValueError(f"affinity classes {unknown} are not log_classes")
        database = self.holes.database
        if database is not None:
            source = self.hole_sources.get(database.source)
            if source is None or source.kind != "pxrf":
                raise ValueError(
                    f"holes.database.source {database.source!r} is not a pXRF hole source"
                )
        return self


def load_spec(path: Path) -> ZonationSpec:
    document = read_specification(Path(path), STANDARD)
    unknown = sorted(str(key) for key in set(document) - SPEC_KEYS)
    if unknown:
        raise ValueError(f"zonation specification keys no consumer reads: {unknown}")
    return ZonationSpec.model_validate(document)


def _campaign(spec: ZonationSpec, base: Path):
    from mining_pipeline.core.geochemistry.pxrf_campaign import load_spec as load_campaign

    return load_campaign(beside(spec.pxrf_spec, base), input_root=beside(spec.input_root, base))


def source_paths(document: dict[str, Any], base: Path) -> list[Path]:
    """Every file the specification reads, so a sealed run binds and hashes its real inputs."""

    from mining_pipeline.core.drilling.historical_check import (
        historical_sources,
        register_of_record,
    )
    from mining_pipeline.core.geochemistry.pxrf_campaign.ingest import campaign_source_paths

    spec = ZonationSpec.model_validate(document)
    found = [beside(spec.boundary, base), beside(spec.pxrf_spec, base)]
    if spec.terrain is not None:
        found.append(beside(spec.terrain, base))
    campaign = _campaign(spec, base)
    read = {item.population for item in spec.surface}.union(spec.calibration.instruments.values())
    read |= {
        declared.population
        for population in {item.population for item in spec.surface}
        if (declared := campaign.population(population).laboratory_gate_from) is not None
    }
    found.extend(campaign_source_paths(campaign, read))
    historical = spec.holes.historical if spec.holes is not None else None
    if historical is not None:
        # The database run is bound as a run folder; the register of record and every file its
        # placements' drill specifications place its holes by are read from here.
        path = beside(historical.spec, base)
        found.append(path)
        found.extend(historical_sources(register_of_record(path), path.parent))
    if spec.trenches is not None:
        found.append(beside(spec.trenches.lines.path, base))
        found.extend(beside(item.path, base) for item in spec.trenches.readings)
    unique = list(dict.fromkeys(path.resolve() for path in found))
    missing = [str(path) for path in unique if not path.exists()]
    if missing:
        raise FileNotFoundError(f"zonation inputs are missing: {missing}")
    return unique


def _gate(
    wide: pd.DataFrame,
    calibration: pd.DataFrame,
    population: str,
    held_out: dict[str, str] | None = None,
):
    """``wide`` with the elements not quantitative on ``population``'s instrument set absent,
    and those the laboratory gate holds out (``held_out``: element, why) too."""

    rows = calibration[(calibration.population == population) & calibration.quantitative.eq(False)]
    excluded = {str(e): str(b) for e, b in zip(rows.element, rows.basis, strict=True)}
    for element, reason in (held_out or {}).items():
        gate = f"held out by the laboratory gate: {reason}"
        excluded[element] = f"{excluded[element]}; {gate}" if element in excluded else gate
    gated = wide.copy()
    for element in excluded:
        if element in gated["missing"].columns:
            gated[("missing", element)] = True
    return gated, excluded


def _quantity_bounds(wide, quantities):
    return {q.name: quantity_bounds(wide, q) for q in quantities}


def _excluded_reason(quantity: Quantity, excluded: dict[str, str], instrument: str) -> str | None:
    blocked = [element for element in quantity.elements if element in excluded]
    if not blocked:
        return None
    return "; ".join(
        f"{element} is not quantitative on the {instrument} ({excluded[element]})"
        for element in blocked
    )


def _point_table(frame: pd.DataFrame, wide: pd.DataFrame, bounds: dict[str, pd.DataFrame]):
    """One row per sample: its own columns, each element's value and flag, each quantity."""

    table = frame.reset_index(drop=True).copy()
    for element in wide["value"].columns:
        table[f"{element}_ppm"] = wide["value"][element].to_numpy()
        table[f"{element}_below_detection"] = wide["censored"][element].to_numpy()
    for name, frame_bounds in bounds.items():
        for column in ("value", "lower", "upper", "state"):
            table[f"{name}_{column}"] = frame_bounds[column].to_numpy()
    return table


def _surface_population(
    item: SurfaceSpec, source, spec: ZonationSpec, calibration, held_out: dict[str, str]
):
    from mining_pipeline.core.geochemistry.zonation import Surface

    quantities = [q.quantity() for q in spec.quantities]
    population_of = spec.calibration.instruments[item.instrument]
    gated, excluded = _gate(source.wide, calibration, population_of, held_out)
    bounds = _quantity_bounds(gated, quantities)
    samples = source.samples
    xy = samples[["easting", "northing"]].to_numpy(float)
    spacing = nearest_spacing(xy)
    extent = population_extent(xy)
    settings = spec.grid.settings(spacing, extent)
    xs, ys = grid_axes(xy, settings)
    surfaces = []
    for quantity in quantities:
        reason = _excluded_reason(quantity, excluded, item.instrument)
        if reason is not None:
            surfaces.append(
                Surface(
                    quantity,
                    "none",
                    "excluded",
                    {"quantity": quantity.name, "status": "excluded", "reason": reason},
                )
            )
            continue
        surfaces.append(map_quantity(xy, bounds[quantity.name], quantity, settings, xs, ys))
    found = proximity_index(
        surfaces,
        minimum_quantities=spec.grid.minimum_index_quantities,
        minimum_skill=spec.grid.minimum_index_skill,
        gate=spec.grid.index_skill_gate,
    )
    index, count, contributors = found.index, found.count, found.quantities
    vectors = {
        s.quantity.name: proximal_vector(s.quantity.sign * s.layers["score"], xs, ys)
        for s in surfaces
        if s.method == "normal_score" and s.mapped and s.quantity.sign
    }
    lattice = pd.DataFrame()
    if contributors and np.isfinite(index).any():
        vectors["proximity_index"] = proximal_vector(index, xs, ys)
        lattice = vector_lattice(index, xs, ys, step=settings.vector_step_cells)
    points = _point_table(
        samples[["sample_id", "easting", "northing", "readings", "instrument"]],
        source.wide,
        bounds,
    )
    return PopulationZonation(
        id=item.population,
        label=item.label,
        medium=item.medium,
        instrument=item.instrument,
        points=points,
        xs=xs,
        ys=ys,
        surfaces=surfaces,
        index=index,
        index_count=count,
        index_quantities=contributors,
        vectors=lattice,
        settings=settings,
        summary={
            "population": item.population,
            "label": item.label,
            "medium": item.medium,
            "instrument": item.instrument,
            "samples": len(samples),
            "station_spacing_m": spacing,
            "extent_m": extent,
            "cell_m": settings.cell_m,
            "reach_m": settings.reach_m,
            "lag_m": settings.lag_m,
            "max_lag_m": settings.max_lag_m,
            "max_lag_limit": spec.grid.longest_lag(spacing, extent)[1],
            "declustering_cell_m": settings.declustering_cell_m,
            "not_quantitative": excluded,
            "quantities": {s.quantity.name: s.summary for s in surfaces},
            "proximity_index": {
                "quantities": list(contributors),
                "minimum_quantities": spec.grid.minimum_index_quantities,
                "minimum_skill": spec.grid.minimum_index_skill,
                # The gate of record, the leave-one-out skill, goes unnamed, as runs made
                # before the held-out gate was built record it.
                **(
                    {"gate": spec.grid.index_skill_gate}
                    if spec.grid.index_skill_gate != "conditional"
                    else {}
                ),
                "mapped_cells": int(np.isfinite(index).sum()) if contributors else 0,
                "left_out": found.left_out,
                "eligibility": found.eligibility,
                "basis": "mean of the mapped quantities' kriged normal scores, each signed so "
                "that positive reads proximal by its declared direction, taking the best mapped "
                "first and no two sharing an element (Pearson 1897; Chayes 1971)",
            },
            "vectors": vectors,
            "provenance": source.provenance,
        },
    )


def _hole_summary(
    intervals: pd.DataFrame, bounds: dict[str, pd.DataFrame], positions: dict[str, Any]
) -> pd.DataFrame:
    """Per hole and source: its collar, counts and the median and range of each measured
    quantity."""

    rows = []
    for (hole, source), block in intervals.groupby(["hole_id", "label"], sort=True):
        collar = positions[str(hole)]
        row: dict[str, Any] = {
            "hole_id": hole,
            "source": source,
            "intervals": len(block),
            "from_m": float(block.from_m.min()),
            "to_m": float(block.to_m.max()),
            "collar_easting": float(collar.easting),
            "collar_northing": float(collar.northing),
        }
        for name, frame in bounds.items():
            part = frame.loc[block.index]
            measured = part.loc[part.state.eq("measured"), "value"].astype(float)
            row[f"{name}_measured"] = len(measured)
            row[f"{name}_bounded"] = int(part.state.isin(["lower", "upper"]).sum())
            row[f"{name}_median"] = float(measured.median()) if len(measured) else None
            row[f"{name}_p90"] = float(measured.quantile(0.9)) if len(measured) else None
        rows.append(row)
    return pd.DataFrame(rows)


def _highest_medians(hole_summary: pd.DataFrame, quantities, count: int = 4) -> dict:
    """Per quantity measured in at least three holes, the holes with the highest medians."""

    ranking = {}
    for quantity in quantities:
        column = f"{quantity.name}_median"
        if column not in hole_summary or hole_summary[column].notna().sum() < 3:
            continue
        top = hole_summary.dropna(subset=[column]).nlargest(count, column)
        ranking[quantity.name] = [
            {"hole_id": str(row.hole_id), "source": str(row.source), "median": float(row[column])}
            for _, row in top.iterrows()
        ]
    return ranking


def _historical_holes(declared: HistoricalRegister, base: Path, *, epsg: int, rules, notes):
    """The historical holes the register of record's placements list and stand, read with the
    zonation's own analyses and log classes, and what was read."""

    from mining_pipeline.core.drilling.historical_check import (
        place_historical,
        register_of_record,
    )

    path = beside(declared.spec, base)
    placed = place_historical(
        register_of_record(path),
        base=path.parent,
        epsg=epsg,
        rules=rules,
        analyses=declared.analyses,
    )
    evidence, unplaced = placed.listed()
    not_read = {hole: why.removeprefix(f"{hole}: ") for hole, why in unplaced.items()}
    notes.extend(f"historical hole {hole} is not read: {why}" for hole, why in not_read.items())
    return evidence, {
        "specification": path.name,
        "register": placed.register.name,
        "holes": len(evidence.records),
        "not_read": not_read,
        "placement_notes": placed.notes,
    }


def _database_holes(declared: DatabaseHoles, folder: Path, *, rules):
    """The holes of the drillhole database run in ``folder``, their core pXRF on the declared
    reference scale and only their checked logs classed, and what was read."""

    from mining_pipeline.core.drilling.database_run import read_run
    from mining_pipeline.core.drilling.hole_evidence import database_evidence

    database = read_run(Path(folder))
    if database.reference != declared.reference:
        raise ValueError(
            f"database run {database.run_id} holds its core pXRF on the {database.reference} "
            f"scale, not on the {declared.reference} scale holes.database declares"
        )
    series = database.reference_series()
    if series is None:
        raise ValueError(f"database run {database.run_id} holds no reference-scale core pXRF")
    geology = database.table("Geology_Intervals")
    logged = set(geology["hole_id"].astype(str)) if len(geology) else set()
    unlogged = sorted(set(declared.checked_logs) - logged)
    if unlogged:
        raise ValueError(
            f"holes.database.checked_logs names holes database run {database.run_id} holds no "
            f"log of: {unlogged}"
        )
    logs = (
        geology[geology["hole_id"].astype(str).isin(declared.checked_logs)]
        if len(geology)
        else pd.DataFrame(columns=["hole_id", "from_m", "to_m", "text"])
    )
    settings = database.native_spec()
    evidence = database_evidence(
        database.table("Collars"),
        logs,
        series,
        reference=declared.reference,
        spacing=database.reading_spacing(),
        elements=declared.pxrf_elements,
        source=declared.source,
        rules=rules,
        composite_length_m=float(settings["composite_length_m"]),
        minimum_coverage=float(settings["minimum_coverage"]),
    )
    return evidence, {
        "database_run": database.run_id,
        "reference_scale": database.reference,
        "holes": len(evidence.records),
        "checked_logs": list(declared.checked_logs),
        "logs_not_classed": sorted(logged - set(declared.checked_logs)),
    }


def _drill(spec: ZonationSpec, base: Path, calibration, terrain, database_run, notes: list[str]):
    from mining_pipeline.core.drilling.hole_evidence import class_rules, joined_evidence
    from mining_pipeline.core.geochemistry.zonation_sources import drill_intervals, interval_classes

    assert spec.holes is not None
    rules = class_rules(spec.log_classes)
    parts, read = [], {}
    if spec.holes.historical is not None:
        evidence, read["historical"] = _historical_holes(
            spec.holes.historical, base, epsg=spec.epsg, rules=rules, notes=notes
        )
        parts.append(evidence)
    if spec.holes.database is not None:
        evidence, read["database"] = _database_holes(spec.holes.database, database_run, rules=rules)
        parts.append(evidence)
    holes = joined_evidence(parts)
    sources = {name: item.model_dump() for name, item in spec.hole_sources.items()}
    intervals, wide = drill_intervals(holes, terrain=terrain, sources=sources)
    if intervals.empty:
        return intervals, wide, pd.DataFrame(), holes, {}, read
    quantities = [q.quantity() for q in spec.quantities]
    gated = wide.copy()
    reasons: dict[str, dict[str, str]] = {}
    for source, item in spec.hole_sources.items():
        if not item.instrument:
            continue
        rows = intervals.source.eq(source).to_numpy()
        part, excluded = _gate(
            wide[rows], calibration, spec.calibration.instruments[item.instrument]
        )
        gated.loc[rows] = part
        reasons[source] = excluded
    bounds = _quantity_bounds(gated, quantities)
    intervals = intervals.assign(log_class=interval_classes(intervals, holes.classes).to_numpy())
    points = _point_table(intervals, wide, bounds)
    return points, wide, _hole_summary(intervals, bounds, holes.positions()), holes, reasons, read


def _trench_lines(spec: TrenchSpec, base: Path) -> pd.DataFrame:
    register = spec.lines
    frame = pd.read_excel(
        beside(register.path, base), sheet_name=register.sheet, header=register.header
    )
    missing = set(register.columns.values()) - set(frame.columns)
    if missing:
        raise ValueError(f"trench register is missing columns {sorted(missing)}")
    frame = frame.rename(columns={v: k for k, v in register.columns.items()})
    frame = frame[list(register.columns)].dropna(subset=["trench_id"])
    frame["trench_id"] = frame["trench_id"].astype(str).str.strip()
    return frame.reset_index(drop=True)


def _trenches(spec: ZonationSpec, base: Path, calibration, notes: list[str]):
    from mining_pipeline.core.geochemistry.zonation_sources import trench_readings

    assert spec.trenches is not None
    quantities = [q.quantity() for q in spec.quantities]
    elements = sorted({e for q in quantities for e in q.elements})
    readings, wide, read_notes = trench_readings(
        [item.model_dump() for item in spec.trenches.readings],
        resolve=lambda value: beside(value, base),
        elements=elements,
    )
    notes.extend(read_notes)
    lines = _trench_lines(spec.trenches, base)
    if readings.empty:
        return readings, wide, {}, lines, pd.DataFrame()
    gated = wide.copy()
    for instrument, rows in readings.groupby("instrument").groups.items():
        part, _ = _gate(wide.loc[rows], calibration, spec.calibration.instruments[str(instrument)])
        gated.loc[rows] = part
    bounds = _quantity_bounds(gated, quantities)
    points = _point_table(readings, wide, bounds)
    summary = []
    for trench, block in points.groupby("trench_id", sort=True):
        row: dict[str, Any] = {"trench_id": trench, "readings": len(block)}
        for quantity in quantities:
            state = block[f"{quantity.name}_state"]
            measured = block.loc[state.eq("measured"), f"{quantity.name}_value"].astype(float)
            row[f"{quantity.name}_measured"] = len(measured)
            row[f"{quantity.name}_median"] = float(measured.median()) if len(measured) else None
        summary.append(row)
    summary = pd.DataFrame(summary)
    located = summary.merge(lines, on="trench_id", how="left")
    unplaced = located.loc[located.start_easting.isna(), "trench_id"].tolist()
    if unplaced:
        notes.append(f"trenches with readings but no register line: {unplaced}")
    return points, wide, bounds, lines, located


def _affinity(spec: ZonationSpec, drilled: pd.DataFrame, wide: pd.DataFrame, calibration):
    """Intrusion affinity of logged intrusive core, as read and after a one-point correction."""

    from mining_pipeline.core.interpretation.fractionation import (
        AffinityRatio,
        screen_intrusion_affinity,
    )

    assert spec.affinity is not None
    pxrf_sources = {name for name, item in spec.hole_sources.items() if item.kind == "pxrf"}
    chosen = drilled.source.isin(pxrf_sources) & drilled.log_class.isin(spec.affinity.classes)
    ratios = [AffinityRatio(**item.model_dump()) for item in spec.affinity.ratios]
    selected = wide.loc[chosen.to_numpy()]
    meta = drilled.loc[
        chosen, ["hole_id", "sample_id", "from_m", "to_m", "log_class", "easting", "northing",
                 "elevation", "instrument", "source"]
    ].reset_index(drop=True)  # fmt: skip
    as_read = screen_intrusion_affinity(selected.reset_index(drop=True), ratios)
    corrected_wide = selected.reset_index(drop=True).copy()
    factors: dict[str, dict[str, float | None]] = {}
    for instrument, rows in meta.groupby("instrument").groups.items():
        population = spec.calibration.instruments[str(instrument)]
        recovery = calibration[calibration.population == population].set_index("element")[
            "recovery_factor"
        ]
        factors[str(instrument)] = {}
        for element in {e for r in ratios for e in (r.numerator, r.denominator)}:
            factor = recovery.get(element)
            factors[str(instrument)][element] = None if pd.isna(factor) else float(factor)
            if element in corrected_wide["value"].columns:
                corrected_wide.loc[rows, ("value", element)] = (
                    corrected_wide.loc[rows, ("value", element)] / factor
                    if pd.notna(factor) and factor > 0
                    else np.nan
                )
    corrected = screen_intrusion_affinity(corrected_wide, ratios)
    table = pd.concat(
        [
            meta,
            as_read.table.add_prefix("as_read_"),
            corrected.table[["affinity", *[r.name for r in ratios]]].add_prefix("corrected_"),
        ],
        axis=1,
    )
    excluded = drilled.source.isin(pxrf_sources) & ~drilled.log_class.isin(spec.affinity.classes)
    summary = {
        "screened_intervals": int(chosen.sum()),
        "intervals_by_class": drilled.loc[chosen, "log_class"].value_counts().to_dict(),
        "by_hole": _affinity_by_hole(table, ratios),
        "core_pxrf_not_screened": {
            str(k): int(v) for k, v in drilled.loc[excluded, "log_class"].value_counts().items()
        },
        "as_read": {
            "classes": as_read.classes,
            "verdict": as_read.verdict,
            "ratios": as_read.summary,
        },
        "corrected": {
            "classes": corrected.classes,
            "verdict": corrected.verdict,
            "ratios": corrected.summary,
            "recovery_factors": factors,
            "basis": "each element divided by its instrument's median recovery of OREAS 502d; "
            "one certified material at one concentration, so a one-point correction",
        },
        "basis": spec.affinity.basis,
    }
    return table, summary


def _affinity_by_hole(table: pd.DataFrame, ratios) -> dict[str, dict[str, Any]]:
    """Per screened hole: its intervals and logged classes, the classes as read and after the
    one-point correction, and the median of each measured ratio as read."""

    from mining_pipeline.core.interpretation.fractionation import AFFINITY_CLASSES

    holes: dict[str, dict[str, Any]] = {}
    for hole, part in table.groupby("hole_id", sort=True):
        medians = {}
        for ratio in ratios:
            column = f"as_read_{ratio.name}"
            if column not in part:
                continue
            measured = part.loc[part[f"{column}_measured"].astype(bool), column]
            finite = measured.replace([np.inf, -np.inf], np.nan).dropna()
            medians[ratio.name] = float(finite.median()) if len(finite) else None
        holes[str(hole)] = {
            "intervals": len(part),
            "from_m": float(part.from_m.min()),
            "to_m": float(part.to_m.max()),
            "log_classes": {str(k): int(v) for k, v in part.log_class.value_counts().items()},
            "as_read": {
                name: int(part.as_read_affinity.eq(name).sum()) for name in AFFINITY_CLASSES
            },
            "corrected": {
                name: int(part.corrected_affinity.eq(name).sum()) for name in AFFINITY_CLASSES
            },
            "median_ratios": medians,
        }
    return holes


def _laboratory_gate(spec: ZonationSpec, campaign, populations, elements, assay_run):
    """Each surface population's elements judged against the laboratory results of the same
    samples (``pxrf_campaign.workflow.laboratory_gates``, the rule ``pxrf.process`` applies, a
    declared borrowing included), with the record the summary keeps. ``populations`` must hold
    each surface population and the source of any gate one borrows. Only the surface populations
    are judged: a laboratory result of soil says nothing of how the instrument reads core or a
    trench wall, so drilled and trench readings keep their reference-material check alone."""

    from mining_pipeline.core.datasets.values import optional_finite
    from mining_pipeline.core.geochemistry.pxrf_accuracy import (
        BORROW_COVERAGE,
        CONFIDENCE,
        standard_rule,
    )
    from mining_pipeline.core.geochemistry.pxrf_campaign.workflow import laboratory_gates
    from mining_pipeline.engine.workflows.assay_process import laboratory_results

    laboratory = laboratory_results(assay_run) if assay_run is not None else None
    rule = standard_rule()
    gates = laboratory_gates(
        campaign,
        {key: source.samples for key, source in populations.items()},
        {key: set(source.serials) for key, source in populations.items()},
        laboratory,
        tuple(elements),
        rule=rule,
    )
    held: dict[str, dict[str, str]] = {}
    record: dict[str, Any] = {}
    for population in dict.fromkeys(item.population for item in spec.surface):
        _, gate, rests_on = gates[population]
        held[population] = {
            str(row.element): str(row.reason) for row in gate[~gate.passes].itertuples()
        }
        record[population] = {
            "rests_on": rests_on,
            "elements": {
                str(row["element"]): {
                    "passes": bool(row["passes"]),
                    "level": str(row["level"]),
                    "r": optional_finite(row["r"]),
                    "r_low": optional_finite(row["r_low"]),
                    "r_high": optional_finite(row["r_high"]),
                    "marginal": bool(row["marginal"]),
                    "pairs": int(optional_finite(row["pairs"]) or 0),
                    "reason": str(row["reason"]),
                }
                for row in gate.to_dict("records")
            },
        }
    return held, {
        "assay_run": laboratory.run_id if laboratory is not None else None,
        "rule": rule.model_dump(mode="json"),
        "r_interval_confidence": CONFIDENCE,
        "borrow_coverage": BORROW_COVERAGE,
        "populations": record,
        "basis": "Surface pXRF elements are mapped only where the laboratory results of the same "
        "samples support them; drilled and trench pXRF keep the reference-material check alone.",
    }


def execute(
    spec_path: Path,
    output: Path,
    *,
    data_prefix: str,
    project_name: str,
    run_id: str,
    assay_run: Path | None = None,
    database_run: Path | None = None,
) -> dict[str, Any]:
    """Map, vector and screen the zonation specification at ``spec_path`` into ``output``.

    ``assay_run`` is the finished ``assays.process`` run whose results the surface pXRF
    populations' declared ``laboratory_populations`` name. A population naming some is refused
    without it; one naming none has no element that passes the laboratory gate, so none of its
    quantities is mapped. ``database_run`` is the finished ``drilling.database`` run whose holes
    ``holes.database`` reads; the two go together.
    """

    from mining_pipeline.core.geochemistry.zonation_sources import (
        crm_calibration,
        data_counts,
        hole_traces,
        surface_population,
    )
    from mining_pipeline.core.spatial.vector_io import read_boundary_in
    from mining_pipeline.core.terrain.terrain_sampling import terrain_sampler
    from mining_pipeline.products import geochemical_zonation as products

    spec_path, output = Path(spec_path).resolve(), Path(output).resolve()
    base = spec_path.parent
    spec = load_spec(spec_path)
    reads_database = spec.holes is not None and spec.holes.database is not None
    if reads_database != (database_run is not None):
        raise ValueError(
            "holes.database and the database_run input go together: the specification "
            + ("reads a database run's holes, but no database_run is given"
               if reads_database else "reads no database run, but a database_run is given")
        )  # fmt: skip
    output.mkdir(parents=True, exist_ok=True)
    notes: list[str] = []
    boundary = read_boundary_in(beside(spec.boundary, base), spec.epsg)
    terrain = terrain_sampler(
        beside(spec.terrain, base) if spec.terrain else None,
        epsg=spec.epsg,
        fallback_elevation=float("nan"),
    )
    quantities = [q.quantity() for q in spec.quantities]
    affinity_elements = (
        {e for r in spec.affinity.ratios for e in (r.numerator, r.denominator)}
        if spec.affinity
        else set()
    )
    elements = tuple(sorted({e for q in quantities for e in q.elements} | affinity_elements))
    campaign = _campaign(spec, base)
    surface = [item.population for item in spec.surface]
    borrowed = [
        declared.population
        for population in surface
        if (declared := campaign.population(population).laboratory_gate_from) is not None
    ]
    populations = {
        population: surface_population(campaign, population, elements)
        for population in dict.fromkeys(
            surface + list(spec.calibration.instruments.values()) + borrowed
        )
    }
    calibration = crm_calibration(
        pd.concat([p.crm for p in populations.values()], ignore_index=True),
        maximum_bias_pct=spec.calibration.maximum_crm_bias_pct,
    )
    held_out, laboratory_gate = _laboratory_gate(spec, campaign, populations, elements, assay_run)
    counts: list[dict[str, Any]] = []
    surfaces = []
    for item in spec.surface:
        source = populations[item.population]
        surfaces.append(
            _surface_population(item, source, spec, calibration, held_out[item.population])
        )
        counts += data_counts(
            source.wide, source=item.label, kind="surface pXRF", elements=elements
        )

    drilled = pd.DataFrame()
    hole_summary = pd.DataFrame()
    affinity_table, affinity_summary = pd.DataFrame(), None
    traces = pd.DataFrame()
    drill_gates: dict[str, dict[str, str]] = {}
    holes_from: dict[str, Any] = {}
    if spec.holes is not None:
        drilled, drill_wide, hole_summary, holes, drill_gates, holes_from = _drill(
            spec, base, calibration, terrain, database_run, notes
        )
        traces = hole_traces(holes, terrain=terrain)
        if not drilled.empty:
            for source in drilled.source.unique():
                rows = drilled.source.eq(source).to_numpy()
                counts += data_counts(
                    drill_wide[rows],
                    source=spec.hole_sources[source].label,
                    kind="drill " + spec.hole_sources[source].kind,
                    elements=elements,
                )
            if spec.affinity is not None:
                affinity_table, affinity_summary = _affinity(spec, drilled, drill_wide, calibration)

    trench_points, trench_summary, trench_lines = pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
    if spec.trenches is not None:
        trench_points, trench_wide, _, trench_lines, trench_summary = _trenches(
            spec, base, calibration, notes
        )
        if not trench_points.empty:
            counts += data_counts(
                trench_wide, source="2026 trench channel pXRF (Vanta)", kind="trench pXRF",
                elements=elements,
            )  # fmt: skip

    summary = {
        "format": "geochemical-zonation/1",
        "project": spec.project,
        "run_id": run_id,
        "epsg": spec.epsg,
        "hypothesis": spec.hypothesis,
        "quantities": [q.model_dump() for q in spec.quantities],
        "calibration": {
            "maximum_crm_bias_pct": spec.calibration.maximum_crm_bias_pct,
            "instruments": spec.calibration.instruments,
            "basis": spec.calibration.basis,
        },
        "laboratory_gate": laboratory_gate,
        "surface": [p.summary for p in surfaces],
        "drill": {
            "holes_from": holes_from | {"basis": spec.holes.basis} if spec.holes else None,
            "holes": int(drilled.hole_id.nunique()) if not drilled.empty else 0,
            "intervals_by_source": drilled.label.value_counts().to_dict()
            if not drilled.empty
            else {},
            "not_quantitative": drill_gates,
            "highest_hole_medians": _highest_medians(hole_summary, quantities),
        },
        "trenches": {
            "readings": len(trench_points),
            "trenches": trench_summary.trench_id.tolist() if len(trench_summary) else [],
            "basis": spec.trenches.basis if spec.trenches else None,
        },
        "affinity": affinity_summary,
        "grid_basis": spec.grid.basis,
        "limits": list(spec.limits),
        "notes": notes,
    }
    written = products.write_delivery(
        output,
        prefix=data_prefix,
        project_name=project_name,
        run_id=run_id,
        epsg=spec.epsg,
        boundary=boundary,
        populations=surfaces,
        quantities=quantities,
        drilled=drilled,
        hole_summary=hole_summary,
        hole_traces=traces,
        trench_points=trench_points,
        trench_summary=trench_summary,
        trench_lines=trench_lines,
        affinity=affinity_table,
        calibration=calibration,
        counts=pd.DataFrame(counts),
        summary=summary,
        hole_sources={name: item.model_dump() for name, item in spec.hole_sources.items()},
    )
    return {
        "outputs": len(written),
        "surface": {p.id: {s.quantity.name: s.status for s in p.surfaces} for p in surfaces},
        "drill_intervals": len(drilled),
        "trench_readings": len(trench_points),
        "affinity": None
        if affinity_summary is None
        else {
            "as_read": affinity_summary["as_read"]["verdict"],
            "corrected": affinity_summary["corrected"]["verdict"],
        },
        "qualification": "Screening geochemistry: portable XRF and historical spectral analyses, "
        "each mapped or tabulated within its own population; the zonation surfaces and the "
        "proximity index summarise the declared metal ratios.",
    }
