"""Conditional collar scenarios from located field screening, without a subsurface model."""

from __future__ import annotations

import json
import math

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.contracts import Rig, Settings
from mining_pipeline.core.drilling.planning import (
    collar_slopes,
    directions,
    trajectories_below_terrain,
)
from mining_pipeline.core.geochemistry.geochem import element_thresholds

_GROUP_COLUMNS = ["population", "instrument", "sample_family", "method", "unit"]
_REQUIRED_COLUMNS = {
    "sample_id",
    "easting",
    "northing",
    "element",
    "method",
    "unit",
    "value_ppm",
    "censored",
    "over_limit",
    "population",
    "qaqc",
    "source_id",
    "original_record_locator",
    "source_contract_fingerprint",
    "decision_use",
    "processing_crs",
}


def _declarations(assumptions, settings):
    if assumptions.get("screening_use") != "relative_field_screening":
        raise ValueError("conceptual planning requires explicit relative_field_screening use")
    for name in (
        "terrain_basis",
        "target_depth_basis",
        "azimuth_basis",
        "inclination_basis",
        "vertical_datum",
    ):
        if not isinstance(assumptions.get(name), str) or not assumptions[name].strip():
            raise ValueError(f"conceptual planning requires an explicit {name}")
    target_depth = float(assumptions["target_depth_below_surface_m"])
    length = float(assumptions["planned_length_m"])
    if not math.isfinite(target_depth) or not (
        settings.minimum_target_depth_m <= target_depth <= settings.maximum_target_depth_m
    ):
        raise ValueError("assumed target depth must lie within the configured search limits")
    if (
        not math.isfinite(length)
        or not settings.minimum_length_m <= length <= settings.maximum_length_m
    ):
        raise ValueError("assumed downhole length must lie within the configured rig search limits")
    groups = assumptions.get("population_groups")
    if not isinstance(groups, dict) or not groups:
        raise ValueError("conceptual screening requires declared population_groups")
    for declaration in groups.values():
        if not isinstance(declaration, dict) or any(
            not isinstance(declaration.get(key), str) or not declaration[key].strip()
            for key in (
                "instrument",
                "sample_family",
                "sample_family_basis",
                "routine_role",
                "routine_role_basis",
            )
        ):
            raise ValueError(
                "each screening population requires instrument, sample-family and routine-role bases"
            )
        if declaration["routine_role"] not in ("field", "routine"):
            raise ValueError("screening population requires a field or routine sample role")
    return target_depth, length, groups


