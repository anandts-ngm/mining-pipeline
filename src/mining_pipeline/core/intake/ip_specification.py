"""A licence's IP specification as intake sees it: what it declares, and appending to it.

The specification is the native specification of ``ip.process`` (``core/ip/declared_lines``).
Intake reads it to learn which delivered receiver files are declared already and where the
declared lines lie, and appends new declarations, refusing a line id or a receiver file it
already holds. The file is rewritten in the layout it is kept in (indent 2, UTF-8, non-ASCII
characters as themselves) and only when it already has exactly that layout, so an append
changes nothing but the lines it adds.
"""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

import numpy as np


class SpecificationError(ValueError):
    """The specification cannot take a declaration without losing or doubling something."""


@dataclass(frozen=True)
class StationFrame:
    """Where station tables are read from and to: the area's ``ip_survey`` and target CRS."""

    target_epsg: int
    source_crs: Any
    elevation_unit: str = "m"
    vertical_datum: str = "unknown"

    @property
    def source_crs_name(self) -> str:
        from pyproj import CRS

        return CRS.from_user_input(self.source_crs).name if self.source_crs else "undeclared"

    def station_options(self) -> dict[str, Any]:
        return {
            "station_source_crs": self.source_crs,
            "station_elevation_unit": self.elevation_unit,
            "station_vertical_datum": self.vertical_datum,
        }

    def station_points(self, line_id: str, stations: Path) -> np.ndarray:
        """The stations' eastings and northings in the target CRS, in chainage order."""

        from mining_pipeline.core.ip.survey import IpLineDelivery, read_stations

        delivery = IpLineDelivery(line_id, Path(stations).parent, None, Path(stations))
        table = read_stations(
            delivery,
            epsg=self.target_epsg,
            source_crs=self.source_crs,
            elevation_unit=self.elevation_unit,
            vertical_datum=self.vertical_datum,
        )
        return table[["easting", "northing"]].to_numpy(dtype=float)


@dataclass(frozen=True)
class DeclaredLine:
    line_id: str
    receivers: tuple[Path, ...]
    stations: Path
    #: Station positions in the target CRS, in chainage order; None when they could not be read.
    points: np.ndarray | None = field(default=None, compare=False)
    #: Why ``points`` is None.
    unplaced: str = ""


def _key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(path))


@cache
def _sha256(key: str, size: int) -> str:
    from mining_pipeline.core.datasets.run_artifacts import sha256_file

    return sha256_file(Path(key))


def _same_bytes(first: Path, second: Path) -> bool:
    try:
        size = first.stat().st_size
        if second.stat().st_size != size:
            return False
    except OSError:
        return False
    return _sha256(_key(first), size) == _sha256(_key(second), size)


def _declared_files(document: dict, base: Path) -> list[tuple[dict, tuple[Path, ...], Path]]:
    """Each declaration with its receiver files and station table, resolved."""

    from mining_pipeline.core.ip.declared_lines import source_paths

    found = []
    for line in document["lines"]:
        paths = source_paths({**document, "lines": [line]}, base)
        found.append((line, tuple(paths[:-1]), paths[-1]))
    return found


@dataclass(frozen=True)
class Specification:
    path: Path
    document: dict
    #: The folder declared paths are relative to.
    root: Path
    lines: tuple[DeclaredLine, ...]

    @property
    def chargeability(self) -> dict | None:
        """The specification's chargeability declaration, for GDP-32 lines."""

        return self.document.get("chargeability")

    def chargeability_definition(self):
        from mining_pipeline.core.ip.declared_lines import ChargeabilityDeclaration

        declared = self.chargeability
        return ChargeabilityDeclaration(**declared).definition() if declared else None

    def line(self, line_id: str) -> DeclaredLine | None:
        return next(
            (line for line in self.lines if line.line_id.casefold() == line_id.casefold()), None
        )

    def declaring(self, receiver: Path) -> DeclaredLine | None:
        """The declared line holding ``receiver``, by its path or else by its bytes."""

        key = _key(receiver)
        for line in self.lines:
            if key in {_key(path) for path in line.receivers}:
                return line
        for line in self.lines:
            if any(_same_bytes(receiver, path) for path in line.receivers):
                return line
        return None

    def path_text(self, path: Path) -> str:
        """``path`` as a declaration writes it: relative to ``root`` inside it, else absolute."""

        path = Path(os.path.abspath(path))
        root = Path(os.path.abspath(self.root))
        return path.relative_to(root).as_posix() if path.is_relative_to(root) else path.as_posix()


def load_specification(path: Path, frame: StationFrame | None = None) -> Specification:
    """The specification at ``path``, each declared line placed by its station table."""

    from mining_pipeline.core.ip.declared_lines import LineSpec, root_folder

    path = Path(path)
    document = json.loads(path.read_text(encoding="utf-8"))
    LineSpec.model_validate(document)
    lines = []
    for line, receivers, stations in _declared_files(document, path.parent):
        points, unplaced = None, ""
        if frame is not None:
            try:
                points = frame.station_points(line["line_id"], stations)
            except Exception as error:  # noqa: BLE001 - one unreadable table leaves that line unplaced
                unplaced = f"{type(error).__name__}: {error}"
        lines.append(DeclaredLine(line["line_id"], receivers, stations, points, unplaced))
    return Specification(path, document, root_folder(document, path.parent), tuple(lines))


def render(document: dict, newline: str = "\n") -> str:
    return (json.dumps(document, indent=2, ensure_ascii=False) + "\n").replace("\n", newline)


def append_declarations(path: Path, declarations: Sequence[dict]) -> None:
    """Append ``declarations`` to the specification at ``path``, or write nothing.

    A line id the specification declares (in any case), a receiver file it declares, or two
    such among the declarations themselves refuses the whole append, as does a file not kept in
    the layout this writes (its line endings, LF or CRLF, are kept) or one changed while being
    read.
    """

    from mining_pipeline.core.ip.declared_lines import LineSpec

    if not declarations:
        return
    path = Path(path)
    raw = path.read_bytes()
    document = json.loads(raw.decode("utf-8"))
    newline = "\r\n" if b"\r\n" in raw else "\n"
    if render(document, newline).encode("utf-8") != raw:
        raise SpecificationError(
            f"{path.name} is not kept as indent-2 UTF-8 JSON, so rewriting it would change more "
            "than the appended lines; nothing was written"
        )
    held_ids = {str(line["line_id"]).strip().casefold() for line in document["lines"]}
    held_files = {
        _key(receiver)
        for _line, receivers, _stations in _declared_files(document, path.parent)
        for receiver in receivers
    }
    added = {**document, "lines": list(declarations)}
    for line, receivers, _stations in _declared_files(added, path.parent):
        line_id = str(line["line_id"]).strip()
        if line_id.casefold() in held_ids:
            raise SpecificationError(f"{line_id} is already declared; nothing was written")
        held_ids.add(line_id.casefold())
        for receiver in receivers:
            if _key(receiver) in held_files:
                raise SpecificationError(
                    f"{receiver} is already declared for another line; nothing was written"
                )
            held_files.add(_key(receiver))
    document["lines"] = [*document["lines"], *declarations]
    LineSpec.model_validate(document)
    rendered = render(document, newline)
    if json.loads(rendered) != document:
        raise SpecificationError(f"{path.name} would not read back as written; nothing was written")
    if path.read_bytes() != raw:
        raise SpecificationError(
            f"{path.name} changed while it was being read; nothing was written"
        )
    partial = path.with_name(f".{path.name}.{os.getpid()}.part")
    partial.write_bytes(rendered.encode("utf-8"))
    os.replace(partial, path)
