import dataclasses

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.drilling.grade_model import (
    fit_grade_models,
    grade_data,
    grade_intervals,
    path_grades,
)
from mining_pipeline.core.drilling.hole_evidence import HoleEvidence
from mining_pipeline.core.drilling.positions import HolePosition
from mining_pipeline.core.interpretation.evidence_sources import drilled_sources, grade_evidence
from mining_pipeline.core.interpretation.volume_stack import VoxelGrid

GROUND = 1000.0
GRID = VoxelGrid(origin=(300.0, 200.0, 650.0), cell=25.0, shape=(16, 24, 14))
# A vein dipping 60 degrees east, 20 m thick, through (500, 500, 850).
NORMAL = np.array([np.sin(np.radians(60.0)), 0.0, np.cos(np.radians(60.0))])
CENTRE = np.array([500.0, 500.0, 850.0])
HOLES = {
    "H1": (440.0, 350.0),
    "H2": (470.0, 500.0),
    "H3": (500.0, 650.0),
    "H4": (440.0, 650.0),
    "H5": (470.0, 350.0),
    "H6": (500.0, 350.0),
}


def _terrain(easting, northing):
    return np.full(np.broadcast(np.asarray(easting), np.asarray(northing)).shape, GROUND)


def _evidence(holes=HOLES, *, seed=0, censored_holes=(), limit=0.5):
    """Vertical holes with 4 m Ag composites: about 50 g/t in the vein, about 1 g/t outside.

    Holes in ``censored_holes`` are screened with a detection ``limit``: every composite there
    reads zero below it.
    """

    rng = np.random.default_rng(seed)
    records, rows = [], []
    for hole, (x, y) in holes.items():
        records.append(
            {
                "position": HolePosition(hole, x, y, 0.0, 0.0, 0.0, 0.0, 90.0, 260.0, None, "test"),
                "role": "historical",
            }
        )
        for start in np.arange(0.0, 260.0, 4.0):
            point = np.array([x, y, GROUND - start - 2.0])
            inside = abs(float((point - CENTRE) @ NORMAL)) <= 10.0
            value = (50.0 if inside else 1.0) * float(np.exp(rng.normal(0.0, 0.3)))
            screened = hole in censored_holes
            rows.append(
                {
                    "hole_id": hole,
                    "from_m": start,
                    "to_m": start + 4.0,
                    "value": 0.0 if screened else value,
                    "reliability": 0.35 if screened else 0.75,
                    "element": "Ag",
                    "source": "core pXRF" if screened else "assay",
                    "censored": 1.0 if screened else 0.0,
                    "censored_bound": limit if screened else 0.0,
                }
            )
    composites = pd.DataFrame(rows)
    analyses = composites[["hole_id", "element", "source"]].assign(unit="g/t")
    return HoleEvidence(
        records=records,
        holes=pd.DataFrame(),
        classes=pd.DataFrame(),
        analyses=analyses,
        composites=composites,
        rules=(),
    )


#: Few draws, so the workflow tests stay quick; the sampling itself is tested on its own.
QUICK = {
    "range_draws": 2,
    "range_burn_in": 2,
    "range_pilot_sweeps": 3,
    "range_proposal_points": 8,
    "censored_draws": 4,
    "censored_burn_in": 20,
    "censored_redraw_moves": 10,
}


def _settings(sampling=QUICK, **variogram):
    return {
        "sources": ["assay", "core pXRF"],
        "elements": {"Ag": {"cutoffs": [10.0, 30.0], "target_cutoff": 10.0}},
        "anisotropy": {
            "dip_azimuth_deg": 90.0,
            "dip_deg": 60.0,
            "pitch_deg": 0.0,
            "ranges_m": [300.0, 200.0, 20.0],
        },
        "variogram": {"kind": "spherical", "fit": False, "nugget": 0.2, **variogram},
        "sampling": dict(sampling),
        "minimum_data": 10,
        "interval_probability": 0.5,
    }


def _on_vein(x, y):
    """The point of the vein's mid-plane below (x, y)."""

    z = CENTRE[2] - NORMAL[0] * (x - CENTRE[0]) / NORMAL[2]
    return np.array([x, y, z])


def test_grades_continue_along_the_vein_and_not_across_it():
    models, summary = fit_grade_models(_settings(), _evidence(), terrain=_terrain)
    model = models["Ag"]
    assert summary["Ag"]["status"] == "estimated"
    assert summary["Ag"]["variogram"]["status"] == "declared fallback"
    between = _on_vein(470.0, 425.0)
    across = between + 45.0 * NORMAL
    far = np.array([900.0, 900.0, 700.0])
    prediction = model.predict(np.stack([between, across, far]))
    chance = model.exceedance(10.0, prediction)
    assert chance[0] > 0.8
    assert chance[1] < 0.2
    # Beyond the reach of every composite the model knows only the global distribution.
    assert (prediction.mean[:, 2] == 0.0).all()
    assert prediction.variance[:, 2] == pytest.approx(model.model.total)
    assert model.information(prediction)[2] == 0.0
    described = model.describe(prediction)
    assert described["p10"][0] < described["p50"][0] < described["p90"][0]
    assert described["mean"][0] > 10.0 > described["mean"][1]


def test_a_model_fitted_without_a_hole_never_saw_its_composites():
    evidence = _evidence()
    without, _ = fit_grade_models(_settings(), evidence, terrain=_terrain, exclude_holes=("H2",))
    dropped = dataclasses.replace(
        evidence,
        records=[r for r in evidence.records if r["position"].hole_id != "H2"],
        composites=evidence.composites[evidence.composites.hole_id != "H2"],
        analyses=evidence.analyses[evidence.analyses.hole_id != "H2"],
    )
    reference, _ = fit_grade_models(_settings(), dropped, terrain=_terrain)
    assert "H2" not in without["Ag"].holes
    assert np.array_equal(without["Ag"].transform.values, reference["Ag"].transform.values)
    assert np.array_equal(without["Ag"].scores, reference["Ag"].scores)
    assert without["Ag"].model == reference["Ag"].model
    below = np.ones(GRID.count, dtype=bool)
    fold = grade_evidence(
        {"grade_model": _settings(), "targets": {"sources": {"grade_model": {"reliability": 0.6}}}},
        evidence,
        GRID,
        terrain=_terrain,
        below=below,
        exclude_holes=("H2",),
    )
    clean = grade_evidence(
        {"grade_model": _settings(), "targets": {"sources": {"grade_model": {"reliability": 0.6}}}},
        dropped,
        GRID,
        terrain=_terrain,
        below=below,
    )
    assert np.array_equal(fold.source.layer(0).target, clean.source.layer(0).target)
    assert np.array_equal(fold.source.layer(0).against, clean.source.layer(0).against)


