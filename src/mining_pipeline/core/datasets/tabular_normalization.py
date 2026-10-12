"""Declared table adapters for configured geochemistry and drilling inputs."""

import datetime
import numbers
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pandas as pd

from mining_pipeline.core.datasets.fields import spreadsheet_fields
from mining_pipeline.core.datasets.normalized_data import (
    NormalizedData,
    load_dataset,
    normalize,
    require_columns,
)


def normalize_table(
    source: Path,
    *,
    family: str,
    declaration: dict,
    required_columns: set[str],
    cache_root: Path | None = None,
    allow_empty: bool = False,
) -> NormalizedData:
    """Preserve declared columns; only explicitly optional tables may contain no rows."""

    def read():
        suffix = source.suffix.casefold()
        crs = None
        geometry_column = None
        identifiers = [declaration[key] for key in ("sample_id", "hole_id") if key in declaration]
        converters = {
            name: lambda value: str(value) if value != "" else None for name in identifiers
        }
        if suffix == ".csv":
            frame = pd.read_csv(source, converters=converters)
        elif suffix in {".xlsx", ".xls"}:
            sheet = declaration.get("sheet", 0)
            with pd.ExcelFile(source) as workbook:
                frame = workbook.parse(sheet_name=sheet)
                if identifiers:
                    # Excel NA parsing also runs after converters. Read identifiers
                    # without that policy while measurements retain pandas' behavior.
                    lexical = workbook.parse(
                        sheet_name=sheet,
                        usecols=lambda name: name in identifiers,
                        keep_default_na=False,
                        dtype=str,
                    )
                    for name in lexical:
                        frame[name] = lexical[name].map(
                            lambda value: value if value != "" else None
                        )
        elif suffix in {".gpkg", ".shp"}:
            import geopandas as gpd

            frame = gpd.read_file(source, layer=declaration.get("layer"))
            if isinstance(frame, gpd.GeoDataFrame):
                crs = frame.crs.to_wkt() if frame.crs is not None else None
                geometry_column = frame.geometry.name
                geometry = frame.geometry.to_wkb()
                frame = pd.DataFrame(frame.drop(columns=[geometry_column]))
                frame[geometry_column] = geometry
        else:
            raise ValueError(f"unsupported declared table format: {suffix}")
        spreadsheet_fields(frame, identifiers)
        return {"records": frame}, {
            "declaration": declaration,
            "source_crs_wkt": crs,
            "geometry_column": geometry_column,
            "geometry_encoding": "WKB" if geometry_column else None,
            "vertical_reference": declaration.get("vertical_reference", "unspecified"),
        }

    def validate(data):
        require_columns(data.tables["records"], required_columns, family)
        if data.metadata.get("declaration") != declaration:
            raise ValueError(f"{family}: source declaration changed")

    return normalize(
        source,
        family=family,
        reader=read,
        validator=validate,
        code_paths=[Path(__file__), Path(__file__).with_name("fields.py")],
        parameters=declaration,
        cache_root=cache_root,
        allow_empty=allow_empty,
    )


def table_frame(data: NormalizedData):
    frame = data.frame("records")
    geometry_column = data.metadata.get("geometry_column")
    if geometry_column:
        import geopandas as gpd

        geometry = gpd.GeoSeries.from_wkb(
            frame.pop(geometry_column), crs=data.metadata["source_crs_wkt"]
        )
        frame = gpd.GeoDataFrame(frame, geometry=geometry, crs=geometry.crs)  # ty: ignore[no-matching-overload]
        if geometry_column != "geometry":
            frame.rename_geometry(geometry_column, inplace=True)
    frame.attrs["normalized_dataset"] = str(data.directory)
    return frame


def canonical_vector_sources(declaration: dict) -> list[Path]:
    """Resolve declared canonical payloads without interpreting producer manifests as datasets."""
    metadata = declaration.get("scientific_metadata", {})
    direct = declaration.get("canonical_dataset") or metadata.get("canonical_dataset")
    values = (
        [direct]
        if direct
        else [journal["dataset_manifest"] for journal in metadata.get("input_journals", [])]
    )
    sources = []
    for value in values:
        path = Path(value.get("path") if isinstance(value, dict) else value)
        if not path.is_absolute():
            path = Path(declaration["path"]).parent / path
        sources.append(path.parent if path.is_file() else path)
    return sources


def vector_dependencies(declaration: dict) -> list[Path]:
    """Bind the actual canonical vector payload files as well as their declared GIS view."""
    paths = {Path(declaration["path"]).resolve()}
    for directory in canonical_vector_sources(declaration):
        data = load_dataset(directory)
        paths.add((directory / "dataset.json").resolve())
        paths.update(
            (directory / table["file"]).resolve() for table in data.manifest["tables"].values()
        )
        contract = directory / "scientific_contract.json"
        if contract.is_file():
            paths.add(contract.resolve())
    return sorted(paths)


