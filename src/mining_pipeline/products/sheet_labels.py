"""The names written on a sheet's map: a point's beside its point and an area's beside the box
round its outline, each set clear of the words already written and of the map's furniture, an
area's name also of the lines and marks drawn, so that no name covers another and none is
dropped (the documents audit of 4 December 2026), and a point's name where it reads as its own
point's, not a neighbour's (the re-audit of 5 December 2026)."""

from __future__ import annotations

import itertools
import math
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

import numpy as np
from matplotlib.legend import Legend

if TYPE_CHECKING:
    from matplotlib.transforms import Bbox

__all__ = [
    "FURNITURE",
    "KEPT_CLEAR",
    "WRITTEN_OVER",
    "ClearLegend",
    "Label",
    "clearest_place",
    "drawn_marks",
    "kept_clear_extents",
    "name_areas",
    "place",
    "place_labels",
    "written_extents",
]

#: The ``gid`` a map's furniture (its scale bar and background credit) is drawn with, so that
#: the names set later keep clear of it (:func:`written_extents`). Its height cannot tell it: a
#: plan draws its trench and names above the furniture's height, and those a name may lie beside.
FURNITURE = "map-furniture"

#: The ``gid`` of a mark every word written after it keeps clear of, as of the furniture
#: (:func:`written_extents`), a line's labels among them: a zonation high's star, which the
#: value of a contour drawn after it covered (Buduunkhad's geochemistry, documents audit of 5
#: December 2026). Each such mark is drawn on its own, as its extent is the box round all its
#: points.
KEPT_CLEAR = "kept-clear"

#: The ``gid`` of lines drawn as a map's background, which an area's name is written over (its
#: white edge masks them) rather than kept off (:func:`drawn_marks`): the structure map's terrain
#: lineaments and magnetic edges, drafted by machine every few hundred metres across the whole
#: licence, leave no place beside an outline clear of them, and a name kept off them all goes
#: far out on a leader line.
WRITTEN_OVER = "written-over"

#: Where outside the box round its outline an area's name is tried, as how far out in points
#: and what that distance costs the place, against 10 for each line or mark the name runs over:
#: just beside the box first, then further out on a leader line back to it. Up to 9 points out
#: a short leader still sets a name by its outline, and it steps that far to keep off one line;
#: it goes 14 points out only to keep off three lines and 20 only to keep off five, so a map
#: dotted with samples every few millimetres keeps its names by their outlines.
AREA_PLACES = ((2.0, 0), (5.0, 4), (9.0, 8), (14.0, 25), (20.0, 40))
#: What the last place tried for an area's name, just inside the top edge of its box, costs:
#: more than any place outside it.
INSIDE_COST = 50
#: What a line that only grazes a name's white edge counts, as a share of one run through the
#: name: it passes within half a thick line's width of the edge and leaves the letters clear,
#: so two contour lines along a name's edge do not send it out on a long leader.
GRAZED = 0.3
#: How far apart two areas' names are kept, in points, further than other words are: two names
#: a line apart, one under an outline and one over the next, read as a pair whose outlines a
#: reader cannot tell apart.
AREA_NAMES_APART_PT = 6.0
#: What a place for an area's name costs where the name lies no further from another area's
#: box than from its own box and :data:`AREA_NAMES_APART_PT` more: read beside both outlines,
#: it names either (Buduunkhad's BT-4 and BT-1, written 150 m apart between their outlines,
#: documents audit of 5 December 2026). More than a step 9 points out on a short leader, less
#: than one 14 points out.
NEARER_ANOTHER_COST = 20
#: How far apart, in points on the page, the parts of one area lie and are still named once
#: together: parts this near read as one shape, and parts further apart are each named beside
#: themselves, so no part reads as unnamed. Buduunkhad's BT-5 had five parts up to 3 km apart
#: under one name (documents audit of 5 December 2026); a reach of a name's height and a half
#: then chained a small circle and a rounded triangle to a part 1 km off, whose name stood for
#: all three (the re-audit of 5 December 2026).
AREA_PARTS_APART_PT = 2.0
#: A part of an area smaller than this share of its largest part is not named on its own (a
#: sliver left by clipping an outline to the licence); it is named with a group it lies near.
AREA_PART_SHARE = 0.01
#: How near its point a name is set without a leader line, in points: within this a name reads
#: as the name of the point beside it, and further out it needs a line back to its point.
BESIDE_PT = 6.0
#: What a point's name costs where it reads as another point's, against 10 for each mark it
#: covers: set beside another marked point (within :data:`BESIDE_PT`) no nearer its own point
#: (:data:`NEARER_PT`), or on a leader line that runs through another point's mark or stops
#: nearer another point than its own. Charged once however many points it misleads to, so that
#: in a tight cluster covering a name (100) stays the fault avoided first.
MISREAD = 10
#: How much nearer its own point than any other marked point a name is kept, in points. A name
#: as near one point as another reads as either's, and the box a name is placed by is the ink of
#: its letters while the name as drawn takes its font's whole line height, up to about a point
#: further up and down.
NEARER_PT = 1.0
#: How far inside its axes' frame a name's box is kept, in points: the name as drawn reaches up
#: to about a point past the box it is placed by (:data:`NEARER_PT`), and the frame's line lies
#: half inside the axes, so a name placed flush against the edge covers the frame with its
#: white edge (Altan Jim's AJDH-EX01 section, IP3D-03 on its panels' top edge).
FRAME_CLEAR_PT = 1.5
#: The space kept between the ends of two names on one line, as a share of the name's size: a
#: word space of the sheets' font (DejaVu Sans's is 0.32 em), so that two names set end to end,
#: as ZHDH2605 and ZHDH2604 were on Nergui Undur's plan, do not read as one word.
WORD_SPACE_EM = 0.32
#: The space kept between a name and a word written above or below it, in points. Each has a
#: white edge (the halo) round its letters that its box leaves out, so two boxes that just meet
#: draw letters that touch (Altan Jim's AJDH-EX01 section: the depth 200 on the name of
#: AJDH-DB02 projected beside it).
LINE_GAP_PT = 1.2
#: The white edge round a name's letters, in points either side: the box a name is placed by
#: takes it in on every side, so its letters lie in the box's middle however it is aligned.
HALO_PT = 0.8
#: Half the width, in points, above which a drawn line is kept clear of as the band it covers
#: rather than as its course (:func:`drawn_marks`).
THICK_HALF_PT = 1.0
#: Where on a name, by how it is aligned, its leader line starts (as a share of its width and
#: height): the middle of the end that faces its point.
LEADER_START = {"left": (0.0, 0.5), "right": (1.0, 0.5), "center": (0.5, 0.5)}


