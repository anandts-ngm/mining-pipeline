"""Straight drill-trajectory geometry and the realisation search for complete hole designs.

``directions``, ``collar_slopes`` and ``trajectories_below_terrain`` are shared trajectory
geometry. The realisation search scores every rig-compatible design aimed at a target region
against the plausible models and ranks the designs over a sweep of trade-offs.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.contracts import Rig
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


# --------------------------------------------------------------------------- realisation search


def region_orientations(model, cells: np.ndarray, *, minimum_cells: int = 6):
    """Per realisation, the unit normal of the region's target cells where they form a plane.

    Returns (R, 3) normals with NaN rows where that realisation's target inside the region is
    too small or not tabular; a hole's true-width factor is then left at one rather than
    invented from a shape that has no attitude.
    """

    centres = model.centres()[cells]
    normals = np.full((model.count, 3), np.nan)
    for r in range(model.count):
        inside = model.target[r, cells]
        if inside.sum() < minimum_cells:
            continue
        axes, extents, _ = target_geometry.principal_frame(centres[inside])
        orientation = target_geometry.orientation_of(axes, extents, cell=model.grid.cell)
        if orientation.shape_class.startswith("tabular"):
            normals[r] = axes[2]
    return normals


def admit_regions(
    regions,
    model,
    depth: np.ndarray,
    *,
    minimum_depth_m: float,
    minimum_cells: int,
    budget: int | None = None,
):
    """Every target region considered for drilling: searched, or excluded with its reason.

    A region is a drilling candidate where at least ``minimum_cells`` of its cells lie deeper
    than ``minimum_depth_m``; shallower ground is tested by trenching, so a region without
    enough deep cells is reported as a trench target. Candidates are ordered by their expected
    persistent volume (persistence summed over their deep cells: the expected number of target
    cells across realisations), not by size alone. With a ``budget`` only that many are searched
    and the rest are recorded as beyond it; without one, every candidate is searched.

    Returns the regions to search (cells restricted to the deep ones) and a table with one row
    per region: its status, the reason and its expected persistent volume.
    """

    rows, candidates = [], []
    for region in regions:
        cells = np.asarray(region["cells"])
        deep = cells[depth[cells] >= minimum_depth_m]
        expected = float(np.asarray(model.persistence)[deep].sum())
        row = {
            "region_id": region["region_id"],
            "cells": int(len(cells)),
            "deep_cells": int(len(deep)),
            "expected_target_cells": expected,
            "priority_rank": None,
            "status": "candidate",
            "reason": "",
        }
        if len(deep) < minimum_cells:
            row["status"] = "trench_target"
            row["reason"] = f"fewer than {minimum_cells} cells deeper than {minimum_depth_m:g} m"
        else:
            candidates.append(dict(region, cells=deep, expected_target_cells=expected))
        rows.append(row)
    candidates.sort(key=lambda region: (-region["expected_target_cells"], region["region_id"]))
    by_id = {row["region_id"]: row for row in rows}
    searched = candidates if budget is None else candidates[: int(budget)]
    for rank, region in enumerate(candidates, start=1):
        row = by_id[region["region_id"]]
        row["priority_rank"] = rank
        if rank <= len(searched):
            row["status"] = "searched"
        else:
            row["status"] = "beyond_budget"
            row["reason"] = (
                f"ranked {rank} of {len(candidates)} by expected persistent volume; the declared "
                f"search budget is {budget} regions"
            )
    return searched, pd.DataFrame(rows)


def _dilate(mask: np.ndarray, cells: int) -> np.ndarray:
    from scipy import ndimage

    if cells <= 0:
        return mask
    return ndimage.binary_dilation(mask, structure=np.ones((3, 3, 3), bool), iterations=cells)


def _candidate_rays(collars, centroid, radius, azimuths, inclinations, search, maximum):
    """Collar-direction pairs whose straight path passes through the region's bounding sphere."""

    vectors = directions(*np.meshgrid(azimuths, inclinations, indexing="ij")).reshape(-1, 3)
    offset = centroid[None, :] - collars
    along = offset @ vectors.T
    closest = np.linalg.norm(offset[:, None, :] - along[:, :, None] * vectors[None, :, :], axis=2)
    reach = np.sqrt(np.maximum(radius**2 - closest**2, 0.0))
    exit_depth = along + reach
    hits = (closest <= radius) & (along > 0)
    length = np.ceil((exit_depth + search.tail_m) / 10.0) * 10.0
    length = np.clip(length, search.minimum_length_m, maximum)
    collar_index, vector_index = np.nonzero(hits & (exit_depth + search.tail_m <= maximum + 1e-6))
    return (
        collars[collar_index],
        vectors[vector_index],
        length[collar_index, vector_index],
        collar_index,
    )


