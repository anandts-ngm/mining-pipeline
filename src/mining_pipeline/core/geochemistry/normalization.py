"""Geochemical adapters preserve analytical methods, controls and censoring."""

from dataclasses import asdict
from pathlib import Path

import pandas as pd

from mining_pipeline.core.datasets.normalized_data import NormalizedData, normalize, require_columns
from mining_pipeline.core.datasets.scientific_contract import (
    OriginalRecordLocator,
    QualityDeclaration,
    QuantityDeclaration,
    ScientificDatasetContract,
    ScientificDeclaration,
    SpatialDeclaration,
    UncertaintyDeclaration,
    contract_from_normalized,
)

from ..datasets.fields import spreadsheet_fields
from .units import canonical_unit


def _source_unit(values: pd.Series) -> str | None:
    declared = {canonical_unit(value) for value in values.dropna()}
    return next(iter(declared)) if len(declared) == 1 else None


def _locators(data: NormalizedData, definitions) -> tuple[OriginalRecordLocator, ...]:
    result = []
    for table, fields in definitions:
        if set(fields).issubset(data.tables[table].columns):
            result.append(
                OriginalRecordLocator(
                    table=table,
                    fields=fields,
                    basis="Original worksheet name and 1-based Excel row or logical CSV record; analyte_column is zero-based source column position",
                )
            )
    return tuple(result)


def _pxrf_spatial(data: NormalizedData) -> SpatialDeclaration:
    readings = data.tables["readings"]
    coordinate_sources = set(readings.coordinate_source.dropna())
    epsg = data.metadata.get("projected_epsg")
    if coordinate_sources == {"easting_northing"} and epsg is not None:
        from pyproj import CRS

        crs = CRS.from_epsg(epsg)
        unit = crs.axis_info[0].unit_name
        return SpatialDeclaration(
            source_crs=f"EPSG:{epsg}",
            processing_crs=f"EPSG:{epsg}",
            coordinate_convention="easting/northing columns are x/y in the caller-declared source CRS",
            horizontal_unit="m" if unit == "metre" else unit,
            support_kind="point",
        )
    return SpatialDeclaration(support_kind="point")


def scientific_declaration(data: NormalizedData) -> ScientificDeclaration:
    """Describe published domain fields without promoting screening assumptions to validation."""
    from mining_pipeline.core.datasets.normalized_data import load_dataset

    published = load_dataset(data.directory, family=data.family)
    if published.manifest != data.manifest:
        raise ValueError("geochemistry dataset manifest differs from the published payload")
    data = published
    if data.family == "geochemistry_pxrf":
        results = data.tables["results"]
        reported_unit = _source_unit(results.reported_unit) if "reported_unit" in results else None
        errors = pd.to_numeric(results.error_1s_ppm, errors="coerce")
        uncertainty = (
            UncertaintyDeclaration(
                kind="reported",
                unit="ppm",
                field="error_1s_ppm",
                basis="Vendor-reported Error1s converted to ppm; available per record only, not total analytical or geological uncertainty and no independently established coverage",
            )
            if errors.between(0, float("inf"), inclusive="left").any()
            else UncertaintyDeclaration()
        )
        quantities = [
            QuantityDeclaration(
                name="concentration",
                table="results",
                field="concentration_ppm",
                unit="ppm",
                source_unit=reported_unit,
                uncertainty=uncertainty,
            ),
            QuantityDeclaration(
                name="detection_limit", table="results", field="detection_limit_ppm", unit="ppm"
            ),
            QuantityDeclaration(
                name="reported_instrument_error", table="results", field="error_1s_ppm", unit="ppm"
            ),
        ]
        for field, name in (
            ("reported_value", "reported_native_value"),
            ("reported_error", "reported_native_error"),
        ):
            if field in results:
                quantities.append(
                    QuantityDeclaration(name=name, table="results", field=field, unit=reported_unit)
                )
        spatial = _pxrf_spatial(data)
        quality = QualityDeclaration(
            validity_fields=(
                "readings.control_kind",
                "readings.coordinate_source",
                "results.censored",
                "results.missing",
            ),
            support_fields=("readings.coordinate_epsg",),
            support_status="recorded" if spatial.processing_crs is not None else "unrecorded",
            limitations=(
                "Unit conversion is not an independently validated instrument calibration; source units and conversion factors are retained per result.",
                "Detection limits may be literal bounds or the existing 3*Error1s screening rule; inspect each result's basis and missing values.",
                "Counting errors are vendor reports, may be absent or invalid per row, and do not include sampling, preparation, matrix or calibration error.",
                "Undocumented native-scale observations remain raw values with missing canonical concentration; controls and unknown reading roles are retained, not universally eligible.",
                "Mixed, absent or undeclared coordinate references have no single source CRS. Legacy latitude/longitude conventions are not promoted to authoritative datum declarations.",
                "Elevation units/datum and independent scientific QA/QC remain unrecorded; original cell locators may be unavailable in legacy packages.",
            ),
        )
        locators = _locators(
            data,
            [
                ("readings", ("source_sheet", "source_record")),
                ("results", ("source_sheet", "source_record", "source_column")),
            ],
        )
    elif data.family == "geochemistry_laboratory":
        results = data.tables["results"]
        quantities = [
            QuantityDeclaration(
                name="concentration",
                table="results",
                field="value_ppm",
                unit="ppm",
                source_unit=_source_unit(results.reported_unit),
            ),
            QuantityDeclaration(
                name="lower_detection_limit",
                table="results",
                field="lower_detection_ppm",
                unit="ppm",
            ),
            QuantityDeclaration(
                name="upper_detection_limit",
                table="results",
                field="upper_detection_ppm",
                unit="ppm",
            ),
        ]
        spatial = SpatialDeclaration(support_kind="nonspatial")
        quality = QualityDeclaration(
            validity_fields=("results.censored", "results.over_limit", "results.not_analysed"),
            limitations=(
                "A left or right censored value is a reported bound, not an exact concentration; raw cell text, method, analyte, units and limits remain authoritative.",
                "Unit conversion is not independent laboratory calibration or certified QA/QC; no laboratory standard deviation or coverage has been supplied.",
                "Certificates contain no sample geometry; a separately declared sampling join is required for spatial interpretation. No universal decision eligibility is assigned.",
            ),
        )
        locators = _locators(
            data, [("results", ("source_sheet", "source_record", "analyte_column"))]
        )
    elif data.family == "geochemistry_sampling":
        quantities = [
            QuantityDeclaration(name=name, table="samples", field=field, unit=unit)
            for name, field, unit in (
                ("sample_length", "length_m", "m"),
                ("interval_from", "from_m", "m"),
                ("interval_to", "to_m", "m"),
                ("channel_width", "channel_width_cm", "cm"),
                ("sample_weight", "weight_kg", "kg"),
                ("elevation", "elevation", None),
            )
            if field in data.tables["samples"]
        ]
        spatial = SpatialDeclaration(support_kind="point")
        quality = QualityDeclaration(
            validity_fields=("samples.control_kind", "samples.qa_qc", "samples.validation_status"),
            limitations=(
                "Collection mode and original QA/QC labels are observations, not evidence of human approval or universal geological eligibility.",
                "Dimensions retain the units explicitly named by their source fields; easting/northing and RL do not by themselves declare CRS, elevation units or vertical datum.",
                "Sampling support volume, positional uncertainty, independent QA/QC and any geological interpretation require separate declarations.",
            ),
        )
        locators = _locators(data, [("samples", ("source_sheet", "source_record"))])
    else:
        raise ValueError(f"unsupported geochemistry scientific declaration: {data.family}")
    return ScientificDeclaration(
        family=data.family,
        representation="table",
        evidence_kind="observation",
        quantities=tuple(quantities),
        spatial=spatial,
        quality=quality,
        original_record_locators=locators,
    )


