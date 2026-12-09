"""IP lines declared one by one: their receiver files, station table and chargeability.

Discovery (``survey.discover_ip_lines``) pairs a ``<line>_point`` station table with the
receiver files beside it. A survey whose files do not follow that layout declares each line
instead, in the native specification of ``ip.process``::

    {
      "root": "<folder the paths below are relative to>",
      "chargeability": {"receiver": "...", "window_ms": [450, 1100], "unit": "mV/V",
                        "basis": "..."},
      "lines": [
        {"line_id": "Line-4", "receiver_files": ["Line-4/Line-4.raw", "Line-4/Line-4-2.raw"],
         "stations": "Line-4/Line-4.csv", "receiver_line": "4", "area": "Nogoon Tolgoi"}
      ]
    }

Several receiver files of one line are parts of one acquisition and are merged
(``readers.merge_gdp32``). ``chargeability`` declares what a receiver's chargeability measures
when its files do not say (a Zonge GDP-32 dump states neither its window times nor its unit);
a line may declare its own. An IRIS receiver file states its own windows and unit, so a line
read from one takes no declaration: the specification's applies to its GDP-32 lines only, and
one the line declares itself is refused. A declaration may also give the times of the decay
windows the files store (``decay_windows_ms``, ``[start, end]`` per window in the order stored)
and the mV/V of their stored unit (``decay_window_mv_v``), where its basis has settled them, so
the decay can be re-expressed over another receiver's interval. ``receiver_line`` is the ``LINE`` every GDP-32
reading must have been recorded under. The station table's CRS is the project's
``ip_survey.source_crs``.

A pole-dipole or pole-pole line may declare where its remote electrodes stood, in the station
table's CRS, since no receiver file states it::

    "remote_electrodes": {"b": {"easting": 274991.0, "northing": 5012557.0,
                                "elevation_m": 1714.0, "basis": "..."}}

``b`` is the remote current electrode and ``n`` the remote potential electrode. A remote
electrode with no declared position is taken to lie at infinity. The declaration is each line's
own: one specification holds the lines of several areas, each surveyed with its own remote, so a
position given once for every line would place lines it does not belong to.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .contracts import ChargeabilityDefinition, RemoteElectrode, RemoteElectrodes
from .survey import IpLineDelivery

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Coordinate = Annotated[float, Field(allow_inf_nan=False)]


class ChargeabilityDeclaration(BaseModel):
    model_config = ConfigDict(extra="forbid")

    receiver: Text
    window_ms: tuple[float, float]
    unit: Literal["mV/V", "ms"]
    #: The evidence for the window and the unit, since the receiver files do not state them.
    basis: Text
    #: The times of the decay windows the files store, and the mV/V of their stored unit,
    #: where the basis has settled them (``ChargeabilityDefinition.decay_windows_ms``).
    decay_windows_ms: tuple[tuple[float, float], ...] = ()
    decay_window_mv_v: float | None = None

    def definition(self) -> ChargeabilityDefinition:
        return ChargeabilityDefinition(
            receiver=self.receiver,
            window_ms=self.window_ms,
            unit=self.unit,
            basis=self.basis,
            decay_windows_ms=self.decay_windows_ms,
            decay_window_mv_v=self.decay_window_mv_v,
        )


class RemoteElectrodeDeclaration(BaseModel):
    model_config = ConfigDict(extra="forbid")

    easting: Coordinate
    northing: Coordinate
    elevation_m: Coordinate
    #: Where the position comes from (a surveyed peg, the contractor's report), since the
    #: receiver file stores only its remote value for the electrode.
    basis: Text

    def electrode(self) -> RemoteElectrode:
        return RemoteElectrode(
            easting=self.easting,
            northing=self.northing,
            elevation_m=self.elevation_m,
            basis=self.basis,
        )


class RemoteElectrodesDeclaration(BaseModel):
    model_config = ConfigDict(extra="forbid")

    b: RemoteElectrodeDeclaration | None = None
    n: RemoteElectrodeDeclaration | None = None

    @model_validator(mode="after")
    def _placed(self):
        if self.b is None and self.n is None:
            raise ValueError("remote_electrodes places electrode b, n or both")
        return self

    def electrodes(self) -> RemoteElectrodes:
        return RemoteElectrodes(
            b=self.b.electrode() if self.b is not None else None,
            n=self.n.electrode() if self.n is not None else None,
        )


class LineDeclaration(BaseModel):
    model_config = ConfigDict(extra="forbid")

    line_id: Text
    receiver_files: Annotated[list[Text], Field(min_length=1)]
    stations: Text
    receiver_line: Text | None = None
    area: Text | None = None
    chargeability: ChargeabilityDeclaration | None = None
    remote_electrodes: RemoteElectrodesDeclaration | None = None
    #: Why the line is these files, such as the reconciliation that settled it.
    basis: Text | None = None


class LineSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    root: Text | None = None
    chargeability: ChargeabilityDeclaration | None = None
    lines: Annotated[list[LineDeclaration], Field(min_length=1)]

    @model_validator(mode="after")
    def _distinct(self):
        ids = [line.line_id.casefold() for line in self.lines]
        if len(set(ids)) != len(ids):
            raise ValueError("each declared IP line has its own line_id")
        files = [path.casefold() for line in self.lines for path in line.receiver_files]
        if len(set(files)) != len(files):
            raise ValueError("a receiver file belongs to one declared IP line")
        return self


def root_folder(spec: dict, base: Path) -> Path:
    """The folder the declared paths are relative to: ``root``, itself against ``base``."""

    root = str(spec.get("root") or "").strip()
    folder = Path(root).expanduser() if root else Path()
    return folder if folder.is_absolute() else (Path(base) / folder)


def declared_deliveries(spec: dict, base: Path) -> tuple[IpLineDelivery, ...]:
    """The declared lines, their paths resolved against ``root`` (itself against ``base``)."""

    from .readers import IRIS, receiver_format

    parsed = LineSpec.model_validate(spec)
    root = root_folder(spec, base)
    deliveries = []
    for line in parsed.lines:
        receivers = [(root / path).resolve() for path in line.receiver_files]
        stations = (root / line.stations).resolve()
        for path in (*receivers, stations):
            if not path.is_file():
                raise FileNotFoundError(f"{line.line_id}: declared file {path} does not exist")
        declared = line.chargeability or parsed.chargeability
        try:
            iris = receiver_format(receivers[0]) == IRIS
        except ValueError:
            # A file of neither format is refused, with the reader's reason, where the line is
            # read; the declaration only decides which definition the line carries.
            iris = False
        if iris:
            if line.chargeability is not None:
                raise ValueError(
                    f"{line.line_id}: an IRIS receiver file states its own chargeability "
                    "windows and unit, so the line declares none"
                )
            declared = None
        deliveries.append(
            IpLineDelivery(
                line_id=line.line_id,
                folder=stations.parent,
                readings=None,
                stations=stations,
                raw_binary=receivers[0],
                merged_receivers=tuple(receivers[1:]),
                receiver_line=line.receiver_line,
                chargeability=declared.definition() if declared is not None else None,
                area=line.area,
                remote_electrodes=line.remote_electrodes.electrodes()
                if line.remote_electrodes is not None
                else None,
            )
        )
    return tuple(deliveries)


def source_paths(spec: dict, base: Path) -> list[Path]:
    """Every file the declaration names, for the run to bind as inputs."""

    parsed = LineSpec.model_validate(spec)
    root = root_folder(spec, base)
    return [
        (root / path).resolve()
        for line in parsed.lines
        for path in (*line.receiver_files, line.stations)
    ]
