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
from pathlib import Path
from typing import TYPE_CHECKING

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
    "read_pxrf",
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
_ELEMENT_PPM = re.compile(r"^(?P<element>[A-Z][a-z]?|LE)_ppm$", re.IGNORECASE)

#: Raw-export reading columns. The units column really does carry a leading space.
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
    "info": "info",
    "info_bk26_sample": "sample_code",
    "easting": "easting",
    "northing": "northing",
    "Real Time 1": "real_time_1",
    "Real Time 2": "real_time_2",
    "Real Time 3": "real_time_3",
}

#: Processed-workbook reading columns.
_PROCESSED_META: dict[str, str] = {
    "Sample_ID": "sample_code",
    "Reading_No": "reading_number",
    "QA_Type": "qa_type",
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
    ("calibration", ControlKind.CALIBRATION),
    ("standard", ControlKind.CRM),
    ("crm", ControlKind.CRM),
    ("blank", ControlKind.BLANK),
    ("primary", ControlKind.FIELD),
)

#: Below this many detections a population cannot describe its own background.
_MIN_DETECTIONS_FOR_FENCE = 8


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

    for label in labels:
        if label is None:
            continue
        text = str(label).strip().casefold()
        if not text or text in {"nan", "none"}:
            continue
        for token, kind in _CONTROL_PATTERNS:
            if token in text:
                return kind
    return ControlKind.UNKNOWN


@dataclass(frozen=True)
class VantaExport:
    """One pXRF result set, reshaped.

    ``readings`` holds per-reading metadata, one row each, keyed by ``reading_key`` - the file
    stem and the row's position. The key is namespaced because every export numbers its own rows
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
        readings["latitude"].notna() & readings["longitude"].notna()
        if {"latitude", "longitude"} <= set(readings.columns)
        else None
    )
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
        missing = value.isna()
        censored = ~missing & (value <= 0.0)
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
        return pd.read_excel(path)
    except Exception as exc:  # noqa: BLE001 - surfaced as a phase-level data error
        raise PXRFError(f"cannot read pXRF workbook {path.name}: {exc}") from exc


def _base_readings(frame, path: Path, meta: dict[str, str]):
    import numpy as np
    import pandas as pd

    readings = pd.DataFrame(index=frame.index)
    for source, target in meta.items():
        readings[target] = frame[source] if source in frame.columns else pd.NA
    readings.insert(0, "reading_index", np.arange(1, len(frame) + 1))
    readings.insert(1, "source", path.name)
    # Namespaced so two exports can be concatenated without their row numbers colliding.
    readings.insert(2, "reading_key", [f"{path.stem}:{i}" for i in readings["reading_index"]])
    for column in ("latitude", "longitude", "easting", "northing"):
        if column in readings.columns:
            readings[column] = pd.to_numeric(readings[column], errors="coerce")
    return readings


def read_vanta_export(path: str | Path, *, projected_epsg: int | None = None) -> VantaExport:
    """Parse a raw Vanta workbook - the ``<El> Concentration`` / ``<El> Error1s`` dialect."""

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
    readings["control_kind"] = [
        classify_reading(info, label).value
        for info, label in zip(
            readings.get("info", [None] * len(readings)),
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

    columns = {}
    for column in frame.columns:
        matched = _ELEMENT_PPM.match(str(column))
        if matched:
            columns[canonical_element(matched["element"])] = str(column)
    if not columns:
        raise PXRFError(f"pXRF workbook {path.name} carries no '<element>_ppm' columns")

    readings = _base_readings(frame, path, _PROCESSED_META)
    readings["control_kind"] = [
        classify_reading(qa).value for qa in readings.get("qa_type", [None] * len(readings))
    ]
    readings = _coordinates(readings, projected_epsg)
    results = _tidy_from_ppm(frame, readings["reading_key"].to_numpy(), columns)
    return VantaExport(source=path, readings=readings, results=results)


def read_pxrf(path: str | Path, *, projected_epsg: int | None = None) -> VantaExport:
    """Read either dialect, whichever the workbook turns out to be."""

    try:
        return read_vanta_export(path, projected_epsg=projected_epsg)
    except PXRFError:
        return read_screening_workbook(path, projected_epsg=projected_epsg)


def background_fence(values, *, ceiling_ppm: float = PHYSICAL_CEILING_PPM):
    """``(fence, reason)`` - the Tukey upper fence, or ``None`` with why it could not be used.

    A percentile threshold promotes a fixed share of any population to "anomalous" - the 95th
    always finds 5%, whether or not the ground carries anything. Tukey's fence is a property of
    the spread instead. It is not a zero-false-positive rule: on a clean lognormal background it
    still keeps a few tenths of a percent. What it buys is proportionality - that fraction stays
    put as the background tightens, and rises to meet a genuine outlier population.

    Logs because geochemical populations are lognormal. The two rejections matter as much as the
    fence: one above a physical ceiling, and one above everything the population contains, are
    both thresholds nothing can cross, and publishing either as a background level invites the
    reader to conclude the ground is quiet when the test simply could not fire.
    """

    import numpy as np

    array = np.asarray(values, dtype="float64")
    finite = array[np.isfinite(array) & (array > 0)]
    if finite.size < _MIN_DETECTIONS_FOR_FENCE:
        return None, f"only {finite.size} detection(s); too few to describe a background"
    logged = np.log10(finite)
    q1, q3 = np.percentile(logged, [25, 75])
    spread = float(q3 - q1)
    if spread <= 0:
        return None, "every detection has the same value; no spread to fence"
    fence = float(10 ** (q3 + 1.5 * spread))
    observed_max = float(finite.max())
    if fence > ceiling_ppm:
        return None, f"fence {fence:,.0f} ppm exceeds {ceiling_ppm:,.0f} ppm (100 wt%)"
    if fence >= observed_max:
        return None, (
            f"fence {fence:,.0f} ppm is at or above the observed maximum {observed_max:,.0f} ppm; "
            "no reading could exceed it"
        )
    return fence, ""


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
    if exclude_controls:
        keys = set(export.screenable_readings["reading_key"])
        results = results[results["reading_key"].isin(keys)]

    rows = []
    for element in elements:
        subset = results[results["element"] == element]
        detected = subset[~subset["censored"] & ~subset["missing"]]
        if subset.empty:
            fence, reason = None, "element not measured by this method"
        else:
            fence, reason = background_fence(detected["concentration_ppm"])
        rows.append(
            {
                "element": element,
                "measured": bool(len(subset)),
                "screened_readings": int(len(subset)),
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
