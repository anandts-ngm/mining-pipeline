"""Search straight, rig-compatible trajectories through supported model cells."""

from __future__ import annotations

import json
import math

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.contracts import Rig, Settings
from mining_pipeline.core.drilling.evidence import planning_records
from mining_pipeline.core.interpretation import target_geometry


def directions(azimuth, inclination):
    a, d = np.radians(azimuth), np.radians(inclination)
    return np.stack((np.sin(a) * np.cos(d), np.cos(a) * np.cos(d), -np.sin(d)), axis=-1)


def collar_slopes(terrain, easting, northing):
    """DEM slope in degrees using the same 25 m baseline for every drill design."""
    easting, northing = np.asarray(easting), np.asarray(northing)
    dx = (terrain(easting + 12.5, northing) - terrain(easting - 12.5, northing)) / 25
    dy = (terrain(easting, northing + 12.5) - terrain(easting, northing - 12.5)) / 25
    return np.degrees(np.arctan(np.hypot(dx, dy)))


def intervals(depths, mask, *, step, end):
    """Keep separated intersections separate; lengths are downhole, never true widths."""
    edges = np.diff(np.r_[False, mask, False].astype(int))
    return [
        (max(0.0, float(depths[a] - step / 2)), min(end, float(depths[b - 1] + step / 2)))
        for a, b in zip(np.flatnonzero(edges == 1), np.flatnonzero(edges == -1), strict=True)
    ]


def trajectories_below_terrain(collars, vectors, lengths, terrain, *, step):
    """Check the entire measured-depth path, including collar and toe, against sampled terrain."""
    collars, vectors = np.atleast_2d(collars), np.atleast_2d(vectors)
    lengths = np.atleast_1d(lengths)
    finite = np.isfinite(lengths) & (lengths > 0) & np.isfinite(collars).all(axis=1)
    result = np.zeros(len(lengths), dtype=bool)
    if not finite.any():
        return result
    spacing = min(step, getattr(terrain, "resolution_m", step) / 2)
    if not np.isfinite(spacing) or spacing <= 0:
        raise ValueError("trajectory terrain sampling step must be positive and finite")
    distances = np.arange(0.0, lengths[finite].max(), spacing)
    measured_depth = np.minimum(distances[None, :], lengths[finite, None])
    measured_depth = np.column_stack((measured_depth, lengths[finite]))
    xyz = collars[finite, None, :] + vectors[finite, None, :] * measured_depth[:, :, None]
    ground = np.asarray(terrain(xyz[..., 0].ravel(), xyz[..., 1].ravel())).reshape(xyz.shape[:2])
    result[finite] = (np.isfinite(ground) & (xyz[..., 2] <= ground + 1e-6)).all(axis=1)
    return result


def trajectory_robustness(row, volume, terrain, settings):
    """Deterministic perturbation checks; the hit fraction is not a probability."""
    cases = [
        (0, 0, 0, 0),
        (25, 0, 0, 0),
        (-25, 0, 0, 0),
        (0, 25, 0, 0),
        (0, -25, 0, 0),
        (0, 0, 10, 0),
        (0, 0, -10, 0),
        (0, 0, 0, 5),
        (0, 0, 0, -5),
    ]
    depths = np.arange(settings.step_m / 2, row["planned_depth_m"], settings.step_m)
    records = []
    for de, dn, da, dd in cases:
        dip = abs(row["dip_deg"]) + dd
        if not 0 < dip <= 90:
            continue
        e, n = row["easting"] + de, row["northing"] + dn
        z = float(terrain(np.array([e]), np.array([n]))[0])
        xyz = np.array([e, n, z]) + depths[:, None] * directions(row["azimuth_deg"] + da, dip)
        values, support, _ = volume.sample(xyz)
        terrain_valid = bool(
            trajectories_below_terrain(
                [e, n, z],
                directions(row["azimuth_deg"] + da, dip),
                row["planned_depth_m"],
                terrain,
                step=settings.step_m,
            )[0]
        )
        spans = intervals(
            depths,
            support & (values >= volume.threshold) & terrain_valid,
            step=settings.step_m,
            end=row["planned_depth_m"],
        )
        records.append(
            {
                "easting_offset_m": de,
                "northing_offset_m": dn,
                "azimuth_offset_deg": da,
                "inclination_offset_deg": dd,
                "supported_intersection_m": sum(b - a for a, b in spans),
                "terrain_valid": terrain_valid,
            }
        )
    return records


