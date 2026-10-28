"""Where in an area the surface assemblages of declared mineral systems are best expressed.

Satellite indicators of surface mineral groups (ferric and ferrous iron, white mica, kaolinite,
alunite, jarosite, chlorite-epidote, carbonate, silica, mafic silicates) come from a sealed
``remote-sensing.process`` run and a sealed ASTER ``interpretation.geological-mapping`` run. Each
indicator is put on one grid over the area and counts as anomalous where its value lies in the
top of its own values inside the area. A mineral group is observed where any of its indicators
has a value and anomalous where any of them is anomalous; indicators of one group from different
sensors or dates are alternatives, never extra votes. A mineral system (porphyry, epithermal,
skarn, VMS, iron formation, greisen, quartz veins) is the set of groups its declared assemblage
holds, and its map counts, per cell, how many of them are anomalous.

The anomaly is relative to the area, so every area shows its relatively strongest responses: a
map says where in the area an assemblage is best expressed, never that a deposit exists. A drill
calculation reads a system's map only as a tested source whose reliability it fits on drilled
holes (``core.remote_sensing.assemblage_support``).
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import numpy as np
from pydantic import Field, model_validator

from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import Contract

__all__ = ["Library", "MineralSystemsSpec", "load_library", "map_mineral_systems"]

#: ASTER thermal band emissivities the emissivity indices read (bands 10 to 14).
EMISSIVITY_BANDS = ("10", "11", "12", "13", "14")
#: A group counts as present in a candidate area or ranking zone where it is anomalous in at
#: least this share of the area's cells, so a few stray anomalous cells do not name it.
GROUP_PRESENCE_SHARE = 0.1
#: The record of a run, beside its ``groups/`` and ``systems/`` rasters.
SUMMARY_FILE = "Mineral_Systems.json"


class Indicator(Contract):
    """One satellite product read for a mineral group.

    ``product`` names a product by the file stem it is published under in its run;
    ``emissivity_index`` names an index computed here from ASTER-band emissivities (ASTER GED,
    AST05), which their runs publish as bands rather than indices.
    """

    source: Literal["satellite", "geology"]
    product: str | None = None
    emissivity_index: Literal["quartz", "carbonate", "mafic"] | None = None
    basis: str = Field(min_length=1)

    @model_validator(mode="after")
    def one_kind(self):
        if (self.product is None) == (self.emissivity_index is None):
            raise ValueError("an indicator names either a product or an emissivity index")
        if self.emissivity_index is not None and self.source != "satellite":
            raise ValueError("emissivity indices are computed from the satellite run's bands")
        return self

    @property
    def key(self) -> str:
        return self.product or f"emissivity_{self.emissivity_index}_index"


class Group(Contract):
    label: str = Field(min_length=1)
    indicators: list[Indicator] = Field(min_length=1)


class System(Contract):
    label: str = Field(min_length=1)
    groups: list[str] = Field(min_length=1)
    minimum_groups: int = Field(ge=1)
    basis: str = Field(min_length=1)


class Library(Contract):
    version: str
    basis: str = Field(min_length=1)
    groups: dict[str, Group]
    systems: dict[str, System]
    references: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def systems_name_groups(self):
        for name, system in self.systems.items():
            unknown = sorted(set(system.groups) - set(self.groups))
            if unknown:
                raise ValueError(f"mineral system {name} names unknown groups {unknown}")
            if system.minimum_groups > len(system.groups):
                raise ValueError(f"mineral system {name} needs more groups than it holds")
        return self


class Structure(Contract):
    path: str
    layer: str | None = None
    description: str = Field(min_length=1)


class DetailArea(Contract):
    """A named area the package draws closer, such as a drill area."""

    name: str = Field(min_length=1)
    path: str
    layer: str | None = None


class SilicaTrend(Contract):
    minimum_length_m: float = Field(default=300.0, gt=0)
    minimum_elongation: float = Field(default=3.0, gt=1)


class MineralSystemsSpec(Contract):
    """The native specification of ``interpretation.mineral-systems``."""

    project: str = Field(min_length=1)
    epsg: int
    boundary: str
    library: str
    systems: list[str] | None = None
    resolution_m: float = Field(default=30.0, gt=0)
    percentile: float = Field(default=95.0, gt=50, lt=100)
    minimum_polygon_area_m2: float = Field(default=20000.0, ge=0)
    vegetation_ndvi: float = Field(default=0.3, gt=0, lt=1)
    minimum_valid_pixels: int = Field(default=100, ge=1)
    structures: list[Structure] = Field(default_factory=list)
    silica_trend: SilicaTrend = Field(default_factory=SilicaTrend)
    #: The package's sheets only: the terrain whose hillshade lies under the maps, and the areas
    #: drawn closer. Neither enters the mapping.
    terrain: str | None = None
    detail_areas: list[DetailArea] = Field(default_factory=list)


def load_library(path: Path) -> Library:
    return Library.model_validate_json(Path(path).read_text(encoding="utf-8"))


# ---- inputs --------------------------------------------------------------------------------------
@dataclass
class Grid:
    crs: Any
    transform: Any
    width: int
    height: int
    inside: np.ndarray

    @property
    def profile(self) -> dict[str, Any]:
        return {"crs": self.crs, "transform": self.transform}

    @property
    def cell_area(self) -> float:
        return abs(self.transform.a * self.transform.e)


def area_grid(area, epsg: int, resolution: float) -> Grid:
    """A north-up grid over the area at ``resolution`` metres, and which cells lie inside it."""

    from pyproj import CRS
    from rasterio.features import geometry_mask
    from rasterio.transform import from_origin

    x0, y0, x1, y1 = area.total_bounds
    x0, y0 = math.floor(x0 / resolution) * resolution, math.floor(y0 / resolution) * resolution
    x1, y1 = math.ceil(x1 / resolution) * resolution, math.ceil(y1 / resolution) * resolution
    width, height = int(round((x1 - x0) / resolution)), int(round((y1 - y0) / resolution))
    transform = from_origin(x0, y1, resolution, resolution)
    inside = geometry_mask(
        list(area.geometry), out_shape=(height, width), transform=transform, invert=True
    )
    return Grid(CRS.from_epsg(epsg), transform, width, height, inside)


def on_grid(path: Path, grid: Grid) -> np.ndarray:
    """A raster's physical values on the grid, averaged where its cells are finer; NaN outside
    the raster, at its no-data and outside the area."""

    import rasterio

    from mining_pipeline.core.spatial.raster_writers import read_physical

    with rasterio.open(path) as source:
        values = read_physical(source).filled(np.nan).astype("float64")
        return array_on_grid(values, source.transform, source.crs, grid)


def array_on_grid(values: np.ndarray, transform, crs, grid: Grid) -> np.ndarray:
    """``values`` on a raster grid (NaN where unknown) placed on ``grid`` as :func:`on_grid`
    places a raster's."""

    from rasterio.warp import Resampling, reproject

    out = np.full((grid.height, grid.width), np.nan)
    reproject(
        np.asarray(values, dtype="float64"),
        out,
        src_transform=transform,
        src_crs=crs,
        src_nodata=np.nan,
        dst_transform=grid.transform,
        dst_crs=grid.crs,
        dst_nodata=np.nan,
        resampling=Resampling.average,
    )
    out[~grid.inside] = np.nan
    return out


