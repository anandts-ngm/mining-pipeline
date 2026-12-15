import numpy as np
import pytest

from mining_pipeline.core.interpretation import target_model
from mining_pipeline.core.interpretation.target_model import (
    ActiveCells,
    DepositTypes,
    PackedTargets,
    SourceModel,
    build_realisations,
)
from mining_pipeline.core.interpretation.volume_stack import (
    BeliefLayer,
    VoxelGrid,
    combine_sources,
)

# 105 cells: not a whole number of bytes, so the last byte is partly padding.
GRID = VoxelGrid(origin=(0.0, 0.0, 0.0), cell=10.0, shape=(5, 7, 3))


def _sources(rng):
    def source(name, options):
        layers = [
            BeliefLayer(
                f"{name}{k}",
                name,
                "volume",
                rng.uniform(0, 0.6, GRID.count),
                rng.uniform(0, 0.3, GRID.count),
            )
            for k in range(options)
        ]
        return SourceModel(name, layers, np.ones(options), [f"{name}{k}" for k in range(options)])

    return source("geology", 2), [source("ip", 3), source("magnetics", 4)]


def _build(below, count=48, seed=9):
    geology, sources = _sources(np.random.default_rng(2))
    model = build_realisations(
        GRID,
        below_ground=below,
        geology=geology,
        classes=np.zeros((2, GRID.count), dtype=np.int8),
        class_names=["rock"],
        sources=sources,
        count=count,
        belief_threshold=0.45,
        rng=np.random.default_rng(seed),
    )
    return model, [geology, *sources]


def test_packed_targets_read_like_the_boolean_table_they_stand_for():
    rng = np.random.default_rng(1)
    dense = rng.random((6, GRID.count)) < 0.3
    packed = PackedTargets.empty(*dense.shape)
    for row, values in enumerate(dense):
        packed.set_row(row, values)
    assert packed.shape == dense.shape
    assert packed.bits.nbytes == 6 * 14
    assert np.array_equal(np.asarray(packed), dense)
    cells = rng.integers(0, GRID.count, 40)
    paths = rng.integers(0, GRID.count, (6, 9))
    # The ways the drill planning and the hold-out read the table.
    assert np.array_equal(packed[2, cells], dense[2, cells])
    assert np.array_equal(packed[:, cells], dense[:, cells])
    rows = np.arange(6)[:, None]
    assert np.array_equal(packed[rows, paths], dense[rows, paths])
    mask = rng.random(GRID.count) < 0.5
    assert np.array_equal(packed[:, mask], dense[:, mask])
    assert packed[:, cells].dtype == bool
    with pytest.raises(IndexError):
        packed[:, np.array([GRID.count])]
    with pytest.raises(IndexError):
        packed[:, np.array([-1])]
    with pytest.raises(TypeError):
        packed[0]


def test_realisations_hold_the_same_targets_packed_as_a_dense_table_would():
    below = np.arange(GRID.count) % 4 > 0
    model, every = _build(below)
    active = ActiveCells.where(below)
    # The table as it was held before: one boolean per cell and realisation.
    dense = np.zeros((model.count, GRID.count), dtype=bool)
    for r in range(model.count):
        layers = []
        for source in every:
            option = int(model.draws[source.name][r])
            target, against = source.compact(option, active)
            layers.append(BeliefLayer(source.name, source.name, "volume", target, against))
        dense[r, active.index] = combine_sources(layers).belief >= model.belief_threshold
    assert dense.any() and not dense.all()
    assert np.array_equal(np.asarray(model.target), dense)
    assert np.array_equal(model.persistence, dense.mean(axis=0))
    assert model.count == 48
    assert not model.persistence[~below].any()


def test_a_compact_layer_is_the_options_masses_on_the_active_cells():
    _, (geology, *_) = _build(np.ones(GRID.count, bool), count=1)
    active = ActiveCells.where(np.arange(GRID.count) % 3 == 0)
    assert active.index.tolist() == list(range(0, GRID.count, 3))
    target, against = geology.compact(1, active)
    layer = geology.layer(1)
    assert target.dtype == against.dtype == np.float32
    assert np.array_equal(target, layer.target[active.index].astype(np.float32))
    assert np.array_equal(against, layer.against[active.index].astype(np.float32))
    # The same cells named again are the same set; other cells are another.
    assert ActiveCells.where(np.arange(GRID.count) % 3 == 0).key == active.key
    assert ActiveCells.where(np.arange(GRID.count) % 3 == 1).key != active.key


