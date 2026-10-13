"""Target-driven DC/IP lines and electrode schedules in a metric projected CRS."""

from __future__ import annotations

import math
from dataclasses import dataclass
from numbers import Integral
from typing import NamedTuple

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely
from pyproj import CRS, Geod, Transformer
from shapely import force_2d, get_coordinates, get_parts, make_valid
from shapely.geometry import LineString, Point
from shapely.ops import substring


@dataclass(frozen=True)
class PlanSettings:
    line_spacing_m: float = 200.0
    electrode_spacing_m: float = 50.0
    minimum_length_m: float = 1000.0
    shoulder_m: float = 400.0
    point_radius_m: float = 150.0
    dipole_multiples: tuple[int, ...] = (1, 2)
    maximum_n: int = 6
    reciprocal_fraction: float = 0.1
    cross_lines: bool = True
    default_line_azimuth_deg: float = 0.0

    def __post_init__(self):
        for name in (
            "line_spacing_m",
            "electrode_spacing_m",
            "minimum_length_m",
            "shoulder_m",
            "point_radius_m",
        ):
            if not math.isfinite(getattr(self, name)) or getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive and finite")
        if (
            not self.dipole_multiples
            or any(
                not isinstance(v, Integral) or isinstance(v, bool) or v < 1
                for v in self.dipole_multiples
            )
            or len(set(self.dipole_multiples)) != len(self.dipole_multiples)
        ):
            raise ValueError("dipole_multiples must be distinct positive integers")
        if (
            not isinstance(self.maximum_n, Integral)
            or isinstance(self.maximum_n, bool)
            or not 1 <= self.maximum_n <= 20
        ):
            raise ValueError("maximum_n must be an integer from 1 to 20")
        if not 0 <= self.reciprocal_fraction <= 1:
            raise ValueError("reciprocal_fraction must be between zero and one")
        if not math.isfinite(self.default_line_azimuth_deg):
            raise ValueError("default_line_azimuth_deg must be finite")


def metric_crs(crs):
    parsed = CRS.from_user_input(crs)
    if not parsed.is_projected or any(a.unit_conversion_factor != 1 for a in parsed.axis_info):
        raise ValueError("IP planning requires a projected CRS with metre units")
    return parsed


def true_flags(series):
    """GeoPackage exports may store unknown flags as the literal string '<NA>'."""
    return series.astype("string").str.strip().str.lower().isin(("true", "1", "1.0"))


def target_orientation(geometry, explicit_trend=None, default_azimuth=0.0, trend_basis=None):
    """Traverse bearing and the reason for it.

    ``trend_basis`` explains a mapped trend when one is used, and otherwise why the mapped
    traces were not trusted, so the fallback no longer claims strike was unmeasured.
    """
    note = trend_basis if isinstance(trend_basis, str) and trend_basis else None
    if explicit_trend is not None and pd.notna(explicit_trend):
        if not math.isfinite(float(explicit_trend)):
            raise ValueError("target trend must be finite")
        return crossing_azimuth(float(explicit_trend)), note or "supplied geological trend"
    rectangle = geometry.minimum_rotated_rectangle
    if rectangle.geom_type != "Polygon":
        basis = "orientation unknown; configured grid plus cross-line"
        return default_azimuth % 180, f"{basis}; {note}" if note else basis
    xy = np.asarray(rectangle.exterior.coords)
    edges = np.diff(xy, axis=0)
    lengths = np.linalg.norm(edges, axis=1)
    if lengths.max() / max(lengths.min(), 1e-9) < 1.4:
        basis = "near-equidimensional target; configured grid plus cross-line"
        return default_azimuth % 180, f"{basis}; {note}" if note else basis
    dx, dy = edges[int(lengths.argmax())]
    trend = math.degrees(math.atan2(dx, dy)) % 180
    if note:
        return crossing_azimuth(trend), f"perpendicular to target long axis; {note}"
    return crossing_azimuth(
        trend
    ), "perpendicular to target long axis; geological strike unmeasured"


def crossing_azimuth(trend_azimuth_deg: float) -> float:
    """The undirected bearing that crosses a trend at right angles."""
    return (trend_azimuth_deg + 90.0) % 180.0


def line_at(x: float, y: float, azimuth_deg: float, length_m: float) -> LineString:
    """A straight line of ``length_m`` centred on (x, y) along ``azimuth_deg``."""
    theta = math.radians(azimuth_deg % 360.0)
    half_x, half_y = math.sin(theta) * length_m / 2.0, math.cos(theta) * length_m / 2.0
    return LineString([(x - half_x, y - half_y), (x + half_x, y + half_y)])


def axial_difference(first_deg: float, second_deg: float) -> float:
    """Angle between two undirected bearings, 0 to 90 degrees: 10 and 170 are 20 apart."""
    return abs((first_deg - second_deg + 90.0) % 180.0 - 90.0)


