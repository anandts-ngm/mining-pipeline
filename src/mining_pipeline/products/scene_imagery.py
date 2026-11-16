"""A licence's remote sensing as draped images and outlines in its 3-D view, coloured as its runs
colour it.

A ``remote-sensing.process`` run records how each of its layers is drawn
(``Satellite_Layer_Styles.json``, the record its QGIS project is styled from). The view drapes
every layer the run shows: a colour composite on the run's own band limits, a quantity between
the run's common physical limits on the palette the shared colour standard now gives it, and
provider classes in the run's class colours. An ``interpretation.mineral-systems`` run's system
maps and mineral-group maps are draped in the colours its package draws them in
(``mineral_systems.system_classes`` and ``GROUP_CLASSES``), and its candidate areas and silica
trend axes are outlines on the ground. An ``interpretation.geochemical-zonation`` run's proximity
index and mapped P50 surfaces are draped in the colours of the geochemistry package's zonation
section. Nothing is recomputed.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.products import color_ramps, mineral_systems, satellite
from mining_pipeline.products.scene_compose import ground_image, outline_rings

__all__ = [
    "SATELLITE_STYLES",
    "class_legend",
    "mineral_system_drapes",
    "mineral_system_overlays",
    "natural_colour_drape",
    "satellite_drapes",
    "zonation_drapes",
]

SATELLITE_STYLES = satellite.LAYER_STYLES
MINERAL_SYSTEMS = "Mineral_Systems.json"
CANDIDATE_COLOUR = "#1f2a5a"
TREND_COLOUR = "#5e1a3a"


def class_legend(classes: dict[int, tuple[str, float, str]], *, note: str = "") -> dict[str, Any]:
    """The page's legend of a class image: one swatch per class, with its opacity."""

    return {
        "kind": "classes",
        "classes": [
            {"label": label, "colour": colour, "opacity": float(opacity)}
            for colour, opacity, label in classes.values()
        ],
        "version": color_ramps.STYLE_VERSION,
        "note": note,
    }


def _extent(bounds) -> list[float]:
    return [float(bounds.left), float(bounds.bottom), float(bounds.right), float(bounds.top)]


def satellite_drapes(run: Path, label: str, epsg: int) -> list[dict]:
    """Every layer a ``remote-sensing.process`` run shows (``visible`` in its style record), as
    draped images in the view's ``epsg``. Cells the run masked are clear."""

    from mining_pipeline.products.licence_scene import legend

    run = Path(run)
    record = json.loads((run / SATELLITE_STYLES).read_text(encoding="utf-8"))
    drapes = []
    for layer in record.get("layers", []):
        if not layer.get("visible"):
            continue
        path = run / layer["path"]
        values, extent = _read_in(path, list(layer["bands"]), epsg)
        name = str(layer["name"]).replace("_", " ")
        categorical = bool(layer.get("categories")) and not (
            len(values) == 3 and layer.get("band_limits")
        )
        if len(values) == 3 and layer.get("band_limits"):
            image, legend_record = _composite(values, layer)
        elif categorical:
            classes = {
                int(code): (str(colour), 1.0, str(text))
                for code, text, colour in layer["categories"]
            }
            image = mineral_systems.class_rgba(values[0], classes, np.isfinite(values[0]))
            legend_record = class_legend(classes, note=f"{path.name}: {layer['rendering']}.")
        elif layer.get("scale"):
            scale = color_ramps.resolve_scale(
                color_ramps.quantity_style(layer["quantity"], unit=layer["unit"]),
                values[0],
                limits=(layer["scale"]["minimum"], layer["scale"]["maximum"]),
            )
            image = color_ramps.colourize(values[0], scale)
            legend_record = legend(
                scale, note=f"{path.name}, between the run's common limits for the quantity."
            )
        else:
            continue
        drapes.append(
            {
                "name": f"{layer['scene_id']}: {name}",
                "group": f"Satellite ({label})",
                "extent": extent,
                **ground_image(image, extent, classes=categorical),
                "role": str(layer.get("purpose") or "observation"),
                "legend": legend_record,
                "visible_default": False,
            }
        )
    return drapes


#: The natural-colour drape's display: surface reflectance from 0 to ``NATURAL_COLOUR_MAXIMUM``
#: mapped onto the display range and sRGB-encoded (IEC 61966-2-1), the same for the red, green
#: and blue bands, so the colours stay as the eye sees the ground. A stretch per band, as the
#: run's composites take, would shift the hues.
NATURAL_COLOUR_MAXIMUM = 0.3