def test_the_active_cells_are_hashed_once_for_a_whole_build(monkeypatch):
    hashed = []
    blake2b = target_model.hashlib.blake2b

    def counting(*args, **kwargs):
        hashed.append(1)
        return blake2b(*args, **kwargs)

    monkeypatch.setattr(target_model.hashlib, "blake2b", counting)
    model, _ = _build(np.ones(GRID.count, bool))
    # 48 realisations of three sources: 144 lookups of stored layers.
    assert model.count == 48 and len(hashed) == 1


TYPES = ("skarn", "vein", "porphyry")
PRIOR = np.array([0.5, 0.3, 0.2])
#: Each type's probability of each of the three readings of the linked source.
ROWS = {
    "core": np.array([0.6, 0.1, 0.3]),
    "halo": np.array([0.3, 0.5, 0.4]),
    "silent": np.array([0.1, 0.4, 0.3]),
}


def _grouped(rng, shares):
    """A source of three readings, each with two options weighed 1:3 within it, the readings
    given ``shares`` of the source's weight."""

    layers, weights, labels, groups = [], [], [], []
    for group, share in shares.items():
        for k, within in enumerate((0.25, 0.75)):
            layers.append(
                BeliefLayer(
                    f"{group}{k}",
                    "magnetics",
                    "volume",
                    rng.uniform(0, 0.6, GRID.count),
                    rng.uniform(0, 0.3, GRID.count),
                )
            )
            weights.append(share * within)
            labels.append(f"{group}{k}")
            groups.append(group)
    return SourceModel("magnetics", layers, np.array(weights), labels, option_groups=groups)


def _mixture():
    return {group: float(PRIOR @ rows) for group, rows in ROWS.items()}


def _build_linked(count=60, seed=4):
    rng = np.random.default_rng(2)
    geology, (ip, _) = _sources(rng)
    magnetics = _grouped(rng, _mixture())
    model = build_realisations(
        GRID,
        below_ground=np.ones(GRID.count, bool),
        geology=geology,
        classes=np.zeros((2, GRID.count), dtype=np.int8),
        class_names=["rock"],
        sources=[ip, magnetics],
        count=count,
        belief_threshold=0.45,
        rng=np.random.default_rng(seed),
        deposit_types=DepositTypes(TYPES, PRIOR, {"magnetics": ROWS}),
    )
    return model, magnetics, ip


def test_a_linked_source_drawn_given_the_type_keeps_its_declared_weights_over_all_types():
    magnetics = _grouped(np.random.default_rng(3), _mixture())
    given = DepositTypes(TYPES, PRIOR, {"magnetics": ROWS}).option_weights(magnetics)
    assert given.sum(axis=1) == pytest.approx(np.ones(3))
    # The types' mixture of their rows is the source's own weights, option by option ...
    assert PRIOR @ given == pytest.approx(magnetics.option_weights)
    # ... and within a reading every type keeps the options' own 1:3.
    assert given[:, 1::2] == pytest.approx(3 * given[:, 0::2])
    model, magnetics, _ = _build_linked(count=3000)
    assert model.deposit_type is not None
    assert np.abs(np.bincount(model.deposit_type, minlength=3) - 3000 * PRIOR).max() <= 1
    drawn = np.bincount(model.draws["magnetics"], minlength=6) / 3000
    assert drawn == pytest.approx(magnetics.option_weights, abs=0.01)
    # Each type meets each reading as often as its row gives it, stratified within the type.
    groups = np.asarray(magnetics.option_groups)
    for k in range(len(TYPES)):
        options = model.draws["magnetics"][model.deposit_type == k]
        for group, rows in ROWS.items():
            share = np.isin(options, np.flatnonzero(groups == group)).mean()
            assert share == pytest.approx(rows[k], abs=2 / len(options))


def test_each_realisation_records_its_type_and_options_and_a_seed_repeats_them():
    first, _, _ = _build_linked(seed=4)
    again, _, _ = _build_linked(seed=4)
    other, _, _ = _build_linked(seed=5)
    assert first.deposit_types == TYPES
    assert first.deposit_type is not None and again.deposit_type is not None
    assert np.array_equal(first.deposit_type, again.deposit_type)
    assert all(np.array_equal(first.draws[n], again.draws[n]) for n in first.draws)
    assert np.array_equal(np.asarray(first.target), np.asarray(again.target))
    assert not np.array_equal(first.deposit_type, other.deposit_type)
    # The type leads each realisation's interpretation group, so an information gain is about
    # it as well as the readings.
    for r in range(first.count):
        label = first.group_names[first.groups[r]]
        assert label.startswith(f"deposit type={TYPES[first.deposit_type[r]]}; ")
    held = first.deposit_type == 0
    assert first.share_by_type(held) == {"skarn": 1.0, "vein": 0.0, "porphyry": 0.0}


