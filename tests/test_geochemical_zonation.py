"""Metal zonation: censored ratios are bounds, surfaces stop where samples stop, and the
operation delivers its GeoPackage, sheets and summary from a configured pXRF campaign."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.drilling.positions import HolePosition
from mining_pipeline.core.geochemistry import geochem, zonation, zonation_sources
from mining_pipeline.core.geostatistics import experimental_variogram, fit_variogram
from mining_pipeline.core.interpretation.fractionation import (
    AffinityRatio,
    screen_intrusion_affinity,
    wide_values,
)
from mining_pipeline.engine.phase_registry import operation_spec
from mining_pipeline.engine.workflows import geochemical_zonation as workflow
from mining_pipeline.products import color_ramps
from tests.helpers.zonation import soil_campaign, vanta_export, zonation_spec

CU_ZN = zonation.Quantity("Cu_Zn", numerator="Cu", denominator="Zn", proximal="high")
CU = zonation.Quantity("Cu", element="Cu", proximal="high")


def _wide(values: dict[str, list[float]], censored: dict[str, list[bool]] | None = None):
    frame = pd.DataFrame(values)
    flags = pd.DataFrame(censored or {}, index=frame.index).reindex(
        columns=frame.columns, fill_value=False
    )
    return wide_values(frame, flags)


def _interval(bounds: pd.DataFrame, row: int) -> list[float]:
    return [float(bounds["lower"].iloc[row]), float(bounds["upper"].iloc[row])]


def test_a_censored_element_is_an_interval_from_zero_to_its_limit_never_a_zero():
    wide = _wide({"W": [12.0, 300.0, np.nan]}, {"W": [False, True, False]})
    bounds = zonation.quantity_bounds(wide, zonation.Quantity("W", element="W"))
    assert bounds.state.tolist() == ["measured", "upper", "absent"]
    assert _interval(bounds, 0) == [12.0, 12.0]
    assert _interval(bounds, 1) == [0.0, 300.0]
    assert np.isnan(_interval(bounds, 2)).all()


def test_ratio_bounds_point_the_way_the_true_ratio_lies():
    wide = _wide(
        {"Cu": [40.0, 40.0, 5.0, 5.0], "Zn": [80.0, 10.0, 50.0, 10.0]},
        {"Cu": [False, False, True, True], "Zn": [False, True, False, True]},
    )
    bounds = zonation.quantity_bounds(wide, CU_ZN)
    assert bounds.state.tolist() == ["measured", "lower", "upper", "indeterminate"]
    # A limit in the denominator: the true Cu/Zn is at least 40/10.
    assert _interval(bounds, 1)[0] == 4.0 and np.isnan(_interval(bounds, 1)[1])
    # A limit in the numerator: the true Cu/Zn lies between zero and 5/50.
    assert _interval(bounds, 2) == [0.0, 0.1]
    assert np.isnan(_interval(bounds, 3)).all()


def test_a_known_total_fixes_the_sill_at_one_minus_the_nugget():
    rng = np.random.default_rng(5)
    points = rng.uniform(0, 1000, size=(400, 2))
    values = np.sin(points[:, 0] / 150.0) + rng.normal(0, 0.5, 400)
    values = (values - values.mean()) / values.std()
    experimental = experimental_variogram(points, values, lag_m=50.0, max_distance_m=600.0)
    model = fit_variogram(experimental, total=1.0)
    assert model.total == pytest.approx(1.0)
    assert 0.0 < model.nugget < 1.0
    with pytest.raises(ValueError, match="below the known total"):
        fit_variogram(experimental, total=1.0, nugget_floor=1.0)


def _grid_samples(spacing=100.0, size=12, seed=1):
    rng = np.random.default_rng(seed)
    x, y = np.meshgrid(np.arange(size) * spacing, np.arange(size) * spacing)
    xy = np.column_stack([x.ravel(), y.ravel()])
    trend = np.exp((xy[:, 0] / (size * spacing)) * 2.0)
    cu = 30.0 * trend * rng.lognormal(0, 0.15, len(xy))
    zn = 60.0 * rng.lognormal(0, 0.15, len(xy))
    return xy, cu, zn


def test_a_surface_stops_where_its_samples_stop_and_keeps_its_quantiles_ordered():
    xy, cu, zn = _grid_samples()
    settings = zonation.SurfaceSettings(cell_m=50.0, reach_m=150.0, lag_m=100.0, max_lag_m=900.0)
    xs, ys = zonation.grid_axes(xy, settings)
    # A far cell column: widen the grid so part of it lies beyond every sample's reach.
    xs = np.append(xs, xs[-1] + np.arange(1, 9) * settings.cell_m)
    bounds = zonation.quantity_bounds(_wide({"Cu": list(cu), "Zn": list(zn)}), CU_ZN)
    surface = zonation.map_quantity(xy, bounds, CU_ZN, settings, xs, ys)
    assert surface.status == "mapped" and surface.method == "normal_score"
    assert surface.informed is not None
    assert not surface.informed[:, -1].any()
    assert np.isnan(surface.layers["p50"][:, -1]).all()
    inside = surface.informed
    p10, p50, p90 = (surface.layers[name][inside] for name in ("p10", "p50", "p90"))
    assert (p10 <= p50 + 1e-9).all() and (p50 <= p90 + 1e-9).all()
    # The declared trend survives the transform: the east end reads higher than the west.
    west = np.nanmedian(surface.layers["p50"][:, : len(xs) // 4])
    east = np.nanmedian(surface.layers["p50"][:, len(xs) // 2 : len(xs) - 10])
    assert east > west
    assert surface.summary["cross_validation"]["skill"] > 0.2
    # STAT-01: the skills are said to be diagnostics given the surface's own fit, never a
    # validation of the map.
    for record in (
        surface.summary["cross_validation"],
        surface.summary["blocked_cross_validation"],
    ):
        assert zonation.CONDITIONAL_SKILL in record["basis"]
        assert "no validation of the map" in record["basis"]


def test_censored_readings_enter_as_intervals_and_pull_their_ground_low():
    xy, cu, zn = _grid_samples()
    west = xy[:, 0] < 300
    # The western samples read below a 10 ppm limit: their Cu/Zn is somewhere under 10/Zn.
    values = np.where(west, 10.0, cu)
    wide = _wide({"Cu": list(values), "Zn": list(zn)}, {"Cu": list(west)})
    bounds = zonation.quantity_bounds(wide, CU_ZN)
    assert (bounds.state[west] == "upper").all()
    settings = zonation.SurfaceSettings(cell_m=50.0, reach_m=150.0, lag_m=100.0, max_lag_m=900.0)
    xs, ys = zonation.grid_axes(xy, settings)
    surface = zonation.map_quantity(xy, bounds, CU_ZN, settings, xs, ys)
    assert surface.summary["transform"]["bounded"] == int(west.sum())
    western_cells = xs < 250
    assert np.nanmedian(surface.layers["p50"][:, western_cells]) < np.nanmin((cu / zn)[~west]) * 1.5


@pytest.mark.parametrize(("share", "censored_score"), [(0.25, -1.27), (0.5, -0.80)])
def test_results_below_detection_are_part_of_the_distribution_the_scores_come_from(
    share, censored_score
):
    """225 stations of a lognormal population, read below a limit at its 25th or 50th
    percentile. A censored station scores as the mean of the standard normal below that share
    (-1.27 and -0.80), not as the far tail of the detections; the scores have mean 0 and, with
    the intervals' own variance, variance 1, as simple kriging about zero assumes; and the
    median is the population's, not the detections'."""

    from scipy.stats import norm

    rng = np.random.default_rng(11)
    x, y = np.meshgrid(np.arange(15) * 100.0, np.arange(15) * 100.0)
    xy = np.column_stack([x.ravel(), y.ravel()])
    true = 50.0 * rng.lognormal(0.0, 0.8, len(xy))
    limit = float(np.quantile(true, share))
    below = true < limit
    reported = np.where(below, limit, true)
    transform = geochem.censored_normal_score(reported[~below], reported[below])
    # The limit's score is the normal quantile of the share of the population below it.
    assert float(transform.forward(limit)) == pytest.approx(norm.ppf(below.mean()), abs=0.02)
    scores, variance = transform.interval(np.where(below, 0.0, reported), reported)
    assert scores[below] == pytest.approx(censored_score, abs=0.03)
    assert float(scores.mean()) == pytest.approx(0.0, abs=0.05)
    assert float(scores.var() + variance.mean()) == pytest.approx(1.0, abs=0.05)

    quantity = zonation.Quantity("Cu", element="Cu")
    bounds = zonation.quantity_bounds(_wide({"Cu": list(reported)}, {"Cu": list(below)}), quantity)
    settings = zonation.SurfaceSettings(cell_m=50.0, reach_m=150.0, lag_m=100.0, max_lag_m=700.0)
    xs, ys = zonation.grid_axes(xy, settings)
    record = zonation.map_quantity(xy, bounds, quantity, settings, xs, ys).summary["transform"]
    assert record["declustered_median"] == pytest.approx(float(np.median(true)), rel=0.1)
    # Without a declustering cell there is no lattice to move; with one, the transform of
    # record is its phase 0 and the others are reported beside it.
    assert record["declustering_phase"] is None
    declustered = replace(settings, declustering_cell_m=200.0)
    phased = zonation.map_quantity(xy, bounds, quantity, declustered, xs, ys).summary["transform"]
    phase = phased["declustering_phase"]
    assert phase["declustered_medians"][0] == phased["declustered_median"]
    assert (record["measured"], record["below_a_limit"]) == (int((~below).sum()), int(below.sum()))
    assert record["minimum"] == pytest.approx(reported[~below].min())


def test_a_sparse_element_maps_as_an_exceedance_probability_only_when_declared():
    xy, cu, _ = _grid_samples()
    measured = np.zeros(len(xy), dtype=bool)
    measured[::7] = True
    values = np.where(measured, np.where(xy[:, 0] > 600, 80.0, 5.0), 8.0)
    wide = _wide({"W": list(values)}, {"W": list(~measured)})
    settings = zonation.SurfaceSettings(
        cell_m=50.0, reach_m=150.0, lag_m=100.0, max_lag_m=900.0, minimum_measured=40
    )
    xs, ys = zonation.grid_axes(xy, settings)
    without = zonation.Quantity("W", element="W")
    surface = zonation.map_quantity(
        xy, zonation.quantity_bounds(wide, without), without, settings, xs, ys
    )
    assert surface.status == "unmapped" and "no indicator level" in surface.summary["reason"]
    declared = zonation.Quantity("W", element="W", level_ppm=20.0)
    surface = zonation.map_quantity(
        xy, zonation.quantity_bounds(wide, declared), declared, settings, xs, ys
    )
    assert surface.method == "indicator"
    # Limits of 8 ppm lie under the 20 ppm level, so those readings count as below it.
    assert surface.summary["indicator"]["known"] == len(xy)
    probability = surface.layers["probability"]
    assert np.nanmax(probability) <= 1.0 and np.nanmin(probability) >= 0.0


def _surface(name, sign, scores, skill):
    numerator, denominator = name.split("_")
    quantity = zonation.Quantity(
        name, numerator=numerator, denominator=denominator,
        proximal="high" if sign > 0 else "low",
    )  # fmt: skip
    return zonation.Surface(
        quantity,
        "normal_score",
        "mapped",
        {"cross_validation": {"skill": skill}},
        {"score": scores},
        np.isfinite(scores),
    )


def test_the_proximity_index_signs_its_quantities_and_ignores_noise_surfaces():
    high = np.array([[1.0, 2.0], [np.nan, 0.0]])
    low = np.array([[-1.0, 0.0], [3.0, 2.0]])
    found = zonation.proximity_index(
        [_surface("A_B", 1, high, 0.4), _surface("C_D", -1, low, 0.4)], minimum_quantities=2
    )
    index, count, names = found.index, found.count, found.quantities
    assert names == ("A_B", "C_D")
    assert index[0, 0] == pytest.approx(1.0)  # (1 + 1) / 2
    assert index[0, 1] == pytest.approx(1.0)  # (2 + 0) / 2
    assert np.isnan(index[1, 0]) and count[1, 0] == 1
    kept = zonation.proximity_index(
        [_surface("A_B", 1, high, 0.4), _surface("C_D", -1, low, 0.02)], minimum_skill=0.1
    )
    assert kept.quantities == ("A_B",)
    assert "skill 0.02 (given its own fit)" in kept.left_out["C_D"]


def test_the_proximity_index_takes_no_two_ratios_sharing_an_element():
    """Cu/Zn and Zn/Pb share Zn, so their mean follows log(Cu/Pb) whatever the ground holds;
    the better mapped is taken and the other left out, and a disjoint ratio joins it."""

    scores = np.array([[1.0, 2.0]])
    found = zonation.proximity_index(
        [
            _surface("Cu_Zn", 1, scores, 0.17),
            _surface("Zn_Pb", 1, scores, 0.36),
            _surface("Mo_Ag", 1, scores, 0.2),
        ],
        minimum_quantities=2,
        minimum_skill=0.1,
    )
    assert found.quantities == ("Zn_Pb", "Mo_Ag")
    assert found.left_out == {"Cu_Zn": "shares Zn with Zn/Pb, which maps better"}
    alone = zonation.proximity_index(
        [_surface("Cu_Zn", 1, scores, 0.17), _surface("Zn_Pb", 1, scores, 0.36)],
        minimum_quantities=2,
    )
    assert alone.quantities == ("Zn_Pb",) and np.isnan(alone.index).all()


def _smooth_samples(seed=2, size=16, spacing=50.0):
    rng = np.random.default_rng(seed)
    xs, ys = np.meshgrid(np.arange(size) * spacing, np.arange(size) * spacing)
    xy = np.column_stack([xs.ravel(), ys.ravel()])
    field = np.sin(xy[:, 0] / 160.0) + np.cos(xy[:, 1] / 210.0)
    cu = 40.0 * np.exp(0.8 * field + 0.1 * rng.standard_normal(len(xy)))
    return xy, cu


def _fold_arrays(xy, cu):
    bounds = zonation.quantity_bounds(_wide({"Cu": list(cu)}), CU)
    lower = bounds["lower"].to_numpy(float)
    upper = bounds["upper"].to_numpy(float)
    located = np.isfinite(xy).all(axis=1)
    measured = located & bounds["state"].eq("measured").to_numpy()
    return located, lower, upper, measured


FOLD_SETTINGS = zonation.SurfaceSettings(
    cell_m=25.0, reach_m=75.0, lag_m=50.0, max_lag_m=600.0, skill_gate="spatial_folds"
)


def test_a_held_out_block_is_predicted_from_fits_of_the_other_blocks_alone():
    """STAT-01's gate: each block's samples are predicted with the transform and variogram
    fitted on the other blocks alone, by the map's simple kriging, so changing every value of a
    block leaves its predictions as they were and changes only what they are scored against."""

    xy, cu = _smooth_samples()
    located, lower, upper, measured = _fold_arrays(xy, cu)
    record, table = zonation.spatial_fold_validation(
        xy, located, lower, upper, measured, FOLD_SETTINGS, block_m=200.0
    )
    assert record["status"] == "tested" and record["blocks"] == 16
    assert record["held_out"] == len(xy) and 0 < record["covered"] < len(xy)
    # A smooth field mapped where its training samples reach explains most of what it holds.
    assert record["skill"] > 0.5
    assert 0.5 < record["p10_p90_coverage"] <= 1.0
    assert record["basis"] == zonation.FOLD_SKILL

    block = int(table.block.iloc[0])
    inside = table.loc[table.block == block, "sample"].to_numpy()
    changed = cu.copy()
    changed[inside] *= 10.0
    located2, lower2, upper2, measured2 = _fold_arrays(xy, changed)
    _, again = zonation.spatial_fold_validation(
        xy, located2, lower2, upper2, measured2, FOLD_SETTINGS, block_m=200.0
    )
    before, after = table[table.block == block], again[again.block == block]
    assert np.array_equal(before.predicted.to_numpy(), after.predicted.to_numpy())
    assert np.array_equal(before.covered.to_numpy(), after.covered.to_numpy())
    assert (after.observed.to_numpy() > before.observed.to_numpy()).all()

    # The prediction is the map's estimator: simple kriging of zero mean on the training fit.
    from mining_pipeline.core.geostatistics import krige

    train = located & ~np.isin(np.arange(len(xy)), inside)
    fit = zonation._score_fit(xy, train, lower, upper, measured & train, FOLD_SETTINGS)
    is_measured = (measured & train)[fit.usable]
    _, model, _ = zonation._fit(
        xy[fit.usable][is_measured], fit.scores[is_measured], FOLD_SETTINGS, total=1.0
    )
    assert model is not None
    simple = krige(xy[fit.usable], fit.scores, xy[inside], model, ordinary=False, mean=0.0)
    assert np.allclose(before.predicted.to_numpy(), simple.estimate, rtol=0.0, atol=1e-12)
    ordinary = krige(xy[fit.usable], fit.scores, xy[inside], model)
    assert not np.allclose(before.predicted.to_numpy(), ordinary.estimate, atol=1e-6)


def test_a_held_out_skill_is_untested_where_no_training_map_reaches_its_samples():
    xy, cu = _smooth_samples()
    located, lower, upper, measured = _fold_arrays(xy, cu)
    # Uniform readings support no transform in any fold: nothing is covered.
    flat_located, flat_lower, flat_upper, flat_measured = _fold_arrays(xy, np.full(len(xy), 40.0))
    record, table = zonation.spatial_fold_validation(
        xy, flat_located, flat_lower, flat_upper, flat_measured, FOLD_SETTINGS, block_m=200.0
    )
    assert record["status"] == "untested" and record["skill"] is None
    assert record["folds_fitted"] == 0 and record["covered"] == 0 and not table.covered.any()
    # A reach shorter than the station spacing leaves every held-out sample beyond its
    # training map, however good the fit.
    short = replace(FOLD_SETTINGS, reach_m=10.0)
    record, _ = zonation.spatial_fold_validation(
        xy, located, lower, upper, measured, short, block_m=200.0
    )
    assert record["folds_fitted"] == record["blocks"] and record["covered"] == 0
    assert record["status"] == "untested" and "0 held-out samples" in record["reason"]


def test_the_held_out_gate_admits_and_ranks_surfaces_by_their_held_out_skill():
    scores = np.array([[1.0, 2.0]])

    def gated(name, conditional, held_out):
        surface = _surface(name, 1, scores, conditional)
        nearest = {"method": "nearest_training_sample", "skill": -0.5}
        surface.summary["spatial_fold_validation"] = (
            {"skill": held_out, "status": "tested", "baseline": nearest}
            if held_out is not None
            else {"skill": None, "status": "untested", "reason": "12 held-out samples lie "
                  "where their training map draws, fewer than 30"}
        )  # fmt: skip
        return surface

    surfaces = [
        gated("Cu_Zn", 0.40, 0.05),
        gated("Zn_Pb", 0.20, 0.30),
        gated("Mo_Ag", 0.30, None),
        gated("Au_As", 0.15, 0.12),
    ]
    conditional = zonation.proximity_index(surfaces, minimum_skill=0.1)
    assert conditional.quantities == ("Cu_Zn", "Mo_Ag", "Au_As")
    folds = zonation.proximity_index(surfaces, minimum_skill=0.1, gate="spatial_folds")
    assert folds.quantities == ("Zn_Pb", "Au_As")
    assert folds.left_out["Cu_Zn"].startswith("held-out skill 0.05")
    assert folds.left_out["Mo_Ag"].startswith("held-out skill untested: 12 held-out")
    # A run made before the gate was built records no held-out skill: under the new gate its
    # surfaces are untested, never admitted on their leave-one-out skill.
    old = zonation.proximity_index(
        [_surface("Cu_Zn", 1, scores, 0.4)], minimum_skill=0.1, gate="spatial_folds"
    )
    assert old.quantities == () and "no spatial folds recorded" in old.left_out["Cu_Zn"]
    with pytest.raises(ValueError, match="skill gate"):
        zonation.proximity_index(surfaces, gate="blocked")  # ty: ignore[invalid-argument-type]


def test_a_held_out_skill_is_compared_with_the_nearest_training_sample_on_the_same_samples():
    """STAT-01 (review of 16 December 2026): the held-out record scores a simpler baseline on
    the covered samples the map is scored on: each held-out sample predicted by the score of its
    nearest measured training sample (the mean of equidistant ones), on the same training-only
    transform. It reads no held-out value, so changing a block's values leaves its baseline
    predictions as they were. On a smooth field the map beats it."""

    from scipy.spatial import KDTree

    xy, cu = _smooth_samples()
    located, lower, upper, measured = _fold_arrays(xy, cu)
    record, table = zonation.spatial_fold_validation(
        xy, located, lower, upper, measured, FOLD_SETTINGS, block_m=200.0
    )
    baseline = record["baseline"]
    assert baseline["method"] == "nearest_training_sample"
    scored = table[table.covered]
    observed, nearest = scored.observed.to_numpy(float), scored.nearest.to_numpy(float)
    assert baseline["skill"] == pytest.approx(
        1.0 - np.sum((observed - nearest) ** 2) / np.sum(observed**2), abs=1e-12
    )
    assert record["skill"] > baseline["skill"]

    block = int(scored.block.iloc[0])
    inside = table.loc[table.block == block, "sample"].to_numpy()
    train = located & ~np.isin(np.arange(len(xy)), inside)
    fit = zonation._score_fit(xy, train, lower, upper, measured & train, FOLD_SETTINGS)
    trained = (measured & train)[fit.usable]
    source, source_scores = xy[fit.usable][trained], fit.scores[trained]
    distance, _ = KDTree(source).query(xy[inside])
    expected = [
        source_scores[np.linalg.norm(source - point, axis=1) <= d * (1 + 1e-9) + 1e-9].mean()
        for point, d in zip(xy[inside], distance, strict=True)
    ]
    assert np.allclose(table[table.block == block].nearest.to_numpy(float), expected)

    changed = cu.copy()
    changed[inside] *= 10.0
    located2, lower2, upper2, measured2 = _fold_arrays(xy, changed)
    _, again = zonation.spatial_fold_validation(
        xy, located2, lower2, upper2, measured2, FOLD_SETTINGS, block_m=200.0
    )
    assert np.array_equal(
        table[table.block == block].nearest.to_numpy(float),
        again[again.block == block].nearest.to_numpy(float),
    )


def test_the_held_out_gate_admits_only_a_surface_that_beats_the_simpler_baseline():
    """Eligibility kept apart from the fit diagnostic: each signed surface's record says which
    gate judged it, on what evidence and with what outcome. Under the held-out gate a surface
    whose held-out skill does not beat its nearest-training-sample baseline is left out, and one
    with no baseline recorded is untested."""

    scores = np.array([[1.0, 2.0]])

    def gated(name, held_out, nearest):
        surface = _surface(name, 1, scores, 0.5)
        surface.summary["spatial_fold_validation"] = {
            "skill": held_out,
            "status": "tested",
            **(
                {}
                if nearest is None
                else {"baseline": {"method": "nearest_training_sample", "skill": nearest}}
            ),
        }
        return surface

    surfaces = [gated("Cu_Zn", 0.30, 0.40), gated("Pb_Ag", 0.30, 0.10), gated("Au_As", 0.25, None)]
    found = zonation.proximity_index(surfaces, minimum_skill=0.1, gate="spatial_folds")
    assert found.quantities == ("Pb_Ag",)
    assert found.eligibility["Pb_Ag"]["outcome"] == "admitted"
    assert found.eligibility["Pb_Ag"]["baseline_skill"] == 0.10
    assert found.eligibility["Cu_Zn"]["outcome"] == "no better than the simpler baseline"
    assert "nearest training sample 0.40" in found.left_out["Cu_Zn"]
    assert found.eligibility["Au_As"]["outcome"] == "untested"
    plain = zonation.proximity_index(surfaces, minimum_skill=0.1)
    assert plain.quantities == ("Cu_Zn", "Pb_Ag", "Au_As")
    assert plain.eligibility["Cu_Zn"]["gate"] == "conditional"
    assert plain.eligibility["Cu_Zn"]["evidence"] == zonation.CONDITIONAL_SKILL
    assert plain.eligibility["Cu_Zn"]["skill"] == 0.5
    low = zonation.proximity_index([_surface("Cu_Zn", 1, scores, 0.05)], minimum_skill=0.1)
    assert low.eligibility["Cu_Zn"]["outcome"] == "below the minimum"


def test_the_held_out_gate_changes_no_map_and_is_off_by_default():
    xy, cu = _smooth_samples()
    bounds = zonation.quantity_bounds(_wide({"Cu": list(cu)}), CU)
    off = replace(FOLD_SETTINGS, skill_gate="conditional")
    xs, ys = zonation.grid_axes(xy, off)
    plain = zonation.map_quantity(xy, bounds, CU, off, xs, ys)
    gated = zonation.map_quantity(xy, bounds, CU, FOLD_SETTINGS, xs, ys)
    assert "spatial_fold_validation" not in plain.summary
    assert gated.summary["spatial_fold_validation"]["status"] == "tested"
    for name, layer in plain.layers.items():
        assert np.array_equal(layer, gated.layers[name], equal_nan=True)
    assert {k: v for k, v in gated.summary.items() if k != "spatial_fold_validation"} == (
        plain.summary
    )
    from mining_pipeline.core.processing_standard import operation_standard

    grid = operation_standard("interpretation.geochemical-zonation")["grid"]
    assert grid["index_skill_gate"] == "conditional"
    assert grid["declustering_placement"] == "origin"
    assert workflow.GridSpec().settings(100.0, 3000.0).skill_gate == "conditional"
    with pytest.raises(ValueError, match="skill gate"):
        replace(FOLD_SETTINGS, skill_gate="blocked")


def test_a_blocked_cross_validation_leaves_out_every_neighbour_within_the_range():
    from mining_pipeline.core.geostatistics import CovarianceModel, cross_validate

    rng = np.random.default_rng(4)
    xs, ys = np.meshgrid(np.arange(20) * 25.0, np.arange(20) * 25.0)
    xy = np.column_stack([xs.ravel(), ys.ravel()])
    values = np.sin(xy[:, 0] / 120.0) + 0.1 * rng.standard_normal(len(xy))
    model = CovarianceModel("spherical", 0.95, 200.0, 0.05)
    loo = cross_validate(xy, values, model)
    blocked = zonation.blocked_cross_validation(xy, values, model, block_m=200.0)
    assert blocked is not None and blocked["blocks"] == 9
    # Without its neighbours a sample is predicted worse than with them.
    assert blocked["mean_squared_error"] > float(np.mean(loo.error**2))
    assert zonation.blocked_cross_validation(xy, values, model, block_m=1000.0) is None


def test_separate_proximal_highs_are_reported_apart_not_averaged():
    xs = np.arange(20) * 10.0
    ys = np.arange(10) * 10.0
    gx, gy = np.meshgrid(xs, ys)
    field = np.exp(-((gx - 30) ** 2 + (gy - 40) ** 2) / 400) + 0.8 * np.exp(
        -((gx - 160) ** 2 + (gy - 50) ** 2) / 400
    )
    highs = zonation.proximal_highs(field, xs, ys, top_share=0.1, minimum_cells=2)
    assert len(highs) == 2
    assert highs[0]["peak"] == [30.0, 40.0] and highs[0]["rank"] == 1
    assert highs[1]["peak"] == [160.0, 50.0]
    # Between the two highs the field is low: a single centroid would have landed there.
    record = zonation.proximal_vector(field, xs, ys)
    assert record["highs"] == zonation.proximal_highs(field, xs, ys)


def test_a_flat_surface_has_no_high_and_no_direction():
    """CHEM-14: a uniform field has no contrast, so it has no proximal high (not the first
    corner over all 25 cells) and no direction (not north at consistency 0)."""

    xs = np.arange(5) * 10.0
    ys = np.arange(5) * 10.0
    flat = np.full((5, 5), 0.3)
    assert zonation.proximal_highs(flat, xs, ys) == []
    record = zonation.proximal_vector(flat, xs, ys)
    assert record["highs"] == [] and record["azimuth_deg"] is None
    assert record["consistency"] is None
    empty = zonation.proximal_vector(np.full((5, 5), np.nan), xs, ys)
    assert empty["highs"] == [] and empty["azimuth_deg"] is None


def test_opposing_slopes_cancel_to_no_direction():
    xs = np.arange(9) * 10.0
    ys = np.arange(5) * 10.0
    gx, _ = np.meshgrid(xs, ys)
    ridge = -np.abs(gx - 40.0)
    record = zonation.proximal_vector(ridge, xs, ys)
    assert record["azimuth_deg"] is None and record["consistency"] == 0.0


@pytest.mark.parametrize(
    ("slope", "azimuth"),
    [((1.0, 0.0), 90.0), ((0.0, 1.0), 0.0), ((-1.0, 0.0), 270.0), ((0.0, -1.0), 180.0)],
)
def test_a_cardinal_slope_gives_its_azimuth(slope, azimuth):
    xs = np.arange(6) * 10.0
    ys = np.arange(6) * 10.0
    gx, gy = np.meshgrid(xs, ys)
    record = zonation.proximal_vector(slope[0] * gx + slope[1] * gy, xs, ys)
    assert record["azimuth_deg"] == pytest.approx(azimuth)
    assert record["consistency"] == pytest.approx(1.0)


def test_a_top_share_whose_level_is_the_lowest_value_is_no_high():
    xs = np.arange(10) * 10.0
    ys = np.arange(10) * 10.0
    field = np.full((10, 10), 1.0)
    field[5, 5] = 2.0
    # The top tenth's level ties with the lowest value, so every cell would be "high".
    assert zonation.proximal_highs(field, xs, ys, minimum_cells=1) == []
    field[0, :] = 0.0
    highs = zonation.proximal_highs(field, xs, ys, minimum_cells=1)
    assert len(highs) == 1 and highs[0]["cells"] == 90, "a plateau above lower ground stays"


def test_affinity_votes_only_with_measured_ratios():
    ratios = [
        AffinityRatio("K_Rb", "K", "Rb", "Sn-W", "below", 150.0, "test"),
        AffinityRatio("Sr_Y", "Sr", "Y", "Cu-Mo", "above", 35.0, "test"),
    ]
    wide = _wide(
        {
            "K": [30000.0, 9000.0, 30000.0, 30000.0],
            "Rb": [100.0, 120.0, 100.0, 100.0],
            "Sr": [800.0, 50.0, 800.0, 800.0],
            "Y": [10.0, 40.0, 5.0, 10.0],
        },
        {"Y": [False, False, True, False], "Rb": [False, False, False, True]},
    )
    screen = screen_intrusion_affinity(wide, ratios)
    # Sample 3: Y below a 5 ppm limit makes Sr/Y a lower bound, which does not vote, and K/Rb
    # says unfractionated, so neither affinity is supported.
    assert screen.table["affinity"].tolist() == ["Cu-Mo", "Sn-W", "neither", "Cu-Mo"]
    assert screen.summary["Sr_Y"]["lower_bounds"] == 1
    assert screen.summary["K_Rb"]["upper_bounds"] == 0
    assert screen.classes["Cu-Mo"] == 2 and screen.classes["Sn-W"] == 1
    with pytest.raises(ValueError, match="points_to"):
        AffinityRatio("X", "A", "B", "Au", "above", 1.0, "")  # ty: ignore[invalid-argument-type]


def test_an_instrument_beyond_the_declared_bias_is_not_quantitative():
    crm = pd.DataFrame(
        {
            "population": ["p"] * 5,
            "code": ["502d"] * 5,
            "element": ["Cu", "Cu", "Ag", "Ag", "W"],
            "bias_pct": [2.0, -4.0, 450.0, 480.0, None],
            "verdict": ["PASS", "PASS", "FAIL", "FAIL", "NOT_CERTIFIED"],
        }
    )
    table = zonation_sources.crm_calibration(crm, maximum_bias_pct=100.0).set_index("element")
    assert bool(table.loc["Cu", "quantitative"]) is True
    assert bool(table.loc["Ag", "quantitative"]) is False
    assert pd.isna(table.loc["W", "quantitative"])
    assert table.loc["Ag", "recovery_factor"] == pytest.approx(5.65)
    wide = _wide({"Ag": [10.0], "Pb": [20.0], "Cu": [30.0]})
    gated, excluded = workflow._gate(wide, table.reset_index(), "p")
    assert set(excluded) == {"Ag"}
    ratio = zonation.Quantity("Ag_Pb", numerator="Ag", denominator="Pb")
    assert zonation.quantity_bounds(gated, ratio).state.tolist() == ["absent"]
    reason = workflow._excluded_reason(ratio, excluded, "Vanta")
    assert reason is not None and "not quantitative" in reason


def test_the_bias_limit_holds_an_element_out_on_the_low_side_as_on_the_high():
    """A limit of 100 % is a recovery between half and twice the certified value, so an element
    read at 40 % of its certificates is held out as one read at 2.5 times them is."""

    crm = pd.DataFrame(
        {
            "population": ["p"] * 6,
            "code": ["502d"] * 6,
            "element": ["Fe", "Mn", "Sn", "Mo", "Zn", "Bi"],
            "bias_pct": [-50.0, -60.0, 150.0, 100.0, -99.0, 101.0],
            "verdict": ["FAIL"] * 6,
        }
    )
    table = zonation_sources.crm_calibration(crm, maximum_bias_pct=100.0).set_index("element")
    assert table.quantitative.astype(bool).to_dict() == {
        "Fe": True, "Mn": False, "Sn": False, "Mo": True, "Zn": False, "Bi": False,
    }  # fmt: skip
    assert "between 0.5 and 2 times the certified value" in str(table.loc["Mn", "basis"])
    # A tighter limit is two-sided as well: 25 % is a recovery between 0.8 and 1.25.
    tight = zonation_sources.crm_calibration(crm.assign(bias_pct=-22.0), maximum_bias_pct=25.0)
    assert not tight.quantitative.any()


def _flat(easting, northing):
    return np.zeros(np.broadcast_shapes(np.shape(easting), np.shape(northing)))


def test_drilled_readings_keep_limits_rereads_and_their_own_depth():
    position = HolePosition("H1", 100.0, 200.0, 0.0, 0.0, 0.0, 90.0, 60.0, 100.0, None, "test")
    analyses = pd.DataFrame(
        [
            ("H1", "S1", 9.75, 10.5, 10.0, "Cu", 0.5, "%", False, np.nan, "core"),
            ("H1", "S1", 9.75, 10.5, 10.0, "Zn", 0.0, "%", True, 0.002, "core"),
            ("H1", "S1", 9.9, 10.1, 10.0, "Cu", 0.4, "%", False, np.nan, "core"),
            ("H1", "L1", 20.0, 22.0, np.nan, "Cu", 0.1, "%", False, np.nan, "lab"),
        ],
        columns=[
            "hole_id", "sample_id", "from_m", "to_m", "depth_m", "element", "value", "unit",
            "censored", "detection_limit", "source",
        ],
    ).assign(flagged=False)  # fmt: skip
    holes = SimpleNamespace(analyses=analyses, positions=lambda: {"H1": position})
    intervals, wide = zonation_sources.drill_intervals(
        holes,
        terrain=_flat,
        sources={"core": {"label": "core pXRF", "instrument": "Vanta"}, "lab": {"label": "lab"}},
    )
    assert len(intervals) == 3  # the re-read of 10 m stays its own row
    first = intervals.index[(intervals.source == "core") & (intervals.reread == 0)][0]
    assert intervals.loc[first, "mid_m"] == 10.0
    assert wide["value"].loc[first, "Cu"] == pytest.approx(5000.0)
    assert wide["value"].loc[first, "Zn"] == pytest.approx(20.0)
    assert bool(wide["censored"].loc[first, "Zn"])
    lab = intervals.index[intervals.source == "lab"][0]
    assert intervals.loc[lab, "mid_m"] == 21.0
    # An inclined hole puts its reading east of the collar, at half the depth along the dip.
    assert intervals.loc[first, "easting"] == pytest.approx(105.0, abs=1e-6)
    assert intervals.loc[first, "elevation"] == pytest.approx(-10.0 * np.sin(np.radians(60)))


def test_a_reading_with_no_known_value_keeps_every_later_reading_s_censoring_its_own():
    position = HolePosition("H1", 100.0, 200.0, 0.0, 0.0, 0.0, 0.0, 90.0, 100.0, None, "test")
    analyses = pd.DataFrame(
        [
            # Every element of A below a limit no one recorded: no value is known at all.
            ("H1", "A", 1.0, "Mo", 0.0, True, np.nan),
            ("H1", "A", 1.0, "Cu", 0.0, True, np.nan),
            ("H1", "B", 2.0, "Mo", 0.0, True, 600.0),
            ("H1", "B", 2.0, "Cu", 30.0, False, np.nan),
            ("H1", "C", 3.0, "Mo", 13.0, False, np.nan),
            ("H1", "C", 3.0, "Cu", 25.0, False, np.nan),
        ],
        columns=[
            "hole_id", "sample_id", "depth_m", "element", "value", "censored", "detection_limit",
        ],
    ).assign(from_m=lambda f: f.depth_m, to_m=lambda f: f.depth_m, unit="ppm", source="core",
             flagged=False)  # fmt: skip
    holes = SimpleNamespace(analyses=analyses, positions=lambda: {"H1": position})
    intervals, wide = zonation_sources.drill_intervals(
        holes, terrain=_flat, sources={"core": {"label": "core", "instrument": "Vanta"}}
    )
    assert intervals.sample_id.tolist() == ["A", "B", "C"]
    assert wide["censored"]["Mo"].tolist() == [True, True, False]
    assert wide["value"]["Mo"].tolist()[1:] == [600.0, 13.0]
    bounds = zonation.quantity_bounds(
        wide, zonation.Quantity("Mo_Cu", numerator="Mo", denominator="Cu")
    )
    assert bounds.state.tolist()[1:] == ["upper", "measured"]


def test_trench_readings_are_numbered_from_their_codes_and_leave_controls_out(tmp_path):
    path = tmp_path / "trench.xlsx"
    vanta_export(
        path,
        [
            ("NU26-DT-TR04-CH-001", 20, 40, 10, None, None),
            ("NU26-DT-TR04-CH-002", 25, 50, "<LOD", None, None),
            ("502d", 7700, 300, 30, None, None),
            ("no number", 10, 10, 10, None, None),
        ],
    )
    readings, wide, notes = zonation_sources.trench_readings(
        [{"trench_id": "TR2604", "instrument": "Vanta", "path": path}],
        resolve=Path,
        elements=["Cu", "Pb", "Zn"],
    )
    assert readings.sample_number.tolist() == [1, 2]
    assert bool(wide["censored"].loc[1, "Pb"])
    # The limit is three counting errors, never zero.
    assert wide["value"].loc[1, "Pb"] == pytest.approx(6.0)
    assert any("without a sample number" in note for note in notes)


@pytest.mark.parametrize("small", [False, True])
def test_the_summary_draws_a_map_only_where_each_cell_keeps_a_pixel(tmp_path, monkeypatch, small):
    """The summary's thumbnails are a fifth of the sheet wide; where one would give a cell less
    than a pixel (a 12 m grid over a licence), the summary says so and leaves the maps to the
    population's own sheets, which draw each at the size of a full map."""

    from mining_pipeline.products import map_sheets
    from tests.helpers.sheets import record

    if small:
        monkeypatch.setattr(map_sheets, "cell_pixels", lambda *args, **kwargs: 0.7)
    panels = record(monkeypatch)
    soil_campaign(tmp_path)
    path = tmp_path / "zonation.json"
    path.write_text(json.dumps(zonation_spec()), encoding="utf-8")
    workflow.execute(
        path, tmp_path / "out", data_prefix="T", project_name="Test", run_id="r1",
        assay_run=tmp_path / "assay_run",
    )  # fmt: skip
    maps = [p for p in panels if p.sheet == "00_Zonation_Summary.png" and p.equal]
    if small:
        assert maps == []
    else:
        assert len(maps) == 3
        for panel in maps:
            frame = panel.limits[0], panel.limits[1], panel.limits[2], panel.limits[3]
            slot = (panel.drawn[0] / 11.69, 0.0, panel.drawn[2] / 11.69, panel.drawn[3] / 8.27)
            assert map_sheets.cell_pixels(slot, frame, 25.0) >= 1.0