def test_ground_the_assays_do_not_inform_gets_no_grade_and_no_belief():
    settings = _settings()
    models, summary = fit_grade_models(settings, _evidence(), terrain=_terrain)
    assert summary["Ag"]["informed_relative_variance"] == 0.75
    # A hole well away from every composite: the model would only return the share of the
    # data above 10 g/t, so it reports nothing, and none of its metres count above a cutoff.
    edges = np.arange(0.0, 101.0, 10.0)
    centres = (edges[:-1] + edges[1:]) / 2.0
    far = np.column_stack((np.full(10, 650.0), np.full(10, 750.0), GROUND - centres))
    grades = path_grades(models, far[None], edges)
    assert not grades.Ag_informed.any()
    assert grades[["Ag_mean", "Ag_p10", "Ag_p50", "Ag_p90", "Ag_p_above_10"]].isna().all().all()
    assert (grades.Ag_relative_variance > 0.75).all()
    assert grade_intervals(grades, models, probability=0.0).empty
    near = path_grades(models, _on_vein(470.0, 425.0)[None, None], [0.0, 10.0])
    assert near.Ag_informed.all() and near.Ag_p_above_10.notna().all()

    evidence = grade_evidence(
        {"grade_model": settings, "targets": {"sources": {"grade_model": {"reliability": 0.6}}}},
        _evidence(),
        GRID,
        terrain=_terrain,
        below=np.ones(GRID.count, dtype=bool),
        describe=True,
    )
    layer = evidence.source.layer(0)
    relative = evidence.grid["Ag"]["relative_variance"]
    informed = evidence.grid["Ag"]["informed"] == 1.0
    assert np.array_equal(informed, relative <= 0.75)
    # Cells within the covariance's reach but beyond the limit used to commit a little mass.
    weak = ~informed & (relative < 0.99)
    assert weak.any()
    assert (layer.target[~informed] == 0).all() and (layer.against[~informed] == 0).all()
    assert (layer.target[informed] + layer.against[informed] > 0).all()
    # The grid itself keeps the prior beside the mask.
    assert np.isfinite(evidence.grid["Ag"]["p_above_10"][~informed]).all()


def test_a_composite_below_a_high_limit_stays_uncertain_about_the_cutoff():
    low_limit = grade_data(
        _evidence(censored_holes=("H2",), limit=0.5), _settings(), terrain=_terrain
    )
    screened = low_limit[low_limit.hole_id == "H2"]
    assert (screened.lower == 0.0).all() and (screened.upper == 0.5).all()
    models, _ = fit_grade_models(
        _settings(), _evidence(censored_holes=("H2",), limit=0.5), terrain=_terrain
    )
    high, _ = fit_grade_models(
        _settings(), _evidence(censored_holes=("H2",), limit=200.0), terrain=_terrain
    )
    at = models["Ag"].hole == "H2"
    # Below 0.5 g/t is known to be far below 10 g/t; below 200 g/t says almost nothing, so its
    # draws spread over much more of the scores.
    assert (models["Ag"].scores[at] <= float(models["Ag"].transform.forward(0.5))).all()
    assert models["Ag"].scores[at].mean() < high["Ag"].scores[at].mean() - 1.0

    def spread(model):
        latent = np.concatenate([draw.latent for draw in model.draws])
        return latent[:, at].std(axis=0).mean()

    assert spread(models["Ag"]) < spread(high["Ag"])
    position = _on_vein(470.0, 500.0)
    known = models["Ag"].exceedance(10.0, models["Ag"].predict(position[None]))
    unsure = high["Ag"].exceedance(10.0, high["Ag"].predict(position[None]))
    assert known[0] < 0.4 < 0.7 < unsure[0]


def _lognormal_evidence(share, *, seed=3):
    """Every hole's 4 m Ag composites drawn alike from a lognormal population (median 10 g/t),
    and those below the population's ``share`` quantile reported below that limit."""

    rng = np.random.default_rng(seed)
    records, rows = [], []
    for hole, (x, y) in HOLES.items():
        records.append(
            {
                "position": HolePosition(hole, x, y, 0.0, 0.0, 0.0, 0.0, 90.0, 260.0, None, "test"),
                "role": "historical",
            }
        )
        for start in np.arange(0.0, 260.0, 4.0):
            true = 10.0 * float(np.exp(rng.normal(0.0, 1.0)))
            rows.append({"hole_id": hole, "from_m": start, "to_m": start + 4.0, "true": true})
    table = pd.DataFrame(rows)
    limit = float(np.quantile(table.true, share)) if share else 0.0
    below = (table.true < limit).to_numpy()
    composites = table.drop(columns="true").assign(
        value=np.where(below, 0.0, table.true),
        reliability=0.75,
        element="Ag",
        source="assay",
        censored=below.astype(float),
        censored_bound=np.where(below, limit, 0.0),
    )
    evidence = HoleEvidence(
        records=records,
        holes=pd.DataFrame(),
        classes=pd.DataFrame(),
        analyses=composites[["hole_id", "element", "source"]].assign(unit="g/t"),
        composites=composites,
        rules=(),
    )
    return evidence, table, limit


@pytest.mark.parametrize("share", [0.4, 0.6])
def test_composites_below_detection_take_their_share_of_the_transform(share):
    """Many composites below one limit: the limit scores as the normal quantile of the share of
    the population below it, so the prior and each hole's conditional mean, kriged from the
    others, keep the population's mean. A transform of the detections alone would put the
    prior at the mean of the detections."""

    from scipy.stats import norm

    from mining_pipeline.core.geostatistics import NormalScore

    evidence, table, limit = _lognormal_evidence(share)
    models, summary = fit_grade_models(_settings(), evidence, terrain=_terrain)
    model, record = models["Ag"], summary["Ag"]["transform"]
    below = table.true < limit
    assert (record["detected"], record["below_a_limit"]) == (int((~below).sum()), int(below.sum()))
    assert float(model.transform.forward(limit)) == pytest.approx(norm.ppf(share), abs=0.01)
    population_mean = float(table.true.mean())
    prior = float(model.describe(model.prior())["mean"][0])
    assert prior == pytest.approx(population_mean, rel=0.1)
    detections_only = float(NormalScore.fit(table.true[~below]).expected(0.0, 1.0))
    assert detections_only > 1.4 * population_mean
    predicted = []
    for hole, (x, y) in HOLES.items():
        depths = ((table.from_m + table.to_m) / 2.0)[table.hole_id == hole].to_numpy(float)
        points = np.column_stack(
            [np.full(len(depths), x), np.full(len(depths), y), GROUND - depths]
        )
        prediction = model.predict(points, exclude_holes=(hole,))
        predicted.append(model.describe(prediction)["mean"])
    assert float(np.concatenate(predicted).mean()) == pytest.approx(population_mean, rel=0.15)


