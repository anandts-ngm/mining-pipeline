"""The drillhole database of recent holes: what was drilled, logged, sampled and read.

A database specification lists each hole in the form a drill calculation declares its recent
holes (``holes.recent`` of a ``drilling.calculate`` specification: collar sheet, length, logs
and core pXRF), so both read a hole through the same functions, and adds the tables a database
keeps beside them: geotechnical intervals, sampling intervals and shift reports. Nothing here
ranks; every value keeps its source file, sheet and row. The one interpretation, where it is
declared, is the rock class read from core chemistry
(:mod:`~mining_pipeline.core.drilling.rock_classes`), kept apart from the logs.

Collars stand where the collar sheet puts them. Where the sheet gives no elevation the collar
takes the declared terrain's, and says so; every collar also records the terrain's elevation
and how far the sheet's lies from it. No hole has a downhole survey, so each trace is the
straight line from its collar in the sheet's azimuth and dip, to the hole's length. Core pXRF
is read per instrument and put on one instrument's scale by
:func:`~mining_pipeline.core.drilling.core_pxrf.read_core_pxrf`.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Self

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from mining_pipeline.core.datasets.values import finite_float
from mining_pipeline.core.drilling.core_pxrf import CorePXRF, ScaleSpec, read_core_pxrf
from mining_pipeline.core.drilling.hole_analyses import censored_composites
from mining_pipeline.core.drilling.hole_evidence import recent_log, recent_position
from mining_pipeline.core.drilling.log_features import (
    LogFeatureSpec,
    read_log_assemblages,
    read_log_features,
)
from mining_pipeline.core.drilling.rock_classes import RockClasses, RockClassSpec, classify
from mining_pipeline.core.drilling.trajectories import trace_points

__all__ = [
    "DatabaseSpec",
    "HoleDatabase",
    "IntervalTable",
    "collar_points",
    "read_database",
    "source_paths",
]


class _Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class IntervalTable(_Contract):
    """One declared depth-interval table: a sheet whose columns are named by header text.

    ``name`` says what the table is (runs, core boxes, casing). ``columns`` maps each canonical
    name to the header texts that name it; ``from_m`` and ``to_m`` are required
    (:func:`~mining_pipeline.core.drilling.register_readers.read_interval_table`).
    ``header_rows`` is how many rows a header spans. ``select`` keeps the rows of one hole of a
    sheet that reports several, by the values of named columns. ``factors`` rescale columns
    whose values are not in the unit their header states, with ``factor_basis``.
    ``keep_undated`` keeps rows without depths (the tickets of control samples).
    """

    name: str = Field(min_length=1)
    path: str
    sheet: str
    columns: dict[str, list[str]]
    header_rows: int = Field(default=1, ge=1, le=3)
    select: dict[str, list[str]] = Field(default_factory=dict)
    factors: dict[str, float] = Field(default_factory=dict)
    factor_basis: str = ""
    keep_undated: bool = False
    basis: str = ""

    @field_validator("columns")
    @classmethod
    def depths(cls, value: dict[str, list[str]]) -> dict[str, list[str]]:
        if not {"from_m", "to_m"} <= set(value) or any(not texts for texts in value.values()):
            raise ValueError("an interval table names from_m and to_m, each by its header texts")
        return value

    @model_validator(mode="after")
    def factors_explained(self) -> Self:
        if self.factors and not self.factor_basis.strip():
            raise ValueError("rescaled columns need their factor_basis")
        return self

    def read(self, resolve: Callable[[Any], Path], hole_id: str) -> pd.DataFrame:
        from mining_pipeline.core.drilling.register_readers import read_interval_table

        path = resolve(self.path)
        table = read_interval_table(
            path,
            self.sheet,
            columns=self.columns,
            header_rows=self.header_rows,
            select=self.select,
            factors=self.factors,
            keep_undated=self.keep_undated,
        )
        reported = table.pop("hole") if "hole" in table else pd.Series("", index=table.index)
        return table.assign(
            hole_id=hole_id,
            source_hole_id=reported.astype("string").fillna("").to_numpy(),
            table=self.name,
            source_file=path.name,
        )


class HoleTables(_Contract):
    """What a database keeps of a hole beside its drill-calculation declaration.

    A trace azimuth replacing the collar sheet's belongs to the declaration, because a drill
    calculation must place the hole where the database does
    (:func:`~mining_pipeline.core.drilling.hole_evidence.recent_position`).
    """

    geotechnical: list[IntervalTable] = Field(default_factory=list)
    sampling: list[IntervalTable] = Field(default_factory=list)
    shift_reports: list[IntervalTable] = Field(default_factory=list)
    length_basis: str = Field(min_length=1)
    notes: list[str] = Field(default_factory=list)


class UnlocatedHole(_Contract):
    """A hole name in the records that the collar sheet does not list.

    ``same_as`` names the listed hole it was another name for, with the evidence in
    ``reason``; its records are then read under that hole (each row keeps the name it was
    written with). Otherwise its ``shift_reports`` are kept under its own name.
    """

    hole_id: str
    reason: str = Field(min_length=1)
    same_as: str | None = None
    shift_reports: list[IntervalTable] = Field(default_factory=list)


_TABLE_KEYS = set(HoleTables.model_fields)


class DatabaseSpec(_Contract):
    """The ``drilling.database`` specification."""

    project: str
    epsg: int
    geographic_epsg: int = 4326
    terrain: str
    terrain_basis: str = Field(min_length=1)
    collar_basis: str = Field(min_length=1)
    composite_length_m: float = Field(gt=0)
    minimum_coverage: float = Field(gt=0, le=1)
    core_pxrf_scale: ScaleSpec | None = None
    rock_classes: RockClassSpec | None = None
    log_features: LogFeatureSpec | None = None
    # Accepted and ignored since 11 December 2026, as a specification of record declares it: the
    # database once wrote its core pXRF of these elements as log channels, which no view drew,
    # since interpretation.scene draws the run's composites as tracks (drill_pxrf_tracks).
    scene_elements: list[str] = Field(
        default_factory=list,
        deprecated="scene_elements is ignored: interpretation.scene draws core pXRF as tracks",
    )
    holes: list[dict[str, Any]] = Field(min_length=1)
    unlocated_holes: list[UnlocatedHole] = Field(default_factory=list)

    @model_validator(mode="after")
    def labelled_holes_listed(self) -> Self:
        if self.rock_classes is not None:
            listed = {str(hole.get("hole_id")) for hole in self.holes}
            unknown = sorted(set(self.rock_classes.labels) - listed)
            if unknown:
                raise ValueError(f"rock classes label unlisted hole(s) {unknown}")
        return self

    def hole_tables(self, hole: dict[str, Any]) -> HoleTables:
        return HoleTables.model_validate({k: v for k, v in hole.items() if k in _TABLE_KEYS})

    def declaration(self, hole: dict[str, Any]) -> dict[str, Any]:
        """The hole as a drill calculation declares a recent hole."""

        return {k: v for k, v in hole.items() if k not in _TABLE_KEYS}


def source_paths(spec: dict[str, Any], resolve: Callable[[Any], Path]) -> list[Path]:
    """Every file the specification reads."""

    from mining_pipeline.core.drilling.core_pxrf import core_pxrf_sources

    plan = DatabaseSpec.model_validate(spec)
    found = [resolve(plan.terrain)]
    for hole in plan.holes:
        found.append(resolve(hole["collar_workbook"]))
        if hole.get("geology_log"):
            found.append(resolve(hole["geology_log"]["path"]))
        found.extend(resolve(source.path) for source in core_pxrf_sources(hole))
        tables = plan.hole_tables(hole)
        for table in (*tables.geotechnical, *tables.sampling, *tables.shift_reports):
            found.append(resolve(table.path))
    for hole in plan.unlocated_holes:
        found.extend(resolve(table.path) for table in hole.shift_reports)
    return list(dict.fromkeys(path.resolve() for path in found))


def collar_points(collar, depths) -> np.ndarray:
    """(len(depths), 3) points ``depths`` m down the straight path of a ``Collars.csv`` record
    (``easting``, ``northing``, ``elevation_m``, ``azimuth_deg``, ``dip_deg`` positive down)."""

    return trace_points(
        (float(collar["easting"]), float(collar["northing"]), float(collar["elevation_m"])),
        float(collar["azimuth_deg"]),
        float(collar["dip_deg"]),
        depths,
    )


@dataclass
class HoleDatabase:
    """Every table of the database, one row per record, each with where it came from."""

    collars: pd.DataFrame
    geology: pd.DataFrame
    geotechnical: pd.DataFrame
    sampling: pd.DataFrame
    shift_reports: pd.DataFrame
    core_pxrf: CorePXRF
    composites: dict[str, pd.DataFrame]
    unlocated: pd.DataFrame
    sources: pd.DataFrame
    notes: list[str] = field(default_factory=list)
    epsg: int = 0
    geographic_epsg: int = 4326
    #: Each hole's widest declared core pXRF reading spacing.
    spacing: dict[str, float] = field(default_factory=dict)
    rock_classes: RockClasses | None = None
    #: Each logged hole's geology log: its file and the declared basis for reading it.
    log_sources: dict[str, dict[str, str]] = field(default_factory=dict)
    #: The declared intensities each geology log writes, one row per interval and feature, and
    #: the logged structure angles to the core axis (``log_features.read_log_features``).
    log_features: pd.DataFrame = field(default_factory=pd.DataFrame)
    log_structures: pd.DataFrame = field(default_factory=pd.DataFrame)
    #: Whether each logged interval holds each declared alteration assemblage
    #: (``log_features.read_log_assemblages``).
    log_assemblages: pd.DataFrame = field(default_factory=pd.DataFrame)
    #: The declared scale of the logged intensities, level to name, and its basis.
    log_levels: dict[int, str] = field(default_factory=dict)
    log_levels_basis: str = ""
    #: The declared assemblages (name, label and rules) and the basis for their rules.
    log_assemblage_rules: list[dict] = field(default_factory=list)
    log_assemblage_basis: str = ""
    #: Each logged hole's review status (``log_review.review_table``).
    log_review: pd.DataFrame = field(default_factory=pd.DataFrame)


def read_database(
    spec: dict[str, Any], *, resolve: Callable[[Any], Path], terrain=None
) -> HoleDatabase:
    """Read every declared hole into the database tables.

    ``terrain(eastings, northings)`` gives the ground elevation; by default it is read from the
    specification's ``terrain``.
    """

    from mining_pipeline.core.datasets.fingerprints import sha256_file
    from mining_pipeline.core.drilling.log_review import review_table
    from mining_pipeline.core.drilling.register_readers import sample_depth

    plan = DatabaseSpec.model_validate(spec)
    if terrain is None:
        from mining_pipeline.core.terrain.terrain_sampling import terrain_sampler

        terrain = terrain_sampler(
            resolve(plan.terrain), epsg=plan.epsg, fallback_elevation=float("nan")
        )
    notes: list[str] = []
    declarations = [plan.declaration(hole) for hole in plan.holes]
    log_review = review_table(declarations)
    ids = [str(hole["hole_id"]) for hole in declarations]
    if len(set(ids)) != len(ids):
        raise ValueError(f"the database lists a hole more than once: {ids}")
    aliases = {hole.hole_id: hole.same_as for hole in plan.unlocated_holes if hole.same_as}
    unknown = sorted(set(aliases.values()) - set(ids))
    if unknown:
        raise ValueError(f"an unlocated hole is declared the same as unlisted hole(s) {unknown}")
    collar_rows, geology, tables = [], [], {"geotechnical": [], "sampling": [], "shift": []}
    log_sources: dict[str, dict[str, str]] = {}
    used: list[tuple[str, str, Path]] = []
    for hole, raw in zip(declarations, plan.holes, strict=True):
        hole_id = str(hole["hole_id"])
        extra = plan.hole_tables(raw)
        position, row = recent_position(hole, resolve)
        sheet_path = resolve(hole["collar_workbook"])
        used.append((hole_id, "collar sheet", sheet_path))
        collar_rows.append(
            _collar_record(
                extra,
                position,
                row,
                terrain,
                plan,
                source=f"{sheet_path.name}:{hole['collar_sheet']}",
                trace_basis=str(hole.get("trace_azimuth_basis", ""))
                if hole.get("trace_azimuth_deg") is not None
                else "",
            )
        )
        if hole.get("geology_log"):
            path = resolve(hole["geology_log"]["path"])
            used.append((hole_id, "geology log", path))
            log_sources[hole_id] = {
                "file": path.name,
                "basis": str(hole["geology_log"].get("basis", "")),
            }
            log = recent_log(hole, resolve)
            first = hole["geology_log"]["text_columns"][0]
            geology.append(
                log.assign(
                    hole_id=hole_id,
                    source_file=path.name,
                    label=log[first].astype("string").fillna("").str.strip(),
                )
            )
        for kind, declared in (
            ("geotechnical", extra.geotechnical),
            ("sampling", extra.sampling),
            ("shift", extra.shift_reports),
        ):
            for table in declared:
                used.append((hole_id, f"{kind}: {table.name}", resolve(table.path)))
                tables[kind].append(table.read(resolve, hole_id))
        notes.extend(f"{hole_id}: {note}" for note in extra.notes)
    collars = pd.DataFrame(collar_rows)
    for hole in plan.unlocated_holes:
        for table in hole.shift_reports:
            used.append((hole.hole_id, f"shift: {table.name}", resolve(table.path)))
            tables["shift"].append(table.read(resolve, hole.same_as or hole.hole_id))
    shift = _concat(tables["shift"])
    unlocated_rows = []
    for hole in plan.unlocated_holes:
        named = (
            shift[shift.source_hole_id.map(_compact) == _compact(hole.hole_id)]
            if len(shift)
            else pd.DataFrame(columns=["to_m", "source_file"])
        )
        unlocated_rows.append(
            {
                "hole_id": hole.hole_id,
                "same_as": hole.same_as or "",
                "shift_rows": len(named),
                "deepest_reported_m": float(named.to_m.max()) if len(named) else math.nan,
                "reported_in": "; ".join(sorted(set(named.source_file))),
                "reason": hole.reason,
            }
        )
    core = read_core_pxrf(
        declarations,
        resolve=resolve,
        notes=notes,
        sample_depth=sample_depth,
        scale=plan.core_pxrf_scale,
    )
    for record in core.sources:
        used.append((record["hole_id"], f"core pXRF: {record['instrument']}", Path(record["path"])))
    digests = {path: sha256_file(path) for path in dict.fromkeys(path for _, _, path in used)}
    sources = pd.DataFrame(
        [
            {
                "hole_id": hole,
                "role": role,
                "file": path.name,
                "path": str(path),
                "sha256": digests[path],
            }
            for hole, role, path in used
        ]
    ).drop_duplicates(["hole_id", "role", "path"])
    spacing = {
        str(hole["hole_id"]): float(hole["pxrf_maximum_spacing_m"])
        for hole in declarations
        if hole.get("core_pxrf")
    }
    geology_table = _concat(geology)
    sampling = _concat(tables["sampling"])
    features, structures = (
        read_log_features(geology_table, plan.log_features, notes)
        if plan.log_features is not None and len(geology_table)
        else (pd.DataFrame(), pd.DataFrame())
    )
    return HoleDatabase(
        collars=collars,
        geology=geology_table,
        geotechnical=_concat(tables["geotechnical"]),
        sampling=sampling,
        shift_reports=shift,
        core_pxrf=core,
        composites=pxrf_composites(core, spacing, plan),
        unlocated=pd.DataFrame(
            unlocated_rows,
            columns=[
                "hole_id",
                "same_as",
                "shift_rows",
                "deepest_reported_m",
                "reported_in",
                "reason",
            ],
        ),
        sources=sources,
        notes=notes,
        epsg=plan.epsg,
        geographic_epsg=plan.geographic_epsg,
        spacing=spacing,
        rock_classes=(
            None
            if plan.rock_classes is None
            else classify(
                core.series,
                geology_table,
                sampling,
                plan.rock_classes,
                refit=core.series_without if plan.rock_classes.fold_conversions else None,
            )
        ),
        log_sources=log_sources,
        log_features=features,
        log_structures=structures,
        log_assemblages=read_log_assemblages(features, plan.log_features)
        if plan.log_features is not None and plan.log_features.assemblages and len(features)
        else pd.DataFrame(),
        log_levels=dict(plan.log_features.levels) if plan.log_features is not None else {},
        log_levels_basis=plan.log_features.basis if plan.log_features is not None else "",
        log_assemblage_rules=[item.model_dump() for item in plan.log_features.assemblages]
        if plan.log_features is not None
        else [],
        log_assemblage_basis=plan.log_features.assemblage_basis
        if plan.log_features is not None
        else "",
        log_review=log_review,
    )


def _concat(frames: list[pd.DataFrame]) -> pd.DataFrame:
    frames = [frame for frame in frames if len(frame)]
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def _compact(value) -> str:
    """A hole name without its separators and case: ``ZHDH-2612`` is ``zhdh2612``."""

    return "".join(character for character in str(value).casefold() if character.isalnum())


def _collar_record(
    extra: HoleTables, position, row, terrain, plan: DatabaseSpec, *, source, trace_basis
):
    from pyproj import Transformer

    ground = float(np.asarray(terrain([position.easting], [position.northing]), float)[0])
    sheet_z = float(row.elevation_m) if pd.notna(row.elevation_m) else math.nan
    if math.isfinite(sheet_z):
        elevation, elevation_basis = sheet_z, f"collar sheet Z ({source})"
    elif not math.isfinite(ground):
        raise ValueError(
            f"{position.hole_id}: the collar sheet gives no Z and the terrain ({plan.terrain}) "
            f"has no value at {position.easting:.1f} E, {position.northing:.1f} N"
        )
    else:
        elevation = ground
        elevation_basis = (
            f"the collar sheet gives no Z; the terrain at the collar ({plan.terrain_basis})"
        )
    longitude, latitude = Transformer.from_crs(
        plan.epsg, plan.geographic_epsg, always_xy=True
    ).transform(position.easting, position.northing)
    azimuth = position.azimuth_deg
    sheet_azimuth = float(row.azimuth_deg)
    toe = trace_points(
        (position.easting, position.northing, elevation),
        azimuth,
        position.dip_deg,
        [position.length_m],
    )[0]
    whole = all(
        math.isfinite(value) and float(value).is_integer()
        for value in (position.easting, position.northing)
    )
    trace = (
        "no downhole survey: a straight line from the collar at grid azimuth "
        f"{azimuth:g} and dip {position.dip_deg:g} to {position.length_m:g} m"
    )
    if trace_basis:
        trace += f"; the collar sheet's azimuth {sheet_azimuth:g} is replaced: {trace_basis}"
    return {
        "hole_id": position.hole_id,
        "easting": position.easting,
        "northing": position.northing,
        "elevation_m": elevation,
        "latitude": latitude,
        "longitude": longitude,
        "azimuth_deg": azimuth,
        "sheet_azimuth_deg": sheet_azimuth,
        "dip_deg": position.dip_deg,
        "length_m": position.length_m,
        "planned_depth_m": finite_float(row.get("planned_depth_m")),
        "drilled_depth_m": finite_float(row.get("drilled_depth_m")),
        "started": _text(row.get("started")),
        "finished": _text(row.get("finished")),
        "sheet_elevation_m": sheet_z,
        "terrain_elevation_m": ground,
        "sheet_minus_terrain_m": sheet_z - ground if math.isfinite(sheet_z) else math.nan,
        "whole_metre_coordinates": whole,
        "position_sd_m": position.sd_easting_m,
        "elevation_sd_m": position.sd_elevation_m,
        "toe_easting": float(toe[0]),
        "toe_northing": float(toe[1]),
        "toe_elevation_m": float(toe[2]),
        "position_basis": position.basis,
        "elevation_basis": elevation_basis,
        "length_basis": extra.length_basis,
        "trace_basis": trace,
        "collar_source": source,
        "crs_basis": plan.collar_basis,
    }


def _text(value) -> str:
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return ""
    return str(value)


def pxrf_composites(core: CorePXRF, spacing: dict[str, float], plan: DatabaseSpec):
    """Fixed-length composites of each instrument's own series and of the reference-scale
    series, per hole and element, in ppm; the composites keep the range readings below
    detection leave open."""

    from mining_pipeline.core.drilling.hole_analyses import point_supported

    def composite(frame: pd.DataFrame, label: str) -> pd.DataFrame:
        if frame.empty:
            return pd.DataFrame()
        analyses = pd.DataFrame(
            {
                "hole_id": frame.hole_id.to_numpy(),
                "element": frame.element.to_numpy(),
                "source": label,
                "depth_m": frame.depth_m.to_numpy(float),
                "from_m": np.nan,
                "to_m": np.nan,
                "value": np.where(
                    frame.censored.astype(bool), 0.0, frame.value_ppm.to_numpy(float)
                ),
                "converted": frame.get("converted", pd.Series(False, index=frame.index))
                .astype(float)
                .to_numpy(),
                "censored": frame.censored.astype(bool).to_numpy(),
                "detection_limit": frame.detection_limit_ppm.to_numpy(float),
            }
        )
        supported = point_supported(analyses, spacing)
        return censored_composites(
            supported,
            length_m=plan.composite_length_m,
            minimum_coverage=plan.minimum_coverage,
            columns=("value", "converted"),
        ).rename(
            columns={
                "value": "value_ppm",
                "censored_bound": "censored_bound_ppm",
                "converted": "converted_share",
            }
        )

    tables = {
        instrument: composite(core.readings[core.readings.instrument == instrument], instrument)
        for instrument in sorted(core.readings.instrument.dropna().unique())
    }
    if core.reference is not None:
        tables[f"{core.reference} scale"] = composite(core.series, f"{core.reference} scale")
    return tables