def test_a_variance_sheet_names_the_variogram_that_alone_shapes_its_map():
    """Nudengiin Khar's soil Cu/Zn and Zn/Pb variance maps share their samples and their
    variogram's range and differ by its nugget share (0.67 against 0.39), so their sheets say so
    rather than leaving two similar maps unexplained."""

    from mining_pipeline.products import zonation_sheets

    fitted = {"kind": "spherical", "nugget_share": 0.673, "range_m": 704.0,
              "longest_lag_m": 900.0, "range_reaches_longest_lag": False}  # fmt: skip
    surface = zonation.Surface(CU_ZN, "normal_score", "mapped", summary={"variogram": fitted})

    notes = zonation_sheets.variance_notes(surface)

    assert notes[0] == zonation_sheets.VARIANCE_NOTE
    assert "spherical variogram with a nugget share of 0.67 and a range of 704 m" in notes[1]
    assert "not the values" in notes[1]
    unfitted = zonation.Surface(CU_ZN, "normal_score", "mapped")
    assert zonation_sheets.variance_notes(unfitted) == [zonation_sheets.VARIANCE_NOTE]


def test_a_zonation_map_keys_only_the_marks_it_draws():
    """A zonation map's key listed both bounds' marks on Nudengiin Khar's Cu/Zn page, which drew
    no bound (consistency audit of 7 December 2026, F12): each bound is keyed only where the map
    draws one, and a map without samples keys none."""

    from mining_pipeline.products import zonation_sheets

    def labels(**kwargs):
        handles = zonation_sheets.legend_handles(
            surface=True, traces=pd.DataFrame(), trenches=False, **kwargs
        )
        return [handle.get_label() for handle in handles]

    assert labels(lower=False, upper=False) == ["Measured sample", "Mapped edge"]
    assert labels(lower=True, upper=False) == [
        "Measured sample", "Bound, truly larger", "Mapped edge",
    ]  # fmt: skip
    assert labels(samples=False) == ["Mapped edge"]


