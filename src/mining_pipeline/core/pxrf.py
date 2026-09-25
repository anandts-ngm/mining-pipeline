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

import re
from dataclasses import dataclass
from enum import StrEnum
from hashlib import file_digest
from pathlib import Path
from typing import TYPE_CHECKING, Any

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


class PXRFError(Exception):
    """The workbook is not a readable pXRF result set in either supported dialect."""


class ControlKind(StrEnum):
    """What a reading measures. Only ``FIELD`` readings describe the ground."""

    FIELD = "field"
    CALIBRATION = "calibration"
    CRM = "crm"
    BLANK = "blank"
    FIELD_DUPLICATE = "field_duplicate"
    UNKNOWN = "unknown"


#: Reading kinds that measure known material rather than the survey area. Screening excludes them.
CONTROL_KINDS: frozenset[ControlKind] = frozenset(
    {ControlKind.CALIBRATION, ControlKind.CRM, ControlKind.BLANK, ControlKind.FIELD_DUPLICATE}
)

#: Multiple of the reported 1-sigma counting error taken as the detection limit. Three sigma is
#: the convention the instrument's own documentation uses, and it is a per-reading quantity: a
#: short reading on a rough surface has a higher limit than a long one on a sawn face.
DETECTION_LIMIT_SIGMA: float = 3.0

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
_ELEMENT_FIELD = re.compile(r"^(?P<element>[A-Z][a-z]?|LE) (?P<field>Concentration|Error1s)$")

#: Processed dialect: "Cu_ppm".
#: ``Cu_ppm``, and the same column with the instrument named in front of it. Urtiin Gol's
#: master database writes ``pXRF_Cu_ppm`` beside ``SGS_Cu_value`` and Kheseg Uul's soil
#: register writes ``pXRF Cu ppm``, because both carry two analyses per sample; the prefix is
#: which instrument and the separator is whose spreadsheet, neither a different dialect.
#: Optional rather than assumed, and a workbook carrying both spellings of one element would
#: be a contradiction the caller should see rather than a merge.
_ELEMENT_PPM = re.compile(r"^(?:pXRF[ _])?(?P<element>[A-Z][a-z]?|LE)[ _]ppm$", re.IGNORECASE)

#: Raw-export reading columns. The units column really does carry a leading space.
#: The instrument backup's own header. ``Name`` carries the sample and ``ID`` is empty in this
#: export, which is the reverse of every other dialect - reading ``ID`` instead leaves every
#: one of 573 readings unidentified and the whole file useless. These names are also the ones
#: the element scan must skip, or ``ID`` is read as a chemical symbol.
_BACKUP_META: dict[str, str] = {
    "File #": "reading_number",
    "DateTime": "measured_at",
    "Operator": "operator",
    "Name": "sample_code",
    "Application": "method",
    "Method": "test_label",
    "ElapsedTime": "elapsed_time_s",
    "ID": "info",
    "Field1": "field_1",
    "Field2": "field_2",
}

_RAW_META: dict[str, str] = {
    "Instrument Serial Num": "instrument_serial",
    "Reading #": "reading_number",
    "Time": "measured_at",
    "Method Name": "method",
    "Test Label": "test_label",
    "Collimation Status": "collimated",
    "Latitude": "latitude",
    "Longitude": "longitude",
    " Units": "units",
    "Units": "units",
    "Sample ID": "sample_code",
    "Sample Type": "sample_type",
    "Operator": "operator",
    "Notes": "notes",
    "Easting_UTM49N": "easting",
    "Northing_UTM49N": "northing",
    "info": "info",
    "info_bk26_sample": "sample_code",
    "easting": "easting",
    "northing": "northing",
    # The Nergui Undur campaign's workbooks are Mongolian-headed and carry the surveyed
    # position on the same combined sheet as the elements, capitalised. Without these the
    # reader finds every element and no coordinate, and the anomaly layer cannot be written
    # even though the workbook states where each reading was taken.
    "Easting": "easting",
    "Northing": "northing",
    "Дээжийн ID": "sample_code",
    "Багаж дээрх нэр": "info",
    "Хэмжсэн огноо": "measured_at",
    "Sampling QA/QC": "qa_type",
    "RL_elevation": "elevation",
    "Real Time 1": "real_time_1",
    "Real Time 2": "real_time_2",
    "Real Time 3": "real_time_3",
}

