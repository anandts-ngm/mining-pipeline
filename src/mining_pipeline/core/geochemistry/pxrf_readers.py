"""Raw acquisition parsing, independent of normalized storage and processing."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from hashlib import file_digest
from pathlib import Path
from typing import TYPE_CHECKING, Any

from mining_pipeline.core.geochemistry.units import PPM_PER_UNIT, ppm_per_unit

if TYPE_CHECKING:  # pragma: no cover - import cost only matters at runtime
    from collections.abc import Collection, Mapping

    import pandas as pd

#: A source column's field, or several fields that each receive it.
MetadataFields = str | tuple[str, ...]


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


CONTROL_KINDS: frozenset[ControlKind] = frozenset(
    {ControlKind.CALIBRATION, ControlKind.CRM, ControlKind.BLANK, ControlKind.FIELD_DUPLICATE}
)

CRM_ROLE_LABELS = frozenset({"certified reference material", "crm", "standard", "standart"})


DETECTION_LIMIT_SIGMA: float = 3.0


_ELEMENT_FIELD = re.compile(r"^(?P<element>[A-Z][a-z]?|LE) (?P<field>Concentration|Error1s)$")


_ELEMENT_PPM = re.compile(r"^(?:pXRF[ _])?(?P<element>[A-Z][a-z]?|LE)[ _]ppm$", re.IGNORECASE)

_SOURCE_ROW = "__geochemistry_source_row"
_SOURCE_SHEET = "__geochemistry_source_sheet"


def _source_frame(frame, sheet: str | int, header: int = 0, *, records=None):
    import pandas as pd

    if {_SOURCE_ROW, _SOURCE_SHEET}.intersection(frame.columns):
        raise PXRFError("source contains reserved geochemistry locator columns")
    original_records = pd.Series(records, index=frame.index) if records is not None else None
    blank = frame.isna() | frame.apply(
        lambda column: column.astype("string").str.strip().eq("").fillna(False)
    )
    frame = frame.loc[~blank.all(axis=1)].copy()
    frame[_SOURCE_ROW] = (
        original_records.loc[frame.index]
        if original_records is not None
        else frame.index + header + 2
    )
    frame[_SOURCE_SHEET] = str(sheet)
    return frame


def _cell_origin(frame, column: str):
    return {
        "source_record": frame[_SOURCE_ROW].to_numpy(),
        "source_sheet": frame[_SOURCE_SHEET].to_numpy(),
        "source_column": column,
    }


def csv_source_records(
    path: Path,
    row_count: int,
    *,
    separator: str = ",",
    skiprows: int = 0,
    content: bytes | None = None,
    header: bool = True,
) -> list[int | None]:
    """Match pandas' retained rows to logical CSV records, including skipped blank records.

    ``content`` is the byte snapshot pandas parsed, when the caller read the file once; the
    records are then located in those bytes rather than in whatever the path holds now.
    ``header`` is whether the first record names the columns rather than holding a row.
    """
    import csv
    from io import BytesIO, TextIOWrapper

    records: list[int | None] = []
    header_seen = not header
    opened = (
        TextIOWrapper(BytesIO(content), encoding="utf-8-sig", newline="")
        if content is not None
        else path.open(encoding="utf-8-sig", newline="")
    )
    with opened as source:
        for number, row in enumerate(csv.reader(source, delimiter=separator), start=1):
            if number <= skiprows or not row or (len(row) == 1 and not row[0].strip()):
                continue
            if not header_seen:
                header_seen = True
            else:
                records.append(number)
    return records if len(records) == row_count else [None] * row_count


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
    "Эх файл": "export_file",
    "Sampling QA/QC": "qa_type",
    "RL_elevation": "elevation",
    "Real Time 1": "real_time_1",
    "Real Time 2": "real_time_2",
    "Real Time 3": "real_time_3",
}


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
        if text in CRM_ROLE_LABELS:
            return ControlKind.CRM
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


def _reported_concentrations(values):
    import pandas as pd

    text = values.astype("string").str.strip()
    below_detection = text.str.startswith("<", na=False).astype(bool)
    numeric = pd.to_numeric(text.str.removeprefix("<").str.strip(), errors="coerce").astype(float)
    missing = numeric.isna() & ~below_detection
    censored = below_detection | (~missing & (numeric <= 0.0))
    return numeric, numeric.where(below_detection), censored, missing


def _tidy_from_pairs(frame, reading_keys, measured: dict[str, dict[str, str]], units):
    """Raw dialect: a concentration column and a counting-error column per element."""

    import pandas as pd

    declared = units.astype("string").str.strip().str.casefold().replace("", "ppm").fillna("ppm")
    factors = declared.map(PPM_PER_UNIT)
    if factors.isna().any():
        unsupported = sorted(declared[factors.isna()].unique())
        raise PXRFError(f"unsupported pXRF concentration unit(s): {', '.join(unsupported)}")
    tidy = []
    for element, columns in sorted(measured.items()):
        value, declared_limit, censored, missing = _reported_concentrations(
            frame[columns["Concentration"]]
        )
        reported = value.copy()
        value = value * factors
        reported_error = pd.to_numeric(frame[columns["Error1s"]], errors="coerce")
        error = reported_error * factors
        limit = (declared_limit * factors).fillna(error * DETECTION_LIMIT_SIGMA)
        tidy.append(
            pd.DataFrame(
                {
                    "reading_key": reading_keys,
                    "element": element,
                    "concentration_ppm": value.where(~censored & ~missing),
                    "raw_value": frame[columns["Concentration"]].map(
                        lambda v: str(v) if pd.notna(v) else None
                    ),
                    "error_1s_ppm": error,
                    "reported_error": reported_error,
                    "reported_value": reported,
                    "reported_unit": units.map(lambda v: str(v) if pd.notna(v) else None),
                    "unit_to_ppm_scale": factors,
                    "unit_basis": units.map(
                        lambda v: (
                            "source_unit_field"
                            if pd.notna(v) and str(v).strip()
                            else "legacy_dialect_default_ppm"
                        )
                    ),
                    "detection_limit_ppm": limit,
                    "detection_limit_basis": declared_limit.map(
                        lambda v: "literal_left_censor_bound" if pd.notna(v) else None
                    ).fillna(
                        limit.map(lambda v: "3*reported_Error1s" if pd.notna(v) else "unrecorded")
                    ),
                    "censored": censored,
                    "missing": missing,
                    **_cell_origin(frame, columns["Concentration"]),
                }
            )
        )
    return pd.concat(tidy, ignore_index=True)


def _tidy_from_ppm(frame, reading_keys, columns: dict[str, str]):
    """Processed dialect: one ppm column per element, with no counting error to build a limit."""

    import pandas as pd

    tidy = []
    for element, column in sorted(columns.items()):
        value, declared_limit, censored, missing = _reported_concentrations(frame[column])
        tidy.append(
            pd.DataFrame(
                {
                    "reading_key": reading_keys,
                    "element": element,
                    "concentration_ppm": value.where(~censored & ~missing),
                    "raw_value": frame[column].map(lambda v: str(v) if pd.notna(v) else None),
                    # A literal limit survives even when counting errors were not exported.
                    "error_1s_ppm": float("nan"),
                    "reported_value": value,
                    "reported_unit": "ppm",
                    "unit_to_ppm_scale": 1.0,
                    "unit_basis": "source_column_ppm_suffix",
                    "detection_limit_ppm": declared_limit,
                    "detection_limit_basis": declared_limit.map(
                        lambda v: "literal_left_censor_bound" if pd.notna(v) else "unrecorded"
                    ),
                    "censored": censored,
                    "missing": missing,
                    **_cell_origin(frame, column),
                }
            )
        )
    return pd.concat(tidy, ignore_index=True)


def without_repeated_headers(frame):
    """Drop rows that restate the column names, left where exports were pasted end to end.

    A merged workbook built by stacking several instrument exports carries each export's
    header row again in the data. Such a row is recognised when most of its labelled cells
    equal their own column names; it is not a reading and must not reach the unit checks.
    """

    named = [column for column in frame.columns if not str(column).startswith("__")]
    if not named or frame.empty:
        return frame
    import numpy as np

    matches = np.zeros(len(frame), dtype=int)
    for column in named:
        label = str(column).strip().casefold()
        cells = frame[column].astype("string").str.strip().str.casefold()
        matches += cells.eq(label).fillna(False).to_numpy(dtype=bool)
    repeated = matches >= max(3, len(named) // 2)
    return frame.loc[~repeated]


def csv_dialect(path: Path) -> tuple[str, int]:
    """The separator a CSV export's records use, and how many lines precede the first record.

    A spreadsheet's export may name its separator on a line of its own (``sep=;``), which is
    skipped. Otherwise the separator is a tab where it splits the first line into more fields
    than a comma does: the Vanta app can write its export tab-separated under a ``.csv`` name,
    which read with commas is a single column.
    """

    import csv

    with path.open(encoding="utf-8-sig", newline="") as source:
        first = source.readline().rstrip("\r\n")
    if first.strip().casefold().startswith("sep="):
        return first.strip()[4:], 1

    def width(separator: str) -> int:
        return len(next(csv.reader([first], delimiter=separator), []))

    return ("\t", 0) if width("\t") > width(",") else (",", 0)


class VantaLayoutError(PXRFError):
    """A Vanta export written without its header row whose rows no single known layout holds."""


#: The fields every Vanta export writes before its elements, the fields it writes for each
#: element, and those after its elements, before one ``Real Time`` per beam of its method.
_VANTA_LEADING = (
    "Instrument Serial Num",
    "Reading #",
    "Date",
    "Time",
    "Method Name",
    "User Factor Name",
    "Test Label",
    "Collimation Status",
    "Latitude",
    "Longitude",
    " Units",
)
_VANTA_ELEMENT_FIELDS = (
    "Compound",
    "Compound Level",
    "Compound Error",
    "Concentration",
    "Error1s",
    "User Factor Slope",
    "User Factor Offset",
)
_VANTA_TRAILING = ("Sample ID", "Project No.", "Sample Type", "Operator", "Notes")
_NUMBER = re.compile(r"^-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?$")


@dataclass(frozen=True)
class VantaLayout:
    """The columns a Vanta export writes under one method: the method's ``elements``, separated
    by spaces, in the order it reports them, and one beam time for each of its ``beams``.

    An export saved without its header row is read only where its rows fit exactly one known
    layout (:data:`VANTA_LAYOUTS`): the width, the method each row names, and a number or a
    ``<LOD`` in every concentration, error and beam-time field. Nothing in such a row names its
    elements, so a layout is known only from the header the instrument wrote under that method.
    """

    method: str
    elements: str
    beams: int
    basis: str

    @property
    def columns(self) -> list[str]:
        return [
            *_VANTA_LEADING,
            *(
                f"{element} {name}"
                for element in self.elements.split()
                for name in _VANTA_ELEMENT_FIELDS
            ),
            *_VANTA_TRAILING,
            *(f"Real Time {beam}" for beam in range(1, self.beams + 1)),
        ]

    def holds(self, rows: list[list[str]]) -> bool:
        """Whether every row is a reading written in this layout (a blank last field, which
        a trailing separator leaves, aside)."""

        columns = self.columns
        width = len(columns)
        numeric = [
            index
            for index, name in enumerate(columns)
            if name.endswith((" Concentration", " Error1s")) or name.startswith("Real Time")
        ]
        for row in rows:
            cells = [cell.strip() for cell in row]
            if len(cells) == width + 1 and not cells[-1]:
                cells = cells[:-1]
            if len(cells) != width or cells[4] != self.method:
                return False
            if not (cells[0].isdigit() and cells[1].isdigit() and ppm_per_unit(cells[10])):
                return False
            for index in numeric:
                cell = cells[index]
                if cell and not (_NUMBER.match(cell) or cell.startswith("<")):
                    return False
        return True


#: The Vanta export layouts known from the headers the instruments wrote: the GeoChem
#: three-beam method of Vanta 801119 and the two-beam method of Vanta 804716.
VANTA_LAYOUTS: tuple[VantaLayout, ...] = (
    VantaLayout(
        "GeoChem(3)",
        "Mg Al Si P S K Ca Sc Ti V Cr Mn Fe Co Ni Cu Zn As Se Rb Sr "
        "Y Zr Nb Mo Pd Ag Cd Sn Sb Ba La Ce Pr Nd W Au Hg Pb Bi Th U LE",
        3,
        "the header of Vanta 801119's GeoChem(3) exports",
    ),
    VantaLayout(
        "GeoChem(2) - Full (Au)",
        "Mg Al Si P S K Ca Ti V Cr Mn Fe Co Ni Cu Zn As Se Rb Sr Y "
        "Zr Nb Mo Pd Ag Cd Sn Sb Ba La Ce Pr Nd Ta W Au Hg Pb Bi Th U LE",
        2,
        "the header of Vanta 804716's GeoChem(2) - Full (Au) exports",
    ),
)

_DATE = re.compile(r"^\d{1,4}[/.-]\d{1,2}[/.-]\d{1,4}$")
_TIME = re.compile(r"^\d{1,2}:\d{2}(?::\d{2})?$")


def headerless_vanta_layout(rows: list[list[str]], name: str) -> VantaLayout | None:
    """The known layout of a Vanta export written without its header row.

    ``None`` where the first row is not a Vanta reading (serial and reading numbers, a date and
    a time), so the file is no such export. Otherwise exactly one known layout must hold every
    row, and the export is refused, with the reason, where none does or several do.
    """

    first = [cell.strip() for cell in rows[0]] if rows else []
    if not (
        len(first) > len(_VANTA_LEADING)
        and first[0].isdigit()
        and first[1].isdigit()
        and _DATE.match(first[2])
        and _TIME.match(first[3])
    ):
        return None
    holding = [layout for layout in VANTA_LAYOUTS if layout.holds(rows)]
    if len(holding) == 1:
        return holding[0]
    widths = sorted({len(row) for row in rows})
    methods = sorted({row[4].strip() for row in rows if len(row) > 4})
    known = "; ".join(f"{layout.method}, {len(layout.columns)} fields" for layout in VANTA_LAYOUTS)
    if holding:
        raise VantaLayoutError(
            f"{name} has no header row, and its rows fit {len(holding)} known Vanta layouts "
            f"({', '.join(layout.basis for layout in holding)}), whose elements stand in "
            "different orders, so which column holds which element cannot be told"
        )
    raise VantaLayoutError(
        f"{name} has no header row, and its rows ({'/'.join(map(str, widths))} fields, method "
        f"{', '.join(methods)}) fit no known Vanta export layout ({known}), so which column "
        "holds which element cannot be told"
    )


def _read_csv_frame(path: Path):
    """A CSV export's table: under its header row, or, for a Vanta export written without
    one, under its known layout's columns (:func:`headerless_vanta_layout`)."""

    import csv

    import pandas as pd

    separator, preamble = csv_dialect(path)
    with path.open(encoding="utf-8-sig", newline="") as source:
        rows = [
            row
            for row in list(csv.reader(source, delimiter=separator))[preamble:]
            if any(cell.strip() for cell in row)
        ]
    layout = headerless_vanta_layout(rows, path.name)
    names = None
    if layout is not None:
        names = layout.columns
        # A trailing separator leaves one more, blank, field on a row.
        widest = max(len(row) for row in rows)
        names += [f"__blank_{index}" for index in range(widest - len(names))]
    frame = pd.read_csv(
        path,
        encoding="utf-8-sig",
        sep=separator,
        skiprows=preamble,
        header=None if names else "infer",
        names=names,
        index_col=False if names else None,
    )
    if names:
        frame = frame.drop(columns=[column for column in names if column.startswith("__blank_")])
    return without_repeated_headers(
        _source_frame(
            frame,
            "csv",
            records=csv_source_records(
                path,
                len(frame),
                separator=separator,
                skiprows=preamble,
                header=names is None,
            ),
        )
    )


