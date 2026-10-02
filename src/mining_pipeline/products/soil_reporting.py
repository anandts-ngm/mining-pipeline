"""Soil QA/QC report composition and source-scoped evidence summaries."""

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
