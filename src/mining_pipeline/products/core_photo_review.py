"""Portable core-photo review page and printable photographic register."""

import html
import json
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageOps
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.fingerprints import sha256_value
from mining_pipeline.core.drilling.core_images.annotations import extract_row


def write_review(output, *, photo_root, photos, rows, hole_id):
    artifacts, records = [], []
    for photo in photos.to_dict("records"):
        path = output / "previews" / f"{photo['photo_id']}.jpg"
        with Image.open(photo_root / photo["relative_path"]) as image:
            preview = ImageOps.exif_transpose(image).convert("RGB")
            preview.thumbnail((1800, 1800), Image.Resampling.LANCZOS)
            buffer = BytesIO()
            preview.save(buffer, "JPEG", quality=90)
            atomic_bytes(path, buffer.getvalue())
        artifacts.append(path)
        records.append(photo | {"preview": path.relative_to(output).as_posix()})
    photo_paths = {r["photo_id"]: photo_root / r["relative_path"] for r in records}
    for row in rows:
        cropped = extract_row(photo_paths[row.photo_id], row)
        buffer = BytesIO()
        cropped.save(buffer, "PNG")
        path = output / "rows" / f"{sha256_value(row.model_dump())}.png"
        atomic_bytes(path, buffer.getvalue())
        artifacts.append(path)
    data = {
        "hole_id": hole_id,
        "photos": records,
        "annotations": {"version": 1, "rows": [r.model_dump() for r in rows]},
    }
    template = Path(__file__).with_suffix(".html").read_text(encoding="utf8")
    page = template.replace(
        "__CORE_DATA__", json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    )
    page = page.replace("__CORE_TITLE__", html.escape(hole_id))
    review = output / "Core_Photo_Review.html"
    atomic_bytes(review, page.encode("utf8"))
    script = output / "core_photo_review.js"
    atomic_bytes(script, Path(__file__).with_suffix(".js").read_bytes())
    pdf = output / "Core_Photo_Register.pdf"
    _write_pdf(pdf, records, rows, output, hole_id)
    guide = output / "Field_Recording_Guide.pdf"
    _write_field_guide(guide, hole_id)
    return artifacts + [review, script, pdf, guide]


def _write_field_guide(path, hole_id):
    width, height = A4
    buffer = BytesIO()
    document = canvas.Canvas(buffer, pagesize=A4, invariant=1)
    document.setTitle(f"{hole_id} - Field core recording")
    styles = getSampleStyleSheet()
    y = height - 40

    def text(value, *, heading=False):
        nonlocal y
        item = Paragraph(html.escape(value), styles["Heading3" if heading else "BodyText"])
        _, h = item.wrap(width - 80, height)
        item.drawOn(document, 40, y - h)
        y -= h + 9

    text(f"{hole_id}: Field recording checklist", heading=True)
    text(
        "Use metres measured along the hole. Keep hole IDs, run numbers, box labels, photo names and sample IDs consistent."
    )
    for title, body in (
        (
            "1. At the collar",
            "Record the actual coordinates, coordinate system, elevation and vertical datum, survey method, stated accuracy and date. Record setup azimuth and its reference (true, grid or magnetic north), and dip below horizontal. Keep proposed and measured positions separate.",
        ),
        (
            "2. After every core run",
            "Record run number, start depth, end depth, recovered core length, box number(s), date/time and recorder. Retain the driller's depth blocks at run boundaries and preserve core order. Record loss against its run; use an unknown within-run position when its location cannot be established.",
        ),
        (
            "3. For every box and photograph",
            "Label hole ID, box number, from/to depths and reading direction. Photograph one complete box square-on, with all labels and run blocks visible, a ruler and a colour reference. Use consistent diffuse lighting. Record wet/dry condition and photo filenames. Add close-ups with a scale where useful.",
        ),
        (
            "4. During drilling and logging",
            "Record downhole survey stations with measured depth, azimuth, dip, instrument and north reference when surveyed. The geologist records interval lithology, weathering, alteration, veins, visible minerals and fractures. Keep sample IDs and assay intervals tied to the same depth log.",
        ),
        (
            "5. Reconcile the already-drilled interval",
            "Use surviving tray labels, depth blocks, rod tallies and shift sheets with the driller. Record which depths were reconstructed and the supporting record. Leave unresolved depths blank. Keep a copy of the original photos and records.",
        ),
    ):
        text(title, heading=True)
        text(body)
    text(
        "Record the drilled interval and recovered length separately. Recovery (%) = 100 x recovered length / (end depth - start depth). Retain measured values and investigate discrepancies before revising them."
    )
    text(
        "References: USBR Engineering Geology Field Manual, Volume I, Chapter 10 (Core Logging); British Geological Survey, Core photographs / borehole materials database."
    )
    document.setFont("Helvetica", 8)
    document.drawString(
        40, 25, "Field records connect the photographs to geological intervals and the 3-D model."
    )
    document.showPage()
    document.setFont("Helvetica-Bold", 16)
    document.drawString(40, height - 45, f"{hole_id}: Drilling run record")
    document.setFont("Helvetica", 10)
    document.drawString(
        40, height - 72, "Date: ___________________  Recorder: __________________________"
    )
    document.drawString(
        40, height - 93, "Depths in metres along hole; recovered length measured separately."
    )
    x_positions = [40, 87, 142, 197, 267, 337, width - 40]
    top, row_height = height - 120, 38
    labels = ["Run", "From m", "To m", "Recovered m", "Box(es)", "Photo / record / notes"]
    document.setFillColor(colors.HexColor("#e9f0f3"))
    document.rect(40, top - row_height, width - 80, row_height, stroke=0, fill=1)
    document.setFillColor(colors.black)
    document.setFont("Helvetica", 8)
    for x, label in zip(x_positions, labels, strict=False):
        document.drawString(x + 4, top - 23, label)
    for row in range(15):
        y_line = top - row * row_height
        document.line(40, y_line, width - 40, y_line)
    for x in x_positions:
        document.line(x, top, x, top - 14 * row_height)
    document.setFont("Helvetica", 9)
    document.drawString(
        40, 62, "Depth blocks checked: __________________  Shift end depth: __________ m"
    )
    document.drawString(40, 43, "For a run spanning boxes, record all box IDs on one run entry.")
    document.save()
    atomic_bytes(path, buffer.getvalue())


