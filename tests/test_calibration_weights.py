import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.interpretation.calibration_weights import (
    DEFAULT_METHOD,
    METHODS,
    Dependence,
    calibration_design,
    calibration_method,
    hole_lift_components,
    outcome_dependence,
)
from mining_pipeline.core.interpretation.source_calibration import (
    fit_absence_reliability,
    fit_reliability,
)


def _intervals(outcomes: dict[str, list[int]], length: float = 4.0) -> pd.DataFrame:
    rows = []
    for hole, values in outcomes.items():
        for k, value in enumerate(values):
            rows.append((hole, k * length, (k + 1) * length, bool(value)))
    return pd.DataFrame(rows, columns=["hole_id", "from_m", "to_m", "mineralised"])


def _markov_holes(holes: int, length: int, rate: float, share: float, seed: int) -> pd.DataFrame:
    """Holes whose outcome changes state down the hole as a two-state Markov chain, the
    mineralised state held ``share`` of the time and left at ``rate`` changes per metre, every
    hole alike: an exponential indicator correlation of practical range ``3 / rate``."""

    rng = np.random.default_rng(seed)
    step = 4.0
    leave = 1.0 - np.exp(-rate * step)
    outcomes = {}
    for hole in range(holes):
        state = rng.random() < share
        values = []
        for _ in range(length):
            values.append(int(state))
            # The chain leaves each state in proportion to the other's share, so it holds the
            # mineralised state ``share`` of the time.
            if rng.random() < leave * ((1.0 - share) if state else share):
                state = not state
        outcomes[f"H{hole:03d}"] = values
    return _intervals(outcomes, step)


def test_the_default_method_counts_every_interval_once_and_changes_no_fit():
    rng = np.random.default_rng(3)
    table = _intervals({f"H{k}": list(rng.random(25) < 0.2) for k in range(6)})
    support = rng.random(len(table)) * (rng.random(len(table)) < 0.4)
    mineralised = table.mineralised.to_numpy()
    design = calibration_design(DEFAULT_METHOD, table)
    assert DEFAULT_METHOD == "composites" and calibration_method({}) == DEFAULT_METHOD
    for prior in (0.0, 20.0):
        alone = fit_reliability("s", support, mineralised, declared=0.4, prior_count=prior)
        counted = fit_reliability(
            "s", support, mineralised, declared=0.4, prior_count=prior, design=design
        )
        # Bit for bit the fit it has always been.
        assert (counted.fitted, counted.precision, counted.lift, counted.base_rate) == (
            alone.fitted, alone.precision, alone.lift, alone.base_rate
        )  # fmt: skip
        assert (counted.support, counted.prior_count) == (alone.support, alone.prior_count)
        record = counted.as_record()
        assert record["method"] == "composites" and record["unit"] == "intervals"
        assert record["holes"] == 6 and record["effective_intervals"] == len(table)
        assert record["intraclass_correlation"] is None
    against = 1.0 - support
    alone_absence = fit_absence_reliability("s", against, mineralised, declared=0.2, prior_count=20)
    counted_absence = fit_absence_reliability(
        "s", against, mineralised, declared=0.2, prior_count=20, design=design
    )
    assert counted_absence.fitted == alone_absence.fitted
    assert counted_absence.miss_rate == alone_absence.miss_rate


def test_an_unknown_method_is_refused():
    assert calibration_method({"calibration": {"method": "effective"}}) == "effective"
    with pytest.raises(ValueError, match="calibration.method"):
        calibration_method({"calibration": {"method": "declustered"}})
    with pytest.raises(ValueError, match="calibration method"):
        calibration_design("declustered", _intervals({"A": [0, 1]}))


