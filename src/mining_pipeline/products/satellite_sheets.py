"""The satellite package's sheets: a ``remote-sensing.process`` run drawn as A4 map sheets.

The sheets are a summary of the run's scenes and products; the coverage of the licence, each
scene's ground drawn by what its masks hold (usable, cloud and shadow, water, vegetation, or only
where it holds a value); the Sentinel-2 natural colour of every scene and any other colour
composite; the natural colour closer over each detail area; and one sheet per analytical product,
its scenes side by side on one stretch, with what it measures and what it does not
(``satellite_readings``). Emissivity is drawn band by band, each on its own stretch, and provider
mineral classes are drawn cell by cell in the run's class colours beside the depth of the same
group, never blended. Every product is drawn at its own grid, a pixel per cell, a raster stored in
another CRS warped by nearest neighbour (``map_sheets.raster_in_crs``). Nothing here computes a
scientific quantity: the stretches and the shares of the licence describe what is drawn.
"""

from __future__ import annotations

import math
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
from mining_pipeline.products.satellite_readings import reading, recorded, sentences, wavelengths
from mining_pipeline.products.satellite_run import Product, SatelliteRun, Scene

__all__ = [
    "MASK_CLASSES",
    "Drawing",
    "Page",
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

#: Where a sheet's map panels lie (x, y, width, height in figure fractions), and where the column
#: of legends and notes beside them starts, with the characters a line of its notes holds.
REGION = (0.045, 0.075, 0.565, 0.79)
SIDE = 0.665
SIDE_CHARACTERS = 70
#: The type of a class map's key.
CLASS_KEY_SIZE = 5.6
#: The most panels one sheet draws (the scenes of one product, one scene's emissivity bands, the
#: detail areas); more continue on the next sheet.
MOST_PANELS = 6
#: How opaque a product is drawn over the ground beneath it, as the magnetics package draws grids.
PRODUCT_OPACITY = 0.85
#: The smallest side of a detail area's frame, as the mineral-system package's detail sheets.
AREA_SPAN_M = 1500.0
#: Quantities drawn on a sheet of their own, one panel per scene on one stretch. Uncertainty,
#: fit, quality and other diagnostic layers are not drawn; they are in the QGIS project.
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
    """One sheet of products: its file-name part, title and kind (``coverage``, ``natural``,
    ``composite``, ``areas``, ``scalar``, ``bands`` or ``classes``), the products it draws, one
    panel each, and for a coverage or areas sheet its scenes or areas."""

    name: str
    title: str
    kind: str
    products: tuple[Product, ...] = ()
    scenes: tuple[Scene, ...] = ()
    areas: tuple[tuple[str, Any], ...] = ()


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
    _reads: dict[tuple[str, str], tuple[np.ndarray, list[float]]] = field(
        default_factory=dict, repr=False
    )
    _inside: dict[tuple, np.ndarray] = field(default_factory=dict, repr=False)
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


# ---- planning --------------------------------------------------------------------------------
def _chunks(items: Sequence[Any], size: int = MOST_PANELS) -> list[Sequence[Any]]:
    return [items[start : start + size] for start in range(0, len(items), size)] or [[]]


def _most(
    frame, products: Sequence[Product | Any], *, below: float = 0.0, most: int = MOST_PANELS
) -> int:
    """The most panels of ``products`` one sheet over the licence's ``frame`` holds while each
    cell of the finest of them (``native_m``) keeps a pixel of its own at the sheet's resolution
    (``map_sheets.cell_pixels``); one where even a single panel cannot. Over Nudengiin Khar's
    licence, three to six panels a sheet drew 17 to 34 m a pixel against 20 m cells."""

    cells = [product.native_m for product in products if product.native_m]
    if not cells:
        return most
    aspect = _aspect(frame)
    for count in range(most, 1, -1):
        rect = _rects(count, aspect, below=below)[0]
        if map_sheets.cell_pixels(rect, frame, min(cells)) >= 1.0:
            return count
    return 1


def _numbered(name: str, index: int, total: int) -> str:
    return name if total == 1 else f"{name}_{index}"


def _composites(run: SatelliteRun, frame) -> list[Page]:
    by_name: dict[tuple[str, str], list[Product]] = {}
    for product in run.products:
        if product.bands == 3 and product.quantity in {"surface_reflectance", "display_rgb"}:
            by_name.setdefault((product.sensor, product.name), []).append(product)
    keys = sorted(by_name, key=lambda key: (key != ("SENTINEL2", NATURAL_COLOUR), key[1], key[0]))
    names = [name for _, name in keys]
    pages = []
    for sensor, name in keys:
        parts = _chunks(by_name[(sensor, name)], _most(frame, by_name[(sensor, name)]))
        natural = (sensor, name) == ("SENTINEL2", NATURAL_COLOUR)
        own = name if names.count(name) == 1 else f"{sensor}_{name}"
        for index, part in enumerate(parts, start=1):
            first = part[0]
            title = (
                "Sentinel-2 natural colour (bands B4, B3, B2)"
                if natural
                else f"{name}: colour composite ({', '.join(t for t in first.descriptions if t)})"
            )
            pages.append(
                Page(
                    name=_numbered("Natural_colour" if natural else own, index, len(parts)),
                    title=title + (f" ({index})" if len(parts) > 1 else ""),
                    kind="natural" if natural else "composite",
                    products=tuple(part),
                )
            )
    return pages


def _analytical(run: SatelliteRun, frame) -> list[Page]:
    """The product sheets in the run's sensor order: per sensor its scalar products (one sheet
    per product, a panel per scene), its provider classes (a sheet per scene and group, with
    the group's depth beside) and its emissivity (a sheet per scene, a panel per band)."""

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
            parts = _chunks(products, _most(frame, products, most=4))
            for index, part in enumerate(parts, start=1):
                scene = run.scene(part[0].scene)
                pages.append(
                    Page(
                        name=_numbered(name, index, len(parts)),
                        title=f"{name}, {scene.source}" + (f" ({index})" if len(parts) > 1 else ""),
                        kind="scalar",
                        products=tuple(part),
                    )
                )
        for product in held:
            if product.quantity != "mineral_identification" or product.bands != 1:
                continue
            scene = run.scene(product.scene)
            depth = product.name.replace("_mineral_id", "_band_depth")
            companion = [p for p in scene.products if p.name == depth and p.name != product.name]
            pages.append(
                Page(
                    name=product.name
                    if len(_scenes_of(run, product.name)) == 1
                    else f"{product.name}_{scene.id}",
                    title=(
                        f"{_spaced(product.name)}, {scene.source}{_when(scene)}: "
                        "provider mineral classes"
                    ),
                    kind="classes",
                    products=(product, *companion),
                )
            )
        for scene in (s for s in run.scenes if s.sensor == sensor):
            bands = [p for p in scene.products if p.quantity == "surface_emissivity"]
            parts = _chunks(bands, _most(frame, bands, below=0.42))
            for index, part in enumerate(parts, start=1):
                if not part:
                    continue
                pages.append(
                    Page(
                        name=_numbered(f"Emissivity_{scene.id}", index, len(parts)),
                        title=f"Surface emissivity, {scene.source}{_when(scene, comma=True)}"
                        + (f" ({index})" if len(parts) > 1 else ""),
                        kind="bands",
                        products=tuple(part),
                    )
                )
    return pages


def _when(scene: Scene, *, comma: bool = False) -> str:
    """A scene's date as a title gives it, nothing for a scene without one (a composite)."""

    return "" if not scene.acquired else f"{',' if comma else ''} {scene.acquired}"


def scene_label(scene: Scene) -> str:
    """A scene as layer titles and notes name it: its date and id, or its id alone."""

    return f"{scene.acquired} {scene.id}" if scene.acquired else scene.id


def _scenes_of(run: SatelliteRun, name: str) -> list[str]:
    return [product.scene for product in run.products if product.name == name]


def plan(run: SatelliteRun, areas: Sequence[tuple[str, Any]], frame) -> list[Page]:
    """Every sheet of products the run gives, in order: coverage, colour composites, the detail
    areas in natural colour, then the analytical products. A product the run does not hold has no
    sheet."""

    held = [scene for scene in run.scenes if scene.products]
    pages = [
        Page(
            name=_numbered("Coverage", index, len(parts)),
            title="Coverage of the licence and usable ground, scene by scene"
            + (f" ({index})" if len(parts) > 1 else ""),
            kind="coverage",
            scenes=tuple(part),
        )
        for parts in [_chunks(held, _most(frame, [p for s in held for p in s.products]))]
        for index, part in enumerate(parts, start=1)
        if part
    ]
    pages += _composites(run, frame)
    natural = [p for p in run.products if p.name == NATURAL_COLOUR and p.sensor == "SENTINEL2"]
    if natural and areas:
        parts = _chunks(list(areas))
        pages += [
            Page(
                name=_numbered("Detail_areas", index, len(parts)),
                title="Detail areas in Sentinel-2 natural colour"
                + (f" ({index})" if len(parts) > 1 else ""),
                kind="areas",
                areas=tuple(part),
            )
            for index, part in enumerate(parts, start=1)
        ]
    return pages + _analytical(run, frame)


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
    """Each drawn product's stretch: one over every panel of a scalar sheet, so the dates of a
    product compare; one per panel for emissivity bands and for a group's depth. A group's
    depth is stretched over the cells where its feature was found, above zero: stretched over
    the licence, the 99.4 % of Nergui Undur's group 1 where EMIT found none made it 0 to 1e-06."""

    for page in pages:
        if page.kind == "scalar":
            values = [d.values_inside(product) for product in page.products]
            first = page.products[0]
            style = color_ramps.quantity_style(first.quantity, unit=first.unit)
            scale = color_ramps.resolve_scale(style, values[0], comparison_values=values[1:])
            for product in page.products:
                d.scales[product.key] = scale
        elif page.kind in {"bands", "classes"}:
            for product in page.products:
                if product.quantity == "mineral_identification":
                    continue
                values = d.values_inside(product)
                found = values[np.nan_to_num(values, nan=0.0) > 0]
                if page.kind == "classes" and found.size:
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
def _rects(
    count: int, aspect: float, *, below: float = 0.0
) -> list[tuple[float, float, float, float]]:
    """``count`` map panels of width over height ``aspect`` laid out in rows and columns over
    ``REGION``, as large as they can be, each with room for its title above and ``below`` inches
    beneath it (a colour bar). One panel keeps room for the graticule's labels and takes the
    whole region, its frame widened to the panel's shape (``sheet_package.to_panel``) as every
    package's maps are, so a wide licence does not leave half the sheet empty."""

    width_in, height_in = map_sheets.SHEET_SIZE_IN
    x0, y0, w, h = REGION
    title, gap = 0.24, 0.16
    if count == 1:
        left, bottom = 0.45, 0.45
        room_w, room_h = w * width_in - left, h * height_in - bottom - title - below
        x = x0 * width_in + left
        y = (y0 + h) * height_in - title - room_h
        return [(x / width_in, y / height_in, room_w / width_in, room_h / height_in)]
    best: tuple[float, float, int] | None = None
    for columns in range(1, count + 1):
        rows = math.ceil(count / columns)
        cell_w = (w * width_in - gap * (columns - 1)) / columns
        cell_h = (h * height_in - gap * (rows - 1)) / rows - title - below
        if cell_w <= 0 or cell_h <= 0:
            continue
        pw = min(cell_w, cell_h * aspect)
        if best is None or pw > best[0]:
            best = (pw, pw / aspect, columns)
    assert best is not None
    pw, ph, columns = best
    left = x0 * width_in + (w * width_in - (columns * pw + gap * (columns - 1))) / 2
    top = (y0 + h) * height_in
    rects = []
    for index in range(count):
        row, column = divmod(index, columns)
        x = left + column * (pw + gap)
        y = top - row * (ph + title + below + gap) - title - ph
        rects.append((x / width_in, y / height_in, pw / width_in, ph / height_in))
    return rects


def _aspect(frame) -> float:
    return (frame[1] - frame[0]) / (frame[3] - frame[2])


def _panel(figure, d: Drawing, rect, frame, *, relief, single: bool, title: str):
    axes = map_sheets.base_map(
        figure, rect, frame, epsg=d.epsg, relief=relief, boundary=d.shapes, areas=d.areas,
        labels=single, furniture=single,
    )  # fmt: skip
    if not single:
        map_sheets.scale_bar(axes, frame)
    axes.set_title(title, fontsize=8 if single else 7, loc="left", pad=3)
    return axes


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


def _side(figure, notes: Sequence[str], *, top: float) -> None:
    map_sheets.wrapped(
        figure, [note for note in notes if note], x=SIDE, y=top, width=SIDE_CHARACTERS,
        bottom=0.065, size=6.8,
    )  # fmt: skip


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


def _panel_title(d: Drawing, product: Product, *, band: bool = False) -> str:
    scene = d.run.scene(product.scene)
    if band:
        return _spaced(product.name)
    return f"{scene.date} ({scene.id})" if scene.acquired else scene.id


def _panel_label(d: Drawing, product: Product) -> str:
    scene = d.run.scene(product.scene)
    return f"{scene.acquired} ({scene.id})" if scene.acquired else scene.id


def _below(figure, artist) -> float:
    """The figure height just below a drawn legend, where the notes may start."""

    box = artist.get_window_extent(figure.canvas.get_renderer())
    return float(box.transformed(figure.transFigure.inverted()).y0) - 0.025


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
    listing = []
    for page in pages:
        if page.kind in {"coverage", "areas"}:
            continue
        number = d.page_numbers.get(page.name)
        scenes = ", ".join(
            dict.fromkeys(d.run.scene(p.scene).acquired or p.scene for p in page.products)
        )
        names = ", ".join(dict.fromkeys(p.name for p in page.products))
        listing.append(f"p. {number}: {names} ({scenes})" if number else f"{names} ({scenes})")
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
    from matplotlib.patches import Patch

    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, d.project, page.title)
    frame = d.frame
    rects = _rects(len(page.scenes), _aspect(frame))
    shown: set[int] = set()
    for rect, scene in zip(rects, page.scenes, strict=False):
        ground = d.ground(scene)
        usable = usable_text(d, scene)
        when = f" {scene.acquired}" if scene.acquired else ""
        title = f"{scene.source}{when}: {ground.covered:.0%} covered, usable {usable}"
        # The map fills its whole panel: its ground is widened to the panel's shape.
        panel_frame = sheet_package.to_panel(frame, rect)
        axes = _panel(figure, d, rect, panel_frame, relief=d.relief(panel_frame), single=len(rects) == 1,
                      title=title)  # fmt: skip
        classes = {code: (colour, 1.0, label) for code, (colour, label) in MASK_CLASSES.items()}
        _image(axes, class_rgba(ground.classes, classes, ground.classes > 0), ground.extent,
               alpha=PRODUCT_OPACITY)  # fmt: skip
        shown.update(int(code) for code in np.unique(ground.classes) if code)
    handles = [
        Patch(facecolor=MASK_CLASSES[code][0], edgecolor="#555555", lw=0.3,
              label=MASK_CLASSES[code][1])
        for code in sorted(shown)
    ]  # fmt: skip
    top = 0.86
    if handles:
        legend = figure.legend(
            handles=handles, loc="upper left", bbox_to_anchor=(SIDE - 0.01, 0.885), fontsize=7,
            frameon=False, title="Each scene's ground", title_fontsize=7.5, alignment="left",
        )  # fmt: skip
        top = _below(figure, legend)
    notes = []
    for scene in page.scenes:
        screened = [
            p
            for p in scene.products
            if p.stage.get("quality_mask", ("",))[0] in {"applied", "provider_applied"}
        ]
        stage = (screened or list(scene.products))[0].stage.get("quality_mask")
        masks = d.ground(scene).masks
        drawn_from = (
            f"drawn from its {', '.join(masks)}"
            if masks
            else "it carries no mask of its own, so only where it holds a value is drawn"
        )
        screened = f" Quality screening {stage[0]}: {sentences([stage[1]])}" if stage else ""
        notes.append(f"{scene.id}: {drawn_from}.{screened}")
    if any(scene.sensor == "SENTINEL2" and USABLE_MASK in d.ground(scene).masks
           and len(d.ground(scene).masks) == 1 for scene in page.scenes):  # fmt: skip
        notes.append(
            "The run kept the usable-pixel mask alone (its view profile), so a cell it marks "
            "not usable is not told apart as cloud, shadow, snow, water or vegetation; the "
            "separate masks are kept only when the run is asked for them."
        )
    notes += _attribution(d, sentinel=any(s.sensor == "SENTINEL2" for s in page.scenes))
    _side(figure, notes, top=top)
    map_sheets.north_arrow(figure, x=0.632, y=0.1, height=0.05)
    return figure


