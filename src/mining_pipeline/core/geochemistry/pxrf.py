"""Portable-XRF field screening readings, in both the shapes this project receives them.

The instrument writes one row per reading and seven columns per element, so a routine 40-element
geochemistry method arrives as roughly 300 columns of which most are calibration bookkeeping. A
processed workbook of the same campaign arrives quite differently - one ``<El>_ppm`` column per
element, coordinates already projected, and a ``QA_Type`` column naming the control samples. Both
are pXRF results and both have to be readable, because between them they carry things neither has
alone: the raw export holds the per-channel counting error, and the processed workbook holds the
QA/QC classification without which none of the methodology's section 7 checks can run at all.

Three judgements live here.

A non-detect is not a measurement of zero. The instrument reports it as a concentration of exactly
zero while still reporting the counting error for that channel, so zero is censored data and
averaging it as zero ppm drags every summary statistic toward the floor. A *blank* cell is a third
state again - the channel was not reported - and collapsing it into "below detection" understates
how much of an element column is real.

A control reading is not ground. Calibration checks, CRMs and blanks are measurements of known
material, and leaving them in the population both inflates the background and manufactures
anomalies out of the check standard itself.

A threshold that no sample can reach is not a threshold. A log-Tukey fence has no physical bound,
and on a high-grade population it can land above 100 wt% - reported as a background level, and
guaranteeing zero anomalies for reasons that have nothing to do with the ground.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from mining_pipeline.core.geochemistry.pxrf_readers import (
    _BACKUP_META as _BACKUP_META,
)
from mining_pipeline.core.geochemistry.pxrf_readers import (
    _CONTROL_PATTERNS as _CONTROL_PATTERNS,
)
from mining_pipeline.core.geochemistry.pxrf_readers import (
    _DECLARED_UNIT_TO_PPM as _DECLARED_UNIT_TO_PPM,
)
from mining_pipeline.core.geochemistry.pxrf_readers import (
    _ELEMENT_FIELD as _ELEMENT_FIELD,
)
from mining_pipeline.core.geochemistry.pxrf_readers import (
    _ELEMENT_PPM as _ELEMENT_PPM,
)
from mining_pipeline.core.geochemistry.pxrf_readers import (
    _PROCESSED_META as _PROCESSED_META,
)
from mining_pipeline.core.geochemistry.pxrf_readers import (
    _RAW_META as _RAW_META,
)
from mining_pipeline.core.geochemistry.pxrf_readers import (
    _UNIT_TABLE_ELEMENT as _UNIT_TABLE_ELEMENT,
)
from mining_pipeline.core.geochemistry.pxrf_readers import (
    _UNIT_TABLE_UNIT as _UNIT_TABLE_UNIT,
)
from mining_pipeline.core.geochemistry.pxrf_readers import (
    CONTROL_KINDS as CONTROL_KINDS,
)
from mining_pipeline.core.geochemistry.pxrf_readers import (
    DETECTION_LIMIT_SIGMA as DETECTION_LIMIT_SIGMA,
)
from mining_pipeline.core.geochemistry.pxrf_readers import (
    ControlKind as ControlKind,
)
from mining_pipeline.core.geochemistry.pxrf_readers import (
    PXRFError as PXRFError,
)
from mining_pipeline.core.geochemistry.pxrf_readers import (
    VantaExport as VantaExport,
)
from mining_pipeline.core.geochemistry.pxrf_readers import (
    _base_readings as _base_readings,
)
from mining_pipeline.core.geochemistry.pxrf_readers import (
    _coordinates as _coordinates,
)
from mining_pipeline.core.geochemistry.pxrf_readers import (
    _declared_units as _declared_units,
)
from mining_pipeline.core.geochemistry.pxrf_readers import (
    _element_sheets as _element_sheets,
)
from mining_pipeline.core.geochemistry.pxrf_readers import (
    _ppm_columns as _ppm_columns,
)
from mining_pipeline.core.geochemistry.pxrf_readers import (
    _read_frame as _read_frame,
)
from mining_pipeline.core.geochemistry.pxrf_readers import (
    _read_native_element_table as _read_native_element_table,
)
from mining_pipeline.core.geochemistry.pxrf_readers import (
    _read_pxrf as _read_pxrf,
)
from mining_pipeline.core.geochemistry.pxrf_readers import (
    _tidy_from_pairs as _tidy_from_pairs,
)
from mining_pipeline.core.geochemistry.pxrf_readers import (
    _tidy_from_ppm as _tidy_from_ppm,
)
from mining_pipeline.core.geochemistry.pxrf_readers import (
    canonical_element as canonical_element,
)
from mining_pipeline.core.geochemistry.pxrf_readers import (
    classify_reading as classify_reading,
)
from mining_pipeline.core.geochemistry.pxrf_readers import (
    read_declared_unit_workbook as read_declared_unit_workbook,
)
from mining_pipeline.core.geochemistry.pxrf_readers import (
    read_instrument_backup_csv as read_instrument_backup_csv,
)
from mining_pipeline.core.geochemistry.pxrf_readers import (
    read_screening_workbook as read_screening_workbook,
)
from mining_pipeline.core.geochemistry.pxrf_readers import (
    read_vanta_export as read_vanta_export,
)

if TYPE_CHECKING:  # pragma: no cover - import cost only matters at runtime
    import pandas as pd

__all__ = [
    "DEPOSIT_INDICES",
    "canonical_element",
    "DETECTION_LIMIT_SIGMA",
    "PHYSICAL_CEILING_PPM",
    "SCREENING_ELEMENTS",
    "ControlKind",
    "PXRFError",
    "VantaExport",
    "background_fence",
    "combine_exports",
    "is_pxrf_workbook_candidate",
    "read_pxrf",
    "read_native_element_table",
    "read_screening_workbook",
    "read_vanta_export",
    "screen_anomalies",
    "tukey_upper_fence",
]


#: Reading kinds that measure known material rather than the survey area. Screening excludes them.

#: Multiple of the reported 1-sigma counting error taken as the detection limit. Three sigma is
#: the convention the instrument's own documentation uses, and it is a per-reading quantity: a
#: short reading on a rough surface has a higher limit than a long one on a sawn face.

#: One million ppm is 100 wt%. A threshold above it is an artefact of extrapolating a fence, not
#: a concentration anything can have.
PHYSICAL_CEILING_PPM: float = 1_000_000.0

#: Elements the methodology maps individually (guide section 12.3). Deliberately the guide's list
#: and not a superset: adding elements here would publish screening the methodology never asked
#: for. Sb and Ag reach the deposit indices below without being promoted to standalone maps.
SCREENING_ELEMENTS: tuple[str, ...] = ("Cu", "Pb", "Zn", "As", "Mo", "W", "Sn", "Mn", "Fe", "S")

#: Deposit-model pathfinder suites (guide section 12.3). An index is only reported when every
#: element in its suite was actually measured - a "porphyry index" computed without S is a
#: different quantity wearing the same name.
DEPOSIT_INDICES: dict[str, tuple[str, ...]] = {
    "porphyry_cu_au": ("Cu", "Mo", "As", "Fe", "S"),
    "epithermal_au_ag": ("As", "Sb", "Pb", "Zn", "Mn", "Fe", "Ag"),
    "skarn": ("Cu", "Zn", "W", "Mo", "Sn", "Fe", "Mn"),
    "polymetallic_vein": ("Pb", "Zn", "Cu", "As", "Sb", "Mn", "Fe"),
}

#: Raw-export dialect: "Cu Concentration" / "Cu Error1s". LE is the light-element residual.

#: Processed dialect: "Cu_ppm".
#: ``Cu_ppm``, and the same column with the instrument named in front of it. Urtiin Gol's
#: master database writes ``pXRF_Cu_ppm`` beside ``SGS_Cu_value`` and Kheseg Uul's soil
#: register writes ``pXRF Cu ppm``, because both carry two analyses per sample; the prefix is
#: which instrument and the separator is whose spreadsheet, neither a different dialect.
#: Optional rather than assumed, and a workbook carrying both spellings of one element would
#: be a contradiction the caller should see rather than a merge.

#: Raw-export reading columns. The units column really does carry a leading space.
#: The instrument backup's own header. ``Name`` carries the sample and ``ID`` is empty in this
#: export, which is the reverse of every other dialect - reading ``ID`` instead leaves every
#: one of 573 readings unidentified and the whole file useless. These names are also the ones
#: the element scan must skip, or ``ID`` is read as a chemical symbol.


#: Processed-workbook reading columns.

#: Label text to reading kind. Matched case-insensitively as a substring, longest first, so
#: "Standard / CRM" resolves to CRM and "Field duplicate" does not resolve to FIELD.


def is_pxrf_workbook_candidate(path: str | Path) -> bool:
    """Whether a file is worth handing to :func:`read_pxrf`.

    ``.csv`` is here for the instrument's own session backup, which is the only dialect that
    does not arrive as a workbook. Recognising the reader's dialects without recognising the
    file extension they come in leaves the readings undiscovered, which looks from the outside
    exactly like an area with no portable-XRF data.
    """

    candidate = Path(path)
    name = candidate.name.casefold()
    return (
        candidate.suffix.casefold() in {".xlsx", ".csv"}
        and not candidate.name.startswith("~$")
        and not any(token in name for token in ("summary", "template", "superseded"))
    )


def read_support_workbook(path: Path) -> dict[str, pd.DataFrame] | None:
    """Recognize sampling plans and supplied CRM assessments without inventing readings."""
    import pandas as pd

    tables = pd.read_excel(path, sheet_name=None, header=None)
    schemas = (
        {"Sample No", "Sample Type", "QA/QC Type"},
        {"Sample ID", "Код", "Элемент", "Хэмжил. (ppm)"},
    )
    for frame in tables.values():
        for row in frame.head(5).itertuples(index=False, name=None):
            fields = {" ".join(str(value).split()) for value in row if pd.notna(value)}
            if any(schema <= fields for schema in schemas):
                return tables
    return None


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
            except (ValueError, TypeError):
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


#: Headers of a per-element unit table, in the dialects seen so far.
#: Multiplier from a declared unit to ppm. Anything absent stays undocumented.


def read_native_element_table(
    path: str | Path,
    *,
    projected_epsg: int | None = None,
    native_unit: str | None = None,
    sheet_name: str | None = None,
    metadata_columns: dict[str, str] | None = None,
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


def background_fence(values, *, ceiling_ppm: float = PHYSICAL_CEILING_PPM):
    """``(fence, reason)`` - delegated to :func:`mining_pipeline.core.geochemistry.geochem.background_fence`.

    The fence was worked out here first, against this instrument's data; it moved to ``geochem``
    when the lab-assay phases needed the same statistics, and this name stays so pXRF callers and
    their tests keep one import.
    """

    from mining_pipeline.core.geochemistry.geochem import background_fence as _fence

    return _fence(values, ceiling_ppm=ceiling_ppm)


def tukey_upper_fence(values) -> float | None:
    """The fence alone, for callers that do not need the rejection reason."""

    fence, _ = background_fence(values)
    return fence


def screen_anomalies(
    export: VantaExport,
    elements: tuple[str, ...] = SCREENING_ELEMENTS,
    *,
    exclude_controls: bool = True,
) -> pd.DataFrame:
    """Per element: the background fence and which field readings sit above it.

    Declared controls are excluded by default. A calibration check or a CRM is a measurement of
    known material: left in, it both raises the background every real sample is judged against
    and counts itself as an anomaly. Readings carrying no label are screened as ground - the raw
    instrument dialect labels only its calibration checks - and ``VantaExport.unclassified_readings``
    reports how many of those the result rests on.

    Elements absent from the method, or whose population cannot support a threshold, carry
    ``screenable=False`` and a reason rather than being dropped. "We could not screen W" and "W is
    at background everywhere" are different findings and must not look the same.
    """

    import pandas as pd

    results = export.results
    from mining_pipeline.core.geochemistry.geochem import element_thresholds

    if exclude_controls:
        keys = set(export.screenable_readings["reading_key"])
        results = results[results["reading_key"].isin(keys)]

    rows = []
    for element in elements:
        subset = results[results["element"] == element]
        detected = subset[~subset["censored"] & ~subset["missing"]]
        statistics = element_thresholds(
            subset[~subset["missing"]].rename(columns={"concentration_ppm": "value_ppm"}),
            elements=(element,),
        ).iloc[0]
        if subset.empty:
            fence, reason = None, "element not measured by this method"
        else:
            fence = float(statistics.fence_ppm) if statistics.usable else None
            reason = statistics.reason
        rows.append(
            {
                "element": element,
                "measured": bool(len(subset)),
                "screened_readings": int(len(subset)),
                "population_method": statistics.population_method,
                "unknown_detection_limits": int(statistics.unknown_detection_limits),
                "detections": int(len(detected)),
                "screenable": fence is not None,
                "threshold_ppm": fence,
                "reason": reason,
                "anomalies": (
                    int((detected["concentration_ppm"] > fence).sum()) if fence is not None else 0
                ),
                "max_ppm": (float(detected["concentration_ppm"].max()) if len(detected) else None),
            }
        )
    return pd.DataFrame(rows)