@dataclass(frozen=True)
class Label:
    """A name to place beside its point (``x``, ``y`` in data units) by :func:`place`: drawn in
    ``style`` (matplotlib text keywords: ``fontsize``, ``color``, ``fontweight``, ``zorder``) over
    the call's own, its point marked ``mark_pt`` points across from the centre (``None`` for the
    call's ``marker_pt``; 0 where nothing marks it), tried first towards ``toward`` (a direction
    on the page) where given, and placed before every label of a larger ``rank``. An area's name
    gives the box round the area's outline as ``around`` (west, south, east, north in data
    units) and is written outside it, beside one of its sides. A label without a ``leader`` is
    only set beside its point, in the least covered of those places where none is clear: an IP
    station's number marks a distance along its line, and one led off between the lines of a
    survey reads as a neighbouring line's (Tsagaan Del's drill plan, where the numbers kept off
    the soil stations went out on leaders among the lines)."""

    x: float
    y: float
    text: str
    style: dict = field(default_factory=dict)
    mark_pt: float | None = None
    toward: tuple[float, float] | None = None
    rank: int = 0
    around: tuple[float, float, float, float] | None = None
    leader: bool = True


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


#: A place tried for a name, in display units: the box the name would cover, the point it
#: belongs to (where its leader line ends), the point its text is aligned on, how it is aligned
#: across, whether it lies far enough from its point to need a leader line, and what its
#: distance from an area's outline costs (:data:`AREA_PLACES`).
_Try = tuple["Bbox", np.ndarray, np.ndarray, str, bool, int]


#: The half-width of the mark :func:`_label_offsets` sets its first places beside, in points: a
#: larger mark (a zonation high's star) moves every place out by as much more.
MARK_PT = 2.6


