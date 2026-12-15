"""Statistics of structural orientations: planes as poles, lines and strikes.

Directions are unit vectors in (east, north, up). A line points down and is given by its trend
(degrees clockwise from grid north) and plunge (degrees below horizontal); a plane by its dip
direction and dip, and its pole is the line normal to it, trending opposite the dip direction
and plunging 90 degrees less than the plane dips. Poles and lines are axes: a vector and its
reverse are the same direction, so every statistic here is written for axial data.

- The orientation tensor of N unit vectors, T = sum(v v^T) / N, gives eigenvalues
  S1 >= S2 >= S3 and their eigenvectors (Scheidegger 1965; Woodcock 1977). Woodcock's shape
  K = ln(S1/S2) / ln(S2/S3) tells clusters (K > 1) from girdles (K < 1), and C = ln(S1/S3)
  their strength.
- Bingham's (1974) test asks whether the axes could be uniform: S = 15 N / 2 * sum((S_i - 1/3)^2)
  is chi-squared with five degrees of freedom under uniformity (Mardia and Jupp 2000,
  Directional Statistics, section 10.7.1). :func:`shape` names a distribution a cluster or a
  girdle only where the test rejects uniformity, and names it by Woodcock's K.
- Axes of several sets are separated by k-means on the sphere for axes (the crisp form of
  Hammah and Curran 1998, International Journal of Rock Mechanics and Mining Sciences 35,
  889-905): each axis joins the set whose centre it lies nearest, 1 - (v . c)^2, and each centre
  is the principal eigenvector of its set. The number of sets is the one whose mean silhouette
  (Rousseeuw 1987, Journal of Computational and Applied Mathematics 20, 53-65), on the acute
  angle between axes, is highest.
- The Fisher (1953) mean of a cluster is the resultant of its vectors, each first turned into
  the hemisphere of the principal eigenvector so that an axis near the horizontal is not split
  between opposite rims. Its concentration k = (N - 1) / (N - R) and its cone of confidence
  alpha95 = arccos(1 - (N - R) / R * ((1 / p) ** (1 / (N - 1)) - 1)), p = 0.05, follow Fisher,
  Lewis and Embleton (1987).
- The poles of folded bedding or foliation lie on a great circle, the pi-girdle, whose pole is
  the fold axis: the eigenvector of the smallest eigenvalue (Ramsay 1967; Woodcock 1977). Its
  uncertainty is found by resampling the poles with replacement: the cone holding the stated
  share of the resampled axes and the spread of their plunges and trends. An axis is
  undetermined (:func:`fold_axis_doubt`) where its two smallest eigenvalues are equal (one plane
  repeated fits every axis perpendicular to its pole), where the poles cluster more than they
  girdle (K > 1) or where its cone is wider than 45 degrees: a cone that wide holds two axes at right angles to
  each other, so it cannot tell the axis from one across it.
- Kamb (1959) contouring counts the poles within a cone around every node of a net, the cone
  sized so that a uniform distribution of the same N would give three standard deviations,
  and reports the count in standard deviations of that uniform count.
- Strikes and trends of lines are axial angles on 0-180 degrees: their mean is taken on doubled
  angles, and a rose diagram counts them in bins of that half circle. Azimuths that cancel on
  doubled angles (equal lengths at right angles) have no mean.

The net is the lower-hemisphere equal-area (Lambert, Schmidt) projection of unit radius: a line
plunging p lies sqrt(2) sin((90 - p) / 2) from the centre in its trend's direction.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

__all__ = [
    "AXIS_CONE_LIMIT_DEG",
    "EXACT_TIE",
    "AxialSets",
    "FoldAxis",
    "Mean",
    "Shape",
    "axial_histogram",
    "axial_mean",
    "axial_mean_of_doubled",
    "axial_sets",
    "bingham_uniformity",
    "fisher_mean",
    "fold_axis",
    "fold_axis_doubt",
    "great_circle",
    "kamb_density",
    "line_from_vector",
    "line_vectors",
    "net_lines",
    "net_positions",
    "orientation_tensor",
    "pole_vectors",
    "shape",
    "signed_axial_difference",
]

#: The widest cone of a fitted fold axis that still determines it: a cone of 45 degrees about an
#: axis holds axes 90 degrees apart, so a wider one cannot tell the axis from one across it.
AXIS_CONE_LIMIT_DEG = 45.0

#: Two eigenvalues of an orientation tensor (which sum to one) are equal where they differ by
#: no more than this, and a doubled-angle resultant (at most one) has cancelled where it is no
#: longer. Both are the floating-point resolution of sums of unit vectors, far below any
#: difference a measurement can make, not statistical thresholds: they catch exact ties only.
EXACT_TIE = 1e-9


def line_vectors(trend, plunge) -> np.ndarray:
    """Unit vectors (east, north, up) of lines plunging ``plunge`` towards ``trend``."""

    trend = np.radians(np.asarray(trend, float))
    plunge = np.radians(np.asarray(plunge, float))
    return np.column_stack(
        (np.sin(trend) * np.cos(plunge), np.cos(trend) * np.cos(plunge), -np.sin(plunge))
    )


def pole_vectors(dip_direction, dip) -> np.ndarray:
    """Unit vectors of the poles to planes dipping ``dip`` towards ``dip_direction``."""

    return line_vectors(
        (np.asarray(dip_direction, float) + 180.0) % 360.0, 90.0 - np.asarray(dip, float)
    )


def line_from_vector(vector) -> tuple[float, float]:
    """The trend and plunge of the axis along ``vector``, turned into the lower hemisphere."""

    x, y, z = (float(value) for value in vector)
    # A horizontal axis is given the trend of its eastern end (0-180 degrees), as a strike is.
    if z > 0 or (z == 0 and (x < 0 or (x == 0 and y < 0))):
        x, y, z = -x, -y, -z
    norm = math.sqrt(x * x + y * y + z * z) or 1.0
    # abs: the axis is already turned down, and a horizontal one would otherwise read -0.
    plunge = abs(math.degrees(math.asin(max(-1.0, min(1.0, -z / norm)))))
    return math.degrees(math.atan2(x, y)) % 360.0, plunge


def plane_from_pole(vector) -> tuple[float, float]:
    """The dip direction and dip of the plane whose pole is ``vector``."""

    trend, plunge = line_from_vector(vector)
    return (trend + 180.0) % 360.0, 90.0 - plunge


def orientation_tensor(vectors) -> tuple[np.ndarray, np.ndarray]:
    """Eigenvalues (descending, summing to one) and eigenvectors (columns, in the same order)
    of the orientation tensor of ``vectors``."""

    v = np.asarray(vectors, float).reshape(-1, 3)
    values, columns = np.linalg.eigh(v.T @ v / len(v))
    order = np.argsort(values)[::-1]
    return np.clip(values[order], 0.0, None), columns[:, order]


def _woodcock(values: np.ndarray) -> tuple[float, float]:
    """Woodcock's shape K and strength C; NaN where an eigenvalue is zero."""

    s1, s2, s3 = (float(value) for value in values)
    if min(s1, s2, s3) <= 0:
        return math.nan, math.nan
    lower = math.log(s2 / s3)
    return (math.log(s1 / s2) / lower if lower > 0 else math.inf), math.log(s1 / s3)


