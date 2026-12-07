"""The marks a drill package's section draws over its models beside the holes and trenches:
the deposit-hypothesis bodies it cuts, the names of an IP panel's strips, the 2.5-D lines
crossing a joint 3-D model drawn in their place, and the placing of
every name the section gathers (``Section.labels``: holes', trenches' and bodies') clear of one
another, of what the panel already writes and of the traces drawn, placed as the plans place
their names (:func:`place_labels`). ``drill_package_sections`` draws the panels and calls these;
they read a section only through the attributes they name."""

from __future__ import annotations

import dataclasses
import math
from typing import TYPE_CHECKING, Any, NamedTuple

import numpy as np

from mining_pipeline.products import color_ramps, sheet_labels
from mining_pipeline.products import package_frame as frame
from mining_pipeline.products.ip_section_display import DISPLAY_STEP_M, HALO, clip_to_ground

if TYPE_CHECKING:
    from mining_pipeline.core.drilling.package_scene import PackageScene
    from mining_pipeline.products.drill_package_sections import (
        PackageDrawing,
        PanelDrawn,
        Section,
    )


class SectionLabel(NamedTuple):
    """A name a section's page places (``Section.labels``): a hole's or a trench's at its collar
    or its end, a deposit-hypothesis body's, in bold, at its top. A body's name may point at any
    column of its top (``reach``, positions along the section), so a long section can keep its
    leader clear of a hole's collar (:func:`place_long_labels`)."""

    x: float
    z: float
    text: str
    colour: str
    size: float
    bold: bool = False
    reach: tuple[float, ...] = ()


def metres_per_point(ax) -> float:
    fig = ax.figure
    ax.apply_aspect()
    position = ax.get_position()
    width_in = position.width * fig.get_size_inches()[0]
    x0, x1 = ax.get_xlim()
    return abs(x1 - x0) / (width_in * 72.0)


#: A deposit-hypothesis body on a section: the cells the plane cuts, cell-true, outlined along
#: the cells' edges by one thin line in its leading deposit model's colour over a thin white
#: casing, as the depth of investigation is drawn (black over white), so the line reads on any
#: colour of the model beneath (the owner's decision of 7 December 2026). Nothing fills a body:
#: a tint laid over the model would change the colours that carry its values. The heavy outline
#: edged in black it replaced hid the model beneath and cut each cell's corners.
BODY_LINE_WIDTH, BODY_CASING_WIDTH = 0.9, 2.0


def body_style(S: PackageScene, target: str) -> tuple[str, str, str]:
    """A deposit-hypothesis body as the sections name it: its id, its leading deposit model's
    label and that model's colour (``color_ramps.DEPOSIT_MODEL_COLOURS``), from the
    deposit-hypotheses run's dimension table (``PackageScene.deposit_bodies``)."""

    row = (getattr(S, "deposit_bodies", None) or {}).get(target) or {}
    model = str(row.get("leading_deposit_model") or "")
    return (
        str(row.get("body") or target),
        str(row.get("leading_label") or ""),
        color_ramps.DEPOSIT_MODEL_COLOURS.get(model, "#888888"),
    )


def body_cuts(D: PackageDrawing, sec: Section) -> dict[str, np.ndarray]:
    """Where the section cuts each body of ``PackageScene.deposit_body_cells``: by the body's
    key, whether each pixel of the section's display grid (``Section.fxs``, ``Section.fzs``)
    below the ground lies in one of the body's cubic cells; a body the section misses has no
    entry."""

    from scipy.spatial import KDTree

    found = getattr(D.scene, "deposit_body_cells", None) or {}
    if not found:
        return {}
    e, n = sec.plane.xy(sec.fxs)
    shape = (len(sec.fzs), len(sec.fxs))
    points = np.c_[
        np.broadcast_to(np.asarray(e, float)[None, :], shape).ravel(),
        np.broadcast_to(np.asarray(n, float)[None, :], shape).ravel(),
        np.broadcast_to(np.asarray(sec.fzs, float)[:, None], shape).ravel(),
    ]
    cuts = {}
    for target, cells in found.items():
        centres = cells[["easting", "northing", "elevation_m"]].to_numpy(float)
        half = float(cells["cell_m"].iloc[0]) / 2
        near = np.all(
            (points >= centres.min(axis=0) - half) & (points <= centres.max(axis=0) + half), axis=1
        )
        if not near.any():
            continue
        # The largest coordinate difference (Chebyshev distance) to the nearest centre is at
        # most half a cell exactly where a point lies in that cube.
        distance, _ = KDTree(centres).query(points[near], p=np.inf)
        inside = np.zeros(len(points), bool)
        inside[near] = distance <= half * (1 + 1e-9)
        inside = inside.reshape(shape) & ~sec.fair
        if inside.any():
            cuts[target] = inside
    return cuts


