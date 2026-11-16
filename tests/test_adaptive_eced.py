"""ECED, the policy that drills one hole after another: its score against EC2 and the paper's
analysis, its plans against brute force and exhaustive expectimax, re-weighting, determinism,
budget, stopping, and that a plan without it is unchanged."""

import itertools
import math
from functools import cache

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.drilling.adaptive_eced import (
    Regions,
    Scorer,
    mode_log_likelihoods,
    run_eced,
    valued,
)
from mining_pipeline.core.drilling.adaptive_plan import (
    AdaptiveSettings,
    Candidate,
    InformationReward,
    ValueReward,
    plan_programme,
    result_weights,
    searched,
)
from mining_pipeline.core.drilling.information import LoggingChannel, log_likelihoods
from mining_pipeline.core.economics.deposit_value import Decision


def _hole(name, codes, *, at, length=100.0, widths=None):
    """A design whose predicted log in each realisation is ``codes`` (one per realisation, or
    per realisation and bin), standing ``at`` metres east, so holes 100 m apart are apart."""

    codes = np.asarray(codes)
    codes = codes[:, None] if codes.ndim == 1 else codes
    widths = np.zeros(len(codes)) if widths is None else np.asarray(widths, dtype=float)
    path = np.column_stack([np.full(5, at), np.zeros(5), -np.arange(5.0) * 10.0])
    return Candidate(
        design_id=name,
        outcome=codes.astype(np.int16),
        width_m=widths,
        hit=widths >= 10.0,
        path=path,
        length_m=length,
        row={"region_id": "TV01", "easting": at, "northing": 0.0},
    )


def _search(holes, weights, reward, channel, classes, **settings):
    names = tuple(f"c{k}" for k in range(classes - 1)) + ("outside model",)
    return searched(
        holes,
        weights,
        reward,
        channel=channel,
        class_names=names,
        bin_m=10.0,
        settings=AdaptiveSettings(policy="eced", **settings),
        seed=(3, 91),
        minimum_separation_m=50.0,
    )


def _regions(reward) -> Regions:
    index, names = reward.regions()
    return Regions(np.asarray(index), tuple(names))


def _edges(weights, region):
    return [
        (r, q) for r, q in itertools.combinations(range(len(weights)), 2) if region[r] != region[q]
    ]


def _ec2(weights, region, predicted):
    """EC2's expected weight cut by a test without reading error (Golovin, Krause and Ray
    2010), by enumerating its outcomes and the pairs."""

    total = 0.0
    for y in np.unique(predicted):
        consistent = predicted == y
        cut = sum(
            weights[r] * weights[q]
            for r, q in _edges(weights, region)
            if not (consistent[r] and consistent[q])
        )
        total += weights[consistent].sum() * cut
    return total


def test_without_reading_error_the_score_is_ec2_s_expected_weight_cut():
    rng = np.random.default_rng(1)
    for _ in range(20):
        count = 7
        region = rng.integers(0, 3, count)
        weights = rng.dirichlet(np.ones(count))
        predicted = rng.integers(0, 3, count) * 2
        hole = _hole("H", predicted, at=0.0)
        regions = Regions(region, ("a", "b", "c"))
        scorer = Scorer(LoggingChannel(), 4, regions, weights, relative=False)
        found = scorer.scores(hole, weights[None, :], np.zeros((1, 1), int), np.zeros((1, 2, 1)))
        assert math.exp(found[0]) == pytest.approx(_ec2(weights, region, predicted), rel=1e-12)


def test_the_most_likely_log_is_each_bin_s_most_likely_reading():
    channel = LoggingChannel(0.3, 0.4, 0.2)
    classes = 3
    patterns = np.array([[0, 3], [5, 2], [1, 1]])
    readings = np.array(list(itertools.product(range(2 * classes), repeat=2)))
    brute = log_likelihoods(readings, patterns, channel, classes).max(axis=0)
    found = mode_log_likelihoods(patterns, channel, classes)
    np.testing.assert_allclose(found, brute, rtol=1e-12)


