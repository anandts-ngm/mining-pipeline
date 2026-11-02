"""Receiver observations before electrode positioning, QC or inversion."""

from pathlib import Path

import numpy as np

from mining_pipeline.core.datasets.normalized_data import NormalizedData, normalize, require_columns
from mining_pipeline.core.datasets.scientific_contract import (
    OriginalRecordLocator,
    QualityDeclaration,
    QuantityDeclaration,
    ScientificDatasetContract,
    ScientificDeclaration,
    SpatialDeclaration,
    contract_from_normalized,
)

_UNITS = {
    "electrodes": "m",
    "vp_mv": "mV",
    "sp_mv": "mV",
    "iab_ma": "mA",
    "rho_a_instrument_ohm_m": "ohm m",
    "r_ohm": "ohm",
    "m_mv_v": "mV/V",
    "windows_ms": "ms",
    "window_m_mv_v": "mV/V",
}

_BYTE_LOCATORS = ("source_byte_start", "source_byte_end")
_FIELD_UNITS = {
    **{name: unit for name, unit in _UNITS.items() if name != "electrodes"},
    "mtime_ms": "ms",
    "mdelay_ms": "ms",
    **{f"{axis}_{electrode}": "m" for axis in "xyz" for electrode in "abmn"},
    "vab_v": "V",
    "battery_tx_v": "V",
    "battery_rx_v": "V",
    "temperature_c": "degC",
    "latitude": "degree",
    "longitude": "degree",
    "stacks": "1",
    "rs_check": None,
}


def _binary_ranges(source: Path, count: int) -> list[tuple[int, int]]:
    from . import iris_binary

    ranges = []
    with source.open("rb") as stream:
        stream.seek(iris_binary._HEADER.size)
        for _ in range(count):
            start = stream.tell()
            record = stream.read(iris_binary._RECORD.size)
            if len(record) != iris_binary._RECORD.size:
                raise ValueError("receiver record is truncated while locating source bytes")
            more = iris_binary._RECORD.unpack(record)[1]
            if more not in (0, 1, 2, 3):
                raise ValueError("receiver extension is unsupported while locating source bytes")
            extra = (
                (iris_binary._EXTRA1.size if more else 0)
                + (iris_binary._EXTRA2.size if more >= 2 else 0)
                + (iris_binary._EXTRA3.size if more == 3 else 0)
            )
            stream.seek(extra, 1)
            ranges.append((start, stream.tell()))
        if stream.tell() != source.stat().st_size:
            raise ValueError("receiver record locators differ from the source byte extent")
    return ranges


def _validate(data: NormalizedData) -> None:
    if (
        data.metadata.get("units") != _UNITS
        or data.metadata.get("coordinate_reference") != "instrument_local"
    ):
        raise ValueError("IP normalization requires declared instrument coordinates and units")
    readings = data.tables["readings"]
    require_columns(
        readings,
        {
            "reading",
            "vp_mv",
            "iab_ma",
            "r_ohm",
            "m_mv_v",
            "q",
            "q_unit",
            "windows_ms",
            "window_m_mv_v",
            "normalization_valid",
        }
        | {f"{axis}_{electrode}" for axis in "xyz" for electrode in "abmn"},
        "IP readings",
    )
    if readings.reading.isna().any() or readings.reading.duplicated().any():
        raise ValueError("IP reading identity must be unique within a receiver export")
    for name in ("windows_ms", "window_m_mv_v"):
        if not all(
            isinstance(values, (list, np.ndarray)) and len(values) == 20
            for values in readings[name]
        ):
            raise ValueError("IRIS receiver records must retain all twenty decay windows")
    expected = _valid(readings)
    if not readings.normalization_valid.eq(expected).all():
        raise ValueError("IP normalization validity disagrees with recorded values")
    present_locators = set(_BYTE_LOCATORS) & set(readings)
    if present_locators:
        require_columns(readings, set(_BYTE_LOCATORS), "IP source byte locators")
        starts, ends = (readings[name].to_numpy(dtype=float) for name in _BYTE_LOCATORS)
        if (
            not np.isfinite(np.c_[starts, ends]).all()
            or not ((starts >= 0) & (ends > starts)).all()
            or not ((starts == np.floor(starts)) & (ends == np.floor(ends))).all()
            or not np.array_equal(starts[1:], ends[:-1])
        ):
            raise ValueError("IP source byte locators must retain contiguous original records")


def _valid(frame):
    columns = ["vp_mv", "iab_ma", "m_mv_v"] + [f"{a}_{e}" for a in "xyz" for e in "abmn"]
    return np.isfinite(frame[columns].to_numpy(dtype=float)).all(axis=1) & frame.iab_ma.ne(0)


