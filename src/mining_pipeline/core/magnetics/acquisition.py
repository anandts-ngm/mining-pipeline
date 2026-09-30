"""MagArrow input discovery and hash-addressed converter cache."""

from __future__ import annotations

import csv
import json
import os
import re
import tempfile
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

from mining_pipeline.core.datasets.paths import as_roots as as_roots
from mining_pipeline.core.magnetics.contracts import (
    CampaignInputs,
    ExportSet,
    MagneticCampaignError,
)
from mining_pipeline.core.magnetics.processing import (
    _run_converter,
    _validate_export,
    discover_magarrow_converter,
)

_DATA_SUFFIXES = frozenset({".magdata", ".bas", ".csv", ".txt", ".parquet"})
_REPORT_SUFFIXES = frozenset({".docx", ".pdf"})
_REGENERABLE_NAMES = ("_10hz", "_100hz", "_1000hz", "susceptib", "petrophys", "constraint")
#: Folders holding a contractor's re-worked copies of the acquisition (levelled or
#: gridded exports beside the raw files): not acquisition, so never a second reading.
_DERIVED_FOLDER_TOKENS = ("correcd", "corrected", "map data", "skarn map", "processed")
_REPORT_CONTEXT_TOKENS = ("geophys", "magnet", "soronzon", "/mag")


def discover_campaign(root: Path | Sequence[Path]) -> CampaignInputs:
    """Classify every file under one or several campaign folders.

    A campaign may be delivered in more than one folder (a survey block per folder, a
    contractor's copy beside the operator's). Complete datasets are deduplicated within
    their acquisition role. Base exports retain every path until their dates and readings
    are reconciled by the base reader.
    """

    roots = as_roots(root)
    if not roots:
        raise MagneticCampaignError("no magnetic campaign root given")
    for candidate in roots:
        if not candidate.is_dir():
            raise MagneticCampaignError(f"magnetic campaign root does not exist: {candidate}")
    root = roots[0]
    files, derived = _campaign_files(roots)
    duplicates: list[Path] = []
    from mining_pipeline.core.magnetics import points

    point_survey: list[Path] = []
    survey: list[Path] = []
    base: list[Path] = []
    compensation: list[Path] = []
    navigation: list[Path] = []
    ground_survey: list[Path] = []
    reports: list[Path] = []
    ignored: list[Path] = [*derived]
    for path, path_root in files:
        suffix = path.suffix.casefold()
        relative = path.relative_to(path_root).as_posix().casefold()
        if suffix in points.VECTOR_SUFFIXES:
            if points.survey_layers(path):
                point_survey.append(path)
            else:
                ignored.append(path)
            continue
        if suffix in _REPORT_SUFFIXES and any(
            token in relative for token in ("qaqc", "qa_qc", "report", "tailan")
        ):
            # A QA/QC report counts only beside the survey or in a geophysics folder: a raw
            # archive also holds daily field and geochemistry reports.
            if relative.count("/") <= 2 or any(
                token in relative for token in _REPORT_CONTEXT_TOKENS
            ):
                reports.append(path)
            else:
                ignored.append(path)
            continue
        if suffix not in _DATA_SUFFIXES:
            ignored.append(path)
            continue
        stem = path.stem.casefold()
        if suffix == ".magdata":
            survey.append(path)
        elif any(
            token in relative
            for token in ("compensation", "calibration", "vendor_comp", "heading_comp")
        ):
            compensation.append(path)
        elif any(token in relative for token in ("base", "diurnal")) and not (
            suffix in {".csv", ".txt"} and _is_located_table(path)
        ):
            base.append(path)
        elif any(token in relative for token in ("navigation", "trajectory", "rtk", "ppk")):
            navigation.append(path)
        elif suffix in {".csv", ".txt"}:
            from mining_pipeline.core.interpretation import processed_geophysics
            from mining_pipeline.core.magnetics.ground import is_gsm_walking_survey

            if is_gsm_walking_survey(path):
                ground_survey.append(path)
                continue
            if _is_gsm_base_station(path):
                base.append(path)
                continue
            if processed_geophysics.is_delivered_processing_table(path):
                # Delivered processed support is Phase 10 material, not an acquisition table.
                ignored.append(path)
                continue
            if any(token in stem for token in _REGENERABLE_NAMES):
                ignored.append(path)
            else:
                survey.append(path)
        elif any(token in stem for token in _REGENERABLE_NAMES):
            ignored.append(path)
        elif suffix == ".parquet":
            survey.append(path)
        else:
            ignored.append(path)
    native = [path for path in survey if path.suffix.casefold() == ".magdata"]
    additional = [path for path in survey if path not in native and _is_magnetic_table(path)]
    ignored.extend(path for path in survey if path not in native and path not in additional)
    survey = [*native, *additional]
    for role in (survey, ground_survey, point_survey, compensation, navigation, reports):
        role[:], discarded = _unique_datasets(role)
        duplicates.extend(discarded)
    if not survey and not ground_survey and not point_survey:
        raise MagneticCampaignError(
            "no native, normalized or ground walking survey data found under "
            + ", ".join(str(r) for r in roots)
        )
    return CampaignInputs(
        root=root,
        survey=tuple(survey),
        base=tuple(base),
        vendor_compensation=tuple(compensation),
        navigation=tuple(navigation),
        ground_survey=tuple(ground_survey),
        reports=tuple(reports),
        ignored=tuple(sorted(ignored)),
        roots=roots,
        duplicates=tuple(duplicates),
        point_survey=tuple(point_survey),
    )