def test_counting_holes_weighs_every_hole_once_and_states_the_prior_in_holes():
    # A long barren hole the source supports throughout, and a short one mineralised in half.
    table = _intervals({"long": [0] * 30, "short": [1, 1, 0, 0]})
    support = np.r_[np.ones(30), np.zeros(4)]
    design = calibration_design("holes", table)
    fit = fit_reliability(
        "s", support, table.mineralised.to_numpy(), declared=0.5, prior_count=17, design=design
    )
    # The base rate is the mean of the holes' shares, not the share of the intervals.
    assert fit.base_rate == pytest.approx((0.0 + 0.5) / 2)
    # The long hole's support counts as one hole, not thirty intervals.
    assert fit.support == pytest.approx(1.0) and fit.mineralised_support == 0.0
    # Seventeen intervals are one hole where a hole averages seventeen.
    assert fit.prior_count == pytest.approx(1.0)
    record = fit.as_record()
    assert record["unit"] == "holes" and record["effective_intervals"] == pytest.approx(2.0)


def test_an_exchangeable_correlation_gives_kish_s_design_effect():
    for rho in (0.0, 0.2, 1.0):
        dependence = Dependence(rho, 0.0, None, 4.0, "anova", 10, 100)
        for count in (1, 7, 48):
            assert dependence.effective_count(count) == pytest.approx(
                count / (1.0 + (count - 1) * rho)
            )


def test_too_few_pairs_for_a_variogram_leave_the_intraclass_correlation():
    # Holes of two intervals: no lag reaches thirty pairs within a hole.
    constant = _intervals({f"H{k}": [k % 2] * 2 for k in range(8)})
    found = outcome_dependence(
        constant.hole_id, constant.from_m, constant.to_m, constant.mineralised
    )
    assert found.estimator == "anova" and found.intraclass == pytest.approx(1.0)
    assert found.effective_count(2) == pytest.approx(1.0)
    # Every hole half mineralised: the holes share nothing, whatever their length.
    mixed = _intervals({f"H{k}": [0, 1] for k in range(8)})
    found = outcome_dependence(mixed.hole_id, mixed.from_m, mixed.to_m, mixed.mineralised)
    assert found.intraclass == 0.0
    # One hole, or no variation at all, measures nothing.
    for table in (_intervals({"A": [0, 1, 0, 1]}), _intervals({"A": [0, 0], "B": [0, 0]})):
        none = outcome_dependence(table.hole_id, table.from_m, table.to_m, table.mineralised)
        assert none.estimator == "none" and none.effective_count(5) == pytest.approx(5.0)


def test_the_variogram_along_holes_measures_a_known_range_and_no_shared_part():
    # A practical range of 30 m, no hole more mineralised than another on average.
    table = _markov_holes(holes=80, length=60, rate=0.1, share=0.3, seed=11)
    found = outcome_dependence(table.hole_id, table.from_m, table.to_m, table.mineralised)
    assert found.estimator == "variogram"
    assert found.range_m == pytest.approx(30.0, rel=0.35)
    assert found.intraclass < 0.1
    # Neighbours are worth less than independent intervals, a long hole more than a short one.
    assert 1.0 < found.effective_count(20) < 20.0
    assert found.effective_count(60) > found.effective_count(20)


def test_effective_weights_divide_each_hole_by_its_design_effect():
    table = _markov_holes(holes=40, length=30, rate=0.1, share=0.3, seed=5)
    design = calibration_design("effective", table)
    assert design.dependence is not None and design.unit == "effective intervals"
    weights, rho = design.weights(np.ones(len(table)), table.mineralised.to_numpy())
    assert rho == design.dependence.intraclass
    # Equally spaced intervals: a hole of thirty is worth the effective count of thirty.
    expected = design.dependence.effective_count(30) / 30
    assert weights == pytest.approx(np.full(len(table), expected))
    # The prior is what one hole of that many adjacent intervals is worth.
    assert design.prior(20.0) == pytest.approx(design.dependence.effective_count(20.0))