def bingham_uniformity(vectors) -> tuple[float, float]:
    """Bingham's statistic of ``vectors`` and its chance were the axes uniform (see the module);
    NaN for fewer than two."""

    from scipy.stats import chi2

    v = np.asarray(vectors, float).reshape(-1, 3)
    if len(v) < 2:
        return math.nan, math.nan
    values, _ = orientation_tensor(v)
    statistic = 7.5 * len(v) * float(((values - 1.0 / 3.0) ** 2).sum())
    return statistic, float(chi2.sf(statistic, 5))


#: The forms :func:`shape` names.
CLUSTER, GIRDLE, UNIFORM, TOO_FEW = "cluster", "girdle", "uniform", "too few"


@dataclass(frozen=True)
class Shape:
    """The form of a distribution of axes: :data:`CLUSTER`, :data:`GIRDLE`, :data:`UNIFORM`
    where Bingham's test does not reject uniformity at ``p``, or :data:`TOO_FEW` below
    ``minimum`` axes. Few axes always look like a girdle: two lie on one great circle and three
    nearly so, so their smallest eigenvalue is near zero and K near zero whatever the planes.
    With the form the eigenvalues, the trend and plunge of each eigenvector (principal first),
    Woodcock's K and C and Bingham's statistic and its chance."""

    count: int
    form: str
    eigenvalues: tuple[float, float, float]
    axes: tuple[tuple[float, float], tuple[float, float], tuple[float, float]]
    shape_k: float
    strength_c: float
    bingham: float
    bingham_p: float


