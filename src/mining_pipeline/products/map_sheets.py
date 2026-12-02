"""The furniture every A4 PNG map sheet shares, drawn onto a figure its caller lays out.

Magnetic grids and geochemical zonation surfaces are different quantities on the same kind of
page: an A4 landscape sheet at 200 dpi with the licence boundary, grid lines labelled in the
project CRS, a scale bar, a grid-north arrow, a colour bar drawn exactly as the map was coloured
and a column of notes. Keeping that furniture in one place keeps the sheets of every product
reading alike. Nothing here computes a scientific quantity.
"""

from __future__ import annotations

import math
import textwrap
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from mining_pipeline.products import color_ramps, pdf_map
from mining_pipeline.products.image_kinds import ImageKind

__all__ = [
    "BACKGROUND",
    "BOUNDARY_COLOUR",
    "SHEET_DPI",
    "SHEET_SIZE_IN",
    "Ground",
    "Relief",
    "cell_pixels",
    "draw_areas",
    "draw_cells",
    "draw_lines",
    "draw_outline",
    "draw_relief",
    "draw_surface",
    "exterior",
    "footer",
    "format_value",
    "frame_hillshade",
    "graticule",
    "hillshade",
    "label_lines",
    "line_handle",
    "new_sheet",
    "north_arrow",
    "plain_log_ticks",
    "raster_in_crs",
    "raster_to_frame",
    "raster_window",
    "ramp_bar",
    "scale_bar",
    "shortened",
    "table",
    "terrain_relief",
    "titles",
    "wrapped",
]

#: A4 landscape at 200 dots per inch.
SHEET_SIZE_IN = (11.69, 8.27)
SHEET_DPI = 200
BOUNDARY_COLOUR = "#bf0d0d"
#: The map panel's background where a grid has no value, as on the PDF map sheets.
BACKGROUND = "#f7f7f7"
#: Named area outlines and their labels on every package map.
AREA_COLOUR = "#1d5c3a"
#: A result read below detection, drawn hollow or as a tick at its limit.
BELOW_DETECTION = "#8c8c8c"
#: What every sheet, table and report prints for a missing value.
MISSING = "-"
#: Pixels across an image shaded by the terrain where no grid of its own is given
#: (:func:`frame_hillshade`); a sheet draws the hillshade on the terrain's own cells.
TERRAIN_PIXELS = 1200


def new_sheet(*, portrait: bool = False):
    """An empty A4 sheet, landscape unless ``portrait``, drawn off-screen."""

    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    size = SHEET_SIZE_IN[::-1] if portrait else SHEET_SIZE_IN
    figure = Figure(figsize=size, dpi=SHEET_DPI, facecolor="white")
    FigureCanvasAgg(figure)
    return figure


def titles(figure, project: str, title: str) -> None:
    """The project and the sheet's title, the same distance from the top of a landscape or a
    portrait sheet."""

    height = figure.get_figheight()
    figure.text(0.04, 1 - 0.372 / height, project, fontsize=14, fontweight="bold", va="top")
    figure.text(0.04, 1 - 0.703 / height, title, fontsize=11.5, va="top", color="#222222")


def footer(figure, text: str) -> None:
    figure.text(0.04, 0.025, text, fontsize=7, color="#333333")


def frame_hillshade(terrain: Path, frame, epsg: int, *, pixels: int = TERRAIN_PIXELS):
    """The hillshade of ``terrain`` over ``frame`` (west, east, south, north) in ``epsg`` on a
    grid ``pixels`` across, north row first, NaN where the terrain holds no value, or ``None``
    where it holds none in the frame.

    An image of another grid that the terrain shades (the satellite background, the 3-D view's
    natural colour) needs the shade on its own pixels. Each pixel takes the shade at its centre,
    interpolated bilinearly between the relief's pixels (:meth:`Relief.at`), the relief being a
    picture: the terrain is never resampled before it is shaded, which smoothed its relief, and by
    nearest cell would show repeated rows as seams."""

    relief = terrain_relief(terrain, frame, epsg)
    if relief is None:
        return None
    west, east, south, north = (float(value) for value in frame)
    width = int(pixels)
    height = max(1, int(round(width * (north - south) / (east - west))))
    x = west + (np.arange(width) + 0.5) * (east - west) / width
    y = north - (np.arange(height) + 0.5) * (north - south) / height
    shade = relief.at(x[None, :], y[:, None])
    return shade if np.isfinite(shade).any() else None