#: Processed-workbook reading columns.
_PROCESSED_META: dict[str, str] = {
    "Sample_ID": "sample_code",
    # The contractor's master database keys on Master_ID and keeps the field's own label in
    # Original_Sample_ID; without this the readings parse and none of them is identified.
    "Master_ID": "sample_code",
    "Original_Sample_ID": "field_sample_code",
    "Reading_No": "reading_number",
    "QA_Type": "qa_type",
    "QAQC_Known": "qa_type",
    "Date": "measured_at",
    "Method": "method",
    "Units": "units",
    "Easting": "easting",
    "Northing": "northing",
    "RL": "elevation",
    "Coordinate_System": "coordinate_system",
    "Coordinate_Match_Status": "coordinate_match_status",
    "Coordinate_Note": "coordinate_note",
    "Grid_Line": "grid_line",
    "Source_QA_QC": "source_qa_qc",
    "Source_Sampler": "sampler",
    "Source_Sample_weight_kg": "sample_weight_kg",
}

#: Label text to reading kind. Matched case-insensitively as a substring, longest first, so
#: "Standard / CRM" resolves to CRM and "Field duplicate" does not resolve to FIELD.
_CONTROL_PATTERNS: tuple[tuple[str, ControlKind], ...] = (
    ("field duplicate", ControlKind.FIELD_DUPLICATE),
    ("duplicate", ControlKind.FIELD_DUPLICATE),
    # The sampling journals abbreviate a field duplicate to "Dub" and name their standards by
    # OREAS code ("Oreos 502d" - the register's own spelling); a control typed only that way must
    # not screen as ground.
    ("dub", ControlKind.FIELD_DUPLICATE),
    ("calibration", ControlKind.CALIBRATION),
    ("blank", ControlKind.BLANK),
    ("standard", ControlKind.CRM),
    ("standart", ControlKind.CRM),
    ("crm", ControlKind.CRM),
    ("oreas", ControlKind.CRM),
    ("oreos", ControlKind.CRM),
    ("routine", ControlKind.FIELD),
    ("primary", ControlKind.FIELD),
)


def canonical_element(token: str) -> str:
    """One spelling per element, whichever dialect wrote it.

    Chemical symbols are capitalised, but ``LE`` - the instrument's light-element residual - is
    an initialism, not a symbol, and title-casing it to ``Le`` gives a second name for the same
    channel. Downstream that becomes ``LE_ppm`` beside ``Le_ppm``, which a GeoPackage cannot hold
    at all: its field names are case-insensitive.
    """

    upper = token.strip().upper()
    return "LE" if upper == "LE" else upper[:1] + token.strip()[1:].lower()


def classify_reading(*labels: object) -> ControlKind:
    """The kind a reading's labels declare, or ``UNKNOWN`` when they declare nothing.

    ``UNKNOWN`` is not ``FIELD``. An unlabelled reading might be ground or might be a check
    standard nobody wrote down, and screening it as ground is the mistake this distinction exists
    to prevent.
    """

    import re

    for label in labels:
        if label is None:
            continue
        text = str(label).strip().casefold()
        if not text or text in {"nan", "none", "<na>", "nat"}:
            continue
        for token, kind in _CONTROL_PATTERNS:
            if token in text:
                return kind
        # A bare certified-standard shorthand: the journals sometimes drop the OREAS prefix and
        # write only the code ("24d" for OREAS 24d). The whole cell must be the code - matching
        # it as a substring would misread ordinary remarks.
        if re.fullmatch(r"\d{2,4}[a-z]", text):
            return ControlKind.CRM
    return ControlKind.UNKNOWN


