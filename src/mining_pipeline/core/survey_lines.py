"""Survey-line geometry and levelling shared by every line-based survey.

A line frame is a GeoDataFrame with one row per survey line: its LineString geometry, its
``azimuth_deg`` (degrees clockwise from north) and ``length_m``, the ``block_id`` of the survey
block it belongs to and, once classified, its ``line_role`` (``production`` or ``tie``).
Classifying roles also reads ``cross_coordinate_m``, each line's position across its block's
axis. Nothing here reads a sensor's columns. Crossings are found from record positions alone,
and levelling reads residual and uncertainty columns named by a unit suffix, so magnetic
(``nt``) and gamma-ray (for example ``ln``) surveys share one implementation.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

__all__ = [
    "GRID_BLANKING_SPACING_FRACTION",
    "LEVEL_ACCEPTED",
    "LEVEL_NOT_LEVELLED",
    "LEVEL_PARTLY_ACCEPTED",
    "LEVEL_REJECTED",
    "LEVEL_UNTIED",
    "SPACING_NEIGHBOUR_LIMIT",
    "SPACING_PIECE_M",
    "CrossingSide",
    "Track",
    "TrackCrossing",
    "assign_blanking",
    "blanking_distances",
    "campaign_level_verdict",
    "classify_line_roles",
    "cluster_axial_angles",
    "crossover_residuals_after",
    "dominant_axis",
    "finite_column",
    "levelling_verdicts",
    "line_spacings",
    "measured_line_spacing",
    "network_parts",
    "parallel_lines",
    "rms",
    "solve_offsets",
    "tie_crossings",
    "track_crossings",
]


def line_axis(lines) -> float:
    """The length-weighted axis of the lines' azimuths, in degrees from north in [0, 180)
    (``orientation_statistics.axial_mean``), or NaN where the lines have none: their directions
    cancel exactly or they have no length, as a block of isolated points has."""

    from mining_pipeline.core.geology.orientation_statistics import axial_mean

    # Folding first keeps the doubled angles bit for bit those this function used before.
    mean, _ = axial_mean(
        lines["azimuth_deg"].to_numpy(float) % 180.0,
        lines["length_m"].to_numpy(float),
        angle_from="sums",
    )
    return float(mean)


def dominant_axis(lines) -> float:
    """:func:`line_axis` for lines that must have one. An angle set by rounding would decide
    which lines are production lines and which ties, so lines without an axis are refused."""

    mean = line_axis(lines)
    if math.isnan(mean):
        raise ValueError("the lines' directions cancel or they have no length: no dominant axis")
    return mean


def cluster_axial_angles(values, *, gap_deg: float = 25.0) -> tuple[float, ...]:
    """The mean axis of each group of axial angles, in degrees in [0, 180).

    An axial angle is a direction that is the same as its reverse, so the angles are folded
    into [0, 180) and sorted. A new group starts at an angle more than ``gap_deg`` beyond the
    mean of the group before it. The first and last groups are one group when they lie within
    ``gap_deg`` of each other across 0/180.
    """

    folded = np.sort(np.asarray(values, dtype=float) % 180.0)
    clusters: list[list[float]] = []
    for value in folded:
        if not clusters or value - float(np.mean(clusters[-1])) > gap_deg:
            clusters.append([float(value)])
        else:
            clusters[-1].append(float(value))
    if len(clusters) > 1 and 180.0 - max(clusters[-1]) + min(clusters[0]) <= gap_deg:
        wrapped = [value - 180.0 for value in clusters[-1]] + clusters[0]
        clusters = [wrapped, *clusters[1:-1]]
    return tuple(float(np.mean(cluster) % 180.0) for cluster in clusters)


def classify_line_roles(lines, tolerance_deg: float):
    """Mark each block's lines ``production`` or ``tie`` from the block's own line directions.

    A flight or track that carries only ties, judged on its own, would make them its production
    lines, and the block's ties would then never be looked for. The block decides instead: its
    length-weighted dominant direction is production, and lines within ``tolerance_deg`` of the
    perpendicular are ties. Doubling the angles makes the two directions cancel rather than
    average, so the dominant axis stays on the production lines whenever they are the longer
    set. A block whose lines all fall on one side keeps them all as production lines. Ties are
    the levelling network's cross lines, and only production lines measure the line spacing,
    so ``spacing_from_previous_m`` (the step in ``cross_coordinate_m`` from the previous
    production line of the block) is recomputed without them. Returns a copy of ``lines`` with
    both columns.
    """

    result = lines.copy()
    result["line_role"] = "production"
    for _block_id, part in result.groupby("block_id", sort=False):
        axis = line_axis(part)
        # A block without an axis (isolated points) has no cross lines to tell apart.
        if math.isnan(axis):
            continue
        delta = np.abs(((part["azimuth_deg"].to_numpy(float) - axis + 90.0) % 180.0) - 90.0)
        ties = np.abs(delta - 90.0) <= tolerance_deg
        if ties.any() and not ties.all():
            result.loc[part.index[ties], "line_role"] = "tie"
    production = result["line_role"].eq("production")
    result["spacing_from_previous_m"] = np.nan
    ordered = result.loc[production].sort_values(["block_id", "cross_coordinate_m"])
    result.loc[ordered.index, "spacing_from_previous_m"] = ordered.groupby("block_id")[
        "cross_coordinate_m"
    ].diff()
    return result


#: How far a block's grid reaches from its lines, as a fraction of the block's line spacing. Past
#: half a spacing, so the ground between two adjacent lines is gridded from both of them; short
#: of a whole spacing, so a block's edge is not extended a full line beyond its last line.
GRID_BLANKING_SPACING_FRACTION = 0.7
#: Length of the pieces a line's spacing is measured in (:func:`line_spacings`). Short enough
#: that an infill covering part of a line, or a neighbour flown a few degrees off the block's
#: axis, is seen where it is; long enough that every piece holds many readings.
SPACING_PIECE_M = 100.0
#: A line's spacing is at most this multiple of the spacings of the lines it was measured
#: against. A line flown alone beyond a gap, or at the edge of its block beside one, would
#: otherwise take the gap as its spacing and be gridded far out over ground nobody flew.
SPACING_NEIGHBOUR_LIMIT = 1.5
#: How many of the pieces alongside a piece, nearest across the axis, give the local spacing a
#: repeat is judged against (:func:`line_spacings`): about two lines either side, so in a block
#: joining areas flown at different spacings it is the spacing of the piece's own area.
_LOCAL_SPACING_PIECES = 4


def line_spacings(lines) -> np.ndarray:
    """Each production line's own spacing: how far it lies from the lines flown beside it.

    One block can join areas flown at different spacings, side by side or one inside another
    (an infill between earlier lines), and at axes a few degrees apart. Sorting all of a block's
    cross-axis coordinates together does not give its spacing then, because lines kilometres
    apart along the axis interleave in that order. The spacing is measured instead along each
    line, in pieces of :data:`SPACING_PIECE_M`. A piece's neighbours are the pieces of the
    block's other production lines that overlap more than half of it along the block's axis,
    each taken at the piece's own position along the axis. On each side the nearest neighbour
    counts, passing over repeats: the same line flown again, or two flights overlapping where
    they meet. A repeat lies closer than half its own gap to the next line out on its side, or,
    alone on its side, closer than half the other side's spacing (a line flown twice at the edge
    of its block). Either way it also lies closer than half the local spacing, that of the lines
    flown nearest the piece: the median spacing of the :data:`_LOCAL_SPACING_PIECES` pieces
    alongside it nearest across the axis, measured first without this test. A gap is what the
    local spacing guards against. Beside one, a true neighbour is closer than half its gap to
    the line beyond the gap, and lines at 0, 50, 100 and 250 m would otherwise give the 50 m
    line a 200 m spacing. The piece's spacing is the nearer of its two sides, so a line beside
    a missing line still has the spacing of the lines it was flown with, and the gap stays a
    gap. The line's spacing is the length-weighted median of its pieces', so neither its ends,
    where the lines beside it stop short and the nearest neighbour is far, nor an infill over
    less than half of it sets it. An infill over more than half of a line does set the whole
    line's spacing.

    A gap is not a spacing either: a line is held to :data:`SPACING_NEIGHBOUR_LIMIT` times the
    spacing of the lines beside it. Each piece is measured against its nearest neighbour on
    each side, and of those two the more widely spaced line counts. A line alone beyond a gap,
    or at a block's edge beside one, has only the closer-spaced lines across the gap beside it
    and is held. A line at the edge of a wider-spaced area beside a closer-spaced one, such as
    a 100 m line beside a 25 m infill, has a line of its own area on its other side and keeps
    its spacing. The limit uses every line's spacing before any line is held, so it does not
    pass from line to line across an area or depend on the order of ``lines``. Ties
    (``line_role`` ``tie``) and lines with nothing alongside are NaN. Returns values in the
    order of ``lines``.
    """

    from shapely import get_coordinates

    values = np.full(len(lines), np.nan)
    if not len(lines) or "block_id" not in lines:
        return values
    production = (
        lines["line_role"].ne("tie").to_numpy()
        if "line_role" in lines
        else np.ones(len(lines), bool)
    )
    for positions in lines.groupby("block_id").indices.values():
        positions = positions[production[positions]]
        if positions.size < 2:
            continue
        part = lines.iloc[positions]
        axis = line_axis(part)
        # Without an axis (isolated points) the block has no line ends to pair across.
        if math.isnan(axis):
            continue
        axis = math.radians(axis)
        along = np.array((math.sin(axis), math.cos(axis)))
        normal = np.array((-math.cos(axis), math.sin(axis)))
        owner, first, last = [], [], []
        for index, geometry in enumerate(part.geometry):
            coordinates = get_coordinates(geometry)
            if len(coordinates) < 2:
                continue
            travelled = np.r_[0.0, np.cumsum(np.hypot(*np.diff(coordinates, axis=0).T))]
            cuts = np.searchsorted(
                travelled, np.arange(0.0, travelled[-1], SPACING_PIECE_M), side="left"
            )
            breaks = np.unique(np.r_[cuts, len(coordinates) - 1])
            for begin, finish in zip(breaks[:-1], breaks[1:], strict=True):
                owner.append(index)
                first.append(coordinates[begin])
                last.append(coordinates[finish])
        if not owner:
            continue
        owner_index = np.asarray(owner)
        a0, a1 = np.asarray(first) @ along, np.asarray(last) @ along
        c0, c1 = np.asarray(first) @ normal, np.asarray(last) @ normal
        low, high = np.minimum(a0, a1), np.maximum(a0, a1)
        reach = np.where(a1 != a0, a1 - a0, 1.0)
        slant = np.abs(a1 - a0) / np.maximum(np.hypot(a1 - a0, c1 - c0), 1e-9)
        width = high - low
        found = []
        first_pass = np.full(owner_index.size, np.nan)
        for index in range(owner_index.size):
            if width[index] <= 0:
                continue
            middle = 0.5 * (low[index] + high[index])
            overlap = np.minimum(high[index], high) - np.maximum(low[index], low)
            alongside = (overlap > 0.5 * width[index]) & (owner_index != owner_index[index])
            if not alongside.any():
                continue
            fraction = (middle - a0) / reach
            cross = np.where(a1 != a0, c0 + (c1 - c0) * fraction, 0.5 * (c0 + c1))
            # Taken at one position along the axis, the cross-axis gap between two parallel lines
            # flown at an angle to the axis is their spacing divided by that angle's cosine.
            offsets = (cross[alongside] - cross[index]) * slant[index]
            found.append((index, np.flatnonzero(alongside), offsets))
            first_pass[index] = np.fmin(
                *_side_spacings(offsets[offsets > 0], -offsets[offsets < 0])
            )
        piece = np.full(owner_index.size, np.nan)
        beside = np.full((owner_index.size, 2), -1)
        for index, others, offsets in found:
            local = _local_spacing(first_pass, width, others, offsets)
            sides = _side_spacings(offsets[offsets > 0], -offsets[offsets < 0], local)
            piece[index] = np.fmin(*sides)
            for column, (sign, distance) in enumerate(zip((1.0, -1.0), sides, strict=True)):
                if np.isfinite(distance):
                    nearest = others[np.flatnonzero(offsets == sign * distance)[0]]
                    beside[index, column] = owner_index[nearest]
        own = np.full(len(part), np.nan)
        for index in np.unique(owner_index):
            measured = (owner_index == index) & np.isfinite(piece)
            if measured.any():
                own[index] = _weighted_median(piece[measured], width[measured])
        held = own.copy()
        for index in np.unique(owner_index):
            pieces = np.flatnonzero((owner_index == index) & (beside >= 0).any(axis=1))
            spacing = np.where(beside[pieces] >= 0, own[beside[pieces]], np.nan)
            wider = np.fmax(spacing[:, 0], spacing[:, 1])
            known = np.isfinite(wider)
            if np.isfinite(own[index]) and known.any():
                limit = SPACING_NEIGHBOUR_LIMIT * _weighted_median(
                    wider[known], width[pieces][known]
                )
                held[index] = min(own[index], limit)
        values[positions] = held
    return values


def _local_spacing(spacings, widths, others, offsets) -> float:
    """The spacing of the lines flown nearest a piece, NaN when none of them has one.

    ``others`` are the pieces alongside it and ``offsets`` their distances across the axis; the
    value is the width-weighted median of ``spacings`` over the nearest of them.
    """

    known = np.isfinite(spacings[others])
    if not known.any():
        return float("nan")
    order = np.argsort(np.abs(offsets[known]), kind="stable")[:_LOCAL_SPACING_PIECES]
    nearest = others[known][order]
    return _weighted_median(spacings[nearest], widths[nearest])


def _side_spacings(
    above: np.ndarray, below: np.ndarray, local: float = float("nan")
) -> tuple[float, float]:
    """The distance to the nearest neighbour above and below that is not a repeat.

    ``above`` and ``below`` are the distances to the neighbours on each side. On a side with
    several neighbours, any closer than half its gap to the next one out is a repeat. A side
    with a single neighbour cannot be judged that way; it counts as a repeat when it is closer
    than half the other side's spacing (a line flown twice at the edge of its block). Either way
    a repeat is closer than half the ``local`` spacing when one is known. A side with no
    neighbour left is NaN.
    """

    upper = _nearest_beyond_repeats(above, local) if above.size else None
    lower = _nearest_beyond_repeats(below, local) if below.size else None
    if upper is not None and lower is not None:
        (first, judged_first), (second, judged_second) = upper, lower
        if not judged_first and first < 0.5 * second and _within_repeat_reach(first, local):
            return float("nan"), second
        if not judged_second and second < 0.5 * first and _within_repeat_reach(second, local):
            return first, float("nan")
    return (
        float("nan") if upper is None else upper[0],
        float("nan") if lower is None else lower[0],
    )


def _nearest_beyond_repeats(distances: np.ndarray, local: float) -> tuple[float, bool]:
    """The nearest distance that is not a repeat, and whether there was a farther one to judge by."""

    ordered = np.sort(distances)
    index = 0
    while (
        index + 1 < ordered.size
        and ordered[index] < 0.5 * (ordered[index + 1] - ordered[index])
        and _within_repeat_reach(ordered[index], local)
    ):
        index += 1
    return float(ordered[index]), ordered.size > 1


def _within_repeat_reach(distance: float, local: float) -> bool:
    """Whether a neighbour is close enough to be a repeat: within half the local spacing."""

    return math.isnan(local) or distance < 0.5 * local


def measured_line_spacing(lines) -> dict[str, float]:
    """Each block's production-line spacing: the length-weighted median of its lines' own.

    The lines' own spacings are the ``line_spacing_m`` column when present and
    :func:`line_spacings` otherwise. A block none of whose lines has a spacing is left out.
    """

    own = (
        lines["line_spacing_m"].to_numpy(float)
        if "line_spacing_m" in lines
        else line_spacings(lines)
    )
    lengths = lines.geometry.length.to_numpy(float)
    spacing: dict[str, float] = {}
    for block_id, positions in lines.groupby("block_id").indices.items():
        values, weights = own[positions], lengths[positions]
        finite = np.isfinite(values) & (values > 0)
        if finite.any():
            spacing[str(block_id)] = _weighted_median(values[finite], weights[finite])
    return spacing


def _weighted_median(values: np.ndarray, weights: np.ndarray) -> float:
    order = np.argsort(values)
    cumulative = np.cumsum(weights[order])
    if not cumulative[-1] > 0:
        return float(np.median(values))
    return float(values[order][np.searchsorted(cumulative, 0.5 * cumulative[-1])])


def blanking_distances(
    block_ids,
    spacing: dict[str, float],
    *,
    configured_m: float | None,
    floor_m: float,
    line_spacing=None,
) -> dict[str, dict]:
    """Per block: the measured line spacing, the grid blanking distance and how it was chosen.

    The distance is :data:`GRID_BLANKING_SPACING_FRACTION` of the block's ``spacing``, never less
    than ``floor_m`` (the configured ``line_buffer_m``); an explicitly configured distance
    (``grid_blanking_distance_m``) overrides it. A block without a measured spacing takes the
    floor. Given each line's own spacing (``line_spacing``, in the order of ``block_ids``), the
    record also carries the range of its lines' spacings and the widest of their distances
    (``blanking_distance_max_m``), which is how far the block's grid has to reach.
    """

    blocks = np.asarray([str(value) for value in block_ids], dtype=object)
    own = None if line_spacing is None else np.asarray(line_spacing, dtype=float)
    result: dict[str, dict] = {}
    for block_id in sorted(set(blocks)):
        measured = spacing.get(block_id)
        spread = np.array([])
        if own is not None:
            spread = own[(blocks == block_id) & np.isfinite(own)]
        if configured_m is not None:
            distance, basis = float(configured_m), "configured grid_blanking_distance_m"
        elif measured is not None:
            distance = max(float(floor_m), GRID_BLANKING_SPACING_FRACTION * measured)
            if spread.size and spread.max() > 1.25 * spread.min():
                basis = (
                    f"{GRID_BLANKING_SPACING_FRACTION:g} x each production line's own spacing "
                    f"({spread.min():.0f}-{spread.max():.0f} m, length-weighted median "
                    f"{measured:.1f} m), at least the {floor_m:g} m line buffer"
                )
            else:
                basis = (
                    f"{GRID_BLANKING_SPACING_FRACTION:g} x measured production-line spacing "
                    f"({measured:.1f} m), at least the {floor_m:g} m line buffer"
                )
        else:
            distance, basis = float(floor_m), "line buffer; no line spacing could be measured"
        widest = distance
        if configured_m is None and spread.size:
            widest = max(
                distance, float(floor_m), GRID_BLANKING_SPACING_FRACTION * float(spread.max())
            )
        result[block_id] = {
            "line_spacing_m": float(measured) if measured is not None else float("nan"),
            "line_spacing_min_m": float(spread.min()) if spread.size else float("nan"),
            "line_spacing_max_m": float(spread.max()) if spread.size else float("nan"),
            "blanking_distance_m": distance,
            "blanking_distance_max_m": widest,
            "blanking_basis": basis,
        }
    return result


def assign_blanking(lines, *, configured_m: float | None, floor_m: float, measure: bool = True):
    """Each line's own spacing and blanking distance, and each block's blanking record.

    Adds ``line_spacing_m`` (:func:`line_spacings`) and ``blanking_distance_m`` to a copy of
    ``lines``: a production line with a spacing of its own is buffered by
    :data:`GRID_BLANKING_SPACING_FRACTION` of it, never less than ``floor_m``; a tie, or a line
    with nothing alongside, takes its block's distance; a configured distance applies to every
    line. ``measure`` false (survey paths that are not flight lines) leaves every spacing
    unmeasured and every line at the floor. Returns ``(lines, blanking)``, ``blanking`` from
    :func:`blanking_distances`.
    """

    result = lines.copy()
    own = line_spacings(result) if measure else np.full(len(result), np.nan)
    result["line_spacing_m"] = own
    blanking = blanking_distances(
        result["block_id"],
        measured_line_spacing(result) if measure else {},
        configured_m=configured_m,
        floor_m=floor_m,
        line_spacing=own,
    )
    block_distance = (
        result["block_id"]
        .astype(str)
        .map({block: record["blanking_distance_m"] for block, record in blanking.items()})
        .to_numpy(float)
    )
    if configured_m is not None:
        distance = np.full(len(result), float(configured_m))
    else:
        distance = np.where(
            np.isfinite(own),
            np.maximum(float(floor_m), GRID_BLANKING_SPACING_FRACTION * np.nan_to_num(own)),
            block_distance,
        )
    result["blanking_distance_m"] = distance
    return result, blanking


class Track:
    """One track's records in acquisition order: positions in metres and, optionally, heights.

    ``x`` and ``y`` are projected coordinates; ``z`` is each record's height, in a vertical
    datum shared with the tracks it is crossed with. ``travelled`` is the distance along the
    track to each record, and ``path`` the polyline through the records. A track crosses
    nothing (``path`` is ``None``) when it has fewer than two records, a coordinate that is not
    finite, no length, or a path that crosses itself. A path that crosses itself was at one
    position at two times, so a crossing there would have no single place on the track.
    """

    def __init__(self, x, y, z=None):
        from shapely.geometry import LineString

        self.x = np.asarray(x, dtype=float)
        self.y = np.asarray(y, dtype=float)
        self.z = None if z is None else np.asarray(z, dtype=float)
        if self.x.ndim != 1 or self.x.shape != self.y.shape:
            raise ValueError("a track's x and y must be one-dimensional and of equal length")
        if self.z is not None and self.z.shape != self.x.shape:
            raise ValueError("a track's z must have one height per record")
        xy = np.column_stack((self.x, self.y))
        self.travelled = np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(xy, axis=0), axis=1))]
        self.path = None
        if len(xy) >= 2 and np.isfinite(xy).all() and self.travelled[-1] > 0:
            path = LineString(xy)
            if path.is_simple:
                self.path = path

    def _side(self, point, along: float) -> CrossingSide:
        """Where ``point``, ``along`` metres along the track's path, lies among its records."""

        right = np.searchsorted(self.travelled, along, side="right")
        right = int(np.clip(right, 1, self.x.size - 1))
        left = right - 1
        span = self.travelled[right] - self.travelled[left]
        fraction = float((along - self.travelled[left]) / span) if span > 0 else 0.0
        nearest = left if fraction <= 0.5 else right
        return CrossingSide(
            segment=left,
            fraction=fraction,
            nearest=nearest,
            distance_m=float(math.hypot(point.x - self.x[nearest], point.y - self.y[nearest])),
        )

    def height_at(self, side: CrossingSide) -> float:
        """The track's height at a crossing, interpolated along the crossing's segment.

        A crossing exactly at a record takes that record's height alone, so a neighbour without
        a height does not take it away. NaN without heights.
        """

        if self.z is None:
            return float("nan")
        first, second = float(self.z[side.segment]), float(self.z[side.segment + 1])
        if side.fraction == 0 or side.fraction == 1:
            return first if side.fraction == 0 else second
        return first + side.fraction * (second - first)


