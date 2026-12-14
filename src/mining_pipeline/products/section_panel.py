"""One model section drawn as a panel: the renderer every package that draws a section shares.

A package turns its own section into a :class:`SectionPanel` (its display grid, the field as
drawn, the colour scale, the ground, the depth of investigation, the model's base, the ground no
model reaches, the chargeable thresholds and the electrodes) and draws it with :func:`draw`, then
its colour bar with :func:`bar`; over it each package draws only its own marks (holes, labels),
and the deposit-hypothesis bodies in the one outline every section draws them in
(:func:`draw_outline`, keyed by :func:`outline_key`). The IP packages (``ip_package``) and the
drill design package's long and hole sections (``drill_package_sections``) draw every model
section here, so a model drawn along the same line looks the same in each of them: the same
colours, the same lines and the same hatch. Nothing here reads a model or changes a value.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from mining_pipeline.products import color_ramps, map_sheets, section_frame
from mining_pipeline.products.ip_section_display import (
    BASE_LINE,
    CONTOUR_DASHES,
    DISPLAY_STEP_M,
    DOI_LINE,
    Section,
    ThresholdMarks,
    below_ground,
    clip_to_ground,
    decade_ticks,
    hatch_unmodelled,
    threshold_marks,
)

__all__ = [
    "BAR_GAP_IN",
    "BAR_WIDTH_IN",
    "BODY_CASING_WIDTH",
    "BODY_DOTS",
    "BODY_LINE_WIDTH",
    "GROUND_LINE",
    "Contour",
    "Drawn",
    "SectionPanel",
    "bar",
    "bar_rect",
    "contour_lines",
    "contour_values",
    "draw",
    "draw_outline",
    "marks",
    "of_section",
    "outline_key",
    "pixel_outline",
    "scale_between",
    "threshold_key",
]

#: The ground line every section panel draws.
GROUND_LINE: dict[str, Any] = {"color": "black", "lw": 0.9}
#: The electrodes, as ticks standing on the ground.
STATION_MARK: dict[str, Any] = {
    "ls": "none",
    "marker": "|",
    "markersize": 3,
    "color": "black",
    "markeredgewidth": 0.6,
}
#: A panel's colour bar: its gap from the panel and its width, in inches on the sheet (0.8 % and
#: 0.9 % of an A4 sheet's width, as the IP package has drawn them), and the share of the panel's
#: height it stands over.
BAR_GAP_IN = 0.008 * map_sheets.SHEET_SIZE_IN[0]
BAR_WIDTH_IN = 0.009 * map_sheets.SHEET_SIZE_IN[0]
BAR_SHARE = 0.86


@dataclass(frozen=True)
class Contour:
    """A chargeable threshold a panel contours: its ``level`` and the pixels it is drawn over
    (``where``, rows by columns; every pixel where ``None``), such as one IP source's columns
    where a panel draws several."""

    level: float
    where: np.ndarray | None = None


@dataclass(frozen=True)
class SectionPanel:
    """A model section as a panel draws it.

    ``x`` are the display grid's columns (positions along the section, metres) and ``z`` its
    rows (elevations, increasing), each ``DISPLAY_STEP_M`` apart; ``field`` the quantity as
    drawn on them, rows by columns, NaN where nothing is drawn, coloured on ``scale``.
    ``ground`` is the ground line at each column, above which the drawing is clipped; ``doi``
    the depth of investigation's elevation at each column (NaN breaks the line, as at a seam
    between two models); ``base`` the model's base, drawn dashed where it lies above the panel's
    foot; ``unmodelled`` the pixels under the ground no model reaches, hatched; ``contours`` the
    chargeable thresholds; and ``stations`` the electrodes' positions along the section.
    """

    x: np.ndarray
    z: np.ndarray
    field: np.ndarray
    scale: color_ramps.ColorScale
    ground: np.ndarray
    doi: np.ndarray | None = None
    base: np.ndarray | None = None
    unmodelled: np.ndarray | None = None
    contours: tuple[Contour, ...] = ()
    stations: np.ndarray | None = None

    @property
    def extent(self) -> tuple[float, float, float, float]:
        half = DISPLAY_STEP_M / 2
        return (
            float(self.x[0]) - half,
            float(self.x[-1]) + half,
            float(self.z[0]) - half,
            float(self.z[-1]) + half,
        )


@dataclass(frozen=True)
class Drawn:
    """What :func:`draw` drew, for the page's key, its colour bar and its words: whether it drew
    the model's base and hatched ground no model reaches, how it shows each of the panel's
    chargeable thresholds (``marks``, in the order of ``SectionPanel.contours``) and each
    threshold's contour (``None`` where it draws none)."""

    based: bool = False
    hatched: bool = False
    marks: tuple[ThresholdMarks, ...] = ()
    contours: tuple[Any, ...] = ()

    @property
    def contoured(self) -> bool:
        return any(found.contour for found in self.marks)


