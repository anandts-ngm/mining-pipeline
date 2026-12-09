"""The satellite package's sheets: a ``remote-sensing.process`` run drawn as A4 map sheets.

After a summary of the run's scenes and products, every sheet is a map page of the layout every
map package shares (``sheet_package.map_page``): one map, large on the left, and a column beside
it holding the colour bar or the key, the north arrow and the notes. A page draws one thing: one
scene's coverage of the licence, its ground drawn by what its masks hold (usable, cloud and
shadow, water, vegetation, or only where it holds a value); one date of the Sentinel-2 natural
colour or of any other colour composite; the natural colour closer over one detail area; or one
date of one analytical product, with what it measures and what it does not
(``satellite_readings``). A product the run holds on several dates has a page per date, the most
complete first (:func:`by_completeness`), all on one stretch so the dates compare. Emissivity is
drawn band by band, each on its own stretch, and a group's provider mineral classes are drawn
cell by cell in their own colours, never blended, with the group's band depth on the page after.
Every product is drawn at its own grid, a pixel per cell, a raster stored in another CRS warped
by nearest neighbour (``map_sheets.raster_in_crs``). Nothing here computes a scientific quantity:
the stretches and the shares of the licence describe what is drawn.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.products import (
    color_ramps,
    map_sheets,
    package_frame,
    sheet_package,
    sheet_tables,
)
from mining_pipeline.products.mineral_systems import class_rgba
from mining_pipeline.products.satellite_background import NATURAL_COLOUR_MAXIMUM, srgb_image
from mining_pipeline.products.satellite_readings import (
    measure,
    reading,
    recorded,
    sentences,
    title,
    wavelengths,
)
from mining_pipeline.products.satellite_run import Product, SatelliteRun, Scene

__all__ = [
    "MASK_CLASSES",
    "Drawing",
    "Page",
    "by_completeness",
    "composite_limits",
    "drawn",
    "natural_rgba",
    "plan",
    "prepare",
    "provider_classes",
    "scene_label",
    "sheets",
    "usable_text",
]

#: The type of a class map's key, and how far right it may reach on the sheet where it runs
#: down beside the north arrow (``sheet_package.ARROW``); a key ending above the arrow takes the
#: column's whole width.
CLASS_KEY_SIZE = 5.6
CLASS_KEY_RIGHT = 0.9
#: How opaque a product is drawn over the ground beneath it, as the magnetics package draws grids.
PRODUCT_OPACITY = 0.85
#: The smallest side of a detail area's frame, as the mineral-system package's detail sheets.
AREA_SPAN_M = 1500.0
#: Quantities drawn on sheets of their own, a sheet per date, its dates on one stretch.
#: Uncertainty, fit, quality and other diagnostic layers are not drawn; they are in the QGIS
#: project.
SCALAR_QUANTITIES = frozenset(
    {
        "spectral_index",
        "ndvi",
        "surface_temperature",
        "mineral_band_depth",
        "surface_reflectance",
        "toa_reflectance",
        "spectral_group_count",
    }
)
NATURAL_COLOUR = "NaturalRGB"
USABLE_MASK = "UsablePixelMask"
#: The ground of a scene, by what its masks hold: each class's code, colour and words. A scene
#: with a usable-pixel mask is drawn usable or not; one whose run also kept the separate masks
#: names why; a scene without masks shows only where it holds a value, which its provider's
#: quality screening already decided.
OBSERVED, USABLE, NOT_USABLE, CLOUD, WATER, VEGETATION = 1, 2, 3, 4, 5, 6
MASK_CLASSES = {
    OBSERVED: ("#d9d4c7", "holds a value (no mask of the run judges it)"),
    USABLE: ("#efe3b0", "usable (usable-pixel mask)"),
    NOT_USABLE: ("#4d4d4d", "not usable (usable-pixel mask)"),
    CLOUD: ("#7b86c4", "cloud, shadow, cirrus or snow (scene classification)"),
    WATER: ("#1f78b4", "water"),
    VEGETATION: ("#33a02c", "green vegetation"),
}
#: The separate masks a Sentinel-2 run may keep, and the class each marks where it holds 1.
MASK_PRODUCTS = {"CloudShadowMask": CLOUD, "WaterMask": WATER, "VegetationMask": VEGETATION}
#: The colour a provider class that names no mineral is listed in (``provider_classes``); it is
#: drawn clear, so its key is an empty box in the edge colour.
FEATURELESS_COLOUR = "#ffffff"
FEATURELESS_EDGE = "#8c8c8c"


@dataclass(frozen=True)
class Page:
    """One map page: its file-name part, title and kind (``coverage``, ``natural``,
    ``composite``, ``areas``, ``scalar``, ``bands``, ``classes`` or ``depth``), the one product
    it draws, or for a coverage or detail-area page its scene or area; ``place`` is the scene or
    the area its title is for (``map_sheets.sheet_title``). ``dates`` are the product on every
    date the run holds it, most complete first, the page's own among them, drawn on one stretch;
    ``group`` names the product across its dates, as the QGIS project groups them."""

    name: str
    title: str
    kind: str
    place: str = ""
    products: tuple[Product, ...] = ()
    scenes: tuple[Scene, ...] = ()
    areas: tuple[tuple[str, Any], ...] = ()
    dates: tuple[Product, ...] = ()
    group: str = ""


@dataclass(frozen=True)
class SceneGround:
    """A scene's ground on its reference grid in the package's CRS: the class of each cell
    (``MASK_CLASSES``, 0 where it holds nothing), its extent, the share of the licence it covers
    and the share of what it covers that is usable (``None`` without a usable-pixel mask), and
    the masks it was drawn from."""

    classes: np.ndarray
    extent: list[float]
    covered: float
    usable: float | None
    masks: tuple[str, ...]


@dataclass
class Drawing:
    """What every sheet reads: the run, the licence and its areas in ``epsg``, the terrain, the
    satellite background, the mineral-system library whose words the product sheets quote, and
    each product's stretch and each scene's ground once they are worked out."""

    project: str
    epsg: int
    run: SatelliteRun
    boundary: Any
    areas: Sequence[tuple[str, Any]]
    terrain: Path | None
    library: Any
    created: str
    background: Any = None
    scales: dict[tuple[str, str], color_ramps.ColorScale] = field(default_factory=dict)
    grounds: dict[str, SceneGround] = field(default_factory=dict)
    page_numbers: dict[str, int] = field(default_factory=dict)
    pages: list[Page] = field(default_factory=list)
    _reads: dict[tuple[str, str], tuple[np.ndarray, list[float]]] = field(
        default_factory=dict, repr=False
    )
    _inside: dict[tuple, np.ndarray] = field(default_factory=dict, repr=False)
    _natural: list[Any] = field(default_factory=list, repr=False)
    #: The ground under a product's map: the hillshade with the faded natural colour over it.
    shade: sheet_package.FrameShade = field(init=False)
    #: The hillshade alone, under an image that is itself the ground or a scene's coverage.
    relief: sheet_package.FrameShade = field(init=False)

    def __post_init__(self) -> None:
        self.shade = sheet_package.FrameShade(self.terrain, self.epsg, self.background)
        self.relief = sheet_package.FrameShade(self.terrain, self.epsg)

    @property
    def shapes(self) -> list:
        return [geometry for geometry in self.boundary.geometry if geometry is not None]

    @property
    def frame(self) -> tuple[float, float, float, float]:
        west, south, east, north = (float(value) for value in self.boundary.total_bounds)
        return sheet_package.padded((west, east, south, north), 0.03)

    @property
    def sentinel_years(self) -> list[str]:
        return sorted(
            {s.acquired[:4] for s in self.run.scenes if s.sensor == "SENTINEL2" and s.acquired}
        )

    def read(self, product: Product) -> tuple[np.ndarray, list[float]]:
        """The product's bands in the package's CRS at its own grid, masked cells NaN."""

        if product.key not in self._reads:
            bands = list(range(1, product.bands + 1))
            self._reads[product.key] = map_sheets.raster_in_crs(product.path, bands, self.epsg)
        return self._reads[product.key]

    def inside(self, extent: Sequence[float], shape: tuple[int, int]) -> np.ndarray:
        """Which cells of a grid of ``shape`` over ``extent`` have their centre in the licence."""

        key = (tuple(round(value, 3) for value in extent), tuple(shape))
        if key not in self._inside:
            from rasterio.features import geometry_mask
            from rasterio.transform import from_bounds

            west, south, east, north = extent
            self._inside[key] = geometry_mask(
                self.shapes,
                out_shape=shape,
                transform=from_bounds(west, south, east, north, shape[1], shape[0]),
                invert=True,
            )
        return self._inside[key]

    def values_inside(self, product: Product) -> np.ndarray:
        values, extent = self.read(product)
        return values[0][self.inside(extent, values.shape[1:])]

    def share_with_value(self, product: Product) -> float | None:
        values, extent = self.read(product)
        inside = self.inside(extent, values.shape[1:])
        if not inside.any():
            return None
        return float(np.isfinite(values).all(axis=0)[inside].mean())

    def share_above_zero(self, product: Product) -> float | None:
        """The share of the licence where a one-band product is above zero: where a band depth
        found its feature, while a value of zero says it found none."""

        values, extent = self.read(product)
        inside = self.inside(extent, values.shape[1:])
        if not inside.any():
            return None
        return float((np.nan_to_num(values[0], nan=0.0) > 0)[inside].mean())

    def depth_of(self, product: Product) -> Product | None:
        """The band depth the run holds beside a group's mineral identification, of the same
        scene and group (``EMIT_group_1_band_depth`` beside ``EMIT_group_1_mineral_id``)."""

        name = product.name.replace("_mineral_id", "_band_depth")
        if name == product.name:
            return None
        return next((p for p in self.run.scene(product.scene).products if p.name == name), None)

    def featureless_codes(self, product: Product) -> set[int]:
        """The class codes of a mineral identification whose every cell inside the licence has a
        band depth of zero beside it: where the provider fitted no feature of the group, so the
        code names no mineral (EMIT writes 0 there)."""

        depth = self.depth_of(product)
        if depth is None:
            return set()
        codes, extent = self.read(product)
        depths, depth_extent = self.read(depth)
        if depths.shape[1:] != codes.shape[1:] or not np.allclose(depth_extent, extent):
            return set()
        inside = self.inside(extent, codes.shape[1:]) & np.isfinite(codes[0])
        found = np.nan_to_num(depths[0], nan=0.0) > 0
        return {
            int(code)
            for code in np.unique(codes[0][inside])
            if not found[inside & (codes[0] == code)].any()
        }

    def class_shares(self, product: Product) -> dict[int, float]:
        """Each class code of a class raster drawn inside the licence, with its share of the
        licence's cells."""

        values, extent = self.read(product)
        inside = self.inside(extent, values.shape[1:])
        held = values[0][inside & np.isfinite(values[0])]
        codes, counts = np.unique(held, return_counts=True)
        total = max(int(inside.sum()), 1)
        return {int(code): int(count) / total for code, count in zip(codes, counts, strict=True)}

    def ground(self, scene: Scene) -> SceneGround:
        if scene.id not in self.grounds:
            self.grounds[scene.id] = _scene_ground(self, scene)
        return self.grounds[scene.id]

    def natural_scene(self) -> Product | None:
        """The Sentinel-2 natural colour the detail-area pages draw: the scene whose usable-pixel
        mask is clearest over the licence (``satellite_background.natural_colour_scene``)."""

        if not self._natural:
            from mining_pipeline.products.satellite_background import natural_colour_scene

            chosen = natural_colour_scene(self.run.folder, within=self.boundary)
            self._natural.append(
                next(
                    (
                        p
                        for p in self.run.products
                        if chosen and p.name == NATURAL_COLOUR and p.scene == chosen.scene
                    ),
                    None,
                )
            )
        return self._natural[0]


