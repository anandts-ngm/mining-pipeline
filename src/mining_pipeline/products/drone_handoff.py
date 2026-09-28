"""Phase 05 survey and preview handoff report."""

from __future__ import annotations

from pathlib import Path

from mining_pipeline.core.terrain.drone_survey import DroneSurvey
from mining_pipeline.products import report_docx as docx


def write_handoff(
    path: Path,
    *,
    subtitle: tuple[str, ...],
    survey: DroneSurvey | None,
    counts: dict[str, int],
    prospect_count: int,
) -> Path:
    if survey is None:
        return docx.write_report(
            docx.Report(
                title="Phase 05 Drone / LiDAR Survey Handoff",
                subtitle=(*subtitle, "Dry run: no campaign source was opened."),
            ),
            path,
        )
    values = {
        "Processed blocks": len(survey.blocks),
        "Blocks with point clouds": sum(b.point_cloud is not None for b in survey.blocks),
        "L2 blocks": sum(b.sensor == "L2" for b in survey.blocks),
        "L3 blocks": sum(b.sensor == "L3" for b in survey.blocks),
        "Control files": len(survey.control_files),
        "Daily report files": len(survey.daily_report_files),
        "Phase 04 prospect polygons": prospect_count,
        **counts,
    }
    sections = [
        docx.Section(
            "Acquired campaign",
            (
                docx.Table(
                    ("Item", "Count"), tuple((key, str(value)) for key, value in values.items())
                ),
            ),
        ),
        docx.Section(
            "Produced in this slice",
            (
                docx.Bullets(
                    (
                        "Block asset and data-gap register",
                        "Spatial block coverage GeoPackage",
                        "Cloud-Optimized campaign DTM, DSM, object height and terrain derivatives",
                        "Portable orthomosaic COG and VRT with actual resolution recorded in the inventory",
                        "Structure/outcrop interpretation and field-planning GeoPackage with derived counts",
                        "Acquired coverage / flight-record PDF",
                        "QGIS project with a named DTM-backed 3D terrain view",
                    )
                ),
            ),
        ),
    ]
    if survey.uses_ortho_previews:
        sections.append(
            docx.Section(
                "Imagery previews",
                (
                    docx.Paragraph(
                        "Imagery uses photogrammetry viewing previews on their existing grids. "
                        "Camera layers retain their individual coverage. Destriped previews are "
                        "visual context; terrain interpretations use the DTM."
                    ),
                ),
            )
        )
    gaps = []
    missing_clouds = sum(block.point_cloud is None for block in survey.blocks)
    if missing_clouds:
        gaps.append(f"{missing_clouds} acquired block(s) have no point cloud.")
    for label, count in counts.items():
        if count == 0:
            gaps.append(
                f"No {label.lower()} were derived; consult the prerequisite checks in QAQC."
            )
    if gaps:
        sections.append(docx.Section("Data gaps", (docx.Bullets(tuple(gaps)),)))
    return docx.write_report(
        docx.Report(
            title="Phase 05 Drone / LiDAR Survey Handoff",
            subtitle=subtitle,
            sections=tuple(sections),
        ),
        path,
    )