@dataclass(frozen=True)
class CrossingSide:
    """Where a crossing lies on one track.

    The crossing is ``fraction`` (0 to 1) of the way along the segment from record ``segment``
    to record ``segment + 1``. ``nearest`` is the nearer of those two records (the earlier one
    at half way) and ``distance_m`` the horizontal distance from the crossing to it.
    """

    segment: int
    fraction: float
    nearest: int
    distance_m: float

    @property
    def position(self) -> float:
        """The crossing in record units: ``segment`` plus ``fraction``."""

        return self.segment + self.fraction


@dataclass(frozen=True)
class TrackCrossing:
    """A point where two tracks cross, and where it lies on each of them.

    ``height_difference_m`` is the first track's height less the second's at the crossing, NaN
    unless both tracks carry heights.
    """

    x: float
    y: float
    first: CrossingSide
    second: CrossingSide
    height_difference_m: float


def track_crossings(first: Track, second: Track) -> list[TrackCrossing]:
    """Every point where the two tracks' record paths cross, in the order shapely gives them.

    The paths are the polylines through each track's records. A stretch where they run along
    each other is not a crossing, and a track that crosses nothing (:class:`Track`) gives none.
    """

    first_path, second_path = first.path, second.path
    if first_path is None or second_path is None:
        return []
    intersection = first_path.intersection(second_path)
    if intersection.geom_type == "Point":
        points = [intersection]
    elif intersection.geom_type in {"MultiPoint", "GeometryCollection"}:
        points = list(intersection.geoms)
    else:
        points = []
    crossings = []
    for point in points:
        if point.is_empty or point.geom_type != "Point":
            continue
        on_first = first._side(point, first_path.project(point))
        on_second = second._side(point, second_path.project(point))
        crossings.append(
            TrackCrossing(
                x=float(point.x),
                y=float(point.y),
                first=on_first,
                second=on_second,
                height_difference_m=first.height_at(on_first) - second.height_at(on_second),
            )
        )
    return crossings


