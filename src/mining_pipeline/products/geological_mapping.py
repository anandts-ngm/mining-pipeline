"""Consistent geological map legends, interactive overlays and stratigraphic report pages."""

from __future__ import annotations

import json
import textwrap
from pathlib import Path

import numpy as np
import pandas as pd

from mining_pipeline.core.geology.geology_legend import ALTERATION, LITHOLOGY, MINERALIZATION
from mining_pipeline.core.output_profile import OutputProfile
from mining_pipeline.products import pdf_map, qgis_project
from mining_pipeline.products.raster_render import image_window

UNIFIED_GROUP = "Unified geological map - all four themes"

LAYER_STYLES = {
    "field_geology_observation": ("Field geological observations", "Point", "#152d39"),
    "mapped_geological_trace": (
        "Mapped geological traces - supplied geometry",
        "LineString",
        "#94234e",
    ),
    "aster_structure": ("Structure - ASTER lineament hypotheses", "LineString", "#214d72"),
    "aster_mineralization": ("Mineralization - spectral indicators", "Polygon", "#bd3b59"),
    "aster_alteration": ("Alteration - spectral groups", "Polygon", "#efc345"),
    "aster_lithology": ("Lithology - spectral domains", "Polygon", "#ba9acb"),
    "geological_mapping": (
        "Integrated domains - lithology base and evidence attributes",
        "Polygon",
        "#ddd8ca",
    ),
}
UNIFIED_LAYERS = tuple(key for key in LAYER_STYLES if key != "aster_lithology")


def write_delivery(
    output, evidence, *, boundary, project, epsg, output_profile=OutputProfile.ESSENTIALS
):
    output_profile = OutputProfile(output_profile)
    output = Path(output)
    package = output / "Geological_Mapping.gpkg"
    for name, frame in evidence["frames"].items():
        if not frame.empty:
            frame.to_file(package, layer=name, driver="GPKG")
    layers = qgis_layers(package, evidence["frames"], epsg)
    layers.append(
        qgis_project.QgzLayer(
            name="Licence boundary",
            source=f"{package.name}|layername=licence_boundary",
            geometry="Polygon",
            epsg=epsg,
            renderer_qml=qgis_project.single_symbol_qml(
                ("fill", {"style": "no", "outline_color": "40,70,55,255", "outline_width": "0.5"}),
                geometry_type=2,
            ),
        )
    )
    for item in evidence["rasters"] if output_profile == OutputProfile.TECHNICAL else ():
        layers.append(
            qgis_project.QgzLayer(
                name=item["name"],
                source=Path(item["path"]).relative_to(output).as_posix(),
                geometry="Raster",
                provider="gdal",
                epsg=epsg,
                group=item["group"],
                visible=False,
                raster_style=qgis_project.RasterStyle(kind="rgb")
                if item.get("kind") == "rgb"
                else qgis_project.pseudocolor_style(
                    item["minimum"], item["maximum"], ramp="spectral", continuous_legend=True
                ),
            )
        )
    qgis_project.write_layered_qgz(
        output / "Geological_Mapping.qgz",
        title=project,
        epsg=epsg,
        layers=layers,
        initial_extent=qgis_project.QgzExtent(*boundary.total_bounds),
    )
    pdf_map.write_pdf_document(
        output / "Geological_Mapping.pdf",
        report_pages(evidence, boundary),
        page_width=842,
        page_height=595,
    )


