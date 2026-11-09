"""A contractor's IP delivery taken in: its lines found, read, placed and declared.

A delivery folder holds, per line, a receiver file and usually a station table, beside the
contractor's own processing (Res2DInv ``.dat`` and ``.inv``, Geosoft ``.dat`` exports, ``.xyz``
and ``.ply`` models) and pictures. Receiver files are recognised by what they hold
(``readers.receiver_format``: an IRIS binary or a Zonge GDP-32 dump); the contractor's files and
pictures are never opened. A station table is ``<line>_point`` (``.xlsx``, ``.xls``, ``.csv``,
``.txt``) beside the receiver file, or a ``<line>_point`` shapefile there or in a folder inside
it when no table is. A receiver file belongs to the line whose station table its name begins
with; without a table, to its folder's line when its name begins with the folder's name (one
line per folder, as ``AJ-1/AJ-1-L0/AJ-1-L0.bin``), else to a line of its own name.

Each line is read and placed through the path ``ip.process`` takes (``declared_deliveries``,
then ``build_ip_line_support`` into a temporary folder), so a line declared here reads there.
A line is ready to declare only when one receiver file is chosen (an IRIS line is never merged
from several files), it has one station table, it georeferences with every grounded electrode
on a station, it has an area, and neither its line id nor its receiver file (by path or by
bytes) is declared already. A declared line holding a further receiver file that is not
declared is flagged, since that file cannot be declared under the line's id. A line is credited
to an archive only when the archive was extracted and holds the line's receiver files, with their
sizes, beside it.
"""

from __future__ import annotations

import math
import tempfile
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.intake import file_types
from mining_pipeline.core.intake.archives import ARCHIVE_SUFFIXES, ArchivePlan
from mining_pipeline.core.intake.ip_specification import (
    DeclaredLine,
    Specification,
    StationFrame,
)

READY = "ready"
DECLARED = "declared"
FLAGGED = "flagged"
STATION_TABLE_SUFFIXES = (".xlsx", ".xls", ".csv", ".txt")
#: The contractor's own processing and exports: Res2DInv data and models, Geosoft exports, and
#: model point clouds. The pipeline inverts the receiver file itself and never opens these.
CONTRACTOR_SUFFIXES = (".dat", ".inv", ".xyz", ".ply")
#: Tables, vector datasets and their metadata: station or survey files, never receiver files.
_TABLE_SUFFIXES = (
    *STATION_TABLE_SUFFIXES[:3],
    ".shp",
    ".shx",
    ".dbf",
    ".prj",
    ".cpg",
    ".sbn",
    ".sbx",
    ".qix",
    ".xml",
)
#: Two lines whose directions differ by at most this many degrees are parallel.
PARALLEL_DEGREES = 5.0
_SEPARATORS = "-_ ."
_MONTHS = [
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
]


# --------------------------------------------------------------------------- discovery


@dataclass(frozen=True)
class DeliveredLine:
    line_id: str
    folder: Path
    receivers: tuple[Path, ...]
    station_tables: tuple[Path, ...] = ()
    shapefiles: tuple[Path, ...] = ()
    #: Every file under the folder whose name begins with the line id.
    files: tuple[Path, ...] = ()


def _may_open(path: Path) -> bool:
    """Whether a file may be opened to learn whether it is a receiver file."""

    suffix = path.suffix.casefold()
    return not (
        file_types.excluded_kind(path.name)
        # The sidecar of a picture, such as section.jpg.xml, is the picture's.
        or file_types.excluded_kind(path.stem)
        or suffix in CONTRACTOR_SUFFIXES
        or suffix in ARCHIVE_SUFFIXES
        or suffix in file_types.UNLISTABLE_ARCHIVES
        or suffix in _TABLE_SUFFIXES
    )


def _receiver_format(path: Path) -> str | None:
    from mining_pipeline.core.ip.readers import receiver_format

    try:
        return receiver_format(path)
    except ValueError, OSError:
        return None


def _station_line(path: Path) -> str | None:
    """The line a ``<line>_point`` station table or shapefile is named for, or None."""

    if path.suffix.casefold() not in (*STATION_TABLE_SUFFIXES, ".shp"):
        return None
    stem = path.stem
    if not stem.casefold().endswith("_point") or len(stem) <= len("_point"):
        return None
    return stem[: -len("_point")]


