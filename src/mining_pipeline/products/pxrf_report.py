"""Sample maps and the control evidence behind a pXRF campaign."""

import textwrap
from pathlib import Path
from tempfile import TemporaryDirectory

from pypdf import PdfWriter

from mining_pipeline.products import pdf_map


def write_report(data, output: Path, *, points):
    pages = []
    commands = []
    y = 0

    def start(title):
        nonlocal commands, y
        if commands:
            pages.append(pdf_map.PdfPage("\n".join(commands)))
        commands = [
            pdf_map.pdf_text(40, 552, title, 20),
            pdf_map.pdf_text(40, 527, data.spec.name, 12),
        ]
        y = 495

    def paragraph(text, size=11):
        nonlocal y
        for line in textwrap.wrap(str(text), width=112):
            if y < 45:
                start("pXRF QA/QC continued")
            commands.append(pdf_map.pdf_text(40, y, line, size))
            y -= size + 5
        y -= 8

    start("pXRF field screening")
    paragraph(
        f"{len(data.samples):,} located samples. Coordinates: EPSG:{data.spec.epsg}; concentrations in ppm."
    )
    paragraph(
        "Repeated readings of one sample are averaged using detected values. Each sample enters its own population's log-Tukey background fence once. Controls and unlocated readings remain in the registers; neither enters the mapped sample background."
    )
    paragraph(
        "Below-detection results retain their qualifier and detection limit; a limit is never exported as a measured concentration."
    )
    for row in data.provenance["populations"].values():
        paragraph(
            f"{row['name']}: {row['readings']} primary readings; {row['samples']} mapped samples; {row['anomalous_samples']} above a screening fence. {row['unlocated_field_readings']} field readings have no location. QA uses {row['qa_readings']} readings."
        )
        if row["missing_certificates"]:
            paragraph("Certificates not supplied: " + ", ".join(row["missing_certificates"]) + ".")
    for pop in data.spec.populations:
        start(f"{pop.name} | control assessment")
        for source in pop.sources:
            if source.unit_basis:
                paragraph(source.unit_basis)
                break
        counts = data.controls[data.controls.population == pop.id]
        paragraph(
            "Readings: "
            + "; ".join(
                f"{r.control_kind.replace('_', ' ')} {r.readings}" for r in counts.itertuples()
            )
            + "."
        )
        for label, frame in (
            ("CRM", data.crm),
            ("Blank", data.blanks),
            ("Duplicate", data.duplicates),
        ):
            frame = frame[frame.population == pop.id]
            paragraph(
                label
                + " element assessments: "
                + (
                    "; ".join(
                        f"{k.replace('_', ' ').lower()} {v}"
                        for k, v in frame.verdict.value_counts().items()
                    )
                    if len(frame)
                    else "no assessable records"
                )
                + "."
            )
        for row in data.insertion[data.insertion.population == pop.id].itertuples():
            paragraph(
                f"{row.control_kind.replace('_', ' ').title()}: {row.inserted} insertions; {row.required_at_one_in} required by {row.criterion} ({'met' if row.meets_rate else 'below rate'})."
            )
        paragraph(
            "Full measured values, certificate limits, duplicate pairs and verdicts are in the accompanying CSV files and workbook."
        )
    if commands:
        pages.append(pdf_map.PdfPage("\n".join(commands)))
    with TemporaryDirectory() as directory:
        temporary = Path(directory)
        summary = pdf_map.write_pdf_document(
            temporary / "summary.pdf", pages, page_width=842, page_height=595
        )
        writer = PdfWriter()
        writer.append(summary)
        for pop in data.spec.populations:
            frame = points[points.population == pop.id]
            if frame.empty:
                continue
            anomalous = frame[frame.anomalous_elements != ""]
            layers = [
                pdf_map.MapLayer(
                    name="Field samples",
                    geometries=tuple(frame.geometry),
                    stroke=(0.75, 0.55, 0.08),
                )
            ]
            if len(anomalous):
                layers.append(
                    pdf_map.MapLayer(
                        name="Above population fence",
                        geometries=tuple(anomalous.geometry),
                        stroke=(0.95, 0.25, 0.04),
                    )
                )
            map_path = pdf_map.write_map_pdf(
                temporary / f"{pop.id}.pdf",
                title=f"{pop.name} | pXRF sample locations",
                subtitle=f"{len(frame)} samples; {len(anomalous)} anomalous samples",
                crs_label=f"EPSG:{data.spec.epsg}",
                run_id="pXRF campaign",
                footer=data.spec.name,
                layers=tuple(layers),
            )
            writer.append(map_path)
        writer.write(output)
        writer.close()
    return output