def test_a_smaller_effective_count_widens_the_interval_without_moving_the_fit_by_itself():
    # Twelve alike holes, each with the same pattern: the source supports four intervals, two
    # of them mineralised, and the hole holds two more mineralised among twenty. Every method
    # then measures the same precision and base rate, and with the prior placed at that
    # precision every method fits the same reliability.
    pattern_outcome = [1, 1, 0, 0] + [1, 1] + [0] * 14
    pattern_support = [1.0] * 4 + [0.0] * 16
    table = _intervals({f"H{k:02d}": pattern_outcome for k in range(12)})
    support = np.tile(pattern_support, 12)
    mineralised = table.mineralised.to_numpy()
    base = 4 / 20
    declared = (0.5 - base) / (1 - base)
    fits = {}
    for method in METHODS:
        design = calibration_design(method, table)
        fits[method] = fit_reliability(
            "s", support, mineralised, declared=declared, prior_count=20, design=design
        )
        assert fits[method].fitted == pytest.approx(declared)
    widths = {
        method: fit.counting.interval[1] - fit.counting.interval[0]
        for method, fit in fits.items()
        if fit.counting.interval is not None
    }
    assert set(widths) == set(METHODS)
    assert widths["holes"] > widths["composites"]
    assert widths["effective"] >= widths["composites"]
    assert widths["hierarchical"] >= widths["composites"]


def test_partial_pooling_follows_how_far_holes_differ():
    # The source supports ten intervals of each of twenty holes. Alike holes: the hit rate under
    # the source is the same everywhere, so the holes share nothing beyond it.
    rng = np.random.default_rng(7)
    alike = _intervals({f"H{k:02d}": list(rng.random(10) < 0.3) for k in range(20)})
    support = np.ones(len(alike))
    design = calibration_design("hierarchical", alike)
    _, rho = design.weights(support, alike.mineralised.to_numpy())
    assert rho is not None and rho < 0.1
    # All-or-nothing holes: a hole's intervals are one observation between them.
    split = _intervals({f"H{k:02d}": [k % 3 == 0] * 10 for k in range(20)})
    design = calibration_design("hierarchical", split)
    weights, rho = design.weights(support, split.mineralised.to_numpy())
    assert rho is not None and rho > 0.9
    assert weights.sum() == pytest.approx(20.0, rel=0.1)
    fit = fit_reliability(
        "s", support, split.mineralised.to_numpy(), declared=0.3, prior_count=10, design=design
    )
    assert fit.counting.intraclass_correlation == rho
    assert fit.prior_count == pytest.approx(10.0 / (1.0 + 9.0 * rho))


def test_the_lift_is_taken_apart_into_which_holes_and_where_within_them():
    table = _intervals({"A": [1, 1, 0, 0], "B": [0, 0, 0, 0], "C": [1, 0, 0, 0]})
    index = calibration_design("composites", table).hole_index
    mineralised = table.mineralised.to_numpy()
    # Supporting every interval of the holes holding mineralisation tells holes apart only.
    holes_only = np.array([1, 1, 1, 1, 0, 0, 0, 0, 1, 1, 1, 1], float)
    between, within = hole_lift_components(holes_only, mineralised, index)
    assert between is not None and between > 0 and within == pytest.approx(0.0)
    # Supporting exactly the mineralised intervals finds them within each hole as well.
    exact = mineralised.astype(float)
    between, within = hole_lift_components(exact, mineralised, index)
    assert within == pytest.approx(1.0)
    assert hole_lift_components(np.zeros(0), np.zeros(0, bool), np.zeros(0, int)) == (None, None)


def test_an_absence_fit_counts_its_intervals_as_the_presence_fit_does():
    table = _intervals({f"H{k}": [1, 0, 0, 0, 0, 0] for k in range(5)})
    against = np.tile([0.0, 1.0, 1.0, 1.0, 0.0, 0.0], 5)
    mineralised = table.mineralised.to_numpy()
    design = calibration_design("holes", table)
    fit = fit_absence_reliability(
        "ip", against, mineralised, declared=0.2, prior_count=6, design=design
    )
    assert fit.counting.method == "holes" and fit.prior_count == pytest.approx(1.0)
    assert fit.against == pytest.approx(5 * 3 / 6)
    interval = fit.counting.interval
    assert interval is not None and interval[0] <= fit.fitted <= interval[1]


