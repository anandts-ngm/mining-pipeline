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


def combine_exports(exports: list[VantaExport]) -> VantaExport:
    """Combine exports and overlay classified aggregate rows onto matching raw readings."""

    import pandas as pd

    if not exports:
        raise PXRFError("no pXRF exports to combine")
    readings = pd.concat(
        [item.readings.dropna(axis="columns", how="all") for item in exports],
        ignore_index=True,
        sort=False,
    )
    # Identical source bytes mounted twice describe the same readings.
    readings = readings.drop_duplicates("reading_key", keep="first").reset_index(drop=True)
    results = pd.concat([item.results for item in exports], ignore_index=True, sort=False)
    results = results.drop_duplicates(["reading_key", "element"], keep="first").reset_index(
        drop=True
    )
    has_error = results.groupby("reading_key")["error_1s_ppm"].apply(
        lambda values: bool(values.notna().any())
    )

    def fingerprints():
        found: dict[tuple[tuple[str, str], ...], list[str]] = {}
        for key in results["reading_key"].unique():
            group = results[
                (results["reading_key"] == key) & results["element"].isin(SCREENING_ELEMENTS)
            ].set_index("element")
            reported = group[~group["missing"]]
            if len(reported) < 5:
                continue
            tokens = []
            for element in SCREENING_ELEMENTS:
                if element not in group.index:
                    value = "missing"
                else:
                    row = group.loc[element]
                    if isinstance(row, pd.DataFrame):
                        row = row.iloc[-1]
                    if bool(row["missing"]):
                        value = "missing"
                    elif bool(row["censored"]):
                        value = "censored"
                    else:
                        value = f"{float(row['concentration_ppm']):.8g}"
                tokens.append((element, value))
            found.setdefault(tuple(tokens), []).append(str(key))
        return found

    matching = fingerprints()
    reading_index = readings.set_index("reading_key", drop=False)
    if not reading_index.index.is_unique:
        raise PXRFError("combined pXRF reading keys are not unique")
    drop_keys: set[str] = set()
    overlay_columns = {
        "sample_code",
        "qa_type",
        "source_qa_qc",
        "sampler",
        "easting",
        "northing",
        "elevation",
        "coordinate_system",
        "coordinate_match_status",
        "coordinate_note",
        "grid_line",
        "sample_weight_kg",
    }

    def indexed_row(key: str):
        row = reading_index.loc[key]
        if isinstance(row, pd.DataFrame):  # guarded by the unique-index assertion above
            raise PXRFError(f"combined pXRF reading key is duplicated: {key}")
        return row

    def quality(key: str) -> int:
        row = indexed_row(key)
        score = 8 if has_error.get(key, False) else 0
        if row.get("coordinate_source") != "none":
            score += 4
        if pd.notna(row.get("sample_code")):
            score += 2
        if row.get("control_kind") not in {None, ControlKind.UNKNOWN.value}:
            score += 1
        return score

    def ordered(keys: list[str]) -> list[str]:
        return sorted(keys, key=lambda key: int(indexed_row(key)["reading_index"]))

    for matched_keys in matching.values():
        by_source: dict[str, list[str]] = {}
        for key in matched_keys:
            row = indexed_row(key)
            by_source.setdefault(str(row.get("source_path", row.get("source"))), []).append(key)
        if len(by_source) < 2:
            continue
        canonical_source, canonical_keys = max(
            by_source.items(),
            key=lambda item: (len(item[1]), max(quality(key) for key in item[1])),
        )
        canonical_keys = ordered(canonical_keys)
        for source, source_keys in by_source.items():
            if source == canonical_source:
                continue
            for source_key, target_key in zip(ordered(source_keys), canonical_keys, strict=False):
                source_row = indexed_row(source_key)
                target_row = indexed_row(target_key)
                for column in overlay_columns & set(readings.columns):
                    value = source_row.get(column)
                    current = target_row.get(column)
                    if pd.notna(value) and (pd.isna(current) or str(current).strip() == ""):
                        reading_index.at[target_key, column] = value
                classified_kind = source_row.get("control_kind")
                if classified_kind not in {None, ControlKind.UNKNOWN.value} and pd.notna(
                    classified_kind
                ):
                    reading_index.at[target_key, "control_kind"] = classified_kind
                if pd.notna(source_row.get("sample_code")) or classified_kind not in {
                    None,
                    ControlKind.UNKNOWN.value,
                }:
                    reading_index.at[target_key, "classification_source"] = source_row.get("source")
                if (
                    {"easting", "northing"} <= set(reading_index.columns)
                    and pd.notna(reading_index.at[target_key, "easting"])
                    and pd.notna(reading_index.at[target_key, "northing"])
                ):
                    reading_index.at[target_key, "coordinate_source"] = "easting_northing"
                drop_keys.add(source_key)

    readings = reading_index.loc[~reading_index.index.isin(drop_keys)].reset_index(drop=True)
    results = results[~results["reading_key"].isin(drop_keys)].reset_index(drop=True)
    return VantaExport(source=exports[0].source, readings=readings, results=results)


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
    readings = data.frame("readings")
    readings["source"] = data.manifest["source_name"] if path.is_dir() else path.name
    readings["source_path"] = str(path.resolve())
    readings.attrs["normalized_dataset"] = str(data.directory)
    return VantaExport(path, readings, data.frame("results"))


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
