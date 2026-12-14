"""Receiver data readers, preserving measurements and acquisition metadata.

A receiver file is read by what it holds, not by its name: an IRIS binary opens with its format
version, a Zonge GDP-32 text dump with a record number and a ``TDIP``/``SYNC`` header. Both give
the same canonical readings (electrode chainages, Vp, I, ``r_ohm``, ``m_mv_v`` and ``q``), and
each line's readings carry the chargeability definition they were measured under.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .contracts import FULL_SCALE_FIELD, ChargeabilityDefinition, RemoteElectrodes

IRIS = "iris_binary"
GDP32 = "zonge_gdp32"
#: The fields that name a GDP-32 reading: two dumps of one receiver memory hold it alike.
GDP32_IDENTITY = ("record", "acquired", "tx_station_m", "rx_station_m", "channel", "n")
#: Fields that place a reading in its dump, not part of what was measured.
_LOCATORS = {"reading", "source_line", "record_line_start", "record_line_end"}
#: What each merged dump's own decoding found, kept per file.
_FILE_FACTS = (
    "acquired",
    "acquired_last",
    "records",
    "sync_records",
    "rx_inconsistent_records",
    "window_columns_without_channel_row",
)


def read_elrec_bin(
    path: Path, *, cache_root: Path | None = None, preserve_provenance: bool = False
):
    """Read native receiver values; opt in to original byte locators and transport IDs.

    Each reading's chargeability at a limit of the receiver's range is marked in
    ``FULL_SCALE_FIELD``, the range being the IRIS receiver's own, and its stored total is set
    against the mean of its stored windows (``iris_binary.window_closure``)."""
    from .iris_binary import WINDOW_CLOSURE_FIELDS, at_full_scale, window_closure
    from .normalization import ip_scientific_contract, normalize_ip

    data = normalize_ip(Path(path), cache_root=cache_root)
    frame = (
        data.frame_with_provenance("readings")
        if preserve_provenance
        else data.frame("readings").drop(
            columns=["source_byte_start", "source_byte_end"], errors="ignore"
        )
    )
    closure = window_closure(frame["m_mv_v"], frame["windows_ms"], frame["window_m_mv_v"])
    for name, values in zip(WINDOW_CLOSURE_FIELDS, closure, strict=True):
        frame[name] = values
    for name in ("windows_ms", "window_m_mv_v"):
        frame[name] = [json.dumps(list(values)) for values in frame[name]]
    frame[FULL_SCALE_FIELD] = at_full_scale(frame["m_mv_v"])
    frame.attrs["normalized_dataset"] = str(data.directory)
    contract = ip_scientific_contract(data)
    frame.attrs["scientific_contract"] = contract.model_dump(mode="json")
    frame.attrs["scientific_contract_fingerprint"] = contract.fingerprint()
    frame.attrs["scientific_contract_scope"] = (
        "native normalized readings payload; public JSON window serialization is presentation"
    )
    return dict(data.metadata["instrument"]), frame


def receiver_format(path: Path) -> str:
    """``iris_binary`` or ``zonge_gdp32``, from the file's opening bytes."""

    from . import iris_binary, zonge_gdp32

    with Path(path).open("rb") as stream:
        head = stream.read(256)
    if len(head) >= 4 and int.from_bytes(head[:4], "little") == iris_binary.FORMAT_VERSION:
        return IRIS
    if zonge_gdp32.is_gdp32_text(head):
        return GDP32
    raise ValueError(f"{Path(path).name} is neither an IRIS receiver file nor a GDP-32 dump")


