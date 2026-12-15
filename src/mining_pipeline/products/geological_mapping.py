"""Consistent geological map legends and QGIS layers for the satellite geological mapping."""

from __future__ import annotations

from pathlib import Path

from mining_pipeline.core.geology.geology_legend import ALTERATION, LITHOLOGY, MINERALIZATION
from mining_pipeline.core.output_profile import OutputProfile
from mining_pipeline.products import qgis_project

UNIFIED_GROUP = "Unified geological map - all four themes"

LAYER_STYLES = {
    "field_geology_observation": ("Field geological observations", "Point", "#152d39"),
    "mapped_geological_trace": (
        "Mapped geological traces - supplied geometry",
        "LineString",
        "#94234e",
    ),
    "aster_structure": ("Structure - ASTER lineament hypotheses", "LineString", "#214d72"),
    "aster_spectral_coincidence": ("Coincident spectral responses", "Polygon", "#bd3b59"),
    "aster_alteration": ("Alteration - spectral groups", "Polygon", "#efc345"),
    "aster_tir_domains": ("TIR index domains - high radiance indices", "Polygon", "#ba9acb"),
    "geological_mapping": (
        "Integrated domains - TIR index base and evidence attributes",
        "Polygon",
        "#ddd8ca",
    ),
}
UNIFIED_LAYERS = tuple(key for key in LAYER_STYLES if key != "aster_tir_domains")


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
                raster_style=raster_style(item),
            )
        )
    qgis_project.write_layered_qgz(
        output / "Geological_Mapping.qgz",
        title=project,
        epsg=epsg,
        layers=layers,
        initial_extent=qgis_project.QgzExtent(*boundary.total_bounds),
    )


def raster_style(item) -> qgis_project.RasterStyle:
    """Composites keep their colours, bit flags their codes; a quantity is stretched over its
    recorded range, or over what the raster holds when no range was recorded."""

    if item.get("kind") == "rgb":
        return qgis_project.RasterStyle(kind="rgb")
    if item.get("units") == "bitfield":
        return qgis_project.gray_style(0.0, 255.0)
    if "minimum" in item and "maximum" in item:
        low, high = item["minimum"], item["maximum"]
    else:
        from mining_pipeline.core.spatial.raster_display import display_range

        low, high = display_range(Path(item["path"]))
    return qgis_project.pseudocolor_style(
        low,
        high,
        quantity="spectral_index",
        unit=str(item.get("units") or "unrecorded"),
        continuous_legend=True,
    )


def qgis_layers(package, frames, epsg):
    layers, styles = [], {}
    for key, (name, geometry, colour) in LAYER_STYLES.items():
        frame = frames.get(key)
        if frame is None or frame.empty:
            continue
        if geometry == "Polygon":
            legend = (
                LITHOLOGY
                if key in ("aster_tir_domains", "geological_mapping")
                else ALTERATION
                if key == "aster_alteration"
                else MINERALIZATION
            )
            column = "tir_domain_id" if key == "geological_mapping" else "class_id"
            # A class layer's polygons carry the label the mapping gave them, which the mapping's
            # settings can word otherwise than the shared legend (near_trace_origin).
            recorded = (
                dict(zip(frame[column], frame["interpretation"], strict=True))
                if column == "class_id" and "interpretation" in frame
                else {}
            )
            categories = []
            for code, (label, hex_colour) in legend.items():
                if code not in frame[column].unique():
                    continue
                label = recorded.get(code, label)
                fill = qgis_project.qgis_rgba(hex_colour, 200 / 255)
                categories.append(
                    (str(code), label, ("fill", {"color": fill, "outline_style": "no"}))
                )
            renderer = qgis_project.categorized_qml(column, categories, geometry_type=2)
        else:
            symbol = (
                ("line", {"line_color": qgis_project.qgis_rgba(colour), "line_width": "0.35"})
                if geometry == "LineString"
                else ("marker", {"color": qgis_project.qgis_rgba(colour), "size": "2"})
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
                visible=key != "aster_tir_domains",
                epsg=epsg,
            )
        )
    qgis_project.write_geopackage_styles(package, styles)
    return layers