def test_without_results_below_detection_the_transform_is_the_detected_sample():
    from mining_pipeline.core.geostatistics import NormalScore

    evidence, table, _ = _lognormal_evidence(0.0)
    settings = {**_settings(), "declustering_cell_m": 50.0}
    models, summary = fit_grade_models(settings, evidence, terrain=_terrain)
    model = models["Ag"]
    keys = np.floor(model.xyz / 50.0).astype(np.int64)
    _, inverse, counts = np.unique(keys, axis=0, return_inverse=True, return_counts=True)
    data = grade_data(evidence, settings, terrain=_terrain)
    sample = NormalScore.fit(data.lower, 1.0 / counts[inverse.reshape(-1)])
    for name in ("values", "scores", "lower_slope", "upper_slope"):
        assert np.array_equal(getattr(model.transform, name), getattr(sample, name))
    assert np.array_equal(model.scores, sample.forward(data.lower))
    assert summary["Ag"]["transform"]["below_a_limit"] == 0
    assert summary["Ag"]["interval_composites"] == 0
    # The transform of record is the lattice's phase 0; the others are reported beside it.
    phase = summary["Ag"]["transform"]["declustering_phase"]
    assert phase["phases"] == [0.0, 0.25, 0.5, 0.75]
    assert phase["declustered_medians"][0] == summary["Ag"]["transform"]["declustered_median"]


def test_an_averaged_declustering_placement_weights_the_transform_by_the_phase_average():
    from mining_pipeline.core.geostatistics import NormalScore, declustering_weights

    evidence, _, _ = _lognormal_evidence(0.0)
    settings = {**_settings(), "declustering_cell_m": 50.0, "declustering_placement": "averaged"}
    models, summary = fit_grade_models(settings, evidence, terrain=_terrain)
    model = models["Ag"]
    data = grade_data(evidence, settings, terrain=_terrain)
    sample = NormalScore.fit(
        data.lower, declustering_weights(model.xyz, 50.0, placement="averaged")
    )
    for name in ("values", "scores", "lower_slope", "upper_slope"):
        assert np.array_equal(getattr(model.transform, name), getattr(sample, name))
    transform = summary["Ag"]["transform"]
    phase = transform["declustering_phase"]
    assert phase["placement"] == "averaged"
    assert phase["averaged_median"] == transform["declustered_median"]
    with pytest.raises(ValueError, match="placement"):
        fit_grade_models(
            {**settings, "declustering_placement": "anchored"}, evidence, terrain=_terrain
        )


def test_too_few_pairs_fall_back_to_the_declared_model_and_say_so():
    _, summary = fit_grade_models(
        _settings(fit=True, minimum_pairs=10_000), _evidence(), terrain=_terrain
    )
    variogram = summary["Ag"]["variogram"]
    assert variogram["status"] == "declared fallback"
    assert "no axis has" in variogram["basis"]
    assert variogram["nugget"] == pytest.approx(0.2)
    assert variogram["ranges_m"] == pytest.approx([300.0, 200.0, 20.0])
    _, fitted = fit_grade_models(
        _settings(fit=True, minimum_pairs=5), _evidence(), terrain=_terrain
    )
    assert fitted["Ag"]["variogram"]["status"] == "fitted"
    assert "fitted" in fitted["Ag"]["variogram"]["range_status"].values()
    _, sparse = fit_grade_models(_settings(), _evidence({"H1": HOLES["H1"]}), terrain=_terrain)
    assert sparse["Ag"]["status"] in {"estimated", "unsupported"}


def test_a_fit_whose_ranges_cannot_be_sampled_names_its_element_and_holes(monkeypatch):
    import mining_pipeline.core.drilling.grade_draws as grade_draws

    def no_system(points, model, error_variance=None):
        raise np.linalg.LinAlgError("Matrix is not positive definite")

    monkeypatch.setattr(grade_draws.KrigingSystem, "build", staticmethod(no_system))
    with pytest.raises(ValueError, match=r"grade_model Ag, fitted from H1, H2, .*H6: grade model"):
        fit_grade_models(_settings(), _evidence(), terrain=_terrain)


def test_calibration_support_never_kriges_an_interval_from_its_own_hole():
    from mining_pipeline.core.interpretation.target_model import grid_cell_index

    evidence = _evidence({"H2": HOLES["H2"], "far": (780.0, 300.0)})
    intervals = evidence.composites[["hole_id", "from_m", "to_m"]].copy()
    centres = np.column_stack(
        [
            np.full(len(intervals), 0.0),
            np.full(len(intervals), 0.0),
            GROUND - (intervals.from_m + intervals.to_m).to_numpy(float) / 2.0,
        ]
    )
    for hole, (x, y) in {"H2": HOLES["H2"], "far": (780.0, 300.0)}.items():
        chosen = (intervals.hole_id == hole).to_numpy()
        centres[chosen, 0], centres[chosen, 1] = x, y
    cells = grid_cell_index(GRID, centres)[:, None]
    # The declared ranges stand: drawn from these two holes, the across-plane range shrinks to
    # a few metres (the synthetic vein's edges are sharp), and 25 m cells would then lie
    # beyond what H2's own composites inform.
    spec = {
        "grade_model": _settings({**QUICK, "range_draws": 0}),
        "targets": {"sources": {"grade_model": {"reliability": 0.6, "fit_prior_count": 10}}},
    }
    result = grade_evidence(
        spec,
        evidence,
        GRID,
        terrain=_terrain,
        below=np.ones(GRID.count, dtype=bool),
        intervals=intervals,
        cells=cells,
    )
    assert result.support is not None
    layer = result.source.layer(0)
    own = layer.target[cells[:, 0]] / 0.6
    # Kriged with its own hole, the vein in H2 is all but certain; the other hole is out of
    # reach, so without its own hole no interval has any support.
    assert own[(intervals.hole_id == "H2").to_numpy()].max() > 0.3
    assert np.all(result.support == 0.0)


def test_the_grade_model_and_a_downhole_group_cannot_read_the_same_analyses():
    spec = {
        "grade_model": _settings(),
        "targets": {
            "sources": {
                "downhole": {
                    "groups": {"drilled": ["assay"]},
                    "elements": {"Ag": {"threshold": 10.0, "width_log10": 0.25}},
                    "position_draws": 4,
                }
            }
        },
    }
    with pytest.raises(ValueError, match="cannot corroborate itself"):
        drilled_sources(
            spec,
            _evidence(),
            GRID,
            terrain=_terrain,
            resolve=lambda value: value,
            rng=np.random.default_rng(0),
        )


