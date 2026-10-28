"""The QGIS project of a terrain.process run: elevations, derivatives, hydrology, lineament draft.

Every raster is drawn with the shared scientific colour scheme from the unit its contract
records. Layers of the same quantity and unit share one stretch, so two elevation surfaces or
four hillshade illuminations compare directly. Local relief is the exception: each window
radius keeps its own stretch, because a 600 m window spans several times the relief of a
150 m one and a shared stretch would wash the small radius out.
"""

from __future__ import annotations

import json
import os
from collections import defaultdict
from pathlib import Path

import numpy as np
import rasterio
from pyproj import CRS

from mining_pipeline.core.spatial import vector_io
from mining_pipeline.core.spatial.raster_writers import read_physical
from mining_pipeline.products import color_ramps, qgis_project

PROJECT = "Terrain_Processing.qgz"

STRUCTURE = "Structure - lineament draft (hypothesis, not mapped)"
HYDROLOGY = "Hydrology"
RELIEF = "Hillshade and local relief"
DERIVATIVES = "Terrain derivatives"
ELEVATION = "Elevation"
COMPARISON = "Elevation comparisons"
#: Tree order, top first: what a reader looks for before the surfaces it is read against.
GROUP_ORDER = (STRUCTURE, HYDROLOGY, RELIEF, DERIVATIVES, ELEVATION, COMPARISON)

_RASTER_GROUPS = {
    "hillshade_intensity": RELIEF,
    "local_relief": RELIEF,
    "slope_angle": DERIVATIVES,
    "aspect_angle": DERIVATIVES,
    "profile_curvature": DERIVATIVES,
    "plan_curvature": DERIVATIVES,
    "topographic_position_index": DERIVATIVES,
    "terrain_ruggedness": DERIVATIVES,
    "terrain_roughness": DERIVATIVES,
    "elevation": ELEVATION,
    "elevation_difference": COMPARISON,
}
#: Vector quantity -> (group, symbol, visible on open). Geometry and layer come from the file.
_VECTORS = {
    "lineament_draft": (
        STRUCTURE,
        ("line", {"line_color": "190,30,45,255", "line_width": "0.45", "line_style": "dash"}),
        True,
    ),
    "drainage": (HYDROLOGY, ("line", {"line_color": "31,120,180,255", "line_width": "0.35"}), True),
    "watersheds": (
        HYDROLOGY,
        ("fill", {"style": "no", "outline_color": "70,70,70,255", "outline_width": "0.3"}),
        False,
    ),
    "contours": (
        HYDROLOGY,
        ("line", {"line_color": "140,110,80,200", "line_width": "0.15"}),
        False,
    ),
}
#: Cells read per raster to set its stretch; the stretch is a display choice, not a statistic.
_SAMPLE_EDGE = 1024


def _unit(record: dict) -> str:
    contract = record.get("contract")
    if not contract:
        return "unrecorded"
    quantities = json.loads(Path(contract).read_text(encoding="utf-8")).get("quantities") or [{}]
    return str(quantities[0].get("unit") or "unrecorded")