def _owner(stem: str, line_ids: Iterable[str]) -> str | None:
    """The longest line id ``stem`` is, or begins with before a separator."""

    folded = stem.casefold()
    matches = [
        line_id
        for line_id in line_ids
        if folded == line_id.casefold()
        or (folded.startswith(line_id.casefold()) and folded[len(line_id)] in _SEPARATORS)
    ]
    return max(matches, key=len, default=None)


def discover(delivery: Path) -> tuple[DeliveredLine, ...]:
    """The lines a delivery folder holds, each with its receiver files and station tables."""

    files = sorted(path for path in Path(delivery).rglob("*") if path.is_file())
    receivers: dict[Path, list[Path]] = defaultdict(list)
    for path in files:
        if _may_open(path) and _receiver_format(path):
            receivers[path.parent].append(path)
    tables: dict[Path, list[tuple[str, Path]]] = defaultdict(list)
    for path in files:
        line_id = _station_line(path)
        if line_id is None:
            continue
        folder = path.parent
        if path.suffix.casefold() == ".shp" and folder not in receivers:
            folder = folder.parent
        tables[folder].append((line_id, path))
    lines = []
    for folder in sorted({*receivers, *tables}):
        names = {line_id.casefold(): line_id for line_id, _path in tables[folder]}
        groups: dict[str, list[Path]] = {key: [] for key in names}
        for receiver in receivers[folder]:
            owner = (
                _owner(receiver.stem, names.values())
                or _owner(receiver.stem, [folder.name])
                or receiver.stem
            )
            names.setdefault(owner.casefold(), owner)
            groups.setdefault(owner.casefold(), []).append(receiver)
        for key, found in groups.items():
            own = [path for line_id, path in tables[folder] if line_id.casefold() == key]
            lines.append(
                DeliveredLine(
                    line_id=names[key],
                    folder=folder,
                    receivers=tuple(found),
                    station_tables=tuple(p for p in own if p.suffix.casefold() != ".shp"),
                    shapefiles=tuple(p for p in own if p.suffix.casefold() == ".shp"),
                    files=tuple(
                        path
                        for path in files
                        if path.is_relative_to(folder) and path.name.casefold().startswith(key)
                    ),
                )
            )
    return tuple(lines)


# --------------------------------------------------------------------------- reading


@dataclass(frozen=True)
class ReceiverRead:
    path: Path
    format: str
    facts: dict[str, Any]
    error: str = ""


def _header_date(text: str, kind: str) -> str | None:
    from mining_pipeline.core.ip.readers import IRIS

    text = text.strip()
    try:
        if kind == IRIS:
            # The IRIS header writes the month first: Nudengiin Khar's lines measured on 5 to 8
            # November 2026 and delivered on 6 and 9 November read 11/5/2026 to 11/8/2026.
            return datetime.strptime(text, "%m/%d/%Y %I:%M:%S %p").date().isoformat()
        return datetime.fromisoformat(text).date().isoformat()
    except ValueError:
        return None


