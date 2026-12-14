"""Geometry of an interpreted geophysical body: what an inversion can be asked for, and what not.

A 3-D inversion gives every cell a position, a size and a physical property, so a group of
cells picked out by a threshold has a measurable centroid, extent, orientation and volume.
Those are the numbers a drill-target table is made of, and they are computable to arbitrary
precision - which is exactly the trap. The precision belongs to the arithmetic, not to the
ground:

* **The body has no edge.** An inversion returns a smooth field, not a contact. Which cells
  are "the body" is a threshold somebody chose, and every dimension below moves when that
  choice moves. So each quantity is reported with the band it spans across a bracketing pair
  of thresholds, and that band - not the central value - is the honest answer.
* **Magnetic depth is not unique.** Static potential-field data contain no inherent depth
  resolution: substantially different depth distributions reproduce the same observations
  (UBC-GIF). Depth weighting stops everything piling up at the surface; it does not make
  depth known. DC/IP depth is constrained by electrode geometry, which is a real if
  imperfect constraint. The two are not the same kind of estimate and are not labelled
  the same way.
* **A 2.5-D section cannot be asked for 3-D geometry at all.** One line resolves position
  along itself, depth, apparent width in its own plane and apparent dip in that plane. Length,
  strike and volume require knowing what happens off the line, and one line does not. Those
  fields come back ``None`` with the reason attached rather than as a number nobody should use.
* **A magnetisation vector is not a geological dip.** MVI recovers the direction of
  magnetisation per cell; the body's attitude is a property of the *shape* of the recovered
  volume. This module derives attitude from the shape and never from the vector.

What is computed is therefore an interpreted inversion-body estimate. Every record says which
kind it is, on what threshold, over how much data-constrained ground, and within what band.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

import numpy as np

from mining_pipeline.core.datasets.scientific_contract import SpatialDeclaration
from mining_pipeline.core.model_support import doi_supported_fraction
from mining_pipeline.core.sensitivity_doi import MAGNETIC_DOI_THRESHOLD

__all__ = [
    "ELONGATED",
    "SHEET",
    "Orientation",
    "SectionTarget",
    "TargetOverlap",
    "VolumeTarget",
    "attitude_of",
    "cell_spans",
    "connected_bodies",
    "depth_record",
    "ip_line_relation",
    "label_regions",
    "line_attitude",
    "mean_thickness_across",
    "measure_body",
    "measure_section",
    "orientation_of",
    "overlaps_with_sections",
    "paint_section",
    "principal_frame",
    "section_regions",
    "section_targets",
    "threshold_extent_record",
    "volume_targets",
]

#: A span at least this many times the next shorter one makes a sheet (intermediate over
#: shortest) or a pipe (longest over intermediate): the inventory's classes
#: (``Orientation.shape_class``). Judgement: the least at which a body a few cells thick reads
#: as one; no published class sets it.
SHEET = 3.0
#: Zingg's (1935) class boundary, a ratio of two thirds between successive axes: a body whose
#: shortest span is at most two thirds of its intermediate is flattened, and one whose
#: intermediate is at most two thirds of its longest is elongated.
ELONGATED = 1.5

#: Why a magnetic depth is weaker than an electrical one, carried on every magnetic record so
#: a reader of one row does not have to have read the methodology.
MAGNETIC_DEPTH_CAVEAT = (
    "potential-field inversion: depth is non-unique, and depth weighting prevents surface "
    "accumulation without making depth unique (UBC-GIF); treat as an estimate, not a contact"
)
ELECTRICAL_DEPTH_CAVEAT = (
    "DC/IP inversion: depth is constrained by electrode geometry, though resolution still "
    "degrades downwards; treat as an estimate, not a contact"
)
#: The three things one line cannot see, named where a caller would otherwise expect a number.
SECTION_BLIND = (
    "a single 2.5-D line resolves nothing perpendicular to itself, so length, strike and "
    "volume are not estimable from it - they need a second line or a 3-D inversion"
)
#: What a depth to top is, carried on every record because the number reads like a contact depth.
DEPTH_TO_TOP_MEANING = (
    "Depth to top is where the smoothed model value first crosses the threshold below ground, "
    "not a lithological contact; a 0 m top means the body reaches the model's top cell, not "
    "that rock crops out."
)
#: Beyond this many electrode spacings from every measured line, a joint 3-D DC/IP model is
#: carried by its regularisation rather than by the readings; within it a line still senses the
#: ground beside it. Used with the array's own spacing, never as a fixed distance. Judgement:
#: three spacings is a round reach, not one taken from a published rule or a sensitivity model.
IP_LINE_REACH_SPACINGS = 3.0
#: The reach when no electrode spacing is recorded. Judgement: three spacings of a 50 m array,
#: taken as the typical one.
IP_LINE_REACH_FALLBACK_M = 150.0
#: A long axis this close to vertical has no trend: it points nowhere in plan. Judgement: half a
#: degree, well inside what the principal axes of 25 m cells resolve.
VERTICAL_PLUNGE_DEG = 89.5
#: A plane within this many degrees of horizontal has no strike and no dip direction, and one
#: within it of vertical dips to neither side: the horizontal or the vertical part of its normal
#: is then rounding, and rounding chose the bearing or the side (a level body of cells has an
#: exactly vertical normal, whose bearing came out 270 degrees, or anything when the body was
#: moved). A numerical tolerance, not a judgement of how level a plane may be and keep a strike:
#: an eigenvector's rounding is about 1e-12 radians for the bodies given a plane, far inside it.
LEVEL_TOLERANCE_DEG = 1e-6
#: A body whose volume grows at least this many times between its bracketing levels is not
#: separable at its threshold. Judgement: a tenfold growth is read as the body merging with
#: the ground around it, not as an uncertain edge; no published criterion sets the number.
THRESHOLD_VOLUME_RATIO_LIMIT = 10.0
#: How to read a body that is not separable at its threshold. Shared by each body's own warning
#: and the report's single statement covering every such body, so the two cannot drift apart.
THRESHOLD_EXTENT_READING = (
    "Its centroid and peak are still where the model puts them; its extent, and therefore its "
    "length, width, thickness and volume, should be read as unresolved rather than as a range."
)
THRESHOLD_EXTENT_WARNING = (
    "Not separable at this threshold. Across the bracketing levels this body's volume spans "
    "{ratio:,.0f}x, which means that at the looser level it merges with the ground around it. "
    + THRESHOLD_EXTENT_READING
)
#: Said of a body whose bracketing levels all coincide with its own level, where the models'
#: floor sets every one of them: nothing about its edge was tested, so neither a volume ratio
#: nor separability is stated.
NO_THRESHOLD_VARIATION = (
    "No meaningful threshold variation tested: every bracketing level coincides with the body's "
    "own level of {level:.5g}, so how its extent moves with the cutoff is unknown; it is "
    "neither shown separable nor stable at its threshold."
)
#: Said of a body found at its own level and absent at a bracketing level: it has no volume span
#: from one side of its edge to the other, and its size is known only where it is found.
THRESHOLD_ABSENT = (
    "Absent at {levels}: no region holds this body there, so its volume has no span across its "
    "edge and no ratio is given; its size at the levels where it is found is conditional on its "
    "being found."
)


@dataclass(frozen=True)
class Orientation:
    """A body's attitude, taken from the shape of the recovered volume.

    ``dip`` is the angle of the body's own plane from horizontal and ``dip_azimuth`` the
    compass bearing of its steepest descent; ``strike`` is the bearing at right angles to
    that, by the right-hand rule. The long axis is where the body is longest, which for a
    tabular body is along strike and for a pipe-like one is down plunge - the aspect ratios
    say which, so they travel with the angles. ``long_axis_azimuth_deg`` is its trend, the
    bearing of its lower end (:func:`line_attitude`): between 0 and 180 degrees for a level
    axis and NaN for a vertical one.
    """

    strike_deg: float | None
    dip_deg: float
    dip_azimuth_deg: float | None
    long_axis_azimuth_deg: float
    long_axis_plunge_deg: float
    length_to_width: float
    width_to_thickness: float
    basis: str = "geometric principal axes of the thresholded voxel set, volume-weighted"
    azimuth_reference: str = "coordinate north axis; no surveyed north reference is inferred"
    strike_status: str = "geometric plane bearing; geological strike requires independent support"

    def upward_normal(self) -> np.ndarray:
        """The plane's unit normal, pointing up; for a vertical plane the level normal on the
        right hand of its strike."""

        if self.strike_deg is None:
            return np.array((0.0, 0.0, 1.0))
        towards = self.strike_deg + 90.0 if self.dip_azimuth_deg is None else self.dip_azimuth_deg
        dip, azimuth = math.radians(self.dip_deg), math.radians(towards)
        return np.array(
            (math.sin(dip) * math.sin(azimuth), math.sin(dip) * math.cos(azimuth), math.cos(dip))
        )

    @property
    def shape_class(self) -> str:
        """Whether the attitude should be read as a plane, a line, or neither: a sheet or a rod
        where a span is at least :data:`SHEET` times the next shorter one."""

        if not math.isfinite(self.length_to_width) or not math.isfinite(self.width_to_thickness):
            return "indeterminate"
        if self.width_to_thickness >= SHEET:
            return "tabular (geometric plane orientation; geological support separate)"
        if self.length_to_width >= SHEET:
            return "rod-like (plunge meaningful, strike weak)"
        return "blob-like (no reliable attitude)"


@dataclass(frozen=True)
class VolumeTarget:
    """One interpreted body from a 3-D voxel model, with the band each number spans."""

    target_id: str
    source: str
    quantity: str
    unit: str
    dimensionality: str = "3-D voxel model"

    level: float = float("nan")
    level_basis: str = ""

    centroid_easting_m: float = float("nan")
    centroid_northing_m: float = float("nan")
    centroid_elevation_m: float = float("nan")
    peak_easting_m: float = float("nan")
    peak_northing_m: float = float("nan")
    peak_elevation_m: float = float("nan")

    ground_elevation_m: float = float("nan")
    elevation_top_m: float = float("nan")
    elevation_bottom_m: float = float("nan")
    depth_to_top_m: float = float("nan")
    depth_to_bottom_m: float = float("nan")

    length_m: float = float("nan")
    width_m: float = float("nan")
    geometric_minor_axis_extent_m: float = float("nan")
    true_thickness_m: float | None = None
    thickness_basis: str = "not estimable: no independent interpreted-plane support supplied"
    plane_fit_rms_m: float = float("nan")
    plane_fit_in_plane_rms_m: float = float("nan")
    plane_fit_status: str = "not assessed"
    vertical_extent_m: float = float("nan")
    volume_m3: float = float("nan")
    cell_count: int = 0

    orientation: Orientation | None = None

    value_max: float = float("nan")
    value_mean: float = float("nan")

    doi_constrained_fraction: float = float("nan")
    depth_caveat: str = ""
    #: Per-quantity ``(low, high)`` across the bracketing thresholds. The band is the estimate.
    bands: dict[str, tuple[float, float]] = field(default_factory=dict)
    band_basis: str = ""
    threshold_volume_ratio: float | None = None
    threshold_extent_status: str = "unassessed"
    threshold_extent_qualification: str = "not assessed: no bracketing threshold was supplied"
    #: Whether a decision product may use the body, judged from the source model's own fit and
    #: depth-of-investigation record; see :mod:`mining_pipeline.core.ip.model_support`.
    fit_status: str = ""
    doi_state: str = ""
    decision_use: str = ""
    decision_basis: str = ""
    acquisition_ids: tuple[str, ...] = ()
    geometry_basis: str = "summed regular-grid voxel volumes; volume-weighted voxel centroid"
    horizontal_crs: str | None = None
    vertical_datum: str | None = None
    ground_elevation_basis: str = "unavailable"
    depth_basis: str = "unavailable"
    depth_reference_status: str = "coordinate and vertical references not declared"
    terrain_supported_fraction: float = 0.0
    depth_to_top_easting_m: float = float("nan")
    depth_to_top_northing_m: float = float("nan")
    depth_to_top_elevation_m: float = float("nan")
    depth_to_top_ground_elevation_m: float = float("nan")
    depth_to_bottom_easting_m: float = float("nan")
    depth_to_bottom_northing_m: float = float("nan")
    depth_to_bottom_elevation_m: float = float("nan")
    depth_to_bottom_ground_elevation_m: float = float("nan")
    model_extent_status: str = "model boundary contact not assessed"
    base_status: str = "interpreted lower extent; geological base not independently resolved"
    depth_to_top_meaning: str = DEPTH_TO_TOP_MEANING
    #: For a joint 3-D IP body: ``on_line`` where a 2.5-D zone of the same readings agrees,
    #: ``beside_line`` within reach of a measured line with no agreeing zone, ``between_lines``
    #: beyond that reach, where the model is regularisation. Empty for magnetic bodies.
    ip_line_relation: str = ""
    ip_line_distance_m: float | None = None
    ip_line_relation_note: str = ""
    qualification: tuple[str, ...] = ()

    def band(self, name: str) -> tuple[float, float] | None:
        return self.bands.get(name)


@dataclass(frozen=True)
class SectionTarget:
    """One interpreted zone from a 2.5-D section, with the 3-D fields withheld.

    The withheld fields are not missing data. They are quantities a single line cannot
    estimate, and returning a number for them would be the most damaging thing this module
    could do - a volume off one section reads exactly like a volume off a 3-D inversion.
    """

    target_id: str
    source: str
    line_id: str
    quantity: str
    unit: str
    dimensionality: str = "2.5-D section (one vertical plane)"

    level: float = float("nan")
    level_basis: str = ""

    centroid_easting_m: float = float("nan")
    centroid_northing_m: float = float("nan")
    centroid_elevation_m: float = float("nan")
    along_from_m: float = float("nan")
    along_to_m: float = float("nan")

    ground_elevation_m: float = float("nan")
    elevation_top_m: float = float("nan")
    elevation_bottom_m: float = float("nan")
    depth_to_top_m: float = float("nan")
    depth_to_bottom_m: float = float("nan")

    apparent_width_m: float = float("nan")
    vertical_extent_m: float = float("nan")
    apparent_thickness_m: float = float("nan")
    apparent_dip_deg: float = float("nan")
    cross_section_area_m2: float = float("nan")
    cell_count: int = 0

    value_max: float = float("nan")
    value_mean: float = float("nan")
    resistivity_median_ohm_m: float = float("nan")

    doi_constrained_fraction: float = float("nan")
    depth_caveat: str = ELECTRICAL_DEPTH_CAVEAT
    not_estimable: tuple[str, ...] = ("length_m", "strike_deg", "volume_m3")
    not_estimable_reason: str = SECTION_BLIND
    bands: dict[str, tuple[float, float]] = field(default_factory=dict)
    band_basis: str = ""
    fit_status: str = ""
    doi_state: str = ""
    decision_use: str = ""
    decision_basis: str = ""
    acquisition_ids: tuple[str, ...] = ()
    geometry_basis: str = "summed painted section-cell areas; area-weighted section centroid"
    horizontal_crs: str | None = None
    vertical_datum: str | None = None
    ground_elevation_basis: str = "unavailable"
    depth_basis: str = "unavailable"
    depth_reference_status: str = "coordinate and vertical references not declared"
    terrain_supported_fraction: float = 0.0
    depth_to_top_easting_m: float = float("nan")
    depth_to_top_northing_m: float = float("nan")
    depth_to_top_elevation_m: float = float("nan")
    depth_to_top_ground_elevation_m: float = float("nan")
    depth_to_bottom_easting_m: float = float("nan")
    depth_to_bottom_northing_m: float = float("nan")
    depth_to_bottom_elevation_m: float = float("nan")
    depth_to_bottom_ground_elevation_m: float = float("nan")
    model_extent_status: str = "model boundary contact not assessed"
    base_status: str = "interpreted lower extent; geological base not independently resolved"
    depth_to_top_meaning: str = DEPTH_TO_TOP_MEANING


@dataclass(frozen=True)
class TargetOverlap:
    """Where a 3-D body and a 2.5-D zone describe the same ground.

    Reported as the part of the section that falls inside the body, never as a shared volume:
    the section has no width, so an intersection volume would be manufactured. The useful
    facts are that the line crosses the body at all, over what interval, at what depth, and
    how far the body's centre sits from the line that saw it.
    """

    volume_target_id: str
    section_target_id: str
    line_id: str
    shared_cells: int
    along_from_m: float
    along_to_m: float
    depth_from_m: float
    depth_to_m: float
    body_centroid_distance_to_line_m: float
    section_fraction_inside_body: float
    basis: str = (
        "section cells inside the body's voxel set; no shared volume is reported because a "
        "2.5-D section has no width to share"
    )
    volume_source: str = ""
    section_source: str = ""
    volume_fit_status: str = ""
    section_fit_status: str = ""
    volume_doi_state: str = ""
    section_doi_state: str = ""
    volume_decision_use: str = "not_assessed"
    section_decision_use: str = "not_assessed"
    volume_decision_basis: str = ""
    section_decision_basis: str = ""
    volume_acquisition_ids: tuple[str, ...] = ()
    section_acquisition_ids: tuple[str, ...] = ()
    acquisition_relationship: str = "not_assessed"
    qualified_shared_cells: int = 0
    independent_corroboration: bool = False
    decision_use: str = "not_assessed"
    decision_basis: str = "Source qualification and acquisition independence were not assessed."
    depth_basis: str = "local terrain/depth reference not assessed"


def _axis_centres(origin, cell: float, shape) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Cell-centre coordinates for a ``(nz, ny, nx)`` grid, in easting/northing/elevation."""

    nz, ny, nx = shape
    xs = origin[0] + (np.arange(nx) + 0.5) * cell
    ys = origin[1] + (np.arange(ny) + 0.5) * cell
    zs = origin[2] + (np.arange(nz) + 0.5) * cell
    return xs, ys, zs


