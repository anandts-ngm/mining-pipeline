"""First-pass lineament extraction from multi-azimuth hillshades (deterministic CV).

Canny edge detection on each azimuth hillshade, a consensus stack across *independent*
illumination axes (an edge must appear under >= 2 of them — single-axis edges are mostly
illumination artefacts), then a probabilistic Hough transform to straight segments,
georeferenced via the raster transform and filtered by length.

Independence is the load-bearing word. Hillshades lit from opposite azimuths are one
computation with the sign flipped: a slope break is bright-then-dark under 135 and
dark-then-bright under 315, and an edge detector finds it in both. Counting those as two
confirmations satisfies the consensus rule without meeting it, so azimuths are folded modulo
180 into illumination *families* and corroboration must come from a genuinely different look
direction. See :func:`illumination_family`.

**Every output is a MACHINE DRAFT of an interpretive product** — the parameters are
deterministic, but "is this line a fault or a road?" is geology. Outputs are stamped
"Machine draft — requires geologist review" and must never feed scoring without that review.
scikit-image is an optional ``[dem]``-extra dependency; callers degrade gracefully (skip with
a note) when :class:`LineamentError` is raised.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from importlib import import_module
from numbers import Integral
from pathlib import Path
from typing import cast

import numpy as np

DRAFT_VALIDATION = "Machine draft — requires geologist review"
DRAFT_LIMITATION = (
    "Automated edge/Hough extraction; may include roads/rivers/artefacts — not a structural "
    "interpretation until reviewed; never ore proof"
)


class LineamentError(RuntimeError):
    """Raised when lineament extraction cannot run (scikit-image missing, bad inputs)."""


@dataclass(frozen=True)
class LineamentParams:
    canny_sigma: float = 2.0
    min_family_support: int = 2  # edge must appear under >= this many independent look directions
    edge_tolerance_px: int = 1
    hough_threshold: int = 10
    hough_line_length_px: int = 40  # ~500 m at 12.5 m pixels
    hough_line_gap_px: int = 3
    min_length_m: float = 500.0
    hough_seed: int = 0

    def __post_init__(self) -> None:
        if (
            isinstance(self.hough_seed, bool)
            or not isinstance(self.hough_seed, Integral)
            or self.hough_seed < 0
        ):
            raise ValueError("Hough seed must be a non-negative integer")


_AZIMUTH_IN_NAME = re.compile(
    r"(?:az|azimuth)[_-]?(\d{1,3})|_(\d{1,3})deg|hillshade_(\d{3})", re.IGNORECASE
)


def illumination_family(path: Path) -> str:
    """The independent illumination axis a hillshade belongs to.

    Azimuths 180 degrees apart light the same slope break from opposite sides and are not
    independent evidence of it, so they fold to one family. A filename carrying no recognisable
    azimuth is treated as its own family: unknown provenance must not silently merge with
    another raster's evidence, and the conservative direction here is to keep them separate.
    """

    match = _AZIMUTH_IN_NAME.search(path.stem)
    if match is None:
        return f"file:{path.stem}"
    azimuth = int(match.group(1) or match.group(2) or match.group(3))
    return f"axis:{azimuth % 180:03d}"


def azimuth_difference(first: float, second: float) -> float:
    """Smallest angle between two undirected azimuths, in degrees.

    A lineament has an orientation but no direction of travel, so 010 and 170 differ by 20
    degrees rather than 160.
    """

    delta = abs(first - second) % 180.0
    return min(delta, 180.0 - delta)


def _consensus_support(
    hillshade_paths: list[Path],
    *,
    canny_sigma: float,
    min_family_support: int,
    edge_tolerance_px: int,
):
    """Spatially tolerant count of illumination axes that saw an edge.

    Edges accumulate per illumination *family* rather than per file, so two reciprocal azimuths
    contribute one mask between them. Canny traces the same break on slightly different pixels as
    illumination moves, so each mask receives a small pixel tolerance before axes are compared.
    """

    try:
        canny = import_module("skimage.feature").canny
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise LineamentError("scikit-image not installed (pip install scikit-image)") from exc

    import rasterio
    from affine import Affine

    from mining_pipeline.core.terrain.dem import neighborhood_support

    if len(hillshade_paths) < 2:
        raise LineamentError(f"need >= 2 azimuth hillshades, got {len(hillshade_paths)}")
    if edge_tolerance_px < 0:
        raise LineamentError("edge_tolerance_px must be non-negative")
    if not np.isfinite(canny_sigma) or canny_sigma < 0:
        raise LineamentError("canny_sigma must be finite and non-negative")

    # Canny uses a Gaussian truncated at four sigma, a 3x3 Sobel gradient,
    # then adjacent-pixel non-maximum suppression. All need observed support.
    support_radius = int(4.0 * canny_sigma + 0.5) + 2

    family_edges: dict[str, np.ndarray] = {}
    transform: Affine | None = None
    crs = None
    shape: tuple[int, int] | None = None
    for path in sorted(hillshade_paths):
        with rasterio.open(path) as ds:
            band = np.ma.masked_invalid(ds.read(1, masked=True).astype("float32"))
            arr = band.filled(0)
            if transform is None:
                transform, crs, shape = ds.transform, ds.crs, arr.shape
            elif arr.shape != shape:
                raise LineamentError(f"hillshade grids differ: {path.name} is {arr.shape}")
        valid = ~np.ma.getmaskarray(band)
        eligible = neighborhood_support(valid, support_radius)
        lo, hi = np.percentile(arr[valid], (2, 98)) if valid.any() else (0.0, 0.0)
        norm = np.clip((arr - lo) / max(hi - lo, 1e-6), 0.0, 1.0)
        # Equal thresholds expose Canny's weak/strong candidates through its public
        # API. Restrict support before hysteresis, so an unsupported strong edge
        # cannot activate a distant weak chain. Filtering still uses observed data.
        edges = (
            canny(norm, sigma=canny_sigma, mask=valid, low_threshold=0.1, high_threshold=0.1)
            & eligible
        )
        if edges.any():
            from scipy.ndimage import label

            strong = (
                canny(norm, sigma=canny_sigma, mask=valid, low_threshold=0.2, high_threshold=0.2)
                & edges
            )
            labels, count = label(edges, structure=np.ones((3, 3), dtype=bool))
            supported = np.zeros(count + 1, dtype=bool)
            supported[np.unique(labels[strong])] = True
            edges = supported[labels]
        if edge_tolerance_px:
            from scipy.ndimage import maximum_filter

            edges = maximum_filter(
                edges,
                size=2 * edge_tolerance_px + 1,
                mode="constant",
                cval=False,
            )
            edges[~eligible] = False
        family = illumination_family(path)
        previous = family_edges.get(family)
        family_edges[family] = edges if previous is None else (previous | edges)

    if len(family_edges) < min_family_support:
        raise LineamentError(
            f"need >= {min_family_support} independent illumination axes, got "
            f"{len(family_edges)} from {len(hillshade_paths)} hillshade(s): "
            f"{sorted(family_edges)}"
        )

    assert transform is not None
    support = np.zeros(next(iter(family_edges.values())).shape, dtype="uint8")
    for mask in family_edges.values():
        support += mask.astype("uint8")
    return support, transform, crs, family_edges


def extract_lineaments(hillshade_paths: list[Path], *, params: LineamentParams = LineamentParams()):
    """Draft lineament segments from >= 2 co-registered azimuth hillshades.

    Returns a GeoDataFrame of LineStrings (length_m, azimuth_deg, n_azimuths + draft stamps)
    in the hillshades' CRS.
    """
    try:
        probabilistic_hough_line = import_module("skimage.transform").probabilistic_hough_line
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise LineamentError("scikit-image not installed (pip install scikit-image)") from exc

    import geopandas as gpd
    from shapely.geometry import LineString

    support, transform, crs, family_edges = _consensus_support(
        hillshade_paths,
        canny_sigma=params.canny_sigma,
        min_family_support=params.min_family_support,
        edge_tolerance_px=params.edge_tolerance_px,
    )
    consensus = support >= params.min_family_support
    segments = probabilistic_hough_line(
        consensus,
        threshold=params.hough_threshold,
        line_length=params.hough_line_length_px,
        line_gap=params.hough_line_gap_px,
        rng=int(params.hough_seed),
    )

    draw_line = import_module("skimage.draw").line

    records: list[dict[str, object]] = []
    geoms = []
    for (c0, r0), (c1, r1) in segments:
        x0, y0 = cast(tuple[float, float], transform * (c0 + 0.5, r0 + 0.5))
        x1, y1 = cast(tuple[float, float], transform * (c1 + 0.5, r1 + 0.5))
        line = LineString([(x0, y0), (x1, y1)])
        if line.length < params.min_length_m:
            continue
        azimuth = (math.degrees(math.atan2(x1 - x0, y1 - y0))) % 180.0
        # How many independent looks actually saw *this* segment, sampled along it. The median
        # rather than the maximum: one strongly-lit pixel should not speak for the whole line.
        rows, cols = draw_line(int(r0), int(c0), int(r1), int(c1))
        families_here = int(np.median(support[rows, cols]))
        records.append(
            {
                "length_m": round(line.length, 1),
                "azimuth_deg": round(azimuth, 1),
                # Breadth of the input, then the support this segment earned from it. The second
                # is the honest number: the first is identical for every row.
                "n_azimuths": int(len(hillshade_paths)),
                "n_illumination_axes": int(len(family_edges)),
                "evidence_axes": families_here,
                "hough_seed": int(params.hough_seed),
                "validation_status": DRAFT_VALIDATION,
                "limitation": DRAFT_LIMITATION,
                "source": "multi-azimuth hillshade Canny+Hough (deterministic first pass)",
            }
        )
        geoms.append(line)
    return gpd.GeoDataFrame(records, geometry=geoms, crs=crs)  # ty: ignore[no-matching-overload]


@dataclass(frozen=True)
class CurvilinearParams:
    """Settings for tracing lineaments as polylines rather than straight segments."""

    canny_sigma: float = 2.0
    min_family_support: int = 2
    #: Canny moves a slope-break edge slightly as illumination changes; compare axes within this
    #: small pixel radius rather than demanding an identical raster cell.
    edge_tolerance_px: int = 1
    #: Skeleton fragments shorter than this are detector noise, not structure.
    min_length_m: float = 500.0
    #: Douglas-Peucker tolerance. Large enough to drop the pixel staircase, small enough to keep
    #: the curvature that distinguishes a fault trace from a straight-line fit to one.
    simplify_tolerance_m: float = 30.0
    #: Connected consensus blobs smaller than this never become a line.
    min_blob_px: int = 24


def _drop_small_blobs(mask: np.ndarray, min_px: int) -> np.ndarray:
    """Remove connected components below ``min_px`` pixels.

    Written out rather than calling ``skimage.morphology.remove_small_objects``: that function's
    threshold parameter is mid-deprecation and its replacement inverts the boundary condition,
    so the same call means different things on different supported scikit-image versions. The
    minimum blob size decides what counts as structure, and it should not drift with a library
    upgrade.
    """

    from scipy.ndimage import label

    labelled, count = label(mask, structure=np.ones((3, 3), dtype=np.uint8))
    if count == 0:
        return mask
    sizes = np.bincount(labelled.ravel())
    keep = sizes >= min_px
    keep[0] = False  # background
    return keep[labelled]


def _skeleton_polylines(skeleton: np.ndarray) -> list[list[tuple[int, int]]]:
    """Walk a one-pixel-wide skeleton into ordered pixel chains.

    Junction pixels are removed first, which splits the skeleton where three or more arms meet.
    What remains is a set of simple chains, each traced from one end to the other. Cutting at
    junctions is deliberate: a branch point is where two structures cross or a trace forks, and
    merging them into one polyline would invent a feature that runs through both.
    """

    from scipy.ndimage import convolve, find_objects, label

    if not skeleton.any():
        return []
    filled = skeleton.astype(np.uint8)
    neighbours = convolve(filled, np.ones((3, 3), dtype=np.uint8), mode="constant") - filled
    chains = skeleton & (neighbours < 3)
    labelled, count = label(chains, structure=np.ones((3, 3), dtype=np.uint8))

    # ``find_objects`` returns each component's bounding box in one pass. Comparing the whole
    # labelled array against each label in turn instead - the obvious way to write this - costs
    # one full scan per component, which is invisible on a 12.5 m regional grid and quadratic on
    # a drone one: at 223 megapixels and tens of thousands of chains it never finishes.
    boxes = find_objects(labelled)

    polylines: list[list[tuple[int, int]]] = []
    for index, box in enumerate(boxes, start=1):
        if box is None:
            continue
        row0, col0 = box[0].start, box[1].start
        local = np.argwhere(labelled[box] == index)
        if len(local) < 2:
            continue
        pixels = {(int(r) + row0, int(c) + col0) for r, c in local}
        adjacency = {
            pixel: [
                (pixel[0] + dr, pixel[1] + dc)
                for dr in (-1, 0, 1)
                for dc in (-1, 0, 1)
                if (dr or dc) and (pixel[0] + dr, pixel[1] + dc) in pixels
            ]
            for pixel in pixels
        }
        # Start from an end. A closed loop has none, so any pixel will do.
        ends = [pixel for pixel, linked in adjacency.items() if len(linked) == 1]
        start = min(ends) if ends else min(pixels)
        ordered = [start]
        seen = {start}
        current = start
        while True:
            step = next((nxt for nxt in adjacency[current] if nxt not in seen), None)
            if step is None:
                break
            ordered.append(step)
            seen.add(step)
            current = step
        if len(ordered) >= 2:
            polylines.append(ordered)
    return polylines


def extract_curvilinear_lineaments(
    hillshade_paths: list[Path],
    *,
    params: CurvilinearParams = CurvilinearParams(),
):
    """Trace lineaments as polylines that follow the terrain rather than straight segments.

    A Hough transform answers "where are the straight lines", which is the wrong question for
    structure: a fault trace bends, and Hough either fragments it into a dozen chords or misses
    it. The consensus edges are skeletonised to one-pixel width and walked into polylines
    instead, so a curving feature is recorded once, with its shape.

    ``sinuosity`` — traced length over end-to-end distance — is carried through because it is
    what separates the two things this detector cannot tell apart on its own: a drainage line
    wanders, a fault trace tends straighter. It is a reviewing aid, not a classification.

    Every output is a MACHINE DRAFT, identically to :func:`extract_lineaments`.
    """

    try:
        morphology = import_module("skimage.morphology")
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise LineamentError("scikit-image not installed (pip install scikit-image)") from exc

    import geopandas as gpd
    from shapely.geometry import LineString

    support, transform, crs, family_edges = _consensus_support(
        hillshade_paths,
        canny_sigma=params.canny_sigma,
        min_family_support=params.min_family_support,
        edge_tolerance_px=params.edge_tolerance_px,
    )
    consensus = support >= params.min_family_support
    if params.min_blob_px > 0:
        consensus = _drop_small_blobs(consensus, params.min_blob_px)
    skeleton = morphology.skeletonize(consensus)

    pixel_m = abs(float(transform.a))
    records: list[dict[str, object]] = []
    geoms = []
    for chain in _skeleton_polylines(skeleton):
        points = [
            cast(tuple[float, float], transform * (column + 0.5, row + 0.5))
            for row, column in chain
        ]
        line = LineString(points)
        if line.length < params.min_length_m:
            continue
        simplified = line.simplify(params.simplify_tolerance_m)
        if simplified.length < params.min_length_m:
            continue
        start, end = simplified.coords[0], simplified.coords[-1]
        span = math.dist(start, end)
        azimuth = math.degrees(math.atan2(end[0] - start[0], end[1] - start[1])) % 180.0
        rows = np.array([row for row, _ in chain])
        columns = np.array([column for _, column in chain])
        records.append(
            {
                "length_m": round(simplified.length, 1),
                "straight_length_m": round(span, 1),
                # 1.0 is a perfectly straight trace; drainage typically runs well above it.
                "sinuosity": round(simplified.length / span, 3) if span > 0 else 0.0,
                "azimuth_deg": round(azimuth, 1),
                "vertex_count": len(simplified.coords),
                "n_illumination_axes": int(len(family_edges)),
                "evidence_axes": int(np.median(support[rows, columns])),
                "pixel_size_m": round(pixel_m, 3),
                "validation_status": DRAFT_VALIDATION,
                "limitation": DRAFT_LIMITATION,
                "source": "multi-azimuth hillshade Canny+skeleton trace (deterministic first pass)",
            }
        )
        geoms.append(simplified)
    return gpd.GeoDataFrame(records, geometry=geoms, crs=crs)  # ty: ignore[no-matching-overload]


#: Two candidate lineaments closer in orientation than this are usually one feature detected
#: twice, and their "crossing" is an artefact of that duplication rather than a structural node.
MIN_INTERSECTION_ANGLE_DEG = 25.0


def lineament_intersections(
    lines,
    *,
    min_angle_deg: float = MIN_INTERSECTION_ANGLE_DEG,
    tolerance_m: float = 0.0,
):
    """Points where two differently-oriented lineament candidates cross.

    An intersection of two structural trends is where the most information sits per metre walked:
    cross-cutting relationships establish relative age, and dilational jogs at intersections are
    a common host for mineralisation. That makes these the defensible machine-drafted field
    check points — their positions follow from the geometry rather than from a judgement about
    what the lines are.

    Near-parallel crossings are excluded. Two lines a few degrees apart are usually one feature
    the detector found twice, so recording where they touch would invent a node.
    """

    import geopandas as gpd
    from shapely.geometry import MultiPoint, Point

    columns = [
        "feature_id",
        "azimuth_a",
        "azimuth_b",
        "angle_deg",
        "evidence_axes_min",
        "separation_m",
        "match_tolerance_m",
        "validation_status",
        "limitation",
        "geometry",
    ]
    crs = getattr(lines, "crs", None)

    def _empty():
        return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {name: [] for name in columns}, geometry="geometry", crs=crs
        )

    if lines is None or len(lines) < 2:
        return _empty()
    if tolerance_m < 0:
        raise ValueError("tolerance_m must be non-negative")

    index = lines.sindex
    records: list[dict[str, object]] = []
    seen: set[tuple[int, int]] = set()
    for position in range(len(lines)):
        row = lines.iloc[position]
        query_geometry = row.geometry.buffer(tolerance_m) if tolerance_m else row.geometry
        for neighbour in index.query(query_geometry, predicate="intersects"):
            neighbour = int(neighbour)
            if neighbour == position:
                continue
            pair = (min(position, neighbour), max(position, neighbour))
            if pair in seen:
                continue
            seen.add(pair)
            other = lines.iloc[neighbour]
            angle = azimuth_difference(float(row["azimuth_deg"]), float(other["azimuth_deg"]))
            if angle < min_angle_deg:
                continue
            crossing = row.geometry.intersection(other.geometry)
            separation = 0.0
            if crossing.is_empty:
                if tolerance_m == 0:
                    continue
                from shapely.geometry import LineString
                from shapely.ops import nearest_points

                on_first, on_second = nearest_points(row.geometry, other.geometry)
                separation = float(on_first.distance(on_second))
                if separation > tolerance_m:
                    continue
                points = [LineString((on_first, on_second)).interpolate(0.5, normalized=True)]
            else:
                points = list(crossing.geoms) if isinstance(crossing, MultiPoint) else [crossing]
            for point in points:
                node = point if isinstance(point, Point) else point.centroid
                records.append(
                    {
                        "azimuth_a": round(float(row["azimuth_deg"]), 1),
                        "azimuth_b": round(float(other["azimuth_deg"]), 1),
                        "angle_deg": round(angle, 1),
                        # An intersection is only as corroborated as its weaker line.
                        "evidence_axes_min": int(
                            min(row.get("evidence_axes", 0), other.get("evidence_axes", 0))
                        ),
                        "separation_m": round(separation, 3),
                        "match_tolerance_m": round(tolerance_m, 3),
                        "validation_status": DRAFT_VALIDATION,
                        "limitation": (
                            "Crossing or resolution-tolerant junction of two machine-drafted "
                            "lineament candidates; neither line is mapped structure until reviewed"
                        ),
                        "geometry": node,
                    }
                )
    if not records:
        return _empty()
    # Widest crossings first: a near-orthogonal intersection of two trends is the most
    # informative place to stand, and a reviewer working down the list should start there.
    ordered = sorted(records, key=lambda item: -float(str(item["angle_deg"])))
    for order, record in enumerate(ordered, start=1):
        record["feature_id"] = f"INT-{order:04d}"
    return gpd.GeoDataFrame(records, geometry="geometry", crs=crs).reindex(columns=columns)  # ty: ignore[no-matching-overload]