_TIE_CROSSING_COLUMNS = [
    "line_id",
    "tie_id",
    "x",
    "y",
    *(
        f"{side}_{field}"
        for side in ("line", "tie")
        for field in ("segment", "fraction", "position", "nearest", "record", "distance_m")
    ),
    "height_difference_m",
]


def tie_crossings(
    records,
    lines,
    *,
    x_column: str,
    y_column: str,
    z_column: str | None = None,
    time_column: str | None = None,
    line_column: str = "line_id",
):
    """Each tie line crossed with every production line of its own block.

    ``lines`` is a line frame with ``line_id``: a line whose ``line_role`` is ``tie`` is a tie
    and every other line a production line. ``records`` holds the lines' records, each naming
    its line's ``line_id`` in ``line_column``, at ``x_column`` and ``y_column`` and, with
    ``z_column``, at that height. A line's records are taken in ``time_column`` order, or in
    frame order without one.

    Returns a DataFrame with one row per crossing (:func:`track_crossings`, the production
    line first): the production ``line_id`` and the ``tie_id``, the crossing's ``x`` and
    ``y``, and for each side (``line_``, ``tie_``) the crossing's ``segment``, ``fraction`` and
    ``position`` among the line's ordered records, its ``nearest`` record's place in that order
    and its index label in ``records`` (``record``), and the distance to that record
    (``distance_m``); and ``height_difference_m``, the production line's height less the tie's.
    """

    import pandas as pd

    grouped = records.groupby(line_column, sort=False)
    tracks: dict[str, tuple[Track, pd.Index] | None] = {}

    def track(line_id):
        if line_id not in tracks:
            try:
                part = grouped.get_group(line_id)
            except KeyError:
                tracks[line_id] = None
            else:
                if time_column is not None:
                    part = part.sort_values(time_column, kind="stable")
                heights = None if z_column is None else part[z_column]
                tracks[line_id] = (Track(part[x_column], part[y_column], heights), part.index)
        return tracks[line_id]

    def side_values(prefix, side, labels):
        return {
            f"{prefix}_segment": side.segment,
            f"{prefix}_fraction": side.fraction,
            f"{prefix}_position": side.position,
            f"{prefix}_nearest": side.nearest,
            f"{prefix}_record": labels[side.nearest],
            f"{prefix}_distance_m": side.distance_m,
        }

    roles = lines["line_role"].astype(str)
    production = lines.loc[roles.ne("tie")]
    rows = []
    for tie_id, block_id in zip(
        lines.loc[roles.eq("tie"), "line_id"], lines.loc[roles.eq("tie"), "block_id"], strict=True
    ):
        tie = track(tie_id)
        if tie is None:
            continue
        for line_id in production.loc[production["block_id"].eq(block_id), "line_id"]:
            line = track(line_id)
            if line is None:
                continue
            for crossing in track_crossings(line[0], tie[0]):
                rows.append(
                    {
                        "line_id": line_id,
                        "tie_id": tie_id,
                        "x": crossing.x,
                        "y": crossing.y,
                        **side_values("line", crossing.first, line[1]),
                        **side_values("tie", crossing.second, tie[1]),
                        "height_difference_m": crossing.height_difference_m,
                    }
                )
    return pd.DataFrame(rows, columns=_TIE_CROSSING_COLUMNS)


