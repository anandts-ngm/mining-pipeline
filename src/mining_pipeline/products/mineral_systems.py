"""The QGIS project of a mineral-system mapping run: one group per system, its map and its
candidate areas, the mineral-group maps behind them, and the silica trends; and the class
colours its sheets and the 3-D view draw the maps in."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from mining_pipeline.products import qgis_project

PROJECT = "Mineral_Systems.qgz"
#: Number of a system's groups anomalous, from none to six, on the muted family of the
#: geological legends (core/geology/geology_legend.py): an ordinal class, not a measured value.
SUPPORT_COLOURS = ("#eeeade", "#efc345", "#ed9b45", "#cc6048", "#bd3b59", "#94234e", "#5e1a3a")
GROUP_COLOURS = {0: ("observed, not anomalous", "#eeeade"), 1: ("anomalous", "#bd3b59")}
#: Cells no indicator observes (a map's 255).
UNOBSERVED = "#c9c9c9"
#: A mineral-group map's classes as (colour, opacity, label).
GROUP_CLASSES = {
    0: (GROUP_COLOURS[0][1], 1.0, GROUP_COLOURS[0][0]),
    1: (GROUP_COLOURS[1][1], 1.0, GROUP_COLOURS[1][0]),
    255: (UNOBSERVED, 1.0, "no indicator"),
}
#: One distinct colour per deposit system for the best-match ranking (RGB without alpha).
SYSTEM_COLOURS = {
    "porphyry": ("porphyry", "204,96,72"),
    "epithermal": ("epithermal", "239,195,69"),
    "skarn": ("skarn", "101,182,172"),
    "vms": ("VMS", "33,77,114"),
    "bif": ("iron formation", "148,35,78"),
    "greisen": ("greisen", "178,119,186"),
}


def system_classes(groups: int, minimum: int) -> dict[int, tuple[str, float, str]]:
    """A system map's classes as (colour, opacity, label): each count of its ``groups``
    anomalous, those short of the system's ``minimum`` faint so the candidate areas carry the
    map, and the cells no indicator observes."""

    classes = {
        k: (
            SUPPORT_COLOURS[min(k, len(SUPPORT_COLOURS) - 1)],
            0.9 if k >= minimum else 0.3,
            f"{k} of {groups} groups anomalous",
        )
        for k in range(1, groups + 1)
    }
    classes[255] = (UNOBSERVED, 0.6, "no indicator observes any group")
    return classes


def class_rgba(values, classes: dict[int, tuple[str, float, str]], inside) -> np.ndarray:
    """A class raster as an RGBA image (0-255): each listed class in its colour and opacity,
    every other cell and every cell outside the area (``inside`` false) clear."""

    from mining_pipeline.products.color_ramps import hex_to_rgb

    values = np.asarray(values)
    image = np.zeros((*values.shape, 4), dtype=np.uint8)
    for code, (colour, opacity, _label) in classes.items():
        image[(values == code) & inside] = [
            *(round(255 * channel) for channel in hex_to_rgb(colour)),
            round(255 * opacity),
        ]
    return image


def write_project(summary: dict, output: Path, *, title: str, epsg: int, extent) -> Path:
    """Write ``Mineral_Systems.qgz`` beside the rasters and layers ``summary`` lists."""

    output = Path(output)
    package = output / summary["package"]
    layers: list[qgis_project.QgzLayer] = []
    styles = {}
    systems = [r for r in summary["rasters"] if r["kind"] == "system"]
    for record in systems:
        name, label = record["name"], record["label"]
        heading = f"Mineral systems / {label}"
        categories = tuple(
            (
                k,
                f"{k} of {record['groups']} groups anomalous",
                SUPPORT_COLOURS[min(k, len(SUPPORT_COLOURS) - 1)],
            )
            for k in range(record["groups"] + 1)
        )
        layers.append(
            qgis_project.QgzLayer(
                name=f"{label}: groups anomalous",
                source=record["path"],
                geometry="Raster",
                provider="gdal",
                epsg=epsg,
                group=heading,
                visible=name == "porphyry",
                raster_style=qgis_project.RasterStyle(
                    kind="paletted", categories=categories, opacity=0.85
                ),
            )
        )
        layer = f"{name}_candidates"
        if summary["systems"][name]["candidates"]:
            renderer = qgis_project.single_symbol_qml(
                ("fill", {"style": "no", "outline_color": "94,35,78,255", "outline_width": "0.6"}),
                geometry_type=2,
            )
            styles[layer] = renderer
            layers.append(
                qgis_project.QgzLayer(
                    name=f"{label}: candidate areas (at least {record['minimum_groups']} groups)",
                    source=f"{package.name}|layername={layer}",
                    geometry="Polygon",
                    epsg=epsg,
                    group=heading,
                    visible=name == "porphyry",
                    renderer_qml=renderer,
                    map_tip='[% "candidate_id" %]: [% "groups_anomalous" %] ([% round("area_ha", 1) %] ha)',
                )
            )
    if summary.get("assemblage_zones"):
        categories = [
            (
                name,
                f"most like {label}",
                (
                    "fill",
                    {
                        "color": colour + ",150",
                        "outline_color": colour + ",255",
                        "outline_width": "0.4",
                    },
                ),
            )
            for name, (label, colour) in SYSTEM_COLOURS.items()
        ]
        renderer = qgis_project.categorized_qml("most_like", categories, geometry_type=2)
        styles["assemblage_ranking"] = renderer
        layers.append(
            qgis_project.QgzLayer(
                name="Surface assemblage most like (ranking, not a classification)",
                source=f"{package.name}|layername=assemblage_ranking",
                geometry="Polygon",
                epsg=epsg,
                group="Deposit-type ranking",
                visible=True,
                renderer_qml=renderer,
                map_tip='[% "zone_id" %]: most like [% "most_like" %] ([% "most_like_share" %]), '
                'then [% "runner_up" %] ([% "runner_up_share" %]); shared: [% "shared_groups" %]',
            )
        )
    if summary.get("silica_trends"):
        for layer, label, symbol, geometry_type, geometry in (
            (
                "silica_trends",
                "Elongate silica anomalies",
                (
                    "fill",
                    {
                        "color": "189,59,89,90",
                        "outline_color": "189,59,89,255",
                        "outline_width": "0.4",
                    },
                ),
                2,
                "Polygon",
            ),
            (
                "silica_trend_axes",
                "Silica trend axes",
                ("line", {"line_color": "94,26,58,255", "line_width": "0.6"}),
                1,
                "LineString",
            ),
        ):
            renderer = qgis_project.single_symbol_qml(symbol, geometry_type=geometry_type)
            styles[layer] = renderer
            layers.append(
                qgis_project.QgzLayer(
                    name=label,
                    source=f"{package.name}|layername={layer}",
                    geometry=geometry,
                    epsg=epsg,
                    group="Quartz veins and silicification",
                    visible=True,
                    renderer_qml=renderer,
                )
            )
    for record in (r for r in summary["rasters"] if r["kind"] == "group"):
        categories = tuple((code, label, colour) for code, (label, colour) in GROUP_COLOURS.items())
        layers.append(
            qgis_project.QgzLayer(
                name=record["label"],
                source=record["path"],
                geometry="Raster",
                provider="gdal",
                epsg=epsg,
                group="Mineral groups",
                visible=False,
                raster_style=qgis_project.RasterStyle(
                    kind="paletted", categories=categories, opacity=0.85
                ),
            )
        )
    area = qgis_project.single_symbol_qml(
        ("fill", {"style": "no", "outline_color": "40,70,55,255", "outline_width": "0.5"}),
        geometry_type=2,
    )
    styles["area"] = area
    layers.append(
        qgis_project.QgzLayer(
            name="Area",
            source=f"{package.name}|layername=area",
            geometry="Polygon",
            epsg=epsg,
            renderer_qml=area,
        )
    )
    qgis_project.write_geopackage_styles(package, styles)
    path = output / PROJECT
    qgis_project.write_layered_qgz(
        path, title=title, epsg=epsg, layers=layers, initial_extent=qgis_project.QgzExtent(*extent)
    )
    return path
