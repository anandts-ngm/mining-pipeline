"""What the mineral-system maps count: groups and the absorption features they are seen through.

A group is anomalous at a cell through the indicators that call it anomalous there, and an
indicator through its response: the features its formula rises on. Most respond to one feature.
A ratio that divides by the bands of two absorptions responds to both (the ASTER kaolinite index
rises on a 2.17 um and on a 2.20 um absorption alike) and cannot say which it saw. Two groups
seen only through responses that share a feature (chlorite and calcite both absorb in ASTER band
8 at 2.33 um; white mica raises the kaolinite index through band 6) are one measurement, so a
count gives each group a response that shares no feature with another counted group's
(:func:`independent_count`), and a zone's resemblance to a system's assemblage counts in the
same way (:func:`zone_share`). One indicator read on several dates is combined over its dates
first (:class:`Reading`), and a group then takes, cell by cell, the answer of its most specific
indicator that observes the cell (:meth:`GroupMap.of`). The mapping (``mineral_systems``) and its chance tests
(``mineral_systems_null``) both build their maps and count with these.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import cache
from typing import NamedTuple

import numpy as np

__all__ = [
    "GROUP_PRESENCE_SHARE",
    "SHARE_DECIMALS",
    "ElongatePart",
    "GroupMap",
    "Reading",
    "Response",
    "elongate_parts",
    "feature_support",
    "independent_count",
    "present_in",
    "present_responses",
    "shared_features",
    "zone_groups",
    "zone_share",
]

#: A group counts as present in a candidate area or ranking zone where it is anomalous in at
#: least this share of the area's cells, so a few stray anomalous cells do not name it.
GROUP_PRESENCE_SHARE = 0.1

#: The features one indicator's formula rises on, the one it is built to measure first.
Response = tuple[str, ...]

#: The decimals a zone's share is recorded to. The chance test rounds the shares of the zones
#: it draws alike, so that a share of two thirds there equals a share of two thirds here.
SHARE_DECIMALS = 3


@dataclass
class Reading:
    """One indicator of a group as each of its dates reads it: per date, where the date has a
    value (``seen``) and where it calls the indicator anomalous (``anomalous``).

    ``observed`` is where any date has a value, and ``needed`` how many dates must call a cell
    anomalous: at least half of the dates that see the cell, and at least two where two or more
    see it. Each date calls up to its own top share of cells anomalous, so a union over the
    dates would grow with every date added, and a response seen on one date would count as much
    as one seen on all of them. A cell only one date sees keeps that date's answer.

    Judgement: no published rule sets the share of dates. A mineral at the surface returns on
    every clear date, and half the dates lets one poor date in two or three pass.
    """

    response: Response
    seen: Sequence[np.ndarray]
    anomalous: Sequence[np.ndarray]
    observed: np.ndarray = field(init=False)
    needed: np.ndarray = field(init=False)

    def __post_init__(self) -> None:
        dates = np.zeros(self.seen[0].shape, np.uint8)
        for cells in self.seen:
            dates += cells
        self.observed = dates > 0
        self.needed = np.maximum((dates + 1) // 2, np.minimum(dates, 2))
        # More than any count of dates reaches, so a cell no date sees is never anomalous.
        self.needed[~self.observed] = np.iinfo(np.uint8).max

    def agreed(self) -> np.ndarray:
        """Where the indicator is anomalous once its dates are combined."""

        hits = np.zeros(self.needed.shape, np.uint8)
        for anomalous, seen in zip(self.anomalous, self.seen, strict=True):
            hits += anomalous & seen
        return hits >= self.needed


@dataclass
class GroupMap:
    """Where a group is observed and anomalous, where it is anomalous through each response of
    its indicators (``responses``), and the readings those were combined from."""

    observed: np.ndarray
    anomalous: np.ndarray
    responses: dict[Response, np.ndarray] = field(default_factory=dict)
    readings: Sequence[Reading] = ()

    @classmethod
    def of(
        cls,
        shape,
        readings: Sequence[Reading],
        combined: Sequence[np.ndarray] | None = None,
    ) -> GroupMap:
        """A group from its indicators' readings, given most specific first: each indicator's
        dates are combined first (:meth:`Reading.agreed`), and at each cell the group takes the
        answer of the first reading that observes the cell. The group is observed where any
        reading has a value.

        Counting a cell wherever any indicator is anomalous lets the least specific indicator
        decide and makes a group with more indicators anomalous over more of the area; one
        answer per cell keeps each group near its indicators' own anomalous share.

        ``combined`` stands in for each reading's combined map: the chance test passes the
        maps it has shifted, so its groups are built by the rule the mapping's own are.
        """

        observed, anomalous = np.zeros(shape, bool), np.zeros(shape, bool)
        responses: dict[Response, np.ndarray] = {}
        for k, reading in enumerate(readings):
            cells = reading.agreed() if combined is None else combined[k]
            cells = cells & reading.observed & ~observed
            observed |= reading.observed
            if reading.response in responses:
                cells = responses[reading.response] | cells
            responses[reading.response] = cells
            anomalous |= cells
        return cls(observed, anomalous, responses, readings)

    def raster(self, inside: np.ndarray) -> np.ndarray:
        """0 observed and not anomalous, 1 anomalous, 255 not observed or outside the area."""

        out = np.full(self.observed.shape, 255, np.uint8)
        out[self.observed] = 0
        out[self.anomalous] = 1
        out[~inside] = 255
        return out


def present_in(group: GroupMap, cells: np.ndarray) -> bool:
    return bool(group.anomalous[cells].sum() >= GROUP_PRESENCE_SHARE * cells.sum())


def present_responses(group: GroupMap, cells: np.ndarray) -> set[Response]:
    """The responses through which a group present in ``cells`` is anomalous there: each that
    reaches the presence share alone, or, where only together they reach it, the largest."""

    if not present_in(group, cells):
        return set()
    shares = {r: int(anomalous[cells].sum()) for r, anomalous in group.responses.items()}
    reaching = {r for r, n in shares.items() if n >= GROUP_PRESENCE_SHARE * cells.sum()}
    return reaching or {max(shares, key=lambda r: (shares[r], r))}


@cache
def _packing(groups: tuple[tuple[Response, ...], ...]) -> int:
    """The largest number of ``groups`` (each the responses it is anomalous through) that can
    each be given one of its responses so that no two given responses share a feature. Every
    choice is tried; a system holds at most a few groups of a few responses each."""

    def best(index: int, used: frozenset[str]) -> int:
        if index == len(groups):
            return 0
        found = best(index + 1, used)
        for response in groups[index]:
            if used.isdisjoint(response):
                found = max(found, 1 + best(index + 1, used.union(response)))
        return found

    return best(0, frozenset())


def independent_count(groups: dict[str, set[Response]]) -> int:
    """How many of ``groups`` (each with the responses it is anomalous through) count once each:
    a group all of whose responses share a feature with the response of a group already counted
    adds nothing. With one feature to a response this gives each counted group a feature of its
    own; a response to two features is taken by either, so white mica raising the kaolinite
    index through band 6 is not a second group beside the white mica's own indicator."""

    return _packing(tuple(sorted(tuple(sorted(responses)) for responses in groups.values())))