@dataclass(frozen=True)
class Relief:
    """A terrain's hillshade, a picture (``ImageKind.PICTURE``): illumination 0 to 1 (NaN where
    the terrain holds no value), north row first, over ``extent`` (west, east, south, north) in
    the map's CRS (:func:`terrain_relief`)."""

    shade: np.ndarray
    extent: tuple[float, float, float, float]

    def at(self, x, y) -> np.ndarray:
        """The shade at each point (``x``, ``y``), interpolated bilinearly between the centres
        of the relief's pixels, the edge pixels' own within half a pixel of the edge; a pixel
        without a value takes no weight. NaN outside the relief and where no pixel around the
        point holds a value."""

        rows, columns = self.shade.shape
        west, east, south, north = self.extent
        x, y = np.broadcast_arrays(np.asarray(x, float), np.asarray(y, float))
        column = (x - west) / (east - west) * columns - 0.5
        row = (north - y) / (north - south) * rows - 0.5
        with np.errstate(invalid="ignore"):
            inside = (column >= -0.5) & (column <= columns - 0.5)
            inside &= (row >= -0.5) & (row <= rows - 0.5)
        column = np.clip(np.nan_to_num(column), 0.0, columns - 1.0)
        row = np.clip(np.nan_to_num(row), 0.0, rows - 1.0)
        left = np.minimum(np.floor(column).astype(int), max(columns - 2, 0))
        top = np.minimum(np.floor(row).astype(int), max(rows - 2, 0))
        across, down = column - left, row - top
        right, bottom = np.minimum(left + 1, columns - 1), np.minimum(top + 1, rows - 1)
        total = np.zeros(x.shape)
        weight = np.zeros(x.shape)
        for r, c, w in (
            (top, left, (1 - down) * (1 - across)),
            (top, right, (1 - down) * across),
            (bottom, left, down * (1 - across)),
            (bottom, right, down * across),
        ):
            value = self.shade[r, c]
            held = np.isfinite(value) & (w > 0)
            total += np.where(held, w * np.nan_to_num(value), 0.0)
            weight += np.where(held, w, 0.0)
        found = np.full(x.shape, np.nan)
        good = inside & (weight > 0)
        found[good] = total[good] / weight[good]
        return found


def terrain_relief(terrain: Path, frame, epsg: int) -> Relief | None:
    """The hillshade of ``terrain`` over ``frame`` (west, east, south, north) in ``epsg`` on the
    terrain's own cells, or ``None`` where it holds no value there.

    The terrain is shaded where it is stored, its cells' size in metres taken on the ground for a
    latitude-longitude raster, and only then moved into ``epsg``, bilinearly, as the picture it
    is (``ImageKind.PICTURE``, :func:`_in_epsg`). Resampling the heights first, as the sheets once
    did to a fixed 1,200 pixels, blurred the relief, and a nearest-neighbour copy of heights
    repeats a row or column now and then, which a hillshade shows as a flat seam. The cells reach
    a little past the frame, so its edges are shaded from both sides.
    """

    import rasterio

    with rasterio.open(terrain) as dataset:
        window = _frame_window(dataset, frame, epsg, margin=2)
        if window is None:
            return None
        elevation = dataset.read(1, window=window, masked=True).astype(float).filled(np.nan)
        elevation = elevation * dataset.scales[0] + dataset.offsets[0]
        transform = dataset.window_transform(window)
        crs = dataset.crs
    if not np.isfinite(elevation).any():
        return None
    cell_x, cell_y = _ground_cell(transform, crs, elevation.shape)
    shade = hillshade(elevation, cell_x, cell_y=cell_y)
    shade[~np.isfinite(elevation)] = np.nan
    shade, extent = _in_epsg(shade, transform, crs, epsg, ImageKind.PICTURE)
    return Relief(shade, extent)


def raster_window(
    path: Path, bands: Sequence[int], frame, epsg: int, *, kind: ImageKind = ImageKind.DATA
):
    """The ``bands`` of the raster at ``path`` over ``frame`` (west, east, south, north) on its own
    cells in ``epsg``, in the bands' physical units, masked cells NaN, north row first, with their
    extent (west, east, south, north); ``None`` where the raster does not reach the frame.

    Only the cells over the frame are read; a raster stored in another CRS is moved as its
    ``kind`` is (:func:`_in_epsg`): data cell for cell by nearest neighbour, as
    :func:`raster_in_crs` moves a whole raster, a picture bilinearly."""

    import rasterio

    with rasterio.open(path) as dataset:
        window = _frame_window(dataset, frame, epsg, margin=1)
        if window is None:
            return None
        values = dataset.read(list(bands), window=window, masked=True).astype(float)
        values = values.filled(np.nan)
        for position, band in enumerate(bands):
            values[position] = (
                values[position] * dataset.scales[band - 1] + dataset.offsets[band - 1]
            )
        transform = dataset.window_transform(window)
        crs = dataset.crs
    moved = [_in_epsg(layer, transform, crs, epsg, kind) for layer in values]
    return np.stack([layer for layer, _extent in moved]), moved[0][1]


def _frame_window(dataset, frame, epsg: int, *, margin: int):
    """The window of whole cells of ``dataset`` covering ``frame`` (west, east, south, north) in
    ``epsg`` with ``margin`` cells more on every side, or ``None`` where they do not meet."""

    from rasterio.warp import transform_bounds
    from rasterio.windows import Window, from_bounds

    west, east, south, north = (float(value) for value in frame)
    if dataset.crs is not None and dataset.crs.to_epsg() != int(epsg):
        west, south, east, north = transform_bounds(
            f"EPSG:{int(epsg)}", dataset.crs, west, south, east, north, densify_pts=21
        )
    window = from_bounds(west, south, east, north, transform=dataset.transform)
    left = math.floor(window.col_off) - margin
    top = math.floor(window.row_off) - margin
    right = math.ceil(window.col_off + window.width) + margin
    bottom = math.ceil(window.row_off + window.height) + margin
    left, top = max(left, 0), max(top, 0)
    right, bottom = min(right, dataset.width), min(bottom, dataset.height)
    if right <= left or bottom <= top:
        return None
    return Window.from_slices((top, bottom), (left, right))