def _screening_records(chemistry, groups, elements, epsg):
    from pyproj import CRS

    missing = _REQUIRED_COLUMNS - set(chemistry)
    if missing:
        raise ValueError(f"canonical screening fields are absent: {sorted(missing)}")
    target_crs = CRS.from_epsg(epsg)
    matching_crs = {
        value: CRS.from_user_input(value) == target_crs
        for value in chemistry.loc[chemistry.population.isin(groups), "processing_crs"].unique()
    }
    rows, excluded = [], []
    for record in chemistry.to_dict("records"):
        group = groups.get(record["population"])
        qa = json.loads(record["qaqc"])
        reason = None
        if group is None:
            reason = "Screening population has no instrument/matrix declaration"
        elif not matching_crs[record["processing_crs"]]:
            raise ValueError("canonical screening processing CRS differs from the planning CRS")
        elif record["decision_use"] not in ("eligible", "diagnostic_only"):
            reason = "Source record explicitly excludes supported field screening"
        elif qa.get("instrument") != group["instrument"]:
            reason = "Recorded instrument differs from the declared screening population"
        elif (
            qa.get("sample_family") is not None
            and str(qa["sample_family"]).casefold() != group["sample_family"].casefold()
        ):
            reason = "Recorded sample family differs from the declared screening matrix"
        elif record["method"] not in ("pxrf", "laboratory"):
            reason = "Measurement method does not provide supported analytical screening"
        elif str(qa.get("control_kind", group["routine_role"])).casefold() not in (
            "field",
            "routine",
        ):
            reason = "Control or unknown sample role cannot rank a surface site"
        elif record["unit"] not in ("ppm", "ppb", "%"):
            reason = "Concentration unit is unknown or unsupported"
        elif not np.isfinite([record["easting"], record["northing"]]).all():
            reason = "Screening coordinates are absent or nonfinite"
        elif any(
            not isinstance(record[key], str) or not record[key].strip()
            for key in (
                "sample_id",
                "source_id",
                "source_contract_fingerprint",
                "original_record_locator",
            )
        ):
            reason = "Canonical sample/source identity or original record locator is absent"
        elif record["over_limit"]:
            reason = "Right-censored concentrations cannot define this relative ranking"
        if reason:
            excluded.append({"sample_id": record["sample_id"], "reason": reason})
            continue
        if record["element"] not in elements:
            continue
        rows.append(
            {**record, "instrument": group["instrument"], "sample_family": group["sample_family"]}
        )
    if not rows:
        return pd.DataFrame(), excluded
    frame = pd.DataFrame(rows)
    key = [*_GROUP_COLUMNS, "sample_id", "element"]
    for _, duplicate in frame.groupby(key, sort=True):
        if len(duplicate[["easting", "northing", "value_ppm", "censored"]].drop_duplicates()) > 1:
            raise ValueError("conflicting copied screening observations require source selection")
    # A copied export cannot change the fitted background or the number of supporting sites.
    source_aliases = (
        frame[
            [
                "sample_id",
                "source_id",
                "original_record_locator",
                "source_contract_fingerprint",
                "qaqc",
            ]
        ]
        .drop_duplicates()
        .sort_values(["sample_id", "source_id", "original_record_locator"])
    )
    frame = frame.sort_values([*key, "source_id", "original_record_locator"]).drop_duplicates(key)
    frame = frame.copy()
    frame["screening_anomalous"] = False
    frame["screening_strength"] = 0.0
    frame["screening_fence_ppm"] = np.nan
    thresholds = []
    for values, subset in frame.groupby(_GROUP_COLUMNS, sort=True):
        background_key = ["element", "easting", "northing", "value_ppm", "censored"]
        if "detection_limit_ppm" in subset:
            background_key.append("detection_limit_ppm")
        table = element_thresholds(subset.drop_duplicates(background_key), elements=tuple(elements))
        context = dict(zip(_GROUP_COLUMNS, values, strict=True))
        for threshold in table.to_dict("records"):
            thresholds.append(
                {
                    **context,
                    **{
                        key: None
                        if isinstance(value, float) and not math.isfinite(value)
                        else value
                        for key, value in threshold.items()
                    },
                }
            )
            if not threshold["usable"]:
                continue
            fence = float(threshold["fence_ppm"])
            mask = (frame.index.isin(subset.index)) & (frame.element == threshold["element"])
            detected = ~frame.censored & np.isfinite(frame.value_ppm) & (frame.value_ppm > fence)
            frame.loc[mask, "screening_fence_ppm"] = fence
            frame.loc[mask & detected, "screening_anomalous"] = True
            frame.loc[mask & detected, "screening_strength"] = np.minimum(
                np.log10(frame.loc[mask & detected, "value_ppm"] / fence), 1.0
            )
    frame.attrs["screening_thresholds"] = thresholds
    frame.attrs["original_record_aliases"] = source_aliases.to_dict("records")
    return frame, excluded


