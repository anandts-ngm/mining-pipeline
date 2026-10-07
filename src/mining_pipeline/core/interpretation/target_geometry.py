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
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

import numpy as np

__all__ = [
    "Orientation",
    "SectionTarget",
    "TargetOverlap",
    "VolumeTarget",
    "connected_bodies",
    "orientation_of",
    "overlaps_with_sections",
    "principal_frame",
    "section_targets",
    "volume_targets",
]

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


@dataclass(frozen=True)
class Orientation:
    """A body's attitude, taken from the shape of the recovered volume.

    ``dip`` is the angle of the body's own plane from horizontal and ``dip_azimuth`` the
    compass bearing of its steepest descent; ``strike`` is the bearing at right angles to
    that, by the right-hand rule. ``long_axis`` is where the body is longest, which for a
    tabular body is along strike and for a pipe-like one is down plunge - the aspect ratios
    say which, so they travel with the angles.
    """

    strike_deg: float
    dip_deg: float
    dip_azimuth_deg: float
    long_axis_azimuth_deg: float
    long_axis_plunge_deg: float
    length_to_width: float
    width_to_thickness: float
    basis: str = "principal axes of the thresholded voxel set, volume-weighted"

    @property
    def shape_class(self) -> str:
        """Whether the attitude should be read as a plane, a line, or neither."""

        if not math.isfinite(self.length_to_width) or not math.isfinite(self.width_to_thickness):
            return "indeterminate"
        if self.width_to_thickness >= 3.0:
            return "tabular (dip and strike meaningful)"
        if self.length_to_width >= 3.0:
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
    true_thickness_m: float = float("nan")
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
    #: Whether a decision product may use the body, judged from the source model's own fit and
    #: depth-of-investigation record; see :mod:`mining_pipeline.core.ip.model_support`.
    fit_status: str = ""
    doi_state: str = ""
    decision_use: str = ""
    decision_basis: str = ""
    acquisition_ids: tuple[str, ...] = ()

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