def _ground_cell(transform, crs, shape: tuple[int, int]) -> tuple[float, float]:
    """The width and height in metres of the cells of a grid with ``transform`` in ``crs``,
    measured on the ellipsoid at the grid's middle where the grid is in degrees."""

    from pyproj import CRS

    reference = CRS(crs) if crs is not None else None
    if reference is None or not reference.is_geographic:
        return abs(float(transform.a)), abs(float(transform.e))
    geod = reference.get_geod()
    assert geod is not None
    lon, lat = transform * (shape[1] / 2, shape[0] / 2)
    across = abs(geod.inv(lon, lat, lon + transform.a, lat)[2])
    down = abs(geod.inv(lon, lat, lon, lat + transform.e)[2])
    return across, down


def _in_epsg(values: np.ndarray, transform, crs, epsg: int, kind: ImageKind):
    """``values`` (one band on ``transform`` in ``crs``) in ``epsg`` and their extent (west, east,
    south, north): as they are where ``crs`` is ``epsg``, else moved onto square cells half the
    side of their smaller side on the ground, data by nearest neighbour and a picture bilinearly
    (``ImageKind.warp``).

    Cells of about their own size would lose some: GEDTM30's 0.00025-degree cells are 19.6 by
    27.8 m at Nudengiin Khar, and onto 21.6 m squares one column in ten went missing. On cells
    of half their smaller side every cell keeps at least one, and each edge lies within a
    quarter of a cell of where it is."""

    from rasterio.transform import array_bounds
    from rasterio.warp import calculate_default_transform, reproject

    rows, columns = values.shape
    west, south, east, north = array_bounds(rows, columns, transform)
    if crs is None or crs.to_epsg() == int(epsg):
        return values, (float(west), float(east), float(south), float(north))
    destination = f"EPSG:{int(epsg)}"
    side = min(_ground_cell(transform, crs, values.shape)) / 2.0
    moved, width, height = calculate_default_transform(
        crs, destination, columns, rows, west, south, east, north, resolution=side
    )
    target = np.full((height, width), np.nan, dtype="float64")
    reproject(
        source=np.ascontiguousarray(values, dtype="float64"), destination=target,
        src_transform=transform, src_crs=crs, src_nodata=np.nan, dst_transform=moved,
        dst_crs=destination, dst_nodata=np.nan, resampling=kind.warp,
    )  # fmt: skip
    west, south, east, north = array_bounds(height, width, moved)
    return target, (float(west), float(east), float(south), float(north))


def cell_pixels(rect, frame, cell: float, *, size=SHEET_SIZE_IN, dpi: float = SHEET_DPI) -> float:
    """The pixels a grid cell ``cell`` metres wide gets across and up on a map panel at ``rect``
    (left, bottom, width, height as fractions of a sheet ``size`` inches) over ``frame`` (west,
    east, south, north) widened to the panel's shape, at ``dpi``.

    A panel that gives a cell less than one pixel cannot show every cell in its PNG; a sheet
    lays its panels out so each gets at least one (the PDF holds every cell either way,
    :func:`draw_cells`)."""

    width, height = rect[2] * size[0], rect[3] * size[1]
    span_x, span_y = frame[1] - frame[0], frame[3] - frame[2]
    return float(cell) * dpi * min(width / span_x, height / span_y)


def draw_cells(
    axes, image, extent, *, origin: str = "upper", kind: ImageKind = ImageKind.DATA, **style
):
    """Draw the raster ``image`` (colours, or values with a ``cmap`` in ``style``) over ``extent``
    (west, east, south, north) as its ``kind`` is drawn (``ImageKind.sheet_interpolation``).
    Every grid and every ground a sheet draws is drawn here.

    Data are drawn every cell the square it is, neither smoothed nor thinned: the raster goes into
    a PDF at its own cells, however many the panel's pixels are, and the PNG takes each pixel
    from the cell beneath it (``interpolation="none"``). Matplotlib never merges such an image
    with the images beneath it, so the ground under a grid stays an image of its own and the
    viewer lays one over the other. A picture (a hillshade, a satellite background) is the ground
    itself, not data, and is resampled bilinearly at the page's resolution in the PDF as in the
    PNG; at its own cells, half a terrain cell where it was moved between coordinate systems, it
    would make every map page of a PDF several megabytes heavier.
    """

    return axes.imshow(
        image, extent=extent, origin=origin, interpolation=kind.sheet_interpolation, **style
    )


