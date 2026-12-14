"""How a 2.5-D DC/IP section is drawn, for every product that draws one.

A section is drawn in its own (station, elevation) frame, interpolated between the centres of
its model's cells for display, bilinearly among cells of one size, resistivity in log10
(:class:`SectionCells`, ``products.section_interpolation``): every cell's value, every peak and
every low drawn is the model's, at its cell's centre, and only the steps between cells are
filled; nothing is smoothed. Each column's uppermost cell is drawn up to the ground line, which
the model's cells follow only in steps of a cell, and above the ground the section is blank
(``section_interpolation.up_to_ground``). The depth of investigation is one line per panel, read
from the model cells over each electrode station and smoothed along the line, and each line
keeps its own colour stretch over the cells that speak for the ground. The drill design package,
the IP packages and the 3-D view draw sections this way: :func:`line_section`
lays a line's 2.5-D model on its display grid, and :func:`volume_section` a joint 3-D model along
the same line, interpolated in three dimensions between the centres of the model's cells around
the section (:func:`volume_fields`, which draws one on any vertical section). The run's own IP
model page draws its cells whole (:func:`cells_to_grid`). Nothing here changes a model value.
"""

from __future__ import annotations

import functools
import math
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import matplotlib.patheffects as pe
import numpy as np
import pandas as pd

from mining_pipeline.products import color_ramps, section_interpolation

__all__ = [
    "BELOW_DOI_WORDS",
    "CONTOUR_DASHES",
    "CONTOUR_WORDS",
    "DEPTH_MARGIN",
    "DISPLAY_STEP_M",
    "DOI_LINE",
    "DOI_MEDIAN_HALF_WIDTH_M",
    "DOI_MEDIAN_WORDS",
    "DOI_RULE_WORDS",
    "HALO",
    "BASE_LINE",
    "FLUSH_WORDS",
    "INTERPOLATED_WORDS",
    "LOG_INTERPOLATED",
    "NO_MODEL_HATCH",
    "CellIndex",
    "Section",
    "SectionCells",
    "ThresholdMarks",
    "below_ground",
    "cell_index",
    "cells_to_grid",
    "clip_to_ground",
    "column_doi_depth",
    "crop",
    "decade_ticks",
    "doi_window",
    "kept_cells",
    "line_section",
    "flush",
    "hatch_unmodelled",
    "line_views",
    "carried_terrain",
    "run_terrain",
    "widen",
    "resolved_base",
    "running_median",
    "scale_denominator",
    "section_cells",
    "section_points",
    "section_views",
    "station_doi_depths",
    "stretch_cells",
    "stretch_words",
    "threshold_bar_words",
    "threshold_marks",
    "threshold_words",
    "unmodelled_key",
    "volume_doi",
    "volume_fields",
    "volume_scale",
    "volume_section",
]

#: A rectangle on a sheet (left, bottom, width, height) or a panel's view (x0, x1, z0, z1).
type Box = tuple[float, float, float, float]

HALO = [pe.withStroke(linewidth=2.4, foreground="white")]
CONTOUR_DASHES = (0, (3.0, 1.6))
DOI_LINE: dict[str, Any] = {
    "color": "black",
    "lw": 0.8,
    "path_effects": [pe.withStroke(linewidth=1.9, foreground="white")],
}
#: The depth of investigation drawn at each station is the median of the stations' within this
#: many metres either side of it along the line. Judgement: a window in metres keeps the same
#: ground on every line, where one of a count of stations reached 500 m on Nudengiin Khar's
#: 100 m lines and 200 m on its 50 m lines; 100 m either side is five stations of a 50 m line and
#: three of a 100 m line, and never more than the 2 electrode spacings a cell beside the line is
#: read over (``chargeability_groups.footprint_width``).
DOI_MEDIAN_HALF_WIDTH_M = 100.0
#: How a page names the DOI line's running median.
DOI_MEDIAN_WORDS = (
    f"running median over the stations within {DOI_MEDIAN_HALF_WIDTH_M:g} m either side"
)
#: The pixel of a section's display grid, along the line and in elevation.
DISPLAY_STEP_M = 2.5
#: The fields drawn interpolated between cell centres in log10, as they are drawn on a logarithmic
#: scale: a section's own name for the field and its model column's.
LOG_INTERPOLATED = frozenset({"resistivity", "resistivity_ohm_m"})
#: What a page drawing an interpolated section says of it.
INTERPOLATED_WORDS = (
    "interpolated between cell centres for display (bilinear in a 2.5-D model, trilinear in "
    "a 3-D one; resistivity in log10), each column's uppermost cell drawn up to the ground; "
    "the values are the model's cells'"
)
#: How a 2.5-D section's depth of investigation line is found (:func:`line_section`), as every
#: drawing of one says it.
DOI_RULE_WORDS = (
    "each quantity judged by its run's index (the reference-model pair where the run found it "
    "usable, else the sensitivity index) at or below the run's threshold; the base of the "
    f"deepest such cell at each electrode, {DOI_MEDIAN_WORDS}"
)
#: How a section's colours stand to its depth of investigation, as every drawing of one says it.
BELOW_DOI_WORDS = (
    "The stretch is computed inside the DOI alone, and below the DOI line the cells are drawn "
    "on it in full colour: a strong colour there is the reference model's and the smoothing's, "
    "not the readings'"
)
#: Where a chargeability section's dashed contour is drawn (``section_panel.marks``).
CONTOUR_WORDS = (
    "the run's chargeable threshold, drawn where the chargeability above the DOI line reaches it"
)
#: How a page says what its panels show past the model (``flush``, :func:`hatch_unmodelled`).
FLUSH_WORDS = (
    "The ground hatched in light grey diagonals holds no model: below the thin dashed line and "
    "past a line's end electrodes"
)
#: The thin dashed line at a model's base.
BASE_LINE: dict[str, Any] = {"color": "#3a3a3a", "lw": 0.6, "ls": (0, (2.0, 2.0))}
#: The hatch over the ground a panel shows past its model (:func:`hatch_unmodelled`): thin light
#: grey diagonals over no colour. No colour scale of the standard runs through grey, and a hatch
#: is not a fill, so it is not read as a value. Its spacing is fixed on the sheet, about 2 mm,
#: the same in a PNG page and a PDF.
NO_MODEL_HATCH: dict[str, Any] = {"hatch": "//", "colour": "#9a9a9a", "linewidth": 0.5}
#: Fewer admitted cells than this give no stable percentiles, so the stretch then takes every
#: cell the line keeps.
MINIMUM_STRETCH_CELLS = 10
#: A drawn section reaches this share of its elevation range below the deepest depth of
#: investigation of the sections drawn with it, so that line stands clear of the panel's foot.
#: Deeper cells hold what the regularisation's reference model put there, not what the readings
#: saw, and drawn at true scale they would set the panel's height and shrink its width.
DEPTH_MARGIN = 0.10