def of_section(s: Section, name: str) -> SectionPanel:
    """The panel of quantity ``name`` (``chargeability`` or ``resistivity``) of an IP section
    (``ip_section_display.Section``, a line's 2.5-D model or a joint 3-D model along it):
    chargeability contoured at its run's chargeable threshold."""

    threshold = s.line.chargeable_mv_v if name == "chargeability" else math.nan
    return SectionPanel(
        x=s.x, z=s.z, field=s.fields[name], scale=s.scales[name], ground=s.ground,
        doi=s.doi[name], base=(s.base or {}).get(name), unmodelled=(s.unmodelled or {}).get(name),
        contours=(Contour(float(threshold)),) if name == "chargeability" else (),
        stations=s.stations,
    )  # fmt: skip


def scale_between(quantity: str, unit: str, low: float, high: float) -> color_ramps.ColorScale:
    """The colour scale of ``quantity`` from ``low`` to ``high``, its values beyond taking the
    end colours, for a section whose stretch is set elsewhere. Limits that meet are parted by a
    millionth, as ``color_ramps.stretch_limits`` parts a flat field's."""

    if not high > low:
        high = low + (abs(low) or 1.0) * 1e-6
    style = color_ramps.quantity_style(quantity, unit=unit)
    return color_ramps.resolve_scale(style, np.array([low, high]), limits=(low, high))


def contour_values(panel: SectionPanel, contour: Contour) -> np.ma.MaskedArray:
    """The values ``contour`` is drawn over: the field in its pixels at or above the depth of
    investigation, since below the line the model is the inversion's reference model rather
    than the readings'."""

    values = np.asarray(panel.field, float)
    keep = np.isfinite(values)
    if contour.where is not None:
        keep &= np.asarray(contour.where, bool)
    if panel.doi is not None:
        doi = np.asarray(panel.doi, float)[None, :]
        keep &= ~(np.asarray(panel.z, float)[:, None] < doi)
    return np.ma.masked_invalid(np.where(keep, values, np.nan))


def marks(panel: SectionPanel) -> tuple[ThresholdMarks, ...]:
    """How the panel shows each of its chargeable thresholds: a dashed contour where the values
    it contours cross it, a dashed mark on the colour bar where the bar's range holds it
    (``ip_section_display.threshold_marks``)."""

    bar_range = (panel.scale.minimum, panel.scale.maximum)
    return tuple(
        threshold_marks(contour.level, contour_values(panel, contour), bar_range)
        for contour in panel.contours
    )


def draw(axes, panel: SectionPanel, *, limits) -> Drawn:
    """Draw ``panel`` on ``axes`` over ``limits`` ((x0, x1, z0, z1) in metres), at true scale
    from the axes' top left: the field in its colours (each pixel whole, as every grid is
    drawn), the ground no model reaches hatched over no colour, each chargeable threshold as a
    dashed contour above the depth of investigation, all clipped at the ground line; then the
    depth of investigation, the model's base where it lies above the panel's foot, the ground
    and the electrodes. Returns what it drew (:class:`Drawn`)."""

    x, z = np.asarray(panel.x, float), np.asarray(panel.z, float)
    rgba = color_ramps.colourize(panel.field, panel.scale)
    clipped: list[Any] = [
        map_sheets.draw_cells(axes, rgba, panel.extent, origin="lower", zorder=1),
    ]
    hatch = None
    if panel.unmodelled is not None:
        hatch = hatch_unmodelled(axes, x, z, panel.unmodelled)
        clipped.append(hatch)
    found = marks(panel)
    contours = []
    for contour, shows in zip(panel.contours, found, strict=True):
        drawn = _threshold_contour(axes, panel, contour) if shows.contour else None
        if drawn is not None:
            clipped.append(drawn)
        contours.append(drawn)
    clip_to_ground(axes, x, panel.ground, *clipped)
    if panel.doi is not None and np.isfinite(np.asarray(panel.doi, float)).any():
        axes.plot(x, panel.doi, zorder=4, **DOI_LINE)
    base = None if panel.base is None else np.asarray(panel.base, float)
    based = bool(
        base is not None and np.isfinite(base).any() and float(np.nanmax(base)) > limits[2]
    )
    if based:
        axes.plot(x, base, zorder=4, **BASE_LINE)
    axes.plot(x, panel.ground, zorder=5, **GROUND_LINE)
    if panel.stations is not None and len(panel.stations):
        stations = np.asarray(panel.stations, float)
        axes.plot(stations, np.interp(stations, x, panel.ground), zorder=5, **STATION_MARK)
    axes.set_xlim(*limits[:2])
    axes.set_ylim(*limits[2:])
    axes.set_aspect(1.0, adjustable="box", anchor="NW")
    axes.grid(alpha=0.18, lw=0.4)
    return Drawn(based=based, hatched=hatch is not None, marks=found, contours=tuple(contours))