def normalize_ip(source: Path, *, cache_root: Path | None = None) -> NormalizedData:
    from mining_pipeline.core.datasets import scientific_contract

    from . import iris_binary as readers

    source = Path(source)

    def read():
        import json

        metadata, frame = readers._read_elrec_bin(source)
        for name in ("windows_ms", "window_m_mv_v"):
            frame[name] = frame[name].map(json.loads)
        frame["normalization_valid"] = _valid(frame)
        ranges = _binary_ranges(source, len(frame))
        frame["source_byte_start"] = [start for start, _ in ranges]
        frame["source_byte_end"] = [end for _, end in ranges]
        return {"readings": frame}, {
            "instrument": metadata,
            "units": _UNITS,
            "coordinate_reference": "instrument_local",
            "vertical_reference": "unspecified",
            "validity_scope": "finite electrode/measurement values and nonzero current; inversion QC is separate",
            "source_record_locator": "one-based original reading ordinal and zero-based [start,end) byte range including extensions",
            "derived_quantities": {"r_ohm": "vp_mv / iab_ma; mV / mA = ohm"},
            "receiver_q_scope": "raw receiver deviation with the parser's instrument-specific q_unit; statistical coverage and its relationship to chargeability uncertainty are unrecorded",
        }

    return normalize(
        source,
        family="ip_observations",
        reader=read,
        validator=_validate,
        code_paths=[Path(__file__), Path(readers.__file__), Path(scientific_contract.__file__)],
        cache_root=cache_root,
    )


def ip_scientific_declaration(data: NormalizedData) -> ScientificDeclaration:
    """Describe the published native receiver payload, including unknown survey references."""
    from mining_pipeline.core.datasets.normalized_data import load_dataset

    published = load_dataset(data.directory, family="ip_observations")
    _validate(published)
    readings = published.tables["readings"]
    quantities = [
        QuantityDeclaration(name=name, field=name, table="readings", unit=unit, source_unit=unit)
        for name, unit in _FIELD_UNITS.items()
        if name in readings
    ]
    q_units = readings.q_unit.dropna().astype(str).unique()
    q_unit = str(q_units[0]) if len(q_units) == 1 else None
    quantities.append(
        QuantityDeclaration(name="q", field="q", table="readings", unit=q_unit, source_unit=q_unit)
    )
    exact_bytes = set(_BYTE_LOCATORS).issubset(readings)
    return ScientificDeclaration(
        family=published.family,
        representation="table",
        evidence_kind="observation",
        quantities=tuple(quantities),
        spatial=SpatialDeclaration(
            coordinate_convention="instrument-local x/y/z electrode coordinates; remote B/N indicators are not surveyed positions",
            horizontal_unit="m",
            vertical_unit="m",
            support_kind="electrode",
        ),
        quality=QualityDeclaration(
            validity_fields=("normalization_valid",),
            support_fields=tuple(f"{axis}_{electrode}" for axis in "xyz" for electrode in "abmn")
            + ("remote_b", "remote_n"),
            support_status="recorded",
            data_validation="conditional",
            limitations=(
                "r_ohm is derived from the recorded vp_mv / iab_ma ratio; mV / mA = ohm. Raw voltage/current observations are preserved.",
                "rho_a_instrument_ohm_m is instrument-reported apparent resistivity, not true resistivity or an inverted model parameter.",
                "Receiver q and its parser-declared q_unit are retained; q is not declared as a standard deviation or a chargeability uncertainty without verified statistical meaning.",
                "Twenty receiver window durations and window chargeabilities, acquisition delay and measurement time retain their raw ms and mV/V units; no absolute timing or missing window values are invented.",
                "normalization_valid checks finite electrode/measurement values and nonzero current only; overload, remote-electrode flags and inversion QC remain distinct.",
                "Instrument-local electrode coordinates have no declared surveyed CRS or vertical datum. Optional latitude/longitude observations do not georeference the electrodes or establish a GPS datum.",
                "Calibration, coordinate accuracy and measurement uncertainty are unrecorded. Header acquisition time is retained without inventing a timezone or a unique acquisition ID.",
            ),
        ),
        original_record_locators=(
            OriginalRecordLocator(
                table="readings",
                fields=("reading", *_BYTE_LOCATORS) if exact_bytes else ("reading",),
                basis=(
                    "Original one-based IRIS reading ordinal and verified zero-based byte interval [start,end), including its extension records"
                    if exact_bytes
                    else "Original one-based IRIS reading ordinal; this legacy portable payload does not record exact original byte offsets"
                ),
            ),
        ),
    )


def ip_scientific_contract(data: NormalizedData) -> ScientificDatasetContract:
    """Bind receiver declarations to verified payload, source, method and software identities."""
    return contract_from_normalized(data, ip_scientific_declaration(data))