def _is_magnetic_table(path: Path) -> bool:
    import pandas as pd

    if path.suffix.casefold() == ".parquet":
        import pyarrow.parquet as parquet

        columns = parquet.read_schema(path).names
    else:
        try:
            columns = pd.read_csv(
                path, sep="\t" if path.suffix.casefold() == ".txt" else ",", nrows=0
            ).columns
        except (pd.errors.EmptyDataError, pd.errors.ParserError, UnicodeDecodeError):
            return False
    names = {str(c).strip().casefold().replace("_", "") for c in columns}
    return bool(names & {"mag", "magnt", "totalfieldnt", "fieldnt"})


def _campaign_files(roots: Sequence[Path]):
    candidates: list[tuple[Path, Path]] = []
    derived: list[Path] = []
    seen: set[Path] = set()
    for root in roots:
        for path in sorted(item for item in root.rglob("*") if item.is_file()):
            if path.resolve() in seen:
                continue
            seen.add(path.resolve())
            folder = path.parent.relative_to(root).as_posix().casefold()
            if any(token in folder for token in _DERIVED_FOLDER_TOKENS):
                derived.append(path)
                continue
            candidates.append((path, root))
    return candidates, derived


def _unique_datasets(candidates: Sequence[Path]):
    from mining_pipeline.core.datasets.files import dataset_files
    from mining_pipeline.core.datasets.fingerprints import sha256_value
    from mining_pipeline.core.magnetics.ground_normalization import base_date_parameters

    components = {path: dataset_files(path) for path in candidates}
    by_size: dict[tuple, list[Path]] = {}
    for path, members in components.items():
        signature = tuple((item.suffix.casefold(), item.stat().st_size) for item in members)
        by_size.setdefault(signature, []).append(path)
    duplicates: set[Path] = set()
    for paths in by_size.values():
        if len(paths) < 2:
            continue
        seen: dict[str, Path] = {}
        for path in paths:
            digest = sha256_value(
                {
                    "components": [
                        {"suffix": item.suffix.casefold(), "sha256": sha256(item)}
                        for item in components[path]
                    ],
                    "date_interpretation": (
                        base_date_parameters(path)
                        if path.suffix.casefold() in _DATA_SUFFIXES - {".magdata"}
                        else None
                    ),
                }
            )
            if digest in seen:
                duplicates.add(path)
            else:
                seen[digest] = path
    return [path for path in candidates if path not in duplicates], sorted(duplicates)


#: Column names that say a row carries its own position.
_LOCATED_X = re.compile(r"(?i)^(x|easting|east|utm_?e|lon|long|longitude)$")
_LOCATED_Y = re.compile(r"(?i)^(y|northing|north|utm_?n|lat|latitude)$")