@dataclass(frozen=True)
class CellIndex:
    """Which cell of a 2-D section's model holds each point of its (along, elevation) plane.

    ``grid[row, column]`` is the number of the cell (its row in the section's cell table) whose
    square holds the centre of that pixel of a lattice ``step`` metres a side, laid from ``x0``
    along and ``z0`` up; -1 where no cell does. The 2.5-D inversion's tree mesh refines a cell by
    halving it, so on a lattice of its finest cell laid from the cells' own lowest edges every
    pixel lies wholly inside one cell, and a point reads exactly the cell that contains it.
    """

    grid: np.ndarray
    x0: float
    z0: float
    step: float

    def at(self, along, elevation) -> np.ndarray:
        """The number of the cell holding each point (``along``, ``elevation``), -1 where none."""

        along, elevation = np.broadcast_arrays(
            np.asarray(along, float), np.asarray(elevation, float)
        )
        rows, columns = self.grid.shape
        with np.errstate(invalid="ignore"):
            column = np.floor((along - self.x0) / self.step)
            row = np.floor((elevation - self.z0) / self.step)
        inside = (column >= 0) & (column < columns) & (row >= 0) & (row < rows)
        out = np.full(along.shape, -1)
        out[inside] = self.grid[row[inside].astype(int), column[inside].astype(int)]
        return out

    def values(self, cells: pd.DataFrame, column: str, along, elevation) -> np.ndarray:
        """``column`` of the cell holding each point, NaN where no cell does."""

        held = self.at(along, elevation)
        return np.where(held >= 0, cells[column].to_numpy(float)[np.maximum(held, 0)], np.nan)


def cell_index(cells: pd.DataFrame, step: float | None = None) -> CellIndex:
    """The cells of a 2-D section (``along_m``, ``elevation_m``, ``cell_m``, each a square)
    painted onto a lattice of ``step`` metres, the finest cell's size where none is given, laid
    from the cells' lowest left corner. A pixel takes the cell its centre lies in; where cells
    overlap, the smaller is painted last and keeps it."""

    along = cells["along_m"].to_numpy(float)
    elevation = cells["elevation_m"].to_numpy(float)
    half = cells["cell_m"].to_numpy(float) / 2.0
    step = float(step or 2.0 * np.nanmin(half))
    x0, z0 = float((along - half).min()), float((elevation - half).min())
    columns = max(1, math.ceil(((along + half).max() - x0) / step - 1e-6))
    rows = max(1, math.ceil(((elevation + half).max() - z0) / step - 1e-6))
    grid = np.full((rows, columns), -1)

    # Pixel k is centred at (k + 1/2) steps from the lattice's corner; it lies in a cell from
    # ``low`` to ``high`` when low <= centre < high.
    def first(edge: np.ndarray, origin: float, count: int) -> np.ndarray:
        return np.clip(np.ceil((edge - origin) / step - 0.5 - 1e-9), 0, count).astype(int)

    left, right = first(along - half, x0, columns), first(along + half, x0, columns)
    bottom, top = first(elevation - half, z0, rows), first(elevation + half, z0, rows)
    for index in np.argsort(-half, kind="stable"):
        grid[bottom[index] : top[index], left[index] : right[index]] = index
    return CellIndex(grid=grid, x0=x0, z0=z0, step=step)


@dataclass(frozen=True)
class SectionCells:
    """A 2-D section's cells (``along_m``, ``elevation_m``, ``cell_m``, each a square) as they are
    drawn: which cell holds each point (``index``, :func:`cell_index`) and the tent over each
    cell's centre for interpolating between them (``tents``, ``section_interpolation.tents``),
    in the order of ``cells``."""

    cells: pd.DataFrame
    index: CellIndex
    tents: section_interpolation.Tents

    def values(self, columns, along, elevation) -> tuple[dict[str, Any], dict[str, Any]]:
        """Each of ``columns`` at the points (``along``, ``elevation``, broadcast together): as
        drawn, interpolated between the centres of the cells around each point
        (``section_interpolation.between``, in log10 for a column of :data:`LOG_INTERPOLATED`),
        and as the cell that contains it holds it; NaN where no cell does."""

        along, elevation = np.broadcast_arrays(
            np.asarray(along, float), np.asarray(elevation, float)
        )
        held = self.index.at(along, elevation).ravel()
        inside = held >= 0
        points = np.c_[along.ravel(), elevation.ravel()][inside]
        drawn, own = {}, {}
        for column in columns:
            values = self.cells[column].to_numpy(float)
            cell = np.where(inside, values[np.maximum(held, 0)], np.nan)
            shown = np.full(len(held), np.nan)
            shown[inside] = section_interpolation.between(
                self.tents, {column: values}, held[inside], points, log=LOG_INTERPOLATED
            )[column]
            drawn[column] = shown.reshape(along.shape)
            own[column] = cell.reshape(along.shape)
        return drawn, own


def section_cells(cells: pd.DataFrame) -> SectionCells:
    """A 2-D section's cells ready to be drawn (:class:`SectionCells`), each cell its square."""

    from mining_pipeline.core.spatial.model_cells import CellsAround

    centre = cells[["along_m", "elevation_m"]].to_numpy(float)
    half = cells["cell_m"].to_numpy(float)[:, None] / 2.0
    squares = CellsAround(np.arange(len(cells)), centre - half, centre + half, {})
    return SectionCells(
        cells=cells, index=cell_index(cells), tents=section_interpolation.tents(squares)
    )