def _identity_case(epsilon: float, region, predicted):
    """The published score of a single-bin test of two classes read with error ``epsilon``,
    its expectation taken exactly: each realisation drawn four times, once misread."""

    count = len(region)
    weights = np.full(count, 1.0 / count)
    regions = Regions(np.asarray(region), tuple(f"r{k}" for k in range(max(region) + 1)))
    hole = _hole("H", np.asarray(predicted) * 2, at=0.0)
    draws = np.repeat(np.arange(count), 4)[None, :]
    numbers = np.tile([0.1, 0.4, 0.6, 0.9], count)
    uniform = np.stack([numbers, np.full_like(numbers, 0.5)])[None, :, :]
    noisy = LoggingChannel(epsilon, 1.0, 0.0)
    paper = Scorer(noisy, 2, regions, weights, relative=False)
    relative = Scorer(noisy, 2, regions, weights, relative=True)
    exact = Scorer(LoggingChannel(), 2, regions, weights, relative=False)
    found = [
        math.exp(scorer.scores(hole, weights[None, :], draws, uniform)[0])
        for scorer in (paper, relative, exact)
    ]
    mass = np.bincount(region, weights=weights)
    edges = 0.5 * (1.0 - (mass**2).sum())
    return (*found, edges)


@pytest.mark.parametrize(
    ("region", "predicted"),
    [
        ([0, 0, 1, 1, 2, 2], [0, 1, 0, 1, 1, 1]),
        ([0, 1, 1, 0, 1, 1], [1, 1, 0, 0, 0, 1]),
        ([0, 0, 0, 1, 1, 1], [0, 0, 0, 1, 1, 1]),
    ],
)
def test_with_reading_error_the_score_is_ec2_s_scaled_as_the_paper_s_analysis_states(
    region, predicted
):
    # Chen, Hassani and Krause (2017), supplement, section on bounding the gain against ECED:
    # on binary tests of one error rate e, the score less the offset of a test that tells
    # nothing, W e (1 - p²) with p = e / (1 - e), is ((1 - 2e) / (1 - e))² times EC2's score at
    # the same weights. The published offset vanishes here, because each outcome is the most
    # likely one of some realisation, so the relative form is the published one.
    epsilon = 0.25
    paper, relative, ec2, edges = _identity_case(epsilon, region, predicted)
    rho = epsilon / (1.0 - epsilon)
    scale = ((1.0 - 2.0 * epsilon) / (1.0 - epsilon)) ** 2
    assert paper == pytest.approx(scale * ec2 + edges * epsilon * (1.0 - rho**2), rel=1e-12)
    assert relative == pytest.approx(paper, rel=1e-12)


def test_a_test_that_tells_nothing_scores_nothing():
    paper, relative, ec2, _ = _identity_case(0.25, [0, 0, 1, 1], [1, 1, 1, 1])
    assert paper == relative == ec2 == 0.0


def _min_expected_cost(weights, region, outcomes, costs):
    """The least expected cost of identifying the region without reading error, over every
    adaptive policy (brute force over the sets of realisations still consistent)."""

    count = len(weights)

    @cache
    def cost(consistent: frozenset) -> float:
        members = sorted(consistent)
        if len({region[r] for r in members}) <= 1:
            return 0.0
        mass = sum(weights[r] for r in members)
        best = math.inf
        for t, outcome in enumerate(outcomes):
            values = {outcome[r] for r in members}
            if len(values) < 2:
                continue
            expected = costs[t]
            for y in values:
                part = frozenset(r for r in members if outcome[r] == y)
                expected += sum(weights[r] for r in part) / mass * cost(part)
            best = min(best, expected)
        return best

    return cost(frozenset(range(count)))


def _eced_cost(holes, weights, region, **settings):
    groups = np.asarray(region)
    reward = InformationReward(groups, reference_target_m=50.0, reference_length_m=100.0)
    search = _search(
        holes,
        weights,
        reward,
        LoggingChannel(),
        int(max(np.asarray(hole.outcome).max() for hole in holes)) // 2 + 1,
        eced_error=1e-9,
        eced_stop_below_cost=False,
        eced_holes=len(holes),
        eced_candidates=len(holes),
        **settings,
    )
    regions = _regions(reward)
    run = run_eced(search, regions, [])
    truth = search.evaluation.stream.realisation
    by_truth = {}
    for s, plan in enumerate(run.plans):
        key = tuple(hole.design_id for hole in plan)
        # Without reading error the policy's holes depend on the ground alone.
        assert by_truth.setdefault(int(truth[s]), key) == key
        assert run.stopped[s] == "settled" and run.settled[s] == regions.index[truth[s]]
    assert set(by_truth) == set(range(len(weights)))
    lengths = {hole.design_id: hole.length_m / 100.0 for hole in holes}
    return sum(weights[r] * sum(lengths[d] for d in plan) for r, plan in by_truth.items())