def line_bearing(line) -> float:
    """Undirected grid bearing of a straight line, 0 to 180 degrees clockwise from north."""
    (x0, y0), (x1, y1) = line.coords[0][:2], line.coords[-1][:2]
    return math.degrees(math.atan2(x1 - x0, y1 - y0)) % 180.0


class StructuralTrend(NamedTuple):
    trend_deg: float | None
    basis: str
    traces: int
    segments: int
    support_m: float
    consistency: float


def structural_trend(
    geometry,
    traces,
    *,
    search_radius_m,
    minimum_consistency,
    minimum_support_length_m=1000.0,
    minimum_traces=1,
) -> StructuralTrend:
    """Length-weighted mean strike of mapped traces within ``search_radius_m`` of a target.

    Strike is an axis, not a direction: traces at 10 and 170 degrees agree to within 20
    degrees, and a plain mean would call them 90. Doubling the angles before averaging makes
    them add constructively, and the resultant length (0 = no preferred strike, 1 = all
    parallel) measures agreement. Each segment is weighted by its length inside the search
    area times its source weight, so vertex density does not change the answer.

    Support is that weighted length, not a count: a regional fault digitised as one straight
    kilometre is as much evidence as fifty short vein segments, and counting segments would
    reject the fault. ``minimum_traces`` is only a floor on distinct traces.
    """
    area = force_2d(geometry).buffer(search_radius_m)
    nearby = traces[traces.intersects(area)]
    weights, angles, trace_count = [], [], 0
    source_weight = (
        pd.to_numeric(nearby["weight"], errors="coerce").fillna(1.0)
        if "weight" in nearby
        else pd.Series(1.0, index=nearby.index)
    )
    for trace, weight in zip(nearby.geometry, source_weight, strict=True):
        counted = False
        for part in _line_parts(force_2d(trace)):
            coords = np.asarray(part.coords)[:, :2]
            if len(coords) < 2:
                continue
            segments = shapely.linestrings(np.stack([coords[:-1], coords[1:]], axis=1))
            inside = shapely.length(shapely.intersection(segments, area))
            keep = inside > 0
            if not keep.any():
                continue
            counted = True
            delta = coords[1:] - coords[:-1]
            azimuth = np.degrees(np.arctan2(delta[:, 0], delta[:, 1])) % 180.0
            weights.extend((inside[keep] * float(weight)).tolist())
            angles.extend(azimuth[keep].tolist())
        trace_count += counted
    w = np.asarray(weights, dtype=float)
    support = float(w.sum())
    radius = f"{search_radius_m:g} m"
    supported = f"{support / 1000:.1f} km of traces within {radius}"
    if trace_count < minimum_traces:
        return StructuralTrend(
            None,
            f"mapped strike not used: {trace_count} traces within {radius}, "
            f"fewer than the {minimum_traces} required",
            trace_count,
            len(angles),
            support,
            float("nan"),
        )
    if support < minimum_support_length_m:
        return StructuralTrend(
            None,
            f"mapped strike not used: {supported}, below the "
            f"{minimum_support_length_m / 1000:.1f} km required",
            trace_count,
            len(angles),
            support,
            float("nan"),
        )
    doubled = np.radians(2.0 * np.asarray(angles))
    cosine, sine = float((w * np.cos(doubled)).sum()), float((w * np.sin(doubled)).sum())
    consistency = math.hypot(cosine, sine) / support if support > 0 else 0.0
    if consistency < minimum_consistency:
        return StructuralTrend(
            None,
            f"mapped strike not used: {supported} disagree "
            f"(consistency {consistency:.2f} below {minimum_consistency:.2f})",
            trace_count,
            len(angles),
            support,
            consistency,
        )
    trend = (math.degrees(math.atan2(sine, cosine)) / 2.0) % 180.0
    return StructuralTrend(
        trend,
        f"perpendicular to mapped geological strike {trend:.0f} deg "
        f"({supported}, consistency {consistency:.2f})",
        trace_count,
        len(angles),
        support,
        consistency,
    )


def _line_parts(geometry):
    for part in get_parts(geometry):
        if isinstance(part, LineString) and part.length > 0:
            yield part
        elif part.geom_type in {"MultiLineString", "GeometryCollection"}:
            yield from _line_parts(part)


def _frame(rows, crs):
    if not rows:
        return gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=crs)  # ty: ignore[no-matching-overload]
    return gpd.GeoDataFrame(pd.DataFrame(rows), geometry="geometry", crs=crs)  # ty: ignore[no-matching-overload]