def pixel_edges(x, z, mask) -> list[np.ndarray]:
    """The outline of the pixels ``mask`` marks (rows at elevations ``z``, columns at ``x``) as
    segments along the pixels' own edges, each (start, end) of (x, z): every edge between a
    marked pixel and one that is not, so the outline is the cells' as the plane cuts them."""

    x, z = np.asarray(x, float), np.asarray(z, float)
    dx = (x[-1] - x[0]) / (len(x) - 1) if len(x) > 1 else 1.0
    dz = (z[-1] - z[0]) / (len(z) - 1) if len(z) > 1 else 1.0
    across = np.r_[x - dx / 2, x[-1] + dx / 2]
    up = np.r_[z - dz / 2, z[-1] + dz / 2]
    marked = np.pad(np.asarray(mask, bool), 1)
    row, column = np.nonzero(marked[1:-1, 1:] != marked[1:-1, :-1])
    upright = np.stack([np.c_[across[column], up[row]], np.c_[across[column], up[row + 1]]], 1)
    row, column = np.nonzero(marked[1:, 1:-1] != marked[:-1, 1:-1])
    level = np.stack([np.c_[across[column], up[row]], np.c_[across[column + 1], up[row]]], 1)
    return list(np.concatenate([upright, level]))


def draw_bodies(ax, D: PackageDrawing, sec: Section) -> frozenset[str]:
    """The deposit-hypothesis bodies the section cuts (:func:`body_cuts`), each as its cells
    outlined along their edges in its leading deposit model's colour over a white casing
    (:data:`BODY_LINE_WIDTH`, :data:`BODY_CASING_WIDTH`), its id among the section's labels
    (``Section.labels``) at the middle of its top, so the page places it with the holes' names:
    in a long section's rows with a leader down to the body, in a hole's section clear of every
    word already written; returns their keys."""

    from matplotlib.collections import LineCollection

    cuts = body_cuts(D, sec)
    for target, inside in cuts.items():
        name, _, colour = body_style(D.scene, target)
        edges = pixel_edges(sec.fxs, sec.fzs, inside)
        # The casing is a collection of its own under the line rather than a stroke around each
        # edge, which would lay each edge's white over its neighbour's colour at every corner.
        lines = [
            LineCollection(edges, colors=c, linewidths=width, capstyle="projecting", zorder=z)
            for c, width, z in (("white", BODY_CASING_WIDTH, 6.4), (colour, BODY_LINE_WIDTH, 6.5))
        ]
        for line in lines:
            ax.add_collection(line)
        # A cell can stand partly above the ground; the body stops at the ground line.
        clip_to_ground(ax, sec.fxs, sec.fground, *lines)
        zi, xi = np.nonzero(inside)
        top = sec.fxs[xi[zi == zi.max()]]
        sec.labels.append(
            SectionLabel(
                float(top.mean()), float(sec.fzs[zi.max()]), name, "black", 5.8, bold=True,
                reach=tuple(float(x) for x in top),
            )
        )  # fmt: skip
    return frozenset(cuts)


def body_key(S: PackageScene, drawn: PanelDrawn) -> list[Any]:
    """The key's entry of each deposit-hypothesis body a page's panels draw
    (:func:`draw_bodies`): its outline, a line in its leading deposit model's colour over a white
    casing."""

    import matplotlib.patheffects as pe
    from matplotlib.lines import Line2D

    handles: list[Any] = []
    for target in sorted(drawn.bodies):
        name, model, colour = body_style(S, target)
        handles.append(
            Line2D(
                [], [], color=colour, lw=BODY_LINE_WIDTH,
                path_effects=[pe.withStroke(linewidth=BODY_CASING_WIDTH, foreground="white")],
                label=f"deposit-hypothesis body {name}" + (f" ({model})" if model else "")
                + ", the cells the section cuts",
            )
        )  # fmt: skip
    return handles