def test_the_operation_delivers_its_package_sheets_and_summary(tmp_path):
    soil_campaign(tmp_path)
    path = tmp_path / "zonation.json"
    path.write_text(json.dumps(zonation_spec()), encoding="utf-8")
    sources = workflow.source_paths(json.loads(path.read_text()), tmp_path)
    assert {p.name for p in sources} == {"boundary.gpkg", "pxrf.json", "soil.xlsx"}
    result = workflow.execute(
        path, tmp_path / "out", data_prefix="T", project_name="Test", run_id="r1",
        assay_run=tmp_path / "assay_run",
    )  # fmt: skip
    assert result["surface"]["soil"] == {"Cu_Zn": "mapped", "Zn_Pb": "mapped"}
    out = tmp_path / "out"
    summary = json.loads((out / "T_Geochemical_Zonation_Summary.json").read_text("utf-8"))
    population = summary["surface"][0]
    assert population["station_spacing_m"] == pytest.approx(100.0)
    assert population["reach_m"] == pytest.approx(150.0)
    # The grid is 1,556 m from corner to corner, so its variograms stop at seven lags, not at
    # the nine its specification asks for, and no fitted range reaches beyond the lags used.
    assert population["extent_m"] == pytest.approx(1100.0 * np.sqrt(2.0))
    assert (population["max_lag_m"], population["max_lag_limit"]) == (700.0, "extent")
    for quantity in population["quantities"].values():
        variogram = quantity["variogram"]
        assert variogram["range_m"] <= variogram["longest_lag_m"] * (1 + 1e-9) <= 700.0
        assert variogram["range_reaches_longest_lag"] == (
            variogram["range_m"] >= variogram["longest_lag_m"] * (1 - 1e-6)
        )
    # The two ratios share Zn, so the better mapped steers the index and the other is left out.
    (steering,) = population["proximity_index"]["quantities"]
    (other,) = set(population["proximity_index"]["left_out"])
    assert {steering, other} == {"Cu_Zn", "Zn_Pb"}
    assert population["proximity_index"]["left_out"][other].startswith("shares Zn with")
    highs = population["vectors"]["proximity_index"]["highs"]
    assert highs and highs[0]["rank"] == 1
    counts = pd.DataFrame(summary["data_counts"]).set_index("element")
    assert counts.loc["Cu", "measured"] == 144
    layers = gpd.list_layers(out / "T_Geochemical_Zonation.gpkg").name.tolist()
    assert {"soil_samples", "soil_grid", "soil_vectors", "data_counts"} <= set(layers)
    grid = gpd.read_file(out / "T_Geochemical_Zonation.gpkg", layer="soil_grid")
    assert {"Cu_Zn_p10", "Cu_Zn_p50", "Cu_Zn_p90", "proximity_index"} <= set(grid.columns)
    sheets = out / "T_Geochemical_Zonation_Sheets"
    names = {p.name for p in sheets.glob("*.png")}
    assert {"00_Zonation_Summary.png", "soil_00_proximity_index.png", "soil_01_Cu_Zn.png"} <= names
    methods = json.loads((sheets / "Map_Methods.json").read_text("utf-8"))
    scales = [s["color_scale"] for s in methods["sheets"] if s.get("quantity") == "Cu_Zn"]
    assert scales[0]["normalization"] == "log" and scales[0]["palette_name"] == "YlOrRd"