def cells_to_grid(cells: pd.DataFrame, column: str, step: float | None = None):
    """``column`` of a 2-D section's cells on the lattice of :func:`cell_index`: ``(grid,
    (x0, z0), step)`` with ``grid[row, column]`` from the lattice's lower left corner up and NaN
    where no cell lies. Each cell is drawn whole, as the run's own IP model page draws it."""

    index = cell_index(cells, step)
    values = cells[column].to_numpy(float)
    grid = np.where(index.grid >= 0, values[np.maximum(index.grid, 0)], np.nan)
    return grid, (index.x0, index.z0), index.step


def kept_cells(cells: pd.DataFrame, electrode_from: float, electrode_to: float, bounds):
    """The cells that may set a line's colours: inside its electrode spread and not held at a
    resistivity bound of its inversion (``bounds``, ``model_support.MemberBounds``, or ``None``
    where the section records none).

    A held cell is drawn with its model value but kept out of the stretch, so a limit such as
    0.1 ohm m saturates at the end of the scale instead of compressing it.
    """

    from mining_pipeline.core.ip.model_support import at_bound

    along = cells.along_m.to_numpy(float)
    keep = (along >= electrode_from) & (along <= electrode_to)
    if bounds is not None:
        keep &= ~np.asarray(at_bound(cells.resistivity_ohm_m, bounds.resistivity_ohm_m), bool)
    return keep


def stretch_cells(keep, admitted) -> np.ndarray:
    """The cells a line's colour stretch spans: those it keeps (inside the electrode spread and not
    held at an inversion bound) that the DOI admits, or every kept cell when the DOI admits too
    few for stable percentiles."""

    keep, admitted = np.asarray(keep, bool), np.asarray(admitted, bool)
    chosen = keep & admitted
    return chosen if chosen.sum() >= MINIMUM_STRETCH_CELLS else keep


def stretch_words(s: Section, name: str) -> str:
    """Which of a line's cells its colour stretch of ``name`` spans, in words for its colour
    bar: those inside the quantity's own DOI (IP for chargeability, DC for resistivity), or its
    whole electrode spread where that DOI admits too few (:func:`stretch_cells`)."""

    label = "IP" if name == "chargeability" else "DC"
    if s.stretched_in_doi[name]:
        return f"inside its {label} DOI"
    return f"across its electrode spread (its {label} DOI admits too few cells for percentiles)"


def running_median(values, positions, half_width: float) -> np.ndarray:
    """Each of ``values`` as the median of those whose ``positions`` (ascending, along a line)
    lie within ``half_width`` of its own, values that hold none left out; ``nan`` where none
    there holds one. Near an end the window holds the values there are."""

    values = np.asarray(values, float)
    positions = np.asarray(positions, float)
    # A tolerance well under a millimetre keeps a neighbour exactly half_width away inside.
    low = np.searchsorted(positions, positions - half_width - 1e-6, side="left")
    high = np.searchsorted(positions, positions + half_width + 1e-6, side="right")
    out = np.full(len(values), np.nan)
    for index, (start, stop) in enumerate(zip(low, high, strict=True)):
        part = values[start:stop]
        if np.isfinite(part).any():
            out[index] = np.nanmedian(part)
    return out


def column_doi_depth(column: pd.DataFrame, admitted, surface: str = "deepest") -> float:
    """One station's depth of investigation from the model cells over it (sorted shallow to deep).

    deepest: the base of the deepest admitted cell; top-down: the top of the shallowest cell not
    admitted (the base of the column where every cell is admitted); 0 where none is admitted.
    """

    admitted = np.asarray(admitted, bool)
    if not admitted.any():
        return 0.0
    if surface == "deepest":
        return float((column.depth_m + column.cell_m / 2)[admitted].max())
    failing = np.flatnonzero(~admitted)
    if not len(failing):
        return float((column.depth_m + column.cell_m / 2).max())
    return float(max(0.0, column.depth_m.iloc[failing[0]] - column.cell_m.iloc[failing[0]] / 2))


def station_doi_depths(
    cells: pd.DataFrame, admitted, stations, surface: str = "deepest"
) -> np.ndarray:
    """The depth of investigation at each station from the cells whose width covers it; NaN at a
    station no cell covers. ``admitted`` marks the cells the DOI rule admits."""

    order = np.argsort(cells.depth_m.to_numpy(float), kind="stable")
    cells = cells.iloc[order]
    admitted = np.asarray(admitted, bool)[order]
    along, half = cells.along_m.to_numpy(float), cells.cell_m.to_numpy(float) / 2
    out = []
    for s in np.asarray(stations, float):
        over = np.abs(along - s) <= half + 1e-6
        out.append(column_doi_depth(cells[over], admitted[over], surface) if over.any() else np.nan)
    return np.asarray(out, float)


@dataclass
class Section:
    """A line drawn in its own (station, elevation) frame on a 2.5 m display grid: ``fields`` as
    drawn, interpolated between cell centres up to the ground, each pixel the ground line crosses
    drawn whole for the page to clip at the line (:func:`clip_to_ground`), and ``cell_fields``,
    the value of the model cell holding each pixel under the ground, which every value a page
    quotes is read from."""

    line: Any
    x: np.ndarray
    z: np.ndarray
    ground: np.ndarray
    fields: dict[str, np.ndarray]
    cell_fields: dict[str, np.ndarray]
    doi: dict[str, np.ndarray]
    scales: dict[str, color_ramps.ColorScale]
    #: Whether each scale spans the cells inside the DOI, or every kept cell where it admits too
    #: few (``stretch_cells``).
    stretched_in_doi: dict[str, bool]
    held_cells: int
    stations: np.ndarray
    station_ground: np.ndarray
    #: Each field's model base along the section (:func:`flush`), below which its panel holds no
    #: model; ``None`` until then.
    base: dict[str, np.ndarray] | None = None
    #: Each field's pixels under the ground that its model does not reach (:func:`flush`), which
    #: the page hatches (:func:`hatch_unmodelled`); ``None`` until then.
    unmodelled: dict[str, np.ndarray] | None = None

    @property
    def x_span(self) -> float:
        return float(self.x[-1] - self.x[0] + DISPLAY_STEP_M)

    @property
    def z_span(self) -> float:
        return float(self.z[-1] - self.z[0] + DISPLAY_STEP_M)


