"""Terrain-aware inversion of gamma-ray readings for ground-surface concentrations.

"3-D" here means the 3-D ground surface and flight path, not depth: gamma rays come from the top
30-50 cm. Each accepted line reading is modelled as the sum over ground facets of concentration
times the facet's sensitivity (``terrain_kernel``), at the three positions where the spectra it
sums were taken, and the concentrations are found by a regularised least-squares fit with SimPEG
(Minty & Brodie 2016). This module runs the survey: the frame and ground, the attenuation from
the repeated passes (``pass_attenuation``, the climbs beside it as a check), and per quantity the
fits, the uncertainty layers and the checks, in the modules it draws on:

- ``inversion_readings``: the readings as flown with their errors, and where the detector was;
- ``inversion_fit``: the bounded, regularised fit and the held-out folds;
- ``inversion_uncertainty``: the posterior about the fit, the sigma layers and their coverage of
  the held-out errors;
- ``inversion_checks``: the held-out lines against the Stage 2 kriging and the take-off sites.

A flat-earth variant fits the same readings over a level plane at each position's detector
elevation less the terrain under it: the 2-D deconvolution of Billings, Minty & Newsam (2003).
Its ratio to the terrain fit is the terrain effect. The Stage 2 grids, divided by the flat-ground
kernel's response at the reference clearance, are the before layer.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

import numpy as np
import pandas as pd
import shapely

from mining_pipeline.core.radiometrics import gridding, height, terrain_kernel
from mining_pipeline.core.radiometrics.contracts import RadiometricSettings
from mining_pipeline.core.radiometrics.corrections import U_FROM_K_WEIGHT
from mining_pipeline.core.radiometrics.inversion_checks import (
    SHARED_BY_FOLDS,
    acceptance,
    block_overlap,
    block_passed,
    compare_spots,
    held_out_scores,
    kriging_held_out,
    paired_bootstrap,
    take_off_spots,
)
from mining_pipeline.core.radiometrics.inversion_fit import (
    Fit,
    Operator,
    fit,
    held_out,
    line_folds,
)
from mining_pipeline.core.radiometrics.inversion_readings import (
    QUANTITIES,
    detector_elevation,
    readings,
    track_positions,
)
from mining_pipeline.core.radiometrics.inversion_uncertainty import (
    LevelErrors,
    level_errors,
    posterior,
    predictive_coverage,
    predictive_sample,
    sigma_layers,
)

#: Quantity -> the climb fit that calibrates its attenuation. U-238 is interpolated between K-40
#: and Th-232, as its height coefficient is (``corrections.U_FROM_K_WEIGHT``).
_CLIMB_FITS = {"k_pct": "k40_bq_kg", "eth_ppm": "th232_bq_kg", "tc_cps": "tc_cps"}
LAYERS = (
    "estimate",
    "anomaly_sigma",
    "total_sigma",
    "posterior_sigma",
    "noise_sigma",
    "level_sigma",
    "floor_sigma",
    "attenuation_sigma",
    "resolution",
    "flat_estimate",
    "terrain_effect",
    "before_after",
)
#: Valleys and ridges for the terrain-effect summary: a cell this far below or above the mean
#: elevation of the square of ``_TPI_HALF_WIDTH_M`` around it.
_TPI_THRESHOLD_M = 10.0
_TPI_HALF_WIDTH_M = 150.0


def _published(grids: gridding.Grids, frame) -> np.ndarray:
    """Cells inside the Stage 2 grids' reach (already clipped to the licence)."""

    x, y = frame.centres()
    if grids.coverage.empty:
        return np.zeros(x.shape, dtype=bool)
    return shapely.contains_xy(grids.coverage.union_all(), x, y)


def _stage2_on(grids: gridding.Grids, quantity: str, frame) -> np.ndarray:
    """The Stage 2 estimate at each inversion cell centre: the 20 m cell holding it."""

    x, y = frame.centres()
    source = grids.frame
    column = np.floor((x - source.west) / source.cell_m).astype(int)
    row = np.floor((source.north - y) / source.cell_m).astype(int)
    inside = (column >= 0) & (column < source.columns) & (row >= 0) & (row < source.rows)
    out = np.full(x.shape, np.nan)
    estimate = grids.layers.get(quantity, {}).get("estimate")
    if estimate is not None:
        out[inside] = estimate[row[inside], column[inside]]
    return out


