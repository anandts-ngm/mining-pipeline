"""Canonical gamma-ray spectrometry observations from Medusa mDOS recordings.

One normalized dataset per recording file holds six tables: raw spectra, the onboard analysis,
GNSS fixes, laser ranges, air pressure/temperature/humidity and operator markers. Source field
names are mapped once here to canonical names with declared units; values are not corrected,
aligned in time or interpolated. The onboard analysis is the instrument's own full-spectrum fit
with its encrypted calibration: activity concentrations in Bq/kg for the calibration's geometry,
without any height, background, radon or terrain correction.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.normalized_data import NormalizedData, normalize, require_columns
from mining_pipeline.core.datasets.scientific_contract import (
    OriginalRecordLocator,
    QualityDeclaration,
    QuantityDeclaration,
    ScientificDatasetContract,
    ScientificDeclaration,
    SpatialDeclaration,
    UncertaintyDeclaration,
    contract_from_normalized,
)
from mining_pipeline.core.radiometrics import medusa_readers

FAMILY = "gamma_spectrometry"
SCHEMA_VERSION = 1

#: Source field -> (canonical column, unit). A unit of None is a count, a code or a label.
_FIELDS: dict[str, dict[str, tuple[str, str | None]]] = {
    "spectra": {
        "Realtime": ("realtime_s", "s"),
        "Livetime": ("livetime_s", "s"),
        "Total": ("total_counts", None),
        "Countrate": ("count_rate_cps", "1/s"),
        "Cosmics": ("above_range_counts", None),
        "Spectrum": ("spectrum", None),
    },
    "analysis": {
        "K40": ("k40_bq_kg", "Bq/kg"),
        "sK40": ("k40_sigma_bq_kg", "Bq/kg"),
        "U238": ("u238_bq_kg", "Bq/kg"),
        "sU238": ("u238_sigma_bq_kg", "Bq/kg"),
        "Th232": ("th232_bq_kg", "Bq/kg"),
        "sTh232": ("th232_sigma_bq_kg", "Bq/kg"),
        "Cs137": ("cs137_bq_kg", "Bq/kg"),
        "sCs137": ("cs137_sigma_bq_kg", "Bq/kg"),
        "Q": ("stabilisation_quality", None),
        "A1": ("stabilisation_gain_a1", None),
        "pVal": ("p_value", None),
        "Dose": ("crystal_dose_rate_ugy_h", "uGy/h"),
        "Total": ("total_counts", None),
        "Countrate": ("count_rate_cps", "1/s"),
        "Cosmics": ("above_range_counts", None),
        "Realtime": ("realtime_s", "s"),
        "Livetime": ("livetime_s", "s"),
        "StabSpectrum": ("stabilised_spectrum", None),
        "upwardCounts": ("upward_counts", None),
    },
    "gnss": {
        "Date": ("gps_time_ms", "ms"),
        "Lat": ("latitude_deg", "degree"),
        "Lon": ("longitude_deg", "degree"),
        "Height": ("ellipsoidal_height_m", "m"),
        "HeightMSL": ("orthometric_height_m", "m"),
        "hAcc": ("horizontal_accuracy_m", "m"),
        "vAcc": ("vertical_accuracy_m", "m"),
        "gpsFix": ("fix_type", None),
        "rtkFix": ("rtk_status", None),
        "noSat": ("satellites", None),
        "pDOP": ("pdop", None),
        # Declared in m/s but reads about ten times the speed computed from positions on the
        # 2026 Artsat survey, so it keeps no unit and is not used as a speed.
        "gSpeed": ("ground_speed_reported", None),
        "sAcc": ("speed_accuracy_reported", None),
    },
    "laser": {
        "lheight": ("range_m", "m"),
        "ltemp": ("sensor_temperature_c", "degC"),
    },
    "atmosphere": {
        "Press": ("pressure_hpa", "hPa"),
        "Temp": ("temperature_c", "degC"),
        "Hum": ("relative_humidity_pct", "%"),
    },
    "markers": {
        "type": ("marker_type", None),
        "value": ("marker_value", None),
    },
}
#: Units the file headers must declare for the canonical units above to hold. A firmware that
#: changed one of these would otherwise be read silently in the wrong unit.
_DECLARED_UNITS = {
    ("analysis", "K40"): "Bq/kg",
    ("analysis", "U238"): "Bq/kg",
    ("analysis", "Th232"): "Bq/kg",
    ("analysis", "Cs137"): "Bq/kg",
    ("analysis", "Dose"): "muGy/h",
    ("analysis", "Livetime"): "s",
    ("spectra", "Livetime"): "s",
    ("spectra", "Realtime"): "s",
    ("gnss", "Lat"): "degree",
    ("gnss", "Lon"): "degree",
    ("gnss", "HeightMSL"): "meter",
    ("laser", "lheight"): "m",
}
_COMMON = ("line", "event_id", "unit_time_ms")
#: StabSpectrum values 0 and 1 are not counts. Value 0 equals the record's live time; value 1 is
#: a constant whose meaning Medusa has not published. Value i >= 2 counts photons in
#: [10 i, 10 i + 10) keV (peaks at 1461, 1765 and 2615 keV sit in bins 146, 176 and 261).
STABILISED_FIRST_BIN = 2
STABILISED_BIN_KEV = 10.0
_LIVE_TIME_TOLERANCE_S = 0.002


@dataclass(frozen=True)
class Recording:
    """One normalized recording and where it came from."""

    path: Path
    sha256: str
    export: str
    data: NormalizedData

    @property
    def metadata(self) -> dict:
        return self.data.metadata


def _canonical(stream: str, frame: pd.DataFrame) -> tuple[pd.DataFrame, list[str]]:
    mapping = _FIELDS[stream]
    columns = {name: frame[name] if name in frame else pd.Series(dtype=object) for name in _COMMON}
    out = pd.DataFrame(columns)
    for source, (target, _unit) in mapping.items():
        out[target] = frame.get(source, np.nan)
    unmapped = [name for name in frame.columns if name not in mapping and name not in _COMMON]
    if unmapped:
        # Fields this adapter does not name are kept verbatim so nothing is discarded.
        out["unmapped_json"] = [
            json.dumps(
                {name: row[name] for name in unmapped if not _missing(row[name])},
                default=_json_value,
            )
            for _, row in frame[unmapped].iterrows()
        ]
    out["line"] = out["line"].astype("int64")
    out["unit_time_ms"] = pd.to_numeric(out["unit_time_ms"], errors="coerce").astype("Int64")
    return out, unmapped


def _missing(value) -> bool:
    return value is None or (isinstance(value, float) and np.isnan(value))


def _json_value(value):
    return value.item() if hasattr(value, "item") else str(value)


def _nullable(values: np.ndarray) -> pd.Series:
    """Integers with -1 (no link found) as a missing value."""

    series = pd.Series(values, dtype="Int64")
    return series.mask(series < 0)


def _float(values: pd.Series) -> np.ndarray:
    """Numeric values as floats, with missing entries (including nullable NA) as NaN."""

    return pd.to_numeric(values, errors="coerce").to_numpy(dtype=float, na_value=np.nan)


def _lengths(values: pd.Series) -> np.ndarray:
    return np.array([len(item) if isinstance(item, list | np.ndarray) else -1 for item in values])


def _declared(recording: medusa_readers.MdosRecording, stream: str, label: str, key: str):
    sensor = recording.sensor(stream)
    return None if sensor is None else sensor.measures.get(label, {}).get(key)


def _window_links(spectra: pd.DataFrame, analysis: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    """The first raw spectrum of each onboard analysis, found by matching total counts.

    An analysis record sums consecutive one-second spectra (its real time gives how many). The
    window is located by requiring the spectra's totals to add up exactly to the analysis total,
    so the link is a measured fact for each record rather than a timing assumption.
    """

    first_line = np.full(len(analysis), -1, dtype=np.int64)
    first_time = np.full(len(analysis), -1, dtype=np.int64)
    if spectra.empty or analysis.empty:
        return first_line, first_time
    stamps = _float(spectra.unit_time_ms)
    order = np.flatnonzero(np.isfinite(stamps))
    order = order[np.argsort(stamps[order], kind="stable")]
    times = stamps[order].astype(np.int64)
    totals = _float(spectra.total_counts)[order]
    lines = spectra.line.to_numpy(dtype=np.int64)[order]
    cumulative = np.concatenate([[0.0], np.cumsum(totals)])
    for index, (time, total, realtime) in enumerate(
        zip(
            _float(analysis.unit_time_ms),
            _float(analysis.total_counts),
            _float(analysis.realtime_s),
            strict=True,
        )
    ):
        if not (np.isfinite(time) and np.isfinite(total) and np.isfinite(realtime)):
            continue
        count = max(1, round(realtime))
        anchor = int(np.searchsorted(times, time, side="left"))
        for start in (anchor, anchor - 1, anchor + 1, anchor - 2, anchor - 3):
            stop = start + count
            if start < 0 or stop > len(times):
                continue
            if cumulative[stop] - cumulative[start] == total:
                first_line[index], first_time[index] = lines[start], times[start]
                break
    return first_line, first_time


def _tables(recording: medusa_readers.MdosRecording) -> tuple[dict[str, pd.DataFrame], dict]:
    tables, unmapped = {}, {}
    for stream in medusa_readers.STREAMS:
        tables[stream], names = _canonical(stream, recording.streams[stream])
        if names:
            unmapped[stream] = names
    spectra, analysis, gnss, laser = (
        tables[name] for name in ("spectra", "analysis", "gnss", "laser")
    )
    channels = _declared(recording, "spectra", "Spectrum", "array_size")
    stabilised_bins = _declared(recording, "analysis", "StabSpectrum", "array_size")
    spectrum_lengths = _lengths(spectra.spectrum)
    spectra["spectrum"] = [
        np.asarray(item, dtype=np.int64).tolist() if isinstance(item, list) else []
        for item in spectra.spectrum
    ]
    sums = np.array([float(np.sum(item)) for item in spectra.spectrum])
    spectra["spectrum_valid"] = (
        (spectrum_lengths == (channels if channels is not None else spectrum_lengths))
        & (spectrum_lengths > 0)
        & (_float(spectra.livetime_s) > 0)
        & (_float(spectra.realtime_s) > 0)
        & (sums == _float(spectra.total_counts))
    )
    stabilised_lengths = _lengths(analysis.stabilised_spectrum)
    analysis["stabilised_spectrum"] = [
        np.asarray(item, dtype=np.float64).tolist() if isinstance(item, list) else []
        for item in analysis.stabilised_spectrum
    ]
    header_live = np.array(
        [
            item[0] if len(item) > STABILISED_FIRST_BIN else np.nan
            for item in analysis.stabilised_spectrum
        ]
    )
    live_matches = np.abs(header_live - _float(analysis.livetime_s)) <= _LIVE_TIME_TOLERANCE_S
    nuclides = (
        np.column_stack(
            [_float(analysis[name]) for name in ("k40_bq_kg", "u238_bq_kg", "th232_bq_kg")]
        )
        if len(analysis)
        else np.empty((0, 3))
    )
    analysis["analysis_valid"] = (
        np.isfinite(nuclides).all(axis=1)
        & (_float(analysis.livetime_s) > 0)
        & (
            stabilised_lengths
            == (stabilised_bins if stabilised_bins is not None else stabilised_lengths)
        )
        & (stabilised_lengths > STABILISED_FIRST_BIN)
    )
    first_line, first_time = _window_links(spectra, analysis)
    analysis["first_spectrum_line"] = _nullable(first_line)
    analysis["first_spectrum_unit_time_ms"] = _nullable(first_time)
    latitude = _float(gnss.latitude_deg)
    longitude = _float(gnss.longitude_deg)
    gnss["fix_valid"] = (
        (_float(gnss.fix_type) == 3)
        & np.isfinite(latitude)
        & np.isfinite(longitude)
        & ~((latitude == 0) & (longitude == 0))
    )
    high = _declared(recording, "laser", "lheight", "measureHigh")
    ranges = _float(laser.range_m)
    # The declared range runs from -1 to 100 m; -1 and the upper limit are no-return codes.
    laser["range_valid"] = (
        np.isfinite(ranges)
        & (ranges >= 0)
        & (ranges < (float(high) if high is not None else np.inf))
    )
    offsets = (_float(gnss.gps_time_ms) - _float(gnss.unit_time_ms))[
        gnss.fix_valid.to_numpy(dtype=bool)
    ]
    offsets = offsets[np.isfinite(offsets)]
    linked = first_time >= 0
    window_offsets = (first_time - _float(analysis.unit_time_ms))[linked]
    quality = {
        "unmapped_fields": unmapped,
        "spectra_invalid": int((~spectra.spectrum_valid).sum()),
        "analysis_invalid": int((~analysis.analysis_valid).sum()),
        "stabilised_live_time_mismatches": int((~live_matches).sum()),
        "analysis_linked_to_spectra": int(linked.sum()),
        "analysis_unlinked": int((~linked).sum()),
        "window_start_minus_stamp_ms": _stats(window_offsets),
        "gnss_fixes_valid": int(gnss.fix_valid.sum()),
        "laser_ranges_valid": int(laser.range_valid.sum()),
        "gps_minus_unit_clock_ms": _stats(offsets),
    }
    return tables, quality


def _stats(values: np.ndarray) -> dict:
    if not len(values):
        return {"count": 0}
    return {
        "count": len(values),
        "median": float(np.median(values)),
        "p05": float(np.percentile(values, 5)),
        "p95": float(np.percentile(values, 95)),
    }


def _units() -> dict[str, dict[str, str | None]]:
    return {stream: dict(mapping.values()) for stream, mapping in _FIELDS.items()}


def _identity(recording: medusa_readers.MdosRecording) -> dict:
    spectrometer = recording.sensor("spectra")
    analysis = recording.sensor("analysis")
    laser = recording.sensor("laser")
    analysis_config = (analysis.config if analysis else {}).get("GammanConfig", {})
    return {
        "instrument_id": recording.system.get("MedusaID"),
        "mdos_version": recording.system.get("mDOSVersion"),
        "system": recording.system,
        "spectrometer": spectrometer.config if spectrometer else {},
        "calibration_file": recording.calibration_file,
        "calibration_sha256": recording.calibration_sha256,
        "analysis_fit_mode": analysis_config.get("Fitmode"),
        "analysis_calibration_file": analysis_config.get("analysisMCFfile"),
        "laser": laser.config if laser else {},
    }


def segment_key(metadata: dict) -> dict:
    """What must stay constant for records to share one calibration and analysis segment."""

    spectrometer = metadata["identity"]["spectrometer"]
    return {
        "instrument_id": metadata["identity"]["instrument_id"],
        "mdos_version": metadata["identity"]["mdos_version"],
        "calibration_file": metadata["identity"]["calibration_file"],
        "calibration_sha256": metadata["identity"]["calibration_sha256"],
        "analysis_fit_mode": metadata["identity"]["analysis_fit_mode"],
        "channels": spectrometer.get("Channels"),
        "gain": spectrometer.get("Gain"),
        "spectrometer_serial": spectrometer.get("Serial"),
        "spectrometer_firmware": spectrometer.get("Firmware"),
    }


def _validate(data: NormalizedData) -> None:
    if data.metadata.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("unsupported gamma spectrometry schema")
    for stream, mapping in _FIELDS.items():
        require_columns(
            data.tables[stream],
            {*_COMMON, *(target for target, _ in mapping.values())},
            f"gamma {stream}",
        )
    if data.metadata.get("units") != _units():
        raise ValueError("gamma spectrometry tables require the adapter's declared units")
    for stream in ("spectra", "analysis"):
        lines = data.tables[stream].line
        if lines.duplicated().any():
            raise ValueError(f"gamma {stream}: original line numbers must be unique")


def normalize_recording(path: Path, *, cache_root: Path | None = None) -> NormalizedData:
    """Normalize one non-empty mDOS recording into the canonical gamma spectrometry tables."""

    from mining_pipeline.core.datasets import scientific_contract

    source = Path(path)

    def read():
        recording = medusa_readers.read_recording(source)
        for (stream, label), unit in _DECLARED_UNITS.items():
            declared = _declared(recording, stream, label, "measureUnit")
            if declared is not None and declared != unit:
                raise ValueError(
                    f"{source.name}: {stream} {label} is declared in {declared!r}, not {unit!r}"
                )
        tables, quality = _tables(recording)
        unparsed = [list(item) for item in recording.unparsed_lines]
        last = recording.line_count
        return tables, {
            "schema_version": SCHEMA_VERSION,
            "recording": source.name,
            "export": source.parent.name,
            "identity": _identity(recording),
            "units": _units(),
            "declared_measures": {sensor.stream: sensor.measures for sensor in recording.sensors},
            "decoding": {
                "size_bytes": recording.size_bytes,
                "nul_padding_bytes": recording.nul_padding_bytes,
                "lines": last,
                "unparsed_lines": unparsed,
                # A truncated record is expected only as the last line, where a logger that
                # stopped mid-write leaves it; anywhere else it means damage inside the file.
                "unparsed_before_last_line": sum(1 for number, _ in unparsed if number < last),
                "unknown_streams": recording.unknown_streams,
                "records": {name: len(frame) for name, frame in tables.items()},
            },
            "quality": quality,
            "conventions": {
                "unit_time_ms": "instrument clock (vT), milliseconds since 1970 UTC; all streams "
                "of one recording share it",
                "gps_time_ms": "GNSS receiver time, milliseconds since 1970; its median "
                "difference from unit_time_ms is the recording's clock offset",
                "ellipsoidal_height_m": "GNSS height above the WGS 84 ellipsoid, although the "
                "header calls it altitude above the ground",
                "range_m": "laser range below the instrument; not corrected for tilt or lever arm",
                "stabilised_spectrum": "values 0 and 1 are not counts (value 0 equals the "
                "live time; value 1 is a constant of unpublished meaning); value i >= 2 counts "
                "photons in [10 i, 10 i + 10) keV",
                "first_spectrum_line": "line of the first one-second spectrum whose totals, "
                "with the following ones covering the analysis real time, add up exactly to "
                "the analysis total",
                "onboard_analysis": "activity concentrations from the instrument's "
                "full-spectrum fit with its encrypted calibration file, in the calibration's "
                "geometry; no height, background, radon or terrain correction",
                "crystal_dose_rate_ugy_h": "energy deposited in the scintillation crystal per "
                "kilogram of crystal; not air kerma or ambient dose",
            },
        }

    return normalize(
        source,
        family=FAMILY,
        reader=read,
        validator=_validate,
        code_paths=[
            Path(__file__),
            Path(medusa_readers.__file__),
            Path(scientific_contract.__file__),
        ],
        cache_root=cache_root,
    )


def scientific_declaration(data: NormalizedData) -> ScientificDeclaration:
    """Describe a normalized recording without claiming calibration it cannot show."""

    def quantity(name, table, field, unit, sigma=None):
        uncertainty = (
            UncertaintyDeclaration(
                kind="reported",
                unit=unit,
                field=sigma,
                basis="mDOS onboard one-sigma uncertainty: close to Poisson counting error "
                "carried through the full-spectrum fit (within about 5 % for K-40; U-238 "
                "and Th-232 carry a further constant term); systematic errors excluded",
            )
            if sigma
            else UncertaintyDeclaration()
        )
        return QuantityDeclaration(
            name=name,
            field=field,
            table=table,
            unit=unit,
            source_unit=unit,
            uncertainty=uncertainty,
        )

    quantities = [
        quantity(
            f"{nuclide}_activity", "analysis", f"{nuclide}_bq_kg", "Bq/kg", f"{nuclide}_sigma_bq_kg"
        )
        for nuclide in ("k40", "u238", "th232", "cs137")
    ]
    quantities += [
        quantity("crystal_dose_rate", "analysis", "crystal_dose_rate_ugy_h", "uGy/h"),
        quantity("analysis_live_time", "analysis", "livetime_s", "s"),
        quantity("spectrum_live_time", "spectra", "livetime_s", "s"),
        quantity("spectrum_real_time", "spectra", "realtime_s", "s"),
        quantity("latitude", "gnss", "latitude_deg", "degree"),
        quantity("longitude", "gnss", "longitude_deg", "degree"),
        quantity("ellipsoidal_height", "gnss", "ellipsoidal_height_m", "m"),
        quantity("orthometric_height", "gnss", "orthometric_height_m", "m"),
        quantity("laser_range", "laser", "range_m", "m"),
        quantity("air_pressure", "atmosphere", "pressure_hpa", "hPa"),
        quantity("housing_temperature", "atmosphere", "temperature_c", "degC"),
    ]
    return ScientificDeclaration(
        family=FAMILY,
        representation="table",
        evidence_kind="observation",
        quantities=tuple(quantities),
        spatial=SpatialDeclaration(
            source_crs="EPSG:4326",
            coordinate_convention="WGS 84 latitude/longitude from the instrument's own GNSS "
            "receiver, without RTK; positions belong to GNSS fixes, not to spectra, until "
            "aligned on the shared unit clock",
            horizontal_unit="degree",
            vertical_unit="m",
            source_vertical_datum="WGS 84 ellipsoid (ellipsoidal_height_m); receiver geoid "
            "model (orthometric_height_m); laser range is clearance below the instrument",
            support_kind="point",
        ),
        quality=QualityDeclaration(
            validity_fields=("spectrum_valid", "analysis_valid", "fix_valid", "range_valid"),
            support_fields=("first_spectrum_line", "first_spectrum_unit_time_ms"),
            support_status="recorded",
            decision_qualification="diagnostic_only",
            data_validation="conditional",
            limitations=(
                "Onboard activity concentrations come from an encrypted calibration file; the "
                "unit's calibration report is not held, so absolute values are unverified.",
                "No height, background, cosmic, radon or terrain correction has been applied.",
                "Validity flags check record completeness and decoding only, not survey quality.",
                "The GNSS ground speed field does not read in metres per second and is not a "
                "speed.",
                "The stabilisation quality indicator and p-value have no published definition.",
            ),
        ),
        original_record_locators=tuple(
            OriginalRecordLocator(
                table=stream,
                fields=("line",),
                basis="one-based line number of the record in the original mDOS JSON file",
            )
            for stream in medusa_readers.STREAMS
        ),
        acquisition_ids=tuple(
            str(item)
            for item in (
                data.metadata["identity"]["instrument_id"],
                data.metadata["recording"],
            )
            if item
        ),
    )


def scientific_contract(data: NormalizedData) -> ScientificDatasetContract:
    """Bind the declaration to the verified published recording payload."""

    return contract_from_normalized(data, scientific_declaration(data))


@dataclass(frozen=True)
class Campaign:
    """Every recording found under the source roots, normalized or accounted for."""

    recordings: tuple[Recording, ...]
    #: One row per file found: what it was and what happened to it.
    inventory: tuple[dict, ...]


def discover_recordings(roots: Sequence[Path]) -> list[Path]:
    """mDOS recording files under the roots, in a stable order."""

    found = []
    for root in roots:
        root = Path(root)
        candidates = [root] if root.is_file() else sorted(root.rglob("*.json"))
        found.extend(path for path in candidates if medusa_readers.looks_like_recording(path))
    return found


def normalize_campaign(roots: Sequence[Path], *, cache_root: Path | None = None) -> Campaign:
    """Normalize every recording once; empty files and repeated copies are recorded, not read."""

    recordings, inventory, seen = [], [], {}
    for path in discover_recordings(roots):
        digest = sha256_file(path)
        row = {
            "path": str(path),
            "export": path.parent.name,
            "recording": path.name,
            "bytes": path.stat().st_size,
            "sha256": digest,
        }
        if row["bytes"] == 0:
            # mDOS opens an empty project after each export; the file holds no data.
            inventory.append({**row, "status": "empty file"})
            continue
        if digest in seen:
            inventory.append({**row, "status": "duplicate", "duplicate_of": seen[digest]})
            continue
        seen[digest] = str(path)
        try:
            data = normalize_recording(path, cache_root=cache_root)
        except ValueError as exc:
            inventory.append({**row, "status": "not normalized", "reason": str(exc)})
            continue
        recordings.append(Recording(path=path, sha256=digest, export=path.parent.name, data=data))
        inventory.append(
            {**row, "status": "normalized", "source_id": data.manifest["dependency"]["source_id"]}
        )
    return Campaign(recordings=tuple(recordings), inventory=tuple(inventory))