def _is_located_table(path: Path) -> bool:
    """Whether a text table carries a position on every row, which a base station never does.

    A base station stands still. Its record is a time series of field strength at one place, and
    the GEM export says exactly that with a ``/time nT sq`` header and no coordinate column at
    all. A contractor's base-station *correction* folder, however, holds the corrected survey
    beside the base log it was corrected against: same folder, same "base" in the path, but the
    corrected file is the flight, with an easting and a northing on every row.

    The path cannot separate them and the filename does not try, so the columns decide. Without
    this the corrected survey is read as a base record and the run fails much later, complaining
    about a missing timestamp column rather than about the file being the wrong kind of thing.
    """

    if path.suffix.casefold() not in {".csv", ".txt"}:
        return False
    try:
        with path.open("r", encoding="utf-8-sig", errors="replace") as source:
            lines = [source.readline() for _ in range(40)]
    except OSError:
        return False
    for line in lines:
        text = line.strip().lstrip("/").strip()
        if not text:
            continue
        fields = [field.strip() for field in re.split(r"[	,;]+|\s+", text) if field.strip()]
        if len(fields) < 3:
            continue
        if any(_LOCATED_X.match(field) for field in fields) and any(
            _LOCATED_Y.match(field) for field in fields
        ):
            return True
    return False


def _is_gsm_base_station(path: Path) -> bool:
    """Recognize stationary GEM files from their format, not only their filename."""
    try:
        with path.open("r", encoding="utf-8-sig", errors="replace") as source:
            header = "".join(source.readline() for _ in range(64))
    except OSError:
        return False
    # The ``/time nT sq`` column header is distinctive on its own; a file that lost its
    # ``/Gem Systems`` banner (seen in the field) must still be recognised as a base record.
    return bool(re.search(r"(?im)^/time\s+nT\s+sq\s*$", header))


def build_export_cache(
    inputs: CampaignInputs,
    cache_root: Path,
    *,
    converter_path: Path | None = None,
    refresh: bool = False,
) -> tuple[ExportSet, ...]:
    native = tuple(path for path in inputs.survey if path.suffix.casefold() == ".magdata")
    if not native:
        return ()
    converter = discover_magarrow_converter(converter_path)
    converter_hash = sha256(converter)
    return tuple(
        _cache_native_file(path, Path(cache_root), converter, converter_hash, refresh=refresh)
        for path in native
    )


def _cache_native_file(
    source: Path,
    cache_root: Path,
    converter: Path,
    converter_hash: str,
    *,
    refresh: bool,
) -> ExportSet:
    source_hash = sha256(source)
    directory = cache_root / source_hash / converter_hash
    directory.mkdir(parents=True, exist_ok=True)
    result = ExportSet(
        source=source,
        source_sha256=source_hash,
        converter_sha256=converter_hash,
        cache_dir=directory,
        csv_10hz=directory / "survey_10hz.csv",
        parquet_100hz=directory / "survey_100hz.parquet",
        parquet_1000hz=directory / "survey_1000hz.parquet",
        metadata=directory / "cache.json",
    )
    if not refresh and _cache_is_valid(result):
        return result
    _run_converter(converter, source, result.csv_10hz, 10)
    for rate, destination in ((100, result.parquet_100hz), (1000, result.parquet_1000hz)):
        _convert_to_parquet(converter, source, destination, rate)
    payload = {
        "format_version": "1.0.0",
        "created_at": datetime.now(UTC).isoformat(),
        "source": str(source.resolve()),
        "source_sha256": source_hash,
        "source_size": source.stat().st_size,
        "converter": str(converter.resolve()),
        "converter_sha256": converter_hash,
        "artifacts": {
            "10_hz_csv": {"path": result.csv_10hz.name, "sha256": sha256(result.csv_10hz)},
            "100_hz_parquet": {
                "path": result.parquet_100hz.name,
                "sha256": sha256(result.parquet_100hz),
            },
            "1000_hz_parquet": {
                "path": result.parquet_1000hz.name,
                "sha256": sha256(result.parquet_1000hz),
            },
        },
    }
    _atomic_json(result.metadata, payload)
    return result


def _cache_is_valid(result: ExportSet) -> bool:
    try:
        payload = json.loads(result.metadata.read_text(encoding="utf-8"))
        if (
            payload.get("source_sha256") != result.source_sha256
            or payload.get("converter_sha256") != result.converter_sha256
        ):
            return False
        artifacts = payload["artifacts"]
        expected = {
            "10_hz_csv": result.csv_10hz,
            "100_hz_parquet": result.parquet_100hz,
            "1000_hz_parquet": result.parquet_1000hz,
        }
        for role, path in expected.items():
            record = artifacts.get(role)
            if (
                not isinstance(record, dict)
                or not path.is_file()
                or path.stat().st_size < 1
                or record.get("path") != path.name
                or record.get("sha256") != sha256(path)
            ):
                return False
        return True
    except (KeyError, OSError, TypeError, ValueError, json.JSONDecodeError):
        return False


