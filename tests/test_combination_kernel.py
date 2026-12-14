"""The realisations' belief combination compiled for every core gives every number the numpy
rules gave, bit for bit, on any number of threads, and refuses what they refused."""

from __future__ import annotations

import itertools
from concurrent.futures import ThreadPoolExecutor

import numba
import numpy as np
import pytest

from mining_pipeline.core.interpretation import combination_kernel
from mining_pipeline.core.interpretation.combination_kernel import (
    CombinedRealisations,
    combination_plan,
    combine_realisations,
)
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

#: More cells than one block and realisations over more than one call of the kernel, the last
#: partly filled.
CELLS = 7001
COUNT = 150
NAMES = ("geology", "structure", "ip", "magnetics", "surface", "satellite")
#: Groups as ``combine_sources`` reads them: a pair, a group of one put back at the end, a group
#: naming a source twice, a group naming a source an earlier group took, and none.
DEPENDENT = {
    "independent": (),
    "pair": (("ip", "magnetics"),),
    "several": (("ip", "magnetics"), ("surface",), ("satellite", "structure", "satellite")),
    "overlapping": (("ip", "magnetics", "surface"), ("magnetics", "geology")),
}


def _numpy_combination(
    every, draws, family, families, active, bits, *, threshold, dependent, progress=None
):
    """``build_realisations``' loop as numpy ran it before the kernel, layer by layer through
    ``combine_sources``."""

    names = [source.name for source in every]
    size = active.index.size
    cells = bits.shape[1] * 8
    target = PackedTargets(bits, cells)
    family_target = np.zeros((families, len(every)))
    family_belief = np.zeros(families)
    reached = np.zeros(cells, dtype=bool)
    reached_sum = np.zeros(size, dtype=np.int64)
    belief_sum = np.zeros(size)
    plausibility_sum = np.zeros(size)
    conflict_sum = np.zeros(size)
    target_means = {name: np.zeros(size) for name in names}
    against_means = {name: np.zeros(size) for name in names}
    cell_largest = {name: np.zeros(size, dtype=np.float32) for name in names}
    largest_belief = np.zeros(size)
    for r in range(len(family)):
        layers = []
        f = int(family[r])
        for k, source in enumerate(every):
            option = int(draws[source.name][r])
            flat_target, flat_against = source.compact(option, active)
            if source.scale != 1.0:
                flat_target = flat_target * np.float32(source.scale)
            if source.against_scale != 1.0:
                flat_against = flat_against * np.float32(source.against_scale)
            layers.append(
                BeliefLayer(
                    source.option_labels[option], source.name, "volume", flat_target, flat_against
                )
            )
            target_means[source.name] += flat_target
            against_means[source.name] += flat_against
            if flat_target.size:
                family_target[f, k] = max(family_target[f, k], float(flat_target.max()))
                np.maximum(cell_largest[source.name], flat_target, out=cell_largest[source.name])
        combined = combine_sources(layers, dependent=dependent)
        if combined.belief.size:
            family_belief[f] = max(family_belief[f], float(combined.belief.max()))
        hit = combined.belief >= threshold
        reached[active.index] = hit
        target.set_row(r, reached)
        reached_sum += hit
        belief_sum += combined.belief
        plausibility_sum += combined.plausibility
        conflict_sum += combined.conflict
        np.fmax(largest_belief, combined.belief, out=largest_belief)
    return CombinedRealisations(
        reached_sum,
        belief_sum,
        plausibility_sum,
        conflict_sum,
        np.array([target_means[name] for name in names]).reshape(len(names), size),
        np.array([against_means[name] for name in names]).reshape(len(names), size),
        np.array([cell_largest[name] for name in names]).reshape(len(names), size),
        family_target,
        family_belief,
        largest_belief,
    )


def _layer(rng, name, cells, *, seen, nan=False):
    """Masses a source could hold: cells it cannot see, cells it commits wholly for or against,
    cells it commits wholly but split (nothing left uncommitted) and graded cells."""

    favour = rng.random(cells)
    reliability = rng.uniform(0.3, 1.0)
    look = rng.random(cells) < seen
    target = np.where(look, reliability * favour, 0.0)
    against = np.where(look, reliability * (1.0 - favour), 0.0)
    kind = rng.random(cells)
    target[look & (kind < 0.04)], against[look & (kind < 0.04)] = 1.0, 0.0
    target[look & (kind > 0.96)], against[look & (kind > 0.96)] = 0.0, 1.0
    split = look & (kind > 0.5) & (kind < 0.53)
    target[split], against[split] = 0.4, 0.6
    if nan:
        target[rng.random(cells) < 0.01] = np.nan
    return BeliefLayer(name, name, "volume", target, against)