def composite_sheet(d: Drawing, page: Page):
    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, d.project, page.title)
    frame = d.frame
    rects = _rects(len(page.products), _aspect(frame))
    natural = page.kind == "natural"
    notes = []
    for rect, product in zip(rects, page.products, strict=False):
        scene = d.run.scene(product.scene)
        title = _panel_title(d, product)
        # The map fills its whole panel: its ground is widened to the panel's shape.
        panel_frame = sheet_package.to_panel(frame, rect)
        axes = _panel(figure, d, rect, panel_frame, relief=d.relief(panel_frame), single=len(rects) == 1,
                      title=title)  # fmt: skip
        values, extent = d.read(product)
        if natural:
            _image(axes, natural_rgba(values), extent)
        else:
            _image(axes, _composite(values, composite_limits(d, product)), extent)
        ground = d.ground(scene)
        notes.append(
            f"{_panel_label(d, product)}: covers {ground.covered:.0%} of the licence, usable "
            f"{usable_text(d, scene)}."
        )
    first = page.products[0]
    if natural:
        intro = (
            "Sentinel-2 L2A surface reflectance, bands B4, B3 and B2, each shown from 0 to "
            f"{NATURAL_COLOUR_MAXIMUM:g} with one sRGB gamma (IEC 61966-2-1), the same for the "
            "three bands, so the colours stay as the eye sees the ground. Clouds, shadows and "
            "snow are drawn as they are; the usable-pixel mask on the Coverage sheet says "
            "which cells the run reads."
        )
    else:
        limits = ", ".join(f"{low:.3g}-{high:.3g}" for low, high in composite_limits(d, first))
        intro = (
            f"{first.name}: {', '.join(t for t in first.descriptions if t)} as red, green and "
            f"blue, each band stretched between the run's own limits ({limits})."
        )
    notes = [intro, *notes, *recorded(first)]
    notes += _attribution(d, sentinel=first.sensor == "SENTINEL2")
    _side(figure, notes, top=0.86)
    map_sheets.north_arrow(figure, x=0.632, y=0.1, height=0.05)
    return figure


