"""Historical hole registers retain unlocated holes and original interval assays."""

from collections.abc import Sequence
from pathlib import Path

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.normalized_data import NormalizedData, normalize, require_columns
from mining_pipeline.core.datasets.scientific_contract import (
    OriginalRecordLocator,
    QualityDeclaration,
    QuantityDeclaration,
    ScientificDeclaration,
    SpatialDeclaration,
    contract_from_normalized,
)


def historical_declaration(tables, *, family, kind="register") -> ScientificDeclaration:
    quantities = []
    locators = []
    for name, frame in tables.items():
        for column in frame:
            unit = (
                "m"
                if column.endswith("_m")
                else "%"
                if column.endswith("_pct")
                else "g/t"
                if column.endswith("_gpt")
                else "ppm"
                if column.endswith("_ppm")
                else None
            )
            if unit is not None:
                quantities.append(
                    QuantityDeclaration(
                        name=f"{name}.{column}",
                        table=name,
                        field=column,
                        unit=unit,
                        source_unit=unit,
                    )
                )
        fields = tuple(
            field for field in ("source_sheet", "source_row", "source_row_end") if field in frame
        )
        if fields:
            locators.append(
                OriginalRecordLocator(
                    table=name,
                    fields=fields,
                    basis="Original workbook sheet and row or physical CSV line range; transport ordinals remain separate",
                )
            )
    return ScientificDeclaration(
        family=family,
        representation="table",
        evidence_kind="observation",
        quantities=tuple(quantities),
        spatial=SpatialDeclaration(
            coordinate_convention="downhole depth from the collar" if quantities else None,
            vertical_unit="m" if any(q.unit == "m" for q in quantities) else None,
            support_kind="interval"
            if kind in {"register", "samples", "lithology", "samples_and_lithology"}
            else "nonspatial",
        ),
        quality=QualityDeclaration(
            validity_fields=("normalization_valid",)
            if any("normalization_valid" in frame for frame in tables.values())
            else (),
            support_status="recorded"
            if kind in {"register", "samples", "lithology", "samples_and_lithology"}
            else "unrecorded",
            decision_qualification="diagnostic_only",
            limitations=(
                "Historical digitization/OCR and original assay method, censoring and uncertainty remain source dependent and unvalidated",
                "Coordinate CRS, vertical datum and surveyed downhole geometry are not established by depth intervals",
                "Reported assay species and chemical channels retain original source labels; no calibration or species conversion applied",
            ),
        ),
        original_record_locators=tuple(locators),
    )


def _valid(frame, table):
    if table == "holes":
        return frame.hole_id.notna() & np.isfinite(frame.depth_m) & frame.depth_m.ge(0)
    return (
        frame.hole_id.notna()
        & np.isfinite(frame.from_m)
        & np.isfinite(frame.to_m)
        & frame.from_m.ge(0)
        & frame.to_m.gt(frame.from_m)
    )


def _validate(data: NormalizedData) -> None:
    if data.metadata.get("units") != {
        "depth": "m",
        "percent_assays": "%",
        "precious_metal_assays": "g/t",
    }:
        raise ValueError("unsupported drilling units")
    for name in ("holes", "lithology", "samples"):
        frame = data.tables[name]
        if not len(frame):
            continue
        columns = {"hole_id", "depth_m"} if name == "holes" else {"hole_id", "from_m", "to_m"}
        require_columns(frame, columns | {"normalization_valid"}, name)
        if not frame.normalization_valid.eq(_valid(frame, name)).all():
            raise ValueError(f"{name}: invalid drilling normalization flags")