def _same_export_values(left: pd.Series, right: pd.Series) -> bool:
    if pd.api.types.is_datetime64_any_dtype(right.dtype):
        left = pd.to_datetime(left, errors="raise")
    both_missing = left.isna() & right.isna()
    return bool((both_missing | left.eq(right).fillna(False)).all())


def canonical_table_view_sources(declaration: dict) -> list[tuple[Path, str]]:
    sources = []
    for item in declaration.get("canonical_sources", []):
        if not isinstance(item, dict) or not item.get("dataset_manifest") or not item.get("table"):
            raise ValueError("canonical table view requires explicit dataset_manifest and table")
        path = Path(item["dataset_manifest"])
        if not path.is_absolute():
            path = Path(declaration["path"]).parent / path
        sources.append((path.parent if path.is_file() else path, item["table"]))
    return sources


def _csv_value_matches(exported: str, original) -> bool:
    if original is None or original is pd.NA or original is pd.NaT:
        return exported == ""
    if isinstance(original, numbers.Real) and pd.isna(original):
        return exported == ""
    if isinstance(original, bool):
        return exported == str(original)
    try:
        if isinstance(original, numbers.Integral):
            return Decimal(exported) == int(original)
        if isinstance(original, numbers.Real):
            return float(exported) == original
        if isinstance(original, (datetime.datetime, datetime.date)):
            return pd.Timestamp(exported) == original
    except (ValueError, InvalidOperation):
        return False
    return exported == str(original)


def _validated_subset(frame, originals, identity_columns, *, lexical=False):
    require_columns(frame, set(identity_columns), "canonical subset")
    canonical = pd.concat(originals, ignore_index=True)
    require_columns(canonical, set(identity_columns), "canonical subset sources")
    if len(identity_columns) != len(set(identity_columns)) or not identity_columns:
        raise ValueError("canonical subset requires distinct identity columns")
    if frame[identity_columns].isna().any().any() or canonical[identity_columns].isna().any().any():
        raise ValueError("canonical subset contains missing source identities")
    original_keys = canonical[identity_columns]
    export_keys = frame[identity_columns]
    if lexical:
        original_keys = original_keys.astype(str)
        if export_keys.eq("").any().any():
            raise ValueError("canonical subset contains missing source identities")
    index = pd.MultiIndex.from_frame(original_keys)
    if not index.is_unique:
        raise ValueError("canonical subset sources have ambiguous record identities")
    positions = index.get_indexer(pd.MultiIndex.from_frame(export_keys))
    if (positions < 0).any():
        raise ValueError("canonical subset refers to an unknown source record")
    selected = canonical.iloc[positions].reset_index(drop=True)
    extra = list(frame.columns.difference(canonical.columns, sort=False))
    for name in canonical.columns.intersection(frame.columns):
        left, right = frame[name].reset_index(drop=True), selected[name]
        matches = (
            all(
                _csv_value_matches(value, original)
                for value, original in zip(left, right, strict=True)
            )
            if lexical
            else _same_export_values(left, right)
        )
        if not matches:
            raise ValueError(f"canonical subset changed original field: {name}")
        frame[name] = selected[name].to_numpy()
    # Alias views can omit transport columns. Reuse the original transport and
    # adapter-owned locators instead of manufacturing identities for the export.
    for name in ("_source_id", "_source_record", "source_record", "source_sheet", "source_column"):
        if name in selected and name not in frame:
            frame[name] = selected[name].to_numpy()
    return frame, extra


def declared_table_view(declaration: dict):
    """Validate a prepared export against declared canonical parents and keep its row order."""
    from mining_pipeline.core.datasets.fingerprints import sha256_file

    source = Path(declaration["path"])
    sources = canonical_table_view_sources(declaration)
    if not sources:
        raise ValueError("canonical table view requires original canonical source declarations")
    digest = sha256_file(source)
    originals = []
    parents = []
    for directory, table in sources:
        data = load_dataset(directory)
        if table not in data.tables:
            raise ValueError(f"canonical table view source table is unavailable: {table}")
        originals.append(data.tables[table])
        parents.append(
            {
                "dataset_manifest": str(directory / "dataset.json"),
                "table": table,
                "dependency": data.manifest["dependency"],
                "scientific_metadata": data.metadata,
            }
        )
    if source.suffix.casefold() == ".csv":
        import csv

        with source.open(encoding="utf-8-sig", newline="") as stream:
            header = next(csv.reader(stream), [])
        if len(header) != len(set(header)):
            raise ValueError("canonical table view contains repeated column names")
        # CSV is a view of the canonical types. Inference can destroy lexical IDs
        # and shift decimal floats by one ULP before validation can detect a change.
        frame = pd.read_csv(source, dtype=str, na_filter=False)
        lexical = True
    elif source.suffix.casefold() == ".parquet":
        frame = pd.read_parquet(source)
        lexical = False
    else:
        raise ValueError("canonical table view requires a declared CSV or Parquet export")
    identity = declaration.get("canonical_identity_columns", ["_source_id", "_source_record"])
    frame, extra = _validated_subset(frame, originals, identity, lexical=lexical)
    if sha256_file(source) != digest:
        raise ValueError("canonical table view changed while validating its original records")
    return frame, {
        "source_sha256": digest,
        "parents": parents,
        "identity_columns": identity,
        "additional_export_fields": extra,
        "additional_fields_role": "Producer-supplied derived context or interpretation; not additional independent measurements",
        "counts_as_new_observation": False,
        "canonical_reuse": "Original identities and shared fields verified against declared canonical source tables",
    }


