"""Follow-up execution geometry: trenches, geophysics lines, infill grids, scout collars.

Everything here is a *proposal*. The methodology's hard rule is that a drill location cannot be
selected because it looks interesting - and equally, no line drawn by this module is approved by
existing. Each feature carries the geological reason it was drawn, the orientation rule that
placed it (crossing the interpreted trend, never parallel to it), and explicit UNVERIFIED /
PENDING fields for everything only a person on the ground or a manager with a budget can
resolve. The computation's job is to make the field review concrete, not to pre-empt it.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from datetime import date, datetime
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - typing only
    import geopandas as gpd
    import pandas as pd

#: What only the ground can answer; stamped, never guessed.
UNVERIFIED = "PENDING_FIELD_VERIFICATION"
#: What only management can answer.
PENDING_APPROVAL = "PENDING_APPROVAL"

_BOUNDARY_CONTAINMENT_INSET_M = 0.001

_DESIGN_METADATA_COLUMNS = (
    "role",
    "decision_use",
    "qualification_state",
    "source_context_json",
    "design_assumptions_json",
)
_SCIENTIFIC_FIELDS = {
    "role",
    "decision_use",
    "qualification",
    "fit_status",
    "doi_state",
    "decision_basis",
    "scientific_metadata",
    "dataset_manifest",
    "dataset_manifest_fingerprint",
    "canonical_quality",
    "quality",
    "uncertainty",
    "native_support",
    "support",
    "support_mask",
    "qa_qc",
    "qaqc_flags",
    "source_crs",
    "processing_crs",
    "vertical_datum",
    "epsg",
    "crs_epsg",
    "quantity",
    "unit",
    "coordinate_convention",
    "horizontal_unit",
    "vertical_unit",
    "processing_level",
    "calibration",
    "detection_limits",
    "censoring",
    "resolution",
    "method",
    "software_versions",
    "parent_product_ids",
    "planning_excluded",
    "exclusion_reason",
}


def _json_value(value):
    import numpy as np
    import pandas as pd
    from pydantic import BaseModel

    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, Mapping):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, np.ndarray)):
        return [_json_value(item) for item in value]
    if isinstance(value, np.generic):
        return _json_value(value.item())
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if value is pd.NA or value is pd.NaT:
        return None
    if isinstance(value, Path):
        return value.as_posix()
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def _record(record):
    if hasattr(record, "_asdict"):
        return record._asdict()
    return dict(record)


def _object(value):
    value = _json_value(value)
    if isinstance(value, str) and value.lstrip().startswith("{"):
        value = json.loads(value)
    return value if isinstance(value, dict) else {}


def _contexts(record, kind):
    record = _record(record)
    previous = record.get("source_context_json")
    if isinstance(previous, str) and previous.strip():
        return json.loads(previous)
    metadata = {
        key: _json_value(value)
        for key, value in record.items()
        if key in _SCIENTIFIC_FIELDS
        or key.startswith(
            (
                "source_",
                "acquisition_",
                "evidence_",
                "support_",
                "uncertainty_",
                "processing_",
                "calibration_",
                "qaqc_",
                "method_",
            )
        )
    }
    return [{"kind": kind, "id": record.get(f"{kind}_id"), "metadata": metadata}]


def _qualification(record):
    """Explicit exclusions override advancing ranks; undeclared inputs remain staged legacy."""
    from mining_pipeline.core.datasets.scientific_contract import ScientificDatasetContract

    record = _record(record)
    blocks = [
        record,
        _object(record.get("qualification")),
        _object(record.get("scientific_metadata")),
        _object(_object(record.get("scientific_metadata")).get("qualification")),
    ]
    declared = False
    for block in blocks:
        excluded = _json_value(block.get("planning_excluded"))
        if excluded is True or (
            isinstance(excluded, str) and excluded.casefold() in {"true", "yes", "1"}
        ):
            return "excluded"
        decision = block.get("decision_use")
        if isinstance(decision, str) and decision.strip():
            if decision not in {"eligible", "legacy_declared_observation"}:
                return "excluded"
            declared |= decision == "eligible"
        for quality in (_object(block.get("canonical_quality")), _object(block.get("quality"))):
            state = quality.get("decision_qualification")
            if state is not None:
                if state != "eligible":
                    return "excluded"
                declared = True
        manifest = _object(block.get("dataset_manifest"))
        if "provenance" in manifest:
            contract = ScientificDatasetContract.model_validate_json(
                json.dumps(manifest, allow_nan=False)
            )
            if contract.quality.decision_qualification != "eligible":
                return "excluded"
            declared = True
        elif _object(manifest.get("quality")).get("decision_qualification") not in {
            None,
            "eligible",
        }:
            return "excluded"
    previous = record.get("source_context_json")
    if isinstance(previous, str) and previous.strip():
        states = [_qualification(item["metadata"]) for item in json.loads(previous)]
        if "excluded" in states:
            return "excluded"
        return (
            "qualified_evidence"
            if states and all(state == "qualified_evidence" for state in states)
            else "legacy_staged_handoff"
        )
    return "qualified_evidence" if declared else "legacy_staged_handoff"


def _qualified_rows(frame: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    return frame.loc[[_qualification(row) != "excluded" for _, row in frame.iterrows()]]


def _design_metadata(parents, assumptions):
    contexts = []
    for kind, record in parents:
        for context in _contexts(record, kind):
            if context not in contexts:
                contexts.append(context)
    states = [_qualification(context["metadata"]) for context in contexts]
    qualified = bool(states) and all(state == "qualified_evidence" for state in states)
    return {
        "role": "planned_design",
        "decision_use": "eligible" if qualified else "legacy_declared_observation",
        "qualification_state": "qualified_evidence" if qualified else "legacy_staged_handoff",
        "source_context_json": json.dumps(
            contexts, allow_nan=False, sort_keys=True, separators=(",", ":")
        ),
        "design_assumptions_json": json.dumps(
            assumptions, allow_nan=False, sort_keys=True, separators=(",", ":")
        ),
    }


#: The methodology's rehabilitation defaults, carried on every ground-disturbing feature.
REHABILITATION = "topsoil stripped and stored separately; backfilled after logging and sampling"

#: Scout-drill readiness criteria in gate order. Each maps to (source of truth, computable).
READINESS_CRITERIA: tuple[str, ...] = (
    "surface_mineralization",
    "lab_assay_support",
    "geological_control",
    "structure_defined",
    "target_geometry",
    "trench_complete",
    "geophysics_complete",
    "access",
    "hse",
    "permit",
    "budget",
)

_TRENCH_COLUMNS = (
    "trench_id",
    "target_id",
    "corridor_id",
    "start_easting",
    "start_northing",
    "end_easting",
    "end_northing",
    "length_m",
    "azimuth_deg",
    "trend_azimuth_deg",
    "crossing_angle_deg",
    "reason_for_trench",
    "expected_mineralization",
    "access_condition",
    "slope_class",
    "hse_risk",
    "environment_risk",
    "rehabilitation_method",
    "priority",
    "approval_status",
    "geometry",
)
_SURVEY_LINE_COLUMNS = (
    "line_id",
    "target_id",
    "line_spacing_m",
    "azimuth_deg",
    "target_trend_azimuth_deg",
    "crossing_angle_deg",
    "length_m",
    "orientation_justification",
    "access_condition",
    "hse_risk",
    "priority",
    "decision",
    "geometry",
)
_INFILL_COLUMNS = (
    "sample_id",
    "corridor_id",
    "grid_line",
    "line_spacing_m",
    "station_spacing_m",
    "reason_for_infill",
    "qaqc_type",
    "field_status",
    "geometry",
)
_COLLAR_COLUMNS = (
    "drill_hole_id",
    "target_id",
    "easting",
    "northing",
    "rl_m",
    "azimuth_deg",
    "dip_deg",
    "planned_depth_m",
    "end_easting",
    "end_northing",
    "target_intercept_from_m",
    "target_intercept_to_m",
    "target_intercept_truncated",
    "target_intercept_status",
    "target_rationale",
    "expected_mineralization",
    "section_line",
    "access_condition",
    "drill_pad_condition",
    "water_source",
    "hse_risk",
    "permit_status",
    "rehabilitation_plan",
    "estimated_cost",
    "priority",
    "decision",
    "geometry",
)
_TRACE_COLUMNS = (
    "drill_hole_id",
    "target_id",
    "planned_depth_m",
    "dip_deg",
    "geometry",
)


def _empty_geodataframe(columns: tuple[str, ...], crs):
    import geopandas as gpd

    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {column: [] for column in (*columns, *_DESIGN_METADATA_COLUMNS)},
        geometry="geometry",
        crs=crs,
    )


def empty_trenches(crs):
    return _empty_geodataframe(_TRENCH_COLUMNS, crs)


def empty_infill_points(crs):
    return _empty_geodataframe(_INFILL_COLUMNS, crs)


def empty_collars(crs):
    return _empty_geodataframe(_COLLAR_COLUMNS, crs)


def empty_drill_traces(crs):
    return _empty_geodataframe(_TRACE_COLUMNS, crs)


def _longest_line_inside(line, boundary):
    from shapely import get_parts
    from shapely.geometry import LineString

    containment_boundary = boundary.buffer(-_BOUNDARY_CONTAINMENT_INSET_M)
    if containment_boundary.is_empty:
        return None
    clipped = line.intersection(containment_boundary)
    parts = [part for part in get_parts(clipped) if isinstance(part, LineString) and part.length]
    return max(parts, key=lambda part: part.length) if parts else None


def _direction(azimuth_deg: float) -> tuple[float, float]:
    theta = math.radians(azimuth_deg % 360.0)
    return math.sin(theta), math.cos(theta)


def line_at(x: float, y: float, azimuth_deg: float, length_m: float):
    """A line of ``length_m`` centred on (x, y) along ``azimuth_deg``."""

    from shapely.geometry import LineString

    dx, dy = _direction(azimuth_deg)
    half = length_m / 2.0
    return LineString([(x - dx * half, y - dy * half), (x + dx * half, y + dy * half)])


def crossing_azimuth(trend_azimuth_deg: float) -> float:
    """The azimuth that crosses a trend at right angles - the formal orientation rule."""

    return (trend_azimuth_deg + 90.0) % 180.0


def propose_trenches(
    corridors: gpd.GeoDataFrame,
    targets: gpd.GeoDataFrame,
    boundary,
    *,
    minimum_length_m: float = 60.0,
    maximum_length_m: float = 200.0,
) -> gpd.GeoDataFrame:
    """One proposed trench per strong corridor inside an advancing target.

    The trench centres on the corridor, crosses its orientation at right angles, and is long
    enough to pass through the anomaly width with margin on both shoulders. Targets whose
    decision is NO_GO get no trench: ground is not disturbed on evidence that failed the gate.
    """

    import geopandas as gpd

    rows = []
    advancing = _qualified_rows(targets[targets["decision"].isin(("GO", "CONDITIONAL_GO"))])
    for corridor in _qualified_rows(corridors).itertuples():
        owners = advancing[advancing.geometry.intersects(corridor.geometry)]
        if not len(owners):
            continue
        owner = owners.iloc[0]
        azimuth = crossing_azimuth(float(corridor.orientation_deg))  # ty: ignore[invalid-argument-type]
        width = float(corridor.width_m)  # ty: ignore[invalid-argument-type]
        length = float(min(max(width * 1.5, minimum_length_m), maximum_length_m))
        centre = corridor.geometry.centroid  # ty: ignore[unresolved-attribute]
        geometry = _longest_line_inside(line_at(centre.x, centre.y, azimuth, length), boundary)
        if geometry is None or geometry.length < minimum_length_m:
            continue
        start, end = geometry.coords[0], geometry.coords[-1]
        rows.append(
            {
                "trench_id": f"TR-{len(rows) + 1:02d}",
                "target_id": owner["target_id"],
                "corridor_id": corridor.corridor_id,
                "start_easting": round(start[0], 1),
                "start_northing": round(start[1], 1),
                "end_easting": round(end[0], 1),
                "end_northing": round(end[1], 1),
                "length_m": round(float(geometry.length), 0),
                "azimuth_deg": round(azimuth, 1),
                "trend_azimuth_deg": round(float(corridor.orientation_deg), 1),  # ty: ignore[invalid-argument-type]
                "crossing_angle_deg": 90.0,
                "reason_for_trench": (
                    f"expose the {corridor.element_suite} soil anomaly "
                    f"({corridor.max_class}, {corridor.sample_count} station(s)) in third "
                    "dimension across its trend"
                ),
                "expected_mineralization": str(corridor.element_suite),
                "access_condition": UNVERIFIED,
                "slope_class": UNVERIFIED,
                "hse_risk": UNVERIFIED,
                "environment_risk": UNVERIFIED,
                "rehabilitation_method": REHABILITATION,
                "priority": int(owner.get("final_rank", 0)) or len(rows) + 1,
                "approval_status": PENDING_APPROVAL,
                **_design_metadata(
                    [("target", owner), ("corridor", corridor)],
                    {
                        "orientation_basis": "Crosses the interpreted corridor trend at 90 degrees in grid coordinates.",
                        "length_basis": "1.5 times interpreted plan width, clipped to configured length limits and licence boundary.",
                        "vertical_geometry": "Plan-view proposal; excavation depth, terrain, cover and rock conditions unverified.",
                    },
                ),
                "geometry": geometry,
            }
        )
    return (
        gpd.GeoDataFrame(rows, geometry="geometry", crs=targets.crs)  # ty: ignore[no-matching-overload]
        if rows
        else empty_trenches(targets.crs)
    )


def propose_survey_lines(
    targets: gpd.GeoDataFrame,
    boundary,
    *,
    kind: str,
    line_spacing_m: float,
    maximum_lines: int,
    decisions: tuple[str, ...] = ("GO",),
) -> gpd.GeoDataFrame:
    """Survey lines across each advancing target's own trend.

    The trend is taken from the target's minimum rotated rectangle; lines cross it at right
    angles, span the target with a shoulder, and number one to ``maximum_lines`` depending on
    the target's along-trend extent - the source's sizing rule.
    """

    import geopandas as gpd
    import numpy as np

    rows = []
    for _, target in _qualified_rows(targets[targets["decision"].isin(decisions)]).iterrows():
        rectangle = target.geometry.minimum_rotated_rectangle
        corners = np.asarray(rectangle.exterior.coords)[:4]
        edges = np.diff(np.vstack([corners, corners[:1]]), axis=0)[:2]
        lengths = np.linalg.norm(edges, axis=1)
        long_edge = edges[int(np.argmax(lengths))]
        trend = float(np.degrees(np.arctan2(long_edge[0], long_edge[1])) % 180.0)
        along, across = float(lengths.max()), float(lengths.min())
        count = int(min(max(along // line_spacing_m, 1), maximum_lines))
        centre = target.geometry.centroid
        step_dx, step_dy = _direction(trend)
        for index in range(count):
            offset = (index - (count - 1) / 2.0) * line_spacing_m
            geometry = _longest_line_inside(
                line_at(
                    centre.x + step_dx * offset,
                    centre.y + step_dy * offset,
                    crossing_azimuth(trend),
                    across + 200.0,
                ),
                boundary,
            )
            if geometry is None:
                continue
            rows.append(
                {
                    "line_id": f"{kind.upper()}-{len(rows) + 1:02d}",
                    "target_id": target["target_id"],
                    "line_spacing_m": line_spacing_m,
                    "azimuth_deg": round(crossing_azimuth(trend), 1),
                    "target_trend_azimuth_deg": round(trend, 1),
                    "crossing_angle_deg": 90.0,
                    "length_m": round(float(geometry.length), 0),
                    "orientation_justification": (
                        "crosses the target's interpreted trend at right angles"
                    ),
                    "access_condition": UNVERIFIED,
                    "hse_risk": UNVERIFIED,
                    "priority": int(target.get("final_rank", 0)),
                    "decision": PENDING_APPROVAL,
                    **_design_metadata(
                        [("target", target)],
                        {
                            "orientation_basis": "Crosses minimum-rectangle target trend at 90 degrees in grid coordinates.",
                            "spacing_m": line_spacing_m,
                            "vertical_geometry": "Plan-view survey design; terrain, sensor support and access unverified.",
                        },
                    ),
                    "geometry": geometry,
                }
            )
    return (
        gpd.GeoDataFrame(rows, geometry="geometry", crs=targets.crs)  # ty: ignore[no-matching-overload]
        if rows
        else _empty_geodataframe(_SURVEY_LINE_COLUMNS, targets.crs)
    )


def propose_infill_points(
    corridors: gpd.GeoDataFrame,
    targets: gpd.GeoDataFrame,
    boundary,
    *,
    line_spacing_m: float = 100.0,
    station_spacing_m: float = 25.0,
    qc_every: int = 20,
) -> gpd.GeoDataFrame:
    """Planned infill soil stations over open or thin corridors, on the target design.

    The grid orients to each corridor's own trend (lines across it), covers the corridor with
    one line-spacing shoulder, and reserves every ``qc_every``-th station as a blind QC slot -
    including the blanks the Phase 9 series lacked entirely.
    """

    import geopandas as gpd
    import numpy as np

    advancing = _qualified_rows(targets[targets["decision"].isin(("GO", "CONDITIONAL_GO"))])
    open_columns = ["open_north", "open_south", "open_east", "open_west"]
    rows: list[dict[str, object]] = []
    for corridor in _qualified_rows(corridors).itertuples():
        open_any = any(bool(getattr(corridor, column, False)) for column in open_columns)
        if not (open_any or int(corridor.sample_count) < 4):  # ty: ignore[invalid-argument-type]
            continue
        owners = advancing[advancing.geometry.intersects(corridor.geometry)]
        if not len(owners):
            continue
        owner = owners.iloc[0]
        trend = float(corridor.orientation_deg)  # ty: ignore[invalid-argument-type]
        along_dx, along_dy = _direction(trend)
        across_dx, across_dy = _direction(crossing_azimuth(trend))
        centre = corridor.geometry.centroid  # ty: ignore[unresolved-attribute]
        corridor_length = float(corridor.length_m)  # ty: ignore[invalid-argument-type]
        corridor_width = float(corridor.width_m)  # ty: ignore[invalid-argument-type]
        half_along = corridor_length / 2.0 + line_spacing_m
        half_across = max(corridor_width / 2.0 + line_spacing_m, line_spacing_m)
        line_offsets = np.arange(-half_along, half_along + 1.0, line_spacing_m)
        station_offsets = np.arange(-half_across, half_across + 1.0, station_spacing_m)
        for line_index, line_offset in enumerate(line_offsets):
            for station_offset in station_offsets:
                from shapely.geometry import Point

                number = len(rows) + 1
                qc_slot = number % qc_every == 0
                point = Point(
                    centre.x + along_dx * line_offset + across_dx * station_offset,
                    centre.y + along_dy * line_offset + across_dy * station_offset,
                )
                if not boundary.covers(point):
                    continue
                rows.append(
                    {
                        "sample_id": f"PLN-INF-{number:04d}",
                        "corridor_id": corridor.corridor_id,
                        "grid_line": f"L{line_index + 1:02d}",
                        "line_spacing_m": line_spacing_m,
                        "station_spacing_m": station_spacing_m,
                        "reason_for_infill": (
                            "anomaly open at coverage edge"
                            if open_any
                            else "anomaly defined by few stations"
                        ),
                        "qaqc_type": "blind QC slot (CRM / blank / duplicate)" if qc_slot else "",
                        "field_status": "PLANNED",
                        **_design_metadata(
                            [("target", owner), ("corridor", corridor)],
                            {
                                "orientation_basis": "Grid stations cross the interpreted corridor trend.",
                                "line_spacing_m": line_spacing_m,
                                "station_spacing_m": station_spacing_m,
                                "measurement_state": "Proposed station; no sample or analysis exists.",
                            },
                        ),
                        "geometry": point,
                    }
                )
    return (
        gpd.GeoDataFrame(rows, geometry="geometry", crs=targets.crs)  # ty: ignore[no-matching-overload]
        if rows
        else empty_infill_points(targets.crs)
    )


def intercept_description(collar) -> str:
    """The planned downhole interval in words, saying when the assumed body outruns the hole."""

    if getattr(collar, "target_intercept_status", "") == "NO_INTERSECTION":
        return "No planned intersection: the hole does not reach the assumed body."
    text = (
        f"{float(collar.target_intercept_from_m):.0f}-"
        f"{float(collar.target_intercept_to_m):.0f} m downhole"
    )
    if bool(getattr(collar, "target_intercept_truncated", False)):
        text += "; the assumed body continues past the planned end of hole"
    return text


def propose_drill_collars(
    trenches: gpd.GeoDataFrame,
    targets: gpd.GeoDataFrame,
    boundary,
    *,
    dip_deg: float = -60.0,
    standoff_m: float = 50.0,
) -> gpd.GeoDataFrame:
    """Candidate scout collars behind each highest-priority trench of a GO target.

    The hole stands off the anomaly on the trench line and drills back across the trend at the
    conventional scout dip, planned deep enough to pass under the anomaly with margin. It is a
    review candidate: the methodology forbids approval before trenching, geophysics, access,
    HSE, permit and budget all close, and the record says so on every row.
    """

    import geopandas as gpd
    import numpy as np
    from shapely.geometry import LineString, Point

    if not math.isfinite(dip_deg) or not -90.0 < dip_deg < 0.0:
        raise ValueError("Scout dip must be finite and between -90 and 0 degrees.")
    if not math.isfinite(standoff_m) or standoff_m < 0:
        raise ValueError("Scout standoff must be finite and non-negative.")

    go_targets = _qualified_rows(targets[targets["decision"] == "GO"])
    rows = []
    if trenches.empty or "target_id" not in trenches.columns:
        return empty_collars(targets.crs)
    for _, target in go_targets.iterrows():
        owned = _qualified_rows(trenches[trenches["target_id"] == target["target_id"]])
        if not len(owned):
            continue
        trench = owned.sort_values("priority").iloc[0]
        centre = trench.geometry.centroid
        azimuth = float(trench["azimuth_deg"])
        dx, dy = _direction(azimuth)
        collar = Point(centre.x - dx * standoff_m, centre.y - dy * standoff_m)
        anomaly_width = float(trench["length_m"]) / 1.5
        horizontal_reach = standoff_m + anomaly_width
        depth = float(
            np.clip(horizontal_reach / math.cos(math.radians(abs(dip_deg))) + 50.0, 150.0, 250.0)
        )
        reach = depth * math.cos(math.radians(abs(dip_deg)))
        end_easting = collar.x + dx * reach
        end_northing = collar.y + dy * reach
        trace = LineString([(collar.x, collar.y), (end_easting, end_northing)])
        if not boundary.covers(collar) or not boundary.covers(trace):
            continue
        # The provisional body spans the horizontal interval [standoff, standoff + width] ahead
        # of the collar; a hole at this dip crosses it over downhole lengths scaled by
        # 1 / cos(dip) at both ends. Adding the horizontal width downhole would understate it.
        secant = 1.0 / math.cos(math.radians(abs(dip_deg)))
        intercept_from = standoff_m * secant
        intercept_end = horizontal_reach * secant
        intercept_to = min(depth, intercept_end)
        intersects = intercept_from < intercept_to
        rows.append(
            {
                "drill_hole_id": f"SC-{len(rows) + 1:02d}",
                "target_id": target["target_id"],
                "easting": round(collar.x, 1),
                "northing": round(collar.y, 1),
                "rl_m": None,
                "azimuth_deg": round(azimuth, 1),
                "dip_deg": dip_deg,
                "planned_depth_m": round(depth, 0),
                "end_easting": round(end_easting, 1),
                "end_northing": round(end_northing, 1),
                "target_intercept_from_m": round(intercept_from, 0) if intersects else None,
                "target_intercept_to_m": round(intercept_to, 0) if intersects else None,
                "target_intercept_truncated": bool(intersects and intercept_end > depth),
                "target_intercept_status": "INTERSECTION" if intersects else "NO_INTERSECTION",
                "target_rationale": str(trench["reason_for_trench"]),
                "expected_mineralization": str(trench["expected_mineralization"]),
                "section_line": trench["trench_id"],
                "access_condition": UNVERIFIED,
                "drill_pad_condition": UNVERIFIED,
                "water_source": UNVERIFIED,
                "hse_risk": UNVERIFIED,
                "permit_status": PENDING_APPROVAL,
                "rehabilitation_plan": REHABILITATION,
                "estimated_cost": None,
                "priority": int(target.get("final_rank", 0)) or len(rows) + 1,
                "decision": "PROPOSED - prerequisites open; see readiness matrix",
                **_design_metadata(
                    [("target", target), ("trench", trench)],
                    {
                        "target_geometry_basis": "Assumed vertical slab inferred from trench plan width; no measured subsurface body.",
                        "trajectory_basis": "Straight scout path; no measured downhole survey.",
                        "azimuth_reference": "grid north",
                        "dip_convention": "degrees below horizontal, negative downward",
                        "dip_deg": dip_deg,
                        "standoff_m": standoff_m,
                        "vertical_basis": "Collar elevation and vertical datum unrecorded; plan-view geometry only.",
                        "terrain_rig_access": "Unverified; these proposals do not establish rig or terrain feasibility.",
                    },
                ),
                "geometry": collar,
            }
        )
    return (
        gpd.GeoDataFrame(rows, geometry="geometry", crs=targets.crs)  # ty: ignore[no-matching-overload]
        if rows
        else empty_collars(targets.crs)
    )


def drill_traces(collars: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Plan-view traces of the proposed holes: collar to planned end-of-hole."""

    import geopandas as gpd
    from shapely.geometry import LineString

    rows = [
        {
            "drill_hole_id": collar.drill_hole_id,
            "target_id": collar.target_id,
            "planned_depth_m": collar.planned_depth_m,
            "dip_deg": collar.dip_deg,
            **_design_metadata(
                [("collar", collar)],
                json.loads(getattr(collar, "design_assumptions_json", "{}"))
                or {
                    "trajectory_basis": "Straight plan-view proposed trace; elevation and downhole deviation unrecorded.",
                },
            ),
            "geometry": LineString(
                [
                    (collar.geometry.x, collar.geometry.y),  # ty: ignore[unresolved-attribute]
                    (collar.end_easting, collar.end_northing),
                ]
            ),
        }
        for collar in _qualified_rows(collars).itertuples()
    ]
    return (
        gpd.GeoDataFrame(rows, geometry="geometry", crs=collars.crs)  # ty: ignore[no-matching-overload]
        if rows
        else empty_drill_traces(collars.crs)
    )