def strips(picks) -> list[tuple[int, int, int]]:
    """The strips of an IP panel: each run of display columns drawn from one source, as its
    first column, the column past its last and the source's index in ``Section.ip_sources``."""

    picks = np.asarray(picks)
    starts = np.flatnonzero(np.r_[True, picks[1:] != picks[:-1]])
    stops = np.r_[starts[1:], len(picks)]
    return [
        (int(a), int(b), int(picks[a])) for a, b in zip(starts, stops, strict=True) if picks[a] >= 0
    ]


#: A strip narrower than this many display columns is a sliver at a seam, left unnamed.
NAMED_STRIP_COLUMNS = 5


def name_strips(ax, sec: Section, picks) -> None:
    """Each strip of an IP panel drawing several sources named over the ground above it, in the
    IP lines' purple: a 2.5-D line by its id, a joint 3-D fit as such (the panel's title names
    its run). A name that would cover one placed before is lifted above it."""

    per_point = metres_per_point(ax)
    size = 5.2
    line = size * frame.LINE_SPACING * per_point
    placed: list[tuple[float, float, float]] = []
    for a, b, k in strips(picks):
        if b - a < NAMED_STRIP_COLUMNS:
            continue
        source = sec.ip_sources[k]
        name = getattr(source, "strip_name", None) or source.line_id
        x = float(sec.fxs[a:b].mean())
        width = frame.text_width_in(name, size) * 72.0 * per_point + 4 * per_point
        z = float(np.nanmax(sec.fground[a:b])) + 0.4 * line
        moved = True
        while moved:
            moved = False
            for x0, z0, w0 in placed:
                if abs(x - x0) < (width + w0) / 2 and z < z0 + line and z0 < z + line:
                    z, moved = z0 + line, True
        placed.append((x, z, width))
        ax.text(
            x, z, name, fontsize=size, color="purple", ha="center", va="bottom", zorder=14,
            path_effects=HALO,
        )  # fmt: skip


def label_contour(ax, contour, words: str, size: float) -> None:
    """``words`` written on each piece of a section's ``contour`` long enough to hold them, at
    the point of the piece nearest its middle whose words, turned along it, lie wholly inside
    the panel and clear of every word already written there and every line or mark drawn but
    the contour itself (``sheet_labels.written_extents``, ``drawn_marks``); a piece with no
    such point is left unlabelled, its value given in the page's key. Matplotlib's own choice,
    the straightest stretch of a piece, could fall at a strip's end by the panel's frame, which
    cut the words there (Tsagaan Del's drill package, the documents re-audit of 5 December
    2026), or on a hole's depths and a body's outline (Altan Jim's AJDH-DB01). Call it once the
    panel's limits are set and everything else it draws is drawn."""

    import shapely
    from shapely.geometry import Polygon

    ax.apply_aspect()
    window = ax.get_window_extent()
    pixels = ax.figure.dpi / 72.0
    renderer = ax.figure.canvas.get_renderer()
    taken = [
        shapely.box(extent.x0, extent.y0, extent.x1, extent.y1)
        for extent in sheet_labels.written_extents(ax, renderer)
    ] + sheet_labels.drawn_marks(ax, ignore=[contour])
    clash = shapely.STRtree(taken)
    # Half the words' length, with matplotlib's two points of contour cut away on each side,
    # and half their height with their halo.
    along = frame.text_width_in(words, size) * ax.figure.dpi / 2.0 + 2.0 * pixels
    across = (size / 2.0 + 1.0) * pixels
    chosen = []
    for piece in contour.allsegs[0]:
        if len(piece) < 2:
            continue
        xy = ax.transData.transform(piece)
        # As matplotlib has it, a piece spanning less than 1.2 times its words holds none.
        if not (np.ptp(xy, axis=0) > 2.4 * along).any():
            continue
        step = np.gradient(xy, axis=0)
        turn = np.arctan2(step[:, 1], step[:, 0])
        cos, sin = np.abs(np.cos(turn)), np.abs(np.sin(turn))
        wide, high = along * cos + across * sin, along * sin + across * cos
        inside = (
            (xy[:, 0] - wide >= window.x0)
            & (xy[:, 0] + wide <= window.x1)
            & (xy[:, 1] - high >= window.y0)
            & (xy[:, 1] + high <= window.y1)
        )
        run = np.r_[0.0, np.cumsum(np.hypot(*np.diff(xy, axis=0).T))]
        for at in np.argsort(np.abs(run - run[-1] / 2.0)):
            if not inside[at]:
                continue
            u = np.array([np.cos(turn[at]), np.sin(turn[at])])
            v = np.array([-u[1], u[0]])
            corners = [xy[at] + a * along * u + b * across * v for a, b in ((-1, -1), (1, -1), (1, 1), (-1, 1))]  # fmt: skip
            if not len(clash.query(Polygon(corners), predicate="intersects")):
                chosen.append((float(piece[at, 0]), float(piece[at, 1])))
                break
    if not chosen:
        return
    for text in ax.clabel(
        contour, fmt=lambda _: words, fontsize=size, inline=True, inline_spacing=2, manual=chosen
    ):
        text.set_path_effects(HALO)