def normalize_drilling(
    source: Path, *, cache_root: Path | None = None, columns: dict | None = None
) -> NormalizedData:
    """The canonical drilling tables of a register; ``columns`` declares a non-default layout."""

    from mining_pipeline.core.drilling import register_readers

    def read():
        frames = register_readers._read_register(source, columns)
        tables = dict(zip(("holes", "lithology", "samples"), frames, strict=True))
        for name, frame in tables.items():
            if not len(frame):
                continue
            frame["source_file"] = frame.get(
                "source_file", pd.Series(index=frame.index, dtype="object")
            )
            frame["original_source_file"] = frame["source_file"]
            frame["source_file"] = source.name
            frame["source_path"] = str(source.resolve())
            frame["source_sha256"] = sha256_file(source)
            for column in frame:
                if frame[column].dtype == object:
                    frame[column] = frame[column].map(
                        lambda value: str(value) if pd.notna(value) else None
                    )
            frame["normalization_valid"] = _valid(frame, name)
        return tables, {
            "units": {"depth": "m", "percent_assays": "%", "precious_metal_assays": "g/t"},
            "coordinate_reference": "not_supplied; location joined from separately surveyed or digitised sources",
            "vertical_reference": "unspecified",
            "depth_reference": "downhole",
            "validity_scope": "identifier and interval/depth validity; OCR and assay review flags retained",
            "scientific_role": "observation",
            "source_record_locator": "source_sheet and source_row are original workbook cells; normalization ordinals are separate",
            "scientific_declaration": historical_declaration(
                tables, family="drilling_register"
            ).model_dump(mode="json"),
        }

    return normalize(
        source,
        family="drilling_register",
        reader=read,
        validator=_validate,
        code_paths=[Path(__file__), Path(register_readers.__file__)],
        parameters={"register_columns": columns} if columns else None,
        cache_root=cache_root,
    )


def read_register(
    path: Path,
    *,
    cache_root: Path | None = None,
    with_provenance: bool = False,
    columns: dict | None = None,
):
    """Holes, lithology and samples of a register through the canonical drilling contract.

    ``columns`` declares a register layout other than the converter's default
    (:data:`register_readers.DEFAULT_REGISTER_LAYOUT`).
    """

    data = normalize_drilling(Path(path), cache_root=cache_root, columns=columns)
    contract = contract_from_normalized(
        data, historical_declaration(data.tables, family=data.family)
    )
    frames = tuple(
        data.frame_with_provenance(name).rename(
            columns={
                "_source_id": "normalization_source_id",
                "_source_record": "normalization_record",
            }
        )
        if with_provenance
        else data.frame(name)
        for name in ("holes", "lithology", "samples")
    )
    for frame in frames:
        frame.attrs["normalized_dataset"] = str(data.directory)
        frame.attrs["scientific_contract"] = contract.model_dump(mode="json")
        if with_provenance:
            frame["scientific_contract_fingerprint"] = contract.fingerprint()
    return frames


def read_identifier_csv(source: Path, *, identifiers: Sequence[str] | None = None) -> pd.DataFrame:
    """Read named identifiers as strings before CSV type inference can discard significant zeros."""
    import csv

    with source.open(encoding="utf-8-sig", newline="") as stream:
        headings = next(csv.reader(stream), [])
    declared = {field.casefold() for field in identifiers or ()}
    fields = {
        heading: "string"
        for heading in headings
        if heading.casefold() in declared
        or heading.casefold().endswith("_id")
        or heading.casefold() == "id"
    }
    return pd.read_csv(source, dtype=fields, keep_default_na=False)


