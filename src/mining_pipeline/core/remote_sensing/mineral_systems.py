"""Where in an area the surface assemblages of declared mineral systems are best expressed.

Satellite indicators of surface mineral groups (ferric iron, white mica, kaolinite, alunite,
FeOH, chlorite-epidote, carbonate, silica, mafic silicates; ferrous iron is declared but no
multispectral indicator measures it, so it is never observed) come from a sealed
``remote-sensing.process`` run and a sealed ASTER ``interpretation.geological-mapping`` run. Each
indicator is put on one grid over the area and counts as anomalous where its value lies in the
top of its own values inside the area and above its physical floor: its featureless value (on
surface reflectance or emissivity only; otherwise the area's median) plus a declared multiple of
the noise of one grid cell's value, so a scene with no absorption above its noise has no anomaly
however its values rank. ASTER indices whose absorbed band is SWIR band 5 are read only from
crosstalk-corrected SWIR (the library's ``crosstalk``). One indicator read on several dates is
anomalous where at least half of the dates observing the cell, and at least two where two or
more observe it, call it so. A mineral group is observed where any of its indicators has a value
and, at each cell, takes the answer of its most specific indicator that observes the cell and
detects anything in the area. A mineral system (porphyry, epithermal, skarn, VMS, iron
formation, greisen, quartz veins) is the set of groups its declared assemblage holds, and its map
counts, per cell, how many of them are anomalous through absorption features and acquisitions
that no other counted group uses there: groups seen through one shared feature (chlorite and
calcite at 2.33 um; white mica and the kaolinite index it raises at 2.20 um) or read from one
acquisition alone (EMIT's 2.20 um and 0.88 um depths of one scene) count once
(``core.remote_sensing.mineral_features``). Candidate areas and zones are at least the declared
area and span at least the declared number of their coarsest sensor's own pixels.

The anomaly is relative to the area, so every area shows its relatively strongest responses: a
map says where in the area an assemblage is best expressed, never that a deposit exists. How far
each system's coverage and each zone's ranking exceed chance is measured against surrogate maps
that keep the spectra and cross-spectra of the indicators' rank-normalised values, though not
their anomaly maps' overlaps (``core.remote_sensing.mineral_systems_null``), and the count of
elongate silica trends against surrogates of the silica map without a preferred direction
(``core.remote_sensing.silica_trends``). The mapping is descriptive: neither the deposit maps
nor the deposit hypotheses score it (the evidence contract sets the satellite
systems aside, ``core.interpretation.evidence_contract.SATELLITE_SET_ASIDE``).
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
from mining_pipeline.core.processing_standard import operation_standard
from mining_pipeline.core.remote_sensing.indicator_floor import (
    Floor,
    Noise,
    cell_noise,
    indicator_floor,
)
from mining_pipeline.core.remote_sensing.mineral_features import (
    ACQUISITION,
    GROUP_PRESENCE_SHARE,
    SHARE_DECIMALS,
    Combination,
    GroupMap,
    Limits,
    Reading,
    Response,
    candidate_cells,
    capacity_support,
    feature_support,
    independent_count,
    shared_acquisitions,
    shared_features,
    shown_by_part,
    zone_share,
    zones,
)
from mining_pipeline.core.remote_sensing.mineral_inputs import (
    Grid,
    Product,
    acquisition_of,
    area_grid,
    array_on_grid,
    cells_outline,
    footprint_support_m,
    native_pixel_m,
    native_window,
    on_grid,
    recorded_support_m,
)
from mining_pipeline.core.remote_sensing.satellite_common import VEGETATION_NDVI
from mining_pipeline.core.remote_sensing.silica_trends import (
    SilicaTrend,
    Structure,
    silica_trend_chance,
    silica_trends,
    structure_attribution,
)

__all__ = [
    "GROUP_PRESENCE_SHARE",
    "GroupMap",
    "Library",
    "MineralSystemsSpec",
    "independent_count",
    "load_library",
    "map_mineral_systems",
    "zone_share",
]

#: ASTER thermal band emissivities the emissivity indices read (bands 10 to 14).
EMISSIVITY_BANDS = ("10", "11", "12", "13", "14")
#: The record of a run, beside its ``groups/`` and ``systems/`` rasters.
SUMMARY_FILE = "Mineral_Systems.json"
#: What a zone's ``most_like`` holds where several systems share its best share.
TIE = "tie"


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
    follows the slope of the whole spectrum. The featureless value holds on surface reflectance
    or emissivity only; read from top-of-atmosphere reflectance the floor stands on the median.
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
    """A mineral group and its indicators, most specific first: at each cell the group takes
    the answer of the first indicator that observes it and detects anything in the area
    (``mineral_features.GroupMap.of``).

    A group no available indicator measures declares none and says why in ``unmapped``; it is
    never observed, so a system holding it counts it as not shown. ``not_read`` names the
    products a run publishes for the group's minerals that the library does not read, for that
    reason, so the satellite package can say why."""

    label: str = Field(min_length=1)
    indicators: list[Indicator] = Field(default_factory=list)
    unmapped: str | None = None
    not_read: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def indicators_or_reason(self):
        if not self.indicators and not self.unmapped:
            raise ValueError("a group without indicators says why in unmapped")
        if self.indicators and self.unmapped:
            raise ValueError("a group with indicators is mapped; unmapped is for one without")
        if self.not_read and not self.unmapped:
            raise ValueError("a group names the products it does not read only with its reason")
        return self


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
    ``noise_multiple`` times the noise of one grid cell's value (:func:`cell_noise`)."""

    noise_multiple: float = Field(gt=0)
    basis: str = Field(min_length=1)


class Crosstalk(Contract):
    """ASTER SWIR crosstalk: the ASTER ``products`` are read only from a scene whose SWIR bands
    come from one of the crosstalk-corrected provider products ``corrected_by``."""

    products: list[str] = Field(min_length=1)
    corrected_by: list[str] = Field(min_length=1)
    basis: str = Field(min_length=1)