def _terrain_effect_summary(effect, elevation, frame, published) -> dict:
    from scipy import stats

    from mining_pipeline.core.terrain.dem import local_relief

    position = np.ma.filled(
        local_relief(elevation, int(round(_TPI_HALF_WIDTH_M / frame.cell_m))), np.nan
    ).astype(float)
    usable = published & np.isfinite(effect) & np.isfinite(position)
    if not usable.any():
        return {}
    values, relief = effect[usable], position[usable]
    valley, ridge = relief < -_TPI_THRESHOLD_M, relief > _TPI_THRESHOLD_M
    return {
        "percentiles_5_25_50_75_95": [float(v) for v in np.percentile(values, [5, 25, 50, 75, 95])],
        "valley_median": float(np.median(values[valley])) if valley.any() else None,
        "ridge_median": float(np.median(values[ridge])) if ridge.any() else None,
        "valley_cells": int(valley.sum()),
        "ridge_cells": int(ridge.sum()),
        "spearman_with_topographic_position": float(stats.spearmanr(values, relief).statistic),
        "topographic_position": f"elevation less the mean over {2 * _TPI_HALF_WIDTH_M:g} m "
        f"squares; valleys below -{_TPI_THRESHOLD_M:g} m, ridges above +{_TPI_THRESHOLD_M:g} m",
    }


@dataclass
class InversionResult:
    frame: object
    #: Quantity -> layer (``LAYERS``) -> north-up array over ``frame``, NaN outside the reach.
    layers: dict[str, dict[str, np.ndarray]]
    report: dict
    seconds: dict[str, float] = field(default_factory=dict)


def pass_attenuation(
    records: pd.DataFrame,
    terrain: terrain_kernel.Surface,
    elevation: pd.Series,
    reference_density: float,
    settings: RadiometricSettings,
) -> dict[str, dict]:
    """The effective attenuation of K-40, Th-232 and the total count from the repeated passes.

    The readings are those the height response is measured on (``height.qualifying_cells``):
    accepted readings of ground cells crossed on several passes at different heights. Each is
    placed as the inversion places its readings (``track_positions`` at ``elevation``) over
    ``terrain``, whose frame must reach a kernel radius beyond them, and its kernel row sum is
    computed at every ``terrain_kernel.PASS_MU_GRID`` value in one kernel build; the attenuation
    is fitted with each cell's level free (``terrain_kernel.fit_cell_attenuation``). These are
    the readings the inversion fits, flown at the survey's heights, as IAEA-TECDOC-1363 takes
    height coefficients from flights over a test line; the climbs over the take-off pads are
    reported beside them as a check.
    """

    accepted = records[records.accepted.astype(bool)]
    out = {}
    for quantity, column in _CLIMB_FITS.items():
        cells = height.qualifying_cells(
            accepted,
            column,
            cell_m=settings.height_cell_m,
            min_records=settings.height_cell_min_records,
            min_passes=settings.height_cell_min_passes,
            min_spread_m=settings.height_cell_min_spread_m,
        )
        x, y, z = track_positions(cells, records, elevation)
        density = cells.air_density_kg_m3.to_numpy(dtype=float) / reference_density
        usable = np.all(np.isfinite(np.stack((x, y, z))), axis=(0, 2)) & np.isfinite(density)
        cells, x, y, z, density = cells[usable], x[usable], y[usable], z[usable], density[usable]
        if cells.cell.nunique() < 3:
            out[quantity] = {"mu_per_m": None, "cells": int(cells.cell.nunique())}
            continue
        around = replace(
            terrain,
            active=terrain_kernel.cells_within(
                terrain.frame, x.ravel(), y.ravel(), settings.inversion_kernel_radius_m
            ),
        )
        built = terrain_kernel.kernel(
            around,
            x,
            y,
            z,
            mu_per_m=terrain_kernel.PASS_MU_GRID,
            density_ratio=density,
            radius_m=settings.inversion_kernel_radius_m,
            calibration_height_m=settings.inversion_calibration_height_m,
            occlusion_tolerance_m=settings.inversion_occlusion_tolerance_m,
        )
        sums = np.column_stack(
            [np.asarray(matrix.sum(axis=1)).ravel() for matrix in built.matrices]
        )
        del built
        fitted = terrain_kernel.fit_cell_attenuation(
            sums,
            np.log(cells[column].to_numpy(dtype=float)),
            cells.cell.to_numpy(),
            samples=settings.bootstrap_samples,
            seed=settings.seed,
        )
        fitted["exponential_equivalent_at_reference_per_m"] = terrain_kernel.exponential_equivalent(
            settings.reference_clearance_m,
            fitted["mu_per_m"],
            radius_m=settings.inversion_kernel_radius_m,
        )
        out[quantity] = fitted
    return out