def doi_window(*sections: Section) -> tuple[float, float]:
    """The elevations a drawing of ``sections`` spans: from above the highest ground down to
    :data:`DEPTH_MARGIN` of that range below their deepest depth of investigation, or their whole
    grid where none has one."""

    top = max(float(np.max(s.ground)) for s in sections)
    floor = min(float(s.z[0]) - DISPLAY_STEP_M / 2 for s in sections)
    reaches = [
        float(np.nanmin(doi))
        for s in sections
        for doi in s.doi.values()
        if np.isfinite(np.asarray(doi, float)).any()
    ]
    low = floor
    if reaches:
        reach = min(reaches)
        low = max(reach - DEPTH_MARGIN * (top - reach), floor)
    return low, top + max(10.0, 0.03 * (top - low))


def _inches_per_metre(pairs, size) -> float:
    """The largest true scale at which every window of ``pairs`` (window, rectangle) fits its
    rectangle on a sheet ``size`` inches wide and high, in inches of sheet per metre."""

    width, height = size
    return min(
        min(rect[2] * width / (x1 - x0), rect[3] * height / (z1 - z0))
        for (x0, x1, z0, z1), rect in pairs
    )


def section_views(windows, rects, size) -> list[Box]:
    """What each panel of a section with no ends of its own shows, such as a plane along a hole,
    every panel at one true scale and in its whole rectangle.

    ``windows`` are the sections' (x0, x1, z0, z1) in metres, each as far along and as deep as
    it must be drawn, and ``rects`` their panels (left, bottom, width, height as fractions of a
    sheet ``size`` inches wide and high). The scale is the larger at which every window fits its
    panel, the same along the plane and in elevation, so no section is exaggerated vertically.
    Each panel shows from its window's start and top as far along and as far down as the panel
    then reaches. A section along a line, which ends where the line does, is fitted by
    :func:`line_views` instead. Returns each panel's (x0, x1, z0, z1).
    """

    width, height = size
    pairs = list(zip(windows, rects, strict=True))
    inches = _inches_per_metre(pairs, size)
    return [
        (x0, x0 + rect[2] * width / inches, z1 - rect[3] * height / inches, z1)
        for (x0, _x1, _z0, z1), rect in pairs
    ]


def line_views(windows, rects, size) -> list[Box]:
    """What each panel of a page of sections along a line shows: every panel at one true scale
    and in its slot's whole width, so every page of a package keeps its panels' size whatever
    its line's length (the owner's decision of 7 December 2026).

    ``windows`` are the sections' (x0, x1, z0, z1) in metres, each over its line's extent and as
    deep as it must be drawn, and ``rects`` their slots (left, bottom, width, height as
    fractions of a sheet ``size`` inches wide and high). The scale is the larger at which every
    window fits its slot, the same along the line and in elevation, so no section is
    exaggerated vertically: a line fills its slot's width unless its depth needs more height
    than the slot has. There the panel runs on past both ends of its line alike, the ground past
    them holding no model (:func:`widen`, hatched by :func:`flush`). Each panel shows from its
    window's top as far down as its slot reaches. Returns each panel's (x0, x1, z0, z1).
    """

    width, height = size
    pairs = list(zip(windows, rects, strict=True))
    inches = _inches_per_metre(pairs, size)
    views = []
    for (x0, x1, _z0, z1), (_left, _bottom, across, up) in pairs:
        run_on = max(0.0, across * width / inches - (x1 - x0)) / 2
        views.append((x0 - run_on, x1 + run_on, z1 - up * height / inches, z1))
    return views


def run_terrain(line) -> Path | None:
    """The elevation raster a line's run took its ground from (``terrain_source`` in the line's
    record), where the run recorded one and the file is there."""

    source = (getattr(line, "metadata", None) or {}).get("terrain_source")
    path = Path(str(source)) if source else None
    return path if path is not None and path.is_file() else None


@functools.cache
def _terrain(path: str, epsg: int):
    from mining_pipeline.core.terrain.terrain_sampling import SceneRasterTerrain

    return SceneRasterTerrain(path, epsg=epsg, fallback=np.nan, bilinear=True)


def carried_terrain(stations: pd.DataFrame, terrain: Path, epsg: int, along) -> np.ndarray:
    """The elevation of ``terrain`` at the positions ``along`` a line whose located stations are
    ``stations`` (``station_m``, ``easting``, ``northing`` in ``epsg``), the line carried on
    straight past its ends (``StationLine.reaching``), read bilinearly between the raster's
    cells as the drill package's long sections read their ground past a line's ends
    (``SceneRasterTerrain``); NaN where the raster holds no value."""

    from mining_pipeline.core.drilling.package_models import StationLine

    along = np.atleast_1d(np.asarray(along, float))
    if not along.size:
        return np.zeros(0)
    line = StationLine(stations).reaching(float(along.min()), float(along.max()))
    return np.asarray(_terrain(str(terrain), int(epsg))(*line.xy(along)), float)