def areas_sheet(d: Drawing, page: Page):
    from mining_pipeline.products.satellite_background import natural_colour_scene

    chosen = natural_colour_scene(d.run.folder, within=d.boundary)
    product = next(
        p for p in d.run.products if p.name == NATURAL_COLOUR and chosen and p.scene == chosen.scene
    )
    values, extent = d.read(product)
    image = natural_rgba(values)
    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, d.project, page.title)
    rects = _rects(len(page.areas), 1.0)
    for rect, (name, geometry) in zip(rects, page.areas, strict=False):
        west, south, east, north = geometry.bounds
        span = max(east - west, north - south, AREA_SPAN_M)
        middle_x, middle_y = (west + east) / 2, (south + north) / 2
        frame = sheet_package.padded(
            (middle_x - span / 2, middle_x + span / 2, middle_y - span / 2, middle_y + span / 2),
            0.1,
        )
        # The map fills its whole panel: its ground is widened to the panel's shape.
        panel_frame = sheet_package.to_panel(frame, rect)
        axes = _panel(figure, d, rect, panel_frame, relief=d.relief(panel_frame), single=len(rects) == 1,
                      title=name)  # fmt: skip
        _image(axes, image, extent)
    scene = d.run.scene(product.scene)
    notes = [
        f"The natural colour of {scene.date} ({scene.id}), the Sentinel-2 scene whose usable-pixel "
        "mask is clearest over the licence, the later of two as clear (the scene the packages' "
        "backgrounds and the 3-D view open on), drawn as on the natural-colour sheet at its own "
        "pixels. Each frame is the area's outline widened to at least "
        f"{AREA_SPAN_M:,.0f} m and by a tenth on every side.",
        *_attribution(d, sentinel=True),
    ]
    _side(figure, notes, top=0.86)
    map_sheets.north_arrow(figure, x=0.632, y=0.1, height=0.05)
    return figure