def _write_pdf(path, photos, rows, output, hole_id):
    width, height = A4
    buffer = BytesIO()
    document = canvas.Canvas(buffer, pagesize=A4, invariant=1)
    document.setTitle(f"{hole_id} - Core photograph register")
    styles = getSampleStyleSheet()
    ink = colors.HexColor("#203847")

    def paragraph(text, top, style="BodyText"):
        item = Paragraph(html.escape(text), styles[style])
        _, item_height = item.wrap(width - 88, height)
        item.drawOn(document, 44, top - item_height)
        return top - item_height - 12

    def footer(number):
        document.setFillColor(ink)
        document.setFont("Helvetica", 9)
        document.drawString(
            44, 28, "Core photography | Original photographs retained in the input archive"
        )
        document.drawRightString(width - 44, 28, str(number))

    document.setFillColor(ink)
    top = paragraph(f"{hole_id}: Core photograph register", height - 48, "Title")
    for text in (
        f"{len(photos)} unique photographs. The hole identifier is declared for this collection; tray identifiers are preserved in the images.",
        f"{len(rows)} marked rows; {sum(r.from_m is not None for r in rows)} rows linked to recorded depth bounds.",
        "Processing: source hash verification, camera-orientation correction, exact duplicate reconciliation, display previews and explicit row crops.",
        "Photography records visual observations. Lithology, alteration and mineralisation fields will be populated from reviewed interval logs and associated measurements.",
        "Depth alignment uses box/run records and recovered lengths. Missing core remains a recorded gap. Row depth bounds do not imply uniform depth spacing through fragments.",
        "Open Core_Photo_Review.html to mark rows, record observations and export Core_Row_Annotations.json. Supply the exported file to drilling core-photos with --annotations to regenerate this register and the normalized tables.",
        "Next records: tray-to-hole identifiers; drilling runs and recovery; actual collar coordinates, CRS and vertical datum; drilling azimuth and dip; downhole surveys when available.",
        "Photographs can overlap and may show the same core in adjacent views. They are not independent geological samples.",
    ):
        top = paragraph(text, top)
    footer(1)
    document.showPage()
    for index, photo in enumerate(photos, start=2):
        document.setFillColor(ink)
        top = paragraph(f"{hole_id} | {photo['relative_path']}", height - 42, "Heading2")
        selected = [row for row in rows if row.photo_id == photo["photo_id"]]
        located = [row for row in selected if row.from_m is not None]
        label = (
            f"Recorded row bounds: {min(r.from_m for r in located):g} to {max(r.to_m for r in located):g} m; see row table for individual intervals."
            if located
            else "Depth: awaiting run/box record."
        )
        top = paragraph(label, top)
        top = paragraph(
            f"Camera timestamp: {photo['captured_at_camera'] or 'not recorded'} | {photo['width_px']} x {photo['height_px']} pixels",
            top,
        )
        document.drawImage(
            ImageReader(str(output / photo["preview"])),
            44,
            85,
            width=width - 88,
            height=max(top - 100, 100),
            preserveAspectRatio=True,
            anchor="c",
            mask="auto",
        )
        document.setFont("Helvetica", 7)
        document.drawString(44, 57, f"SHA-256: {photo['photo_id']}")
        footer(index)
        document.showPage()
    document.save()
    atomic_bytes(path, buffer.getvalue())
