"""The historical holes a licence's 3-D view draws, in the drill-log specification's form.

``interpretation.scene`` draws the holes of a register of record first, each placed by the drill
specification its placement names, as ``drilling.deposit-check`` places them
(:func:`register_holes`), then the drilling specifications' historical holes the register does
not hold, each where its specification places it (:func:`historical_holes`);
:func:`drilled_history` reads both. A hole stands on its nominal straight path with its log and
its register analyses in ppm; a hole located but never given a depth stands as its collar only.
Nothing is recalculated.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.values import finite_float

__all__ = ["drilled_history", "historical_holes", "register_holes"]

#: Register units of a historical analysis and the factor to the ppm the database logs use.
PPM_PER_UNIT = {"ppm": 1.0, "g/t": 1.0, "%": 1.0e4, "ppb": 1.0e-3}
HISTORICAL_SURVEY = (
    "No downhole survey: the nominal straight path the drilling specification's calculation "
    "spreads its plausible positions around."
)
#: What the details of a historical hole drawn as its collar only say of its depth.
COLLAR_ONLY_RECORD = (
    "Depth never recorded: no register, map or sample gives how deep the hole went, so it is "
    "drawn as its collar only, with nothing below the ground."
)


def drilled_history(
    historical_spec: Path | None,
    drill_specs: Sequence[Path],
    *,
    epsg: int,
    terrain,
    extent,
) -> dict[str, Any]:
    """The historical holes the view draws, with their logs and the specification each came
    from (``holes``, ``logs``, ``origin``), and the ids of those drawn as their collars only
    (``collars_only``).

    The register of record that ``historical_spec``'s ``historical`` block names is drawn first
    (``register``, :func:`_register_of_record`; ``None`` without ``historical_spec``), then the
    historical holes of the drilling specifications (``supports``) that the register does not
    hold (:func:`historical_holes`). The register records the holes inside ``extent`` that its
    placements locate but none lists and no specification draws (``unlisted_on_maps``,
    :func:`_unlisted_on_maps`). ``notes`` are the placements' and the specifications' reading
    notes, less the note that a hole drawn as its collar only was not used for want of a depth.
    """

    from mining_pipeline.core.drilling.hole_support import read_specification_holes

    notes: list[str] = []
    register = _register_of_record(historical_spec, epsg, terrain)
    supports = [
        read_specification_holes(path, epsg=epsg, terrain=terrain, notes=notes)
        for path in drill_specs
    ]
    holes, logs, origin = historical_holes(
        supports, held=register["held"] if register else frozenset()
    )
    if register:
        holes = register["holes"] + holes
        logs = register["logs"] + logs
        origin = {**register["origin"], **origin}
        register["unlisted_on_maps"] = _unlisted_on_maps(register, holes, extent)
    collars_only = [hole["id"] for hole in holes if hole.get("collar_only")]
    # A collar-only hole's reading says it was not used, which is true of the drill calculation
    # that read it; the view draws it, and its facts say how.
    notes = _without_depthless_notes(
        [*(register["notes"] if register else []), *notes], collars_only
    )
    return {
        "holes": holes,
        "logs": logs,
        "origin": origin,
        "collars_only": collars_only,
        "register": register,
        "supports": supports,
        "notes": notes,
    }


def historical_holes(
    supports, *, held: frozenset[str] = frozenset()
) -> tuple[list[dict], list[dict], dict[str, str]]:
    """The historical holes of drilling specifications (``hole_support.DrillHoleSupport``), in
    the drill-log specification's form: the holes, their logs, and the specification each came
    from. A hole of ``held``, drawn from a register of record (:func:`register_holes`), is left
    to it.

    A specification places a hole with its own area's position controls, so a hole two of them
    read is drawn once, from the first given. Its logs are the class its specification reads
    from each logged interval, the recorded description beside it, and the register analyses
    the calculation composites (one value per sample, by the declared preferred method) in ppm.
    A hole located but with no recorded depth is drawn as its collar only (:func:`_collar_hole`),
    where no specification draws its whole path.
    """

    holes: list[dict] = []
    logs: list[dict] = []
    origin: dict[str, str] = {}
    for support in supports:
        source = Path(support.specification).name
        classes, analyses = support.evidence.classes, support.evidence.analyses
        for row in support.collars.itertuples():
            hole = str(row.hole_id)
            if row.role != "historical" or hole in origin or hole in held:
                continue
            origin[hole] = source
            holes.append(
                _traced_hole(
                    hole,
                    e=float(row.easting),
                    n=float(row.northing),
                    z=float(row.rl_m),
                    depth_m=float(row.depth_m),
                    azimuth_deg=float(row.azimuth_deg),
                    dip_deg=float(row.dip_deg),
                    position_basis=f"{row.position_basis} ({source})",
                    elevation_basis=str(row.elevation_basis),
                    path_basis=str(row.path_basis),
                )
            )
            rows = classes[classes.hole_id == hole]
            channels = _class_channel(
                rows.assign(class_name=rows.class_name.where(rows.class_index >= 0)),
                key="historical_log_class",
                label="Historical log: class read from the description",
                method=f"class read from the description by {source}",
            )
            channels += _analysis_channels(analyses[analyses.hole_id == hole])
            if channels:
                logs.append({"hole_id": hole, "channels": channels})
    for support in supports:
        source = Path(support.specification).name
        for row in support.depthless.itertuples():
            hole = str(row.hole_id)
            if hole in origin or hole in held:
                continue
            origin[hole] = source
            holes.append(
                _collar_hole(
                    hole,
                    e=float(row.easting),
                    n=float(row.northing),
                    z=float(row.rl_m),
                    position_basis=f"{row.position_basis} ({source})",
                    elevation_basis=str(row.elevation_basis),
                )
            )
    return holes, logs, origin


def _traced_hole(
    hole: str,
    *,
    e: float,
    n: float,
    z: float,
    depth_m: float,
    azimuth_deg: float,
    dip_deg: float,
    position_basis: str,
    elevation_basis: str,
    path_basis: str,
) -> dict:
    """A historical hole on its nominal straight path, in the drill-log specification's form."""

    return {
        "id": hole,
        "kind": "historical",
        "e": e,
        "n": n,
        "z": z,
        "depth_m": depth_m,
        "position_basis": position_basis,
        "elevation_basis": elevation_basis,
        "survey_record": HISTORICAL_SURVEY,
        "path_basis": path_basis,
        "surveys": [
            {
                "depth_m": 0.0,
                "azimuth_deg": azimuth_deg % 360.0,
                "dip_deg_below_horizontal": dip_deg,
            }
        ],
    }