def label_regions(grid: np.ndarray, level: float) -> tuple[np.ndarray, int]:
    """The connected regions of a volume or a section plane at or above ``level``: each cell's
    region number (0 below the level) and how many regions there are.

    Face connectivity, not corner: two lobes touching at one corner are not one body, and
    treating them as one would merge two targets into a single misleading volume.
    """

    from scipy import ndimage

    above = np.isfinite(grid) & (grid >= float(level))
    return ndimage.label(above, structure=ndimage.generate_binary_structure(grid.ndim, 1))


def connected_bodies(grid: np.ndarray, level: float, *, min_cells: int = 8) -> list[np.ndarray]:
    """Connected regions at or above ``level`` (:func:`label_regions`), largest first."""

    labels, count = label_regions(grid, level)
    sizes = np.bincount(labels.ravel(), minlength=count + 1)
    kept = [index for index in range(1, count + 1) if sizes[index] >= int(min_cells)]
    kept.sort(key=lambda index: -int(sizes[index]))
    return [labels == index for index in kept]


def principal_frame(
    points: np.ndarray, weights: np.ndarray | None = None
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Principal axes of a point set, longest first, with the extent along each.

    Returns ``(axes, extents, centroid)`` where ``axes[i]`` is a unit vector and ``extents[i]``
    the span of the points projected onto it. Weighting by cell volume keeps a body on an
    octree-derived grid from being pulled towards wherever the cells happen to be smallest.
    """

    cloud = np.asarray(points, dtype=float)
    if cloud.ndim != 2 or cloud.shape[1] != 3:
        raise ValueError("principal axes need an (n, 3) array of points")
    if len(cloud) == 0:
        raise ValueError("principal axes need at least one point")
    if not np.isfinite(cloud).all():
        raise ValueError("principal axes need finite point coordinates")
    mass = (
        np.ones(len(cloud))
        if weights is None
        else np.asarray(weights, dtype=float).reshape(len(cloud))
    )
    total = float(mass.sum())
    if not np.isfinite(mass).all() or (mass < 0).any() or not math.isfinite(total) or total <= 0:
        raise ValueError("principal axes need finite non-negative weights with positive total")
    centroid = (cloud * mass[:, None]).sum(axis=0) / total
    centred = cloud - centroid
    if len(cloud) == 1:
        return np.eye(3), np.zeros(3), centroid
    covariance = (centred * mass[:, None]).T @ centred / total
    values, vectors = np.linalg.eigh(covariance)
    order = np.argsort(-values)
    axes = vectors[:, order].T
    projected = centred @ axes.T
    extents = projected.max(axis=0) - projected.min(axis=0)
    return axes, extents, centroid


def cell_spans(extents, directions, cell: float) -> np.ndarray:
    """The span of a body of cubic cells of side ``cell`` along each of ``directions`` (unit
    vectors, one per row), whose cell centres extend ``extents`` along them: a direction that is
    not along a cell edge sees the projection of all three of a cell's edges, not one edge's
    length, so each extent is widened by that projection."""

    rows = np.atleast_2d(np.asarray(directions, dtype=float))
    return np.asarray(extents, dtype=float) + float(cell) * np.abs(rows).sum(axis=1)


def line_attitude(axis) -> tuple[float, float]:
    """The trend and plunge of a body's long axis, an axis that points both ways.

    The plunge is measured down from horizontal and the trend is the bearing of the end that
    goes down (``orientation_statistics.line_from_vector``), so a rod descending eastwards
    trends 090 whichever way its eigenvector happened to point. A level axis points down
    neither way and is given by its bearing between 0 and 180 degrees, as a strike is; an axis
    within half a degree of vertical (:data:`VERTICAL_PLUNGE_DEG`) points nowhere in plan and
    its trend is NaN.
    """

    from mining_pipeline.core.geology.orientation_statistics import line_from_vector

    trend, plunge = line_from_vector(axis)
    if plunge >= VERTICAL_PLUNGE_DEG:
        return float("nan"), plunge
    if round(plunge, 1) == 0:
        return trend % 180.0, plunge
    return trend, plunge


def attitude_of(normal) -> tuple[float | None, float, float | None]:
    """The strike (right-hand rule), dip and dip azimuth of the plane whose normal is
    ``normal``, pointing either way. A plane within :data:`LEVEL_TOLERANCE_DEG` of horizontal
    has neither a strike nor a dip azimuth (``None``, its dip 0), and one within it of vertical
    has no dip azimuth, its two sides being one plane, and strikes as a line, between 0 and
    180 degrees."""

    normal = np.asarray(normal, dtype=float)
    if normal[2] < 0:  # point the normal upwards so the dip azimuth is unambiguous
        normal = -normal
    # dip 0 is a horizontal sheet (normal straight up); dip 90 a vertical one.
    #
    # The upward normal leans *towards* the dip direction, not away from it, which is the easy
    # thing to get backwards and impossible to see in a plot. For dip d towards azimuth a, the
    # in-plane downhill unit vector is (cos d sin a, cos d cos a, -sin d) and the strike vector
    # (cos a, -sin a, 0); their cross product is (-sin d sin a, -sin d cos a, -cos d), so the
    # upward normal is (sin d sin a, sin d cos a, cos d) and its horizontal part bears on a.
    # A plane z = -x descends eastwards and has normal (1, 0, 1): east-leaning, dipping east.
    dip = math.degrees(math.acos(min(1.0, abs(float(normal[2])))))
    if dip < LEVEL_TOLERANCE_DEG:
        return None, 0.0, None
    dip_azimuth = math.degrees(math.atan2(float(normal[0]), float(normal[1]))) % 360.0
    strike = (dip_azimuth - 90.0) % 360.0
    if dip > 90.0 - LEVEL_TOLERANCE_DEG:
        return strike % 180.0, dip, None
    return strike, dip, dip_azimuth


def orientation_of(axes: np.ndarray, extents: np.ndarray, *, cell: float = 0.0) -> Orientation:
    """Strike, dip and plunge from a body's principal axes.

    The shortest axis is the normal to the body's own plane, so the dip follows from how far
    that normal has tilted off vertical, and the dip azimuth from where it points. The longest
    axis gives the plunge and its trend (:func:`line_attitude`). Both are properties of the recovered shape - for MVI this is
    emphatically not the magnetisation direction, which is a different thing entirely.
    """

    long_axis = np.asarray(axes[0], dtype=float)
    strike, dip, dip_azimuth = attitude_of(axes[2])
    trend, plunge = line_attitude(long_axis)
    spans = cell_spans(extents, axes, cell)
    return Orientation(
        strike_deg=strike,
        dip_deg=dip,
        dip_azimuth_deg=dip_azimuth,
        long_axis_azimuth_deg=trend,
        long_axis_plunge_deg=plunge,
        length_to_width=float(spans[0] / spans[1]) if spans[1] > 0 else float("inf"),
        width_to_thickness=float(spans[1] / spans[2]) if spans[2] > 0 else float("inf"),
        strike_status=(
            "undefined for a horizontal geometric plane"
            if strike is None
            else "geometric plane bearing with axial ambiguity; geological strike requires independent support"
        ),
    )


#: The footprints :func:`mean_thickness_across` can take a body's area on its plane by.
THICKNESS_FOOTPRINTS = ("centre squares", "projected cubes")


def mean_thickness_across(
    points: np.ndarray, normal: np.ndarray, cell: float, *, footprint: str = "centre squares"
) -> float:
    """Mean thickness of a voxel body across a plane: its volume over its area on the plane.

    By default (``centre squares``, the method of record) the cell centres are projected onto
    the plane and counted in squares one cell wide, so the area is the body's shadow on its own
    plane. Dividing the volume by it gives the mean distance through the body along ``normal``.
    The extent along the normal would instead be set by the single thickest place, which for a
    curved or irregular sheet is several times its typical thickness.

    A cube's shadow on a plane it does not lie square to is a hexagon wider than a square (of
    area ``|n|_1`` cell squared), and squares fixed to the plane's axes through the origin catch
    the centres differently as the cells move, so the default thickness of a unit cube under an
    oblique plane is 1 where it is ``1/sqrt(3)``, and a sheet's changes when it is moved (audit
    finding GEO-01). ``projected cubes`` takes the area as the union of the cubes' own shadows,
    which is exact and does not move with the cells; it is a numerical-method change, off until
    the owner approves it.
    """

    if footprint not in THICKNESS_FOOTPRINTS:
        raise ValueError(f"no thickness footprint {footprint!r}: one of {THICKNESS_FOOTPRINTS}")
    cloud = np.asarray(points, dtype=float)
    unit = np.asarray(normal, dtype=float)
    unit = unit / np.linalg.norm(unit)
    helper = np.array([1.0, 0.0, 0.0]) if abs(unit[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
    first = np.cross(unit, helper)
    first /= np.linalg.norm(first)
    second = np.cross(unit, first)
    if footprint == "projected cubes":
        return _projected_cube_thickness(cloud, np.vstack((first, second)), float(cell))
    squares = np.floor(np.column_stack((cloud @ first, cloud @ second)) / float(cell))
    occupied = len(np.unique(squares, axis=0))
    return float(len(cloud) * cell / occupied) if occupied else float("nan")


def _projected_cube_thickness(cloud: np.ndarray, plane: np.ndarray, cell: float) -> float:
    """The volume of the cubes of side ``cell`` centred at ``cloud`` over the area of the union
    of their shadows on the plane spanned by the two rows of ``plane``. Every cube casts the
    same shadow, the convex hull of its eight corners' projections, so one is drawn and moved to
    each centre, taken from the cloud's mean so that far coordinates lose no precision."""

    import itertools

    import shapely

    if not len(cloud):
        return float("nan")
    corners = np.array(list(itertools.product((-0.5, 0.5), repeat=3))) * cell @ plane.T
    hull = shapely.convex_hull(shapely.multipoints(corners))
    outline = np.asarray(shapely.get_coordinates(hull.exterior))
    centres = (cloud - cloud.mean(axis=0)) @ plane.T
    shadows = shapely.polygons(outline[None, :, :] + centres[:, None, :])
    area = float(shapely.union_all(shadows).area)
    return float(len(cloud) * cell**3 / area) if area > 0 else float("nan")