@dataclass
class Product:
    run: str
    scene: str
    sensor: str
    key: str
    path: Path
    sha256: str


def satellite_products(run: Path) -> list[Product]:
    """The verified products of a sealed ``remote-sensing.process`` run."""

    from mining_pipeline.core.remote_sensing import processing

    return [
        Product(
            "satellite",
            str(record["scene_id"]),
            str(record.get("sensor", "")),
            str(record["name"]),
            Path(record["path"]),
            str(record["sha256"]),
        )
        for record in processing.load_evidence(Path(run) / processing.MANIFEST)
    ]


def geology_products(run: Path) -> list[Product]:
    """The verified products of a sealed ASTER ``interpretation.geological-mapping`` run, one
    scene folder per acquisition, keyed by file stem."""

    from mining_pipeline.core.datasets.fingerprints import sha256_file
    from mining_pipeline.core.remote_sensing.aster_spectral import verify_scientific_contracts

    out = []
    for record_path in sorted(Path(run).glob("*/spectral/ASTER_Processing.json")):
        spectral = record_path.parent
        record = json.loads(record_path.read_text(encoding="utf-8"))
        verify_scientific_contracts(spectral, record)
        for item in record["products"]:
            path = spectral / item["path"]
            out.append(
                Product(
                    "geology",
                    spectral.parent.name,
                    "ASTER L1B",
                    path.stem,
                    path,
                    sha256_file(path),
                )
            )
    return out