def shape(vectors, *, p: float = 0.05, minimum: int = 5) -> Shape:
    v = np.asarray(vectors, float).reshape(-1, 3)
    if not len(v):
        raise ValueError("a shape needs at least one direction")
    values, columns = orientation_tensor(v)
    shape_k, strength = _woodcock(values)
    statistic, chance = bingham_uniformity(v)
    if len(v) < max(minimum, 3):
        form = TOO_FEW
    elif not chance < p:
        form = UNIFORM
    else:
        # One pole repeated is a perfect cluster: its two smaller eigenvalues are both zero, so
        # Woodcock's K is 0/0, not a girdle's small K.
        cluster = shape_k > 1.0 or float(values[1] - values[2]) <= EXACT_TIE
        form = CLUSTER if cluster else GIRDLE
    axes = (
        line_from_vector(columns[:, 0]),
        line_from_vector(columns[:, 1]),
        line_from_vector(columns[:, 2]),
    )
    return Shape(
        len(v), form, (float(values[0]), float(values[1]), float(values[2])),
        axes, shape_k, strength, statistic, chance,
    )  # fmt: skip


@dataclass(frozen=True)
class AxialSets:
    """Axes separated into sets: each axis's set (0 the largest), each set's centre (a unit
    vector), the mean silhouette of the sets chosen and the mean silhouette of every number of
    sets tried."""

    labels: np.ndarray
    centres: np.ndarray
    silhouette: float
    tried: dict[int, float]


def _acute_angles(v: np.ndarray) -> np.ndarray:
    return np.degrees(np.arccos(np.clip(np.abs(v @ v.T), 0.0, 1.0)))


def _silhouette(distances: np.ndarray, labels: np.ndarray) -> float:
    """The mean silhouette of ``labels`` over the distance matrix; an axis alone in its set
    scores zero (Rousseeuw 1987)."""

    scores = np.zeros(len(labels))
    sets = np.unique(labels)
    for i, own in enumerate(labels):
        mates = (labels == own) & (np.arange(len(labels)) != i)
        if not mates.any():
            continue
        within = distances[i, mates].mean()
        nearest = min(distances[i, labels == other].mean() for other in sets if other != own)
        widest = max(within, nearest)
        scores[i] = (nearest - within) / widest if widest > 0 else 0.0
    return float(scores.mean())


def _kmeans(v: np.ndarray, count: int, rng, iterations: int = 100):
    """One k-means of axes from a k-means++ start (Arthur and Vassilvitskii 2007): its labels,
    centres and summed distance."""

    centres = [v[rng.integers(len(v))]]
    while len(centres) < count:
        nearest = (1.0 - (v @ np.array(centres).T) ** 2).min(axis=1).clip(0.0, None)
        total = nearest.sum()
        chosen = rng.choice(len(v), p=nearest / total) if total > 0 else rng.integers(len(v))
        centres.append(v[chosen])
    centre = np.array(centres)
    labels = np.full(len(v), -1)
    for _ in range(iterations):
        new = np.argmax((v @ centre.T) ** 2, axis=1)
        if (new == labels).all():
            break
        labels = new
        for k in range(count):
            if (labels == k).any():
                centre[k] = orientation_tensor(v[labels == k])[1][:, 0]
    return labels, centre, float((1.0 - (v @ centre.T) ** 2).min(axis=1).sum())


