"""Versioned, portable observation tables shared by the domain readers.

Adapters own scientific schemas. This module only owns lossless Parquet transport,
content identities and atomic cache publication. A cache is never an authority over
changed source bytes, reader code, units or coordinate declarations.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path
from typing import TYPE_CHECKING

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from mining_pipeline.core.datasets import atomic, files
from mining_pipeline.core.datasets.atomic import atomic_bytes as _atomic_bytes
from mining_pipeline.core.datasets.fingerprints import sha256_file, sha256_value

if TYPE_CHECKING:
    from mining_pipeline.core.datasets.scientific_contract import (
        ScientificDatasetContract,
        ScientificDeclaration,
    )

_KEY = b"mining_pipeline.normalized_data"
_VERSION = 1
_RESERVED = {"_source_id", "_source_record"}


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

    def scientific_contract(self, declaration: ScientificDeclaration) -> ScientificDatasetContract:
        """Bind explicit scientific meaning to the verified published dataset."""
        from mining_pipeline.core.datasets.scientific_contract import contract_from_normalized

        return contract_from_normalized(self, declaration)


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


def _json(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode("utf8")


def load_dataset(directory: Path, *, family: str | None = None) -> NormalizedData:
    """Read a portable package without requiring its original acquisition files."""
    directory = Path(directory)
    manifest = json.loads((directory / "dataset.json").read_text(encoding="utf8"))
    if manifest.get("version") != _VERSION or (family and manifest.get("family") != family):
        raise ValueError("unsupported normalized dataset contract")
    contract = {k: manifest[k] for k in ("version", "family", "dependency", "metadata")}
    tables = {}
    if not manifest.get("tables"):
        raise ValueError("normalized dataset contains no tables")
    for name, item in manifest["tables"].items():
        filename = item["file"]
        if not re.fullmatch(r"[a-f0-9]{64}\.parquet", filename):
            raise ValueError("normalized table must use a content-addressed local filename")
        path = directory / filename
        if sha256_file(path) != item["sha256"] or filename != item["sha256"] + ".parquet":
            raise ValueError(f"normalized table failed integrity verification: {name}")
        arrow = pq.read_table(path)
        embedded = json.loads((arrow.schema.metadata or {}).get(_KEY, b"{}"))
        if embedded != dict(contract, table=name):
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


def normalize(
    source: Path,
    *,
    family: str,
    reader: Callable[[], tuple[dict[str, pd.DataFrame], dict]],
    validator: Callable[[NormalizedData], None],
    code_paths: list[Path],
    parameters: Mapping | None = None,
    cache_root: Path | None = None,
    allow_empty: bool = False,
) -> NormalizedData:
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
    from mining_pipeline.core.datasets.files import dataset_files

    if not source.is_file():
        raise FileNotFoundError(source)

    def components():
        return [
            {"suffix": path.suffix.casefold(), "sha256": sha256_file(path)}
            for path in dataset_files(source)
        ]

    source_components = components()
    digest = (
        source_components[0]["sha256"]
        if len(source_components) == 1
        else sha256_value(source_components)
    )
    dependency = {
        "source_id": digest,
        "components": source_components,
        "source_suffix": source.suffix.casefold(),
        "parameters": dict(parameters or {}),
        "allow_empty": allow_empty,
        "reader": {
            path.name: sha256_file(path)
            for path in [Path(__file__), Path(atomic.__file__), Path(files.__file__), *code_paths]
        },
        "versions": {
            name: version(name)
            for name in (
                "pandas",
                "numpy",
                "pyarrow",
                "openpyxl",
                "xlrd",
                "pyproj",
                "pyogrio",
                "geopandas",
                "shapely",
            )
        },
    }
    folder = (cache_root or cache_directory()) / family / sha256_value(dependency)
    try:
        data = load_dataset(folder, family=family)
        if data.manifest["dependency"] != dependency:
            raise ValueError("normalized cache dependency mismatch")
        validate(data)
        if components() != source_components:
            raise ValueError(f"source changed while reading normalized cache: {source}")
        data.cache_reused = True
        return data
    except (OSError, ValueError, KeyError, TypeError, pa.ArrowException):
        pass
    tables, metadata = reader()
    if components() != source_components:
        raise ValueError(f"source changed during normalization: {source}")
    contract = {
        "version": _VERSION,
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
        arrow = pa.Table.from_pandas(frame, preserve_index=False)
        arrow = arrow.replace_schema_metadata(
            {**(arrow.schema.metadata or {}), _KEY: _json(dict(contract, table=name))}
        )
        arrows[name] = arrow
        canonical[name] = arrow.to_pandas()
        canonical[name].attrs = frame.attrs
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
