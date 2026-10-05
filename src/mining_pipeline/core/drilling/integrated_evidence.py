"""Bounded, source-aware evidence contributions to exploration targeting."""

from __future__ import annotations

from dataclasses import dataclass, field

import geopandas as gpd
import numpy as np
import pandas as pd
from scipy.spatial import KDTree
from shapely.geometry import Point

from mining_pipeline.core.drilling.evidence import planning_records
from mining_pipeline.core.model_support import DECISION_ELIGIBLE
from mining_pipeline.core.spatial.vector_io import to_target_crs


@dataclass
class IntegratedEvidence:
    chemistry: pd.DataFrame
    historical: pd.DataFrame = field(default_factory=pd.DataFrame)
    collars: gpd.GeoDataFrame = field(default_factory=gpd.GeoDataFrame)
    surfaces: list = field(default_factory=list)
    radius_m: float = 200
    history_radius_m: float = 300
    elements: tuple[str, ...] = ("Cu", "Mo", "Pb", "Zn", "As", "Ag", "W", "Sn")

    def contributions(self, xy):
        xy = np.atleast_2d(xy)
        result = {k: np.zeros(len(xy)) for k in ("surface", "historical", "geology")}
        chemistry = planning_records(self.chemistry)
        chemistry = chemistry[chemistry.anomalous & chemistry.element.isin(self.elements)]
        # One station contributes once, regardless of repeats, elements or instruments.
        for method, weight in (("laboratory", 20.0), ("pxrf", 10.0)):
            stations = chemistry[chemistry.method == method].drop_duplicates("sample_id")
            if len(stations):
                tree = KDTree(stations[["easting", "northing"]].to_numpy(float))
                count = np.asarray(tree.query_ball_point(xy, self.radius_m, return_length=True))
                result["surface"] = np.maximum(result["surface"], weight * np.minimum(count / 3, 1))
        history = planning_records(self.historical)
        if len(history):
            for _, hole in history.groupby("hole_id"):
                distance = np.linalg.norm(
                    xy - hole[["easting", "northing"]].iloc[0].to_numpy(float), axis=1
                )
                strength = float(hole.evidence_strength.max())
                # No downhole survey is inferred: this is nearby historical evidence only.
                score = 15 * strength * np.maximum(0, 1 - distance / self.history_radius_m)
                result["historical"] = np.maximum(result["historical"], score)
        for spec, frame in self.surfaces:
            frame = planning_records(frame)
            if spec.get("decision_use", DECISION_ELIGIBLE) != DECISION_ELIGIBLE:
                continue
            weight = float(spec.get("target_weight", 0))
            if weight <= 0 or frame.empty:
                continue
            geometry = frame.geometry.union_all()
            radius = float(spec.get("maximum_distance_m", 0))
            from shapely import distance, points

            d = distance(points(xy[:, 0], xy[:, 1]), geometry)
            strength = (d <= 1e-7).astype(float) if not radius else np.maximum(0, 1 - d / radius)
            # ASTER dates and derivative maps share an evidence family.
            result["geology"] = np.maximum(result["geology"], weight * strength)
        return result

    def describe(self, xy):
        e, n = xy
        chemistry = planning_records(self.chemistry)
        dist = np.hypot(chemistry.easting - e, chemistry.northing - n)
        local = chemistry[
            (dist <= self.radius_m) & chemistry.anomalous & chemistry.element.isin(self.elements)
        ]
        elements = sorted(local.element.unique())
        history = planning_records(self.historical)
        if len(history):
            history = history[
                np.hypot(history.easting - e, history.northing - n) <= self.history_radius_m
            ]
        names = sorted(history.hole_id.unique()) if len(history) else []
        history_elements = (
            sorted(
                history.loc[
                    (history.value_ppm >= history.anomaly_fence_ppm)
                    & (history.evidence_strength > 0),
                    "element",
                ].unique()
            )
            if len(history)
            else []
        )
        nearest_id, nearest_distance = "", float("nan")
        if len(self.collars):
            distances = self.collars.distance(Point(e, n))
            index = distances.idxmin()
            nearest_id, nearest_distance = (
                str(self.collars.loc[index, "hole_id"]),
                float(distances.loc[index]),
            )
        return {
            "surface_anomaly_elements": ", ".join(elements),
            "historical_elements": ", ".join(history_elements),
            "nearby_historical_holes": ", ".join(names),
            "nearest_historical_hole": nearest_id,
            "nearest_historical_distance_m": nearest_distance,
            "expected_test": (
                "Test continuity of "
                + ", ".join(sorted(set(elements + history_elements)))
                + " enrichment and its relation to the geophysical response"
                if elements or history_elements
                else "Determine the geological cause of the chargeability or magnetization contrast"
            ),
            "grade_prediction": "Not estimated; nearby measurements are reported separately",
        }

    def describe_hole(self, row):
        details = self.describe([row["aim_easting"], row["aim_northing"]])
        details["target_rationale"] = (
            f"{details['expected_test']}. Supported {row['source_model']} interval; "
            f"surface contribution {row['surface_contribution']:.1f}, "
            f"historical {row['historical_contribution']:.1f}, "
            f"mapped geology {row['geology_contribution']:.1f}. Nearby historic holes: "
            f"{details['nearby_historical_holes'] or 'none within configured radius'}."
        )
        return details


