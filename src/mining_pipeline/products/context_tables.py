"""Portable native evidence and canonical attribute tables for shared deliveries."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd
import pyogrio
from pyproj import CRS

from mining_pipeline.core.datasets.fingerprints import sha256_bytes, sha256_file
from mining_pipeline.core.datasets.normalized_data import load_dataset, normalize
from mining_pipeline.core.datasets.tabular_normalization import (
    canonical_table_view_sources,
    declared_table_view,
    normalize_table,
)
from mining_pipeline.core.spatial.vector_io import write_attribute_table
from mining_pipeline.products.qgis_project import GEOMETRY_ATTR, QgzLayer
from mining_pipeline.products.scene_browser import _json_safe


def _json(value):
    return json.dumps(value, ensure_ascii=False, default=str)


class _Copies:
    def __init__(self, output):
        self.output = Path(output)
        self.hashes = {}
        self.verified = {}

    def copy(self, source, *, target=None, expected=None):
        source = Path(source).resolve()
        before = source.stat()
        stamp = (before.st_size, before.st_mtime_ns)
        cached = self.hashes.get(source)
        digest = cached[1] if cached and cached[0] == stamp else sha256_file(source)
        if expected is not None and digest != expected:
            raise ValueError(f"native evidence hash differs from declared source: {source}")
        self.hashes[source] = (stamp, digest)
        target = target or self.output / "Context_Table_Assets" / digest / source.name
        target = Path(target)
        if target.is_symlink() or not target.resolve().is_relative_to(self.output.resolve()):
            raise ValueError("native evidence destination must stay inside its owned output root")
        if target.exists() and source.samefile(target):
            raise ValueError(
                "native evidence destination must be separate from its immutable source"
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        target_stamp = None
        if target.is_file():
            current = target.stat()
            target_stamp = (current.st_size, current.st_mtime_ns)
        verified = self.verified.get(target)
        matches = (
            verified == (target_stamp, digest)
            if verified
            else target.is_file() and sha256_file(target) == digest
        )
        if not matches:
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
                    temporary = Path(stream.name)
                shutil.copyfile(source, temporary)
                if sha256_file(temporary) != digest:
                    raise ValueError(f"native evidence changed while being copied: {source}")
                original_mode = target.stat().st_mode if target.exists() else None
                changed_permissions = (
                    original_mode is not None and not original_mode & stat.S_IWRITE
                )
                if changed_permissions:
                    # Old copies may have inherited an immutable source's read-only
                    # bit. Only this verified, owned destination can be replaced.
                    target.chmod(original_mode | stat.S_IWRITE)
                try:
                    os.replace(temporary, target)
                except OSError:
                    if changed_permissions and target.exists():
                        target.chmod(original_mode)
                    raise
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
        current = target.stat()
        self.verified[target] = ((current.st_size, current.st_mtime_ns), digest)
        after = source.stat()
        if (after.st_size, after.st_mtime_ns) != stamp:
            raise ValueError(f"native evidence changed during delivery: {source}")
        return target, {"path": str(source), "sha256": digest, "bytes": before.st_size}


def _qualified(item):
    return {
        "name": item["name"],
        "role": item.get("role", "unrecorded"),
        "qualification": item.get("qualification"),
        "scientific_metadata": item.get("scientific_metadata", {}),
        "counts_as_new_observation": False,
        "webgl_marker_expansion": False,
    }


def _support_files(item):
    metadata = item.get("scientific_metadata", {})
    values = [item.get("dataset_manifest")]
    values.extend(
        metadata.get(key)
        for key in (
            "scientific_contract",
            "producer_metadata",
            "campaign_manifest",
            "normalization_manifest",
            "source_manifest",
            "source_and_qualification_manifest",
            "source_record_lineage_table",
        )
    )
    for value in values:
        expected = value.get("sha256") if isinstance(value, dict) else None
        value = value.get("path") if isinstance(value, dict) else value
        if isinstance(value, (str, Path)):
            path = Path(value)
            if not path.is_absolute():
                path = Path(item["path"]).parent / path
            if path.is_file():
                yield path.resolve(), expected


def _copy_support(item, copies):
    records, components = [], []
    for path, expected in _support_files(item):
        target, component = copies.copy(path, expected=expected)
        components.append(component)
        records.append(
            {**component, "delivered_path": target.relative_to(copies.output).as_posix()}
        )
    return records, components


def _attributes(frame):
    """Keep native payloads authoritative where SQLite cannot express a source type."""
    result = pd.DataFrame(frame).copy()
    encodings, renamed, used = {}, {}, {"fid"}
    for column in result.columns:
        name = str(column)
        candidate = name
        index = 1
        while candidate.casefold() in used:
            candidate = f"source_{name}_{index}"
            index += 1
        used.add(candidate.casefold())
        if candidate != column:
            renamed[column] = candidate
        series = result[column]
        if pd.api.types.is_datetime64_any_dtype(series.dtype):
            result[column] = series.map(lambda value: None if pd.isna(value) else value.isoformat())
            encodings[candidate] = (
                "ISO 8601 source timestamp text; timezone and fractional seconds retained"
            )
            continue
        if any(
            isinstance(value, (bytes, bytearray, memoryview, list, tuple, dict, np.ndarray))
            for value in series
        ):

            def encode(value):
                if value is None or value is pd.NA:
                    return None
                if isinstance(value, (float, np.floating)) and np.isnan(value):
                    return None
                if isinstance(value, (bytes, bytearray, memoryview)):
                    return _json({"encoding": "hex", "value": bytes(value).hex()})
                if isinstance(value, np.ndarray):
                    value = value.tolist()
                return _json(value)

            result[column] = series.map(encode)
            encodings[candidate] = (
                "JSON; binary values tagged as hex; native payload is authoritative"
            )
    return result.rename(columns=renamed), {"field_names": renamed, "field_encodings": encodings}


def _canonical(source, copies):
    directory = Path(source)
    if directory.is_file():
        directory = directory.parent
    data = load_dataset(directory)
    manifest = directory / "dataset.json"
    digest = sha256_file(manifest)
    delivered = copies.output / "Context_Table_Assets" / digest
    components = []
    for path in [
        manifest,
        *(directory / entry["file"] for entry in data.manifest["tables"].values()),
    ]:
        _, component = copies.copy(path, target=delivered / path.name)
        components.append(component)
    contract = directory / "scientific_contract.json"
    if contract.is_file():
        _, component = copies.copy(contract, target=delivered / contract.name)
        components.append(component)
    return data, delivered / manifest.name, components


def context_table_dependencies(records):
    """Resolve the immutable files consumed by the table delivery, including payloads."""
    paths = set()
    for item in records:
        paths.add(Path(item["path"]).resolve())
        paths.update(path for path, _ in _support_files(item))
        sources = [directory for directory, _ in canonical_table_view_sources(item)]
        source = item.get("canonical_dataset")
        if source:
            directory = Path(source)
            sources.append(directory.parent if directory.is_file() else directory)
        for directory in sources:
            manifest = directory / "dataset.json"
            paths.add(manifest.resolve())
            contract = json.loads(manifest.read_text(encoding="utf8"))
            for table in contract["tables"].values():
                filename = table["file"]
                if not re.fullmatch(r"[a-f0-9]{64}\.parquet", filename):
                    raise ValueError("normalized table must use a content-addressed local filename")
                paths.add((directory / filename).resolve())
            scientific = directory / "scientific_contract.json"
            if scientific.is_file():
                paths.add(scientific.resolve())
    return sorted(paths)


def _native_layer(item, delivered):
    layer = item.get("layer") or item.get("scientific_metadata", {}).get("layer")
    info = pyogrio.read_info(delivered, layer=layer)
    geometry = info.get("geometry_type") or "None"
    geometry = geometry.removesuffix(" ZM").removesuffix(" Z").removesuffix(" M")
    if geometry not in GEOMETRY_ATTR:
        raise ValueError(f"unsupported native QGIS geometry: {geometry}")
    crs = CRS.from_user_input(info["crs"]) if info.get("crs") else None
    return (
        QgzLayer(
            name=item["name"],
            source=str(delivered.name) + (f"|layername={layer}" if layer else ""),
            geometry=geometry,
            group=item.get("group", "Native evidence"),
            visible=False,
            read_only=True,
            epsg=crs.to_epsg() if crs else None,
            crs_wkt=crs.to_wkt() if crs else None,
            crs_unknown=crs is None,
        ),
        {
            "source_count": int(info["features"]),
            "source_layer": layer,
            "source_crs": info.get("crs"),
        },
    )


def _raw_tables(source, item, output):
    declaration = {
        key: item[key] for key in ("layer", "sheet", "sample_id", "hole_id") if key in item
    }
    if source.suffix.casefold() == ".parquet":
        data = normalize(
            source,
            family="drill_context_table",
            reader=lambda: (
                {"records": pd.read_parquet(source)},
                {"interpretation": "native attributes only"},
            ),
            validator=lambda data: None,
            code_paths=[Path(__file__)],
            cache_root=output / ".normalized",
            allow_empty=True,
        )
        return [("records", data)]
    sheets = [declaration.get("sheet", 0)]
    if source.suffix.casefold() in {".xlsx", ".xls"} and "sheet" not in declaration:
        with pd.ExcelFile(source) as workbook:
            sheets = workbook.sheet_names
    results = []
    for sheet in sheets:
        declared = dict(declaration)
        if source.suffix.casefold() in {".xlsx", ".xls"}:
            declared["sheet"] = sheet
        data = normalize_table(
            source,
            family="drill_context_table",
            declaration=declared,
            required_columns=set(),
            cache_root=output / ".normalized",
            allow_empty=True,
        )
        results.append((str(sheet) if "sheet" in declared else "records", data))
    return results


def deliver_context_tables(output, records):
    """Deliver qualified tables without assigning coordinates or expanding receivers."""
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    copies = _Copies(output)
    package = output / "Context_Tables.gpkg"
    layers, evidence, registry = [], [], []
    canonical, written = {}, {}
    with tempfile.TemporaryDirectory(dir=output) as staging:
        pending = Path(staging) / package.name
        for index, item in enumerate(records, 1):
            source = Path(item["path"]).resolve()
            delivered, component = copies.copy(source, expected=item.get("sha256"))
            entry = {
                **_qualified(item),
                "source_path": str(source),
                "source_sha256": component["sha256"],
                "delivered_native_sha256": component["sha256"],
                "delivered_native_source": delivered.relative_to(output).as_posix(),
                "source_components": [component],
                "delivered_tables": [],
            }
            support, support_components = _copy_support(item, copies)
            entry["delivered_support_metadata"] = support
            entry["source_components"].extend(support_components)
            if item.get("kind") == "native_spatial_layer":
                layer, details = _native_layer(item, delivered)
                layer = QgzLayer(
                    **{
                        **layer.__dict__,
                        "source": delivered.relative_to(output).as_posix()
                        + (
                            f"|layername={details['source_layer']}"
                            if details["source_layer"]
                            else ""
                        ),
                    }
                )
                layers.append(layer)
                entry.update(details)
            else:
                canonical_source = item.get("canonical_dataset")
                if item.get("canonical_sources"):
                    view, qualification = declared_table_view(item)
                    entry["canonical_view"] = qualification
                    entry["delivered_canonical_manifests"] = []
                    for parent in qualification["parents"]:
                        _, manifest, components = _canonical(parent["dataset_manifest"], copies)
                        entry["source_components"].extend(components)
                        entry["delivered_canonical_manifests"].append(
                            manifest.relative_to(output).as_posix()
                        )
                    tables = [(item.get("table", "canonical_export"), None, view)]
                elif canonical_source:
                    key = str(Path(canonical_source).resolve())
                    if key not in canonical:
                        canonical[key] = _canonical(canonical_source, copies)
                    data, manifest, components = canonical[key]
                    names = list(data.tables)
                    selected = item.get("table")
                    if source.suffix.casefold() == ".parquet":
                        matches = [
                            name
                            for name, table in data.manifest["tables"].items()
                            if table["file"] == source.name
                        ]
                        if len(matches) != 1:
                            raise ValueError(
                                "canonical parquet descriptor does not identify exactly one verified table"
                            )
                        selected = matches[0]
                    if selected:
                        names = [selected]
                    tables = [(name, data, name) for name in names]
                    entry["normalized_manifest"] = manifest.relative_to(output).as_posix()
                    entry["source_components"].extend(components)
                    entry["normalized_dependency"] = data.manifest["dependency"]
                    entry["canonical_metadata"] = data.metadata
                elif source.suffix.casefold() == ".json" or item.get("kind") == "metadata":
                    tables = []
                    entry["source_count"] = 0
                    entry["representation"] = (
                        "immutable metadata document; no observations inferred"
                    )
                else:
                    tables = []
                    normalized_manifests = []
                    for name, data in _raw_tables(source, item, output):
                        _, manifest, components = _canonical(data.directory, copies)
                        entry["source_components"].extend(components)
                        tables.append((name, data, "records"))
                        normalized_manifests.append(manifest.relative_to(output).as_posix())
                    entry["normalized_manifests"] = normalized_manifests
                entry["source_count"] = 0
                for name, data, table_name in tables:
                    is_view = data is None
                    key = (
                        (str(source), "canonical_export")
                        if is_view
                        else (str(data.directory.resolve()), table_name)
                    )
                    if key not in written:
                        frame, encoding = _attributes(
                            table_name if is_view else data.frame_with_provenance(table_name)
                        )
                        table_layer = f"context_table_{len(written) + 1:03d}"
                        write_attribute_table(frame, pending, table_layer)
                        written[key] = (table_layer, len(frame), encoding)
                    table_layer, count, encoding = written[key]
                    entry["source_count"] += count
                    entry["delivered_tables"].append(
                        {"name": name, "layer": table_layer, "rows": count, **encoding}
                    )
                    layers.append(
                        QgzLayer(
                            name=item["name"] + (f" | {name}" if len(tables) > 1 else ""),
                            source=f"{package.name}|layername={table_layer}",
                            geometry="None",
                            group=item.get("group", "Evidence tables"),
                            visible=False,
                            read_only=True,
                        )
                    )
            entry["source_components"] = list(
                {component["path"]: component for component in entry["source_components"]}.values()
            )
            entry = _json_safe(entry)
            json.dumps(entry, allow_nan=False)
            registry.append(
                {
                    "descriptor": index,
                    "name": item["name"],
                    "native_asset": entry["delivered_native_source"],
                    "source_sha256": entry["source_sha256"],
                    "source_count": entry["source_count"],
                    "role": entry["role"],
                    "qualification": _json(entry["qualification"]),
                    "evidence_metadata": _json(entry),
                }
            )
            evidence.append(entry)
        if registry:
            write_attribute_table(pd.DataFrame(registry), pending, "evidence_table_registry")
            os.replace(pending, package)
            layers.append(
                QgzLayer(
                    name="Native table and metadata registry",
                    source=f"{package.name}|layername=evidence_table_registry",
                    geometry="None",
                    group="Evidence source and qualification",
                    visible=False,
                    read_only=True,
                )
            )
    return layers, evidence


def deliver_native_models(output, records):
    """Copy complete model payloads and expose their identity as aspatial QGIS records."""
    import pyvista as pv

    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    copies = _Copies(output)
    evidence, rows = [], []
    inspected = {}
    for item in records:
        source = Path(item["path"]).resolve()
        digest = item.get("sha256") or sha256_file(source)
        delivered, component = copies.copy(
            source, target=output / f"Context_Model_{digest[:16]}.vtu", expected=digest
        )
        if digest not in inspected:
            mesh = pv.read(delivered)
            inspected[digest] = {
                "native_cells": mesh.n_cells,
                "native_points": mesh.n_points,
                "cell_fields": list(mesh.cell_data.keys()),
                "point_fields": list(mesh.point_data.keys()),
                "field_data": list(mesh.field_data.keys()),
            }
        entry = {
            **_qualified(item),
            **inspected[digest],
            "source_path": str(source),
            "source_sha256": digest,
            "delivered_native_source": delivered.name,
            "source_components": [component],
            "representation": "unaltered native model; no survey positions or planner volume inferred",
        }
        support, components = _copy_support(item, copies)
        entry["delivered_support_metadata"] = support
        entry["source_components"].extend(components)
        entry = _json_safe(entry)
        json.dumps(entry, allow_nan=False)
        evidence.append(entry)
        rows.append(
            {
                "name": item["name"],
                "native_asset": delivered.name,
                "source_sha256": digest,
                "native_cells": entry["native_cells"],
                "native_points": entry["native_points"],
                "role": entry["role"],
                "qualification": _json(entry["qualification"]),
                "evidence_metadata": _json(entry),
            }
        )
    if not rows:
        return [], evidence
    package = output / "Native_Model_Assets.gpkg"
    with tempfile.TemporaryDirectory(dir=output) as staging:
        pending = Path(staging) / package.name
        write_attribute_table(pd.DataFrame(rows), pending, "native_model_assets")
        os.replace(pending, package)
    return [
        QgzLayer(
            name="Native model assets and qualification",
            source=f"{package.name}|layername=native_model_assets",
            geometry="None",
            group="Diagnostic native models",
            visible=False,
            read_only=True,
        )
    ], evidence


def evidence_registry(output):
    """Expose the shared evidence inventory unchanged as read-only QGIS attributes."""
    output = Path(output)
    inventory = output / "Context_Evidence.json"
    if not inventory.is_file():
        return None
    raw = inventory.read_bytes()
    digest = sha256_bytes(raw)
    shared = json.loads(raw)
    rows = []
    for kind in ("rasters", "vectors", "model_scenes", "context_tables", "native_models"):
        records = shared.get(kind, [])
        if not isinstance(records, list):
            raise ValueError(f"shared evidence inventory requires a record list: {kind}")
        for index, record in enumerate(records, 1):
            if not isinstance(record, dict):
                raise ValueError(f"shared evidence inventory requires object records: {kind}")
            metadata = record.get("scientific_metadata", {})
            source = {
                key: record.get(key)
                for key in (
                    "source_path",
                    "source_sha256",
                    "source_components",
                    "source_layer",
                    "dataset_manifest",
                    "normalized_manifest",
                    "normalized_manifests",
                )
                if key in record
            }
            source["scientific_metadata"] = metadata
            native = {
                key: record.get(key)
                for key in (
                    "delivered_path",
                    "delivered_native_source",
                    "native_path",
                    "authoritative_vtu",
                    "native_sources",
                    "delivered_tables",
                    "delivered_support_metadata",
                )
                if key in record
            }
            rows.append(
                {
                    "record_kind": kind,
                    "record_index": index,
                    "name": record.get("name"),
                    "role": record.get("role", "unrecorded"),
                    "source_references": _json(source),
                    "native_references": _json(native),
                    "scientific_metadata": _json(metadata),
                    "qualification": _json(record.get("qualification")),
                    "evidence_record_json": _json(record),
                    "authoritative_source": inventory.name,
                    "authoritative_source_sha256": digest,
                    "counts_as_new_observation": False,
                }
            )
    if not rows:
        return None
    package = output / "Evidence_Registry.gpkg"
    with tempfile.TemporaryDirectory(dir=output) as staging:
        pending = Path(staging) / package.name
        write_attribute_table(pd.DataFrame(rows), pending, "context_evidence")
        if sha256_file(inventory) != digest:
            raise ValueError("shared evidence inventory changed during registry publication")
        os.replace(pending, package)
    return QgzLayer(
        name="Shared evidence, source references and qualification",
        source=f"{package.name}|layername=context_evidence",
        geometry="None",
        group="Evidence source and qualification",
        visible=False,
        read_only=True,
    )
