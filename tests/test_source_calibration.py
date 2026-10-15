from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pytest

from mining_pipeline.core.interpretation.source_calibration import (
    fit_reliability,
    rescaled_source,
    unit_support,
)
from mining_pipeline.core.interpretation.target_model import SourceModel, build_realisations
from mining_pipeline.core.interpretation.volume_stack import BeliefLayer, VoxelGrid

GRID = VoxelGrid(origin=(0.0, 0.0, 0.0), cell=10.0, shape=(6, 6, 4))


def _layer(name, source, target, against=None):
    target = np.asarray(target, dtype=float)
    return BeliefLayer(
        name, source, "volume", target, np.zeros_like(target) if against is None else against
    )


def test_a_fitted_reliability_is_the_shrunk_share_of_supported_intervals_mineralised():
    support = np.array([1.0, 1.0, 1.0, 1.0, 0.0, 0.5])
    mineralised = np.array([True, False, False, False, True, True])
    # No prior: (1 + 0.5) mineralised support out of 4.5 supported.
    raw = fit_reliability("s", support, mineralised, declared=0.6, prior_count=0)
    assert raw.fitted == pytest.approx(1.5 / 4.5)
    # A prior of 10 intervals at the declared 0.6 pulls it most of the way back.
    shrunk = fit_reliability("s", support, mineralised, declared=0.6, prior_count=10)
    assert shrunk.fitted == pytest.approx((1.5 + 6.0) / (4.5 + 10.0))
    # Without any support the declared value stands.
    none = fit_reliability("s", np.zeros(3), np.ones(3, bool), declared=0.6, prior_count=5)
    assert none.fitted == pytest.approx(0.6)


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
    active = np.arange(GRID.count)
    source.compact(0, active)
    copy = rescaled_source(source, 0.2, declared=0.4)
    target, _ = copy.compact(0, active)
    assert len(built) == 1
    assert copy.scale == pytest.approx(0.5) and target.max() == pytest.approx(0.4)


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
