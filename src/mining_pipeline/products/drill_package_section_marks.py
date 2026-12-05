"""The marks a drill package's section draws over its models beside the holes and trenches:
the deposit-hypothesis bodies it cuts, the names of an IP panel's strips, and the placing of
every name the section gathers (``Section.labels``: holes', trenches' and bodies') clear of one
another and of what the panel already writes, with the same ring placement the plans use for
their names (:func:`place_labels`). ``drill_package_sections`` draws the panels and calls these;
they read a section only through the attributes they name."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, NamedTuple

import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
import numpy as np

from mining_pipeline.products import color_ramps
from mining_pipeline.products import package_frame as frame
from mining_pipeline.products.ip_section_display import HALO, clip_to_ground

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


#: A deposit-hypothesis body's outline on a section is drawn in its leading deposit model's colour
#: over a black edge, as the trench pages draw its footprint, so it reads over every palette.
BODY_EDGE = [pe.withStroke(linewidth=2.8, foreground="black")]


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
    key, whether each point of the section's grid below the ground lies in one of the body's
    cubic cells; a body the section misses has no entry."""

    from scipy.spatial import KDTree

    found = getattr(D.scene, "deposit_body_cells", None) or {}
    if not found:
        return {}
    points = np.c_[
        np.broadcast_to(sec.e[None, :], sec.X.shape).ravel(),
        np.broadcast_to(sec.n[None, :], sec.X.shape).ravel(),
        sec.Z.ravel(),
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
        inside = inside.reshape(sec.X.shape) & ~sec.air
        if inside.any():
            cuts[target] = inside
    return cuts


def draw_bodies(ax, D: PackageDrawing, sec: Section) -> frozenset[str]:
    """The deposit-hypothesis bodies the section cuts (:func:`body_cuts`), each outlined in its
    leading deposit model's colour, its id among the section's labels (``Section.labels``) at
    the middle of its top, so the page places it with the holes' names: in a long section's rows
    with a leader down to the body, in a hole's section clear of every word already written;
    returns their keys."""

    cuts = body_cuts(D, sec)
    for target, inside in cuts.items():
        name, _, colour = body_style(D.scene, target)
        outline = ax.contour(
            sec.xs, sec.zs, inside.astype(float), levels=[0.5], colors=colour, linewidths=1.6,
            zorder=6.5,
        )  # fmt: skip
        outline.set_path_effects(BODY_EDGE)
        # A cell can stand partly above the ground; the outline stops at the ground line.
        clip_to_ground(ax, sec.xs, sec.ground, outline)
        zi, xi = np.nonzero(inside)
        top = sec.xs[xi[zi == zi.max()]]
        sec.labels.append(
            SectionLabel(
                float(top.mean()), float(sec.zs[zi.max()]), name, "black", 5.8, bold=True,
                reach=tuple(float(x) for x in top),
            )
        )  # fmt: skip
    return frozenset(cuts)


def body_key(S: PackageScene, drawn: PanelDrawn) -> list[Any]:
    """The key's entry of each deposit-hypothesis body a page's panels outline
    (:func:`draw_bodies`), in its leading deposit model's colour."""

    handles: list[Any] = []
    for target in sorted(drawn.bodies):
        name, model, colour = body_style(S, target)
        handles.append(
            plt.Line2D(
                [], [], color=colour, lw=1.6, path_effects=BODY_EDGE,
                label=f"deposit-hypothesis body {name}" + (f" ({model})" if model else "")
                + ", where the section cuts its cells",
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


def place_labels(ax, labels, avoid=()) -> None:
    """Labels on a plan or a hole's section, each at the first of a ring of offsets around its
    point where it lies within the axes and covers neither a label placed before nor any of
    ``avoid`` (display boxes of what the axes already write); where none does, at the first
    within the axes, so a label never runs out over the ticks and numbers beside them."""

    ax.apply_aspect()
    renderer = ax.figure.canvas.get_renderer()
    bounds = ax.get_window_extent(renderer)
    placed = list(avoid)
    ring = [
        (7, 6),
        (7, -6),
        (-7, 6),
        (-7, -6),
        (0, 12),
        (0, -12),
        (12, 18),
        (12, -18),
        (-12, 18),
        (-12, -18),
        (0, 26),
        (0, -26),
        (20, 32),
        (20, -32),
        (-20, 32),
        (-20, -32),
    ]

    def label(text, x, y, i, style):
        dx, dy = ring[i]
        return ax.annotate(
            text,
            (x, y),
            xytext=(dx, dy),
            textcoords="offset points",
            ha="left" if dx > 0 else "right" if dx < 0 else "center",
            va="bottom" if dy > 0 else "top",
            path_effects=HALO,
            arrowprops={"arrowstyle": "-", "color": "0.3", "lw": 0.4} if i >= 4 else None,
            **style,
        )

    # A label keeps a space of about its own height's tenth above and below it and of a
    # character beside it from those placed before, so two names side by side never read as one.
    room = (1.12, 1.1)
    for x, y, text, style in labels:
        style = {"zorder": 18, **style}
        within = None
        for i in range(len(ring)):
            item = label(text, x, y, i, style)
            extent = item.get_window_extent(renderer).expanded(*room)
            inside = bounds.x0 <= extent.x0 and extent.x1 <= bounds.x1
            inside = inside and bounds.y0 <= extent.y0 and extent.y1 <= bounds.y1
            if inside and not any(extent.overlaps(other) for other in placed):
                placed.append(extent)
                break
            if inside and within is None:
                within = i
            item.remove()
        else:
            item = label(text, x, y, 0 if within is None else within, style)
            placed.append(item.get_window_extent(renderer).expanded(*room))


def place_section_labels(ax, sec: Section) -> None:
    """The labels a hole's section gathered (the bodies it cuts and the holes and trenches drawn
    beside its own, ``Section.labels``), each by its body's top, its hole's end or its collar,
    within the panel and clear of every word the panel already writes: the depths along its own
    hole, the value boxes and the names of the volumes and strips (:func:`place_labels`)."""

    labels, sec.labels = sec.labels, []
    if not labels:
        return
    renderer = ax.figure.canvas.get_renderer()
    written = [text.get_window_extent(renderer) for text in ax.texts if text.get_visible()]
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
        avoid=written,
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