def _collar_hole(
    hole: str, *, e: float, n: float, z: float, position_basis: str, elevation_basis: str
) -> dict:
    """A historical hole whose depth was never recorded, in the drill-log specification's form:
    its collar alone, which the page marks on the ground and names as any hole
    (``drill_style.drillhole_path``)."""

    return {
        "id": hole,
        "kind": "historical",
        "collar_only": True,
        "e": e,
        "n": n,
        "z": z,
        "position_basis": position_basis,
        "elevation_basis": elevation_basis,
        "survey_record": COLLAR_ONLY_RECORD,
    }


def register_holes(placed, rock_units, terrain) -> dict[str, Any]:
    """The historical holes of a register of record (``historical_check.place_historical``),
    each placed by the drill specification its placement names, as the deposit check places
    them: the ``holes``, their ``logs`` and the specification each came from (``origin``), in
    :func:`historical_holes`' form, the register's holes not drawn with why (``not_placed``),
    and every hole any placement's reading locates on its maps or field fixes, listed or not,
    with the first such placement and where it puts the hole (``located``).

    Every hole a placement lists and locates is drawn: on its nominal straight path where its
    depth is recorded, as its collar only (:func:`_collar_hole`) where it is not. Its log is the
    register's descriptions, each classed into the first of ``rock_units`` whose word it holds
    (``historical_check.classify_descriptions``), and its analyses the register's, composited
    by the declared preferred method, in ppm. A register hole no placement lists, or whose
    placement does not locate it, is not drawn. ``terrain`` collars every hole.
    """

    from mining_pipeline.core.drilling.historical_check import classify_descriptions
    from mining_pipeline.core.drilling.hole_support import ELEVATION_BASIS, nominal_path, path_basis

    holes: list[dict] = []
    logs: list[dict] = []
    origin: dict[str, str] = {}
    not_placed: dict[str, str] = {}
    method = f"rock unit read from the description by the rock units declared with {placed.register.name}"
    for item in placed.placements:
        source = item.path.name
        evidence = item.evidence
        positions = evidence.positions()
        depthless = {str(row["hole_id"]): row for row in evidence.depthless.to_dict("records")}
        for hole in item.placement.holes:
            position = positions.get(hole)
            if position is None and hole in depthless:
                row = depthless[hole]
                e, n = float(row["easting"]), float(row["northing"])
                z = float(np.asarray(terrain(np.array([e]), np.array([n])), float).ravel()[0])
                if not math.isfinite(z):
                    not_placed[hole] = f"{source}: its collar lies off the view's terrain"
                    continue
                origin[hole] = source
                holes.append(
                    _collar_hole(
                        hole,
                        e=e,
                        n=n,
                        z=z,
                        position_basis=f"{row['position_basis']} ({source})",
                        elevation_basis=ELEVATION_BASIS,
                    )
                )
                continue
            if position is None:
                not_placed[hole] = item.unlocated(hole)
                continue
            try:
                path = nominal_path(position, terrain)
            except ValueError as exc:
                not_placed[hole] = f"{source}: {exc}"
                continue
            origin[hole] = source
            holes.append(
                _traced_hole(
                    hole,
                    e=position.easting,
                    n=position.northing,
                    z=float(path[0, 2]),
                    depth_m=position.length_m,
                    azimuth_deg=position.azimuth_deg,
                    dip_deg=position.dip_deg,
                    position_basis=f"{position.basis} ({source})",
                    elevation_basis=ELEVATION_BASIS,
                    path_basis=path_basis(position),
                )
            )
            classed = classify_descriptions(
                evidence.classes[evidence.classes.hole_id.astype(str) == hole], rock_units
            )
            channels = _class_channel(
                classed.rename(
                    columns={"unit": "class_name", "code": "text", "code_source": "source"}
                ),
                key="historical_rock_unit",
                label="Historical log: rock unit read from the description",
                method=method,
            )
            channels += _analysis_channels(
                evidence.analyses[evidence.analyses.hole_id.astype(str) == hole]
            )
            if channels:
                logs.append({"hole_id": hole, "channels": channels})
    for hole in placed.unlisted():
        not_placed[hole] = f"no placement lists it (in {placed.register.name})"
    located = {
        str(row["hole_id"]): (item.path.name, float(row["easting"]), float(row["northing"]))
        for item in reversed(placed.placements)
        for frame in (item.evidence.holes, item.evidence.depthless)
        for row in frame.to_dict("records")
    }
    return {
        "holes": holes,
        "logs": logs,
        "origin": origin,
        "not_placed": not_placed,
        "located": located,
    }


