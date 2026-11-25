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


def test_an_absence_reliability_is_the_measured_decrease_of_belief_below_the_base_rate():
    from mining_pipeline.core.interpretation.source_calibration import fit_absence_reliability

    # Eight intervals, three mineralised: a base rate of 0.375. The source counts fully against
    # four of them, and one of those four is mineralised: a miss rate of 0.25.
    mineralised = np.array([0, 0, 0, 1, 1, 1, 0, 0], bool)
    against = np.array([1, 1, 1, 1, 0, 0, 0, 0], float)
    raw = fit_absence_reliability("ip", against, mineralised, declared=0.2, prior_count=0)
    assert raw.base_rate == pytest.approx(0.375) and raw.miss_rate == pytest.approx(0.25)
    assert raw.fitted == pytest.approx((0.375 - 0.25) / 0.375)
    # A prior of ten intervals at the miss rate whose decrease is the declared 0.2.
    shrunk = fit_absence_reliability("ip", against, mineralised, declared=0.2, prior_count=10)
    assert shrunk.miss_rate == pytest.approx((1 + 10 * 0.375 * 0.8) / 14)
    miss = shrunk.miss_rate
    assert miss is not None and shrunk.fitted == pytest.approx((0.375 - miss) / 0.375)
    assert 0.2 < shrunk.fitted < raw.fitted
    record = shrunk.as_record()
    assert record["declared_absence_reliability"] == 0.2
    assert record["fitted_absence_reliability"] == shrunk.fitted
    # Quiet ground mineralised more often than the rest: no skill, and the floor at zero.
    worse = fit_absence_reliability(
        "ip", mineralised.astype(float), mineralised, declared=0.2, prior_count=0
    )
    assert worse.decrease is not None and worse.decrease < 0 and worse.fitted == 0.0
    # Where the drilling cannot measure it the declared value stands.
    for nothing, outcome in (
        (np.zeros(8), mineralised),  # no interval under the source's quiet ground
        (against, np.zeros(8, bool)),  # no mineralised interval
        (np.zeros(0), np.zeros(0, bool)),  # no interval at all
    ):
        stands = fit_absence_reliability("ip", nothing, outcome, declared=0.2, prior_count=5)
        assert stands.fitted == 0.2


def test_a_source_s_absence_is_discounted_and_fitted_apart_from_its_presence():
    from mining_pipeline.core.interpretation.source_calibration import unit_masses

    target = np.zeros(GRID.count)
    against = np.zeros(GRID.count)
    target[3], against[7] = 0.4, 0.4  # built at a declared reliability of 0.4
    source = SourceModel("ip", [_layer("a", "ip", target, against)], np.ones(1), ["a"])
    support, quiet = unit_masses(source, np.array([[3, 3], [7, 7], [7, -1]]), reliability=0.4)
    assert support == pytest.approx([1.0, 0.0, 0.0]) and quiet == pytest.approx([0.0, 1.0, 0.5])
    # Declared at half the reliability, the absence is discounted on its own side.
    halved = rescaled_source(source, 0.4, declared=0.4, absence=0.2)
    assert (halved.scale, halved.against_scale) == pytest.approx((1.0, 0.5))
    # A presence fitted to nothing keeps the absence it measured.
    silent = rescaled_source(source, 0.0, declared=0.4, absence=0.3)
    assert (silent.scale, silent.against_scale) == pytest.approx((0.0, 0.75))
    # Without an absence both sides scale together, as Shafer's discounting does.
    both = rescaled_source(halved, 0.2, declared=0.4)
    assert (both.scale, both.against_scale) == pytest.approx((0.5, 0.25))
    model = build_realisations(
        GRID,
        below_ground=np.ones(GRID.count, bool),
        geology=SourceModel("geology", [_layer("g", "geology", np.zeros(GRID.count))],
                            np.ones(1), ["g"]),
        classes=np.zeros((1, GRID.count), dtype=np.int8),
        class_names=["rock"],
        sources=[halved],
        count=4,
        belief_threshold=0.5,
        rng=np.random.default_rng(1),
    )  # fmt: skip
    assert model.source_against_mean["ip"][7] == pytest.approx(0.2)
    assert model.source_target_mean["ip"][3] == pytest.approx(0.4)


def test_the_fitted_sources_fit_their_absence_where_it_is_a_reading_that_is_not_anomalous():
    import pandas as pd

    from mining_pipeline.core.interpretation.evidence_sources import (
        absence_share,
        calibrated_sources,
        measured_masses,
    )

    target = np.zeros(GRID.count)
    against = np.zeros(GRID.count)
    target[:10], against[10:20] = 0.5, 0.5
    layer = _layer("a", "x", target, against)

    def source(name):
        built = BeliefLayer("a", name, "volume", layer.target, layer.against)
        return SourceModel(name, [built], np.ones(1), ["a"])

    # Twenty intervals: ten under the anomaly (six mineralised), ten under quiet ground (one).
    cells = np.repeat(np.arange(20)[:, None], 2, axis=1)
    intervals = pd.DataFrame(
        {"hole_id": ["A"] * 10 + ["B"] * 10,
         "mineralised": [True] * 6 + [False] * 4 + [True] + [False] * 9}
    )  # fmt: skip
    spec = {
        "ip": {"reliability": 0.5, "fit_prior_count": 0},
        "grade_model": {"reliability": 0.5, "fit_prior_count": 0},
    }
    sources = [source("ip"), source("grade_model")]
    support, quiet = measured_masses(sources, spec, cells)
    assert set(support) == {"ip", "grade_model"} and set(quiet) == {"ip"}
    fitted, fits, absences = calibrated_sources(
        sources, spec, intervals, cells, measured=support, measured_against=quiet
    )
    assert [fit.source for fit in fits] == ["ip", "grade_model"]
    (absence,) = absences
    assert absence.source == "ip"
    # The processing standard's share of the reliability is what the fit is shrunk towards.
    share = absence_share("ip", spec["ip"])
    assert share is not None and absence.declared == pytest.approx(share * 0.5)
    assert absence.base_rate == pytest.approx(0.35) and absence.miss_rate == pytest.approx(0.1)
    assert absence.fitted == pytest.approx((0.35 - 0.1) / 0.35)
    assert fitted[0].against_scale == pytest.approx(absence.fitted / 0.5)
    # The grade model counts a measured low grade against the target at its own reliability.
    assert fitted[1].against_scale == pytest.approx(fitted[1].scale)
    # A fold that withholds a hole refits both sides from the holes it keeps.
    _, _, kept = calibrated_sources(
        sources, spec, intervals, cells, exclude_holes=["A"], measured=support,
        measured_against=quiet,
    )  # fmt: skip
    assert kept[0].base_rate == pytest.approx(0.1)