@dataclass(frozen=True)
class VantaExport:
    """One pXRF result set, reshaped.

    ``readings`` holds per-reading metadata, one row each, keyed by ``reading_key`` - the file
    source identity and the row's position. The key is namespaced because every export numbers its own rows
    from one, and merging two days of readings on a bare index silently averages different rocks.

    ``results`` is the tidy table - one row per reading per element - carrying
    ``concentration_ppm``, ``error_1s_ppm``, ``detection_limit_ppm`` and two distinct absence
    flags: ``censored`` (measured, below detection) and ``missing`` (channel not reported).
    """

    source: Path
    readings: pd.DataFrame
    results: pd.DataFrame

    @property
    def elements(self) -> tuple[str, ...]:
        return tuple(sorted(self.results["element"].unique()))

    @property
    def georeferenced(self) -> int:
        """Readings that can be placed on a map. The rest can only be tabulated."""

        return int((self.readings["coordinate_source"] != "none").sum())

    @property
    def screenable_readings(self) -> pd.DataFrame:
        """Readings not declared to be controls.

        The complement of the declared controls rather than only those declared ``FIELD``: the
        raw instrument export labels its calibration checks and nothing else, so requiring a
        positive ``FIELD`` label would discard the entire survey. An undeclared reading is
        presumed to be ground and counted, so the report can say how much of the screened
        population was never classified.
        """

        controls = {kind.value for kind in CONTROL_KINDS}
        return self.readings[~self.readings["control_kind"].isin(controls)]

    @property
    def unclassified_readings(self) -> int:
        """Screened readings carrying no QA/QC label at all."""

        return int((self.readings["control_kind"] == ControlKind.UNKNOWN.value).sum())

    def control_summary(self) -> pd.DataFrame:
        """How many readings of each kind the export declares."""

        import pandas as pd

        counts = self.readings["control_kind"].value_counts()
        return pd.DataFrame(
            {"control_kind": counts.index, "readings": counts.to_numpy()}
        ).sort_values("control_kind", ignore_index=True)

    def detection_summary(self) -> pd.DataFrame:
        """Per element: how much of the column is real signal rather than an absence."""

        summary = (
            self.results.groupby("element", sort=True)
            .agg(
                readings=("concentration_ppm", "size"),
                censored=("censored", "sum"),
                missing=("missing", "sum"),
                median_detection_limit_ppm=("detection_limit_ppm", "median"),
                max_ppm=("concentration_ppm", "max"),
            )
            .reset_index()
        )
        reported = summary["readings"] - summary["missing"]
        summary["detected_fraction"] = (reported - summary["censored"]) / reported.where(
            reported > 0
        )
        return summary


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


def _coordinates(readings, projected_epsg: int | None):
    """Populate ``coordinate_source`` and prefer projected coordinates over instrument lat/lon.

    The handheld's own position is a consumer GPS fix taken through rock; where the crew recorded
    a surveyed easting/northing the two are not interchangeable, and the projected pair is the one
    that belongs on a map. Preferring it is also what keeps readings the instrument failed to
    locate from collapsing into a single false cluster.
    """

    import numpy as np

    has_projected = (
        readings["easting"].notna() & readings["northing"].notna()
        if {"easting", "northing"} <= set(readings.columns)
        else None
    )
    has_geographic = (
        readings["latitude"].between(-90.0, 90.0) & readings["longitude"].between(-180.0, 180.0)
        if {"latitude", "longitude"} <= set(readings.columns)
        else None
    )
    # Some received Vanta workbooks label a surveyed UTM pair as Latitude/Longitude, with
    # northing first and easting second. Treating values such as 5,114,638 / 459,118 as WGS84
    # creates invalid map geometry. The ranges make that labelling error unambiguous; retain the
    # original columns for provenance and populate the projected pair used by GIS products.
    if projected_epsg is not None and has_geographic is not None:
        mislabeled_projected = (
            readings["latitude"].between(0.0, 10_000_000.0)
            & readings["longitude"].between(100_000.0, 1_000_000.0)
            & ~has_geographic
        )
        if bool(mislabeled_projected.any()):
            readings.loc[mislabeled_projected, "easting"] = readings.loc[
                mislabeled_projected, "longitude"
            ]
            readings.loc[mislabeled_projected, "northing"] = readings.loc[
                mislabeled_projected, "latitude"
            ]
            has_projected = readings["easting"].notna() & readings["northing"].notna()
    source = np.full(len(readings), "none", dtype=object)
    if has_geographic is not None:
        source = np.where(has_geographic, "latitude_longitude", source)
    if has_projected is not None:
        source = np.where(has_projected, "easting_northing", source)
    readings["coordinate_source"] = source
    readings["coordinate_epsg"] = projected_epsg if projected_epsg is not None else None
    return readings


def _tidy_from_pairs(frame, reading_keys, measured: dict[str, dict[str, str]]):
    """Raw dialect: a concentration column and a counting-error column per element."""

    import pandas as pd

    tidy = []
    for element, columns in sorted(measured.items()):
        value = pd.to_numeric(frame[columns["Concentration"]], errors="coerce")
        error = pd.to_numeric(frame[columns["Error1s"]], errors="coerce")
        below_detection = frame[columns["Concentration"]].astype(str).str.strip().str.match(r"^<")
        missing = value.isna() & ~below_detection
        censored = below_detection | (~missing & (value <= 0.0))
        tidy.append(
            pd.DataFrame(
                {
                    "reading_key": reading_keys,
                    "element": element,
                    "concentration_ppm": value.where(~censored & ~missing),
                    "error_1s_ppm": error,
                    "detection_limit_ppm": error * DETECTION_LIMIT_SIGMA,
                    "censored": censored,
                    "missing": missing,
                }
            )
        )
    return pd.concat(tidy, ignore_index=True)