def _sources(seed, *, cells=CELLS, nan=False):
    rng = np.random.default_rng(seed)
    scales = {"ip": (0.8, 0.5), "magnetics": (1.0, 0.5), "surface": (0.6, 0.5)}
    every = []
    for k, name in enumerate(NAMES):
        options = 3 + k % 3
        layers = [
            _layer(rng, name, cells, seen=0.3 + 0.1 * k, nan=nan and name == "ip")
            for _ in range(options)
        ]
        scale, against_scale = scales.get(name, (1.0, 1.0))
        every.append(
            SourceModel(
                name,
                layers,
                np.ones(options),
                [f"{name}-{o}" for o in range(options)],
                scale=scale,
                against_scale=against_scale,
            )
        )
    # Complete conflict: a geology option and a structure option, neither discounted, commit
    # wholly against each other in the same cells, and the first ten realisations draw both.
    clash = rng.random(cells) < 0.05
    geology, structure = every[0].options[0], every[1].options[0]
    assert isinstance(geology, BeliefLayer) and isinstance(structure, BeliefLayer)
    geology.target[clash], geology.against[clash] = 1.0, 0.0
    structure.target[clash], structure.against[clash] = 0.0, 1.0
    below = rng.random(cells) < 0.8
    draws = {source.name: rng.integers(0, len(source.options), COUNT) for source in every}
    draws["geology"][:10] = 0
    draws["structure"][:10] = 0
    family = rng.integers(0, 3, COUNT)
    return every, draws, family, ActiveCells.where(below)


def _both(every, draws, family, active, dependent, *, threshold=0.5):
    cells = int(active.index.max()) + 1 if active.index.size else 8
    expected_bits = PackedTargets.empty(len(family), cells).bits
    found_bits = PackedTargets.empty(len(family), cells).bits
    expected = _numpy_combination(
        every, draws, family, 3, active, expected_bits, threshold=threshold, dependent=dependent
    )
    found = combine_realisations(
        every, draws, family, 3, active, found_bits, threshold=threshold, dependent=dependent
    )
    return expected, found, expected_bits, found_bits


FIELDS = (
    "reached",
    "belief",
    "plausibility",
    "conflict",
    "target",
    "against",
    "largest",
    "family_target",
    "family_belief",
    "largest_belief",
)


def _assert_same(expected, found):
    for name in FIELDS:
        old, new = getattr(expected, name), getattr(found, name)
        assert old.shape == new.shape and old.dtype == new.dtype, name
        assert np.array_equal(old, new, equal_nan=True), name
        both = np.isfinite(old) & np.isfinite(new)
        assert np.abs(old[both].astype(float) - new[both].astype(float)).max(initial=0.0) == 0.0


@pytest.mark.parametrize("declared", sorted(DEPENDENT))
@pytest.mark.parametrize("seed", [3, 11])
def test_the_compiled_combination_gives_the_numpy_rules_numbers_bit_for_bit(declared, seed):
    every, draws, family, active = _sources(seed)
    expected, found, expected_bits, found_bits = _both(
        every, draws, family, active, DEPENDENT[declared]
    )
    _assert_same(expected, found)
    # The same cells reach the cutoff in every realisation.
    assert np.array_equal(expected_bits, found_bits)
    assert 0 < found.reached.sum() < COUNT * active.index.size
    # The first realisation meets complete conflict: it keeps no mass in some cells.
    first = [
        BeliefLayer(
            source.name, source.name, "volume", *source.compact(int(draws[source.name][0]), active)
        )
        for source in every
    ]
    scaled = [
        BeliefLayer(
            layer.name,
            layer.source,
            "volume",
            layer.target * np.float32(source.scale),
            layer.against * np.float32(source.against_scale),
        )
        for layer, source in zip(first, every, strict=True)
    ]
    assert (combine_sources(scaled, dependent=DEPENDENT[declared]).conflict == 1.0).any()


def test_a_group_may_name_a_group_merged_before_it_and_a_merged_key_may_replace_a_source():
    every, draws, family, active = _sources(5)
    # "ip&magnetics" is also the key the first group merges under, which then takes the
    # source's place; the second group names it.
    every[4] = SourceModel(
        "ip&magnetics", every[4].options, every[4].option_weights, every[4].option_labels
    )
    draws["ip&magnetics"] = draws.pop("surface")
    dependent = (("ip", "magnetics"), ("ip&magnetics", "satellite"))
    plan = combination_plan([source.name for source in every], dependent)
    assert plan.cautious == ((2, 3), (6, 5))
    assert plan.order == (0, 1, 7)
    expected, found, expected_bits, found_bits = _both(every, draws, family, active, dependent)
    _assert_same(expected, found)
    assert np.array_equal(expected_bits, found_bits)


