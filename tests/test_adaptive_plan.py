"""The contingent drilling plan: re-weighting by a result, grouping, the stop rule, the value of
adapting, determinism and the search's budget."""

import itertools

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.drilling.adaptive_plan import (
    AdaptiveSettings,
    Candidate,
    InformationReward,
    ValueReward,
    plan_programme,
    result_weights,
)
from mining_pipeline.core.drilling.information import LoggingChannel
from mining_pipeline.core.economics.deposit_value import Decision

STATES = 4
PER_STATE = 10
BINS = 6
NAMES = ("s0", "s1", "s2", "s3", "outside model")


def _state() -> np.ndarray:
    return np.repeat(np.arange(STATES), PER_STATE)


def _hole(name: str, categories, widths, *, at: float, flags=None, length: float = 100.0):
    """A design whose predicted log is ``categories`` (one per realisation, or per realisation
    and bin) with target flags ``flags``, its true width per realisation ``widths``, standing
    ``at`` metres east, so holes are apart."""

    categories = np.asarray(categories)
    if categories.ndim == 1:
        categories = np.repeat(categories[:, None], BINS, axis=1)
    flags = np.zeros_like(categories) if flags is None else np.asarray(flags)
    widths = np.broadcast_to(np.asarray(widths, dtype=float), (len(categories),)).copy()
    path = np.column_stack([np.full(10, at), np.zeros(10), -np.arange(10.0) * 10.0])
    return Candidate(
        design_id=name,
        outcome=(categories * 2 + flags).astype(np.int16),
        width_m=widths,
        hit=widths >= 10.0,
        path=path,
        length_m=length,
        row={"region_id": "TV01", "easting": at, "northing": 0.0},
    )


def _plan(candidates, reward, *, channel=None, seed=(7, 91), programme=None, **settings):
    weights = np.full(len(candidates[0].outcome), 1.0 / len(candidates[0].outcome))
    return plan_programme(
        candidates,
        weights,
        reward,
        channel=channel or LoggingChannel(),
        class_names=NAMES,
        bin_m=10.0,
        settings=AdaptiveSettings.declared({"scenarios": 256, **settings}) or AdaptiveSettings(),
        seed=seed,
        minimum_separation_m=50.0,
        programme=programme,
    )


def _information(count: int = STATES * PER_STATE, **weights):
    groups = np.arange(count) * STATES // count
    return InformationReward(groups, reference_target_m=50.0, reference_length_m=300.0, **weights)


def test_re_weighting_by_a_result_is_bayes_rule_with_the_logging_channel():
    rng = np.random.default_rng(3)
    count, bins, categories = 7, 4, 3
    outcome = rng.integers(0, categories, (count, bins)) * 2 + rng.integers(0, 2, (count, bins))
    outcome[1] = outcome[0]  # two realisations sharing a predicted log
    readings = rng.integers(0, categories, (5, bins)) * 2 + rng.integers(0, 2, (5, bins))
    weights = rng.dirichlet(np.ones(count))
    channel = LoggingChannel(class_error=0.2, on_target=0.7, off_target=0.1)
    found = result_weights(weights, outcome, readings, channel=channel, classes=categories)

    def likelihood(reading, predicted):
        p = 1.0
        for y, x in zip(reading, predicted, strict=True):
            same = y // 2 == x // 2
            p *= (1 - channel.class_error) if same else channel.class_error / (categories - 1)
            chance = channel.on_target if x % 2 else channel.off_target
            p *= chance if y % 2 else 1 - chance
        return p

    for row, reading in zip(found, readings, strict=True):
        exact = weights * np.array([likelihood(reading, predicted) for predicted in outcome])
        np.testing.assert_allclose(row, exact / exact.sum(), rtol=1e-10)