class NullModel(Contract):
    """How many surrogate sets the chance test draws, from which seed; the silica trends are
    counted on as many surrogate silica maps (``mineral_systems_null``)."""

    draws: int = Field(ge=19)
    seed: int = Field(ge=0)
    basis: str = Field(min_length=1)


class DryVegetation(Contract):
    """The dry-vegetation screen: where a scene's ``product`` (a cellulose band depth), with the
    share of its right shoulder times the same scene's ``aloh_product`` depth added back
    (:func:`cellulose_depth`), exceeds its own floor, the same scene's ``masks`` products are
    not read."""

    product: str = Field(min_length=1)
    featureless: float
    aloh_product: str | None = None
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
    crosstalk: Crosstalk
    null: NullModel
    dry_vegetation: DryVegetation
    references: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def systems_name_groups(self):
        aster = {
            i.product for g in self.groups.values() for i in g.indicators if i.source == "geology"
        }
        unknown = sorted(set(self.crosstalk.products) - aster)
        if unknown:
            raise ValueError(
                f"the crosstalk rule names no ASTER indicator of the library: {unknown}"
            )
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
    minimum_native_pixels: float = Field(default=4.0, ge=0)
    vegetation_ndvi: float = Field(default=VEGETATION_NDVI, gt=0, lt=1)
    minimum_valid_pixels: int = Field(default=100, ge=1)
    structures: list[Structure] = Field(default_factory=list)
    silica_trend: SilicaTrend = Field(default_factory=SilicaTrend)
    #: The independent pixel the size gate counts (audit SAT-03): ``local_footprint``
    #: (:func:`mineral_inputs.footprint_support_m`; on since the owner's decision of
    #: 15 December 2026) or ``warp_spacing``, the method before.
    pixel_support: Literal["warp_spacing", "local_footprint"] = "local_footprint"
    #: Where an indicator that detects its group answers before the group's next indicator
    #: (audit SAT-05): ``area``, the method of record, wherever it observes once it detects
    #: anything in the area, or ``site``, kept off by the owner's decision of 15 December 2026,
    #: only within ``site_radius_m`` of a cell it calls anomalous
    #: (``mineral_features.Combination``).
    indicator_priority: Literal["area", "site"] = "area"
    site_radius_m: float = Field(default=500.0, gt=0)
    #: Which acquisitions a reading's response names at a cell (audit SAT-06): ``cell``, only
    #: those of the dates that see the cell (on since the owner's decision of 15 December 2026),
    #: or ``reading``, the method before, all of its dates' (``mineral_features.Combination``).
    acquisition_lineage: Literal["reading", "cell"] = "cell"
    #: The cells a system's map, its chance test and the deposit evidence count as covered
    #: (audit SAT-02): ``any_group``, the method of record, wherever any of its groups is
    #: observed, or ``testable``, an alternative the owner has not approved, only where at least
    #: its minimum of groups could count once (:func:`covered_cells`).
    system_coverage: Literal["any_group", "testable"] = "any_group"
    #: The processing standard's values this specification changes, each with its reason.
    standard_exceptions: dict[str, str] = Field(default_factory=dict)

    def combination(self, grid: Grid) -> Combination:
        """How the mapping combines each group's readings on ``grid``."""

        site = self.indicator_priority == "site"
        return Combination(
            self.site_radius_m / abs(grid.transform.a) if site else None,
            self.acquisition_lineage == "cell",
        )

    def alternatives(self) -> dict[str, Any]:
        """The method settings that differ from the processing standard's, which the summary
        records; empty under the standard's method. The radius is recorded with the site rule,
        the only rule that reads it."""

        standard = operation_standard("interpretation.mineral-systems")
        found: dict[str, Any] = {
            name: getattr(self, name)
            for name in (
                "pixel_support",
                "indicator_priority",
                "acquisition_lineage",
                "system_coverage",
            )
            if getattr(self, name) != standard[name]
        }
        if self.indicator_priority == "site" and (
            "indicator_priority" in found or self.site_radius_m != standard["site_radius_m"]
        ):
            found["site_radius_m"] = self.site_radius_m
        if self.silica_trend.moments != standard["silica_trend"]["moments"]:
            found["silica_trend.moments"] = self.silica_trend.moments
        return found


def load_library(path: Path) -> Library:
    return Library.model_validate_json(Path(path).read_text(encoding="utf-8"))


# ---- indicators ----------------------------------------------------------------------------------
@dataclass
class Observation:
    """One indicator from one scene on the grid, with the cells it calls anomalous.

    ``threshold`` is the higher of ``percentile_threshold`` (the area percentile) and the
    physical ``floor`` (its median over the indicator's cells where the provider's uncertainty
    sets it cell by cell); ``screened_cells`` counts the cells the dry-vegetation screen
    removed; ``pixel_m`` is the size of the scene's own pixels (:func:`native_pixel_m`) and
    ``acquisition`` the acquisition it was read from. ``footprint_m`` is the independent pixel
    the size gate counts under ``pixel_support`` ``local_footprint``
    (:func:`footprint_support_m`); NaN under the method of record.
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
    acquisition: str = ""
    footprint_m: float = math.nan

    @property
    def support_m(self) -> float:
        """The indicator's independent pixel: the larger of its delivered pixel and the band
        sampling it records, or ``footprint_m`` where that is set."""

        if math.isfinite(self.footprint_m):
            return self.footprint_m
        if self.floor is None or not math.isfinite(self.floor.noise.support_m):
            return self.pixel_m
        return max(self.pixel_m, self.floor.noise.support_m)

    @property
    def floor_value(self) -> float:
        """The floor, its median over the indicator's cells where it varies cell by cell."""

        if self.floor is None:
            return -math.inf
        return _floor_value(self.floor, self.values)

    @property
    def provider_noise(self) -> float | None:
        """The median over the indicator's cells of the provider's uncertainty of one cell's
        value; none where the provider records none."""

        if self.floor is None or self.floor.provider is None:
            return None
        return _median(np.where(np.isfinite(self.values), self.floor.provider, np.nan))

    @property
    def binding(self) -> str:
        """Which constraint sets the threshold: the area percentile, the image's noise floor or
        the provider's uncertainty."""

        if self.floor is None or self.percentile_threshold >= self.floor_value:
            return "percentile"
        provider = self.provider_noise
        if provider is not None and provider > self.floor.noise.cell:
            return "provider uncertainty"
        return "noise floor"