def _tidy_from_ppm(frame, reading_keys, columns: dict[str, str]):
    """Processed dialect: one ppm column per element, with no counting error to build a limit."""

    import pandas as pd

    tidy = []
    for element, column in sorted(columns.items()):
        value = pd.to_numeric(frame[column], errors="coerce")
        missing = value.isna()
        censored = ~missing & (value <= 0.0)
        tidy.append(
            pd.DataFrame(
                {
                    "reading_key": reading_keys,
                    "element": element,
                    "concentration_ppm": value.where(~censored & ~missing),
                    # The processed workbook drops the per-channel error, so no detection limit
                    # can be reconstructed from it. Absent, not zero.
                    # The processed workbook drops the per-channel error, so no detection limit
                    # can be reconstructed. Typed NaN rather than pd.NA: an all-NA object column
                    # makes concatenation with the raw dialect's float columns ill-defined.
                    "error_1s_ppm": float("nan"),
                    "detection_limit_ppm": float("nan"),
                    "censored": censored,
                    "missing": missing,
                }
            )
        )
    return pd.concat(tidy, ignore_index=True)


def _read_frame(path: Path):
    import pandas as pd

    try:
        if path.suffix.casefold() == ".csv":
            with path.open(encoding="utf-8-sig") as source:
                first = source.readline().strip()
            separator = first[4:] if first.casefold().startswith("sep=") else ","
            return pd.read_csv(
                path,
                encoding="utf-8-sig",
                sep=separator,
                skiprows=1 if first.casefold().startswith("sep=") else 0,
            )
        return pd.read_excel(path)
    except Exception as exc:  # noqa: BLE001 - surfaced as a phase-level data error
        raise PXRFError(f"cannot read pXRF workbook {path.name}: {exc}") from exc


def _base_readings(frame, path: Path, meta: dict[str, str]):
    import numpy as np
    import pandas as pd

    readings = pd.DataFrame(index=frame.index)
    for source, target in meta.items():
        if source in frame.columns:
            if target in readings:
                readings[target] = (
                    frame[source]
                    if readings[target].isna().all()
                    else readings[target].combine_first(frame[source])
                )
            else:
                readings[target] = frame[source]
        elif target not in readings:
            readings[target] = pd.NA
    readings.insert(0, "reading_index", np.arange(1, len(frame) + 1))
    readings.insert(1, "source", path.name)
    readings["source_path"] = str(path.resolve())
    with path.open("rb") as source:
        namespace = file_digest(source, "sha256").hexdigest()
    readings.insert(2, "reading_key", [f"{namespace}:{i}" for i in readings["reading_index"]])
    for column in ("latitude", "longitude", "easting", "northing", "elevation"):
        if column in readings.columns:
            readings[column] = pd.to_numeric(readings[column], errors="coerce")
    return readings


def read_vanta_export(path: str | Path, *, projected_epsg: int | None = None) -> VantaExport:
    """Parse a raw Vanta workbook - the ``<El> Concentration`` / ``<El> Error1s`` dialect."""

    import pandas as pd

    path = Path(path)
    frame = _read_frame(path)
    if frame.empty:
        raise PXRFError(f"pXRF workbook {path.name} holds no readings")

    pairs: dict[str, dict[str, str]] = {}
    for column in frame.columns:
        matched = _ELEMENT_FIELD.match(str(column))
        if matched:
            pairs.setdefault(canonical_element(matched["element"]), {})[matched["field"]] = str(
                column
            )
    measured = {
        element: columns
        for element, columns in pairs.items()
        if "Concentration" in columns and "Error1s" in columns
    }
    if not measured:
        raise PXRFError(
            f"pXRF workbook {path.name} carries no element concentration/error column pairs"
        )

    readings = _base_readings(frame, path, _RAW_META)
    if {"Date", "Time"} <= set(frame.columns):
        dates = pd.to_datetime(frame["Date"], errors="coerce").dt.strftime("%Y-%m-%d")
        readings["measured_at"] = dates + "T" + frame["Time"].astype(str).str.strip()
    readings["control_kind"] = [
        classify_reading(qa, info, sample, label).value
        for qa, info, sample, label in zip(
            readings.get("qa_type", [None] * len(readings)),
            readings.get("info", [None] * len(readings)),
            readings.get("sample_code", [None] * len(readings)),
            readings.get("test_label", [None] * len(readings)),
            strict=False,
        )
    ]
    readings = _coordinates(readings, projected_epsg)
    results = _tidy_from_pairs(frame, readings["reading_key"].to_numpy(), measured)
    return VantaExport(source=path, readings=readings, results=results)