def test_the_specification_names_its_keys_and_every_instrument_s_calibration(tmp_path):
    assert operation_spec("interpretation.geochemical-zonation").native_keys == workflow.SPEC_KEYS
    spec = zonation_spec()
    spec["calibration"]["instruments"] = {"Bruker": "soil"}
    with pytest.raises(ValueError, match="without a calibration population"):
        workflow.ZonationSpec.model_validate(spec)
    path = tmp_path / "spec.json"
    path.write_text(json.dumps({**zonation_spec(), "colours": "rainbow"}), encoding="utf-8")
    with pytest.raises(ValueError, match="no consumer reads"):
        workflow.load_spec(path)


def test_a_surface_element_the_laboratory_does_not_support_is_not_mapped(tmp_path):
    """The laboratory's lead disagrees with the pXRF's, so Zn/Pb is excluded with the gate's
    reason while Cu/Zn, which it supports, is mapped; the summary records the gate."""

    from tests.helpers.laboratory import laboratory_run

    soil_campaign(tmp_path)
    observations = pd.read_csv(tmp_path / "assay_run" / "Assay_Observations.csv")
    lead = observations.element == "Pb"
    shuffled = np.random.default_rng(0).permutation(observations.loc[lead, "value_ppm"])
    observations.loc[lead, "value_ppm"] = shuffled
    laboratory_run(tmp_path / "assay_run", observations)
    path = tmp_path / "zonation.json"
    path.write_text(json.dumps(zonation_spec()), encoding="utf-8")
    result = workflow.execute(
        path, tmp_path / "out", data_prefix="T", project_name="Test", run_id="r1",
        assay_run=tmp_path / "assay_run",
    )  # fmt: skip
    assert result["surface"]["soil"] == {"Cu_Zn": "mapped", "Zn_Pb": "excluded"}
    summary = json.loads((tmp_path / "out" / "T_Geochemical_Zonation_Summary.json").read_text())
    gate = summary["laboratory_gate"]
    assert gate["assay_run"] == "assay_run" and gate["rule"]["minimum_r"] == 0.7
    assert gate["populations"]["soil"]["elements"]["Pb"]["passes"] is False
    copper = gate["populations"]["soil"]["elements"]["Cu"]
    assert copper["level"] == "screening"
    # The summary carries each verdict's interval of r and whether the pairs settle it.
    assert copper["r_low"] <= copper["r"] <= copper["r_high"] and copper["marginal"] is False
    assert (gate["r_interval_confidence"], gate["borrow_coverage"]) == (0.95, 0.9)
    reason = summary["surface"][0]["not_quantitative"]["Pb"]
    assert reason.startswith("held out by the laboratory gate: r ")
    # A population naming its laboratory populations is not mapped without their run.
    with pytest.raises(ValueError, match="bind the assays.process run"):
        workflow.execute(path, tmp_path / "bare", data_prefix="T", project_name="T", run_id="r2")


