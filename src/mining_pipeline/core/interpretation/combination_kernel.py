"""Every realisation's combination of belief masses, cell by cell on every core.

``target_model.build_realisations`` combines each realisation's sources as
``volume_stack.combine_sources`` does (the cautious rule within each dependent group, then
Dempster's rule across what is left) and sums, cell by cell, what the target model reports: how
often the belief reaches the cutoff, the mean belief, plausibility and conflict, each source's
mean masses and its largest target mass. Written as numpy, one realisation at a time, every
step of the rules made a temporary as large as the grid, on one core: about a minute and a half
for each target model, and a drill calculation builds one for the run and one for every
sensitivity variant: 15 to 17 of the 38 to 41 minutes of the Buduunkhad BT-1 and Altan Jim
calculations profiled on 2 December 2026.

:func:`combine_realisations` does the same arithmetic in one compiled loop, parallel over
blocks of cells. Each step of the rules runs over every cell of a block before the next, so the
compiler takes several cells at once, and each cell sees the operations ``combine_sources``
applies to it in the same order and at the same precision; every sum takes the realisations in
their order. Every number is therefore the one the numpy rules give, bit for bit, on any number
of threads. Blocks start where a byte of the packed target table starts
(``target_model.PackedTargets``), so no two threads write one byte. The options' masses reach
the compiled loop as a typed list of the arrays each source already stores, without a copy.

The kernel runs on Numba's threads: every logical core unless ``NUMBA_NUM_THREADS`` sets fewer
when the process starts, or the calling thread has set fewer (``numba.set_num_threads``). One
kernel runs at a time in a process, so hold-out folds combining side by side in threads take the
cores in turn rather than each starting a full set of threads. The drill calculation declares no
thread count of its own: the count changes no number. The compiled code is cached beside the
module, as the gamma-ray kernels' is, so a run compiles it only after the module changes.

What ``BeliefLayer`` refuses is refused here too, with the same message and at the same
realisation: each option's masses are checked as the realisation that first draws it would
build its layer (negative masses, committed mass over one in single precision, then over one
again when the source is pooled in double precision), and a cautious group whose result would
fail the same check is combined again by ``combine_sources``, which raises.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

import numba
import numpy as np

from mining_pipeline.core.interpretation.volume_stack import (
    BeliefLayer,
    combine_sources,
    pool_source,
)

if TYPE_CHECKING:
    from mining_pipeline.core.interpretation.target_model import ActiveCells, SourceModel

__all__ = [
    "BLOCK_CELLS",
    "CHUNK_REALISATIONS",
    "CombinationPlan",
    "CombinedRealisations",
    "combination_plan",
    "combine_realisations",
]

#: Active cells one thread combines at a time. A block's sums and its sources' masses for one
#: realisation stay in the core's cache while the block's realisations are taken in turn.
BLOCK_CELLS = 2048
#: Realisations combined in one call of the kernel; their options are built before the call.
CHUNK_REALISATIONS = 64

# numba.prange is declared as a class but is a range at run time (as in core/magnetics/tiling.py).
_prange = cast(Callable[[int], range], numba.prange)

#: Combination kernels run one at a time in a process (see the module).
_KERNEL = threading.Lock()


@dataclass(frozen=True)
class CombinationPlan:
    """The layers ``combine_sources`` combines and in what order, by index.

    Layers ``0 .. sources - 1`` are the sources. Each entry of ``cautious`` lists the layers one
    dependent group combines by the cautious rule, and makes layer ``sources + j``; it also
    multiplies the mass kept by the Dempster combination of the same layers, in that order.
    ``order`` lists the layers Dempster's rule then combines, in turn.
    """

    sources: int
    cautious: tuple[tuple[int, ...], ...]
    order: tuple[int, ...]


def combination_plan(sources: Sequence[str], dependent: Sequence[Sequence[str]]) -> CombinationPlan:
    """The plan of ``combine_sources`` for one layer of each of ``sources``, in that order.

    The groups are taken exactly as ``combine_sources`` takes them, a dictionary of layers by
    source key and all: a group of fewer than two sources still left puts them back at the end
    of the order, a merged group enters at the end under its members' keys joined by ``&``, and
    a group may name a merged group's key. The order of Dempster's rule changes its last bits, so
    the plan keeps it.
    """

    keys = list(sources)
    if len(set(keys)) != len(keys):
        raise ValueError("a combination plan takes one layer per source")
    pooled = {name: layer for layer, name in enumerate(keys)}
    cautious: list[tuple[int, ...]] = []
    for group in dependent:
        members = [pooled.pop(name) for name in dict.fromkeys(group) if name in pooled]
        if len(members) < 2:
            pooled.update({keys[member]: member for member in members})
            continue
        merged = "&".join(keys[member] for member in members)
        pooled[merged] = len(keys)
        keys.append(merged)
        cautious.append(tuple(members))
    return CombinationPlan(len(sources), tuple(cautious), tuple(pooled.values()))


@dataclass(frozen=True)
class CombinedRealisations:
    """What :func:`combine_realisations` sums over the realisations, on the active cells.

    ``reached`` counts the realisations whose belief reaches the cutoff in each cell;
    ``belief``, ``plausibility`` and ``conflict`` are sums over the realisations; ``target`` and
    ``against`` are (sources, cells) sums of each source's masses and ``largest`` each source's
    largest target mass in each cell, in single precision. ``family_target`` is (families,
    sources), each source's largest target mass in any cell of the family's realisations, and
    ``family_belief`` the largest combined belief. ``largest_belief`` is each cell's largest combined
    belief over the realisations, a belief that is not a number left out.
    """

    reached: np.ndarray
    belief: np.ndarray
    plausibility: np.ndarray
    conflict: np.ndarray
    target: np.ndarray
    against: np.ndarray
    largest: np.ndarray
    family_target: np.ndarray
    family_belief: np.ndarray
    largest_belief: np.ndarray


@numba.njit(cache=True, nogil=True)
def _dempster(target_mass, against_mass, layers, first, last, target, against, kept):
    """``volume_stack._dempster`` over ``layers[first:last]``, cell by cell of a block, into
    ``target``, ``against`` and ``kept``."""

    width = target.shape[0]
    for cell in range(width):
        target[cell] = 0.0
        against[cell] = 0.0
        kept[cell] = 1.0
    for position in range(first, last):
        layer_target = target_mass[layers[position]]
        layer_against = against_mass[layers[position]]
        for cell in range(width):
            held_target = target[cell]
            held_against = against[cell]
            theta = 1.0 - held_target - held_against
            theta_layer = 1.0 - layer_target[cell] - layer_against[cell]
            conflict = held_target * layer_against[cell] + held_against * layer_target[cell]
            raw_target = (
                held_target * layer_target[cell]
                + held_target * theta_layer
                + theta * layer_target[cell]
            )
            raw_against = (
                held_against * layer_against[cell]
                + held_against * theta_layer
                + theta * layer_against[cell]
            )
            normaliser = 1.0 - conflict
            defined = normaliser > 1e-12 and kept[cell] > 0.0
            safe = normaliser if defined else 1.0
            target[cell] = raw_target / safe if defined else 0.0
            against[cell] = raw_against / safe if defined else 0.0
            kept[cell] = kept[cell] * (normaliser if defined else 0.0)


@numba.njit(cache=True, nogil=True)
def _cautious(target_mass, against_mass, layers, first, last, made, weight_target, weight_against):
    """``volume_stack.cautious_combination`` over ``layers[first:last]``, cell by cell of a
    block, into layer ``made``; returns bit 2 where a mass is negative and bit 4 where the
    committed mass exceeds one, as ``BeliefLayer`` refuses them."""

    width = weight_target.shape[0]
    for cell in range(width):
        weight_target[cell] = 1.0
        weight_against[cell] = 1.0
    for position in range(first, last):
        layer_target = target_mass[layers[position]]
        layer_against = against_mass[layers[position]]
        for cell in range(width):
            theta = 1.0 - layer_target[cell] - layer_against[cell]
            # numpy's clip to [0, 1], which leaves a value that is not a number as it is.
            theta = theta if (theta > 0.0 or theta != theta) else 0.0
            theta = theta if (theta < 1.0 or theta != theta) else 1.0
            total = theta + layer_target[cell]
            weight = theta / (total if total > 0.0 else 1.0) if total > 0.0 else 1.0
            # numpy's minimum: the first where it is no larger or not a number.
            held = weight_target[cell]
            weight_target[cell] = held if (held <= weight or held != held) else weight
            total = theta + layer_against[cell]
            weight = theta / (total if total > 0.0 else 1.0) if total > 0.0 else 1.0
            held = weight_against[cell]
            weight_against[cell] = held if (held <= weight or held != held) else weight
    merged_target = target_mass[made]
    merged_against = against_mass[made]
    flag = 0
    for cell in range(width):
        raw_target = (1.0 - weight_target[cell]) * weight_against[cell]
        raw_against = weight_target[cell] * (1.0 - weight_against[cell])
        normaliser = 1.0 - (1.0 - weight_target[cell]) * (1.0 - weight_against[cell])
        defined = normaliser > 1e-12
        safe = normaliser if defined else 1.0
        made_target = raw_target / safe if defined else 0.0
        made_against = raw_against / safe if defined else 0.0
        merged_target[cell] = made_target
        merged_against[cell] = made_against
        if made_target < 0.0 or made_against < 0.0:
            flag |= 2
        if made_target + made_against > 1.0 + 1e-6:
            flag |= 4
    return flag


@numba.njit(parallel=True, cache=True, nogil=True)
def _combine(
    targets,
    againsts,
    slots,
    scale,
    against_scale,
    group_starts,
    group_layers,
    order,
    threshold,
    starts,
    cells,
    first_row,
    bits,
    reached,
    belief,
    plausibility,
    conflict,
    target_sum,
    against_sum,
    largest,
    largest_belief,
    highest,
    flags,
):
    """Combine realisations ``first_row ..`` (one per column of ``slots``) into the sums.

    ``targets`` and ``againsts`` hold every option's masses on the active cells; ``slots[s, r]``
    is the option source ``s`` takes in the chunk's realisation ``r``. ``highest[block, r]`` is
    the largest belief of a block's cells, and bit 1 of ``flags[block, r]`` marks a belief that
    is not a number, bits 2 and 4 a cautious group's mass that ``BeliefLayer`` would refuse.

    Each step of the rules runs over every cell of a block before the next step, so the
    compiler can take several cells at once; every cell still sees the steps in the order the
    numpy rules take them, at the same precision.
    """

    sources = slots.shape[0]
    rows = slots.shape[1]
    groups = group_starts.shape[0] - 1
    for block in _prange(starts.shape[0] - 1):
        first = starts[block]
        last = starts[block + 1]
        width = last - first
        target_mass = np.empty((sources + groups, width))
        against_mass = np.empty((sources + groups, width))
        target = np.empty(width)
        against = np.empty(width)
        normalised = np.empty(width)
        kept = np.empty(width)
        own_reached = reached[first:last]
        own_belief = belief[first:last]
        own_plausibility = plausibility[first:last]
        own_conflict = conflict[first:last]
        own_most = largest_belief[first:last]
        own_cells = cells[first:last]
        for row in range(rows):
            for source in range(sources):
                option_target = targets[slots[source, row]][first:last]
                option_against = againsts[slots[source, row]][first:last]
                target_scale = scale[source]
                against_scale_ = against_scale[source]
                layer_target = target_mass[source]
                layer_against = against_mass[source]
                summed_target = target_sum[source, first:last]
                summed_against = against_sum[source, first:last]
                most = largest[source, first:last]
                for cell in range(width):
                    target32 = option_target[cell] * target_scale
                    against32 = option_against[cell] * against_scale_
                    layer_target[cell] = np.float64(target32)
                    layer_against[cell] = np.float64(against32)
                    summed_target[cell] += np.float64(target32)
                    summed_against[cell] += np.float64(against32)
                    # numpy's maximum: the value held where it is no smaller or not a number.
                    held = most[cell]
                    most[cell] = held if (held >= target32 or held != held) else target32
            flag = 0
            for cell in range(width):
                kept[cell] = 1.0
            for group in range(groups):
                start = group_starts[group]
                stop = group_starts[group + 1]
                made = sources + group
                flag |= _cautious(
                    target_mass, against_mass, group_layers, start, stop, made, target, against
                )
                _dempster(
                    target_mass,
                    against_mass,
                    group_layers,
                    start,
                    stop,
                    target,
                    against,
                    normalised,
                )
                for cell in range(width):
                    kept[cell] = kept[cell] * normalised[cell]
            _dempster(target_mass, against_mass, order, 0, len(order), target, against, normalised)
            top = -np.inf
            for cell in range(width):
                kept[cell] = kept[cell] * normalised[cell]
                if not kept[cell] > 0.0:
                    target[cell] = 0.0
                    against[cell] = 0.0
                own_belief[cell] += target[cell]
                own_plausibility[cell] += 1.0 - against[cell]
                own_conflict[cell] += 1.0 - kept[cell]
                if target[cell] != target[cell]:
                    flag |= 1
                else:
                    if target[cell] > top:
                        top = target[cell]
                    if target[cell] > own_most[cell]:
                        own_most[cell] = target[cell]
            for cell in range(width):
                if target[cell] >= threshold:
                    own_reached[cell] += 1
                    index = own_cells[cell]
                    bits[first_row + row, index >> 3] |= 1 << (index & 7)
            highest[block, row] = top
            flags[block, row] = flag


@numba.njit(cache=True, nogil=True)
def _check(target, against, target_scale, against_scale):
    """What a realisation's layer of one option would refuse, from its stored masses and the
    source's discounting: bit 1 a negative mass, bit 2 committed mass over one as the layer adds
    it in single precision (``BeliefLayer``) and bit 4 as pooling adds it in double precision
    (``pool_source``); bit 8 a target mass that is not a number. Also the largest target mass."""

    flag = 0
    top = np.float32(-np.inf)
    for cell in range(target.shape[0]):
        layer_target = target[cell] * target_scale
        layer_against = against[cell] * against_scale
        if layer_target < 0.0 or layer_against < 0.0:
            flag |= 1
        if layer_target + layer_against > 1.0 + 1e-6:
            flag |= 2
        if np.float64(layer_target) + np.float64(layer_against) > 1.0 + 1e-6:
            flag |= 4
        if layer_target != layer_target:
            flag |= 8
        elif layer_target > top:
            top = layer_target
    return flag, top


def _blocks(index: np.ndarray, size: int = BLOCK_CELLS) -> np.ndarray:
    """Block boundaries over the active cells (``index``, rising flat indices), about ``size``
    apart, each where a byte of the packed table starts; the last is the count of cells."""

    count = int(index.size)
    if count == 0:
        return np.zeros(1, dtype=np.int64)
    byte = index >> 3
    new = np.flatnonzero(byte[1:] != byte[:-1]) + 1
    found = np.searchsorted(new, np.arange(size, count, size))
    inner = np.unique(new[found[found < new.size]])
    return np.concatenate([[0], inner, [count]]).astype(np.int64)


@dataclass(frozen=True, eq=False)
class _Option:
    """One drawn option of one source: where the kernel finds its masses, its largest target
    mass as its layer holds it (read only where there are cells), and what pooling the source
    refuses."""

    slot: int
    largest: float
    pooled: ValueError | None


def combine_realisations(
    sources: Sequence[SourceModel],
    draws: Mapping[str, np.ndarray],
    family: np.ndarray,
    families: int,
    active: ActiveCells,
    bits: np.ndarray,
    *,
    threshold: float,
    dependent: Sequence[Sequence[str]] = (),
    progress: Callable[[int, int], None] | None = None,
) -> CombinedRealisations:
    """Combine every realisation's options of ``sources`` on the ``active`` cells.

    ``draws`` gives each source's option in each realisation and ``family`` each realisation's
    family, an index below ``families``. Each realisation's targets (cells whose belief reaches
    ``threshold``) are set in its row of ``bits``, the zeroed table of
    :class:`~mining_pipeline.core.interpretation.target_model.PackedTargets`. ``dependent``
    names the groups combined by the cautious rule first, as ``combine_sources`` reads them.
    """

    from numba import types
    from numba.typed import List

    names = [source.name for source in sources]
    plan = combination_plan(names, dependent)
    count = len(family)
    size = int(active.index.size)
    starts = _blocks(active.index)
    blocks = len(starts) - 1
    group_starts = np.cumsum([0, *(len(group) for group in plan.cautious)]).astype(np.int64)
    group_layers = np.array([layer for group in plan.cautious for layer in group], dtype=np.int64)
    order = np.array(plan.order, dtype=np.int64)
    scale = np.array([source.scale for source in sources], dtype=np.float32)
    against_scale = np.array([source.against_scale for source in sources], dtype=np.float32)
    cells = np.ascontiguousarray(active.index, dtype=np.int64)
    array = types.Array(types.float32, 1, "C")
    targets = List.empty_list(array)
    againsts = List.empty_list(array)
    options: dict[tuple[int, int], _Option] = {}

    def prepare(source: SourceModel, option: int) -> _Option:
        flat_target, flat_against = source.compact(option, active)
        if flat_target.dtype != np.float32 or flat_against.dtype != np.float32:
            raise TypeError(f"{source.name}: stored masses must be single precision")
        flags, top = _check(
            flat_target, flat_against, np.float32(source.scale), np.float32(source.against_scale)
        )
        pooled = None
        if flags & 7 or flat_target.shape != flat_against.shape or not source.name:
            # What the realisation's own layer and its pooling refuse, with their messages.
            layer_target, layer_against = flat_target, flat_against
            if source.scale != 1.0:
                layer_target = flat_target * np.float32(source.scale)
            if source.against_scale != 1.0:
                layer_against = flat_against * np.float32(source.against_scale)
            label = source.option_labels[option]
            layer = BeliefLayer(label, source.name, "volume", layer_target, layer_against)
            try:
                pool_source([layer])
            except ValueError as error:
                pooled = error
            if pooled is None:
                raise RuntimeError(f"{label}: the masses were flagged but the layer accepts them")
        targets.append(np.ascontiguousarray(flat_target))
        againsts.append(np.ascontiguousarray(flat_against))
        largest = np.nan if flags & 8 else float(top)
        return _Option(len(targets) - 1, largest, pooled)

    def touch(row: int) -> None:
        # A realisation builds and checks its layers in source order, then pools them.
        chosen = [int(draws[name][row]) for name in names]
        for k, (source, option) in enumerate(zip(sources, chosen, strict=True)):
            if (k, option) not in options:
                options[k, option] = prepare(source, option)
        for k, option in enumerate(chosen):
            error = options[k, option].pooled
            if error is not None:
                raise error

    reached = np.zeros(size, dtype=np.int64)
    belief = np.zeros(size)
    plausibility = np.zeros(size)
    conflict = np.zeros(size)
    target = np.zeros((len(sources), size))
    against = np.zeros((len(sources), size))
    largest = np.zeros((len(sources), size), dtype=np.float32)
    largest_belief = np.zeros(size)
    family_target = np.zeros((families, len(sources)))
    family_belief = np.zeros(families)
    for start in range(0, count, CHUNK_REALISATIONS):
        stop = min(count, start + CHUNK_REALISATIONS)
        for row in range(start, stop):
            touch(row)
        slots = np.array(
            [
                [options[k, int(draws[name][row])].slot for row in range(start, stop)]
                for k, name in enumerate(names)
            ],
            dtype=np.int64,
        ).reshape(len(sources), stop - start)
        highest = np.full((blocks, stop - start), -np.inf)
        flags = np.zeros((blocks, stop - start), dtype=np.uint8)
        with _KERNEL:
            _combine(
                targets,
                againsts,
                slots,
                scale,
                against_scale,
                group_starts,
                group_layers,
                order,
                float(threshold),
                starts,
                cells,
                start,
                bits,
                reached,
                belief,
                plausibility,
                conflict,
                target,
                against,
                largest,
                largest_belief,
                highest,
                flags,
            )
        refused = np.flatnonzero((flags & 6).any(axis=0))
        if refused.size:
            _refuse(sources, draws, start + int(refused[0]), active, dependent)
        for row in range(start, stop):
            f = int(family[row])
            if size:
                for k, name in enumerate(names):
                    value = options[k, int(draws[name][row])].largest
                    family_target[f, k] = max(family_target[f, k], value)
                column = row - start
                top = np.nan if (flags[:, column] & 1).any() else float(highest[:, column].max())
                family_belief[f] = max(family_belief[f], top)
            if progress is not None:
                progress(row + 1, count)
    return CombinedRealisations(
        reached,
        belief,
        plausibility,
        conflict,
        target,
        against,
        largest,
        family_target,
        family_belief,
        largest_belief,
    )


def _refuse(sources, draws, row: int, active, dependent) -> None:
    """Combine realisation ``row`` by ``combine_sources``, whose layers refuse what the kernel
    flagged."""

    layers: list[BeliefLayer] = []
    for source in sources:
        option = int(draws[source.name][row])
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
    combine_sources(layers, dependent=dependent)
    raise RuntimeError(
        f"realisation {row}: the compiled combination flagged a mass the rules accept"
    )