def _attenuation(
    passes: dict[str, dict],
    climb_records: pd.DataFrame,
    reference_density: float,
    settings: RadiometricSettings,
    responses: dict | None,
) -> dict[str, dict]:
    """Each quantity's applied attenuation: the repeated passes', else the climbs'.

    U-238 is interpolated between K-40 and Th-232, as its height coefficient is. The climbs
    are fitted as an independent check and give each pad's difference from its surroundings at
    the applied attenuation.
    """

    radius = settings.inversion_kernel_radius_m

    def climbs(column: str, levels_at: float | None) -> dict:
        return terrain_kernel.calibrate_attenuation(
            climb_records,
            column,
            window_m=settings.climb_window_m,
            reference_density=reference_density,
            radius_m=radius,
            calibration_height_m=settings.inversion_calibration_height_m,
            reference_clearance_m=settings.reference_clearance_m,
            samples=settings.bootstrap_samples,
            seed=settings.seed,
            levels_at=levels_at,
        )

    out: dict[str, dict] = {}
    for quantity, column in _CLIMB_FITS.items():
        fitted = passes.get(quantity, {})
        if fitted.get("mu_per_m"):
            entry = {
                "mu_per_m": fitted["mu_per_m"],
                "interval": fitted["interval"],
                "source": "repeated_passes",
                "basis": "repeated passes over the same ground cells, through the terrain kernel",
            }
        else:
            check = climbs(column, None)
            entry = {
                "mu_per_m": check.get("mu_per_m"),
                "interval": check.get("interval", [None, None]),
                "source": "climbs" if check.get("mu_per_m") else "none",
                "basis": "climbs over the take-off pads: too few repeated passes",
            }
        entry["passes"] = fitted
        entry["climbs"] = climbs(column, entry["mu_per_m"])
        out[quantity] = entry
    k, th = out["k_pct"], out["eth_ppm"]
    if k.get("mu_per_m") and th.get("mu_per_m"):

        def between(first, second):
            return U_FROM_K_WEIGHT * first + (1 - U_FROM_K_WEIGHT) * second

        mu = between(k["mu_per_m"], th["mu_per_m"])
        out["eu_ppm"] = {
            "mu_per_m": mu,
            "interval": [between(a, b) for a, b in zip(k["interval"], th["interval"], strict=True)]
            if None not in k["interval"] and None not in th["interval"]
            else [None, None],
            "source": "interpolated",
            "derived_from": [
                {"quantity": "k_pct", "weight": U_FROM_K_WEIGHT, "source": k["source"]},
                {"quantity": "eth_ppm", "weight": 1 - U_FROM_K_WEIGHT, "source": th["source"]},
            ],
            "basis": "interpolated between K-40 and Th-232 by narrow-beam air attenuation, as "
            "the height coefficient is; the onboard U-238 is too noisy to calibrate alone",
            "climbs": climbs("u238_bq_kg", mu),
        }
    responses = responses or {}
    for quantity, entry in out.items():
        nuclide = QUANTITIES[quantity][2]
        mu = entry.get("mu_per_m")
        if mu:
            entry["mu_stp_per_m"] = mu * height.STP_DENSITY / reference_density
            entry["reference_air_density_kg_m3"] = reference_density
            entry["kernel_radius_m"] = radius
            entry["exponential_equivalent_at_reference_per_m"] = (
                terrain_kernel.exponential_equivalent(
                    settings.reference_clearance_m, mu, radius_m=radius
                )
            )
            entry["relative_response_at_reference"] = float(
                terrain_kernel.relative_response(
                    settings.reference_clearance_m,
                    mu,
                    radius_m=radius,
                    calibration_height_m=settings.inversion_calibration_height_m,
                )
            )
        entry["pad_to_surroundings"] = entry["climbs"].get("pad_to_surroundings")
        if nuclide is not None and nuclide in terrain_kernel.NARROW_BEAM_CM2_G:
            # Unscattered photons alone, at any radius: the fitted coefficients hold the
            # scattered photons that still reach the detector within the kernel's radius.
            entry["narrow_beam_mu_per_m"] = (
                terrain_kernel.NARROW_BEAM_CM2_G[nuclide] * reference_density / 10.0
            )
        fitted = responses.get(nuclide or "tc")
        if fitted is not None:
            entry["height_py_exponential_per_m"] = {
                "passes": fitted.mu_per_m,
                "passes_interval": list(fitted.mu_interval),
                "climbs": fitted.climb_mu_per_m,
                "climbs_interval": list(fitted.climb_mu_interval),
            }
    return out


