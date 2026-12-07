"""How the 2-D magnetic grids are presented: their GeoTIFF tags, colour scales and map sheets.

Every grid a campaign writes - per survey block, for the walking blocks and for the merged field
- is described once in :data:`core.magnetics.interpretation.GRID_PRODUCTS`. This module turns
that description into the tags each GeoTIFF carries, the shared colour scale QGIS and the sheets
draw it on, and one PNG map sheet per grid and block. It renders values already computed; it
derives nothing.

A grid is drawn between the centres of its cells (``between_centres``, the owner's decision of
2 December 2026): a magnetic grid is an interpolated continuous surface, so its cells drawn whole
show the grid, not the field. The sheets draw its colours interpolated bilinearly between the
cell centres as an image alone, a map page of the shared layout (``sheet_package.map_page``).
Its contours (:func:`grid_contours`) are drawn in the 3-D view only (``scene_magnetic_drapes``;
the owner's request of 7 December 2026), at the interval the processing standard's rule gives
its colour stretch, every fifth an index contour; a vertical derivative and the tilt are
contoured at zero alone and the edge detectors not at all (:func:`contouring`). The GeoTIFF keeps
the cells, the values.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.magnetics.interpretation import (
    GRID_PRODUCTS,
    GridProduct,
    grid_product,
)
from mining_pipeline.products import between_centres, color_ramps, map_sheets, sheet_package
from mining_pipeline.products.map_sheets import SHEET_DPI

#: The footer's reading of the campaign status, which the run's own status word would not give.
SHEET_STATUS = {
    "PRODUCTION": "Production campaign grids; magnetic interpretation remains non-unique.",
}
SHEET_FOOTER = "Provisional, non-scoring magnetic interpretation."
#: The outline of the ground a survey covers, on a grid's sheet and in the QGIS project (points).
COVERAGE_COLOUR = "#1f2a5a"
COVERAGE_WIDTH = 0.9
#: A grid's contours in the 3-D view: neutral dark lines, which read over every colour of its
#: palette, an index contour darker.
CONTOUR_COLOUR = "#3d3d3d"
INDEX_COLOUR = "#111111"
#: The grids contoured at zero alone. A vertical derivative and the tilt derivative change sign
#: near the edges of sources magnetised along the field, so their zero is the one level that marks
#: a boundary (Blakely 1995, Potential Theory in Gravity and Magnetic Applications, chapter 12;
#: Miller and Singh 1994, Journal of Applied Geophysics 32: 213-217); their other levels trace the
#: short-wavelength noise a derivative amplifies, and at the colour stretch's interval they drew
#: Nergui Undur's second vertical derivative almost black (documents audit of 4 December 2026).
ZERO_CONTOURED = frozenset(
    {"first_vertical_derivative", "second_vertical_derivative", "tilt_derivative"}
)
#: The grids drawn without contours: the total horizontal derivative, the analytic signal
#: (Nabighian 1972), the horizontal tilt angle (Cooper and Cowan 2006) and the theta map (Wijns,
#: Perez and Kowalczyk 2005) are never below zero and mark the edges of sources by their highs,
#: which their colours show; no level of theirs marks a boundary, and their contours ring every
#: high.
UNCONTOURED = frozenset(
    {"horizontal_gradient", "analytic_signal", "horizontal_tilt_angle", "theta_map"}
)
#: What a sheet says of how its grid is drawn.
BETWEEN_CENTRES_NOTE = (
    "Drawn between cell centres, never into a blank cell; the GeoTIFF holds the cells, the values."
)


@dataclass(frozen=True)
class GridContours:
    """A grid's contours between its cell centres, as the 3-D view draws them: each line with
    its level and whether it is an index contour, the levels it is contoured at
    (:func:`contour_levels`) and how (:func:`contouring`)."""

    lines: tuple[tuple[float, bool, Any], ...]
    levels: between_centres.GridLevels
    contouring: str = "levels"

    @property
    def interval(self) -> float | None:
        return self.levels.interval


def unit_text(unit: str) -> str:
    """A grid's unit as a contour class of the 3-D view writes it: degrees as their sign."""

    return "°" if unit == "degrees" else f" {unit}"


