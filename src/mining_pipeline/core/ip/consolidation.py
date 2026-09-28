"""Straight reconnaissance traverses maximising actual target-component intersections."""

from __future__ import annotations

import math

import geopandas as gpd
import numpy as np
import pandas as pd
from pyproj import Geod, Transformer
from shapely import force_2d, get_parts, make_valid
from shapely.geometry import Point
from shapely.ops import substring, unary_union

from mining_pipeline.core.interpretation.followup_planning import crossing_azimuth, line_at
from mining_pipeline.core.ip.planning import (
    _line_parts,
    axial_difference,
    line_bearing,
    metric_crs,
    target_orientation,
)

STRIKE_BASIS = "perpendicular to mapped geological strike"


def consolidated_lines(
    targets,
    boundary,
    settings,
    *,
    maximum_length_m=15000.0,
    minimum_crossing_m=30.0,
    strike_tolerance_deg=30.0,
):
    """Greedy coverage over pairwise and total-least-squares candidate directions.

    Count disconnected ground footprints once, even when target hypotheses overlap. Full
    coverage means crossing every component, not just touching one piece of a district zone.
    This finite candidate search is a heuristic, not a proven global minimum survey design.

    Targets carrying a mapped ``trend_deg`` add strike-normal candidates, and among options
    that cover the same ground a line within ``strike_tolerance_deg`` of those components'
    strike-normal is preferred. Without trends every candidate is equally compatible, so the
    selection is unchanged.
    """
    crs = metric_crs(targets.crs)
    if targets.empty or targets.target_id.duplicated().any():
        raise ValueError("consolidation requires nonempty unique targets")
    if (
        not np.isfinite([maximum_length_m, minimum_crossing_m]).all()
        or maximum_length_m < settings.minimum_length_m
        or minimum_crossing_m <= 0
    ):
        raise ValueError("invalid consolidated line length or crossing threshold")
    if not 0 < strike_tolerance_deg <= 90:
        raise ValueError("strike_tolerance_deg must be in (0, 90]")
    inside = make_valid(force_2d(boundary)).buffer(-0.01)
    trends = {}
    if "trend_deg" in targets:
        values = pd.to_numeric(targets.trend_deg, errors="coerce").astype(float)
        trends = {
            target_id: float(value)
            for target_id, value in zip(targets.target_id, values, strict=True)
            if np.isfinite(value)
        }
    components = []
    for target in targets.sort_values("target_id").itertuples():
        for i, geom in enumerate(get_parts(target.geometry.intersection(inside)), 1):
            if geom.area <= 0:
                continue
            components.append(
                {
                    "component_id": f"{target.target_id}:{i}",
                    "target_id": target.target_id,
                    "priority": int(target.priority),
                    "trend_deg": trends.get(target.target_id),
                    "geometry": geom,
                }
            )
    if not components:
        raise ValueError("no supported target components lie in licence")
    footprints = list(get_parts(targets.geometry.union_all().intersection(inside)))
    footprint_trends = []
    for footprint in footprints:
        overlaps = [
            (footprint.intersection(target.geometry).area, trends[target.target_id])
            for target in targets.itertuples()
            if target.target_id in trends
        ]
        overlaps = [item for item in overlaps if item[0] > 0]
        footprint_trends.append(max(overlaps)[1] if overlaps else None)
    points = np.array([list(g.representative_point().coords)[0] for g in footprints])
    mean = points.mean(axis=0)
    if len(points) > 1:
        direction = np.linalg.svd(points - mean, full_matrices=False)[2][0]
        tls_bearing = math.degrees(math.atan2(*direction)) % 180
    else:
        tls_bearing = settings.default_line_azimuth_deg
    span = math.hypot(inside.bounds[2] - inside.bounds[0], inside.bounds[3] - inside.bounds[1]) * 3
    candidates, seen = [], set()

    def candidate(anchor, bearing, basis):
        theta = math.radians(bearing)
        direction = np.array([math.sin(theta), math.cos(theta)])
        normal = np.array([direction[1], -direction[0]])
        key = (round(bearing % 180, 3), round(float(anchor @ normal), 1))
        if key in seen:
            return
        seen.add(key)
        proposed = line_at(float(anchor[0]), float(anchor[1]), bearing, span)
        for piece in _line_parts(proposed.intersection(inside)):
            # Long licence chords are evaluated as moving windows anchored on target centres.
            centres = [
                piece.project(Point(p))
                for p in points
                if piece.distance(Point(p)) < settings.point_radius_m
            ]
            windows = (
                [piece]
                if piece.length <= maximum_length_m
                else [
                    substring(
                        piece,
                        max(0.0, min(c - maximum_length_m / 2, piece.length - maximum_length_m)),
                        max(0.0, min(c - maximum_length_m / 2, piece.length - maximum_length_m))
                        + maximum_length_m,
                    )
                    for c in centres
                ]
            )
            for window in windows:
                hits = [
                    i
                    for i, c in enumerate(components)
                    if window.intersection(c["geometry"]).length >= minimum_crossing_m
                ]
                if not hits:
                    continue
                crossings = [
                    window.project(Point(xy))
                    for i in hits
                    for part in _line_parts(window.intersection(components[i]["geometry"]))
                    for xy in part.coords
                ]
                lo, hi = min(crossings), max(crossings)
                needed = max(settings.minimum_length_m, hi - lo + 2 * settings.shoulder_m)
                length = min(
                    math.ceil(needed / settings.electrode_spacing_m) * settings.electrode_spacing_m,
                    math.floor((window.length + 1e-7) / settings.electrode_spacing_m)
                    * settings.electrode_spacing_m,
                )
                if length < 3 * settings.electrode_spacing_m:
                    continue
                start = max(0.0, min((lo + hi - length) / 2, window.length - length))
                line = substring(window, start, start + length)
                hits = [
                    i
                    for i, c in enumerate(components)
                    if line.intersection(c["geometry"]).length >= minimum_crossing_m
                ]
                ground = {
                    i
                    for i, g in enumerate(footprints)
                    if line.intersection(g).length >= minimum_crossing_m
                }
                if hits:
                    candidates.append(
                        (line, set(hits), ground, basis, piece, window.length < piece.length - 0.01)
                    )

    for i, p in enumerate(points):
        # First, so a coincident geometric candidate cannot claim the key with a weaker basis.
        mapped_trend = footprint_trends[i]
        if mapped_trend is not None:
            candidate(p, crossing_azimuth(mapped_trend), STRIKE_BASIS)
        candidate(p, tls_bearing, "orthogonal regression / total least squares candidate")
        bearing, _ = target_orientation(footprints[i], None, settings.default_line_azimuth_deg)
        for angle in (bearing, bearing + 90):
            candidate(p, angle % 180, "target-axis crossing candidate")
        for other in points[i + 1 :]:
            delta = other - p
            candidate(
                (p + other) / 2,
                math.degrees(math.atan2(*delta)) % 180,
                "pairwise target alignment candidate",
            )

    def compatibility(line, indices):
        mapped = [components[i]["trend_deg"] for i in indices]
        mapped = [trend for trend in mapped if trend is not None]
        if not mapped:
            return 1.0
        bearing = line_bearing(line)
        return sum(
            axial_difference(bearing, crossing_azimuth(trend)) <= strike_tolerance_deg + 1e-9
            for trend in mapped
        ) / len(mapped)

    uncovered = set(range(len(components)))
    picked = []
    while uncovered:
        viable = [c for c in candidates if c[1] & uncovered]
        if not viable:
            raise ValueError(
                "no feasible consolidated traverse crosses components: "
                + ",".join(str(components[i]["component_id"]) for i in sorted(uncovered))
            )

        def score(c, uncovered=uncovered):
            new = c[1] & uncovered
            # Equal ground areas first; overlapping named zones must not inflate coverage.
            union = unary_union([components[i]["geometry"] for i in new])
            count = len(list(get_parts(union)))
            priority = sum(1 / math.sqrt(components[i]["priority"]) for i in new)
            return (count, compatibility(c[0], new), priority, -c[0].length)

        best = max(viable, key=score)
        picked.append(best)
        uncovered -= best[1]
    transformer, geod = Transformer.from_crs(crs, 4326, always_xy=True), Geod(ellps="WGS84")
    rows, coverage = [], []
    for i, (line, hits, ground, basis, available, capped) in enumerate(picked, 1):
        x0, y0 = line.coords[0]
        x1, y1 = line.coords[-1]
        lon0, lat0 = transformer.transform(x0, y0)
        lon1, lat1 = transformer.transform(x1, y1)
        az, _, distance = geod.inv(lon0, lat0, lon1, lat1)
        ids = sorted({components[h]["target_id"] for h in hits})
        projected = [
            line.project(Point(xy))
            for h in hits
            for part in _line_parts(line.intersection(components[h]["geometry"]))
            for xy in part.coords
        ]
        margin = min(min(projected), line.length - max(projected))
        start_chainage = available.project(Point(line.coords[0]))
        end_chainage = available.project(Point(line.coords[-1]))
        boundary_margin = min(
            start_chainage + min(projected),
            available.length - end_chainage + line.length - max(projected),
        )
        row = {
            "line_id": f"IP-C{i:03d}",
            "target_id": ";".join(ids),
            "target_count": len(ids),
            "component_count": len(hits),
            "distinct_ground_areas": len(ground),
            "priority": i,
            "role": "CONSOLIDATED",
            "start_easting": x0,
            "start_northing": y0,
            "end_easting": x1,
            "end_northing": y1,
            "start_longitude": lon0,
            "start_latitude": lat0,
            "end_longitude": lon1,
            "end_latitude": lat1,
            "grid_azimuth_deg": math.degrees(math.atan2(x1 - x0, y1 - y0)) % 360,
            "true_azimuth_deg": az % 360,
            "length_m": line.length,
            "geodesic_length_m": distance,
            "electrode_spacing_m": settings.electrode_spacing_m,
            "stations": round(line.length / settings.electrode_spacing_m) + 1,
            "minimum_target_shoulder_m": max(0.0, margin),
            "boundary_limited": boundary_margin < settings.shoulder_m - 0.01,
            "length_limited": margin < settings.shoulder_m - 0.01 and capped,
            "deep_aperture_at_target": margin
            >= (settings.maximum_n + 2)
            * max(settings.dipole_multiples)
            * settings.electrode_spacing_m
            / 2,
            "orientation_basis": basis
            + (
                "; chosen for area crossings and strike compatibility"
                if basis == STRIKE_BASIS
                else "; optimise area crossings, not measured geological strike"
            ),
            "status": "PLANNED_NOT_ACQUIRED",
            "approval_state": "automated",
            "geometry": line,
        }
        if trends:
            mapped = [h for h in hits if components[h]["trend_deg"] is not None]
            row["mapped_strike_components"] = len(mapped)
            row["strike_compatible_fraction"] = (
                compatibility(line, mapped) if mapped else float("nan")
            )
            if basis != STRIKE_BASIS and mapped:
                row["orientation_basis"] = basis + (
                    f"; optimise area crossings; crosses mapped strike within tolerance on "
                    f"{row['strike_compatible_fraction']:.0%} of mapped components"
                )
        rows.append(row)
        for h in sorted(hits):
            c = components[h]
            coverage.append(
                {
                    "line_id": row["line_id"],
                    "component_id": c["component_id"],
                    "target_id": c["target_id"],
                    "crossing_m": line.intersection(c["geometry"]).length,
                }
            )
    frame = gpd.GeoDataFrame(pd.DataFrame(rows), geometry="geometry", crs=crs)  # ty: ignore[no-matching-overload]
    return frame, pd.DataFrame(coverage)