# ---- planning --------------------------------------------------------------------------------
def by_completeness(d: Drawing, products: Sequence[Product]) -> list[Product]:
    """One product's ``products`` on its dates, the most complete first: the largest share of the
    licence holding a value (:meth:`Drawing.share_with_value`), then the largest share of its
    scene's ground usable, then the later date, as the packages' backgrounds take the later of
    two scenes as clear."""

    def date(product: Product) -> str:
        return d.run.scene(product.scene).acquired or ""

    def complete(product: Product) -> tuple[float, float]:
        share = d.share_with_value(product)
        usable = d.ground(d.run.scene(product.scene)).usable
        return (-round(share or 0.0, 3), -round(usable or 0.0, 3))

    return sorted(sorted(products, key=date, reverse=True), key=complete)


def _dated(d: Drawing, products: Sequence[Product], name: str) -> list[tuple[Product, str]]:
    """Each of a product's ``products`` with its page's name: ``name`` where the run holds it on
    one date, else ``name`` and the date, or the scene where two scenes share a date."""

    if len(products) == 1:
        return [(products[0], name)]
    scenes = [d.run.scene(product.scene) for product in products]
    dates = [scene.acquired for scene in scenes]

    def own(scene: Scene) -> str:
        return scene.acquired if scene.acquired and dates.count(scene.acquired) == 1 else scene.id

    return [
        (product, f"{name}_{own(scene)}") for product, scene in zip(products, scenes, strict=True)
    ]