def draw_surface(
    axes,
    values,
    extent,
    colour_scale: color_ramps.ColorScale,
    *,
    frame=None,
    zorder: float = 1.0,
    alpha: float | None = None,
):
    """Draw the grid ``values`` (row 0 the northern) over ``extent`` (west, east, south, north)
    between its cell centres, coloured on ``colour_scale``: a surface (``ImageKind.SURFACE``,
    the owner's exception of 2 December 2026, ``between_centres``).

    Only the cells within ``frame`` (west, east, south, north, what the map shows; by default
    the axes' limits) and a cell around it are drawn, each split into squares about one page pixel across
    (:func:`cell_pixels`, at most the processing standard's ``subdivision_max`` to a side), each
    square interpolated between the centres around it (``between_centres.fine``; a logarithmic
    scale in its log10). The PDF holds the image at those squares, the PNG takes each pixel from
    the square beneath it. Returns the image, or ``None`` where no cell lies in the frame.
    """

    from mining_pipeline.products import between_centres

    values = np.asarray(values, dtype=float)
    if frame is None:
        frame = (*axes.get_xlim(), *axes.get_ylim())
    rows, columns = values.shape
    west, east, south, north = (float(value) for value in extent)
    width, height = (east - west) / columns, (north - south) / rows
    first_column = max(0, math.floor((frame[0] - west) / width) - 1)
    last_column = min(columns, math.ceil((frame[1] - west) / width) + 1)
    first_row = max(0, math.floor((north - frame[3]) / height) - 1)
    last_row = min(rows, math.ceil((north - frame[2]) / height) + 1)
    if first_column >= last_column or first_row >= last_row:
        return None
    shown = values[first_row:last_row, first_column:last_column]
    figure = axes.figure
    box = axes.get_position()
    pixels = cell_pixels(
        (box.x0, box.y0, box.width, box.height),
        frame,
        min(width, height),
        size=tuple(figure.get_size_inches()),
        dpi=float(figure.dpi),
    )
    limit = between_centres.display_standard().subdivision_max
    factor = int(min(limit, max(1, math.ceil(pixels - 1e-9))))
    drawn = between_centres.fine(shown, factor, log=colour_scale.normalization == "log")
    return axes.imshow(
        color_ramps.colourize(drawn, colour_scale),
        extent=(
            west + first_column * width,
            west + last_column * width,
            north - last_row * height,
            north - first_row * height,
        ),
        origin="upper",
        interpolation=ImageKind.SURFACE.sheet_interpolation,
        zorder=zorder,
        alpha=alpha,
    )


def draw_lines(
    axes,
    geometry,
    *,
    colour,
    width: float,
    halo: str | None = None,
    halo_width: float = 0.6,
    dashes=None,
    zorder: float = 3.5,
) -> None:
    """Draw the lines of ``geometry`` (a (Multi)LineString, a polygon's rings), each over a
    ``halo`` ``halo_width`` points wider where one is given, so a line keeps its colour over
    any ground."""

    from matplotlib import patheffects
    from matplotlib.collections import LineCollection

    paths = [np.asarray(part.coords)[:, :2] for part in _line_parts(geometry)]
    if not paths:
        return
    lines = LineCollection(
        paths, colors=[colour], linewidths=width, zorder=zorder, capstyle="round",
        joinstyle="round",
    )  # fmt: skip
    if dashes is not None:
        lines.set_linestyle((0, tuple(dashes)))
    if halo is not None:
        lines.set_path_effects(
            [
                patheffects.Stroke(linewidth=width + halo_width, foreground=halo),
                patheffects.Normal(),
            ]
        )
    axes.add_collection(lines)


def line_handle(
    colour,
    width: float,
    label: str,
    *,
    halo: str | None = None,
    halo_width: float = 0.6,
    dashes=None,
):
    """A legend entry drawn as :func:`draw_lines` draws its lines."""

    from matplotlib import patheffects
    from matplotlib.lines import Line2D

    handle = Line2D([], [], color=colour, lw=width, label=label)
    if dashes is not None:
        handle.set_dashes(dashes)
    if halo is not None:
        handle.set_path_effects(
            [
                patheffects.Stroke(linewidth=width + halo_width, foreground=halo),
                patheffects.Normal(),
            ]
        )
    return handle


def label_lines(
    axes,
    geometry,
    text: str,
    *,
    colour,
    frame,
    size: float = 6.0,
    most: int = 2,
    zorder: float = 3.6,
) -> int:
    """Write ``text`` along the longest parts of ``geometry`` inside ``frame`` (at most
    ``most``, each at least a twentieth of the frame's width long), at each part's middle and
    turned along it, on a pale ground. Returns how many labels were written."""

    from shapely.geometry import box

    window = box(frame[0], frame[2], frame[1], frame[3])
    least = (frame[1] - frame[0]) / 20.0
    parts = sorted(
        (part for part in _line_parts(geometry.intersection(window)) if part.length >= least),
        key=lambda part: -part.length,
    )[:most]
    for part in parts:
        middle = part.interpolate(0.5, normalized=True)
        ahead = part.interpolate(min(part.length, part.project(middle) + least / 4))
        behind = part.interpolate(max(0.0, part.project(middle) - least / 4))
        angle = math.degrees(math.atan2(ahead.y - behind.y, ahead.x - behind.x))
        if angle > 90:
            angle -= 180
        elif angle < -90:
            angle += 180
        axes.text(
            middle.x, middle.y, text, fontsize=size, color=colour, rotation=angle,
            rotation_mode="anchor", ha="center", va="center", zorder=zorder,
            bbox={"boxstyle": "round,pad=0.12", "facecolor": "white", "edgecolor": "none",
                  "alpha": 0.75},
        )  # fmt: skip
    return len(parts)