@pytest.mark.parametrize("method", METHODS)
def test_a_withheld_hole_shapes_no_fit_whatever_the_method(method):
    import dataclasses

    from mining_pipeline.core.interpretation.evidence_sources import calibrated_sources
    from mining_pipeline.core.interpretation.target_model import SourceModel
    from mining_pipeline.core.interpretation.volume_stack import BeliefLayer

    rng = np.random.default_rng(19)
    table = _markov_holes(holes=24, length=40, rate=0.1, share=0.25, seed=2)
    cells = np.repeat(np.arange(len(table))[:, None], 2, axis=1)
    target = np.where(rng.random(len(table)) < 0.4, 0.4, 0.0)
    layer = BeliefLayer("a", "ip", "volume", target, np.where(target > 0, 0.0, 0.4))
    source = SourceModel("ip", [layer], np.ones(1), ["a"])
    spec = {"ip": {"reliability": 0.4, "fit_prior_count": 20}}

    def fitted(intervals):
        _, fits, absences = calibrated_sources(
            [source], spec, intervals, cells, exclude_holes=["H003"], method=method
        )
        return [dataclasses.asdict(fit) for fit in [*fits, *absences]]

    kept = fitted(table)
    # Whatever the withheld hole logged, and however it was sampled, the fits do not move: its
    # outcomes enter neither the base rate, nor the precision, nor what the method measures
    # to count the intervals.
    changed = table.copy()
    withheld = changed.hole_id == "H003"
    changed.loc[withheld, "mineralised"] = ~changed.loc[withheld, "mineralised"]
    changed.loc[withheld, "to_m"] = changed.loc[withheld, "from_m"] + 1.0
    assert fitted(changed) == kept
    # The fold's fit is the fit of the holes it keeps alone.
    alone = table[~withheld].reset_index(drop=True)
    _, fits, _ = calibrated_sources(
        [source], spec, alone, cells[~withheld.to_numpy()], method=method
    )
    assert dataclasses.asdict(fits[0]) == kept[0]


def test_hierarchical_is_the_default_exactly_where_holes_share_nothing():
    from mining_pipeline.core.interpretation.calibration_weights import _beta_binomial_correlation

    # Ten alike holes with fractional support: every hole's hit rates, under the source and
    # overall, are the same, so they spread less than chance would and the beta-binomial's
    # maximum lies on its boundary, the binomial.
    table = _intervals({f"H{k}": [1, 0, 1, 0, 0, 0, 1, 0] for k in range(10)})
    support = np.tile([0.3, 0.7, 1.0, 0.0, 0.5, 0.2, 0.05, 0.9], 10)
    mineralised = table.mineralised.to_numpy()
    sizes = np.full(10, 2.5)
    assert _beta_binomial_correlation(sizes, sizes * 0.4)[1] == 0.0
    default = calibration_design("composites", table)
    pooled = calibration_design("hierarchical", table)
    weights, rho = pooled.weights(support, mineralised)
    assert rho == 0.0 and (weights == 1.0).all()
    assert pooled.prior(20.0, rho) == 20.0
    for prior in (0.0, 20.0):
        alone = fit_reliability("s", support, mineralised, declared=0.4, prior_count=prior)
        counted = fit_reliability(
            "s", support, mineralised, declared=0.4, prior_count=prior, design=pooled
        )
        # Weights, base rate, prior conversion and interval: bit for bit the default.
        assert (counted.fitted, counted.precision, counted.lift, counted.base_rate) == (
            alone.fitted, alone.precision, alone.lift, alone.base_rate
        )  # fmt: skip
        assert (counted.support, counted.mineralised_support, counted.prior_count) == (
            alone.support, alone.mineralised_support, alone.prior_count
        )  # fmt: skip
        reference = fit_reliability(
            "s", support, mineralised, declared=0.4, prior_count=prior, design=default
        )
        assert counted.counting.interval == reference.counting.interval
        assert counted.counting.intraclass_correlation == 0.0
        assert counted.counting.effective_intervals == len(table)
    against = 1.0 - support
    absent = fit_absence_reliability("s", against, mineralised, declared=0.2, prior_count=20)
    pooled_absent = fit_absence_reliability(
        "s", against, mineralised, declared=0.2, prior_count=20, design=pooled
    )
    assert (pooled_absent.fitted, pooled_absent.miss_rate) == (absent.fitted, absent.miss_rate)
    # Holes that differ more than chance would are clustered: the correlation is positive.
    _, clustered = _beta_binomial_correlation(np.full(6, 5.0), np.array([0, 5, 0, 5, 0, 5.0]))
    assert clustered is not None and clustered > 0.5