def test_a_hole_reports_where_a_cutoff_is_expected_and_its_true_thickness():
    models, _ = fit_grade_models(_settings(), _evidence(), terrain=_terrain)
    edges = np.arange(0.0, 261.0, 10.0)
    centres = (edges[:-1] + edges[1:]) / 2.0
    # A new vertical hole between H2 and H5, along strike from both.
    path = np.column_stack(
        (np.full(len(centres), 470.0), np.full(len(centres), 425.0), GROUND - centres)
    )
    grades = path_grades(models, path[None], edges)
    deviated = path_grades(models, np.stack([path, path + [5.0, 0.0, 0.0]]), edges)
    assert len(grades) == len(deviated) == len(centres)
    runs = grade_intervals(grades, models, probability=0.5, direction=np.array([0.0, 0.0, -1.0]))
    above = runs[(runs.element == "Ag") & (runs.cutoff == 10.0)]
    assert len(above) == 1
    run = above.iloc[0]
    # The vein's mid-plane lies 98 m down this hole, and the hole cuts it 40 m long.
    assert run.from_m <= 98.0 <= run.to_m
    assert 20.0 <= run.length_m <= 70.0
    # A vertical hole meets a plane dipping 60 degrees at 30 degrees.
    assert run.crossing_angle_deg == pytest.approx(30.0)
    assert run.true_thickness_factor == pytest.approx(0.5)
    assert run.true_thickness_m == pytest.approx(run.length_m * 0.5)
    assert run.statement.startswith("Ag above 10 g/t expected from")
    assert run.probability_min >= 0.5


def _bins(chances, grades, edges):
    import pandas as pd

    return pd.DataFrame(
        {
            "from_m": edges[:-1],
            "to_m": edges[1:],
            "Cu_p_above_1": chances,
            "Cu_mean": grades,
        }
    )


def test_a_run_says_its_expected_share_above_the_cutoff_not_a_probability_of_the_whole_run():
    from types import SimpleNamespace
    from typing import Any, cast

    # Audit DRL-06: two bins 0.8 and 0.6 likely above the cutoff. That the whole run lies above
    # it is between 0.4 and 0.6 likely, never their mean, 0.7; the run states the length-weighted
    # share expected above it and its weakest bin, and the grade by length, so a short end bin
    # counts for its own metres: 2 % over 10 m and 8 % over 2 m is 3 %, not 5 %.
    models: Any = {
        "Cu": SimpleNamespace(cutoffs=(1.0,), unit="%", model=SimpleNamespace(anisotropy=None))
    }
    runs = grade_intervals(
        _bins([0.8, 0.6], [2.0, 8.0], np.array([0.0, 10.0, 12.0])), models, probability=0.5
    )
    (run,) = runs.itertuples()
    assert run.expected_share == pytest.approx((0.8 * 10 + 0.6 * 2) / 12)
    assert run.probability_min == pytest.approx(0.6)
    assert run.expected_grade == pytest.approx(3.0)
    assert "probability_mean" not in runs.columns
    statement = cast(str, run.statement)
    assert "with probability" not in statement
    assert "expected share 0.77 of its length above, its least likely bin 0.60" in statement
    # Equal bins: the share is the plain mean, and a single bin's share is its own chance.
    (equal,) = grade_intervals(
        _bins([0.8, 0.6], [2.0, 8.0], np.array([0.0, 2.0, 4.0])), models, probability=0.5
    ).itertuples()
    assert equal.expected_share == pytest.approx(0.7) and equal.expected_grade == pytest.approx(5.0)
    (single,) = grade_intervals(
        _bins([0.9, 0.1], [4.0, 0.5], np.array([0.0, 2.0, 4.0])), models, probability=0.5
    ).itertuples()
    assert single.expected_share == single.probability_min == pytest.approx(0.9)
    # An uninformed bin between two informed ones breaks the run in two.
    split = grade_intervals(
        _bins([0.8, np.nan, 0.7], [2.0, np.nan, 3.0], np.array([0.0, 2.0, 4.0, 6.0])),
        models,
        probability=0.5,
    )
    assert split[["from_m", "to_m"]].to_numpy().tolist() == [[0.0, 2.0], [4.0, 6.0]]


def test_an_inclined_hole_reports_vertical_depths_and_its_angle_to_the_vein():
    from mining_pipeline.core.drilling.trajectories import directions

    models, _ = fit_grade_models(_settings(), _evidence(), terrain=_terrain)
    # Drilled west at 60 degrees from (560, 425), against the vein's eastward dip: it meets
    # the mid-plane 146.6 m down the hole, 127 m below the collar.
    direction = directions(270.0, 60.0)
    edges = np.arange(0.0, 251.0, 10.0)
    centres = (edges[:-1] + edges[1:]) / 2.0
    path = np.array([560.0, 425.0, GROUND]) + centres[:, None] * direction
    grades = path_grades(models, path[None], edges)
    runs = grade_intervals(grades, models, probability=0.5, direction=direction)
    run = runs[(runs.element == "Ag") & (runs.cutoff == 10.0)].iloc[0]
    assert run.from_m <= 146.6 <= run.to_m
    sine = np.sin(np.radians(60.0))
    assert run.vertical_from_m == pytest.approx(run.from_m * sine)
    assert run.vertical_to_m == pytest.approx(run.to_m * sine)
    assert f"({run.from_m * sine:.0f} to {run.to_m * sine:.0f} m vertical)" in run.statement
    # The hole and the vein's normal (sin 60, 0, cos 60) meet at 60 degrees to the plane.
    assert run.crossing_angle_deg == pytest.approx(60.0)
    assert run.true_thickness_m == pytest.approx(run.length_m * sine)


def _recorded_grade_fits(monkeypatch):
    """Every grade model the calculation fits: the holes it withheld and the holes it read."""

    from mining_pipeline.core.interpretation import evidence_sources

    seen = []
    original = evidence_sources.grade_evidence

    def recording(spec, holes, grid, **options):
        result = original(spec, holes, grid, **options)
        seen.append(
            (tuple(options["exclude_holes"]), {h for m in result.models.values() for h in m.holes})
        )
        return result

    monkeypatch.setattr(evidence_sources, "grade_evidence", recording)
    return seen