# ---- indicators ----------------------------------------------------------------------------------
@dataclass
class Observation:
    """One indicator from one scene on the grid, with the cells it calls anomalous."""

    group: str
    indicator: Indicator
    product: Product | None
    scene: str
    sensor: str
    values: np.ndarray
    anomalous: np.ndarray
    threshold: float
    sources: list[dict[str, str]] = field(default_factory=list)


def emissivity_index(name: str, e: dict[str, np.ndarray]) -> np.ndarray:
    """Ninomiya et al. (2005) quartz, carbonate and mafic indices on ASTER-band emissivity."""

    with np.errstate(divide="ignore", invalid="ignore"):
        if name == "quartz":
            value = e["11"] ** 2 / (e["10"] * e["12"])
        elif name == "carbonate":
            value = e["13"] / e["14"]
        else:
            value = e["12"] * e["14"] ** 3 / e["13"] ** 4
    return np.where(np.isfinite(value), value, np.nan)


def relative_high(values: np.ndarray, percentile: float) -> tuple[np.ndarray, float]:
    finite = values[np.isfinite(values)]
    threshold = float(np.percentile(finite, percentile))
    return np.isfinite(values) & (values > threshold), threshold


def observations(
    library: Library,
    groups: list[str],
    products: list[Product],
    grid: Grid,
    spec: MineralSystemsSpec,
    notes: list[str],
) -> list[Observation]:
    """Every declared indicator found in the runs, scene by scene, on the grid.

    An ASTER L1B indicator is masked where its own scene's NDVI exceeds ``vegetation_ndvi``;
    the satellite run's products carry their adapters' own masks.
    """

    by_key: dict[tuple[str, str], list[Product]] = {}
    for product in products:
        by_key.setdefault((product.run, product.key), []).append(product)
    vegetation: dict[str, np.ndarray | None] = {}

    def vegetated(scene: str) -> np.ndarray | None:
        if scene not in vegetation:
            ndvi = next(
                (p for p in by_key.get(("geology", "VNIR_NDVI"), []) if p.scene == scene), None
            )
            vegetation[scene] = (
                on_grid(ndvi.path, grid) > spec.vegetation_ndvi if ndvi is not None else None
            )
        return vegetation[scene]

    out = []
    for group in groups:
        for indicator in library.groups[group].indicators:
            if indicator.product is not None:
                found = by_key.get((indicator.source, indicator.product), [])
                candidates = [
                    (p.scene, p.sensor, p, on_grid(p.path, grid), [_source(p)]) for p in found
                ]
            else:
                candidates = []
                scenes = {p.scene for p in products if p.run == "satellite"}
                for scene in sorted(scenes):
                    bands = {
                        band: next(
                            (
                                p
                                for p in by_key.get(("satellite", f"emissivity_{band}"), [])
                                if p.scene == scene
                            ),
                            None,
                        )
                        for band in EMISSIVITY_BANDS
                    }
                    if any(p is None for p in bands.values()):
                        continue
                    emissivity = {band: on_grid(p.path, grid) for band, p in bands.items() if p}
                    index = indicator.emissivity_index or ""
                    sensor = next(iter(p.sensor for p in bands.values() if p is not None))
                    sources = [_source(p) for p in bands.values() if p is not None]
                    candidates.append(
                        (scene, sensor, None, emissivity_index(index, emissivity), sources)
                    )
            for scene, sensor, product, values, sources in candidates:
                if indicator.source == "geology":
                    mask = vegetated(scene)
                    if mask is not None:
                        values = np.where(mask, np.nan, values)
                valid = int(np.isfinite(values).sum())
                if valid < spec.minimum_valid_pixels:
                    notes.append(
                        f"{indicator.key} of {scene}: {valid} valid cells in the area, fewer than "
                        f"{spec.minimum_valid_pixels}; not used"
                    )
                    continue
                anomalous, threshold = relative_high(values, spec.percentile)
                out.append(
                    Observation(
                        group,
                        indicator,
                        product,
                        scene,
                        sensor,
                        values,
                        anomalous,
                        threshold,
                        sources,
                    )
                )
    return out