def product_sheet(d: Drawing, page: Page):
    """A scalar product's scenes on one stretch; one scene's emissivity bands each on its own; or
    a group's provider classes beside its depth, each drawn clear where the provider found no
    feature of the group, and no map at all where it found none in the licence."""

    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, d.project, page.title)
    frame = d.frame
    own = page.kind in {"bands", "classes"}
    products = page.products
    if page.kind == "classes" and _found_share(d, page.products[0]) == 0:
        products = ()
    rects = _rects(len(products), _aspect(frame), below=0.42 if own else 0.0) if products else []
    top = 0.86
    for rect, product in zip(rects, products, strict=False):
        title = _panel_title(d, product, band=page.kind != "scalar")
        # The map fills its whole panel: its ground is widened to the panel's shape.
        panel_frame = sheet_package.to_panel(frame, rect)
        axes = _panel(figure, d, rect, panel_frame, relief=d.shade(panel_frame), single=len(rects) == 1,
                      title=title)  # fmt: skip
        values, extent = d.read(product)
        if product.quantity == "mineral_identification":
            classes = provider_classes(d, product)
            _image(axes, class_rgba(values[0], classes, np.isfinite(values[0])), extent)
            top = _class_legend(figure, d, product, classes)
            continue
        scale = d.scales[product.key]
        shown = values[0]
        if page.kind == "classes":
            # A depth of zero says the provider found no feature there: drawn clear, as its class.
            shown = np.where(np.nan_to_num(shown, nan=0.0) > 0, shown, np.nan)
        _image(axes, color_ramps.colourize(shown, scale), extent, alpha=PRODUCT_OPACITY)
        if own:
            x, y, w, _h = rect
            map_sheets.ramp_bar(
                figure, scale, (x, y - 0.035, w, 0.012), title="", size=5.5, horizontal=True
            )
    first = page.products[0]
    if not own:
        map_sheets.ramp_bar(
            figure, d.scales[first.key], (SIDE, 0.83, 0.29, 0.02),
            title=f"{first.name}{_unit(first)}", size=6.5, horizontal=True,
        )  # fmt: skip
        top = 0.765
    notes = [*reading(first, d.library, bands=page.kind != "bands"), *_panel_notes(d, page)]
    notes += _attribution(d, sentinel=first.sensor == "SENTINEL2")
    _side(figure, notes, top=top)
    if products:
        map_sheets.north_arrow(figure, x=0.632, y=0.1, height=0.05)
    return figure