def _axis_centres(origin, cell: float, shape) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Cell-centre coordinates for a ``(nz, ny, nx)`` grid, in easting/northing/elevation."""

    nz, ny, nx = shape
    xs = origin[0] + (np.arange(nx) + 0.5) * cell
    ys = origin[1] + (np.arange(ny) + 0.5) * cell
    zs = origin[2] + (np.arange(nz) + 0.5) * cell
    return xs, ys, zs


def connected_bodies(grid: np.ndarray, level: float, *, min_cells: int = 8) -> list[np.ndarray]:
    """Connected voxel regions at or above ``level``, largest first.

    Face connectivity, not corner: two lobes touching at one corner are not one body, and
    treating them as one would merge two targets into a single misleading volume.
    """

    from scipy import ndimage

    above = np.isfinite(grid) & (grid >= float(level))
    if not above.any():
        return []
    structure = ndimage.generate_binary_structure(3, 1)
    labels, count = ndimage.label(above, structure=structure)
    masks = []
    for index in range(1, count + 1):
        mask = labels == index
        size = int(mask.sum())
        if size >= int(min_cells):
            masks.append((size, mask))
    masks.sort(key=lambda item: -item[0])
    return [mask for _size, mask in masks]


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
    mass = (
        np.ones(len(cloud))
        if weights is None
        else np.asarray(weights, dtype=float).reshape(len(cloud))
    )
    total = float(mass.sum())
    if total <= 0:
        raise ValueError("principal axes need positive weights")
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


def orientation_of(axes: np.ndarray, extents: np.ndarray, *, cell: float = 0.0) -> Orientation:
    """Strike, dip and plunge from a body's principal axes.

    The shortest axis is the normal to the body's own plane, so the dip follows from how far
    that normal has tilted off vertical, and the dip azimuth from where it points. The longest
    axis gives the plunge. Both are properties of the recovered shape - for MVI this is
    emphatically not the magnetisation direction, which is a different thing entirely.
    """

    long_axis = np.asarray(axes[0], dtype=float)
    normal = np.asarray(axes[2], dtype=float)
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
    dip_azimuth = math.degrees(math.atan2(float(normal[0]), float(normal[1]))) % 360.0
    strike = (dip_azimuth - 90.0) % 360.0
    if long_axis[2] < 0:
        long_axis = -long_axis
    horizontal = math.hypot(float(long_axis[0]), float(long_axis[1]))
    plunge = math.degrees(math.atan2(float(long_axis[2]), horizontal))
    long_azimuth = math.degrees(math.atan2(float(long_axis[0]), float(long_axis[1]))) % 360.0
    spans = np.asarray(extents, dtype=float) + float(cell)
    return Orientation(
        strike_deg=strike,
        dip_deg=dip,
        dip_azimuth_deg=dip_azimuth,
        long_axis_azimuth_deg=long_azimuth,
        long_axis_plunge_deg=abs(plunge),
        length_to_width=float(spans[0] / spans[1]) if spans[1] > 0 else float("inf"),
        width_to_thickness=float(spans[1] / spans[2]) if spans[2] > 0 else float("inf"),
    )


def _measure(
    mask: np.ndarray,
    grid: np.ndarray,
    *,
    origin,
    cell: float,
    terrain_of: Callable | None,
    doi: np.ndarray | None,
    doi_threshold: float,
    depth_below_surface: np.ndarray | None = None,
) -> dict:
    """Every geometric quantity for one connected body, on one threshold."""

    xs, ys, zs = _axis_centres(origin, cell, grid.shape)
    iz, iy, ix = np.nonzero(mask)
    points = np.column_stack((xs[ix], ys[iy], zs[iz]))
    values = np.asarray(grid, dtype=float)[iz, iy, ix]
    axes, extents, centroid = principal_frame(points)
    orientation = orientation_of(axes, extents, cell=cell)

    top = float(points[:, 2].max()) + cell / 2.0
    bottom = float(points[:, 2].min()) - cell / 2.0
    peak = int(np.argmax(values))

    # Depth below ground, in order of preference. The inversion's own per-cell depth is the
    # best answer: it was measured against the surface the mesh was actually built on, datum
    # offset included, so it cannot disagree with the model the way a re-sampled DEM can.
    # Failing that, a DEM. Failing both, no depth - the top of a padded mesh is air, and
    # using it as ground is how a body 600 m underground reports as outcropping.
    ground = float("nan")
    depth_top = depth_bottom = float("nan")
    if depth_below_surface is not None:
        depths = np.asarray(depth_below_surface, dtype=float)[iz, iy, ix]
        if np.isfinite(depths).any():
            # The shallowest cell's top face, floored at the ground: a cell centred less than
            # half a cell down has its top face in the air, which the mesh allows and a depth
            # column must not report as a negative depth. Zero means it reaches the surface.
            depth_top = max(0.0, float(np.nanmin(depths)) - cell / 2.0)
            depth_bottom = float(np.nanmax(depths)) + cell / 2.0
            ground = top + float(np.nanmin(depths))
    if not math.isfinite(depth_top) and terrain_of is not None:
        sampled = np.asarray(
            terrain_of(np.array([centroid[0]]), np.array([centroid[1]])), dtype=float
        )
        ground = float(sampled.reshape(-1)[0])
        if math.isfinite(ground):
            depth_top = ground - top
            depth_bottom = ground - bottom

    constrained = float("nan")
    if doi is not None:
        cube = np.asarray(doi, dtype=float)[iz, iy, ix]
        measured = np.isfinite(cube)
        if measured.any():
            constrained = float(
                np.count_nonzero((cube >= 0) & (cube <= doi_threshold)) / mask.sum()
            )

    return {
        "centroid_easting_m": float(centroid[0]),
        "centroid_northing_m": float(centroid[1]),
        "centroid_elevation_m": float(centroid[2]),
        "peak_easting_m": float(points[peak, 0]),
        "peak_northing_m": float(points[peak, 1]),
        "peak_elevation_m": float(points[peak, 2]),
        "ground_elevation_m": ground,
        "elevation_top_m": top,
        "elevation_bottom_m": bottom,
        "depth_to_top_m": depth_top,
        "depth_to_bottom_m": depth_bottom,
        "length_m": float(extents[0]) + cell,
        "width_m": float(extents[1]) + cell,
        "true_thickness_m": float(extents[2]) + cell,
        "vertical_extent_m": top - bottom,
        "volume_m3": float(mask.sum()) * cell**3,
        "cell_count": int(mask.sum()),
        "orientation": orientation,
        "value_max": float(np.nanmax(values)),
        "value_mean": float(np.nanmean(values)),
        "doi_constrained_fraction": constrained,
    }


#: The quantities whose threshold sensitivity is worth carrying. Depth and volume move most,
#: and those are the two a drill plan is costed on.
_BANDED = (
    "depth_to_top_m",
    "depth_to_bottom_m",
    "length_m",
    "width_m",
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
    doi_threshold: float = 0.2,
    depth_below_surface: np.ndarray | None = None,
    bracket: Sequence[float] = (),
    min_cells: int = 8,
    prefix: str = "T",
    depth_caveat: str = MAGNETIC_DEPTH_CAVEAT,
) -> list[VolumeTarget]:
    """Interpreted bodies from a 3-D voxel model, each with its threshold-sensitivity band.

    ``bracket`` is the pair of thresholds either side of ``level`` that the band is measured
    across. Without it every number comes back as a point value, which is the one presentation
    this module exists to avoid - so a caller that has no defensible bracket should say so in
    ``level_basis`` rather than let the silence pass for confidence.

    One target is returned per connected body, in the order :func:`connected_bodies` produced
    them, so a caller that needs the voxel masks can pair the two lists positionally.
    """

    bodies = connected_bodies(grid, level, min_cells=min_cells)
    if not bodies:
        return []
    brackets = [float(value) for value in bracket]
    targets: list[VolumeTarget] = []
    for rank, mask in enumerate(bodies, start=1):
        measured = _measure(
            mask,
            grid,
            origin=origin,
            cell=cell,
            terrain_of=terrain_of,
            doi=doi,
            doi_threshold=doi_threshold,
            depth_below_surface=depth_below_surface,
        )
        bands: dict[str, tuple[float, float]] = {}
        if brackets:
            alternates = []
            for other in brackets:
                # The same body at another threshold is whichever region still contains this
                # body's peak cell: regions split and merge as the level moves, and matching
                # by rank would silently compare one body against a different one.
                for candidate in connected_bodies(grid, other, min_cells=1):
                    if _contains(candidate, grid, origin, cell, measured):
                        alternates.append(
                            _measure(
                                candidate,
                                grid,
                                origin=origin,
                                cell=cell,
                                terrain_of=terrain_of,
                                doi=doi,
                                doi_threshold=doi_threshold,
                                depth_below_surface=depth_below_surface,
                            )
                        )
                        break
            for name in _BANDED:
                spread = [measured[name]] + [item[name] for item in alternates]
                finite = [value for value in spread if math.isfinite(value)]
                if finite:
                    bands[name] = (min(finite), max(finite))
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
                **measured,
            )
        )
    return targets


def _contains(mask: np.ndarray, grid: np.ndarray, origin, cell: float, measured: dict) -> bool:
    """Whether ``mask`` covers the cell that was this body's peak."""

    xs, ys, zs = _axis_centres(origin, cell, grid.shape)
    ix = int(np.argmin(np.abs(xs - measured["peak_easting_m"])))
    iy = int(np.argmin(np.abs(ys - measured["peak_northing_m"])))
    iz = int(np.argmin(np.abs(zs - measured["peak_elevation_m"])))
    return bool(mask[iz, iy, ix])


