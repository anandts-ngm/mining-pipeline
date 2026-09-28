"""Printable collar, trajectory and evidence summary for an executed drill search."""

from __future__ import annotations

import textwrap

from PIL import Image

from mining_pipeline.products import pdf_map


def write_report(output, *, holes, metadata, images):
    pages = []

    def text(x, y, value, size=11):
        return f"0.08 0.16 0.21 rg BT /F1 {size} Tf {x} {y} Td ({pdf_map._escape_text(str(value))}) Tj ET"

    def header(title):
        return [text(40, 553, title, 20), text(40, 529, metadata["project"], 11)]

    def paragraphs(commands, values, y, *, width=118, size=11):
        for value in values:
            for line in textwrap.wrap(str(value), width=width):
                commands.append(text(40, y, line, size))
                y -= size + 4
            y -= 9
        return y

    commands = header("Ranked exploration drill proposal")
    y = paragraphs(
        commands,
        [
            f"{int((holes.stage == 'INITIAL').sum())} initial holes: {metadata['initial_metres']:.0f} m. "
            f"{int((holes.stage == 'RESERVE').sum())} reserves: {metadata['reserve_metres']:.0f} m.",
            f"Coordinates: EPSG:{metadata['epsg']}. Grid azimuth clockwise from north; negative dip below horizontal. "
            "Length is measured downhole, not vertical depth. Locations and elevations are proposed from the DEM and require survey set-out.",
        ],
        500,
    )
    positions = [40, 107, 183, 281, 394, 475, 550, 647, 740]
    columns = [
        "Hole",
        "Stage",
        "Easting m",
        "Northing m",
        "Grid az.",
        "Dip",
        "Length m",
        "Vert. m",
        "Core",
    ]
    for x, label in zip(positions, columns, strict=True):
        commands.append(text(x, y, label, 10))
    y -= 24
    for row in holes.itertuples():
        values = [
            row.drill_hole_id,
            row.stage.title(),
            f"{row.easting:.0f}",
            f"{row.northing:.0f}",
            f"{row.azimuth_deg:.0f}",
            f"{row.dip_deg:.0f}",
            f"{row.planned_depth_m:.0f}",
            f"{row.vertical_drop_m:.1f}",
            row.core_size,
        ]
        for x, value in zip(positions, values, strict=True):
            commands.append(text(x, y, value, 10))
        y -= 27
    paragraphs(
        commands,
        [
            "The ranking is relative exploration utility, not ore probability. Magnetic scalar and vector models count as one evidence family. Modelled intervals are geophysical responses, not assay intersections or true widths.",
            f"{int((holes.local_lab_samples == 0).sum())} of {len(holes)} proposed holes have no local laboratory sample within "
            f"{metadata['settings']['geochemistry_radius_m']:g} m. Distant geochemistry remains regional context. "
            f"{int((holes.local_pxrf_samples > 0).sum())} of {len(holes)} have pXRF field-screening samples within that radius; "
            "pXRF is support evidence and does not enter the score.",
            "Reserves are alternatives to reconsider after the initial holes. Inspect Drill_Programme.qgz or Drill_Programme_3D.html for the spatial evidence and model-support limits.",
        ],
        y - 18,
    )
    pages.append(pdf_map.PdfPage("\n".join(commands)))
    for row, filename in zip(holes.itertuples(), images, strict=True):
        commands = header(
            f"{row.drill_hole_id} | {row.stage.title()} | {row.planned_depth_m:.0f} m"
        )
        paragraphs(
            commands,
            [
                f"E {row.easting:.0f}, N {row.northing:.0f}; DEM RL {row.rl_m:.1f} m. "
                f"Longitude {row.longitude:.6f}, latitude {row.latitude:.6f}.",
                f"Grid azimuth {row.azimuth_deg:.1f}; true azimuth {row.azimuth_true_deg:.1f}; dip {row.dip_deg:.1f} degrees. "
                f"Vertical drop {row.vertical_drop_m:.1f} m. Rig {row.rig}; core {row.core_size}.",
                f"Primary model interval: {row.target_intercept_from_m:.0f}-{row.target_intercept_to_m:.0f} m downhole. "
                f"Inclination basis: {row.inclination_basis}.",
                row.target_rationale,
                f"Local laboratory samples: {row.local_lab_samples}. Local pXRF screening samples: {row.local_pxrf_samples} "
                f"({row.anomalous_pxrf_samples} above the pXRF field fence). Nearest analytical station: {row.nearest_sample_id}, "
                f"{row.nearest_sample_distance_m:.0f} m from the aim. Perturbation intersections: {row.perturbation_hits}/{row.perturbation_cases}; "
                f"minimum supported intersection {row.perturbation_min_intersection_m:.0f} m. This is not a probability.",
            ],
            504,
            size=10,
        )
        picture = Image.open(output / filename).convert("RGB")
        width, height = min(750, 267 * picture.width / picture.height), 267
        commands.append(f"q {width:.2f} 0 0 {height} {(842 - width) / 2:.2f} 38 cm /Profile Do Q")
        pages.append(
            pdf_map.PdfPage(
                "\n".join(commands),
                images={
                    "Profile": pdf_map.PdfImage(picture.width, picture.height, picture.tobytes())
                },
            )
        )
    if metadata.get("surface_context"):
        import pandas as pd

        from mining_pipeline.core.drilling.context import descriptions

        context = pd.DataFrame(metadata["surface_context"])
        for hole_id in holes.drill_hole_id:
            commands, y = header(f"{hole_id} | Mapped surface context"), 500
            y = paragraphs(
                commands,
                [
                    "Surface annotations at the horizontal drill aim; not a subsurface measurement or an extra independent score."
                ],
                y,
            )
            for note in descriptions(context, hole_id):
                needed = len(textwrap.wrap(note, width=118)) * 15 + 9
                if y - needed < 50:
                    pages.append(pdf_map.PdfPage("\n".join(commands)))
                    commands, y = header(f"{hole_id} | Surface context continued"), 500
                y = paragraphs(commands, [note], y)
            pages.append(pdf_map.PdfPage("\n".join(commands)))
    notes = [
        *metadata["limits"],
        *metadata["equipment"]["operational_limits"],
        "Trajectory tests change one factor at a time: collar +/-25 m, bearing +/-10 degrees, inclination +/-5 degrees. They do not estimate geological uncertainty or downhole deviation.",
        "Collar elevations, pad conditions, access, water and subsurface geology are not verified by this numerical search.",
        *[
            f"Excluded model: {item['model']}. {item['reason']}"
            for item in metadata.get("excluded_models", [])
        ],
    ]
    commands, y = header("Evidence and operational limits"), 500
    for note in notes:
        needed = len(textwrap.wrap(note, width=118)) * 15 + 9
        if y - needed < 50:
            pages.append(pdf_map.PdfPage("\n".join(commands)))
            commands, y = header("Evidence and operational limits | continued"), 500
        y = paragraphs(commands, [note], y)
    pages.append(pdf_map.PdfPage("\n".join(commands)))
    path = output / "Drill_Programme.pdf"
    pdf_map.write_pdf_document(path, pages, page_width=842, page_height=595)
    return path