def _adapt_historical_csv(source: Path, *, bundle_id: str):
    """Adapt declared historical CSV fields while keeping the original columns and identities."""
    import csv
    import json
    import re

    from mining_pipeline.core.datasets.fingerprints import sha256_value

    frame = read_identifier_csv(source)
    frame["source_attributes"] = [
        json.dumps(record, ensure_ascii=False)
        for record in json.loads(frame.to_json(orient="records", force_ascii=False))
    ]
    aliases = {
        "total_depth_m": "depth_m",
        "historical_profile": "profile",
        "historical_picket": "picket",
        "target_area": "area",
        "sample_length_m": "length_m",
        "description_en": "description",
    }
    for column in list(frame):
        canonical = aliases.get(str(column).casefold(), str(column).casefold())
        if canonical != column and canonical not in frame:
            if canonical.casefold() == str(column).casefold():
                frame.rename(columns={column: canonical}, inplace=True)
            else:
                frame[canonical] = frame[column]
    columns = set(frame)
    kind = "unsupported"
    if {"source_id", "source_type"} <= columns:
        kind = "source_catalogue"
    elif "hole_id" in columns:
        if {"from_m", "to_m"} <= columns:
            has_assays = any(str(column).endswith(("_pct", "_gpt", "_ppm")) for column in columns)
            if "description" in columns and has_assays:
                kind = "samples_and_lithology"
            elif "description" in columns:
                kind = "lithology"
            elif has_assays:
                kind = "samples"
        elif "depth_m" in columns:
            kind = "holes"
        frame["original_hole_id"] = frame["hole_id"]
        identities = []
        bases = []
        for value in frame["hole_id"]:
            original = str(value).strip() if pd.notna(value) else ""
            if re.fullmatch(r"DH-(.+)-\d+", original, re.I):
                identities.append(original.upper())
                bases.append("declared hole ID")
            elif original:
                suffix = sha256_value(original)[:12].upper()
                identities.append(f"DH-BUNDLE{bundle_id.upper()}-{suffix}")
                bases.append("source bundle; report unverified")
            else:
                identities.append(None)
                bases.append("missing hole identity")
        frame["hole_id"] = identities
        frame["identity_basis"] = bases
        for column in frame:
            if str(column).endswith(("_m", "_pct", "_gpt", "_ppm")):
                frame[column] = pd.to_numeric(frame[column], errors="coerce")
        if kind in {"holes", "lithology", "samples", "samples_and_lithology"}:
            frame["normalization_valid"] = _valid(frame, kind)
    if "source_file" in frame:
        frame["original_source_file"] = frame["source_file"]
    frame["source_file"] = source.name
    frame["source_path"] = str(source.resolve())
    frame["source_sha256"] = sha256_file(source)
    starts = []
    ends = []
    with source.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.reader(stream)
        next(rows, None)
        previous_end = rows.line_num
        for row in rows:
            start = previous_end + 1
            previous_end = rows.line_num
            if row and (len(row) > 1 or row[0].strip()):
                starts.append(start)
                ends.append(rows.line_num)
    if len(starts) != len(frame):
        raise ValueError("CSV row locators differ from the parsed table")
    frame["source_row"] = starts
    frame["source_row_end"] = ends
    frame["source_record_locator"] = "CSV original physical line range including the header"
    frame["scientific_role"] = "source metadata" if kind == "source_catalogue" else "observation"
    return kind, frame


def historical_csv_table(source: Path, *, bundle_id: str):
    from mining_pipeline.core.datasets import fields, scientific_contract, tabular_normalization

    def read():
        kind, frame = _adapt_historical_csv(source, bundle_id=bundle_id)
        tables = {"records": frame}
        return tables, {
            "historical_kind": kind,
            "scientific_declaration": historical_declaration(
                tables, family="historical_drilling_csv", kind=kind
            ).model_dump(mode="json"),
        }

    data = normalize(
        source,
        family="historical_drilling_csv",
        reader=read,
        validator=lambda data: require_columns(
            data.tables["records"], {"source_attributes", "source_row"}, "records"
        ),
        code_paths=[
            Path(__file__),
            Path(fields.__file__),
            Path(tabular_normalization.__file__),
            Path(scientific_contract.__file__),
        ],
        parameters={"historical_bundle_id": bundle_id},
        allow_empty=True,
    )
    import json

    declaration = ScientificDeclaration.model_validate_json(
        json.dumps(data.metadata["scientific_declaration"])
    )
    contract = contract_from_normalized(data, declaration)
    frame = data.frame_with_provenance("records").rename(
        columns={
            "_source_id": "normalization_source_id",
            "_source_record": "normalization_record",
        }
    )
    frame["scientific_contract_fingerprint"] = contract.fingerprint()
    frame.attrs["scientific_contract"] = contract.model_dump(mode="json")
    frame.attrs["normalized_dataset"] = str(data.directory)
    return data.metadata["historical_kind"], frame