def _seeds(volumes, terrain, settings, geochemistry, boundary=None, integrated=None):
    from shapely import intersects_xy

    volumes = [volume for volume in volumes if volume.decision_eligible]
    geochemistry = planning_records(geochemistry)
    seeds = []
    for volume in volumes:
        if not volume.decision_eligible:
            continue
        xyz = volume.centres
        depth = terrain(xyz[:, 0], xyz[:, 1]) - xyz[:, 2]
        mask = (
            volume.valid
            & (volume.values >= volume.threshold)
            & (depth >= settings.minimum_target_depth_m)
        )
        if boundary is not None:
            mask &= intersects_xy(boundary, xyz[:, 0], xyz[:, 1])
        for index in np.flatnonzero(mask):
            seeds.append(
                (
                    volume.family == "ip",
                    min(volume.values[index] / volume.threshold, 3),
                    volume.name,
                    xyz[index],
                    index,
                )
            )
    if not seeds:
        return []
    # Rank potential aim cells by the combined evidence before thinning them spatially.
    # Ranking on IP amplitude alone can spend every search slot on isolated IP peaks.
    points = np.asarray([s[3] for s in seeds])
    strength = {family: np.zeros(len(seeds)) for family in ("ip", "magnetic")}
    for volume in volumes:
        value, supported, _ = volume.sample(points)
        relative = np.where(supported, np.clip(value / volume.threshold, 0, 1.5), 0)
        strength[volume.family] = np.maximum(strength[volume.family], relative)
    utility = 40 * strength["ip"] + 25 * strength["magnetic"]
    anomalies = geochemistry[
        (geochemistry.method == "laboratory") & geochemistry.anomalous
    ].drop_duplicates("sample_id")
    if integrated is not None:
        contributions = integrated.contributions(points[:, :2])
        utility += sum(contributions.values())
    elif len(anomalies):
        from scipy.spatial import KDTree

        counts = KDTree(anomalies[["easting", "northing"]].to_numpy(float)).query_ball_point(
            points[:, :2], settings.geochemistry_radius_m, return_length=True
        )
        utility += 20 * np.minimum(counts / 3, 1)
    seeds = [
        seeds[i]
        for i in sorted(
            range(len(seeds)), key=lambda i: (-utility[i], -seeds[i][1], seeds[i][2], seeds[i][4])
        )
    ]
    picked = []
    for seed in seeds:
        if any(
            np.linalg.norm(seed[3][:2] - other[3][:2]) < settings.seed_spacing_m for other in picked
        ):
            continue
        picked.append(seed)
        if len(picked) >= settings.candidate_limit:
            break
    return picked


