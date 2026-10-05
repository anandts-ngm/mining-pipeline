"""Versioned magnetic observations, independent of their source file container.

Normalization preserves all source rows. Survey selection, navigation interpolation,
field corrections and inversion belong to consumers of this dataset.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from importlib.metadata import version
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.fingerprints import sha256_file, sha256_value
from mining_pipeline.core.magnetics import acquisition, points
from mining_pipeline.core.magnetics.contracts import (
    CampaignInputs,
    ExportSet,
    MagneticCampaignError,
)

if TYPE_CHECKING:
    import pyarrow as pa

SCHEMA_VERSION = 2
_PARQUET_CONTRACT = b"mining_pipeline.magnetic_observations"
# MagArrow copies the two heights of the NMEA GGA sentence: "Altitude" is the antenna above the
# geoid (mean sea level) and "HeightOverEllipsoid" is the geoid's own height above the WGS 84
# ellipsoid (the GGA geoid separation), not the sensor's ellipsoidal height. The sensor's
# ellipsoidal height is their sum.
_NUMERIC = {
    "counter": ("Counter", "counter"),
    "geoid_separation_m": ("HeightOverEllipsoid", "geoid_separation_m"),
    "measurement_uncertainty_nt": ("measurement_uncertainty_nt", "uncertainty_nt"),
}
_LEGACY = {
    "counter": "Counter",
    "latitude": "Latitude",
    "longitude": "Longitude",
    "mag_nt": "Mag",
    "mag_valid": "MagValid",
    "track_deg": "Track",
    "speed_knots": "SpeedOverGround",
    "gps_altitude_m": "Altitude",
    "location_source": "LocationSource",
}
_UNITS = {
    "mag_nt": "nT",
    "measurement_uncertainty_nt": "nT",
    "latitude": "degree",
    "longitude": "degree",
    "gps_altitude_m": "m",
    "geoid_separation_m": "m",
    "speed_knots": "knot",
    "track_deg": "degree",
}


@dataclass(frozen=True)
class NormalizedSource:
    source: Path
    observations: pd.DataFrame
    metadata: dict
    artifact: Path | None = None
    cache_reused: bool = False

    def navigation_frame(self):
        frame = self.observations.rename(columns=_LEGACY).copy()
        frame["timestamp"] = frame.timestamp_utc
        frame["Date"] = frame.timestamp.dt.strftime("%Y/%m/%d")
        frame["Time"] = frame.timestamp.dt.strftime("%H:%M:%S.%f")
        return frame


@dataclass(frozen=True)
class NormalizedSurvey:
    sources: tuple[NormalizedSource, ...]
    records: tuple[dict, ...]

    @property
    def acquisition_sources(self):
        return tuple(
            s
            for s in self.sources
            if s.metadata["geometry_mode"] == "detect_paths" and not s.observations.empty
        )

    @property
    def assigned_sources(self):
        return tuple(
            s
            for s in self.sources
            if s.metadata["geometry_mode"] == "supplied_lines" and not s.observations.empty
        )

    def write_manifest(self, path: Path):
        document = {
            "schema_version": SCHEMA_VERSION,
            "family": "magnetic_observations",
            "sources": list(self.records),
            "units": _UNITS,
        }
        atomic_bytes(path, (json.dumps(document, indent=2, allow_nan=False) + "\n").encode())
        return path


def reader_identity():
    from mining_pipeline.core.magnetics import processing as magnetic_processing
    from mining_pipeline.core.spatial import vector_io

    return {
        "schema_version": SCHEMA_VERSION,
        "code": {
            Path(m.__file__).name: sha256_file(Path(m.__file__))
            for m in (acquisition, points, magnetic_processing, vector_io)
        },
        "normalization": sha256_file(Path(__file__)),
        "software": {
            n: version(n) for n in ("pandas", "numpy", "pyarrow", "pyogrio", "pyproj", "geopandas")
        },
    }


def _legacy_contract_path(path: Path, schema: pa.Schema) -> Path | None:
    metadata = schema.metadata or {}
    if (
        b"mining_pipeline.normalized_data" not in metadata
        and _PARQUET_CONTRACT not in metadata
        and {"normalization_valid", "mag_valid_recorded", "source_id", "source_record"}.issubset(
            schema.names
        )
    ):
        return path.parent / "dataset.json"
    return None


def source_components(path: Path) -> tuple[Path, ...]:
    """Return files read by the observation adapter, including required absent contracts."""
    path = Path(path)
    components = points.dataset_files(path)
    if path.suffix.casefold() == ".parquet":
        import pyarrow.parquet as parquet

        contract = _legacy_contract_path(path, parquet.read_schema(path))
        if contract is not None:
            components.append(contract)
    return tuple(dict.fromkeys(components))


def _components(path):
    source = Path(path)
    components = []
    for component in source_components(source):
        try:
            components.append(
                {
                    "suffix": component.suffix.casefold(),
                    "sha256": sha256_file(component),
                    "bytes": component.stat().st_size,
                }
            )
        except OSError as exc:
            if (
                source.suffix.casefold() == ".parquet"
                and component == source.parent / "dataset.json"
            ):
                raise MagneticCampaignError(
                    f"normalized magnetic Parquet lacks a valid schema contract: {source}"
                ) from exc
            raise
    return components


def _read_source(path, export):
    if export is not None:
        from mining_pipeline.core.magnetics.processing import _read_converter_csv

        return _read_converter_csv(export.csv_10hz)
    if path.suffix.casefold() in points.VECTOR_SUFFIXES:
        return points.read_points(path)
    if path.suffix.casefold() == ".parquet":
        import pyarrow.parquet as parquet

        frame = pd.read_parquet(path)
        schema = parquet.read_schema(path)
        schema_metadata = schema.metadata or {}
        shared = schema_metadata.get(b"mining_pipeline.normalized_data")
        encoded = schema_metadata.get(_PARQUET_CONTRACT)
        if shared is not None:
            contract = json.loads(shared)
            if contract.get("version") != 1 or contract.get("family") != "magnetic_observations":
                raise MagneticCampaignError("unsupported normalized magnetic dataset")
            frame = frame.drop(columns=["_source_id", "_source_record"])
            frame.attrs["magnetic_contract"] = contract["metadata"]
        elif encoded is not None:
            frame.attrs["magnetic_contract"] = json.loads(encoded)
        elif (contract_path := _legacy_contract_path(path, schema)) is not None:
            # Early schema-1 caches kept the contract in a hash-verified sidecar.
            try:
                saved = json.loads(contract_path.read_text(encoding="utf8"))
                item = saved["artifact"]
                if item["path"] != path.name or sha256_file(path) != item["sha256"]:
                    raise ValueError("artifact identity does not match")
                frame.attrs["magnetic_contract"] = saved["metadata"]
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise MagneticCampaignError(
                    f"normalized magnetic Parquet lacks a valid schema contract: {path}"
                ) from exc
        return frame
    if path.suffix.casefold() in {".csv", ".txt"}:
        if path.suffix.casefold() == ".csv":
            columns = pd.read_csv(path, nrows=0, skipinitialspace=True).columns.str.strip()
            if {"Counter", "Mag", "GgaSentence", "RmcSentence"}.issubset(columns):
                from mining_pipeline.core.magnetics.processing import _read_converter_csv

                return _read_converter_csv(path)
        return pd.read_csv(
            path,
            sep="\t" if path.suffix.casefold() == ".txt" else ",",
            low_memory=False,
            skipinitialspace=True,
        )
    raise MagneticCampaignError(f"no magnetic observation reader for {path}")


def _read_canonical(frame, metadata):
    required = {
        *_LEGACY,
        "timestamp_utc",
        "acquisition_date_utc",
        "mag_valid_recorded",
        "line_id",
        "block_id",
        "line_kind",
        "instrument_id",
        "vertical_reference",
        "field_kind",
        "correction_history",
        "source_crs",
        "source_id",
        "source_record",
        "normalization_valid",
        *_NUMERIC,
    }
    if (
        not isinstance(metadata, dict)
        or metadata.get("schema_version") != SCHEMA_VERSION
        or metadata.get("units") != _UNITS
        or metadata.get("horizontal_crs") != "EPSG:4326"
        or metadata.get("source_format")
        not in {".magdata", ".csv", ".txt", ".parquet", *points.VECTOR_SUFFIXES}
        or not required.issubset(frame)
    ):
        raise MagneticCampaignError("unsupported or incomplete normalized magnetic schema")
    if (
        len(frame) != metadata.get("rows")
        or frame.source_id.isna().any()
        or not frame.source_id.eq(metadata.get("source_id")).all()
        or frame.source_record.isna().any()
        or frame.source_record.duplicated().any()
        or not pd.api.types.is_bool_dtype(frame.mag_valid_recorded)
        or not pd.api.types.is_bool_dtype(frame.normalization_valid)
    ):
        raise MagneticCampaignError("invalid normalized magnetic identity or quality flags")
    for name in ("timestamp_utc", "acquisition_date_utc"):
        if str(frame[name].dtype) != "datetime64[ns, UTC]":
            raise MagneticCampaignError("normalized magnetic timestamps must use UTC nanoseconds")
    geometry_mode = "supplied_lines" if frame.line_id.notna().any() else "detect_paths"
    if (
        metadata.get("geometry_mode") != geometry_mode
        or (frame.line_id.notna().any() and not frame.line_id.notna().all())
        or not frame.field_kind.isin(["measured_tmi", "total_field", "tmi"]).all()
    ):
        raise MagneticCampaignError("invalid normalized magnetic geometry or field semantics")
    valid = (
        frame.timestamp_utc.notna()
        & np.isfinite(frame.mag_nt)
        & frame.latitude.between(-90, 90)
        & frame.longitude.between(-180, 180)
    )
    if not frame.normalization_valid.equals(valid):
        raise MagneticCampaignError(
            "normalized magnetic validation flags disagree with observations"
        )
    return frame


def _canonical(raw, source_id):
    aliases = {str(c).strip().casefold().replace("_", ""): c for c in raw}
    acquisition.measured_field_columns(raw)
    raw = raw.rename(columns={c: str(c).strip() for c in raw})
    values = acquisition.normalize_survey_frame(raw, source_name="")
    if "timestamp" in raw and pd.api.types.is_datetime64_any_dtype(raw.timestamp):
        values["timestamp_utc"] = pd.to_datetime(raw.timestamp, utc=True)
    elif {"Date", "Time"}.issubset(raw) and "timestamp_utc" not in raw:
        values["timestamp_utc"] = points.timestamps(raw)
    columns = [
        "timestamp_utc",
        "latitude",
        "longitude",
        "mag_nt",
        "mag_valid",
        "track_deg",
        "speed_knots",
        "gps_altitude_m",
        "location_source",
    ]
    frame = values[columns].copy().reset_index(drop=True)
    frame["timestamp_utc"] = frame.timestamp_utc.astype("datetime64[ns, UTC]")
    frame["acquisition_date_utc"] = (
        pd.to_datetime(raw["Date"], format="mixed", utc=True, errors="coerce")
        .dt.normalize()
        .to_numpy()
        if "Date" in raw
        else frame.timestamp_utc.dt.normalize()
    )
    frame["acquisition_date_utc"] = pd.to_datetime(frame.acquisition_date_utc, utc=True).astype(
        "datetime64[ns, UTC]"
    )
    frame["mag_valid_recorded"] = "magvalid" in aliases
    quality = aliases.get("magvalid")
    frame["mag_valid"] = (
        pd.to_numeric(raw[str(quality).strip()], errors="coerce").to_numpy()
        if quality is not None
        else np.nan
    )
    for name, options in _NUMERIC.items():
        found = next((c for c in options if c in raw), None)
        frame[name] = pd.to_numeric(raw[found], errors="coerce").to_numpy() if found else np.nan
    for name in (
        "line_id",
        "block_id",
        "line_kind",
        "instrument_id",
        "vertical_reference",
        "field_kind",
        "correction_history",
        "source_crs",
    ):
        frame[name] = raw[name].astype("string").to_numpy() if name in raw else pd.NA
        frame[name] = frame[name].astype("string")
    frame["field_kind"] = frame.field_kind.fillna("measured_tmi")
    if not frame.field_kind.isin(["measured_tmi", "total_field", "tmi"]).all():
        raise MagneticCampaignError(
            "magnetic observations must describe measured total field; corrections require a separate processing stage"
        )
    frame["vertical_reference"] = frame.vertical_reference.fillna("unspecified")
    unit_column = aliases.get("magunit")
    if unit_column is not None:
        # NFKC folds the micro sign (U+00B5) into the Greek mu (U+03BC), so both spellings of
        # microtesla meet one key.
        units = (
            raw[str(unit_column).strip()]
            .astype("string")
            .str.normalize("NFKC")
            .str.strip()
            .str.casefold()
        )
        factor = units.map({"nt": 1.0, "ut": 1000.0, "μt": 1000.0, "t": 1e9})
        if factor.isna().any():
            raise MagneticCampaignError("unknown magnetic field unit")
        frame["mag_nt"] *= factor.to_numpy()
    for name in _LEGACY:
        if name != "location_source":
            frame[name] = pd.to_numeric(frame[name], errors="coerce").astype(float)
    frame["source_crs"] = frame.source_crs.fillna("EPSG:4326")
    frame["source_id"] = source_id
    layer = raw.get("point_layer", pd.Series("", index=raw.index)).astype(str)
    record = raw.get("point_record", pd.Series(np.arange(len(raw)), index=raw.index)).astype(str)
    frame["source_record"] = (layer + ":" + record).to_numpy()
    for name in raw:
        if name.startswith(("Compass", "Gyroscope", "Accelerometer")) or name in {
            "ImuTemperature",
            "Hdop",
            "FixQuality",
            "SatellitesUsed",
        }:
            frame[name] = pd.to_numeric(raw[name], errors="coerce").to_numpy()
    # Invalid source rows remain inspectable; the selection stage decides their use.
    frame["normalization_valid"] = (
        frame.timestamp_utc.notna()
        & np.isfinite(frame.mag_nt)
        & frame.latitude.between(-90, 90)
        & frame.longitude.between(-180, 180)
    )
    if frame.line_id.notna().any() and not frame.line_id.notna().all():
        raise MagneticCampaignError(
            "partially assigned line IDs require an explicit acquisition split"
        )
    return frame


def normalize_source(
    source: Path,
    *,
    export: ExportSet | None = None,
    cache_root: Path | None = None,
    identity: dict | None = None,
) -> NormalizedSource:
    source = Path(source)
    components = _components(source)
    source_id = sha256_value(components)
    dependency = {"source_id": source_id}
    if export is not None:
        if export.source_sha256 != acquisition.sha256(source):
            raise MagneticCampaignError(f"native export source changed: {source}")
        dependency.update(
            converter_sha256=export.converter_sha256, export_sha256=sha256_file(export.csv_10hz)
        )
    from mining_pipeline.core.datasets.normalized_data import normalize

    def read():
        raw = _read_source(source, export)
        embedded = raw.attrs.pop("magnetic_contract", None)
        frame = (
            _read_canonical(raw, embedded) if embedded is not None else _canonical(raw, source_id)
        )
        if _components(source) != components or (
            export is not None and sha256_file(export.csv_10hz) != dependency["export_sha256"]
        ):
            raise MagneticCampaignError(f"source changed during normalization: {source}")
        references = frame.vertical_reference.unique().tolist()
        metadata = (
            embedded
            if embedded is not None
            else {
                "schema_version": SCHEMA_VERSION,
                "source_id": source_id,
                "components": components,
                "rows": len(frame),
                "units": dict(_UNITS),
                "horizontal_crs": "EPSG:4326",
                "source_crs": frame.source_crs.unique().tolist(),
                "vertical_reference": references[0] if len(references) == 1 else references,
                "timestamp_convention": "UTC; native/export adapter convention",
                "geometry_mode": "supplied_lines"
                if frame.line_id.notna().any()
                else "detect_paths",
                "source_format": source.suffix.casefold(),
                "validation": {
                    "missing_or_invalid_field": int((~np.isfinite(frame.mag_nt)).sum()),
                    "unresolved_timestamp": int(frame.timestamp_utc.isna().sum()),
                    "invalid_coordinates": int(
                        (
                            ~(frame.latitude.between(-90, 90) & frame.longitude.between(-180, 180))
                        ).sum()
                    ),
                    "invalid_rows": int((~frame.normalization_valid).sum()),
                },
            }
        )
        return {"observations": frame}, metadata

    def validate(data):
        _read_canonical(data.frame("observations"), data.metadata)

    data = normalize(
        source,
        family="magnetic_observations",
        reader=read,
        validator=validate,
        code_paths=[Path(__file__)],
        parameters=dict(dependency, reader=identity if identity is not None else reader_identity()),
        cache_root=cache_root,
    )
    if _components(source) != components:
        raise MagneticCampaignError(f"source changed during normalization: {source}")
    if export is not None and sha256_file(export.csv_10hz) != dependency["export_sha256"]:
        raise MagneticCampaignError(f"export changed during normalization: {source}")
    artifact = data.directory / data.manifest["tables"]["observations"]["file"]
    return NormalizedSource(
        source, data.frame("observations"), data.metadata, artifact, data.cache_reused
    )


_READING_METADATA = ("measurement_uncertainty_nt", "geoid_separation_m")


def _without_repeats(frame, reference):
    if frame.empty or reference.empty:
        return frame, 0, []
    keys = [
        "timestamp_utc",
        "acquisition_date_utc",
        "mag_nt",
        "latitude",
        "longitude",
        "counter",
        "instrument_id",
        "mag_valid",
        "correction_history",
        "vertical_reference",
        "gps_altitude_m",
        *_READING_METADATA,
        "source_id",
        "source_record",
    ]
    left = frame[keys].copy()
    left["row"] = frame.index
    has_counter = left.counter.notna() & left.acquisition_date_utc.notna()
    right_counter = reference.counter.notna() & reference.acquisition_date_utc.notna()
    matches = []
    for a, b, on in (
        (left[has_counter], reference[right_counter], ["acquisition_date_utc", "counter"]),
        (
            left[~has_counter & left.timestamp_utc.notna()],
            reference[reference.timestamp_utc.notna()],
            ["timestamp_utc"],
        ),
        (
            left[has_counter & left.timestamp_utc.notna()],
            reference[~right_counter & reference.timestamp_utc.notna()],
            ["timestamp_utc"],
        ),
    ):
        if a.empty or b.empty:
            continue
        match = a.merge(b[keys], on=on, suffixes=("", "_previous"))
        for name in on:
            match[name + "_previous"] = match[name]
        matches.append(match)
    if not matches:
        return frame, 0, []
    match = pd.concat(matches, ignore_index=True)
    distance = np.hypot(
        (match.latitude - match.latitude_previous) * 111132,
        (match.longitude - match.longitude_previous) * 111132 * np.cos(np.radians(match.latitude)),
    )
    compatible = (
        match.instrument_id.isna()
        | match.instrument_id_previous.isna()
        | match.instrument_id.eq(match.instrument_id_previous)
    )
    for name in ("mag_valid", "correction_history", "vertical_reference", "gps_altitude_m"):
        a, b = match[name], match[name + "_previous"]
        compatible &= (a.eq(b) | (a.isna() & b.isna())).fillna(False)
    # A GIS clock can be rounded or lose its hour. A matching counter and date is
    # usable only when field, position and recorded metadata agree; two resolved
    # clocks must also agree to one second. Ambiguous matches are kept for review.
    a, b = match.timestamp_utc, match.timestamp_utc_previous
    compatible &= a.isna() | b.isna() | (a - b).dt.total_seconds().abs().le(1)
    match = match.loc[
        (distance <= 2) & (abs(match.mag_nt - match.mag_nt_previous) <= 1e-4) & compatible
    ]
    times = match.groupby("row").timestamp_utc_previous.nunique()
    repeated = times[times.eq(1)].index.to_numpy()
    match = match.loc[match.row.isin(repeated)]
    changes = []
    for name in _READING_METADATA:
        values, previous = match[name], match[name + "_previous"]
        conflict = (
            values.notna()
            & previous.notna()
            & ~np.isclose(values, previous, rtol=1e-9, atol=1e-9, equal_nan=True)
        )
        if conflict.any():
            records = match.loc[
                conflict,
                ["source_id", "source_record", "source_id_previous", "source_record_previous"],
            ]
            raise MagneticCampaignError(
                f"same-reading metadata conflict in {name}; reconcile the authoritative source records: "
                + records.head(10).to_json(orient="records")
                + f" ({len(records)} conflicting records)"
            )
        enriched = match.loc[match.row.isin(repeated) & values.notna() & previous.isna()]
        for record in enriched.to_dict("records"):
            changes.append(
                {
                    "source_id": record["source_id_previous"],
                    "source_record": record["source_record_previous"],
                    "field": name,
                    "value": float(record[name]),
                    "provider_source_id": record["source_id"],
                    "provider_source_record": record["source_record"],
                }
            )
    return frame.drop(index=repeated), len(repeated), changes


def _within_source_repeats(frame, subset):
    duplicate = frame.duplicated(subset, keep=False) & frame.normalization_valid
    if not duplicate.any():
        return frame, 0, [], {}
    frame = frame.copy()
    changes = []
    dropped = []
    repeats_per_reading = {}
    for _key, group in frame.loc[duplicate].groupby(subset, dropna=False, sort=False):
        retained = group.index[0]
        repeats_per_reading[retained] = len(group) - 1
        for name in _READING_METADATA:
            recorded = group.loc[group[name].notna(), name]
            if recorded.empty:
                continue
            if not np.isclose(recorded, recorded.iloc[0], rtol=1e-9, atol=1e-9).all():
                raise MagneticCampaignError(
                    f"same-reading metadata conflict in {name}; reconcile source "
                    f"{group.source_id.iloc[0]} records {group.source_record.tolist()}"
                )
            if pd.isna(frame.loc[retained, name]):
                provider = group.loc[recorded.index[0]]
                frame.loc[retained, name] = recorded.iloc[0]
                changes.append(
                    {
                        "source_id": frame.loc[retained, "source_id"],
                        "source_record": frame.loc[retained, "source_record"],
                        "field": name,
                        "value": float(recorded.iloc[0]),
                        "provider_source_id": provider.source_id,
                        "provider_source_record": provider.source_record,
                    }
                )
        dropped.extend(group.index[1:])
    return frame.drop(index=dropped), len(dropped), changes, repeats_per_reading


def normalize_campaign(
    inputs: CampaignInputs, exports: tuple[ExportSet, ...], *, cache_root: Path | None = None
) -> NormalizedSurvey:
    exported = {Path(e.source): e for e in exports}
    paths = [
        *sorted(exported),
        *(p for p in inputs.survey if p not in exported),
        *inputs.point_survey,
    ]
    identity = reader_identity() if cache_root is not None else None
    sources, records = [], []
    reference = pd.DataFrame()
    normalized_inputs = [
        normalize_source(path, export=exported.get(path), cache_root=cache_root, identity=identity)
        for path in paths
    ]
    # Preserve native precedence when the supplied files are portable normalized copies.
    normalized_inputs.sort(key=lambda source: source.metadata["source_format"] != ".magdata")
    for normalized in normalized_inputs:
        path = normalized.source
        frame = normalized.observations
        subset = [
            "timestamp_utc",
            "mag_nt",
            "latitude",
            "longitude",
            "gps_altitude_m",
            "counter",
            "instrument_id",
            "mag_valid",
            "correction_history",
            "vertical_reference",
        ]
        frame, within_duplicates, own_enrichments, repeats_per_reading = _within_source_repeats(
            frame, subset
        )
        reconciled_index = frame.index
        frame, repeated, enrichments = _without_repeats(frame, reference)
        # A repeated export accounts for every original row that repeats the earlier source,
        # including local copies reconciled before scientific metadata comparison.
        repeated_local = sum(
            repeats_per_reading.get(index, 0) for index in reconciled_index.difference(frame.index)
        )
        repeated += repeated_local
        within_duplicates -= repeated_local
        for change in enrichments:
            for previous, record in zip(sources, records, strict=True):
                if previous.metadata["source_id"] != change["source_id"]:
                    continue
                selected = previous.observations.source_record.eq(change["source_record"])
                previous.observations.loc[selected, change["field"]] = change["value"]
                record["metadata_enrichments"].append(change)
            selected = reference.source_id.eq(change["source_id"]) & reference.source_record.eq(
                change["source_record"]
            )
            reference.loc[selected, change["field"]] = change["value"]
        if not frame.empty:
            reference_columns = [
                "timestamp_utc",
                "acquisition_date_utc",
                "mag_nt",
                "latitude",
                "longitude",
                "counter",
                "instrument_id",
                "mag_valid",
                "correction_history",
                "vertical_reference",
                "gps_altitude_m",
                *_READING_METADATA,
                "source_id",
                "source_record",
            ]
            reference = pd.concat(
                [reference, frame.loc[frame.normalization_valid, reference_columns]],
                ignore_index=True,
            )
        sources.append(replace(normalized, observations=frame))
        records.append(
            {
                "source": str(path),
                "source_id": normalized.metadata["source_id"],
                "rows": normalized.metadata["rows"],
                "native_duplicates": repeated,
                "point_duplicates": within_duplicates,
                "metadata_enrichments": own_enrichments,
                "new_rows": len(frame),
                "cache_reused": normalized.cache_reused,
                "artifact": str(normalized.artifact) if normalized.artifact else None,
                "metadata": normalized.metadata,
            }
        )
    return NormalizedSurvey(tuple(sources), tuple(records))
