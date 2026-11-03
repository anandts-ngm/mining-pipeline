"""Historical hole registers retain unlocated holes and original interval assays."""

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