def test_after_a_first_hole_that_tells_the_states_apart_each_result_takes_its_state_s_best_hole():
    state = _state()
    reveal = _hole("A", state, 100.0, at=0.0)
    seconds = [
        _hole(
            f"B{k}", np.zeros(len(state), int), np.where(state == k, 60.0, 0.0), at=100.0 * (k + 1)
        )
        for k in range(STATES)
    ]
    plan = _plan([reveal, *seconds], _information())
    table = plan.table
    assert table.loc[table.step == 1, "hole"].item() == "A"
    after = table[table.step == 2]
    assert len(after) == STATES
    for row in after.itertuples():
        # The first hole logs its state's class in every bin, so the class it logged names the
        # state the result leaves, whose best hole is the one that meets the target there.
        logged = int(row.logged_classes.split()[0][1:])
        assert row.hole == f"B{logged}"
        assert row.result_probability == pytest.approx(0.25, abs=0.1)
    assert plan.record["grouping"]["groups_after_first_hole"] == STATES


def test_after_a_first_hole_that_tells_nothing_the_next_hole_is_the_programme_s():
    from types import SimpleNamespace

    from mining_pipeline.core.drilling.contracts import TrajectorySearch
    from mining_pipeline.core.drilling.planning import select_programme

    state = _state()
    channel = LoggingChannel(class_error=0.1, on_target=0.24, off_target=0.05)
    nothing = _hole("U", np.zeros(len(state), int), 100.0, at=0.0)
    others = [
        _hole("C1", state, 20.0, at=100.0),
        _hole("C2", state // 2, 20.0, at=200.0),
        _hole("C3", np.zeros(len(state), int), 30.0, at=300.0),
    ]
    holes = [nothing, *others]
    plan = _plan(holes, _information(), channel=channel, scenarios=1024)
    table = plan.table
    assert table.loc[table.step == 1, "hole"].item() == "U"
    # Every result of a hole every model predicts alike leaves the weights as they were: one
    # group, so no adapting.
    assert plan.record["grouping"]["groups_after_first_hole"] == 1
    assert plan.record["values"]["value_of_adapting"]["mean"] == pytest.approx(0.0, abs=1e-12)

    ranked = pd.DataFrame(
        [
            {
                "design_id": hole.design_id,
                "easting": float(hole.path[0, 0]),
                "northing": 0.0,
                "rl_m": 0.0,
                "azimuth_deg": 0.0,
                "dip_deg": -90.0,
                "planned_depth_m": hole.length_m,
                "expected_true_width_m": float(hole.width_m.mean()),
                "crossing_penalty": 0.0,
            }
            for hole in holes
        ]
    )
    model = SimpleNamespace(
        weights=np.full(len(state), 1.0 / len(state)), groups=state, class_names=NAMES[:-1]
    )
    search = TrajectorySearch(initial_holes=2, reserve_holes=0, information_samples=1024)
    programme = select_programme(
        ranked,
        {hole.design_id: hole.outcome for hole in holes},
        model,
        search,
        seed=1,
        channel=channel,
    )
    assert programme.design_id.tolist()[0] == "U"
    assert table.loc[table.step == 2, "hole"].item() == programme.design_id.iloc[1] == "C1"


def _value_reward(cost_per_hole: float = 0.0, rule=None):
    state = _state()
    worth = np.array([500e6, 0.0, 300e6, 0.0])[state]
    paying = np.array([0.9, 0.0, 0.6, 0.0])[state]
    return ValueReward(
        value_usd=worth,
        paying=paying,
        not_valued=np.zeros(len(state)),
        rule=rule or Decision(0.2, 0.05, 0.1, 50e6),
        cost_per_m=275.0,
        cost_per_hole=cost_per_hole,
    )


def test_a_plan_stops_where_no_next_hole_is_worth_its_cost():
    state = _state()
    reveal = _hole("A", state, 100.0, at=0.0)
    blind = [_hole(f"B{k}", np.zeros(len(state), int), 20.0, at=100.0 * (k + 1)) for k in range(2)]
    plan = _plan([reveal, *blind], _value_reward())
    table = plan.table
    # Go now, a no-go in two states: knowing the state saves the minimum value there.
    assert plan.record["reward"]["decision_now"] == "go"
    assert table.loc[table.step == 1, "hole"].item() == "A"
    assert plan.record["first_hole"]["drill"]
    assert table.loc[table.step == 1, "hole_value"].item() == pytest.approx(
        0.5 * 50e6 - 275.0 * 100.0, rel=0.05
    )
    # Once the first hole has told the state, a second hole can change no decision.
    assert set(table.loc[table.step == 2, "hole"]) == {"stop"}
    # Where even the first hole costs more than what it can tell is worth, the plan says so.
    dear = _plan([reveal, *blind], _value_reward(cost_per_hole=1e9))
    assert not dear.record["first_hole"]["drill"]
    assert set(dear.table.loc[dear.table.step == 2, "hole"]) == {"stop"}


ZONES = ("z0", "z1", "z2", "outside model")


def _zones():
    """Three zones a first hole tells apart; in each, one hole tells whether the deposit is
    there. Two holes fixed in advance can test two zones; a plan that reads the zone first can
    test whichever zone the ground is."""

    count = 300
    zone = np.arange(count) % 3
    # Exactly half of each zone holds the deposit, so a result that names the zone leaves the
    # same weight on the deposit whatever the zone.
    there = (np.arange(count) // 3) % 2 == 0
    first = _hole("Z", zone, 0.0, at=0.0)
    seconds = [
        _hole(f"D{k}", np.where(zone == k, there.astype(int), 0), 0.0, at=100.0 * (k + 1))
        for k in range(3)
    ]
    reward = ValueReward(
        value_usd=np.where(there, 400e6, 0.0),
        paying=there.astype(float),
        not_valued=np.zeros(count),
        # An expected-value rule: no floor on P(economic).
        rule=Decision(0.0, 0.0, 0.0, 150e6),
        cost_per_m=0.0,
        cost_per_hole=1e5,
    )
    return [first, *seconds], reward, count


def test_adapting_is_worth_no_less_than_a_plan_fixed_in_advance_under_expected_value():
    holes, reward, count = _zones()
    weights = np.full(count, 1.0 / count)
    plan = plan_programme(
        holes,
        weights,
        reward,
        channel=LoggingChannel(),
        class_names=ZONES,
        bin_m=10.0,
        settings=AdaptiveSettings(scenarios=512),
        seed=(5, 91),
        minimum_separation_m=50.0,
    )
    values = plan.record["values"]
    # On the scenarios the holes were chosen on, the plan's search includes every fixed plan.
    assert plan.record["first_hole"]["value_at_choice"] >= values["best_fixed_plan"]["at_choice"]
    # Knowing whether the deposit is there saves the minimum value where it is not: half of each
    # zone. Read the zone, then test it, and every zone is decided; fixed in advance, two holes
    # decide two zones of three.
    assert plan.table.loc[plan.table.step == 1, "hole"].item() == "Z"
    second = plan.table[plan.table.step == 2]
    assert len(second) == 3
    for row in second.itertuples():
        assert row.hole == f"D{str(row.logged_classes)[1]}"
    # The results that leave the same weight on the deposit in every zone differ only by their
    # logs, so they are grouped by their logs.
    assert plan.record["grouping"]["first_hole_results_grouped_by"] == "logs and decision cells"
    # Exactly: read the zone and test it, and the half of the ground without the deposit is
    # turned away, saving the minimum value, 75 M on average; the two holes fixed in advance turn
    # away the two thirds of the ground where neither finds it (worth 100 M against the minimum
    # of 150 M), saving 50 M there, 33.3 M on average. Both drill two holes.
    adapting = values["value_of_adapting"]
    assert adapting["mean"] > 3 * adapting["se"] > 0
    assert abs(adapting["mean"] - (75e6 - 100e6 / 3)) < 4 * adapting["se"]


@pytest.mark.parametrize("trial", range(4))
def test_on_any_set_the_search_s_plan_is_no_worse_than_a_fixed_one_where_it_was_chosen(trial):
    rng = np.random.default_rng(100 + trial)
    count = 120
    holes = [
        _hole(
            f"H{k}",
            rng.integers(0, 3, (count, BINS)),
            rng.uniform(0, 40, count),
            at=100.0 * k,
            flags=rng.integers(0, 2, (count, BINS)),
        )
        for k in range(6)
    ]
    reward = ValueReward(
        value_usd=rng.uniform(0, 300e6, count) * (rng.random(count) < 0.4),
        paying=rng.random(count) * 0.8,
        not_valued=np.zeros(count),
        rule=Decision(0.0, 0.0, 0.0, 60e6),
        cost_per_m=275.0,
        cost_per_hole=0.0,
    )
    plan = _plan(holes, reward, channel=LoggingChannel(0.1, 0.4, 0.1), result_classes=4)
    values = plan.record["values"]
    assert plan.record["first_hole"]["value_at_choice"] >= values["best_fixed_plan"]["at_choice"]


def _random_set(seed: int, count: int = 150, holes: int = 8):
    """Holes whose logs read a random mix of the realisations, some of them saturating: a few
    tell the deposit's realisations apart outright, so the gains of others can be cut."""

    rng = np.random.default_rng(seed)
    there = rng.random(count) < 0.4
    found = []
    for k in range(holes):
        sharp = k % 3 == 0
        flags = np.where(there[:, None], rng.random((count, BINS)) < (0.9 if sharp else 0.4), 0)
        found.append(
            _hole(
                f"H{k}",
                rng.integers(0, 3, (count, BINS)),
                rng.uniform(0, 40, count),
                at=100.0 * k,
                flags=flags,
                length=80.0 + 10.0 * k,
            )
        )
    value = ValueReward(
        value_usd=np.where(there, rng.uniform(100e6, 400e6, count), 0.0),
        paying=np.where(there, 0.7, 0.0),
        not_valued=np.zeros(count),
        rule=Decision(0.2, 0.05, 0.1, 60e6),
        cost_per_m=2e4,
        cost_per_hole=0.0,
    )
    groups = rng.integers(0, 5, count) + 5 * there
    information = InformationReward(groups, reference_target_m=50.0, reference_length_m=300.0)
    return found, value, information


def _without_budget(record):
    return {key: value for key, value in record.items() if key not in ("budget", "settings")}


@pytest.mark.parametrize(
    ("trial", "kind", "depth", "rollout"),
    [
        (0, "value", 2, 0),
        (1, "value", 3, 0),
        (2, "information", 2, 0),
        (3, "information", 3, 0),
        (4, "value", 3, 2),
        (5, "information", 3, 2),
    ],
)
def test_the_cut_changes_no_choice_of_the_plan(trial, kind, depth, rollout):
    holes, value, information = _random_set(200 + trial)
    reward = value if kind == "value" else information
    settings = {"depth": depth, "rollout_candidates": rollout, "result_classes": 4}
    channel = LoggingChannel(0.1, 0.6, 0.05)
    cut = _plan(holes, reward, channel=channel, cut=True, **settings)
    whole = _plan(holes, reward, channel=channel, cut=False, **settings)
    pd.testing.assert_frame_equal(cut.table, whole.table)
    assert _without_budget(cut.record) == _without_budget(whole.record)
    assert whole.record["budget"]["blocks_skipped_by_the_cut"] == 0
    assert whole.record["budget"]["pairs_cut"] == whole.record["budget"]["triples_cut"] == 0


def test_the_cut_skips_candidates_that_cannot_be_chosen():
    # The first hole tells the states apart outright, so after it every second hole gains the
    # same in each group, and the dearer ones cannot catch the cheapest.
    state = _state()
    reveal = _hole("A", state, 100.0, at=0.0)
    blind = [
        _hole(f"B{k}", np.zeros(len(state), int), 20.0, at=100.0 * (k + 1), length=100.0 + k)
        for k in range(6)
    ]
    cut = _plan([reveal, *blind], _value_reward(), cut=True)
    whole = _plan([reveal, *blind], _value_reward(), cut=False)
    pd.testing.assert_frame_equal(cut.table, whole.table)
    assert cut.record["budget"]["blocks_skipped_by_the_cut"] > 0
    assert cut.record["budget"]["pairs_cut"] > 0


@pytest.mark.parametrize("trial", range(5))
def test_a_rollout_is_worth_no_less_than_the_greedy_plan_it_plays_out(trial):
    holes, value, information = _random_set(300 + trial, holes=7)
    reward = value if trial % 2 == 0 else information
    plan = _plan(
        holes,
        reward,
        channel=LoggingChannel(0.1, 0.6, 0.05),
        depth=3,
        rollout_candidates=2,
        result_classes=4,
        scenarios=512,
    )
    rolled = plan.record["rollout"]
    # On the scenarios it chose on, every choice of the rollout includes the greedy plan's.
    assert rolled["value_at_choice"] >= rolled["greedy_value_at_choice"]
    assert plan.record["first_hole"]["value_at_choice"] == rolled["value_at_choice"]
    assert rolled["greedy_first_hole"] in rolled["first_holes_tried"]
    # On the independent scenarios it is worth no less than the greedy plan, within its error.
    over = plan.record["values"]["rollout_over_greedy"]
    assert over["mean"] >= -3 * over["se"]
    assert set(plan.table.step) <= {1, 2, 3}


def test_the_same_seed_gives_the_same_plan_and_another_seed_its_own_draws():
    holes, reward, _ = _zones()
    first = _plan(holes, reward, seed=(5, 91), scenarios=256)
    again = _plan(holes, reward, seed=(5, 91), scenarios=256)
    pd.testing.assert_frame_equal(first.table, again.table)
    assert first.record == again.record
    other = _plan(holes, reward, seed=(6, 91), scenarios=256)
    assert other.record["values"]["adaptive_plan"] != first.record["values"]["adaptive_plan"]


@pytest.mark.parametrize("depth", [2, 3])
def test_the_search_stays_within_its_stated_budget(depth):
    rng = np.random.default_rng(1)
    count = 80
    holes = [
        _hole(
            f"H{k:02d}",
            rng.integers(0, 3, (count, BINS)),
            rng.uniform(0, 40, count),
            at=100.0 * k,
            flags=rng.integers(0, 2, (count, BINS)),
        )
        for k in range(12)
    ]
    plan = _plan(
        holes,
        _information(count),
        channel=LoggingChannel(0.1, 0.4, 0.1),
        depth=depth,
        first_holes=3,
        next_holes=5,
        result_classes=4,
    )
    budget = plan.record["budget"]
    assert budget["first_holes_searched"] == 3 and budget["next_hole_candidates"] == 5
    assert budget["pairs_scored"] <= 3 * 5
    groups = plan.record["grouping"]["groups_after_first_hole"]
    assert budget["triples_scored"] <= (5 * groups if depth == 3 else 0)
    steps = set(plan.table.step)
    assert steps <= set(range(1, depth + 1))
    # Each branch's probability is the share of the evaluation stream that reaches it.
    for step, rows in plan.table.groupby("step"):
        if step == 2:
            assert rows.result_probability.sum() == pytest.approx(1.0)


def test_a_programme_s_first_hole_is_always_searched_and_its_holes_valued():
    rng = np.random.default_rng(2)
    count = 60
    holes = [
        _hole(f"H{k}", rng.integers(0, 3, (count, BINS)), rng.uniform(0, 40, count), at=100.0 * k)
        for k in range(5)
    ]
    plan = _plan(
        holes,
        _information(count),
        channel=LoggingChannel(0.1, 0.4, 0.1),
        first_holes=1,
        next_holes=2,
        programme={"H4": "XDH-01", "H3": "XDH-02"},
    )
    assert plan.record["budget"]["first_holes_searched"] <= 2
    assert plan.record["values"]["fixed_programme"]["holes"] == ["H4", "H3"]
    named = plan.table[plan.table.hole.isin(["H4", "H3"])]
    assert set(named.drill_hole_id) <= {"XDH-01", "XDH-02"}


def test_settings_refuse_what_the_plan_cannot_do():
    assert AdaptiveSettings.declared(None) is None
    assert AdaptiveSettings.declared({}) == AdaptiveSettings()
    assert AdaptiveSettings.declared({"depth": 3, "basis": "why"}) == AdaptiveSettings(depth=3)
    assert AdaptiveSettings().cut and not AdaptiveSettings().rollout_candidates
    for bad in (
        {"depth": 1},
        {"depth": 4},
        {"scenarios": 10},
        {"result_classes": 0},
        {"rollout_candidates": -1},
        # A rollout plays out a third hole, so it asks for three holes.
        {"rollout_candidates": 2},
    ):
        with pytest.raises(ValueError):
            AdaptiveSettings.declared(bad)
    with pytest.raises(TypeError):
        AdaptiveSettings.declared({"horizon": 2})


def test_holes_too_close_are_never_planned_together():
    state = _state()
    reveal = _hole("A", state, 100.0, at=0.0)
    near = [
        _hole(f"B{k}", np.zeros(len(state), int), np.where(state == k, 60.0, 0.0), at=10.0 * k)
        for k in range(STATES)
    ]
    plan = _plan([reveal, *near], _information())
    # Every second hole stands within 50 m of the first: the plan stops after it.
    planned = [hole for hole in plan.table.hole if hole != "stop"]
    for a, b in itertools.combinations(set(planned), 2):
        assert {a, b} != {"A", "B0"}
    assert set(plan.table.loc[plan.table.step == 2, "hole"]) == {"stop"}


def test_a_design_s_value_is_the_plan_s_first_step_whatever_is_valued_beside_it():
    from mining_pipeline.core.drilling.adaptive_plan import (
        first_step_values,
        one_hole_values,
        searched,
    )

    holes, value, _ = _random_set(3)
    channel = LoggingChannel(0.1, 0.4, 0.1)
    plan = _plan(holes, value, channel=channel, result_classes=4)
    count = len(holes[0].outcome)
    weights = np.full(count, 1.0 / count)
    settings = AdaptiveSettings.declared({"scenarios": 256, "result_classes": 4})
    assert settings is not None
    # A hole longer than any the plan searches, as a declared hole may be: its stream reads more
    # bins, and the plan's holes must still read the numbers the plan read.
    rng = np.random.default_rng(9)
    longer = _hole(
        "LONG",
        rng.integers(0, 3, (count, BINS + 4)),
        20.0,
        at=5000.0,
        flags=rng.integers(0, 2, (count, BINS + 4)),
    )
    found = first_step_values(
        [*holes, longer],
        weights,
        value,
        channel=channel,
        class_names=NAMES,
        bin_m=10.0,
        settings=settings,
        seed=(7, 91),
    )
    first = plan.record["first_hole"]
    item = found[first["design_id"]]
    assert item["gain"] - item["cost"] == first["one_hole_value_at_choice"]
    own = searched(
        holes,
        weights,
        value,
        channel=channel,
        class_names=NAMES,
        bin_m=10.0,
        settings=settings,
        seed=(7, 91),
        minimum_separation_m=50.0,
    )
    alone = one_hole_values(own, holes)
    assert all(found[hole.design_id] == alone[hole.design_id] for hole in holes)
    assert found["LONG"]["se"] >= 0 and np.isfinite(found["LONG"]["gain"])


def test_a_design_that_can_change_no_decision_is_worth_nothing():
    from mining_pipeline.core.drilling.adaptive_plan import first_step_values

    holes, reward, count = _zones()
    found = first_step_values(
        holes,
        np.full(count, 1.0 / count),
        reward,
        channel=LoggingChannel(),
        class_names=ZONES,
        bin_m=10.0,
        settings=AdaptiveSettings(scenarios=256),
        seed=(5, 91),
    )
    # Every zone holds the deposit in half its ground, so reading the zone leaves the target's
    # value where it is: the go now stays a go after every result, and the hole is worth exactly
    # nothing. Alone, a hole that tells whether the deposit is in one zone leaves the target
    # worth more than the minimum whatever it logs, so it too is worth exactly nothing.
    for hole in ("Z", "D0"):
        assert found[hole]["gain"] == 0.0 and found[hole]["se"] == 0.0
        assert found[hole]["cost"] == 1e5
    # A hole that tells the state apart turns away the half of the ground worth nothing.
    state = _state()
    reveal = first_step_values(
        [_hole("A", state, 100.0, at=0.0)],
        np.full(len(state), 1.0 / len(state)),
        _value_reward(),
        channel=LoggingChannel(),
        class_names=NAMES,
        bin_m=10.0,
        settings=AdaptiveSettings(scenarios=256),
        seed=(5, 91),
    )["A"]
    assert reveal["gain"] == pytest.approx(0.5 * 50e6, rel=0.1) and reveal["se"] > 0