def _composites(d: Drawing) -> list[Page]:
    run = d.run
    by_name: dict[tuple[str, str], list[Product]] = {}
    for product in run.products:
        if product.bands == 3 and product.quantity in {"surface_reflectance", "display_rgb"}:
            by_name.setdefault((product.sensor, product.name), []).append(product)
    keys = sorted(by_name, key=lambda key: (key != ("SENTINEL2", NATURAL_COLOUR), key[1], key[0]))
    names = [name for _, name in keys]
    pages = []
    for sensor, name in keys:
        natural = (sensor, name) == ("SENTINEL2", NATURAL_COLOUR)
        own = name if names.count(name) == 1 else f"{sensor}_{name}"
        ordered = by_completeness(d, by_name[(sensor, name)])
        first = ordered[0]
        title = (
            "Natural colour (bands B4, B3, B2)"
            if natural
            else f"{name}: colour composite ({', '.join(t for t in first.descriptions if t)})"
        )
        group = "Sentinel-2 natural colour (bands B4, B3, B2)" if natural else title
        for product, page_name in _dated(d, ordered, "Natural_colour" if natural else own):
            pages.append(
                Page(
                    name=page_name,
                    title=title,
                    place=_source(run.scene(product.scene)),
                    kind="natural" if natural else "composite",
                    products=(product,),
                    dates=tuple(ordered),
                    group=group,
                )
            )
    return pages


def _analytical(d: Drawing) -> list[Page]:
    """The product pages in the run's sensor order: per sensor its scalar products (a page per
    product and date, the most complete date first), its provider classes (a page per scene and
    group, and one of the group's band depth after it where the group was found) and its
    emissivity (a page per scene and band)."""

    run = d.run
    pages: list[Page] = []
    paired: set[tuple[str, str]] = set()
    for product in run.products:
        if product.quantity == "mineral_identification":
            depth = product.name.replace("_mineral_id", "_band_depth")
            if depth != product.name:
                paired.add((product.scene, depth))
    sensors = list(dict.fromkeys(scene.sensor for scene in run.scenes))
    for sensor in sensors:
        held = [p for p in run.products if p.sensor == sensor]
        scalars: dict[str, list[Product]] = {}
        for product in held:
            if (
                product.bands == 1
                and product.quantity in SCALAR_QUANTITIES
                and product.key not in paired
            ):
                scalars.setdefault(product.name, []).append(product)
        for name, products in scalars.items():
            ordered = by_completeness(d, products)
            heading = title(ordered[0], d.library)
            group = f"{heading}, {run.scene(ordered[0].scene).source}"
            for product, page_name in _dated(d, ordered, name):
                pages.append(
                    Page(
                        name=page_name,
                        title=heading,
                        place=_source(run.scene(product.scene)),
                        kind="scalar",
                        products=(product,),
                        dates=tuple(ordered),
                        group=group,
                    )
                )
        for product in held:
            if product.quantity != "mineral_identification" or product.bands != 1:
                continue
            scene = run.scene(product.scene)
            suffix = "" if len(_scenes_of(run, product.name)) == 1 else f"_{scene.id}"
            group = (
                f"{_spaced(product.name)}, {scene.source}{_when(scene)}: provider mineral classes"
            )
            pages.append(
                Page(
                    name=f"{product.name}{suffix}",
                    title=f"Provider mineral classes, {_spaced(product.name)}",
                    place=_source(scene),
                    kind="classes",
                    products=(product,),
                    group=group,
                )
            )
            depth = d.depth_of(product)
            if depth is not None and _found_share(d, product) != 0:
                pages.append(
                    Page(
                        name=f"{depth.name}{suffix}",
                        title=f"{_spaced(depth.name)} where the group's feature was found",
                        place=_source(scene),
                        kind="depth",
                        products=(depth,),
                        group=group,
                    )
                )
        for scene in (s for s in run.scenes if s.sensor == sensor):
            group = f"Surface emissivity, {scene.source}{_when(scene, comma=True)}"
            for product in (p for p in scene.products if p.quantity == "surface_emissivity"):
                band = product.name.removeprefix("emissivity_")
                pages.append(
                    Page(
                        name=f"Emissivity_{scene.id}_{band}",
                        title=f"Surface emissivity, {wavelengths(product.formula_bands)}",
                        place=_source(scene),
                        kind="bands",
                        products=(product,),
                        group=group,
                    )
                )
    return pages


