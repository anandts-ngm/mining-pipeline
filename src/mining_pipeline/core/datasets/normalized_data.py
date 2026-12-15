"""Versioned, portable observation tables shared by the domain readers.

Adapters own scientific schemas. This module only owns lossless Parquet transport,
content identities and atomic cache publication. A cache is never an authority over
changed source bytes, reader code, units or coordinate declarations.
"""

from __future__ import annotations

import copy
import json
import os
import re
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from mining_pipeline.core.datasets import files
from mining_pipeline.core.datasets.atomic import atomic_bytes as _atomic_bytes
from mining_pipeline.core.datasets.code_identity import CODE_IDENTITY_ALGORITHM
from mining_pipeline.core.datasets.environment_identity import computation_identity
from mining_pipeline.core.datasets.fingerprints import sha256_file, sha256_value
from mining_pipeline.core.datasets.shared_results import producing

_KEY = b"mining_pipeline.normalized_data"
#: Version 2 binds the whole table inventory (each table's name, rows, columns and attributes)
#: into every table file, so a manifest that lost a table, such as the rejected records, or
#: whose attributes changed is refused, not reused (the audit of 13cc647d, REP-06). A version 1
#: dataset in the cache is normalized again from its source; one handed over without its source
#: (a portable package) is still read, with the checks version 1 had.
CONTRACT_VERSION = 2
READABLE_VERSIONS = (1, CONTRACT_VERSION)
_RESERVED = {"_source_id", "_source_record"}
_PACKAGE = "mining_pipeline"
#: The spreadsheet engines pandas reads workbooks through. The execution environment every run
#: records leaves them out, and a workbook's normalized tables depend on them.
_READER_DISTRIBUTIONS = ("odfpy", "openpyxl", "xlrd")


@dataclass
class NormalizedData:
    family: str
    tables: dict[str, pd.DataFrame]
    metadata: dict
    manifest: dict
    directory: Path
    cache_reused: bool = False

    def frame(self, name: str) -> pd.DataFrame:
        """Return the domain table, without transport bookkeeping columns."""
        return self.tables[name].drop(columns=sorted(_RESERVED)).copy()

    def frame_with_provenance(self, name: str) -> pd.DataFrame:
        """Keep transport identity alongside any adapter-owned original row locators.

        ``_source_record`` identifies a normalized output row. It does not replace
        the original source's sheet, row, analyte or other record identity.
        """
        return self.tables[name].copy()


def cache_directory() -> Path:
    """The override is useful for configured work volumes and isolated test runs."""
    override = os.environ.get("MINING_PIPELINE_NORMALIZED_CACHE")
    if override:
        return Path(override).expanduser()
    root = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_CACHE_HOME")
    return (Path(root) if root else Path.home() / ".cache") / "mining-pipeline" / "normalized"


def require_columns(frame: pd.DataFrame, columns: set[str], table: str) -> None:
    missing = columns - set(frame.columns)
    if missing:
        raise ValueError(f"{table}: missing normalized columns {sorted(missing)}")


def reader_modules(*functions: Callable) -> tuple[str, ...]:
    """The package modules that define ``functions``, with this one: the entry modules whose
    import closure is the code a dataset is normalized by."""

    modules = {__name__}
    for function in functions:
        module = getattr(function, "__module__", None) or ""
        if module == _PACKAGE or module.startswith(f"{_PACKAGE}."):
            modules.add(module)
    return tuple(sorted(modules))


def reader_identity(modules: tuple[str, ...]) -> dict:
    """The code and software a dataset is normalized by: the import closure of ``modules``
    (``code_identity``) and the execution environment with the spreadsheet engines."""

    return copy.deepcopy(_reader_identity(tuple(sorted(set(modules)))))