def _read_frame(path: Path, sheet: str | None = None):
    """The readings table of a CSV export or of a workbook's first (or named) sheet."""

    import pandas as pd

    from mining_pipeline.core.datasets.spreadsheets import open_workbook

    try:
        if path.suffix.casefold() == ".csv":
            if sheet is not None:
                raise PXRFError(f"{path.name} is a CSV export and has no sheet {sheet!r}")
            return _read_csv_frame(path)
        with open_workbook(path) as workbook:
            names = [str(name) for name in workbook.sheet_names]
            if sheet is not None and sheet not in names:
                raise PXRFError(f"pXRF workbook {path.name} has no sheet {sheet!r}; it has {names}")
            chosen = names[0] if sheet is None else sheet
            return without_repeated_headers(
                _source_frame(pd.read_excel(workbook, sheet_name=chosen), chosen)
            )
    except PXRFError:
        raise
    except Exception as exc:  # noqa: BLE001 - surfaced as a phase-level data error
        raise PXRFError(f"cannot read pXRF workbook {path.name}: {exc}") from exc


def _base_readings(frame, path: Path, meta: Mapping[str, MetadataFields]):
    """The readings' metadata: each source column under the field (or fields) ``meta`` names.

    Where several columns feed one field, the first listed wins and later ones fill its blanks.
    """

    import numpy as np
    import pandas as pd

    readings = pd.DataFrame(index=frame.index)
    for source, targets in meta.items():
        for target in (targets,) if isinstance(targets, str) else targets:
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
    readings["source_record"] = frame.get(_SOURCE_ROW, None)
    readings["source_sheet"] = frame.get(_SOURCE_SHEET, None)
    for column in ("latitude", "longitude", "easting", "northing", "elevation"):
        if column in readings.columns:
            readings[column] = pd.to_numeric(readings[column], errors="coerce")
    return readings