def _found_share(d: Drawing, product: Product) -> float | None:
    """The share of the licence where a group's mineral identification names a mineral: where
    its depth beside it is above zero, else where its class is not one that names none."""

    depth = d.depth_of(product)
    if depth is not None:
        return d.share_above_zero(depth)
    featureless = d.featureless_codes(product)
    shares = d.class_shares(product)
    return sum(share for code, share in shares.items() if code not in featureless)


def _class_legend(figure, d: Drawing, product: Product, classes) -> float:
    """The legend of a class map in the column beside it, every class with its share of the
    licence, a class drawn clear keyed by an empty box; returns where the notes below it may
    start."""

    from matplotlib.patches import Patch

    shares = d.class_shares(product)
    columns = 1 if len(classes) <= 30 else 2
    # A label is wrapped to its column, the column's handle (1.2 ems), the space after it (0.8)
    # and the space before the next column (2) taken off, so a long library record is whole.
    room = (map_sheets.RIGHT_MARGIN - SIDE + 0.01) * figure.get_figwidth() / columns
    room -= 4.0 * CLASS_KEY_SIZE / 72.0
    handles = [
        Patch(facecolor=colour if opacity else "none",
              edgecolor="none" if opacity else FEATURELESS_EDGE, linewidth=0.5,
              label=package_frame.wrap(f"{label} ({shares.get(code, 0.0):.1%})", room,
                                       CLASS_KEY_SIZE))
        for code, (colour, opacity, label) in classes.items()
    ]  # fmt: skip
    legend = figure.legend(
        handles=handles, loc="upper left", bbox_to_anchor=(SIDE - 0.01, 0.885),
        fontsize=CLASS_KEY_SIZE, frameon=False, ncols=columns, alignment="left",
        title="Provider class: library record (share of the licence)", title_fontsize=6.5,
        handlelength=1.2, labelspacing=0.25,
    )  # fmt: skip
    return _below(figure, legend)