def test_masses_that_are_not_numbers_pass_through_as_the_numpy_rules_pass_them():
    every, draws, family, active = _sources(7, nan=True)
    dependent = (("ip", "magnetics"),)
    expected, found, expected_bits, found_bits = _both(every, draws, family, active, dependent)
    assert np.isnan(found.target).any() and np.isnan(found.largest).any()
    _assert_same(expected, found)
    assert np.array_equal(expected_bits, found_bits)


def test_the_numbers_do_not_depend_on_the_threads_or_on_combinations_side_by_side():
    every, draws, family, active = _sources(13)
    dependent = DEPENDENT["several"]
    cells = int(active.index.max()) + 1

    def run(threads):
        if threads:
            numba.set_num_threads(threads)
        bits = PackedTargets.empty(COUNT, cells).bits
        found = combine_realisations(
            every, draws, family, 3, active, bits, threshold=0.5, dependent=dependent
        )
        return found, bits

    default = numba.get_num_threads()
    try:
        alone, alone_bits = run(1)
        for threads in {2, default}:
            found, bits = run(threads)
            _assert_same(alone, found)
            assert np.array_equal(alone_bits, bits)
    finally:
        numba.set_num_threads(default)
    with ThreadPoolExecutor(max_workers=3) as pool:
        for found, bits in pool.map(run, [0, 0, 0]):
            _assert_same(alone, found)
            assert np.array_equal(alone_bits, bits)


def test_blocks_start_where_a_byte_of_the_packed_table_starts():
    rng = np.random.default_rng(1)
    index = np.flatnonzero(rng.random(40_000) < 0.6)
    starts = combination_kernel._blocks(index, 1000)
    assert starts[0] == 0 and starts[-1] == index.size
    assert (np.diff(starts) > 0).all() and len(starts) > 10
    inner = starts[1:-1]
    assert ((index[inner] >> 3) != (index[inner - 1] >> 3)).all()
    assert combination_kernel._blocks(np.zeros(0, dtype=np.int64)).tolist() == [0]


@pytest.mark.parametrize(
    ("target", "against", "message", "pooled"),
    [
        ([-0.1], [0.2], "belief masses cannot be negative", False),
        ([0.7], [0.4], "committed mass exceeds one in some cell", False),
        # In single precision these add to the largest number not over 1 + 1e-6; in double
        # precision, as the source is pooled, they add to more.
        (
            [np.float32(0.5 + 8 * 2**-24)],
            [np.float32(0.5 + 9 * 2**-24)],
            "committed mass exceeds one in some cell",
            True,
        ),
    ],
)
def test_masses_a_layer_refuses_are_refused_with_its_message(target, against, message, pooled):
    from mining_pipeline.core.interpretation.volume_stack import pool_source

    masses = (np.array(target, dtype=np.float32), np.array(against, dtype=np.float32))
    if pooled:
        # The layer accepts them; only pooling the source refuses them.
        with pytest.raises(ValueError, match=message):
            pool_source([BeliefLayer("probe", "ip", "volume", *masses)])
    else:
        with pytest.raises(ValueError, match=message):
            BeliefLayer("probe", "ip", "volume", *masses)
    every, draws, family, active = _sources(17)
    # Option 1 of the IP (index 2), at scale 1, first drawn after other realisations combine.
    ip = every[2]
    stored = {}
    for option in range(len(ip.options)):
        t, a = ip.compact(option, active)
        stored[option] = (t.copy(), a.copy())
    t, a = stored[1]
    t[:1], a[:1] = np.float32(target[0]), np.float32(against[0])
    stored[1] = (t, a)
    unit = SourceModel("ip", ip.options, ip.option_weights, ip.option_labels)
    unit.compact = lambda option, cells: stored[option]  # ty: ignore[invalid-assignment]
    every[2] = unit
    draws["ip"][:20] = 0
    draws["ip"][20] = 1
    cells = int(active.index.max()) + 1
    with pytest.raises(ValueError) as old:
        _numpy_combination(
            every, draws, family, 3, active, PackedTargets.empty(COUNT, cells).bits,
            threshold=0.5, dependent=(),
        )  # fmt: skip
    with pytest.raises(ValueError) as new:
        combine_realisations(
            every, draws, family, 3, active, PackedTargets.empty(COUNT, cells).bits,
            threshold=0.5, dependent=(),
        )  # fmt: skip
    assert str(new.value) == str(old.value) == f"ip-1: {message}"