def read_screening_workbook(path: str | Path, *, projected_epsg: int | None = None) -> VantaExport:
    """Parse a processed pXRF workbook - the ``<El>_ppm`` / ``QA_Type`` dialect.

    This is the shape that carries the QA/QC classification. Without it the methodology's CRM,
    blank and duplicate checks have nothing to identify a control reading by.
    """

    path = Path(path)
    frame = _read_frame(path)
    if frame.empty:
        raise PXRFError(f"pXRF workbook {path.name} holds no readings")

    columns = _ppm_columns(frame)
    # Campaign QA/QC workbooks commonly open on a narrative ``Summary`` sheet and carry the
    # actual classified readings on ``All_classified``. Find the data sheet by schema rather than
    # assuming the first visible tab is the dataset.
    if not columns:
        import pandas as pd

        try:
            workbook = pd.ExcelFile(path)
        except Exception as exc:  # noqa: BLE001 - converted to the reader's domain error below
            raise PXRFError(f"cannot inspect pXRF workbook {path.name}: {exc}") from exc
        # The richest table, not the first one. A campaign workbook can carry a short
        # selection extract - Kheseg Uul's `Au_Final_15`, fifteen rows - ahead of the register
        # it was drawn from, and taking the first match reports 15 readings of 333 without
        # complaining about either.
        best: tuple[int, int] = (0, 0)
        for sheet in workbook.sheet_names:
            preview = pd.read_excel(workbook, sheet_name=sheet, header=None, nrows=12)
            for header, row in enumerate(preview.itertuples(index=False, name=None)):
                if not any(_ELEMENT_PPM.match(str(value)) for value in row if pd.notna(value)):
                    continue
                candidate = pd.read_excel(workbook, sheet_name=sheet, header=header)
                candidate_columns = _ppm_columns(candidate)
                if not candidate_columns:
                    continue
                rank = (len(candidate), len(candidate_columns))
                if rank > best:
                    best, frame, columns = rank, candidate, candidate_columns
                break
    if not columns:
        raise PXRFError(f"pXRF workbook {path.name} carries no '<element>_ppm' columns")

    readings = _base_readings(frame, path, _PROCESSED_META)
    readings["control_kind"] = [
        classify_reading(qa).value for qa in readings.get("qa_type", [None] * len(readings))
    ]
    readings = _coordinates(readings, projected_epsg)
    results = _tidy_from_ppm(frame, readings["reading_key"].to_numpy(), columns)
    return VantaExport(source=path, readings=readings, results=results)


def _ppm_columns(frame) -> dict[str, str]:
    columns: dict[str, str] = {}
    for column in frame.columns:
        matched = _ELEMENT_PPM.match(str(column))
        if matched:
            columns[canonical_element(matched["element"])] = str(column)
    return columns


#: Headers of a per-element unit table, in the dialects seen so far.
_UNIT_TABLE_ELEMENT = {"элемент", "element"}
_UNIT_TABLE_UNIT = {"нэгж", "unit", "units"}
#: Multiplier from a declared unit to ppm. Anything absent stays undocumented.
_DECLARED_UNIT_TO_PPM: dict[str, float] = {
    "ppm": 1.0,
    "mg/kg": 1.0,
    "wt.%": 10_000.0,
    "wt%": 10_000.0,
    "%": 10_000.0,
}


def _declared_units(workbook) -> dict[str, str]:
    """``{element: unit}`` where the workbook states each element's unit itself."""

    import pandas as pd

    for sheet in workbook.sheet_names:
        preview = pd.read_excel(workbook, sheet_name=sheet, header=None, nrows=12)
        for header, row in enumerate(preview.itertuples(index=False, name=None)):
            labels = {str(value).strip().casefold() for value in row if pd.notna(value)}
            if not (labels & _UNIT_TABLE_ELEMENT and labels & _UNIT_TABLE_UNIT):
                continue
            table = pd.read_excel(workbook, sheet_name=sheet, header=header)
            named = {str(column).strip().casefold(): column for column in table.columns}
            element_column = next(named[key] for key in named if key in _UNIT_TABLE_ELEMENT)
            unit_column = next(named[key] for key in named if key in _UNIT_TABLE_UNIT)
            pairs = table[[element_column, unit_column]].dropna()
            declared = {
                str(element).strip(): str(unit).strip()
                for element, unit in pairs.itertuples(index=False)
            }
            if declared:
                return declared
    return {}