def _median(values: np.ndarray) -> float:
    finite = values[np.isfinite(values)]
    return float(np.median(finite)) if finite.size else math.nan


def _floor_value(floor: Floor, values: np.ndarray) -> float:
    cells = floor.cells
    if np.ndim(cells) == 0:
        return float(cells)
    return _median(np.where(np.isfinite(values), cells, np.nan))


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
    return np.isfinite(values) & (values > np.maximum(threshold, floor.cells)), threshold


@dataclass
class _Candidate:
    scene: str
    sensor: str
    product: Product | None
    values: np.ndarray
    noise: Noise
    sources: list[dict[str, str]]
    pixel_m: float
    surface: bool = True
    acquisition: str = ""
    provider: np.ndarray | None = None
    footprint_m: float = math.nan


def provider_sigma(product: Product, grid: Grid) -> tuple[np.ndarray, Path] | None:
    """The standard deviation of a continuum band depth's value in each grid cell from the
    uncertainty its provider records for each band and pixel (EMIT L2A's), with the file it
    was read from: propagated through the depth on the product's own pixels
    (``spectral_features.continuum_depth_sigma``) and averaged onto the grid as the depth is.
    The averaging is not taken to reduce it, because a provider's uncertainty is largely shared
    between neighbouring pixels (the atmosphere and the calibration). None where the product is
    no continuum depth or its inputs record no uncertainty."""

    import rasterio

    from mining_pipeline.core.remote_sensing.spectral_features import continuum_depth_sigma
    from mining_pipeline.core.spatial.raster_writers import read_physical

    if product.contract is None:
        return None
    try:
        record = json.loads(product.contract.read_text(encoding="utf-8"))
        parameters = json.loads(record["provenance"]["parameters_json"])
        if parameters["definition"]["method"] != "continuum_band_depth":
            return None
        inputs = {
            str(item["quantity"]): product.contract.parent / str(item["path"])
            for item in parameters["input_products"]
        }
        bands = [int(band) for band in parameters["selected_bands"]]
        left, centre, right = (float(w) for w in parameters["selected_wavelengths_um"])
    except OSError, KeyError, TypeError, ValueError:
        return None
    reflectance = inputs.get("surface_reflectance")
    uncertainty = inputs.get("reflectance_uncertainty")
    if reflectance is None or uncertainty is None or not uncertainty.is_file():
        return None
    with rasterio.open(reflectance) as values, rasterio.open(uncertainty) as sigma:
        cube = read_physical(values, bands).filled(np.nan)
        errors = read_physical(sigma, bands).filled(np.nan)
        transform, crs = values.transform, values.crs
    fraction = (centre - left) / (right - left)
    depth_sigma = continuum_depth_sigma(
        (cube[0], cube[1], cube[2]), (errors[0], errors[1], errors[2]), fraction
    )
    return array_on_grid(depth_sigma, transform, crs, grid), uncertainty


def _product_candidate(product: Product, grid: Grid, footprint: bool) -> _Candidate:
    """One product on the grid, with the noise of one cell's value measured on its own pixels
    and, where its provider records one, its value's uncertainty (:func:`provider_sigma`); with
    its :func:`footprint_support_m` where ``footprint``."""

    from mining_pipeline.core.datasets.fingerprints import sha256_file

    pixel = native_pixel_m(product.path, grid)
    noise = cell_noise(
        native_window(product.path, grid),
        pixel,
        recorded_support_m(product.path),
        abs(grid.transform.a),
        smoothed=product.smoothed,
    )
    sources = [_source(product)]
    provider = provider_sigma(product, grid)
    if provider is not None:
        sources.append(
            {
                "run": product.run,
                "scene": product.scene,
                "path": str(provider[1]),
                "sha256": sha256_file(provider[1]),
            }
        )
    return _Candidate(
        product.scene,
        product.sensor,
        product,
        on_grid(product.path, grid),
        noise,
        sources,
        pixel,
        product.surface,
        product.acquisition,
        None if provider is None else provider[0],
        footprint_support_m(product.path, product.contract, grid) if footprint else math.nan,
    )


def _emissivity_candidates(indicator, products, by_key, grid, footprint) -> list[_Candidate]:
    """The emissivity index of every satellite scene that publishes all five ASTER-band
    emissivities, on the grid, with its noise measured on the scene's own pixels; with the
    coarsest of its bands' :func:`footprint_support_m` where ``footprint``."""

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
        first = next(iter(found.values()))
        native = {band: native_window(p.path, grid) for band, p in found.items()}
        shapes = {array.shape for array in native.values()}
        pixel = native_pixel_m(first.path, grid)
        noise = cell_noise(
            emissivity_index(index, native) if len(shapes) == 1 else np.full((0, 0), np.nan),
            pixel,
            recorded_support_m(first.path),
            abs(grid.transform.a),
            smoothed=first.smoothed,
        )
        out.append(
            _Candidate(
                scene,
                first.sensor,
                None,
                emissivity_index(index, {band: on_grid(p.path, grid) for band, p in found.items()}),
                noise,
                [_source(p) for p in found.values()],
                pixel,
                acquisition=first.acquisition,
                footprint_m=max(
                    footprint_support_m(p.path, p.contract, grid) for p in found.values()
                )
                if footprint
                else math.nan,
            )
        )
    return out


