"""What the mineral-system maps count: groups and the absorption features they are seen through.

A group is anomalous at a cell through the features of the indicators that call it anomalous
there. Two groups seen only through one feature (chlorite and calcite both absorb in ASTER band 8
at 2.33 um) are one measurement, so a count gives each group a feature no other counted group
uses (:func:`independent_count`), and a zone's resemblance to a system's assemblage counts
features in the same way (:func:`zone_share`). The mapping (``mineral_systems``) and its
permutation null (``mineral_systems_null``) both count with these.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cache

import numpy as np

__all__ = [
    "GROUP_PRESENCE_SHARE",
    "GroupMap",
    "feature_support",
    "independent_count",
    "present_features",
    "present_in",
    "shared_features",
    "zone_groups",
    "zone_share",
]

#: A group counts as present in a candidate area or ranking zone where it is anomalous in at
#: least this share of the area's cells, so a few stray anomalous cells do not name it.
GROUP_PRESENCE_SHARE = 0.1


@dataclass
class GroupMap:
    """Where a group is observed and anomalous, and, per absorption feature, where it is
    anomalous through that feature's indicators."""

    observed: np.ndarray
    anomalous: np.ndarray
    features: dict[str, np.ndarray] = field(default_factory=dict)

    def raster(self, inside: np.ndarray) -> np.ndarray:
        """0 observed and not anomalous, 1 anomalous, 255 not observed or outside the area."""

        out = np.full(self.observed.shape, 255, np.uint8)
        out[self.observed] = 0
        out[self.anomalous] = 1
        out[~inside] = 255
        return out


def present_in(group: GroupMap, cells: np.ndarray) -> bool:
    return bool(group.anomalous[cells].sum() >= GROUP_PRESENCE_SHARE * cells.sum())


def present_features(group: GroupMap, cells: np.ndarray) -> set[str]:
    """The features through which a group present in ``cells`` is anomalous there: each that
    reaches the presence share alone, or, where only together they reach it, the largest."""

    if not present_in(group, cells):
        return set()
    shares = {f: int(anomalous[cells].sum()) for f, anomalous in group.features.items()}
    reaching = {f for f, n in shares.items() if n >= GROUP_PRESENCE_SHARE * cells.sum()}
    return reaching or {max(shares, key=lambda f: (shares[f], f))}


@cache
def _matching(edges: frozenset[tuple[int, str]]) -> int:
    """The largest number of groups (ints) that can each be given a different feature (strs)
    among the pairs in ``edges`` (Kuhn's augmenting paths; a system holds at most a few)."""

    owner: dict[str, int] = {}
    options: dict[int, list[str]] = {}
    for group, feature in sorted(edges):
        options.setdefault(group, []).append(feature)

    def assign(group: int, seen: set[str]) -> bool:
        for feature in options[group]:
            if feature in seen:
                continue
            seen.add(feature)
            if feature not in owner or assign(owner[feature], seen):
                owner[feature] = group
                return True
        return False

    return sum(assign(group, set()) for group in options)


def independent_count(groups: dict[str, set[str]]) -> int:
    """How many of ``groups`` (each with the features it is anomalous through) count once each:
    a group whose only features another counted group already uses adds nothing."""

    names = sorted(groups)
    return _matching(frozenset((i, f) for i, name in enumerate(names) for f in groups[name]))


def feature_support(groups: list[str], maps: dict[str, GroupMap], shape) -> np.ndarray:
    """Per cell, :func:`independent_count` of ``groups``: so chlorite and calcite anomalous at a
    cell only through the 2.33 um feature count once, and twice where the calcite is also seen
    at 11.3 um. The pairs present at a cell are coded as bits and each distinct code is
    counted once."""

    pairs = [(g, f) for g in groups for f in sorted(maps[g].features)]
    if len(pairs) > 64:
        raise ValueError("a system's groups hold more group and feature pairs than a cell codes")
    code = np.zeros(shape, np.uint64)
    for bit, (g, f) in enumerate(pairs):
        code |= maps[g].features[f].astype(np.uint64) << np.uint64(bit)
    out = np.zeros(shape, np.int16)
    anomalous = code != 0
    codes, inverse = np.unique(code[anomalous], return_inverse=True)
    counts = np.array(
        [
            independent_count(
                {
                    g: {f for bit, (h, f) in enumerate(pairs) if h == g and int(value) >> bit & 1}
                    for g in groups
                }
            )
            for value in codes
        ],
        dtype=np.int16,
    )
    out[anomalous] = counts[inverse.ravel()] if len(codes) else 0
    return out


def zone_groups(groups: list[str], maps: dict[str, GroupMap], cells: np.ndarray):
    """The groups present in ``cells`` with the features each is present through."""

    return {g: f for g in groups if (f := present_features(maps[g], cells))}


def shared_features(present: dict[str, set[str]]) -> str:
    """The features through which more than one of the present groups is anomalous, each with
    those groups, as ``feature (group, group)``."""

    users: dict[str, list[str]] = {}
    for group, features in present.items():
        for feature in sorted(features):
            users.setdefault(feature, []).append(group)
    return "; ".join(
        f"{feature} ({', '.join(groups)})" for feature, groups in users.items() if len(groups) > 1
    )


def zone_share(declared: list[str], shown: dict[str, set[str]]) -> tuple[float, int]:
    """How much of a system's ``declared`` assemblage a zone showing ``shown`` (each group with
    the features it is present through) holds, and how many of its groups count.

    The share is the Jaccard similarity of the two sets, the groups both hold over the groups
    either holds, with each absorption feature counted once (:func:`independent_count`): two
    groups the zone shows through one shared feature are one group present, and the declared
    group that feature cannot also carry counts as not shown. Without shared features it is
    the plain Jaccard similarity.
    """

    present = {g: f for g, f in shown.items() if g in declared}
    matched = independent_count(present)
    return matched / (len(declared) + independent_count(shown) - matched), matched