def _holdout_case(tmp_path, evidence, holdout):
    """A calculation context and shared evidence with the grade model as its only source."""

    from mining_pipeline.core.interpretation import evidence_sources
    from mining_pipeline.core.interpretation.target_model import SourceModel
    from mining_pipeline.core.interpretation.volume_stack import BeliefLayer
    from mining_pipeline.engine.workflows import drill_targeting

    spec = {
        "seed": 3,
        "grade_model": _settings(),
        "targets": {
            "realisations": 8,
            "belief_threshold": 0.5,
            "persistence_threshold": 0.5,
            "minimum_cells": 2,
            "sources": {
                "downhole": {
                    "groups": {},
                    "elements": {"Ag": {"threshold": 10.0, "width_log10": 0.25}},
                },
                "grade_model": {"reliability": 0.6, "fit_prior_count": 10},
            },
        },
        "holdout": holdout,
    }
    ctx = drill_targeting.Context(
        spec=spec,
        spec_dir=tmp_path,
        output=tmp_path,
        rng=np.random.default_rng(0),
        terrain=_terrain,
        grid=GRID,
    )
    empty = np.zeros(GRID.count)
    geology = SourceModel(
        "geology", [BeliefLayer("g", "geology", "volume", empty, empty)], np.ones(1), ["g"]
    )
    intervals = evidence_sources.outcome_intervals(
        evidence,
        {"sources": spec["targets"]["sources"], "calibration": {"outcome_sources": ["assay"]}},
    )
    cells = evidence_sources.interval_cells(
        evidence, intervals, GRID, terrain=_terrain, draws=2, rng=np.random.default_rng(1)
    )
    shared = drill_targeting.SharedEvidence(
        geology={"classes": np.zeros((1, GRID.count), dtype=np.int8)},
        geology_layer=geology,
        fixed=[],
        depth=np.ones(GRID.count),
        below=np.ones(GRID.count, dtype=bool),
        intervals=intervals,
        cells=cells,
    )
    return ctx, shared


def test_every_hold_out_fold_refits_the_grade_model_without_its_hole(monkeypatch, tmp_path):
    from mining_pipeline.engine.workflows import drill_holdout

    evidence = _evidence()
    seen = _recorded_grade_fits(monkeypatch)
    ctx, shared = _holdout_case(
        tmp_path, evidence, {"fold_realisations": 4, "position_draws": 2, "workers": 2}
    )
    table = drill_holdout.holdout_predictions(ctx, evidence, shared)
    assert sorted(table.hole_id.unique()) == sorted(HOLES)
    assert sorted(excluded for excluded, _ in seen) == [(hole,) for hole in sorted(HOLES)]
    for excluded, used in seen:
        assert not set(excluded) & used
        assert used == set(HOLES) - set(excluded)
    assert "reliability_grade_model" in table


@pytest.mark.parametrize("together", [False, True])
def test_blind_holes_are_predicted_without_themselves_or_all_together(
    monkeypatch, tmp_path, together
):
    import json

    from mining_pipeline.core.drilling.logged_holes import ClassRule
    from mining_pipeline.engine.workflows import drill_holdout

    blind = ["H2", "H3"]
    evidence = dataclasses.replace(
        _evidence(),
        classes=pd.DataFrame(columns=["hole_id", "from_m", "to_m", "class_index"]),
        rules=(ClassRule("granite", ("granite",)),),
    )
    seen = _recorded_grade_fits(monkeypatch)
    ctx, shared = _holdout_case(
        tmp_path,
        evidence,
        {
            "blind_holes": blind,
            "blind_together": together,
            "realisations": 4,
            "bin_m": 20.0,
            "position_draws": 2,
            "bootstrap_draws": 50,
        },
    )
    result = drill_holdout.blind_tests(ctx, evidence, shared)
    # Together, one model none of the blind holes shaped predicts them all, as if neither had
    # been drilled; otherwise each hole's model is shaped by every hole but itself.
    expected = [tuple(blind)] if together else [(hole,) for hole in blind]
    assert [excluded for excluded, _ in seen] == expected
    for excluded, used in seen:
        assert used == set(HOLES) - set(excluded)
    assert [scores["hole_id"] for scores in result["holes"]] == blind
    bins = pd.read_csv(tmp_path / "07_holdout" / "Blind_Test_Bins.csv")
    assert sorted(bins.hole_id.unique()) == blind
    summary = json.loads((tmp_path / "07_holdout" / "Blind_Test_Summary.json").read_text())
    assert summary["together"] is together and summary["blind_holes"] == blind
    measured = bins[np.isfinite(bins.observed_target)]
    assert summary["measured_bins"] == len(measured) > 0
    # Both blind holes cross the vein, so their measured bins hold mineralised and barren ones.
    assert summary["mineralised"] == int((measured.observed_target == 1).sum()) > 0
    assert summary["roc_auc"] is not None and summary["roc_auc_within_hole"] is not None


def test_designs_carry_metres_above_each_cutoff_and_programme_holes_their_intervals(tmp_path):
    from types import SimpleNamespace

    from mining_pipeline.core.drilling.contracts import TrajectorySearch
    from mining_pipeline.engine.workflows import drill_records, drill_targeting

    models, _ = fit_grade_models(_settings(), _evidence(), terrain=_terrain)
    grade = SimpleNamespace(models=models)
    ctx = drill_targeting.Context(
        spec={"seed": 5, "grade_model": _settings()},
        spec_dir=tmp_path,
        output=tmp_path,
        rng=np.random.default_rng(0),
    )
    search = TrajectorySearch(deviation_draws=8)
    design = {
        "design_id": "TV01-0001",
        "easting": 470.0,
        "northing": 425.0,
        "rl_m": GROUND,
        "azimuth_deg": 0.0,
        "dip_deg": -90.0,
        "planned_depth_m": 255.0,
    }
    bins, totals, intervals = drill_records.design_grades(
        grade, pd.DataFrame([design]), search, probability=0.5
    )
    assert bins.to_m.max() == 255.0
    assert (bins.design_id == "TV01-0001").all()
    metres = totals.set_index("design_id").loc["TV01-0001"]
    assert 20.0 < metres["grade_Ag_m_above_10"] < 70.0
    assert metres["grade_Ag_m_above_30"] < metres["grade_Ag_m_above_10"]
    # Only the metres the assays inform can count above a cutoff; between these holes, all do.
    informed_length = (bins.to_m - bins.from_m)[bins.Ag_informed].sum()
    assert metres["grade_Ag_informed_m"] == pytest.approx(informed_length) == 255.0
    assert metres["grade_Ag_m_above_10"] <= metres["grade_Ag_informed_m"]
    # Every ranked option carries its own intervals; a vertical hole's depths are vertical.
    option = intervals[(intervals.design_id == "TV01-0001") & (intervals.cutoff == 10.0)]
    assert len(option) == 1
    assert option.iloc[0].from_m <= 98.0 <= option.iloc[0].to_m
    assert option.iloc[0].vertical_from_m == pytest.approx(option.iloc[0].from_m)
    row = dict(design, drill_hole_id="ZDH-01", programme_rank=1)
    per_bin, runs = drill_records.programme_grades(ctx, grade, row, search, index=1)
    again, _ = drill_records.programme_grades(ctx, grade, row, search, index=1)
    assert per_bin.equals(again)
    assert (per_bin.drill_hole_id == "ZDH-01").all()
    above = runs[runs.cutoff == 10.0]
    assert len(above) == 1
    assert above.iloc[0].from_m <= 98.0 <= above.iloc[0].to_m


