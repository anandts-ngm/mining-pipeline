"""Soil orientation and QA/QC products with source-scoped evidence summaries."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from mining_pipeline.core.geochemistry import qc_controls
from mining_pipeline.products import report_docx

if TYPE_CHECKING:
    import pandas as pd


def gold_support_note(support: Mapping[str, int] | None, thresholds: pd.DataFrame | None) -> str:
    if support is None:
        return "Au analytical support is not assessed: no selected laboratory certificate."
    classes = thresholds is not None and bool(
        thresholds.loc[thresholds["element"].eq("Au"), "usable"].any()
    )
    return (
        f"Au: {support['records']} declared routine record(s), "
        f"{support['uncensored']} uncensored result(s), "
        f"{support['censored']} censored bound(s), "
        f"{support['over_limit']} right-censored (over-limit) bound(s), "
        f"{support['unusable']} selected record(s) without usable concentration, "
        f"{support['not_analysed']} not-analysed record(s), "
        f"{support['unresolved']} unresolved or excluded record(s). "
        f"Au percentile classes {'available' if classes else 'not available'} under the "
        "configured support criterion. Missing selected results do not establish an "
        "archive-wide absence or the intended laboratory strategy."
    )


def blank_support_record(*, qc_assessed: bool, primary_count: int, blank_count: int):
    requirement = "At least one blank per twenty primary samples, a count criterion only."
    if not qc_assessed:
        return {
            "blank_count": None,
            "primary_count": None,
            "required_count": None,
            "support_status": "not_assessed",
            "finding": "Blank insertion coverage is not assessed: QC typing unavailable. "
            "Preparation contamination is not assessed by this count.",
            "requirement": requirement,
        }
    count = blank_count
    rate = qc_controls.insertion_rate(primary_count, {"blank": count}).iloc[0]
    required = int(rate["required_at_one_in"])
    met = bool(primary_count and rate["meets_rate"])
    return {
        "blank_count": count,
        "primary_count": primary_count,
        "required_count": required,
        "support_status": "met" if met else "below_rate",
        "finding": f"{count} declared blank(s) for {primary_count} primary samples; "
        f"{required} required by the count criterion. Preparation contamination is "
        "not assessed by insertion counts, even when the frequency criterion is met.",
        "requirement": requirement,
    }


def write_qaqc_report(
    path: Path,
    *,
    subtitle: str,
    crm: pd.DataFrame | None,
    duplicates: pd.DataFrame | None,
    lab_repeats: pd.DataFrame | None,
    blank_note: str,
    gold_note: str,
    untyped_inserts: Sequence[str],
    notes: Sequence[str],
) -> Path:
    crm_blocks: tuple[report_docx.Block, ...]
    if crm is None or not len(crm):
        crm_blocks = (report_docx.Paragraph("No CRM verdict could be computed."),)
    else:
        counts = crm["verdict"].value_counts()
        supplied = (
            crm["criterion"].fillna("").astype(str).str.strip() if "criterion" in crm else None
        )
        criteria = tuple(dict.fromkeys(supplied[supplied.ne("")])) if supplied is not None else ()
        if supplied is None or supplied.eq("").any():
            criteria = (*criteria, "Criterion metadata not supplied for one or more CRM rows.")
        crm_blocks = (
            report_docx.Table(
                header=("Verdict", "Standard/element pairs"),
                rows=tuple((str(k), str(v)) for k, v in counts.items()),
            ),
            report_docx.Paragraph(
                "Criteria recorded in the supplied assessments are listed below. Each row's "
                "criterion and verdict remain in the CRM register."
            ),
            report_docx.Bullets(criteria),
        )
    duplicate_blocks: tuple[report_docx.Block, ...]
    if duplicates is None or not len(duplicates):
        duplicate_blocks = (report_docx.Paragraph("No duplicate pair could be computed."),)
    else:
        verdicts = duplicates["verdict"].value_counts()
        duplicate_blocks = (
            report_docx.Table(
                header=("RPD verdict", "Element pairs"),
                rows=tuple((str(k), str(v)) for k, v in verdicts.items()),
            ),
        )
    if lab_repeats is not None and len(lab_repeats):
        repeat_verdicts = lab_repeats["verdict"].value_counts()
        duplicate_blocks = (
            *duplicate_blocks,
            report_docx.Paragraph(
                "Inter-batch laboratory repeats - grid soils the laboratory re-ran inside "
                "the rock-chip jobs - precision bands apply only to matching methods; "
                "inter-method RPD is descriptive: "
                + ", ".join(f"{k} {v}" for k, v in repeat_verdicts.items())
                + "."
            ),
        )
    gaps = report_docx.Bullets(
        (
            blank_note,
            gold_note,
            "Signed chain-of-custody authority is not assessed by this phase. Generated "
            "handover fields are unverified, rather than evidence of archive-wide absence.",
            f"Untyped laboratory inserts: {', '.join(untyped_inserts) or 'none'}.",
        )
    )
    report = report_docx.Report(
        title="Phase 9 Soil QA/QC Report",
        subtitle=(subtitle,),
        sections=(
            report_docx.Section("CRM performance", crm_blocks),
            report_docx.Section("Field duplicate precision", duplicate_blocks),
            report_docx.Section("Scheme gaps", (gaps,)),
            report_docx.Section("Notes", (report_docx.Bullets(tuple(notes)),)),
        ),
    )
    return report_docx.write_report(report, path)


def write_orientation_depth_workbook(
    path: Path,
    *,
    soil: pd.DataFrame,
    depth: pd.DataFrame,
    pxrf_readings: pd.DataFrame | None,
    pxrf_results: pd.DataFrame | None,
) -> Path:
    import json

    import pandas as pd

    path.parent.mkdir(parents=True, exist_ok=True)
    horizon = soil["horizon"].fillna("(blank)").value_counts().rename_axis("horizon").reset_index()
    regolith = soil["regolith"].dropna().value_counts().rename_axis("regolith_class").reset_index()
    with pd.ExcelWriter(path) as workbook:
        depth.to_excel(workbook, sheet_name="depth_bands", index=False)
        for attribute, sheet in (
            ("sample_responses", "sample_responses"),
            ("sample_depth_records", "sample_depth_records"),
            ("reading_records", "response_readings"),
        ):
            depth.attrs[attribute].to_excel(workbook, sheet_name=sheet, index=False)
        if pxrf_readings is not None:
            pxrf_readings.to_excel(workbook, sheet_name="pxrf_readings", index=False)
        if pxrf_results is not None:
            pxrf_results.to_excel(workbook, sheet_name="pxrf_results", index=False)
        pd.DataFrame(
            [
                {
                    "table": table,
                    "normalized_dataset": frame.attrs.get("normalized_dataset"),
                    "scientific_contract": json.dumps(
                        frame.attrs.get("scientific_contract"), ensure_ascii=False
                    ),
                }
                for table, frame in (
                    ("pxrf_readings", pxrf_readings),
                    ("pxrf_results", pxrf_results),
                )
                if frame is not None
            ],
            columns=["table", "normalized_dataset", "scientific_contract"],
        ).to_excel(workbook, sheet_name="source_contracts", index=False)
        pd.DataFrame(
            [
                {
                    "policy": depth.attrs["response_policy"],
                    "qualification": "diagnostic_only",
                    "scope": "Depth workbook descriptive associations only; not a calibration or the soil screening map response policy",
                    "depth_unit_qualification": (
                        "Depth numbers remain unconverted in their source numeric scale. "
                        "Original headers and source-declared units, where available, "
                        "are retained in sample_depth_records and are unvalidated. "
                        "The physical sampling-depth scale requires field confirmation "
                        "before comparing depths across sources or designing profiles."
                    ),
                }
            ]
        ).to_excel(workbook, sheet_name="response_policy", index=False)
        horizon.to_excel(workbook, sheet_name="horizon_counts", index=False)
        regolith.to_excel(workbook, sheet_name="regolith_classes", index=False)
    return path


def write_orientation_method_report(
    path: Path,
    *,
    subtitle: str,
    comparison: pd.DataFrame | None,
    stream_rows: int,
    stream_assayed: int,
    stream_routine: int,
    notes: Sequence[str],
) -> Path:
    verdicts: tuple[report_docx.Block, ...]
    if comparison is None or comparison.empty:
        verdicts = (report_docx.Paragraph("The comparison could not run."),)
    else:
        verdicts = (
            report_docx.Table(
                header=("Element", "Pairs", "Spearman rho", "Median bias %", "Verdict"),
                rows=tuple(
                    (
                        str(r.element),
                        str(r.pairs),
                        "-" if r.spearman_rho is None else f"{r.spearman_rho:.2f}",
                        "-" if r.median_bias_pct is None else f"{r.median_bias_pct:+.1f}",
                        str(r.verdict),
                    )
                    for r in comparison.itertuples()
                ),
            ),
            report_docx.Paragraph(
                "Rank correlation is the screening question: a handheld that orders samples "
                "correctly is usable in the field even where its absolute values are biased. "
                "Absolute grades remain the laboratory's."
            ),
        )
    untested = report_docx.Bullets(
        (
            "Horizon: recorded counts are in the horizon workbook. Controlled "
            "alternative-horizon responses are not evaluated by this workflow.",
            "Depth: recorded bands and signal associations describe coverage. Controlled "
            "paired-station responses are not evaluated by this workflow.",
            "Mesh: source sieve records are retained. Comparable split-sample responses "
            "are not evaluated by this workflow.",
            (
                f"Stream sediment: {stream_rows} executed location(s), "
                f"{stream_assayed} of {stream_routine} routine samples with "
                "laboratory assays; catchment analysis awaits a bound drainage/DEM product."
                if stream_rows
                else "Stream sediment: no executed register resolved."
            ),
        )
    )
    report = report_docx.Report(
        title="Phase 8 Orientation Method Report",
        subtitle=(subtitle,),
        sections=(
            report_docx.Section("pXRF versus laboratory", verdicts),
            report_docx.Section("Parameters still untested", (untested,)),
            report_docx.Section("Notes", (report_docx.Bullets(tuple(notes)),)),
        ),
    )
    return report_docx.write_report(report, path)
