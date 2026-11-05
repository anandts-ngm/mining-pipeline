"""Zonge GDP-32 TDIP readings across the canonical boundary.

:mod:`zonge_gdp32` decodes a dump as the receiver wrote it. This adapter adds what the file does
not hold: the chargeability definition the line declares (the dump states neither its window
times nor the unit of Mx), and the apparent resistivity recomputed from the placed electrodes.
The receiver's own apparent resistivity assumes its ``A-SP`` setting, so it is kept beside the
recomputed one and never used.

The receiver's standard error of the mean of Mx over the stacked cycles is in Mx's own unit
(Zonge TDAVGW v1.15 documentation, "GDP-32 TDIP data block structure"), so the same definition
converts it to mV/V and ``q`` carries it in the verified unit that chargeability uncertainties
read. It measures the scatter between stacked cycles only: inductive coupling, electrode
polarisation and placement errors repeat in every cycle and are not in it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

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

from .contracts import ChargeabilityDefinition

FAMILY = "ip_gdp32_observations"
_ELECTRODES = tuple(f"{axis}_{end}" for axis in "xyz" for end in "abmn")
_REQUIRED = {
    "reading",
    "record",
    "line_label",
    "channel",
    "n",
    "vp_mv",
    "iab_ma",
    "r_ohm",
    "polarity",
    "sign_agrees",
    "m_receiver",
    "m_mv_v",
    "q_receiver",
    "q",
    "q_unit",
    "rho_a_instrument_ohm_m",
    "rho_a_ohm_m",
    "dipole_length_m",
    "receiver_a_spacing_m",
    "window_values",
    "normalization_valid",
    "remote_b",
    "remote_n",
    "source_line",
    *_ELECTRODES,
}
_UNITS = {
    "vp_mv": "mV",
    "iab_ma": "mA",
    "r_ohm": "ohm",
    "rho_a_instrument_ohm_m": "ohm m",
    "rho_a_ohm_m": "ohm m",
    "m_mv_v": "mV/V",
    "q": "mV/V",
    "sp_mv": "mV",
    "tx_station_m": "m",
    "rx_station_m": "m",
    "dipole_length_m": "m",
    "receiver_a_spacing_m": "m",
    "frequency_hz": "Hz",
    "cycles": "1",
    "contact_resistance_ohm": "ohm",
    "battery_v": "V",
    "temperature_c": "degC",
    "humidity_pct": "percent",
    **dict.fromkeys(_ELECTRODES, "m"),
}


def _valid(frame) -> np.ndarray:
    columns = ["vp_mv", "iab_ma", "m_mv_v", *_ELECTRODES]
    finite = np.isfinite(frame[columns].to_numpy(dtype=float)).all(axis=1)
    return finite & (frame["iab_ma"].to_numpy(dtype=float) != 0)


def _validate(data: NormalizedData) -> None:
    readings = data.tables["readings"]
    require_columns(readings, _REQUIRED, "GDP-32 readings")
    if data.metadata.get("coordinate_reference") != "line_chainage":
        raise ValueError("GDP-32 normalization requires electrodes placed in line chainage")
    if readings.reading.duplicated().any() or readings[["record", "channel"]].duplicated().any():
        raise ValueError("a GDP-32 reading is one channel of one record, held once")
    definition = ChargeabilityDefinition(**data.metadata["chargeability"])
    for converted, stored in (("m_mv_v", "m_receiver"), ("q", "q_receiver")):
        expected = definition.in_mv_v(readings[stored].to_numpy(float))
        if not np.allclose(readings[converted].to_numpy(float), expected, equal_nan=True):
            raise ValueError(f"GDP-32 {converted} disagrees with its declared definition")
    if not (readings.q_unit == "mV/V").all():
        raise ValueError("GDP-32 q is the standard error of Mx converted to mV/V")
    if not np.array_equal(readings.normalization_valid.to_numpy(bool), _valid(readings)):
        raise ValueError("GDP-32 normalization validity disagrees with recorded values")


def normalize_gdp32(
    source: Path, *, chargeability: ChargeabilityDefinition, cache_root: Path | None = None
) -> NormalizedData:
    """One dump's readings, with Mx in mV/V under ``chargeability`` and rho recomputed."""

    from mining_pipeline.core.datasets import scientific_contract

    from . import geometry, zonge_gdp32

    source = Path(source)
    declared = {
        "receiver": chargeability.receiver,
        "window_ms": list(chargeability.window_ms),
        "unit": chargeability.unit,
        "basis": chargeability.basis,
    }

    def read():
        metadata, frame = zonge_gdp32.read_gdp32_tdip(source)
        frame["m_mv_v"] = chargeability.in_mv_v(frame["m_receiver"].to_numpy(float))
        frame["q"] = chargeability.in_mv_v(frame["q_receiver"].to_numpy(float))
        frame["q_unit"] = "mV/V"
        factor = geometry.geometric_factor(frame)
        frame["geometric_factor_m"] = factor
        frame["rho_a_ohm_m"] = factor * frame["r_ohm"].to_numpy(float)
        frame["stored_to_recomputed_rho"] = frame["rho_a_instrument_ohm_m"] / np.abs(
            frame["rho_a_ohm_m"]
        )
        frame["normalization_valid"] = _valid(frame)
        return {"readings": frame}, {
            "instrument": metadata,
            "chargeability": declared,
            "units": _UNITS,
            "coordinate_reference": "line_chainage",
            "vertical_reference": "unspecified",
            "validity_scope": "finite voltage, current, chargeability and electrodes, nonzero current; inversion QC is separate",
            "source_record_locator": "one-based line of the channel row in the text dump, with the record's first and last line",
            "derived_quantities": {
                "r_ohm": "Vp / I with the record's majority Vp sign taken as positive; mV / mA = ohm",
                "rho_a_ohm_m": "geometric factor of the placed electrodes (half-space, flat line) times r_ohm",
                "m_mv_v": "the receiver's Mx under the line's declared chargeability definition, in mV/V",
                "q": "the receiver's standard error of the mean of Mx (q_receiver, in Mx's unit) under the same definition, in mV/V",
            },
        }

    return normalize(
        source,
        family=FAMILY,
        reader=read,
        validator=_validate,
        code_paths=[
            Path(__file__),
            Path(zonge_gdp32.__file__),
            Path(geometry.__file__),
            Path(scientific_contract.__file__),
        ],
        parameters={"chargeability": declared},
        cache_root=cache_root,
    )