def _paint_section(frame, columns: Sequence[str]) -> tuple[dict, np.ndarray, np.ndarray, float]:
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
            array[i0:i1, j0:j1] = values[name][index]
    return painted, along_axis, elevation_axis, cell


def _section_regions(plane, level: float, min_cells: int):
    """Connected in-plane regions at or above ``level``, largest first. Edge connectivity."""

    from scipy import ndimage

    above = np.isfinite(plane) & (plane >= level)
    if not above.any():
        return []
    labels, count = ndimage.label(above, structure=ndimage.generate_binary_structure(2, 1))
    found = [labels == index for index in range(1, count + 1)]
    found = [mask for mask in found if int(mask.sum()) >= int(min_cells)]
    found.sort(key=lambda mask: -int(mask.sum()))
    return found


def _measure_section(
    mask: np.ndarray,
    painted: dict,
    along_axis: np.ndarray,
    elevation_axis: np.ndarray,
    cell: float,
    quantity: str,
    terrain_of: Callable | None,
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

    # Depth below ground, preferring the inversion's own per-cell depth over a DEM for the
    # same reason the volume path does: it is measured against the surface the mesh was built
    # on and cannot disagree with the model.
    depth_top = depth_bottom = ground = float("nan")
    if "depth_m" in painted:
        depths = painted["depth_m"][rows, columns]
        if np.isfinite(depths).any():
            depth_top = max(0.0, float(np.nanmin(depths)) - cell / 2.0)
            depth_bottom = float(np.nanmax(depths)) + cell / 2.0
            ground = top + float(np.nanmin(depths))
    if not math.isfinite(depth_top) and terrain_of is not None and math.isfinite(east):
        sampled = np.asarray(terrain_of(np.array([east]), np.array([north])), dtype=float)
        ground = float(sampled.reshape(-1)[0])
        if math.isfinite(ground):
            depth_top = ground - top
            depth_bottom = ground - bottom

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
        "ground_elevation_m": ground,
        "elevation_top_m": top,
        "elevation_bottom_m": bottom,
        "depth_to_top_m": depth_top,
        "depth_to_bottom_m": depth_bottom,
        "apparent_width_m": float(along.max() - along.min()) + cell,
        "vertical_extent_m": top - bottom,
        "apparent_thickness_m": float(extents[1]) + cell,
        "apparent_dip_deg": apparent_dip,
        "cross_section_area_m2": float(mask.sum()) * cell**2,
        "cell_count": int(mask.sum()),
        "value_max": float(np.nanmax(values)),
        "value_mean": float(np.nanmean(values)),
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
    doi_threshold: float = 0.2,
    bracket: Sequence[float] = (),
    min_area_m2: float = 2500.0,
    prefix: str = "S",
) -> list[SectionTarget]:
    """Interpreted zones from a 2.5-D inversion section, with the 3-D fields left unset.

    ``model`` is the inversion's own cell table: ``along_m``, ``elevation_m``, ``cell_m``,
    optionally ``easting``, ``northing``, ``depth_m``, ``doi_index`` and
    ``resistivity_ohm_m``. Connectivity is in the section plane, the only plane the data
    describe. ``min_area_m2`` is a floor in ground units rather than in cells, so refining
    the mesh does not silently change which zones are reported.
    """

    import pandas as pd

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
    painted, along_axis, elevation_axis, cell = _paint_section(frame, wanted)
    min_cells = max(1, int(round(float(min_area_m2) / cell**2)))

    records: list[tuple[dict, dict]] = []
    for mask in _section_regions(painted[quantity], float(level), min_cells):
        measured = _measure_section(
            mask, painted, along_axis, elevation_axis, cell, quantity, terrain_of
        )
        # The same zone at another threshold is whichever region still holds this zone's
        # strongest cell; matching by rank would compare one zone against a different one.
        peak = np.unravel_index(
            int(np.nanargmax(np.where(mask, painted[quantity], -np.inf))), mask.shape
        )
        alternates = []
        for other in bracket:
            for candidate in _section_regions(painted[quantity], float(other), 1):
                if candidate[peak]:
                    alternates.append(
                        _measure_section(
                            candidate,
                            painted,
                            along_axis,
                            elevation_axis,
                            cell,
                            quantity,
                            terrain_of,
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
            **measured,
            **extra,
        )
        for rank, (measured, extra) in enumerate(records, start=1)
    ]