def _sites(frame, settings, minimum_local_stations):
    from scipy.spatial import KDTree

    selected = frame[frame.screening_anomalous]
    if selected.empty:
        return []
    for _, station in frame.groupby("sample_id"):
        if len(station[["easting", "northing"]].drop_duplicates()) > 1:
            raise ValueError("screening sample identity has conflicting physical coordinates")
    # Paired instruments or multiple samples at one XY station do not add spatial confirmation.
    stations = selected.groupby(["easting", "northing"], sort=True).agg(
        sample_id=("sample_id", "min"),
        strength=("screening_strength", "max"),
    )
    xy = np.asarray(stations.index.tolist(), float)
    neighbours = KDTree(xy).query_ball_point(xy, settings.geochemistry_radius_m)
    sites = []
    for index, nearby in enumerate(neighbours):
        if len(nearby) < minimum_local_stations:
            continue
        local_xy = set(stations.index[nearby].tolist())
        local = selected[
            [pair in local_xy for pair in zip(selected.easting, selected.northing, strict=True)]
        ]
        ids = sorted(local.sample_id.unique().tolist())
        channels = sorted(local.element.unique().tolist())
        # Channels and strength only break ties between site counts; they are correlated screening.
        utility = float(
            len(nearby)
            + 0.1 * len(channels) / max(1, selected.element.nunique())
            + 0.01 * stations.iloc[nearby].strength.mean()
        )
        sites.append(
            {
                "sample_id": stations.iloc[index].sample_id,
                "xy": xy[index],
                "support_ids": ids,
                "support_stations": len(nearby),
                "elements": channels,
                "utility": utility,
                "source_ids": sorted(local.source_id.unique().tolist()),
                "source_contract_fingerprints": sorted(
                    local.source_contract_fingerprint.unique().tolist()
                ),
            }
        )
    return sorted(sites, key=lambda site: (-site["utility"], site["sample_id"]))


def _geometry(site, *, terrain, boundary, target_depth, length, settings, rigs, assumptions):
    from shapely.geometry import LineString

    azimuths = np.asarray(
        assumptions.get("allowed_azimuths_deg", np.arange(0, 360, settings.azimuth_step_deg)), float
    )
    if azimuths.ndim != 1 or not azimuths.size or not np.isfinite(azimuths).all():
        raise ValueError("assumed azimuths must be a nonempty finite vector")
    inclinations = np.asarray(
        assumptions.get("inclinations_deg", [settings.default_inclination_deg]), float
    )
    if inclinations.ndim != 1 or not inclinations.size or not np.isfinite(inclinations).all():
        raise ValueError("assumed inclinations must be a nonempty finite vector")
    if ((inclinations <= 0) | (inclinations > 90)).any():
        raise ValueError("assumed inclinations must be within (0,90] degrees below horizontal")
    azimuth, inclination = np.meshgrid(np.unique(azimuths % 360), np.unique(inclinations))
    azimuth, inclination = azimuth.ravel(), inclination.ravel()
    vectors = directions(azimuth, inclination)
    surface = float(terrain(site["xy"][:1], site["xy"][1:])[0])
    if not np.isfinite(surface):
        return None
    aim = np.r_[site["xy"], surface - target_depth]
    collar = np.tile(aim, (len(vectors), 1))
    converged = np.zeros(len(vectors), bool)
    for _ in range(30):
        finite = np.isfinite(collar[:, :2]).all(axis=1)
        ground = np.full(len(collar), np.nan)
        ground[finite] = terrain(collar[finite, 0], collar[finite, 1])
        distance = (ground - aim[2]) / -vectors[:, 2]
        updated = aim - vectors * distance[:, None]
        converged = np.isfinite(updated).all(axis=1) & (
            np.max(abs(updated[:, :2] - collar[:, :2]), axis=1) < 0.05
        )
        collar = updated
        if converged.all():
            break
    collar[:, :2] = np.round(collar[:, :2])
    finite = np.isfinite(collar[:, :2]).all(axis=1)
    collar[finite, 2] = terrain(collar[finite, 0], collar[finite, 1])
    aim_md = (collar[:, 2] - aim[2]) / -vectors[:, 2]
    slopes = np.full(len(collar), np.nan)
    slopes[finite] = collar_slopes(terrain, collar[finite, 0], collar[finite, 1])
    valid = converged & np.isfinite(slopes) & (slopes <= settings.maximum_terrain_slope_deg)
    valid &= (aim_md > 0) & (aim_md <= length - settings.tail_m)
    valid &= trajectories_below_terrain(
        collar, vectors, np.full(len(vectors), length), terrain, step=settings.step_m
    )
    feasible = []
    for index in np.flatnonzero(valid):
        end = collar[index] + vectors[index] * length
        if not boundary.covers(LineString([collar[index, :2], end[:2]])):
            continue
        suitable = [
            rig
            for rig in rigs
            if rig.accepts(settings.core_size, float(inclination[index]), length)
        ]
        if suitable:
            feasible.append(
                (
                    float(slopes[index]),
                    float(azimuth[index]),
                    float(inclination[index]),
                    index,
                    suitable,
                    end,
                )
            )
    if not feasible:
        return None
    _, _, _, index, suitable, end = min(feasible)
    return (
        collar[index],
        end,
        aim,
        vectors[index],
        float(slopes[index]),
        float(azimuth[index]),
        float(inclination[index]),
        suitable,
    )