def _element_sheets(workbook, declared: dict[str, str]) -> dict[str, tuple[str, Any]]:
    """For each declared element, the sheet holding it in the unit that was declared.

    A workbook of this dialect keeps its trace elements on one sheet in ppm and its major
    elements on another in wt.%, and repeats the trace columns on the wt.% sheet at wt.%
    scale. Reading the first sheet that happens to carry enough element columns therefore
    picks up copper at 0.00 where the survey measured 10 ppm. The sheet whose element set
    matches a declared-unit group exactly is that group's sheet; nothing is inferred from
    magnitudes or from sheet names.
    """

    import pandas as pd

    groups: dict[str, set[str]] = {}
    for element, unit in declared.items():
        groups.setdefault(unit.casefold(), set()).add(element)

    carried: list[tuple[set[str], Any]] = []
    for sheet in workbook.sheet_names:
        frame = pd.read_excel(workbook, sheet_name=sheet)
        present = {str(column).strip() for column in frame.columns} & set(declared)
        if present and "File #" in frame.columns:
            carried.append((present, frame))

    chosen: dict[str, tuple[str, Any]] = {}
    claimed: set[str] = set()
    # A sheet holding exactly one unit group is that group's, unambiguously.
    for present, frame in carried:
        for unit, members in groups.items():
            if present == members:
                claimed.add(unit)
                for element in members:
                    chosen[element] = (unit, frame)
    # The combined sheet repeats every element at the major-element scale, so it can only be
    # trusted for the groups no dedicated sheet claimed - never for one already resolved above.
    for unit, members in groups.items():
        if unit in claimed:
            continue
        for present, frame in carried:
            if members <= present:
                for element in members:
                    chosen.setdefault(element, (unit, frame))
                break
    return chosen


def read_declared_unit_workbook(
    path: str | Path, *, projected_epsg: int | None = None
) -> VantaExport:
    """An element table whose workbook states the unit of every element it reports.

    The Nergui Undur campaign files its portable-XRF results this way: a statistics sheet
    naming each element and its unit, the trace elements in ppm on their own sheet, and a
    combined sheet carrying the surveyed easting and northing. Because the unit is declared
    rather than guessed, these readings can carry a real ``concentration_ppm`` instead of the
    undocumented scale :func:`read_native_element_table` has to fall back to.
    """

    import numpy as np
    import pandas as pd

    path = Path(path)
    try:
        workbook = pd.ExcelFile(path)
    except Exception as exc:  # noqa: BLE001
        raise PXRFError(f"cannot inspect pXRF workbook {path.name}: {exc}") from exc
    declared = _declared_units(workbook)
    if not declared:
        raise PXRFError(f"pXRF workbook {path.name} declares no element units")
    chosen = _element_sheets(workbook, declared)
    if not chosen:
        raise PXRFError(f"pXRF workbook {path.name} declares units for no readable sheet")

    position = None
    for sheet in workbook.sheet_names:
        frame = pd.read_excel(workbook, sheet_name=sheet)
        columns = {str(column).strip() for column in frame.columns}
        if "File #" in columns and {"Easting", "Northing"} <= columns:
            position = frame
            break
    if position is None:
        position = next(iter(chosen.values()))[1]

    position = position[pd.to_numeric(position["File #"], errors="coerce").notna()].reset_index(
        drop=True
    )
    readings = _base_readings(position, path, {**_RAW_META, "File #": "reading_number"})
    readings["control_kind"] = ControlKind.UNKNOWN.value
    readings = _coordinates(readings, projected_epsg)

    order = pd.to_numeric(position["File #"], errors="coerce")
    tidy = []
    for element, (unit, frame) in sorted(chosen.items()):
        # Rows whose File # is not a number are the sheet's own notes and totals; they all
        # coerce to NaN and would collide into one unusable key.
        numbered = pd.to_numeric(frame["File #"], errors="coerce")
        keyed = frame[numbered.notna()].set_index(numbered[numbered.notna()])
        keyed = keyed[~keyed.index.duplicated(keep="first")]
        values = pd.to_numeric(keyed[element].reindex(order), errors="coerce").to_numpy()
        factor = _DECLARED_UNIT_TO_PPM.get(unit)
        tidy.append(
            pd.DataFrame(
                {
                    "reading_key": readings["reading_key"].to_numpy(),
                    "element": canonical_element(element),
                    "concentration_ppm": values * factor if factor else np.nan,
                    "error_1s_ppm": np.nan,
                    "detection_limit_ppm": np.nan,
                    "censored": False,
                    "missing": np.isnan(values) if factor else True,
                    "reported_value": values,
                    "reported_below_detection": False,
                    "reported_unit": unit if factor else f"undeclared scale ({unit})",
                }
            )
        )
    return VantaExport(source=path, readings=readings, results=pd.concat(tidy, ignore_index=True))