def widen(
    s: Section, start: float, end: float, *, epsg: int | None = None, top: float | None = None
) -> Section:
    """``s`` on a display grid carried on past its line's ends to ``start`` and ``end``
    (positions along the line), where its panel runs on past them (:func:`line_views`): the
    columns added hold no model and no depth of investigation, so :func:`flush` hatches the
    ground there as holding no model. Their ground is the terrain the line's run took its ground
    from (:func:`run_terrain`) along the line carried on past its ends (:func:`carried_terrain`,
    in ``epsg``, the coordinate system of the line's stations); where no such terrain is given
    or it holds no value, the model's surface held level from the line's end.

    That ground never sets the panel: the panel's scale and top are the section's own
    (:func:`line_views`), and ground rising above the top (``top``) is cut at the frame. Where
    it stands higher than the grid's top, rows are added above up to it or to ``top``, so the
    hatch reaches the frame under it; they are left in the order :func:`flush` sorts them in."""

    step = DISPLAY_STEP_M
    x = np.asarray(s.x, float)
    before = np.arange(x[0] - step, start - step / 2.0, -step)[::-1]
    after = np.arange(x[-1] + step, end + step / 2.0, step)
    if not len(before) and not len(after):
        return s
    ground = np.r_[np.full(len(before), s.ground[0]), s.ground, np.full(len(after), s.ground[-1])]
    terrain = run_terrain(s.line) if epsg is not None else None
    if terrain is not None and epsg is not None:
        added = np.r_[np.arange(len(before)), len(before) + len(x) + np.arange(len(after))]
        sampled = carried_terrain(s.line.stations, terrain, epsg, np.r_[before, after])
        ground[added] = np.where(np.isfinite(sampled), sampled, ground[added])
    z = np.asarray(s.z, float)
    reach = float(ground.max()) if top is None else min(float(ground.max()), top)
    above = np.arange(z.max() + step, reach + step, step)

    def padded(values) -> np.ndarray:
        values = np.asarray(values, float)
        shape = values.shape[:-1]
        return np.concatenate(
            [np.full((*shape, len(before)), np.nan), values, np.full((*shape, len(after)), np.nan)],
            axis=-1,
        )

    def grown(values) -> np.ndarray:
        values = padded(values)
        return np.vstack([values, np.full((len(above), values.shape[1]), np.nan)])

    return replace(
        s,
        x=np.r_[before, x, after],
        z=np.r_[z, above],
        ground=ground,
        fields={name: grown(values) for name, values in s.fields.items()},
        cell_fields={name: grown(values) for name, values in s.cell_fields.items()},
        doi={name: padded(values) for name, values in s.doi.items()},
        base=None,
        unmodelled=None,
    )


def flush(s: Section, low: float) -> Section:
    """``s`` drawn down to ``low`` (its panel's foot), so its panel keeps its whole frame: rows
    added below its grid, each field's pixels under the ground that its model does not reach
    left blank and kept in ``unmodelled`` for the page to hatch, its model base in ``base`` for
    the page's dashed line (``section_interpolation.carried``), and the cells under the added
    rows none."""

    step = DISPLAY_STEP_M
    order = np.argsort(s.z)
    z = np.asarray(s.z, float)[order]
    added = np.arange(z[0] - step, low - step / 2.0, -step)[::-1] if len(z) else np.zeros(0)
    elevation = np.r_[added, z]

    def deepened(values: np.ndarray) -> np.ndarray:
        rows = np.asarray(values, float)[order]
        return np.vstack([np.full((len(added), rows.shape[1]), np.nan), rows])

    fields, base, unmodelled = {}, {}, {}
    for name, values in s.fields.items():
        drawn = section_interpolation.carried(deepened(values), elevation, s.ground, step=step)
        fields[name], base[name], unmodelled[name] = drawn.field, drawn.base, drawn.unmodelled
    cells = {name: deepened(values) for name, values in s.cell_fields.items()}
    return replace(
        s, z=elevation, fields=fields, cell_fields=cells, base=base, unmodelled=unmodelled
    )


def hatch_unmodelled(axes, x, z, unmodelled, *, zorder: float = 2.0):
    """Hatch the pixels of a section's display grid that hold no model (``unmodelled``, one row
    per elevation of ``z`` and one column per position of ``x``, as
    ``section_interpolation.carried`` marks them), each pixel whole, in :data:`NO_MODEL_HATCH`
    over no colour. Returns the hatch, for the page to clip at its ground line
    (:func:`clip_to_ground`), or ``None`` where every pixel holds the model.

    The hatch is one outline of the marked pixels' runs along each row, so its lines run on
    unbroken from one pixel to the next, and its edges are the pixels' own edges: at the model's
    base it meets the dashed line, and beside the drawing the drawing's last pixels."""

    from matplotlib.patches import PathPatch
    from matplotlib.path import Path as Outline

    marked = np.asarray(unmodelled, bool)
    if not marked.any():
        return None
    x, z = np.asarray(x, float), np.asarray(z, float)

    def pixel_edges(centres: np.ndarray) -> np.ndarray:
        step = (centres[-1] - centres[0]) / (len(centres) - 1) if len(centres) > 1 else 0.0
        step = step or DISPLAY_STEP_M
        return np.r_[centres - step / 2.0, centres[-1] + step / 2.0]

    along, up = pixel_edges(x), pixel_edges(z)
    rises = np.diff(np.pad(marked.astype(np.int8), ((0, 0), (1, 1))), axis=1)
    # Row by row, each run of marked pixels starts where a rise is and ends at the next fall.
    row, first = np.nonzero(rises == 1)
    _, last = np.nonzero(rises == -1)
    left, right, bottom, top = along[first], along[last], up[row], up[row + 1]
    start = np.c_[left, bottom]
    corners = np.stack(
        [start, np.c_[right, bottom], np.c_[right, top], np.c_[left, top], start], axis=1
    )
    codes = np.tile(
        [Outline.MOVETO, Outline.LINETO, Outline.LINETO, Outline.LINETO, Outline.CLOSEPOLY],
        len(row),
    )
    # The outline is drawn at no width but in the hatch's colour: a PDF draws a hatch at its
    # patch's edge opacity, so an edge of no colour would leave the hatch out of the PDF pages.
    hatch = PathPatch(
        Outline(corners.reshape(-1, 2), codes), facecolor="none",
        edgecolor=NO_MODEL_HATCH["colour"], lw=0.0, hatch=NO_MODEL_HATCH["hatch"], zorder=zorder,
    )  # fmt: skip
    hatch.set_hatchcolor(NO_MODEL_HATCH["colour"])
    hatch.set_hatch_linewidth(NO_MODEL_HATCH["linewidth"])
    axes.add_patch(hatch)
    return hatch