def _source(scene: Scene) -> str:
    """A scene as a page's title names the place it is for: its source and date, ``Sentinel-2
    L2A 2026-10-04``, or its source alone for a scene without a date (a composite)."""

    return f"{scene.source}{_when(scene)}"


def _when(scene: Scene, *, comma: bool = False) -> str:
    """A scene's date as a title gives it, nothing for a scene without one (a composite)."""

    return "" if not scene.acquired else f"{',' if comma else ''} {scene.acquired}"


def scene_label(scene: Scene) -> str:
    """A scene as layer titles and notes name it: its date and id, or its id alone."""

    return f"{scene.acquired} {scene.id}" if scene.acquired else scene.id


def _scenes_of(run: SatelliteRun, name: str) -> list[str]:
    return [product.scene for product in run.products if product.name == name]


def plan(d: Drawing) -> list[Page]:
    """Every map page the run gives, in order: each scene's coverage, the colour composites, the
    detail areas in natural colour, then the analytical products. A product the run does not hold
    has no page."""

    run = d.run
    pages = [
        Page(
            name=f"Coverage_{sheet_package.safe_name(scene.id, 'scene')}",
            title="Coverage of the licence and usable ground",
            place=_source(scene),
            kind="coverage",
            scenes=(scene,),
        )
        for scene in run.scenes
        if scene.products
    ]
    pages += _composites(d)
    natural = [p for p in run.products if p.name == NATURAL_COLOUR and p.sensor == "SENTINEL2"]
    if natural:
        pages += [
            Page(
                name=f"Detail_area_{sheet_package.safe_name(name, 'area')}",
                title="Sentinel-2 natural colour",
                place=name,
                kind="areas",
                areas=((name, geometry),),
            )
            for name, geometry in d.areas
        ]
    return pages + _analytical(d)


def drawn(pages: Sequence[Page]) -> dict[tuple[str, str], str]:
    """The sheet each product is drawn on, by (scene, product); a scene's masks on its coverage
    sheet."""

    found: dict[tuple[str, str], str] = {}
    for page in pages:
        for product in page.products:
            found.setdefault(product.key, page.name)
        for scene in page.scenes:
            for product in scene.products:
                if product.name == USABLE_MASK or product.name in MASK_PRODUCTS:
                    found.setdefault(product.key, page.name)
    return found


def prepare(d: Drawing, pages: Sequence[Page]) -> None:
    """Each drawn product's stretch: one over every date of a scalar product, so its dates
    compare; one of its own for each emissivity band and for a group's depth. A group's depth
    is stretched over the cells where its feature was found, above zero: stretched over the
    licence, the 99.4 % of Nergui Undur's group 1 where EMIT found none made it 0 to 1e-06."""

    for page in pages:
        if page.kind == "scalar":
            product = page.products[0]
            if product.key in d.scales:
                continue
            values = [d.values_inside(date) for date in page.dates]
            style = color_ramps.quantity_style(product.quantity, unit=product.unit)
            scale = color_ramps.resolve_scale(style, values[0], comparison_values=values[1:])
            for date in page.dates:
                d.scales[date.key] = scale
        elif page.kind in {"bands", "depth"}:
            for product in page.products:
                values = d.values_inside(product)
                found = values[np.nan_to_num(values, nan=0.0) > 0]
                if page.kind == "depth" and found.size:
                    values = found
                style = color_ramps.quantity_style(product.quantity, unit=product.unit)
                d.scales[product.key] = color_ramps.resolve_scale(style, values)


def class_colours(count: int) -> tuple[str, ...]:
    """``count`` distinct colours for provider classes, from the colour standard's qualitative
    palettes: tab10 for up to ten classes; beyond, tab20's ten dark shades, then its ten light
    ones, then tab20b and tab20c, repeating only beyond sixty. tab20 pairs a dark and a light
    shade of each hue, so taking the darks first gives the ten largest classes ten hues."""

    import matplotlib
    from matplotlib.colors import to_hex

    if count <= 10:
        return color_ramps.categorical_colours(count)
    paired = [to_hex(colour) for colour in matplotlib.colormaps["tab20"].colors]  # ty: ignore[unresolved-attribute]
    sequence = paired[0::2] + paired[1::2]
    for name in color_ramps.GEOLOGY_PALETTES[1:]:
        sequence += [to_hex(colour) for colour in matplotlib.colormaps[name].colors]  # ty: ignore[unresolved-attribute]
    return tuple(sequence[index % len(sequence)] for index in range(count))


def provider_classes(d: Drawing, product: Product) -> dict[int, tuple[str, float, str]]:
    """A mineral identification's classes as (colour, opacity, label) by code, largest share of
    the licence first: every code the run recorded for it and every code drawn inside the
    licence, each named by the provider library record its contract's legend gives the code and
    coloured by :func:`class_colours` in that order, so the classes that cover most ground take
    the most distinct colours. The run's own class colours follow the codes' numbers and give
    neighbouring large classes near-identical hues.

    A code whose cells all have a band depth of zero beside them (:meth:`Drawing.
    featureless_codes`) names no mineral but the provider finding none: it is drawn clear, at
    opacity 0, over the ground, and named so. Coloured, Nergui Undur's group 1 painted the
    98.8 % of the licence where EMIT found no iron feature as its largest class."""

    shares = d.class_shares(product)
    featureless = d.featureless_codes(product)
    codes = {int(code) for code, _label, _colour in product.style.get("categories") or []}
    order = sorted(
        codes | set(shares),
        key=lambda code: (code in featureless, -shares.get(code, 0.0), code),
    )
    named = [code for code in order if code not in featureless]
    found = {}
    for code, colour in zip(named, class_colours(len(named)), strict=True):
        name = product.provider_names.get(code)
        label = f"{code}: {name}" if name else f"{code}: not in the provider's legend"
        found[code] = (colour, 1.0, label)
    for code in sorted(featureless):
        found[code] = (FEATURELESS_COLOUR, 0.0, f"{code}: no feature found (band depth 0)")
    return found