def _beside_point(
    point, width: float, height: float, pixels: float, toward, mark_pt: float = MARK_PT
) -> Iterator[_Try]:
    from matplotlib.transforms import Bbox

    extra = max(0.0, mark_pt - MARK_PT)
    # The name's letters start at the place tried and its box takes in its white edge either
    # side of them, whichever way it is aligned.
    edge = HALO_PT * pixels
    for dx, dy in _label_offsets(toward):
        grow = 1.0 + extra / math.hypot(dx, dy)
        dx, dy = dx * grow, dy * grow
        x0 = point[0] + dx * pixels - (width - edge if dx < 0 else edge)
        middle = point[1] + dy * pixels
        box = Bbox.from_bounds(x0, middle - height / 2, width, height)
        anchor = np.array([point[0] + dx * pixels, middle])
        yield (
            box,
            point,
            anchor,
            "right" if dx < 0 else "left",
            math.hypot(dx, dy) > BESIDE_PT + extra,
            0,
        )


def _beside_box(outline, width: float, height: float, pixels: float) -> Iterator[_Try]:
    """The places round ``outline`` (an area's box in display units): above it, centred and
    then flush with either end, below it likewise, then to its right and to its left, centred
    and then flush with its top and its bottom; each first just beside the box, then further
    out; last just inside its top edge, where a name stays readable over its own ground."""

    from matplotlib.transforms import Bbox

    centre = np.array([(outline.x0 + outline.x1) / 2, (outline.y0 + outline.y1) / 2])
    # The box takes in the name's white edge either side of its letters, however aligned.
    edge = HALO_PT * pixels
    shift = {"left": edge, "center": width / 2, "right": width - edge}

    def at(x: float, middle: float, align: str, far: bool, cost: int) -> _Try:
        box = Bbox.from_bounds(x - shift[align], middle - height / 2, width, height)
        inner = np.clip([(box.x0 + box.x1) / 2, middle], outline.p0, outline.p1)
        return box, inner, np.array([x, middle]), align, far, cost

    for gap_pt, cost in AREA_PLACES:
        gap, far = gap_pt * pixels, gap_pt > BESIDE_PT
        for middle in (outline.y1 + gap + height / 2, outline.y0 - gap - height / 2):
            for x, align in ((centre[0], "center"), (outline.x0, "left"), (outline.x1, "right")):
                yield at(x, middle, align, far, cost)
        for x, align in ((outline.x1 + gap, "left"), (outline.x0 - gap, "right")):
            for middle in (centre[1], outline.y1 - height / 2, outline.y0 + height / 2):
                yield at(x, middle, align, far, cost)
    yield at(centre[0], outline.y1 - 2.0 * pixels - height / 2, "center", False, INSIDE_COST)


def written_extents(axes, renderer) -> list:
    """What a name or a line's label written now must keep clear of, in display units: every
    text already written in ``axes`` (an annotation without its leader line), every legend in
    them, the map's furniture (:data:`FURNITURE`, its scale bar and background credit) and the
    marks drawn to be kept clear of (:data:`KEPT_CLEAR`)."""

    from matplotlib.legend import Legend
    from matplotlib.text import Annotation, Text

    extents = []
    for child in axes.get_children():
        if not child.get_visible():
            continue
        if isinstance(child, Text):
            if child.get_text():
                # An annotation is set at its offset from its point only as it is drawn; until
                # then it would be measured at the page's corner.
                if isinstance(child, Annotation):
                    child.update_positions(renderer)
                extents.append(Text.get_window_extent(child, renderer))
        elif isinstance(child, Legend) or child.get_gid() in (FURNITURE, KEPT_CLEAR):
            extents.append(child.get_window_extent(renderer))
    return extents


def kept_clear_extents(axes, renderer) -> list:
    """The marks drawn in ``axes`` to be kept clear of (:data:`KEPT_CLEAR`), in display units."""

    return [
        child.get_window_extent(renderer)
        for child in axes.get_children()
        if child.get_visible() and child.get_gid() == KEPT_CLEAR
    ]


