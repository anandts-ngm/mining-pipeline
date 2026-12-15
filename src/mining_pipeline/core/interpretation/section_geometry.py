"""Geometry of a zone interpreted on a 2.5-D DC/IP section, and how a 3-D body relates to the
sections and lines.

One line resolves position along itself, depth, apparent width in its own plane and apparent
dip in that plane. Length, strike and volume require knowing what happens off the line, and one
line does not: a section's zone (:class:`SectionTarget`) carries those fields as ``None`` with the
reason (:data:`SECTION_BLIND`). A 3-D body and a section zone that describe the same ground are
paired as a :class:`TargetOverlap`, and a joint 3-D IP body is placed against the measured lines
(:func:`ip_line_relation`). The 3-D measurements these share (depth records, principal frames,
spatial fields) are :mod:`target_geometry`'s.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

import numpy as np

from mining_pipeline.core.datasets.scientific_contract import SpatialDeclaration
from mining_pipeline.core.interpretation.target_geometry import (
    DEPTH_TO_TOP_MEANING,
    ELECTRICAL_DEPTH_CAVEAT,
    VolumeTarget,
    _extent_status,
    _spatial_fields,
    _terrain_reference_problem,
    connected_bodies,
    depth_record,
    principal_frame,
)
from mining_pipeline.core.sensitivity_doi import MAGNETIC_DOI_THRESHOLD

__all__ = [
    "SECTION_BLIND",
    "SectionTarget",
    "TargetOverlap",
    "ip_line_relation",
    "measure_section",
    "overlaps_with_sections",
    "paint_section",
    "section_regions",
    "section_targets",
]


#: The three things one line cannot see, named where a caller would otherwise expect a number.
SECTION_BLIND = (
    "a single 2.5-D line resolves nothing perpendicular to itself, so length, strike and "
    "volume are not estimable from it - they need a second line or a 3-D inversion"
)

#: Beyond this many electrode spacings from every measured line, a joint 3-D DC/IP model is
#: carried by its regularisation rather than by the readings; within it a line still senses the
#: ground beside it. Used with the array's own spacing, never as a fixed distance. Judgement:
#: three spacings is a round reach, not one taken from a published rule or a sensitivity model.
IP_LINE_REACH_SPACINGS = 3.0

#: The reach when no electrode spacing is recorded. Judgement: three spacings of a 50 m array,
#: taken as the typical one.
IP_LINE_REACH_FALLBACK_M = 150.0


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