# ---- the ground of each scene ------------------------------------------------------------------
def _scene_ground(d: Drawing, scene: Scene) -> SceneGround:
    by_name = {product.name: product for product in scene.products}
    reference = by_name.get(USABLE_MASK) or next(
        (p for p in scene.products if p.bands == 1), scene.products[0]
    )
    values, extent = d.read(reference)
    shape = values.shape[1:]
    classes = np.zeros(shape, dtype=np.int16)
    masks: list[str] = []
    if reference.name == USABLE_MASK:
        mask = values[0]
        classes[np.isfinite(mask)] = NOT_USABLE
        classes[mask == 1] = USABLE
        masks.append(USABLE_MASK)
        for name, code in MASK_PRODUCTS.items():
            if name not in by_name:
                continue
            flag, flag_extent = d.read(by_name[name])
            if flag.shape[1:] != shape or not np.allclose(flag_extent, extent):
                continue
            classes[(flag[0] == 1) & (classes == NOT_USABLE)] = code
            masks.append(name)
    else:
        for product in scene.products:
            other, other_extent = d.read(product)
            if other.shape[1:] == shape and np.allclose(other_extent, extent):
                classes[np.isfinite(other).all(axis=0)] = OBSERVED
    inside = d.inside(extent, shape)
    observed = (classes > 0) & inside
    covered = float(observed.sum() / inside.sum()) if inside.any() else 0.0
    usable = (
        float(((classes == USABLE) & inside).sum() / observed.sum())
        if masks and observed.any()
        else None
    )
    return SceneGround(classes, extent, covered, usable, tuple(masks))


def usable_text(d: Drawing, scene: Scene) -> str:
    """A scene's usable share as the sheets print it: from its usable-pixel mask, else the range
    of the run's own usable fractions of its screened products, else ``-``."""

    ground = d.ground(scene)
    if ground.usable is not None:
        return f"{ground.usable:.0%}"
    fractions = sorted(
        float(product.coverage["usable_fraction_of_overlap"])
        for product in scene.products
        if product.coverage and product.coverage.get("usable_fraction_of_overlap") is not None
    )
    if not fractions:
        return map_sheets.MISSING
    low, high = fractions[0], fractions[-1]
    return f"{low:.0%}" if round(low, 2) == round(high, 2) else f"{low:.0%}-{high:.0%}"


# ---- layout ----------------------------------------------------------------------------------
def _page(d: Drawing, page: Page, *, ground, frame=None) -> sheet_package.MapPage:
    """``page`` as a map page (``sheet_package.map_page``) of ``frame``, the licence's where none
    is given, widened to the map's shape, on ``ground`` (:attr:`Drawing.shade` or
    :attr:`Drawing.relief`), with the licence and the detail areas."""

    frame = sheet_package.to_panel(d.frame if frame is None else frame, sheet_package.MAP_RECT)
    return sheet_package.map_page(
        d.project, page.title, frame, epsg=d.epsg, place=page.place or None,
        relief=ground(frame), boundary=d.shapes, areas=d.areas,
    )  # fmt: skip


def _image(axes, rgba: np.ndarray, extent: Sequence[float], *, alpha: float = 1.0) -> None:
    west, south, east, north = extent
    map_sheets.draw_cells(axes, rgba, (west, east, south, north), zorder=1, alpha=alpha)


def natural_rgba(values: np.ndarray) -> np.ndarray:
    """Three bands of Sentinel-2 surface reflectance as the natural colour the sheets draw: 0 to
    ``NATURAL_COLOUR_MAXIMUM`` with one sRGB gamma, clear where a band holds no value."""

    linear = np.clip(np.nan_to_num(values / NATURAL_COLOUR_MAXIMUM), 0.0, 1.0)
    return srgb_image(linear, np.isfinite(values).all(axis=0))


def composite_limits(d: Drawing, product: Product) -> list[tuple[float, float]]:
    """A composite's band limits: the run's own, else each band's 2nd-98th percentiles inside the
    licence."""

    if product.style.get("band_limits"):
        return [(float(low), float(high)) for low, high in product.style["band_limits"]]
    values, extent = d.read(product)
    inside = d.inside(extent, values.shape[1:])
    return [color_ramps.stretch_limits(band[inside]) for band in values]


def _composite(values: np.ndarray, limits: Sequence[tuple[float, float]]) -> np.ndarray:
    image = np.zeros((*values.shape[1:], 4), dtype=np.uint8)
    for index, (low, high) in enumerate(limits):
        scaled = np.clip(np.nan_to_num((values[index] - low) / (high - low)), 0.0, 1.0)
        image[..., index] = np.round(255 * scaled)
    image[..., 3] = np.where(np.isfinite(values).all(axis=0), 255, 0)
    return image


def _attribution(d: Drawing, *, sentinel: bool) -> list[str]:
    years = d.sentinel_years if sentinel else []
    return [f"Contains modified Copernicus Sentinel data {', '.join(years)}."] if years else []


def _unit(product: Product) -> str:
    return "" if product.unit in {"1", "unrecorded"} else f" ({product.unit})"