def read_vanta_export(
    path: str | Path, *, projected_epsg: int | None = None, sheet: str | None = None
) -> VantaExport:
    """Parse a raw Vanta workbook - the ``<El> Concentration`` / ``<El> Error1s`` dialect.

    The readings are on the first sheet unless ``sheet`` names another, as in a consolidated
    workbook that opens on a summary.
    """

    import pandas as pd

    path = Path(path)
    frame = _read_frame(path, sheet)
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
        # A sheet compiled from several exports writes its dates in more than one form
        # ("10/5/2026" beside "2026-10-13"); each date is parsed on its own, because a format
        # inferred from the first would leave every date of the other form empty.
        dates = pd.to_datetime(
            frame["Date"].astype("string"), errors="coerce", format="mixed"
        ).dt.strftime("%Y-%m-%d")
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
    results = _tidy_from_pairs(
        frame, readings["reading_key"].to_numpy(), measured, readings["units"]
    )
    return VantaExport(source=path, readings=readings, results=results)


def read_screening_workbook(path: str | Path, *, projected_epsg: int | None = None) -> VantaExport:
    """Parse a processed pXRF workbook - the ``<El>_ppm`` / ``QA_Type`` dialect.

    This is the shape that carries the QA/QC classification. Without it the methodology's CRM,
    blank and duplicate checks have nothing to identify a control reading by.
    """

    path = Path(path)
    frame = _read_frame(path)
    columns = _ppm_columns(frame)
    # Campaign QA/QC workbooks commonly open on a narrative ``Summary`` sheet and carry the
    # actual classified readings on ``All_classified``. Find the data sheet by schema rather than
    # assuming the first visible tab is the dataset.
    if path.suffix.casefold() != ".csv" and (not columns or frame.empty):
        import pandas as pd

        from mining_pipeline.core.datasets.spreadsheets import open_workbook

        try:
            workbook = open_workbook(path)
        except Exception as exc:  # noqa: BLE001 - converted to the reader's domain error below
            raise PXRFError(f"cannot inspect pXRF workbook {path.name}: {exc}") from exc
        try:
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
                    candidate = _source_frame(
                        pd.read_excel(workbook, sheet_name=sheet, header=header), sheet, header
                    )
                    candidate_columns = _ppm_columns(candidate)
                    if not candidate_columns:
                        continue
                    rank = (len(candidate), len(candidate_columns))
                    if rank > best:
                        best, frame, columns = rank, candidate, candidate_columns
                    break
        finally:
            workbook.close()
    if frame.empty:
        raise PXRFError(f"pXRF workbook {path.name} holds no readings")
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