def _class_channel(rows: pd.DataFrame, *, key: str, label: str, method: str) -> list[dict]:
    """The logged intervals as a categorical channel of their ``class_name``, "not classed"
    where it is missing, each with its recorded description (``text``) beside it."""

    intervals = [
        {
            "from_m": float(row["from_m"]),
            "to_m": float(row["to_m"]),
            "value": "not classed"
            if pd.isna(row["class_name"]) or not str(row["class_name"])
            else str(row["class_name"]).replace("_", " "),
            "source": str(row.get("source") or "historical log"),
            "method": method,
            "notes": "" if pd.isna(row.get("text")) else str(row["text"]),
        }
        for row in rows.to_dict("records")
        if float(row["to_m"]) > float(row["from_m"])
    ]
    if not intervals:
        return []
    return [{"key": key, "label": label, "type": "categorical", "intervals": intervals}]


def _analysis_channels(rows: pd.DataFrame) -> list[dict]:
    if rows.empty:
        return []
    if "composited" in rows:
        rows = rows[rows.composited.astype(bool)]
    channels = []
    for (element, unit), group in rows.groupby(["element", "unit"], sort=True):
        factor = PPM_PER_UNIT.get(str(unit))
        shown = "ppm" if factor is not None else str(unit)
        factor = factor or 1.0
        intervals = []
        for row in group.sort_values("from_m").to_dict("records"):
            if not float(row["to_m"]) > float(row["from_m"]):
                continue
            censored = bool(row.get("censored"))
            limit = finite_float(row.get("detection_limit"))
            if censored:
                qualifier = f"<{limit * factor:g} {shown}" if math.isfinite(limit) else "<DL"
            else:
                qualifier = ""
            intervals.append(
                {
                    "from_m": float(row["from_m"]),
                    "to_m": float(row["to_m"]),
                    "value": None if censored else float(row["value"]) * factor,
                    "qualifier": qualifier,
                    "sample_id": str(row.get("sample_id") or ""),
                    "source": str(row.get("source") or "historical analysis"),
                    "method": str(row.get("method") or ""),
                    "notes": "" if censored else f"register value {row['value']:g} {unit}",
                }
            )
        if intervals:
            key = re.sub(r"[^A-Za-z0-9]+", "_", f"{element}_{shown}").strip("_").casefold()
            channels.append(
                {
                    "key": f"historical_{key}",
                    "label": f"{element}, historical register analyses",
                    "unit": shown,
                    "type": "numeric",
                    "intervals": intervals,
                }
            )
    return channels