def unmodelled_key(label: str):
    """A key's swatch for the hatch of :func:`hatch_unmodelled`, labelled ``label``: its lines
    twice as close as on the panel, since a key's box is a few millimetres across and at the
    panel's spacing would hold one line or none."""

    from matplotlib.patches import Patch

    swatch = Patch(
        facecolor="none", edgecolor=NO_MODEL_HATCH["colour"], lw=0.5,
        hatch=NO_MODEL_HATCH["hatch"] * 2, label=label,
    )  # fmt: skip
    swatch.set_hatchcolor(NO_MODEL_HATCH["colour"])
    swatch.set_hatch_linewidth(NO_MODEL_HATCH["linewidth"])
    return swatch


@dataclass(frozen=True)
class ThresholdMarks:
    """How a chargeability map or section shows its run's chargeable threshold: as a dashed
    ``contour`` where the values it contours cross it, as a dashed ``mark`` on the colour bar
    where it lies inside the bar's range; ``above`` where it lies above every value contoured.
    Its words (:func:`threshold_words`) then name only the marks drawn."""

    contour: bool = False
    mark: bool = False
    above: bool = False


def threshold_marks(threshold: float, values, bar: tuple[float, float]) -> ThresholdMarks:
    """How a panel contouring ``values`` (a masked array, masked where it contours nothing) at
    ``threshold``, with a colour bar from ``bar[0]`` to ``bar[1]``, shows it: a contour where it
    contours more than ten values and the threshold lies between their least and greatest."""

    if not math.isfinite(threshold):
        return ThresholdMarks()
    contour = bool(values.count() > 10 and values.min() < threshold < values.max())
    above = bool(values.count() and threshold >= values.max())
    return ThresholdMarks(contour, bool(bar[0] < threshold < bar[1]), above)


def threshold_words(
    threshold: float, marks: ThresholdMarks, what: str, *, values: str = "every value drawn"
) -> str:
    """The chargeable threshold as the notes name it: the marks drawn for it, or why none is
    (it lies beyond the ``values`` drawn)."""

    if not math.isfinite(threshold):
        return f"{what} is not recorded, so no contour or mark shows it"
    level = f"{threshold:.1f} mV/V"
    if marks.contour and marks.mark:
        return f"dashed contour and dashed mark on the colour bar: {level}, {what}"
    if marks.contour:
        return f"dashed contour: {level}, {what}, beyond the colour stretch"
    if marks.mark:
        return f"dashed mark on the colour bar: {level}, {what}; no drawn value crosses it"
    side = "above" if marks.above else "below"
    return f"{what}, {level}, lies {side} {values}, so no contour or mark shows it"


def threshold_bar_words(threshold: float, marks: ThresholdMarks) -> str:
    """The chargeable threshold as a panel's colour bar names it, in fewer words than the notes
    (:func:`threshold_words`): the marks drawn for it, or why none is."""

    if not math.isfinite(threshold):
        return "no chargeable threshold recorded"
    level = f"{threshold:.1f}"
    if marks.contour and marks.mark:
        return f"dashed: chargeable threshold, {level}"
    if marks.contour:
        return f"dashed contour: chargeable threshold, {level}, beyond the bar"
    if marks.mark:
        return f"dashed mark: chargeable threshold, {level}; no value drawn crosses it"
    return f"chargeable threshold {level}, {'above' if marks.above else 'below'} every value drawn"


def scale_denominator(x_limits, rect, size) -> float:
    """The true scale of a section panel ``rect`` (as fractions of a sheet ``size`` inches wide
    and high) showing ``x_limits`` metres along, as the n of 1:n."""

    return (x_limits[1] - x_limits[0]) / (rect[2] * size[0] * 0.0254)


def clip_to_ground(axes, x, ground, *artists) -> None:
    """Show each of ``artists`` (a section's image, its contours) only below its ground line, the
    line as drawn through ``x`` and ``ground`` and level for half a display pixel past each end.

    The display grid draws each pixel the line crosses whole (the ``reach`` of
    ``section_interpolation.up_to_ground``), so clipped at the line the colours meet it with
    neither a gap nor anything above it. A line with a gap in it clips nothing."""

    from matplotlib.patches import Polygon

    corners = below_ground(x, ground)
    if corners is None:
        return
    outline = Polygon(corners, closed=True, transform=axes.transData)
    for artist in artists:
        if artist is not None:
            artist.set_clip_path(outline)


def below_ground(x, ground) -> np.ndarray | None:
    """The ground below a section's ground line as one outline of (along, elevation) corners: the
    line through ``x`` and ``ground``, level for half a display pixel past each end, and far
    below it; ``None`` where the line has a gap, which clips nothing (:func:`clip_to_ground`)."""

    x, ground = np.asarray(x, float), np.asarray(ground, float)
    if not len(x) or not np.isfinite(ground).all():
        return None
    half = DISPLAY_STEP_M / 2
    along = np.r_[x[0] - half, x, x[-1] + half]
    top = np.r_[ground[0], ground, ground[-1]]
    floor = np.full(len(along), float(ground.min()) - 1.0e6)
    return np.c_[np.r_[along, along[::-1]], np.r_[top, floor]]


def crop(s: Section, low: float, high: float) -> Section:
    """``s`` with only the display rows between ``low`` and ``high`` (one row of margin below)."""

    rows = (s.z >= low - DISPLAY_STEP_M) & (s.z <= high)
    return replace(
        s,
        z=s.z[rows],
        fields={name: values[rows] for name, values in s.fields.items()},
        cell_fields={name: values[rows] for name, values in s.cell_fields.items()},
    )