def plan_holes(
    volumes,
    geochemistry,
    *,
    terrain,
    boundary,
    epsg,
    rigs: list[Rig],
    settings: Settings,
    integrated=None,
    committed_holes=(),
):
    from pyproj import Proj, Transformer
    from shapely.geometry import LineString

    committed_holes = tuple(committed_holes)
    volumes = [volume for volume in volumes if volume.decision_eligible]
    if not volumes:
        raise ValueError("No qualified model volumes are available for drill planning")
    geochemistry = planning_records(geochemistry)
    reserved_ids = {r["drill_hole_id"] for r in committed_holes}
    if len(reserved_ids) != len(committed_holes) or any(
        not isinstance(r["drill_hole_id"], str)
        or not r["drill_hole_id"].strip()
        or not np.isfinite([r["aim_easting"], r["aim_northing"]]).all()
        for r in committed_holes
    ):
        raise ValueError("committed holes require unique IDs and finite target coordinates")
    candidates, profiles, rejected = [], {}, []
    maximum = min(settings.maximum_length_m, max(r.limit(settings.core_size) for r in rigs))
    if maximum < settings.minimum_length_m:
        raise ValueError("no rig supports the requested core size and programme length")
    azimuth, inclination = np.meshgrid(
        np.arange(0, 360, settings.azimuth_step_deg), settings.inclinations_deg
    )
    azimuth, inclination = azimuth.ravel(), inclination.ravel()
    vectors = directions(azimuth, inclination)
    depths = np.arange(settings.step_m / 2, maximum, settings.step_m)
    by_name = {v.name: v for v in volumes}
    samples = geochemistry[["sample_id", "easting", "northing"]].drop_duplicates("sample_id")
    sample_xy = samples[["easting", "northing"]].to_numpy(float)
    ll = Transformer.from_crs(epsg, 4326, always_xy=True)
    for seed_number, (_, _, name, aim, _) in enumerate(
        _seeds(volumes, terrain, settings, geochemistry, boundary, integrated), 1
    ):
        if seed_number == 1 or seed_number % 5 == 0:
            print(f"Searching target {seed_number}/{settings.candidate_limit}: {name}", flush=True)
        volume = by_name[name]
        seed_source = name
        # When IP corroborates a magnetic aim, use its DOI-qualified interval to set depth.
        # A deep MVI tail with no vector DOI is not a reason to extend an initial hole.
        if volume.family == "magnetic":
            for candidate in (v for v in volumes if v.family == "ip"):
                value, support, _ = candidate.sample(aim[None, :])
                if support[0] and value[0] >= candidate.threshold:
                    volume, name = candidate, candidate.name
                    break
        collar = np.tile(aim, (len(vectors), 1))
        for _ in range(15):
            ground = terrain(collar[:, 0], collar[:, 1])
            aim_md = (ground - aim[2]) / -vectors[:, 2]
            updated = aim - vectors * aim_md[:, None]
            if np.nanmax(np.abs(updated[:, :2] - collar[:, :2])) < 0.05:
                collar = updated
                break
            collar = updated
        # Publish and evaluate the same metre-rounded coordinates and half-metre ground height.
        collar[:, :2] = np.round(collar[:, :2])
        collar[:, 2] = terrain(collar[:, 0], collar[:, 1])
        aim_md = (collar[:, 2] - aim[2]) / -vectors[:, 2]
        xyz = collar[:, None, :] + vectors[:, None, :] * depths[None, :, None]
        primary_values, supported, _ = volume.sample(xyz.reshape(-1, 3))
        primary_values = primary_values.reshape(xyz.shape[:2])
        supported = supported.reshape(xyz.shape[:2])
        hits = supported & (primary_values >= volume.threshold)
        # Only the contiguous high-model interval containing the aim cell defines completion.
        aim_step = np.argmin(abs(depths[None, :] - aim_md[:, None]), axis=1)
        chosen_intervals = []
        planned = np.full(len(vectors), np.nan)
        for k in range(len(vectors)):
            spans = intervals(depths, hits[k], step=settings.step_m, end=maximum)
            match = next(((a, b) for a, b in spans if a <= aim_md[k] <= b), None)
            chosen_intervals.append(match)
            if match is not None and hits[k, aim_step[k]]:
                planned[k] = (
                    math.ceil(max(settings.minimum_length_m, match[1] + settings.tail_m) / 10) * 10
                )
        valid = np.isfinite(planned) & (planned <= maximum) & (aim_md > 0)
        slopes = collar_slopes(terrain, collar[:, 0], collar[:, 1])
        valid &= np.isfinite(slopes) & (slopes <= settings.maximum_terrain_slope_deg)
        valid &= trajectories_below_terrain(collar, vectors, planned, terrain, step=settings.step_m)
        # PCA orientation is a local model estimate. Require a reasonably thin plane before using it.
        cloud = volume.centres
        local = (
            volume.valid
            & (volume.values >= volume.threshold)
            & (np.linalg.norm(cloud - aim, axis=1) < 200)
        )
        normal, orientation_known = np.array([0.0, 0.0, 1.0]), False
        model_dip = model_strike = float("nan")
        if local.sum() >= 6:
            axes, extents, _ = target_geometry.principal_frame(
                cloud[local], weights=volume.cell_volumes[local]
            )
            orientation = target_geometry.orientation_of(
                axes, extents, cell=float(np.median(np.cbrt(volume.cell_volumes[local])))
            )
            if orientation.shape_class.startswith("tabular"):
                normal, orientation_known = axes[2], True
                model_dip, model_strike = orientation.dip_deg, orientation.strike_deg
        crossing = np.degrees(np.arcsin(np.clip(abs(vectors @ normal), 0, 1)))
        if orientation_known:
            valid &= crossing >= 30
        else:
            # Do not optimise an apparent long interval along an unoriented blob.
            available = np.array(
                [
                    d
                    for d in settings.inclinations_deg
                    if any(
                        r.minimum_inclination_deg <= d <= r.maximum_inclination_deg for r in rigs
                    )
                ]
            )
            if not len(available):
                raise ValueError("no candidate inclination is compatible with a rig")
            default_dip = available[np.argmin(abs(available - settings.default_inclination_deg))]
            valid &= inclination == default_dip
        target_distances = np.linalg.norm(sample_xy - aim[:2], axis=1)
        nearest = int(np.argmin(target_distances)) if len(target_distances) else None
        local_ids = set(
            samples.loc[target_distances <= settings.geochemistry_radius_m, "sample_id"]
        )
        local_lab = geochemistry[
            (geochemistry.sample_id.isin(local_ids)) & (geochemistry.method == "laboratory")
        ]
        anomaly = local_lab[local_lab.anomalous]
        geochem_support = min(anomaly.sample_id.nunique() / 3, 1)
        contribution = {"surface": 20 * geochem_support, "historical": 0.0, "geology": 0.0}
        if integrated is not None:
            contribution = {k: float(v[0]) for k, v in integrated.contributions(aim[:2]).items()}
        # Keep instrument and laboratory counts separate from the evidence weights above.
        local_pxrf = geochemistry[
            (geochemistry.sample_id.isin(local_ids)) & (geochemistry.method == "pxrf")
        ]
        pxrf_anomaly = local_pxrf[local_pxrf.anomalous]
        per_volume = {}
        for other in volumes:
            value, support, _ = other.sample(aim[None, :])
            per_volume[other.name] = (
                min(float(value[0] / other.threshold), 2)
                if support[0] and np.isfinite(value[0])
                else 0
            )
        ip_strength = max((per_volume[v.name] for v in volumes if v.family == "ip"), default=0)
        mag_strength = max(
            (per_volume[v.name] for v in volumes if v.family == "magnetic"), default=0
        )
        best = None
        for k in np.flatnonzero(valid):
            length = float(planned[k])
            end = collar[k] + vectors[k] * length
            if not boundary.covers(LineString([collar[k, :2], end[:2]])):
                continue
            suitable = [
                rig
                for rig in rigs
                if rig.accepts(settings.core_size, float(inclination[k]), length)
            ]
            if not suitable:
                continue
            interval = chosen_intervals[k]
            assert interval is not None
            a, b = interval
            # A search utility, not a resource probability or the Phase 10 merit score.
            evidence = (
                40 * min(ip_strength, 1.5)
                + 25 * min(mag_strength, 1.5)
                + sum(contribution.values())
            )
            score = (
                evidence
                + 10 * (crossing[k] / 90 if orientation_known else 0.5)
                + 5 * min((b - a) / 100, 1)
                - length / 100
                - slopes[k] / 15
            )
            if best is None or score > best[0]:
                best = (score, k, suitable)
        if best is None:
            rejected.append(
                {
                    "seed": seed_number,
                    "source": name,
                    "easting": float(aim[0]),
                    "northing": float(aim[1]),
                    "reason": "No trajectory meets intersection, rig, length, terrain and licence constraints",
                }
            )
            continue
        score, k, suitable = best
        interval = chosen_intervals[k]
        assert interval is not None
        length, a, b = float(planned[k]), *interval
        end = collar[k] + vectors[k] * length
        lon, lat = ll.transform(*collar[k, :2])
        convergence = Proj(epsg).get_factors(lon, lat).meridian_convergence
        seed_id = f"CAND-{seed_number:03d}"
        row = {
            "candidate_id": seed_id,
            "source_model": name,
            "evidence_role": "planned_design",
            "source_model_sha256": (volume.scientific_metadata or {}).get("source_sha256"),
            "source_acquisition_id": (volume.scientific_metadata or {}).get("acquisition_id"),
            "source_acquisition_ids": json.dumps(
                (volume.scientific_metadata or {}).get("acquisition_ids", [])
            ),
            "source_scientific_metadata": json.dumps(volume.scientific_metadata or {}),
            "source_evidence_family_id": (volume.scientific_metadata or {}).get(
                "evidence_family_id"
            ),
            "source_model_unit": volume.unit,
            "source_model_qualification": json.dumps(volume.qualification),
            "uncertainty": json.dumps(
                (volume.scientific_metadata or {}).get("uncertainty", {"state": "unknown"})
            ),
            "vertical_datum": (volume.scientific_metadata or {}).get("vertical_datum", "unknown"),
            "design_assumptions": "Straight undeviated trajectory; model plane is an interpretation; DEM slope sampled on a 25 m baseline; pad, access, water and downhole deviation require field verification",
            "seed_source_model": seed_source,
            "family": volume.family,
            "easting": float(collar[k, 0]),
            "northing": float(collar[k, 1]),
            "rl_m": float(collar[k, 2]),
            "longitude": lon,
            "latitude": lat,
            "azimuth_deg": float(azimuth[k]),
            "azimuth_true_deg": float((azimuth[k] + convergence) % 360),
            "meridian_convergence_deg": convergence,
            "dip_deg": -float(inclination[k]),
            "planned_depth_m": length,
            "vertical_drop_m": float(length * -vectors[k, 2]),
            "end_easting": float(end[0]),
            "end_northing": float(end[1]),
            "end_elevation_m": float(end[2]),
            "aim_easting": float(aim[0]),
            "aim_northing": float(aim[1]),
            "aim_elevation_m": float(aim[2]),
            "target_intercept_from_m": a,
            "target_intercept_to_m": b,
            "model_strike_deg": model_strike,
            "model_dip_deg": model_dip,
            "model_crossing_angle_deg": float(crossing[k]) if orientation_known else float("nan"),
            "inclination_basis": "local model-plane crossing"
            if orientation_known
            else f"orientation ambiguous; {settings.default_inclination_deg:g}-degree scout design default",
            "terrain_slope_deg": float(slopes[k]),
            "rig": suitable[0].name,
            "compatible_rigs": "; ".join(r.name for r in suitable),
            "core_size": settings.core_size,
            "search_utility": float(score),
            "ip_contribution": 40 * min(ip_strength, 1.5),
            "magnetic_contribution": 25 * min(mag_strength, 1.5),
            **{k + "_contribution": v for k, v in contribution.items()},
            "ip_strength": ip_strength,
            "magnetic_strength": mag_strength,
            "geochemistry_state": "LOCAL_LABORATORY" if len(local_lab) else "NO_LOCAL_LABORATORY",
            "local_lab_samples": int(local_lab.sample_id.nunique()),
            "anomalous_lab_samples": int(anomaly.sample_id.nunique()),
            "local_pxrf_samples": int(local_pxrf.sample_id.nunique()),
            "anomalous_pxrf_samples": int(pxrf_anomaly.sample_id.nunique()),
            "nearest_sample_id": str(samples.iloc[nearest].sample_id)
            if nearest is not None
            else "",
            "nearest_sample_distance_m": float(target_distances[nearest])
            if nearest is not None
            else float("nan"),
            "approval_status": "automated",
            "status": "PROPOSED_EXPLORATION_HOLE",
            "field_constraints": "Collar survey, pad, access, water and hole deviation not verified",
            "target_rationale": f"Test {name} above {volume.threshold:.4g}; IP strength {ip_strength:.2f}, magnetic strength {mag_strength:.2f} relative to configured model thresholds; {len(local_lab)} local laboratory element results; {local_pxrf.sample_id.nunique()} local pXRF screening samples, {pxrf_anomaly.sample_id.nunique()} above the pXRF field fence.",
        }
        if integrated is not None:
            row.update(integrated.describe_hole(row))
        candidates.append(row)
        trace = xyz[k, depths <= length]
        profile = pd.DataFrame(
            {
                "downhole_m": depths[depths <= length],
                "easting": trace[:, 0],
                "northing": trace[:, 1],
                "elevation_m": trace[:, 2],
            }
        )
        for other in volumes:
            value, support, index = other.sample(trace)
            profile[other.name + "_value"] = value
            profile[other.name + "_supported"] = support
            profile[other.name + "_cell_id"] = index
            profile[other.name + "_high"] = support & (value >= other.threshold)
            for mask_name, mask in (other.support_masks or {}).items():
                profile[other.name + "_" + mask_name] = (index >= 0) & np.asarray(mask, bool)[
                    np.maximum(index, 0)
                ]
            for col in ("doi_dc_index", "doi_ip_index", "doi_index", "chargeability_sparse_mv_v"):
                if col in other.mesh.cell_data:
                    profile[other.name + "_" + col] = np.where(
                        index >= 0, np.asarray(other.mesh[col])[np.maximum(index, 0)], np.nan
                    )
        profiles[seed_id] = profile
    if not candidates:
        raise ValueError("No supported targets admit a rig-compatible, contained drill trajectory")
    ranked = pd.DataFrame(candidates).sort_values(
        ["search_utility", "candidate_id"], ascending=[False, True]
    )
    selected = []
    for row in ranked.to_dict("records"):
        if any(
            math.hypot(
                row["aim_easting"] - r["aim_easting"], row["aim_northing"] - r["aim_northing"]
            )
            < settings.hole_spacing_m
            for r in (*committed_holes, *selected)
        ):
            continue
        rank = len(selected) + 1
        number = rank
        while f"{settings.hole_id_prefix}-{number:02d}" in reserved_ids:
            number += 1
        hole_id = f"{settings.hole_id_prefix}-{number:02d}"
        reserved_ids.add(hole_id)
        row.update(
            rank=rank,
            drill_hole_id=hole_id,
            stage="INITIAL" if rank <= settings.initial_holes else "RESERVE",
        )
        bracket = trajectory_robustness(row, by_name[row["source_model"]], terrain, settings)
        row["perturbation_hits"] = sum(r["supported_intersection_m"] > 0 for r in bracket)
        row["perturbation_cases"] = len(bracket)
        row["perturbation_min_intersection_m"] = min(r["supported_intersection_m"] for r in bracket)
        row["confidence"] = (
            "GEOPHYSICAL_TEST; NO_LOCAL_LAB"
            if not row["local_lab_samples"]
            else "MODEL_AND_LOCAL_LAB; UNDRILLED"
        )
        selected.append(row)
        if rank >= settings.initial_holes + settings.reserve_holes:
            break
    if not selected:
        raise ValueError("No additional supported targets remain beyond committed hole spacing")
    return pd.DataFrame(selected), ranked, profiles, rejected
