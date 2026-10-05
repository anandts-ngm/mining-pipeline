"""Cross-anomaly trench lines with explicit excavation-depth assumptions."""

import json
from dataclasses import dataclass

import geopandas as gpd
import numpy as np
import pandas as pd
from scipy.sparse.csgraph import connected_components
from scipy.spatial import KDTree
from shapely.geometry import LineString, Point

from mining_pipeline.core.drilling.evidence import planning_records
from mining_pipeline.core.interpretation.followup_planning import _longest_line_inside, line_at
from mining_pipeline.core.trenching.evidence import ShallowModelEvidence


@dataclass(frozen=True)
class TrenchSettings:
    cluster_distance_m: float = 125
    minimum_length_m: float = 60
    maximum_length_m: float = 300
    shoulder_m: float = 25
    sampling_interval_m: float = 2
    station_interval_m: float = 10
    maximum_surface_slope_deg: float = 20
    slope_half_baseline_m: float = 12.5
    shallow_model_depth_m: float = 100
    model_orientation_radius_m: float = 200
    ip_weight: float = 10
    magnetic_weight: float = 5
    excavation_depth_m: float | None = None
    floor_width_m: float | None = None

    def __post_init__(self):
        values = [
            self.cluster_distance_m,
            self.minimum_length_m,
            self.maximum_length_m,
            self.shoulder_m,
            self.sampling_interval_m,
            self.station_interval_m,
            self.slope_half_baseline_m,
            self.shallow_model_depth_m,
            self.model_orientation_radius_m,
        ]
        if (
            any(not np.isfinite(v) or v <= 0 for v in values)
            or self.minimum_length_m > self.maximum_length_m
        ):
            raise ValueError("trench distances must be positive and length limits ordered")
        for v in (self.excavation_depth_m, self.floor_width_m):
            if v is not None and (not np.isfinite(v) or v <= 0):
                raise ValueError("excavation dimensions must be positive when supplied")
        if (
            not np.isfinite(self.maximum_surface_slope_deg)
            or not 0 <= self.maximum_surface_slope_deg < 90
        ):
            raise ValueError("surface slope limit must be finite and between 0 and 90 degrees")
        if any(not np.isfinite(w) or w < 0 for w in (self.ip_weight, self.magnetic_weight)):
            raise ValueError("geophysical weights must be finite and nonnegative")


def _empty(epsg, rejected):
    text = [
        "trench_id",
        "elements",
        "sample_ids",
        "near_line_sample_ids",
        "orientation_basis",
        "depth_basis",
        "linked_drill",
        "expected_test",
        "nearby_historical_holes",
        "approval_status",
        "geophysical_models",
        "model_evidence",
        "source_observation_records",
        "evidence_role",
        "design_assumptions",
    ]
    numeric = [
        "priority",
        "cluster",
        "azimuth_deg",
        "start_easting",
        "start_northing",
        "end_easting",
        "end_northing",
        "start_rl_m",
        "end_rl_m",
        "start_longitude",
        "start_latitude",
        "end_longitude",
        "end_latitude",
        "length_m",
        "maximum_slope_deg",
        "maximum_longitudinal_slope_deg",
        "surface_samples",
        "samples_within_25m",
        "sampling_interval_m",
        "excavation_depth_m",
        "floor_width_m",
        "rectangular_volume_m3",
        "search_utility",
        "ip_support_fraction",
        "magnetic_support_fraction",
        "ip_target_fraction",
        "magnetic_target_fraction",
        "ip_strength",
        "magnetic_strength",
        "ip_contribution",
        "magnetic_contribution",
        "shallow_model_depth_m",
    ]
    columns: dict[str, pd.Series] = {k: pd.Series([], dtype="object") for k in text}
    columns.update({k: pd.Series(dtype="float64") for k in numeric})
    trenches = gpd.GeoDataFrame(columns, geometry=[], crs=epsg)  # ty: ignore[no-matching-overload]
    stations = gpd.GeoDataFrame(
        {
            "trench_id": pd.Series(dtype="object"),
            **{
                k: pd.Series(dtype="float64") for k in ("chainage_m", "easting", "northing", "rl_m")
            },
        },
        geometry=[],
        crs=epsg,
    )  # ty: ignore[no-matching-overload]
    return trenches, stations, pd.DataFrame(rejected)