def depth_record(
    points: np.ndarray,
    cell: float,
    *,
    depths: np.ndarray | None,
    terrain_of: Callable | None,
    weighting: str,
    reference_problem: str | None = None,
) -> dict:
    """Depth extrema paired with their own XY, using centre-supported local terrain."""

    result = {
        "ground_elevation_m": float("nan"),
        "ground_elevation_basis": "unavailable",
        "depth_to_top_m": float("nan"),
        "depth_to_bottom_m": float("nan"),
        "depth_basis": "unavailable: no complete local terrain or model-relative depth support",
        "terrain_supported_fraction": 0.0,
        **{
            f"depth_to_{face}_{axis}_m": float("nan")
            for face in ("top", "bottom")
            for axis in ("easting", "northing", "elevation", "ground_elevation")
        },
    }
    local_ground = None
    if depths is not None:
        local_ground = points[:, 2] + np.asarray(depths, dtype=float)
        basis = "model cell-centre elevation plus recorded cell-centre depth"
    elif terrain_of is not None:
        if reference_problem:
            result["depth_basis"] = f"unavailable: {reference_problem}"
            result["depth_reference_status"] = reference_problem
            return result
        local_ground = np.asarray(terrain_of(points[:, 0], points[:, 1]), dtype=float)
        local_ground = np.broadcast_to(local_ground, (len(points),)).copy()
        basis = "terrain sampled at each body-cell XY; local top/bottom voxel faces"
    else:
        return result
    supported = np.isfinite(local_ground) & np.isfinite(points[:, 2])
    result["terrain_supported_fraction"] = float(np.count_nonzero(supported) / len(points))
    if not supported.all():
        result["depth_basis"] = "unavailable: local terrain/depth support is incomplete"
        return result
    # Ground is a declared summary, not a fictitious surface paired with global Z extrema.
    result["ground_elevation_m"] = float(np.mean(local_ground))
    result["ground_elevation_basis"] = f"{weighting}-weighted mean of local ground at cell XY"
    result["depth_basis"] = (
        f"body-wide local depth extrema; {basis}; surface-reaching top clamped to zero"
    )
    for face, sign, select in (("top", 1, np.argmin), ("bottom", -1, np.argmax)):
        face_elevation = points[:, 2] + sign * cell / 2.0
        local_depth = local_ground - face_elevation
        index = int(select(local_depth))
        result[f"depth_to_{face}_m"] = max(0.0, float(local_depth[index]))
        result[f"depth_to_{face}_ground_elevation_m"] = float(local_ground[index])
        for axis, value in zip(
            ("easting", "northing", "elevation"),
            (*points[index, :2], face_elevation[index]),
            strict=True,
        ):
            result[f"depth_to_{face}_{axis}_m"] = float(value)
    return result