def natural_colour_drape(
    run: Path, label: str, epsg: int, within=None, terrain: Path | None = None
) -> dict | None:
    """A Sentinel-2 L2A natural-colour image (bands B4, B3 and B2) of a ``remote-sensing.process``
    run as a ground image, from the scene whose usable-pixel mask is clearest of cloud and shadow
    over ``within`` (the licence; the whole scene where none is given), the later scene where two
    are as clear; clear where any band holds no value, hidden when the page opens. ``None`` where
    the run holds no Sentinel-2 natural-colour layer. Its ``selection`` records each scene's
    usable share and the one drawn. With ``terrain`` (the view's elevation raster) it also
    carries ``relief_shaded``, the same image shaded by the terrain (:func:`relief_shaded`)."""

    import rasterio
    from rasterio.features import geometry_mask

    run = Path(run)
    layers = json.loads((run / SATELLITE_STYLES).read_text(encoding="utf-8")).get("layers", [])
    scenes = []
    for layer in layers:
        scene = str(layer.get("scene_id") or "")
        if layer.get("name") != "NaturalRGB" or not scene.startswith("S2"):
            continue
        mask = next(
            (
                run / other["path"]
                for other in layers
                if other.get("scene_id") == scene and other.get("name") == "UsablePixelMask"
            ),
            None,
        )
        share = None
        if mask is not None and mask.is_file():
            with rasterio.open(mask) as dataset:
                usable = dataset.read(1, masked=True)
                counted = ~np.ma.getmaskarray(usable)
                if within is not None:
                    shapes = within.to_crs(dataset.crs.to_wkt()).geometry
                    counted &= ~geometry_mask(
                        [shape for shape in shapes if shape is not None],
                        out_shape=usable.shape,
                        transform=dataset.transform,
                    )
                share = float((usable.filled(0)[counted] == 1).mean()) if counted.any() else None
        scenes.append((scene, layer, share))
    if not scenes:
        return None
    scene, layer, share = max(
        scenes, key=lambda item: (item[2] if item[2] is not None else -1.0, item[0])
    )
    path = run / layer["path"]
    values, extent = _read_in(path, [1, 2, 3], epsg)
    linear = np.clip(np.nan_to_num(values / NATURAL_COLOUR_MAXIMUM), 0.0, 1.0)
    valid = np.isfinite(values).all(axis=0)
    date = _scene_date(scene)
    note = (
        f"{path.name}: Sentinel-2 L2A surface reflectance, bands B4, B3 and B2, each shown from 0 "
        f"to {NATURAL_COLOUR_MAXIMUM:g} with the same sRGB gamma, so the colours stay natural."
    )
    legend = {
        "minimum": 0.0,
        "maximum": NATURAL_COLOUR_MAXIMUM,
        "units": "reflectance",
        "normalization": "gamma",
        "note": note,
    }
    drape = {
        "name": f"Sentinel-2 natural colour, {date}",
        "group": f"Satellite ({label})",
        "extent": extent,
        **ground_image(_srgb_image(linear, valid), extent),
        "role": "optical_context",
        "legend": legend,
        "visible_default": False,
        "selection": {
            "scene": scene,
            "file": str(layer["path"]),
            "usable_share": {item[0]: item[2] for item in scenes},
            "basis": "the scene whose usable-pixel mask (cloud and shadow screened) is clearest "
            + ("over the licence" if within is not None else "over the scene"),
        },
    }
    if terrain is not None:
        shade = relief_shaded(terrain, extent, epsg, linear.shape[1:])
        drape["relief_shaded"] = {
            "name": f"Sentinel-2 natural colour shaded by the terrain, {date}",
            "group": f"Satellite ({label})",
            "extent": extent,
            **ground_image(_srgb_image(np.clip(linear * shade, 0.0, 1.0), valid), extent),
            "role": "optical_context",
            "shaded_by_terrain": True,
            "legend": {
                **legend,
                "note": f"{path.name}: Sentinel-2 L2A surface reflectance, bands B4, B3 and B2, "
                f"each shown from 0 to {NATURAL_COLOUR_MAXIMUM:g} with the same sRGB gamma and "
                f"multiplied by the relief shading of {Path(terrain).name} (sun 315/45), the "
                "light each cell receives over the light flat ground receives, so the ground "
                "keeps its relief.",
            },
            "visible_default": False,
        }
    return drape


