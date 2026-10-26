"""Portable-XRF field screening readings, in both the shapes this project receives them.

The instrument writes one row per reading and seven columns per element, so a routine 40-element
geochemistry method arrives as roughly 300 columns of which most are calibration bookkeeping. A
processed workbook of the same campaign arrives quite differently - one ``<El>_ppm`` column per
element, coordinates already projected, and a ``QA_Type`` column naming the control samples. Both
are pXRF results and both have to be readable, because between them they carry things neither has
alone: the raw export holds the per-channel counting error, and the processed workbook holds the
QA/QC classification without which none of the methodology's section 7 checks can run at all.

Two judgements live here.

A non-detect is not a measurement of zero. The instrument reports it as a concentration of exactly
zero while still reporting the counting error for that channel, so zero is censored data and
averaging it as zero ppm drags every summary statistic toward the floor. A *blank* cell is a third
state again - the channel was not reported - and collapsing it into "below detection" understates
how much of an element column is real.

A control reading is not ground. Calibration checks, CRMs and blanks are measurements of known
material, and leaving them in the population both inflates the background and manufactures
anomalies out of the check standard itself.
"""

from __future__ import annotations

from pathlib import Path

from mining_pipeline.core.geochemistry.pxrf_readers import (
    ControlKind,
    PXRFError,
    VantaExport,
    classify_reading,
)

__all__ = [
    "SCREENING_ELEMENTS",
    "ControlKind",
    "PXRFError",
    "VantaExport",
    "acquisition_identity",
    "classify_reading",
    "combine_exports",
    "read_native_element_table",
    "read_pxrf",
]

#: Elements the methodology maps individually (guide section 12.3). Deliberately the guide's list
#: and not a superset: adding elements here would publish screening the methodology never asked
#: for. Sb and Ag are measured without being promoted to standalone maps.
SCREENING_ELEMENTS: tuple[str, ...] = ("Cu", "Pb", "Zn", "As", "Mo", "W", "Sn", "Mn", "Fe", "S")


