"""Raster previews and a field atlas for IP reconnaissance evidence and alternatives."""

from __future__ import annotations

import base64
import io
from pathlib import Path

import numpy as np
import rasterio
from PIL import Image
from rasterio.enums import ColorInterp, Resampling

from mining_pipeline.products import color_ramps, pdf_map


def raster_preview(item, *, maximum_size=1600):
    with rasterio.open(item["path"]) as ds:
        scale = min(1.0, maximum_size / max(ds.width, ds.height))
        if item.get("kind") == "rgb":
            shape = (max(1, round(ds.height * scale)), max(1, round(ds.width * scale)))
            rgb = ds.read(
                indexes=(1, 2, 3),
                out_shape=(3, *shape),
                masked=True,
                resampling=Resampling.nearest,
            )
            valid = ~np.any(np.ma.getmaskarray(rgb), axis=0)
            alpha = valid.astype("uint8") * 255
            if ColorInterp.alpha in ds.colorinterp:
                source_alpha = ds.read(
                    ds.colorinterp.index(ColorInterp.alpha) + 1,
                    out_shape=shape,
                    resampling=Resampling.nearest,
                )
                alpha = np.minimum(alpha, source_alpha)
            return Image.fromarray(np.dstack((rgb.filled(0).transpose(1, 2, 0), alpha))), tuple(
                ds.bounds
            )
        a = ds.read(
            1,
            out_shape=(round(ds.height * scale), round(ds.width * scale)),
            masked=True,
            resampling=Resampling.nearest,
        )
        valid = ~np.ma.getmaskarray(a) & np.isfinite(a.filled(np.nan))
        norm = np.nan_to_num(
            (a.filled(np.nan) - item["minimum"]) / (item["maximum"] - item["minimum"])
        )
        ramp = item.get("ramp", "diverging" if item["units"] == "degrees" else "spectral")
        pixels = color_ramps.lut(ramp)[np.clip(norm * 255, 0, 255).astype("uint8")]
        rgba = np.dstack((pixels, valid.astype("uint8") * 255))
        return Image.fromarray(rgba), tuple(ds.bounds)


def previews(evidence):
    result = []
    for item in evidence["rasters"]:
        if item["group"] == "ASTER calibrated bands":
            continue
        image, bounds = raster_preview(item)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG", optimize=True)
        result.append(
            {
                "name": item["name"],
                "bounds": bounds,
                "uri": "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode(),
                "minimum": item["minimum"],
                "maximum": item["maximum"],
                "units": item["units"],
                "kind": item.get("kind", "pseudocolor"),
                "legend": item.get("legend"),
            }
        )
    return result