def test_every_fit_records_what_its_value_rests_on():
    from mining_pipeline.engine.workflows.drill_targeting import _fit_note

    table = _markov_holes(holes=16, length=40, rate=0.1, share=0.1, seed=4)
    mineralised = table.mineralised.to_numpy()
    design = calibration_design(DEFAULT_METHOD, table)
    # Almost no support, as IP had at the Zuun hold-out: the fit is its declared prior.
    faint = np.zeros(len(table))
    faint[:40:4] = 0.02
    fit = fit_reliability("ip", faint, mineralised, declared=0.6, prior_count=20, design=design)
    record = fit.as_record()
    assert record["prior_share"] > 0.99 and record["validation"] == "largely unvalidated"
    assert record["prior_share"] + record["data_share"] == pytest.approx(1.0)
    # Largely unvalidated is not lowered for that: the fit stays at its declared value.
    assert fit.fitted == pytest.approx(0.6, abs=0.01)
    assert record["supporting_holes"] == 1 and record["holes"] == 16
    note = _fit_note(fit)
    assert "largely unvalidated" in note and "99 % of it the declared prior" in note
    # The default still counts every interval once, and records what they are worth under the
    # outcome's measured dependence beside it.
    assert record["effective_intervals"] == len(table)
    assert record["outcome_dependence"]["estimator"] == "variogram"
    assert 0 < record["effective_sample"] < len(table)
    assert 0 < record["effective_support"] < fit.support
    # Support throughout: the drilling outweighs the prior.
    strong = fit_reliability(
        "s", np.ones(len(table)), mineralised, declared=0.3, prior_count=20, design=design
    )
    assert strong.as_record()["validation"] == "mostly measured"
    assert strong.as_record()["mineralised_supporting_holes"] == len(
        set(table.hole_id[table.mineralised])
    )
    # No support: unmeasured, the declared value standing whole.
    none = fit_reliability(
        "s", np.zeros(len(table)), mineralised, declared=0.3, prior_count=20, design=design
    )
    assert none.as_record()["validation"] == "unmeasured" and none.fitted == 0.3
    assert none.as_record()["prior_share"] == 1.0 and none.as_record()["data_share"] == 0.0
    assert "stands, unvalidated" in _fit_note(none)


def test_the_hold_out_records_each_fit_s_prior_share_and_held_out_discrimination():
    from mining_pipeline.engine.workflows.drill_holdout import fold_reliabilities

    table = pd.DataFrame(
        {
            "hole_id": ["A", "A", "B", "B"],
            "reliability_ip": [0.59, 0.59, 0.6, 0.6],
            "prior_share_ip": [0.99, 0.99, 0.98, 0.98],
        }
    )
    skill = {
        "confidence": 0.9,
        "sources": [
            {
                "source": "ip",
                "intervals": 4,
                "mineralised": 1,
                "holes": 2,
                "target_mass": {
                    "intervals_with_evidence": 2,
                    "mineralised_with_evidence": 1,
                    "roc_auc_pooled": 0.5,
                    "roc_auc_pooled_interval": [0.4, 0.6],
                    "roc_auc_within_hole": 0.48,
                    "holes_with_both_classes": 1,
                },
            }
        ],
    }
    (record,) = fold_reliabilities(table, {"ip": {"reliability": 0.6}}, skill=skill)
    assert (record["prior_share_min"], record["prior_share_max"]) == (0.98, 0.99)
    held = record["held_out_discrimination"]
    assert held["roc_auc_pooled"] == 0.5 and held["roc_auc_within_hole"] == 0.48
    assert held["holes"] == 2 and held["confidence"] == 0.9
    (bare,) = fold_reliabilities(table.drop(columns="prior_share_ip"), {"ip": {"reliability": 0.6}})
    assert "prior_share_min" not in bare and "held_out_discrimination" not in bare
