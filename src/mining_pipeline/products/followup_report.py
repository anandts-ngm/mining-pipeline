"""Phase 11 work-plan report rendering."""

from __future__ import annotations

from pathlib import Path

from mining_pipeline.products import report_docx


def write_work_plan(
    path: Path,
    *,
    subtitle: str,
    programme_counts: dict[str, int] | None,
    readiness_counts: dict[str, int],
    gaps: tuple[str, ...],
    notes: tuple[str, ...],
) -> Path:
    if programme_counts is None:
        body: tuple[report_docx.Block, ...] = (
            report_docx.Paragraph("dry run: nothing was planned."),
        )
    else:
        count = programme_counts.get
        readiness = ", ".join(f"{key} {value}" for key, value in readiness_counts.items())
        body = (
            report_docx.Bullets(
                (
                    f"{count('trenches', 0)} proposed trench(es), {count('ip_lines', 0)} IP "
                    f"line(s), {count('magnetic_lines', 0)} magnetic line(s), "
                    f"{count('infill', 0)} planned infill station(s), and "
                    f"{count('collars', 0)} candidate scout collar(s).",
                    f"Readiness: {readiness or 'no advancing target'} - DRILL_READY is impossible "
                    "until trenching and geophysics close.",
                    "Execution sequence: office review -> field verification -> trench / "
                    "geophysics / infill -> assays -> final scout-drill decision -> pad "
                    "preparation -> drilling.",
                )
            ),
        )
    report = report_docx.Report(
        title="Phase 11 Follow-Up Work Plan",
        subtitle=(subtitle,),
        sections=(
            report_docx.Section("Proposed programme", body),
            report_docx.Section(
                "Unresolved inputs and gaps",
                (report_docx.Bullets(gaps or ("every declared predecessor product resolved.",)),),
            ),
            report_docx.Section("Notes", (report_docx.Bullets(notes),)),
        ),
    )
    return report_docx.write_report(report, path)