def _sample(path: Path) -> np.ndarray:
    """Physical values (stored value times the band's scale plus its offset), as QGIS draws
    them: GEDTM30 stores decimetres with a 0.1 scale, so its raw values would stretch ten times
    too high beside a source stored in metres."""

    with rasterio.open(path) as raster:
        step = max(1, max(raster.width, raster.height) // _SAMPLE_EDGE)
        values = read_physical(
            raster, 1, out_shape=(max(1, raster.height // step), max(1, raster.width // step))
        )
    finite = np.asarray(values.compressed(), dtype="float64")
    return finite[np.isfinite(finite)]


def _stretch_key(record: dict, unit: str) -> tuple[str, ...]:
    if record["quantity"] == "local_relief":
        return (record["quantity"], unit, record["name"].rpartition(":")[2])
    return (record["quantity"], unit)


def write_project(
    products: list[dict],
    output_dir: Path,
    *,
    target_epsg: int,
    title: str,
    default_source: str | None = None,
) -> dict:
    """Write ``Terrain_Processing.qgz`` next to the products and describe each layer's styling.

    ``products`` are the records of ``Terrain_Processing.json``; their paths must lie under
    ``output_dir`` so the project refers to them relatively and moves with the run.
    """
    output_dir = Path(output_dir).resolve()
    path = output_dir / PROJECT
    if path.exists():
        raise ValueError("terrain QGIS project already exists")
    rasters, vectors = [], []
    for record in products:
        source = Path(record["path"]).resolve()
        if not source.is_relative_to(output_dir):
            raise ValueError(f"terrain product lies outside the run output: {source}")
        relative = Path(os.path.relpath(source, output_dir)).as_posix()
        if record["quantity"] in _VECTORS:
            vectors.append((record, relative))
        elif record["quantity"] in _RASTER_GROUPS:
            unit = _unit(record)
            rasters.append((record, relative, unit, _sample(source)))
        else:
            raise ValueError(f"no terrain display is declared for {record['quantity']!r}")

    pooled: dict[tuple[str, ...], list[np.ndarray]] = defaultdict(list)
    for record, _, unit, values in rasters:
        pooled[_stretch_key(record, unit)].append(values)
    hillshades = [
        record["name"] for record, *_ in rasters if record["quantity"] == "hillshade_intensity"
    ]
    preferred = [
        name for name in hillshades if default_source and name.startswith(f"{default_source}:")
    ]
    shown_hillshade = next(
        (name for name in preferred or hillshades if name.endswith("hillshade_315")),
        (preferred or hillshades or [None])[0],
    )

    entries: list[tuple[str, qgis_project.QgzLayer]] = []
    styles = []
    for record, relative, unit, _values in rasters:
        style_policy = color_ramps.quantity_style(record["quantity"], unit=unit)
        values = pooled[_stretch_key(record, unit)]
        scale = color_ramps.resolve_scale(style_policy, values[0], comparison_values=values[1:])
        raster_style = (
            qgis_project.gray_style(scale.minimum, scale.maximum)
            if style_policy.ramp == "hillshade"
            else qgis_project.style_from_scale(scale)
        )
        group = _RASTER_GROUPS[record["quantity"]]
        visible = record["name"] == shown_hillshade
        name = f"{record['name'].replace(':', ' / ')} [{unit}]"
        entries.append(
            (
                group,
                qgis_project.QgzLayer(
                    name=name,
                    source=relative,
                    geometry="Raster",
                    provider="gdal",
                    group=group,
                    visible=visible,
                    read_only=True,
                    raster_style=raster_style,
                ),
            )
        )
        styles.append(
            {
                "name": record["name"],
                "path": relative,
                "group": group,
                "visible": visible,
                "scale": scale.as_dict(),
            }
        )
    for record, relative in vectors:
        group, symbol, visible = _VECTORS[record["quantity"]]
        source = output_dir / relative
        names = vector_io.layer_names(source)
        if len(names) != 1:
            raise ValueError(f"terrain vector product must hold one layer: {source} has {names}")
        info = vector_io.layer_info(source, names[0])
        geometry = info.flat_geometry_type or ""
        if geometry not in qgis_project.GEOMETRY_ATTR or geometry == "None":
            raise ValueError(f"terrain vector product has no drawable geometry: {source}")
        layer_name = names[0]
        entries.append(
            (
                group,
                qgis_project.QgzLayer(
                    name=record["name"].replace(":", " / "),
                    source=f"{relative}|layername={layer_name}",
                    geometry=geometry,
                    group=group,
                    symbol=symbol,
                    visible=visible,
                    read_only=True,
                    epsg=CRS.from_user_input(info.crs).to_epsg() if info.crs else None,
                    crs_unknown=info.crs is None,
                ),
            )
        )
        styles.append(
            {
                "name": record["name"],
                "path": relative,
                "group": group,
                "visible": visible,
                "scale": None,
            }
        )

    layers = [layer for _, layer in sorted(entries, key=lambda item: GROUP_ORDER.index(item[0]))]
    extent = None
    elevations = [
        Path(output_dir / relative)
        for record, relative, *_ in rasters
        if record["quantity"] == "elevation"
    ]
    if elevations:
        with rasterio.open(elevations[0]) as raster:
            extent = qgis_project.QgzExtent(*raster.bounds, crs_wkt=raster.crs.to_wkt())
    qgis_project.write_layered_qgz(
        path, epsg=target_epsg, title=title, layers=layers, initial_extent=extent
    )
    return {
        "project": str(path),
        "layer_count": len(layers),
        "visible": [entry["name"] for entry in styles if entry["visible"]],
        "layers": styles,
    }
