"""A licence's historical holes read for ``drilling.deposit-check``, beside a database run's.

The historical holes stand in the licence's drill calculation specifications: each declares the
register, the maps and field fixes that place the holes, and the correction and error of each
map sheet (``holes.historical``, read by ``hole_evidence.read_hole_evidence``). The check names,
for each set of holes, the specification whose placement they take (:class:`HistoricalPlacement`),
so a hole stands where its drill calculation puts it. One sheet's placement is never applied to
another sheet's holes, because each sheet carries its own offset. The check's own register and
``analyses`` replace each placement's, so every hole's log and assays come from one register, and
every element it reports is read, each by its own method. This register of record is the
licence's one source of historical holes: the 3-D view draws them and the geochemical zonation
reads them from it (:func:`place_historical`, :meth:`PlacedRegister.listed`).

A placed hole is read as a recent hole is, as far as its record allows:

- host rock and intrusion proximity from the register's free-text rock descriptions, classed by
  the check's own ``rock_units`` (each token matched in lower case, the first unit first); a
  description naming no unit (a crush zone, say) is left out and counted;
- its assays, each analytical method a population of its own with its own fence
  (:func:`judged_assays`), as each surface population has its own;
- no logged magnetite, sulphide or alteration intensity: the register's log is free text with no
  rated intensity, so the magnetic, IP and mineral-system evidence of a historical hole is not
  observed.

A historical hole is vertical, as its drill calculation takes it (unsurveyed, with no recorded
azimuth or dip), and its collar stands on that calculation's terrain. A listed hole its placement
does not locate, one the register holds no classed log or assay of, and a register hole no
placement lists are not tested; each is reported with the reason (:data:`STATUS`).
"""

from __future__ import annotations

import copy
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import numpy as np
import pandas as pd
from pydantic import Field, model_validator

from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import Contract
from mining_pipeline.core.geochemistry.units import PPM_PER_UNIT
from mining_pipeline.core.interpretation.deposit_models import Cut
from mining_pipeline.core.interpretation.deposit_sources import RockUnits

if TYPE_CHECKING:
    from mining_pipeline.core.drilling.hole_evidence import HoleEvidence
    from mining_pipeline.core.drilling.logged_holes import ClassRule

__all__ = [
    "CAMPAIGN",
    "COLLAR_COLUMNS",
    "HOLE_COLUMNS",
    "READING_COLUMNS",
    "ROCK_COLUMNS",
    "STATUS",
    "HistoricalHoles",
    "HistoricalPlacement",
    "HistoricalRead",
    "PlacedRegister",
    "PlacementRead",
    "classify_descriptions",
    "historical_sources",
    "judged_assays",
    "place_historical",
    "read_historical",
    "register_of_record",
]

#: ``campaign`` of a historical hole and of a database run's hole.
CAMPAIGN = {"historical": "historical", "recent": "recent"}
#: What became of each historical hole.
STATUS = {
    "tested": "tested",
    "no_collar": "no collar",
    "no_record": "no log or assay",
    "not_listed": "no placement lists it",
}
#: The columns of :attr:`HistoricalRead.holes`, one row per historical hole.
HOLE_COLUMNS = (
    "hole_id",
    "status",
    "reason",
    "placement",
    "position_source",
    "easting",
    "northing",
    "sd_easting_m",
    "sd_northing_m",
    "length_m",
    "log_intervals",
    "classed_intervals",
    "assays",
)
#: The columns of :attr:`HistoricalRead.collars`: the database run's collar form, and where each
#: hole stands and which specification placed it.
COLLAR_COLUMNS = (
    "hole_id",
    "easting",
    "northing",
    "elevation_m",
    "azimuth_deg",
    "dip_deg",
    "length_m",
    "campaign",
    "position_source",
    "sd_easting_m",
    "sd_northing_m",
    "placement",
)
#: The columns of :attr:`HistoricalRead.rocks`, as ``deposit_check.classify_rocks`` gives them.
ROCK_COLUMNS = ("hole_id", "from_m", "to_m", "code", "code_source", "host", "intrusive", "metres")
#: The columns of :attr:`HistoricalRead.readings`, as ``deposit_check.judge_readings`` reads them.
READING_COLUMNS = (
    "hole_id",
    "from_m",
    "to_m",
    "element",
    "value_ppm",
    "censored",
    "detection_limit_ppm",
    "population",
    "reliability",
)
#: The assay units a historical register reports, each converted to ppm by the one unit table
#: (``units.PPM_PER_UNIT``).
HISTORICAL_UNITS = ("%", "g/t", "ppm")