def write_atlas(output, evidence, *, boundary, targets, samples, magnetic, metadata):
    from mining_pipeline.products.ip_plan import _map, _paragraph, _text

    output = Path(output)
    lines = evidence["frames"].get("consolidated_ip_line")
    pages = []
    summary = evidence["metadata"].get("consolidated", {})
    commands = [_text(48, 552, metadata["project"] + " | Evidence and multi-target IP lines", 20)]
    y = 518
    notes = [
        f"Alternative reconnaissance: {summary.get('line_count', 0)} straight lines, {summary.get('line_km', 0):.2f} km, {summary.get('targets_crossed', 0)} targets and {summary.get('components_crossed', 0)} disconnected target components crossed.",
        summary.get("method", ""),
        summary.get("role", ""),
        "Purple lines maximise crossings of existing supported target areas. The full red/blue grid remains in the main report and QGIS. ASTER polygons annotate spectral context without adding unvalidated scores to the target ranking.",
        "Coordinates are EPSG:"
        + str(metadata["epsg"])
        + ". Line and electrode CSVs include WGS84 coordinates. All lines are planned, not acquired.",
        evidence["metadata"].get("tilt", {}).get("notes", ""),
    ]
    for note in notes:
        chunk = _paragraph(note, 48, y, width=120, size=11)
        commands += chunk
        y -= len(chunk) * 15 + 14
    pages.append(pdf_map.PdfPage("\n".join(commands)))
    if lines is not None:
        commands = [_text(48, 552, "Straight reconnaissance traverses | all supported areas", 20)]
        commands += _map(
            boundary,
            targets[targets.selected],
            samples,
            lines,
            magnetic,
            bounds=boundary.total_bounds,
            bottom=95,
            height=410,
        )
        commands += _paragraph(
            "Each line crosses real target polygons. Pairwise alignments and orthogonal regression are candidates in a greedy coverage search; this is not an ordinary northing-on-easting fit or a guaranteed global optimum.",
            48,
            60,
            width=130,
            size=9,
        )
        pages.append(pdf_map.PdfPage("\n".join(commands)))
    for item in evidence["rasters"]:
        if item["group"] not in (
            "ASTER spectral indicators",
            "Magnetic derivatives",
            "ASTER composites",
        ):
            continue
        image, bounds = raster_preview(item)
        arr = np.asarray(image)
        frame = pdf_map.map_frame(
            boundary.total_bounds, map_left=48, map_bottom=110, map_width=746, map_height=370
        )
        commands = [
            _text(48, 552, item["name"], 19),
            _text(
                48,
                526,
                f"{item['pixel_m']:g} m pixels | {item['units']} | {item.get('formula', '')}",
                11,
            ),
        ]
        commands += list(frame.open_commands()) + frame.image_commands("Raster", *bounds)
        commands += ["0.08 0.2 0.12 RG 1 w"] + frame.geometry_commands(
            boundary.geometry.union_all()
        )
        if lines is not None:
            commands += ["0.55 0.05 0.65 RG 1 w"]
            for geom in lines.geometry:
                commands += frame.geometry_commands(geom)
        commands += frame.close_commands()
        ramp = "diverging" if item["units"] == "degrees" else "spectral"
        if item.get("kind") == "rgb":
            commands += _paragraph(
                "False-colour display: separate 2-98 percentile stretches. Colours are not mineral classes.",
                48,
                81,
                width=45,
                size=9,
            )
        else:
            for i, rgb in enumerate(color_ramps.sample_colours(ramp, 80)):
                commands.append(f"{rgb[0]} {rgb[1]} {rgb[2]} rg {48 + i * 3} 78 3 10 re f")
            commands += [
                _text(48, 61, f"{item['minimum']:.3g}", 9),
                _text(270, 61, f"{item['maximum']:.3g}", 9),
            ]
        commands += _paragraph(
            "Purple: alternative IP lines. Blank: outside coverage or screened pixels. Spectral responses are reconnaissance indicators; they do not confirm alteration minerals or ore.",
            330,
            81,
            width=72,
            size=9,
        )
        pages.append(
            pdf_map.PdfPage(
                "\n".join(commands),
                images={
                    "Raster": pdf_map.PdfImage(
                        image.width, image.height, arr[:, :, :3].tobytes(), arr[:, :, 3].tobytes()
                    )
                },
            )
        )
    if lines is not None:
        for start in range(0, len(lines), 22):
            commands = [_text(48, 552, "Consolidated IP coordinate register | grid metres", 20)]
            columns = [
                (48, "Line"),
                (128, "Start E"),
                (220, "Start N"),
                (321, "End E"),
                (413, "End N"),
                (514, "Length m"),
                (600, "Azimuth"),
                (670, "Areas / targets"),
            ]
            commands += [_text(x, 516, label, 10) for x, label in columns]
            for i, row in enumerate(lines.iloc[start : start + 22].itertuples()):
                values = [
                    row.line_id,
                    f"{row.start_easting:.1f}",
                    f"{row.start_northing:.1f}",
                    f"{row.end_easting:.1f}",
                    f"{row.end_northing:.1f}",
                    f"{row.length_m:.0f}",
                    f"{row.grid_azimuth_deg:.1f}",
                    f"{row.distinct_ground_areas} / {row.target_count}",
                ]
                commands += [
                    _text(x, 490 - i * 17, value, 9)
                    for (x, _), value in zip(columns, values, strict=True)
                ]
            commands += _paragraph(
                "Areas are distinct spatial footprints; targets are named hypotheses which may overlap. See IP_Consolidated_Coverage.csv for each component intersection and IP_Consolidated_Electrodes.csv for station coordinates. Long lines require roll-along acquisition.",
                48,
                73,
                width=125,
                size=9,
            )
            pages.append(pdf_map.PdfPage("\n".join(commands)))
    scene = evidence["metadata"].get("aster", {})
    commands = [_text(48, 552, "ASTER processing and interpretation limits", 20)]
    y = 515
    for note in [
        f"Acquisition: {scene.get('acquisition_date', 'unknown')}. Source SHA256: {scene.get('source_sha256', '')}",
        *scene.get("notes", []),
        *(r["title"] + " - " + r["url"] for r in scene.get("references", [])),
    ]:
        chunk = _paragraph(note, 48, y, width=126, size=9)
        if y - len(chunk) * 13 < 55:
            pages.append(pdf_map.PdfPage("\n".join(commands)))
            commands = [_text(48, 552, "ASTER methods and references", 20)]
            y = 515
            chunk = _paragraph(note, 48, y, width=126, size=9)
        commands += chunk
        y -= len(chunk) * 13 + 13
    pages.append(pdf_map.PdfPage("\n".join(commands)))
    from mining_pipeline.products.geological_mapping import report_pages

    pages.extend(report_pages(evidence, boundary))
    numbered = [
        pdf_map.PdfPage(
            p.content + "\n" + _text(740, 22, f"{i + 1} / {len(pages)}", 8), images=p.images
        )
        for i, p in enumerate(pages)
    ]
    return pdf_map.write_pdf_document(
        output / "IP_Evidence_And_Consolidated_Lines.pdf", numbered, page_width=842, page_height=595
    )