def _convert_to_parquet(converter: Path, source: Path, destination: Path, rate_hz: int) -> None:
    try:
        import pyarrow as pa
        import pyarrow.parquet as parquet
    except ImportError as exc:  # pragma: no cover - exercised by minimal installations
        raise MagneticCampaignError(
            "full-rate MagArrow caching requires the optional 'magnetics' dependencies"
        ) from exc
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
        csv_path = Path(temporary) / f"survey_{rate_hz}hz.csv"
        _run_converter(converter, source, csv_path, rate_hz)
        _validate_export(csv_path)
        staged = Path(temporary) / destination.name
        writer = None
        with csv_path.open("r", encoding="utf-8-sig", errors="replace", newline="") as input_stream:
            reader = csv.reader(input_stream)
            raw_header = next(reader, None)
            if not raw_header:
                raise MagneticCampaignError(f"official {rate_hz} Hz export has no header")
            header = _unique_headers(raw_header)
            columns = [[] for _name in header]
            try:
                for row in reader:
                    if len(row) > len(header):
                        row = [*row[: len(header) - 1], ",".join(row[len(header) - 1 :])]
                    elif len(row) < len(header):
                        row = [*row, *([""] * (len(header) - len(row)))]
                    for values, value in zip(columns, row, strict=True):
                        values.append(value)
                    if len(columns[0]) >= 20_000:
                        writer = _write_string_batch(pa, parquet, staged, header, columns, writer)
                        columns = [[] for _name in header]
                if columns[0]:
                    writer = _write_string_batch(pa, parquet, staged, header, columns, writer)
            finally:
                if writer is not None:
                    writer.close()
        if writer is None or not staged.is_file() or not staged.stat().st_size:
            raise MagneticCampaignError(f"official {rate_hz} Hz export was empty: {source.name}")
        os.replace(staged, destination)


def _write_string_batch(pa, parquet, destination, header, columns, writer):
    table = pa.table(
        {
            name: pa.array(values, type=pa.string())
            for name, values in zip(header, columns, strict=True)
        }
    )
    if writer is None:
        writer = parquet.ParquetWriter(
            destination,
            table.schema,
            compression="zstd",
            compression_level=6,
        )
    writer.write_table(table)
    return writer


def _unique_headers(values: list[str]) -> list[str]:
    counts: dict[str, int] = {}
    result = []
    for raw in values:
        name = raw.strip() or "unnamed"
        count = counts.get(name, 0)
        counts[name] = count + 1
        result.append(name if count == 0 else f"{name}_{count + 1}")
    return result


def read_export(path: Path):
    import pandas as pd

    path = Path(path)
    if path.suffix.casefold() == ".parquet":
        frame = pd.read_parquet(path)
    else:
        frame = pd.read_csv(
            path,
            sep="\t" if path.suffix.casefold() == ".txt" else ",",
            low_memory=False,
        )
    return normalize_survey_frame(frame, source_name=path.stem)


def measured_field_columns(frame):
    """Validate measured-field aliases and declared units before any adapter renames them."""
    import numpy as np
    import pandas as pd

    raw = frame
    aliases = {str(c).strip().casefold().replace("_", ""): c for c in raw}
    if not any(k in aliases for k in ("mag", "magnt", "totalfieldnt", "fieldnt")):
        raise MagneticCampaignError(
            "magnetic observations require a measured total field column in nT"
        )
    field_columns = [
        aliases[k] for k in ("mag", "magnt", "totalfieldnt", "fieldnt") if k in aliases
    ]
    if len(field_columns) > 1:
        first = pd.to_numeric(raw[field_columns[0]], errors="coerce").to_numpy(float)
        for name in field_columns[1:]:
            if not np.allclose(
                first,
                pd.to_numeric(raw[name], errors="coerce").to_numpy(float),
                rtol=0,
                atol=1e-8,
                equal_nan=True,
            ):
                raise MagneticCampaignError("conflicting measured total field columns")
    unit_column = aliases.get("magunit")
    if (
        unit_column is not None
        and any(str(c).strip().casefold().replace("_", "").endswith("nt") for c in field_columns)
        and not raw[unit_column]
        .astype("string")
        .str.strip()
        .str.casefold()
        .eq("nt")
        .fillna(False)
        .all()
    ):
        raise MagneticCampaignError("magnetic unit declaration conflicts with a field named in nT")
    return field_columns