def _source(product: Product) -> dict[str, str]:
    return {
        "run": product.run,
        "scene": product.scene,
        "path": str(product.path),
        "sha256": product.sha256,
    }


# ---- maps ----------------------------------------------------------------------------------------
@dataclass
class GroupMap:
    observed: np.ndarray
    anomalous: np.ndarray

    def raster(self, inside: np.ndarray) -> np.ndarray:
        """0 observed and not anomalous, 1 anomalous, 255 not observed or outside the area."""

        out = np.full(self.observed.shape, 255, np.uint8)
        out[self.observed] = 0
        out[self.anomalous] = 1
        out[~inside] = 255
        return out


def group_maps(groups: list[str], found: list[Observation], grid: Grid) -> dict[str, GroupMap]:
    shape = (grid.height, grid.width)
    maps = {}
    for group in groups:
        mine = [o for o in found if o.group == group]
        observed, anomalous = np.zeros(shape, bool), np.zeros(shape, bool)
        for o in mine:
            observed |= np.isfinite(o.values)
            anomalous |= o.anomalous
        maps[group] = GroupMap(observed & grid.inside, anomalous & grid.inside)
    return maps


def present_in(group: GroupMap, cells: np.ndarray) -> bool:
    return bool(group.anomalous[cells].sum() >= GROUP_PRESENCE_SHARE * cells.sum())


def system_support(system: System, maps: dict[str, GroupMap], grid: Grid):
    """Per cell, how many of the system's groups are anomalous (255 where none is observed),
    and how many are observed."""

    support = np.zeros((grid.height, grid.width), np.int16)
    observable = np.zeros((grid.height, grid.width), np.int16)
    for group in system.groups:
        support += maps[group].anomalous
        observable += maps[group].observed
    raster = np.where((observable > 0) & grid.inside, support, 255).astype(np.uint8)
    return raster, observable


def candidate_polygons(name: str, system: System, raster, maps, grid: Grid, minimum_area: float):
    """Connected cells where at least ``minimum_groups`` of the system's groups are anomalous,
    each with the groups anomalous inside it."""

    import geopandas as gpd
    from rasterio.features import shapes
    from scipy.ndimage import label
    from shapely.geometry import shape

    candidate = (raster != 255) & (raster >= system.minimum_groups)
    components, count = label(candidate, structure=np.ones((3, 3)))
    minimum_cells = max(1, math.ceil(minimum_area / grid.cell_area))
    records: list[dict[str, Any]] = []
    for k in range(1, count + 1):
        cells = components == k
        if cells.sum() < minimum_cells:
            continue
        polygon = None
        for geometry, _ in shapes(cells.astype("uint8"), mask=cells, transform=grid.transform):
            part = shape(geometry)
            polygon = part if polygon is None else polygon.union(part)
        if polygon is None:
            continue
        present = [g for g in system.groups if present_in(maps[g], cells)]
        records.append(
            {
                "system": name,
                "label": system.label,
                "groups_anomalous": ", ".join(present),
                "groups_count": len(present),
                "groups_declared": len(system.groups),
                "max_support": int(raster[cells].max()),
                "cells": int(cells.sum()),
                "area_ha": float(cells.sum() * grid.cell_area / 10000.0),
                "geometry": polygon,
            }
        )
    records.sort(key=lambda r: (-int(r["groups_count"]), -float(r["area_ha"])))
    for i, record in enumerate(records, 1):
        record["candidate_id"] = f"{name.upper()}-{i:03d}"
    columns = [
        "candidate_id",
        "system",
        "label",
        "groups_anomalous",
        "groups_count",
        "groups_declared",
        "max_support",
        "cells",
        "area_ha",
        "geometry",
    ]
    return gpd.GeoDataFrame(records, columns=columns, geometry="geometry", crs=grid.crs)  # ty: ignore[no-matching-overload]