_UNIT_TABLE_ELEMENT = {"элемент", "element"}


_UNIT_TABLE_UNIT = {"нэгж", "unit", "units"}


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
        frame = _source_frame(pd.read_excel(workbook, sheet_name=sheet), sheet)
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

    from mining_pipeline.core.datasets.spreadsheets import open_workbook

    path = Path(path)
    try:
        workbook = open_workbook(path)
    except Exception as exc:  # noqa: BLE001
        raise PXRFError(f"cannot inspect pXRF workbook {path.name}: {exc}") from exc
    try:
        declared = _declared_units(workbook)
        if not declared:
            raise PXRFError(f"pXRF workbook {path.name} declares no element units")
        chosen = _element_sheets(workbook, declared)
        if not chosen:
            raise PXRFError(f"pXRF workbook {path.name} declares units for no readable sheet")

        position = None
        for sheet in workbook.sheet_names:
            frame = _source_frame(pd.read_excel(workbook, sheet_name=sheet), sheet)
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
            factor = ppm_per_unit(unit)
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
                        "raw_value": keyed[element]
                        .reindex(order)
                        .map(lambda v: str(v) if pd.notna(v) else None)
                        .to_numpy(),
                        "reported_below_detection": False,
                        "reported_unit": unit if factor else f"undeclared scale ({unit})",
                        "unit_to_ppm_scale": factor,
                        "unit_basis": "source_element_unit_table" if factor else "unrecorded",
                        "detection_limit_basis": "unrecorded",
                        "source_record": keyed[_SOURCE_ROW].reindex(order).to_numpy(),
                        "source_sheet": keyed[_SOURCE_SHEET].reindex(order).to_numpy(),
                        "source_column": element,
                    }
                )
            )
        return VantaExport(
            source=path, readings=readings, results=pd.concat(tidy, ignore_index=True)
        )
    finally:
        workbook.close()


