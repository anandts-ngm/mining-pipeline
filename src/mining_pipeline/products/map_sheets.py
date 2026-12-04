"""The furniture every A4 PNG map sheet shares, drawn onto a figure its caller lays out.

Magnetic grids and geochemical zonation surfaces are different quantities on the same kind of
page: an A4 landscape sheet at 200 dpi with the licence boundary, grid lines labelled in the
project CRS, a scale bar, a grid-north arrow, a colour bar drawn exactly as the map was coloured
and a column of notes. Keeping that furniture in one place keeps the sheets of every product
reading alike. Nothing here computes a scientific quantity.
"""

from __future__ import annotations

import math
import re
import textwrap
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import numpy as np

from mining_pipeline.products import color_ramps, pdf_map
from mining_pipeline.products.image_kinds import ImageKind

__all__ = [
    "BACKGROUND",
    "BOUNDARY_COLOUR",
    "FURNITURE",
    "SHEET_DPI",
    "SHEET_SIZE_IN",
    "Ground",
    "Label",
    "Relief",
    "cell_pixels",
    "draw_areas",
    "draw_cells",
    "draw_lines",
    "draw_outline",
    "draw_relief",
    "draw_surface",
    "exterior",
    "fit_width",
    "footer",
    "format_value",
    "frame_hillshade",
    "graticule",
    "hillshade",
    "key_under",
    "label_lines",
    "line_handle",
    "new_sheet",
    "north_arrow",
    "panel_furniture",
    "place",
    "place_labels",
    "plain_log_ticks",
    "raster_in_crs",
    "raster_to_frame",
    "raster_window",
    "ramp_bar",
    "scale_bar",
    "sheet_credit",
    "shortened",
    "table",
    "terrain_relief",
    "titles",
    "wrapped",
    "written_extents",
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
    portrait sheet, each within the sheet's right margin (:func:`fit_width`)."""

    height = figure.get_figheight()
    fit_width(
        figure,
        figure.text(0.04, 1 - 0.372 / height, project, fontsize=14, fontweight="bold", va="top"),
        smallest=10.0,
    )
    fit_width(
        figure,
        figure.text(0.04, 1 - 0.703 / height, title, fontsize=11.5, va="top", color="#222222"),
        smallest=8.5,
    )


def footer(figure, text: str) -> None:
    fit_width(figure, figure.text(0.04, 0.025, text, fontsize=7, color="#333333"), smallest=5.0)


#: The right margin of a sheet, as a share of its width: the left margin titles and footers keep.
RIGHT_MARGIN = 0.96


def fit_width(figure, artist, *, right: float = RIGHT_MARGIN, smallest: float = 6.0) -> None:
    """Keep the text ``artist`` on ``figure`` left of ``right`` (a share of the sheet's width):
    set smaller, a quarter point at a time, down to ``smallest``; where it is still too long
    there, wrapped at a space onto as many lines as it needs. Text is never left running off the
    sheet, where it would be cut."""

    import textwrap

    renderer = figure.canvas.get_renderer()

    def fits() -> bool:
        box = artist.get_window_extent(renderer)
        # The renderer hints the letters at the figure's own resolution, and at 100 dpi (the
        # table pages') measures a line up to 3 % short of the one the PDF draws, which ran a
        # heading off the page: the line is also measured as the font draws it unhinted, with
        # the drill packages' margin for hinting.
        drawn = _drawn_width_in(artist) * figure.dpi
        return box.x0 + max(box.width, drawn) <= right * figure.bbox.width + 0.5

    if fits():
        return
    size = artist.get_fontsize()
    while size > smallest and not fits():
        size = max(smallest, size - 0.25)
        artist.set_fontsize(size)
    text = artist.get_text()
    width = len(max(text.splitlines(), key=len))
    while not fits() and width > 20:
        width = int(width * 0.9)
        artist.set_text("\n".join(textwrap.fill(line, width) for line in text.splitlines()))


def _drawn_width_in(artist) -> float:
    """The width in inches of the widest line of the text ``artist`` in its own font, as
    ``package_frame.text_width_in`` measures a line: unhinted, widened by its margin for
    hinting."""

    from mining_pipeline.products import package_frame

    font = artist.get_fontproperties()
    family = font.get_family()
    return max(
        package_frame.text_width_in(
            line,
            font.get_size_in_points(),
            family=family[0] if family else "sans-serif",
            weight=font.get_weight(),
            style=font.get_style(),
        )
        for line in (artist.get_text().splitlines() or [""])
    )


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
    ``most``, each at least a twentieth of the frame's width long), turned along each part, on a
    pale ground: at the part's middle, or, where that would cover a text already written (an
    area's name, another line's label, the furniture: :func:`written_extents`) or run out of the
    map, at the nearest place along the part that does neither. A part with no such place leaves
    its label to the next longest; where no part has one, the longest carries it at its middle,
    so that a line keeps its label. Returns how many labels were written."""

    from matplotlib.text import Text
    from shapely.geometry import box

    window = box(frame[0], frame[2], frame[1], frame[3])
    least = (frame[1] - frame[0]) / 20.0
    # A few more parts than labels are tried: each costs ten placements measured.
    parts = sorted(
        (part for part in _line_parts(geometry.intersection(window)) if part.length >= least),
        key=lambda part: -part.length,
    )[: 4 * most]
    if not parts:
        return 0
    axes.apply_aspect()
    renderer = axes.figure.canvas.get_renderer()
    inside = axes.get_window_extent(renderer)

    def set_along(item, part, share: float) -> None:
        middle = part.interpolate(share, normalized=True)
        ahead = part.interpolate(min(part.length, part.project(middle) + least / 4))
        behind = part.interpolate(max(0.0, part.project(middle) - least / 4))
        angle = math.degrees(math.atan2(ahead.y - behind.y, ahead.x - behind.x))
        item.set_position((middle.x, middle.y))
        item.set_rotation(angle - 180 if angle > 90 else angle + 180 if angle < -90 else angle)

    def write():
        return axes.text(
            0.0, 0.0, text, fontsize=size, color=colour, rotation_mode="anchor", ha="center",
            va="center", zorder=zorder,
            bbox={"boxstyle": "round,pad=0.12", "facecolor": "white", "edgecolor": "none",
                  "alpha": 0.75},
        )  # fmt: skip

    written = 0
    for part in parts:
        if written == most:
            break
        taken = written_extents(axes, renderer)
        item = write()
        for share in (0.5, 0.4, 0.6, 0.3, 0.7, 0.2, 0.8, 0.1, 0.9):
            set_along(item, part, share)
            extent = Text.get_window_extent(item, renderer)
            clear = inside.contains(extent.x0, extent.y0) and inside.contains(extent.x1, extent.y1)
            if clear and not any(extent.overlaps(other) for other in taken):
                written += 1
                break
        else:
            item.remove()
    if not written:
        set_along(write(), parts[0], 0.5)
        written = 1
    return written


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
            x, y, ground.credit, fontsize=4.8, color="#333333", ha="left", va="bottom",
            zorder=FURNITURE_ZORDER + 0.1, gid=FURNITURE,
            linespacing=1.1, bbox=box,
        )  # fmt: skip


def table(figure, rows, *, x: float, y: float, widths, size: float, bold_first: bool = True):
    """A table set as text from figure position ``x``, ``y`` down: the first row is the header,
    each heading wrapped onto as many lines as its column's width (``widths`` in figure
    fractions) needs, every value cut to that width. Returns the ``y`` below the last row."""

    line = size * 1.45 / (SHEET_SIZE_IN[1] * 72)
    renderer = figure.canvas.get_renderer()
    for index, row in enumerate(rows):
        left = x
        heading = index == 0 and bold_first
        lines = 1
        for value, width in zip(row, widths, strict=True):
            chars = max(3, int(width * SHEET_SIZE_IN[0] * 72 / (size * 0.55)))
            text = str(value)
            item = figure.text(
                left, y, text if heading else shortened(text, chars), fontsize=size, va="top",
                fontweight="bold" if heading else "normal",
            )  # fmt: skip
            # The character estimate suits average text; a value of wide letters can still run
            # into the next column, so a cell is measured as drawn and cut until it fits. A
            # heading is wrapped instead: cut, it would lose the name of its column.
            room = 0.98 * width * figure.bbox.width
            while chars > 3 and item.get_window_extent(renderer).width > room:
                chars -= max(1, chars // 20)
                item.set_text(textwrap.fill(text, chars) if heading else shortened(text, chars))
            lines = max(lines, item.get_text().count("\n") + 1)
            left += width
        y -= line * (lines + 0.4 if heading else 1.0)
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


def graticule(
    axes, frame, epsg: int, *, labelsize: float = 7, titled: bool = True, divisions: int = 6
) -> None:
    """Grid lines and coordinate labels about ``divisions`` to the longer side, at the interval
    the PDF map sheets use; the axes are titled with the easting, northing and CRS where
    ``titled``."""

    interval = pdf_map.nice_distance(max(frame[1] - frame[0], frame[3] - frame[2]) / divisions)
    eastings = np.arange(math.ceil(frame[0] / interval), math.floor(frame[1] / interval) + 1)
    northings = np.arange(math.ceil(frame[2] / interval), math.floor(frame[3] / interval) + 1)
    axes.set_xticks(eastings * interval, [f"{value * interval:.0f} E" for value in eastings])
    axes.set_yticks(northings * interval, [f"{value * interval:.0f} N" for value in northings])
    axes.tick_params(labelsize=labelsize, length=3 if titled else 2, pad=3 if titled else 1.5)
    for label in axes.get_yticklabels():
        label.set_rotation(90)
        label.set_verticalalignment("center")
    axes.grid(color="#9a9a9a", lw=0.35, alpha=0.6, zorder=2)
    axes.set_axisbelow(False)
    if titled:
        axes.set_xlabel(f"Easting (m), EPSG:{epsg}", fontsize=labelsize + 0.5)
        axes.set_ylabel("Northing (m)", fontsize=labelsize + 0.5)


#: The size of the coordinates and the scale bar's numbers on one of several small map panels
#: on a sheet (``base_map(furniture="panel")``).
PANEL_FURNITURE_SIZE = 4.5


def panel_furniture(axes, frame, epsg: int) -> None:
    """The furniture of one of several small map panels on a sheet: its coordinates and grid
    lines and a scale bar, small. The sheet's footer names the CRS, and the sheet draws one north
    arrow and one background credit for all its panels (:func:`north_arrow`,
    :func:`sheet_credit`)."""

    # Half the lines of a full map: a panel a quarter of the sheet across has room for three or
    # four coordinates of seven digits a side.
    graticule(axes, frame, epsg, labelsize=PANEL_FURNITURE_SIZE, titled=False, divisions=3)
    scale_bar(axes, frame, size=PANEL_FURNITURE_SIZE + 0.5)


#: How high a map's furniture (its scale bar and the background's credit) is drawn: above every
#: mark and label of the data, so a pick or sample named in the corner cannot cover the scale or
#: the attribution the background's licence asks for.
FURNITURE_ZORDER = 9.0
#: The ``gid`` a map's furniture is drawn with, so that the names set later keep clear of it
#: (:func:`written_extents`). Its height cannot tell it: a plan draws its trench and names above
#: the furniture's height, and those a name may lie beside.
FURNITURE = "map-furniture"


def scale_bar(axes, frame, *, size: float = 7.0) -> None:
    """A scale bar in the lower left corner of the map over ``frame``, its numbers at ``size``
    points."""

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
            zorder=FURNITURE_ZORDER,
            gid=FURNITURE,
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
                zorder=FURNITURE_ZORDER + 0.1,
                gid=FURNITURE,
            )
        )
    for offset, text in ((0.0, "0"), (distance, pdf_map.format_distance(distance))):
        axes.text(x0 + offset, y0 - span * 0.004, text, fontsize=size, ha="center", va="top",
                  zorder=FURNITURE_ZORDER + 0.1, gid=FURNITURE)  # fmt: skip


def north_arrow(figure, *, x: float = 0.935, y: float = 0.375, height: float = 0.07) -> None:
    """A grid-north arrow at figure position ``x``, ``y``, clear of the data; its letters
    shrink with an arrow shorter than the usual ``0.07`` of the sheet's height."""

    from matplotlib.patches import Polygon

    half_width = height * 0.3 * SHEET_SIZE_IN[1] / SHEET_SIZE_IN[0]
    shrink = min(1.0, height / 0.07)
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
    figure.text(x, y + height * 1.08, "N", ha="center", va="bottom",
                fontsize=max(7.0, 12 * shrink), weight="bold")  # fmt: skip
    figure.text(x, y - 0.008 * shrink, "grid north", ha="center", va="top",
                fontsize=max(5.0, 6.5 * shrink))  # fmt: skip