def _register_of_record(path: Path | None, epsg: int, terrain) -> dict[str, Any] | None:
    """The holes of the register of record that ``path``'s ``historical`` block names
    (:func:`register_holes`), with the specification's and register's names, the hole
    ids the drill specifications leave to it (``held``: every hole the register holds or the
    block draws) and the placements' reading notes; ``None`` without ``path``."""

    if path is None:
        return None
    from mining_pipeline.core.drilling.historical_check import HistoricalHoles, place_historical
    from mining_pipeline.strict_json import load_json

    path = Path(path).resolve()
    document = load_json(path)
    block = document.get("historical") if isinstance(document, dict) else None
    if not isinstance(block, dict):
        raise ValueError(
            f"{path.name} declares no historical block to draw the register of record from"
        )
    declared = HistoricalHoles.model_validate(block)
    placed = place_historical(declared, base=path.parent, epsg=epsg)
    drawn = register_holes(placed, declared.rock_units, terrain)
    return {
        **drawn,
        "specification": path.name,
        "register": placed.register.name,
        "held": frozenset(placed.registered | set(drawn["origin"])),
        "notes": placed.notes,
    }


def _unlisted_on_maps(register: dict[str, Any], historical: Sequence[dict], extent) -> dict:
    """The holes inside the view's ``extent`` that a placement locates on its maps or field
    fixes but that no placement lists and no drill specification draws, each with why: a
    placement stands only the holes it lists, since each map sheet has an offset of its own, so
    such a hole waits for the register of record's placements to name it."""

    west, south, east, north = extent
    drawn = {hole["id"] for hole in historical} | set(register["not_placed"])
    return {
        hole: f"{source} locates it on its maps, but no placement lists it and no drilling "
        "specification's extent holds it"
        for hole, (source, easting, northing) in sorted(register["located"].items())
        if hole not in drawn and west <= easting <= east and south <= northing <= north
    }


def _without_depthless_notes(notes: Sequence[str], collars: Sequence[str]) -> list[str]:
    """``notes`` without a reading's note that one of ``collars``, drawn as its collar only, was
    not used for want of a depth (``hole_evidence.depthless_note``), whichever specification's
    name heads the note."""

    from mining_pipeline.core.drilling.hole_evidence import depthless_note

    said = tuple(depthless_note(hole) for hole in collars)
    return [note for note in notes if not note.endswith(said)] if said else list(notes)