def test_a_logged_bin_outside_the_geological_model_is_counted_not_scored(monkeypatch, tmp_path):
    from mining_pipeline.core.drilling.logged_holes import ClassRule
    from mining_pipeline.engine.workflows import drill_holdout

    # Every hole is logged granite from top to bottom, but the model has no class below 850 m.
    logs = pd.DataFrame(
        [{"hole_id": hole, "from_m": 0.0, "to_m": 260.0, "class_index": 0} for hole in HOLES]
    )
    evidence = dataclasses.replace(
        _evidence(), classes=logs, rules=(ClassRule("granite", ("granite",)),)
    )
    ctx, shared = _holdout_case(
        tmp_path,
        evidence,
        {
            "blind_holes": ["H2"],
            "realisations": 4,
            "bin_m": 20.0,
            "position_draws": 2,
            "bootstrap_draws": 20,
        },
    )
    _, _, z = (axis.ravel() for axis in np.meshgrid(*GRID.centres(), indexing="ij"))
    classes = np.where(z < 850.0, -1, 0).astype(np.int8)[None, :]
    shared = dataclasses.replace(shared, geology={"classes": classes})
    result = drill_holdout.blind_tests(ctx, evidence, shared)
    (scores,) = result["holes"]
    assert scores["logged_bins_outside_model"] > 0
    # The bins the model does forecast are scored, and all of them read granite.
    assert scores["class_brier"] == pytest.approx(0.0)


def _interval_fit(limit=200.0, holes=HOLES, **sampling):
    """A model whose H2 composites were all screened below ``limit`` g/t."""

    evidence = _evidence(holes, censored_holes=("H2",), limit=limit)
    models, summary = fit_grade_models(_settings({**QUICK, **sampling}), evidence, terrain=_terrain)
    return models["Ag"], summary["Ag"]


def test_every_draw_of_a_censored_composite_lies_in_its_interval():
    model, summary = _interval_fit()
    bounds = model.score_bounds
    assert bounds is not None
    interval = bounds[:, 1] > bounds[:, 0]
    assert interval.sum() == summary["interval_composites"] == (model.hole == "H2").sum()
    assert len(model.draws) == 2 and model.components == 2 * QUICK["censored_draws"]
    # A withheld neighbour's composites are dropped and the screened ones redrawn without them.
    keep = model.hole != "H5"
    redrawn = model._latents(keep, ("H5",))
    for draw, latent in zip(model.draws, redrawn, strict=True):
        for rows in (draw.latent, latent):
            assert (rows[:, interval] >= bounds[interval, 0] - 1e-12).all()
            assert (rows[:, interval] <= bounds[interval, 1] + 1e-12).all()
            assert (rows[:, ~interval] == bounds[~interval, 0]).all()
    assert (model.scores[interval] >= bounds[interval, 0]).all()


def test_without_interval_composites_or_range_draws_the_prediction_is_simple_kriging():
    from mining_pipeline.core.geostatistics import krige

    models, summary = fit_grade_models(_settings({"range_draws": 0}), _evidence(), terrain=_terrain)
    model = models["Ag"]
    assert model.components == 1
    assert summary["Ag"]["sampling"]["censored"] == {"composites": 0}
    points = np.stack([_on_vein(470.0, 425.0), _on_vein(470.0, 425.0) + 15.0 * NORMAL])
    structured = dataclasses.replace(model.model, nugget=0.0)
    for withheld in ((), ("H2",)):
        keep = ~np.isin(model.hole, withheld)
        reference = krige(
            model.xyz[keep],
            model.scores[keep],
            points,
            structured,
            ordinary=False,
            mean=0.0,
            error_variance=model.error_variance[keep],
        )
        prediction = model.predict(points, exclude_holes=withheld)
        assert np.allclose(prediction.mean[0], reference.estimate, atol=1e-8)
        assert np.allclose(
            prediction.variance[0], reference.variance + model.model.nugget, atol=1e-8
        )
        mean, variance = prediction.mean[0], prediction.variance[0]
        described = model.describe(prediction)
        assert np.allclose(described["mean"], model.transform.expected(mean, variance))
        assert np.allclose(described["p90"], model.transform.quantile(0.9, mean, variance))
        assert np.allclose(
            described["p_above_10"], model.transform.exceedance(10.0, mean, variance)
        )
        assert np.allclose(described["kriging_variance"], variance)


def test_draws_repeat_under_the_specifications_seed():
    first, _ = _interval_fit()
    again, _ = _interval_fit()
    for one, other in zip(first.draws, again.draws, strict=True):
        assert one.model == other.model
        assert np.array_equal(one.latent, other.latent)
    keep = first.hole != "H5"
    pairs = zip(first._latents(keep, ("H5",)), again._latents(keep, ("H5",)), strict=True)
    assert all(np.array_equal(a, b) for a, b in pairs)
    evidence = _evidence(censored_holes=("H2",), limit=200.0)
    other, _ = fit_grade_models(_settings(QUICK), evidence, terrain=_terrain, seed=first.seed + 1)
    assert not np.array_equal(first.draws[0].latent, other["Ag"].draws[0].latent)


def test_a_withheld_hole_no_longer_shapes_the_draws_it_was_correlated_with():
    # H2 was screened with a limit far above the vein's grades, so its scores are open, and a
    # detected twin 3 m away is the only hole near it: kept, the twin pulls H2's vein scores
    # up; withheld, nothing does.
    holes = {
        "H2": HOLES["H2"],
        "twin": (HOLES["H2"][0] + 3.0, HOLES["H2"][1]),
        "far": (780.0, 300.0),
    }
    model, _ = _interval_fit(
        holes=holes,
        range_draws=0,
        censored_draws=32,
        censored_burn_in=150,
        censored_redraw_moves=150,
    )
    vein = (model.hole == "H2") & (np.abs((model.xyz - CENTRE) @ NORMAL) <= 8.0)
    (kept,) = (draw.latent for draw in model.draws)
    (without,) = model._latents(model.hole != "twin", ("twin",))
    assert kept[:, vein].mean() > 1.2
    assert abs(without[:, vein].mean()) < 0.7
    # The far hole is correlated with none of H2's composites, so withholding it leaves their
    # draws as they were.
    (same,) = model._latents(model.hole != "far", ("far",))
    assert same is kept