def solve_offsets(
    first, second, residuals, uncertainties, *, sizes=None, prior_sigma=None
) -> dict[str, float]:
    """Additive offsets that remove a set of measured differences, weighted by uncertainty.

    Each ``residuals[i]`` is ``first[i]`` less ``second[i]``. The differences fix only the gaps
    between the things they connect, so each connected part is held to a zero mean, every
    member counted ``sizes[member]`` times (once by default).

    With ``prior_sigma`` (one spread for every member, or a ``{member: spread}`` mapping) each
    offset is instead held towards zero by one row ``offset = 0`` weighted by its inverse
    spread, and no part is held to a zero mean. The result is then the best linear unbiased
    prediction of Gaussian random offsets with those spreads, when the differences' errors are
    independent with the given uncertainties as standard deviations. A member measured by few
    or noisy differences keeps an offset near zero rather than one fitted to its noise. In
    both forms an uncertainty below 0.01 counts as 0.01.
    """

    first = [str(item) for item in first]
    second = [str(item) for item in second]
    residuals = np.asarray(residuals, dtype=float)
    uncertainties = np.broadcast_to(np.asarray(uncertainties, dtype=float), residuals.shape)
    parts = network_parts({"line_a": first, "line_b": second})
    members = sorted(member for part in parts for member in part)
    lookup = {member: index for index, member in enumerate(members)}
    if prior_sigma is not None:
        return _shrunk_offsets(first, second, residuals, uncertainties, members, prior_sigma)
    rows = len(residuals) + len(parts)
    matrix = np.zeros((rows, len(members)), dtype=float)
    values = np.zeros(rows, dtype=float)
    weights = np.ones(rows, dtype=float)
    for row_index, (left, right) in enumerate(zip(first, second, strict=True)):
        matrix[row_index, lookup[left]] = 1.0
        matrix[row_index, lookup[right]] = -1.0
        values[row_index] = -residuals[row_index]
        weights[row_index] = 1.0 / max(float(uncertainties[row_index]), 0.01)
    for row_index, part in enumerate(parts, start=len(residuals)):
        for member in part:
            matrix[row_index, lookup[member]] = float((sizes or {}).get(member, 1.0))
        weights[row_index] = 10.0
    solved, *_ = np.linalg.lstsq(matrix * weights[:, None], values * weights, rcond=None)
    return {member: float(solved[index]) for member, index in lookup.items()}