def qgis_layers(package, frames, epsg):
    layers, styles = [], {}
    for key, (name, geometry, colour) in LAYER_STYLES.items():
        frame = frames.get(key)
        if frame is None or frame.empty:
            continue
        rgb = ",".join(str(int(colour[i : i + 2], 16)) for i in (1, 3, 5))
        if geometry == "Polygon":
            legend = (
                LITHOLOGY
                if key in ("aster_lithology", "geological_mapping")
                else ALTERATION
                if key == "aster_alteration"
                else MINERALIZATION
            )
            column = "lithology_id" if key == "geological_mapping" else "class_id"
            categories = []
            for code, (label, hex_colour) in legend.items():
                if code not in frame[column].unique():
                    continue
                fill = ",".join(str(int(hex_colour[i : i + 2], 16)) for i in (1, 3, 5)) + ",200"
                categories.append(
                    (str(code), label, ("fill", {"color": fill, "outline_style": "no"}))
                )
            renderer = qgis_project.categorized_qml(column, categories, geometry_type=2)
        else:
            symbol = (
                ("line", {"line_color": rgb + ",255", "line_width": "0.35"})
                if geometry == "LineString"
                else ("marker", {"color": rgb + ",255", "size": "2"})
            )
            renderer = qgis_project.single_symbol_qml(
                symbol, geometry_type=1 if geometry == "LineString" else 0
            )
        styles[key] = renderer
        layers.append(
            qgis_project.QgzLayer(
                name=name,
                source=f"{package.name}|layername={key}",
                geometry=geometry,
                group=UNIFIED_GROUP if key in UNIFIED_LAYERS else "Geological comparison",
                renderer_qml=renderer,
                visible=key != "aster_lithology",
                epsg=epsg,
            )
        )
    qgis_project.write_geopackage_styles(package, styles)
    return layers


def interactive_layers(frames):
    layers = []
    # Background first, so structures and observations stay clickable above filled domains.
    for key, (name, geometry, colour) in reversed(LAYER_STYLES.items()):
        frame = frames.get(key)
        if frame is None or frame.empty:
            continue
        serial = frame.copy()
        serial.geometry = serial.geometry.simplify(10, preserve_topology=True)
        for column in serial.columns:
            if pd.api.types.is_datetime64_any_dtype(serial[column]):
                serial[column] = serial[column].astype(str)
        layers.append(
            {
                "id": key,
                "name": name,
                "geometry": geometry,
                "colour": colour,
                "visible": key != "aster_lithology",
                "unified": key in UNIFIED_LAYERS,
                "features": json.loads(serial.to_json(drop_id=True))["features"],
            }
        )
    return layers


def _text(x, y, value, size=10):
    return (
        f"0.08 0.13 0.18 rg BT /F1 {size} Tf {x} {y} Td ({pdf_map._escape_text(str(value))}) Tj ET"
    )


def _paragraph(value, x, y, *, width=110, size=10):
    return [
        _text(x, y - i * (size + 4), text, size)
        for i, text in enumerate(textwrap.wrap(str(value), width) or [""])
    ]


def _colour(hex_colour):
    return " ".join(f"{int(hex_colour[i : i + 2], 16) / 255:.3f}" for i in (1, 3, 5))


def _draw_vectors(frame, data, colour, *, fill=False, width=0.6):
    commands = [f"{_colour(colour)} RG {_colour(colour)} rg {width} w"]
    if data is not None:
        for geom in data.geometry:
            commands += frame.geometry_commands(geom, fill=fill)
    return commands