def _read_native_element_table(
    path: str | Path,
    *,
    projected_epsg: int | None = None,
    native_unit: str | None = None,
    sheet_name: str | None = None,
    metadata_columns: Mapping[str, MetadataFields] | None = None,
    combined_rows: bool = False,
    blank_below_detection: Collection[str] = (),
) -> VantaExport:
    """Retain an element table whose workbook does not document its concentration scale.

    Without ``native_unit`` the values are kept as reported and ``concentration_ppm`` stays
    empty: nothing in the file says what a 0.0014 in the copper column is. A caller that has
    established the scale elsewhere - by reconciling the table against a register that states
    its units, say - declares it here, and the declaration travels with every result as
    ``reported_unit`` so the conversion is never anonymous. Only element symbols are read;
    oxide columns are compounds and stay out whatever the unit.

    A row is a reading when its ``File #`` is a number. With ``combined_rows`` a row is kept
    too when its ``File #`` is text naming reading numbers, it names a sample and it carries an
    element value: a team's corrected result can stand for several readings ("302-303 mean").

    A blank cell is an unreported element unless its element is in ``blank_below_detection``,
    a caller's declaration that this table writes its non-detects as blanks. Such a cell is
    then below detection with no recorded limit, and ``censoring_basis`` says it was declared.
    The declaration needs ``native_unit``, as every other value of the table does.
    """

    import numpy as np
    import pandas as pd

    from mining_pipeline.core.datasets.spreadsheets import open_workbook

    path = Path(path)
    factor = None
    if native_unit is not None:
        factor = ppm_per_unit(native_unit.strip())
        if factor is None:
            raise PXRFError(f"unsupported pXRF unit {native_unit!r} declared for {path.name}")
    if blank_below_detection and factor is None:
        raise PXRFError(
            f"{path.name}: blanks are declared below detection in a table that declares no unit, "
            "and no value of such a table is read"
        )
    try:
        workbook = open_workbook(path)
    except Exception as exc:  # noqa: BLE001
        raise PXRFError(f"cannot inspect pXRF workbook {path.name}: {exc}") from exc
    try:
        frame = None
        element_columns: list[str] = []
        for sheet in [sheet_name] if sheet_name is not None else workbook.sheet_names:
            # A declared sheet is searched to its end for its header, since a team's review
            # sheet can open on a block of notes; an undeclared one only near its top.
            preview = pd.read_excel(
                workbook, sheet_name=sheet, header=None, nrows=None if sheet_name else 12
            )
            for header, row in enumerate(preview.itertuples(index=False, name=None)):
                labels = {str(value).strip() for value in row if pd.notna(value)}
                if "File #" not in labels:
                    continue
                candidate = _source_frame(
                    pd.read_excel(workbook, sheet_name=sheet, header=header), sheet, header
                )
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

        absent = sorted(set(blank_below_detection) - set(element_columns))
        if absent:
            raise PXRFError(f"{path.name}: blanks are declared below detection for absent {absent}")
        meta: dict[str, MetadataFields] = {
            **_RAW_META,
            "File #": "reading_number",
            **(metadata_columns or {}),
        }
        reading = pd.to_numeric(frame["File #"], errors="coerce").notna()
        if combined_rows:
            samples = [
                name
                for name, fields in meta.items()
                if "sample_code" in ((fields,) if isinstance(fields, str) else fields)
            ]
            named = frame.reindex(columns=samples).notna().any(axis=1)
            numbers = frame["File #"].astype("string").str.contains(r"\d", regex=True)
            valued = frame[element_columns].notna().any(axis=1)
            reading |= numbers.fillna(False).astype(bool) & named & valued
        frame = frame[reading].reset_index(drop=True)
        readings = _base_readings(frame, path, meta)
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
            basis = pd.Series(None, index=raw.index, dtype="object")
            if factor is None:
                concentration, censored, missing = np.nan, False, True
                unit = "unverified native scale"
            else:
                missing = reported.isna() & ~below
                non_positive = ~missing & (reported <= 0.0)
                censored = below | non_positive
                basis[non_positive] = "reported_non_positive"
                basis[below] = "reported_below_detection"
                if element in blank_below_detection:
                    blank = raw.astype("string").str.strip().fillna("").eq("")
                    censored, missing = censored | blank, missing & ~blank
                    basis[blank] = "declared_blank"
                concentration = (reported * factor).where(~censored & ~missing)
                unit = native_unit
            # A Bruker export writes each element's error beside it as '<El> Err', in the
            # element's unit and at a confidence level the export does not state, so it is kept
            # as reported rather than taken for a one-sigma error.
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
                        "concentration_ppm": concentration,
                        "error_1s_ppm": np.nan,
                        "reported_error": error,
                        "detection_limit_ppm": np.nan,
                        "censored": censored,
                        "missing": missing,
                        "reported_value": reported,
                        "raw_value": raw.map(lambda v: str(v) if pd.notna(v) else None),
                        "reported_below_detection": below,
                        "reported_unit": unit,
                        "unit_to_ppm_scale": factor,
                        "unit_basis": "caller_native_unit_declaration"
                        if factor is not None
                        else "unrecorded",
                        "detection_limit_basis": "unrecorded",
                        "censoring_basis": basis,
                        **_cell_origin(frame, element),
                    }
                )
            )
        return VantaExport(
            source=path, readings=readings, results=pd.concat(tidy, ignore_index=True)
        )
    finally:
        workbook.close()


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
    records: list[dict[str, object]] = []
    for source_record, row in enumerate(_csv.reader(io.StringIO(text)), start=1):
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
        records.append(
            {
                **dict(zip(header, row, strict=False)),
                _SOURCE_ROW: source_record,
                _SOURCE_SHEET: "csv",
            }
        )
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
                    "raw_value": raw.map(lambda v: str(v) if pd.notna(v) else None),
                    "reported_below_detection": below,
                    "reported_unit": "unverified native scale",
                    "unit_to_ppm_scale": np.nan,
                    "unit_basis": "unrecorded",
                    "detection_limit_basis": "unrecorded",
                    **_cell_origin(frame, element),
                }
            )
        )
    return VantaExport(source=path, readings=readings, results=pd.concat(tidy, ignore_index=True))


def _read_pxrf(
    path: str | Path, *, projected_epsg: int | None = None, native_unit: str | None = None
) -> VantaExport:
    """Read either dialect, whichever the workbook turns out to be.

    ``native_unit`` reaches only the undocumented-scale fallback; a workbook that states its
    own units is taken at its word regardless.
    """

    if Path(path).suffix.lower() == ".csv":
        try:
            return read_vanta_export(path, projected_epsg=projected_epsg)
        except PXRFError as vanta:
            refusal = vanta
        try:
            return read_instrument_backup_csv(path, projected_epsg=projected_epsg)
        except PXRFError as backup:
            # A processed log exported from a spreadsheet as CSV keeps the screening dialect
            # (``<El>_ppm`` and ``QA_Type``). A CSV in none of the three dialects is refused
            # with the backup reader's message, which says what an instrument export lacks,
            # unless it is a Vanta export without a header, whose own reason is the one.
            try:
                return read_screening_workbook(path, projected_epsg=projected_epsg)
            except PXRFError:
                raise (refusal if isinstance(refusal, VantaLayoutError) else backup) from None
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
                return _read_native_element_table(
                    path, projected_epsg=projected_epsg, native_unit=native_unit
                )