def normalize_survey_frame(frame, *, source_name: str):
    import numpy as np
    import pandas as pd

    aliases = {str(column).strip().casefold().replace("_", ""): column for column in frame.columns}

    def column(*names: str):
        for name in names:
            found = aliases.get(name.casefold().replace("_", ""))
            if found is not None:
                return frame[found]
        return pd.Series(np.nan, index=frame.index)

    timestamps = column("timestamp_utc", "timestamp")
    if timestamps.isna().all() and "Date" in frame and "Time" in frame:
        timestamps = (
            frame["Date"].astype(str).str.strip() + " " + frame["Time"].astype(str).str.strip()
        )
    timestamp_utc = pd.to_datetime(timestamps, utc=True, errors="coerce", format="mixed")
    result = frame.copy()
    result["timestamp_utc"] = timestamp_utc
    result["latitude"] = pd.to_numeric(column("latitude", "lat"), errors="coerce")
    result["longitude"] = pd.to_numeric(column("longitude", "lon", "long"), errors="coerce")
    result["mag_nt"] = pd.to_numeric(
        column("mag_nt", "mag", "total_field_nt", "field_nt"), errors="coerce"
    )
    result["mag_valid"] = (
        pd.to_numeric(column("magvalid", "mag_valid"), errors="coerce").fillna(1).astype(int)
    )
    result["track_deg"] = pd.to_numeric(
        column("track", "track_deg", "heading_deg"), errors="coerce"
    )
    result["speed_knots"] = pd.to_numeric(column("speedoverground", "speed_knots"), errors="coerce")
    result["gps_altitude_m"] = pd.to_numeric(column("altitude", "gps_altitude_m"), errors="coerce")
    result["location_source"] = column("locationsource", "location_source").astype("string")
    result["source_file"] = source_name
    return result


def sha256(path: Path) -> str:
    digest = __import__("hashlib").sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def reclaim_verified_legacy_exports(
    exports: tuple[ExportSet, ...], legacy_roots: tuple[Path, ...]
) -> dict[str, int]:
    """Remove only regenerable CSV exports proven equal to the new cache."""

    reclaimed = 0
    removed = 0
    for export in exports:
        for root in legacy_roots:
            root = Path(root)
            if not root.is_dir() or root.resolve() == export.cache_dir.resolve():
                continue
            for candidate in root.rglob(f"{export.source.stem}_10Hz.csv"):
                if candidate.resolve() == export.csv_10hz.resolve():
                    continue
                if sha256(candidate) == sha256(export.csv_10hz):
                    reclaimed += candidate.stat().st_size
                    candidate.unlink()
                    removed += 1
            for candidate in root.rglob(f"{export.source.stem}_100Hz.csv"):
                if _csv_equals_parquet(candidate, export.parquet_100hz):
                    reclaimed += candidate.stat().st_size
                    candidate.unlink()
                    removed += 1
    return {"files_removed": removed, "bytes_reclaimed": reclaimed}


def _csv_equals_parquet(csv_path: Path, parquet_path: Path) -> bool:
    try:
        import pyarrow as pa
        import pyarrow.parquet as parquet

        parquet_file = parquet.ParquetFile(parquet_path)
        with csv_path.open("r", encoding="utf-8-sig", errors="replace", newline="") as stream:
            reader = csv.reader(stream)
            raw_header = next(reader, None)
            if not raw_header:
                return False
            header = _unique_headers(raw_header)
            if parquet_file.schema_arrow.names != header:
                return False
            for batch in parquet_file.iter_batches(batch_size=20_000):
                columns = pa.Table.from_batches([batch]).to_pydict()
                for index in range(batch.num_rows):
                    row = next(reader, None)
                    if row is None:
                        return False
                    if len(row) > len(header):
                        row = [*row[: len(header) - 1], ",".join(row[len(header) - 1 :])]
                    elif len(row) < len(header):
                        row = [*row, *("" for _ in range(len(header) - len(row)))]
                    if any(
                        row[position] != columns[name][index]
                        for position, name in enumerate(header)
                    ):
                        return False
            return next(reader, None) is None
    except (ImportError, OSError, ValueError):
        return False


def _atomic_json(path: Path, payload: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", suffix=".json", dir=path.parent, delete=False
    ) as stream:
        json.dump(payload, stream, indent=2)
        stream.write("\n")
        temporary = Path(stream.name)
    os.replace(temporary, path)