def _shrunk_offsets(first, second, residuals, uncertainties, members, prior_sigma):
    lookup = {member: index for index, member in enumerate(members)}
    rows = len(residuals) + len(members)
    matrix = np.zeros((rows, len(members)), dtype=float)
    values = np.zeros(rows, dtype=float)
    weights = np.ones(rows, dtype=float)
    for row_index, (left, right) in enumerate(zip(first, second, strict=True)):
        matrix[row_index, lookup[left]] += 1.0
        matrix[row_index, lookup[right]] -= 1.0
        values[row_index] = -residuals[row_index]
        weights[row_index] = 1.0 / max(float(uncertainties[row_index]), 0.01)
    for row_index, member in enumerate(members, start=len(residuals)):
        spread = prior_sigma[member] if isinstance(prior_sigma, dict) else prior_sigma
        matrix[row_index, lookup[member]] = 1.0
        weights[row_index] = 1.0 / float(spread)
    solved, *_ = np.linalg.lstsq(matrix * weights[:, None], values * weights, rcond=None)
    return {member: float(solved[index]) for member, index in lookup.items()}


def crossover_residuals_after(crossovers, offsets, *, residual_column: str) -> np.ndarray:
    """Each crossover's residual once both of its lines carry their offsets."""

    return crossovers[residual_column].to_numpy(float) + np.array(
        [
            offsets.get(line, 0.0) - offsets.get(tie, 0.0)
            for line, tie in zip(crossovers["line_a"], crossovers["line_b"], strict=True)
        ],
        dtype=float,
    )


