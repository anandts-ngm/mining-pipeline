"""Whether the declared sources can make a target at all: the most belief they can reach.

A source commits at most its reliability to the target, less after the logistic step and the
readings' information discount, so each source has a largest target mass it gave any cell in
any realisation (``RealisationSet.source_largest_target``). Under Dempster's rule the combined
belief in a target is ``1 - prod(1 - t_i) / (1 - K)`` where the sources commit ``t_i`` to it, and
the conflict ``K`` only lowers it, so no cell can reach more than ``1 - prod(1 - t_i)`` with every
source at its largest. A group of sources combined by the cautious rule is no stronger than its
strongest member, so it counts once, at its member's largest. Where that bound lies below the
belief cutoff no target can be made with the declared trusts, whatever the ground: the zero
target volumes are then a property of the settings, not a finding about the ground.

The bound is reported three ways. With every source at its largest anywhere (the trusts' own
limit); with every source at its largest in the same cell (``largest_in_one_cell``: the limit in
this ground, where the sources' strongest readings may lie apart); and as the largest combined
belief any cell reached in any realisation. Each is given for the whole run and for every
realisation family (``target_model.realisation_family``: the deposit type and the competing
readings, the non-magnetic reading of the magnetics among them, which commits nothing). Where
the largest belief was reached is recorded too (:func:`best_cell`): the cell, its depth, and its
persistence and mean belief, which say how often and how strongly that ground comes near a
target over all the realisations, where the largest belief is one realisation's alone.

The cells' largest beliefs also bound the cutoff at which a target volume could form at all
(:func:`volume_cutoff`). A target volume is a connected group of at least the declared minimum
of cells, each of which reaches the cutoff in some realisation, and a cell's combined belief does
not depend on the cutoff. So where the cells whose largest belief reaches a cutoff hold no
connected group of that many cells, no target volume forms at that cutoff, whatever the
persistence bar: a lower cutoff a variant would try can be seen to be empty without running it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

import numpy as np

if TYPE_CHECKING:
    from mining_pipeline.core.interpretation.target_model import RealisationSet

__all__ = [
    "ATTAINABILITY_BASIS",
    "attainable_belief",
    "best_cell",
    "target_attainability",
    "volume_cutoff",
]

ATTAINABILITY_BASIS = (
    "Dempster's rule gives a cell a combined belief of 1 - prod(1 - t_i) / (1 - K), where t_i is "
    "the target mass each source commits there and K the conflict between them, so no cell can "
    "reach more than 1 - prod(1 - t_i) with every source at its largest; a group combined by the "
    "cautious rule (Denoeux 2008) is no stronger than its strongest member. The largest target "
    "mass of each source is the most it committed in any cell of any realisation. Where the "
    "bound is below the belief cutoff, no target can be reached with the declared trusts."
)


def attainable_belief(
    largest: Mapping[str, Any], dependent: Sequence[Sequence[str]] = ()
) -> np.ndarray | float:
    """The most belief Dempster's rule can give a cell from sources whose target masses are at
    most ``largest`` (a number per source, or an array of cells per source, giving the bound
    per cell); each ``dependent`` group, combined by the cautious rule, counts once at its
    strongest member's largest."""

    if not largest:
        return 0.0
    remaining = dict(largest)
    units = []
    for group in dependent:
        members = [remaining.pop(name) for name in dict.fromkeys(group) if name in remaining]
        if members:
            units.append(np.max(np.asarray(members, dtype=float), axis=0))
    units += [np.asarray(value, dtype=float) for value in remaining.values()]
    left = np.ones_like(units[0])
    for unit in units:
        left = left * (1.0 - np.clip(unit, 0.0, 1.0))
    bound = 1.0 - left
    return float(bound) if np.ndim(bound) == 0 else bound