def test_a_surface_population_maps_on_the_laboratory_gate_it_declares_it_borrows(tmp_path):
    """A second soil population read by the same Vanta (serial 801119) and without laboratory
    pairs of its own takes the soil population's verdicts; the zonation reads the source too."""

    soil_campaign(tmp_path)
    campaign = json.loads((tmp_path / "pxrf.json").read_text(encoding="utf-8"))
    campaign["populations"][0]["medium"] = "soil"
    campaign["populations"].append(
        {
            "id": "west", "name": "West", "medium": "soil",
            "sources": [{"id": "a", "path": "soil.xlsx"}],
            "laboratory_gate_from": {"population": "soil", "basis": "the same Vanta 801119"},
        }
    )  # fmt: skip
    (tmp_path / "pxrf.json").write_text(json.dumps(campaign), encoding="utf-8")
    spec = zonation_spec()
    spec["surface"] = [
        {"population": "west", "label": "West, Vanta", "medium": "soil", "instrument": "Vanta"}
    ]
    path = tmp_path / "zonation.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    assert "soil.xlsx" in {p.name for p in workflow.source_paths(spec, tmp_path)}
    result = workflow.execute(
        path, tmp_path / "out", data_prefix="T", project_name="Test", run_id="r1",
        assay_run=tmp_path / "assay_run",
    )  # fmt: skip
    assert result["surface"]["west"] == {"Cu_Zn": "mapped", "Zn_Pb": "mapped"}
    summary = json.loads((tmp_path / "out" / "T_Geochemical_Zonation_Summary.json").read_text())
    rests_on = summary["laboratory_gate"]["populations"]["west"]["rests_on"]
    assert rests_on["laboratory_gate_from"] == "soil" and rests_on["instrument"] == "serial 801119"