def _spatial_fields(spatial: SpatialDeclaration | None) -> dict:
    if spatial is None:
        return {}
    for unit in (spatial.horizontal_unit, spatial.vertical_unit):
        if unit is not None and unit not in {"m", "metre", "meter", "metres", "meters"}:
            raise ValueError("target geometry requires coordinates and cell dimensions in metres")
    crs = spatial.processing_crs or spatial.source_crs
    if crs is not None:
        from pyproj import CRS

        declared_crs = CRS.from_user_input(crs)
        if not declared_crs.is_projected or any(
            axis.unit_conversion_factor != 1.0 for axis in declared_crs.axis_info[:2]
        ):
            raise ValueError("target geometry requires a projected CRS with metre axes")
    return {
        "horizontal_crs": crs,
        "vertical_datum": spatial.processing_vertical_datum or spatial.source_vertical_datum,
        "depth_reference_status": (
            "caller-declared model/terrain coordinate reference; datum compatibility required"
            if spatial.processing_vertical_datum or spatial.source_vertical_datum
            else "model-relative depths; vertical datum not declared"
        ),
    }


def _extent_status(mask: np.ndarray, axis_names: Sequence[str]) -> dict[str, str]:
    contacts = [
        f"{axis}_{side}"
        for index, axis in enumerate(axis_names)
        for side, edge in (("min", 0), ("max", -1))
        if np.take(mask, edge, axis=index).any()
    ]
    return {
        "model_extent_status": (
            f"truncated or touching evaluated-grid boundary: {', '.join(contacts)}"
            if contacts
            else "no contact with evaluated-grid outer boundary; support-mask clipping not assessed"
        ),
        "base_status": (
            "unresolved: extracted body reaches the evaluated-grid lower boundary"
            if "elevation_min" in contacts
            else "interpreted lower extent; geological base not independently resolved"
        ),
    }