@dataclass
class _Survey:
    """What every quantity's inversion shares: the frame and ground, the line readings and where
    their spectra were taken, the published cells and their Stage 2 blocks, and the probes."""

    frame: gridding.Frame
    elevation: np.ndarray
    ground: terrain_kernel.Surface
    level: terrain_kernel.Surface
    rows: pd.DataFrame
    positions: tuple[np.ndarray, np.ndarray, np.ndarray]
    published: np.ndarray
    blocks: np.ndarray
    probe_cells: np.ndarray
    check_cells: np.ndarray


def _probe_cells(ground: terrain_kernel.Surface, published: np.ndarray, settings) -> tuple:
    """The published cells to probe (model order) and the ones also solved exactly."""

    published_numbers = ground.number[published]
    probe_cells = np.zeros(ground.cells, dtype=bool)
    probe_cells[published_numbers] = True
    check_cells = (
        np.random.default_rng(settings.seed).choice(
            published_numbers,
            min(settings.inversion_probe_checks, len(published_numbers)),
            replace=False,
        )
        if len(published_numbers)
        else np.array([], dtype=np.int64)
    )
    return probe_cells, check_cells


@dataclass
class _Fits:
    """One quantity's kernels and fits, and the model's relative change across the
    attenuation's 5-95% interval."""

    terrain: Operator
    flat: Operator
    terrain_fit: Fit
    flat_fit: Fit
    reference: float
    relative_change: np.ndarray
    side_settled: list
    sides: list
    kernel: dict


def _fits(survey: _Survey, data, mu: float, interval, reference_density, settings, say) -> _Fits:
    """The terrain and flat-earth kernels and fits, and the fits at the attenuation's 5% and
    95% values with beta fixed at the main fit's."""

    ground, radius = survey.ground, settings.inversion_kernel_radius_m
    x, y, z = (
        values[survey.rows.index.get_indexer(data.frame.index)] for values in survey.positions
    )
    ratio = data.frame.air_density_kg_m3.to_numpy(dtype=float) / reference_density
    # The attenuation's 5% and 95% values are built with it, for the fits that carry its
    # uncertainty into the model.
    interval = [value for value in interval or () if value]
    sides = interval if len(interval) == 2 else []
    terrain = terrain_kernel.kernel(
        ground,
        x,
        y,
        z,
        mu_per_m=[mu, *sides],
        density_ratio=ratio,
        radius_m=radius,
        calibration_height_m=settings.inversion_calibration_height_m,
        occlusion_tolerance_m=settings.inversion_occlusion_tolerance_m,
    )
    flat = terrain_kernel.kernel(
        survey.level,
        x,
        y,
        z - ground.sample(x, y),
        mu_per_m=mu,
        density_ratio=ratio,
        radius_m=radius,
        calibration_height_m=settings.inversion_calibration_height_m,
        occlusion=False,
    )
    matrix, side_matrices = terrain.matrices[0], list(terrain.matrices[1:])
    sums = np.asarray(matrix.sum(axis=1)).ravel()
    kernel = {
        "terrain_nonzeros": int(matrix.nnz),
        "flat_nonzeros": int(flat.matrices[0].nnz),
        "hidden_pair_share": terrain.hidden_share,
        "hidden_weight_share_median_p99_max": [
            float(v) for v in np.percentile(terrain.hidden_weight_share, [50, 99, 100])
        ],
        "facing_away_share": terrain.facing_away_share,
        "median_row_sum": float(np.median(sums)),
    }
    del terrain
    reference = float(np.median(data.observed / sums))
    say("terrain fit")
    terrain_operator, flat_operator = Operator(matrix), Operator(flat.matrices[0])
    terrain_fit = fit(
        terrain_operator, data.observed, data.sigma, ground, settings, reference=reference
    )
    say("flat-earth fit")
    flat_fit = fit(
        flat_operator, data.observed, data.sigma, survey.level, settings, reference=reference
    )
    relative_change = np.full(ground.cells, np.nan)
    side_settled = []
    if side_matrices:
        say("fits at the attenuation's 5% and 95%")
        side_models = []
        for side in side_matrices:
            side_fit = fit(
                Operator(side),
                data.observed,
                data.sigma,
                ground,
                settings,
                reference=reference,
                beta=terrain_fit.beta,
                start=terrain_fit.model,
            )
            side_models.append(side_fit.model)
            side_settled.append(side_fit.settled)
        # The 5-95% interval spans 2 x 1.645 sigma of a normal estimate.
        with np.errstate(divide="ignore", invalid="ignore"):
            relative_change = np.abs(side_models[1] - side_models[0]) / (
                2 * height._Z90 * np.abs(terrain_fit.model)
            )
    return _Fits(
        terrain_operator,
        flat_operator,
        terrain_fit,
        flat_fit,
        reference,
        relative_change,
        side_settled,
        sides,
        kernel,
    )


