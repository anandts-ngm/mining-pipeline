"""Printable collar, trajectory and evidence summary for an executed drill search."""

from __future__ import annotations

import textwrap

from PIL import Image

from mining_pipeline.products import pdf_map


def pxrf_scoring_description(metadata):
    """Describe the policy that produced the recorded search, including legacy runs."""
    policy = metadata.get("scoring_policy", {})
    included = policy.get("pxrf_contributes", metadata.get("integrated_evidence"))
    if included is True:
        pxrf_weight = float(policy.get("pxrf_weight", 10))
        lab_weight = float(policy.get("laboratory_weight", 20))
        stations = int(policy.get("station_saturation_count", 3))
        return (
            f"pXRF can contribute up to {pxrf_weight:g} surface-chemistry utility points from "
            f"anomalous eligible stations, saturating at {stations} stations. Laboratory evidence "
            f"can contribute up to {lab_weight:g} points; the larger method contribution is used, "
            "so the methods are not added as independent confirmations. Station counts alone do "
            "not establish a contribution; the recorded surface contribution combines these methods. "
            "This heuristic is not calibrated to grade or discovery probability."
        )
    if included is False:
        return "pXRF is screening context and does not enter the score for this search."
    return (
        "The pXRF scoring policy was not recorded for this search; sample counts do not establish "
        "whether pXRF entered the score."
    )


def surface_chemistry_description(row):
    value = getattr(row, "surface_contribution", None)
    if value is None:
        return "Surface-chemistry contribution was not recorded in the collar table."
    return (
        f"Recorded surface-chemistry utility contribution: {value:g}. "
        "This combined method contribution is not an assay prediction."
    )


def write_report(output, *, holes, metadata, images):
    pages = []

    def text(x, y, value, size=11):
        return f"0.08 0.16 0.21 rg BT /F1 {size} Tf {x} {y} Td ({pdf_map._escape_text(str(value))}) Tj ET"

    def header(title):
        return [text(40, 553, title, 20), text(40, 529, metadata["project"], 11)]

    def paragraphs(
        commands,
        values,
        y,
        *,
        width=118,
        size=11,
        paginate=False,
        continuation_title="Ranking and evidence | continued",
    ):
        for value in values:
            for line in textwrap.wrap(str(value), width=width):
                if paginate and y < 50:
                    pages.append(pdf_map.PdfPage("\n".join(commands)))
                    commands[:] = header(continuation_title)
                    y = 500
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
            f"{int((holes.local_pxrf_samples > 0).sum())} of {len(holes)} have pXRF field-screening samples within that radius.",
            pxrf_scoring_description(metadata),
            "Reserves are alternatives to reconsider after the initial holes. Inspect Drill_Programme.qgz or Drill_Programme_3D.html for the spatial evidence and model-support limits.",
        ],
        y - 18,
        paginate=True,
    )
    pages.append(pdf_map.PdfPage("\n".join(commands)))
    for row, filename in zip(holes.itertuples(), images, strict=True):
        commands = header(
            f"{row.drill_hole_id} | {row.stage.title()} | {row.planned_depth_m:.0f} m"
        )
        y = paragraphs(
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
                surface_chemistry_description(row),
            ],
            504,
            size=10,
            paginate=True,
            continuation_title=f"{row.drill_hole_id} | Evidence continued",
        )
        maximum_height = 267
        if y < 330:
            pages.append(pdf_map.PdfPage("\n".join(commands)))
            commands = header(f"{row.drill_hole_id} | Model profile")
            maximum_height = 425
        picture = Image.open(output / filename).convert("RGB")
        height = min(maximum_height, 750 * picture.height / picture.width)
        width = height * picture.width / picture.height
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