def _scale_words(
    scale: color_ramps.ColorScale, *, dates: int = 1, over: str = "the values inside the licence"
) -> str:
    unit = "" if scale.unit in {"1", "unrecorded"} else f" {scale.unit}"
    shared = ", one stretch for the dates drawn" if dates > 1 else ""
    return (
        f"Colours: {color_ramps.PALETTE_NAMES[scale.palette]} from {scale.minimum:.3g} to "
        f"{scale.maximum:.3g}{unit}, the 2nd-98th percentiles of {over}{shared}; values "
        "beyond them take the end colours."
    )


def _spaced(name: str) -> str:
    """A product's name as a title writes it, its words apart (``EMIT group 1 mineral id``)."""

    return name.replace("_", " ")


def _panel_label(d: Drawing, product: Product) -> str:
    scene = d.run.scene(product.scene)
    return f"{scene.acquired} ({scene.id})" if scene.acquired else scene.id


def _date(d: Drawing, product: Product) -> str:
    """A product's date as the narrow notes name it, its scene where it has none."""

    return d.run.scene(product.scene).acquired or product.scene


def _dates_note(d: Drawing, page: Page) -> str:
    """Where the other dates of a page's product are: each on a page of its own, the most
    complete first; nothing for a product of one date."""

    if len(page.dates) < 2:
        return ""
    numbers = {
        key: d.page_numbers[name] for key, name in drawn(d.pages).items() if name in d.page_numbers
    }
    listed = ", ".join(
        _date(d, product)
        + (f" p. {numbers[product.key]}" if product.key in numbers else "")
        + (" (this page)" if product.key == page.products[0].key else "")
        for product in page.dates
    )
    return (
        f"The run holds this product on {len(page.dates)} dates, each on a page of its own, the "
        f"most complete first: {listed}."
    )


# ---- sheets ----------------------------------------------------------------------------------
def summary_sheet(d: Drawing, pages: Sequence[Page]):
    run = d.run
    figure = map_sheets.new_sheet()
    map_sheets.titles(
        figure, d.project, f"Satellite imagery of run {run.run_id}: scenes, coverage and products"
    )
    rows = [("Scene", "Sensor and product", "Acquired", "Products", "Licence covered", "Usable")]
    for scene in run.scenes:
        if not scene.products:
            rows.append((scene.id, scene.source, scene.date, "0", map_sheets.MISSING, scene.status))
            continue
        ground = d.ground(scene)
        rows.append(
            (
                scene.id, scene.source + (f" v{scene.version}" if scene.version else ""),
                scene.date, str(len(scene.products)), f"{ground.covered:.0%}",
                usable_text(d, scene),
            )
        )  # fmt: skip
    figure.text(0.04, 0.865, "Scenes", fontsize=10, fontweight="bold", va="top")
    y = sheet_tables.table(
        figure, rows, x=0.04, y=0.835, widths=(0.27, 0.2, 0.08, 0.07, 0.1, 0.07), size=7.2
    )
    shown = drawn(pages)
    listed: dict[str, list[str]] = {}
    for page in pages:
        if page.kind in {"coverage", "areas"}:
            continue
        (product,) = page.products
        number = d.page_numbers.get(page.name)
        when = d.run.scene(product.scene).acquired or product.scene
        listed.setdefault(product.name, []).append(f"{when} p. {number}" if number else when)
    listing = [f"{name}: {', '.join(dates)}" for name, dates in listed.items()]
    hidden = [
        f"{product.name} ({product.scene}): {product.quantity}"
        for product in run.products
        if product.key not in shown
    ]
    top = y - 0.04
    figure.text(0.04, top, "Products drawn", fontsize=10, fontweight="bold", va="top")
    map_sheets.wrapped(figure, listing, x=0.04, y=top - 0.03, width=95, bottom=0.07, size=6.8)
    notes = [
        f"Run {run.run_id} (remote-sensing.process, view profile {run.profile or '-'}): "
        f"{len(run.products)} products of {sum(1 for s in run.scenes if s.products)} scenes, "
        "drawn as the run sealed them; the package computes nothing.",
        "Licence covered: the share of the licence's cells where the scene holds a value. "
        "Usable: of those, the share its usable-pixel mask marks usable; for a scene without "
        "one, the run's own usable fraction of its quality-screened products.",
        *(
            f"{scene.id} is {scene.status}: {scene.reason}"
            for scene in run.scenes
            if not scene.products
        ),
        *(
            f"Not drawn by the run's QGIS project: {item.get('name')} ({item.get('scene_id')}), "
            f"{item.get('reason')}."
            for item in run.not_rendered
        ),
        "Not drawn on a sheet (uncertainty, fit, quality and other diagnostic layers; each is in "
        "the QGIS project): " + "; ".join(hidden) + "."
        if hidden
        else "",
    ]
    figure.text(0.62, top, "Notes", fontsize=10, fontweight="bold", va="top")
    map_sheets.wrapped(
        figure, [n for n in notes if n], x=0.62, y=top - 0.03, width=72, bottom=0.07, size=6.8
    )
    return figure