def test_a_population_without_an_index_still_delivers_its_grid(tmp_path):
    soil_campaign(tmp_path)
    spec = zonation_spec()
    spec["quantities"] = spec["quantities"][:1]
    del spec["grid"]["minimum_index_quantities"]
    del spec["standard_exceptions"]["grid.minimum_index_quantities"]
    path = tmp_path / "zonation.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    workflow.execute(
        path, tmp_path / "out", data_prefix="T", project_name="Test", run_id="r1",
        assay_run=tmp_path / "assay_run",
    )  # fmt: skip
    package = tmp_path / "out" / "T_Geochemical_Zonation.gpkg"
    assert "soil_grid" in gpd.list_layers(package).name.tolist()
    summary = json.loads(
        (tmp_path / "out" / "T_Geochemical_Zonation_Summary.json").read_text("utf-8")
    )
    assert "proximity_index" not in summary["surface"][0]["vectors"]
    assert any(line.startswith("No proximity index") for line in summary["findings"])


def test_a_reading_below_an_unrecorded_limit_is_counted_below_detection_not_absent():
    wide = wide_values(
        pd.DataFrame({"Cu": [12.0, np.nan, 3.0, np.nan]}),
        pd.DataFrame({"Cu": [False, True, True, False]}),
    )
    (row,) = zonation_sources.data_counts(wide, source="s", kind="k", elements=["Cu"])
    assert (row["measured"], row["below_detection"], row["limit_unknown"], row["absent"]) == (
        1,
        2,
        1,
        1,
    )


def test_a_consumer_binds_only_the_campaign_populations_it_reads(tmp_path):
    from mining_pipeline.core.geochemistry.pxrf_campaign import load_spec
    from mining_pipeline.core.geochemistry.pxrf_campaign.ingest import campaign_source_paths

    soil_campaign(tmp_path)
    campaign = load_spec(tmp_path / "pxrf.json")
    assert [p.name for p in campaign_source_paths(campaign, {"soil"})] == ["soil.xlsx"]
    with pytest.raises(ValueError, match="no population"):
        campaign_source_paths(campaign, {"rock"})


def test_geochemical_quantities_take_the_shared_scientific_scales():
    assert color_ramps.quantity_style("element_ratio").normalization == "log"
    assert color_ramps.quantity_style("concentration_ppm").ramp == "geochemistry"
    assert color_ramps.quantity_style("proximity_index").normalization == "symmetric"
    scale = color_ramps.resolve_scale(
        color_ramps.quantity_style("exceedance_probability"), [0.2, 0.3]
    )
    assert (scale.minimum, scale.maximum) == (0.0, 1.0)


def _hole_spec(root: Path, **holes) -> dict:
    """A zonation of the soil campaign that reads the holes a register of record's placement
    lists and the holes of a drillhole database run (``tests.helpers.database_holes``), and
    screens logged granodiorite for intrusion affinity; ``holes`` replace keys of its holes
    block."""

    from rasterio.transform import from_origin

    from tests.helpers.database_holes import (
        HISTORICAL_ANALYSES,
        REFERENCE,
        VALUES,
        database_run,
        register_of_record,
    )
    from tests.helpers.rasters import write_raster

    root.mkdir(parents=True, exist_ok=True)
    soil_campaign(root)
    register_of_record(root, epsg=32649, origin=(600_200.0, 5_400_200.0))
    database_run(root / "database")
    write_raster(
        root / "terrain.tif", np.full((30, 30), 1000.0, dtype="float32"), crs="EPSG:32649",
        transform=from_origin(599_800.0, 5_401_300.0, 50.0, 50.0),
    )  # fmt: skip
    elements = {e: {"unit": "ppm", "reliability": 0.35} for e in VALUES}
    # The three ratios the affinity sheet plots: fractionation (K/Rb, Rb/Sr) and Sr/Y.
    ratios = [
        {"name": name, "numerator": top, "denominator": bottom, "points_to": points, "side": side,
         "level": level, "basis": "b"}
        for name, top, bottom, points, side, level in (
            ("K_Rb", "K", "Rb", "Sn-W", "below", 150.0),
            ("Rb_Sr", "Rb", "Sr", "Sn-W", "above", 1.0),
            ("Sr_Y", "Sr", "Y", "Cu-Mo", "above", 35.0),
        )
    ]  # fmt: skip
    return zonation_spec() | {
        "terrain": "terrain.tif",
        "holes": {
            "historical": {"spec": "register_of_record.json", "analyses": HISTORICAL_ANALYSES},
            "database": {"reference": REFERENCE, "source": "2026 core pXRF",
                         "pxrf_elements": elements, "checked_logs": ["ZH1"]},
            "basis": "test holes",
        } | holes,
        "hole_sources": {
            "historical analysis": {"label": "historical", "kind": "laboratory"},
            "2026 core pXRF": {"label": "core", "kind": "pxrf", "instrument": "Vanta"},
        },
        "log_classes": [{"name": "granodiorite", "tokens": ["granodiorite", "гранодиорит"]}],
        "affinity": {"classes": ["granodiorite"], "ratios": ratios, "basis": "b"},
    }  # fmt: skip