def volume_cutoff(model: RealisationSet, minimum_cells: int) -> float | None:
    """The highest belief cutoff at which a target volume of ``minimum_cells`` could form: the
    highest largest belief (``RealisationSet.largest_belief``) such that the cells below the
    ground reaching it hold a group of at least that many cells, connected as target volumes are
    (``volume_stack.target_components``). ``None`` for a set built without the largest beliefs
    or where no such group forms at any belief above nought."""

    from mining_pipeline.core.interpretation.volume_stack import target_components

    most = model.largest_belief
    if most is None:
        return None
    below = np.asarray(model.below_ground, bool).reshape(-1)
    values = np.where(below, np.nan_to_num(np.asarray(most, float), nan=0.0), 0.0)
    levels = np.unique(values[values > 0])[::-1]

    def forms(level: float) -> bool:
        mask = (values >= level).reshape(model.grid.shape)
        return bool(target_components(mask, minimum_cells=minimum_cells)[1])

    # Lowering the level only adds cells, so whether a volume forms changes once, from no to
    # yes, down the levels: the first level at which it does is found by halving.
    low, high = 0, len(levels)
    while low < high:
        middle = (low + high) // 2
        if forms(float(levels[middle])):
            high = middle
        else:
            low = middle + 1
    return float(levels[low]) if low < len(levels) else None


def target_attainability(model: RealisationSet, minimum_cells: int | None = None) -> dict[str, Any]:
    """Whether the run's sources could make a target: the record ``Target_Summary.json`` keeps
    under ``target_attainability``, with its ``statement`` in plain words. With the declared
    ``minimum_cells`` of a target volume it gives the highest cutoff at which one could form
    (:func:`volume_cutoff`)."""

    cutoff = float(model.belief_threshold)
    largest = dict(model.source_largest_target)
    attainable = float(attainable_belief(largest, model.dependent))
    families = []
    counts = (
        np.bincount(np.asarray(model.family), minlength=len(model.families))
        if model.family is not None
        else np.zeros(len(model.families), int)
    )
    for index, family in enumerate(model.families):
        masses = model.family_largest_target.get(family, {})
        bound = float(attainable_belief(masses, model.dependent))
        families.append(
            {
                "family": family,
                "realisations": int(counts[index]),
                "largest_target_mass": masses,
                "attainable_belief": bound,
                "reaches_cutoff": bool(bound >= cutoff),
                "largest_belief": float(model.family_largest_belief.get(family, 0.0)),
            }
        )
    reached = max(model.family_largest_belief.values(), default=0.0)
    record = {
        "belief_cutoff": cutoff,
        "largest_target_mass": largest,
        "dependent_sources": [list(group) for group in model.dependent],
        "attainable_belief": attainable,
        "attainable_in_one_cell": float(model.largest_in_one_cell),
        "largest_belief": float(reached),
        "attainable": bool(attainable >= cutoff),
        "attainable_in_this_ground": bool(model.largest_in_one_cell >= cutoff),
        "reached": bool(reached >= cutoff),
        "families": families,
        "basis": ATTAINABILITY_BASIS,
    }
    if minimum_cells is not None:
        record["minimum_cells"] = int(minimum_cells)
        record["volume_cutoff"] = volume_cutoff(model, int(minimum_cells))
    record["statement"] = statement(record)
    return record


def best_cell(model: RealisationSet, depth) -> dict[str, float] | None:
    """The cell below the ground whose largest combined belief over the realisations
    (``RealisationSet.largest_belief``) is the highest, the first in the grid's order where several
    share it: its centre's easting, northing and RL, its centre's depth below the ground
    (``depth``, flat, one per cell), that largest belief, its persistence and its mean belief.
    ``None`` for a set built without ``largest_belief`` or with no cell below the ground."""

    most = model.largest_belief
    below = np.asarray(model.below_ground, bool).reshape(-1)
    if most is None or not below.any():
        return None
    values = np.where(below, np.nan_to_num(np.asarray(most, float), nan=-np.inf), -np.inf)
    cell = int(np.argmax(values))
    easting, northing, rl = (float(v) for v in model.centres()[cell])
    return {
        "easting": easting,
        "northing": northing,
        "rl_m": rl,
        "depth_m": float(np.asarray(depth, float).reshape(-1)[cell]),
        "largest_belief": float(values[cell]),
        "persistence": float(np.asarray(model.persistence, float)[cell]),
        "belief_mean": float(np.asarray(model.belief_mean, float)[cell]),
    }


def _masses(largest: Mapping[str, float]) -> str:
    """Each source's largest target mass in words; a source's key (``modelled_structure``,
    ``ip``) is written as words (modelled structure, IP), since the statement is printed on the
    packages' pages."""

    def said(name: str) -> str:
        return " ".join("IP" if part == "ip" else part for part in name.split("_"))

    committing = [f"{said(name)} {value:.3f}" for name, value in largest.items() if value > 0]
    silent = [said(name) for name, value in largest.items() if value <= 0]
    words = ", ".join(committing) or "no source commits any"
    if silent:
        words += f"; {', '.join(silent)} commit{'s' if len(silent) == 1 else ''} none"
    return words


