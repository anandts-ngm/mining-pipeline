"""The colours a mineral-system mapping is drawn in, and the files its package holds beside its
sheets.

The class colours and outline colours are shared by the package's sheets and its QGIS project,
so a cell or an outline is the same colour wherever it is drawn. The package's standard
outputs (``products.package_outputs``) are the GeoPackage of every vector the sheets draw, each
table carrying the style it is drawn in; the class rasters the sheets draw; the tables of the
numbers behind the sheets; and a QGIS project of them all, grouped and coloured as the sheets are.
The project also carries the satellite and ASTER layers the mapping was read from
(``evidence_rasters``), so a mapped assemblage can be checked against its scenes. The package
reads the mapping from its run (``read_run``) and computes no scientific quantity.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, cast

import numpy as np
from pydantic import BaseModel, ConfigDict

from mining_pipeline.core.datasets.run_folders import run_folder
from mining_pipeline.core.remote_sensing.mineral_systems import TIE
from mining_pipeline.products import (
    geology_map,
    map_sheets,
    package_outputs,
    qgis_project,
    sheet_package,
)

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
#: A zone whose best share several systems share is a tie, drawn in one neutral colour; the
#: tied systems are named in its ``most_like_systems``.
ZONE_COLOURS = {**SYSTEM_COLOURS, TIE: ("tie between systems", "128,128,128")}
#: The opacity a ranked zone is filled with.
ZONE_OPACITY = 0.8
CANDIDATE_COLOUR = "#1f2a5a"
TREND_COLOUR = "#5e1a3a"
DETAIL_COLOUR = "#1d5c3a"
#: Mapped structure layers take these colours and dash patterns in the order they are declared.
STRUCTURE_STYLES = (("#222222", None), ("#1f5aa6", None), ("#6b3fa0", (4, 2)), ("#7a5c00", (2, 2)))
#: A package raster's cells outside the mapped area. The run's own rasters write 255 both there
#: and where no indicator observes a cell; the package's keep 255 for the second alone, so QGIS
#: can draw it in grey as the sheets do and leave the ground beyond the area clear.
OUTSIDE = -1


#: The operation whose runs the package draws.
MAPPING = "interpretation.mineral-systems"


class PackageSpec(BaseModel):
    """The native specification of ``interpretation.mineral-systems-package``: the settings that
    serve the drawing alone. Everything the mapping decided (its area, systems, structures and
    the runs it read) is read from the mapping's run, not from here.

    ``terrain`` is the hillshade under the maps and ``detail_areas`` the areas drawn closer.
    ``archive_root`` is the root the package's Sources give archive paths from, and
    ``provenance`` the governance folders that say where on Drive each file came from.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    terrain: str | None = None
    detail_areas: tuple[sheet_package.AreaOutline, ...] = ()
    archive_root: str | None = None
    provenance: tuple[sheet_package.ProvenanceRegister, ...] = ()


@dataclass(frozen=True)
class MappingRun:
    """A finished mineral-system mapping as its package reads it: the run's scientific
    ``folder`` and ``run_id``, its ``summary`` (``Mineral_Systems.json``, which names the run's
    rasters and GeoPackage relative to the folder) and the ``area`` it mapped, in its CRS."""

    folder: Path
    run_id: str
    summary: dict[str, Any]
    area: Any