def sheet_credit(figure, credit: str | None, *, x: float, y: float, ha: str = "left") -> None:
    """The background's ``credit`` (``Ground.credit``) once for a sheet of small map panels,
    which leave it off each panel (``base_map(furniture="panel")``), at figure position ``x``,
    ``y`` (its lower edge); nothing where the panels lie on no satellite background."""

    if credit:
        figure.text(x, y, credit, fontsize=5.2, color="#333333", ha=ha, va="bottom",
                    linespacing=1.15)  # fmt: skip


@dataclass(frozen=True)
class Label:
    """A name to place beside its point (``x``, ``y`` in data units) by :func:`place`: drawn in
    ``style`` (matplotlib text keywords: ``fontsize``, ``color``, ``fontweight``, ``zorder``) over
    the call's own, its point marked ``mark_pt`` points across from the centre (``None`` for the
    call's ``marker_pt``; 0 where nothing marks it), tried first towards ``toward`` (a direction
    on the page) where given, and placed before every label of a larger ``rank``."""

    x: float
    y: float
    text: str
    style: dict = field(default_factory=dict)
    mark_pt: float | None = None
    toward: tuple[float, float] | None = None
    rank: int = 0


def _label_offsets(toward: tuple[float, float] | None = None):
    """Where :func:`place` tries a name, in points from its point: beside it first, then on
    rings further out, eight places on the first ring and more on each wider one; on each ring
    the places nearest ``toward`` first where it is given."""

    rings = [[(3.5, 3.0), (3.5, -3.0), (-3.5, 3.0), (-3.5, -3.0)]]
    for ring, radius in enumerate((10.0, 16.0, 23.0, 31.0, 40.0, 50.0)):
        count = 8 + 4 * ring
        angles = (math.pi / 4 + 2 * math.pi * step / count for step in range(count))
        rings.append([(radius * math.cos(angle), radius * math.sin(angle)) for angle in angles])
    for offsets in rings:
        if toward is not None:
            offsets = sorted(
                offsets, key=lambda o: -(o[0] * toward[0] + o[1] * toward[1]) / math.hypot(*o)
            )
        yield from offsets