def test_without_reading_error_eced_settles_the_region_at_the_least_expected_cost():
    # Two regions; A tells them apart at a cost of two, B and C each read one side of the
    # ground at a cost of one. Reading A first costs 2; B then C costs 1 + 0.5 = 1.5, which is
    # the least, and EC2's weight cut per cost finds it.
    weights = np.full(4, 0.25)
    region = [0, 0, 1, 1]
    codes = [[0, 0, 2, 2], [0, 2, 4, 4], [4, 4, 0, 2]]
    lengths = [200.0, 100.0, 100.0]
    holes = [
        _hole(name, np.asarray(code), at=100.0 * k, length=length)
        for k, (name, code, length) in enumerate(zip("ABC", codes, lengths, strict=True))
    ]
    best = _min_expected_cost(weights, region, codes, [length / 100.0 for length in lengths])
    assert _eced_cost(holes, weights, region, scenarios=256) == pytest.approx(best)


@pytest.mark.parametrize("trial", range(6))
def test_without_reading_error_eced_stays_within_ec2_s_bound(trial):
    # Golovin, Krause and Ray (2010), Theorem 1: EC2's greedy policy settles the region at an
    # expected cost within (2 ln(1 / p_min) + 1) times the least.
    rng = np.random.default_rng(40 + trial)
    count, tests = 6, 5
    weights = rng.dirichlet(np.full(count, 3.0))
    region = list(rng.integers(0, 3, count))
    codes = [list(rng.integers(0, 3, count) * 2) for _ in range(tests)]
    # Every pair of realisations is told apart by some test, so the region can be settled.
    codes.append([2 * r for r in range(count)])
    lengths = list(rng.uniform(80.0, 300.0, len(codes)))
    holes = [
        _hole(f"T{k}", np.asarray(code), at=100.0 * k, length=length)
        for k, (code, length) in enumerate(zip(codes, lengths, strict=True))
    ]
    best = _min_expected_cost(weights, region, codes, [length / 100.0 for length in lengths])
    found = _eced_cost(holes, weights, region, scenarios=2048)
    assert best - 1e-9 <= found <= (2.0 * math.log(1.0 / weights.min()) + 1.0) * best + 1e-9


def _expectimax(weights, value, paying, rule, holes, channel, classes, depth):
    """The most a policy of at most ``depth`` holes can gain under the go rule, less what its
    holes cost, by exhaustive expectimax over every hole and every log (single-bin holes)."""

    costs = [hole.length_m * 1000.0 for hole in holes]
    readings = np.arange(2 * classes)[:, None]
    likelihood = [
        np.exp(log_likelihoods(readings, np.asarray(hole.outcome), channel, classes))
        for hole in holes
    ]

    def payoff(b):
        mean = float(b @ value)
        return (mean - rule.minimum_value_usd) if rule.is_go(float(b @ paying), mean) else 0.0

    def best(b, used, left):
        stop = payoff(b)
        if not left:
            return stop
        found = stop
        for h in range(len(holes)):
            if h in used:
                continue
            expected = -costs[h]
            for y in range(len(readings)):
                joint = b * likelihood[h][y]
                total = joint.sum()
                if total > 0:
                    expected += total * best(joint / total, used | {h}, left - 1)
            found = max(found, expected)
        return found

    return best(weights, frozenset(), depth) - payoff(weights)


def test_with_reading_error_eced_is_worth_no_more_than_exhaustive_expectimax():
    rng = np.random.default_rng(8)
    count = 6
    weights = rng.dirichlet(np.full(count, 4.0))
    value = np.array([400e6, 0.0, 250e6, 0.0, 0.0, 120e6])
    paying = np.where(value > 0, 0.8, 0.0)
    rule = Decision(0.2, 0.05, 0.1, 100e6)
    channel = LoggingChannel(0.15, 1.0, 0.0)
    holes = [
        _hole(f"H{k}", rng.integers(0, 3, count) * 2, at=100.0 * k, length=100.0 + 20.0 * k)
        for k in range(4)
    ]
    reward = ValueReward(value, paying, np.zeros(count), rule, cost_per_m=1000.0, cost_per_hole=0.0)
    for stop in (True, False):
        search = _search(
            holes,
            weights,
            reward,
            channel,
            4,
            scenarios=1024,
            eced_holes=3,
            eced_outcomes=64,
            eced_stop_below_cost=stop,
        )
        run = run_eced(search, _regions(reward), [])
        net = valued(search, run)[0]
        optimum = _expectimax(weights, value, paying, rule, holes, channel, 4, depth=3)
        error = net.std(ddof=1) / math.sqrt(len(net))
        assert net.mean() <= optimum + 3.0 * error
        assert max(len(plan) for plan in run.plans) <= 3