def read_run(folder: Path) -> MappingRun:
    """The mapping in ``folder``, the scientific folder of an ``interpretation.mineral-systems``
    run. The area is the one the mapping wrote into its GeoPackage, so the package draws the
    ground the mapping covered. Refused: a folder without the summary and a run of another
    operation (``run_folders.run_folder``)."""

    from mining_pipeline.core.remote_sensing.mineral_systems import SUMMARY_FILE
    from mining_pipeline.core.spatial.vector_io import read_layer_as_written, to_target_crs
    from mining_pipeline.strict_json import load_json

    folder, run_id = run_folder(Path(folder), MAPPING, SUMMARY_FILE)
    summary = cast(dict[str, Any], load_json(folder / SUMMARY_FILE, label="mineral systems"))
    if "minimum_native_pixels" not in summary:
        raise ValueError(
            f"the mapping of run {run_id} was made before zones were labelled only with systems "
            "that have a candidate area in them, ties reported and the chance test drawn from "
            "surrogates (mineral-system library 1.4.0); map it again before drawing it"
        )
    area = read_layer_as_written(folder / summary["package"], "area")
    return MappingRun(folder, run_id, summary, to_target_crs(area, int(summary["epsg"])))


def zone_counts(zones) -> dict[str, int]:
    """How many ranked zones each system is most like, a tied zone counting for each of the
    systems it ties."""

    from collections import Counter

    if zones is None:
        return {}
    return dict(
        Counter(name for names in zones["most_like_systems"] for name in str(names).split(", "))
    )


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


def map_classes(summary: dict[str, Any], record: dict[str, Any]):
    """The classes a raster of the run is drawn in: a system's by its groups and minimum, a
    mineral group's alike for every group."""

    if record["kind"] == "system":
        return system_classes(int(record["groups"]), int(record["minimum_groups"]))
    return GROUP_CLASSES


# ---- rasters ---------------------------------------------------------------------------------
def write_rasters(output: Path, records: Sequence[dict[str, Any]], folder: Path, inside):
    """Each class raster of the run (``records``, the summary's ``rasters``, relative to
    ``output``) in ``folder`` as ``<kind>_<name>.tif``: the run's classes inside the area
    (``inside``) and ``OUTSIDE``, no data, beyond it. Returns each record with its ``file``
    relative to ``folder``'s parent."""

    import rasterio
    from rasterio.io import MemoryFile

    from mining_pipeline.core.datasets.atomic import atomic_bytes

    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    written = []
    for record in records:
        with rasterio.open(Path(output) / record["path"]) as source:
            values = source.read(1)
            profile = {
                "driver": "GTiff", "width": source.width, "height": source.height, "count": 1,
                "dtype": "int16", "crs": source.crs, "transform": source.transform,
                "nodata": OUTSIDE, "compress": "deflate", "predictor": 2, "tiled": True,
                "blockxsize": 256, "blockysize": 256,
            }  # fmt: skip
            description = source.descriptions[0]
            classes = source.tags().get("classes", "")
        data = np.where(inside, values.astype(np.int16), OUTSIDE).astype(np.int16)
        with MemoryFile() as memory:
            with memory.open(**profile) as target:
                target.write(data, 1)
                if description:
                    target.set_band_description(1, description)
                target.update_tags(
                    classes=classes, outside_area=f"{OUTSIDE}, no data: outside the mapped area"
                )
            path = folder / f"{record['kind']}_{record['name']}.tif"
            atomic_bytes(path, memory.read())
        written.append(record | {"file": f"{folder.name}/{path.name}"})
    return written


# ---- layers ----------------------------------------------------------------------------------
def _rgba(colour: str) -> str:
    from mining_pipeline.products.color_ramps import hex_to_rgb

    red, green, blue = (round(255 * channel) for channel in hex_to_rgb(colour))
    return f"{red},{green},{blue},255"


def _family(frame) -> str:
    """Whether a layer holds points, lines or polygons (``Point``, ``Line``, ``Polygon``); a
    layer of no feature is styled as lines, as mapped structures are."""

    families = {qgis_project.GEOMETRY_ATTR.get(kind, kind) for kind in frame.geom_type.dropna()}
    return families.pop() if len(families) == 1 else "Line"


def _outline(colour: str, width: float, *, dash: bool = False, geometry: str = "Polygon") -> str:
    if geometry == "Line":
        return qgis_project.single_symbol_qml(
            qgis_project.line_symbol(_rgba(colour), width, dash=dash), geometry_type=1
        )
    return qgis_project.single_symbol_qml(
        qgis_project.polygon_outline(_rgba(colour), width, dash=dash), geometry_type=2
    )