class HistoricalPlacement(Contract):
    """The holes one drill calculation specification places (``drill_spec``, relative to the
    check's specification): its ``holes.historical`` block's register, map positions, field
    fixes, map correction and map error place each hole of ``holes``, with ``basis`` saying why
    that specification places them."""

    drill_spec: str = Field(min_length=1)
    holes: tuple[str, ...] = Field(min_length=1)
    basis: str = Field(min_length=1)


class HistoricalHoles(Contract):
    """The historical holes the check reads beside its database run's.

    ``register_workbook`` (relative to the check's specification) and ``register_columns``
    (its layout where it is not the converter's) replace each placement's register, so every
    hole's log and assays come from one register whichever specification places it.
    ``placements`` name the drill specifications that place the holes, each with its holes; a
    hole is placed by one specification only. ``analyses`` replaces each placement's
    ``holes.historical.analyses`` (the same form: per element its unit and its register columns,
    each with its method and weight, the order of the methods and the transcription's
    verification tiers). ``rock_units`` classes the register's rock descriptions, each token
    matched in lower case, in order. ``fences`` declares, by method and element, the fence in
    ppm of a population that cannot draw its own, with its basis (:func:`judged_assays`).
    """

    register_workbook: str = Field(min_length=1)
    register_columns: dict[str, Any] | None = None
    placements: tuple[HistoricalPlacement, ...] = Field(min_length=1)
    analyses: dict[str, Any]
    rock_units: RockUnits
    fences: dict[str, dict[str, Cut]] = Field(default_factory=dict)
    basis: str = Field(min_length=1)

    @model_validator(mode="after")
    def _once(self):
        listed = [hole for placement in self.placements for hole in placement.holes]
        twice = sorted({hole for hole in listed if listed.count(hole) > 1})
        if twice:
            raise ValueError(f"a historical hole is placed by one specification only: {twice}")
        read: set[tuple[str, str]] = set()
        for element, rule in self.analyses.get("elements", {}).items():
            if str(rule.get("unit")) not in HISTORICAL_UNITS:
                raise ValueError(
                    f"historical {element} is reported in {rule.get('unit')!r}; the check reads "
                    f"{sorted(HISTORICAL_UNITS)}"
                )
            read |= {(str(column["method"]), str(element)) for column in rule.get("columns", ())}
        for method, elements in self.fences.items():
            for element, cut in elements.items():
                if (method, element) not in read:
                    raise ValueError(f"a fence is declared for {element} by {method}, never read")
                if not cut.value > 0:
                    raise ValueError(f"the fence of {element} by {method} must be positive")
        return self


@dataclass(frozen=True)
class HistoricalRead:
    """The historical holes as the check reads them.

    ``collars`` holds every tested hole, in the order of their numbers, in the database run's
    collar form (``hole_id``, ``easting``, ``northing``, ``elevation_m``, ``azimuth_deg``,
    ``dip_deg``, ``length_m``) with its ``campaign``, ``position_source``, position standard
    deviations and ``placement`` (:data:`COLLAR_COLUMNS`);
    ``rocks`` each classed log interval in the form ``deposit_check.classify_rocks`` gives a
    composite; ``readings`` each assay in ppm with its method as its ``population``; ``holes``
    every historical hole with what became of it (:data:`HOLE_COLUMNS`); ``notes`` what the
    placements' reading noted.
    """

    collars: pd.DataFrame
    rocks: pd.DataFrame
    readings: pd.DataFrame
    holes: pd.DataFrame
    notes: list[str] = field(default_factory=list)

    def record(self, declared: HistoricalHoles) -> dict[str, Any]:
        """The facts of the read: the placements, the holes by status and why each untested
        hole is untested."""

        status = self.holes["status"].astype(str)
        return {
            "basis": declared.basis,
            "register_workbook": declared.register_workbook,
            "placements": [
                {"drill_spec": item.drill_spec, "holes": list(item.holes), "basis": item.basis}
                for item in declared.placements
            ],
            "rock_units": declared.rock_units.model_dump(),
            "fences": {
                method: {element: cut.model_dump() for element, cut in elements.items()}
                for method, elements in declared.fences.items()
            },
            "holes": {name: int((status == name).sum()) for name in STATUS.values()},
            "tested": self.holes.loc[status == STATUS["tested"], "hole_id"].astype(str).tolist(),
            "not_tested": {
                str(row["hole_id"]): f"{row['status']}: {row['reason']}"
                for row in self.holes[status != STATUS["tested"]].to_dict("records")
            },
            "notes": list(self.notes),
        }


