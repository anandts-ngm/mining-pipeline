from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pytest

from mining_pipeline.core.interpretation.source_calibration import (
    fit_reliability,
    rescaled_source,
    unit_support,
)
from mining_pipeline.core.interpretation.target_model import (
    ActiveCells,
    SourceModel,
    build_realisations,
)
from mining_pipeline.core.interpretation.volume_stack import BeliefLayer, VoxelGrid

GRID = VoxelGrid(origin=(0.0, 0.0, 0.0), cell=10.0, shape=(6, 6, 4))


def _layer(name, source, target, against=None):
    target = np.asarray(target, dtype=float)
    return BeliefLayer(
        name, source, "volume", target, np.zeros_like(target) if against is None else against
    )


def test_a_fitted_reliability_is_the_lift_of_the_shrunk_precision_over_the_base_rate():
    # Ten intervals, three of them mineralised: a base rate of 0.3. The source fully supports
    # two mineralised and two barren intervals and half supports another barren one.
    mineralised = np.array([True] * 3 + [False] * 7)
    support = np.array([1.0, 1.0, 0.0, 1.0, 1.0, 0.5, 0.0, 0.0, 0.0, 0.0])
    raw = fit_reliability("s", support, mineralised, declared=0.6, prior_count=0)
    assert raw.base_rate == pytest.approx(0.3)
    assert raw.precision == pytest.approx(2.0 / 4.5)
    lift = raw.lift
    assert lift is not None and lift == pytest.approx((2.0 / 4.5 - 0.3) / 0.7)
    assert raw.fitted == lift
    # A prior of 10 intervals shrinks the precision towards the one whose lift is the declared
    # 0.6, which pulls the lift itself towards 0.6 by the same weights.
    shrunk = fit_reliability("s", support, mineralised, declared=0.6, prior_count=10)
    assert shrunk.precision == pytest.approx((2.0 + 10.0 * (0.3 + 0.6 * 0.7)) / 14.5)
    assert shrunk.fitted == pytest.approx((4.5 * lift + 10.0 * 0.6) / 14.5)
    record = shrunk.as_record()
    assert record["fitted_reliability"] == shrunk.fitted
    assert (record["precision"], record["base_rate"], record["lift"]) == (
        shrunk.precision,
        shrunk.base_rate,
        shrunk.lift,
    )


def test_a_source_with_no_skill_fits_zero_and_a_perfect_one_near_one():
    from mining_pipeline.core.interpretation.volume_stack import combine_sources

    # A hundred intervals, thirty mineralised.
    mineralised = np.arange(100) < 30
    # No skill: the twenty intervals it supports are mineralised at the base rate.
    chance = np.isin(np.arange(100), [*range(6), *range(30, 44)]).astype(float)
    unskilled = fit_reliability("s", chance, mineralised, declared=0.4, prior_count=0)
    assert unskilled.precision == pytest.approx(0.3)
    assert unskilled.fitted == 0.0
    # Two such sources where both support: no belief. Fitted as their precision, 0.3 each,
    # Dempster's rule made 0.51 of them, past a cutoff of one half.
    both = combine_sources([_layer(name, name, [unskilled.fitted]) for name in ("first", "second")])
    assert both.belief[0] == 0.0
    precise = combine_sources(
        [_layer(name, name, [unskilled.precision]) for name in ("first", "second")]
    )
    assert precise.belief[0] == pytest.approx(0.51)
    # Worse than chance: the lift is recorded below zero and the reliability stops at zero.
    barren = fit_reliability(
        "s", (~mineralised).astype(float), mineralised, declared=0.4, prior_count=0
    )
    assert barren.lift == pytest.approx(-0.3 / 0.7) and barren.fitted == 0.0
    # Perfect: it supports the mineralised intervals and no other.
    exact = mineralised.astype(float)
    assert fit_reliability("s", exact, mineralised, declared=0.4, prior_count=0).fitted == 1.0
    assert fit_reliability("s", exact, mineralised, declared=0.4, prior_count=5).fitted > 0.9


def test_the_declared_reliability_stands_where_the_drilling_cannot_measure_the_source():
    # No interval under the source's support.
    unsupported = fit_reliability(
        "s", np.zeros(3), np.array([1, 0, 0]), declared=0.6, prior_count=5
    )
    assert unsupported.fitted == 0.6
    assert unsupported.base_rate == pytest.approx(1 / 3)
    assert unsupported.precision is None and unsupported.lift is None
    # Every interval mineralised: nothing barren to tell the source from chance.
    everywhere = fit_reliability("s", np.ones(3), np.ones(3, bool), declared=0.6, prior_count=5)
    assert everywhere.fitted == 0.6 and everywhere.lift is None
    # No interval at all, as in a fold that withholds the only drilled hole.
    empty = fit_reliability("s", np.zeros(0), np.zeros(0, bool), declared=0.6, prior_count=5)
    assert empty.fitted == 0.6 and empty.base_rate is None
    assert empty.as_record()["base_rate"] is None


def test_support_is_read_per_unit_reliability_at_each_intervals_draws():
    values = np.zeros(GRID.count)
    values[[3, 7]] = 0.5  # built at a declared reliability of 0.5: full support there
    source = SourceModel("ip", [_layer("a", "ip", values)], np.ones(1), ["a"])
    cells = np.array([[3, 7], [3, -1], [10, 11]])
    assert unit_support(source, cells, reliability=0.5) == pytest.approx([1.0, 0.5, 0.0])