def _leave_lines_out(
    survey: _Survey,
    data,
    quantity: str,
    fits: _Fits,
    predictive: pd.DataFrame,
    grids: gridding.Grids,
    settings,
    compare_kriging: bool,
) -> dict:
    """The held-out folds: each method's errors per block, the pass rule against the kriging,
    the blocks' overlap and the sigmas' coverage."""

    frame_rows = data.frame
    folds = line_folds(frame_rows.line_id.to_numpy(), settings.inversion_folds, settings.seed)
    held_terrain, settled_terrain = held_out(
        fits.terrain,
        data,
        folds,
        survey.ground,
        settings,
        reference=fits.reference,
        beta=fits.terrain_fit.beta,
    )
    held_flat, settled_flat = held_out(
        fits.flat,
        data,
        folds,
        survey.level,
        settings,
        reference=fits.reference,
        beta=fits.flat_fit.beta,
    )
    kriged = (
        kriging_held_out(data, quantity, folds, grids)
        if compare_kriging
        else np.full(len(data.observed), np.nan)
    )
    validation: dict = {
        "folds": {
            "folds": settings.inversion_folds,
            "lines": int(frame_rows.line_id.nunique()),
            "settled_fits": {"terrain": settled_terrain, "flat": settled_flat},
            "fold_iteration_cap": settings.inversion_fold_max_iterations,
            "kriging_compared": compare_kriging,
            "shared": SHARED_BY_FOLDS,
        }
    }
    if not grids.coverage.empty:
        validation["block_overlap"] = block_overlap(frame_rows, grids.coverage)
    validation["coverage"] = predictive_coverage(
        data.observed - held_terrain, data, predictive, frame_rows.block_id.to_numpy()
    )
    for block_id in sorted(frame_rows.block_id.dropna().unique()):
        chosen = (frame_rows.block_id == block_id).to_numpy() & (
            np.isfinite(kriged) if compare_kriging else True
        )
        if chosen.sum() < 10:
            continue
        entry: dict = {
            method: held_out_scores(
                data.observed[chosen], predicted[chosen], data.sigma[chosen], data.counting[chosen]
            )
            for method, predicted in (
                ("terrain_inversion", held_terrain),
                ("flat_inversion", held_flat),
                *((("stage2_kriging", kriged),) if compare_kriging else ()),
            )
        }
        entry["passed"] = None
        if compare_kriging:
            entry["terrain_minus_kriging"] = paired_bootstrap(
                data.observed[chosen],
                held_terrain[chosen],
                kriged[chosen],
                frame_rows.line_id.to_numpy()[chosen],
                samples=settings.bootstrap_samples,
                seed=settings.seed,
                margin_pct=settings.inversion_non_inferiority_margin_pct,
            )
            entry["passed"] = block_passed(
                entry["terrain_minus_kriging"], settings.inversion_non_inferiority_margin_pct
            )
        validation.setdefault("blocks", {})[str(block_id)] = entry
    return validation