def contouring(product: str) -> str:
    """How a grid product is contoured: at zero alone (:data:`ZERO_CONTOURED`), not at all
    (:data:`UNCONTOURED`), else at the levels the processing standard's rule gives its colour
    stretch (``levels``)."""

    if product in UNCONTOURED:
        return "none"
    return "zero" if product in ZERO_CONTOURED else "levels"


def contour_levels(
    product: str, values, colour_scale: color_ramps.ColorScale
) -> between_centres.GridLevels:
    """The levels grid ``product`` is contoured at: its colour stretch's by the processing
    standard's rule (``between_centres.grid_levels``), zero alone where the grid crosses zero
    and is contoured there, or none. The zero contour is no index contour: a noisy derivative
    crosses zero everywhere, and heavy lines would darken its map again."""

    kind = contouring(product)
    if kind == "levels":
        return between_centres.grid_levels(values, colour_scale.minimum, colour_scale.maximum)
    finite = np.asarray(values, dtype=float)
    finite = finite[np.isfinite(finite)]
    if kind == "zero" and finite.size and finite.min() < 0.0 < finite.max():
        return between_centres.GridLevels((0.0,), (False,), None, None)
    return between_centres.GridLevels((), (), None, None)


def grid_contours(
    values, extent, colour_scale: color_ramps.ColorScale, *, product: str
) -> GridContours:
    """The contours of grid ``product``'s ``values`` (row 0 the northern) over ``extent``
    (left, right, bottom, top) at its levels (:func:`contour_levels`), contoured between the cell
    centres and never into a blank cell."""

    from affine import Affine

    values = np.asarray(values, dtype=float)
    left, right, bottom, top = (float(value) for value in extent)
    rows, columns = values.shape
    transform = Affine((right - left) / columns, 0.0, left, 0.0, -(top - bottom) / rows, top)
    levels = contour_levels(product, values, colour_scale)
    index = dict(zip(levels.levels, levels.index, strict=True))
    lines = tuple(
        (item.level, index[item.level], item.geometry)
        for item in between_centres.contour_lines(values, transform, levels.levels)
    )
    return GridContours(lines, levels, contouring(product))


_FILE_NAME = re.compile(r"_(upward_\d+m)_v01\.tif$")


def sheet_directory(output_dir, prefix) -> Path:
    return Path(output_dir) / f"{prefix}_Magnetic_Map_Sheets"


def output_files(output_dir, prefix) -> tuple[Path, ...]:
    directory = sheet_directory(output_dir, prefix)
    return tuple(sorted(path for path in directory.glob("*") if path.is_file()))


def product_of(raster) -> str | None:
    """The registered product a campaign GeoTIFF holds, from its ``_<product>_v01.tif`` name."""

    name = Path(raster).name
    upward = _FILE_NAME.search(name)
    if upward is not None:
        return upward.group(1)
    # Longest first, so a name that ends another product's name cannot claim its file.
    for product in sorted(GRID_PRODUCTS, key=lambda item: -len(item.name)):
        if name.endswith(f"_{product.name}_v01.tif"):
            return product.name
    return None


def order_key(name: str) -> tuple[int, float]:
    """Display order: the registry's order, the upward continuations by height, then the rest."""

    names = [product.name for product in GRID_PRODUCTS]
    if name in names:
        return names.index(name), 0.0
    height = name.removeprefix("upward_").removesuffix("m")
    if name.startswith("upward_") and height.isdigit():
        return len(names), float(height)
    return len(names) + 1, 0.0


def quantity_of(name: str) -> str:
    """The colour-scheme quantity of grid ``name``: every continuation shares one."""

    return "upward_continuation" if name.startswith("upward_") else name


def style(name: str) -> color_ramps.QuantityStyle:
    return color_ramps.quantity_style(quantity_of(name), unit=grid_product(name).unit)


def scale(name: str, values) -> color_ramps.ColorScale:
    """The shared colour scale grid ``name`` is drawn on, from the values it shows."""

    return color_ramps.resolve_scale(style(name), values)