def right_shoulder_share(contract: Path | None) -> float | None:
    """The weight of the right shoulder in the continuum at the centre of a three-band
    continuum depth, (centre - left) / (right - left), from the band positions its scientific
    contract records; None where the contract records none."""

    if contract is None:
        return None
    try:
        record = json.loads(Path(contract).read_text(encoding="utf-8"))
        definition = json.loads(record["provenance"]["parameters_json"])["definition"]
        left, centre, right = (float(definition[k]) for k in ("left_um", "center_um", "right_um"))
    except OSError, KeyError, TypeError, ValueError:
        return None
    return (centre - left) / (right - left) if left < centre < right else None


def cellulose_depth(depth: np.ndarray, aloh: np.ndarray, share: float) -> np.ndarray:
    """The cellulose depth with the AlOH absorption at its right shoulder added back: a 2.20 um
    absorption lowers the 2.21 um shoulder and with it the continuum at 2.10 um by ``share``
    times its depth, which lowers the cellulose depth by as much (the library's
    ``dry_vegetation`` basis)."""

    return depth + share * aloh


def observations(
    library: Library,
    groups: list[str],
    products: list[Product],
    grid: Grid,
    spec: MineralSystemsSpec,
    notes: list[str],
    screens: dict[str, dict[str, Any]] | None = None,
) -> list[Observation]:
    """Every declared indicator found in the runs, scene by scene, on the grid.

    An ASTER L1B indicator is masked where its own scene's NDVI exceeds ``vegetation_ndvi``;
    the satellite run's products carry their adapters' own masks. An ASTER index the library's
    ``crosstalk`` rule names is read only from a scene whose SWIR bands come from a
    crosstalk-corrected product. A product the library's dry-vegetation screen names is read
    only where its own scene's cellulose depth, corrected for the AlOH absorption at its right
    shoulder, stays within that depth's floor, and not at all from a scene that has no
    cellulose depth; ``screens`` receives each scene's screen record. Each indicator's floor
    stands on the noise of one grid cell's value (:func:`cell_noise`), or where the provider
    records the value's uncertainty and it is larger, on that (:func:`provider_sigma`).
    """

    by_key: dict[tuple[str, str], list[Product]] = {}
    for product in products:
        by_key.setdefault((product.run, product.key), []).append(product)
    vegetation: dict[str, np.ndarray | None] = {}
    multiple = library.anomaly.noise_multiple
    cell = abs(grid.transform.a)
    screens = {} if screens is None else screens

    def of_scene(run: str, key: str | None, scene: str) -> Product | None:
        return next((p for p in by_key.get((run, key or ""), []) if p.scene == scene), None)

    def vegetated(scene: str) -> np.ndarray | None:
        if scene not in vegetation:
            ndvi = of_scene("geology", "VNIR_NDVI", scene)
            vegetation[scene] = (
                on_grid(ndvi.path, grid) > spec.vegetation_ndvi if ndvi is not None else None
            )
        return vegetation[scene]

    dry: dict[str, np.ndarray | None] = {}

    def dry_vegetation(scene: str) -> np.ndarray | None:
        """Where the scene's corrected cellulose depth exceeds its floor or is unknown; None
        where the scene has no cellulose depth."""

        if scene not in dry:
            screen = library.dry_vegetation
            product = of_scene("satellite", screen.product, scene)
            if product is None:
                dry[scene] = None
                return None
            values, native = on_grid(product.path, grid), native_window(product.path, grid)
            aloh = of_scene("satellite", screen.aloh_product, scene)
            share = right_shoulder_share(product.contract)
            corrected = False
            if aloh is not None and share is not None:
                aloh_native = native_window(aloh.path, grid)
                if aloh_native.shape == native.shape:
                    values = cellulose_depth(values, on_grid(aloh.path, grid), share)
                    native = cellulose_depth(native, aloh_native, share)
                    corrected = True
            if not corrected:
                notes.append(
                    f"{screen.product} of {scene}: read without the AlOH correction of its right "
                    f"shoulder (no {screen.aloh_product} on its grid, or no band positions in its "
                    "contract), so dry vegetation over clay ground may pass the screen"
                )
            noise = cell_noise(
                native,
                native_pixel_m(product.path, grid),
                recorded_support_m(product.path),
                cell,
                smoothed=product.smoothed,
            )
            floor = indicator_floor(values, screen.featureless, noise, multiple)
            dry[scene] = ~(np.isfinite(values) & (values <= floor.value))
            finite = values[np.isfinite(values) & grid.inside]
            screens[scene] = {
                "product": screen.product,
                "aloh_corrected": corrected,
                "right_shoulder_share": None if share is None else round(share, 4),
                "noise": _number(noise.cell),
                "floor": _number(floor.value),
                "median": _number(float(np.median(finite))) if finite.size else None,
                "cells_screened": int((dry[scene] & grid.inside & np.isfinite(values)).sum()),
            }
        return dry[scene]

    corrected_by = library.crosstalk.corrected_by
    footprint = spec.pixel_support == "local_footprint"
    out = []
    for group in groups:
        for indicator in library.groups[group].indicators:
            if indicator.product is not None:
                candidates = []
                for p in by_key.get((indicator.source, indicator.product), []):
                    if (
                        indicator.source == "geology"
                        and indicator.product in library.crosstalk.products
                        and p.bands_from not in corrected_by
                    ):
                        notes.append(
                            f"{indicator.key} of {p.scene}: its SWIR bands come from "
                            f"{p.bands_from or 'an unrecorded product'}, not from a "
                            f"crosstalk-corrected product ({', '.join(corrected_by)}), and band "
                            "5, the band it measures, carries band 4's crosstalk; not used"
                        )
                        continue
                    candidates.append(_product_candidate(p, grid, footprint))
            else:
                candidates = _emissivity_candidates(indicator, products, by_key, grid, footprint)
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
                floor = indicator_floor(
                    values, indicator.featureless, c.noise, multiple, surface=c.surface,
                    provider=c.provider,
                )  # fmt: skip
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
                        max(percentile_threshold, _floor_value(floor, values)),
                        c.sources,
                        percentile_threshold,
                        floor,
                        screened,
                        c.pixel_m,
                        c.acquisition,
                        c.footprint_m,
                    )
                )
    return out