def coverage_sheet(d: Drawing, page: Page):
    """One scene's ground over the licence, by what its masks hold."""

    from matplotlib.patches import Patch

    (scene,) = page.scenes
    ground = d.ground(scene)
    drawing = _page(d, page, ground=d.relief)
    classes = {code: (colour, 1.0, label) for code, (colour, label) in MASK_CLASSES.items()}
    _image(drawing.axes, class_rgba(ground.classes, classes, ground.classes > 0), ground.extent,
           alpha=PRODUCT_OPACITY)  # fmt: skip
    shown = sorted(int(code) for code in np.unique(ground.classes) if code)
    key = [
        Patch(facecolor=MASK_CLASSES[code][0], edgecolor="#555555", lw=0.3,
              label=MASK_CLASSES[code][1])
        for code in shown
    ]  # fmt: skip
    screened = [
        p
        for p in scene.products
        if p.stage.get("quality_mask", ("",))[0] in {"applied", "provider_applied"}
    ]
    stage = (screened or list(scene.products))[0].stage.get("quality_mask")
    drawn_from = (
        f"drawn from its {', '.join(ground.masks)}"
        if ground.masks
        else "it carries no mask of its own, so only where it holds a value is drawn"
    )
    quality = f" Quality screening {stage[0]}: {sentences([stage[1]])}" if stage else ""
    notes = [
        f"{_panel_label(d, next(iter(scene.products)))}: covers {ground.covered:.0%} of the "
        f"licence, usable {usable_text(d, scene)}; {drawn_from}.{quality}",
    ]
    if scene.sensor == "SENTINEL2" and ground.masks == (USABLE_MASK,):
        notes.append(
            "The run kept the usable-pixel mask alone (its view profile), so a cell it marks "
            "not usable is not told apart as cloud, shadow, snow, water or vegetation; the "
            "separate masks are kept only when the run is asked for them."
        )
    notes += _attribution(d, sentinel=scene.sensor == "SENTINEL2")
    sheet_package.side_column(drawing, key=key, notes=notes)
    return drawing.figure


def composite_sheet(d: Drawing, page: Page):
    """One date of the natural colour or of another colour composite."""

    (product,) = page.products
    scene = d.run.scene(product.scene)
    drawing = _page(d, page, ground=d.relief)
    values, extent = d.read(product)
    natural = page.kind == "natural"
    if natural:
        _image(drawing.axes, natural_rgba(values), extent)
        intro = (
            "Sentinel-2 L2A surface reflectance, bands B4, B3 and B2, each shown from 0 to "
            f"{NATURAL_COLOUR_MAXIMUM:g} with one sRGB gamma (IEC 61966-2-1), the same for the "
            "three bands, so the colours stay as the eye sees the ground. Clouds, shadows and "
            "snow are drawn as they are; the usable-pixel mask on the scene's Coverage sheet "
            "says which cells the run reads."
        )
    else:
        limits = composite_limits(d, product)
        _image(drawing.axes, _composite(values, limits), extent)
        intro = (
            f"{product.name}: {', '.join(t for t in product.descriptions if t)} as red, green "
            "and blue, each band stretched between the run's own limits "
            f"({', '.join(f'{low:.3g}-{high:.3g}' for low, high in limits)})."
        )
    notes = [
        intro,
        f"{_panel_label(d, product)}: covers {d.ground(scene).covered:.0%} of the licence, usable "
        f"{usable_text(d, scene)}.",
        _dates_note(d, page),
        *recorded(product),
        *_attribution(d, sentinel=product.sensor == "SENTINEL2"),
    ]
    sheet_package.side_column(drawing, notes=notes)
    return drawing.figure


def areas_sheet(d: Drawing, page: Page):
    """One detail area closer, in the natural colour of the clearest Sentinel-2 scene."""

    product = d.natural_scene()
    ((name, geometry),) = page.areas
    west, south, east, north = geometry.bounds
    span = max(east - west, north - south, AREA_SPAN_M)
    middle_x, middle_y = (west + east) / 2, (south + north) / 2
    frame = sheet_package.padded(
        (middle_x - span / 2, middle_x + span / 2, middle_y - span / 2, middle_y + span / 2), 0.1
    )
    drawing = _page(d, page, ground=d.relief, frame=frame)
    notes = []
    if product is not None:
        values, extent = d.read(product)
        _image(drawing.axes, natural_rgba(values), extent)
        scene = d.run.scene(product.scene)
        notes.append(
            f"The natural colour of {scene.date} ({scene.id}), the Sentinel-2 scene whose "
            "usable-pixel mask is clearest over the licence, the later of two as clear (the "
            "scene the packages' backgrounds and the 3-D view open on), drawn as on the "
            "natural-colour sheet at its own pixels."
        )
    notes += [
        f"The frame is the area's outline widened to at least {AREA_SPAN_M:,.0f} m and by a "
        "tenth on every side.",
        *_attribution(d, sentinel=True),
    ]
    sheet_package.side_column(drawing, notes=notes)
    return drawing.figure


def product_sheet(d: Drawing, page: Page):
    """One date of a scalar product on the stretch its dates share; one emissivity band on its
    own; a group's band depth where its feature was found; or a group's provider classes
    (:func:`class_sheet`)."""

    if page.kind == "classes":
        return class_sheet(d, page)
    (product,) = page.products
    drawing = _page(d, page, ground=d.shade)
    values, extent = d.read(product)
    scale = d.scales[product.key]
    shown = values[0]
    if page.kind == "depth":
        # A depth of zero says the provider found no feature there: drawn clear, as its class.
        shown = np.where(np.nan_to_num(shown, nan=0.0) > 0, shown, np.nan)
    _image(drawing.axes, color_ramps.colourize(shown, scale), extent, alpha=PRODUCT_OPACITY)
    notes = [_dates_note(d, page), *reading(product, d.library, bands=page.kind != "bands")]
    notes += _attribution(d, sentinel=product.sensor == "SENTINEL2")
    sheet_package.side_column(
        drawing,
        colour_scale=scale,
        scale_title=f"{measure(product)}{_unit(product)}",
        scale_notes=_scale_notes(d, page),
        notes=notes,
    )
    return drawing.figure