def design_lines(targets, boundary, settings=PlanSettings()):
    """Cover every supplied target; audit short/clipped fragments instead of silently losing them.

    No workflow approval label filters the inputs. Multipart licence intersections remain
    separate lines: a cable must not bridge excluded ground just because both ends are inside.
    """
    crs = metric_crs(targets.crs)
    if targets.empty or targets.target_id.duplicated().any():
        raise ValueError("IP planning requires nonempty targets with unique target_id values")
    inside = make_valid(force_2d(boundary)).buffer(-0.01)
    if inside.is_empty:
        raise ValueError("licence has no usable interior")
    transformer = Transformer.from_crs(crs, 4326, always_xy=True)
    geod = Geod(ellps="WGS84")
    rows, audits = [], []
    for target in targets.sort_values(["priority", "target_id"]).itertuples():
        geometry = force_2d(make_valid(target.geometry))
        if geometry.geom_type in {"Point", "MultiPoint", "LineString", "MultiLineString"}:
            geometry = geometry.buffer(settings.point_radius_m)
        original_area = geometry.area
        geometry = geometry.intersection(inside)
        audit = {
            "target_id": target.target_id,
            "outside_fraction": 1 - geometry.area / max(original_area, 1e-9),
            "short_fragments": 0,
        }
        if geometry.is_empty:
            audits.append(dict(audit, status="OUTSIDE_LICENCE", lines=0))
            continue
        azimuth, basis = target_orientation(
            geometry,
            getattr(target, "trend_deg", None),
            settings.default_line_azimuth_deg,
            getattr(target, "trend_basis", None),
        )
        coords = get_coordinates(geometry)
        anchor = np.asarray(geometry.centroid.coords[0])
        theta = math.radians(azimuth)
        across = np.array([math.cos(theta), -math.sin(theta)])
        relative = coords - anchor
        cross_min, cross_max = np.min(relative @ across), np.max(relative @ across)
        count = max(1, math.ceil((cross_max - cross_min) / settings.line_spacing_m))
        actual_spacing = min(settings.line_spacing_m, (cross_max - cross_min) / count)
        offsets = (np.arange(count) - (count - 1) / 2) * actual_spacing
        cross_center = (cross_min + cross_max) / 2
        primary = [
            (anchor + across * (cross_center + offset), azimuth, "TRAVERSE") for offset in offsets
        ]
        if settings.cross_lines:
            primary.append((anchor, (azimuth + 90) % 180, "CROSS_LINE"))
        before = len(rows)
        for centre, bearing, role in primary:
            direction = np.array([math.sin(math.radians(bearing)), math.cos(math.radians(bearing))])
            projected = (coords - centre) @ direction
            centre = centre + direction * (projected.min() + projected.max()) / 2
            length = max(
                settings.minimum_length_m, float(np.ptp(projected)) + 2 * settings.shoulder_m
            )
            length = math.ceil(length / settings.electrode_spacing_m) * settings.electrode_spacing_m
            proposed = line_at(float(centre[0]), float(centre[1]), bearing, length)
            for part in _line_parts(proposed.intersection(inside)):
                if part.intersection(geometry).length < 1:
                    continue
                # GEOS may reverse an intersection. Keep increasing chainage in the stated direction.
                xy = np.array(part.coords)
                if np.dot(xy[-1] - xy[0], direction) < 0:
                    part = LineString(xy[::-1])
                intervals = int(math.floor((part.length + 1e-7) / settings.electrode_spacing_m))
                if intervals < min(settings.dipole_multiples) * 3:
                    audit["short_fragments"] += 1
                    continue
                # Rotated grid-length lines can be a fraction of a nanometre short after
                # intersection. A negative substring start means "from the end", not zero.
                trim = max(0.0, (part.length - intervals * settings.electrode_spacing_m) / 2)
                part = substring(part, trim, part.length - trim)
                if part.intersection(geometry).length < 1:
                    audit["short_fragments"] += 1
                    continue
                if any(part.hausdorff_distance(r["geometry"]) < 0.5 for r in rows):
                    continue
                x0, y0 = part.coords[0]
                x1, y1 = part.coords[-1]
                lon0, lat0 = transformer.transform(x0, y0)
                lon1, lat1 = transformer.transform(x1, y1)
                true_azimuth, _, distance = geod.inv(lon0, lat0, lon1, lat1)
                crossings = list(_line_parts(part.intersection(geometry)))
                projected_crossings = [
                    part.project(Point(xy)) for piece in crossings for xy in piece.coords
                ]
                margin = min(min(projected_crossings), part.length - max(projected_crossings))
                rows.append(
                    {
                        "line_id": f"IP-{len(rows) + 1:03d}",
                        "target_id": target.target_id,
                        "priority": target.priority,
                        "role": role,
                        "start_easting": x0,
                        "start_northing": y0,
                        "end_easting": x1,
                        "end_northing": y1,
                        "start_longitude": lon0,
                        "start_latitude": lat0,
                        "end_longitude": lon1,
                        "end_latitude": lat1,
                        "grid_azimuth_deg": bearing,
                        "true_azimuth_deg": true_azimuth % 360,
                        "length_m": part.length,
                        "geodesic_length_m": distance,
                        "electrode_spacing_m": settings.electrode_spacing_m,
                        "stations": intervals + 1,
                        "line_spacing_m": actual_spacing if role == "TRAVERSE" else None,
                        "minimum_target_shoulder_m": max(0, margin),
                        "boundary_limited": part.length < length - settings.electrode_spacing_m,
                        "deep_aperture_at_target": margin
                        >= (settings.maximum_n + 2)
                        * max(settings.dipole_multiples)
                        * settings.electrode_spacing_m
                        / 2
                        - 1e-5,
                        "orientation_basis": basis
                        if role == "TRAVERSE"
                        else "orthogonal cross-line to test off-line structure",
                        "status": "PLANNED_NOT_ACQUIRED",
                        "approval_state": "automated",
                        "geometry": part,
                    }
                )
        audits.append(
            dict(
                audit,
                status="DESIGNED" if len(rows) > before else "NO_FEASIBLE_LINE",
                lines=len(rows) - before,
            )
        )
    return _frame(rows, crs), pd.DataFrame(audits)