@cache
def _reader_identity(modules: tuple[str, ...]) -> dict:
    # Scanning a reader's import closure takes up to two seconds, and a campaign normalizes
    # hundreds of files, so a process scans each closure once. That describes the code it runs:
    # a process runs the modules it imported, whatever is written over them later, and a run
    # records its own code identity once, as it starts.
    identity = computation_identity(modules, extra_distributions=_READER_DISTRIBUTIONS)
    return {
        "reader": {
            "modules": list(modules),
            "code_identity_algorithm": CODE_IDENTITY_ALGORITHM,
            "code_sha256": identity["code_sha256"],
        },
        "environment": identity["environment"],
    }


def _json(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode("utf8")


def load_dataset(directory: Path, *, family: str | None = None) -> NormalizedData:
    """Read a portable package without requiring its original acquisition files."""
    directory = Path(directory)
    manifest = json.loads((directory / "dataset.json").read_text(encoding="utf8"))
    if manifest.get("version") not in READABLE_VERSIONS or (
        family and manifest.get("family") != family
    ):
        raise ValueError("unsupported normalized dataset contract")
    contract = {k: manifest[k] for k in ("version", "family", "dependency", "metadata")}
    tables = {}
    if not manifest.get("tables"):
        raise ValueError("normalized dataset contains no tables")
    inventory = _inventory(
        {
            name: (item["rows"], item["columns"], item.get("attrs", {}))
            for name, item in manifest["tables"].items()
        }
    )
    for name, item in manifest["tables"].items():
        filename = item["file"]
        if not re.fullmatch(r"[a-f0-9]{64}\.parquet", filename):
            raise ValueError("normalized table must use a content-addressed local filename")
        path = directory / filename
        if sha256_file(path) != item["sha256"] or filename != item["sha256"] + ".parquet":
            raise ValueError(f"normalized table failed integrity verification: {name}")
        arrow = pq.read_table(path)
        embedded = json.loads((arrow.schema.metadata or {}).get(_KEY, b"{}"))
        bound = dict(contract, table=name)
        if manifest["version"] != 1:
            bound["inventory"] = inventory
        if embedded != bound:
            raise ValueError(f"normalized table contract differs from manifest: {name}")
        frame = arrow.to_pandas()
        require_columns(frame, _RESERVED, name)
        if len(frame) != item["rows"] or list(frame.columns) != item["columns"]:
            raise ValueError(f"normalized table schema/count mismatch: {name}")
        if not frame._source_id.eq(manifest["dependency"]["source_id"]).all():
            raise ValueError(f"normalized source identity mismatch: {name}")
        if frame._source_record.isna().any() or frame._source_record.duplicated().any():
            raise ValueError(f"normalized record identity is not unique: {name}")
        frame.attrs = item.get("attrs", {})
        tables[name] = frame
    return NormalizedData(manifest["family"], tables, manifest["metadata"], manifest, directory)


def _inventory(tables: Mapping[str, tuple[int, list, dict]]) -> dict:
    """What every table file asserts about the whole dataset: each table's name, rows, columns
    and attributes, as JSON reads them back."""

    return json.loads(
        _json(
            {
                name: {"rows": int(rows), "columns": list(columns), "attrs": attrs}
                for name, (rows, columns, attrs) in sorted(tables.items())
            }
        )
    )


def normalize(
    source: Path,
    *,
    family: str,
    reader: Callable[[], tuple[dict[str, pd.DataFrame], dict]],
    validator: Callable[[NormalizedData], None],
    parameters: Mapping | None = None,
    cache_root: Path | None = None,
    allow_empty: bool = False,
) -> NormalizedData:
    """The tables ``reader`` returns for ``source``, published once as a portable dataset.

    A published dataset is reused only while everything its tables depend on is unchanged: the
    source's bytes, ``parameters``, and the code and software that read it, which are the
    import closure of the modules defining ``reader`` and ``validator`` and of this one
    (``reader_modules``) and the execution environment (``reader_identity``).
    """

    source = Path(source)

    def validate(data: NormalizedData) -> None:
        if not data.tables or (
            not allow_empty and not any(len(frame) for frame in data.tables.values())
        ):
            raise ValueError(f"{source.name}: no observations parsed for {family}")
        validator(data)

    if source.is_dir():
        data = load_dataset(source, family=family)
        validate(data)
        if parameters and any(
            data.manifest["dependency"]["parameters"].get(key) != value
            for key, value in parameters.items()
        ):
            raise ValueError("normalized input parameters differ from the requested declaration")
        return data
    if not source.is_file():
        raise FileNotFoundError(source)

    def components():
        return files.dataset_components(source)

    source_components = components()
    digest = files.components_sha256(source_components)
    dependency = {
        "source_id": digest,
        "components": source_components,
        "source_suffix": source.suffix.casefold(),
        "parameters": dict(parameters or {}),
        "allow_empty": allow_empty,
        **reader_identity(reader_modules(reader, validator)),
    }
    folder = (cache_root or cache_directory()) / family / sha256_value(dependency)

    def cached() -> NormalizedData | None:
        try:
            data = load_dataset(folder, family=family)
            if data.manifest["version"] != CONTRACT_VERSION:
                raise ValueError("normalized cache of an earlier contract")
            if data.manifest["dependency"] != dependency:
                raise ValueError("normalized cache dependency mismatch")
            validate(data)
            if components() != source_components:
                raise ValueError(f"source changed while reading normalized cache: {source}")
        except OSError, ValueError, KeyError, TypeError, pa.ArrowException:
            return None
        data.cache_reused = True
        return data

    found = cached()
    if found is not None:
        return found
    # Two readers of one source at once normalize it once: the second waits for the first and
    # reads what it published (REP-03).
    with producing(folder):
        found = cached()
        return (
            found
            if found is not None
            else _publish(source, family, reader, validate, dependency, folder, digest, components)
        )


def _publish(source, family, reader, validate, dependency, folder, digest, components):
    source_components = dependency["components"]
    tables, metadata = reader()
    if components() != source_components:
        raise ValueError(f"source changed during normalization: {source}")
    contract = {
        "version": CONTRACT_VERSION,
        "family": family,
        "dependency": dependency,
        "metadata": metadata,
    }
    manifest: dict = dict(contract, source_name=source.name, tables={})
    canonical = {}
    arrows = {}
    for name, frame in tables.items():
        if _RESERVED.intersection(frame.columns) or not frame.columns.is_unique:
            raise ValueError(f"{name}: reserved or repeated column names")
        frame = frame.reset_index(drop=True).copy()
        frame["_source_id"] = digest
        frame["_source_record"] = range(1, len(frame) + 1)
        arrows[name] = pa.Table.from_pandas(frame, preserve_index=False)
        canonical[name] = arrows[name].to_pandas()
        canonical[name].attrs = json.loads(_json(frame.attrs))
    inventory = _inventory(
        {name: (len(frame), list(frame.columns), frame.attrs) for name, frame in canonical.items()}
    )
    for name, arrow in arrows.items():
        arrows[name] = arrow.replace_schema_metadata(
            {
                **(arrow.schema.metadata or {}),
                _KEY: _json(dict(contract, table=name, inventory=inventory)),
            }
        )
    data = NormalizedData(family, canonical, metadata, manifest, folder)
    validate(data)
    folder.mkdir(parents=True, exist_ok=True)
    for name, arrow in arrows.items():
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(dir=folder, suffix=".parquet", delete=False) as stream:
                temporary = Path(stream.name)
            pq.write_table(arrow, temporary, compression="zstd")
            table_hash = sha256_file(temporary)
            filename = table_hash + ".parquet"
            target = folder / filename
            try:
                # Concurrent readers may hold Windows files open. Immutable blobs are
                # linked once, never replaced merely because another worker finished too.
                os.link(temporary, target)
            except FileExistsError:
                if sha256_file(target) != table_hash:
                    os.replace(temporary, target)
            manifest["tables"][name] = {
                "file": filename,
                "sha256": table_hash,
                "rows": len(canonical[name]),
                "columns": list(canonical[name].columns),
                "attrs": canonical[name].attrs,
            }
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    _atomic_bytes(folder / "dataset.json", _json(manifest))
    return data