def line_section(line) -> Section:
    """The line's chargeability and resistivity on the display grid over its electrode spread,
    interpolated between the model's cell centres (:class:`SectionCells`), each column's
    uppermost cell drawn up to the ground and blank above it, each panel's DOI line by the run's
    rule, and the line's colour scales.

    ``line`` is an IP package's line (``core.ip.package.PackageLine``) or a drill design
    package's (``core.drilling.package_models.IPLine``): its ``cells``, its electrode spread
    (``electrode_from``, ``electrode_to``), its located ``stations`` (``None`` where none are
    recorded, when the DOI is read every 50 m along the spread), its inversion ``bounds`` and the
    level its run judged its DOI indices by (``doi_threshold``), so every product draws a line's
    DOI and stretches by the run's one rule (``section_products.doi_constrained``, as
    ``PackageLine.admitted``): chargeability's by the IP index, resistivity's by the DC index.
    The drill calculation's own rule (``geophysics.ip.member_doi``) decides which cells it reads
    as evidence, which is another question."""

    from mining_pipeline.core.ip.section_products import doi_constrained

    cells = line.cells
    frame = cells.assign(surface=cells.elevation_m + cells.depth_m)
    surface = frame.groupby("along_m", sort=True)["surface"].mean()
    x = np.arange(line.electrode_from, line.electrode_to + DISPLAY_STEP_M / 2, DISPLAY_STEP_M)
    ground = np.interp(x, surface.index.to_numpy(float), surface.to_numpy(float))
    deepest = float((cells.depth_m + cells.cell_m / 2).max())
    z = np.arange(
        math.floor((ground.min() - deepest) / DISPLAY_STEP_M) * DISPLAY_STEP_M,
        ground.max() + DISPLAY_STEP_M,
        DISPLAY_STEP_M,
    )
    names = {"chargeability": "chargeability_mv_v", "resistivity": "resistivity_ohm_m"}
    model = section_cells(cells)
    drawn, own = model.values(names.values(), x[None, :], z[:, None])
    held = model.index.at(x[None, :], z[:, None]) >= 0
    air = z[:, None] > ground[None, :]
    fields = {
        name: section_interpolation.up_to_ground(
            drawn[column], own[column], z, ground, held, reach=DISPLAY_STEP_M / 2
        )
        for name, column in names.items()
    }
    cell_fields = {name: np.where(air, np.nan, own[column]) for name, column in names.items()}
    stations = line.stations.station_m.to_numpy(float) if line.stations is not None else np.zeros(0)
    stations = stations[(stations >= line.electrode_from) & (stations <= line.electrode_to)]
    if not len(stations):
        stations = np.arange(line.electrode_from, line.electrode_to + 0.1, 50.0)
    keep = kept_cells(cells, line.electrode_from, line.electrode_to, line.bounds)
    doi, scales, stretched_in_doi = {}, {}, {}
    for name, quantity, column, unit in (
        ("chargeability", "ip", "chargeability_mv_v", "mV/V"),
        ("resistivity", "dc", "resistivity_ohm_m", "ohm m"),
    ):
        admitted = doi_constrained(cells, line.doi_threshold, quantities=(quantity,))
        depths = running_median(
            station_doi_depths(cells, admitted, stations, "deepest"),
            stations,
            DOI_MEDIAN_HALF_WIDTH_M,
        )
        doi[name] = ground - np.interp(x, stations, depths)
        chosen = stretch_cells(keep, admitted)
        stretched_in_doi[name] = bool(np.all(admitted[chosen]))
        scales[name] = color_ramps.resolve_scale(
            color_ramps.quantity_style(name, unit=unit), cells[column].to_numpy(float)[chosen]
        )
    along = cells.along_m.to_numpy(float)
    spread = (along >= line.electrode_from) & (along <= line.electrode_to)
    return Section(
        line=line,
        x=x,
        z=z,
        ground=ground,
        fields=fields,
        cell_fields=cell_fields,
        doi=doi,
        scales=scales,
        stretched_in_doi=stretched_in_doi,
        held_cells=int((~keep & spread).sum()),
        stations=stations,
        station_ground=np.interp(stations, x, ground),
    )


def volume_section(line, s: Section, volume) -> Section:
    """The joint 3-D model (``core.ip.package.PackageVolume``) in the line's own section frame on
    the vertical plane through the line's stations: drawn interpolated in three dimensions between
    the centres of the model's cells around the plane (:func:`volume_fields`), each column's uppermost cell drawn up to
    the line's ground, with the cell under each pixel in ``cell_fields``, on the line's colour
    stretch, with each panel's depth of investigation from the 3-D model's own index and level
    and the 3-D run's chargeable threshold. A line the run inverted for resistivity only has no
    3-D chargeability: what the model holds under it came from other lines' readings."""

    from mining_pipeline.core.ip.package import sample_volume

    along = line.stations.station_m.to_numpy(float)
    east = np.interp(s.x, along, line.stations.easting.to_numpy(float))
    north = np.interp(s.x, along, line.stations.northing.to_numpy(float))
    below, points = section_points(s.x, s.z, s.ground, east, north)
    found = sample_volume(volume, points, cells=True)
    if line.line_id in volume.resistivity_only:
        found["chargeability"] = np.full(len(points), np.nan)
        found["doi_ip"] = np.full(len(points), np.nan)
    fields, cells = volume_fields(found, s.z, s.ground, below, points)
    return replace(
        s,
        line=replace(line, chargeable_mv_v=volume.chargeable_mv_v),
        fields=fields,
        cell_fields={name: cells[name] for name in fields},
        doi={
            name: volume_doi(s, cells[index], volume.doi_threshold)
            for name, index in (("chargeability", "doi_ip"), ("resistivity", "doi_dc"))
        },
        held_cells=0,
    )