def plan_surface_scout_holes(
    chemistry,
    *,
    terrain,
    boundary,
    epsg,
    rigs: list[Rig],
    settings: Settings,
    assumptions,
    integrated=None,
    committed_holes=(),
):
    """Rank surface screening sites and test declared straight-hole scenarios on HOLD."""
    from pyproj import CRS, Proj, Transformer
    from shapely.geometry import Point

    target_depth, length, groups = _declarations(assumptions, settings)
    crs = CRS.from_epsg(epsg)
    if not crs.is_projected or any(axis.unit_conversion_factor != 1 for axis in crs.axis_info[:2]):
        raise ValueError("conceptual collars require a projected metre coordinate reference")
    if not rigs or not any(rig.limit(settings.core_size) >= length for rig in rigs):
        raise ValueError("no declared rig supports the assumed programme length/core size")
    elements = tuple(assumptions.get("elements", ("Cu", "Pb", "Zn", "As")))
    frame, rejected = _screening_records(chemistry, groups, elements, epsg)
    empty = pd.DataFrame(columns=["drill_hole_id", "candidate_id", "stage", "search_utility"])
    if frame.empty:
        rejected.append(
            {"reason": "No canonical records support declared relative field screening"}
        )
        return empty, empty.copy(), {}, rejected
    empty.attrs["screening_thresholds"] = frame.attrs["screening_thresholds"]
    minimum = assumptions.get("minimum_local_stations", 3)
    if not isinstance(minimum, int) or minimum < 1:
        raise ValueError("minimum_local_stations must be a positive integer")
    sites = _sites(frame, settings, minimum)
    if not sites:
        rejected.append(
            {
                "reason": "No sites have enough independent located screening anomalies; no anomaly is invented"
            }
        )
        return empty, empty.copy(), {}, rejected
    candidates, profiles, searched = [], {}, []
    ll = Transformer.from_crs(epsg, 4326, always_xy=True)
    for site in sites:
        if not boundary.covers(Point(*site["xy"])):
            continue
        if any(
            np.linalg.norm(site["xy"] - previous) < settings.seed_spacing_m for previous in searched
        ):
            continue
        searched.append(site["xy"])
        if len(searched) > settings.candidate_limit:
            break
        geometry = _geometry(
            site,
            terrain=terrain,
            boundary=boundary,
            target_depth=target_depth,
            length=length,
            settings=settings,
            rigs=rigs,
            assumptions=assumptions,
        )
        if geometry is None:
            rejected.append(
                {
                    "sample_id": site["sample_id"],
                    "easting": float(site["xy"][0]),
                    "northing": float(site["xy"][1]),
                    "reason": "No declared scenario meets terrain coverage, full-path containment, pad slope, assumed aim or rig constraints",
                }
            )
            continue
        collar, end, aim, vector, slope, azimuth, inclination, suitable = geometry
        longitude, latitude = ll.transform(*collar[:2])
        convergence = float(Proj(epsg).get_factors(longitude, latitude).meridian_convergence)
        distances = np.hypot(frame.easting - aim[0], frame.northing - aim[1])
        local = frame[distances <= settings.geochemistry_radius_m]
        lab = local[local.method == "laboratory"]
        pxrf = local[local.method == "pxrf"]
        candidate_id = f"SCOUT-{len(candidates) + 1:03d}"
        row = {
            "candidate_id": candidate_id,
            "source_model": "surface screening; no subsurface model",
            "seed_source_model": "relative field screening",
            "family": "surface",
            "evidence_role": "design_assumption",
            "decision_use": "diagnostic_only",
            "evidence_status": "FIELD_SCREENING_ONLY",
            "planning_mode": "conceptual_surface",
            "readiness": "HOLD",
            "source_model_sha256": None,
            "source_acquisition_id": None,
            "source_acquisition_ids": "[]",
            "source_evidence_family_id": "geochemistry_field_screening",
            "source_model_unit": None,
            "source_model_qualification": json.dumps(
                {"decision_use": "diagnostic_only", "readiness": "HOLD"}
            ),
            "source_scientific_metadata": json.dumps(
                {
                    "source_ids": site["source_ids"],
                    "source_contract_fingerprints": site["source_contract_fingerprints"],
                    "screening_thresholds": frame.attrs["screening_thresholds"],
                    "original_records": [
                        alias
                        for alias in frame.attrs["original_record_aliases"]
                        if alias["sample_id"] in local.sample_id.to_list()
                    ],
                },
                allow_nan=False,
            ),
            "uncertainty": json.dumps(
                {
                    "state": "unknown",
                    "basis": "No validated calibration, geological depth, grade or trajectory uncertainty model",
                }
            ),
            "vertical_datum": assumptions["vertical_datum"],
            "terrain_basis": assumptions["terrain_basis"],
            "design_assumptions": json.dumps(assumptions, sort_keys=True),
            "easting": float(collar[0]),
            "northing": float(collar[1]),
            "rl_m": np.nan,
            "display_rl_m": float(collar[2]),
            "longitude": longitude,
            "latitude": latitude,
            "azimuth_deg": azimuth,
            "azimuth_true_deg": float((azimuth + convergence) % 360),
            "meridian_convergence_deg": convergence,
            "dip_deg": -inclination,
            "planned_depth_m": length,
            "vertical_drop_m": float(length * -vector[2]),
            "assumed_target_depth_m": target_depth,
            "end_easting": float(end[0]),
            "end_northing": float(end[1]),
            "end_elevation_m": np.nan,
            "display_end_elevation_m": float(end[2]),
            "aim_easting": float(aim[0]),
            "aim_northing": float(aim[1]),
            "aim_elevation_m": np.nan,
            "display_aim_elevation_m": float(aim[2]),
            "target_intercept_from_m": np.nan,
            "target_intercept_to_m": np.nan,
            "model_strike_deg": np.nan,
            "model_dip_deg": np.nan,
            "model_crossing_angle_deg": np.nan,
            "inclination_basis": assumptions["inclination_basis"],
            "terrain_slope_deg": slope,
            "rig": suitable[0].name,
            "compatible_rigs": "; ".join(rig.name for rig in suitable),
            "core_size": settings.core_size,
            "search_utility": site["utility"],
            "surface_contribution": site["utility"],
            "ip_contribution": 0.0,
            "magnetic_contribution": 0.0,
            "historical_contribution": 0.0,
            "geology_contribution": 0.0,
            "ip_strength": 0.0,
            "magnetic_strength": 0.0,
            "geochemistry_state": "UNVALIDATED_FIELD_SCREENING",
            "local_lab_samples": int(lab.sample_id.nunique()),
            "anomalous_lab_samples": int(lab.loc[lab.screening_anomalous, "sample_id"].nunique()),
            "local_pxrf_samples": int(pxrf.sample_id.nunique()),
            "anomalous_pxrf_samples": int(
                pxrf.loc[pxrf.screening_anomalous, "sample_id"].nunique()
            ),
            "screening_support_sample_ids": json.dumps(site["support_ids"]),
            "screening_support_samples": len(site["support_ids"]),
            "screening_support_stations": site["support_stations"],
            "surface_anomaly_elements": ", ".join(site["elements"]),
            "nearest_sample_id": site["sample_id"],
            "nearest_sample_distance_m": 0.0,
            "nearest_sample_to_collar_distance_m": float(np.linalg.norm(collar[:2] - aim[:2])),
            "approval_status": "not_approved",
            "status": "CONCEPTUAL_SURFACE_SCOUT_HOLD",
            "field_constraints": "HOLD: laboratory confirmation, geological structure/continuity, collar survey/datum, pad/access, water, permits, budget and rig mobilisation unverified",
            "target_rationale": f"Inspect the surface screening cluster around {site['sample_id']}: {site['support_stations']} distinct nearby XY stations with {', '.join(site['elements'])} above separate within-population field fences. Proposed depth and orientation are declared scenarios; no subsurface target, assay interval or mineralization is inferred.",
            "expected_test": "Conditional scout scenario for geological investigation after field/laboratory confirmation",
            "grade_prediction": "Not estimated",
            "perturbation_hits": np.nan,
            "perturbation_cases": 0,
            "perturbation_min_intersection_m": np.nan,
            "confidence": "FIELD_SCREENING_ONLY; HOLD; NO_SUBSURFACE_MODEL",
        }
        if integrated is not None:
            details = integrated.describe(site["xy"])
            for key in (
                "historical_elements",
                "nearby_historical_holes",
                "nearest_historical_hole",
                "nearest_historical_distance_m",
            ):
                row[key] = details[key]
        candidates.append(row)
        depths = np.unique(np.r_[np.arange(0, length, settings.step_m), length])
        xyz = collar + depths[:, None] * vector
        profiles[candidate_id] = pd.DataFrame(
            {
                "downhole_m": depths,
                "easting": xyz[:, 0],
                "northing": xyz[:, 1],
                "elevation_m": xyz[:, 2],
                "elevation_role": "design_assumption",
                "readiness": "HOLD",
            }
        )
    if not candidates:
        rejected.append(
            {"reason": "Supported surface sites produced no feasible declared collar scenario"}
        )
        return empty, empty.copy(), profiles, rejected
    ranked = pd.DataFrame(candidates).sort_values(
        ["search_utility", "candidate_id"], ascending=[False, True]
    )
    ranked.attrs["screening_thresholds"] = frame.attrs["screening_thresholds"]
    selected = []
    committed = tuple(committed_holes)
    reserved_ids = {hole["drill_hole_id"] for hole in committed}
    if len(reserved_ids) != len(committed) or any(
        not isinstance(hole["drill_hole_id"], str)
        or not hole["drill_hole_id"].strip()
        or not np.isfinite(
            [hole[key] for key in ("easting", "northing", "aim_easting", "aim_northing")]
        ).all()
        for hole in committed
    ):
        raise ValueError(
            "committed holes require unique identifiers and finite collar/aim coordinates"
        )
    for row in ranked.to_dict("records"):
        if any(
            math.hypot(
                row["aim_easting"] - other["aim_easting"],
                row["aim_northing"] - other["aim_northing"],
            )
            < settings.hole_spacing_m
            or math.hypot(row["easting"] - other["easting"], row["northing"] - other["northing"])
            < settings.hole_spacing_m
            for other in (*committed, *selected)
        ):
            continue
        rank = len(selected) + 1
        number = rank
        while f"{settings.hole_id_prefix}-{number:02d}" in reserved_ids:
            number += 1
        hole_id = f"{settings.hole_id_prefix}-{number:02d}"
        reserved_ids.add(hole_id)
        selected.append(
            {
                **row,
                "rank": rank,
                "drill_hole_id": hole_id,
                "stage": "INITIAL" if rank <= settings.initial_holes else "RESERVE",
            }
        )
        if rank >= settings.initial_holes + settings.reserve_holes:
            break
    holes = pd.DataFrame(selected) if selected else empty
    holes.attrs["screening_thresholds"] = frame.attrs["screening_thresholds"]
    return holes, ranked, profiles, rejected