def relief_shaded(terrain: Path, extent, epsg: int, shape: tuple[int, int]) -> np.ndarray:
    """What an image of ``shape`` over ``extent`` is multiplied by to shade it by the terrain:
    the light the packages' hillshade (sun 315/45, ``map_sheets.hillshade``) gives each cell over
    the light it gives flat ground. A Lambertian surface reflects in proportion to that light, so
    flat ground keeps its colour, a slope facing the sun brightens and one facing away darkens; it
    is a display of relief, not a correction of the reflectance. One where the terrain holds no
    value."""

    from mining_pipeline.products import map_sheets

    height, width = shape
    west, south, east, north = extent
    light = map_sheets.frame_hillshade(terrain, (west, east, south, north), epsg, pixels=width)
    if light is None:
        return np.ones(shape)
    if light.shape != (height, width):
        rows = np.minimum((np.arange(height) + 0.5) * light.shape[0] // height, light.shape[0] - 1)
        light = light[rows.astype(int)]
    flat = float(map_sheets.hillshade(np.zeros((3, 3)), 1.0)[1, 1])
    return np.where(np.isfinite(light), light / flat, 1.0)


def _srgb_image(linear: np.ndarray, valid: np.ndarray) -> np.ndarray:
    """Three bands of linear display values (0 to 1) as an sRGB image (IEC 61966-2-1), clear
    where ``valid`` is not."""

    encoded = np.where(
        linear <= 0.0031308, 12.92 * linear, 1.055 * np.power(linear, 1 / 2.4) - 0.055
    )
    image = np.zeros((*linear.shape[1:], 4), dtype=np.uint8)
    image[..., :3] = np.round(255 * np.moveaxis(encoded, 0, -1))
    image[..., 3] = np.where(valid, 255, 0)
    return image


def _scene_date(scene: str) -> str:
    """The acquisition date in a Sentinel-2 scene id (``S2_L2A_20261004T043231_T46TGR``)."""

    import re

    found = re.search(r"_(\d{4})(\d{2})(\d{2})T\d{6}", scene)
    return "-".join(found.groups()) if found else scene


def _read_in(path: Path, bands: list[int], epsg: int) -> tuple[np.ndarray, list[float]]:
    """A raster's ``bands`` in ``epsg``, north row first, with masked cells NaN, and its extent.

    A raster stored in another CRS (EMIT's latitude-longitude grid) is warped cell for cell by
    nearest neighbour: a provider class code or a value is moved, never blended with its
    neighbours into one the run did not hold.
    """

    import rasterio
    from rasterio.enums import Resampling
    from rasterio.transform import array_bounds
    from rasterio.warp import calculate_default_transform, reproject

    with rasterio.open(path) as dataset:
        if dataset.crs is not None and dataset.crs.to_epsg() == int(epsg):
            values = dataset.read(bands, masked=True).astype(float).filled(np.nan)
            return values, _extent(dataset.bounds)
        crs = f"EPSG:{int(epsg)}"
        transform, width, height = calculate_default_transform(
            dataset.crs, crs, dataset.width, dataset.height, *dataset.bounds
        )
        values = np.full((len(bands), height, width), np.nan, dtype="float32")
        for position, band in enumerate(bands):
            reproject(
                source=rasterio.band(dataset, band),
                destination=values[position],
                src_nodata=dataset.nodata,
                dst_transform=transform,
                dst_crs=crs,
                dst_nodata=np.nan,
                resampling=Resampling.nearest,
            )
    west, south, east, north = array_bounds(height, width, transform)
    return values.astype(float), [float(west), float(south), float(east), float(north)]


def _composite(values: np.ndarray, layer: dict) -> tuple[np.ndarray, dict]:
    """A three-band composite stretched band by band between the run's limits, clear where any
    band is masked."""

    image = np.zeros((*values.shape[1:], 4), dtype=np.uint8)
    for index, (low, high) in enumerate(layer["band_limits"]):
        scaled = (values[index] - float(low)) / (float(high) - float(low))
        image[..., index] = np.round(255 * np.clip(np.nan_to_num(scaled), 0.0, 1.0))
    image[..., 3] = np.where(np.isfinite(values).all(axis=0), 255, 0)
    limits = ", ".join(f"{low:.3g}-{high:.3g}" for low, high in layer["band_limits"])
    return image, {
        "kind": "rgb",
        "bands": [str(band) for band in layer["bands"]],
        "note": f"{layer['rendering']}; each band stretched between the run's limits ({limits}).",
    }


def mineral_system_drapes(run: Path, label: str) -> list[dict]:
    """An ``interpretation.mineral-systems`` run's system maps (how many groups of each
    system's assemblage are anomalous) and mineral-group maps, as its package draws them."""

    import geopandas as gpd
    import rasterio
    from rasterio.features import geometry_mask

    run = Path(run)
    summary = json.loads((run / MINERAL_SYSTEMS).read_text(encoding="utf-8"))
    area = gpd.read_file(run / summary["package"], layer="area")
    shapes = [geometry for geometry in area.geometry if geometry is not None]
    drapes = []
    for record in summary["rasters"]:
        with rasterio.open(run / record["path"]) as dataset:
            values = dataset.read(1)
            bounds = dataset.bounds
            inside = geometry_mask(
                shapes,
                out_shape=(dataset.height, dataset.width),
                transform=dataset.transform,
                invert=True,
            )
        if record["kind"] == "system":
            item = summary["systems"][record["name"]]
            classes = mineral_systems.system_classes(
                int(record["groups"]), int(record["minimum_groups"])
            )
            name = f"{item['label']}: groups of its assemblage anomalous"
            note = (
                f"Cells short of the system's minimum of {record['minimum_groups']} groups are "
                "faint; a group is anomalous above its own percentile inside the area."
            )
        else:
            classes = mineral_systems.GROUP_CLASSES
            name = str(record["label"])
            note = "A group is anomalous above its own percentile inside the area."
        drapes.append(
            {
                "name": name,
                "group": f"Mineral systems ({label})",
                "extent": _extent(bounds),
                **ground_image(
                    mineral_systems.class_rgba(values, classes, inside),
                    _extent(bounds),
                    classes=True,
                ),
                "role": "interpretation",
                "legend": class_legend(classes, note=note),
                "visible_default": False,
            }
        )
    return drapes


#: The ground cell a geological map is rasterised at for its drape: 0.5 m, the resolution of a
#: 1:1,000 map by Tobler's rule (the smallest feature a map shows is its scale's denominator over
#: 1,000 in metres, and its resolution half of that; Tobler 1987), the most detailed scale
#: geology is mapped at, so a map's line work is drawn as finely as it was mapped.
GEOLOGY_DRAPE_CELL_M = 0.5
#: The most pixels along a geological drape's longer side: 4,096, a texture side every WebGL
#: device in use accepts (the standard itself guarantees only 64, and the viewer shrinks an image
#: a device cannot take). A licence-wide map is drawn at its extent over 4,096 (2.7 m over
#: Nudengiin Khar's 11 km map, finer than the 15 m a 1:30,000 map resolves) and takes at most
#: 85 MiB of graphics memory with its mipmaps.
GEOLOGY_DRAPE_PIXELS = 4096


def geology_cell(west: float, south: float, east: float, north: float) -> float:
    """The ground cell of a geological drape over the given extent: ``GEOLOGY_DRAPE_CELL_M``,
    coarsened where the image would exceed ``GEOLOGY_DRAPE_PIXELS`` along its longer side."""

    return max(GEOLOGY_DRAPE_CELL_M, max(east - west, north - south) / GEOLOGY_DRAPE_PIXELS)


def geology_drapes(items, base: Path, epsg: int, extent) -> list[dict]:
    """Each geological map ``items`` declare (``geology_map.GeologyMap``, paths beside ``base``)
    inside the view's ``extent`` (west, south, east, north) as a class image at the ground cell
    of :func:`geology_cell`, every unit in the colour the packages fill it with and the ground
    beyond its polygons clear, with the units' legend and, for a map declared for one of the
    areas, that ``area``."""

    from rasterio.features import rasterize
    from rasterio.transform import from_bounds

    from mining_pipeline.products.geology_map import GROUP, UNIT, read_all

    drapes = []
    for layer in read_all(items, base, epsg):
        west, south, east, north = layer.units.total_bounds
        west, south = max(west, extent[0]), max(south, extent[1])
        east, north = min(east, extent[2]), min(north, extent[3])
        if east <= west or north <= south:
            continue
        cell = geology_cell(west, south, east, north)
        width = max(1, min(GEOLOGY_DRAPE_PIXELS, round((east - west) / cell)))
        height = max(1, min(GEOLOGY_DRAPE_PIXELS, round((north - south) / cell)))
        codes = {unit: index for index, unit in enumerate(sorted(layer.colours), start=1)}
        values = rasterize(
            ((shape, codes[unit]) for shape, unit in zip(layer.units.geometry, layer.units[UNIT], strict=True)),
            out_shape=(height, width), transform=from_bounds(west, south, east, north, width, height),
            fill=0, dtype="int32",
        )  # fmt: skip
        classes = {code: (layer.colours[unit], 1.0, unit) for unit, code in codes.items()}
        drapes.append(
            {
                "name": f"Geology: {layer.title}",
                "group": GROUP,
                "extent": [float(west), float(south), float(east), float(north)],
                **ground_image(
                    mineral_systems.class_rgba(values, classes, values > 0),
                    (west, south, east, north),
                    classes=True,
                ),
                "role": "interpretation",
                "legend": class_legend(classes, note="Units as the map delivers them."),
                "visible_default": False,
                **({"area": layer.area} if layer.area else {}),
            }
        )
    return drapes


def zonation_drapes(run: Path, label: str) -> list[dict]:
    """An ``interpretation.geochemical-zonation`` run's proximity index of each population and
    each mapped quantity's P50 (or exceedance probability), as draped images coloured as the
    geochemistry package draws them; unmapped cells are clear."""

    from mining_pipeline.products import zonation_sheets
    from mining_pipeline.products.geochemistry_zonation import read_zonation_run
    from mining_pipeline.products.licence_scene import legend

    zonation = read_zonation_run(Path(run))
    layers = [
        (
            f"{population.label}: proximity index",
            population,
            population.index,
            zonation_sheets.index_scale(population),
            "Mean signed normal score of the ratios with a declared proximal side; positive "
            "reads proximal.",
        )
        for population in zonation.indexed()
    ]
    for population, surface in zonation.mapped:
        quantity = surface.quantity
        if surface.method == "normal_score":
            values = surface.layers["p50"]
            scale = zonation_sheets.value_scale(quantity, surface, population.points)
            name, note = f"{quantity.label} P50", "The P50 of a sample at each cell."
        else:
            values = surface.layers["probability"]
            scale = color_ramps.resolve_scale(
                zonation_sheets.layer_style(quantity, "probability"), values
            )
            name = f"P({quantity.label} > {quantity.level_ppm:g} ppm)"
            note = "The probability of exceeding the level at each cell."
        layers.append((f"{population.label}: {name}", population, values, scale, note))
    drapes = []
    for name, population, values, scale, note in layers:
        west, east, south, north = zonation_sheets.grid_extent(population.xs, population.ys)
        drapes.append(
            {
                "name": name,
                "group": f"Geochemical zonation ({label})",
                "extent": [west, south, east, north],
                **ground_image(
                    color_ramps.colourize(np.flipud(values), scale), (west, south, east, north)
                ),
                "role": "interpretation",
                "legend": legend(scale, note=note),
                "visible_default": False,
            }
        )
    return drapes


def mineral_system_overlays(run: Path, label: str) -> list[dict]:
    """A mineral-systems run's candidate areas, one outline layer per system, and its silica
    trend axes, all off when the page opens."""

    import geopandas as gpd
    import pyogrio

    run = Path(run)
    summary = json.loads((run / MINERAL_SYSTEMS).read_text(encoding="utf-8"))
    package = run / summary["package"]
    held = {str(name) for name, _ in pyogrio.list_layers(package)}
    overlays = []
    for name, item in summary["systems"].items():
        layer = f"{name}_candidates"
        if layer not in held:
            continue
        frame = gpd.read_file(package, layer=layer)
        rings = [
            {
                "pts": [[float(x), float(y)] for x, y in ring],
                "cls": "candidate",
                "label": str(row.candidate_id),
                "title": f"{row.candidate_id}: {row.groups_anomalous} ({row.area_ha:.1f} ha)",
            }
            for row in frame.itertuples()
            for ring in outline_rings(row.geometry)
        ]
        if rings:
            overlays.append(
                _overlay(
                    f"{item['label']}: candidate areas ({label})",
                    f"at least {item['minimum_groups']} groups anomalous",
                    CANDIDATE_COLOUR,
                    rings,
                )
            )
    if "silica_trend_axes" in held:
        frame = gpd.read_file(package, layer="silica_trend_axes")
        rings = [
            {"pts": [[float(x), float(y)] for x, y in part.coords], "cls": "candidate"}
            for geometry in frame.geometry
            if geometry is not None
            for part in getattr(geometry, "geoms", [geometry])
        ]
        if rings:
            overlays.append(
                _overlay(f"Silica trend axes ({label})", "silica trend axis", TREND_COLOUR, rings)
            )
    return overlays


def _overlay(name: str, text: str, colour: str, rings: list[dict]) -> dict:
    return {
        "name": name,
        "title": name,
        "role": "interpretation",
        "classes": [
            {
                "key": "candidate",
                "label": text,
                "colour": list(color_ramps.hex_to_rgb(colour)),
                "count": len(rings),
            }
        ],
        "rings": rings,
        "visible_default": False,
    }