def _invert_quantity(
    survey: _Survey,
    quantity: str,
    mu: float,
    attenuation: dict,
    records: pd.DataFrame,
    grids: gridding.Grids,
    settings: RadiometricSettings,
    *,
    reference_density: float,
    variance_floors,
    levelling,
    compare_kriging: bool,
    say,
) -> tuple[dict, dict]:
    """One quantity's layers over the frame and its report entry."""

    started = time.perf_counter()
    ground, published = survey.ground, survey.published
    data = readings(survey.rows, quantity, settings, variance_floors)
    fits = _fits(
        survey,
        data,
        mu,
        attenuation.get("interval"),
        reference_density,
        settings,
        lambda step: say(f"inversion: {quantity} {step}"),
    )
    say(f"inversion: {quantity} posterior")
    flight_levels = level_errors(data, quantity, levelling)
    spread = posterior(
        fits.terrain,
        data.sigma,
        data.floor,
        fits.terrain_fit,
        ground,
        settings,
        probe_cells=survey.probe_cells,
        check_cells=survey.check_cells,
        level=flight_levels if isinstance(flight_levels, LevelErrors) else None,
        predictive_readings=predictive_sample(data.frame, settings),
    )
    uncertainty, uncertainty_report = sigma_layers(
        ground, spread, fits.relative_change, fits.terrain_fit.model, survey.blocks, published
    )
    estimate = ground.to_grid(fits.terrain_fit.model)
    flat_estimate = ground.to_grid(fits.flat_fit.model)
    relative = terrain_kernel.relative_response(
        settings.reference_clearance_m,
        mu,
        radius_m=settings.inversion_kernel_radius_m,
        calibration_height_m=settings.inversion_calibration_height_m,
    )
    before = _stage2_on(grids, quantity, survey.frame) / float(relative)
    with np.errstate(divide="ignore", invalid="ignore"):
        effect = np.where(flat_estimate > 0, estimate / flat_estimate, np.nan)
        before_after = np.where(before > 0, estimate / before, np.nan)
    full = {
        "estimate": estimate,
        **uncertainty,
        "resolution": ground.to_grid(spread.resolution),
        "flat_estimate": flat_estimate,
        "terrain_effect": effect,
        "before_after": before_after,
    }
    validation: dict = {}
    if settings.inversion_folds >= 2:
        say(f"inversion: {quantity} held-out folds")
        validation = _leave_lines_out(
            survey, data, quantity, fits, spread.predictive, grids, settings, compare_kriging
        )
    spots = take_off_spots(records, quantity, settings, variance_floors)
    pads = attenuation.get("climbs", {}).get("pads")
    # The flat-earth and Stage 2 surfaces face the same rule, so a pass shows what the rule can
    # tell apart.
    spot_check = {
        surface: compare_spots(spots, ground, values, own_sigma, published, pads)
        for surface, values, own_sigma in (
            ("terrain", estimate, full["anomaly_sigma"]),
            ("flat_earth", flat_estimate, None),
            ("stage2_before", before, None),
        )
    }
    in_reach = ground.to_grid(fits.relative_change)[published]
    entry = {
        "inverted": True,
        "unit": QUANTITIES[quantity][5],
        "data": {
            "records": len(data.observed),
            "median_value_as_flown": float(np.median(data.observed)),
            "median_relative_counting_sigma": float(
                np.median(data.counting / np.abs(data.observed))
            ),
            "median_relative_fit_sigma": float(np.median(data.sigma / np.abs(data.observed))),
            "consecutive_excess": data.excess,
            "median_relative_floor_sigma": float(np.median(data.floor / np.abs(data.observed))),
        },
        "attenuation_mu_per_m": mu,
        "attenuation_uncertainty": {
            "mu_5_95_per_m": fits.sides or None,
            "side_fits_settled": fits.side_settled,
            "median_relative_model_change_in_reach": float(np.nanmedian(in_reach))
            if np.isfinite(in_reach).any()
            else None,
            "basis": "fits at the attenuation's 5% and 95% values with beta fixed at the main "
            "fit's; each cell's sigma is their difference over 2 x 1.645",
        },
        "reference_model": fits.reference,
        "kernel": {**fits.kernel, "flat_relative_response_at_reference": float(relative)},
        "terrain_fit": fits.terrain_fit.summary(),
        "flat_fit": fits.flat_fit.summary(),
        "posterior": spread.report,
        "uncertainty": {
            **uncertainty_report,
            "level_basis": flight_levels if isinstance(flight_levels, str) else flight_levels.basis,
        },
        "medians_in_reach": {
            name: float(np.nanmedian(values[published]))
            if np.isfinite(values[published]).any()
            else None
            for name, values in full.items()
        },
        "terrain_effect": _terrain_effect_summary(
            effect, survey.elevation, survey.frame, published
        ),
        "before_after": {
            "percentiles_5_50_95": [
                float(v) for v in np.nanpercentile(before_after[published], [5, 50, 95])
            ]
            if np.isfinite(before_after[published]).any()
            else None,
            "conversion": "the Stage 2 grid (levelled, at the reference clearance) divided by "
            "the calibrated flat-ground kernel's response at that clearance relative to the "
            f"calibration height ({float(relative):.3f}), sampled at each inversion cell from "
            "the Stage 2 cell holding its centre",
        },
        "leave_lines_out": validation,
        "take_off_spots": spot_check,
        "seconds": time.perf_counter() - started,
    }
    layers = {name: np.where(published, values, np.nan) for name, values in full.items()}
    return layers, entry