def read_native_element_table(
    path: str | Path,
    *,
    projected_epsg: int | None = None,
    native_unit: str | None = None,
    sheet_name: str | None = None,
    metadata_columns: dict[str, str] | None = None,
) -> VantaExport:
    """Retain an element table whose workbook does not document its concentration scale.

    Without ``native_unit`` the values are kept as reported and ``concentration_ppm`` stays
    empty: nothing in the file says what a 0.0014 in the copper column is. A caller that has
    established the scale elsewhere - by reconciling the table against a register that states
    its units, say - declares it here, and the declaration travels with every result as
    ``reported_unit`` so the conversion is never anonymous. Only element symbols are read;
    oxide columns are compounds and stay out whatever the unit.
    """

    import numpy as np
    import pandas as pd

    path = Path(path)
    factor = None
    if native_unit is not None:
        factor = _DECLARED_UNIT_TO_PPM.get(native_unit.strip().casefold())
        if factor is None:
            raise PXRFError(f"unsupported pXRF unit {native_unit!r} declared for {path.name}")
    try:
        workbook = pd.ExcelFile(path)
    except Exception as exc:  # noqa: BLE001
        raise PXRFError(f"cannot inspect pXRF workbook {path.name}: {exc}") from exc
    frame = None
    element_columns: list[str] = []
    for sheet in [sheet_name] if sheet_name is not None else workbook.sheet_names:
        preview = pd.read_excel(workbook, sheet_name=sheet, header=None, nrows=12)
        for header, row in enumerate(preview.itertuples(index=False, name=None)):
            labels = {str(value).strip() for value in row if pd.notna(value)}
            if "File #" not in labels:
                continue
            candidate = pd.read_excel(workbook, sheet_name=sheet, header=header)
            elements = [
                str(column)
                for column in candidate.columns
                if re.fullmatch(r"[A-Z][a-z]?", str(column))
            ]
            if len(elements) >= (1 if sheet_name is not None else 5):
                frame, element_columns = candidate, elements
                break
        if frame is not None:
            break
    if frame is None:
        raise PXRFError(f"pXRF workbook {path.name} carries no supported element table")

    frame = frame[pd.to_numeric(frame["File #"], errors="coerce").notna()].reset_index(drop=True)
    readings = _base_readings(
        frame, path, {**_RAW_META, "File #": "reading_number", **(metadata_columns or {})}
    )
    if sheet_name is not None:
        readings["reading_key"] = readings["reading_key"] + ":sheet:" + sheet_name
    readings["control_kind"] = [
        classify_reading(qa, sample, info).value
        for qa, sample, info in zip(
            readings["qa_type"], readings["sample_code"], readings["info"], strict=True
        )
    ]
    readings = _coordinates(readings, projected_epsg)
    tidy = []
    for element in element_columns:
        raw = frame[element]
        reported = pd.to_numeric(raw, errors="coerce")
        below = raw.astype(str).str.strip().str.match(r"^<")
        if factor is None:
            concentration, censored, missing = np.nan, False, True
            unit = "unverified native scale"
        else:
            missing = reported.isna() & ~below
            censored = below | (~missing & (reported <= 0.0))
            concentration = (reported * factor).where(~censored & ~missing)
            unit = native_unit
        tidy.append(
            pd.DataFrame(
                {
                    "reading_key": readings["reading_key"].to_numpy(),
                    "element": element,
                    "concentration_ppm": concentration,
                    "error_1s_ppm": np.nan,
                    "detection_limit_ppm": np.nan,
                    "censored": censored,
                    "missing": missing,
                    "reported_value": reported,
                    "reported_below_detection": below,
                    "reported_unit": unit,
                }
            )
        )
    return VantaExport(source=path, readings=readings, results=pd.concat(tidy, ignore_index=True))


