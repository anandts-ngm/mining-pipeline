"""How the 2-D magnetic grids are presented: their GeoTIFF tags, colour scales and map sheets.

Every grid a campaign writes - per survey block, for the walking blocks and for the merged field
- is described once in :data:`core.magnetics.interpretation.GRID_PRODUCTS`. This module turns
that description into the tags each GeoTIFF carries, the shared colour scale QGIS and the sheets
draw it on, and one PNG map sheet per grid and block. It renders values already computed; it
derives nothing.

A grid is drawn between the centres of its cells and contoured there (``between_centres``, the
owner's decision of 2 December 2026): a magnetic grid is an interpolated continuous surface, so
its cells drawn whole show the grid, not the field. Its colours are interpolated bilinearly
between the cell centres and its contours (:func:`grid_contours`) are drawn at the interval the
processing standard's rule gives its colour stretch, every fifth an index contour drawn heavier
and labelled; a vertical derivative and the tilt are contoured at zero alone and the edge
detectors not at all (:func:`contouring`). The GeoTIFF keeps the cells, the values.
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
from mining_pipeline.products.map_sheets import (
    BACKGROUND,
    BOUNDARY_COLOUR,
    SHEET_DPI,
    SHEET_SIZE_IN,
    plain_number,
    tick_label,
)

#: The footer's reading of the campaign status, which the run's own status word would not give.
SHEET_STATUS = {
    "PRODUCTION": "Production campaign grids; magnetic interpretation remains non-unique.",
}
SHEET_FOOTER = "Provisional, non-scoring magnetic interpretation."
COVERAGE_COLOUR = "#1f2a5a"
#: The contours over a grid: neutral dark lines, which read over every colour of its palette,
#: an index contour darker and heavier (in points on a sheet).
CONTOUR_COLOUR = "#3d3d3d"
INDEX_COLOUR = "#111111"
CONTOUR_WIDTH = 0.35
INDEX_WIDTH = 0.75
#: A contour below zero of a signed grid (one drawn on a scale diverging about zero: the
#: derivatives, the tilt) is dashed, so its sign reads without its colours. A field drawn on a
#: sequential scale (the residual field, its reduction to the pole) keeps solid lines: its zero
#: is no boundary, and a field lying mostly below zero would be dashed throughout.
NEGATIVE_DASHES = (3.0, 2.0)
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
#: What a sheet says of a grid contoured at zero alone, and of one drawn without contours.
ZERO_NOTE = (
    "The zero contour alone, drawn thin: a derivative changes sign near the edges of "
    "sources magnetised along the field (Miller and Singh 1994; Blakely 1995), displaced where "
    "the field is inclined or the sources carry remanence; its other levels would trace the noise "
    "it amplifies."
)
UNCONTOURED_NOTE = (
    "No contours: the grid is never below zero and marks the edges of sources by its highs, which "
    "its colours show."
)


@dataclass(frozen=True)
class GridContours:
    """A grid's contours between its cell centres: each line with its level and whether it is an
    index contour, the levels it is contoured at (:func:`contour_levels`) and how
    (:func:`contouring`)."""

    lines: tuple[tuple[float, bool, Any], ...]
    levels: between_centres.GridLevels
    #: Whether the grid is signed (drawn on a scale diverging about zero), its lines below zero
    #: dashed.
    signed: bool = False
    contouring: str = "levels"

    @property
    def interval(self) -> float | None:
        return self.levels.interval


def unit_text(unit: str) -> str:
    """A grid's unit as a contour's label writes it: degrees as their sign."""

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
    signed = colour_scale.normalization == "symmetric"
    return GridContours(lines, levels, signed, contouring(product))


def contour_words(contours: GridContours, unit: str) -> str:
    """What a sheet says of how its grid is drawn and contoured, in one note."""

    levels = contours.levels
    if contours.contouring == "none":
        return f"{drawing_note(contoured=False)} {UNCONTOURED_NOTE}"
    if contours.contouring == "zero":
        crossing = "" if contours.lines else " The grid does not cross zero here."
        return f"{drawing_note(contoured=bool(contours.lines))} {ZERO_NOTE}{crossing}"
    if levels.interval is None:
        return f"{drawing_note(contoured=False)} No contours: the colour stretch is empty."
    every = levels.interval * between_centres.display_standard().continuous_grids.index_every
    return (
        f"{BETWEEN_CENTRES_NOTE} Contours every {plain_number(levels.interval)}{unit_text(unit)}, every "
        f"{plain_number(every)}{unit_text(unit)} heavier and labelled"
        + (", below zero dashed" if contours.signed else "")
        + f"; beyond the colour stretch only every {plain_number(levels.outer_interval)}{unit_text(unit)}."
    )


def drawing_note(*, contoured: bool = True) -> str:
    """What a grid sheet says of how it is drawn, naming its contours only where it has some."""

    also = ", contours too," if contoured else ","
    return (
        f"Drawn between cell centres{also} never "
        "into a blank cell; the GeoTIFF holds the cells, the values."
    )


#: What the package says of how its grids are drawn.
BETWEEN_CENTRES_NOTE = drawing_note()


def draw_contours(axes, contours: GridContours, frame, unit: str) -> list:
    """Draw a grid's contours over its map, the index contours heavier and labelled with their
    value; returns the legend entries."""

    for level, index, geometry in contours.lines:
        map_sheets.draw_lines(
            axes, geometry, colour=INDEX_COLOUR if index else CONTOUR_COLOUR,
            width=INDEX_WIDTH if index else CONTOUR_WIDTH, halo=None,
            dashes=NEGATIVE_DASHES if contours.signed and level < 0 else None, zorder=2.5,
        )  # fmt: skip
        if index:
            map_sheets.label_lines(
                axes, geometry, tick_label(level), colour=INDEX_COLOUR, frame=frame, size=5.5
            )
    if contours.contouring == "zero" and contours.lines:
        return [
            map_sheets.line_handle(
                CONTOUR_COLOUR, CONTOUR_WIDTH, f"Zero contour (0{unit_text(unit)})"
            )
        ]
    if contours.interval is None:
        return []
    every = contours.interval * between_centres.display_standard().continuous_grids.index_every
    return [
        map_sheets.line_handle(
            CONTOUR_COLOUR,
            CONTOUR_WIDTH,
            f"Contour every {plain_number(contours.interval)}{unit_text(unit)}",
        ),
        map_sheets.line_handle(
            INDEX_COLOUR, INDEX_WIDTH, f"Index contour every {plain_number(every)}{unit_text(unit)}"
        ),
    ]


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
            levels = contour_levels(name, values, colour_scale)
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
                    "contours": {
                        "contouring": contouring(name),
                        "interval": levels.interval,
                        "outer_interval": levels.outer_interval,
                        "levels": len(levels.levels),
                    },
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
    marks: Callable[[Any], None] | None = None,
):
    """One A4 sheet of a grid: the map, its colour bar, legend and notes. Returns the figure and
    the map axes, so a caller can draw more on the map before saving it.

    ``values`` are top-row-first cells over ``extent`` (left, right, bottom, top). ``frame`` is
    the map's extent, already widened to the map's shape (:func:`map_frame`), by default
    :func:`sheet_frame` so widened. ``relief``, a hillshade from 0 to 1 over the frame or the
    satellite background over it (``map_sheets.draw_relief``), is drawn under the grid and the
    grid at :data:`RELIEF_GRID_ALPHA` over it.
    ``legend`` adds handles after the boundary, the outline and the contours. The grid is drawn
    between its cell centres and contoured there (:func:`grid_contours`). ``marks`` draws a
    caller's marks on the map (its anomaly picks) before the contours' values are written,
    which keep clear of the marks drawn as ``sheet_labels.KEPT_CLEAR``: written first, a value
    covered Urtiin Gol's pick GN-008.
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
    # The frame is set first: the contours' labels are placed clear of the text on the map.
    axes.set_xlim(frame[0], frame[1])
    axes.set_ylim(frame[2], frame[3])
    axes.set_aspect("equal", adjustable="box", anchor="C")
    map_sheets.draw_relief(axes, relief, frame)
    map_sheets.draw_surface(
        axes,
        values,
        extent,
        colour_scale,
        frame=frame,
        alpha=RELIEF_GRID_ALPHA if relief is not None else None,
    )
    if marks is not None:
        marks(axes)
    contours = grid_contours(values, extent, colour_scale, product=product.name)
    contour_handles = draw_contours(axes, contours, frame, product.unit)
    for geometry in boundary:
        map_sheets.draw_outline(axes, geometry, colour=BOUNDARY_COLOUR, width=1.3, dashes=(5, 3))
    # Only the outer edge: a flown block's coverage is a strip per line, and outlining every
    # strip would bury the grid it frames.
    map_sheets.draw_outline(axes, map_sheets.exterior(outline), colour=COVERAGE_COLOUR, width=0.9)
    axes.set_xlim(frame[0], frame[1])
    axes.set_ylim(frame[2], frame[3])
    map_sheets.graticule(axes, frame, epsg)
    map_sheets.scale_bar(axes, frame)
    map_sheets.north_arrow(figure)

    _colour_bar(figure, colour_scale, product, contour_words(contours, product.unit))
    key = figure.legend(
        handles=[
            Line2D([], [], color=BOUNDARY_COLOUR, lw=1.3, dashes=(5, 3), label="Licence boundary"),
            Line2D([], [], color=COVERAGE_COLOUR, lw=0.9, label=outline_label),
            *contour_handles,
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
        [
            f"Method: {product.definition}.",
            f"Reference: {product.reference}.",
            *notes,
        ],
        x=0.71,
        y=min(0.335, below.y0 - 0.015),
        width=58,
        bottom=0.075,
        size=7,
    )
    figure.text(0.04, 0.035, footer, fontsize=7.5, color="#333333")
    figure.text(0.96, 0.035, status_note, fontsize=7.5, color="#333333", ha="right")
    return figure, axes


def _colour_bar(
    figure, colour_scale: color_ramps.ColorScale, product: GridProduct, drawing: str
) -> None:
    """The ramp exactly as the map was coloured, labelled in the product's unit, with the notes
    on its stretch and colours and how the grid is drawn and contoured (``drawing``)."""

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
    notes = [stretch, palette, source, drawing]
    map_sheets.wrapped(figure, notes, x=0.805, y=0.86, width=30, bottom=0.48, size=7)