def iris_chargeability(frame) -> tuple[ChargeabilityDefinition, ...]:
    """The definitions an IRIS file's readings were measured under, from their own windows.

    The receiver stores each reading's delay and twenty window durations, and its M is the
    duration-weighted mean of those windows.
    """

    spans = set()
    for delay, windows in zip(frame["mdelay_ms"], frame["windows_ms"], strict=True):
        durations = json.loads(windows) if isinstance(windows, str) else list(windows)
        spans.add((round(float(delay), 3), round(float(delay) + float(sum(durations)), 3)))
    # The receiver's header text is no identity: Nergui Undur's Elrec Pro files read "Elrec Pro",
    # "Created at <time>" or "Unknown system ..." for one instrument and one window programme.
    return tuple(
        ChargeabilityDefinition(
            receiver="IRIS M",
            window_ms=span,
            unit="mV/V",
            basis="M is the duration-weighted mean of the twenty windows the file stores",
        )
        for span in sorted(spans)
    )


@dataclass(frozen=True)
class LineReadings:
    """One line's canonical readings from every receiver file that holds part of it."""

    instrument: dict[str, Any]
    readings: Any
    sources: tuple[Path, ...]
    chargeability: tuple[ChargeabilityDefinition, ...]
    #: How the files' readings were combined; empty for a single file.
    merge: dict[str, Any] = field(default_factory=dict)

    @property
    def chargeability_label(self) -> str:
        return "; ".join(sorted({item.label for item in self.chargeability}))

    def chargeability_record(self) -> list[dict[str, Any]]:
        return [item.record() for item in self.chargeability]


def read_receivers(
    paths, *, chargeability: ChargeabilityDefinition | None = None, receiver_line=None
) -> LineReadings:
    """A line's readings from its receiver files; several GDP-32 dumps are merged.

    A GDP-32 dump states neither its chargeability window nor its unit, so ``chargeability``
    must declare them. ``receiver_line`` is the ``LINE`` every GDP-32 reading's setup must name.
    """

    from .gdp32_normalization import read_gdp32

    paths = tuple(Path(p) for p in paths)
    if not paths:
        raise ValueError("a line needs at least one receiver file")
    formats = {receiver_format(path) for path in paths}
    if formats == {IRIS}:
        if len(paths) > 1:
            raise ValueError(
                "IRIS receiver files of one line are not merged; a further file is a repeat "
                "acquisition, compared with the line"
            )
        if receiver_line is not None:
            raise ValueError("an IRIS receiver file names no line to check")
        instrument, frame = read_elrec_bin(paths[0])
        return LineReadings(instrument, frame, paths, iris_chargeability(frame))
    if formats != {GDP32}:
        raise ValueError("one line's receiver files must share one format")
    if chargeability is None:
        raise ValueError(
            f"{paths[0].name}: a GDP-32 dump states neither its chargeability window nor its "
            "unit; the line must declare them"
        )
    parts = [(path, *read_gdp32(path, chargeability=chargeability)) for path in paths]
    for path, _metadata, frame in parts:
        labels = set(frame["line_label"].astype(str))
        if receiver_line is not None and labels != {str(receiver_line)}:
            raise ValueError(
                f"{path.name}: its readings were recorded under LINE {sorted(labels)}, "
                f"not the declared LINE {receiver_line}"
            )
    frame, merge = merge_gdp32([(path, frame) for path, _metadata, frame in parts])
    instrument = dict(parts[0][1])
    if len(parts) > 1:
        instrument["files"] = [
            {key: metadata[key] for key in _FILE_FACTS} | {"file": path.name}
            for path, metadata, _frame in parts
        ]
    return LineReadings(instrument, frame, paths, (chargeability,), merge)