def draw_areas(axes, geometry, *, colour, edge, width: float = 0.4, alpha=None, zorder=1.0):
    """Fill the polygons of ``geometry`` in ``colour``, edged in ``edge``."""

    from shapely.geometry import MultiPolygon, Polygon
    from shapely.plotting import patch_from_polygon

    parts = (
        [geometry]
        if isinstance(geometry, Polygon)
        else list(geometry.geoms)
        if isinstance(geometry, MultiPolygon)
        else [part for part in getattr(geometry, "geoms", []) if isinstance(part, Polygon)]
    )
    for part in parts:
        if part.is_empty:
            continue
        axes.add_patch(
            patch_from_polygon(
                part, facecolor=colour, edgecolor=edge, linewidth=width, alpha=alpha,
                zorder=zorder,
            )
        )  # fmt: skip


def _line_parts(geometry) -> list:
    """The line strings of ``geometry``: its own, its parts' or its polygons' rings."""

    from shapely.geometry import LinearRing, LineString, Polygon

    if geometry is None or geometry.is_empty:
        return []
    if isinstance(geometry, LineString | LinearRing):
        return [LineString(geometry.coords)]
    if isinstance(geometry, Polygon):
        return [LineString(ring.coords) for ring in (geometry.exterior, *geometry.interiors)]
    return [line for part in getattr(geometry, "geoms", []) for line in _line_parts(part)]


@dataclass(frozen=True)
class Ground:
    """A map panel's ground where its package draws a satellite background: the terrain's
    hillshade (``None`` without terrain), the background on its scene's own cells (an RGBA
    image, 0 to 1, north row first) over ``extent`` (west, east, south, north), the opacity it is
    drawn at over the hillshade and the credit naming it (``satellite_background.Background``)."""

    relief: Relief | None
    image: np.ndarray
    extent: tuple[float, float, float, float]
    opacity: float
    credit: str


def draw_relief(axes, relief, frame, *, alpha=None, zorder: float = 0.0, credit: bool = True):
    """Draw a map's ground beneath its data, on the frame (west, east, south, north) the axes show.

    ``relief`` is a :class:`Relief`, drawn in grey at ``alpha``, or a :class:`Ground`: its
    hillshade drawn so, then its satellite background over it at the ground's opacity, so the
    background is clear and only the hillshade shows where the scene holds no value, and, where
    ``credit``, the background's credit above the scale bar. Both are pictures, drawn bilinearly
    (``ImageKind.PICTURE``).
    """

    ground = relief if isinstance(relief, Ground) else None
    shade = ground.relief if ground is not None else relief
    if shade is not None:
        draw_cells(
            axes, shade.shade, shade.extent, cmap=color_ramps.colormap("hillshade"), vmin=0.0,
            vmax=1.0, alpha=alpha, zorder=zorder, kind=ImageKind.PICTURE,
        )  # fmt: skip
    if ground is None:
        return
    draw_cells(
        axes, ground.image, ground.extent, alpha=ground.opacity, zorder=zorder,
        kind=ImageKind.PICTURE,
    )  # fmt: skip
    if credit:
        # Above the scale bar's box (``scale_bar``), at its left edge: the corner where the map's
        # furniture already stands, clear of the geological legend in the lower right.
        span = max(frame[1] - frame[0], frame[3] - frame[2])
        x = frame[0] + (frame[1] - frame[0]) * 0.04 - span * 0.01
        y = frame[2] + (frame[3] - frame[2]) * 0.04 + span * 0.036
        box = {"facecolor": "white", "alpha": 0.8, "edgecolor": "none", "pad": 1.0}
        axes.text(
            x, y, ground.credit, fontsize=4.8, color="#333333", ha="left", va="bottom", zorder=5,
            linespacing=1.1, bbox=box,
        )  # fmt: skip