def silica_trends(silica: GroupMap, grid: Grid, trend: SilicaTrend, minimum_area: float):
    """Elongate silica anomalies: connected anomalous cells whose principal-axis length reaches
    ``minimum_length_m`` and is at least ``minimum_elongation`` times their width. Such a body
    may be a silicified structure or a vein swarm; a single narrow vein is below the thermal
    pixel."""

    import geopandas as gpd
    from rasterio.features import shapes
    from scipy.ndimage import label
    from shapely.geometry import LineString, shape

    components, count = label(silica.anomalous, structure=np.ones((3, 3)))
    minimum_cells = max(2, math.ceil(minimum_area / grid.cell_area))
    size = abs(grid.transform.a)
    records: list[dict[str, Any]] = []
    for k in range(1, count + 1):
        rows, cols = np.nonzero(components == k)
        if len(rows) < minimum_cells:
            continue
        x, y = grid.transform * (cols + 0.5, rows + 0.5)
        xy = np.c_[x, y]
        centre = xy.mean(axis=0)
        variances, vectors = np.linalg.eigh(np.cov((xy - centre).T))
        major = vectors[:, 1]
        # A uniform bar of length L has variance L^2/12 along it; a cell adds its own width.
        length = math.sqrt(12.0 * max(variances[1], 0.0)) + size
        width = math.sqrt(12.0 * max(variances[0], 0.0)) + size
        if length < trend.minimum_length_m or length / width < trend.minimum_elongation:
            continue
        cells = components == k
        polygon = None
        for geometry, _ in shapes(cells.astype("uint8"), mask=cells, transform=grid.transform):
            part = shape(geometry)
            polygon = part if polygon is None else polygon.union(part)
        half = major * length / 2.0
        records.append(
            {
                "length_m": round(length, 1),
                "width_m": round(width, 1),
                "elongation": round(length / width, 2),
                "grid_azimuth_deg": round(
                    float(math.degrees(math.atan2(major[0], major[1])) % 180.0), 1
                ),
                "area_ha": float(len(rows) * grid.cell_area / 10000.0),
                "axis": LineString([tuple(centre - half), tuple(centre + half)]),
                "geometry": polygon,
            }
        )
    records.sort(key=lambda r: -float(r["length_m"]))
    for i, record in enumerate(records, 1):
        record["trend_id"] = f"SIL-{i:03d}"
    polygons = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        [{k: v for k, v in r.items() if k != "axis"} for r in records],
        columns=[
            "trend_id",
            "length_m",
            "width_m",
            "elongation",
            "grid_azimuth_deg",
            "area_ha",
            "geometry",
        ],
        geometry="geometry",
        crs=grid.crs,
    )
    axes = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        [
            {
                "trend_id": r["trend_id"],
                "length_m": r["length_m"],
                "grid_azimuth_deg": r["grid_azimuth_deg"],
                "geometry": r["axis"],
            }
            for r in records
        ],
        columns=["trend_id", "length_m", "grid_azimuth_deg", "geometry"],
        geometry="geometry",
        crs=grid.crs,
    )
    return polygons, axes