def test_a_source_not_linked_is_drawn_by_its_own_weights_whatever_the_type():
    model, _, ip = _build_linked(count=3000)
    assert model.deposit_type is not None
    counts = np.bincount(model.draws["ip"], minlength=3)
    assert np.abs(counts - 3000 * ip.option_weights).max() <= 1
    for k in range(len(TYPES)):
        options = model.draws["ip"][model.deposit_type == k]
        shares = np.bincount(options, minlength=3) / len(options)
        assert shares == pytest.approx(ip.option_weights, abs=0.05)


def test_without_deposit_types_the_realisations_are_drawn_as_they_always_were():
    def former(weights_by_source, count, rng):
        # ``draw_options`` as it was written before deposit types existed.
        out = {}
        for name, weights in weights_by_source.items():
            p = np.asarray(weights, dtype=float)
            p = p / p.sum()
            positions = (rng.random() + np.arange(count)) / count
            chosen = np.minimum(np.searchsorted(np.cumsum(p), positions), len(p) - 1)
            out[name] = rng.permutation(chosen)
        return out

    model, every = _build(np.ones(GRID.count, bool), count=48, seed=9)
    expected = former({s.name: s.option_weights for s in every}, 48, np.random.default_rng(9))
    assert set(model.draws) == set(expected)
    assert all(np.array_equal(model.draws[n], expected[n]) for n in expected)
    assert model.deposit_type is None and model.deposit_types == ()
    assert model.share_by_type(np.ones(48, bool)) == {}
    assert not any("deposit type" in name for name in model.group_names)


def test_a_link_the_source_cannot_follow_is_refused():
    magnetics = _grouped(np.random.default_rng(3), _mixture())
    two = {"core": ROWS["core"], "halo": ROWS["halo"] + ROWS["silent"]}
    with pytest.raises(ValueError, match=r"does not name magnetics's \['silent'\]"):
        DepositTypes(TYPES, PRIOR, {"magnetics": two}).option_weights(magnetics)
    extra = {**ROWS, "silent": ROWS["silent"] * 0.5, "deep": ROWS["silent"] * 0.5}
    with pytest.raises(ValueError, match=r"names \['deep'\], which magnetics lacks"):
        DepositTypes(TYPES, PRIOR, {"magnetics": extra}).option_weights(magnetics)
    with pytest.raises(ValueError, match="sum to one"):
        DepositTypes(TYPES, PRIOR, {"magnetics": {**ROWS, "silent": ROWS["silent"] * 2}})
    plain = SourceModel("magnetics", magnetics.options, np.ones(6), magnetics.option_labels)
    with pytest.raises(ValueError, match="no option groups"):
        DepositTypes(TYPES, PRIOR, {"magnetics": ROWS}).option_weights(plain)
    geology, _ = _sources(np.random.default_rng(2))
    with pytest.raises(ValueError, match="linked to no declared source"):
        build_realisations(
            GRID,
            below_ground=np.ones(GRID.count, bool),
            geology=geology,
            classes=np.zeros((2, GRID.count), dtype=np.int8),
            class_names=["rock"],
            sources=[],
            count=8,
            belief_threshold=0.45,
            rng=np.random.default_rng(0),
            deposit_types=DepositTypes(TYPES, PRIOR, {"magnetics": ROWS}),
        )


def _replicated(count, replicates, seed=9, *, linked=False):
    rng = np.random.default_rng(2)
    geology, (ip, magnetics) = _sources(rng)
    types = None
    if linked:
        magnetics = _grouped(rng, _mixture())
        types = DepositTypes(TYPES, PRIOR, {"magnetics": ROWS})
    return build_realisations(
        GRID,
        below_ground=np.ones(GRID.count, bool),
        geology=geology,
        classes=np.zeros((2, GRID.count), dtype=np.int8),
        class_names=["rock"],
        sources=[ip, magnetics],
        count=count,
        belief_threshold=0.45,
        rng=np.random.default_rng(seed),
        deposit_types=types,
        replicates=replicates,
    )