def drawn_marks(axes, ignore: Sequence = ()) -> list:
    """The lines and marks drawn in ``axes`` that an area's name keeps off, as shapely shapes in
    display units: every line (an outline, a contour, a trace, a structure symbol; one thicker than
    :data:`THICK_HALF_PT` either side as the band it covers), the edge of
    every patch drawn unfilled and a square round every marker. Ground drawn filled (a
    geological map's units, a model's areas, the background) and the lines drawn as background
    (:data:`WRITTEN_OVER`) are written over; the furniture is kept clear of as words are
    (:func:`written_extents`). The artists in ``ignore`` are left out: a contour's own label
    lies on it."""

    from matplotlib.collections import Collection, LineCollection, PathCollection
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch
    from matplotlib.spines import Spine
    from shapely.geometry import LineString, box

    pixels = axes.figure.dpi / 72.0
    found: list = []

    def runs(vertices, half: float = 0.0) -> None:
        # A line drawn with gaps (a section's ground or trace past the model's edge) holds
        # non-finite vertices, which matplotlib leaves undrawn: each finite run is a line.
        finite = np.isfinite(vertices).all(axis=1)
        edges = np.flatnonzero(np.diff(np.r_[0, finite.astype(int), 0]))
        for start, stop in zip(edges[::2], edges[1::2], strict=True):
            if stop - start > 1:
                course = LineString(vertices[start:stop])
                found.append(course.buffer(half) if half > 0 else course)

    def drawn_half(line) -> float:
        # A thick line (a hole's trace, 2 points wide in a 3.4-point black edge) covers a band
        # wider than the reach a name is kept from a line by, so a name beside it would touch
        # it: such a line is kept clear of as the band it covers.
        strokes = [
            float(getattr(effect, "_gc", {}).get("linewidth", 0.0))
            for effect in line.get_path_effects()
        ]
        half = max([float(line.get_linewidth()), *strokes]) / 2.0
        return half * pixels if half > THICK_HALF_PT else 0.0

    def lines(path, transform) -> None:
        for vertices in transform.transform_path(path).to_polygons(closed_only=False):
            runs(np.asarray(vertices, dtype=float))

    def squares(centres, half: float) -> None:
        found.extend(
            box(x - half, y - half, x + half, y + half)
            for x, y in centres
            if math.isfinite(x) and math.isfinite(y)
        )

    for child in axes.get_children():
        if not child.get_visible() or isinstance(child, Spine) or any(child is i for i in ignore):
            continue
        if child.get_gid() in (FURNITURE, WRITTEN_OVER):
            continue
        if isinstance(child, Line2D):
            xy = child.get_transform().transform(child.get_xydata())
            if child.get_linestyle() not in ("None", "", " ") and len(xy) > 1:
                runs(np.asarray(xy, dtype=float), drawn_half(child))
            if child.get_marker() not in ("None", "", " ", None):
                squares(xy, child.get_markersize() * pixels / 2)
        elif isinstance(child, PathCollection):
            centres = child.get_offset_transform().transform(child.get_offsets())
            sides = np.sqrt(child.get_sizes())
            if len(sides):
                for centre, side in zip(centres, np.resize(sides, len(centres)), strict=True):
                    squares([centre], side * pixels / 2)
        elif isinstance(child, Patch):
            if not (child.get_fill() and child.get_facecolor()[3] > 0):
                lines(child.get_path(), child.get_transform())
        elif isinstance(child, Collection):
            faces = np.asarray(child.get_facecolor()).reshape(-1, 4)
            if isinstance(child, LineCollection) or not (faces[:, 3] > 0).any():
                for path in child.get_paths():
                    lines(path, child.get_transform())
    return found


def place_labels(axes, names, xs, ys, *, size: float = 5.0, marker_pt: float = 2.6,
                 zorder: float = 7.0) -> None:  # fmt: skip
    """Each name beside its point (``xs``, ``ys`` in data units), placed by :func:`place`."""

    labels = [
        Label(float(x), float(y), str(name)) for name, x, y in zip(names, xs, ys, strict=True)
    ]
    place(axes, labels, size=size, marker_pt=marker_pt, zorder=zorder)


def name_areas(axes, areas, *, colour: str, size: float = 8.0, zorder: float = 7.5) -> None:
    """Each area's name (``areas``: name, geometry) in bold, outside the box round its outline:
    above it where that place is clear, else on the nearest clear side, by :func:`place`, clear
    of the lines and marks drawn in ``axes`` (:func:`drawn_marks`: the outlines, contour lines
    and symbols) and of the words already written, and nearer its own outline than another
    area's. An area of parts further apart on the page than :data:`AREA_PARTS_APART_PT` is
    named beside each group of them (:func:`_part_groups`). A map that draws over its areas
    names them once all of it is drawn. A part wholly outside the map is not named."""

    axes.apply_aspect()
    west, east = axes.get_xlim()
    south, north = axes.get_ylim()
    labels = []
    for name, geometry in areas:
        for x0, y0, x1, y1 in _part_groups(axes, geometry):
            if x1 < west or x0 > east or y1 < south or y0 > north:
                continue
            labels.append(
                Label((x0 + x1) / 2, (y0 + y1) / 2, str(name),
                      {"color": colour, "fontweight": "bold"}, mark_pt=0.0,
                      around=(x0, y0, x1, y1))
            )  # fmt: skip
    place(axes, labels, size=size, zorder=zorder, avoid_drawn=True)