def read_receiver(path: Path, chargeability=None) -> ReceiverRead:
    """One receiver file's facts: readings, date, array, remote electrodes, chargeability.

    ``chargeability`` is the specification's definition, which a GDP-32 dump needs and an
    IRIS file, stating its own, does not take.
    """

    from mining_pipeline.core.ip.geometry import classify_array, line_electrodes
    from mining_pipeline.core.ip.readers import GDP32, IRIS, read_receivers, receiver_format

    kind = receiver_format(path)
    facts: dict[str, Any] = {"file": path.name, "path": str(path), "format": kind}
    try:
        line = read_receivers([path], chargeability=chargeability if kind == GDP32 else None)
    except Exception as error:  # noqa: BLE001 - a file that does not read is reported against its line
        reason = f"{type(error).__name__}: {error}"
        return ReceiverRead(path, kind, {**facts, "error": reason}, reason)
    readings = line.readings
    instrument = str(line.instrument.get("instrument", "")).strip()
    acquired = str(line.instrument.get("acquired", "")).strip()
    remote = [name for name in "BN" if readings[f"remote_{name.lower()}"].astype(bool).any()]
    stored = sorted(
        {
            round(float(value), 2)
            for name in remote
            for value in readings.loc[
                readings[f"remote_{name.lower()}"].astype(bool), f"x_{name.lower()}"
            ]
        }
    )
    electrodes = line_electrodes(readings)
    span = [float(electrodes.min()), float(electrodes.max())] if len(electrodes) else None
    facts.update(
        {
            "instrument": f"IRIS {instrument}".strip() if kind == IRIS else instrument,
            "readings": int(len(readings)),
            "header_date": acquired,
            "dated": _header_date(acquired, kind),
            "array": classify_array(readings),
            "remote_electrodes": remote,
            "remote_stored_at_m": stored,
            "remote_off_line": (
                all(value < span[0] or value > span[1] for value in stored)
                if remote and span
                else None
            ),
            "electrode_span_m": span,
            "chargeability": [
                {"receiver": item.receiver, "window_ms": list(item.window_ms), "unit": item.unit}
                for item in line.chargeability
            ],
        }
    )
    if kind == IRIS:
        located = [
            readings[column].astype(float).abs().gt(0).any()
            for column in ("latitude", "longitude")
            if column in readings
        ]
        facts["gps"] = bool(any(located))
        facts["line_number"] = [_number(value) for value in sorted(set(readings["y_a"]))]
    else:
        facts["receiver_lines"] = sorted(set(readings["line_label"].astype(str)))
    return ReceiverRead(path, kind, facts)


def _number(value) -> float | int:
    value = float(value)
    return int(value) if value.is_integer() else value


# --------------------------------------------------------------------------- placing


@dataclass(frozen=True)
class Placed:
    record: dict[str, Any]
    points: np.ndarray
    chain: np.ndarray
    off_stations: np.ndarray
    notes: tuple[str, ...]


def georeference(
    line_id: str,
    receivers: Sequence[Path],
    stations: Path,
    *,
    frame: StationFrame,
    chargeability: dict | None = None,
    receiver_line: str | None = None,
) -> Placed:
    """The line read and placed as ``ip.process`` would, its support built in a temporary folder."""

    from mining_pipeline.core.ip.declared_lines import declared_deliveries
    from mining_pipeline.core.ip.readers import read_receivers
    from mining_pipeline.core.ip.survey import build_ip_line_support, electrodes_off_stations

    declaration: dict[str, Any] = {
        "line_id": line_id,
        "receiver_files": [str(path) for path in receivers],
        "stations": str(stations),
    }
    if receiver_line is not None:
        declaration["receiver_line"] = receiver_line
    spec: dict[str, Any] = {"lines": [declaration]}
    if chargeability is not None:
        spec["chargeability"] = chargeability
    deliveries = declared_deliveries(spec, Path(stations).parent)
    # GDAL can hold the GeoPackage open on Windows until the process ends; the folder is
    # temporary either way, so a failed clean-up is left to the system.
    with tempfile.TemporaryDirectory(prefix="ip_intake_", ignore_cleanup_errors=True) as scratch:
        support = build_ip_line_support(
            (),
            Path(scratch),
            data_prefix="IP_INTAKE",
            target_epsg=frame.target_epsg,
            deliveries=deliveries,
            **frame.station_options(),
        )
    if support is None:
        raise ValueError(f"{line_id}: no line was built")
    record = {k: v for k, v in support.lines.iloc[0].to_dict().items() if k != "geometry"}
    stations_frame = support.stations.sort_values("station_m")
    chain = stations_frame["station_m"].to_numpy(dtype=float)
    delivery = deliveries[0]
    line = read_receivers(
        delivery.receivers,
        chargeability=delivery.chargeability,
        receiver_line=delivery.receiver_line,
    )
    return Placed(
        record=record,
        points=stations_frame[["easting", "northing"]].to_numpy(dtype=float),
        chain=chain,
        off_stations=electrodes_off_stations(line.readings, chain),
        notes=tuple(support.notes),
    )


def azimuth(points: np.ndarray) -> float:
    """Degrees clockwise from grid north, from the first station to the last."""

    east, north = points[-1] - points[0]
    return float(np.degrees(np.arctan2(east, north)) % 360.0)