def test_the_summary_records_how_the_draws_were_made():
    import json

    _, summary = _interval_fit()
    sampling = summary["sampling"]
    assert sampling["settings"]["range_draws"] == QUICK["range_draws"]
    ranges = sampling["ranges"]
    assert ranges["draws"] == 2 and ranges["density_evaluations"] > 0
    assert set(ranges["ranges_m"]) == {"major", "semi_major", "minor"}
    assert {"p10", "median", "p90", "log_sd"} <= set(ranges["ranges_m"]["minor"])
    censored = sampling["censored"]
    assert censored["composites"] == summary["interval_composites"]
    assert censored["draws"] == 2 * QUICK["censored_draws"]
    assert 0.0 < censored["accepted_at_first_proposal"] <= 1.0
    assert censored["proposals_per_move"] >= 1.0
    assert {"minimum", "median"} <= set(censored["effective_sample_size"])
    assert ranges["weights"]["effective_sample_size"] <= ranges["draws"]
    json.dumps(summary, allow_nan=False)


def test_a_weighted_mixture_weighs_its_components():
    from scipy.stats import norm

    from mining_pipeline.core.drilling.grade_model import ScorePrediction

    prediction = ScorePrediction(
        np.array([[0.0, 1.0], [2.0, 1.0]]),
        np.array([[1.0, 0.5], [0.25, 0.5]]),
        np.array([0.8, 0.2]),
    )
    # Mean 0.4: the components' variance 0.85 plus their means' spread 0.64.
    assert prediction.score_variance == pytest.approx([1.49, 0.5])
    (low,) = prediction.quantiles([0.3])[:, 0]
    assert 0.8 * norm.cdf(low) + 0.2 * norm.cdf((low - 2.0) / 0.5) == pytest.approx(0.3, abs=1e-9)
    # Where the components agree, the first is the mixture.
    assert prediction.quantiles([0.3])[0, 1] == pytest.approx(1.0 + np.sqrt(0.5) * norm.ppf(0.3))
    assert prediction.average(lambda m, v: (m > 1.5).astype(float))[0] == pytest.approx(0.2)


def test_cells_the_screen_skips_are_never_informed_and_change_no_evidence():
    from mining_pipeline.core.interpretation.target_model import cell_centres

    model, _ = _interval_fit()
    centres = cell_centres(GRID)
    informed = model.informed(model.predict(centres))
    screened = model.could_inform(centres)
    assert informed.any() and (screened | ~informed).all()
    assert (model.reached(centres) | ~screened).all()
    spec = {
        "grade_model": _settings(QUICK),
        "targets": {"sources": {"grade_model": {"reliability": 0.6}}},
    }
    evidence = _evidence(censored_holes=("H2",), limit=200.0)
    below = np.ones(GRID.count, dtype=bool)
    quick = grade_evidence(spec, evidence, GRID, terrain=_terrain, below=below)
    full = grade_evidence(spec, evidence, GRID, terrain=_terrain, below=below, describe=True)
    assert np.allclose(quick.source.layer(0).target, full.source.layer(0).target)
    assert np.allclose(quick.source.layer(0).against, full.source.layer(0).against)


def test_a_cache_reuses_a_fit_only_when_nothing_it_depends_on_differs():
    from mining_pipeline.core.drilling.grade_cache import GradeFitCache

    cache = GradeFitCache()
    evidence, settings = _evidence(), _settings(QUICK)
    first = cache.fit(settings, evidence, terrain=_terrain, seed=3)
    again = cache.fit(settings, evidence, terrain=_terrain, seed=3)
    assert (cache.fitted, cache.reused) == (1, 1) and first.key == again.key
    assert first.models["Ag"] is not again.models["Ag"]
    direct, _ = fit_grade_models(settings, evidence, terrain=_terrain, seed=3)
    point = _on_vein(470.0, 425.0)[None]
    assert np.array_equal(again.models["Ag"].predict(point).mean, direct["Ag"].predict(point).mean)
    # A fold, a changed grade model, another seed or other composites each fit anew, and a
    # fold's fit never holds the hole it withholds.
    fold = cache.fit(settings, evidence, terrain=_terrain, exclude_holes=("H2",), seed=3)
    assert "H2" not in fold.models["Ag"].holes
    changed = cache.fit(_settings({**QUICK, "range_draws": 0}), evidence, terrain=_terrain, seed=3)
    reseeded = cache.fit(settings, evidence, terrain=_terrain, seed=4)
    other = cache.fit(settings, _evidence(seed=1), terrain=_terrain, seed=3)
    assert len({first.key, fold.key, changed.key, reseeded.key, other.key}) == 5
    assert cache.fitted == 5
    # What a caller keeps beside a fit is computed once.
    made = []
    assert fold.product("x", lambda: made.append(1) or np.ones(3)).sum() == 3
    assert fold.product("x", lambda: made.append(1) or np.zeros(3)).sum() == 3
    assert made == [1]


def test_a_cache_holds_no_more_than_its_bound():
    from mining_pipeline.core.drilling.grade_cache import GradeFitCache

    cache = GradeFitCache(limit_bytes=1)
    evidence, settings = _evidence(), _settings(QUICK)
    for hole in ("H1", "H2", "H3"):
        fold = cache.fit(settings, evidence, terrain=_terrain, exclude_holes=(hole,), seed=3)
        # A fit larger than the bound is handed over but not kept, not even as the last one.
        assert cache._entries == {} and fold.models
    assert fold.product("x", lambda: np.ones(3)).sum() == 3
    cache.fit(settings, evidence, terrain=_terrain, exclude_holes=("H1",), seed=3)
    assert (cache.fitted, cache.reused, cache.dropped, cache.declined) == (4, 0, 0, 4)
    assert cache.held_bytes == cache.peak_bytes == 0


def test_a_cache_counts_every_array_and_table_a_fit_and_its_later_products_retain():
    """A table was counted by its column pointers and the bound was checked only after a fit
    or product was kept (REP-05); what is kept now never takes the cache past its bound."""

    from mining_pipeline.core.datasets.shared_results import retained_bytes
    from mining_pipeline.core.drilling.grade_cache import GradeFitCache

    evidence, settings = _evidence(), _settings(QUICK)
    alone = GradeFitCache()
    alone.fit(settings, evidence, terrain=_terrain, seed=3)
    (entry,) = alone._entries.values()
    fit_bytes = retained_bytes((entry.models, entry.summary))
    assert alone.held_bytes == entry.size == fit_bytes
    hole_names = sum(len(m.hole) * 8 for m in entry.models.values())
    assert fit_bytes > hole_names + sum(m.xyz.nbytes for m in entry.models.values())

    cache = GradeFitCache(limit_bytes=fit_bytes + 1000)
    fit = cache.fit(settings, evidence, terrain=_terrain, seed=3)
    table = pd.DataFrame({"hole": ["H1" * 40] * 4})
    fit.product("table", lambda: table)
    assert cache.held_bytes == fit_bytes + table.memory_usage(deep=True).sum() <= cache.limit_bytes
    # A later product that would take the fit past the bound is handed over but not kept, and
    # the fit stays.
    made = []
    big = fit.product("big", lambda: made.append(1) or np.zeros(200))
    assert big.size == 200 and fit.product("big", lambda: made.append(1) or np.zeros(200)).size
    assert made == [1, 1] and cache.declined == 2 and len(cache._entries) == 1
    # Another fit pushes this one out, its products with it.
    cache.fit(settings, evidence, terrain=_terrain, exclude_holes=("H2",), seed=3)
    assert cache.dropped == 1 and cache.held_bytes <= cache.peak_bytes <= cache.limit_bytes