#: The half-width of the mark at a plan's or a section's labelled point, in points: a collar's
#: circle and a drilled hole's square, drawn 7 points across.
LABEL_MARK_PT = 3.5


def place_labels(ax, labels) -> None:
    """Labels on a plan or a hole's section (``labels``: easting or distance, northing or
    elevation, text and its style, or a ``sheet_labels.Label`` where it says more, such as the
    side to try first), placed by ``sheet_labels.place`` in the order given, so a
    caller's first labels take the places nearest their points: each beside its point where it
    covers no word the panel writes, no label placed before it and no line or mark drawn (a
    hole's trace, a fault, a body's outline; not the lines drawn as background,
    ``sheet_labels.WRITTEN_OVER``), else further out on a thin leader back to its point, and
    always within the panel. Every label is written."""

    sheet_labels.place(
        ax,
        [
            dataclasses.replace(label, rank=rank)
            if isinstance(label, sheet_labels.Label)
            else sheet_labels.Label(
                float(label[0]), float(label[1]), str(label[2]), dict(label[3]), rank=rank
            )
            for rank, label in enumerate(labels)
        ],  # fmt: skip
        size=6.0,
        marker_pt=LABEL_MARK_PT,
        zorder=18.0,
        avoid_drawn=True,
    )


def place_section_labels(ax, sec: Section) -> None:
    """The labels a hole's section gathered (the bodies it cuts and the holes and trenches drawn
    beside its own, ``Section.labels``), each by its body's top, its hole's end or its collar,
    within the panel and clear of every word the panel already writes (the depths along its own
    hole, the value boxes and the names of the volumes and strips) and of the lines it draws:
    its own hole's trace, the holes projected onto it and the bodies' outlines
    (:func:`place_labels`)."""

    labels, sec.labels = sec.labels, []
    if not labels:
        return
    place_labels(
        ax,
        [
            (
                label.x,
                label.z,
                label.text,
                {
                    "fontsize": label.size,
                    "color": label.colour,
                    "fontweight": "bold" if label.bold else "normal",
                },
            )
            for label in labels
        ],
    )