def structure_attribution(structures, silica: GroupMap, grid: Grid, read_vector) -> list[dict]:
    """For each mapped structure layer, the share of its length within one cell of a silica
    anomaly; a mapped quartz vein that thermal silica does not reach is not contradicted, it is
    below the pixel or not silicified at surface."""

    from rasterio.features import shapes
    from shapely.geometry import shape
    from shapely.ops import unary_union

    parts = [
        shape(geometry)
        for geometry, _ in shapes(
            silica.anomalous.astype("uint8"), mask=silica.anomalous, transform=grid.transform
        )
    ]
    near = unary_union(parts).buffer(abs(grid.transform.a)) if parts else None
    out = []
    for item in structures:
        frame = read_vector(item.path, item.layer)
        lines = [g for g in frame.geometry if g is not None and not g.is_empty]
        total = float(sum(g.length for g in lines))
        within = float(sum(g.intersection(near).length for g in lines)) if near is not None else 0.0
        out.append(
            {
                "description": item.description,
                "path": item.path,
                "layer": item.layer,
                "features": len(lines),
                "length_m": round(total, 1),
                "length_within_silica_m": round(within, 1),
                "share_within_silica": round(within / total, 3) if total > 0 else None,
            }
        )
    return out


def assemblage_ranking(
    library: Library,
    systems: list[str],
    maps: dict[str, GroupMap],
    rasters,
    grid: Grid,
    minimum_area: float,
):
    """For each zone where any deposit system reaches its minimum groups, how much of each
    system's assemblage is present, best match first.

    A system's share is the overlap (Jaccard similarity) of the groups present in the zone with
    the system's declared assemblage: the groups both hold over the groups either holds. A group
    the zone shows that the system does not predict lowers it, so a small assemblage cannot win a
    zone that shows more than it explains; a declared group the zone does not show lowers it too,
    and a group no sensor observed there counts as not shown, so a system cannot rank first
    because its distinguishing groups went unseen. Ties go to the system matching more groups.
    Quartz veins are a feature, not a deposit model, and are not ranked. The ranking is a
    similarity of surface assemblages, not a classification: the groups overlap between systems
    (sericite in porphyry, epithermal, VMS and greisen; silica in several).
    """

    import geopandas as gpd
    from rasterio.features import shapes
    from scipy.ndimage import label
    from shapely.geometry import shape

    ranked = [s for s in systems if library.systems[s].groups != ["silica"]]
    zone = np.zeros((grid.height, grid.width), bool)
    for name in ranked:
        raster = rasters[name]
        zone |= (raster != 255) & (raster >= library.systems[name].minimum_groups)
    components, count = label(zone, structure=np.ones((3, 3)))
    minimum_cells = max(1, math.ceil(minimum_area / grid.cell_area))
    records: list[dict[str, Any]] = []
    for k in range(1, count + 1):
        cells = components == k
        if cells.sum() < minimum_cells:
            continue
        shown = {
            g
            for name in ranked
            for g in library.systems[name].groups
            if maps[g].observed[cells].any() and present_in(maps[g], cells)
        }
        scores = []
        for name in ranked:
            groups = library.systems[name].groups
            observed = [g for g in groups if maps[g].observed[cells].any()]
            present = [g for g in groups if g in shown]
            if observed:
                share = len(present) / len(shown | set(groups))
                scores.append((share, len(present), name, present, observed))
        if not scores:
            continue
        scores.sort(key=lambda item: (-item[0], -item[1], item[2]))
        best, second = scores[0], scores[1] if len(scores) > 1 else None
        polygon = None
        for geometry, _ in shapes(cells.astype("uint8"), mask=cells, transform=grid.transform):
            part = shape(geometry)
            polygon = part if polygon is None else polygon.union(part)
        records.append(
            {
                "most_like": best[2],
                "most_like_label": library.systems[best[2]].label,
                "most_like_share": round(best[0], 3),
                "most_like_groups": ", ".join(best[3]),
                "runner_up": second[2] if second else "",
                "runner_up_share": round(second[0], 3) if second else None,
                "shared_groups": ", ".join(sorted(set(best[3]) & set(second[3]))) if second else "",
                "ranking": "; ".join(f"{name} {share:.2f}" for share, _, name, _, _ in scores),
                "area_ha": float(cells.sum() * grid.cell_area / 10000.0),
                "geometry": polygon,
            }
        )
    records.sort(key=lambda r: (-float(r["most_like_share"]), -float(r["area_ha"])))
    for i, record in enumerate(records, 1):
        record["zone_id"] = f"ZONE-{i:03d}"
    columns = [
        "zone_id",
        "most_like",
        "most_like_label",
        "most_like_share",
        "most_like_groups",
        "runner_up",
        "runner_up_share",
        "shared_groups",
        "ranking",
        "area_ha",
        "geometry",
    ]
    return gpd.GeoDataFrame(records, columns=columns, geometry="geometry", crs=grid.crs)  # ty: ignore[no-matching-overload]