def class_sheet(d: Drawing, page: Page):
    """A group's provider classes, each drawn clear where the provider found no feature of the
    group, and nothing over the ground where it found none in the licence."""

    (product,) = page.products
    drawing = _page(d, page, ground=d.shade)
    below = None
    if _found_share(d, product) != 0:
        values, extent = d.read(product)
        classes = provider_classes(d, product)
        _image(drawing.axes, class_rgba(values[0], classes, np.isfinite(values[0])), extent)
        below = _class_legend(drawing.figure, d, product, classes)
    notes = [*reading(product, d.library), *_class_notes(d, page)]
    sheet_package.side_column(drawing, notes=notes, below=below)
    return drawing.figure


def _found_share(d: Drawing, product: Product) -> float | None:
    """The share of the licence where a group's mineral identification names a mineral: where
    the group's depth is above zero, else where its class is not one that names none."""

    depth = d.depth_of(product)
    if depth is not None:
        return d.share_above_zero(depth)
    featureless = d.featureless_codes(product)
    shares = d.class_shares(product)
    return sum(share for code, share in shares.items() if code not in featureless)


def _class_legend(figure, d: Drawing, product: Product, classes) -> float:
    """The legend of a class map at the top of the column beside it, every class with its share
    of the licence, a class drawn clear keyed by an empty box; returns where the rest of the
    column may start under it. The key takes the column's whole width where it ends above the
    north arrow, and is drawn again narrower, left of the arrow, where it would reach down
    beside it."""

    from matplotlib.patches import Patch

    shares = d.class_shares(product)
    columns = 1 if len(classes) <= 30 else 2
    left = sheet_package.SIDE_X - 0.005

    def key(right: float):
        # A label is wrapped to its column, the column's handle (1.2 ems), the space after it
        # (0.8) and the space before the next column (2) taken off, so a long record is whole.
        room = (right - left) * figure.get_figwidth() / columns - 4.0 * CLASS_KEY_SIZE / 72.0
        handles = [
            Patch(facecolor=colour if opacity else "none",
                  edgecolor="none" if opacity else FEATURELESS_EDGE, linewidth=0.5,
                  label=package_frame.wrap(f"{label} ({shares.get(code, 0.0):.1%})", room,
                                           CLASS_KEY_SIZE))
            for code, (colour, opacity, label) in classes.items()
        ]  # fmt: skip
        legend = figure.legend(
            handles=handles, loc="upper left", bbox_to_anchor=(left, sheet_package.SIDE_TOP),
            fontsize=CLASS_KEY_SIZE, frameon=False, ncols=columns, alignment="left",
            title="Provider class: library record (share of the licence)", title_fontsize=6.5,
            handlelength=1.2, labelspacing=0.25,
        )  # fmt: skip
        box = legend.get_window_extent(figure.canvas.get_renderer())
        return legend, float(box.transformed(figure.transFigure.inverted()).y0)

    legend, bottom = key(map_sheets.RIGHT_MARGIN)
    if bottom < sheet_package.ARROW_REACH:
        legend.remove()
        _, bottom = key(CLASS_KEY_RIGHT)
    return bottom - 0.01


def _scale_notes(d: Drawing, page: Page) -> list[str]:
    """What a product page says beside its colour bar: its stretch and the share of the licence
    it holds a value over; of a group's depth, where the provider found the group's feature."""

    (product,) = page.products
    scale = d.scales[product.key]
    if page.kind == "depth":
        return [
            "The band depth of the group whose provider classes are on the page before, where "
            "its feature was found. "
            + _scale_words(scale, over="the depths above zero inside the licence")
            + " A depth of zero, no feature found, is drawn clear."
        ]
    words = _scale_words(scale, dates=len(page.dates))
    if page.kind == "bands":
        words += " Each emissivity band is on a stretch of its own."
    share = d.share_with_value(product)
    held = (
        ""
        if share is None
        else f"{_date(d, product)}: holds a value over {share:.0%} of the licence."
    )
    return [words, held]


def _class_notes(d: Drawing, page: Page) -> list[str]:
    """What a group's sheet says of where the provider found the group's feature: its share of
    the licence, that the cells without it are drawn clear, and of the depth beside the classes
    its stretch over the cells with the feature; or, where it found none in the licence, that
    no map is drawn. Every cell holding a value said only that a class code was written there,
    including the code that names no mineral."""

    (product,) = page.products
    found = _found_share(d, product)
    featureless = d.featureless_codes(product)
    shares = d.class_shares(product)
    without = sum(shares.get(code, 0.0) for code in featureless)
    codes = ", ".join(str(code) for code in sorted(featureless))
    where = _panel_label(d, product)
    if found == 0:
        return [
            f"{where}: the provider found no feature of this group anywhere in the licence"
            + (f" (class {codes}, band depth 0)" if codes else "")
            + ", so nothing is drawn over the ground and the group's depth has no page."
        ]
    notes = [
        f"{where}: the group's feature was found over {found:.1%} of the licence, where the "
        "class is the provider library record that fits it best."
        + (
            f" Where the provider found none (class {codes}, band depth 0), over {without:.1%} "
            "of the licence, the map is clear."
            if featureless
            else ""
        )
    ]
    if d.depth_of(product) is not None:
        notes.append(
            "The band depth of the same group, where its feature was found, is on the next page."
        )
    return notes


def sheets(d: Drawing, pages: Sequence[Page]) -> list[sheet_package.Sheet]:
    """The summary and every map page as package sheets, numbered in order."""

    found = [sheet_package.Sheet("Summary", lambda: summary_sheet(d, pages))]
    makers = {
        "coverage": coverage_sheet,
        "natural": composite_sheet,
        "composite": composite_sheet,
        "areas": areas_sheet,
        "scalar": product_sheet,
        "bands": product_sheet,
        "classes": product_sheet,
        "depth": product_sheet,
    }
    for page in pages:
        found.append(sheet_package.Sheet(page.name, lambda page=page: makers[page.kind](d, page)))
    d.page_numbers.update({sheet.name: index for index, sheet in enumerate(found, start=1)})
    d.pages = list(pages)
    return found
