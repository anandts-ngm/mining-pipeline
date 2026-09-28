"""Geochemical adapters preserve analytical methods, controls and censoring."""

from dataclasses import asdict
from pathlib import Path

import pandas as pd

from mining_pipeline.core.datasets.normalized_data import NormalizedData, normalize, require_columns

from ..datasets.fields import spreadsheet_fields


def _validate_pxrf(data: NormalizedData) -> None:
    if data.metadata.get("concentration_unit") != "ppm":
        raise ValueError("normalized pXRF concentration unit must be ppm")
    readings, results = data.tables["readings"], data.tables["results"]
    require_columns(readings, {"reading_key", "control_kind", "coordinate_source"}, "pXRF readings")
    require_columns(
        results,
        {
            "reading_key",
            "element",
            "concentration_ppm",
            "error_1s_ppm",
            "detection_limit_ppm",
            "censored",
            "missing",
        },
        "pXRF results",
    )
    if readings.reading_key.isna().any() or readings.reading_key.duplicated().any():
        raise ValueError("pXRF reading identities must be unique")
    if not results.reading_key.isin(readings.reading_key).all():
        raise ValueError("pXRF results reference absent readings")
    if results.duplicated(["reading_key", "element"]).any():
        raise ValueError("repeated pXRF element in the same reading")
    if (results.censored & results.missing).any():
        raise ValueError("pXRF result cannot be both censored and missing")


def normalize_pxrf(
    source: Path,
    *,
    projected_epsg: int | None = None,
    native_unit: str | None = None,
    sheet_name: str | None = None,
    metadata_columns: dict[str, str] | None = None,
    native_table: bool = False,
    cache_root: Path | None = None,
) -> NormalizedData:
    from mining_pipeline.core.geochemistry import pxrf_readers as pxrf

    parameters = {
        "projected_epsg": projected_epsg,
        "native_unit": native_unit,
        "sheet_name": sheet_name,
        "metadata_columns": metadata_columns,
        "native_table": native_table,
    }

    def read():
        if native_table:
            export = pxrf._read_native_element_table(
                source,
                projected_epsg=projected_epsg,
                native_unit=native_unit,
                sheet_name=sheet_name,
                metadata_columns=metadata_columns,
            )
        else:
            export = pxrf._read_pxrf(source, projected_epsg=projected_epsg, native_unit=native_unit)
        readings = export.readings.drop(columns=["source", "source_path"], errors="ignore")
        spreadsheet_fields(readings, ["test_label", "sample_code", "info", "qa_type"])
        return {"readings": readings, "results": export.results}, {
            "concentration_unit": "ppm",
            "projected_epsg": projected_epsg,
            "geographic_epsg": 4326,
            "vertical_reference": "unspecified",
            "native_unit_declaration": native_unit,
            "coordinate_reference": "per-reading coordinate_source and coordinate_epsg",
        }

    return normalize(
        source,
        family="geochemistry_pxrf",
        reader=read,
        validator=_validate_pxrf,
        code_paths=[
            Path(__file__),
            Path(pxrf.__file__),
            Path(__file__).parents[1] / "datasets" / "fields.py",
        ],
        parameters=(
            {
                key: value
                for key, value in parameters.items()
                if value is not None and key != "native_table"
            }
            if Path(source).is_dir()
            else parameters
        ),
        cache_root=cache_root,
    )


def _validate_assays(data: NormalizedData) -> None:
    results = data.tables["results"]
    require_columns(
        results,
        {
            "sample_id",
            "analyte",
            "method",
            "value_ppm",
            "censored",
            "over_limit",
            "not_analysed",
            "raw_value",
            "source_record",
            "analyte_column",
        },
        "laboratory results",
    )
    if data.metadata.get("concentration_unit") != "ppm":
        raise ValueError("normalized laboratory concentration unit must be ppm")
    if results[["censored", "over_limit", "not_analysed"]].astype(int).sum(axis=1).gt(1).any():
        raise ValueError("laboratory absence/censoring states must be exclusive")
    if results.duplicated(["source_record", "analyte_column"]).any():
        raise ValueError("laboratory result identity must retain source row and analyte column")


def normalize_assays(source: Path, *, cache_root: Path | None = None) -> NormalizedData:
    from mining_pipeline.core.geochemistry import assay_readers as assay_lab

    def read():
        certificate = assay_lab._read_sgs_certificate(source)
        return {"results": certificate.results}, {
            "job": certificate.job,
            "batch": certificate.batch,
            "received": certificate.received,
            "reported": certificate.reported,
            "analytes": [asdict(a) for a in certificate.analytes],
            "concentration_unit": "ppm",
            "coordinate_reference": "not_supplied",
        }

    return normalize(
        source,
        family="geochemistry_laboratory",
        reader=read,
        validator=_validate_assays,
        code_paths=[Path(__file__), Path(assay_lab.__file__)],
        cache_root=cache_root,
    )


def normalize_sampling(source: Path, *, cache_root: Path | None = None) -> NormalizedData:
    from mining_pipeline.core.geochemistry import pxrf_readers as pxrf
    from mining_pipeline.core.geochemistry import sample_ids
    from mining_pipeline.core.geochemistry import sampling_readers as rock_sampling

    def validate(data):
        require_columns(
            data.tables["samples"],
            {"sample_id", "sample_id_raw", "control_kind", "source_sheet"},
            "sampling journal",
        )

    def read():
        frame = rock_sampling._read_sampling_journal(source)
        # Identifiers and descriptive fields in spreadsheets can mix numbers and text.
        for name in frame:
            if frame[name].dtype == object:
                frame[name] = frame[name].map(lambda value: str(value) if pd.notna(value) else None)
        return {"samples": frame}, {
            "coordinate_reference": "undeclared; resolved by project configuration",
            "vertical_reference": "unspecified",
            "distance_unit": "m",
        }

    return normalize(
        source,
        family="geochemistry_sampling",
        reader=read,
        validator=validate,
        code_paths=[
            Path(__file__),
            Path(rock_sampling.__file__),
            Path(sample_ids.__file__),
            Path(pxrf.__file__),
        ],
        cache_root=cache_root,
    )