def _noisy_set(seed: int, count: int = 120, holes: int = 7):
    rng = np.random.default_rng(seed)
    there = rng.random(count) < 0.4
    found = []
    for k in range(holes):
        flags = np.where(there[:, None], rng.random((count, 6)) < 0.6, 0)
        codes = rng.integers(0, 3, (count, 6)) * 2 + flags
        found.append(
            _hole(f"H{k}", codes, at=100.0 * k, length=80.0 + 10.0 * k, widths=flags.sum(1) * 10.0)
        )
    value = ValueReward(
        value_usd=np.where(there, rng.uniform(100e6, 400e6, count), 0.0),
        paying=np.where(there, 0.7, 0.0),
        not_valued=np.zeros(count),
        rule=Decision(0.2, 0.05, 0.1, 60e6),
        cost_per_m=2e4,
        cost_per_hole=0.0,
    )
    groups = rng.integers(0, 4, count) + 4 * there
    information = InformationReward(groups, reference_target_m=50.0, reference_length_m=300.0)
    return found, value, information


def test_each_scenario_s_weights_are_bayes_rule_hole_by_hole():
    holes, _, information = _noisy_set(11)
    weights = np.full(120, 1.0 / 120)
    channel = LoggingChannel(0.1, 0.6, 0.05)
    search = _search(
        holes, weights, information, channel, 4, scenarios=256, eced_stop_below_cost=False
    )
    run = run_eced(search, _regions(information), [])
    net, _ = valued(search, run)
    truth = search.evaluation.stream.realisation
    groups = np.asarray(information.groups)
    checked = 0
    for s, plan in enumerate(run.plans):
        if len(plan) < 2 or checked >= 20:
            continue
        posterior = weights
        for step, hole in enumerate(plan):
            log = run.logged(step, hole, np.array([s]))
            posterior = result_weights(posterior, hole.outcome, log, channel=channel, classes=4)[0]
        # The utility's information is log p(k | logs) - log p(k) of the scenario's group k.
        own = groups == groups[truth[s]]
        information_gain = math.log(posterior[own].sum()) - math.log(weights[own].sum())
        metres = sum(float(hole.width_m[truth[s]]) for hole in plan) / 50.0
        cost = sum(information.hole_cost(hole) for hole in plan)
        assert net[s] == pytest.approx(information_gain + metres - cost, abs=1e-4)
        checked += 1
    assert checked


def _plan(holes, reward, *, seed=(5, 91), **settings):
    weights = np.full(len(holes[0].outcome), 1.0 / len(holes[0].outcome))
    return plan_programme(
        holes,
        weights,
        reward,
        channel=LoggingChannel(0.1, 0.6, 0.05),
        class_names=("c0", "c1", "c2", "outside model"),
        bin_m=10.0,
        settings=AdaptiveSettings(scenarios=256, result_classes=4, **settings),
        seed=seed,
        minimum_separation_m=50.0,
        programme={"H6": "XDH-01", "H5": "XDH-02"},
    )


def test_the_same_seed_gives_the_same_policy_and_another_seed_its_own_draws():
    holes, value, _ = _noisy_set(12)
    first = _plan(holes, value, policy="eced")
    again = _plan(holes, value, policy="eced")
    pd.testing.assert_frame_equal(first.table, again.table)
    assert first.record == again.record
    other = _plan(holes, value, seed=(6, 91), policy="eced")
    assert other.record["values"]["eced_policy"] != first.record["values"]["eced_policy"]


@pytest.mark.parametrize("kind", ["value", "information"])
def test_the_policy_stays_within_its_budget_and_tabulates_its_first_two_holes(kind):
    holes, value, information = _noisy_set(13)
    reward = value if kind == "value" else information
    plan = _plan(
        holes,
        reward,
        policy="eced",
        eced_holes=4,
        eced_candidates=3,
        eced_outcomes=4,
        eced_stop_below_cost=False,
    )
    record, table = plan.record, plan.table
    budget = record["budget"]
    # The programme's holes are always candidates.
    assert budget["candidates_after_the_first_hole"] <= 3 + 2
    assert budget["scores_computed"] <= len(holes) + 3 * 256 * (3 + 2)
    drilled = record["eced"]["holes_drilled"]
    assert set(drilled) <= {"0", "1", "2", "3", "4"}
    assert sum(drilled.values()) == pytest.approx(1.0)
    assert sum(record["eced"]["stopped_by"].values()) == pytest.approx(1.0)
    assert set(table.step) <= {1, 2} and (table.policy == "eced").all()
    after = table[table.step == 2]
    assert after.result_probability.sum() == pytest.approx(1.0)
    assert ((after.share_taking_this_action > 0) & (after.share_taking_this_action <= 1)).all()
    assert table.hole.iloc[0] == record["first_hole"]["design_id"]
    values = record["values"]
    for name in ("eced_policy", "adaptive_plan", "best_fixed_plan", "fixed_programme"):
        assert np.isfinite(values[name]["mean"]) and np.isfinite(values[name]["se"])
    for name in ("eced_over_lookahead", "eced_over_best_fixed", "eced_over_programme"):
        assert np.isfinite(values[name]["mean"])