def _part_groups(axes, geometry) -> list[tuple[float, float, float, float]]:
    """The boxes (west, south, east, north in data units) round the groups of ``geometry``'s
    parts that lie within :data:`AREA_PARTS_APART_PT` of each other on the page in ``axes``, a
    part joining a group where it lies that near any part of it; a group of slivers alone
    (:data:`AREA_PART_SHARE`) is left out."""

    parts = [part for part in getattr(geometry, "geoms", [geometry]) if not part.is_empty]
    if not parts:
        return []
    # Measured between the parts' outlines, not their boxes: the boxes round a circle and a
    # rounded triangle beside it overlap where the shapes lie 200 m apart.
    origin, east, north = axes.transData.transform([(0.0, 0.0), (1.0, 0.0), (0.0, 1.0)])
    per_unit = (math.dist(origin, east) + math.dist(origin, north)) / 2.0
    reach = AREA_PARTS_APART_PT * axes.figure.dpi / 72.0 / per_unit
    largest = max(part.area for part in parts)
    group = list(range(len(parts)))

    def root(k: int) -> int:
        while group[k] != k:
            k = group[k]
        return k

    for first, second in itertools.combinations(range(len(parts)), 2):
        if parts[first].distance(parts[second]) <= reach:
            group[root(second)] = root(first)
    members: dict[int, list[int]] = {}
    for k in range(len(parts)):
        members.setdefault(root(k), []).append(k)
    found = []
    for chosen in members.values():
        if largest > 0 and max(parts[k].area for k in chosen) < AREA_PART_SHARE * largest:
            continue
        bounds = np.array([parts[k].bounds for k in chosen])
        found.append(
            (float(bounds[:, 0].min()), float(bounds[:, 1].min()),
             float(bounds[:, 2].max()), float(bounds[:, 3].max()))
        )  # fmt: skip
    return found