def readiness_matrix(targets: gpd.GeoDataFrame) -> pd.DataFrame:
    """The scout-drill gate per advancing target, with nothing marked done that is not.

    Trenching, geophysics, access, HSE, permits and budget do not exist yet in this project;
    the matrix says PENDING for each, so drill readiness resolves to CONDITIONAL_DRILL for the
    strongest targets and HOLD elsewhere. DRILL_READY is impossible until the ground work
    closes - which is the source's rule, not caution.
    """

    import pandas as pd

    rows = []
    for _, target in targets[targets["decision"].isin(("GO", "CONDITIONAL_GO"))].iterrows():
        state = {
            "surface_mineralization": (
                "PASS" if int(target.get("mineralized_observations", 0)) else "WARNING"
            ),
            "lab_assay_support": (
                # Assayed means a laboratory row exists, not merely that a point was walked.
                "PASS" if int(target.get("assayed_samples_inside", 0) or 0) else "WARNING"
            ),
            "geological_control": "PASS" if float(target.get("geology_score", 0)) else "WARNING",
            "structure_defined": "PASS" if float(target.get("structure_score", 0)) else "WARNING",
            "target_geometry": (
                "PASS" if bool(target.get("trench_candidate_inside")) else "WARNING"
            ),
            "trench_complete": "PENDING",
            "geophysics_complete": "PENDING",
            "access": "PENDING",
            "hse": "PENDING",
            "permit": "PENDING",
            "budget": "PENDING",
        }
        core_pass = all(
            state[key] == "PASS"
            for key in (
                "surface_mineralization",
                "lab_assay_support",
                "geological_control",
                "structure_defined",
                "target_geometry",
            )
        )
        readiness = "CONDITIONAL_DRILL" if core_pass and target["decision"] == "GO" else "HOLD"
        qualification = _qualification(target)
        if qualification == "excluded":
            readiness = "HOLD"
            for key in READINESS_CRITERIA[:5]:
                state[key] = "EXCLUDED_EVIDENCE"
        rows.append(
            {
                "target_id": target["target_id"],
                **state,
                "drill_readiness": readiness,
                "qualification_state": qualification,
                "source_context_json": json.dumps(
                    _contexts(target, "target"), allow_nan=False, sort_keys=True
                ),
            }
        )
    return pd.DataFrame(
        rows,
        columns=[
            "target_id",
            *READINESS_CRITERIA,
            "drill_readiness",
            "qualification_state",
            "source_context_json",
        ],
    )