def test_the_policy_stops_once_the_region_is_settled_or_no_hole_is_worth_its_cost():
    count = 40
    state = np.repeat(np.arange(4), count // 4)
    there = state < 2
    # A tells the states apart outright; the rest tell nothing.
    holes = [_hole("A", np.repeat((state * 2)[:, None], 8, axis=1), at=0.0)]
    holes += [_hole(f"B{k}", np.zeros((count, 8), int), at=100.0 * (k + 1)) for k in range(3)]

    def reward(cost_per_hole):
        return ValueReward(
            value_usd=np.where(there, 300e6, 0.0),
            paying=np.where(there, 0.9, 0.0),
            not_valued=np.zeros(count),
            rule=Decision(0.2, 0.05, 0.1, 50e6),
            cost_per_m=0.0,
            cost_per_hole=cost_per_hole,
        )

    settled = _plan(holes, reward(1e5), policy="eced", eced_holes=4)
    eced = settled.record["eced"]
    assert settled.record["first_hole"]["design_id"] == "A"
    assert eced["holes_drilled"] == {"0": 0.0, "1": 1.0}
    # A's bins are read with error, so a few results may leave the go short of settled; the
    # holes left tell nothing, so those scenarios stop there too.
    stops = eced["stopped_by"]
    assert stops["settled"] > 0.95
    assert stops["settled"] + stops["no informative hole"] == pytest.approx(1.0)
    assert sum(eced["settled"].values()) == pytest.approx(stops["settled"])
    # Every result of A settles the go: the table's next actions are all to stop.
    assert set(settled.table.loc[settled.table.step == 2, "hole"]) == {"stop"}
    # Holes dearer than what knowing the state can save: the policy drills nothing.
    dear = _plan(holes, reward(1e9), policy="eced", eced_holes=4)
    assert dear.record["eced"]["stopped_by"]["below cost"] == 1.0
    assert not dear.record["first_hole"]["drill"]
    assert dear.record["values"]["eced_policy"]["mean"] == 0.0
    # A hole limit of one stops every scenario after the first hole, settled or not.
    limited = _plan(holes, reward(1e5), policy="eced", eced_holes=1, eced_error=0.0)
    assert limited.record["eced"]["holes_drilled"] == {"0": 0.0, "1": 1.0}


def test_a_plan_without_eced_is_unchanged_and_eced_values_the_same_lookahead_plan():
    holes, value, _ = _noisy_set(14)
    default = _plan(holes, value)
    declared = _plan(holes, value, policy="lookahead")
    pd.testing.assert_frame_equal(default.table, declared.table)
    assert default.record == declared.record
    assert "policy" not in default.table and "eced" not in default.record
    # The evaluation stream draws ECED's further holes after the lookahead plan's, so the
    # lookahead plan, the best fixed plan and the programme are valued on the same numbers.
    eced = _plan(holes, value, policy="eced", eced_holes=5)
    for name in ("adaptive_plan", "best_fixed_plan", "fixed_programme", "value_of_adapting"):
        assert eced.record["values"][name] == default.record["values"][name]
    assert eced.record["lookahead"]["first_hole"] == default.record["first_hole"]


def test_settings_refuse_what_the_policy_cannot_do():
    assert AdaptiveSettings().policy == "lookahead"
    assert AdaptiveSettings.declared({"policy": "eced"}) == AdaptiveSettings(policy="eced")
    for bad in (
        {"policy": "pomcp"},
        {"eced_score": "other"},
        {"eced_holes": 0},
        {"eced_candidates": 0},
        {"eced_outcomes": 0},
        {"eced_error": 1.0},
        {"eced_error": -0.1},
    ):
        with pytest.raises(ValueError):
            AdaptiveSettings.declared(bad)
    assert AdaptiveSettings(policy="eced", eced_holes=7).evaluation_steps == 7
    assert AdaptiveSettings(eced_holes=7).evaluation_steps == 2