def place(axes, labels: Sequence[Label], *, size: float = 5.0, marker_pt: float = 2.6,
          zorder: float = 7.0, avoid_drawn: bool = False) -> None:  # fmt: skip
    """Each label beside its point where it is clear of the other points' marks, of every text
    already written in the axes (:func:`written_extents`: area names, contour labels, the
    furniture), of the names already placed and of their leader lines, inside the axes' frame
    (:data:`FRAME_CLEAR_PT`), and, where ``avoid_drawn``, of the lines and marks drawn in them
    (:func:`drawn_marks`); else further out with a thin leader line back to its point, one that
    crosses no name. Points a few metres apart then do not print their names over each other.
    A point's name is not set
    beside another marked point unless it is nearer its own, and its leader line keeps off the
    other points' marks and stops nearest its own, so that it never reads as another point's
    (:data:`MISREAD`). An area's name (``Label.around``) is tried round the box of its outline
    instead, where it lies nearer that box than another area's (:data:`NEARER_ANOTHER_COST`).
    Labels are placed by
    rank, and within a rank those of the most crowded points first, nearest their points. A
    name with no clear place takes the one where it covers the fewest others: every name is
    written. Each has a white edge to read on any ground.
    """

    import matplotlib.patheffects as effects
    import shapely
    from matplotlib import cbook
    from matplotlib.font_manager import FontProperties
    from matplotlib.transforms import Bbox

    if not labels:
        return
    axes.apply_aspect()
    renderer = axes.figure.canvas.get_renderer()
    pixels = axes.figure.dpi / 72.0
    inside = axes.get_window_extent(renderer).padded(-FRAME_CLEAR_PT * pixels)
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
    drawn = shapely.STRtree(drawn_marks(axes)) if avoid_drawn else None
    # A line is drawn half its width either side of its course, a halo wider still.
    reach = 1.5 * pixels
    leaders: list[tuple[np.ndarray, np.ndarray]] = []
    named: list = []
    spacing = AREA_NAMES_APART_PT * pixels
    halo = [effects.withStroke(linewidth=1.6, foreground="white")]
    along = np.linspace(0.1, 0.95, 12)[:, None]
    outlines = [
        None if label.around is None
        else Bbox(axes.transData.transform(np.reshape(label.around, (2, 2))))
        for label in labels
    ]  # fmt: skip

    def apart(first, second) -> float:
        gap = np.maximum(0.0, np.maximum(first.p0 - second.p1, second.p0 - first.p1))
        return math.hypot(*gap)

    def nearer_another(index: int, box) -> bool:
        own = apart(box, outlines[index]) + spacing
        return any(
            apart(box, outline) < own
            for k, outline in enumerate(outlines)
            if outline is not None and labels[k].text != labels[index].text
        )

    def crosses(start, end, box) -> bool:
        return any(box.contains(x, y) for x, y in start + along * (end - start))

    def away(box, at) -> float:
        return math.hypot(
            max(box.x0 - at[0], 0.0, at[0] - box.x1), max(box.y0 - at[1], 0.0, at[1] - box.y1)
        )

    def misleads(target, anchor, undrawn: float, others, neighbours) -> bool:
        # A leader stops ``undrawn`` short of its point (its ``shrinkB``). Only what is drawn
        # can run over another point's mark, so a neighbour's mark reaching into that gap, as
        # two collars a marker apart do, is not crossed; but where the leader stops must be
        # nearer its own point than any other, or it seems to lead to that one.
        course = anchor - target
        end = target + course * min(1.0, undrawn / max(math.hypot(*course), 1e-9))
        if any(math.hypot(*(end - at)) < undrawn for at in neighbours):
            return True
        return any(
            mark.contains(x, y) and math.hypot(x - target[0], y - target[1]) > undrawn
            for mark in others
            for x, y in target + along * course
        )

    def crossed(box) -> float:
        if drawn is None:
            return 0.0
        grown = shapely.box(box.x0 - reach, box.y0 - reach, box.x1 + reach, box.y1 + reach)
        near = len(drawn.query(grown, predicate="intersects"))
        through = len(drawn.query(shapely.box(*box.extents), predicate="intersects"))
        return through + GRAZED * (near - through)

    to_data = axes.transData.inverted()
    for index in order:
        label, point = labels[index], points[index]
        style = {"fontsize": size, "zorder": zorder, **label.style}
        font = FontProperties(
            size=style["fontsize"], weight=label.style.get("fontweight", "normal")
        )
        width, height, _descent = renderer.get_text_width_height_descent(
            label.text, font, cbook.is_math_text(label.text)
        )
        # The name's white edge either side, and the line spacing a reader needs between two
        # names.
        width, height = width + 2 * HALO_PT * pixels, height + 2 * HALO_PT * pixels
        # A word space at each end, so two names set end to end on one line read as two.
        word = WORD_SPACE_EM * style["fontsize"] * pixels
        line = LINE_GAP_PT * pixels
        others = [mark for k, mark in enumerate(marks) if k != index and halves[k] > 0]
        neighbours = [points[k] for k in range(len(points)) if k != index and halves[k] > 0]
        undrawn = halves[index] + 0.5 * pixels
        outline = outlines[index]
        if outline is None:
            tries = _beside_point(
                point, width, height, pixels, label.toward, halves[index] / pixels
            )
        else:
            tries = _beside_box(outline, width, height, pixels)
        best = None
        for box, target, anchor, align, far, distance in tries:
            if far and not label.leader:
                continue
            if not inside.contains(box.x0, box.y0) or not inside.contains(box.x1, box.y1):
                continue
            # A name over another name is the fault to avoid first, then a name over a mark or
            # a drawn line or one that reads as another point's, then an area's name further
            # out from its outline, then a leader line through a name.
            worded = Bbox.from_extents(box.x0 - word, box.y0 - line, box.x1 + word, box.y1 + line)
            covered = 100 * sum(worded.overlaps(other) for other in placed)
            if label.around is not None:
                spaced = Bbox.from_extents(
                    box.x0 - spacing, box.y0 - spacing, box.x1 + spacing, box.y1 + spacing
                )
                covered += 100 * sum(spaced.overlaps(other) for other in named)
                covered += NEARER_ANOTHER_COST * nearer_another(index, box)
            else:
                beside = min(away(box, point) + NEARER_PT * pixels, BESIDE_PT * pixels)
                covered += MISREAD * any(away(box, at) < beside for at in neighbours)
            covered += 10 * (sum(box.overlaps(other) for other in others) + crossed(box))
            covered += distance
            covered += sum(crosses(start, end, box) for start, end in leaders)
            if far:
                covered += sum(crosses(target, anchor, other) for other in placed)
                covered += MISREAD * misleads(target, anchor, undrawn, others, neighbours)
            if best is None or covered < best[0]:
                best = (covered, box, target, anchor, align, far)
            if covered == 0:
                break
        if best is None:
            anchor = point + np.array([3.5, 3.0]) * pixels
            box = Bbox.from_bounds(anchor[0], anchor[1] - height / 2, width, height)
            best = (0, box, point, anchor, "left", False)
        _covered, box, target, anchor, align, far = best
        # The leader leaves the name from its anchor, the end nearest the point, as it was
        # checked against the names and marks above; from the name's centre, matplotlib's
        # default, it could run under a name set beside it.
        axes.annotate(
            label.text, tuple(to_data.transform(target)),
            xytext=tuple((anchor - target) / pixels), textcoords="offset points",
            ha=align, va="center", path_effects=halo,
            arrowprops={"arrowstyle": "-", "lw": 0.35, "color": "#444444", "shrinkA": 0,
                        "shrinkB": undrawn / pixels, "relpos": LEADER_START[align]}
            if far else None,
            annotation_clip=False, **style,
        )  # fmt: skip
        placed.append(box)
        if label.around is not None:
            named.append(box)
        if far:
            leaders.append((target, anchor))