def test_a_rescaled_source_shares_its_stored_layers_and_scales_when_combined():
    built = []

    def build():
        built.append(1)
        return _layer("a", "s", np.full(GRID.count, 0.4))

    source = SourceModel("s", [build], np.ones(1), ["a"])
    active = ActiveCells.where(np.ones(GRID.count, bool))
    source.compact(0, active)
    copy = rescaled_source(source, 0.2, declared=0.4)
    target, _ = copy.compact(0, active)
    assert len(built) == 1
    assert copy.scale == pytest.approx(0.5) and target.max() == pytest.approx(0.4)


def test_copies_rescaled_before_any_layer_is_stored_still_build_it_once():
    # Every hold-out fold rescales the shared source for itself before any of them has
    # combined it.
    built = []

    def build():
        built.append(1)
        return _layer("a", "s", np.full(GRID.count, 0.4))

    source = SourceModel("s", [build], np.ones(1), ["a"])
    folds = [rescaled_source(source, reliability, declared=0.4) for reliability in (0.2, 0.3)]
    active = ActiveCells.where(np.ones(GRID.count, bool))
    for fold in folds:
        fold.compact(0, active)
    assert len(built) == 1
    # Another set of cells replaces what is stored.
    fewer = ActiveCells.where(np.arange(GRID.count) < 10)
    target, _ = folds[0].compact(0, fewer)
    assert len(built) == 2 and target.shape == (10,)


def test_support_measured_before_a_build_leaves_each_option_built_once_and_changes_nothing():
    rng = np.random.default_rng(11)
    layers = [
        _layer(f"o{k}", "ip", rng.uniform(0, 0.6, GRID.count), rng.uniform(0, 0.3, GRID.count))
        for k in range(4)
    ]
    geology = SourceModel(
        "geology", [_layer("g", "geology", np.zeros(GRID.count))], np.ones(1), ["g"]
    )
    classes = np.zeros((1, GRID.count), dtype=np.int8)
    # A fifth of the cells are not combined, and some interval draws fall in them or outside
    # the grid.
    below = np.arange(GRID.count) % 5 > 0
    cells = rng.integers(-1, GRID.count, (12, 3))
    cells[0] = (0, 5, -1)

    def counted():
        built = []

        def make(k):
            def build():
                built.append(k)
                return layers[k]

            return build

        return SourceModel("ip", [make(k) for k in range(4)], np.ones(4), list("abcd")), built

    def model(ip):
        return build_realisations(
            GRID,
            below_ground=below,
            geology=geology,
            classes=classes,
            class_names=["rock"],
            sources=[ip],
            count=40,
            belief_threshold=0.3,
            rng=np.random.default_rng(5),
        )

    apart, built_apart = counted()
    expected = unit_support(apart, cells, reliability=0.6)
    reference = model(apart)
    # Measured apart from the build, every option is built once to be read and once more to
    # be combined.
    assert sorted(built_apart) == [0, 0, 1, 1, 2, 2, 3, 3]

    kept, built_kept = counted()
    measured = unit_support(kept, cells, reliability=0.6, active=ActiveCells.where(below))
    assert np.array_equal(measured, expected)
    together = model(kept)
    assert sorted(built_kept) == [0, 1, 2, 3]
    assert np.array_equal(together.target, reference.target)
    for name in ("persistence", "belief_mean", "plausibility_mean", "conflict_mean"):
        assert np.array_equal(getattr(together, name), getattr(reference, name)), name
    assert np.array_equal(together.source_target_mean["ip"], reference.source_target_mean["ip"])


def test_realisations_on_shared_sources_agree_whether_run_alone_or_side_by_side():
    rng = np.random.default_rng(3)
    geology = SourceModel(
        "geology", [_layer("g", "geology", np.zeros(GRID.count))], np.ones(1), ["g"]
    )
    noisy = [
        _layer(f"o{k}", "ip", rng.uniform(0, 0.6, GRID.count), rng.uniform(0, 0.3, GRID.count))
        for k in range(5)
    ]
    ip = SourceModel(
        "ip", [(lambda layer=layer: layer) for layer in noisy], np.ones(5), list("abcde")
    )
    below = np.ones(GRID.count, bool)
    classes = np.zeros((1, GRID.count), dtype=np.int8)

    def fold(index):
        return build_realisations(
            GRID,
            below_ground=below,
            geology=geology,
            classes=classes,
            class_names=["rock"],
            sources=[ip],
            count=32,
            belief_threshold=0.3,
            rng=np.random.default_rng((7, index)),
        )

    serial = [fold(i) for i in range(4)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        parallel = list(pool.map(fold, range(4)))
    for a, b in zip(serial, parallel, strict=True):
        assert np.array_equal(a.target, b.target)
        assert np.array_equal(a.belief_mean, b.belief_mean)
    # The largest target mass a source committed anywhere is reported against the cutoff.
    assert serial[0].source_largest_target["ip"] == pytest.approx(
        max(float(layer.target.max()) for layer in noisy), rel=1e-6
    )