def _terrain_reference_problem(
    spatial: SpatialDeclaration | None, terrain_spatial: SpatialDeclaration | None
) -> str | None:
    if spatial is None or terrain_spatial is None:
        return None
    _spatial_fields(terrain_spatial)
    model_crs = spatial.processing_crs or spatial.source_crs
    terrain_crs = terrain_spatial.processing_crs or terrain_spatial.source_crs
    if model_crs and terrain_crs:
        from pyproj import CRS

        if not CRS.from_user_input(model_crs).equals(CRS.from_user_input(terrain_crs)):
            return (
                "model and terrain horizontal references differ; reproject before depth calculation"
            )
    model_datum = spatial.processing_vertical_datum or spatial.source_vertical_datum
    terrain_datum = (
        terrain_spatial.processing_vertical_datum or terrain_spatial.source_vertical_datum
    )
    if model_datum and terrain_datum and model_datum.casefold() != terrain_datum.casefold():
        return "model and terrain vertical datums differ; transform before depth calculation"
    return None


def measure_body(
    mask: np.ndarray,
    grid: np.ndarray,
    *,
    origin,
    cell: float,
    terrain_of: Callable | None,
    doi: np.ndarray | None,
    doi_threshold: float,
    depth_below_surface: np.ndarray | None = None,
    interpreted_plane_normal: np.ndarray | None = None,
    interpreted_plane_basis: str = "",
    terrain_reference_problem: str | None = None,
) -> dict:
    """Every geometric quantity for one connected body, on one threshold."""

    xs, ys, zs = _axis_centres(origin, cell, grid.shape)
    iz, iy, ix = np.nonzero(mask)
    points = np.column_stack((xs[ix], ys[iy], zs[iz]))
    values = np.asarray(grid, dtype=float)[iz, iy, ix]
    volumes = np.full(len(points), cell**3)
    axes, extents, centroid = principal_frame(points, weights=volumes)
    orientation = orientation_of(axes, extents, cell=cell)
    spans = cell_spans(extents, axes, cell)
    projected = (points - centroid) @ axes.T
    rms = np.sqrt(np.average(projected**2, axis=0, weights=volumes))
    planar = orientation.shape_class.startswith("tabular") and rms[1] > 0 and rms[1] >= 3 * rms[2]
    true_thickness = None
    thickness_basis = "not estimable: no independent interpreted-plane support supplied; PCA minor-axis extent is geometric"
    if interpreted_plane_normal is not None:
        normal = interpreted_plane_normal
        normal_residual = float(
            np.sqrt(np.average(((points - centroid) @ normal) ** 2, weights=volumes))
        )
        if planar and rms[1] >= 3 * normal_residual:
            normal_projection = points @ normal
            true_thickness = float(np.ptp(normal_projection) + cell * np.abs(normal).sum())
            thickness_basis = f"true interpreted thickness normal to independently supported plane: {interpreted_plane_basis}; thresholded voxel envelope, not a measured geological contact"
        else:
            thickness_basis = f"not estimable: segmented shape does not support the supplied plane; {interpreted_plane_basis}"

    top = float(points[:, 2].max()) + cell / 2.0
    bottom = float(points[:, 2].min()) - cell / 2.0
    peak = int(np.argmax(values))

    depths = (
        np.asarray(depth_below_surface, dtype=float)[iz, iy, ix]
        if depth_below_surface is not None
        else None
    )
    depth_geometry = depth_record(
        points,
        cell,
        depths=depths,
        terrain_of=terrain_of,
        weighting="volume",
        reference_problem=terrain_reference_problem,
    )

    constrained = float("nan")
    if doi is not None:
        constrained = doi_supported_fraction(
            np.asarray(doi, dtype=float)[iz, iy, ix], doi_threshold
        )

    return {
        "centroid_easting_m": float(centroid[0]),
        "centroid_northing_m": float(centroid[1]),
        "centroid_elevation_m": float(centroid[2]),
        "peak_easting_m": float(points[peak, 0]),
        "peak_northing_m": float(points[peak, 1]),
        "peak_elevation_m": float(points[peak, 2]),
        "elevation_top_m": top,
        "elevation_bottom_m": bottom,
        **depth_geometry,
        "length_m": float(spans[0]),
        "width_m": float(spans[1]),
        "geometric_minor_axis_extent_m": float(spans[2]),
        "true_thickness_m": true_thickness,
        "thickness_basis": thickness_basis,
        "plane_fit_rms_m": float(rms[2]),
        "plane_fit_in_plane_rms_m": float(rms[1]),
        "plane_fit_status": "tabular geometric fit; geological support remains separate"
        if planar
        else "non-tabular or degenerate geometric fit",
        "vertical_extent_m": top - bottom,
        "volume_m3": float(volumes.sum()),
        "cell_count": int(mask.sum()),
        "orientation": orientation,
        "value_max": float(np.nanmax(values)),
        "value_mean": float(np.nanmean(values)),
        "doi_constrained_fraction": constrained,
        **_extent_status(mask, ("elevation", "northing", "easting")),
    }


#: The quantities whose threshold sensitivity is worth carrying. Depth and volume move most,
#: and those are the two a drill plan is costed on.
_BANDED = (
    "depth_to_top_m",
    "depth_to_bottom_m",
    "length_m",
    "width_m",
    "geometric_minor_axis_extent_m",
    "true_thickness_m",
    "vertical_extent_m",
    "volume_m3",
)


#: The section equivalents. Length, strike and volume are absent because they are not
#: estimable from one line at any threshold, so a band for them would be a band on nothing.
_SECTION_BANDED = (
    "depth_to_top_m",
    "depth_to_bottom_m",
    "apparent_width_m",
    "apparent_thickness_m",
    "vertical_extent_m",
    "cross_section_area_m2",
)


def volume_targets(
    grid: np.ndarray,
    *,
    origin,
    cell: float,
    level: float,
    quantity: str,
    unit: str,
    source: str,
    level_basis: str,
    terrain_of: Callable | None = None,
    doi: np.ndarray | None = None,
    doi_threshold: float = MAGNETIC_DOI_THRESHOLD,
    depth_below_surface: np.ndarray | None = None,
    bracket: Sequence[float] = (),
    min_cells: int = 8,
    prefix: str = "T",
    depth_caveat: str | None = None,
    spatial: SpatialDeclaration | None = None,
    interpreted_plane_normal: Sequence[float] | None = None,
    interpreted_plane_basis: str = "",
    terrain_spatial: SpatialDeclaration | None = None,
) -> list[VolumeTarget]:
    """Interpreted bodies from a 3-D voxel model, each with its threshold-sensitivity band.

    ``bracket`` is the pair of thresholds either side of ``level`` that the band is measured
    across. Without it every number comes back as a point value, which is the one presentation
    this module exists to avoid - so a caller that has no defensible bracket should say so in
    ``level_basis`` rather than let the silence pass for confidence.

    One target is returned per connected body, in the order :func:`connected_bodies` produced
    them, so a caller that needs the voxel masks can pair the two lists positionally.

    Geometry uses the supplied regular-grid voxels, whose actual volume is ``cell**3``.
    If these were resampled from a variable-cell mesh, their summed volume and centroid are
    common-grid approximations, not exact statistics of the original mesh. PCA provides
    geometric axes; ``true_thickness_m`` additionally needs an independently supported
    ``interpreted_plane_normal`` and its recorded basis. Coordinate/datum declarations are
    preserved from ``spatial``; an absent declaration remains absent.
    """

    grid = np.asarray(grid, dtype=float)
    if grid.ndim != 3 or any(size == 0 for size in grid.shape):
        raise ValueError("volume targets require a non-empty three-dimensional grid")
    if not math.isfinite(cell) or cell <= 0:
        raise ValueError("volume targets require a finite positive cell size in metres")
    if np.asarray(origin).shape != (3,) or not np.isfinite(origin).all():
        raise ValueError("volume targets require a finite three-coordinate origin")
    for name, cube in (("depth_below_surface", depth_below_surface), ("doi", doi)):
        if cube is not None and np.asarray(cube).shape != grid.shape:
            raise ValueError(f"{name} must share the model grid shape")
    spatial_fields = _spatial_fields(spatial)
    terrain_reference_problem = _terrain_reference_problem(spatial, terrain_spatial)
    if depth_caveat is None:
        name = quantity.casefold()
        depth_caveat = (
            ELECTRICAL_DEPTH_CAVEAT
            if any(word in name for word in ("chargeability", "resistivity", "conductivity"))
            else MAGNETIC_DEPTH_CAVEAT
            if any(word in name for word in ("susceptibility", "magnetisation", "magnetization"))
            else "interpreted model extent: depth resolution and geological uniqueness are not established"
        )
    plane_normal = None
    if interpreted_plane_normal is not None:
        plane_normal = np.asarray(interpreted_plane_normal, dtype=float)
        if (
            plane_normal.shape != (3,)
            or not np.isfinite(plane_normal).all()
            or np.linalg.norm(plane_normal) == 0
        ):
            raise ValueError(
                "an interpreted plane requires a finite non-zero three-coordinate normal"
            )
        if not interpreted_plane_basis.strip():
            raise ValueError(
                "an interpreted plane requires its independent geological support basis"
            )
        plane_normal = plane_normal / np.max(np.abs(plane_normal))
        plane_normal = plane_normal / np.linalg.norm(plane_normal)
    bodies = connected_bodies(grid, level, min_cells=min_cells)
    if not bodies:
        return []
    brackets = [float(value) for value in bracket]
    # Each bracket level is labelled once, for every body: the regions of a level are the same
    # whichever body asks, and labelling a large grid is the slow step.
    labelled = [label_regions(grid, other)[0] for other in brackets]

    def measure(mask: np.ndarray) -> dict:
        return measure_body(
            mask,
            grid,
            origin=origin,
            cell=cell,
            terrain_of=terrain_of,
            doi=doi,
            doi_threshold=doi_threshold,
            depth_below_surface=depth_below_surface,
            interpreted_plane_normal=plane_normal,
            interpreted_plane_basis=interpreted_plane_basis,
            terrain_reference_problem=terrain_reference_problem,
        )

    targets: list[VolumeTarget] = []
    for rank, mask in enumerate(bodies, start=1):
        measured = measure(mask)
        bands: dict[str, tuple[float, float]] = {}
        gone: list[float] = []
        if brackets:
            # The same body at another threshold is whichever region still contains this
            # body's peak cell: regions split and merge as the level moves, and matching
            # by rank would silently compare one body against a different one.
            peak = _peak_cell(grid, origin, cell, measured)
            regions = [(labels, int(labels[peak])) for labels in labelled]
            alternates = [measure(labels == region) for labels, region in regions if region]
            gone = [
                other for other, (_, region) in zip(brackets, regions, strict=True) if not region
            ]
            for name in _BANDED:
                spread = [measured[name]] + [item[name] for item in alternates]
                finite = [value for value in spread if value is not None and math.isfinite(value)]
                if name == "true_thickness_m" and len(finite) != len(spread):
                    continue
                if finite:
                    bands[name] = (min(finite), max(finite))
        threshold_extent = threshold_extent_record(
            bands, levels=(float(level), *brackets), absent=gone
        )
        targets.append(
            VolumeTarget(
                target_id=f"{prefix}{rank:02d}",
                source=source,
                quantity=quantity,
                unit=unit,
                level=float(level),
                level_basis=level_basis,
                depth_caveat=depth_caveat,
                bands=bands,
                band_basis=(
                    f"span across thresholds {sorted({float(level), *brackets})} of "
                    f"{quantity}; the body boundary is the dominant uncertainty"
                    if brackets
                    else "not measured: no bracketing threshold was supplied"
                ),
                **threshold_extent,
                **(spatial_fields | measured),
            )
        )
    return targets


