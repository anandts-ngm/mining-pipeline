import numpy as np
import pytest

from mining_pipeline.core.interpretation import target_model
from mining_pipeline.core.interpretation.target_model import (
    ActiveCells,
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
