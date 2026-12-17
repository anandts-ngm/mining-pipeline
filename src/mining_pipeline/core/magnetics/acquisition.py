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

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.directory_transaction import destination_lock
from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.paths import as_roots
from mining_pipeline.core.magnetics.base_readers import has_gsm19w_header
from mining_pipeline.core.magnetics.contracts import (
    CampaignInputs,
    ExportSet,
    MagneticCampaignError,
)
from mining_pipeline.core.magnetics.not_acquisition import checked_not_acquisition, names_file
from mining_pipeline.core.magnetics.processing import (
    _run_converter,
    _validate_export,
    discover_magarrow_converter,
)

#: MagArrow flights converted at once (external converter processes, one per flight).
CONVERTER_WORKERS = 4
#: How long a run waits for another to finish converting the flight it needs. One flight's three
#: exports take minutes; the lock is released when its holder ends, however it ends.
CONVERSION_LOCK_SECONDS = 3600.0
_DATA_SUFFIXES = frozenset({".magdata", ".bas", ".csv", ".txt", ".parquet"})
_REPORT_SUFFIXES = frozenset({".docx", ".pdf"})
_REGENERABLE_NAMES = ("_10hz", "_100hz", "_1000hz", "susceptib", "petrophys", "constraint")
#: Folders holding a contractor's re-worked copies of the acquisition (levelled or
#: gridded exports beside the raw files): not acquisition, so never a second reading.
_DERIVED_FOLDER_TOKENS = ("correcd", "corrected", "map data", "skarn map", "processed")
_REPORT_CONTEXT_TOKENS = ("geophys", "magnet", "soronzon", "/mag")
#: Why discovery reads a file under the campaign folders as nothing (``CampaignInputs.not_read``).
NOT_READ_DERIVED = "in a folder of re-worked copies of the acquisition"
NOT_READ_VECTOR = "a vector file without a magnetic survey layer"
NOT_READ_REPORT = "a report outside the geophysics folders"
NOT_READ_SUFFIX = "not a magnetic data file type"
NOT_READ_PROCESSED = "a delivered processing table, not acquisition"
NOT_READ_REGENERABLE = "an export the run regenerates from the acquisition"
NOT_READ_UNRECOGNISED = (
    "no row reads as a located walking reading or a base reading, and no column names a "
    "magnetic field"
)
#: Why discovery reads a file the licence declares is not acquisition as nothing, followed by
#: the declaration's basis.
NOT_READ_DECLARED = "declared not acquisition in the licence's magnetic_survey.not_acquisition"


def is_delivered_processing_table(path: str | Path) -> bool:
    """A contractor-delivered processed or QA table: TMI export, DDIP inversion, repeat-line QA.

    Campaign discovery uses it so a processed table is never mistaken for an acquisition file.
    """

    candidate = Path(path)
    suffix = candidate.suffix.casefold()
    if suffix not in {".csv", ".txt"}:
        return False
    folded = candidate.stem.casefold()
    tmi_export = "magnetic_tmi" in folded or "magnetic_processed" in folded
    ddip_inversion = suffix == ".csv" and "ddip" in folded and "inversion" in folded
    repeat_line = "magnetic" in folded and "repeat" in folded
    return tmi_export or ddip_inversion or repeat_line