def threshold_extent_record(
    bands: dict[str, tuple[float, float]],
    *,
    levels: Sequence[float] | None = None,
    absent: Sequence[float] = (),
) -> dict[str, Any]:
    """Whether a body is separable at its threshold, from its volume span across the cutoffs.

    ``levels`` are the body's own level followed by its bracketing levels, and ``absent`` those
    of them at which the body is not found. Where every bracketing level coincides with its own
    (the floor setting them all), the bracket tested nothing: the status is ``not_tested`` and
    no ratio is given, since a ratio of one there says nothing of the body. Where it vanishes at
    a level, it has no span across its edge: ``disappears``, with no ratio and the level and its
    side named, and where it is found its volume growing past ``THRESHOLD_VOLUME_RATIO_LIMIT``
    said in words. Where the levels that moved all lie on one side of its own (some coinciding, or
    the floor lifting its own above both), the ratio covers that side, the status is
    ``one_sided`` and the qualification says which side was not tested.
    """

    volume = bands.get("volume_m3")
    if volume is None or not all(math.isfinite(value) for value in volume) or volume[0] <= 0:
        return {}
    moved: list[float] = []
    still: list[float] = []
    if levels is not None and len(levels) > 1:
        own = float(levels[0])
        for other in levels[1:]:
            same = math.isclose(float(other), own, rel_tol=1e-9, abs_tol=0.0)
            (still if same else moved).append(float(other))
        if not moved:
            return {
                "threshold_volume_ratio": None,
                "threshold_extent_status": "not_tested",
                "threshold_extent_qualification": NO_THRESHOLD_VARIATION.format(level=own),
            }
    own = float(levels[0]) if levels else None
    if absent:
        where = ", ".join(
            f"{float(value):.5g}"
            + ("" if own is None else f" ({'above' if value > own else 'below'} its own level)")
            for value in absent
        )
        found = volume[1] / volume[0]
        return {
            "threshold_volume_ratio": None,
            "threshold_extent_status": "disappears",
            "threshold_extent_qualification": THRESHOLD_ABSENT.format(levels=where)
            + (
                f" Where it is found its volume spans {found:,.0f}x, so at the looser level it "
                "merges with the ground around it."
                if found >= THRESHOLD_VOLUME_RATIO_LIMIT
                else ""
            ),
        }
    sides = {"above" if value > own else "below" for value in moved} if own is not None else set()
    one_sided = len(sides) == 1
    ratio = volume[1] / volume[0]
    unresolved = ratio >= THRESHOLD_VOLUME_RATIO_LIMIT
    qualification = (
        THRESHOLD_EXTENT_WARNING.format(ratio=ratio)
        if unresolved
        else (
            f"Across the bracketing levels its volume spans {ratio:,.2f}x, below the "
            "large-change criterion; this does not establish geological resolution."
        )
    )
    listed = ", ".join(f"{value:.5g}" for value in moved)
    if one_sided and still:
        qualification += (
            f" Only the level{'s' if len(moved) > 1 else ''} {listed} moved from the body's own; "
            f"{len(still)} bracketing level{'s' if len(still) > 1 else ''} coincide"
            f"{'' if len(still) > 1 else 's'} with it, so that side of its edge was not tested."
        )
    elif one_sided:
        (side,) = sides
        qualification += (
            f" The levels that moved, {listed}, all lie {side} its own level of {own:.5g}, so "
            f"its edge {'below' if side == 'above' else 'above'} it was not tested."
        )
    return {
        "threshold_volume_ratio": ratio,
        "threshold_extent_status": (
            "unresolved"
            if unresolved
            else "one_sided"
            if one_sided
            else "below_large_change_criterion"
        ),
        "threshold_extent_qualification": qualification,
    }


def _peak_cell(grid: np.ndarray, origin, cell: float, measured: dict) -> tuple[int, int, int]:
    """The grid index (z, y, x) of the cell that was this body's peak."""

    xs, ys, zs = _axis_centres(origin, cell, grid.shape)
    ix = int(np.argmin(np.abs(xs - measured["peak_easting_m"])))
    iy = int(np.argmin(np.abs(ys - measured["peak_northing_m"])))
    iz = int(np.argmin(np.abs(zs - measured["peak_elevation_m"])))
    return iz, iy, ix