def read_gdp32(
    path: Path, *, chargeability: ChargeabilityDefinition, cache_root: Path | None = None
) -> tuple[dict[str, Any], Any]:
    """The dump's readings in the canonical form ``read_elrec_bin`` gives an IRIS file."""

    data = normalize_gdp32(Path(path), chargeability=chargeability, cache_root=cache_root)
    frame = data.frame("readings")
    frame["window_values"] = [
        json.dumps([float(v) for v in values]) for values in frame["window_values"]
    ]
    frame.attrs["normalized_dataset"] = str(data.directory)
    contract = gdp32_scientific_contract(data)
    frame.attrs["scientific_contract"] = contract.model_dump(mode="json")
    frame.attrs["scientific_contract_fingerprint"] = contract.fingerprint()
    return dict(data.metadata["instrument"]), frame


def gdp32_scientific_declaration(data: NormalizedData) -> ScientificDeclaration:
    readings = data.tables["readings"]
    declared = data.metadata["chargeability"]
    quantities = [
        QuantityDeclaration(name=name, field=name, table="readings", unit=unit, source_unit=unit)
        for name, unit in _UNITS.items()
        if name in readings
    ]
    quantities += [
        *(
            QuantityDeclaration(
                name=name,
                field=name,
                table="readings",
                unit=declared["unit"],
                source_unit=declared["unit"],
            )
            for name in ("m_receiver", "q_receiver")
        ),
        QuantityDeclaration(
            name="window_values", field="window_values", table="readings", unit=None
        ),
    ]
    return ScientificDeclaration(
        family=data.family,
        representation="table",
        evidence_kind="observation",
        quantities=tuple(quantities),
        spatial=SpatialDeclaration(
            coordinate_convention="chainage along the line in metres from the receiver's Tx station, separation n and dipole length; y and z are zero, the dump records no offsets or heights",
            horizontal_unit="m",
            vertical_unit="m",
            support_kind="electrode",
        ),
        quality=QualityDeclaration(
            validity_fields=("normalization_valid",),
            support_fields=(*_ELECTRODES, "remote_b", "remote_n"),
            support_status="recorded",
            data_validation="conditional",
            limitations=(
                "m_mv_v is the receiver's Mx under the line's declared chargeability definition; the dump states neither its window times nor its unit.",
                "rho_a_instrument_ohm_m assumes the receiver's A-SP setting; rho_a_ohm_m is recomputed from the placed electrodes.",
                "The Vp sign follows the transmitter connection of each record, so r_ohm takes the record's majority sign as positive; sign_agrees marks channels that disagree.",
                "q is the receiver's standard error of the mean of Mx over the stacked cycles, a standard deviation of the mean in Mx's unit (Zonge TDAVGW v1.15, GDP-32 TDIP data block structure), converted to mV/V like Mx; it holds the scatter between cycles, not errors that repeat in every cycle.",
                "window_values keep the receiver's values; the dump states their unit, and the window times, nowhere.",
                "The current is stored to 0.1 A.",
            ),
        ),
        original_record_locators=(
            OriginalRecordLocator(
                table="readings",
                fields=("reading", "record", "source_line"),
                basis="One-based reading ordinal, the receiver's record number and the one-based line of the channel row in the text dump",
            ),
        ),
    )


def gdp32_scientific_contract(data: NormalizedData) -> ScientificDatasetContract:
    return contract_from_normalized(data, gdp32_scientific_declaration(data))