def rms(values) -> float:
    values = np.asarray(values, dtype=float)
    return float(np.sqrt(np.mean(np.square(values)))) if values.size else float("nan")


def finite_column(frame, column: str) -> np.ndarray:
    """The finite values of ``column``; none when the frame does not carry it."""

    values = frame[column].to_numpy(float) if column in frame else np.array([], dtype=float)
    return values[np.isfinite(values)]


LEVEL_ACCEPTED = "accepted"
LEVEL_PARTLY_ACCEPTED = "partly_accepted"
LEVEL_REJECTED = "rejected"
LEVEL_NOT_LEVELLED = "not_levelled"
LEVEL_UNTIED = "untied"


def network_parts(crossovers) -> list[list[str]]:
    """The lines of each connected part of the crossover network, largest part first."""

    adjacency: dict[str, set[str]] = {}
    for left, right in zip(crossovers["line_a"], crossovers["line_b"], strict=True):
        left, right = str(left), str(right)
        adjacency.setdefault(left, set()).add(right)
        adjacency.setdefault(right, set()).add(left)
    parts: list[list[str]] = []
    reached: set[str] = set()
    for start in sorted(adjacency):
        if start in reached:
            continue
        part: set[str] = set()
        pending = [start]
        while pending:
            node = pending.pop()
            if node not in part:
                part.add(node)
                pending.extend(adjacency[node])
        reached |= part
        parts.append(sorted(part))
    return sorted(parts, key=lambda part: (-len(part), part[0]))