def declared_vector(declaration: dict, *, cache_root: Path):
    """Reuse canonical identities; a derived GIS subset never becomes new observations."""
    import geopandas as gpd

    from mining_pipeline.core.datasets.fingerprints import sha256_file
    from mining_pipeline.core.datasets.scientific_contract import ScientificDatasetContract

    source = Path(declaration["path"])
    source_digest = sha256_file(source)
    directories = canonical_vector_sources(declaration)
    datasets = [load_dataset(directory) for directory in directories]
    direct = declaration.get("canonical_dataset") or declaration.get("scientific_metadata", {}).get(
        "canonical_dataset"
    )
    if direct:
        data = datasets[0]
        frame = table_frame(data)
        frame["_source_id"] = data.tables["records"]["_source_id"].to_numpy()
        frame["_source_record"] = data.tables["records"]["_source_record"].to_numpy()
        reuse = "Declared canonical vector payload; GIS export is a view, not an independent observation"
    elif datasets:
        frame = gpd.read_file(source, layer=declaration.get("layer"))
        require_columns(frame, {"_source_id", "_source_record"}, "canonical vector subset")
        originals = []
        for data in datasets:
            if len(data.tables) != 1:
                raise ValueError("canonical vector subset requires a declared single-table source")
            originals.append(next(iter(data.tables.values())))
        frame, _ = _validated_subset(frame, originals, ["_source_id", "_source_record"])
        reuse = "Prepared GIS subset validated against original canonical identities and shared source fields; no new observations"
    else:
        data = normalize_table(
            source,
            family="drill_context_vector",
            declaration={"layer": declaration.get("layer")},
            required_columns=set(),
            cache_root=cache_root,
            allow_empty=True,
        )
        datasets = [data]
        frame = table_frame(data)
        frame["_source_id"] = data.tables["records"]["_source_id"].to_numpy()
        frame["_source_record"] = data.tables["records"]["_source_record"].to_numpy()
        reuse = "Original declared vector adapted once into canonical records"
    if sha256_file(source) != source_digest:
        raise ValueError("declared vector changed while reading canonical records")
    contracts = []
    for data in datasets:
        path = data.directory / "scientific_contract.json"
        if path.is_file():
            contract = ScientificDatasetContract.model_validate_json(
                path.read_text(encoding="utf8")
            )
            contracts.append(
                {
                    "path": str(path),
                    "file_sha256": sha256_file(path),
                    "scientific_fingerprint": contract.fingerprint(),
                }
            )
    metadata = {
        "source_sha256": source_digest,
        "normalized_manifests": [str(data.directory / "dataset.json") for data in datasets],
        "normalized_dependencies": [data.manifest["dependency"] for data in datasets],
        "canonical_scientific_metadata": [data.metadata for data in datasets],
        "canonical_reuse": reuse,
        "counts_as_new_observation": False,
        "canonical_scientific_contracts": contracts,
    }
    declared_digest = declaration.get("scientific_metadata", {}).get("scientific_contract_sha256")
    if declared_digest and len(contracts) == 1:
        actual = contracts[0]
        if declared_digest not in {actual["file_sha256"], actual["scientific_fingerprint"]}:
            raise ValueError(
                "declared scientific contract hash does not match its file or fingerprint"
            )
        metadata.update(
            scientific_contract_sha256=actual["file_sha256"],
            scientific_contract_fingerprint=actual["scientific_fingerprint"],
        )
        if declared_digest != actual["file_sha256"]:
            metadata["source_declared_scientific_contract_sha256"] = declared_digest
            metadata["source_contract_hash_qualification"] = (
                "Producer labeled the scientific fingerprint as a file SHA256; original declaration retained separately"
            )
    return frame, metadata