def axial_sets(
    vectors, *, most: int, smallest: int, silhouette: float, seed: int, restarts: int = 20
) -> AxialSets | None:
    """The sets of ``vectors`` (see the module), two to ``most`` of them, each of at least
    ``smallest`` axes; None where no number of sets reaches a mean silhouette of
    ``silhouette``. Each number of sets keeps the best of ``restarts`` starts drawn by a
    generator seeded with ``seed``."""

    v = np.asarray(vectors, float).reshape(-1, 3)
    distances = _acute_angles(v)
    rng = np.random.default_rng(seed)
    tried: dict[int, float] = {}
    found: dict[int, tuple[np.ndarray, np.ndarray]] = {}
    for count in range(2, min(most, len(v) // max(smallest, 1)) + 1):
        best = min((_kmeans(v, count, rng) for _ in range(restarts)), key=lambda run: run[2])
        labels, centres = best[0], best[1]
        sizes = np.bincount(labels, minlength=count)
        if sizes.min() < smallest:
            continue
        tried[count] = _silhouette(distances, labels)
        found[count] = (labels, centres)
    if not tried or max(tried.values()) < silhouette:
        return None
    count = max(tried, key=lambda k: tried[k])
    labels, centres = found[count]
    order = np.argsort(-np.bincount(labels, minlength=count), kind="stable")
    rank = np.empty(count, int)
    rank[order] = np.arange(count)
    return AxialSets(rank[labels], centres[order], tried[count], tried)


@dataclass(frozen=True)
class Mean:
    """A Fisher mean axis: its trend and plunge, the resultant length R of the N vectors, the
    concentration k and the 95% cone of confidence (degrees), the orientation tensor's
    eigenvalues and Woodcock's K and C. k and alpha95 are None where N is too small for them."""

    count: int
    trend: float
    plunge: float
    resultant: float
    k: float | None
    alpha95: float | None
    eigenvalues: tuple[float, float, float]
    shape_k: float
    strength_c: float


def fisher_mean(vectors, *, p: float = 0.05) -> Mean:
    v = np.asarray(vectors, float).reshape(-1, 3)
    count = len(v)
    if not count:
        raise ValueError("a mean needs at least one direction")
    values, columns = orientation_tensor(v)
    principal = columns[:, 0]
    aligned = np.where((v @ principal < 0)[:, None], -v, v)
    total = aligned.sum(axis=0)
    resultant = float(np.linalg.norm(total))
    trend, plunge = line_from_vector(total / resultant if resultant > 0 else principal)
    k = alpha95 = None
    if count >= 2 and resultant < count:
        k = (count - 1) / (count - resultant)
        argument = 1.0 - (count - resultant) / resultant * ((1.0 / p) ** (1.0 / (count - 1)) - 1.0)
        alpha95 = math.degrees(math.acos(argument)) if argument >= -1.0 else None
    shape, strength = _woodcock(values)
    return Mean(
        count, trend, plunge, resultant, k, alpha95,
        (float(values[0]), float(values[1]), float(values[2])), shape, strength,
    )  # fmt: skip


@dataclass(frozen=True)
class FoldAxis:
    """The pole of the best-fit great circle through ``count`` poles: its trend and plunge,
    the cone (degrees) holding ``confidence`` of the resampled axes, the ranges of their trends
    and plunges, the girdle plane (dip direction and dip) and Woodcock's K of the poles."""

    count: int
    trend: float
    plunge: float
    cone: float
    trend_range: tuple[float, float]
    plunge_range: tuple[float, float]
    girdle_dip_direction: float
    girdle_dip: float
    eigenvalues: tuple[float, float, float]
    shape_k: float
    samples: int
    confidence: float


def fold_axis(poles, *, samples: int, confidence: float, seed: int) -> FoldAxis:
    """The pi-axis of ``poles`` with its resampled uncertainty (``samples`` resamplings drawn
    by a generator seeded with ``seed``)."""

    v = np.asarray(poles, float).reshape(-1, 3)
    if len(v) < 3:
        raise ValueError("a fold axis needs at least three poles")
    values, columns = orientation_tensor(v)
    axis = columns[:, 2]
    trend, plunge = line_from_vector(axis)
    rng = np.random.default_rng(seed)
    angles, trends, plunges = [], [], []
    for _ in range(samples):
        _, sampled = orientation_tensor(v[rng.integers(0, len(v), len(v))])
        other = sampled[:, 2]
        angles.append(math.degrees(math.acos(min(1.0, abs(float(other @ axis))))))
        t, q = line_from_vector(other)
        trends.append((t - trend + 180.0) % 360.0 - 180.0)
        plunges.append(q)
    tail = (1.0 - confidence) / 2.0 * 100.0
    low, high = np.percentile(trends, (tail, 100.0 - tail)) if samples else (0.0, 0.0)
    plunge_low, plunge_high = (
        np.percentile(plunges, (tail, 100.0 - tail)) if samples else (plunge, plunge)
    )
    girdle_direction, girdle_dip = plane_from_pole(axis)
    return FoldAxis(
        count=len(v),
        trend=trend,
        plunge=plunge,
        cone=float(np.percentile(angles, confidence * 100.0)) if samples else math.nan,
        trend_range=((trend + float(low)) % 360.0, (trend + float(high)) % 360.0),
        plunge_range=(float(plunge_low), float(plunge_high)),
        girdle_dip_direction=girdle_direction,
        girdle_dip=girdle_dip,
        eigenvalues=(float(values[0]), float(values[1]), float(values[2])),
        shape_k=_woodcock(values)[0],
        samples=samples,
        confidence=confidence,
    )


def fold_axis_doubt(axis: FoldAxis, *, cone_limit_deg: float = AXIS_CONE_LIMIT_DEG) -> str:
    """Why ``axis`` is undetermined (see the module), or empty where it is determined."""

    if axis.eigenvalues[0] - axis.eigenvalues[2] <= EXACT_TIE:
        return "the poles fit every axis equally (all three eigenvalues are equal), so they determine none"
    if axis.eigenvalues[1] - axis.eigenvalues[2] <= EXACT_TIE:
        # Parallel planes constrain their pole, and every axis perpendicular to it fits them
        # equally: the eigenvector picked is set by rounding, and resampling the same planes
        # repeats that pick, so a narrow cone here is no precision at all.
        return (
            "the poles fit every axis perpendicular to their mean equally (the two smallest "
            "eigenvalues are equal, as for one plane repeated), so they determine none"
        )
    if math.isfinite(axis.shape_k) and axis.shape_k > 1.0:
        return f"the poles cluster more than they girdle (K {axis.shape_k:.2f} > 1)"
    if math.isfinite(axis.cone) and axis.cone > cone_limit_deg:
        return (
            f"its cone of {axis.cone:.0f} degrees is wider than {cone_limit_deg:g}, so it "
            "holds axes at right angles to each other"
        )
    return ""


def net_positions(trend, plunge) -> tuple[np.ndarray, np.ndarray]:
    """(x east, y north) of lines on the unit lower-hemisphere equal-area net."""

    radius = np.sqrt(2.0) * np.sin(np.radians(90.0 - np.asarray(plunge, float)) / 2.0)
    angle = np.radians(np.asarray(trend, float))
    return radius * np.sin(angle), radius * np.cos(angle)


def net_lines(x, y) -> tuple[np.ndarray, np.ndarray]:
    """The trend and plunge of the lines at net positions ``x``, ``y`` (radius at most one)."""

    x = np.asarray(x, float)
    y = np.asarray(y, float)
    radius = np.clip(np.hypot(x, y), 0.0, 1.0)
    from_vertical = 2.0 * np.degrees(np.arcsin(radius / np.sqrt(2.0)))
    return np.degrees(np.arctan2(x, y)) % 360.0, 90.0 - from_vertical


def great_circle(dip_direction: float, dip: float, points: int = 91) -> np.ndarray:
    """Unit vectors along the lower half of a plane, strike end to strike end."""

    direction = math.radians(dip_direction)
    strike = np.array([math.sin(direction - math.pi / 2), math.cos(direction - math.pi / 2), 0.0])
    down = line_vectors(dip_direction, dip)[0]
    angles = np.linspace(0.0, math.pi, points)
    return np.outer(np.cos(angles), strike) + np.outer(np.sin(angles), down)


def kamb_density(vectors, *, sigma: float = 3.0, nodes: int = 61):
    """Kamb contouring of axial ``vectors`` on a ``nodes`` x ``nodes`` grid over the net.

    Returns the grid's x and y (net coordinates, each -1 to 1), the density in standard
    deviations of the uniform count (NaN outside the net), and the counting cone's half angle in
    degrees. A uniform distribution reads ``sigma`` everywhere.
    """

    v = np.asarray(vectors, float).reshape(-1, 3)
    count = len(v)
    axis = np.linspace(-1.0, 1.0, nodes)
    x, y = np.meshgrid(axis, axis)
    inside = np.hypot(x, y) <= 1.0
    density = np.full(x.shape, np.nan)
    if not count:
        return x, y, density, math.nan
    area = sigma**2 / (count + sigma**2)
    cosine = 1.0 - area
    deviation = math.sqrt(count * area * (1.0 - area))
    trend, plunge = net_lines(x[inside], y[inside])
    centres = line_vectors(trend, plunge)
    counts = (np.abs(centres @ v.T) >= cosine).sum(axis=1)
    density[inside] = counts / deviation
    return x, y, density, math.degrees(math.acos(cosine))


def signed_axial_difference(azimuth, reference) -> np.ndarray:
    """``azimuth`` less ``reference`` as axes, -90 to 90 degrees, positive clockwise."""

    return (np.asarray(azimuth, float) - float(reference) + 90.0) % 180.0 - 90.0


#: Where :func:`axial_mean_of_doubled` takes its angle from: the weighted mean vector (the sums
#: over the total weight) or the weighted sums themselves. The two are the same angle up to one
#: rounding of the last bit. The structural statistics took it from the means and the survey
#: lines, the heading compensation, the flight axis and the table's line axes from the sums
#: before they shared this function, and each keeps its own so that no recorded number moves;
#: taking every one from the sums would move about one value in eight in its last bit (audit
#: finding GEO-08), a change of rounding for the owner to approve.
ANGLE_FROM = ("means", "sums")


def axial_mean(azimuths, weights=None, *, angle_from: str = "means") -> tuple[float, float]:
    """The mean of axial azimuths (0-180) and its mean resultant length (0-1), on doubled
    angles; ``weights`` (lengths, say) weight each azimuth. Where the azimuths cancel (equal
    lengths at right angles, say: a resultant no longer than :data:`EXACT_TIE`) they have no
    mean, and the mean is NaN rather than the angle rounding would give."""

    return axial_mean_of_doubled(
        np.radians(2.0 * np.asarray(azimuths, float)), weights, angle_from=angle_from
    )


def axial_mean_of_doubled(
    doubled, weights=None, *, angle_from: str = "means"
) -> tuple[float, float]:
    """:func:`axial_mean` of axes given as their doubled angles in radians, for a caller that
    measured its directions in radians: the mean in degrees (0-180) and the mean resultant
    length; NaN without weight or where the directions cancel."""

    if angle_from not in ANGLE_FROM:
        raise ValueError(f"angle_from is one of {ANGLE_FROM}, not {angle_from!r}")
    doubled = np.asarray(doubled, float)
    weight = np.ones_like(doubled) if weights is None else np.asarray(weights, float)
    total = float(weight.sum())
    if not doubled.size or total <= 0:
        return math.nan, math.nan
    east_sum = float((weight * np.sin(doubled)).sum())
    north_sum = float((weight * np.cos(doubled)).sum())
    east, north = east_sum / total, north_sum / total
    resultant = math.hypot(east, north)
    if resultant <= EXACT_TIE:
        return math.nan, resultant
    angle = math.atan2(east, north) if angle_from == "means" else math.atan2(east_sum, north_sum)
    return (math.degrees(angle) / 2.0) % 180.0, resultant


def axial_histogram(azimuths, weights=None, *, bin_deg: float) -> tuple[np.ndarray, np.ndarray]:
    """The left edges of ``bin_deg`` bins over 0-180 degrees and the weight of the axial
    azimuths in each."""

    if bin_deg <= 0 or 180.0 % bin_deg:
        raise ValueError("rose bins must divide 180 degrees")
    edges = np.arange(0.0, 180.0, bin_deg)
    azimuth = np.asarray(azimuths, float) % 180.0
    weight = np.ones_like(azimuth) if weights is None else np.asarray(weights, float)
    index = np.minimum((azimuth // bin_deg).astype(int), len(edges) - 1)
    return edges, np.bincount(index, weights=weight, minlength=len(edges)).astype(float)