#: Where in its map a legend kept clear (:class:`ClearLegend`) is tried, the first preferred
#: where two cover as little: the lower right, clear of the scale bar in the lower left, then
#: the other corners and the middles of the edges.
LegendPlace = Literal[
    "lower right", "lower left", "upper right", "upper left",
    "lower center", "upper center", "center right", "center left",
]  # fmt: skip
LEGEND_PLACES: tuple[LegendPlace, ...] = (
    "lower right", "lower left", "upper right", "upper left",
    "lower center", "upper center", "center right", "center left",
)  # fmt: skip
#: What a legend covering a word or the furniture costs against the length of line it covers:
#: each point of a 5-point line of words hidden counts as ten points of line hidden.
WORD_COVER_COST, WORD_HEIGHT_PT = 10.0, 5.0


class ClearLegend(Legend):
    """A legend in a map that takes, as the map is drawn, the place of :data:`LEGEND_PLACES` where
    it covers the least of what is drawn there (:func:`clearest_place`). It is placed as it is
    drawn, so the lines, marks and names drawn after it was made count too; until then it
    stands in the first place, which the names written meanwhile keep clear of."""

    def draw(self, renderer) -> None:
        if self.get_visible():
            self.set_loc(clearest_place(self, renderer))
        super().draw(renderer)


def clearest_place(legend, renderer) -> LegendPlace:
    """The place of :data:`LEGEND_PLACES` where ``legend`` covers the least: the length of the
    lines and marks drawn in its map under it (:func:`drawn_marks`; ground drawn filled is
    written over, as a name is), and, :data:`WORD_COVER_COST` times as dear, the words, other
    legends and furniture under it (:func:`written_extents`)."""

    import shapely
    from shapely.geometry import box

    axes = legend.axes
    pixels = axes.figure.dpi / 72.0
    marks = np.asarray(drawn_marks(axes), dtype=object)
    legend.set_visible(False)
    try:
        words = written_extents(axes, renderer)
    finally:
        legend.set_visible(True)
    best, lowest = LEGEND_PLACES[0], math.inf
    for place in LEGEND_PLACES:
        legend.set_loc(place)
        extent = legend.get_window_extent(renderer)
        frame = box(extent.x0, extent.y0, extent.x1, extent.y1)
        covered = (
            float(shapely.length(shapely.intersection(marks, frame)).sum()) if len(marks) else 0.0
        )
        hidden = sum(
            max(0.0, min(extent.x1, word.x1) - max(extent.x0, word.x0))
            * max(0.0, min(extent.y1, word.y1) - max(extent.y0, word.y0))
            for word in words
        )
        cost = covered / pixels + WORD_COVER_COST * hidden / (pixels * pixels * WORD_HEIGHT_PT)
        if cost < lowest - 1e-6:
            best, lowest = place, cost
    return best