def _panel_notes(d: Drawing, page: Page) -> list[str]:
    """What the notes say of each panel: its stretch and the share of the licence it holds a
    value over; of a group's classes and depth, where the provider found the group's feature."""

    first = page.products[0]
    if page.kind == "classes":
        return _class_notes(d, page)
    notes = []
    if page.kind == "scalar":
        notes.append(_scale_words(d.scales[first.key], dates=len(page.products)))
    elif page.kind == "bands":
        notes.append(
            "Each band is drawn on its own stretch, the 2nd-98th percentiles of its values inside "
            "the licence, values beyond them taking the end colours."
        )
    for product in page.products:
        share = d.share_with_value(product)
        held = "" if share is None else f"holds a value over {share:.0%} of the licence"
        if page.kind == "bands":
            scale = d.scales[product.key]
            bands = wavelengths(product.formula_bands).removeprefix(f"{product.name} ")
            notes.append(
                f"{product.name} ({bands}): {scale.minimum:.3f} to {scale.maximum:.3f}; {held}."
            )
        elif held:
            notes.append(f"{_panel_label(d, product)}: {held}.")
    return notes


def _class_notes(d: Drawing, page: Page) -> list[str]:
    """What a group's sheet says of where the provider found the group's feature: its share of
    the licence, that the cells without it are drawn clear, and of the depth beside the classes
    its stretch over the cells with the feature; or, where it found none in the licence, that
    no map is drawn. Every cell holding a value said only that a class code was written there,
    including the code that names no mineral."""

    product, *beside = page.products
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
            + ", so no map is drawn."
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
    for depth in beside:
        notes.append(
            "Beside it, the band depth of the same group, where its feature was found. "
            + _scale_words(d.scales[depth.key], over="the depths above zero inside the licence")
            + " A depth of zero, no feature found, is drawn clear."
        )
    return notes


def sheets(d: Drawing, pages: Sequence[Page]) -> list[sheet_package.Sheet]:
    """The summary and every page of products as package sheets, numbered in order."""

    found = [sheet_package.Sheet("Summary", lambda: summary_sheet(d, pages))]
    makers = {
        "coverage": coverage_sheet,
        "natural": composite_sheet,
        "composite": composite_sheet,
        "areas": areas_sheet,
        "scalar": product_sheet,
        "bands": product_sheet,
        "classes": product_sheet,
    }
    for page in pages:
        found.append(sheet_package.Sheet(page.name, lambda page=page: makers[page.kind](d, page)))
    d.page_numbers.update({sheet.name: index for index, sheet in enumerate(found, start=1)})
    return found