def _drill_block(path: Path, epsg: int | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """A drill calculation specification and its ``holes.historical`` block; refused where it
    declares none or, given ``epsg``, places its holes in another coordinate system."""

    from mining_pipeline.strict_json import load_json

    document = load_json(path)
    holes = document.get("holes") if isinstance(document, dict) else None
    historical = holes.get("historical") if isinstance(holes, dict) else None
    if not isinstance(document, dict) or not isinstance(historical, dict):
        raise ValueError(f"{path.name} declares no holes.historical block to place holes by")
    declared = cast(dict[str, Any], document)
    if epsg is not None and int(declared.get("epsg", epsg)) != int(epsg):
        raise ValueError(f"{path.name} is in EPSG:{declared.get('epsg')}, not EPSG:{epsg}")
    return declared, cast(dict[str, Any], historical)


def register_of_record(path: Path) -> HistoricalHoles:
    """The register of record the specification at ``path`` declares in its ``historical``
    block (the deposit check's); refused where it declares none."""

    from mining_pipeline.strict_json import load_json

    document = load_json(path)
    block = document.get("historical") if isinstance(document, dict) else None
    if not isinstance(block, dict):
        raise ValueError(f"{Path(path).name} declares no historical block of a register of record")
    return HistoricalHoles.model_validate(block)


def historical_sources(declared: HistoricalHoles, base: Path) -> list[Path]:
    """Every file the historical holes are read from: the register, and each placement's
    specification with the map positions, field fixes and terrain it names."""

    from mining_pipeline.core.datasets.paths import beside

    found: list[Path] = [beside(declared.register_workbook, base)]
    for placement in declared.placements:
        path = beside(placement.drill_spec, base)
        found.append(path)
        if not path.is_file():
            continue
        document, historical = _drill_block(path)
        found += [beside(item["path"], path.parent) for item in historical["map_positions"]]
        controls = historical.get("field_controls") or []
        controls = [controls] if isinstance(controls, dict) else controls
        found += [beside(item["path"], path.parent) for item in controls]
        if document.get("terrain"):
            found.append(beside(document["terrain"], path.parent))
    return list(dict.fromkeys(found))


def classify_descriptions(lithology: pd.DataFrame, units: RockUnits) -> pd.DataFrame:
    """Each log interval of ``lithology`` (``hole_id``, ``from_m``, ``to_m``, ``text``) classed
    by the first unit any of whose tokens its lower-cased text holds: the columns
    ``deposit_check.classify_rocks`` gives a composite (``code``, ``code_source``, ``host``,
    ``intrusive``, ``metres``), ``classed``, false where no unit's token is in the text, and
    ``unit``, the unit's name (``None`` where unclassed)."""

    rows = []
    for hole, start, end, text in zip(
        lithology["hole_id"].astype(str),
        lithology["from_m"].to_numpy(float),
        lithology["to_m"].to_numpy(float),
        lithology["text"].fillna("").astype(str),
        strict=True,
    ):
        lowered = text.casefold()
        unit = next(
            (
                unit
                for unit in units.units
                if any(token.casefold() in lowered for token in unit.tokens)
            ),
            None,
        )
        rows.append(
            {
                "hole_id": hole,
                "from_m": float(start),
                "to_m": float(end),
                "code": text,
                "code_source": "historical log",
                "host": unit.host if unit is not None else None,
                "intrusive": bool(unit is not None and unit.intrusive),
                "metres": float(end) - float(start),
                "classed": unit is not None,
                "unit": unit.name if unit is not None else None,
            }
        )
    return pd.DataFrame(rows, columns=[*ROCK_COLUMNS, "classed", "unit"])


def judged_assays(
    readings: pd.DataFrame, declared: Mapping[str, Mapping[str, Cut]] | None = None
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """``(fences, judged)`` of the historical assays: each method (``population``) a population
    of its own, each element's fence drawn from every reading of it by that method
    (``deposit_check.fences``), and each reading judged against its own population's fence
    (``deposit_check.judge_readings``). A spectral and a chemical result of one pulp are two
    populations, as a soil and a rock chip of one station are.

    A fence drawn from a population holds only while background dominates it (Reimann,
    Filzmoser and Garrett 2005, Science of the Total Environment 346, 1-16): an element assayed
    only in the holes that looked mineralised has no background, and its fence can lie above
    every reading, so none could be judged. ``declared`` (method, then element) replaces such a
    population's fence with a declared one, its basis written as the fence's ``reason``."""

    from mining_pipeline.core.drilling.deposit_check import fences, judge_readings

    tables, judged = [], []
    for population, block in readings.groupby("population", sort=True):
        table = fences(block, {})
        for element, cut in ((declared or {}).get(str(population)) or {}).items():
            own = table["element"] == element
            table.loc[own, "fence_ppm"] = float(cut.value)
            table.loc[own, "reason"] = f"declared: {cut.basis}"
        tables.append(table.assign(population=str(population)))
        judged.append(judge_readings(block, table, str(population)))
    if not tables:
        return (
            pd.DataFrame(columns=["element", "fence_ppm", "readings", "reason", "population"]),
            pd.DataFrame(columns=["hole_id", "element", "population", "anomalous"]),
        )
    return pd.concat(tables, ignore_index=True), pd.concat(judged, ignore_index=True)


@dataclass(frozen=True)
class PlacementRead:
    """One placement's reading: its drill specification (``path``, ``document``) with the
    check's register and analyses in place of its own, every hole that reading locates
    (``evidence``, ``hole_evidence.HoleEvidence``, over unbounded ground) and what it noted."""

    placement: HistoricalPlacement
    path: Path
    document: dict[str, Any]
    evidence: HoleEvidence
    notes: tuple[str, ...]

    def unlocated(self, hole: str) -> str:
        """Why the placement stands ``hole`` nowhere: its reading's note of it, or that it has
        no position for it."""

        return next(
            (note for note in self.notes if note.startswith(f"{hole}:")),
            f"{self.path.name} gives it no map position or field fix",
        )


@dataclass(frozen=True)
class PlacedRegister:
    """The register of record (``register``, every hole id it holds in ``registered``) and each
    placement's reading of it, in the order declared."""

    register: Path
    registered: frozenset[str]
    placements: tuple[PlacementRead, ...]

    @property
    def notes(self) -> list[str]:
        return [f"{item.path.name}: {note}" for item in self.placements for note in item.notes]

    def unlisted(self) -> list[str]:
        """The register's holes no placement lists, in the order of their numbers."""

        from mining_pipeline.core.drilling.register_readers import hole_number

        listed = {hole for item in self.placements for hole in item.placement.holes}
        return sorted(self.registered - listed, key=lambda hole: hole_number(hole) or 0)

    def listed(self) -> tuple[HoleEvidence, dict[str, str]]:
        """Every hole each placement lists and stands, as one ``hole_evidence.HoleEvidence``
        (each placement's reading of its own holes, joined), and each listed hole it does not
        stand, with why: no map position or field fix places it, or no record gives its depth."""

        from mining_pipeline.core.drilling.hole_evidence import joined_evidence

        parts, unplaced = [], {}
        for item in self.placements:
            located = set(item.evidence.positions())
            parts.append(item.evidence.only(set(item.placement.holes) & located))
            unplaced |= {
                hole: item.unlocated(hole) for hole in item.placement.holes if hole not in located
            }
        return joined_evidence(parts), unplaced


def place_historical(
    declared: HistoricalHoles,
    *,
    base: Path,
    epsg: int,
    resolve: Callable[[Any], Path] = Path,
    rules: Sequence[ClassRule] = (),
    analyses: dict[str, Any] | None = None,
) -> PlacedRegister:
    """Every placement's drill specification read with the declared register and ``analyses``
    in place of its own, over unbounded ground, so each locates its holes as its drill
    calculation does: by its own map positions, field fixes, map correction and map error.

    ``base`` is the folder of the specification that declares ``declared``; ``resolve`` turns a
    path a drill specification names into a file. A placement's reading locates more holes
    than it lists; only the holes it lists take its placement, since each map sheet carries an
    offset of its own. ``rules`` class the register's descriptions (none by default: the check
    classes them by its rock units) and ``analyses``, where given, replaces the declared
    ``analyses`` for a reader that takes the register's assays its own way (the geochemical
    zonation reads one method per element, in ppm).
    """

    from mining_pipeline.core.datasets.paths import beside
    from mining_pipeline.core.drilling.hole_evidence import read_hole_evidence
    from mining_pipeline.core.drilling.normalization import read_register

    register = resolve(beside(declared.register_workbook, base))
    holes_table, _lithology, _samples = read_register(register, columns=declared.register_columns)
    numbers = [int(number) for number in holes_table["hole_number"].dropna()]
    registered: set[str] = set()
    placements = []
    for placement in declared.placements:
        path = beside(placement.drill_spec, base)
        document, block = _drill_block(path, epsg)
        block = copy.deepcopy(block)
        block["analyses"] = copy.deepcopy(declared.analyses if analyses is None else analyses)
        block["register_workbook"] = str(register)
        block["register_columns"] = declared.register_columns

        def located(value, folder=path.parent):
            return resolve(beside(value, folder))

        registered |= {f"{block['hole_prefix']}{number}" for number in numbers}
        read: list[str] = []
        evidence = read_hole_evidence(
            {"historical": block},
            rules=rules,
            epsg=epsg,
            bounds=(-math.inf, -math.inf, math.inf, math.inf),
            resolve=located,
            notes=read,
        )
        placements.append(PlacementRead(placement, path, document, evidence, tuple(read)))
    return PlacedRegister(register, frozenset(registered), tuple(placements))


def read_historical(
    declared: HistoricalHoles,
    *,
    base: Path,
    epsg: int,
    resolve: Callable[[Any], Path] = Path,
    terrain: Callable[[Path], Callable] | None = None,
) -> HistoricalRead:
    """The historical holes of every placement (:func:`place_historical`), read as
    :class:`HistoricalRead` holds them.

    ``base`` is the folder the check's specification lies in; ``resolve`` turns a path a drill
    specification names into a file; ``terrain(path)`` gives the elevation sampler of a
    specification's terrain (by default ``terrain_sampling.terrain_sampler``).
    """

    from mining_pipeline.core.datasets.paths import beside
    from mining_pipeline.core.drilling.register_readers import hole_number

    if terrain is None:
        from mining_pipeline.core.terrain.terrain_sampling import terrain_sampler

        def terrain(path: Path):
            return terrain_sampler(path, epsg=epsg, fallback_elevation=float("nan"))

    placed = place_historical(declared, base=base, epsg=epsg, resolve=resolve)
    register = placed.register
    collars, rocks, readings, statuses = [], [], [], {}
    for item in placed.placements:
        placement, path, document, evidence = (
            item.placement,
            item.path,
            item.document,
            item.evidence,
        )
        positions = {str(row["hole_id"]): row for row in evidence.holes.to_dict("records")}
        ground = (
            terrain(resolve(beside(document["terrain"], path.parent)))
            if document.get("terrain")
            else None
        )
        for hole in placement.holes:
            row = positions.get(hole)
            if row is None:
                statuses[hole] = _status(hole, "no_collar", item.unlocated(hole), path.name)
                continue
            east, north = float(row["easting"]), float(row["northing"])
            elevation = (
                float(np.asarray(ground(np.array([east]), np.array([north])), float)[0])
                if ground is not None
                else math.nan
            )
            classes = evidence.classes[evidence.classes["hole_id"].astype(str) == hole]
            classed = classify_descriptions(classes, declared.rock_units)
            assays = evidence.analyses[
                (evidence.analyses["hole_id"].astype(str) == hole)
                & (evidence.analyses["reliability"] > 0)
            ]
            place = {
                "placement": path.name,
                "position_source": str(row["position_source"]),
                "easting": east,
                "northing": north,
                "sd_easting_m": float(row["sd_easting_m"]),
                "sd_northing_m": float(row["sd_northing_m"]),
                "length_m": float(row["length_m"]),
                "log_intervals": len(classed),
                "classed_intervals": int(classed["classed"].sum()) if len(classed) else 0,
                "assays": len(assays),
            }
            if not place["classed_intervals"] and not len(assays):
                why = "the register holds no classed log interval or assay of it"
                statuses[hole] = {**_status(hole, "no_record", why, path.name), **place}
                continue
            statuses[hole] = {**_status(hole, "tested", "", path.name), **place}
            collars.append(
                {
                    "hole_id": hole,
                    "easting": east,
                    "northing": north,
                    "elevation_m": elevation,
                    "azimuth_deg": 0.0,
                    "dip_deg": 90.0,
                    "length_m": place["length_m"],
                    "campaign": CAMPAIGN["historical"],
                    "position_source": place["position_source"],
                    "sd_easting_m": place["sd_easting_m"],
                    "sd_northing_m": place["sd_northing_m"],
                    "placement": path.name,
                }
            )
            rocks.append(classed[classed["classed"]].drop(columns="classed"))
            readings.append(_ppm(assays, declared))
    for hole in placed.registered - set(statuses):
        statuses[hole] = _status(hole, "not_listed", f"in {register.name}", "")
    order = sorted(statuses, key=lambda hole: (hole_number(hole) is None, hole_number(hole) or 0))
    holes = pd.DataFrame([statuses[hole] for hole in order], columns=list(HOLE_COLUMNS))
    tested = {row["hole_id"]: row for row in collars}
    return HistoricalRead(
        collars=pd.DataFrame(
            [tested[hole] for hole in order if hole in tested], columns=list(COLLAR_COLUMNS)
        ),
        rocks=_concat(rocks, ROCK_COLUMNS),
        readings=_concat(readings, READING_COLUMNS),
        holes=holes,
        notes=placed.notes,
    )


def _status(hole: str, status: str, reason: str, placement: str) -> dict[str, Any]:
    return {
        "hole_id": hole,
        "status": STATUS[status],
        "reason": reason,
        "placement": placement,
    }


def _ppm(assays: pd.DataFrame, declared: HistoricalHoles) -> pd.DataFrame:
    units = {element: str(rule["unit"]) for element, rule in declared.analyses["elements"].items()}
    factor = assays["element"].map(lambda element: PPM_PER_UNIT[units[str(element)]]).astype(float)
    limit = pd.to_numeric(assays["detection_limit"], errors="coerce") * factor
    return pd.DataFrame(
        {
            "hole_id": assays["hole_id"].astype(str),
            "from_m": assays["from_m"].astype(float),
            "to_m": assays["to_m"].astype(float),
            "element": assays["element"].astype(str),
            "value_ppm": assays["value"].astype(float) * factor,
            "censored": assays["censored"].astype(bool),
            "detection_limit_ppm": limit,
            "population": assays["method"].astype(str),
            "reliability": assays["reliability"].astype(float),
        }
    )


def _concat(frames: Sequence[pd.DataFrame], columns: Sequence[str]) -> pd.DataFrame:
    frames = [frame for frame in frames if len(frame)]
    if not frames:
        return pd.DataFrame(columns=list(columns))
    return pd.concat(frames, ignore_index=True)[list(columns)]