def invert_survey(
    records: pd.DataFrame,
    grids: gridding.Grids,
    settings: RadiometricSettings,
    *,
    dem_path: Path,
    epsg: int,
    reference_density: float,
    variance_floors: dict[str, dict[str, float]] | None = None,
    responses: dict | None = None,
    log: Callable[[str], None] | None = None,
    compare_kriging: bool = True,
    levelling: dict | None = None,
) -> InversionResult:
    """Invert every quantity in ``inversion_quantities`` over the registered terrain.

    ``records`` are the levelled records with line, role and block; ``grids`` the Stage 2 grids,
    whose reach bounds the published cells and whose estimates are the before layer.
    ``levelling`` is the levelling report, whose flight-level errors the level sigma carries;
    without it they count as not identifiable.
    ``compare_kriging`` re-runs the Stage 2 kriging on the held-out folds, which holds a few
    square matrices of a block's record count (about 4 GiB for 9,000 records); without it the
    folds score the inversions alone and no fold verdict is given.
    """

    say = log or (lambda message: None)
    clock = {"start": time.perf_counter()}
    rows = records[
        records.accepted.astype(bool)
        & records.line_id.notna()
        & np.isfinite(records.x)
        & np.isfinite(records.y)
    ]
    if rows.empty:
        raise ValueError("no accepted line readings to invert")
    radius = settings.inversion_kernel_radius_m
    # The frame reaches a kernel radius beyond every accepted reading, not only the line
    # readings, so the repeated passes off the lines see their whole ground.
    accepted = records[
        records.accepted.astype(bool) & np.isfinite(records.x) & np.isfinite(records.y)
    ]
    frame = terrain_kernel.frame_around(
        accepted.x, accepted.y, settings.inversion_cell_m, radius + settings.inversion_cell_m
    )
    elevation = terrain_kernel.elevation_on_frame(dem_path, frame, epsg)
    terrain = terrain_kernel.surface(frame, elevation, np.ones(elevation.shape, dtype=bool))
    heights = detector_elevation(records, terrain, settings, rows.index)
    positions = track_positions(rows, records, heights.elevation)
    placed = np.all(np.isfinite(np.stack(positions)), axis=(0, 2))
    if not placed.any():
        raise ValueError("no accepted line reading has a detector elevation")
    rows = rows[placed]
    active = terrain_kernel.cells_within(frame, rows.x, rows.y, radius)
    ground = terrain_kernel.surface(frame, elevation, active)
    published = _published(grids, frame) & active
    survey = _Survey(
        frame,
        elevation,
        ground,
        terrain_kernel.flat_surface(frame, active),
        rows,
        (positions[0][placed], positions[1][placed], positions[2][placed]),
        published,
        gridding.cell_owners(grids.coverage, *frame.centres())
        if not grids.coverage.empty
        else np.full((frame.rows, frame.columns), "", dtype=object),
        *_probe_cells(ground, published, settings),
    )
    climb_records = height.climbs(records, radius_m=settings.climb_radius_m)
    passes = pass_attenuation(records, terrain, heights.elevation, reference_density, settings)
    attenuation = _attenuation(passes, climb_records, reference_density, settings, responses)
    del terrain
    clock["calibration"] = time.perf_counter() - clock["start"]
    say(f"inversion: {ground.cells} cells, {len(rows)} readings")
    layers: dict[str, dict[str, np.ndarray]] = {}
    quantities: dict[str, dict] = {}
    for quantity in settings.inversion_quantities:
        mu = attenuation.get(quantity, {}).get("mu_per_m")
        if not mu:
            quantities[quantity] = {"inverted": False, "reason": "no attenuation calibration"}
            continue
        layers[quantity], quantities[quantity] = _invert_quantity(
            survey,
            quantity,
            mu,
            attenuation[quantity],
            records,
            grids,
            settings,
            reference_density=reference_density,
            variance_floors=variance_floors,
            levelling=levelling,
            compare_kriging=compare_kriging,
            say=say,
        )
        say(f"inversion: {quantity} done in {quantities[quantity]['seconds']:.0f} s")
    clock["total"] = time.perf_counter() - clock["start"]
    report = {
        "frame": {
            "west": frame.west,
            "north": frame.north,
            "cell_m": frame.cell_m,
            "columns": frame.columns,
            "rows": frame.rows,
            "epsg": epsg,
            "model_cells": ground.cells,
            "published_cells": int(published.sum()),
        },
        "kernel": {
            "radius_m": radius,
            "calibration_height_m": settings.inversion_calibration_height_m,
            "subcell_rule": f"facets within {terrain_kernel._SUBCELL_FACTOR:g} cell widths of "
            f"the detector averaged over up to {terrain_kernel._SUBCELL_MAX} x "
            f"{terrain_kernel._SUBCELL_MAX} points",
            "occlusion_tolerance_m": settings.inversion_occlusion_tolerance_m,
            "positions": "three a reading, where the spectra it sums were taken: its centre and "
            "its speed times one second either side along its heading",
            "detector_elevation": heights.report,
            "readings_without_detector_elevation": int(np.count_nonzero(~placed)),
            "flat_earth_height": "each position's detector elevation less the terrain under it",
        },
        "attenuation": attenuation,
        "quantities": quantities,
        "acceptance": acceptance(quantities, settings.inversion_non_inferiority_margin_pct),
        "limitations": list(limitations(attenuation)),
        "seconds": clock,
    }
    return InversionResult(frame, layers, report, clock)