def work_quantities(
    trenches: gpd.GeoDataFrame,
    ip_lines: gpd.GeoDataFrame,
    magnetic_lines: gpd.GeoDataFrame,
    infill: gpd.GeoDataFrame,
    collars: gpd.GeoDataFrame,
) -> pd.DataFrame:
    """Budget quantities from the proposed geometry; costs stay for the commercial contracts.

    Execution order encodes the source's sequence: field verification precedes ground
    disturbance, trench and geophysics precede the drill decision, drilling comes last.
    """

    import pandas as pd

    rows = [
        {
            "sequence": 1,
            "work_type": "field_verification",
            "quantity": len(trenches) + len(ip_lines) + len(magnetic_lines),
            "unit": "site visit",
            "dependency": "",
        },
        {
            "sequence": 2,
            "work_type": "trench_excavation",
            "quantity": round(float(trenches["length_m"].sum()), 0) if len(trenches) else 0,
            "unit": "m",
            "dependency": "field_verification; permits",
        },
        {
            "sequence": 2,
            "work_type": "infill_soil_sampling",
            "quantity": len(infill),
            "unit": "sample",
            "dependency": "field_verification",
        },
        {
            "sequence": 3,
            "work_type": "ip_resistivity",
            "quantity": round(float(ip_lines["length_m"].sum()) / 1000.0, 1)
            if len(ip_lines)
            else 0,
            "unit": "line-km",
            "dependency": "field_verification; permits",
        },
        {
            "sequence": 3,
            "work_type": "magnetics",
            "quantity": round(float(magnetic_lines["length_m"].sum()) / 1000.0, 1)
            if len(magnetic_lines)
            else 0,
            "unit": "line-km",
            "dependency": "field_verification",
        },
        {
            "sequence": 4,
            "work_type": "scout_drilling",
            "quantity": round(float(collars["planned_depth_m"].sum()), 0) if len(collars) else 0,
            "unit": "m",
            "dependency": "trench_excavation; ip_resistivity; permits; budget approval",
        },
    ]
    frame = pd.DataFrame(rows)
    frame["unit_cost"] = None
    frame["estimated_cost"] = None
    frame["permit_status"] = PENDING_APPROVAL
    frame["approval_status"] = PENDING_APPROVAL
    return frame