def _scientific_contract(data: NormalizedData, family: str) -> ScientificDatasetContract:
    if data.family != family:
        raise ValueError("geochemistry scientific contract family mismatch")
    return contract_from_normalized(data, scientific_declaration(data))


def pxrf_scientific_contract(data: NormalizedData) -> ScientificDatasetContract:
    return _scientific_contract(data, "geochemistry_pxrf")


def assay_scientific_contract(data: NormalizedData) -> ScientificDatasetContract:
    return _scientific_contract(data, "geochemistry_laboratory")


def sampling_scientific_contract(data: NormalizedData) -> ScientificDatasetContract:
    return _scientific_contract(data, "geochemistry_sampling")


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
    measurement_sheet: str | None = None,
    blank_below_detection: tuple[str, ...] = (),
    unmatched_readings: dict[str, str] | None = None,
    cache_root: Path | None = None,
) -> NormalizedData:
    from mining_pipeline.core.geochemistry import bruker_workbook
    from mining_pipeline.core.geochemistry import pxrf_readers as pxrf

    parameters = {
        "projected_epsg": projected_epsg,
        "native_unit": native_unit,
        "sheet_name": sheet_name,
        "metadata_columns": metadata_columns,
        "native_table": native_table,
        "measurement_sheet": measurement_sheet,
        "blank_below_detection": sorted(blank_below_detection) or None,
        "unmatched_readings": unmatched_readings or None,
    }
    if (blank_below_detection or unmatched_readings) and not native_table:
        raise ValueError("blank and unmatched-reading declarations need a named native table")
    if unmatched_readings and measurement_sheet is None:
        raise ValueError("unmatched readings are declared against a measurement sheet")

    def read():
        if measurement_sheet is not None:
            if not native_table or sheet_name is None:
                raise ValueError("a measurement sheet completes a named native element sheet")
            export = bruker_workbook.read_bruker_workbook(
                source,
                sheet=sheet_name,
                measurement_sheet=measurement_sheet,
                projected_epsg=projected_epsg,
                native_unit=native_unit,
                metadata_columns=metadata_columns,
                blank_below_detection=blank_below_detection,
                unmatched_readings=unmatched_readings,
            )
        elif native_table:
            export = pxrf._read_native_element_table(
                source,
                projected_epsg=projected_epsg,
                native_unit=native_unit,
                sheet_name=sheet_name,
                metadata_columns=metadata_columns,
                blank_below_detection=blank_below_detection,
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
            Path(bruker_workbook.__file__),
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