def levelling_verdicts(
    crossovers,
    lines,
    *,
    unit: str,
    uncertainty_factor: float,
    joins=None,
    uncertainty_terms: Sequence[str] = (),
):
    """Each line's place in the levelling network and each survey block's verdict.

    ``crossovers`` are the levelling evidence: ``line_a`` (the production line), ``line_b``
    (the tie), ``residual_<unit>`` (the misfit before levelling), ``residual_after_<unit>``
    (the misfit left in the delivered field) and ``uncertainty_<unit>``. ``uncertainty_terms``
    names the terms that uncertainty was built from, each in a ``<term>_uncertainty_<unit>``
    column, and the block records report each term's RMS. ``lines`` carries ``line_id`` and
    ``block_id``. A crossover belongs to the block of its production line. ``joins`` holds
    further line pairs (``line_a``, ``line_b``) that connect network parts as a crossover would
    but whose misfit is judged elsewhere, so it is not counted with the crossovers'.

    A block whose crossovers keep a misfit within ``uncertainty_factor`` times their RMS
    uncertainty is accepted when one connected network ties every one of its lines. It is
    partly accepted when some lines are untied, or when its network falls into parts that no
    crossover or join connects: each such line and each part keeps its own mean level, so the
    levels between them are the survey's own. A misfit beyond the tolerance rejects the block,
    and a block no crossover reaches is not levelled.

    Returns ``(line_status, blocks)``: a frame indexed by ``line_id`` with ``level_status``
    (accepted, rejected or untied), ``level_network_part`` (0 when untied) and
    ``level_crossovers``, and one record per block with ``rms_before_<unit>``,
    ``rms_after_<unit>``, ``uncertainty_rms_<unit>``, ``<term>_uncertainty_rms_<unit>`` and
    ``tolerance_<unit>`` among its figures.
    """

    import pandas as pd

    if crossovers.empty:
        crossovers = pd.DataFrame(columns=["line_a", "line_b"])
    links = crossovers[["line_a", "line_b"]]
    if joins is not None and len(joins):
        links = pd.concat([links, joins[["line_a", "line_b"]]], ignore_index=True)
    parts = network_parts(links)
    part_of = {line: index for index, part in enumerate(parts, start=1) for line in part}
    block_of = dict(zip(lines["line_id"].astype(str), lines["block_id"].astype(str), strict=True))
    production = crossovers["line_a"].astype(str)
    ties = crossovers["line_b"].astype(str)
    crossover_block = production.map(block_of).fillna(ties.map(block_of))
    counts = pd.concat([production, ties]).value_counts()
    blocks = []
    verdict_of: dict[str, str] = {}
    for block_id, block_lines in lines.groupby(lines["block_id"].astype(str), sort=True):
        identifiers = sorted(block_lines["line_id"].astype(str))
        own = crossover_block.eq(block_id).to_numpy()
        evidence = crossovers.loc[own]
        untied = [line for line in identifiers if line not in part_of]
        block_parts = sorted({part_of[line] for line in identifiers if line in part_of})
        record = {
            "block_id": block_id,
            "crossovers": len(evidence),
            "lines": len(identifiers),
            "tied_lines": len(identifiers) - len(untied),
            "untied_lines": untied,
            "network_parts": len(block_parts),
            "part_ties": [
                sorted(set(ties[own][production[own].map(part_of).eq(part)]))
                for part in block_parts
            ],
            f"rms_before_{unit}": rms(finite_column(evidence, f"residual_{unit}")),
            f"rms_after_{unit}": rms(finite_column(evidence, f"residual_after_{unit}")),
            f"uncertainty_rms_{unit}": rms(finite_column(evidence, f"uncertainty_{unit}")),
        }
        for term in uncertainty_terms:
            record[f"{term}_uncertainty_rms_{unit}"] = rms(
                finite_column(evidence, f"{term}_uncertainty_{unit}")
            )
        tolerance = uncertainty_factor * record[f"uncertainty_rms_{unit}"]
        record[f"tolerance_{unit}"] = tolerance
        if evidence.empty:
            verdict = LEVEL_NOT_LEVELLED
        elif not record[f"rms_after_{unit}"] <= tolerance:
            verdict = LEVEL_REJECTED
        elif untied or len(block_parts) > 1:
            verdict = LEVEL_PARTLY_ACCEPTED
        else:
            verdict = LEVEL_ACCEPTED
        record["verdict"] = verdict
        verdict_of[block_id] = verdict
        blocks.append(record)
    identifiers = lines["line_id"].astype(str).tolist()
    passed = [
        verdict_of[block_of[line]] in {LEVEL_ACCEPTED, LEVEL_PARTLY_ACCEPTED}
        for line in identifiers
    ]
    status = pd.DataFrame(
        {
            "level_status": [
                LEVEL_UNTIED
                if line not in part_of
                else (LEVEL_ACCEPTED if accepted else LEVEL_REJECTED)
                for line, accepted in zip(identifiers, passed, strict=True)
            ],
            "level_network_part": [part_of.get(line, 0) for line in identifiers],
            "level_crossovers": [int(counts.get(line, 0)) for line in identifiers],
        },
        index=pd.Index(identifiers, name="line_id"),
    )
    return status, blocks