def _zonation(root: Path, document: dict, **runs):
    path = root / "zonation.json"
    path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    return workflow.execute(
        path, root / "out", data_prefix="T", project_name="Test", run_id="r1",
        assay_run=root / "assay_run", **runs,
    )  # fmt: skip


def test_the_holes_are_the_database_run_s_and_the_register_of_record_s(tmp_path):
    """The 2026 holes come from the drillhole database run, every one of them, on its reference
    scale; the historical holes from the register of record, only those its placements list and
    stand; and only the logs a geologist checked are screened for affinity."""

    document = _hole_spec(tmp_path)

    result = _zonation(tmp_path, document, database_run=tmp_path / "database")

    out = tmp_path / "out"
    summary = json.loads((out / "T_Geochemical_Zonation_Summary.json").read_text("utf-8"))
    drill = summary["drill"]
    # ZH1's eleven readings within the hole (not the one at 60 m, below it) and ZH2's four on
    # the reference scale; the historical holes' three analysed samples.
    assert drill["intervals_by_source"] == {"core": 15, "historical": 3}
    assert result["drill_intervals"] == 18 and drill["holes"] == 4
    read = drill["holes_from"]
    assert read["database"]["database_run"] == "database"
    assert read["database"]["logs_not_classed"] == ["ZH2"]
    assert read["historical"]["specification"] == "register_of_record.json"
    assert read["historical"]["holes"] == 2 and list(read["historical"]["not_read"]) == [
        "DH-3694-5"
    ]
    assert any(
        note.startswith("historical hole DH-3694-5 is not read") for note in summary["notes"]
    )
    drilled = pd.read_csv(out / "T_Geochemical_Zonation_Drill_Intervals.csv")
    assert sorted(drilled.hole_id.unique()) == ["DH-3694-1", "DH-3694-7", "ZH1", "ZH2"]
    assert set(drilled.loc[drilled.hole_id == "ZH2", "log_class"]) == {"unlogged"}
    assert set(drilled.loc[drilled.hole_id == "ZH1", "log_class"]) == {"granodiorite"}
    # ZH2's unchecked log reads granodiorite too, but only ZH1's checked one is screened.
    assert summary["affinity"]["screened_intervals"] == 11
    assert list(summary["affinity"]["by_hole"]) == ["ZH1"]
    # A hole's summary row stands at its collar, not at its first interval down the hole.
    holes = pd.read_csv(out / "T_Geochemical_Zonation_Hole_Summary.csv").set_index("hole_id")
    assert holes.loc["ZH1", "collar_easting"] == 600_450.0


def test_a_database_s_holes_and_the_database_run_go_together_on_its_reference_scale(tmp_path):
    document = _hole_spec(tmp_path)
    with pytest.raises(ValueError, match="no database_run is given"):
        _zonation(tmp_path, document)
    historical = _hole_spec(tmp_path / "historical", database=None)
    with pytest.raises(ValueError, match="but a database_run is given"):
        _zonation(tmp_path / "historical", historical, database_run=tmp_path / "database")
    other = _hole_spec(tmp_path / "other")
    other["holes"]["database"]["reference"] = "Bruker"
    with pytest.raises(ValueError, match="not on the Bruker scale"):
        _zonation(tmp_path / "other", other, database_run=tmp_path / "database")
    unlogged = _hole_spec(tmp_path / "unlogged")
    unlogged["holes"]["database"]["checked_logs"] = ["ZH1", "ZH3"]
    with pytest.raises(ValueError, match=r"no log of: \['ZH3'\]"):
        _zonation(tmp_path / "unlogged", unlogged, database_run=tmp_path / "database")


def test_a_hole_declaration_is_refused_where_its_classes_or_source_do_not_hold(tmp_path):
    document = _hole_spec(tmp_path)
    nothing = document | {"holes": {"basis": "no holes"}}
    with pytest.raises(ValueError, match="neither historical holes nor"):
        workflow.ZonationSpec.model_validate(nothing)
    with pytest.raises(ValueError, match="need log_classes"):
        workflow.ZonationSpec.model_validate(document | {"log_classes": []})
    granite = document | {"affinity": document["affinity"] | {"classes": ["granite"]}}
    with pytest.raises(ValueError, match="not log_classes"):
        workflow.ZonationSpec.model_validate(granite)
    laboratory = json.loads(json.dumps(document))
    laboratory["holes"]["database"]["source"] = "historical analysis"
    with pytest.raises(ValueError, match="not a pXRF hole source"):
        workflow.ZonationSpec.model_validate(laboratory)


def test_a_zonation_binds_the_register_of_record_and_the_database_run_as_a_run(tmp_path):
    document = _hole_spec(tmp_path)

    names = {path.name for path in workflow.source_paths(document, tmp_path)}

    assert {"register_of_record.json", "register.xlsx", "drill_spec.json",
            "map_positions.csv", "controls.gpkg", "soil.xlsx"} <= names  # fmt: skip
    assert not names & {"Collars.csv", "pXRF_Reference_Scale.csv"}
    operation = operation_spec("interpretation.geochemical-zonation")
    assert "database_run" in operation.input_keys
    assert set(operation.run_folder_inputs) == set(operation.input_keys)


def test_the_affinity_of_each_screened_hole_is_counted_on_its_own():
    table = pd.DataFrame(
        {
            "hole_id": ["A", "A", "A", "B"],
            "from_m": [1.0, 2.0, 3.0, 5.0],
            "to_m": [2.0, 3.0, 4.0, 6.0],
            "log_class": ["granodiorite", "granodiorite", "granite", "granite"],
            "as_read_affinity": ["Cu-Mo", "Cu-Mo", "neither", "Sn-W"],
            "corrected_affinity": ["Cu-Mo", "neither", "neither", "Sn-W"],
            "as_read_Sr_Y": [50.0, 70.0, 10.0, 5.0],
            "as_read_Sr_Y_measured": [True, True, True, False],
        }
    )
    ratio = AffinityRatio("Sr_Y", "Sr", "Y", "Cu-Mo", "above", 35.0, "test")
    holes = workflow._affinity_by_hole(table, [ratio])
    assert holes["A"]["as_read"]["Cu-Mo"] == 2 and holes["A"]["corrected"]["Cu-Mo"] == 1
    assert holes["A"]["log_classes"] == {"granodiorite": 2, "granite": 1}
    assert holes["A"]["median_ratios"]["Sr_Y"] == pytest.approx(50.0)
    # A hole whose ratio is only a bound has no median.
    assert holes["B"]["median_ratios"]["Sr_Y"] is None
    from mining_pipeline.products.zonation_sheets import affinity_by_hole

    assert affinity_by_hole({"by_hole": holes}) == ["A Cu-Mo 2 of 3 (1)", "B Sn-W 1 of 1 (1)"]


def test_a_run_under_the_held_out_gate_records_it_and_its_package_says_so(tmp_path):
    from mining_pipeline.products import geochemistry_zonation as section
    from tests.helpers.zonation import zonation_run, zonation_spec

    spec = zonation_spec()
    folder = zonation_run(
        tmp_path,
        grid={**spec["grid"], "index_skill_gate": "spatial_folds", "minimum_fold_samples": 5},
        standard_exceptions={
            **spec["standard_exceptions"],
            "grid.index_skill_gate": "the held-out gate under test",
            "grid.minimum_fold_samples": "the test grid holds few samples",
        },
    )
    summary = json.loads((folder / "T_Geochemical_Zonation_Summary.json").read_text("utf-8"))
    (population,) = summary["surface"]
    assert population["proximity_index"]["gate"] == "spatial_folds"
    for record in population["quantities"].values():
        assert record["spatial_fold_validation"]["basis"].startswith(zonation.FOLD_SKILL)
    run = section.read_zonation_run(folder)
    assert section._held_out_gate(run)
    rows = section._surface_rows(run)
    assert "held_out_skill" in rows.columns
    # A run of record names no gate, and its tables gain no column.
    plain = section.read_zonation_run(zonation_run(tmp_path / "plain"))
    assert not section._held_out_gate(plain)
    assert "held_out_skill" not in section._surface_rows(plain).columns