def test_one_design_is_the_method_of_record_bit_for_bit_and_replicates_are_whole_designs():
    """DRL-03: the replicate sampler is off by default; one design draws what the method of
    record drew, and replicate designs are each stratified on their own."""

    from mining_pipeline.core.interpretation.target_model import PersistenceRule, persistence_rule

    model, _ = _build(np.ones(GRID.count, bool), count=48)
    again = _replicated(48, 1)
    assert np.array_equal(np.asarray(model.target), np.asarray(again.target))
    assert all(np.array_equal(model.draws[k], again.draws[k]) for k in model.draws)
    assert again.replicates == 1 and again.replicate_error is None
    rule = persistence_rule()
    assert rule.sampler == "systematic" and rule.designs == 1
    assert rule.whole(2101) == 2101 and rule.realisations(0.3) == 2100
    # Each design meets every option of a source as often as its weights give, within one draw.
    replicated = _replicated(60, 5)
    for design in range(5):
        rows = slice(12 * design, 12 * design + 12)
        counts = np.bincount(replicated.draws["magnetics"][rows], minlength=4)
        assert np.abs(counts - 3).max() == 0
    rule = PersistenceRule(0.01, 0.95, sampler="replicates", replicates=5)
    assert rule.whole(2101) == 2105 and rule.realisations(0.3) == 2100
    with pytest.raises(ValueError, match="designs of equal size"):
        _replicated(61, 5)
    with pytest.raises(ValueError, match="sampler is one of"):
        PersistenceRule(0.01, 0.95, sampler="halton")
    with pytest.raises(ValueError, match="at least two replicate designs"):
        PersistenceRule(0.01, 0.95, sampler="replicates", replicates=1)


def test_the_replicate_interval_is_the_t_interval_of_the_designs_persistences():
    from scipy.stats import t

    from mining_pipeline.core.interpretation.target_model import (
        PersistenceRule,
        decided_cells,
        persistence_errors,
    )

    model = _replicated(200, 10)
    dense = np.asarray(model.target, dtype=float)
    own = dense.reshape(10, 20, GRID.count).mean(axis=1)
    assert own.mean(axis=0) == pytest.approx(model.persistence)
    error = own.std(axis=0, ddof=1) / np.sqrt(10)
    assert model.replicate_error == pytest.approx(error)
    rule = PersistenceRule(0.01, 0.95, sampler="replicates", replicates=10)
    lower, upper, decided = decided_cells(model, 0.3, rule)
    half = t.ppf(0.975, 9) * error
    assert lower == pytest.approx(np.clip(model.persistence - half, 0, 1))
    assert upper == pytest.approx(np.clip(model.persistence + half, 0, 1))
    assert np.array_equal(decided, lower >= 0.3)
    assert persistence_errors(model, rule) == pytest.approx(error)
    # A cell every design agrees on has no spread: decided exactly where it lies.
    assert (error[(model.persistence == 0) | (model.persistence == 1)] == 0).all()
    # The rule and the draws must agree on how the realisations were drawn.
    with pytest.raises(ValueError, match="drawn as 10 design"):
        decided_cells(model, 0.3, PersistenceRule(0.01, 0.95))
    with pytest.raises(ValueError, match="drawn as 1 design"):
        decided_cells(_replicated(200, 1), 0.3, rule)
    # Linked to deposit types, each design draws its types stratified on its own.
    linked = _replicated(300, 5, linked=True)
    assert linked.deposit_type is not None
    for design in range(5):
        kinds = linked.deposit_type[60 * design : 60 * design + 60]
        assert np.abs(np.bincount(kinds, minlength=3) - 60 * PRIOR).max() <= 1
    assert linked.replicate_error is not None and linked.replicate_error.shape == (GRID.count,)


def test_the_persistence_record_names_the_band_a_heuristic_guard_and_the_replicates_not():
    from mining_pipeline.core.interpretation.target_model import PersistenceRule

    record = PersistenceRule(0.01, 0.95).record(0.3, 2100)
    assert "heuristic guard" in record["interval"] and record["designs"] == 1
    record = PersistenceRule(0.01, 0.95, sampler="replicates").record(0.3, 2100)
    assert record["sampler"] == "replicates" and record["designs"] == 20
    assert "20 independent replicate designs" in record["interval"]