#: Map tips of the layers whose features a reader reads one at a time.
#: The project group holding the mineral groups' maps.
GROUPS_TITLE = "Mineral groups"

MAP_TIPS = {
    "candidates": '[% "candidate_id" %]: [% "groups_anomalous" %] ([% round("area_ha", 1) %] ha)',
    "assemblage_ranking": '[% "zone_id" %]: most like [% "most_like_systems" %] '
    '([% "most_like_share" %]), then [% "runner_up" %] ([% "runner_up_share" %]); shared: '
    '[% "shared_groups" %]',
}


def layers(
    summary: dict[str, Any],
    frames: dict[str, Any],
    *,
    area,
    structures: Sequence[tuple[str, Sequence]] = (),
    details: Sequence[tuple[str, Any]] = (),
) -> list[package_outputs.Layer]:
    """Every vector the sheets draw as a GeoPackage table with the style it is drawn in:
    ``frames`` are the run's layers by name, ``area`` the mapped area, ``structures`` the mapped
    line layers (description, geometries) and ``details`` the areas drawn closer (name,
    geometry), all in the run's CRS. Listed top to bottom as the project draws them."""

    import geopandas as gpd

    crs = f"EPSG:{int(summary['epsg'])}"
    outline = gpd.GeoDataFrame(geometry=area.geometry.values, crs=area.crs)  # ty: ignore[no-matching-overload]
    found = [
        package_outputs.Layer(
            name="area", frame=outline, title="Licence boundary", group=package_outputs.OUTLINES,
            style=_outline(map_sheets.BOUNDARY_COLOUR, 0.5, dash=True),
        )
    ]  # fmt: skip
    if details:
        frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"name": [name for name, _ in details]},
            geometry=[geometry for _, geometry in details], crs=crs,
        )  # fmt: skip
        found.append(
            package_outputs.Layer(
                name="detail_areas", frame=frame, title="Detail areas", group=package_outputs.OUTLINES,
                style=_outline(DETAIL_COLOUR, 0.6),
            )
        )  # fmt: skip
    for index, ((description, geometries), (colour, dashes)) in enumerate(
        zip(structures, STRUCTURE_STYLES, strict=False), start=1
    ):
        frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"description": [description] * len(geometries)}, geometry=list(geometries), crs=crs
        )
        found.append(
            package_outputs.Layer(
                name=f"structures_{index}", frame=frame,
                title=description,
                group=geology_map.STRUCTURES_GROUP,
                style=_outline(colour, 0.3, dash=dashes is not None, geometry=_family(frame)),
            )
        )  # fmt: skip
    for name, title, style in (
        ("silica_trend_axes", "Silica trend axes", _outline(TREND_COLOUR, 0.5, geometry="Line")),
        ("silica_trends", "Elongate silica anomalies", _outline(TREND_COLOUR, 0.3)),
    ):
        if name in frames:
            found.append(
                package_outputs.Layer(
                    name=name, frame=frames[name], title=title,
                    group="Quartz veins and silicification", style=style, label="trend_id",
                    label_scale=package_outputs.AREA_LABEL_SCALE,
                )
            )  # fmt: skip
    if "assemblage_ranking" in frames:
        categories = [
            (
                name,
                f"most like {label}",
                qgis_project.polygon_fill(
                    f"{colour},{round(255 * ZONE_OPACITY)}", f"{colour},255", 0.2
                ),
            )
            for name, (label, colour) in ZONE_COLOURS.items()
        ]
        found.append(
            package_outputs.Layer(
                name="assemblage_ranking", frame=frames["assemblage_ranking"],
                title="Surface assemblage most like", group="Deposit-type ranking",
                style=qgis_project.categorized_qml("most_like", categories, geometry_type=2),
                label="zone_id", label_scale=package_outputs.AREA_LABEL_SCALE,
            )
        )  # fmt: skip
    for name, item in summary["systems"].items():
        table = f"{name}_candidates"
        if table in frames:
            found.append(
                package_outputs.Layer(
                    name=table, frame=frames[table],
                    title=f"Candidate areas (at least {_groups(item['minimum_groups'])})",
                    group=item["label"], style=_outline(CANDIDATE_COLOUR, 0.4), visible=False,
                    label="candidate_id", label_scale=package_outputs.AREA_LABEL_SCALE,
                )
            )  # fmt: skip
    return [
        replace(
            layer,
            tip=MAP_TIPS.get("candidates" if layer.name.endswith("_candidates") else layer.name),
        )
        for layer in found
    ]