def electrode_stations(lines, terrain=None):
    rows = []
    for line in lines.itertuples():
        for index in range(line.stations):
            chainage = index * line.electrode_spacing_m
            point = line.geometry.interpolate(chainage)
            rows.append(
                {
                    "station_id": f"{line.line_id}-E{index:04d}",
                    "line_id": line.line_id,
                    "station_index": index,
                    "chainage_m": chainage,
                    "easting": point.x,
                    "northing": point.y,
                    "geometry": point,
                }
            )
    frame = _frame(rows, lines.crs)
    if frame.empty:
        raise ValueError("no feasible electrode stations")
    lon, lat = Transformer.from_crs(lines.crs, 4326, always_xy=True).transform(
        frame.easting, frame.northing
    )
    frame["longitude"], frame["latitude"] = lon, lat
    frame["elevation_m"] = terrain(frame.easting, frame.northing) if terrain else np.nan
    frame["elevation_status"] = np.where(
        np.isfinite(frame.elevation_m), "DEM_ESTIMATE_NOT_SURVEYED", "NOT_AVAILABLE"
    )
    return frame


def dipole_schedule(lines, settings=PlanSettings()):
    """Electrode indices only: no synthetic observation or apparent chargeability is invented."""
    rows = []
    for line in lines.itertuples():
        forward = []
        for multiple in sorted(settings.dipole_multiples):
            for n in range(1, settings.maximum_n + 1):
                span = (n + 2) * multiple
                for a in range(line.stations - span):
                    forward.append(
                        {
                            "line_id": line.line_id,
                            "a_index": a,
                            "b_index": a + multiple,
                            "m_index": a + (n + 1) * multiple,
                            "n_index": a + span,
                            "dipole_m": multiple * settings.electrode_spacing_m,
                            "separation_n": n,
                            "role": "FORWARD",
                            "reciprocal_of": "",
                        }
                    )
        for row in forward:
            row["reading_id"] = f"{line.line_id}-Q{len(rows) + 1:07d}"
            rows.append(row)
        reciprocal_count = math.ceil(len(forward) * settings.reciprocal_fraction)
        indices = (
            np.linspace(0, len(forward) - 1, reciprocal_count, dtype=int)
            if reciprocal_count
            else []
        )
        for index in indices:
            original = forward[index]
            rows.append(
                dict(
                    original,
                    reading_id=f"{line.line_id}-Q{len(rows) + 1:07d}",
                    a_index=original["m_index"],
                    b_index=original["n_index"],
                    m_index=original["a_index"],
                    n_index=original["b_index"],
                    role="RECIPROCAL",
                    reciprocal_of=original["reading_id"],
                )
            )
    return pd.DataFrame(rows)


def coverage_audit(targets, lines, settings=PlanSettings()):
    rows = []
    for target in targets.itertuples():
        shape = target.geometry
        touching = lines[lines.intersects(shape)]
        near = lines[lines.distance(shape) <= settings.line_spacing_m / 2 + 0.01]
        components = [part for part in get_parts(shape) if not part.is_empty]
        crossed_components = sum(bool(lines.intersects(part).any()) for part in components)
        rows.append(
            {
                "target_id": target.target_id,
                "crossing_lines": ";".join(touching.line_id),
                "nearby_lines": ";".join(near.line_id),
                "nearest_line_m": float(lines.distance(shape).min()),
                "crossed": not touching.empty,
                "components": len(components),
                "crossed_components": crossed_components,
                "all_components_crossed": crossed_components == len(components),
            }
        )
    return pd.DataFrame(rows)