def statement(record: Mapping[str, Any]) -> str:
    """The record of :func:`target_attainability` in plain words, opening with whether a target
    can be reached with the declared trusts."""

    cutoff = record["belief_cutoff"]
    bound, one_cell = record["attainable_belief"], record["attainable_in_one_cell"]
    reached = record["largest_belief"]
    masses = f"each source's largest target mass: {_masses(record['largest_target_mass'])}"
    if not record["attainable"]:
        words = (
            f"No target can be reached with the declared trusts: the highest attainable belief "
            f"is {bound:.3f} against the cutoff of {cutoff:g}, even with every source at its "
            f"strongest in one cell ({masses})."
        )
    elif not record["attainable_in_this_ground"]:
        words = (
            f"No target can be reached in this ground with the declared trusts: they could reach "
            f"{bound:.3f} against the cutoff of {cutoff:g} only with every source at its "
            f"strongest in one cell ({masses}), but the sources' strongest readings lie apart, "
            f"and no cell can reach more than {one_cell:.3f}."
        )
    elif not record["reached"]:
        words = (
            f"A target could be reached with the declared trusts (up to {bound:.3f} with every "
            f"source at its strongest, {one_cell:.3f} in any one cell of this ground, against the "
            f"cutoff of {cutoff:g}; {masses}), but no realisation brought the sources together "
            f"there: the highest combined belief any cell reached was {reached:.3f}."
        )
    else:
        words = (
            f"A target can be reached with the declared trusts: up to {bound:.3f} with every "
            f"source at its strongest, {one_cell:.3f} in any one cell of this ground, against the "
            f"cutoff of {cutoff:g} ({masses}), and the highest combined belief any cell reached "
            f"was {reached:.3f}."
        )
    if "volume_cutoff" in record:
        words += " " + _volume_words(record)
    short = [family for family in record["families"] if not family["reaches_cutoff"]]
    if record["attainable"] and short:
        words += (
            f" In {len(short)} of the {len(record['families'])} realisation families no target "
            f"can be reached: {'; '.join(_short_families(record['families'], short))}."
        )
    return words


def _volume_words(record: Mapping[str, Any]) -> str:
    """The highest cutoff at which a target volume could form (:func:`volume_cutoff`), in
    words."""

    size, highest = record["minimum_cells"], record["volume_cutoff"]
    if highest is None:
        return (
            f"No target volume of {size} cells could form at any cutoff: no realisation brings "
            "that many connected cells above nought."
        )
    if highest < record["belief_cutoff"]:
        return (
            f"No target volume of {size} cells could form at a cutoff above {highest:.3f}: above "
            "it, the cells any realisation brings to the cutoff make no connected group that "
            "large."
        )
    return (
        f"A target volume of {size} cells could form at a cutoff up to {highest:.3f}, where the "
        "cells some realisation brings to it make a connected group that large."
    )


def _split_family(label: str) -> tuple[str | None, str]:
    """A family's deposit type part, None where it has none, and its readings."""

    parts = label.split("; ")
    kind = next((part for part in parts if part.startswith("deposit type=")), None)
    return kind, "; ".join(part for part in parts if part != kind) or "all"


def _short_families(families: list[dict], short: list[dict]) -> list[str]:
    """The families that cannot reach the cutoff in words; readings that fall short under every
    deposit type are named once."""

    kinds_of: dict[str, set] = {}
    for family in families:
        kind, readings = _split_family(family["family"])
        kinds_of.setdefault(readings, set()).add(kind)
    grouped: dict[str, list[dict]] = {}
    for family in short:
        grouped.setdefault(_split_family(family["family"])[1], []).append(family)
    words = []
    for readings, group in grouped.items():
        kinds = {_split_family(family["family"])[0] for family in group}
        most = max(family["attainable_belief"] for family in group)
        if None not in kinds and len(kinds) > 1 and kinds == kinds_of[readings]:
            words.append(f"{readings}, under every deposit type (at most {most:.3f})")
        else:
            words += [f"{f['family']} (at most {f['attainable_belief']:.3f})" for f in group]
    return words