def read_instrument_backup_csv(
    path: str | Path, *, projected_epsg: int | None = None
) -> VantaExport:
    """Read the instrument's own backup export: a header repeated before every reading.

    A Bruker handheld backed up from the instrument writes one CSV per session in which each
    reading is preceded by its own header row, and the width varies between readings because
    the element set does - 104, 108 and 110 fields in the same file. Every table reader in
    this module assumes one header and a rectangle, so this export has been unreadable, and
    Kheseg Uul's whole soil screening - 573 readings over 165 samples plus CRMs - sat inside
    three zipped backups that no phase could see.

    The scale is undocumented, as in :func:`read_native_element_table`: the app reports a mix
    of oxides and elements with no unit row, so the values are retained as reported and
    converted by nobody.
    """

    import csv as _csv
    import io

    import numpy as np
    import pandas as pd

    path = Path(path)
    try:
        text = path.read_bytes().decode("utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise PXRFError(f"cannot read pXRF backup {path.name}: {exc}") from exc

    header: list[str] | None = None
    records: list[dict[str, str]] = []
    for row in _csv.reader(io.StringIO(text)):
        if not row:
            continue
        first = row[0].strip()
        if first == "File #":
            header = [str(name).strip() for name in row]
            continue
        if header is None or not first.isdigit():
            continue
        # Ragged by design: zip to the shorter of the two rather than padding, so a reading
        # never acquires a column its own header did not carry.
        records.append(dict(zip(header, row, strict=False)))
    if not records:
        raise PXRFError(f"pXRF backup {path.name} carries no reading under a 'File #' header")

    frame = pd.DataFrame(records)
    element_columns = [
        str(column)
        for column in frame.columns
        if str(column) not in _BACKUP_META
        and not str(column).endswith(" Err")
        and re.fullmatch(r"(?:[A-Z][a-z]?\d?)+", str(column))
    ]
    if len(element_columns) < 5:
        raise PXRFError(f"pXRF backup {path.name} carries no supported element table")

    readings = _base_readings(frame, path, {**_RAW_META, **_BACKUP_META})
    readings["control_kind"] = ControlKind.UNKNOWN.value
    readings = _coordinates(readings, projected_epsg)
    tidy = []
    for element in element_columns:
        raw = frame[element]
        reported = pd.to_numeric(raw, errors="coerce")
        below = raw.astype(str).str.strip().str.match(r"^<")
        error = (
            pd.to_numeric(frame[f"{element} Err"], errors="coerce")
            if f"{element} Err" in frame.columns
            else pd.Series(np.nan, index=frame.index)
        )
        tidy.append(
            pd.DataFrame(
                {
                    "reading_key": readings["reading_key"].to_numpy(),
                    "element": element,
                    "concentration_ppm": np.nan,
                    "error_1s_ppm": np.nan,
                    "detection_limit_ppm": np.nan,
                    "censored": False,
                    "missing": True,
                    "reported_value": reported,
                    "reported_error": error,
                    "reported_below_detection": below,
                    "reported_unit": "unverified native scale",
                }
            )
        )
    return VantaExport(source=path, readings=readings, results=pd.concat(tidy, ignore_index=True))


def read_pxrf(
    path: str | Path, *, projected_epsg: int | None = None, native_unit: str | None = None
) -> VantaExport:
    """Read either dialect, whichever the workbook turns out to be.

    ``native_unit`` reaches only the undocumented-scale fallback; a workbook that states its
    own units is taken at its word regardless.
    """

    if Path(path).suffix.lower() == ".csv":
        try:
            return read_vanta_export(path, projected_epsg=projected_epsg)
        except PXRFError:
            return read_instrument_backup_csv(path, projected_epsg=projected_epsg)
    try:
        return read_vanta_export(path, projected_epsg=projected_epsg)
    except PXRFError:
        try:
            return read_screening_workbook(path, projected_epsg=projected_epsg)
        except PXRFError:
            try:
                # Before falling back to an undocumented scale, take the workbook at its
                # word where it states the unit of every element it reports.
                return read_declared_unit_workbook(path, projected_epsg=projected_epsg)
            except PXRFError:
                return read_native_element_table(
                    path, projected_epsg=projected_epsg, native_unit=native_unit
                )


def background_fence(values, *, ceiling_ppm: float = PHYSICAL_CEILING_PPM):
    """``(fence, reason)`` - delegated to :func:`mining_pipeline.core.geochem.background_fence`.

    The fence was worked out here first, against this instrument's data; it moved to ``geochem``
    when the lab-assay phases needed the same statistics, and this name stays so pXRF callers and
    their tests keep one import.
    """

    from mining_pipeline.core.geochem import background_fence as _fence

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
    from mining_pipeline.core.geochem import element_thresholds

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