# ---- tables ----------------------------------------------------------------------------------
def _attributes(frame) -> Any:
    """A layer's attributes with the point each sheet labels it at."""

    centre = frame.geometry.representative_point()
    return frame.drop(columns="geometry").assign(
        centre_easting=centre.x.round(1), centre_northing=centre.y.round(1)
    )


def tables(
    summary: dict[str, Any], frames: dict[str, Any], *, details: Sequence[tuple[str, Any]] = ()
) -> list[package_outputs.Table]:
    """The numbers behind the sheets: the systems, the area each count of groups covers, the
    mineral groups, the indicators, the candidate areas, the ranked zones, the silica trends,
    the mapped structures against the silica and what each detail area holds."""

    import pandas as pd

    cell_ha = summary["grid"]["resolution_m"] ** 2 / 10000.0
    zones = frames.get("assemblage_ranking")
    most = zone_counts(zones)
    systems, by_count, candidates = [], [], []
    for name, item in summary["systems"].items():
        frame = frames.get(f"{name}_candidates")
        chance = item.get("coverage") or {}
        systems.append(
            {
                "system": name, "label": item["label"], "groups": ", ".join(item["groups"]),
                "minimum_groups": item["minimum_groups"], "candidates": item["candidates"],
                "candidate_ha": round(float(frame["area_ha"].sum()), 2) if frame is not None else 0.0,
                "zones_most_like": int(most.get(name, 0)),
                "area_observed_fraction": item["area_observed_fraction"],
                "groups_not_observed": ", ".join(item["groups_not_observed"]),
                "coverage": chance.get("coverage"),
                "coverage_null_median": chance.get("null_median"),
                "coverage_null_p95": chance.get("null_p95"),
                "coverage_over_chance": chance.get("coverage_over_chance"),
                "coverage_null_percentile": chance.get("null_percentile"),
                "coverage_p_value": chance.get("p_value"),
                "coverage_p_value_adjusted": chance.get("p_value_adjusted"),
            }
        )  # fmt: skip
        by_count += [
            {"system": name, "groups_anomalous": int(count), "area_ha": area}
            for count, area in item["area_ha_by_groups_anomalous"].items()
        ]
        if frame is not None:
            candidates.append(_attributes(frame))
    groups = [
        {
            "group": name, "label": item["label"], "observed_fraction": item["observed_fraction"],
            "anomalous_cells": item["anomalous_cells"],
            "anomalous_ha": round(item["anomalous_cells"] * cell_ha, 2),
            "anomalous_fraction": item.get("anomalous_fraction"),
        }
        for name, item in summary["groups"].items()
    ]  # fmt: skip
    indicators = pd.DataFrame(summary["indicators"]).drop(columns="sources", errors="ignore")
    if "also_responds_to" in indicators:
        indicators["also_responds_to"] = indicators["also_responds_to"].map(", ".join)
    found = [
        package_outputs.Table("systems", pd.DataFrame(systems)),
        package_outputs.Table("system_area_by_groups_anomalous", pd.DataFrame(by_count)),
        package_outputs.Table("groups", pd.DataFrame(groups)),
        package_outputs.Table("indicators", indicators),
        package_outputs.Table(
            "candidates",
            pd.concat(candidates, ignore_index=True) if candidates else pd.DataFrame(),
        ),
    ]
    if zones is not None:
        found.append(package_outputs.Table("zones", _attributes(zones)))
    if "silica_trends" in frames:
        found.append(package_outputs.Table("silica_trends", _attributes(frames["silica_trends"])))
    if summary.get("structure_attribution"):
        found.append(
            package_outputs.Table(
                "structures_on_silica", pd.DataFrame(summary["structure_attribution"])
            )
        )
    if details:
        found.append(package_outputs.Table("detail_areas", _detail_rows(summary, frames, details)))
    return found