def plan_trenches(
    evidence, *, boundary, terrain, epsg, settings=TrenchSettings(), holes=None, volumes=()
):
    from pyproj import Transformer
    from shapely import intersects_xy

    chemistry = planning_records(evidence.chemistry)
    selected = chemistry[chemistry.anomalous & chemistry.element.isin(evidence.elements)].copy()
    selected = selected[intersects_xy(boundary, selected.easting, selected.northing)]
    if (selected.groupby("sample_id")[["easting", "northing"]].nunique() > 1).any().any():
        raise ValueError("conflicting coordinates for a trench sample station")
    stations = selected.groupby("sample_id", as_index=False, sort=True).agg(
        easting=("easting", "first"),
        northing=("northing", "first"),
        has_laboratory=("method", lambda methods: "laboratory" in set(methods)),
    )
    if stations.empty:
        return _empty(
            epsg,
            [
                {
                    "reason": "No located surface anomalies in the planning area",
                    "surface_records_evaluated": len(chemistry),
                }
            ],
        )
    enabled = [
        v
        for v in volumes
        if (settings.ip_weight if v.family == "ip" else settings.magnetic_weight) > 0
    ]
    geophysics = ShallowModelEvidence(enabled, terrain, settings.shallow_model_depth_m)
    xy = stations[["easting", "northing"]].to_numpy(float)
    tree = KDTree(xy)
    graph = tree.sparse_distance_matrix(tree, settings.cluster_distance_m, output_type="coo_matrix")
    _, labels = connected_components(graph, directed=False)
    rows: list[dict] = []
    station_rows: list[dict] = []
    rejected: list[dict] = []
    transform = Transformer.from_crs(epsg, 4326, always_xy=True)
    for cluster in sorted(set(labels)):
        subset = stations.iloc[np.flatnonzero(labels == cluster)]
        points = subset[["easting", "northing"]].to_numpy(float)
        median = np.median(points, axis=0)
        centre = points[np.argmin(np.linalg.norm(points - median, axis=1))]
        contributions = {k: float(v[0]) for k, v in evidence.contributions(centre).items()}
        if len(subset) < 2 and not subset.has_laboratory.any():
            rejected.append(
                {
                    "cluster": int(cluster),
                    "samples": ", ".join(subset.sample_id),
                    "reason": "Isolated pXRF response: collect a confirmatory rock/channel sample before excavation",
                    "easting": centre[0],
                    "northing": centre[1],
                }
            )
            continue
        azimuths, basis = [0.0, 90.0], "Crossed scout lines: surface trend is unresolved"
        if len(points) >= 3:
            _, singular, vectors = np.linalg.svd(points - points.mean(axis=0), full_matrices=False)
            if singular[0] > 1.5 * max(singular[1], 1):
                along = vectors[0]
                azimuths = [(np.degrees(np.arctan2(along[0], along[1])) + 90) % 180]
                basis = "Perpendicular to the principal trend of located surface anomalies"
        ids = set(subset.sample_id)
        source_columns = [
            key
            for key in (
                "sample_id",
                "source_id",
                "source_record_ordinal",
                "original_record_locator",
                "source_contract_fingerprint",
                "acquisition_ids",
                "method",
                "element",
                "unit",
                "qaqc",
                "uncertainty",
                "decision_use",
            )
            if key in selected
        ]
        source_context = (
            selected.loc[selected.sample_id.isin(ids), source_columns]
            .sort_values(source_columns, kind="stable")
            .to_json(orient="records")
        )
        elements = ", ".join(sorted(selected.loc[selected.sample_id.isin(ids), "element"].unique()))
        designs = [(a, basis) for a in azimuths]
        crossings = dict(
            geophysics.crossing_directions(centre, settings.model_orientation_radius_m)
        )
        designs.extend(
            (bearing, f"Across shallow supported {name} trend")
            for name, bearing in crossings.items()
        )
        cluster_rows: list[dict] = []
        # Every candidate remains anchored to a measured anomaly; models refine its test direction.
        alternatives = [
            (anchor, azimuth, rationale) for anchor in points for azimuth, rationale in designs
        ]
        for anchor, azimuth, rationale in alternatives:
            direction = np.array([np.sin(np.radians(azimuth)), np.cos(np.radians(azimuth))])
            offsets = (points - anchor) @ direction
            length = float(
                np.clip(
                    2 * np.max(np.abs(offsets)) + 2 * settings.shoulder_m,
                    settings.minimum_length_m,
                    settings.maximum_length_m,
                )
            )
            line = _longest_line_inside(
                line_at(float(anchor[0]), float(anchor[1]), float(azimuth), length), boundary
            )
            if line is None or line.length < settings.minimum_length_m:
                rejected.append(
                    {
                        "cluster": int(cluster),
                        "reason": "Insufficient continuous line inside the planning boundary",
                    }
                )
                continue
            if line.distance(Point(float(anchor[0]), float(anchor[1]))) > 1e-5:
                rejected.append(
                    {
                        "cluster": int(cluster),
                        "reason": "Boundary clipping separated the line from its supporting anomaly",
                    }
                )
                continue
            distances = np.linspace(
                0, line.length, max(3, int(np.ceil(line.length / settings.station_interval_m)) + 1)
            )
            coords = np.array([line.interpolate(d).coords[0] for d in distances])
            elevations = terrain(coords[:, 0], coords[:, 1])
            longitudinal = np.degrees(np.arctan(np.abs(np.diff(elevations)) / np.diff(distances)))
            h = settings.slope_half_baseline_m
            dx = (
                terrain(coords[:, 0] + h, coords[:, 1]) - terrain(coords[:, 0] - h, coords[:, 1])
            ) / (2 * h)
            dy = (
                terrain(coords[:, 0], coords[:, 1] + h) - terrain(coords[:, 0], coords[:, 1] - h)
            ) / (2 * h)
            slopes = np.degrees(np.arctan(np.hypot(dx, dy)))
            if (
                not np.isfinite(elevations).all()
                or not np.isfinite(slopes).all()
                or np.max(slopes) > settings.maximum_surface_slope_deg
            ):
                rejected.append(
                    {
                        "cluster": int(cluster),
                        "reason": "Terrain is missing or exceeds configured excavation-screening slope",
                    }
                )
                continue
            start, end = coords[0], coords[-1]
            depth, width = settings.excavation_depth_m, settings.floor_width_m
            near_hole = ""
            if holes is not None and len(holes):
                ds = np.hypot(holes.aim_easting - centre[0], holes.aim_northing - centre[1])
                if ds.min() <= 300:
                    near_hole = str(holes.loc[ds.idxmin(), "drill_hole_id"])
            description = evidence.describe(anchor)
            close_samples = [
                sid
                for sid, xy in zip(subset.sample_id, points, strict=True)
                if line.distance(Point(float(xy[0]), float(xy[1]))) <= 25
            ]
            model_evidence = geophysics.evaluate(coords, azimuth=azimuth, crossings=crossings)
            model_evidence["ip_contribution"] = settings.ip_weight * model_evidence["ip_strength"]
            model_evidence["magnetic_contribution"] = (
                settings.magnetic_weight * model_evidence["magnetic_strength"]
            )
            cluster_rows.append(
                {
                    "evidence_role": "planned_design",
                    "source_observation_records": source_context,
                    "design_assumptions": json.dumps(
                        {
                            "slope_baseline_m": 2 * settings.slope_half_baseline_m,
                            "slope_limit_deg": settings.maximum_surface_slope_deg,
                            "sampling_interval_m": settings.sampling_interval_m,
                            "excavation_depth_m": depth,
                            "floor_width_m": width,
                            "subsurface_extent": "unmeasured",
                            "model_use": "Qualified shallow model cells refine direction; model fit does not establish bedrock depth or grade",
                        }
                    ),
                    "cluster": int(cluster),
                    "azimuth_deg": azimuth,
                    "start_easting": start[0],
                    "start_northing": start[1],
                    "end_easting": end[0],
                    "end_northing": end[1],
                    "start_rl_m": elevations[0],
                    "end_rl_m": elevations[-1],
                    "start_longitude": transform.transform(*start)[0],
                    "start_latitude": transform.transform(*start)[1],
                    "end_longitude": transform.transform(*end)[0],
                    "end_latitude": transform.transform(*end)[1],
                    "length_m": line.length,
                    "maximum_slope_deg": float(np.max(slopes)),
                    "maximum_longitudinal_slope_deg": float(np.max(longitudinal)),
                    "shallow_model_depth_m": settings.shallow_model_depth_m,
                    **model_evidence,
                    "surface_samples": len(subset),
                    "samples_within_25m": len(close_samples),
                    "near_line_sample_ids": ", ".join(close_samples),
                    "elements": elements,
                    "sample_ids": ", ".join(sorted(ids)),
                    "orientation_basis": rationale,
                    "sampling_interval_m": settings.sampling_interval_m,
                    "excavation_depth_m": depth,
                    "floor_width_m": width,
                    "rectangular_volume_m3": line.length * depth * width
                    if depth and width
                    else None,
                    "depth_basis": "Supplied design assumption; verify bedrock depth"
                    if depth
                    else "Bedrock/cover depth not measured; determine by pilot exposure",
                    "linked_drill": near_hole,
                    "expected_test": description["expected_test"],
                    "nearby_historical_holes": description["nearby_historical_holes"],
                    "search_utility": sum(contributions.values())
                    + min(len(close_samples), 10)
                    + model_evidence["ip_contribution"]
                    + model_evidence["magnetic_contribution"]
                    - line.length / 100,
                    "approval_status": "automated",
                    "geometry": LineString(np.c_[coords, elevations]),
                }
            )
        chosen: list[dict] = []
        for row in sorted(
            cluster_rows,
            key=lambda r: (
                -r["search_utility"],
                r["azimuth_deg"],
                r["start_easting"],
                r["start_northing"],
            ),
        ):
            if any(
                abs((row["azimuth_deg"] - other["azimuth_deg"] + 90) % 180 - 90) < 45
                for other in chosen
            ):
                continue
            chosen.append(row)
            if len(chosen) >= len(azimuths):
                break
        rows.extend(chosen)
    if not rows:
        return _empty(epsg, rejected)
    trenches = (
        gpd.GeoDataFrame(rows, crs=epsg)  # ty: ignore[no-matching-overload]
        .sort_values(["search_utility", "cluster"], ascending=[False, True])
        .reset_index(drop=True)
    )
    trenches.insert(0, "trench_id", [f"TR-{i + 1:02d}" for i in range(len(trenches))])
    trenches.insert(1, "priority", np.arange(1, len(trenches) + 1))
    for row in trenches.to_dict("records"):
        for distance in np.r_[
            np.arange(0, row["length_m"], settings.station_interval_m), row["length_m"]
        ]:
            p = row["geometry"].interpolate(distance)
            station_rows.append(
                {
                    "trench_id": row["trench_id"],
                    "chainage_m": distance,
                    "easting": p.x,
                    "northing": p.y,
                    "rl_m": p.z,
                    "geometry": p,
                }
            )
    return trenches, gpd.GeoDataFrame(station_rows, crs=epsg), pd.DataFrame(rejected)  # ty: ignore[no-matching-overload]