def label_rows(
    items: list[tuple[float, float]], x_low: float, x_high: float, gap: float
) -> list[tuple[int, float]]:
    """The row (0 the lowest) and left edge of each label of a long section, ``items`` the
    places of their collars along it and their widths (metres), in order along it.

    A label stands over its collar, its leader rising straight from the collar to its
    underside. It takes the lowest row where it clears the row's labels by ``gap`` and covers
    no leader rising to a row above, sliding along its row as far as its collar stays under it,
    and where its leader would cross a label in a row below, that label slides aside the same
    way. Where no row allows both (collars closer together than a label is wide), it takes the
    lowest row it clears, centred over its collar.
    """

    placed: list[list[float]] = []  # row, left, width, collar

    def blocked(row, left, width, skip=-1) -> bool:
        if left < x_low - 1e-6 or left + width > x_high + 1e-6:
            return True
        for j, (r, start, w, x) in enumerate(placed):
            if j == skip:
                continue
            if r == row and left < start + w + gap and start < left + width + gap:
                return True
            if r > row and left - gap <= x <= left + width + gap:
                return True
        return False

    def holding(collar, width) -> tuple[float, float]:
        return max(x_low, collar - width + gap), min(x_high - width, collar - gap)

    def aside(row, collar) -> dict[int, float] | None:
        """New left edges for the labels below ``row`` a leader at ``collar`` would cross."""

        moves: dict[int, float] = {}
        for j, (r, start, w, x) in enumerate(placed):
            if r >= row or not start - gap <= collar <= start + w + gap:
                continue
            lo, hi = holding(x, w)
            for left in (collar - 1.5 * gap - w, collar + 1.5 * gap):
                if lo <= left <= hi and not blocked(r, left, w, skip=j):
                    moves[j] = left
                    break
            else:
                return None
            placed[j][1] = moves[j]
        return moves

    for collar, width in items:
        centred = min(max(collar - width / 2, x_low), x_high - width)
        lo, hi = holding(collar, width)
        chosen = None
        for row in range(len(placed) + 1):
            edges = [
                e
                for r, start, w, _ in placed
                if r == row
                for e in (start + w + gap, start - gap - width)
            ]
            lefts = sorted(
                {centred, *(e for e in (lo, hi, *edges) if lo <= e <= hi)},
                key=lambda left: abs(left - centred),
            )
            for left in lefts:
                if blocked(row, left, width):
                    continue
                before = [p[1] for p in placed]
                if aside(row, collar) is None:
                    for p, left_before in zip(placed, before, strict=True):
                        p[1] = left_before
                    continue
                chosen = (row, left)
                break
            if chosen is not None:
                break
        if chosen is None:
            row = next(
                r
                for r in range(len(placed) + 1)
                if not any(
                    q == r and centred < start + w + gap and start < centred + width + gap
                    for q, start, w, _ in placed
                )
            )
            chosen = (row, centred)
        placed.append([chosen[0], chosen[1], width, collar])
    return [(int(row), left) for row, left, _, _ in placed]


def place_long_labels(ax, sec: Section) -> None:
    """The labels of a long section (``Section.labels``: its holes', trenches' and bodies'
    names), in rows above the ground with a thin leader down to each collar or body's top.

    Each label stands over its collar, moved in where it would run past the panel's side, in
    the lowest row where it clears the labels already placed and no leader crosses a label
    (:func:`label_rows`), its width measured as the page sets it. The rows stand a line apart
    from just above the highest ground; where they would rise past the panel's top, every label
    is set smaller, which narrows them into fewer rows and closes the rows up, down to the page
    frame's smallest type. A body's name points at the column of its top furthest from the
    collars, up to a name's width away (:func:`clear_of_collars`), so its leader does not run
    through a hole's label.
    """

    labels = sec.labels
    sec.labels = []
    if not labels:
        return
    (x_low, x_high), (_, z_high) = ax.get_xlim(), ax.get_ylim()
    # The panel is at true scale, so a point is as many metres across as up.
    per_point = (x_high - x_low) / (ax.get_position().width * ax.figure.get_figwidth() * 72.0)

    def width_of(label: SectionLabel, share: float) -> float:
        # A bold name is about a tenth wider than the regular face its width is read in.
        bold = 1.1 if label.bold else 1.0
        return frame.text_width_in(label.text, label.size * share) * 72.0 * per_point * bold

    labels = sorted(
        clear_of_collars(labels, lambda label: width_of(label, 1.0) + 3 * per_point),
        key=lambda label: label.x,
    )
    base = float(np.nanmax(sec.ground)) + 14.0
    share = 1.0
    while True:
        line = max(label.size for label in labels) * share * frame.LINE_SPACING * per_point
        widths = [width_of(label, share) for label in labels]
        rows = label_rows(
            [(label.x, width) for label, width in zip(labels, widths, strict=True)],
            x_low, x_high, 3 * per_point,
        )  # fmt: skip
        count = 1 + max(row for row, _ in rows)
        if base + line * count <= z_high or share <= frame.SMALLEST:
            break
        share = max(frame.SMALLEST, share - 0.05)
    for label, width, (row, left) in zip(labels, widths, rows, strict=True):
        z_text = base + line * row
        ax.plot([label.x, label.x], [label.z + 2.0, z_text - 1.0], color="0.35", lw=0.5, zorder=12)
        ax.text(
            left + width / 2,
            z_text,
            label.text,
            fontsize=label.size * share,
            fontweight="bold" if label.bold else "normal",
            ha="center",
            va="bottom",
            color=label.colour,
            zorder=13,
            path_effects=HALO,
        )