def _threshold_contour(axes, panel: SectionPanel, contour: Contour):
    """The dashed contour of one of the panel's chargeable thresholds, drawn on ``axes`` over the
    values :func:`contour_values` keeps."""

    return axes.contour(
        np.asarray(panel.x, float), np.asarray(panel.z, float), contour_values(panel, contour),
        levels=[contour.level], colors="black", linewidths=0.6, linestyles=[CONTOUR_DASHES],
        zorder=4,
    )  # fmt: skip


def contour_lines(panel: SectionPanel) -> tuple[list[np.ndarray], ...]:
    """Each of the panel's chargeable thresholds as lines, for a drawing that is not a sheet (the
    3-D view's sections): the contour :func:`draw` draws, by the same call and only where
    :func:`marks` says it draws one, each line an (n, 2) array of (along, elevation), cut at
    the ground line where :func:`draw` clips it (``ip_section_display.below_ground``); none
    where it draws none."""

    import shapely
    from matplotlib.figure import Figure

    corners = below_ground(panel.x, panel.ground)
    ground = None if corners is None else shapely.Polygon(corners)
    axes = Figure().add_subplot()
    found = []
    for contour, shows in zip(panel.contours, marks(panel), strict=True):
        lines: list[np.ndarray] = []
        if shows.contour:
            for points in _threshold_contour(axes, panel, contour).allsegs[0]:
                if len(points) < 2:
                    continue
                if ground is None:
                    lines.append(np.asarray(points, float))
                    continue
                cut = shapely.LineString(points).intersection(ground)
                pieces = [
                    part
                    for part in shapely.get_parts(cut)
                    if isinstance(part, shapely.LineString) and not part.is_empty
                ]
                if pieces:
                    # A closed line cut at the ground comes back in pieces split at its first
                    # point too; joined again, each piece under the ground is one line.
                    merged = shapely.line_merge(shapely.MultiLineString(pieces))
                    lines += [np.asarray(part.coords, float) for part in shapely.get_parts(merged)]
        found.append(lines)
    return tuple(found)


def bar_rect(figure, axes) -> tuple[float, float, float, float]:
    """Where a panel's colour bar stands: right of the panel as drawn at true scale, over the
    middle :data:`BAR_SHARE` of its height, :data:`BAR_GAP_IN` from it and :data:`BAR_WIDTH_IN`
    wide on the sheet."""

    axes.apply_aspect()
    box = axes.get_position()
    width_in = figure.get_figwidth()
    height = box.height * BAR_SHARE
    return (
        box.x1 + BAR_GAP_IN / width_in,
        box.y0 + (box.height - height) / 2,
        BAR_WIDTH_IN / width_in,
        height,
    )


def bar(
    figure, axes, panel: SectionPanel, drawn: Drawn, *, words: str = "", size: float = 6.0,
    rect=None,
):  # fmt: skip
    """The panel's colour bar (``map_sheets.ramp_bar``): its scale's unit over it, a
    logarithmic bar over more than three decades ticked at the decades alone, a dashed mark at
    each chargeable threshold the bar's range holds (``drawn.marks``) and ``words`` beside its
    ticks, wrapped to its length. It stands at ``rect`` (figure fractions), or right of the
    panel (:func:`bar_rect`), and belongs to the panel's axes, so whatever measures the panel
    (a page's check that nothing runs into anything else) measures its bar with it. Returns the
    bar's axes."""

    rect = bar_rect(figure, axes) if rect is None else rect
    ramp = map_sheets.ramp_bar(
        figure, panel.scale, rect, title=panel.scale.unit, size=size, owner=axes
    )
    decade_ticks(ramp, panel.scale)
    for contour, shows in zip(panel.contours, drawn.marks, strict=True):
        if shows.mark and math.isfinite(contour.level):
            ramp.axhline(contour.level, color="black", lw=0.9, ls=CONTOUR_DASHES)
    if words:
        section_frame.bar_words(ramp, words, rect[3] * figure.get_figheight(), size=size - 0.2)
    return ramp