def _number(value: float | None) -> float | None:
    return None if value is None or not math.isfinite(value) else round(float(value), 6)


def _source(product: Product) -> dict[str, str]:
    return {
        "run": product.run,
        "scene": product.scene,
        "path": str(product.path),
        "sha256": product.sha256,
    }


# ---- maps ----------------------------------------------------------------------------------------
def _acquisition(o: Observation) -> str:
    """The acquisition an observation was read from; for a product built without one, its
    sensor and scene (:func:`acquisition_of`)."""

    return o.acquisition or acquisition_of(o.sensor, (), o.scene)


def group_maps(
    groups: list[str],
    found: list[Observation],
    grid: Grid,
    notes: list[str] | None = None,
    combination: Combination = Combination(),
) -> dict[str, GroupMap]:
    """Each group's map from its indicators (``mineral_features.GroupMap.of``): the scenes of
    one indicator are its dates, combined first, and at each cell the group takes the answer of
    its first indicator that observes it and detects anything in the area. A reading responds
    to its indicator's features and to the acquisitions of its dates, and its pixel is the
    coarsest of its dates' independent pixels. ``found`` holds each group's indicators in the
    order its library declares them, most specific first, as :func:`observations` lists them;
    ``notes`` receives each indicator that detects nothing and so answers nowhere;
    ``combination`` is the method of record unless a specification turns an alternative on
    (``MineralSystemsSpec.combination``)."""

    maps = {}
    for group in groups:
        dates: dict[str, list[Observation]] = {}
        for o in found:
            if o.group == group:
                dates.setdefault(o.indicator.key, []).append(o)
        readings = []
        for key, scenes in dates.items():
            reading = Reading(
                (
                    *scenes[0].indicator.responds_to,
                    *sorted({ACQUISITION + _acquisition(o) for o in scenes}),
                ),
                [np.isfinite(o.values) & grid.inside for o in scenes],
                [o.anomalous for o in scenes],
                [o.values for o in scenes],
                max((o.support_m for o in scenes if math.isfinite(o.support_m)), default=math.nan),
                [ACQUISITION + _acquisition(o) for o in scenes],
                [o.support_m for o in scenes],
            )
            if notes is not None and reading.observed.any() and not reading.agreed().any():
                notes.append(
                    f"{key} ({group}): calls no cell of the area anomalous once its dates are "
                    "combined, so it answers nowhere and the group's next indicator decides"
                )
            readings.append(reading)
        maps[group] = GroupMap.of((grid.height, grid.width), readings, combination)
    return maps


def system_support(system: System, maps: dict[str, GroupMap], grid: Grid):
    """Per cell, how many of the system's groups are anomalous, each feature and acquisition
    counted once (255 where none is observed), and how many are observed."""

    shape = (grid.height, grid.width)
    support = feature_support(system.groups, maps, shape)
    observable = np.zeros(shape, np.int16)
    for group in system.groups:
        observable += maps[group].observed
    raster = np.where((observable > 0) & grid.inside, support, 255).astype(np.uint8)
    return raster, observable


#: What each share of :func:`support_states` measures, which the record repeats.
SUPPORT_STATES_BASIS = (
    "Shares of the area: any_group_observed where any of the system's groups has a value (the "
    "coverage the system raster and the chance test use under the method of record); "
    "groups_observable where at least the system's minimum of groups has a value; testable where "
    "at least that many groups could count once each were the cell to hold every group's "
    "response, each group answered by any reading that could answer it there (the first that "
    "observes the cell and detects anything in the area, or one before it that detects nothing) "
    "(capacity/<system>.tif, mineral_features.capacity_support; the "
    "coverage under system_coverage testable). Only a testable cell can show the system; elsewhere "
    "its absence is untested, and even a testable cell without it is not shown to lack it, "
    "since a group anomalous only relative to the area may be present below its floor."
)


def support_states(system: System, maps: dict[str, GroupMap], grid: Grid, observable):
    """The system's capacity raster (the most groups that could count once each; 255 where
    none is observed) and the shares of the area observed, observable and testable."""

    shape = (grid.height, grid.width)
    capacity = capacity_support(system.groups, maps, shape)
    seen = (observable > 0) & grid.inside
    inside = max(int(grid.inside.sum()), 1)

    def share(cells):
        return round(float((cells & grid.inside).sum()) / inside, 4)

    states = {
        "any_group_observed": share(seen),
        "groups_observable": share(observable >= system.minimum_groups),
        "testable": share(capacity >= system.minimum_groups),
        "basis": SUPPORT_STATES_BASIS,
    }
    return np.where(seen, capacity, 255).astype(np.uint8), states


#: Each cell's support for a system (``support/<system>.tif``, :func:`support_state`): the
#: three states :data:`SUPPORT_STATES_BASIS` measures, kept apart cell by cell. Only a testable
#: cell can show the system or fail to; the others say why its absence there is untested.
SUPPORT_STATE_CLASSES = {
    1: "a group observed, fewer than the system's minimum of groups observed",
    2: "the minimum of groups observed, but fewer could count once each (not testable)",
    3: "testable: at least the minimum of groups could count once each",
    255: "none of the system's groups observed",
}


def support_state(system: System, capacity: np.ndarray, observable: np.ndarray) -> np.ndarray:
    """:data:`SUPPORT_STATE_CLASSES` of each cell, from the system's capacity raster
    (:func:`support_states`, 255 where none of its groups is observed) and how many of its
    groups observe each cell. A group counts in the capacity only where it is observed, so the
    states nest: every testable cell has its minimum of groups observed."""

    seen = capacity != 255
    state = np.where(seen, 1, 255)
    state = np.where(seen & (observable >= system.minimum_groups), 2, state)
    state = np.where(seen & (capacity >= system.minimum_groups), 3, state)
    return state.astype(np.uint8)