def report_pages(evidence, boundary):
    from mining_pipeline.products.ip_evidence import raster_preview

    metadata = evidence["metadata"].get("geological_mapping")
    if not metadata:
        return []
    frames = evidence["frames"]
    rasters = {
        item["name"]: item
        for item in evidence["rasters"]
        if item["group"] == "ASTER geological mapping"
    }
    pages = []
    for title, raster_name, legend, mode in [
        (
            "Lithology | surface-composition domains",
            "ASTER Lithology Domains",
            LITHOLOGY,
            "lithology",
        ),
        (
            "Alteration | relative spectral responses",
            "ASTER Alteration Groups",
            ALTERATION,
            "alteration",
        ),
        (
            "Mineralization | spectral and ground indicators",
            "ASTER Mineralization Indicators",
            MINERALIZATION,
            "mineralization",
        ),
        ("Structure | tonal edges and mapped traces", None, {}, "structure"),
        (
            "Unified geological interpretation | all four themes",
            "ASTER Lithology Domains",
            LITHOLOGY,
            "unified",
        ),
    ]:
        frame = pdf_map.map_frame(
            boundary.total_bounds, map_left=48, map_bottom=115, map_width=548, map_height=380
        )
        commands = [
            _text(48, 552, title, 19),
            _text(
                48,
                526,
                f"EPSG:{metadata['epsg']} | ASTER {evidence['metadata']['aster']['acquisition_date']} | reconnaissance interpretation",
                10,
            ),
        ]
        commands += frame.open_commands()
        images = {}
        if raster_name:
            image, bounds = raster_preview(rasters[raster_name])
            array = np.asarray(image)
            images["Geology"] = pdf_map.PdfImage(
                image.width, image.height, array[:, :, :3].tobytes(), array[:, :, 3].tobytes()
            )
            commands += frame.image_commands("Geology", *bounds)
        if mode == "unified":
            for key, categories in [
                ("aster_alteration", ALTERATION),
                ("aster_mineralization", MINERALIZATION),
            ]:
                data = frames[key]
                for code, (_, colour) in categories.items():
                    if code:
                        commands += _draw_vectors(
                            frame, data[data.class_id == code], colour, fill=False, width=0.65
                        )
        if mode in ("unified", "structure"):
            commands += _draw_vectors(frame, frames["aster_structure"], "#214d72")
            commands += _draw_vectors(frame, frames["mapped_geological_trace"], "#94234e")
        observations = frames["field_geology_observation"]
        commands += _draw_vectors(frame, observations, "#152d39", width=1.2)
        commands += _draw_vectors(frame, boundary, "#263e33", width=1.2)
        commands += frame.close_commands()
        y = 484
        for _, (label, colour) in legend.items():
            commands += [f"{_colour(colour)} rg 619 {y - 5} 12 12 re f"]
            rows = _paragraph(label, 640, y, width=25, size=9)
            commands += rows
            y -= len(rows) * 13 + 17
        for label, colour in [
            ("Field observations", "#152d39"),
            ("ASTER structural hypotheses", "#214d72"),
            ("Supplied mapped geological traces", "#94234e"),
        ]:
            if mode not in ("structure", "unified") and label != "Field observations":
                continue
            commands += [f"{_colour(colour)} rg 619 {y - 4} 12 4 re f"]
            rows = _paragraph(label, 640, y, width=25, size=9)
            commands += rows
            y -= len(rows) * 13 + 17
        if mode == "unified":
            commands += _paragraph(
                "Coloured outlines: alteration / mineralization indicators. Filled base: lithologic domains.",
                619,
                y,
                width=29,
                size=9,
            )
        note = {
            "lithology": f"TIR pixels: 90 m; median-filter support: {metadata['lithology_support_m']:g} m. Colours represent relative surface composition, not formations or ages. Local field rock names remain in polygon attributes.",
            "alteration": "30 m optical support. Ferric staining, hydroxyl and carbonate responses may reflect weathering or unaltered lithology. No high response does not establish the absence of alteration.",
            "mineralization": "90 m coincidence of two spectral groups; crimson adds proximity to a trace. Actual intersecting bedrock assay IDs and field observations are retained in attributes. This is not an ore or sulphide map.",
            "structure": f"{len(frames['aster_structure'])} ASTER traces and {len(frames['mapped_geological_trace'])} supplied mapped traces across the analysis buffer. Lineaments may be contacts, drainage or cultural edges; no fault displacement or dip is inferred.",
            "unified": "The unified polygon register combines lithology, alteration, mineralization indicators and intersecting structures / field / assay records. Related ASTER derivatives remain one remote-sensing evidence family.",
        }[mode]
        commands += _paragraph(note, 48, 80, width=128, size=10)
        pages.append(pdf_map.PdfPage("\n".join(commands), images=images))
    pages += stratigraphy_pages(metadata)
    commands = [_text(48, 552, "Geological evidence and interpretation limits", 20)]
    y = 516
    obs = frames["field_geology_observation"]
    rock_counts = obs.get("rock_type", pd.Series(dtype=str)).dropna().value_counts()
    rock_text = "; ".join(
        f"{name}: {count}" for name, count in rock_counts.items() if str(name).isascii()
    )
    notes = [
        f"Field observations: {len(obs)} retained after {metadata['observations']['duplicates']} resync duplicates removed. Recorded rock types (English labels): {rock_text}. Original field descriptions and all other labels are preserved in the GeoPackage.",
        *metadata["notes"],
        *(r["title"] + " - " + r["url"] for r in metadata["references"]),
    ]
    for note in notes:
        rows = _paragraph(note, 48, y, width=124, size=10)
        if y - len(rows) * 14 < 55:
            pages.append(pdf_map.PdfPage("\n".join(commands)))
            commands = [_text(48, 552, "Geological methods and references", 20)]
            y = 516
            rows = _paragraph(note, 48, y, width=124, size=10)
        commands += rows
        y -= len(rows) * 14 + 13
    pages.append(pdf_map.PdfPage("\n".join(commands)))
    return pages