def discover_campaign(
    root: Path | Sequence[Path], *, not_acquisition: Sequence[Mapping] = ()
) -> CampaignInputs:
    """Classify every file under one or several campaign folders.

    A campaign may be delivered in more than one folder (a survey block per folder, a
    contractor's copy beside the operator's). Complete datasets are deduplicated within
    their acquisition role. Base exports retain every path until their dates and readings
    are reconciled by the base reader.

    ``not_acquisition`` lists the files the licence declares are not acquisition
    (``CampaignSettings.not_acquisition``), each read as nothing with its basis as the reason
    once its bytes are found to be the declared ones (:func:`_declared_not_acquisition`).
    """

    try:
        declared = checked_not_acquisition(not_acquisition)
    except ValueError as exc:
        raise MagneticCampaignError(str(exc)) from exc
    roots = as_roots(root)
    if not roots:
        raise MagneticCampaignError("no magnetic campaign root given")
    for candidate in roots:
        if not candidate.is_dir():
            raise MagneticCampaignError(f"magnetic campaign root does not exist: {candidate}")
    root = roots[0]
    files, derived = _campaign_files(roots)
    set_aside = _declared_not_acquisition([*files, *derived], declared, roots)
    files = [(path, path_root) for path, path_root in files if path not in set_aside]
    duplicates: list[Path] = []
    from mining_pipeline.core.magnetics import points

    point_survey: list[Path] = []
    survey: list[Path] = []
    base: list[Path] = []
    compensation: list[Path] = []
    navigation: list[Path] = []
    ground_survey: list[Path] = []
    reports: list[Path] = []
    ignored: dict[Path, str] = {path: NOT_READ_DERIVED for path, _ in derived}
    ignored.update(set_aside)
    for path, path_root in files:
        suffix = path.suffix.casefold()
        relative = path.relative_to(path_root).as_posix().casefold()
        if suffix in points.VECTOR_SUFFIXES:
            if points.survey_layers(path):
                point_survey.append(path)
            else:
                ignored[path] = NOT_READ_VECTOR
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
                ignored[path] = NOT_READ_REPORT
            continue
        if suffix not in _DATA_SUFFIXES:
            ignored[path] = NOT_READ_SUFFIX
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
            from mining_pipeline.core.magnetics.ground import is_gsm_walking_survey

            if is_gsm_walking_survey(path):
                ground_survey.append(path)
                continue
            if has_gsm19w_header(path):
                base.append(path)
                continue
            if is_delivered_processing_table(path):
                ignored[path] = NOT_READ_PROCESSED
                continue
            if any(token in stem for token in _REGENERABLE_NAMES):
                ignored[path] = NOT_READ_REGENERABLE
            else:
                survey.append(path)
        elif any(token in stem for token in _REGENERABLE_NAMES):
            ignored[path] = NOT_READ_REGENERABLE
        elif suffix == ".parquet":
            survey.append(path)
        else:
            ignored[path] = NOT_READ_SUFFIX
    native = [path for path in survey if path.suffix.casefold() == ".magdata"]
    additional = [path for path in survey if path not in native and _is_magnetic_table(path)]
    ignored.update(
        (path, NOT_READ_UNRECOGNISED)
        for path in survey
        if path not in native and path not in additional
    )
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
        not_read=tuple(sorted(ignored.items())),
        roots=roots,
        duplicates=tuple(duplicates),
        point_survey=tuple(point_survey),
    )


def not_read_records(inputs: CampaignInputs) -> list[dict]:
    """The campaign's source-provenance rows of the files it reads as nothing, with the reason.

    The files are not hashed here: they lie under the run's source roots, whose input snapshot
    already records every file's SHA-256, and source folders can hold large grids, scans and
    reports that a second read on every run would only repeat.
    """

    return [
        {
            "source_file": path.name,
            "source_path": str(path.resolve()),
            "role": "not read",
            "sha256": "",
            "bytes": path.stat().st_size,
            "cache_metadata": "",
            "processing_disposition": "NOT_READ",
            "not_read_reason": reason,
        }
        for path, reason in inputs.not_read
    ]


#: How many file names a Methods sentence gives for one reason before it only counts the rest;
#: the run's source provenance lists every file.
_NOT_READ_NAMES_SHOWN = 5