def campaign_level_verdict(blocks) -> str:
    """One verdict for the survey from its blocks' verdicts."""

    verdicts = {block["verdict"] for block in blocks}
    if LEVEL_REJECTED in verdicts:
        return LEVEL_REJECTED
    if not verdicts or verdicts == {LEVEL_NOT_LEVELLED}:
        return LEVEL_NOT_LEVELLED
    if verdicts == {LEVEL_ACCEPTED}:
        return LEVEL_ACCEPTED
    return LEVEL_PARTLY_ACCEPTED


def parallel_lines(
    area,
    *,
    azimuth_deg: float,
    spacing_m: float,
    origin: Sequence[float],
    minimum_length_m: float = 0.0,
) -> list:
    """Lines at ``azimuth_deg`` (degrees clockwise from north) ``spacing_m`` apart across ``area``,
    on the grid of lines through ``origin`` (a point of an existing line, so new lines continue
    the old ones' positions across them), each clipped to ``area``; pieces shorter than
    ``minimum_length_m`` are left out. Returned in order across the lines, as LineStrings."""

    import shapely
    from shapely.geometry import LineString

    if spacing_m <= 0:
        raise ValueError("the line spacing must be positive")
    if area.is_empty:
        return []
    theta = math.radians(azimuth_deg)
    along = np.array([math.sin(theta), math.cos(theta)])
    across = np.array([along[1], -along[0]])
    start = np.asarray(origin, float)[:2]
    corners = shapely.get_coordinates(area.envelope) - start
    a, c = corners @ along, corners @ across
    reach = float(np.hypot(np.ptp(a), np.ptp(c))) + spacing_m
    lines = []
    for k in range(math.floor(c.min() / spacing_m), math.ceil(c.max() / spacing_m) + 1):
        offset = k * spacing_m
        probe = LineString(
            [
                start + (a.min() - reach) * along + offset * across,
                start + (a.max() + reach) * along + offset * across,
            ]
        ).intersection(area)
        for piece in getattr(probe, "geoms", [probe]):
            # A line that misses the area or grazes it at a point leaves no piece to fly.
            if piece.geom_type != "LineString" or piece.is_empty or piece.length <= 0.0:
                continue
            if piece.length >= minimum_length_m:
                lines.append(LineString(piece.coords))
    return lines