def _detail_rows(summary, frames, details) -> Any:
    """What each detail area's sheet lists: the ranked zones within it and the candidate areas
    and silica trends that reach it."""

    import pandas as pd

    rows = []
    for area, geometry in details:
        zones = frames.get("assemblage_ranking")
        if zones is not None:
            rows += [
                {"detail_area": area, "layer": "assemblage_ranking", "feature": row.zone_id,
                 "system": row.most_like_systems}
                for row in zones[zones.intersects(geometry)].itertuples()
            ]  # fmt: skip
        for name in summary["systems"]:
            frame = frames.get(f"{name}_candidates")
            if frame is not None:
                rows += [
                    {"detail_area": area, "layer": f"{name}_candidates",
                     "feature": row.candidate_id, "system": name}
                    for row in frame[frame.intersects(geometry)].itertuples()
                ]  # fmt: skip
        trends = frames.get("silica_trends")
        if trends is not None:
            rows += [
                {"detail_area": area, "layer": "silica_trends", "feature": row.trend_id,
                 "system": "quartz_veins"}
                for row in trends[trends.intersects(geometry)].itertuples()
            ]  # fmt: skip
    return pd.DataFrame(rows, columns=["detail_area", "layer", "feature", "system"])


# ---- project ---------------------------------------------------------------------------------
def project_rasters(summary: dict[str, Any], rasters: Sequence[dict[str, Any]]):
    """The class rasters as the package's project lists them: each system's in a group named
    for it (where its candidate areas also sit), the mineral groups' in one group.

    A QGIS paletted renderer draws all its classes at one opacity, so a map whose classes the
    sheets draw at several (a system's cells short of its minimum are faint) is listed once per
    opacity over the same file.
    """

    found: list[package_outputs.Raster] = []
    for record in rasters:
        group = (
            summary["systems"][record["name"]]["label"]
            if record["kind"] == "system"
            else GROUPS_TITLE
        )
        found += _class_rasters(record, map_classes(summary, record), group=group)
    return found


def project_groups(summary: dict[str, Any], vectors: Sequence[package_outputs.Layer]):
    """The project's groups from the top: the vectors' own, then each system's (its candidate
    areas above its map), then the mineral groups."""

    candidates = {f"{name}_candidates" for name in summary["systems"]}
    return [
        *dict.fromkeys(layer.group for layer in vectors if layer.name not in candidates),
        *(item["label"] for item in summary["systems"].values()),
        GROUPS_TITLE,
    ]


def _class_rasters(record, classes, *, group: str) -> list[package_outputs.Raster]:
    """One class raster as project layers, one per opacity its classes are drawn at, the
    highest classes first."""

    parts: dict[float, list[tuple[int, str, str]]] = {}
    for code, (colour, opacity, label) in sorted(classes.items()):
        parts.setdefault(opacity, []).append((code, label, colour))
    found = []
    for opacity, categories in sorted(parts.items(), key=lambda part: _order(part[1])):
        codes = [code for code, _, _ in categories]
        name = record["label"] if len(parts) == 1 else f"{record['label']}: {_span(codes, record)}"
        style = qgis_project.RasterStyle(
            kind="paletted", categories=tuple(categories), opacity=opacity
        )
        found.append(package_outputs.Raster(record["file"], name, group, style))
    return found