def not_read_statement(sources: Sequence[Mapping]) -> str | None:
    """One sentence on the files of a campaign's source provenance that it read as nothing,
    grouped by reason, naming a few of each; None when it read every file."""

    by_reason: dict[str, list[str]] = {}
    for row in sources:
        if row.get("role") == "not read":
            by_reason.setdefault(str(row.get("not_read_reason")), []).append(row["source_file"])
    if not by_reason:
        return None
    groups = []
    for why, files in by_reason.items():
        names = sorted(files)
        shown = ", ".join(names[:_NOT_READ_NAMES_SHOWN])
        more = len(names) - _NOT_READ_NAMES_SHOWN
        listed = f"{shown} and {more} more" if more > 0 else shown
        groups.append(f"{len(names)} file{'s' if len(names) != 1 else ''}, {listed} ({why})")
    return (
        "Files in the run's source folders that it set aside, with its reason (each is listed in "
        f"the source provenance): {'; '.join(groups)}."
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
        except pd.errors.EmptyDataError, pd.errors.ParserError, UnicodeDecodeError:
            return False
    names = {str(c).strip().casefold().replace("_", "") for c in columns}
    return bool(names & {"mag", "magnt", "totalfieldnt", "fieldnt"})


def _declared_not_acquisition(
    listed: Sequence[tuple[Path, Path]],
    declared: Sequence[Mapping[str, str]],
    roots: Sequence[Path],
) -> dict[Path, str]:
    """The files under the campaign folders that the licence declares are not acquisition, each
    with its reason, which quotes the declaration's basis.

    ``listed`` holds every file with the root it lies under. An entry names its files by path or
    name, and only those files are hashed. Every file an entry names must hold the declared
    bytes, and every entry must name a file: a declaration that names nothing, or whose file has
    changed since it was made, is refused rather than left to set aside content nobody examined
    or to stop applying unnoticed.
    """

    found: dict[Path, str] = {}
    for entry in declared:
        named = [
            path for path, root in listed if names_file(entry, path.relative_to(root).as_posix())
        ]
        if not named:
            raise MagneticCampaignError(
                f"magnetic_survey.not_acquisition declares {entry['file']}, which is not under "
                + ", ".join(str(r) for r in roots)
            )
        for path in named:
            digest = sha256_file(path)
            if digest != entry["sha256"]:
                raise MagneticCampaignError(
                    f"magnetic_survey.not_acquisition declares {entry['file']} with SHA-256 "
                    f"{entry['sha256']}, but {path} holds bytes with SHA-256 {digest}; the "
                    "declaration was made on other content and must be reviewed"
                )
            if path in found:
                raise MagneticCampaignError(
                    f"magnetic_survey.not_acquisition declares {path} in more than one entry"
                )
            found[path] = f"{NOT_READ_DECLARED}: {entry['basis']}"
    return found


def _campaign_files(roots: Sequence[Path]):
    candidates: list[tuple[Path, Path]] = []
    derived: list[tuple[Path, Path]] = []
    seen: set[Path] = set()
    for root in roots:
        for path in sorted(item for item in root.rglob("*") if item.is_file()):
            if path.resolve() in seen:
                continue
            seen.add(path.resolve())
            folder = path.parent.relative_to(root).as_posix().casefold()
            if any(token in folder for token in _DERIVED_FOLDER_TOKENS):
                derived.append((path, root))
                continue
            candidates.append((path, root))
    return candidates, derived


def _unique_datasets(candidates: Sequence[Path]):
    from mining_pipeline.core.datasets.files import dataset_components, dataset_files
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
                    "components": dataset_components(path),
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
    converter_hash = sha256_file(converter)

    def cache(path: Path) -> ExportSet:
        return _cache_native_file(
            path, Path(cache_root), converter, converter_hash, refresh=refresh
        )

    # Each flight converts in its own external process into its own cache folder, so flights
    # run side by side; a few at a time keeps the full-rate CSVs within memory and disk.
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=min(CONVERTER_WORKERS, len(native))) as pool:
        return tuple(pool.map(cache, native))


def _cache_native_file(
    source: Path,
    cache_root: Path,
    converter: Path,
    converter_hash: str,
    *,
    refresh: bool,
) -> ExportSet:
    source_hash = sha256_file(source)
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
    # Every configuration of a licence shares this cache (`ProjectConfig.cache_root`), so two runs
    # can need one flight at once. One converts while the other waits and then reuses the export;
    # converting side by side, the second would replace files the first is reading.
    with destination_lock(directory, wait_seconds=CONVERSION_LOCK_SECONDS):
        if not refresh and _cache_is_valid(result):
            return result
        _convert_native_file(source, converter, result)
    return result


def _convert_native_file(source: Path, converter: Path, result: ExportSet) -> None:
    _run_converter(converter, source, result.csv_10hz, 10)
    for rate, destination in ((100, result.parquet_100hz), (1000, result.parquet_1000hz)):
        _convert_to_parquet(converter, source, destination, rate)
    payload = {
        "format_version": "1.0.0",
        "created_at": datetime.now(UTC).isoformat(),
        "source": str(source.resolve()),
        "source_sha256": result.source_sha256,
        "source_size": source.stat().st_size,
        "converter": str(converter.resolve()),
        "converter_sha256": result.converter_sha256,
        "artifacts": {
            "10_hz_csv": {"path": result.csv_10hz.name, "sha256": sha256_file(result.csv_10hz)},
            "100_hz_parquet": {
                "path": result.parquet_100hz.name,
                "sha256": sha256_file(result.parquet_100hz),
            },
            "1000_hz_parquet": {
                "path": result.parquet_1000hz.name,
                "sha256": sha256_file(result.parquet_1000hz),
            },
        },
    }
    _atomic_json(result.metadata, payload)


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
                or record.get("sha256") != sha256_file(path)
            ):
                return False
        return True
    except KeyError, OSError, TypeError, ValueError, json.JSONDecodeError:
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


def _atomic_json(path: Path, payload: Mapping[str, object]) -> None:
    atomic_bytes(path, (json.dumps(payload, indent=2) + "\n").encode("utf-8"))