def volume_scale(volume, name: str) -> color_ramps.ColorScale:
    """One colour stretch of a joint 3-D model's quantity ``name`` (``chargeability`` or
    ``resistivity``) wherever the model is drawn away from one line's own section: the shared
    standard's (``color_ramps.resolve_scale``) over the cells of its depth slices that its own DOI
    index resolves at its run's level, leaving out those held at a bound of the inversion (drawn
    at their values, as a section's are), so a limit such as 100,000 ohm m saturates the end of
    the scale instead of setting it. ``volume`` is a ``core.ip.package.PackageVolume``."""

    from mining_pipeline.core.ip.model_support import at_bound, member_bounds
    from mining_pipeline.products.ip_depth_slices import read_slice_values

    index = "doi_ip" if name == "chargeability" else "doi_dc"
    unit = "mV/V" if name == "chargeability" else "ohm m"
    bounds = member_bounds(
        {"dc_fit": volume.metadata.get("dc"), "ip_fit": volume.metadata.get("ip")}
    )
    held = () if bounds is None else (
        bounds.chargeability_mv_v if name == "chargeability" else bounds.resistivity_ohm_m
    )  # fmt: skip
    resolved = []
    for slices in volume.slices.values():
        if name not in slices or index not in slices:
            continue
        values = read_slice_values(slices[name])
        doi = read_slice_values(slices[index])
        keep = np.isfinite(values) & np.isfinite(doi) & (doi <= volume.doi_threshold)
        resolved.append(values[keep & ~at_bound(values, held)])
    found = np.concatenate(resolved) if resolved else np.zeros(0)
    return color_ramps.resolve_scale(color_ramps.quantity_style(name, unit=unit), found)


def section_points(x, z, ground, east, north) -> tuple[np.ndarray, np.ndarray]:
    """The pixels of a vertical section's display grid at or below its ground, columns at ``x``
    along it standing at (``east``, ``north``) and rows at elevations ``z``: which they are
    (rows by columns) and each one's easting, northing and elevation, row by row."""

    x, z, ground = (np.asarray(values, float) for values in (x, z, ground))
    rows, columns = np.meshgrid(np.arange(len(z)), np.arange(len(x)), indexing="ij")
    below = z[:, None] <= ground[None, :]
    east, north = np.asarray(east, float), np.asarray(north, float)
    return below, np.c_[east[columns[below]], north[columns[below]], z[rows[below]]]


def volume_fields(found, z, ground, below, points) -> tuple[dict, dict]:
    """A joint 3-D model on a vertical section from the model cells ``found`` at its pixels below
    the ground (``below`` and ``points``, :func:`section_points`): each pixel's cell (``cell``,
    -1 where none holds it), its value of each quantity of ``core.ip.package.VOLUME_FIELDS``
    and the model's cells around the section (``around``), as ``sample_volume`` or
    ``package_models.sample_cells`` read them.

    Returns the chargeability and resistivity as drawn, interpolated in three dimensions between
    the centres of the model's cells around the section (``section_interpolation.cut_cells``,
    resistivity in log10) wherever the cell under a pixel holds a value of it, each column's
    uppermost cell drawn up to the ground and blank above it; and every quantity found as the
    cell under each pixel holds it, NaN where no cell does."""

    z, ground = (np.asarray(values, float) for values in (z, ground))
    names = ("chargeability", "resistivity")
    held = np.asarray(found["cell"]) >= 0
    drawn = section_interpolation.cut_cells(
        points[held], np.zeros(int(held.sum()), int), found["cell"][held], found["around"],
        names, log=LOG_INTERPOLATED,
    )  # fmt: skip
    # A field read as blank under a pixel stays blank there, as a line the run inverted for
    # resistivity alone has no 3-D chargeability under it.
    drawn = {name: np.where(np.isfinite(found[name][held]), drawn[name], np.nan) for name in names}

    def laid(values: np.ndarray, where=None) -> np.ndarray:
        grid = np.full(below.shape, np.nan)
        flat = np.full(len(points), np.nan)
        flat[slice(None) if where is None else where] = values
        grid[below] = flat
        return grid

    from mining_pipeline.core.ip.package import VOLUME_FIELDS

    cells = {name: laid(found[name]) for name in VOLUME_FIELDS if name in found}
    # A joint 3-D mesh keeps its air cells, which hold no value, so the uppermost cell of a
    # column is the uppermost that holds one.
    fields = {
        name: section_interpolation.up_to_ground(
            laid(drawn[name], held), cells[name], z, ground, reach=DISPLAY_STEP_M / 2
        )
        for name in names
    }
    return fields, cells


def volume_doi(s: Section, index: np.ndarray, level: float) -> np.ndarray:
    """A 3-D model's depth of investigation along the section, by the 2.5-D sections' rule
    (:func:`resolved_base`) at its electrode stations. ``index`` is the model's DOI index on the
    section's display grid."""

    return resolved_base(s.x, s.z, s.ground, s.stations, index, level)


def resolved_base(x, z, ground, stations, index: np.ndarray, level: float) -> np.ndarray:
    """The elevation of a 3-D model's depth of investigation under each column of a section's
    display grid (columns at ``x``, rows at elevations ``z``, under ``ground``), by the 2.5-D
    sections' rule: at each of ``stations`` (positions along the section), the base of the run
    of resolved cells (DOI index ``index`` at most ``level``) reached from the ground down (none
    where the top cell is not resolved), then a running median over the stations within
    ``DOI_MEDIAN_HALF_WIDTH_M`` either side, interpolated between them."""

    x, z, ground = (np.asarray(values, float) for values in (x, z, ground))
    stations = np.asarray(stations, float)
    resolved = np.isfinite(index) & (index <= level)
    depths = []
    for station in stations:
        column = int(np.argmin(np.abs(x - station)))
        held = np.flatnonzero(resolved[:, column])
        row = held.max() if held.size else -1
        while row > 0 and resolved[row - 1, column]:
            row -= 1
        base = z[row] - DISPLAY_STEP_M / 2 if row >= 0 else ground[column]
        depths.append(ground[column] - base)
    smoothed = running_median(depths, stations, DOI_MEDIAN_HALF_WIDTH_M)
    return ground - np.interp(x, stations, smoothed)


def decade_ticks(bar, scale: color_ramps.ColorScale, *, horizontal: bool = False) -> None:
    """A logarithmic bar over more than three decades ticked at the decades alone: the 1-2-5
    steps of ``map_sheets.plain_log_ticks`` crowd a short bar there."""

    from matplotlib.ticker import LogLocator

    if scale.normalization == "log" and scale.maximum > 1e3 * scale.minimum:
        axis = bar.xaxis if horizontal else bar.yaxis
        axis.set_major_locator(LogLocator(base=10.0, subs=(1.0,), numticks=12))
