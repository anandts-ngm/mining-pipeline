"""Where in an area the surface assemblages of declared mineral systems are best expressed.

Satellite indicators of surface mineral groups (ferric and ferrous iron, white mica, kaolinite,
alunite, jarosite, chlorite-epidote, carbonate, silica, mafic silicates) come from a sealed
``remote-sensing.process`` run and a sealed ASTER ``interpretation.geological-mapping`` run. Each
indicator is put on one grid over the area and counts as anomalous where its value lies in the
top of its own values inside the area and above its physical floor: its featureless value plus
a declared multiple of the scene's own noise, so a scene with no absorption above its noise has
no anomaly however its values rank. One indicator read on several dates is anomalous where at
least half of the dates observing the cell, and at least two where two or more observe it, call
it so. A mineral group is observed where any of its indicators has a value and anomalous where
any of them is anomalous; indicators of one group are alternatives, never extra votes. A mineral
system (porphyry, epithermal, skarn, VMS, iron formation, greisen, quartz veins) is the set of
groups its declared assemblage holds, and its map counts, per cell, how many of them are
anomalous through absorption features that no other counted group uses there: groups seen
through one shared feature (chlorite and calcite at 2.33 um; white mica and the kaolinite index
it raises at 2.20 um) count once.

The anomaly is relative to the area, so every area shows its relatively strongest responses: a
map says where in the area an assemblage is best expressed, never that a deposit exists. How far
each system's coverage and each zone's ranking exceed chance is measured against a permutation
null (``core.remote_sensing.mineral_systems_null``), and the count of elongate silica trends
against randomly placed thermal pixels. A drill calculation reads a system's map
only as a tested source whose reliability it fits on drilled holes
(``core.remote_sensing.assemblage_support``).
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
from mining_pipeline.core.remote_sensing.mineral_features import (
    GROUP_PRESENCE_SHARE,
    SHARE_DECIMALS,
    GroupMap,
    Reading,
    Response,
    elongate_parts,
    feature_support,
    independent_count,
    present_in,
    shared_features,
    zone_groups,
    zone_share,
)

__all__ = [
    "GROUP_PRESENCE_SHARE",
    "GroupMap",
    "Library",
    "MineralSystemsSpec",
    "independent_count",
    "load_library",
    "map_mineral_systems",
    "present_in",
    "zone_share",
]

#: ASTER thermal band emissivities the emissivity indices read (bands 10 to 14).
EMISSIVITY_BANDS = ("10", "11", "12", "13", "14")
#: The record of a run, beside its ``groups/`` and ``systems/`` rasters.
SUMMARY_FILE = "Mineral_Systems.json"


class Indicator(Contract):
    """One satellite product read for a mineral group.

    ``product`` names a product by the file stem it is published under in its run;
    ``emissivity_index`` names an index computed here from ASTER-band emissivities (ASTER GED,
    AST05), which their runs publish as bands rather than indices. ``feature`` names the
    absorption feature the indicator is built to measure (a key of the library's ``features``)
    and ``also_responds_to`` every other feature its formula rises on: the ASTER kaolinite
    index (R4/R5)(R8/R6) divides by band 6 as well as band 5, so a 2.20 um absorption raises
    it as a 2.17 um one does. ``featureless`` is the value the indicator takes on a spectrum
    without its feature: 0 for a continuum band depth, 1 for a ratio whose shoulder bands lie
    beside the absorbed band, and none where the indicator has no such value, so its floor
    stands on the area's median instead: a radiance ratio, whose level follows the surface
    temperature, and a ratio whose shoulders lie far from the absorbed band, whose level
    follows the slope of the whole spectrum.
    """

    source: Literal["satellite", "geology"]
    product: str | None = None
    emissivity_index: Literal["quartz", "carbonate", "mafic"] | None = None
    feature: str = Field(min_length=1)
    also_responds_to: list[str] = Field(default_factory=list)
    featureless: float | None = None
    basis: str = Field(min_length=1)

    @model_validator(mode="after")
    def one_kind(self):
        if (self.product is None) == (self.emissivity_index is None):
            raise ValueError("an indicator names either a product or an emissivity index")
        if self.emissivity_index is not None and self.source != "satellite":
            raise ValueError("emissivity indices are computed from the satellite run's bands")
        if len({self.feature, *self.also_responds_to}) != 1 + len(self.also_responds_to):
            raise ValueError("an indicator names each feature it responds to once")
        return self

    @property
    def key(self) -> str:
        return self.product or f"emissivity_{self.emissivity_index}_index"

    @property
    def responds_to(self) -> Response:
        """Every feature the indicator's formula rises on, the one it measures first."""

        return (self.feature, *sorted(self.also_responds_to))


class Group(Contract):
    label: str = Field(min_length=1)
    indicators: list[Indicator] = Field(min_length=1)


class System(Contract):
    """A mineral system: the groups of its surface assemblage (``basis``) and how many of them
    must be anomalous together to make a candidate area (``minimum_groups_basis``)."""

    label: str = Field(min_length=1)
    groups: list[str] = Field(min_length=1)
    minimum_groups: int = Field(ge=1)
    minimum_groups_basis: str = Field(min_length=1)
    basis: str = Field(min_length=1)


class Feature(Contract):
    """One absorption or emissivity feature: what several groups' indicators may share."""

    label: str = Field(min_length=1)
    basis: str = Field(min_length=1)


class AnomalyRule(Contract):
    """The physical floor under the area percentile: an indicator's featureless value plus
    ``noise_multiple`` times its scene's noise (:func:`native_noise`)."""

    noise_multiple: float = Field(gt=0)
    basis: str = Field(min_length=1)


class NullModel(Contract):
    """How many random toroidal shifts the permutation null draws, from which seed; the
    silica trends are counted on as many random maps."""

    shifts: int = Field(ge=19)
    seed: int = Field(ge=0)
    basis: str = Field(min_length=1)


class DryVegetation(Contract):
    """The dry-vegetation screen: where a scene's ``product`` (a cellulose band depth) exceeds
    its own floor, the same scene's ``masks`` products are not read."""

    product: str = Field(min_length=1)
    featureless: float
    masks: list[str] = Field(min_length=1)
    basis: str = Field(min_length=1)
    unscreened: str = Field(min_length=1)


class Library(Contract):
    version: str
    basis: str = Field(min_length=1)
    features: dict[str, Feature]
    groups: dict[str, Group]
    systems: dict[str, System]
    anomaly: AnomalyRule
    null: NullModel
    dry_vegetation: DryVegetation
    references: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def systems_name_groups(self):
        for name, system in self.systems.items():
            unknown = sorted(set(system.groups) - set(self.groups))
            if unknown:
                raise ValueError(f"mineral system {name} names unknown groups {unknown}")
            if system.minimum_groups > len(system.groups):
                raise ValueError(f"mineral system {name} needs more groups than it holds")
        for name, group in self.groups.items():
            named = {f for i in group.indicators for f in i.responds_to}
            unknown = sorted(named - set(self.features))
            if unknown:
                raise ValueError(f"mineral group {name} names undeclared features {unknown}")
        return self


class Structure(Contract):
    path: str
    layer: str | None = None
    description: str = Field(min_length=1)


class SilicaTrend(Contract):
    minimum_length_m: float = Field(default=300.0, gt=0)
    minimum_elongation: float = Field(default=3.0, gt=1)


class MineralSystemsSpec(Contract):
    """The mapping's settings in the native specification of ``interpretation.mineral-systems``;
    the settings its package alone reads are ``products.mineral_systems.PackageSpec``'s."""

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
    #: The processing standard's values this specification changes, each with its reason.
    standard_exceptions: dict[str, str] = Field(default_factory=dict)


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


def native_window(path: Path, grid: Grid) -> np.ndarray:
    """A raster's physical values on its own pixels over the grid's extent; NaN at no-data."""

    import rasterio
    from rasterio.errors import WindowError
    from rasterio.warp import transform_bounds
    from rasterio.windows import Window, from_bounds

    from mining_pipeline.core.spatial.raster_writers import read_physical

    with rasterio.open(path) as source:
        x0, y1 = grid.transform * (0, 0)
        x1, y0 = grid.transform * (grid.width, grid.height)
        bounds = transform_bounds(grid.crs, source.crs, x0, y0, x1, y1)
        window = from_bounds(*bounds, transform=source.transform).round_offsets().round_lengths()
        try:
            window = window.intersection(
                Window(0, 0, source.width, source.height)  # ty: ignore[too-many-positional-arguments]
            )
        except WindowError:
            return np.full((0, 0), np.nan)
        return read_physical(source, window=window).filled(np.nan).astype("float64")


def native_pixel_m(path: Path, grid: Grid) -> float:
    """The size of a raster's own pixels in the grid's units, as its pixels would measure were
    the raster brought to the grid's CRS without being sampled finer or coarser."""

    import rasterio
    from rasterio.warp import calculate_default_transform

    with rasterio.open(path) as source:
        transform, _, _ = calculate_default_transform(
            source.crs, grid.crs, source.width, source.height, *source.bounds
        )
    return float(abs(transform.a))


def native_noise(values: np.ndarray) -> float:
    """The noise of an indicator on its own pixels: the robust standard deviation of the
    differences between horizontally and vertically neighbouring pixels, over the square root
    of two (the shift-difference estimate of Green et al. 1988).

    Neighbours share most of the ground, so their difference is mostly noise; where the ground
    itself changes between pixels the estimate is too high, never too low, which keeps the floor
    conservative. Exact repeats are left out: nearest-neighbour and GLT resampling copy a pixel
    into its neighbour (22 % of EMIT's neighbours at Nergui Undur), and a copied pair carries
    no noise. NaN where fewer than 30 differences remain.
    """

    values = np.asarray(values, dtype="float64")
    if values.ndim != 2 or min(values.shape) < 2:
        return math.nan
    differences = np.concatenate(
        [(values[:, 1:] - values[:, :-1]).ravel(), (values[1:, :] - values[:-1, :]).ravel()]
    )
    differences = differences[np.isfinite(differences) & (differences != 0)]
    if differences.size < 30:
        return math.nan
    spread = np.median(np.abs(differences - np.median(differences)))
    return float(1.4826 * spread / math.sqrt(2.0))


@dataclass
class Floor:
    """An indicator's physical floor: ``featureless`` (or the area median, ``baseline``) plus
    ``multiple`` times its scene's ``noise``."""

    featureless: float | None
    baseline: float
    noise: float
    multiple: float

    @property
    def value(self) -> float:
        return self.baseline + self.multiple * self.noise if math.isfinite(self.noise) else math.inf


def indicator_floor(
    values: np.ndarray, featureless: float | None, noise: float, multiple: float
) -> Floor:
    """The floor of an indicator over its values on the grid. An indicator whose noise cannot be
    measured has an infinite floor, so it calls nothing anomalous rather than everything."""

    finite = values[np.isfinite(values)]
    baseline = featureless if featureless is not None else float(np.median(finite))
    return Floor(featureless, float(baseline), noise, multiple)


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
    """One indicator from one scene on the grid, with the cells it calls anomalous.

    ``threshold`` is the higher of ``percentile_threshold`` (the area percentile) and the
    physical ``floor``; ``screened_cells`` counts the cells the dry-vegetation screen removed;
    ``pixel_m`` is the size of the scene's own pixels (:func:`native_pixel_m`).
    """

    group: str
    indicator: Indicator
    product: Product | None
    scene: str
    sensor: str
    values: np.ndarray
    anomalous: np.ndarray
    threshold: float
    sources: list[dict[str, str]] = field(default_factory=list)
    percentile_threshold: float = math.nan
    floor: Floor | None = None
    screened_cells: int = 0
    pixel_m: float = math.nan

    @property
    def binding(self) -> str:
        """Which constraint sets the threshold: the area percentile or the noise floor."""

        if self.floor is None or self.percentile_threshold >= self.floor.value:
            return "percentile"
        return "noise floor"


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


def anomalous_cells(
    values: np.ndarray, percentile: float, floor: Floor
) -> tuple[np.ndarray, float]:
    """The cells above both the area percentile of ``values`` and the physical ``floor``, and
    that percentile."""

    finite = values[np.isfinite(values)]
    threshold = float(np.percentile(finite, percentile))
    return np.isfinite(values) & (values > max(threshold, floor.value)), threshold


@dataclass
class _Candidate:
    scene: str
    sensor: str
    product: Product | None
    values: np.ndarray
    noise: float
    sources: list[dict[str, str]]
    pixel_m: float


def _emissivity_candidates(indicator, products, by_key, grid) -> list[_Candidate]:
    """The emissivity index of every satellite scene that publishes all five ASTER-band
    emissivities, on the grid, with its noise measured on the scene's own pixels."""

    out = []
    for scene in sorted({p.scene for p in products if p.run == "satellite"}):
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
        found = {band: p for band, p in bands.items() if p is not None}
        if len(found) != len(EMISSIVITY_BANDS):
            continue
        index = indicator.emissivity_index or ""
        native = {band: native_window(p.path, grid) for band, p in found.items()}
        shapes = {array.shape for array in native.values()}
        noise = native_noise(emissivity_index(index, native)) if len(shapes) == 1 else math.nan
        out.append(
            _Candidate(
                scene,
                next(iter(found.values())).sensor,
                None,
                emissivity_index(index, {band: on_grid(p.path, grid) for band, p in found.items()}),
                noise,
                [_source(p) for p in found.values()],
                native_pixel_m(next(iter(found.values())).path, grid),
            )
        )
    return out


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
    the satellite run's products carry their adapters' own masks. A product the library's
    dry-vegetation screen names is read only where its own scene's cellulose band depth stays
    within that depth's floor, and not at all from a scene that has no cellulose depth. Each
    indicator's floor is measured on its own scene (:func:`native_noise`).
    """

    by_key: dict[tuple[str, str], list[Product]] = {}
    for product in products:
        by_key.setdefault((product.run, product.key), []).append(product)
    vegetation: dict[str, np.ndarray | None] = {}
    multiple = library.anomaly.noise_multiple

    def vegetated(scene: str) -> np.ndarray | None:
        if scene not in vegetation:
            ndvi = next(
                (p for p in by_key.get(("geology", "VNIR_NDVI"), []) if p.scene == scene), None
            )
            vegetation[scene] = (
                on_grid(ndvi.path, grid) > spec.vegetation_ndvi if ndvi is not None else None
            )
        return vegetation[scene]

    dry: dict[str, np.ndarray | None] = {}

    def dry_vegetation(scene: str) -> np.ndarray | None:
        """Where the scene's cellulose depth exceeds its floor or is unknown; None where the
        scene has no cellulose depth."""

        if scene not in dry:
            screen = library.dry_vegetation
            product = next(
                (p for p in by_key.get(("satellite", screen.product), []) if p.scene == scene),
                None,
            )
            if product is None:
                dry[scene] = None
            else:
                values = on_grid(product.path, grid)
                floor = indicator_floor(
                    values, screen.featureless, native_noise(native_window(product.path, grid)),
                    multiple,
                )  # fmt: skip
                dry[scene] = ~(np.isfinite(values) & (values <= floor.value))
        return dry[scene]

    out = []
    for group in groups:
        for indicator in library.groups[group].indicators:
            if indicator.product is not None:
                candidates = [
                    _Candidate(
                        p.scene, p.sensor, p, on_grid(p.path, grid),
                        native_noise(native_window(p.path, grid)), [_source(p)],
                        native_pixel_m(p.path, grid),
                    )
                    for p in by_key.get((indicator.source, indicator.product), [])
                ]  # fmt: skip
            else:
                candidates = _emissivity_candidates(indicator, products, by_key, grid)
            for c in candidates:
                values = c.values
                if indicator.source == "geology":
                    mask = vegetated(c.scene)
                    if mask is not None:
                        values = np.where(mask, np.nan, values)
                screened = 0
                if indicator.product in library.dry_vegetation.masks:
                    mask = dry_vegetation(c.scene)
                    if mask is None:
                        notes.append(
                            f"{indicator.key} of {c.scene}: the scene has no "
                            f"{library.dry_vegetation.product}, so dry vegetation cannot be told "
                            "from the absorption; not used"
                        )
                        continue
                    screened = int((mask & np.isfinite(values)).sum())
                    values = np.where(mask, np.nan, values)
                valid = int(np.isfinite(values).sum())
                if valid < spec.minimum_valid_pixels:
                    notes.append(
                        f"{indicator.key} of {c.scene}: {valid} valid cells in the area, fewer "
                        f"than {spec.minimum_valid_pixels}"
                        + (f" ({screened} screened as dry vegetation)" if screened else "")
                        + "; not used"
                    )
                    continue
                floor = indicator_floor(values, indicator.featureless, c.noise, multiple)
                anomalous, percentile_threshold = anomalous_cells(values, spec.percentile, floor)
                out.append(
                    Observation(
                        group,
                        indicator,
                        c.product,
                        c.scene,
                        c.sensor,
                        values,
                        anomalous,
                        max(percentile_threshold, floor.value),
                        c.sources,
                        percentile_threshold,
                        floor,
                        screened,
                        c.pixel_m,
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
def group_maps(groups: list[str], found: list[Observation], grid: Grid) -> dict[str, GroupMap]:
    """Each group's map from its indicators (``mineral_features.GroupMap.of``): the scenes of
    one indicator are its dates, combined first, and the group's indicators are alternatives."""

    maps = {}
    for group in groups:
        dates: dict[str, list[Observation]] = {}
        for o in found:
            if o.group == group:
                dates.setdefault(o.indicator.key, []).append(o)
        readings = [
            Reading(
                scenes[0].indicator.responds_to,
                [np.isfinite(o.values) & grid.inside for o in scenes],
                [o.anomalous for o in scenes],
            )
            for scenes in dates.values()
        ]
        maps[group] = GroupMap.of((grid.height, grid.width), readings)
    return maps


def system_support(system: System, maps: dict[str, GroupMap], grid: Grid):
    """Per cell, how many of the system's groups are anomalous, each absorption feature counted
    once (255 where none is observed), and how many are observed."""

    shape = (grid.height, grid.width)
    support = feature_support(system.groups, maps, shape)
    observable = np.zeros(shape, np.int16)
    for group in system.groups:
        observable += maps[group].observed
    raster = np.where((observable > 0) & grid.inside, support, 255).astype(np.uint8)
    return raster, observable


def candidate_polygons(name: str, system: System, raster, maps, grid: Grid, minimum_area: float):
    """Connected cells where at least ``minimum_groups`` of the system's groups are anomalous,
    each feature counted once, each with the groups anomalous inside it; ``groups_count`` counts
    them as the map does, and ``shared_features`` names the features two of them share there."""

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
        present = zone_groups(system.groups, maps, cells)
        records.append(
            {
                "system": name,
                "label": system.label,
                "groups_anomalous": ", ".join(present),
                "groups_count": independent_count(present),
                "shared_features": shared_features(present),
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
        "shared_features",
        "groups_declared",
        "max_support",
        "cells",
        "area_ha",
        "geometry",
    ]
    return gpd.GeoDataFrame(records, columns=columns, geometry="geometry", crs=grid.crs)  # ty: ignore[no-matching-overload]


def trend_limits(grid: Grid, trend: SilicaTrend, minimum_area: float) -> tuple[int, float, float]:
    """The limits of an elongate silica trend in grid cells, as
    :func:`mineral_features.elongate_parts` takes them: its fewest cells, its least length and
    its least elongation."""

    return (
        max(2, math.ceil(minimum_area / grid.cell_area)),
        trend.minimum_length_m / abs(grid.transform.a),
        trend.minimum_elongation,
    )


def silica_trends(silica: GroupMap, grid: Grid, trend: SilicaTrend, minimum_area: float):
    """Elongate silica anomalies: connected anomalous cells whose principal-axis length reaches
    ``minimum_length_m`` and is at least ``minimum_elongation`` times their width. Such a body
    may be a silicified structure or a vein swarm; a single narrow vein is below the thermal
    pixel."""

    import geopandas as gpd
    from rasterio.features import shapes
    from shapely.geometry import LineString, shape

    components, parts = elongate_parts(silica.anomalous, *trend_limits(grid, trend, minimum_area))
    size = abs(grid.transform.a)
    records: list[dict[str, Any]] = []
    for part in parts:
        cells = components == part.label
        polygon = None
        for geometry, _ in shapes(cells.astype("uint8"), mask=cells, transform=grid.transform):
            piece = shape(geometry)
            polygon = piece if polygon is None else polygon.union(piece)
        centre = np.array(grid.transform * (part.centre[0] + 0.5, part.centre[1] + 0.5))
        # Rows run south on the north-up grid, so the long axis turns over into map coordinates.
        major = np.array([part.axis[0], -part.axis[1]])
        length, width = part.length * size, part.width * size
        half = major * length / 2.0
        records.append(
            {
                "length_m": round(length, 1),
                "width_m": round(width, 1),
                "elongation": round(length / width, 2),
                "grid_azimuth_deg": round(
                    float(math.degrees(math.atan2(major[0], major[1])) % 180.0), 1
                ),
                "area_ha": float(part.cells * grid.cell_area / 10000.0),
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


def ranked_systems(library: Library, systems: list[str]) -> list[str]:
    """The deposit systems a zone is ranked against: quartz veins are a feature, not a model."""

    return [s for s in systems if library.systems[s].groups != ["silica"]]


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
    the system's declared assemblage, each absorption feature counted once (:func:`zone_share`).
    A group the zone shows that the system does not predict lowers it, so a small assemblage
    cannot win a zone that shows more than it explains; a declared group the zone does not show
    lowers it too, and a group no sensor observed there counts as not shown, so a system cannot
    rank first because its distinguishing groups went unseen. Ties go to the system matching
    more groups. Quartz veins are a feature, not a deposit model, and are not ranked. The
    ranking is a similarity of surface assemblages, not a classification: the groups overlap
    between systems (sericite in porphyry, epithermal, VMS and greisen; silica in several).
    """

    import geopandas as gpd
    from rasterio.features import shapes
    from scipy.ndimage import label
    from shapely.geometry import shape

    ranked = ranked_systems(library, systems)
    zone = np.zeros((grid.height, grid.width), bool)
    for name in ranked:
        raster = rasters[name]
        zone |= (raster != 255) & (raster >= library.systems[name].minimum_groups)
    components, count = label(zone, structure=np.ones((3, 3)))
    minimum_cells = max(1, math.ceil(minimum_area / grid.cell_area))
    every = list(dict.fromkeys(g for name in ranked for g in library.systems[name].groups))
    records: list[dict[str, Any]] = []
    for k in range(1, count + 1):
        cells = components == k
        if cells.sum() < minimum_cells:
            continue
        shown = zone_groups([g for g in every if maps[g].observed[cells].any()], maps, cells)
        scores = []
        for name in ranked:
            groups = library.systems[name].groups
            if any(maps[g].observed[cells].any() for g in groups):
                share, matched = zone_share(groups, shown)
                scores.append((share, matched, name, [g for g in groups if g in shown]))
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
                "most_like_share": round(best[0], SHARE_DECIMALS),
                "most_like_groups": ", ".join(best[3]),
                "runner_up": second[2] if second else "",
                "runner_up_share": round(second[0], 3) if second else None,
                "shared_groups": ", ".join(sorted(set(best[3]) & set(second[3]))) if second else "",
                "shared_features": shared_features(shown),
                "ranking": "; ".join(f"{name} {share:.2f}" for share, _, name, _ in scores),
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
        "shared_features",
        "ranking",
        "area_ha",
        "geometry",
    ]
    return gpd.GeoDataFrame(records, columns=columns, geometry="geometry", crs=grid.crs)  # ty: ignore[no-matching-overload]


# ---- the whole map -------------------------------------------------------------------------------
def indicator_record(o: Observation) -> dict[str, Any]:
    """What the summary records of one indicator: its feature, its floor with the noise it
    stands on, the percentile threshold, which of them binds and the cells it calls anomalous."""

    floor = o.floor

    def number(value: float | None) -> float | None:
        return None if value is None or not math.isfinite(value) else round(float(value), 6)

    return {
        "group": o.group,
        "indicator": o.indicator.key,
        "feature": o.indicator.feature,
        "also_responds_to": sorted(o.indicator.also_responds_to),
        "basis": o.indicator.basis,
        "scene": o.scene,
        "sensor": o.sensor,
        "threshold": number(o.threshold),
        "percentile_threshold": number(o.percentile_threshold),
        "featureless": None if floor is None else floor.featureless,
        "floor_baseline": None if floor is None else number(floor.baseline),
        "noise": None if floor is None else number(floor.noise),
        "noise_multiple": None if floor is None else floor.multiple,
        "floor": None if floor is None else number(floor.value),
        "binding": o.binding,
        "dry_vegetation_screened_cells": o.screened_cells,
        "valid_cells": int(np.isfinite(o.values).sum()),
        "anomalous_cells": int(o.anomalous.sum()),
        "sources": o.sources,
    }


def group_record(group: Group, found: GroupMap, grid: Grid) -> dict[str, Any]:
    """What the summary records of one group: the share of the area that observes it, its
    anomalous cells and their share of its observed cells, which says how much of the group's
    own ground the anomaly rule calls anomalous once its indicators and dates are combined."""

    observed, anomalous = int(found.observed.sum()), int(found.anomalous.sum())
    return {
        "label": group.label,
        "observed_fraction": round(observed / int(grid.inside.sum()), 4),
        "anomalous_cells": anomalous,
        "anomalous_fraction": round(anomalous / observed, 4) if observed else None,
    }


def silica_trend_chance(
    silica: GroupMap, found: list[Observation], grid: Grid, spec: MineralSystemsSpec, null
) -> dict[str, Any]:
    """The count of elongate silica trends against as many anomalous thermal pixels placed at
    random (``mineral_systems_null.trend_null``), with its reading in words. A thermal pixel is
    the coarsest of the silica indicators' own pixels, in whole grid cells."""

    from mining_pipeline.core.remote_sensing.mineral_systems_null import trend_null

    sizes = [o.pixel_m for o in found if o.group == "silica" and math.isfinite(o.pixel_m)]
    record = trend_null(
        silica,
        trend_limits(grid, spec.silica_trend, spec.minimum_polygon_area_m2),
        max(1, round(max(sizes, default=spec.resolution_m) / spec.resolution_m)),
        null.shifts,
        null.seed,
    )
    if record["p_value"] is None:
        return record | {"reading": "No silica anomaly, so no elongate silica trend to test."}
    return record | {
        "reading": (
            f"{record['trends']} elongate silica trends, where {record['draws']} maps of as "
            "many anomalous thermal pixels placed at random draw a median of "
            f"{record['null_median']:g} and a 95th percentile of {record['null_p95']:g} "
            f"(p {record['p_value']:g}). A count within the random maps' range is not evidence "
            "of structure; a count above it says only that the anomalies are more connected and "
            "elongate than random pixels."
        )
    }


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
            metadata={
                "classes": "number of the system's groups anomalous, each absorption feature "
                "counted once; 255 none observed"
            },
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
            "minimum_groups_basis": system.minimum_groups_basis,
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
    from mining_pipeline.core.remote_sensing.mineral_systems_null import permutation_null

    null = permutation_null(
        library,
        systems,
        ranked_systems(library, systems),
        maps,
        grid,
        zones,
        spec.minimum_polygon_area_m2,
    )
    for name in systems:
        summary_systems[name]["coverage"] = null.systems[name]
    for column, key in (
        ("null_median_share", "null_median"),
        ("null_p95_share", "null_p95"),
        ("null_percentile", "null_percentile"),
        ("p_value", "p_value"),
        ("p_value_adjusted", "p_value_adjusted"),
    ):
        zones[column] = [item[key] for item in null.zones]
    frames["assemblage_ranking"] = zones
    trends = axes = trend_chance = None
    attribution = []
    if "silica" in maps:
        trends, axes = silica_trends(
            maps["silica"], grid, spec.silica_trend, spec.minimum_polygon_area_m2
        )
        frames["silica_trends"] = trends
        frames["silica_trend_axes"] = axes
        trend_chance = silica_trend_chance(maps["silica"], found, grid, spec, library.null)
        if spec.structures:
            attribution = structure_attribution(spec.structures, maps["silica"], grid, read_vector)
    from mining_pipeline.core.spatial.vector_io import write_layer

    for layer, frame in frames.items():
        if len(frame):
            write_layer(frame, package, layer)
    write_layer(area.to_crs(grid.crs), package, "area")
    indicators = [indicator_record(o) for o in found]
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
        "noise_multiple": library.anomaly.noise_multiple,
        "anomaly_basis": library.anomaly.basis,
        "minimum_polygon_area_m2": spec.minimum_polygon_area_m2,
        "library": {
            "version": library.version,
            "basis": library.basis,
            "references": library.references,
        },
        "features": {name: feature.label for name, feature in library.features.items()},
        "dry_vegetation": library.dry_vegetation.model_dump(),
        "null": null.summary,
        "systems": summary_systems,
        "groups": {g: group_record(library.groups[g], maps[g], grid) for g in groups},
        "indicators": indicators,
        "indicators_not_found": missing,
        "silica_trend": spec.silica_trend.model_dump(),
        "silica_trends": 0 if trends is None else len(trends),
        "silica_trend_null": trend_chance,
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
                    "shared_features",
                    "null_median_share",
                    "null_percentile",
                    "p_value",
                    "p_value_adjusted",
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
            f"{100 - spec.percentile:g} % of its own values inside the area and above its "
            "floor, its featureless value (the area's median where it has none) plus "
            f"{library.anomaly.noise_multiple:g} times its scene's noise, so every area shows "
            "its relatively strongest responses that rise above the noise. An indicator read on "
            "several dates counts where at least half of the dates observing a cell, and at "
            "least two where two or more observe it, call it anomalous. Groups seen only "
            "through one shared absorption feature count once. Each system's coverage and each "
            "zone's ranking are reported against a permutation null of "
            f"{library.null.shifts} toroidal shifts, with p-values adjusted for the number of "
            "systems and of zones tested together (Benjamini-Hochberg). "
            + ("" if trend_chance is None else f"{trend_chance['reading']} ")
            + "A system map says where in the area its surface assemblage is best expressed, "
            f"never that a deposit exists. {library.dry_vegetation.unscreened} Thermal pixels "
            "of 70-100 m resolve silicified zones and vein swarms, not single narrow veins."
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
    # A number that could not be computed is written as null with its reason, never as NaN,
    # which the strict loader every reader of the summary uses refuses.
    (output / SUMMARY_FILE).write_text(
        json.dumps(summary, indent=2, default=str, allow_nan=False), encoding="utf-8"
    )
    return summary