def _order(categories) -> tuple[bool, int]:
    """The counted classes first, highest first; the cells no indicator observes last."""

    codes = [code for code, _, _ in categories]
    return (255 in codes, -max(codes))


def _groups(count: int) -> str:
    return f"{count} group{'' if count == 1 else 's'}"


def _span(codes: list[int], record) -> str:
    if codes == [255]:
        return "no indicator observes any group"
    low, high = min(codes), max(codes)
    counted = f"{low}" if low == high else f"{low} to {high}"
    return f"{counted} of {record['groups']} groups anomalous"


# ---- evidence ------------------------------------------------------------------------------
#: The project group of the satellite and ASTER layers the mapping read; each scene is a group
#: inside it, below the mineral groups.
EVIDENCE_TITLE = "Satellite evidence"
#: A ``remote-sensing.process`` run's layers the package carries, by the purpose the run gave
#: them: the geological evidence, the surface measurements and the optical context. Its masks and
#: uncertainty grids judge the run's own quality and stay with it.
_SATELLITE_PURPOSES = ("geological_support", "surface_measurement", "optical_context")
#: An ASTER ``interpretation.geological-mapping`` run's product groups the package carries: the
#: spectral indicators and the colour composites. The calibrated bands they are computed from
#: and the quality layers stay with the run.
_ASTER_GROUPS = ("ASTER spectral indicators", "ASTER composites")


def evidence_rasters(
    folder: Path, *, satellite_run: Path | None = None, geology_run: Path | None = None
) -> tuple[list[package_outputs.Raster], list[str]]:
    """The satellite and ASTER layers the mapping was read from, placed under
    ``folder/rasters/evidence/<scene>/`` (hard links where the volume allows, so they cost no
    space) and listed for the package's project, styled as their own runs style them, with the
    groups they sit in. They open hidden: the package opens on its maps, and the evidence is
    there to switch to.
    """

    from mining_pipeline.core.datasets.files import adopt_file
    from mining_pipeline.products import geological_mapping

    found: list[package_outputs.Raster] = []
    groups: list[str] = []

    def place(source: Path, scene: str) -> str:
        relative = f"rasters/evidence/{scene}/{source.name}"
        adopt_file(source, folder / relative)
        group = f"{EVIDENCE_TITLE}: {scene}"
        if group not in groups:
            groups.append(group)
        return relative

    if satellite_run is not None:
        from mining_pipeline.products.satellite import LAYER_STYLES, layer_style

        run = Path(satellite_run)
        record = json.loads((run / LAYER_STYLES).read_text(encoding="utf-8"))
        for layer in record.get("layers", []):
            if layer.get("purpose") not in _SATELLITE_PURPOSES:
                continue
            style = layer_style(layer)
            if style is None:
                continue
            scene = str(layer["scene_id"])
            title = f"{scene}: {str(layer['name']).replace('_', ' ')}"
            found.append(
                package_outputs.Raster(
                    place(run / layer["path"], scene), title, f"{EVIDENCE_TITLE}: {scene}", style
                )
            )
    if geology_run is not None:
        for record_path in sorted(Path(geology_run).glob("*/spectral/ASTER_Processing.json")):
            scene = record_path.parent.parent.name
            record = json.loads(record_path.read_text(encoding="utf-8"))
            for item in record["products"]:
                if item.get("group") not in _ASTER_GROUPS:
                    continue
                source = record_path.parent / item["path"]
                style = geological_mapping.raster_style({**item, "path": str(source)})
                found.append(
                    package_outputs.Raster(
                        place(source, scene),
                        f"{scene}: {item['name']}",
                        f"{EVIDENCE_TITLE}: {scene}",
                        style,
                    )
                )
    return found, groups
