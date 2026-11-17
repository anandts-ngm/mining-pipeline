"""How the 2-D magnetic grids are presented: their GeoTIFF tags, colour scales and map sheets.

Every grid a campaign writes - per survey block, for the walking blocks and for the merged field
- is described once in :data:`core.magnetics.interpretation.GRID_PRODUCTS`. This module turns
that description into the tags each GeoTIFF carries, the shared colour scale QGIS and the sheets
draw it on, and one PNG map sheet per grid and block. It renders values already computed; it
derives nothing.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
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
from mining_pipeline.products import color_ramps, map_sheets, sheet_package
from mining_pipeline.products.map_sheets import (
    BACKGROUND,
    BOUNDARY_COLOUR,
    SHEET_DPI,
    SHEET_SIZE_IN,
)

#: The footer's reading of the campaign status, which the run's own status word would not give.
SHEET_STATUS = {
    "PRODUCTION": "Production campaign grids; magnetic interpretation remains non-unique.",
}
SHEET_FOOTER = "Provisional, non-scoring magnetic interpretation."
COVERAGE_COLOUR = "#1f2a5a"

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
        "centred": "diverging, centred on the median of the values drawn",
    }.get(quantity_style.normalization, "sequential")
    stretch = (
        f"fixed physical range {fixed[0]:g} to {fixed[1]:g}"
        if fixed is not None
        else "2nd-98th percentile of the values drawn"
        + (", widened to be symmetric about the centre" if shape.startswith("diverging") else "")
    )
    return f"{palette} ({shape}); {stretch}; shared colour scheme {color_ramps.STYLE_VERSION}"


def grid_tags(name: str, values=None) -> dict[str, str]:
    """The standard GeoTIFF tags describing grid ``name``: quantity, unit, method and style.

    With ``values`` a median-centred grid also records the centre its colours are drawn about;
    the values themselves are not shifted.
    """

    product = grid_product(name)
    quantity_style = style(name)
    fixed = color_ramps.physical_limits(quantity_of(name))
    centre = {}
    if quantity_style.normalization == "centred" and values is not None:
        centre_value = scale(name, values).center
        if centre_value is not None:
            centre = {"colour_center": f"{centre_value:.6g}", "colour_center_basis": "median"}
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
        **centre,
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
                header=f"{project_name} | {scope.label}",
                footer=" | ".join(
                    part
                    for part in (
                        f"Run {run_id}",
                        f"generated {created}",
                        f"EPSG:{epsg}",
                        destination.name,
                    )
                    if part
                ),
                status_note=SHEET_STATUS.get(status, SHEET_FOOTER),
                epsg=epsg,
                notes=scope.notes,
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
#: Where a grid sheet's map lies on the page (left, bottom, width, height).
MAP_RECT = (0.07, 0.11, 0.6, 0.76)


def map_frame(frame) -> tuple[float, float, float, float]:
    """``frame`` widened to the shape of a grid sheet's map, which then fills its whole panel
    (``sheet_package.to_panel``)."""

    return sheet_package.to_panel(frame, MAP_RECT)


def draw_sheet(
    *,
    values,
    extent,
    product: GridProduct,
    colour_scale: color_ramps.ColorScale,
    boundary,
    outline,
    outline_label: str,
    header: str,
    footer: str,
    status_note: str,
    epsg: int,
    notes: Sequence[str] = (),
    frame=None,
    relief=None,
    legend: Sequence[Any] = (),
):
    """One A4 sheet of a grid: the map, its colour bar, legend and notes. Returns the figure and
    the map axes, so a caller can draw more on the map before saving it.

    ``values`` are top-row-first cells over ``extent`` (left, right, bottom, top). ``frame`` is
    the map's extent, already widened to the map's shape (:func:`map_frame`), by default
    :func:`sheet_frame` so widened. ``relief``, a hillshade from 0 to 1 over the frame or the
    satellite background over it (``map_sheets.draw_relief``), is drawn under the grid and the
    grid at :data:`RELIEF_GRID_ALPHA` over it.
    ``legend`` adds handles after the boundary and the outline.
    """

    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    from matplotlib.lines import Line2D

    figure = Figure(figsize=SHEET_SIZE_IN, dpi=SHEET_DPI, facecolor="white")
    canvas = FigureCanvasAgg(figure)
    figure.text(0.04, 0.955, header, fontsize=14, fontweight="bold", va="top")
    figure.text(
        0.04, 0.915, f"{product.title} ({product.unit})", fontsize=12, va="top", color="#222222"
    )

    frame = map_frame(sheet_frame(extent)) if frame is None else tuple(frame)
    axes = figure.add_axes(MAP_RECT)
    axes.set_facecolor(BACKGROUND)
    map_sheets.draw_relief(axes, relief, frame)
    axes.imshow(
        color_ramps.colourize(values, colour_scale),
        extent=extent,
        origin="upper",
        interpolation="nearest",
        alpha=RELIEF_GRID_ALPHA if relief is not None else None,
        zorder=1,
    )
    for geometry in boundary:
        map_sheets.draw_outline(axes, geometry, colour=BOUNDARY_COLOUR, width=1.3, dashes=(5, 3))
    # Only the outer edge: a flown block's coverage is a strip per line, and outlining every
    # strip would bury the grid it frames.
    map_sheets.draw_outline(axes, map_sheets.exterior(outline), colour=COVERAGE_COLOUR, width=0.9)
    axes.set_xlim(frame[0], frame[1])
    axes.set_ylim(frame[2], frame[3])
    axes.set_aspect("equal", adjustable="box", anchor="C")
    map_sheets.graticule(axes, frame, epsg)
    map_sheets.scale_bar(axes, frame)
    map_sheets.north_arrow(figure)

    _colour_bar(figure, colour_scale, product)
    key = figure.legend(
        handles=[
            Line2D([], [], color=BOUNDARY_COLOUR, lw=1.3, dashes=(5, 3), label="Licence boundary"),
            Line2D([], [], color=COVERAGE_COLOUR, lw=0.9, label=outline_label),
            *legend,
        ],
        loc="upper left",
        bbox_to_anchor=(0.705, 0.43),
        fontsize=8,
        frameon=False,
    )
    # The notes start below the legend, which grows with the handles a caller adds.
    below = key.get_window_extent(canvas.get_renderer()).transformed(figure.transFigure.inverted())
    # About 58 characters of the sheet font at 7 pt span the column from x=0.71 to the page
    # edge; line identifiers and figures are wider than average text, and a wider wrap ran
    # them off the sheet.
    map_sheets.wrapped(
        figure,
        [f"Method: {product.definition}.", f"Reference: {product.reference}.", *notes],
        x=0.71,
        y=min(0.335, below.y0 - 0.015),
        width=58,
        bottom=0.075,
        size=7,
    )
    figure.text(0.04, 0.035, footer, fontsize=7.5, color="#333333")
    figure.text(0.96, 0.035, status_note, fontsize=7.5, color="#333333", ha="right")
    return figure, axes


def _colour_bar(figure, colour_scale: color_ramps.ColorScale, product: GridProduct) -> None:
    """The ramp exactly as the map was coloured, labelled in the product's unit."""

    map_sheets.ramp_bar(
        figure,
        colour_scale,
        (0.715, 0.48, 0.028, 0.38),
        title=f"{product.title} ({product.unit})",
    )
    low = map_sheets.format_value(colour_scale.source_minimum)
    high = map_sheets.format_value(colour_scale.source_maximum)
    source = f"Cells drawn: {colour_scale.finite_count:,}; values {low} to {high} {product.unit}"
    stretch = f"Stretch: {colour_scale.limits_basis}."
    palette = f"Colours: {colour_description(product.name)}."
    notes = [stretch, palette, source]
    centre = colour_scale.center
    if centre is not None:
        notes.insert(
            0,
            f"Centred on median {map_sheets.format_value(centre)} {product.unit} (line on the bar).",
        )
    map_sheets.wrapped(figure, notes, x=0.805, y=0.86, width=30, bottom=0.48, size=7)