def test_a_caller_held_after_its_miss_takes_the_fit_and_product_another_made_meanwhile(
    monkeypatch,
):
    """Held between its miss and its claim, a caller fitted again what the other had just kept,
    and made a kept product again (the review of 31c3a68f, REP-03)."""

    from mining_pipeline.core.drilling import grade_cache
    from tests.helpers.shared_results import paused_on_entry

    fitted = []
    original = grade_cache.fit_composites

    def counted(*args, **kwargs):
        fitted.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(grade_cache, "fit_composites", counted)
    cache = grade_cache.GradeFitCache()
    evidence, settings = _evidence(), _settings(QUICK)
    one, two = paused_on_entry(lambda: cache.fit(settings, evidence, terrain=_terrain, seed=3))
    assert len(fitted) == 1 and (cache.fitted, cache.reused) == (1, 1) and one.key == two.key
    assert np.array_equal(one.models["Ag"].scores, two.models["Ag"].scores)
    made = []
    left, right = paused_on_entry(lambda: one.product("grid", lambda: made.append(1) or np.ones(3)))
    assert made == [1] and np.array_equal(left, right)


def test_no_caller_can_make_a_kept_fit_writable_again():
    """Setting an owning array of a handed model writable again and moving it by 30 m moved the
    next caller's composites (the review of 31c3a68f, REP-04)."""

    from mining_pipeline.core.drilling.grade_cache import GradeFitCache

    cache = GradeFitCache()
    evidence, settings = _evidence(), _settings(QUICK)
    first = cache.fit(settings, evidence, terrain=_terrain, seed=3)
    model = first.models["Ag"]
    expected = model.xyz.copy()
    arrays = [model.xyz, model.scores, model.error_variance, model.transform.values]
    arrays += [array for draw in model.draws for array in (draw.latent, draw.structure)]
    for array in arrays:
        owner = array
        while isinstance(owner, np.ndarray):
            with pytest.raises(ValueError, match="WRITEABLE"):
                owner.setflags(write=True)
            owner = owner.base
        assert isinstance(owner, bytes)
    model.hole[0] = "moved"

    again = cache.fit(settings, evidence, terrain=_terrain, seed=3)

    assert np.array_equal(again.models["Ag"].xyz, expected)
    assert again.models["Ag"].hole[0] != "moved"


def test_a_kept_fit_cannot_be_changed_by_one_caller_for_the_next():
    """A caller that wrote into a fit's arrays changed every later caller's model (REP-04)."""

    from mining_pipeline.core.drilling.grade_cache import GradeFitCache

    cache = GradeFitCache()
    evidence, settings = _evidence(), _settings(QUICK)
    first = cache.fit(settings, evidence, terrain=_terrain, seed=3)
    point = _on_vein(470.0, 425.0)[None]
    expected = first.models["Ag"].predict(point).mean.copy()
    with pytest.raises(ValueError, match="read-only"):
        first.models["Ag"].scores[0] = 99.0
    with pytest.raises(ValueError, match="read-only"):
        first.models["Ag"].xyz[0, 0] += 1.0
    first.summary.clear()
    first.models["Ag"].variograms["changed"] = 1
    kept = first.product("table", lambda: pd.DataFrame({"x": np.arange(3.0)}))
    kept.loc[0, "x"] = 99.0
    array = first.product("array", lambda: np.arange(3.0))
    with pytest.raises(ValueError, match="read-only"):
        array[0] = 99.0

    again = cache.fit(settings, evidence, terrain=_terrain, seed=3)

    assert again.summary and "changed" not in again.models["Ag"].variograms
    assert np.array_equal(again.models["Ag"].predict(point).mean, expected)
    assert again.product("table", _never_made)["x"].tolist() == [0.0, 1.0, 2.0]


def _never_made():
    raise AssertionError("a kept product was made again")


def test_callers_asking_for_one_fit_at_once_fit_it_once(monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from mining_pipeline.core.drilling import grade_cache

    fitted, start = [], threading.Barrier(3)
    original = grade_cache.fit_composites

    def counted(*args, **kwargs):
        fitted.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(grade_cache, "fit_composites", counted)
    cache = grade_cache.GradeFitCache()
    evidence, settings = _evidence(), _settings(QUICK)

    def ask(_):
        start.wait(timeout=30)
        return cache.fit(settings, evidence, terrain=_terrain, seed=3)

    with ThreadPoolExecutor(max_workers=3) as pool:
        fits = list(pool.map(ask, range(3)))

    serial = grade_cache.GradeFitCache().fit(settings, evidence, terrain=_terrain, seed=3)
    point = _on_vein(470.0, 425.0)[None]
    assert len(fitted) == 2 and (cache.fitted, cache.reused) == (1, 2)
    for fit in fits:
        assert fit.key == serial.key
        assert np.array_equal(
            fit.models["Ag"].predict(point).mean, serial.models["Ag"].predict(point).mean
        )


def test_sensitivity_variants_reuse_the_grade_fit_unless_they_change_it(tmp_path):
    from mining_pipeline.engine.workflows import drill_targeting

    evidence = _evidence()
    ctx, shared = _holdout_case(tmp_path, evidence, {"fold_realisations": 4, "position_draws": 2})

    def fold(context):
        return drill_targeting.target_model(
            context,
            evidence,
            shared,
            rng=np.random.default_rng(1),
            exclude_holes=("H3",),
            realisations=4,
            write=False,
        )["grade"]

    first = fold(ctx)
    targets = {**ctx.spec["targets"], "belief_threshold": 0.3}
    second = fold(dataclasses.replace(ctx, spec={**ctx.spec, "targets": targets}))
    assert (ctx.grade_fits.fitted, ctx.grade_fits.reused) == (1, 1)
    assert np.array_equal(first.source.layer(0).target, second.source.layer(0).target)
    assert np.array_equal(first.support, second.support)
    regraded = {**ctx.spec, "grade_model": _settings({**QUICK, "range_draws": 0})}
    fold(dataclasses.replace(ctx, spec=regraded))
    assert ctx.grade_fits.fitted == 2