def covered_cells(system: System, raster: np.ndarray, capacity: np.ndarray, rule: str):
    """The cells a system's coverage is counted over: those its raster observes (any of its
    groups has a value), or, under the ``testable`` rule (audit SAT-02), only those where at
    least its minimum of groups could count once (``capacity``, :func:`support_states`). A cell
    that shows the system is always testable, so the rule moves only the denominator of a
    coverage, never a cell that reaches the minimum."""

    seen = raster != 255
    if rule == "testable":
        return seen & (capacity != 255) & (capacity >= system.minimum_groups)
    return seen


def area_limits(grid: Grid, spec: MineralSystemsSpec) -> Limits:
    """The least candidate area, zone and silica trend: ``minimum_polygon_area_m2`` in grid
    cells and ``minimum_native_pixels`` of the coarsest sensor's own pixels it rests on, so an
    area drawn from 100 m ASTER GED pixels holds four of them, not the 2 ha that two hold."""

    return Limits(
        max(1, math.ceil(spec.minimum_polygon_area_m2 / grid.cell_area - 1e-9)),
        spec.minimum_native_pixels,
    )


def candidate_polygons(name: str, system: System, raster, maps, grid: Grid, limits: Limits):
    """Connected cells where at least ``minimum_groups`` of the system's groups are anomalous,
    each feature and acquisition counted once, that reach ``limits``
    (``mineral_features.candidate_cells``), each with the groups present inside it;
    ``groups_count`` counts them as the map does, ``shared_features`` and
    ``shared_acquisitions`` name what two of them share there, and ``native_pixels`` how many
    of its coarsest sensor's own pixels it spans. Returns the candidates and their cells."""

    import geopandas as gpd

    from mining_pipeline.core.remote_sensing.mineral_features import native_weights

    keep, labels, count = candidate_cells(
        system.groups, system.minimum_groups, maps, grid.inside, grid.cell_area, limits,
        np.where(raster == 255, 0, raster),
    )  # fmt: skip
    kept = np.unique(labels[keep])
    shown = shown_by_part(system.groups, maps, np.where(keep, labels, 0), count)
    pixels = np.bincount(
        labels.ravel(),
        weights=native_weights(system.groups, maps, grid.cell_area).ravel(),
        minlength=count + 1,
    )
    records: list[dict[str, Any]] = []
    for k in kept:
        cells = labels == k
        present = shown[k]
        records.append(
            {
                "system": name,
                "label": system.label,
                "groups_anomalous": ", ".join(present),
                "groups_count": independent_count(present),
                "shared_features": shared_features(present),
                "shared_acquisitions": shared_acquisitions(present),
                "groups_declared": len(system.groups),
                "max_support": int(raster[cells].max()),
                "cells": int(cells.sum()),
                "native_pixels": round(float(pixels[k]), 1),
                "area_ha": float(cells.sum() * grid.cell_area / 10000.0),
                "geometry": cells_outline(cells, grid),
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
        "shared_acquisitions",
        "groups_declared",
        "max_support",
        "cells",
        "native_pixels",
        "area_ha",
        "geometry",
    ]
    frame = gpd.GeoDataFrame(records, columns=columns, geometry="geometry", crs=grid.crs)  # ty: ignore[no-matching-overload]
    return frame, keep


def ranked_systems(library: Library, systems: list[str]) -> list[str]:
    """The deposit systems a zone is ranked against: quartz veins are a feature, not a model."""

    return [s for s in systems if library.systems[s].groups != ["silica"]]


def _shown(declared: dict[str, list[str]], names, zone) -> list[str]:
    """The groups the zone shows that any of the systems ``names`` declares, in their order."""

    every = dict.fromkeys(g for name in names for g in declared[name])
    return [g for g in every if g in zone.shown]


def assemblage_ranking(
    library: Library,
    systems: list[str],
    maps: dict[str, GroupMap],
    candidates: dict[str, np.ndarray],
    grid: Grid,
):
    """Each zone, a connected part of the deposit systems' candidate areas (``candidates``,
    each system's cells), with how much of each system's assemblage it holds, best match first.

    A system's share is the overlap (Jaccard similarity) of the groups present in the zone with
    the system's declared assemblage, each feature and acquisition counted once
    (:func:`zone_share`). A group the zone shows that the system does not predict lowers it, so
    a small assemblage cannot win a zone that shows more than it explains; a declared group the
    zone does not show lowers it too, and a group no sensor observed there counts as not shown,
    so a system cannot rank first because its distinguishing groups went unseen. A zone is
    labelled only with a system that has a candidate area in it, one whose own criterion the
    zone meets; systems sharing its best share are a tie (``most_like`` is :data:`TIE`, the
    tied systems in ``most_like_systems`` in the library's order), never broken by name or by
    the number of groups matched. Every other observed system's share is in ``ranking``, marked
    where it has no candidate area in the zone. Quartz veins are a feature, not a deposit model,
    and are not ranked. The ranking is a similarity of surface assemblages, not a
    classification: the groups overlap between systems (sericite in porphyry, epithermal, VMS
    and greisen; silica in several).
    """

    import geopandas as gpd

    ranked = ranked_systems(library, systems)
    declared = {name: library.systems[name].groups for name in ranked}
    labels, found = zones(declared, maps, {name: candidates[name] for name in ranked})
    records: list[dict[str, Any]] = []
    for zone in found:
        best = zone.best
        if best is None:
            continue
        tied = zone.most_like
        eligible = [
            (round(share, SHARE_DECIMALS), name)
            for share, _, name in zone.scores
            if name in zone.candidates
        ]
        lower = max((share for share, _ in eligible if share < best), default=None)
        runner = [name for share, name in eligible if share == lower] if lower is not None else []

        ordered = sorted(zone.scores, key=lambda item: -round(item[0], SHARE_DECIMALS))
        records.append(
            {
                "most_like": tied[0] if len(tied) == 1 else TIE,
                "most_like_systems": ", ".join(tied),
                "most_like_label": " = ".join(library.systems[name].label for name in tied),
                "most_like_share": best,
                "most_like_groups": ", ".join(_shown(declared, tied, zone)),
                "runner_up": ", ".join(runner),
                "runner_up_share": lower,
                "shared_groups": ", ".join(
                    g for g in _shown(declared, tied, zone) if g in _shown(declared, runner, zone)
                ),
                "shared_features": shared_features(zone.shown),
                "shared_acquisitions": shared_acquisitions(zone.shown),
                "candidate_systems": ", ".join(zone.candidates),
                "ranking": "; ".join(
                    f"{name} {share:.2f}"
                    + ("" if name in zone.candidates else " (no candidate area)")
                    for share, _, name in ordered
                ),
                "area_ha": float(zone.cells * grid.cell_area / 10000.0),
                "geometry": cells_outline(labels == zone.label, grid),
            }
        )
    records.sort(key=lambda r: (-float(r["most_like_share"]), -float(r["area_ha"])))
    for i, record in enumerate(records, 1):
        record["zone_id"] = f"ZONE-{i:03d}"
    columns = [
        "zone_id",
        "most_like",
        "most_like_systems",
        "most_like_label",
        "most_like_share",
        "most_like_groups",
        "runner_up",
        "runner_up_share",
        "shared_groups",
        "shared_features",
        "shared_acquisitions",
        "candidate_systems",
        "ranking",
        "area_ha",
        "geometry",
    ]
    return gpd.GeoDataFrame(records, columns=columns, geometry="geometry", crs=grid.crs)  # ty: ignore[no-matching-overload]


# ---- the whole map -------------------------------------------------------------------------------
def indicator_record(o: Observation) -> dict[str, Any]:
    """What the summary records of one indicator: its feature, its acquisition, its floor with
    what it stands on (the featureless value or the area median, and the noise of one grid
    cell's value, from its support pixel's noise and how many support pixels a cell averages, or
    the provider's uncertainty where that is larger), the percentile threshold, which of them
    binds and the cells it calls anomalous."""

    floor = o.floor
    noise = None if floor is None else floor.noise
    return {
        "group": o.group,
        "indicator": o.indicator.key,
        "feature": o.indicator.feature,
        "also_responds_to": sorted(o.indicator.also_responds_to),
        "basis": o.indicator.basis,
        "scene": o.scene,
        "sensor": o.sensor,
        "acquisition": o.acquisition,
        "surface_quantity": None if o.product is None else o.product.surface,
        "bands_from": None if o.product is None else o.product.bands_from,
        "threshold": _number(o.threshold),
        "percentile_threshold": _number(o.percentile_threshold),
        "featureless": o.indicator.featureless,
        "floor_basis": None if floor is None else floor.basis,
        "floor_baseline": None if floor is None else _number(floor.baseline),
        "noise": None if noise is None else _number(noise.cell),
        "noise_support_pixel": None if noise is None else _number(noise.pixel),
        "support_m": None if noise is None else _number(noise.support_m),
        "support_pixels_per_cell": None if noise is None else _number(noise.per_cell),
        "provider_noise": _number(o.provider_noise),
        "noise_multiple": None if floor is None else floor.multiple,
        "floor": None if floor is None else _number(o.floor_value),
        "binding": o.binding,
        "dry_vegetation_screened_cells": o.screened_cells,
        "valid_cells": int(np.isfinite(o.values).sum()),
        "anomalous_cells": int(o.anomalous.sum()),
        "sources": o.sources,
    } | ({"footprint_support_m": _number(o.footprint_m)} if math.isfinite(o.footprint_m) else {})


def group_record(group: Group, found: GroupMap, grid: Grid) -> dict[str, Any]:
    """What the summary records of one group: the share of the area that observes it, its
    anomalous cells and their share of its observed cells, which says how much of the group's
    own ground the anomaly rule calls anomalous once its indicators and dates are combined."""

    observed, anomalous = int(found.observed.sum()), int(found.anomalous.sum())
    record: dict[str, Any] = {
        "label": group.label,
        "observed_fraction": round(observed / int(grid.inside.sum()), 4),
        "anomalous_cells": anomalous,
        "anomalous_fraction": round(anomalous / observed, 4) if observed else None,
    }
    if found.combination.site_radius_cells is not None:
        record["answer_states"] = answer_states(found, grid)
    return record


def answer_states(found: GroupMap, grid: Grid) -> dict[str, int]:
    """The area's cells by what answered the group there, recorded under the site rule
    (audit SAT-05): no reading has a value (``no_data``); readings have values but none detects
    the group near enough to answer (``no_capability``); a reading answers and calls the group
    not anomalous (``no_signal``) or anomalous (``anomalous``); the answering reading was not
    the first to observe the cell (``fallback``); and the answer is not anomalous where a
    reading that did not answer calls the cell anomalous (``overruled``)."""

    inside = grid.inside
    answered = found.observed if found.answered is None else found.answered

    def count(cells: np.ndarray | None) -> int:
        return 0 if cells is None else int((cells & inside).sum())

    return {
        "no_data": count(~found.observed),
        "no_capability": count(found.observed & ~answered),
        "no_signal": count(answered & ~found.anomalous),
        "anomalous": count(found.anomalous),
        "fallback": count(found.fallback),
        "overruled": count(found.overruled),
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
    screens: dict[str, dict[str, Any]] = {}
    found = observations(library, groups, products, grid, spec, notes, screens)
    maps = group_maps(groups, found, grid, notes, spec.combination(grid))
    for group in groups:
        unmapped = library.groups[group].unmapped
        if unmapped:
            notes.append(f"{group}: no indicator is read, so it is never observed: {unmapped}")
    limits = area_limits(grid, spec)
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
    candidate_areas = {}
    coverage = {}
    for name in systems:
        system = library.systems[name]
        raster, observable = system_support(system, maps, grid)
        capacity, states = support_states(system, maps, grid, observable)
        coverage[name] = covered_cells(system, raster, capacity, spec.system_coverage)
        raster = np.where(coverage[name], raster, 255).astype(np.uint8)
        path = write_index_raster(
            raster,
            grid.profile,
            output / "systems" / f"{name}.tif",
            description=f"{system.label}: groups anomalous of {len(system.groups)}",
            metadata={
                "classes": "number of the system's groups anomalous, each feature and "
                "acquisition counted once; 255 "
                + (
                    "fewer than its minimum of groups could count once (not testable)"
                    if spec.system_coverage == "testable"
                    else "none observed"
                )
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
        states["capacity_path"] = (
            write_index_raster(
                capacity,
                grid.profile,
                output / "capacity" / f"{name}.tif",
                description=f"{system.label}: groups that could count once each",
                metadata={
                    "classes": "most of the system's groups that could count once each, "
                    "any reading that could answer it at the cell; 255 none observed"
                },
            )
            .relative_to(output)
            .as_posix()
        )
        states["support_state_path"] = (
            write_index_raster(
                support_state(system, capacity, observable),
                grid.profile,
                output / "support" / f"{name}.tif",
                description=f"{system.label}: where it is observed, observable and testable",
                metadata={
                    "classes": "; ".join(
                        f"{code} {meaning}" for code, meaning in SUPPORT_STATE_CLASSES.items()
                    )
                },
            )
            .relative_to(output)
            .as_posix()
        )
        candidates, candidate_areas[name] = candidate_polygons(
            name, system, raster, maps, grid, limits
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
            "support_states": states,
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
    ranking = assemblage_ranking(library, systems, maps, candidate_areas, grid)
    from mining_pipeline.core.remote_sensing.mineral_systems_null import permutation_null

    null = permutation_null(
        library, systems, ranked_systems(library, systems), maps, grid, ranking, limits,
        coverage if spec.system_coverage == "testable" else None,
    )  # fmt: skip
    for name in systems:
        summary_systems[name]["coverage"] = null.systems[name]
    for column, key in (
        ("null_median_share", "null_median"),
        ("null_p95_share", "null_p95"),
        ("null_percentile", "null_percentile"),
        ("p_value", "p_value"),
        ("p_value_adjusted", "p_value_adjusted"),
    ):
        ranking[column] = [item[key] for item in null.zones]
    frames["assemblage_ranking"] = ranking
    trends = axes = trend_chance = None
    attribution = []
    if "silica" in maps:
        trends, axes = silica_trends(maps["silica"], grid, spec.silica_trend, limits)
        frames["silica_trends"] = trends
        frames["silica_trend_axes"] = axes
        trend_chance = silica_trend_chance(
            maps["silica"], grid, spec.silica_trend, limits, library.null
        )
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
        "minimum_native_pixels": spec.minimum_native_pixels,
        **({"method_alternatives": spec.alternatives()} if spec.alternatives() else {}),
        "library": {
            "version": library.version,
            "basis": library.basis,
            "references": library.references,
        },
        "features": {name: feature.label for name, feature in library.features.items()},
        "dry_vegetation": library.dry_vegetation.model_dump() | {"scenes": screens},
        "crosstalk": library.crosstalk.model_dump(),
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
                key: None
                if isinstance(row[key], float) and not math.isfinite(row[key])
                else row[key]
                for key in (
                    "zone_id",
                    "most_like",
                    "most_like_systems",
                    "most_like_share",
                    "runner_up",
                    "runner_up_share",
                    "shared_groups",
                    "shared_features",
                    "shared_acquisitions",
                    "candidate_systems",
                    "null_median_share",
                    "null_percentile",
                    "p_value",
                    "p_value_adjusted",
                    "area_ha",
                )
            }
            for row in ranking.head(20).to_dict("records")
        ],
        "structure_attribution": attribution,
        "notes": notes,
        "qualification": (
            "Descriptive review context: neither the deposit maps nor the deposit hypotheses "
            "score this mapping. An indicator is anomalous in the top "
            f"{100 - spec.percentile:g} % of its own values inside the area and above its "
            "floor, its featureless value (the area's median where it has none or is read from "
            f"top-of-atmosphere reflectance) plus {library.anomaly.noise_multiple:g} times the "
            "noise of one grid cell's value, so every area shows its relatively strongest "
            "responses that rise above the noise. ASTER indices that measure SWIR band 5 ("
            f"{', '.join(library.crosstalk.products)}) are read only from SWIR corrected for "
            f"crosstalk ({', '.join(library.crosstalk.corrected_by)}). An indicator read on "
            "several dates counts where at least half of the dates observing a cell, and at "
            "least two where two or more observe it, call it anomalous. A group takes, at each "
            "cell, the answer of its most specific indicator that observes the cell and detects "
            "anything in the area. Groups seen only through one shared absorption feature, or "
            "read only from one acquisition, count once. Candidate areas and zones cover at "
            f"least {spec.minimum_polygon_area_m2 / 10000:g} ha and "
            f"{spec.minimum_native_pixels:g} pixels of their coarsest sensor. A zone is "
            "labelled only with a system that has a candidate area in it, and systems sharing "
            "its best share are reported as a tie. Each system's coverage and each zone's "
            f"ranking are reported against {library.null.draws} surrogate maps that keep the "
            "spectra and cross-spectra of the indicators' rank-normalised values, but not the "
            "indicators' own values or their anomaly maps' overlaps, so a p-value is relative "
            "to that surrogate model alone; p-values are adjusted for the number of systems and "
            "of zones tested together (Benjamini-Hochberg). "
            + ("" if trend_chance is None else f"{trend_chance['reading']} ")
            + (
                "This mapping is a comparison: it reads settings other than the processing "
                f"standard's ({', '.join(f'{k} {v}' for k, v in spec.alternatives().items())}), "
                "not the method of record. "
                if spec.alternatives()
                else ""
            )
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