def limitations(attenuation: dict) -> tuple[str, ...]:
    """The run's limitations, with each quantity's attenuation named by where it came from."""

    return (
        *LIMITATIONS[:3],
        "The attenuation is an effective coefficient, so scattered photons are folded into it; "
        "spectral shape changes with height are not modelled. By quantity: "
        + height.sources_sentence(attenuation)
        + ". Where the repeated passes gave it, the climbs over the take-off pads are fitted "
        "beside it as a check.",
        *LIMITATIONS[3:],
    )


#: The limitations that hold whatever the attenuation's source (``limitations`` adds it).
LIMITATIONS = (
    "Ground values are in the onboard calibration's units (a detector 80 cm above flat ground), "
    "which are unverified for this unit: they are relative.",
    "Gamma rays come from the top 30-50 cm, so the model is a surface; it says nothing of depth.",
    "The terrain is the 30 m registered model: relief and gullies finer than it are not modelled, "
    "and its errors under the detector move the modelled clearance.",
    "The sigmas are linearised about the fit with the zero bound ignored. The posterior sigma "
    "holds the readings' noise and the regulariser read as a prior (the expected smoothing "
    "error); the anomaly sigma adds the flights' level errors and the part of the attenuation's "
    "uncertainty that differs between places, and the total sigma the shared counting floor "
    "and the block's shared attenuation scale.",
    "No background, cosmic or radon correction; eU is radon-uncorrected and context only.",
)