GRID = VoxelGrid(origin=(0.0, 0.0, 0.0), cell=10.0, shape=(13, 11, 9))


def _build(monkeypatch, combine, *, dependent, linked):
    rng = np.random.default_rng(23)
    every = []
    for name in ("geology", "ip", "magnetics", "surface"):
        options = 4
        layers = [_layer(rng, name, GRID.count, seen=0.6) for _ in range(options)]
        groups = ["core", "core", "halo", "silent"] if name == "magnetics" else None
        every.append(
            SourceModel(
                name,
                layers,
                np.ones(options),
                [f"{name}-{o}" for o in range(options)],
                option_groups=groups,
                scale=0.7 if name == "surface" else 1.0,
                against_scale=0.5 if name in ("ip", "magnetics") else 1.0,
            )
        )
    types = None
    if linked:
        rows = {
            "core": np.array([0.7, 0.2]),
            "halo": np.array([0.2, 0.3]),
            "silent": np.array([0.1, 0.5]),
        }
        types = DepositTypes(("skarn", "vein"), np.array([0.6, 0.4]), {"magnetics": rows})
    monkeypatch.setattr(combination_kernel, "combine_realisations", combine)
    return build_realisations(
        GRID,
        below_ground=rng.random(GRID.count) < 0.7,
        geology=every[0],
        classes=np.zeros((4, GRID.count), dtype=np.int8),
        class_names=["rock"],
        sources=every[1:],
        count=90,
        belief_threshold=0.45,
        rng=np.random.default_rng(5),
        dependent=dependent,
        deposit_types=types,
    )


@pytest.mark.parametrize(("dependent", "linked"), [((), False), ((("ip", "magnetics"),), True)])
def test_a_built_model_is_the_one_the_numpy_loop_built(monkeypatch, dependent, linked):
    found = _build(monkeypatch, combine_realisations, dependent=dependent, linked=linked)
    expected = _build(monkeypatch, _numpy_combination, dependent=dependent, linked=linked)
    assert np.array_equal(expected.target.bits, found.target.bits)
    for name in ("belief_mean", "plausibility_mean", "conflict_mean", "persistence"):
        assert np.array_equal(getattr(expected, name), getattr(found, name)), name
    for name in ("source_target_mean", "source_against_mean"):
        old, new = getattr(expected, name), getattr(found, name)
        assert old.keys() == new.keys()
        assert all(np.array_equal(old[key], new[key]) for key in old), name
    assert expected.source_largest_target == found.source_largest_target
    assert expected.family_largest_target == found.family_largest_target
    assert expected.family_largest_belief == found.family_largest_belief
    assert expected.largest_in_one_cell == found.largest_in_one_cell
    assert found.persistence.max() > 0.0 and found.largest_in_one_cell > 0.45


@pytest.mark.parametrize("dependent", [(), (("a", "b"),)])
def test_the_compiled_combination_leaves_a_cell_in_complete_conflict_uncommitted(dependent):
    # Audit DRL-02: a wholly for, b wholly against and c partly for, in every order. The cell's
    # conflict is complete, so no realisation reaches the cutoff there and its belief stays nil.
    masses = {"a": (1.0, 0.0), "b": (0.0, 1.0), "c": (0.75, 0.0)}
    active = ActiveCells.where(np.ones(8, bool))
    for order in itertools.permutations("abc"):
        every = [
            SourceModel(
                name,
                [
                    BeliefLayer(
                        name,
                        name,
                        "volume",
                        np.full(8, masses[name][0], np.float32),
                        np.full(8, masses[name][1], np.float32),
                    )
                ],
                np.ones(1),
                [name],
            )
            for name in order
        ]
        draws = {name: np.zeros(4, dtype=np.int64) for name in order}
        bits = PackedTargets.empty(4, 8).bits
        found = combine_realisations(
            every,
            draws,
            np.zeros(4, dtype=np.int64),
            1,
            active,
            bits,
            threshold=0.5,
            dependent=dependent,
        )
        assert (found.conflict == 4.0).all()
        assert (found.belief == 0.0).all() and (found.plausibility == 4.0).all()
        assert (found.reached == 0).all() and not bits.any()