def table(figure, rows, *, x: float, y: float, widths, size: float, bold_first: bool = True):
    """A table set as text from figure position ``x``, ``y`` down: the first row is the header,
    every value cut to its column's width (``widths`` in figure fractions). Returns the ``y``
    below the last row."""

    line = size * 1.45 / (SHEET_SIZE_IN[1] * 72)
    renderer = figure.canvas.get_renderer()
    for index, row in enumerate(rows):
        left = x
        for value, width in zip(row, widths, strict=True):
            chars = max(3, int(width * SHEET_SIZE_IN[0] * 72 / (size * 0.55)))
            text = str(value)
            item = figure.text(
                left, y, shortened(text, chars), fontsize=size, va="top",
                fontweight="bold" if index == 0 and bold_first else "normal",
            )  # fmt: skip
            # The character estimate suits average text; a value of wide letters can still run
            # into the next column, so a cell is measured as drawn and cut until it fits.
            room = 0.98 * width * figure.bbox.width
            while chars > 3 and item.get_window_extent(renderer).width > room:
                chars -= max(1, chars // 20)
                item.set_text(shortened(text, chars))
            left += width
        y -= line * (1.4 if index == 0 and bold_first else 1.0)
    return y


def shortened(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: max(1, limit - 3)].rstrip() + "..."


def exterior(geometry):
    """``geometry`` with its holes closed, so only its outer edge is drawn."""

    from shapely.geometry import MultiPolygon, Polygon

    if isinstance(geometry, Polygon):
        return Polygon(geometry.exterior)
    if isinstance(geometry, MultiPolygon):
        return MultiPolygon([Polygon(part.exterior) for part in geometry.geoms])
    return geometry


def draw_outline(axes, geometry, *, colour: str, width: float, dashes=None) -> None:
    from shapely.geometry import LineString, MultiLineString, MultiPolygon, Polygon

    if geometry is None or geometry.is_empty:
        return
    if isinstance(geometry, Polygon):
        rings = [geometry.exterior, *geometry.interiors]
    elif isinstance(geometry, MultiPolygon):
        rings = [ring for part in geometry.geoms for ring in (part.exterior, *part.interiors)]
    elif isinstance(geometry, LineString):
        rings = [geometry]
    elif isinstance(geometry, MultiLineString):
        rings = list(geometry.geoms)
    else:
        return
    for ring in rings:
        x, y = ring.xy
        line = axes.plot(x, y, color=colour, lw=width, zorder=3)[0]
        if dashes is not None:
            line.set_dashes(dashes)


def graticule(axes, frame, epsg: int, *, labelsize: float = 7) -> None:
    """Grid lines and coordinate labels at the interval the PDF map sheets use."""

    interval = pdf_map.nice_distance(max(frame[1] - frame[0], frame[3] - frame[2]) / 6)
    eastings = np.arange(math.ceil(frame[0] / interval), math.floor(frame[1] / interval) + 1)
    northings = np.arange(math.ceil(frame[2] / interval), math.floor(frame[3] / interval) + 1)
    axes.set_xticks(eastings * interval, [f"{value * interval:.0f} E" for value in eastings])
    axes.set_yticks(northings * interval, [f"{value * interval:.0f} N" for value in northings])
    axes.tick_params(labelsize=labelsize, length=3)
    for label in axes.get_yticklabels():
        label.set_rotation(90)
        label.set_verticalalignment("center")
    axes.grid(color="#9a9a9a", lw=0.35, alpha=0.6, zorder=2)
    axes.set_axisbelow(False)
    axes.set_xlabel(f"Easting (m), EPSG:{epsg}", fontsize=labelsize + 0.5)
    axes.set_ylabel("Northing (m)", fontsize=labelsize + 0.5)


def scale_bar(axes, frame) -> None:
    from matplotlib.patches import Rectangle

    span = max(frame[1] - frame[0], frame[3] - frame[2])
    distance = pdf_map.nice_distance(span / 5)
    x0 = frame[0] + (frame[1] - frame[0]) * 0.04
    y0 = frame[2] + (frame[3] - frame[2]) * 0.04
    height = span * 0.008
    axes.add_patch(
        Rectangle(
            (x0 - span * 0.01, y0 - span * 0.022),
            distance + span * 0.05,
            height + span * 0.04,
            facecolor="white",
            alpha=0.8,
            edgecolor="none",
            zorder=4,
        )
    )
    for index in range(4):
        axes.add_patch(
            Rectangle(
                (x0 + index * distance / 4, y0),
                distance / 4,
                height,
                facecolor="black" if index % 2 == 0 else "white",
                edgecolor="black",
                lw=0.6,
                zorder=5,
            )
        )
    for offset, text in ((0.0, "0"), (distance, pdf_map.format_distance(distance))):
        axes.text(x0 + offset, y0 - span * 0.004, text, fontsize=7, ha="center", va="top", zorder=5)


def north_arrow(figure, *, x: float = 0.935, y: float = 0.375, height: float = 0.07) -> None:
    """A grid-north arrow at figure position ``x``, ``y``, clear of the data."""

    from matplotlib.patches import Polygon

    half_width = height * 0.3 * SHEET_SIZE_IN[1] / SHEET_SIZE_IN[0]
    figure.add_artist(
        Polygon(
            [(x, y + height), (x - half_width, y), (x, y + height * 0.25), (x + half_width, y)],
            closed=True,
            transform=figure.transFigure,
            facecolor="black",
            edgecolor="black",
            lw=0.6,
        )
    )
    figure.text(x, y + height * 1.08, "N", ha="center", va="bottom", fontsize=12, weight="bold")
    figure.text(x, y - 0.008, "grid north", ha="center", va="top", fontsize=6.5)


def ramp_bar(
    figure,
    colour_scale: color_ramps.ColorScale,
    rect,
    *,
    title: str,
    size=7.5,
    horizontal: bool = False,
):
    """The colour ramp exactly as a map was coloured, with its axis in the scale's normalization.

    A logarithmic scale gets a logarithmic axis, so each tick sits where its value is coloured.
    Returns the axes.
    """

    from matplotlib.ticker import MaxNLocator

    bar = figure.add_axes(rect)
    low, high = colour_scale.minimum, colour_scale.maximum
    logarithmic = colour_scale.normalization == "log"
    ramp = np.geomspace(low, high, 257) if logarithmic else np.linspace(low, high, 257)
    image = color_ramps.colourize(ramp[None, :] if horizontal else ramp[::-1, None], colour_scale)
    bar.imshow(
        image,
        extent=(0.0, 1.0, 0.0, 1.0),
        origin="upper",
        aspect="auto",
        interpolation="nearest",
        transform=bar.transAxes,
    )
    value_axis = bar.xaxis if horizontal else bar.yaxis
    if horizontal:
        bar.set_yticks([])
    else:
        bar.set_xticks([])
        bar.yaxis.tick_right()
        bar.yaxis.set_label_position("right")
    if logarithmic:
        (bar.set_xscale if horizontal else bar.set_yscale)("log")
        plain_log_ticks(value_axis, low, high)
    else:
        value_axis.set_major_locator(
            MaxNLocator(nbins=8, symmetric=colour_scale.normalization == "symmetric")
        )
    (bar.set_xlim if horizontal else bar.set_ylim)(low, high)
    bar.tick_params(labelsize=size)
    bar.set_title(title, fontsize=size + 1, loc="left", pad=6)
    return bar


def plain_log_ticks(axis, low: float, high: float) -> None:
    """Ticks on a logarithmic axis labelled as plain numbers (0.5, 2, 50), not powers of ten.

    Over less than a factor of five the 1-2-5 steps leave one tick or none, so every integer
    multiple of a power of ten is ticked instead.
    """

    from matplotlib.ticker import FuncFormatter, LogLocator, MaxNLocator, NullFormatter

    ratio = high / low if low > 0 else float("inf")
    if ratio < 2.0:
        # Within a factor of two even the integer multiples leave one tick; evenly spaced
        # values read correctly there because the axis is nearly linear.
        axis.set_major_locator(MaxNLocator(nbins=5))
    else:
        subs = tuple(float(v) for v in range(1, 10)) if ratio < 5.0 else (1.0, 2.0, 5.0)
        axis.set_major_locator(LogLocator(base=10.0, subs=subs, numticks=12))
    axis.set_major_formatter(FuncFormatter(lambda value, _position: f"{value:g}"))
    axis.set_minor_formatter(NullFormatter())


def format_value(value) -> str:
    if value is None or not math.isfinite(float(value)):
        return MISSING
    magnitude = abs(float(value))
    if magnitude >= 100:
        return f"{float(value):,.0f}"
    if magnitude >= 1:
        return f"{float(value):.2f}"
    return f"{float(value):.3g}"


def wrapped(
    figure, notes, *, x: float, y: float, width: int, bottom: float, size: float = 7.5
) -> None:
    """Notes from ``y`` down to ``bottom``, wrapped to ``width`` characters at ``size``.

    Notes that would run past ``bottom`` are set smaller, with proportionally more characters
    to a line so the column keeps its width, as the PDF figure notes are. A caveat then stays
    whole on the sheet; only what does not fit at the smallest size is cut, and the cut is
    marked.
    """

    for scale in (1.0, 0.92, 0.85, 0.78):
        step = size * scale * 1.45 / (figure.get_figheight() * 72)
        # Each line with the height it takes: half a line more after the end of every note.
        lines = [
            (line, step * (1.5 if index == len(block) - 1 else 1.0))
            for block in (textwrap.wrap(str(note), round(width / scale)) for note in notes)
            for index, line in enumerate(block)
        ]
        if y - sum(height for _line, height in lines) + step * 0.5 >= bottom:
            break
    for position, (line, height) in enumerate(lines):
        if y - step < bottom:
            break
        cut = position + 1 < len(lines) and y - step - height < bottom
        figure.text(x, y, "..." if cut else line, fontsize=size * scale, va="top", color="#222222")
        y -= height


def raster_to_frame(
    path: Path,
    frame,
    epsg: int,
    *,
    bands: Sequence[int],
    pixels: int,
    kind: ImageKind = ImageKind.DATA,
):
    """The raster's bands on a grid ``pixels`` across the frame's extent (north-up array): for
    data each pixel the value of the cell beneath its centre (nearest neighbour), never a blend
    of cells; for a picture the value interpolated bilinearly at its centre (``ImageKind.warp``).

    ``frame`` need only carry ``xmin``/``ymin``/``xmax``/``ymax``. Values are returned in the
    band's physical units, its stored scale and offset applied: GEDTM30 stores heights as
    integer decimetres with a scale of 0.1. A sheet reads a raster on its own cells instead
    (:func:`raster_window`).
    """

    import rasterio
    from affine import Affine
    from rasterio.warp import reproject

    span_x = frame.xmax - frame.xmin
    span_y = frame.ymax - frame.ymin
    width = int(pixels)
    height = max(1, int(round(width * span_y / span_x)))
    cell_x = span_x / width
    cell_y = span_y / height
    destination_transform = Affine(cell_x, 0.0, frame.xmin, 0.0, -cell_y, frame.ymax)
    stack = np.full((len(bands), height, width), np.nan, dtype=float)
    with rasterio.open(path) as dataset:
        for position, band in enumerate(bands):
            target = np.full((height, width), np.nan, dtype="float32")
            reproject(
                source=rasterio.band(dataset, band),
                destination=target,
                dst_transform=destination_transform,
                dst_crs=f"EPSG:{epsg}",
                dst_nodata=np.nan,
                src_nodata=dataset.nodata,
                resampling=kind.warp,
            )
            scale, offset = dataset.scales[band - 1], dataset.offsets[band - 1]
            stack[position] = target * scale + offset
    return stack, (cell_x + cell_y) / 2.0


def raster_in_crs(
    path: Path, bands: Sequence[int], epsg: int, *, kind: ImageKind = ImageKind.DATA
) -> tuple[np.ndarray, list[float]]:
    """A raster's ``bands`` in ``epsg`` at its own grid, north row first, masked cells NaN, and
    its extent (west, south, east, north).

    A data raster stored in another CRS (EMIT's latitude-longitude grid) is warped cell for cell
    by nearest neighbour: a provider class code or a value is moved, never blended with its
    neighbours into one the run did not hold. A picture (a natural colour) is warped bilinearly
    (``ImageKind.warp``).
    """

    import rasterio
    from rasterio.transform import array_bounds
    from rasterio.warp import calculate_default_transform, reproject

    with rasterio.open(path) as dataset:
        if dataset.crs is not None and dataset.crs.to_epsg() == int(epsg):
            values = dataset.read(list(bands), masked=True).astype(float).filled(np.nan)
            bounds = dataset.bounds
            return values, [float(value) for value in bounds]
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
                resampling=kind.warp,
            )
    west, south, east, north = array_bounds(height, width, transform)
    return values.astype(float), [float(west), float(south), float(east), float(north)]