def merge_gdp32(parts) -> tuple[Any, dict[str, Any]]:
    """The union of several dumps of one acquisition, each reading held once.

    Two dumps of one receiver memory hold a reading alike: the same record number, time,
    stations, channel and separation, with equal values. A reading with the same identity but
    different values is a conflict no merge can settle, and is refused.
    """

    import pandas as pd

    names = [Path(path).name for path, _frame in parts]
    if len(parts) == 1:
        frame = parts[0][1].copy()
        frame["source_file"] = names[0]
        return frame, {}
    if len({float(f["dipole_length_m"].iloc[0]) for _p, f in parts}) != 1:
        raise ValueError("the merged dumps place their electrodes at different dipole lengths")
    tagged = []
    for name, (_path, frame) in zip(names, parts, strict=True):
        frame = frame.copy()
        frame["source_file"] = name
        tagged.append(frame)
    stacked = pd.concat(tagged, ignore_index=True)
    measured = [c for c in stacked.columns if c not in _LOCATORS | {"source_file"}]
    keys = list(GDP32_IDENTITY)
    for key, group in stacked.groupby(keys, sort=False):
        if len(group) > 1 and len(group[measured].astype(str).drop_duplicates()) > 1:
            raise ValueError(f"the dumps disagree on reading {dict(zip(keys, key, strict=True))}")
    holders = stacked.groupby(keys, sort=False)["source_file"].agg(lambda s: ", ".join(s))
    merged = stacked.drop_duplicates(keys).set_index(keys)
    merged["source_file"] = holders
    merged = merged.reset_index().sort_values(["record", "channel"], kind="stable")
    merged = merged[stacked.columns].reset_index(drop=True)
    merged["reading"] = range(1, len(merged) + 1)
    files = []
    for name, frame in zip(names, tagged, strict=True):
        records = set(frame["record"])
        others = set(stacked.loc[stacked["source_file"] != name, "record"])
        identity = set(map(tuple, frame[keys].to_numpy().tolist()))
        other_identity = set(
            map(tuple, stacked.loc[stacked["source_file"] != name, keys].to_numpy().tolist())
        )
        files.append(
            {
                "file": name,
                "records": len(records),
                "channel_readings": len(frame),
                "records_only_here": len(records - others),
                "channel_readings_only_here": len(identity - other_identity),
            }
        )
    shared = merged["source_file"].str.contains(",")
    record_holders = merged.groupby("record")["source_file"].agg(
        lambda s: len({part for value in s for part in value.split(", ")})
    )
    return merged, {
        "files": files,
        "records": int(merged["record"].nunique()),
        "channel_readings": len(merged),
        "records_in_every_file": int((record_holders == len(parts)).sum()),
        "channel_readings_in_several_files": int(shared.sum()),
        "rule": "readings with equal record number, time, stations, channel and separation are one reading and must agree in every value",
    }


def receiver_files(line) -> tuple[Path, ...]:
    """Every receiver file of a line record: its own, then the ones merged with it."""

    first = receiver_file(line)
    if first is None:
        return ()
    merged = line.get("merged_files") or ""
    return (first, *(Path(p) for p in (json.loads(merged) if merged else ())))


def read_line(line) -> LineReadings | None:
    """The canonical readings of a line record written by ``survey.build_ip_line_support``."""

    paths = receiver_files(line)
    if not paths:
        return None
    declared = line.get("chargeability_declaration") or ""
    receiver_line = line.get("receiver_line") or None
    return read_receivers(
        paths,
        chargeability=ChargeabilityDefinition(**json.loads(declared)) if declared else None,
        receiver_line=receiver_line,
    )


def remote_electrodes(line) -> RemoteElectrodes | None:
    """The remote electrodes a line record places, in the project's CRS; ``None`` where the
    line declared none (a record read back from a GeoPackage holds no text there)."""

    declared = line.get("remote_electrodes")
    if not isinstance(declared, str) or not declared:
        return None
    return RemoteElectrodes(**json.loads(declared))


def receiver_file(line):
    """Resolve the acquisition recorded during discovery, retaining legacy support tables."""
    source = line.get("source_file")
    folder = Path(str(line.get("source_folder") or ""))
    if isinstance(source, str) and source:
        path = Path(source)
        path = path if path.is_absolute() else folder / path
        if not path.is_file():
            raise FileNotFoundError(path)
        return path
    line_id = str(line["line_id"]).casefold()
    candidates = (
        [p for p in folder.iterdir() if p.suffix.casefold() == ".bin"] if folder.is_dir() else []
    )
    exact = [p for p in candidates if p.stem.casefold() == line_id]
    if len(exact) == 1:
        return exact[0]
    if len(candidates) == 1:
        return candidates[0]
    if candidates:
        raise ValueError(f"{line['line_id']}: ambiguous receiver files in {folder}")
    return None