def finite_section_model_cells(cells) -> np.ndarray:
    """Finite values in the section plane, independent of world geometry or a DOI vote."""
    required = ("along_m", "elevation_m", "chargeability_mv_v")
    missing = [name for name in required if name not in cells]
    if missing:
        raise ValueError(f"The section model has no required column(s): {', '.join(missing)}")
    values = np.column_stack([np.asarray(cells[name], dtype=float) for name in required])
    return np.isfinite(values).all(axis=1)


def finite_section_threshold(value) -> float | None:
    """A finite stored positive-assessment threshold, without replacing missing values."""
    try:
        threshold = float(value)
    except (TypeError, ValueError):
        return None
    return threshold if math.isfinite(threshold) else None


def section_model_geometry_complete(cells, finite: np.ndarray) -> bool:
    """Whether every finite section value has recorded world coordinates and cell size.

    Legacy sections may retain values without these declarations. The section extractor's
    fallback cell size cannot establish the recovered model's physical spatial support.
    """
    required = ("easting", "northing", "elevation_m", "cell_m")
    if any(name not in cells for name in required):
        return False
    values = np.column_stack([np.asarray(cells[name], dtype=float) for name in required])[finite]
    return bool(np.isfinite(values).all() and (values[:, 3] > 0).all())


def section_model_coverage(
    volume: Sequence[VolumeTarget],
    *,
    masks: dict[str, np.ndarray],
    origin,
    cell: float,
    shape,
    line_models: dict[str, Any],
    line_facts: Sequence[dict],
    comparison_crs: str,
) -> list[dict]:
    """Assess full section models in body voxels, independently of extracted positive zones.

    Counts are model-cell centres in the half-open body voxel set, not an intersection volume
    or a field-survey footprint. Unknown or mismatched coordinate declarations abstain.
    """
    from pyproj import CRS

    lower = np.asarray(origin, dtype=float)
    upper = lower + cell * np.asarray(shape[::-1])
    found = []
    for body in volume:
        mask = masks.get(body.target_id)
        if mask is None:
            continue
        for fact in line_facts:
            model = line_models.get(fact["line_id"])
            threshold = finite_section_threshold(fact.get("threshold_mv_v"))
            record = {
                **fact,
                "volume_target_id": body.target_id,
                "volume_decision_use": body.decision_use or "not_assessed",
                "comparison_crs": comparison_crs,
                "spatial_assessment": "unassessed",
                "model_cells_inside_body": None,
                "supported_cells_inside_body": None,
                "above_threshold_cells_inside_body": None,
                "supported_above_threshold_cells_inside_body": None,
                "qualifying_overlap_count": 0 if threshold is not None else None,
                "basis": "Finite model-cell centres in the body voxel set; no section width or shared volume is assumed.",
            }
            if model is None:
                if fact.get("processing_status") == "ambiguous":
                    record["spatial_assessment_basis"] = (
                        "Ambiguous line identity prevents model/body association."
                    )
                    found.append(record)
                continue
            finite = finite_section_model_cells(model)
            if (
                fact.get("crs") is None
                or CRS(fact["crs"]) != CRS(comparison_crs)
                or not section_model_geometry_complete(model, finite)
            ):
                record["spatial_assessment_basis"] = (
                    "World coordinates, model cell size or compatible CRS are incomplete; "
                    "finite section-plane values do not establish a complete model/body domain."
                )
                found.append(record)
                continue
            points = np.column_stack(
                [
                    np.asarray(model[name], dtype=float)
                    for name in ("easting", "northing", "elevation_m")
                ]
            )
            bounded = finite & np.all(points >= lower, axis=1) & np.all(points < upper, axis=1)
            inside = np.zeros(len(model), dtype=bool)
            ix, iy, iz = np.floor((points[bounded] - lower) / cell).astype(np.intp).T
            inside[bounded] = mask[iz, iy, ix]
            supported = inside & np.asarray(
                model.get("decision_supported", np.zeros(len(model))), dtype=bool
            )
            positive = (
                inside & (np.asarray(model["chargeability_mv_v"], dtype=float) >= threshold)
                if threshold is not None
                else None
            )
            record.update(
                spatial_assessment="assessed",
                model_cells_inside_body=int(inside.sum()),
                supported_cells_inside_body=int(supported.sum()),
                above_threshold_cells_inside_body=int(positive.sum())
                if positive is not None
                else None,
                supported_above_threshold_cells_inside_body=int((positive & supported).sum())
                if positive is not None
                else None,
            )
            found.append(record)
    return found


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
            ground = zone.ground_elevation_m
            depths = (
                (ground - elevation[inside])
                if math.isfinite(ground)
                else np.full(int(inside.sum()), np.nan)
            )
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
                )
            )
    return found