def test_a_zonation_run_reads_back_as_it_mapped_its_surfaces(tmp_path):
    from mining_pipeline.products.geochemistry_zonation import read_zonation_run
    from tests.helpers.zonation import zonation_run

    folder = zonation_run(tmp_path)
    run = read_zonation_run(folder)
    assert run.run_id == "zonation_run"
    (population,) = run.populations
    assert [s.quantity.name for p, s in run.mapped] == ["Cu_Zn", "Zn_Pb"]
    assert run.indexed() == [population]
    assert population.settings.cell_m == pytest.approx(50.0)
    assert population.settings.reach_m == pytest.approx(150.0)
    cells = gpd.read_file(folder / "T_Geochemical_Zonation.gpkg", layer="soil_grid")
    cell = cells.iloc[len(cells) // 2]
    column = int(np.argmin(np.abs(population.xs - cell.easting)))
    row = int(np.argmin(np.abs(population.ys - cell.northing)))
    surface = population.surfaces[0]
    assert surface.layers["p50"][row, column] == pytest.approx(cell.Cu_Zn_p50)
    assert population.index[row, column] == pytest.approx(cell.proximity_index)
    # The rebuilt grid reaches every sample's reach.
    assert population.xs[0] <= population.points.easting.min() - 150.0 + 50.0
    assert len(population.vectors) and population.settings.vector_step_cells == 4
    with pytest.raises(ValueError, match="not a interpretation.geochemical-zonation run"):
        read_zonation_run(tmp_path)


def test_a_grid_is_ruled_by_its_population_s_station_spacing():
    from mining_pipeline.core.processing_standard import operation_standard
    from mining_pipeline.engine.workflows.geochemical_zonation import GridSpec

    grid = GridSpec.model_validate(
        operation_standard("interpretation.geochemical-zonation")["grid"]
    )
    for spacing in (48.5, 99.4):
        # A population forty spacings across: fifteen spacings lie within half of it.
        settings = grid.settings(spacing, 40 * spacing)
        assert settings.cell_m == pytest.approx(spacing / 4)
        assert settings.reach_m == pytest.approx(1.5 * spacing)
        assert settings.lag_m == pytest.approx(spacing)
        assert settings.max_lag_m == pytest.approx(15 * spacing)
        assert grid.longest_lag(spacing, 40 * spacing)[1] == "station spacing"
        assert settings.declustering_cell_m == pytest.approx(2 * spacing)
    undeclustered = GridSpec(declustering_spacing_factor=None).settings(50.0, 2000.0)
    assert undeclustered.declustering_cell_m is None


def test_a_variogram_is_read_no_further_than_half_its_population_s_extent():
    from mining_pipeline.core.processing_standard import operation_standard
    from mining_pipeline.engine.workflows.geochemical_zonation import GridSpec

    grid = GridSpec.model_validate(
        operation_standard("interpretation.geochemical-zonation")["grid"]
    )
    assert grid.max_lag_extent_fraction == 0.5
    # Twelve by twelve stations at 100 m are 1,556 m from corner to corner.
    x, y = np.meshgrid(np.arange(12) * 100.0, np.arange(12) * 100.0)
    xy = np.column_stack([x.ravel(), y.ravel()])
    extent = zonation.population_extent(np.vstack([xy, [[np.nan, 50.0]]]))
    assert extent == pytest.approx(1100.0 * np.sqrt(2.0))
    # Half of it is 778 m, which holds seven whole lags; fifteen spacings would be 1,500 m.
    assert grid.longest_lag(100.0, extent) == (pytest.approx(700.0), "extent")
    assert grid.settings(100.0, extent).max_lag_m == pytest.approx(700.0)
    assert grid.longest_lag(100.0, 3000.0) == (pytest.approx(1500.0), "station spacing")
    # Half an extent shorter than two lags leaves two, too few for any variogram to be fitted.
    assert grid.longest_lag(100.0, 250.0) == (pytest.approx(200.0), "extent")
    with pytest.raises(ValueError, match="two located samples"):
        zonation.population_extent(xy[:1])
    # The lag bins run on to a whole number of lags, here to 700 m; a bin whose pairs lie
    # beyond the longest lag is not read.
    values = np.random.default_rng(8).normal(size=len(xy))
    short = zonation.SurfaceSettings(lag_m=100.0, max_lag_m=610.0)
    experimental, _, _ = zonation._fit(xy, values, short, total=1.0)
    assert 500.0 < experimental.lag_m.max() <= 610.0
    # A sheet states a range that lies at the longest lag as the least the structure reaches.
    from mining_pipeline.products.zonation_sheets import range_text

    capped = {"range_m": 700.0, "longest_lag_m": 700.0, "range_reaches_longest_lag": True}
    assert range_text(capped) == "at least 700 m, the longest lag read"
    assert range_text(capped | {"range_m": 1900.0}) == (
        "1,900 m, beyond the longest lag read (700 m)"
    )
    assert range_text({"range_m": 412.3, "range_reaches_longest_lag": False}) == "412 m"
    assert range_text({"range_m": 1400.0}) == "1,400 m"


def test_a_zonation_run_from_before_the_laboratory_gate_is_drawn_nowhere(tmp_path):
    from mining_pipeline.products.geochemistry_zonation import read_zonation_run
    from tests.helpers.zonation import zonation_run

    folder = zonation_run(tmp_path)
    summary_path = next(folder.glob("*_Geochemical_Zonation_Summary.json"))
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    assert summary["surface"][0]["cell_m"] == pytest.approx(50.0)
    summary.pop("laboratory_gate")
    summary_path.write_text(json.dumps(summary), encoding="utf-8")
    with pytest.raises(ValueError, match="records no laboratory gate"):
        read_zonation_run(folder)


def test_a_proximity_index_map_thins_its_arrows_to_stand_apart_on_the_page():
    """Nudengiin Khar's index map drew an arrow on every 4th of its 12.1 m cells, 48 m or about
    2.5 points apart at the licence's scale, a black hatch over the Nogoon Tolgoi soils (the
    documents re-audit of 5 December 2026): the map keeps every k-th arrow along each axis, the
    least k that sets them 8 points apart, and keeps them all where they already stand so far
    apart."""

    import matplotlib.pyplot as plt

    from mining_pipeline.products import map_sheets
    from mining_pipeline.products.zonation_sheets import (
        ARROW_APART_PT,
        arrow_spacing_words,
        drawn_vectors,
    )

    step = 12.1 * 4
    east, north = np.meshgrid(272_000.0 + step * np.arange(25), 5_011_000.0 + step * np.arange(20))
    vectors = pd.DataFrame(
        {"easting": east.ravel(), "northing": north.ravel(), "dx": 1.0, "dy": 0.0}
    )
    population = SimpleNamespace(
        settings=SimpleNamespace(cell_m=12.1, vector_step_cells=4), vectors=vectors
    )
    for frame, thinned in (((271_500.0, 280_000.0, 5_009_000.0, 5_017_000.0), True),
                           ((271_950.0, 272_550.0, 5_010_950.0, 5_011_400.0), False)):  # fmt: skip
        figure = plt.figure(figsize=map_sheets.SHEET_SIZE_IN)
        axes = figure.add_axes((0.05, 0.09, 0.5, 0.8))
        axes.set_xlim(frame[0], frame[1])
        axes.set_ylim(frame[2], frame[3])
        axes.set_aspect("equal")
        drawn, cells = drawn_vectors(axes, population)  # ty: ignore[invalid-argument-type]
        across, _ = map_sheets.inches_per_metre(axes, frame)
        apart = cells * 12.1 * across * 72.0
        words = arrow_spacing_words(population, cells)  # ty: ignore[invalid-argument-type]
        if thinned:
            assert cells > 4 and cells % 4 == 0 and len(drawn) < len(vectors)
            assert ARROW_APART_PT <= apart < 2 * ARROW_APART_PT
            assert words.endswith("m apart; the GIS layer holds one every 4)")
        else:
            assert cells == 4 and len(drawn) == len(vectors)
            # Where the map keeps every arrow it does not say the layer holds as many.
            assert words == "one every 4 cells along each axis (48.40 m apart)"
        plt.close(figure)


def test_a_delivered_index_of_ratios_sharing_an_element_says_so_on_its_map():
    """CHEM-06: a sealed index made when two ratios sharing copper could both steer it must
    not be drawn as if it met the rule that now bars the second."""

    from types import SimpleNamespace

    from mining_pipeline.products.geochemistry_zonation import index_rule_notes

    def population(*names):
        quantities = {
            "Cu_Zn": zonation.Quantity("Cu_Zn", "Cu", "Zn", proximal="high"),
            "Mo_Cu": zonation.Quantity("Mo_Cu", "Mo", "Cu", proximal="high"),
            "Pb_Zn": zonation.Quantity("Pb_Zn", "Pb", "Zn", proximal="low"),
            "Mo_Bi": zonation.Quantity("Mo_Bi", "Mo", "Bi", proximal="high"),
        }
        return SimpleNamespace(
            index_quantities=names,
            surfaces=[SimpleNamespace(quantity=quantities[name]) for name in quantities],
        )

    (note,) = index_rule_notes(population("Cu_Zn", "Mo_Cu"))
    assert "Cu/Zn and Mo/Cu share Cu" in note and "counts Cu twice" in note
    assert index_rule_notes(population("Cu_Zn", "Mo_Bi")) == []
    assert index_rule_notes(population("Mo_Cu")) == []


def test_a_surface_says_what_its_samples_left_out_from_their_states():
    """CHEM-07: Mo results below detection with no recorded limit give Mo/Cu no value and no
    bound, so the words of its map must say the surface rests on detections, not that the
    nondetects enter as bounds."""

    from mining_pipeline.products.geochemistry_zonation import support_words
    from mining_pipeline.products.zonation_sheets import state_counts

    points = pd.DataFrame(
        {
            "Mo_Cu_state": ["measured"] * 3 + ["lower", "upper", "indeterminate"] + ["absent"] * 3,
            "Mo_below_detection": [False] * 5 + [True, True, True, False],
            "Cu_below_detection": [False] * 5 + [True, False, False, False],
            "Zn_below_detection": [True] * 9,
        }
    )
    counts = state_counts(points, "Mo_Cu")
    assert counts == {
        "measured": 3,
        "lower": 1,
        "upper": 1,
        "indeterminate": 1,
        "absent": 3,
        "below_detection": 2,
    }
    (words,) = support_words(counts)
    assert words.startswith("4 samples give it no value")
    assert "2 below detection with no recorded limit" in words
    assert "1 with both elements below detection" in words and "1 not analysed" in words
    assert support_words({"measured": 5, "lower": 0, "upper": 0}) == []
