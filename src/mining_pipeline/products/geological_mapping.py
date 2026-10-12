"""Consistent geological map legends, interactive overlays and stratigraphic report pages."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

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