def _path_samples(collar, vector, length, step):
    depths = np.arange(step / 2, length, step)
    return depths, collar[None, :] + depths[:, None] * vector[None, :]


def _weighted_quantiles(values, weights, quantiles):
    values = np.asarray(values, dtype=float)
    finite = np.isfinite(values)
    if not finite.any():
        return [float("nan")] * len(quantiles)
    v, w = values[finite], np.asarray(weights, dtype=float)[finite]
    order = np.argsort(v)
    cumulative = np.cumsum(w[order]) / w.sum()
    return [
        float(v[order][np.searchsorted(cumulative, q, side="left").clip(0, len(v) - 1)])
        for q in quantiles
    ]


def evaluate_path(model, collar, vector, length, region_mask, normals, search, *, rng):
    """Everything the realisations predict for one complete hole design.

    Target metres are counted only inside the region the hole is aimed at; the true-width
    factor ``|d . n|`` applies where that realisation's target is planar. The predicted log is
    the geological class and target flag in each ``bin_m`` bin, the outcome over which the
    expected information gain about the competing interpretations is computed.
    """

    from mining_pipeline.core.drilling.information import expected_information_gain

    depths, points = _path_samples(collar, vector, length, search.step_m)
    index = model.cell_index(points)
    inside = index >= 0
    safe = np.where(inside, index, 0)
    in_region = inside & region_mask[safe]
    hits = model.target[:, safe] & in_region[None, :]
    metres = hits.sum(axis=1) * search.step_m
    factor = np.abs(normals @ vector)
    factor = np.where(np.isfinite(factor), factor, 1.0)
    true_width = metres * factor
    w = model.weights
    entry = np.where(hits.any(axis=1), depths[np.argmax(hits, axis=1)] - search.step_m / 2, np.nan)
    last = hits.shape[1] - 1 - np.argmax(hits[:, ::-1], axis=1)
    exit_ = np.where(hits.any(axis=1), depths[last] + search.step_m / 2, np.nan)
    per_bin = max(1, int(round(search.bin_m / search.step_m)))
    bins = int(math.ceil(len(depths) / per_bin))
    centre_sample = np.minimum(np.arange(bins) * per_bin + per_bin // 2, len(depths) - 1)
    unit = model.classes[:, safe[centre_sample]][model.geology_index].astype(int)
    unit = np.where(inside[centre_sample][None, :], unit, -1)
    unit = np.where(unit < 0, len(model.class_names), unit)
    padded = np.zeros((hits.shape[0], bins * per_bin), dtype=bool)
    padded[:, : hits.shape[1]] = hits
    flag = padded.reshape(hits.shape[0], bins, per_bin).any(axis=2)
    outcome = unit * 2 + flag
    categories = (len(model.class_names) + 1) * 2
    information = expected_information_gain(
        outcome,
        w,
        model.groups,
        categories=categories,
        error=search.logging_error,
        samples=search.information_samples,
        rng=rng,
    )
    uncommitted = model.plausibility_mean[safe] - model.belief_mean[safe]
    unknown_fraction = float(np.mean(np.where(inside, uncommitted > 0.8, True)))
    p10, p50, p90 = _weighted_quantiles(metres, w, (0.1, 0.5, 0.9))
    entry_q = _weighted_quantiles(entry, w, (0.1, 0.5, 0.9))
    exit_q = _weighted_quantiles(exit_, w, (0.1, 0.5, 0.9))
    on_target = hits.any(axis=0)
    support = {}
    for name in model.source_target_mean:
        if on_target.any():
            cells = safe[on_target]
            support[name] = float(
                np.mean(
                    model.source_target_mean[name][cells] - model.source_against_mean[name][cells]
                )
            )
        else:
            support[name] = float("nan")
    return {
        "expected_target_m": float(w @ metres),
        "expected_true_width_m": float(w @ true_width),
        "hit_fraction": float(w @ (true_width >= search.minimum_target_m)),
        "target_m_p10": p10,
        "target_m_p50": p50,
        "target_m_p90": p90,
        "entry_m_p10": entry_q[0],
        "entry_m_p50": entry_q[1],
        "entry_m_p90": entry_q[2],
        "exit_m_p10": exit_q[0],
        "exit_m_p50": exit_q[1],
        "exit_m_p90": exit_q[2],
        "planar_fraction": float(w @ np.isfinite(normals[:, 0])),
        "information_gain_nats": information,
        "unknown_path_fraction": unknown_fraction,
        "path_conflict_mean": float(np.mean(model.conflict_mean[safe][inside]))
        if inside.any()
        else float("nan"),
        "source_balance": support,
        "outcome": outcome.astype(np.int16),
        "categories": categories,
    }


def search_region(
    model,
    region,
    *,
    terrain,
    boundary,
    rigs: list[Rig],
    search,
    existing=None,
    rng,
):
    """Every feasible complete design aimed at one target region, screened then fully scored.

    Screening uses persistence along the path, which is the exact expected target length over
    the realisations, so no design is dropped for a reason the full evaluation would reverse.
    """

    from scipy.spatial import KDTree
    from shapely.geometry import LineString

    cells = region["cells"]
    shape = model.grid.shape
    mask = np.zeros(model.grid.count, dtype=bool)
    mask[cells] = True
    mask = _dilate(mask.reshape(shape), search.region_dilation_cells).ravel()
    centres = model.centres()
    centroid = region["centroid"]
    radius = float(np.max(np.linalg.norm(centres[mask] - centroid, axis=1))) + model.grid.cell
    maximum = min(
        search.maximum_length_m,
        max(rig.limit(search.core_size) for rig in rigs),
    )
    depth_below = float(np.nanmax(terrain(centroid[None, 0], centroid[None, 1])) - centroid[2])
    reach = max(depth_below, 0.0) / math.tan(math.radians(min(search.inclinations_deg))) + radius
    xs = np.arange(centroid[0] - reach, centroid[0] + reach + 1e-6, search.collar_spacing_m)
    ys = np.arange(centroid[1] - reach, centroid[1] + reach + 1e-6, search.collar_spacing_m)
    gx, gy = np.meshgrid(xs, ys)
    gx, gy = gx.ravel(), gy.ravel()
    keep = np.hypot(gx - centroid[0], gy - centroid[1]) <= reach
    gx, gy = gx[keep], gy[keep]
    from shapely import contains_xy

    keep = contains_xy(boundary, gx, gy)
    gx, gy = gx[keep], gy[keep]
    gz = np.asarray(terrain(gx, gy), dtype=float)
    slope = collar_slopes(terrain, gx, gy)
    keep = np.isfinite(gz) & np.isfinite(slope) & (slope <= search.maximum_terrain_slope_deg)
    collars = np.column_stack((gx[keep], gy[keep], gz[keep]))
    if not len(collars):
        return pd.DataFrame(), {}
    azimuths = np.arange(0.0, 360.0, search.azimuth_step_deg)
    inclinations = np.asarray(
        [
            d
            for d in search.inclinations_deg
            if any(r.minimum_inclination_deg <= d <= r.maximum_inclination_deg for r in rigs)
        ],
        dtype=float,
    )
    starts, vectors, lengths, _ = _candidate_rays(
        collars, centroid, radius, azimuths, inclinations, search, maximum
    )
    if not len(starts):
        return pd.DataFrame(), {}
    expected = np.zeros(len(starts))
    regional = np.where(mask, model.persistence, 0.0)
    for start in range(0, len(starts), 4096):
        stop = min(start + 4096, len(starts))
        longest = float(lengths[start:stop].max())
        depths = np.arange(search.step_m / 2, longest, search.step_m)
        points = starts[start:stop, None, :] + depths[None, :, None] * vectors[start:stop, None, :]
        index = model.cell_index(points.reshape(-1, 3)).reshape(stop - start, len(depths))
        valid = (index >= 0) & (depths[None, :] <= lengths[start:stop, None])
        expected[start:stop] = (
            np.where(valid, regional[np.maximum(index, 0)], 0.0).sum(axis=1) * search.step_m
        )
    order = np.argsort(-expected, kind="stable")
    order = order[expected[order] > 0][: search.screen_paths * 4]
    tree = None
    if existing is not None and len(existing):
        tree = KDTree(np.asarray(existing, dtype=float))
    rows, outcomes = [], {}
    for k in order:
        if len(rows) >= search.screen_paths:
            break
        collar, vector, length = starts[k], vectors[k], float(lengths[k])
        if not trajectories_below_terrain(collar, vector, length, terrain, step=search.step_m)[0]:
            continue
        end = collar + vector * length
        if not boundary.covers(LineString([collar[:2], end[:2]])):
            continue
        inclination = float(-math.degrees(math.asin(vector[2])))
        suitable = [r for r in rigs if r.accepts(search.core_size, round(inclination, 6), length)]
        if not suitable:
            continue
        if tree is not None:
            _, points = _path_samples(collar, vector, length, search.step_m)
            nearest, _ = tree.query(points)
            if float(nearest.min()) < search.minimum_separation_m:
                continue
        normals = region.setdefault("normals", region_orientations(model, np.flatnonzero(mask)))
        scored = evaluate_path(model, collar, vector, length, mask, normals, search, rng=rng)
        azimuth = float(math.degrees(math.atan2(vector[0], vector[1])) % 360.0)
        design_id = f"{region['region_id']}-{len(rows) + 1:04d}"
        outcomes[design_id] = scored.pop("outcome")
        balance = scored.pop("source_balance")
        scored.pop("categories")
        rows.append(
            {
                "design_id": design_id,
                "region_id": region["region_id"],
                "easting": float(collar[0]),
                "northing": float(collar[1]),
                "rl_m": float(collar[2]),
                "azimuth_deg": round(azimuth, 3),
                "dip_deg": -round(inclination, 3),
                "planned_depth_m": length,
                "terrain_slope_deg": float(
                    collar_slopes(terrain, collar[None, 0], collar[None, 1])[0]
                ),
                "rig": suitable[0].name,
                "screen_expected_target_m": float(expected[k]),
                **scored,
                **{f"source_balance_{name}": value for name, value in balance.items()},
            }
        )
    return pd.DataFrame(rows), outcomes


def pareto_front(
    table,
    maximise=("expected_true_width_m", "information_gain_nats"),
    minimise=("planned_depth_m",),
):
    """Rows no other row beats on every objective at once."""

    values = np.column_stack(
        [table[c].to_numpy(float) for c in maximise] + [-table[c].to_numpy(float) for c in minimise]
    )
    dominated = np.zeros(len(values), dtype=bool)
    for i in range(len(values)):
        better_or_equal = (values >= values[i]).all(axis=1)
        strictly = (values > values[i]).any(axis=1)
        dominated[i] = bool((better_or_equal & strictly).any())
    return ~dominated


def rank_designs(table, search):
    """Utility under every swept trade-off, and how often each design stays in the top ``k``.

    ``U = E[true width]/m_ref + lambda * EIG - mu * length/L_ref``. The swept weights are
    reported with the result; no single pair is privileged.
    """

    frame = table.copy()
    if frame.empty:
        return frame
    frame["pareto_optimal"] = pareto_front(frame)
    in_top = np.zeros(len(frame))
    utilities = []
    for lam in search.information_weights:
        for mu in search.length_weights:
            utility = (
                frame["expected_true_width_m"] / search.reference_target_m
                + lam * frame["information_gain_nats"]
                - mu * frame["planned_depth_m"] / search.reference_length_m
            )
            utilities.append(utility.to_numpy())
            ranks = (-utility).rank(method="min").to_numpy()
            in_top += ranks <= search.top_k
    frame["top_k_share"] = in_top / len(utilities)
    frame["utility_median"] = np.median(np.vstack(utilities), axis=0)
    return frame.sort_values(
        ["pareto_optimal", "top_k_share", "utility_median", "design_id"],
        ascending=[False, False, False, True],
    ).reset_index(drop=True)


def select_programme(
    ranked, outcomes, model, search, *, rng, information_weight=1.0, length_weight=1.0
):
    """Greedy sequential choice of holes by marginal utility, information counted jointly.

    Each step adds the design with the largest ``E[true width]/m_ref + lambda * [I(K; Y_S, Y_h)
    - I(K; Y_S)] - mu * length/L_ref``, never within the minimum separation of a chosen hole.
    Information already bought by earlier holes is not paid for twice; greedy selection is
    within a constant factor of the best set because information gain is submodular.
    """

    from mining_pipeline.core.drilling.information import (
        expected_information_gain,
        joint_predictions,
    )

    if ranked.empty:
        return ranked
    categories = (len(model.class_names) + 1) * 2
    chosen: list[dict] = []
    chosen_paths: list[np.ndarray] = []
    current_information = 0.0
    pool = ranked.copy()
    wanted = search.initial_holes + search.reserve_holes
    while len(chosen) < wanted and len(pool):
        best, best_gain, best_information = None, -np.inf, 0.0
        for row in pool.to_dict("records"):
            collar = np.array([row["easting"], row["northing"], row["rl_m"]])
            vector = directions(row["azimuth_deg"], -row["dip_deg"])
            _, points = _path_samples(collar, vector, row["planned_depth_m"], search.step_m)
            if any(
                np.min(np.linalg.norm(points[:, None, :] - other[None, :, :], axis=2))
                < search.minimum_separation_m
                for other in chosen_paths
            ):
                continue
            joint = joint_predictions(
                *[outcomes[c["design_id"]] for c in chosen], outcomes[row["design_id"]]
            )
            information = expected_information_gain(
                joint,
                model.weights,
                model.groups,
                categories=categories,
                error=search.logging_error,
                samples=search.information_samples,
                rng=rng,
            )
            gain = (
                row["expected_true_width_m"] / search.reference_target_m
                + information_weight * (information - current_information)
                - length_weight * row["planned_depth_m"] / search.reference_length_m
            )
            if gain > best_gain:
                best, best_gain, best_information = row, gain, information
        if best is None:
            break
        collar = np.array([best["easting"], best["northing"], best["rl_m"]])
        vector = directions(best["azimuth_deg"], -best["dip_deg"])
        chosen_paths.append(
            _path_samples(collar, vector, best["planned_depth_m"], search.step_m)[1]
        )
        rank = len(chosen) + 1
        chosen.append(
            dict(
                best,
                programme_rank=rank,
                drill_hole_id=f"{search.hole_id_prefix}-{rank:02d}",
                stage="INITIAL" if rank <= search.initial_holes else "RESERVE",
                marginal_information_nats=best_information - current_information,
                cumulative_information_nats=best_information,
                marginal_utility=best_gain,
            )
        )
        current_information = best_information
        pool = pool[pool.design_id != best["design_id"]]
    return pd.DataFrame(chosen)


def deviation_intervals(model, row, region_mask, search, *, rng):
    """Target intervals of one design across realisations and plausible deviated paths.

    The planned hole is set out with ``setout_sd_m`` horizontal error and drilled with the
    declared random-walk deviation; each realisation meets one drawn path. Quantiles are over
    that joint spread, not over geology alone.
    """

    from mining_pipeline.core.drilling.trajectories import DeviationModel, desurvey, deviation_draws

    draws = search.deviation_draws
    deviation = DeviationModel(search.sd_azimuth_deg_per_100m, search.sd_dip_deg_per_100m)
    md, azimuth, dip = deviation_draws(
        row["azimuth_deg"], -row["dip_deg"], row["planned_depth_m"], deviation, draws=draws, rng=rng
    )
    collars = np.tile([row["easting"], row["northing"], row["rl_m"]], (draws, 1)).astype(float)
    collars[:, :2] += rng.normal(0.0, search.setout_sd_m, (draws, 2))
    depths = np.arange(search.step_m / 2, row["planned_depth_m"], search.step_m)
    paths = desurvey(collars, md, azimuth, dip, depths)
    pick = rng.integers(0, draws, model.count)
    index = model.cell_index(paths[pick].reshape(-1, 3)).reshape(model.count, len(depths))
    inside = index >= 0
    safe = np.where(inside, index, 0)
    hits = model.target[np.arange(model.count)[:, None], safe] & inside & region_mask[safe]
    metres = hits.sum(axis=1) * search.step_m
    entry = np.where(hits.any(axis=1), depths[np.argmax(hits, axis=1)] - search.step_m / 2, np.nan)
    last = hits.shape[1] - 1 - np.argmax(hits[:, ::-1], axis=1)
    exit_ = np.where(hits.any(axis=1), depths[last] + search.step_m / 2, np.nan)
    w = model.weights
    out = {"deviated_hit_fraction": float(w @ (metres >= search.minimum_target_m))}
    for name, values in (("target_m", metres), ("entry_m", entry), ("exit_m", exit_)):
        for q, value in zip(
            (10, 50, 90), _weighted_quantiles(values, w, (0.1, 0.5, 0.9)), strict=True
        ):
            out[f"deviated_{name}_p{q}"] = value
    lateral = np.linalg.norm(paths[:, -1, :2] - paths[:, -1, :2].mean(axis=0), axis=1)
    out["toe_lateral_spread_p90_m"] = float(np.percentile(lateral, 90))
    return out