def raster_scale(path) -> color_ramps.ColorScale | None:
    """The colour scale of a campaign GeoTIFF, read decimated to at most 512 pixels a side."""

    import rasterio

    name = product_of(path)
    if name is None:
        return None
    with rasterio.open(path) as dataset:
        values = dataset.read(
            1, masked=True, out_shape=(min(dataset.height, 512), min(dataset.width, 512))
        )
    return scale(name, values.filled(np.nan))


def colour_description(name: str) -> str:
    """The palette and stretch a grid is drawn with, in words, for its tags and sheets."""

    quantity_style = style(name)
    fixed = color_ramps.physical_limits(quantity_of(name))
    palette = color_ramps.PALETTE_NAMES[quantity_style.ramp]
    shape = {
        "symmetric": "diverging, centred on zero",
    }.get(quantity_style.normalization, "sequential")
    stretch = (
        f"fixed physical range {fixed[0]:g} to {fixed[1]:g}"
        if fixed is not None
        else "2nd-98th percentile of the values drawn"
        + (", widened to be symmetric about the centre" if shape.startswith("diverging") else "")
    )
    return f"{palette} ({shape}); {stretch}; shared colour scheme {color_ramps.STYLE_VERSION}"


def grid_tags(name: str, values=None) -> dict[str, str]:
    """The standard GeoTIFF tags describing grid ``name``: quantity, unit, method and style."""

    product = grid_product(name)
    quantity_style = style(name)
    fixed = color_ramps.physical_limits(quantity_of(name))
    return {
        "product": product.name,
        "quantity": product.title,
        "units": product.unit,
        "definition": product.definition,
        "method": product.method,
        "reference": product.reference,
        "colour_palette": color_ramps.PALETTE_NAMES[quantity_style.ramp],
        "colour_normalization": quantity_style.normalization,
        "colour_limits": (
            f"{fixed[0]:g},{fixed[1]:g}" if fixed is not None else "2nd-98th percentile stretch"
        ),
        "colour_style": colour_description(name),
        "colour_style_version": color_ramps.STYLE_VERSION,
    }


@dataclass(frozen=True)
class SheetScope:
    """One set of grids drawn as sheets: a survey block, a walking block or the merged field.

    ``grids`` are south-row-first arrays on ``transform``. ``outline`` is the ground the scope
    covers; it is drawn, it frames the sheet, and with ``mask_to_outline`` only the cells inside
    it are coloured, so a block's sheet does not show its neighbours on its own stretch.
    """

    key: str
    label: str
    grids: Mapping[str, np.ndarray]
    transform: Any
    outline: Any
    outline_label: str = "Survey coverage"
    notes: tuple[str, ...] = ()
    mask_to_outline: bool = True


def block_scopes(
    grids,
    transform,
    coverage,
    *,
    label: str,
    notes: Sequence[str] = (),
    block_notes: Mapping[str, str] | None = None,
) -> list[SheetScope]:
    """One scope per block of ``coverage`` (a ``block_id`` polygon layer) over shared grids.

    ``notes`` go on every block's sheets, and ``block_notes`` on the named block's only.
    """

    if coverage is None or not len(coverage) or not grids:
        return []
    scopes = []
    for block_id, part in coverage.groupby("block_id", sort=True):
        own = (block_notes or {}).get(str(block_id))
        scopes.append(
            SheetScope(
                key=str(block_id),
                label=f"{label} {block_id}",
                grids=grids,
                transform=transform,
                outline=part.geometry.union_all(),
                notes=(*notes, *((own,) if own else ())),
            )
        )
    return scopes