def paint_section(frame, columns: Sequence[str]) -> tuple[dict, np.ndarray, np.ndarray, float]:
    """Paint a multi-resolution section onto a regular (elevation, along) lattice.

    A 2.5-D DC/IP mesh refines towards the electrodes, so its cells are 12.5, 25 and 50 m in
    the same file. Laying the rows out on a lattice of their distinct coordinate values leaves
    it four-fifths empty - here, 19% occupied - and connected-component labelling then shatters
    one chargeable zone into dozens of two-cell fragments. Painting each cell across the extent
    it actually occupies, coarse first so refinements overwrite, is the same discipline the
    octree gridding uses and it is what makes a zone a zone.
    """

    along = frame["along_m"].to_numpy(float)
    elevation = frame["elevation_m"].to_numpy(float)
    sizes = (
        frame["cell_m"].to_numpy(float) if "cell_m" in frame.columns else np.full(len(frame), 1.0)
    )
    cell = float(np.min(sizes))
    along_lo = float((along - sizes / 2.0).min())
    elevation_lo = float((elevation - sizes / 2.0).min())
    n_along = int(np.ceil(((along + sizes / 2.0).max() - along_lo) / cell))
    n_elevation = int(np.ceil(((elevation + sizes / 2.0).max() - elevation_lo) / cell))
    along_axis = along_lo + (np.arange(max(n_along, 1)) + 0.5) * cell
    elevation_axis = elevation_lo + (np.arange(max(n_elevation, 1)) + 0.5) * cell

    starts_j = np.floor((along - sizes / 2.0 - along_lo) / cell + 1e-6).astype(int)
    stops_j = np.ceil((along + sizes / 2.0 - along_lo) / cell - 1e-6).astype(int)
    starts_i = np.floor((elevation - sizes / 2.0 - elevation_lo) / cell + 1e-6).astype(int)
    stops_i = np.ceil((elevation + sizes / 2.0 - elevation_lo) / cell - 1e-6).astype(int)
    order = np.argsort(-sizes)  # coarse cells first, refinements land on top

    painted = {
        name: np.full((len(elevation_axis), len(along_axis)), np.nan)
        for name in columns
        if name in frame.columns
    }
    values = {name: frame[name].to_numpy(float) for name in painted}
    for index in order:
        i0, i1 = max(starts_i[index], 0), max(stops_i[index], starts_i[index] + 1)
        j0, j1 = max(starts_j[index], 0), max(stops_j[index], starts_j[index] + 1)
        for name, array in painted.items():
            if name == "depth_m":
                # Depth is attached to the native centre, not a scalar property that can
                # be copied to a different Z. Preserve local ground while refining it.
                ground = elevation[index] + values[name][index]
                array[i0:i1, j0:j1] = ground - elevation_axis[i0:i1, None]
            else:
                array[i0:i1, j0:j1] = values[name][index]
    return painted, along_axis, elevation_axis, cell


def section_regions(plane, level: float, min_cells: int):
    """Connected in-plane regions at or above ``level``, largest first. Edge connectivity."""

    return connected_bodies(np.asarray(plane), level, min_cells=min_cells)


def measure_section(
    mask: np.ndarray,
    painted: dict,
    along_axis: np.ndarray,
    elevation_axis: np.ndarray,
    cell: float,
    quantity: str,
    terrain_of: Callable | None,
    terrain_reference_problem: str | None = None,
) -> dict:
    rows, columns = np.nonzero(mask)
    along = along_axis[columns]
    elevation = elevation_axis[rows]
    values = painted[quantity][rows, columns]
    top = float(elevation.max()) + cell / 2.0
    bottom = float(elevation.min()) - cell / 2.0

    east = north = float("nan")
    if "easting" in painted and "northing" in painted:
        east = float(np.nanmean(painted["easting"][rows, columns]))
        north = float(np.nanmean(painted["northing"][rows, columns]))

    east_cells = (
        painted["easting"][rows, columns] if "easting" in painted else np.full(len(rows), np.nan)
    )
    north_cells = (
        painted["northing"][rows, columns] if "northing" in painted else np.full(len(rows), np.nan)
    )
    points = np.column_stack((east_cells, north_cells, elevation))
    depths = painted["depth_m"][rows, columns] if "depth_m" in painted else None
    depth_geometry = depth_record(
        points,
        cell,
        depths=depths,
        terrain_of=terrain_of if np.isfinite(points[:, :2]).all() else None,
        weighting="area",
        reference_problem=terrain_reference_problem,
    )

    # Apparent dip in the section plane only: the long principal axis of the (along,
    # elevation) cloud. Apparent because the plane need not be perpendicular to strike.
    cloud = np.column_stack((along, elevation, np.zeros(len(along))))
    axes, extents, _centroid = principal_frame(cloud)
    long_axis = axes[0]
    apparent_dip = abs(math.degrees(math.atan2(float(long_axis[1]), float(long_axis[0]))))
    if apparent_dip > 90.0:
        apparent_dip = 180.0 - apparent_dip

    return {
        "centroid_easting_m": east,
        "centroid_northing_m": north,
        "centroid_elevation_m": float(np.nanmean(elevation)),
        "along_from_m": float(along.min()) - cell / 2.0,
        "along_to_m": float(along.max()) + cell / 2.0,
        **depth_geometry,
        "elevation_top_m": top,
        "elevation_bottom_m": bottom,
        "apparent_width_m": float(along.max() - along.min()) + cell,
        "vertical_extent_m": top - bottom,
        "apparent_thickness_m": float(extents[1]) + cell * float(np.abs(axes[1, :2]).sum()),
        "apparent_dip_deg": apparent_dip,
        "cross_section_area_m2": float(mask.sum()) * cell**2,
        "cell_count": int(mask.sum()),
        "value_max": float(np.nanmax(values)),
        "value_mean": float(np.nanmean(values)),
        **_extent_status(mask, ("elevation", "along")),
    }


def section_targets(
    model,
    *,
    line_id: str,
    level: float,
    quantity: str,
    unit: str,
    source: str,
    level_basis: str,
    terrain_of: Callable | None = None,
    doi_threshold: float = MAGNETIC_DOI_THRESHOLD,
    bracket: Sequence[float] = (),
    min_area_m2: float = 2500.0,
    prefix: str = "S",
    spatial: SpatialDeclaration | None = None,
    terrain_spatial: SpatialDeclaration | None = None,
) -> list[SectionTarget]:
    """Interpreted zones from a 2.5-D inversion section, with the 3-D fields left unset.

    ``model`` is the inversion's own cell table: ``along_m``, ``elevation_m``, ``cell_m``,
    optionally ``easting``, ``northing``, ``depth_m``, ``doi_index`` and
    ``resistivity_ohm_m``. Connectivity is in the section plane, the only plane the data
    describe. ``min_area_m2`` is a floor in ground units rather than in cells, so refining
    the mesh does not silently change which zones are reported.
    """

    import pandas as pd

    spatial_fields = _spatial_fields(spatial)
    terrain_reference_problem = _terrain_reference_problem(spatial, terrain_spatial)
    frame = pd.DataFrame(model)
    if "doi_ip_index" in frame:
        frame = frame.copy()
        frame["doi_index"] = frame["doi_ip_index"]
    for column in ("along_m", "elevation_m", quantity):
        if column not in frame.columns:
            raise ValueError(f"{line_id}: the section model has no {column!r} column")
    finite = np.isfinite(frame[["along_m", "elevation_m"]].to_numpy(float)).all(axis=1)
    if "cell_m" in frame:
        sizes = frame["cell_m"].to_numpy(float)
        finite &= np.isfinite(sizes) & (sizes > 0)
    if "in_core" in frame:
        finite &= frame["in_core"].eq(True).fillna(False).to_numpy(dtype=bool)
    frame = frame[finite]
    if frame.empty:
        return []
    wanted = (quantity, "easting", "northing", "depth_m", "doi_index", "resistivity_ohm_m")
    painted, along_axis, elevation_axis, cell = paint_section(frame, wanted)
    min_cells = max(1, int(round(float(min_area_m2) / cell**2)))

    records: list[tuple[dict, dict]] = []
    for mask in section_regions(painted[quantity], float(level), min_cells):
        measured = measure_section(
            mask,
            painted,
            along_axis,
            elevation_axis,
            cell,
            quantity,
            terrain_of,
            terrain_reference_problem,
        )
        # The same zone at another threshold is whichever region still holds this zone's
        # strongest cell; matching by rank would compare one zone against a different one.
        peak = np.unravel_index(
            int(np.nanargmax(np.where(mask, painted[quantity], -np.inf))), mask.shape
        )
        alternates = []
        for other in bracket:
            for candidate in section_regions(painted[quantity], float(other), 1):
                if candidate[peak]:
                    alternates.append(
                        measure_section(
                            candidate,
                            painted,
                            along_axis,
                            elevation_axis,
                            cell,
                            quantity,
                            terrain_of,
                            terrain_reference_problem,
                        )
                    )
                    break
        bands: dict[str, tuple[float, float]] = {}
        for name in _SECTION_BANDED:
            spread = [measured[name]] + [item[name] for item in alternates]
            finite = [value for value in spread if math.isfinite(value)]
            if finite:
                bands[name] = (min(finite), max(finite))
        constrained = float("nan")
        if "doi_index" in painted:
            doi = painted["doi_index"][mask]
            if np.isfinite(doi).any() and math.isfinite(doi_threshold) and 0 < doi_threshold < 1:
                constrained = float(
                    np.count_nonzero((doi >= 0) & (doi <= doi_threshold)) / doi.size
                )
        resistivity = float("nan")
        if "resistivity_ohm_m" in painted:
            band = painted["resistivity_ohm_m"][mask]
            if np.isfinite(band).any():
                resistivity = float(np.nanmedian(band))
        records.append(
            (
                measured,
                {
                    "bands": bands,
                    "doi_constrained_fraction": constrained,
                    "resistivity_median_ohm_m": resistivity,
                },
            )
        )

    band_basis = (
        f"span across thresholds {sorted({float(level), *[float(v) for v in bracket]})} of "
        f"{quantity}; the zone boundary is the dominant uncertainty"
        if len(bracket)
        else "not measured: no bracketing threshold was supplied"
    )
    return [
        SectionTarget(
            target_id=f"{prefix}{rank:02d}",
            source=source,
            line_id=line_id,
            quantity=quantity,
            unit=unit,
            level=float(level),
            level_basis=level_basis,
            band_basis=band_basis,
            **(spatial_fields | measured),
            **extra,
        )
        for rank, (measured, extra) in enumerate(records, start=1)
    ]