def _compass(vector: np.ndarray) -> str:
    bearing = float(np.degrees(np.arctan2(vector[0], vector[1])) % 360.0)
    return ("north", "east", "south", "west")[int(((bearing + 45.0) % 360.0) // 90.0)]


def relative_position(
    points: np.ndarray, declared: Sequence[DeclaredLine]
) -> dict[str, Any] | None:
    """Where a line lies against the nearest declared line.

    ``distance_m`` is the shortest distance between the two station polylines, so 0 when they
    cross, and ``angle_deg`` the angle between their directions (first to last station). For a
    parallel pair, ``offset_m`` is the range of the line's stations' perpendicular distances
    from the declared line's direction through its first station, ``side`` the compass side
    they lie on (``astride`` when on both), and ``overlap_m`` the length along that direction
    both lines cover. Across lines that are not parallel those three mean nothing and are None.
    """

    from shapely.geometry import LineString

    line = LineString(points)
    placed = [item for item in declared if item.points is not None and len(item.points) > 1]
    if len(points) < 2 or not placed:
        return None
    distance, nearest = min(
        ((line.distance(LineString(item.points)), item) for item in placed),
        key=lambda pair: (pair[0], pair[1].line_id),
    )
    assert nearest.points is not None
    other = nearest.points
    along = (other[-1] - other[0]) / np.linalg.norm(other[-1] - other[0])
    own = (points[-1] - points[0]) / np.linalg.norm(points[-1] - points[0])
    angle = float(np.degrees(np.arccos(min(1.0, abs(float(along @ own))))))
    position: dict[str, Any] = {
        "nearest_line": nearest.line_id,
        "distance_m": round(float(distance), 1),
        "angle_deg": round(angle, 1),
        "parallel": angle <= PARALLEL_DEGREES,
        "offset_m": None,
        "side": None,
        "overlap_m": None,
    }
    if not position["parallel"]:
        return position
    normal = np.array([along[1], -along[0]])
    offsets = (points - other[0]) @ normal
    mine = (points - other[0]) @ along
    theirs = (other - other[0]) @ along
    overlap = min(mine.max(), theirs.max()) - max(mine.min(), theirs.min())
    if offsets.min() > 0 or offsets.max() < 0:
        side = _compass(normal if offsets.min() > 0 else -normal)
        reach = sorted((float(np.abs(offsets).min()), float(np.abs(offsets).max())))
    else:
        side, reach = "astride", [float(offsets.min()), float(offsets.max())]
    position.update(
        offset_m=[round(value, 1) for value in reach],
        side=side,
        overlap_m=round(max(0.0, float(overlap)), 1),
    )
    return position


# --------------------------------------------------------------------------- inspection


@dataclass
class LineReport:
    line_id: str
    folder: Path
    status: str = FLAGGED
    area: str | None = None
    archive: str | None = None
    receivers: list[dict[str, Any]] = field(default_factory=list)
    receiver_files: list[str] = field(default_factory=list)
    stations: str | None = None
    declared_as: list[str] = field(default_factory=list)
    placed: dict[str, Any] = field(default_factory=dict)
    position: dict[str, Any] | None = None
    flags: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    declaration: dict[str, Any] | None = None

    def record(self) -> dict[str, Any]:
        return {**asdict(self), "folder": str(self.folder)}


def _area(line_id: str, areas: Mapping[str, str]) -> str | None:
    matches = [prefix for prefix in areas if line_id.casefold().startswith(prefix.casefold())]
    return areas[max(matches, key=len)] if matches else None


def _human_date(iso: str | None) -> str | None:
    if not iso:
        return None
    day = date.fromisoformat(iso)
    return f"{day.day} {_MONTHS[day.month - 1]} {day.year}"


def _describe(read: ReceiverRead, *, human: bool = False) -> str:
    facts = read.facts
    if read.error:
        return f"{read.path.name} (unreadable: {read.error})"
    day = _human_date(facts.get("dated")) if human else facts.get("dated")
    dated = f", dated {day}" if day else ""
    return f"{read.path.name} ({facts['array']}, {facts['readings']} readings{dated})"


def _matches(path: Path, name: str, delivery: Path) -> bool:
    wanted = name.replace("\\", "/").casefold()
    relative = path.relative_to(delivery).as_posix().casefold()
    return wanted in (path.name.casefold(), relative, path.as_posix().casefold())


def chosen_receivers(
    lines: Sequence[DeliveredLine], choices: Mapping[str, Sequence[str]], delivery: Path
) -> dict[str, tuple[Path, ...]]:
    """The receiver files ``--receiver LINE=FILE`` names, by line id folded to lower case."""

    by_id = {line.line_id.casefold(): line for line in lines}
    chosen = {}
    for line_id, names in choices.items():
        line = by_id.get(line_id.casefold())
        if line is None:
            raise ValueError(f"--receiver names line {line_id}, which the delivery does not hold")
        picked = []
        for name in names:
            found = [path for path in line.receivers if _matches(path, name, delivery)]
            if len(found) != 1:
                held = ", ".join(path.name for path in line.receivers) or "none"
                raise ValueError(
                    f"--receiver {line_id}={name} names no single receiver file of the line "
                    f"(it holds {held})"
                )
            picked.append(found[0])
        chosen[line_id.casefold()] = tuple(dict.fromkeys(picked))
    return chosen


def _no_table(line: DeliveredLine, reads: Sequence[ReceiverRead]) -> str:
    from mining_pipeline.core.ip.readers import IRIS

    wanted = f"{line.line_id}_point.xlsx/.xls/.csv/.txt or a {line.line_id}_point shapefile"
    text = f"no station table ({wanted}), so the line cannot be placed and is not declared"
    iris = [read for read in reads if read.format == IRIS and not read.error]
    if iris and not any(read.facts.get("gps") for read in iris):
        numbers = sorted({n for read in iris for n in read.facts.get("line_number", [])})
        text += (
            "; its IRIS file holds no GPS either: its x is metres along the line and its y the "
            f"line number ({', '.join(f'{n:g}' for n in numbers)})"
        )
    return text


def inspect_line(
    line: DeliveredLine,
    spec: Specification,
    *,
    frame: StationFrame,
    delivery: Path,
    areas: Mapping[str, str] | None = None,
    chosen: Sequence[Path] = (),
    archives: Sequence[ArchivePlan] = (),
    today: date | None = None,
) -> LineReport:
    from mining_pipeline.core.ip.readers import GDP32, IRIS

    report = LineReport(line.line_id, line.folder, area=_area(line.line_id, areas or {}))
    report.archive = next(
        (
            plan.archive.name
            for plan in archives
            if line.receivers and all(plan.holds(path) for path in line.receivers)
        ),
        None,
    )
    definition = spec.chargeability_definition()
    reads = [read_receiver(path, definition) for path in line.receivers]
    report.receivers = [read.facts for read in reads]
    declared = {}
    for path in line.receivers:
        holder = spec.declaring(path)
        if holder is not None:
            declared[path] = holder
    several = len(line.receivers) > 1
    if declared:
        report.declared_as = sorted({holder.line_id for holder in declared.values()})
        report.receiver_files = [str(path) for path in declared]
        report.stations = str(next(iter(declared.values())).stations)
        named = ", ".join(f"{path.name} as {holder.line_id}" for path, holder in declared.items())
        new = [read for read in reads if read.path not in declared]
        if new:
            # A line already declared is never declared again, so neither --receiver nor --write
            # can take a new receiver file beside its declared one; it is flagged, or it would
            # pass unseen.
            report.flags.append(
                f"{'; '.join(_describe(read) for read in new)} "
                f"{'is' if len(new) == 1 else 'are'} not declared, beside the specification's "
                f"{named}; that line id is taken, so --receiver and --write cannot declare "
                f"{'it' if len(new) == 1 else 'them'}: give the acquisition a line id of its own "
                "(its own folder and station table) and run intake again"
            )
            return report
        report.status = DECLARED
        if several:
            report.flags.append(
                f"{len(reads)} receiver files: {'; '.join(_describe(r) for r in reads)}; the "
                f"specification declares {named}"
            )
        return report
    clash = spec.line(line.line_id)
    if clash is not None:
        report.flags.append(
            f"line id {clash.line_id} is already declared, with "
            f"{', '.join(path.name for path in clash.receivers)}; give this acquisition its own "
            "line id"
        )
    picked = list(chosen) or (list(line.receivers) if len(line.receivers) == 1 else [])
    if not line.receivers:
        report.flags.append("no receiver file (an IRIS binary or a GDP-32 dump) beside it")
    elif several and not chosen:
        rule = (
            "an IRIS line is never merged from several files, so it is declared only when "
            f"--receiver {line.line_id}=<file> names the one to declare"
            if any(read.format == IRIS for read in reads)
            else "GDP-32 dumps are merged as parts of one acquisition only when --receiver "
            f"{line.line_id}=<file> names each of them"
        )
        report.flags.append(
            f"{len(reads)} receiver files: {'; '.join(_describe(r) for r in reads)}; {rule}"
        )
    by_path = {read.path: read for read in reads}
    picked_reads = [by_path[path] for path in picked]
    report.receiver_files = [str(path) for path in picked]
    merged_iris = len(picked) > 1 and any(read.format == IRIS for read in picked_reads)
    if merged_iris:
        report.flags.append("an IRIS line is read from one receiver file; name only one")
    report.flags.extend(
        f"{read.path.name} does not read: {read.error}" for read in picked_reads if read.error
    )
    stations = None
    candidates = line.station_tables or line.shapefiles
    if not candidates:
        report.flags.append(_no_table(line, reads))
    elif len(candidates) > 1:
        report.flags.append(
            f"{len(candidates)} station tables ({', '.join(p.name for p in candidates)}); "
            "keep the one that places the line"
        )
    else:
        stations = candidates[0]
        report.stations = str(stations)
    receiver_line = None
    if picked_reads and all(read.format == GDP32 and not read.error for read in picked_reads):
        labels = sorted({label for r in picked_reads for label in r.facts["receiver_lines"]})
        if len(labels) == 1:
            receiver_line = labels[0]
        else:
            report.flags.append(f"its readings were recorded under several LINE labels: {labels}")
    if report.area is None:
        report.flags.append(f"no area for {line.line_id}: give --area PREFIX=Name")
    readable = picked_reads and not merged_iris and not any(read.error for read in picked_reads)
    if stations is not None and readable:
        try:
            placed = georeference(
                line.line_id,
                picked,
                stations,
                frame=frame,
                chargeability=spec.chargeability,
                receiver_line=receiver_line,
            )
        except Exception as error:  # noqa: BLE001 - the reason is the report
            report.flags.append(f"it does not georeference: {type(error).__name__}: {error}")
        else:
            _place(report, placed, spec, frame)
    if not report.flags:
        report.status = READY
        report.declaration = declaration(
            report,
            spec,
            line=line,
            picked=picked_reads,
            others=[read for read in reads if read.path not in picked],
            stations=stations,
            delivery=delivery,
            receiver_line=receiver_line,
            today=today or date.today(),
        )
    return report


def _place(report: LineReport, placed: Placed, spec: Specification, frame: StationFrame) -> None:
    record = placed.record
    report.placed = {
        "readings": int(record["raw_readings"]),
        "stations": int(record["station_count"]),
        "station_from_m": float(record["station_from_m"]),
        "station_to_m": float(record["station_to_m"]),
        "spacing_m": float(record["electrode_spacing_m"]),
        "length_m": float(record["length_m"]),
        "azimuth_deg": round(azimuth(placed.points), 1),
        "station_crs": frame.source_crs_name,
        "electrodes_off_stations_m": [float(value) for value in placed.off_stations],
    }
    report.notes = list(placed.notes)
    report.position = relative_position(placed.points, spec.lines)
    if len(placed.off_stations):
        count = len(placed.off_stations)
        shown = ", ".join(f"{value:g}" for value in placed.off_stations[:6])
        report.flags.append(
            f"{count} electrode position{' lies' if count == 1 else 's lie'} on no station of "
            f"{Path(report.stations or '').name} ({shown} m)"
        )


def inspect_delivery(
    delivery: Path,
    spec: Specification,
    *,
    frame: StationFrame,
    areas: Mapping[str, str] | None = None,
    choices: Mapping[str, Sequence[str]] | None = None,
    archives: Sequence[ArchivePlan] = (),
    today: date | None = None,
) -> list[LineReport]:
    """Every line of the delivery, read, placed and checked against the specification."""

    delivery = Path(delivery)
    lines = discover(delivery)
    chosen = chosen_receivers(lines, choices or {}, delivery)
    reports = [
        inspect_line(
            line,
            spec,
            frame=frame,
            delivery=delivery,
            areas=areas,
            chosen=chosen.get(line.line_id.casefold(), ()),
            archives=archives,
            today=today,
        )
        for line in lines
    ]
    ready: dict[str, list[LineReport]] = defaultdict(list)
    for report in reports:
        if report.status == READY:
            ready[report.line_id.casefold()].append(report)
    for twins in ready.values():
        if len(twins) > 1:
            for report in twins:
                report.status, report.declaration = FLAGGED, None
                report.flags.append(
                    f"line id {report.line_id} is found {len(twins)} times in the delivery"
                )
    return reports


# --------------------------------------------------------------------------- declaration


def _chargeability_sentence(reads: Sequence[ReceiverRead]) -> str:
    from mining_pipeline.core.ip.readers import IRIS

    stated = sorted(
        {
            f"{item['receiver']} over {item['window_ms'][0]:g}-{item['window_ms'][1]:g} ms, "
            f"in {item['unit']}"
            for read in reads
            for item in read.facts["chargeability"]
        }
    )
    if reads[0].format == IRIS:
        return (
            f"The file states its chargeability ({'; '.join(stated)}), so the line takes no "
            "declaration."
        )
    return (
        f"Its chargeability is the specification's declaration ({'; '.join(stated)}), as a "
        "GDP-32 dump states neither its window nor its unit."
    )


def _position_sentence(report: LineReport) -> str:
    placed = report.placed
    sentence = (
        f"Its station table ({Path(report.stations or '').name}, read in "
        f"{placed['station_crs']}) places it at azimuth {placed['azimuth_deg']:.1f}"
    )
    position = report.position
    if position is None:
        return sentence + "; no declared line could be placed to compare it with."
    nearest = f"{position['nearest_line']}, the nearest declared line"
    if not position["parallel"]:
        where = (
            f"crossing {nearest}, at {position['angle_deg']:.0f} degrees"
            if position["distance_m"] == 0
            else f"at {position['angle_deg']:.0f} degrees to {nearest}, "
            f"{position['distance_m']:.0f} m from it"
        )
        return f"{sentence}, {where}."
    low, high = position["offset_m"]
    overlap = position["overlap_m"]
    along = f" over {overlap:.0f} m of its length" if overlap > 0 else ", beside no part of it"
    if position["side"] == "astride":
        where = f"parallel to {nearest} and astride it ({low:.0f} to {high:.0f} m)"
    else:
        reach = f"{low:.0f} m" if round(low) == round(high) else f"{low:.0f}-{high:.0f} m"
        where = f"parallel to {nearest}, and {reach} {position['side']} of it"
    return f"{sentence}, {where}{along}."


def declaration(
    report: LineReport,
    spec: Specification,
    *,
    line: DeliveredLine,
    picked: Sequence[ReceiverRead],
    others: Sequence[ReceiverRead],
    stations: Path | None,
    delivery: Path,
    receiver_line: str | None,
    today: date,
) -> dict[str, Any]:
    """The line's declaration for the specification, with a factual ``basis``."""

    assert stations is not None and picked
    first = picked[0].facts
    placed = report.placed
    if report.archive:
        source = f"{delivery.name}/{report.archive}, extracted beside it"
    else:
        source = f"{delivery.name}/{line.folder.relative_to(delivery).as_posix()}"
    article = "an" if first["instrument"][:1].casefold() in "aeiou" else "a"
    dated = _human_date(first["dated"])
    remote = first["remote_electrodes"]
    parts = [
        f"Taken in on {_human_date(today.isoformat())} from {source}: {article} "
        f"{first['instrument']} {first['array']} line, "
        f"{f'its file dated {dated}' if dated else 'its file header giving no date'}, "
        f"{placed['readings']} readings over {placed['stations']} stations "
        f"{placed['spacing_m']:g} m apart (stations {placed['station_from_m']:g} to "
        f"{placed['station_to_m']:g})"
        + (
            f", the remote {' and '.join(remote)} electrode{'s' if len(remote) > 1 else ''} "
            "off the line"
            if remote and first["remote_off_line"]
            else ""
        )
        + ", every electrode on a station.",
        _position_sentence(report),
        _chargeability_sentence(picked),
    ]
    if others:
        parts.append(
            f"{'; '.join(_describe(read, human=True) for read in others)} "
            f"{'is' if len(others) == 1 else 'are'} not read: the owner named "
            f"{', '.join(read.path.name for read in picked)}."
        )
    used = {*(read.path for read in picked), *(read.path for read in others), stations}
    if stations.suffix.casefold() == ".shp":
        used |= {path for path in line.files if path.with_suffix("") == stations.with_suffix("")}
    rest = _other_files([path for path in line.files if path not in used], line.folder)
    if rest:
        parts.append(f"The folder's other files ({rest}) are not read.")
    declared: dict[str, Any] = {
        "line_id": line.line_id,
        "receiver_files": [spec.path_text(read.path) for read in picked],
        "stations": spec.path_text(stations),
    }
    if receiver_line is not None:
        declared["receiver_line"] = receiver_line
    declared["area"] = report.area
    declared["basis"] = " ".join(parts)
    return declared


def _other_files(paths: Sequence[Path], folder: Path) -> str:
    """Files by suffix, and the folders inside ``folder`` they lie in by name."""

    suffixes = sorted({path.suffix or path.name for path in paths if path.parent == folder})
    folders = sorted({path.relative_to(folder).parts[0] for path in paths if path.parent != folder})
    named = [*suffixes, *(f"the {name} folder" for name in folders)]
    return ", ".join(named[:-1]) + f" and {named[-1]}" if len(named) > 1 else "".join(named)


# --------------------------------------------------------------------------- report


def _short_chargeability(facts: Mapping[str, Any]) -> str:
    return "; ".join(
        f"{item['receiver']} {item['window_ms'][0]:g}-{item['window_ms'][1]:g} ms {item['unit']}"
        for item in facts.get("chargeability", ())
    )


def _cell(value: Any) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return "-"
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def report_table(reports: Sequence[LineReport]) -> str:
    """A fixed-width table of the lines, each line's flags below it."""

    header = (
        "line",
        "status",
        "receiver",
        "readings",
        "stations",
        "spacing",
        "length",
        "azimuth",
        "nearest",
        "offset",
        "parallel",
        "overlap",
        "dated",
        "array",
        "remote",
        "chargeability",
    )
    rows = []
    for report in reports:
        chosen = [
            facts
            for facts in report.receivers
            if facts["path"] in report.receiver_files or len(report.receivers) == 1
        ]
        facts = chosen[0] if chosen else {}
        placed, position = report.placed, report.position or {}
        offset = position.get("offset_m")
        rows.append(
            (
                report.line_id,
                report.status
                + (f" as {', '.join(report.declared_as)}" if report.declared_as else ""),
                ", ".join(Path(p).name for p in report.receiver_files)
                or f"{len(report.receivers)} files",
                _cell(placed.get("readings", facts.get("readings"))),
                _cell(placed.get("stations")),
                _cell(placed.get("spacing_m")),
                _cell(placed.get("length_m")),
                _cell(placed.get("azimuth_deg")),
                f"{position['nearest_line']} ({position['distance_m']:.0f} m)" if position else "-",
                f"{offset[0]:.0f} to {offset[1]:.0f} {position['side']}" if offset else "-",
                _cell(position.get("parallel")),
                _cell(position.get("overlap_m")),
                _cell(facts.get("dated")),
                _cell(facts.get("array")),
                ",".join(facts.get("remote_electrodes", ())) or "-",
                _short_chargeability(facts) or "-",
            )
        )
    widths = [max(len(str(row[i])) for row in (header, *rows)) for i in range(len(header))]
    text = ["  ".join(str(value).ljust(width) for value, width in zip(header, widths, strict=True))]
    for report, row in zip(reports, rows, strict=True):
        text.append(
            "  ".join(str(value).ljust(width) for value, width in zip(row, widths, strict=True))
        )
        text.extend(f"    ! {flag}" for flag in report.flags)
    return "\n".join(line.rstrip() for line in text)