# ---- the whole map -------------------------------------------------------------------------------
def map_mineral_systems(
    spec: MineralSystemsSpec,
    library: Library,
    area,
    products: list[Product],
    output: Path,
    *,
    read_vector,
) -> dict[str, Any]:
    """Write the group and system rasters, the candidate and silica-trend layers and
    ``Mineral_Systems.json`` into ``output``; return the summary."""

    from mining_pipeline.core.spatial.raster_writers import write_index_raster

    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    systems = spec.systems or list(library.systems)
    unknown = sorted(set(systems) - set(library.systems))
    if unknown:
        raise ValueError(f"the library declares no mineral systems {unknown}")
    groups = list(dict.fromkeys(g for s in systems for g in library.systems[s].groups))
    grid = area_grid(area, spec.epsg, spec.resolution_m)
    notes: list[str] = []
    found = observations(library, groups, products, grid, spec, notes)
    maps = group_maps(groups, found, grid)
    package = output / "Mineral_Systems.gpkg"
    package.unlink(missing_ok=True)
    rasters = []
    for group in groups:
        path = write_index_raster(
            maps[group].raster(grid.inside),
            grid.profile,
            output / "groups" / f"{group}.tif",
            description=library.groups[group].label,
            metadata={"classes": "0 observed, not anomalous; 1 anomalous; 255 not observed"},
        )
        rasters.append(
            {"kind": "group", "name": group, "label": library.groups[group].label, "path": path}
        )
    summary_systems = {}
    frames = {}
    support_rasters = {}
    for name in systems:
        system = library.systems[name]
        raster, observable = system_support(system, maps, grid)
        support_rasters[name] = raster
        path = write_index_raster(
            raster,
            grid.profile,
            output / "systems" / f"{name}.tif",
            description=f"{system.label}: groups anomalous of {len(system.groups)}",
            metadata={"classes": "number of the system's groups anomalous; 255 none observed"},
        )
        rasters.append(
            {
                "kind": "system",
                "name": name,
                "label": system.label,
                "path": path,
                "groups": len(system.groups),
                "minimum_groups": system.minimum_groups,
            }
        )
        candidates = candidate_polygons(
            name, system, raster, maps, grid, spec.minimum_polygon_area_m2
        )
        frames[f"{name}_candidates"] = candidates
        inside = int(grid.inside.sum())
        summary_systems[name] = {
            "label": system.label,
            "groups": system.groups,
            "groups_observed": [g for g in system.groups if maps[g].observed.any()],
            "groups_not_observed": [g for g in system.groups if not maps[g].observed.any()],
            "minimum_groups": system.minimum_groups,
            "basis": system.basis,
            "area_observed_fraction": round(
                float(((observable > 0) & grid.inside).sum()) / inside, 4
            ),
            "area_ha_by_groups_anomalous": {
                str(k): round(float((raster == k).sum() * grid.cell_area / 10000.0), 2)
                for k in range(1, len(system.groups) + 1)
                if (raster == k).any()
            },
            "candidates": len(candidates),
            "top_candidates": [
                {key: row[key] for key in ("candidate_id", "groups_anomalous", "area_ha")}
                | {
                    "centroid": [
                        round(row["geometry"].centroid.x, 1),
                        round(row["geometry"].centroid.y, 1),
                    ]
                }
                for row in candidates.head(10).to_dict("records")
            ],
        }
    zones = assemblage_ranking(
        library, systems, maps, support_rasters, grid, spec.minimum_polygon_area_m2
    )
    frames["assemblage_ranking"] = zones
    trends = axes = None
    attribution = []
    if "silica" in maps:
        trends, axes = silica_trends(
            maps["silica"], grid, spec.silica_trend, spec.minimum_polygon_area_m2
        )
        frames["silica_trends"] = trends
        frames["silica_trend_axes"] = axes
        if spec.structures:
            attribution = structure_attribution(spec.structures, maps["silica"], grid, read_vector)
    from mining_pipeline.core.spatial.vector_io import write_layer

    for layer, frame in frames.items():
        if len(frame):
            write_layer(frame, package, layer)
    write_layer(area.to_crs(grid.crs), package, "area")
    indicators = [
        {
            "group": o.group,
            "indicator": o.indicator.key,
            "basis": o.indicator.basis,
            "scene": o.scene,
            "sensor": o.sensor,
            "threshold": o.threshold,
            "valid_cells": int(np.isfinite(o.values).sum()),
            "anomalous_cells": int(o.anomalous.sum()),
            "sources": o.sources,
        }
        for o in found
    ]
    missing = [
        {"group": g, "indicator": i.key, "source": i.source}
        for g in groups
        for i in library.groups[g].indicators
        if not any(o.group == g and o.indicator.key == i.key for o in found)
    ]
    summary = {
        "project": spec.project,
        "epsg": spec.epsg,
        "grid": {
            "resolution_m": spec.resolution_m,
            "width": grid.width,
            "height": grid.height,
            "cells_in_area": int(grid.inside.sum()),
        },
        "percentile": spec.percentile,
        "minimum_polygon_area_m2": spec.minimum_polygon_area_m2,
        "library": {
            "version": library.version,
            "basis": library.basis,
            "references": library.references,
        },
        "systems": summary_systems,
        "groups": {
            g: {
                "label": library.groups[g].label,
                "observed_fraction": round(
                    float(maps[g].observed.sum()) / int(grid.inside.sum()), 4
                ),
                "anomalous_cells": int(maps[g].anomalous.sum()),
            }
            for g in groups
        },
        "indicators": indicators,
        "indicators_not_found": missing,
        "silica_trends": 0 if trends is None else len(trends),
        "assemblage_zones": [
            {
                key: row[key]
                for key in (
                    "zone_id",
                    "most_like",
                    "most_like_share",
                    "runner_up",
                    "runner_up_share",
                    "shared_groups",
                    "area_ha",
                )
            }
            for row in zones.head(20).to_dict("records")
        ],
        "structure_attribution": attribution,
        "notes": notes,
        "qualification": (
            "Review context, and in a drill calculation only a tested source whose reliability "
            "is fitted on drilled holes: an indicator is anomalous in the top "
            f"{100 - spec.percentile:g} % of its own values inside the area, so every area shows its "
            "relatively strongest responses. A system map says where in the area its surface "
            "assemblage is best expressed, never that a deposit exists. Thermal pixels of 70-100 m "
            "resolve silicified zones and vein swarms, not single narrow veins."
        ),
        # Relative to the output folder: the run is written to a staging folder and then moved.
        "rasters": [
            {
                k: (v.relative_to(output).as_posix() if isinstance(v, Path) else v)
                for k, v in r.items()
            }
            for r in rasters
        ],
        "package": package.name,
    }
    (output / SUMMARY_FILE).write_text(json.dumps(summary, indent=2, default=str), encoding="utf-8")
    return summary