def overlaps_with_sections(
    volume: Sequence[VolumeTarget],
    sections: Sequence[SectionTarget],
    *,
    masks: dict[str, np.ndarray],
    origin,
    cell: float,
    shape,
    section_cells: dict[str, Any],
    line_geometry: dict[str, Any] | None = None,
) -> list[TargetOverlap]:
    """Where a 3-D body and a section zone describe the same ground.

    ``masks`` maps a volume target's id to its voxel mask, ``section_cells`` a section
    target's id to a table of its cells with ``easting``, ``northing``, ``elevation_m`` and
    ``along_m``. The test is whether a section cell falls in a body cell, which is the only
    intersection the two dimensionalities share.
    """

    lower = np.asarray(origin, dtype=float)
    upper = lower + cell * np.asarray(shape[::-1])
    found: list[TargetOverlap] = []
    for body in volume:
        mask = masks.get(body.target_id)
        if mask is None:
            continue
        for zone in sections:
            cells = section_cells.get(zone.target_id)
            if cells is None:
                continue
            east = np.asarray(cells["easting"], dtype=float)
            north = np.asarray(cells["northing"], dtype=float)
            elevation = np.asarray(cells["elevation_m"], dtype=float)
            along = np.asarray(cells["along_m"], dtype=float)
            points = np.column_stack((east, north, elevation))
            bounded = (
                np.all(np.isfinite(points), axis=1)
                & np.isfinite(along)
                & np.all(points >= lower, axis=1)
                & np.all(points < upper, axis=1)
            )
            inside = np.zeros(east.shape, dtype=bool)
            # The origin is a cell edge; centres are not lookup boundaries. The upper
            # exterior face is excluded so an out-of-volume point cannot vote for an edge cell.
            ix, iy, iz = np.floor((points[bounded] - lower) / cell).astype(np.intp).T
            inside[bounded] = mask[iz, iy, ix]
            if not inside.any():
                continue
            distance = float("nan")
            geometry = (line_geometry or {}).get(zone.line_id)
            if geometry is not None:
                from shapely.geometry import Point

                distance = float(
                    geometry.distance(Point(body.centroid_easting_m, body.centroid_northing_m))
                )
            if "depth_m" in cells:
                depths = np.asarray(cells["depth_m"], dtype=float)[inside]
                depth_basis = "recorded model-relative depths at original section-cell centres; not contact depths"
            else:
                depths = np.full(int(inside.sum()), np.nan)
                depth_basis = "unavailable: section-cell local depths are not recorded; body mean ground is not local terrain"
            volume_use = body.decision_use or "not_assessed"
            section_use = zone.decision_use or "not_assessed"
            from mining_pipeline.core.model_support import ModelSupport

            volume_support = ModelSupport.from_fields(asdict(body))
            section_support = ModelSupport.from_fields(asdict(zone))
            local_support = np.equal(cells.get("decision_supported", np.zeros(len(cells))), True)
            qualified = int(np.count_nonzero(inside & local_support))
            if not volume_support.eligible or not section_support.eligible:
                use = "diagnostic_only"
            elif qualified == 0:
                use = "not_assessed"
            else:
                use = "eligible"
            if body.acquisition_ids and zone.acquisition_ids:
                relationship = (
                    "same_acquisition_consistency"
                    if set(body.acquisition_ids) & set(zone.acquisition_ids)
                    else "independent_acquisitions"
                )
            else:
                relationship = "not_assessed"
            basis = (
                f"3-D source: {volume_support.decision_basis}; "
                f"section source: {section_support.decision_basis}; "
                f"{qualified} intersection cell(s) have recorded IP depth support. "
            )
            if relationship == "same_acquisition_consistency":
                basis += "Two inversions of the same acquisition provide consistency, not independent corroboration."
            elif relationship == "not_assessed":
                basis += "Acquisition independence is not recorded."
            found.append(
                TargetOverlap(
                    volume_target_id=body.target_id,
                    section_target_id=zone.target_id,
                    line_id=zone.line_id,
                    shared_cells=int(inside.sum()),
                    along_from_m=float(along[inside].min()),
                    along_to_m=float(along[inside].max()),
                    depth_from_m=float(np.nanmin(depths))
                    if np.isfinite(depths).any()
                    else float("nan"),
                    depth_to_m=float(np.nanmax(depths))
                    if np.isfinite(depths).any()
                    else float("nan"),
                    body_centroid_distance_to_line_m=distance,
                    section_fraction_inside_body=float(inside.sum() / inside.size),
                    volume_source=body.source,
                    section_source=zone.source,
                    volume_fit_status=body.fit_status,
                    section_fit_status=zone.fit_status,
                    volume_doi_state=body.doi_state,
                    section_doi_state=zone.doi_state,
                    volume_decision_use=volume_use,
                    section_decision_use=section_use,
                    volume_decision_basis=body.decision_basis,
                    section_decision_basis=zone.decision_basis,
                    volume_acquisition_ids=body.acquisition_ids,
                    section_acquisition_ids=zone.acquisition_ids,
                    acquisition_relationship=relationship,
                    qualified_shared_cells=qualified if use == "eligible" else 0,
                    independent_corroboration=(
                        use == "eligible" and relationship == "independent_acquisitions"
                    ),
                    decision_use=use,
                    decision_basis=basis,
                    depth_basis=depth_basis,
                )
            )
    return found


def ip_line_relation(
    centroid_xy: tuple[float, float],
    *,
    agreeing_lines,
    lines: Mapping[str, Any],
    reach_m: float,
) -> tuple[str, float | None, str]:
    """Whether a joint 3-D IP body rests on a measured line, and how far it sits from one.

    A joint inversion puts model everywhere between its lines; between them the values come
    from regularisation, not readings. ``agreeing_lines`` are the lines whose 2.5-D zones
    overlap the body, ``lines`` the measured line geometries by id, and ``reach_m`` how far a
    line's own sensitivity extends sideways. Returns ``(relation, distance_m, note)``.
    """

    from shapely.geometry import Point

    point = Point(float(centroid_xy[0]), float(centroid_xy[1]))
    distances = {
        str(line_id): float(geometry.distance(point))
        for line_id, geometry in lines.items()
        if geometry is not None and not geometry.is_empty
    }
    shared = sorted(str(line_id) for line_id in agreeing_lines)
    if shared:
        nearest = min(
            (distances[line_id] for line_id in shared if line_id in distances), default=None
        )
        return (
            "on_line",
            nearest,
            "on " + " and ".join(shared) + " (the 2.5-D zones of the same readings agree there)",
        )
    if not distances:
        return "", None, "no measured IP line geometry was available to place this body"
    line_id = min(distances, key=distances.__getitem__)
    offset = distances[line_id]
    if offset <= reach_m:
        return (
            "beside_line",
            offset,
            f"beside {line_id}, {offset:,.0f} m off the line (within {reach_m:,.0f} m), but no "
            "2.5-D zone there agrees",
        )
    return (
        "between_lines",
        offset,
        f"between lines: nearest {line_id} at {offset:,.0f} m, beyond {reach_m:,.0f} m, so the "
        "joint model there is regularisation rather than measurement",
    )