def write_map_sheets(
    output_dir,
    prefix: str,
    *,
    project_name: str,
    run_id: str,
    epsg: int,
    boundary,
    scopes: Sequence[SheetScope],
    status: str = "",
) -> tuple[Path, ...]:
    """One PNG per grid and scope, with ``Map_Methods.json`` listing each sheet's colour scale.

    A scope whose outline holds no finite cell of a grid gets no sheet for it: a block too thin
    to grid has a coverage polygon but nothing to draw.
    """

    directory = sheet_directory(output_dir, prefix)
    directory.mkdir(parents=True, exist_ok=True)
    for stale in directory.glob("*.png"):
        stale.unlink()
    created = datetime.now(UTC).strftime("%Y-%m-%d")
    boundary_geometries = [] if boundary is None else list(boundary.to_crs(epsg=epsg).geometry)
    records: list[dict[str, Any]] = []
    written: list[Path] = []
    for scope in scopes:
        for index, name in enumerate(sorted(scope.grids, key=order_key), start=1):
            values, extent = _scope_values(scope, scope.grids[name])
            if values is None or not np.isfinite(values).any():
                continue
            product = grid_product(name)
            colour_scale = scale(name, values)
            destination = (
                directory / f"{sheet_package.safe_name(scope.key, 'scope')}_{index:02d}_{name}.png"
            )
            figure, _axes = draw_sheet(
                values=values,
                extent=extent,
                product=product,
                colour_scale=colour_scale,
                boundary=boundary_geometries,
                outline=scope.outline,
                outline_label=scope.outline_label,
                project=project_name,
                place=scope.label,
                status=SHEET_STATUS.get(status, SHEET_FOOTER),
                epsg=epsg,
                notes=scope.notes,
            )
            map_sheets.footer(
                figure,
                f"Run {run_id} | generated {created} | EPSG:{epsg} | {destination.name}",
            )
            sheet_package.save_sheet(figure, destination)
            written.append(destination)
            record = colour_scale.as_dict()
            record.pop("palette_stops")
            records.append(
                {
                    "file": destination.name,
                    "scope": scope.key,
                    "scope_label": scope.label,
                    "product": name,
                    "title": product.title,
                    "unit": product.unit,
                    "definition": product.definition,
                    "reference": product.reference,
                    "color_scale": record,
                }
            )
    methods = directory / "Map_Methods.json"
    methods.write_text(
        json.dumps(
            {
                "format": "magnetic-map-sheets/1",
                "page": "A4 landscape",
                "dpi": SHEET_DPI,
                "epsg": epsg,
                "colour_scheme_version": color_ramps.STYLE_VERSION,
                "palette_version": color_ramps.PALETTE_VERSION,
                "palettes": {
                    color_ramps.PALETTE_NAMES[ramp]: [
                        list(stop) for stop in color_ramps.stops(ramp)
                    ]
                    for ramp in sorted({record["color_scale"]["palette"] for record in records})
                },
                "purpose": "presentation of the campaign grids; the GeoTIFFs hold the values",
                "drawing": BETWEEN_CENTRES_NOTE,
                "sheets": records,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    return (*written, methods)


def _scope_values(scope: SheetScope, grid):
    """The scope's cells of ``grid``, top row first, cropped to its outline, and their extent."""

    import rasterio.features
    from affine import Affine

    from mining_pipeline.core.magnetics.anomalies import grid_axes

    array = np.asarray(grid, dtype=float)
    eastings, northings = grid_axes(array.shape, scope.transform)
    spacing = float(scope.transform.a)
    xmin, ymin, xmax, ymax = scope.outline.bounds
    columns = np.flatnonzero((eastings >= xmin - spacing) & (eastings <= xmax + spacing))
    rows = np.flatnonzero((northings >= ymin - spacing) & (northings <= ymax + spacing))
    if not columns.size or not rows.size:
        return None, None
    values = np.flipud(array[rows[0] : rows[-1] + 1, columns[0] : columns[-1] + 1])
    left = float(eastings[columns[0]]) - spacing / 2
    top = float(northings[rows[-1]]) + spacing / 2
    if scope.mask_to_outline:
        inside = rasterio.features.geometry_mask(
            [scope.outline],
            out_shape=values.shape,
            transform=Affine(spacing, 0.0, left, 0.0, -spacing, top),
            invert=True,
        )
        values = np.where(inside, values, np.nan)
    extent = (left, left + values.shape[1] * spacing, top - values.shape[0] * spacing, top)
    return values, extent


def sheet_frame(extent) -> tuple[float, float, float, float]:
    """The map frame a sheet draws around grid cells spanning ``extent``: 4 % of its larger side
    clear on every side."""

    left, right, bottom, top = extent
    pad = max(right - left, top - bottom) * 0.04
    return (left - pad, right + pad, bottom - pad, top + pad)


#: How opaque a grid is drawn over a terrain hillshade, so the relief shows through it.
RELIEF_GRID_ALPHA = 0.85


def map_frame(frame) -> tuple[float, float, float, float]:
    """``frame`` widened to the shape of a map page's map, which then fills its whole panel
    (``sheet_package.to_panel``)."""

    return sheet_package.to_panel(frame, sheet_package.MAP_RECT)


def draw_sheet(
    *,
    values,
    extent,
    product: GridProduct,
    colour_scale: color_ramps.ColorScale,
    boundary,
    outline,
    outline_label: str,
    project: str,
    epsg: int,
    place: str | None = None,
    notes: Sequence[str] = (),
    frame=None,
    relief=None,
    areas: Sequence[tuple[str, Any]] = (),
    geology: Sequence[Any] = (),
    legend: Sequence[Any] = (),
    marks: Callable[[Any], None] | None = None,
    status: str | None = None,
):
    """One A4 map page of a grid (``sheet_package.map_page``): the map, its colour bar, key and
    notes. Returns the figure and the map axes.

    ``project`` heads the page and the grid's title follows ``place`` (``map_sheets.titles``).
    ``values`` are top-row-first cells over ``extent`` (left, right, bottom, top), drawn between
    their cell centres (``map_sheets.draw_surface``). ``frame`` is the map's extent, by default
    :func:`sheet_frame`. ``relief``, a hillshade or the satellite background over it
    (``map_sheets.draw_relief``), is drawn under the grid and the grid at
    :data:`RELIEF_GRID_ALPHA` over it. The licence ``boundary``, the named ``areas`` and the
    ``geology``'s contacts are drawn over the grid, and the survey's coverage ``outline`` (its
    outer edge) named ``outline_label``; ``legend`` adds the caller's key entries. ``marks``
    draws a caller's marks on the map (its anomaly picks) before the areas are named, which then
    keep clear of them. ``status`` is written at the bottom right.
    """

    from matplotlib.lines import Line2D
    from shapely.geometry import box

    page = sheet_package.map_page(
        project, f"{product.title} ({product.unit})",
        sheet_frame(extent) if frame is None else tuple(frame), epsg=epsg, place=place,
        relief=relief, boundary=boundary, areas=areas, geology=geology, geology_fill=False,
    )  # fmt: skip
    map_sheets.draw_surface(
        page.axes,
        values,
        extent,
        colour_scale,
        frame=page.frame,
        alpha=RELIEF_GRID_ALPHA if relief is not None else None,
    )
    if marks is not None:
        marks(page.axes)
    # Only the outer edge: a flown block's coverage is a strip per line, and outlining every
    # strip would bury the grid it frames.
    map_sheets.draw_outline(
        page.axes, map_sheets.exterior(outline), colour=COVERAGE_COLOUR, width=COVERAGE_WIDTH
    )
    west, east, south, north = page.frame
    shown = outline is not None and outline.intersects(box(west, south, east, north))
    low = map_sheets.format_value(colour_scale.source_minimum)
    high = map_sheets.format_value(colour_scale.source_maximum)
    sheet_package.side_column(
        page,
        colour_scale=colour_scale,
        scale_title=f"{product.title} ({product.unit})",
        scale_notes=[
            f"Stretch: {colour_scale.limits_basis}.",
            f"Colours: {colour_description(product.name)}.",
            f"Cells drawn: {colour_scale.finite_count:,}; values {low} to {high} {product.unit}",
            BETWEEN_CENTRES_NOTE,
        ],
        key=[
            *(
                [Line2D([], [], color=COVERAGE_COLOUR, lw=COVERAGE_WIDTH, label=outline_label)]
                if shown
                else []
            ),
            *legend,
        ],
        notes=[f"Method: {product.definition}.", f"Reference: {product.reference}.", *notes],
        status=status,
    )
    return page.figure, page.axes