def load_history(spec, *, resolve, epsg):
    from mining_pipeline.core.datasets.tabular_normalization import normalize_table, table_frame

    key = spec.get("hole_id", "hole_id")
    collar_data = normalize_table(
        resolve(spec["collars"]),
        family="drilling_collars",
        declaration={"layer": spec["collar_layer"], "hole_id": key},
        required_columns={key},
    )
    collars = to_target_crs(table_frame(collar_data), epsg)
    collars = collars.rename(columns={key: "hole_id"})
    if collars.hole_id.duplicated().any():
        raise ValueError("historical collar identifiers must be unique")
    sample_data = normalize_table(
        resolve(spec["samples"]),
        family="drilling_intervals",
        declaration={"hole_id": key, "elements": spec["elements"], "depth_unit": "m"},
        required_columns={key, "sample_id", "from_m", "to_m"},
    )
    samples = table_frame(sample_data)
    samples = samples.rename(columns={key: "hole_id"})
    valid = (
        np.isfinite(samples.from_m)
        & np.isfinite(samples.to_m)
        & (samples.from_m >= 0)
        & (samples.to_m > samples.from_m)
    )
    samples = samples[valid].copy()
    samples = samples.merge(collars[["hole_id", "geometry"]], on="hole_id", validate="many_to_one")
    rows = []
    for element, columns in spec["elements"].items():
        for column in columns:
            values = pd.to_numeric(samples[column["column"]], errors="coerce")
            selected = samples[np.isfinite(values) & (values >= 0)].copy()
            if selected.empty:
                continue
            selected["value_ppm"] = values.loc[selected.index] * float(column["factor_to_ppm"])
            positive = selected.value_ppm[selected.value_ppm > 0]
            if len(positive) < 10:
                threshold = float("inf")
            else:
                logs = np.log10(positive)
                q1, q3 = np.percentile(logs, [25, 75])
                threshold = float(10 ** (q3 + 1.5 * (q3 - q1)))
            for row in selected.itertuples():
                checked = str(getattr(row, "checked", ""))
                quality = float(column.get("quality_weight", 0.5))
                if checked in {"nan", "None", ""}:
                    quality *= 0.5
                rows.append(
                    {
                        "hole_id": row.hole_id,
                        "sample_id": row.sample_id,
                        "from_m": row.from_m,
                        "to_m": row.to_m,
                        "element": element,
                        "value_ppm": row.value_ppm,
                        "source_column": column["column"],
                        "method": column["method"],
                        "checked": checked if checked not in {"nan", "None"} else "",
                        "quality_weight": quality,
                        "anomaly_fence_ppm": threshold,
                        "evidence_strength": quality * min(row.value_ppm / threshold, 1.0),
                        "easting": row.geometry.x,
                        "northing": row.geometry.y,
                        "spatial_basis": "Collar proximity only; historical trajectory unknown",
                    }
                )
    return collars, pd.DataFrame(rows)


def load_integrated(spec, chemistry, *, resolve, epsg):
    options = spec.get("integrated_evidence", {})
    evidence = IntegratedEvidence(
        chemistry,
        radius_m=float(options.get("surface_radius_m", 200)),
        history_radius_m=float(options.get("history_radius_m", 300)),
    )
    if options.get("elements"):
        evidence.elements = tuple(options["elements"])
    if spec.get("historical"):
        evidence.collars, evidence.historical = load_history(
            spec["historical"], resolve=resolve, epsg=epsg
        )
    for item in spec.get("surface_context", []):
        frame = to_target_crs(gpd.read_file(resolve(item["path"]), layer=item["layer"]), epsg)
        if item.get("positive_class_column"):
            frame = frame[frame[item["positive_class_column"]] > 0]
        evidence.surfaces.append((item, frame))
    return evidence


def ranking_sensitivity(candidates):
    """Leave-one-family-out ranks among the candidates actually searched."""
    result = candidates[["candidate_id", "search_utility"]].copy()
    for family in ("ip", "magnetic", "surface", "historical", "geology"):
        column = family + "_contribution"
        if column not in candidates:
            continue
        result["rank_without_" + family] = (
            (candidates.search_utility - candidates[column])
            .rank(method="min", ascending=False)
            .astype(int)
        )
    result["base_rank"] = candidates.search_utility.rank(method="min", ascending=False).astype(int)
    ranks = result.filter(regex=r"^rank_without_")
    result["worst_rank"] = ranks.max(axis=1) if len(ranks.columns) else result.base_rank
    result["best_rank"] = ranks.min(axis=1) if len(ranks.columns) else result.base_rank
    result["rank_range"] = result.worst_rank - result.best_rank
    return result