def feature_support(groups: list[str], maps: dict[str, GroupMap], shape) -> np.ndarray:
    """Per cell, :func:`independent_count` of ``groups``: so chlorite and calcite anomalous at a
    cell only through the 2.33 um feature count once, and twice where the calcite is also seen
    at 11.3 um. The group and response pairs present at a cell are coded as bits and each
    distinct code is counted once."""

    pairs = [(g, r) for g in groups for r in sorted(maps[g].responses)]
    if len(pairs) > 64:
        raise ValueError("a system's groups hold more group and response pairs than a cell codes")
    # The narrowest code that holds a bit per pair: the chance test repeats this count on
    # every shifted set, and a system's few pairs fit one or two bytes.
    kind = np.min_scalar_type((1 << len(pairs)) - 1)
    code = np.zeros(shape, kind)
    for bit, (g, r) in enumerate(pairs):
        code |= maps[g].responses[r].astype(kind) << kind.type(bit)
    out = np.zeros(shape, np.int16)
    anomalous = code != 0
    codes, inverse = np.unique(code[anomalous], return_inverse=True)
    counts = np.array(
        [
            independent_count(
                {
                    g: {r for bit, (h, r) in enumerate(pairs) if h == g and int(value) >> bit & 1}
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
    """The groups present in ``cells`` with the responses each is present through."""

    return {g: r for g in groups if (r := present_responses(maps[g], cells))}


def shared_features(present: dict[str, set[Response]]) -> str:
    """The features to which the indicators of more than one present group respond, each with
    those groups, as ``feature (group, group)``."""

    users: dict[str, list[str]] = {}
    for group, responses in present.items():
        for feature in sorted({f for response in responses for f in response}):
            users.setdefault(feature, []).append(group)
    return "; ".join(
        f"{feature} ({', '.join(groups)})" for feature, groups in users.items() if len(groups) > 1
    )


def zone_share(declared: list[str], shown: dict[str, set[Response]]) -> tuple[float, int]:
    """How much of a system's ``declared`` assemblage a zone showing ``shown`` (each group with
    the responses it is present through) holds, and how many of its groups count.

    The share is the Jaccard similarity of the two sets, the groups both hold over the groups
    either holds, with each absorption feature counted once (:func:`independent_count`): two
    groups the zone shows through one shared feature are one group present, and the declared
    group that feature cannot also carry counts as not shown. Without shared features it is
    the plain Jaccard similarity.
    """

    present = {g: r for g, r in shown.items() if g in declared}
    matched = independent_count(present)
    return matched / (len(declared) + independent_count(shown) - matched), matched


class ElongatePart(NamedTuple):
    """One elongate connected part of a map: its label, its cells, its length and width in
    cells, its centre and the unit vector of its long axis, both as (column, row)."""

    label: int
    cells: int
    length: float
    width: float
    centre: tuple[float, float]
    axis: tuple[float, float]


def elongate_parts(
    anomalous: np.ndarray, minimum_cells: int, minimum_length: float, minimum_elongation: float
) -> tuple[np.ndarray, list[ElongatePart]]:
    """The connected parts of ``anomalous`` (cells touching by a side or a corner) of at least
    ``minimum_cells`` whose principal-axis length reaches ``minimum_length`` cells and is at
    least ``minimum_elongation`` times their width; with the label of every cell.

    Every part's second moments are summed at once, so the count is cheap enough to repeat on
    the randomised maps of the chance test.
    """

    from scipy.ndimage import label

    labels, count = label(anomalous, structure=np.ones((3, 3)))
    rows, columns = np.nonzero(labels)
    part = labels[rows, columns]
    cells = np.bincount(part, minlength=count + 1)

    def summed(weights: np.ndarray) -> np.ndarray:
        return np.bincount(part, weights=weights, minlength=count + 1)

    with np.errstate(invalid="ignore", divide="ignore"):
        centre_x, centre_y = summed(columns) / cells, summed(rows) / cells
        x, y = columns - centre_x[part], rows - centre_y[part]
        # The sample covariance of the cells' centres, as numpy.cov gives it.
        xx, yy, xy = (summed(w) / (cells - 1) for w in (x * x, y * y, x * y))
        mean, spread = (xx + yy) / 2.0, np.hypot((xx - yy) / 2.0, xy)
        # A uniform bar of length L has variance L^2/12 along it; a cell adds its own width.
        length = np.sqrt(12.0 * np.maximum(mean + spread, 0.0)) + 1.0
        width = np.sqrt(12.0 * np.maximum(mean - spread, 0.0)) + 1.0
        keep = (
            (cells >= max(2, minimum_cells))
            & (length >= minimum_length)
            & (length / width >= minimum_elongation)
        )
    angle = 0.5 * np.arctan2(2.0 * xy, xx - yy)
    return labels, [
        ElongatePart(
            int(k),
            int(cells[k]),
            float(length[k]),
            float(width[k]),
            (float(centre_x[k]), float(centre_y[k])),
            (float(np.cos(angle[k])), float(np.sin(angle[k]))),
        )
        for k in np.flatnonzero(keep)
    ]