def written_extents(axes, renderer) -> list:
    """What a name or a line's label written now must keep clear of, in display units: every
    text already written in ``axes`` (an annotation without its leader line), every legend in
    them and the map's furniture (:data:`FURNITURE`, its scale bar and background credit)."""

    from matplotlib.legend import Legend
    from matplotlib.text import Text

    extents = []
    for child in axes.get_children():
        if not child.get_visible():
            continue
        if isinstance(child, Text):
            if child.get_text():
                extents.append(Text.get_window_extent(child, renderer))
        elif isinstance(child, Legend) or child.get_gid() == FURNITURE:
            extents.append(child.get_window_extent(renderer))
    return extents


def place_labels(axes, names, xs, ys, *, size: float = 5.0, marker_pt: float = 2.6,
                 zorder: float = 7.0) -> None:  # fmt: skip
    """Each name beside its point (``xs``, ``ys`` in data units), placed by :func:`place`."""

    labels = [
        Label(float(x), float(y), str(name)) for name, x, y in zip(names, xs, ys, strict=True)
    ]
    place(axes, labels, size=size, marker_pt=marker_pt, zorder=zorder)


def place(axes, labels: Sequence[Label], *, size: float = 5.0, marker_pt: float = 2.6,
          zorder: float = 7.0) -> None:  # fmt: skip
    """Each label beside its point where it is clear of the other points' marks, of every text
    already written in the axes (:func:`written_extents`: area names, contour labels, the
    furniture), of the names already placed and of their leader lines, inside the axes; else
    further out with a thin leader line back to its point, one that crosses no name. Points a
    few metres apart then do not print their names over each other. Labels are placed by rank,
    and within a rank those of the most crowded points first, nearest their points. A name with
    no clear place takes the one where it covers the fewest others: every name is written. Each
    has a white edge to read on any ground.
    """

    import matplotlib.patheffects as effects
    from matplotlib import cbook
    from matplotlib.font_manager import FontProperties
    from matplotlib.transforms import Bbox

    if not labels:
        return
    axes.apply_aspect()
    renderer = axes.figure.canvas.get_renderer()
    pixels = axes.figure.dpi / 72.0
    inside = axes.get_window_extent(renderer)
    where = np.array([(label.x, label.y) for label in labels], dtype=float)
    points = axes.transData.transform(where)
    halves = [(marker_pt if label.mark_pt is None else label.mark_pt) * pixels for label in labels]
    marks = [
        Bbox.from_bounds(px - half, py - half, 2 * half, 2 * half)
        for (px, py), half in zip(points, halves, strict=True)
    ]
    apart = np.hypot(*(points[:, None, :] - points[None, :, :]).transpose(2, 0, 1))
    crowding = (apart < 30 * pixels).sum(axis=1)
    order = sorted(range(len(points)), key=lambda k: (labels[k].rank, -int(crowding[k])))
    placed = written_extents(axes, renderer)
    leaders: list[tuple[np.ndarray, np.ndarray]] = []
    halo = [effects.withStroke(linewidth=1.6, foreground="white")]
    along = np.linspace(0.1, 0.95, 12)[:, None]

    def crosses(start, end, box) -> bool:
        return any(box.contains(x, y) for x, y in start + along * (end - start))

    for index in order:
        label, point = labels[index], points[index]
        style = {"fontsize": size, "zorder": zorder, **label.style}
        font = FontProperties(
            size=style["fontsize"], weight=label.style.get("fontweight", "normal")
        )
        width, height, _descent = renderer.get_text_width_height_descent(
            label.text, font, cbook.is_math_text(label.text)
        )
        # The name's white edge and the line spacing a reader needs between two names.
        width, height = width + 1.6 * pixels, height + 1.6 * pixels
        others = [mark for k, mark in enumerate(marks) if k != index and halves[k] > 0]
        best = None
        for dx, dy in _label_offsets(label.toward):
            x0 = point[0] + dx * pixels - (width if dx < 0 else 0.0)
            box = Bbox.from_bounds(x0, point[1] + dy * pixels - height / 2, width, height)
            if not inside.contains(box.x0, box.y0) or not inside.contains(box.x1, box.y1):
                continue
            anchor = np.array([box.x1 if dx < 0 else box.x0, point[1] + dy * pixels])
            # A name over another name is the fault to avoid first, then a name over a mark,
            # then a leader line through a name.
            covered = 100 * sum(box.overlaps(other) for other in placed)
            covered += 10 * sum(box.overlaps(other) for other in others)
            covered += sum(crosses(start, end, box) for start, end in leaders)
            if math.hypot(dx, dy) > 6.0:
                covered += sum(crosses(point, anchor, other) for other in placed)
            if best is None or covered < best[0]:
                best = (covered, dx, dy, box, anchor)
            if covered == 0:
                break
        if best is None:
            box = Bbox.from_bounds(point[0], point[1], width, height)
            best = (0, 3.5, 3.0, box, point)
        _covered, dx, dy, box, anchor = best
        far = math.hypot(dx, dy) > 6.0
        axes.annotate(
            label.text, (float(where[index][0]), float(where[index][1])),
            xytext=(dx, dy), textcoords="offset points",
            ha="right" if dx < 0 else "left", va="center", path_effects=halo,
            arrowprops={"arrowstyle": "-", "lw": 0.35, "color": "#444444", "shrinkA": 0,
                        "shrinkB": halves[index] / pixels + 0.5} if far else None,
            annotation_clip=False, **style,
        )  # fmt: skip
        placed.append(box)
        if far:
            leaders.append((point, anchor))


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
    A linear axis is labelled with as many plain numbers as its length holds: never with a
    multiplier set apart at its end ('1e-7'), which reads as a value of its own. Returns the
    axes.
    """

    from matplotlib.ticker import FuncFormatter, MaxNLocator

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
        plain_log_ticks(value_axis, low, high, size=size)
    else:
        width_in, height_in = figure.get_size_inches()
        length = (rect[2] * width_in if horizontal else rect[3] * height_in) * 72
        widest = max(len(f"{value:g}") for value in (low, high, (high - low) / 7 + low))
        room = (0.64 * widest + 1.5) * size if horizontal else 1.8 * size
        value_axis.set_major_locator(
            MaxNLocator(nbins=int(min(8, max(2, length // room))),
                        symmetric=colour_scale.normalization == "symmetric")
        )  # fmt: skip
        value_axis.set_major_formatter(
            FuncFormatter(lambda value, _position: f"{value:g}".replace("-", "−"))
        )
    (bar.set_xlim if horizontal else bar.set_ylim)(low, high)
    bar.tick_params(labelsize=size)
    heading = bar.set_title(title, fontsize=size + 1, loc="left", pad=6)
    fit_width(figure, heading, smallest=max(5.0, size - 1.0))
    return bar


#: The steps within a power of ten a logarithmic axis may label, densest first.
LOG_STEPS = (tuple(float(v) for v in range(1, 10)), (1.0, 2.0, 5.0), (1.0, 3.0), (1.0,))


def plain_log_ticks(axis, low: float, high: float, *, size: float = 7.0) -> None:
    """Ticks on a logarithmic axis labelled as plain numbers (0.5, 2, 50), not powers of ten,
    their labels ``size`` points.

    The densest steps of :data:`LOG_STEPS` whose closest labels keep apart along the axis's
    length are used: every integer multiple of a power of ten over a short range, 1-2-5 where a
    power of ten has room for them, then fewer, down to every power of ten or, on a short axis
    over many, every other one. Labels set by a fixed step ran into each other on a short colour
    bar ('5000 10000').
    """

    from matplotlib.ticker import FuncFormatter, LogLocator, MaxNLocator, NullFormatter

    axis.set_major_formatter(FuncFormatter(lambda value, _position: f"{value:g}"))
    axis.set_minor_formatter(NullFormatter())
    ratio = high / low if low > 0 else float("inf")
    if ratio < 2.0:
        # Within a factor of two even the integer multiples leave one tick; evenly spaced
        # values read correctly there because the axis is nearly linear.
        axis.set_major_locator(MaxNLocator(nbins=5))
        return
    decades = math.log10(ratio) if math.isfinite(ratio) else 6.0
    box = axis.axes.get_position()
    width_in, height_in = axis.axes.figure.get_size_inches()
    horizontal = axis is axis.axes.xaxis
    length = (box.width * width_in if horizontal else box.height * height_in) * 72
    widest = max(
        len(f"{step * 10 ** math.floor(math.log10(end)):g}")
        for end in (low, high)
        if end > 0 and math.isfinite(end)
        for step in (1, 2)
    ) if high > 0 else 3  # fmt: skip
    # A label's room along the axis, in points: its width across a horizontal axis (DejaVu Sans
    # digits advance about 0.64 em), its height up a vertical one, with a gap of half a line.
    room = (0.64 * widest + 0.6) * size if horizontal else 1.6 * size
    per_decade = length / max(decades, 1e-9)
    for steps in LOG_STEPS:
        closest = min(
            math.log10(b / a) for a, b in zip(steps, (*steps[1:], 10.0 * steps[0]), strict=True)
        )
        if closest * per_decade >= room:
            axis.set_major_locator(LogLocator(base=10.0, subs=steps, numticks=12))
            return
    axis.set_major_locator(
        LogLocator(base=10.0, subs=(1.0,), numticks=max(2, int(length // room) + 1))
    )


def format_value(value) -> str:
    if value is None or not math.isfinite(float(value)):
        return MISSING
    magnitude = abs(float(value))
    if magnitude >= 100:
        return f"{float(value):,.0f}"
    if magnitude >= 1:
        return f"{float(value):.2f}"
    return f"{float(value):.3g}"


#: The smallest size, in points, notes are set at to fit their column: smaller cannot be read
#: on a printed page.
SMALLEST_NOTE_SIZE = 5.0


class _NoteWrapper(textwrap.TextWrapper):
    """Wraps notes as ``textwrap`` does, except that a web address or path too long for the
    column breaks after one of its slashes rather than at an arbitrary letter ('htt / ps://')."""

    def _split(self, text):
        return [
            part
            for chunk in super()._split(text)
            for part in (re.split(r"(?<=/)(?!/)", chunk) if "/" in chunk.strip("/") else [chunk])
            if part
        ]


def wrap_note(text: str, width: int) -> list[str]:
    """``text`` wrapped to lines of ``width`` characters (:class:`_NoteWrapper`)."""

    return _NoteWrapper(width).wrap(text)


def wrapped(
    figure, notes, *, x: float, y: float, width: int, bottom: float, size: float = 7.5
) -> list[str]:
    """Notes from ``y`` down to ``bottom``, wrapped to ``width`` characters at ``size``.

    Notes that would run past ``bottom`` are set smaller, a step at a time down to
    :data:`SMALLEST_NOTE_SIZE`, with proportionally more characters to a line so the column
    keeps its width, as the PDF figure notes are. A caveat then stays whole on the sheet. Where
    even the smallest size cannot hold them all, the notes that fit are drawn whole and a last
    line says how many are not; those are returned, for the caller to set elsewhere. A note is
    never cut short without a word.
    """

    notes = [str(note) for note in notes]
    smallest = min(1.0, SMALLEST_NOTE_SIZE / size)
    scales = [s for s in (1.0, 0.92, 0.85, 0.78, 0.72, 0.66, 0.6) if s > smallest] + [smallest]

    def laid_out(scale: float):
        step = size * scale * 1.45 / (figure.get_figheight() * 72)
        # Each note's lines with the height each takes: half a line more after a note's last.
        blocks = [
            [(line, step * (1.5 if index == len(block) - 1 else 1.0))
             for index, line in enumerate(block)]
            for block in (wrap_note(note, round(width / scale)) for note in notes)
        ]  # fmt: skip
        return step, blocks

    for scale in scales:
        step, blocks = laid_out(scale)
        if y - sum(h for block in blocks for _line, h in block) + step * 0.5 >= bottom:
            break
    drawn = 0
    room = y - bottom + step * 0.5
    for count, block in enumerate(blocks):
        need = sum(h for _line, h in block)
        # The last note to fit leaves a line for the word on the notes not drawn.
        rest = step * 1.5 if count + 1 < len(blocks) else 0.0
        if need + rest > room:
            break
        room -= need
        drawn += 1
    for block in blocks[:drawn]:
        for line, height in block:
            figure.text(x, y, line, fontsize=size * scale, va="top", color="#222222")
            y -= height
    left = notes[drawn:]
    if left:
        figure.text(
            x, y, f"{len(left)} further note{'s' if len(left) > 1 else ''} did not fit here.",
            fontsize=size * scale, va="top", color="#222222", style="italic",
        )  # fmt: skip
    return left


#: How far above the bottom of a sheet a key under its panels may reach: clear of the footer
#: (:func:`footer`, set at 0.025 of the sheet's height in 7 pt type).
KEY_FLOOR = 0.05


def key_under(
    figure,
    handles,
    grid,
    *,
    x: float,
    columns: int = 4,
    size: float = 6.0,
    right: float = RIGHT_MARGIN,
    floor: float = KEY_FLOOR,
):
    """A key of many entries in ``columns`` columns from ``x`` to ``right``, under the panels
    ``grid`` (a ``GridSpec``) lays out, each label whole and wrapped to its column's width.
    Where the key would reach below ``floor``, the panels are raised by as much, so it meets
    neither the footer nor the panels' own tick labels. Returns the legend."""

    from mining_pipeline.products import package_frame

    # A column holds the symbol (2 ems), the space after it (0.8) and the space before the next
    # column (2), matplotlib's defaults for a legend.
    room = (right - x) * figure.get_figwidth() / columns - 4.8 * size / 72.0
    for handle in handles:
        handle.set_label(package_frame.wrap(handle.get_label(), room, size))
    axes = [item for item in figure.axes if item.get_subplotspec() is not None]
    axes = [item for item in axes if item.get_subplotspec().get_gridspec() is grid]
    renderer = figure.canvas.get_renderer()
    to_figure = figure.transFigure.inverted()

    def lowest() -> float:
        return min(item.get_tightbbox(renderer).transformed(to_figure).y0 for item in axes)

    top = lowest() - 0.012
    legend = figure.legend(
        handles=handles, loc="upper left", bbox_to_anchor=(x, top), ncol=columns, fontsize=size,
        frameon=False, borderaxespad=0.0,
    )  # fmt: skip
    reach = legend.get_window_extent(renderer).transformed(to_figure).y0
    if reach < floor:
        grid.update(bottom=grid.get_subplot_params(figure).bottom + floor - reach)
        # The grid moves the panels of pyplot's own figures only; a sheet is not one of them.
        for item in axes:
            item.set_subplotspec(item.get_subplotspec())
        legend.set_bbox_to_anchor((x, lowest() - 0.012), transform=figure.transFigure)
    return legend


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
    furniture: bool | Literal["panel"] = True,
    geology=(),
):
    """A map panel at ``rect`` over ``frame`` (west, east, south, north): the hillshade, or the
    satellite background over it, ``relief`` (:func:`draw_relief`), where given, the ``geology``
    maps (``geology_map.GeologyLayer``) filled pale under everything else, the licence
    ``boundary`` dashed and the named ``areas`` (name, geometry) outlined, labelled where
    ``labels``. Where ``furniture`` it carries the graticule, scale bar, the geology's legend and
    the background's credit; one of several small panels on a sheet (``"panel"``) carries
    small coordinates and a scale bar (:func:`panel_furniture`), since the legend would cover it
    and the sheet draws the north arrow and the credit once. Returns the axes."""

    full = furniture is True
    axes = figure.add_axes(rect)
    axes.set_facecolor(BACKGROUND)
    axes.set_xlim(frame[0], frame[1])
    axes.set_ylim(frame[2], frame[3])
    axes.set_aspect("equal", adjustable="box", anchor="C")
    draw_relief(axes, relief, frame, alpha=0.6, credit=full)
    if geology:
        from mining_pipeline.products import geology_map

        handles = geology_map.draw(axes, geology, frame)
        if full:
            geology_map.legend(axes, handles, geology)
    if full:
        graticule(axes, frame, epsg, labelsize=6)
        scale_bar(axes, frame)
    elif furniture == "panel":
        panel_furniture(axes, frame, epsg)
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