def clear_of_collars(labels: list[SectionLabel], wanted) -> list[SectionLabel]:
    """``labels`` with each body's name pointed at the column of its top (``reach``) furthest
    from the collars the other labels point at, up to ``wanted(label)`` metres: of the columns
    that far or furthest, the nearest the top's middle."""

    collars = np.array([label.x for label in labels if not label.reach])
    if not len(collars):
        return labels
    out = []
    for label in labels:
        if label.reach:
            reach = np.asarray(label.reach, float)
            clear = np.abs(reach[:, None] - collars[None, :]).min(axis=1)
            enough = min(float(clear.max()), float(wanted(label)))
            choices = reach[clear >= enough - 1e-9]
            label = label._replace(x=float(choices[np.argmin(np.abs(choices - label.x))]))
        out.append(label)
    return out


#: A line meeting a section's plane at less than this angle runs along it rather than crossing
#: it: its offset from the plane wanders about zero, and a crossing drawn wherever its sign
#: flips would be noise (the IP note says the line runs along the plane instead).
CROSSING_MIN_ANGLE_DEG = 10.0


def line_crossings(D: PackageDrawing, sec: Section, columns) -> list[tuple[float, str]]:
    """Where each 2.5-D line crosses the section's plane inside its electrode spread, within
    the display columns ``columns`` (a mask over ``Section.fxs``), at no less than
    :data:`CROSSING_MIN_ANGLE_DEG`: the position along the section and the line's id, in order
    along the section."""

    e, n = sec.plane.xy(sec.fxs)
    x = np.asarray(sec.fxs, float)
    columns = np.asarray(columns, bool)
    steep = math.sin(math.radians(CROSSING_MIN_ANGLE_DEG))
    out = []
    for L in D.scene.ip_lines:
        # The line carried straight on a step past its end electrodes, so a point beside its
        # spread past its last station is measured across the line rather than to that
        # station, and a point beyond the spread, measured to the carried line's end, lies
        # past the electrodes.
        s, o = L.line.reaching(
            L.electrode_from - DISPLAY_STEP_M, L.electrode_to + DISPLAY_STEP_M
        ).project(e, n)
        inside = (s >= L.electrode_from) & (s <= L.electrode_to) & columns
        # A crossing lies between two columns on opposite sides of the line; a column on it
        # (offset nought) lies on neither.
        sides = np.flatnonzero(o != 0)
        for i, j in zip(sides[:-1], sides[1:], strict=True):
            # Along the section the offset from the line changes by the sine of the angle
            # between them per metre.
            angled = abs(o[j] - o[i]) >= steep * abs(x[j] - x[i])
            if o[i] * o[j] < 0 and inside[i : j + 1].all() and angled:
                out.append((float(x[i] + o[i] / (o[i] - o[j]) * (x[j] - x[i])), L.line_id))
    return sorted(out)


def draw_crossings(ax, sec: Section) -> bool:
    """The 2.5-D lines crossing a joint 3-D model drawn in their place (``Section.crossings``):
    a thin dotted vertical at each, named with the line's id at the top of the panel; returns
    whether it draws any."""

    top = ax.get_ylim()[1]
    for x, line_id in sec.crossings:
        ax.axvline(x, color="black", lw=0.6, ls=":", zorder=6)
        ax.annotate(
            line_id, (x, top), xytext=(1.5, -2.0), textcoords="offset points", rotation=90,
            fontsize=5.0, ha="left", va="top", zorder=15, path_effects=HALO,
        )  # fmt: skip
    return bool(sec.crossings)