def stratigraphy_pages(metadata):
    context = metadata["stratigraphy"]
    pages = []
    units = context.get("units", [])
    # Five rows per page keeps arbitrary project stratigraphies readable.
    for start in range(0, max(1, len(units)), 5):
        commands = [_text(48, 552, "Stratigraphy | source-based regional sequence", 20)]
        commands += _paragraph(
            "Youngest at top. Schematic only: no measured thickness, local contact geometry or ASTER-derived formation ages.",
            48,
            522,
            width=118,
            size=10,
        )
        y = 470
        for unit in units[start : start + 5]:
            commands += [f"{_colour(unit.get('colour', '#ddd8ca'))} rg 48 {y - 55} 215 68 re f"]
            commands += _paragraph(unit["age"], 60, y - 7, width=27, size=11)
            commands += _paragraph(unit["description"], 283, y, width=74, size=10)
            commands += [_text(283, y - 54, "Source: " + unit["source_id"], 8)]
            y -= 86
        if not units:
            commands += _paragraph(
                "No source-supported stratigraphic sequence was supplied. Spectral domains remain unordered and undated.",
                48,
                y,
                width=114,
                size=12,
            )
        pages.append(pdf_map.PdfPage("\n".join(commands)))
    commands = [_text(48, 552, "Stratigraphic source and undated relationships", 20)]
    y = 515
    for note in [
        context.get("undated_context", "No intrusive chronology supplied."),
        context.get("contact_status", "Contacts and thicknesses unknown."),
        context["spatial_assignment"],
        context["thickness_status"],
    ]:
        rows = _paragraph(note, 48, y, width=124, size=10)
        commands += rows
        y -= len(rows) * 14 + 14
    pages.append(pdf_map.PdfPage("\n".join(commands)))
    for source in context.get("sources", []):
        if not source.get("legend_window"):
            continue
        image = image_window(source["path"], source["legend_window"], maximum_size=(1600, 1100))
        commands = [_text(48, 552, "Stratigraphic source | original map legend", 20)]
        commands += _paragraph(
            source["description"] + " | source ID: " + source["id"], 48, 525, width=120, size=10
        )
        width = min(746, 435 * image.width / image.height)
        height = width * image.height / image.width
        commands += [f"q {width} 0 0 {height} 48 55 cm /Legend Do Q"]
        pages.append(
            pdf_map.PdfPage(
                "\n".join(commands),
                images={"Legend": pdf_map.PdfImage(image.width, image.height, image.tobytes())},
            )
        )
    return pages
