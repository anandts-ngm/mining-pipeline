"""The orientation-geochemistry record: soil profiles, pans, and the pXRF-versus-lab question.

Phase 08 exists to answer method questions - which depth, which horizon, which mesh, whether a
handheld tracks the laboratory - and the honest answers live in what the campaign actually
varied. The soil journal registers 418 samples on 56 lines, one horizon throughout, no mesh
test, and no per-station depth profiles - depth varies row to row across the survey, which
confounds any depth comparison with location; the stream-sediment journal is an unfilled
template; the pan-concentrate journal holds six rows. This module reads those records as they are and computes the comparisons the data can
support, so the phase reports tested parameters with evidence and untested ones as decisions
still to be earned.

Identifiers, control classification and population statistics come from the shared engines -
``sample_ids``, the ``pxrf`` control patterns, ``geochem`` - so a soil CRM typed ``Oreos 502d``
means here exactly what it means in every other register.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from mining_pipeline.core.geochemistry import sample_ids
from mining_pipeline.core.geochemistry.pxrf import classify_reading

if TYPE_CHECKING:  # pragma: no cover - import cost only matters at runtime
    pass

__all__ = [
    "OrientationGeochemError",
    "depth_response",
    "line_spacing",
    "merge_stream_assays",
    "pxrf_lab_comparison",
    "read_heavy_mineral_journal",
    "read_soil_journal",
    "read_stream_assay_workbook",
    "read_stream_assay_csv",
    "read_stream_catalog",
    "read_stream_journal",
    "is_stream_support_workbook",
]


class OrientationGeochemError(Exception):
    """The workbook is not a readable orientation record."""


def merge_stream_assays(stream, lab_results=None, assay=None, *, method_by_element=None):
    """Join available laboratory or compiled analytical results to stream samples."""

    import pandas as pd

    from mining_pipeline.core.geochemistry import assay_lab, geochem

    merged = stream.copy()
    tidy = pd.DataFrame()
    if lab_results is not None:
        lab_tidy = assay_lab.assay_selection(lab_results, method_by_element=method_by_element)
        issues = lab_tidy[
            lab_tidy.selection_status.isin(
                ("ambiguous_method", "ambiguous_result", "requested_method_missing")
            )
        ].copy()
        issues["issue"] = issues.element + ":" + issues.selection_status
        by_sample = issues.groupby("sample_id").issue.agg(
            lambda values: "; ".join(sorted(set(values)))
        )
        merged["assay_selection_issues"] = merged.sample_id.map(by_sample).fillna("")
        primary = lab_tidy[lab_tidy.selection_status.eq("selected")].copy()
        primary["screening_value_ppm"] = primary["value_ppm"].where(
            ~primary["censored"] & ~primary["over_limit"]
        )
        analytical = (
            primary.pivot(
                index="sample_id",
                columns="element",
                values="screening_value_ppm",
            )
            .add_suffix("_ppm")
            .reset_index()
        )
        merged = merged.merge(analytical, on="sample_id", how="left")
        tidy = primary.loc[
            ~primary.over_limit, ["sample_id", "element", "value_ppm", "censored"]
        ].copy()
    elif assay is not None and len(assay):
        assay_columns = [column for column in assay.columns if str(column).endswith("_ppm")]
        merged = merged.merge(assay[["sample_id", *assay_columns]], on="sample_id", how="left")
        blocks = []
        for column in assay_columns:
            values = pd.to_numeric(assay[column], errors="coerce")
            blocks.append(
                pd.DataFrame(
                    {
                        "sample_id": assay["sample_id"],
                        "element": str(column).removesuffix("_ppm"),
                        "value_ppm": values.where(values > 0),
                        "censored": values.notna() & (values <= 0),
                    }
                )
            )
        if blocks:
            tidy = pd.concat(blocks, ignore_index=True)
    if tidy.empty:
        return merged, pd.DataFrame()
    routine_ids = set(stream.loc[stream["control_kind"].isin(("field", "unknown")), "sample_id"])
    thresholds = geochem.element_thresholds(tidy[tidy["sample_id"].isin(routine_ids)])
    merged = geochem.flag_anomalies(merged, thresholds)
    flags = [column for column in merged.columns if str(column).endswith("_anomalous")]
    if flags:
        merged["anomalous_elements"] = (
            merged[flags].astype("boolean").fillna(False).sum(axis=1).astype(int)
        )
    return merged, thresholds


#: Soil journal header -> tidy name. Source depth declarations are retained without
#: inferring a different physical unit from the magnitude of the recorded numbers.
_SOIL_COLUMNS: dict[str, str] = {
    "QA_QC": "qa_qc",
    "Master Sample ID": "sample_id_raw",
    "Date": "date",
    "Sampler": "sampler",
    "Easting": "easting",
    "Northing": "northing",
    "RL": "elevation",
    "Sample weight kg": "weight_kg",
    "Grid/Line": "line_id",
    "Station": "station",
    "Soil horizon": "horizon",
    "Depth from cm": "depth_from",
    "Depth to cm": "depth_to",
    "Sieve fraction": "material_note",
    "Regolith": "regolith",
    "Colour": "colour",
    "Moisture": "moisture",
    "Photo IDs": "photo_ids",
    "Checked by": "checked_by",
    "Remarks": "remarks",
}

_STREAM_COLUMNS: dict[str, str] = {
    "QA_QC": "qa_qc",
    "Master Sample ID": "sample_id_raw",
    "Date": "date",
    "Sampler": "sampler",
    "Easting": "easting",
    "Northing": "northing",
    "RL": "elevation",
    "Sample weight kg": "weight_kg",
    "Stream/Drainage ID": "drainage_id",
    "Catchment area km2": "catchment_km2",
    "Sediment type": "sediment_type",
    "Mesh/sieve": "mesh",
    "Panned concentrate weight g": "concentrate_g",
    "Heavy mineral description": "heavy_minerals",
    "Water flow": "water_flow",
    "Contamination risk": "contamination_risk",
}

_HEAVY_COLUMNS: dict[str, str] = dict(_STREAM_COLUMNS) | {"Depth (м)": "depth_m"}

_SOIL_NUMERIC = ("easting", "northing", "elevation", "weight_kg", "depth_from", "depth_to")

_STREAM_CATALOG_COLUMNS: dict[str, str] = {
    "SampleID": "sample_id_raw",
    "QC_Type": "qa_qc",
    "Sampler": "sampler",
    "Date": "date",
    "Easting": "easting",
    "Northing": "northing",
    "Elevation": "elevation",
    "Media": "media",
    "Matrix": "sediment_type",
    "Color": "colour",
    "Sample \nDepth_m": "depth_m",
    "Moisture": "moisture",
    "Organic\nContent": "organic_content",
    "Float_Type1": "float_type",
    "Description": "description",
}

_CSV_JOURNAL_COLUMNS: dict[str, str] = {
    "sample_id": "sample_id_raw",
    "easting": "easting",
    "northing": "northing",
    "height": "elevation",
    "sample_type": "sample_type",
    "program_id": "program_id",
    "rock_type": "sediment_type",
    "description": "description",
    "mineralization": "heavy_minerals",
}


def _csv_journal_records(content: bytes, row_count: int) -> list[int | None]:
    """Locate logical records in the same byte snapshot parsed by pandas."""

    import csv
    from io import BytesIO, TextIOWrapper

    records: list[int | None] = []
    header_seen = False
    with TextIOWrapper(BytesIO(content), encoding="utf-8-sig", newline="") as source:
        for number, row in enumerate(csv.reader(source), start=1):
            if not row or (len(row) == 1 and not row[0].strip()):
                continue
            if not header_seen:
                header_seen = True
            else:
                records.append(number)
    return records if len(records) == row_count else [None] * row_count


def _read_csv_journal(path: Path, *, media: str, columns: dict[str, str]):
    from io import BytesIO

    import pandas as pd

    from mining_pipeline.core.datasets.fingerprints import sha256_bytes

    try:
        source_path = path.resolve()
        content = source_path.read_bytes()
        raw = pd.read_csv(BytesIO(content), low_memory=False)
    except (OSError, UnicodeError, pd.errors.ParserError) as exc:
        raise OrientationGeochemError(f"{path.name} is not a readable CSV journal") from exc
    available = {str(column).strip().casefold(): column for column in raw.columns}
    required = {"sample_id", "easting", "northing", "sample_type"}
    if not required <= set(available):
        raise OrientationGeochemError(
            f"{path.name} lacks CSV journal columns {sorted(required - set(available))}"
        )
    sample_type = raw[available["sample_type"]].fillna("").astype(str).str.casefold()
    if media == "soil":
        selected = sample_type.str.contains(r"soil|(?:^|[^a-z])so(?:[^a-z]|$)", regex=True)
    elif media == "stream":
        selected = sample_type.str.contains(
            r"stream|sediment|(?:^|[^a-z])ss(?:[^a-z]|$)", regex=True
        )
    else:
        selected = sample_type.str.contains(r"heavy|concentrate|pan|(?:^|[^a-z])hm(?:[^a-z]|$)")
    source_columns = {
        available[source]: target
        for source, target in _CSV_JOURNAL_COLUMNS.items()
        if source in available
    }
    frame = raw.loc[selected, list(source_columns)].rename(columns=source_columns).copy()
    frame["source_record"] = pd.Series(
        _csv_journal_records(content, len(raw)), index=raw.index
    ).loc[frame.index]
    frame["source_sheet"] = "CSV"
    frame["source_path"] = str(source_path)
    frame["source_sha256"] = sha256_bytes(content)
    for column in columns.values():
        if column not in frame.columns:
            frame[column] = None
    frame = frame.dropna(subset=["sample_id_raw"])
    frame["sample_id"] = frame["sample_id_raw"].map(lambda value: sample_ids.normalise(str(value)))
    frame["control_kind"] = frame["qa_qc"].map(lambda value: classify_reading(value).value)
    return frame


def is_stream_support_workbook(path: str | Path) -> bool:
    """Select the executed stream catalogue and compiled assay table, not lookup templates."""

    stem = Path(path).stem.casefold()
    return stem in {
        "artsat_stream_sampling_catalog",
        "artsat_stream_sampling_assay_compiled",
    }


def _header_row(frame, marker: str) -> int:
    for index in range(min(8, len(frame))):
        if any(str(value).strip() == marker for value in frame.iloc[index]):
            return index
    raise OrientationGeochemError(f"no header row carries {marker!r} in the first eight rows")


def _read_sheet(
    path: Path,
    sheets: str | tuple[str, ...],
    columns: dict[str, str],
    *,
    optional: bool = False,
):
    from io import BytesIO

    import pandas as pd

    from mining_pipeline.core.datasets.fingerprints import sha256_bytes
    from mining_pipeline.core.geochemistry.pxrf_readers import _SOURCE_ROW, _source_frame

    candidates = (sheets,) if isinstance(sheets, str) else sheets
    try:
        source_path = path.resolve()
        content = source_path.read_bytes()
        workbook = pd.ExcelFile(BytesIO(content))
    except (OSError, ValueError) as exc:
        raise OrientationGeochemError(f"{path.name} is not a readable workbook") from exc
    with workbook:
        available = set(workbook.sheet_names)
        sheet = next((candidate for candidate in candidates if candidate in available), None)
        if sheet is None:
            if optional:
                tidy_columns = list(dict.fromkeys((*columns.values(), "sample_id")))
                return pd.DataFrame(columns=tidy_columns)
            expected = ", ".join(repr(candidate) for candidate in candidates)
            raise OrientationGeochemError(f"{path.name} has none of the sheets {expected}")
        raw = pd.read_excel(workbook, sheet_name=sheet, header=None)
        header = _header_row(raw, "Master Sample ID")
        frame = _source_frame(
            pd.read_excel(workbook, sheet_name=sheet, header=header), sheet, header
        )
    source_records = frame[_SOURCE_ROW]
    frame = frame[[c for c in frame.columns if str(c) in columns]]
    depth_headers = {
        columns[str(column)]: str(column)
        for column in frame.columns
        if columns[str(column)] in {"depth_from", "depth_to"}
    }
    frame = frame.rename(columns={c: columns[str(c)] for c in frame.columns})
    for field, native_header in depth_headers.items():
        frame[f"source_{field}_header"] = native_header
        frame[f"source_{field}_unit"] = (
            "cm" if native_header in {"Depth from cm", "Depth to cm"} else None
        )
    frame["source_record"] = source_records
    frame["source_sheet"] = sheet
    frame["source_path"] = str(source_path)
    frame["source_sha256"] = sha256_bytes(content)
    for column in columns.values():
        if column not in frame.columns:
            frame[column] = None
    frame = frame.dropna(subset=["sample_id_raw"])
    frame["sample_id"] = frame["sample_id_raw"].map(lambda v: sample_ids.normalise(str(v)))
    return frame


def read_soil_journal(path: str | Path):
    """The orientation soil register, with the profile design made explicit.

    Adds ``control_kind`` from the shared classifier, and ``station_id`` / ``subsample``
    parsed from the identifier so a ``-1S`` insert stays tied to its station. The sub-numbers
    are QC inserts and repeats, not depth positions: no identifier reaches ``-2``, so the
    campaign ran no per-station depth profile.
    """

    import pandas as pd

    path = Path(path)
    journal = (
        _read_csv_journal(path, media="soil", columns=_SOIL_COLUMNS)
        if path.suffix.casefold() == ".csv"
        else _read_sheet(path, ("05_Soil_Хөрс", "02_soil"), _SOIL_COLUMNS)
    )
    for column in _SOIL_NUMERIC:
        journal[column] = pd.to_numeric(journal[column], errors="coerce")
    depth_units = ["source_depth_from_unit", "source_depth_to_unit"]
    for column in (
        "source_depth_from_header",
        "source_depth_to_header",
        *depth_units,
    ):
        if column not in journal:
            journal[column] = None
    journal["depth_unit_status"] = (
        journal[depth_units]
        .notna()
        .sum(axis=1)
        .map(
            {
                0: "unavailable",
                1: "partial_source_declared_unvalidated",
                2: "source_declared_unvalidated",
            }
        )
    )
    journal["control_kind"] = journal["qa_qc"].map(lambda v: classify_reading(v).value)
    parsed = journal["sample_id"].map(sample_ids.parse)
    journal["station_id"] = [
        f"{p.campaign}-{p.sequence}" if p is not None else None for p in parsed
    ]
    journal["subsample"] = [p.subsample if p is not None else None for p in parsed]
    return journal


def read_stream_journal(path: str | Path):
    """The stream-sediment register - on this campaign, an unfilled template (zero rows)."""

    path = Path(path)
    journal = (
        _read_csv_journal(path, media="stream", columns=_STREAM_COLUMNS)
        if path.suffix.casefold() == ".csv"
        else _read_sheet(
            path,
            "07b_УрсгалЛитогео_Stream",
            _STREAM_COLUMNS,
            optional=True,
        )
    )
    journal["control_kind"] = journal["qa_qc"].map(lambda value: classify_reading(value).value)
    return journal


def read_stream_catalog(path: str | Path):
    """Read the executed stream-sediment catalogue used outside the compact field journal."""

    import pandas as pd

    path = Path(path)
    try:
        frame = pd.read_excel(path, sheet_name="Data entry form")
    except (OSError, ValueError) as exc:
        raise OrientationGeochemError(f"{path.name} is not a stream-sediment catalogue") from exc
    if "SampleID" not in frame.columns:
        raise OrientationGeochemError(f"{path.name} carries no stream sample identifier")
    keep = [column for column in frame.columns if str(column) in _STREAM_CATALOG_COLUMNS]
    frame = frame[keep].rename(
        columns={column: _STREAM_CATALOG_COLUMNS[str(column)] for column in keep}
    )
    frame = frame.dropna(subset=["sample_id_raw"]).copy()
    for column in _STREAM_CATALOG_COLUMNS.values():
        if column not in frame.columns:
            frame[column] = None
    for column in ("easting", "northing", "elevation", "depth_m"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    frame["sample_id"] = frame["sample_id_raw"].map(lambda value: sample_ids.normalise(str(value)))
    frame["control_kind"] = frame["qa_qc"].map(
        lambda value: (
            "field"
            if str(value).strip().casefold() in {"", "original", "primary", "nan"}
            else classify_reading(value).value
        )
    )
    frame["source_workbook"] = path.name
    return frame


def read_stream_assay_workbook(path: str | Path):
    """Read the compiled stream assay table without discarding its native unit columns."""

    import pandas as pd

    path = Path(path)
    try:
        frame = pd.read_excel(path)
    except (OSError, ValueError) as exc:
        raise OrientationGeochemError(f"{path.name} is not a stream assay workbook") from exc
    if "SAMPLE_ID" not in frame.columns:
        raise OrientationGeochemError(f"{path.name} carries no stream assay sample identifier")
    analytical = [
        column for column in frame.columns if str(column).upper().endswith(("_PPM", "_PERCENT"))
    ]
    if not analytical:
        raise OrientationGeochemError(f"{path.name} carries no analytical result columns")
    result = frame[["SAMPLE_ID", *analytical]].rename(columns={"SAMPLE_ID": "sample_id_raw"})
    result = result.dropna(subset=["sample_id_raw"]).copy()
    result["sample_id"] = result["sample_id_raw"].map(
        lambda value: sample_ids.normalise(str(value))
    )
    renamed: dict[object, str] = {}
    for column in analytical:
        text = str(column)
        element, unit = text.rsplit("_", 1)
        renamed[column] = f"{element.title()}_{unit.casefold()}"
    result = result.rename(columns=renamed)
    for column in renamed.values():
        result[column] = pd.to_numeric(result[column], errors="coerce")
    if result["sample_id"].duplicated().any():
        duplicate = result.loc[result["sample_id"].duplicated(), "sample_id"].iloc[0]
        raise OrientationGeochemError(f"{path.name} repeats stream assay sample {duplicate}")
    result["source_workbook"] = path.name
    return result


def read_stream_assay_csv(path: str | Path):
    """Read analytical result columns embedded in a delivered stream-sample CSV."""

    import pandas as pd

    path = Path(path)
    try:
        frame = pd.read_csv(path, low_memory=False)
    except (OSError, UnicodeError, pd.errors.ParserError) as exc:
        raise OrientationGeochemError(f"{path.name} is not a readable stream assay CSV") from exc
    available = {str(column).strip().casefold(): column for column in frame.columns}
    if "sample_id" not in available:
        raise OrientationGeochemError(f"{path.name} carries no stream assay sample identifier")
    analytical = [
        column for column in frame.columns if str(column).strip().casefold().endswith("_ppm")
    ]
    if not analytical:
        raise OrientationGeochemError(f"{path.name} carries no analytical result columns")
    result = frame[[available["sample_id"], *analytical]].rename(
        columns={available["sample_id"]: "sample_id_raw"}
    )
    result = result.dropna(subset=["sample_id_raw"]).copy()
    result["sample_id"] = result["sample_id_raw"].map(
        lambda value: sample_ids.normalise(str(value))
    )
    result = result.rename(
        columns={
            column: f"{str(column).strip().rsplit('_', 1)[0].title()}_ppm" for column in analytical
        }
    )
    for column in result.columns:
        if str(column).endswith("_ppm"):
            result[column] = pd.to_numeric(result[column], errors="coerce")
    if result["sample_id"].duplicated().any():
        duplicate = result.loc[result["sample_id"].duplicated(), "sample_id"].iloc[0]
        raise OrientationGeochemError(f"{path.name} repeats stream assay sample {duplicate}")
    result["source_workbook"] = path.name
    return result


def read_heavy_mineral_journal(path: str | Path):
    """The pan-concentrate register: few rows, but every one a physical concentrate."""

    import pandas as pd

    path = Path(path)
    journal = (
        _read_csv_journal(path, media="heavy", columns=_HEAVY_COLUMNS)
        if path.suffix.casefold() == ".csv"
        else _read_sheet(
            path,
            ("07a_Шлих_HeavyConc", "03_heavy_mineral"),
            _HEAVY_COLUMNS,
        )
    )
    for column in ("easting", "northing", "weight_kg"):
        journal[column] = pd.to_numeric(journal[column], errors="coerce")
    return journal


def pxrf_lab_comparison(
    pxrf_wide,
    lab_tidy,
    *,
    elements: tuple[str, ...],
    suitable_rho: float = 0.8,
    conditional_rho: float = 0.5,
    minimum_pairs: int = 20,
    method_by_element=None,
):
    """Per element: does the handheld track the laboratory on the samples both measured.

    ``pxrf_wide`` carries ``sample_id`` and ``<El>_ppm`` columns; ``lab_tidy`` is the
    ``assay_lab`` shape. Pairing is by normalised identifier and never looser. The verdict
    vocabulary is the methodology's - ``suitable`` for field screening, ``conditional``,
    ``laboratory-only`` - and the criteria (Spearman rank correlation over the pairs, with a
    minimum pair count) are stamped on every row, because the cutoffs are conventions rather
    than physics. Gold is laboratory-only by policy whatever the numbers say: detection limits
    and the nugget effect make a handheld Au figure unusable as evidence even when it happens
    to correlate.
    """

    import numpy as np
    import pandas as pd

    from mining_pipeline.core.geochemistry import assay_lab

    if not elements:
        return pd.DataFrame(
            {
                "element": pd.Series(dtype="object"),
                "pairs": pd.Series(dtype="int64"),
                "spearman_rho": pd.Series(dtype="float64"),
                "median_bias_pct": pd.Series(dtype="float64"),
                "verdict": pd.Series(dtype="object"),
                "criterion": pd.Series(dtype="object"),
                "ambiguous_samples": pd.Series(dtype="int64"),
            }
        )
    selection = assay_lab.assay_selection(lab_tidy, method_by_element=method_by_element)
    lab = selection[
        selection.selection_status.eq("selected") & ~selection.censored & ~selection.over_limit
    ]
    rows = []
    for element in elements:
        lab_values = (
            lab[(lab["element"] == element) & (lab["analyte"] == element)]
            .set_index("sample_id")["value_ppm"]
            .dropna()
        )
        column = f"{element}_ppm"
        if column not in pxrf_wide.columns or lab_values.empty:
            rows.append(_comparison_row(element, 0, None, None, "no paired data"))
            continue
        field = (
            pxrf_wide.dropna(subset=[column]).set_index("sample_id")[column].groupby(level=0).mean()
        )
        paired = pd.concat([field, lab_values], axis=1, join="inner", keys=["pxrf", "lab"])
        paired = paired[(paired["pxrf"] > 0) & (paired["lab"] > 0)]
        if len(paired) < 3:
            rows.append(_comparison_row(element, len(paired), None, None, "too few pairs"))
            continue
        rho = float(paired["pxrf"].corr(paired["lab"], method="spearman"))
        bias = float(np.median((paired["pxrf"] - paired["lab"]) / paired["lab"] * 100.0))
        if element == "Au":
            verdict = "laboratory-only"
            reason = "policy: pXRF gold is not decision-grade whatever the correlation"
        elif len(paired) < minimum_pairs:
            verdict = "conditional"
            reason = f"only {len(paired)} pairs against a minimum of {minimum_pairs}"
        elif rho >= suitable_rho:
            verdict = "suitable"
            reason = f"Spearman rho {rho:.2f} at or above {suitable_rho:g}"
        elif rho >= conditional_rho:
            verdict = "conditional"
            reason = f"Spearman rho {rho:.2f} between {conditional_rho:g} and {suitable_rho:g}"
        else:
            verdict = "laboratory-only"
            reason = f"Spearman rho {rho:.2f} below {conditional_rho:g}"
        rows.append(_comparison_row(element, len(paired), rho, bias, reason, verdict))
    comparison = pd.DataFrame(rows)
    ambiguous = (
        selection[
            selection.selection_status.isin(
                ("ambiguous_method", "ambiguous_result", "requested_method_missing")
            )
        ]
        .groupby("element")
        .sample_id.nunique()
    )
    comparison["ambiguous_samples"] = comparison.element.map(ambiguous).fillna(0).astype(int)
    return comparison


def _comparison_row(element, pairs, rho, bias, reason, verdict="not-assessable"):
    return {
        "element": element,
        "pairs": int(pairs),
        "spearman_rho": rho,
        "median_bias_pct": bias,
        "verdict": verdict,
        "criterion": reason,
    }


DEPTH_RESPONSE_POLICY = (
    "Diagnostic descriptive response: median of finite positive detected routine readings per "
    "physical sample, then median across those sample responses with equal physical sample weight. "
    "Declared controls, censored/over-limit/missing values and known failed or ineligible QA/QC "
    "are excluded from the response, retained in the acquisition record and counted separately. "
    "Unknown QA/QC remains unvalidated. Repeat range describes variability, not uncertainty. "
    "No calibration or optimal-depth validation; depth differences across locations are confounded."
)


def _depth_reading_response(group, element, *, support_eligible=True):
    import numpy as np
    import pandas as pd

    from mining_pipeline.core.geochemistry import qc_controls

    def column(name):
        return group.get(name, pd.Series(index=group.index, dtype="object"))

    def flagged(name):
        return column(name).fillna("").astype(str).str.casefold().isin(("true", "1", "1.0", "yes"))

    values = pd.to_numeric(column(f"{element}_ppm"), errors="coerce")
    censored = flagged(f"{element}_censored") | values.eq(0)
    over_limit = flagged(f"{element}_over_limit")
    missing = (
        flagged(f"{element}_missing")
        | flagged(f"{element}_not_analysed")
        | (values.isna() & column(f"{element}_missing").isna() & ~censored & ~over_limit)
    )
    kinds = column("control_kind").fillna("unknown")
    eligible = qc_controls.routine_mask(kinds) & support_eligible
    for prefix in ("", f"{element}_"):
        refused = column(f"{prefix}qc_eligible").fillna("").astype(str).str.casefold()
        eligible &= ~refused.isin(("false", "0", "0.0", "no", "ineligible"))
        for name in ("result_flags", "status"):
            flags = column(f"{prefix}{name}").fillna("").astype(str).str.casefold()
            eligible &= ~flags.str.contains(
                r"error|invalid|fail|reject|ineligible|out[_ ]of[_ ]range", regex=True
            )
    detected = values[
        eligible & ~censored & ~over_limit & ~missing & np.isfinite(values) & values.gt(0)
    ]
    return {
        f"{element}_median_ppm": float(detected.median()) if len(detected) else None,
        f"{element}_detected_readings": len(detected),
        f"{element}_censored_readings": int(censored.sum()),
        f"{element}_over_limit_readings": int(over_limit.sum()),
        f"{element}_missing_readings": int(missing.sum()),
        f"{element}_qc_excluded_readings": int((~eligible).sum()),
        f"{element}_min_ppm": float(detected.min()) if len(detected) else None,
        f"{element}_max_ppm": float(detected.max()) if len(detected) else None,
    }


def depth_response(journal, values_wide, *, elements: tuple[str, ...]):
    """Median element response by sampling-depth band, across the whole survey.

    Weak evidence by construction, and said so: the campaign ran no per-station depth profiles,
    so depth varies *between places* rather than within one pit, and any response difference is
    confounded with geology. The bands are still worth tabulating - they are the only depth
    variation that exists - but the table answers "what was sampled where" and cannot answer
    "which depth performs best". That requires the orientation profiles the methodology asks for.

    Absent optional analytical data retains the sampled depth coverage, with null responses.
    """

    import pandas as pd

    from mining_pipeline.core.geochemistry import qc_controls

    banded = journal[journal["depth_from"].notna() & journal["depth_to"].notna()].copy()
    supports = banded[["sample_id", "depth_from", "depth_to"]].drop_duplicates()
    if supports.sample_id.duplicated().any():
        raise OrientationGeochemError("conflicting sampling depths for one physical sample ID")
    banded["depth_band"] = (
        banded["depth_from"].round(2).astype(str) + "-" + banded["depth_to"].round(2).astype(str)
    )
    readings = (
        values_wide.copy(deep=True)
        if values_wide is not None
        else pd.DataFrame(columns=["sample_id"])
    )
    if "reading_key" in readings and readings.reading_key.duplicated().any():
        raise OrientationGeochemError(
            "repeated analytical acquisition identity; reconcile source exports first"
        )
    samples = []
    for sample_id, support in banded.groupby("sample_id", sort=True):
        group = readings[readings.sample_id.eq(sample_id)]
        support_eligible = (
            bool(qc_controls.routine_mask(support.control_kind).all())
            if "control_kind" in support
            else True
        )
        row = {
            "sample_id": sample_id,
            "depth_band": support.depth_band.iloc[0],
            "readings": len(group),
        }
        for element in elements:
            row.update(_depth_reading_response(group, element, support_eligible=support_eligible))
        samples.append(row)
    sample_responses = pd.DataFrame(
        samples,
        columns=list(samples[0])
        if samples
        else [
            "sample_id",
            "depth_band",
            "readings",
            *[f"{element}_median_ppm" for element in elements],
        ],
    )
    rows = []
    for band, group in sample_responses.groupby("depth_band"):
        row: dict[str, object] = {
            "depth_band": band,
            "samples": int(len(group)),
            "readings": int(group.readings.sum()),
        }
        for element in elements:
            column = f"{element}_median_ppm"
            values = (
                pd.to_numeric(group[column], errors="coerce").dropna()
                if column in group.columns
                else pd.Series(dtype="float64")
            )
            row[f"{element}_median_ppm"] = float(values.median()) if len(values) else None
            row[f"{element}_responding_samples"] = len(values)
        rows.append(row)
    result = pd.DataFrame(
        rows,
        columns=[
            "depth_band",
            "samples",
            "readings",
            *[
                field
                for element in elements
                for field in (f"{element}_median_ppm", f"{element}_responding_samples")
            ],
        ],
    ).sort_values("depth_band", ignore_index=True)
    result.attrs["sample_responses"] = sample_responses
    result.attrs["reading_records"] = readings
    result.attrs["sample_depth_records"] = banded
    result.attrs["response_policy"] = DEPTH_RESPONSE_POLICY
    return result


def line_spacing(journal):
    """Per orientation line: samples, length, and the median distance between stations.

    The executed design, measured rather than recalled - the numbers the recommended-method
    decision starts from.
    """

    import numpy as np
    import pandas as pd

    located = journal[
        journal["line_id"].notna() & journal["easting"].notna() & journal["northing"].notna()
    ]
    rows = []
    for line, group in located.groupby("line_id"):
        # One point per station: profile sub-samples share a pit and would read as 0 m spacing.
        stations = group.groupby("station_id")[["easting", "northing"]].mean()
        ordered = stations.sort_values(["easting", "northing"])
        if len(ordered) < 2:
            rows.append(
                {
                    "line_id": line,
                    "stations": len(ordered),
                    "median_spacing_m": None,
                    "length_m": 0.0,
                }
            )
            continue
        deltas = np.sqrt(np.diff(ordered["easting"]) ** 2 + np.diff(ordered["northing"]) ** 2)
        rows.append(
            {
                "line_id": line,
                "stations": int(len(ordered)),
                "median_spacing_m": float(np.median(deltas)),
                "length_m": float(deltas.sum()),
            }
        )
    return pd.DataFrame(
        rows,
        columns=("line_id", "stations", "median_spacing_m", "length_m"),
    ).sort_values("line_id", ignore_index=True)


def pxrf_thresholds(wide, *, elements: tuple[str, ...]):
    """Background fences for the pXRF columns that the spatial layer classifies."""

    import pandas as pd

    from mining_pipeline.core.geochemistry import geochem

    columns = [f"{element}_ppm" for element in elements if f"{element}_ppm" in wide.columns]
    if columns:
        tidy = (
            wide[columns]
            .rename(columns=lambda column: column.removesuffix("_ppm"))
            .melt(
                var_name="element",
                value_name="value_ppm",
            )
        )
        tidy["value_ppm"] = pd.to_numeric(tidy["value_ppm"], errors="coerce")
        tidy = tidy.dropna(subset=["value_ppm"])
    else:
        tidy = pd.DataFrame(columns=["element", "value_ppm"])
    tidy["censored"] = False
    thresholds = geochem.element_thresholds(tidy, elements=elements)
    thresholds.insert(0, "measurement_method", "pXRF")
    return thresholds