def hillshade(
    elevation: np.ndarray,
    cell: float,
    *,
    azimuth: float = 315.0,
    altitude: float = 45.0,
    cell_y: float | None = None,
):
    """Illumination, 0 to 1, of a north-up elevation grid (row 0 is the northern edge) of cells
    ``cell`` metres wide and ``cell_y`` (by default ``cell``) high.

    This is the terrain stack's illumination (`dem.illumination_cosine`: the light's compass
    azimuth from north and its altitude above the horizon), so a slope reads the same on a map
    sheet as on the terrain products. The grid is padded with its own edge values first: the
    gradient needs every neighbour of a cell, and the underlay must reach the edge of the frame.
    """

    filled = np.where(np.isfinite(elevation), elevation, np.nanmedian(elevation))
    padded = np.pad(filled, 1, mode="edge")
    from mining_pipeline.core.terrain import dem

    shade = dem.illumination_cosine(
        padded, cell, cell if cell_y is None else cell_y, azimuth=azimuth, altitude=altitude
    )
    return np.clip(shade.filled(np.nan)[1:-1, 1:-1], 0.0, 1.0)


def base_map(
    figure,
    rect,
    frame,
    *,
    epsg: int,
    relief=None,
    boundary=(),
    areas=(),
    labels: bool = True,
    furniture: bool = True,
    geology=(),
):
    """A map panel at ``rect`` over ``frame`` (west, east, south, north): the hillshade, or the
    satellite background over it, ``relief`` (:func:`draw_relief`), where given, the ``geology``
    maps (``geology_map.GeologyLayer``) filled pale under everything else, the licence
    ``boundary`` dashed and the named ``areas`` (name, geometry) outlined, labelled where
    ``labels``, with the graticule, scale bar, the geology's legend and the background's credit
    where ``furniture``; a small panel without furniture would be covered by the legend. Returns
    the axes."""

    axes = figure.add_axes(rect)
    axes.set_facecolor(BACKGROUND)
    axes.set_xlim(frame[0], frame[1])
    axes.set_ylim(frame[2], frame[3])
    axes.set_aspect("equal", adjustable="box", anchor="C")
    draw_relief(axes, relief, frame, alpha=0.6, credit=furniture)
    if geology:
        from mining_pipeline.products import geology_map

        handles = geology_map.draw(axes, geology, frame)
        if furniture:
            geology_map.legend(axes, handles, geology)
    if furniture:
        graticule(axes, frame, epsg, labelsize=6)
        scale_bar(axes, frame)
    else:
        axes.set_xticks([])
        axes.set_yticks([])
    for geometry in boundary:
        draw_outline(axes, exterior(geometry), colour=BOUNDARY_COLOUR, width=1.0, dashes=(5, 3))
    for name, geometry in areas:
        draw_outline(axes, geometry, colour=AREA_COLOUR, width=1.1)
        point = geometry.representative_point()
        if labels and frame[0] < point.x < frame[1] and frame[2] < point.y < frame[3]:
            axes.text(point.x, point.y, name, fontsize=8, color=AREA_COLOUR, ha="center",
                      weight="bold", zorder=4)  # fmt: skip
    return axes