def acquisition_identity(row, *, fallback: str | None = None) -> str:
    """Use the instrument acquisition key, otherwise the content-addressed source row.

    Sample names and concentrations are never acquisition identifiers: the same material can
    be measured twice, and unrelated samples can have identical rounded results.
    """
    import json
    import re

    import pandas as pd

    values = [row.get(key) for key in ("instrument_serial", "reading_number", "measured_at")]
    if all(pd.notna(value) and str(value).strip() for value in values):
        recorded = str(values[2]).strip()
        if re.match(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", recorded):
            try:
                timestamp = pd.Timestamp(recorded)
            except ValueError, TypeError:
                pass
            else:
                if timestamp.tzinfo is not None:
                    timestamp = timestamp.tz_convert("UTC")
                # A naive instrument clock stays naive; no local timezone is inferred.
                return "acquisition:" + json.dumps(
                    [str(value).strip() for value in values[:2]] + [timestamp.isoformat()]
                )
    return "source:" + (fallback if fallback is not None else str(row["reading_key"]))


def _merge_acquisition_results(frames, key):
    import numpy as np
    import pandas as pd

    frame = pd.concat(frames, ignore_index=True)
    measurements = ["concentration_ppm", "error_1s_ppm", "detection_limit_ppm", "censored"]
    rows = []
    for element, group in frame.groupby("element", sort=False):
        reported = group[~group["missing"]]
        available = reported if len(reported) else group
        checked = list(measurements)
        if available.concentration_ppm.isna().all() and "reported_value" in available:
            checked.append("reported_value")
            if available.get("reported_unit", pd.Series(dtype=str)).dropna().nunique() > 1:
                raise PXRFError(f"conflicting pXRF re-export native units for {element}")
        for column in checked:
            values = available[column].dropna().to_numpy(dtype=float)
            if len(values) > 1 and not np.isclose(values, values[0], rtol=1e-12, atol=1e-12).all():
                raise PXRFError(f"conflicting pXRF re-export values for {element}")
        row = available.iloc[0].copy()
        for column in frame.columns:
            values = available[column].dropna()
            if pd.isna(row[column]) and len(values):
                row[column] = values.iloc[0]
        row["reading_key"] = key
        rows.append(row)
    return pd.DataFrame(rows, columns=frame.columns)


def combine_exports(exports: list[VantaExport]) -> VantaExport:
    """Combine proven re-exports, preserving distinct acquisitions and source references."""
    import json

    import numpy as np
    import pandas as pd

    if not exports:
        raise PXRFError("no pXRF exports to combine")
    readings = pd.concat(
        [item.readings.dropna(axis="columns", how="all") for item in exports],
        ignore_index=True,
        sort=False,
    )
    results = pd.concat([item.results for item in exports], ignore_index=True, sort=False)
    results_by_key = dict(tuple(results.groupby("reading_key", sort=False)))
    readings["acquisition_identity"] = readings.apply(acquisition_identity, axis=1)
    kept, analytical = [], []
    for _, group in readings.groupby("acquisition_identity", sort=False):
        row = group.iloc[0].copy()
        for column in ("sample_code", "control_kind", "method"):
            if column not in group:
                continue
            values = group[column].dropna().astype(str)
            values = values[~values.isin(("", ControlKind.UNKNOWN.value))].unique()
            if len(values) > 1:
                raise PXRFError(f"conflicting pXRF re-export {column}")
            if len(values):
                row[column] = values[0]
        for column, tolerance in (
            ("easting", 0.01),
            ("northing", 0.01),
            ("latitude", 1e-7),
            ("longitude", 1e-7),
        ):
            if column in group:
                values = pd.to_numeric(group[column], errors="coerce").dropna()
                if (
                    len(values) > 1
                    and not np.isclose(values, values.iloc[0], rtol=0, atol=tolerance).all()
                ):
                    raise PXRFError(f"conflicting pXRF re-export {column}")
        for column in group.columns:
            values = group[column].dropna()
            if pd.isna(row[column]) and len(values):
                row[column] = values.iloc[0]
        located = group[group.coordinate_source.ne("none")]
        if len(located):
            row["coordinate_source"] = located.iloc[0].coordinate_source
        sources = []
        for record in group.to_dict(orient="records"):
            if pd.notna(record.get("source_records")):
                sources.extend(json.loads(record["source_records"]))
            else:
                sources.append(
                    {name: str(record.get(name, "")) for name in ("source_path", "reading_key")}
                )
        row["source_records"] = json.dumps(
            list({json.dumps(source, sort_keys=True): source for source in sources}.values())
        )
        kept.append(row)
        frames = [results_by_key[key] for key in group.reading_key.unique()]
        if len(frames) == 1 and frames[0].element.is_unique:
            analytical.append(frames[0])
        else:
            analytical.append(_merge_acquisition_results(frames, row.reading_key))
    return VantaExport(
        source=exports[0].source,
        readings=pd.DataFrame(kept).reset_index(drop=True),
        results=pd.concat(analytical, ignore_index=True),
    )


def read_native_element_table(
    path: str | Path,
    *,
    projected_epsg: int | None = None,
    native_unit: str | None = None,
    sheet_name: str | None = None,
    metadata_columns: dict[str, str] | None = None,
    measurement_sheet: str | None = None,
    blank_below_detection: tuple[str, ...] = (),
    unmatched_readings: dict[str, str] | None = None,
    cache_root: Path | None = None,
) -> VantaExport:
    from mining_pipeline.core.geochemistry.normalization import normalize_pxrf

    data = normalize_pxrf(
        Path(path),
        projected_epsg=projected_epsg,
        native_unit=native_unit,
        sheet_name=sheet_name,
        metadata_columns=metadata_columns,
        native_table=True,
        measurement_sheet=measurement_sheet,
        blank_below_detection=blank_below_detection,
        unmatched_readings=unmatched_readings,
        cache_root=cache_root,
    )
    return _normalized_export(Path(path), data)


def read_pxrf(
    path: str | Path,
    *,
    projected_epsg: int | None = None,
    native_unit: str | None = None,
    cache_root: Path | None = None,
) -> VantaExport:
    """Normalize supported pXRF exports before screening or population reconciliation."""
    from mining_pipeline.core.geochemistry.normalization import normalize_pxrf

    data = normalize_pxrf(
        Path(path), projected_epsg=projected_epsg, native_unit=native_unit, cache_root=cache_root
    )
    return _normalized_export(Path(path), data)


def _normalized_export(path: Path, data) -> VantaExport:
    from mining_pipeline.core.geochemistry.normalization import pxrf_scientific_contract

    readings = data.frame("readings")
    results = data.frame("results")
    readings["source"] = data.manifest["source_name"] if path.is_dir() else path.name
    readings["source_path"] = str(path.resolve())
    readings.attrs["normalized_dataset"] = str(data.directory)
    contract = pxrf_scientific_contract(data).model_dump(mode="json")
    readings.attrs["scientific_contract"] = contract
    results.attrs["normalized_dataset"] = str(data.directory)
    results.attrs["scientific_contract"] = contract
    return VantaExport(path, readings, results)