def threshold_key(label: str = "chargeable threshold") -> Any:
    """The key's entry of a panel's chargeable threshold: the dashed contour :func:`draw`
    draws."""

    from matplotlib.lines import Line2D

    return Line2D([], [], color="black", lw=0.6, ls=CONTOUR_DASHES, label=label)


#: A deposit-hypothesis body on a section, in every package that draws one: the outline of its
#: cells as one black dotted line over a thin white casing (the owner's decision of 7 December
#: 2026). Black over white reads on any colour of the model beneath, as the depth of
#: investigation does; the dots keep it apart from the chargeable threshold's dashed contour and
#: the depth of investigation's solid line. Nothing fills a body, so the colours that carry the
#: model's values are left as they are. The dots are round caps on dashes a tenth of a point
#: long, the gaps in points times the line's width, as matplotlib scales dashes.
BODY_LINE_WIDTH, BODY_CASING_WIDTH = 1.0, 2.2
BODY_DOTS = (0, (0.1, 2.0))


def pixel_outline(x, z, mask) -> list[np.ndarray]:
    """The outline of the pixels ``mask`` marks (rows at elevations ``z``, increasing, columns
    at ``x``, each evenly spaced) as closed rings of (x, z) along the pixels' own edges, an
    outer ring for each connected group and an inner ring for each hole in one, so the outline
    is the cells' as the plane cuts them and each ring is one line, its dots evenly spaced."""

    from affine import Affine
    from rasterio.features import shapes

    x, z = np.asarray(x, float), np.asarray(z, float)
    marked = np.asarray(mask, bool)
    if not marked.any():
        return []
    dx = (x[-1] - x[0]) / (len(x) - 1) if len(x) > 1 else DISPLAY_STEP_M
    dz = (z[-1] - z[0]) / (len(z) - 1) if len(z) > 1 else DISPLAY_STEP_M
    transform = Affine(dx, 0.0, x[0] - dx / 2, 0.0, dz, z[0] - dz / 2)
    rings = []
    for geometry, _ in shapes(marked.astype(np.uint8), mask=marked, transform=transform):
        rings += [np.asarray(ring, float) for ring in geometry["coordinates"]]
    return rings


def draw_outline(axes, rings, *, zorder: float = 6.4) -> list[Any]:
    """A deposit-hypothesis body's outline (``rings``, each an (n, 2) array of (x, z)) as every
    section draws one (:data:`BODY_DOTS`): its white casing as a collection of its own under the
    dotted line, so no ring's casing lies over another's dots. Returns the two collections, for
    the caller to clip at the ground."""

    from matplotlib.collections import LineCollection

    casing = LineCollection(
        rings, colors="white", linewidths=BODY_CASING_WIDTH, capstyle="butt",
        joinstyle="miter", zorder=zorder,
    )  # fmt: skip
    line = LineCollection(
        rings, colors="black", linewidths=BODY_LINE_WIDTH, linestyles=[BODY_DOTS],
        capstyle="round", zorder=zorder + 0.1,
    )  # fmt: skip
    for collection in (casing, line):
        axes.add_collection(collection)
    return [casing, line]


def outline_key(label: str) -> Any:
    """The key's entry of a body's outline: the dotted line over its casing, as
    :func:`draw_outline` draws it."""

    import matplotlib.patheffects as pe
    from matplotlib.lines import Line2D

    solid = {"dash_offset": 0, "dash_list": None}
    return Line2D(
        [], [], color="black", lw=BODY_LINE_WIDTH, ls=BODY_DOTS, dash_capstyle="round",
        path_effects=[
            pe.Stroke(linewidth=BODY_CASING_WIDTH, foreground="white", dashes=solid),
            pe.Normal(),
        ],
        label=label,
    )  # fmt: skip
