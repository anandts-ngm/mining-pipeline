"""What the mineral-system maps count: groups and what each is seen through.

A group is anomalous at a cell through the indicators that call it anomalous there, and an
indicator through its response: the features its formula rises on and the acquisitions it was
read from. Most indicators respond to one feature. A ratio that divides by the bands of two
absorptions responds to both (the ASTER kaolinite index rises on a 2.17 um and on a 2.20 um
absorption alike) and cannot say which it saw. Two groups seen only through responses that
share a feature (chlorite and calcite both absorb in ASTER band 8 at 2.33 um; white mica raises
the kaolinite index through band 6) are one measurement, and so are two groups seen only in one
acquisition (the 2.20 um and 0.88 um depths of one EMIT scene share its illumination, its
atmosphere and its surface on that day, so the run's own record says products of one acquisition
must not corroborate themselves). A count therefore gives each group a response that shares
neither a feature nor an acquisition with another counted group's (:func:`independent_count`),
and a zone's resemblance to a system's assemblage counts in the same way (:func:`zone_share`).
One indicator read on several dates is combined over its dates first (:class:`Reading`), and a
group then takes, cell by cell, the answer of its most specific indicator that observes the cell
and detects anything in the area (:meth:`GroupMap.of`). Candidate areas, zones and silica trends
keep only connected parts large enough in cells and in native pixels (:func:`large_parts`,
:func:`elongate_parts`). The mapping (``mineral_systems``) and its chance tests
(``mineral_systems_null``) both build their maps, count and draw their zones with these.
"""

from __future__ import annotations

import copy
import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import cache
from typing import NamedTuple

import numpy as np

__all__ = [
    "ACQUISITION",
    "GROUP_PRESENCE_SHARE",
    "SHARE_DECIMALS",
    "Combination",
    "ElongatePart",
    "GroupMap",
    "Limits",
    "Reading",
    "Response",
    "Zone",
    "candidate_cells",
    "capacity_support",
    "elongate_parts",
    "feature_support",
    "independent_count",
    "large_parts",
    "native_weights",
    "pixel_weights",
    "shared_acquisitions",
    "shared_features",
    "shown_by_part",
    "zone_share",
    "zones",
]

#: A group counts as present in a candidate area or ranking zone where it is anomalous in at
#: least this share of the area's cells, so a few stray anomalous cells do not name it.
GROUP_PRESENCE_SHARE = 0.1

#: What one reading of an indicator rests on: the features its formula rises on, the one it is
#: built to measure first, then the acquisitions it was read from, each marked ``ACQUISITION``.
Response = tuple[str, ...]

#: The mark of an acquisition among a response's features.
ACQUISITION = "acquisition: "

#: The decimals a zone's share is recorded to. The chance test rounds the shares of the zones
#: it draws alike, so that a share of two thirds there equals a share of two thirds here.
SHARE_DECIMALS = 3


@dataclass(frozen=True)
class Combination:
    """How a group is built from its readings (:meth:`GroupMap.of`). The defaults are the
    processing standard's (``MineralSystemsSpec.combination`` under the standard gives this
    combination); both settings answer the audit of 13 December 2026.

    ``site_radius_cells`` (audit SAT-05): where set, a reading answers the cells within this many
    grid cells of one it calls anomalous, and leaves the rest of what it observes to the group's
    next reading, instead of answering every cell it observes once it calls any cell of the area
    anomalous. A detection far away then no longer decides a cell, so a change at one place
    leaves the answer elsewhere unchanged.

    ``cell_lineage`` (audit SAT-06, on since the owner's decision of 15 December 2026): where
    set, a reading's response at a cell names only the acquisitions of the dates that see that
    cell, and its pixel is the coarsest of those dates' (:meth:`Reading.parts`), instead of every
    date's acquisition and the coarsest pixel of all of them wherever any date sees the cell.
    """

    site_radius_cells: float | None = None
    cell_lineage: bool = True

    def capable(self, observed: np.ndarray, cells: np.ndarray) -> np.ndarray:
        """Where a reading that observes ``observed`` and calls ``cells`` anomalous (at least
        one) answers: everywhere it observes, or under the site rule only within the radius of
        one of ``cells``."""

        if self.site_radius_cells is None:
            return observed
        from scipy.ndimage import distance_transform_edt

        return observed & (distance_transform_edt(~cells) <= self.site_radius_cells)


@dataclass
class Reading:
    """One indicator of a group as each of its dates reads it: per date, where the date has a
    value (``seen``), where it calls the indicator anomalous (``anomalous``) and its values
    (``values``, NaN where unseen; the chance test draws its surrogates from them). ``pixel_m``
    is the coarsest of its dates' native pixels; ``acquisitions`` and ``pixels`` give each
    date's acquisition (marked ``ACQUISITION``) and native pixel, which
    :attr:`Combination.cell_lineage` reads cell by cell.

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
    values: Sequence[np.ndarray] = ()
    pixel_m: float = math.nan
    acquisitions: Sequence[str] = ()
    pixels: Sequence[float] = ()
    observed: np.ndarray = field(init=False)
    needed: np.ndarray = field(init=False)

    def __post_init__(self) -> None:
        # Counts are kept in 32 bits: a byte wrapped at 255 dates, which then needed two votes,
        # and at 256, which read as a cell no date sees.
        dates = np.zeros(self.seen[0].shape, np.int32)
        for cells in self.seen:
            dates += cells
        self.observed = dates > 0
        self.needed = np.maximum((dates + 1) // 2, np.minimum(dates, 2))

    def agreed(self) -> np.ndarray:
        """Where the indicator is anomalous once its dates are combined; never where no date
        sees the cell."""

        hits = np.zeros(self.needed.shape, np.int32)
        for anomalous, seen in zip(self.anomalous, self.seen, strict=True):
            hits += anomalous & seen
        return self.observed & (hits >= self.needed)

    def with_anomalous(self, anomalous: Sequence[np.ndarray]) -> Reading:
        """The same reading with each date calling ``anomalous`` instead; the chance test reads
        its surrogate dates so, without counting the dates again."""

        other = copy.copy(self)
        other.anomalous = anomalous
        return other

    def parts(self, cells: np.ndarray, by_cell: bool) -> list[tuple[Response, np.ndarray, float]]:
        """``cells`` with the response and the native pixel the reading answers them with: its
        whole response and pixel for all of them, or, ``by_cell``
        (:attr:`Combination.cell_lineage`), split by which of its dates see each cell, each part
        naming only those dates' acquisitions and pixels. A date that sees a cell is named there
        whether or not it calls the cell anomalous, because its vote took part in deciding the
        cell (:meth:`agreed`). Parts without a cell are left out when split."""

        if not by_cell or len(self.acquisitions) != len(self.seen):
            return [(self.response, cells, self.pixel_m)]
        features = tuple(t for t in self.response if not t.startswith(ACQUISITION))
        where = np.flatnonzero(cells.ravel())
        if not where.size:
            return []
        seen = np.stack([np.ravel(s)[where] for s in self.seen], axis=1)
        subsets, inverse = np.unique(seen, axis=0, return_inverse=True)
        out = []
        for index, subset in enumerate(subsets):
            dates = [int(d) for d in np.flatnonzero(subset)]
            part = np.zeros(cells.size, bool)
            part[where[inverse.ravel() == index]] = True
            pixels = [self.pixels[d] for d in dates if math.isfinite(self.pixels[d])]
            out.append(
                (
                    (*features, *sorted({self.acquisitions[d] for d in dates})),
                    part.reshape(cells.shape),
                    max(pixels, default=math.nan),
                )
            )
        return out


@dataclass
class GroupMap:
    """Where a group is observed and anomalous, where it is anomalous through each response of
    its indicators (``responses``), the native pixel of the indicator answering each observed
    cell (``pixel``, metres; NaN where none observes), the readings those were made from and
    the rule that combined them (``combination``). ``answered`` is where a reading answered the
    group, ``fallback`` where that reading was not the first to observe the cell, and
    ``overruled`` where the answer is not anomalous but a reading that did not answer calls the
    cell anomalous."""

    observed: np.ndarray
    anomalous: np.ndarray
    responses: dict[Response, np.ndarray] = field(default_factory=dict)
    readings: Sequence[Reading] = ()
    pixel: np.ndarray | None = None
    combination: Combination = Combination()
    answered: np.ndarray | None = None
    fallback: np.ndarray | None = None
    overruled: np.ndarray | None = None

    @classmethod
    def of(
        cls, shape, readings: Sequence[Reading], combination: Combination = Combination()
    ) -> GroupMap:
        """A group from its indicators' readings, given most specific first: each indicator's
        dates are combined first (:meth:`Reading.agreed`), and at each cell the group takes the
        answer of the first reading that observes the cell and detects anything in the area
        (or, under :attr:`Combination.site_radius_cells`, near the cell). The group is observed
        where any reading has a value.

        Counting a cell wherever any indicator is anomalous lets the least specific indicator
        decide and makes a group with more indicators anomalous over more of the area; one
        answer per cell keeps each group near its indicators' own anomalous share. A reading
        that calls no cell of the area anomalous answers nowhere: its floor lies above every
        value it read, so its non-detections say only that the group is below what it can see,
        not that the group is absent, and they do not overrule a later indicator that detects
        it (at Nudengiin Khar the GED and AST05 carbonate indices, anomalous nowhere, held the
        ASTER calcite index's 2,752 cells to one).
        """

        observed, claimed, anomalous = (np.zeros(shape, bool) for _ in range(3))
        fallback, elsewhere = np.zeros(shape, bool), np.zeros(shape, bool)
        pixel, first = np.full(shape, np.nan), np.full(shape, np.nan)
        responses: dict[Response, np.ndarray] = {}
        by_cell = combination.cell_lineage
        for reading in readings:
            new = reading.observed & ~observed
            for _, part, size in reading.parts(new, by_cell):
                first[part] = size
            observed |= reading.observed
            cells = reading.agreed()
            if not cells.any():
                continue
            capable = combination.capable(reading.observed, cells)
            answered = capable & ~claimed
            for _, part, size in reading.parts(answered, by_cell):
                pixel[part] = size
            claimed |= capable
            fallback |= answered & ~new
            elsewhere |= cells & ~answered
            for response, part, _ in reading.parts(cells & answered, by_cell):
                if response in responses:
                    part = responses[response] | part
                responses[response] = part
                anomalous |= part
        pixel = np.where(np.isnan(pixel), first, pixel)
        return cls(
            observed,
            anomalous,
            responses,
            readings,
            pixel,
            combination,
            claimed,
            fallback,
            elsewhere & ~anomalous,
        )

    def raster(self, inside: np.ndarray) -> np.ndarray:
        """0 observed and not anomalous, 1 anomalous, 255 not observed or outside the area."""

        out = np.full(self.observed.shape, 255, np.uint8)
        out[self.observed] = 0
        out[self.anomalous] = 1
        out[~inside] = 255
        return out


@cache
def _packing(groups: tuple[tuple[Response, ...], ...]) -> int:
    """The largest number of ``groups`` (each the responses it is anomalous through) that can
    each be given one of its responses so that no two given responses share a feature or an
    acquisition. Every choice is tried; a system holds at most a few groups of a few responses
    each."""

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
    a group all of whose responses share a feature or an acquisition with the response of a
    group already counted adds nothing. With one feature to a response this gives each counted
    group a feature of its own; a response to two features is taken by either, so white mica
    raising the kaolinite index through band 6 is not a second group beside the white mica's own
    indicator, and two groups read from one acquisition alone count once."""

    return _packing(tuple(sorted(tuple(sorted(responses)) for responses in groups.values())))


def feature_support(groups: list[str], maps: dict[str, GroupMap], shape) -> np.ndarray:
    """Per cell, :func:`independent_count` of ``groups``: so chlorite and calcite anomalous at a
    cell only through the 2.33 um feature count once, and twice where the calcite is also seen
    at 11.3 um in another acquisition. The group and response pairs present at a cell are coded
    as bits and each distinct code is counted once."""

    pairs = [(g, r) for g in groups for r in sorted(maps[g].responses)]
    if len(pairs) > 64:
        raise ValueError("a system's groups hold more group and response pairs than a cell codes")
    # The narrowest code that holds a bit per pair: the chance test repeats this count on
    # every surrogate set, and a system's few pairs fit one or two bytes.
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


def capacity_support(groups: list[str], maps: dict[str, GroupMap], shape) -> np.ndarray:
    """Per cell, the most of ``groups`` that could count once each (:func:`feature_support`)
    were the ground at the cell to hold every group's response: each group answered by any of
    the readings that could answer it there. :meth:`GroupMap.of` gives a cell to the first
    reading that observes it and detects anything in the area (or, under the site rule, near
    the cell), so a reading after that one never answers at the cell, while one before it that
    detects nothing would answer were the cell's response strong enough to pass its floor, and
    otherwise passes the cell on. The count is therefore never below what the mapping shows at
    the cell (:func:`feature_support` of the groups as mapped), and a system needing more groups
    than this cannot be met there whatever the ground holds: its absence there is untested, not
    a non-response."""

    possible = {}
    for group in groups:
        observed, claimed = np.zeros(shape, bool), np.zeros(shape, bool)
        responses: dict[Response, np.ndarray] = {}
        combination = maps[group].combination
        for reading in maps[group].readings:
            observed |= reading.observed
            for response, part, _ in reading.parts(
                reading.observed & ~claimed, combination.cell_lineage
            ):
                responses[response] = responses.get(response, False) | part
            cells = reading.agreed()
            if cells.any():
                claimed |= combination.capable(reading.observed, cells)
        possible[group] = GroupMap(observed, observed, responses)
    return feature_support(groups, possible, shape)


def pixel_weights(pixel: np.ndarray | None, cell_area: float, shape) -> np.ndarray:
    """Per cell, how many native pixels of ``pixel`` metres it holds: the grid cell's area over
    the pixel's (one where the pixel is unknown). A patch's weights sum to the native pixels it
    spans, so a patch of 23 cells of 30 m drawn from 100 m ASTER GED pixels spans two."""

    if pixel is None:
        return np.ones(shape)
    with np.errstate(invalid="ignore", divide="ignore"):
        weights = cell_area / pixel**2
    return np.where(np.isfinite(weights), weights, 1.0)


def native_weights(
    groups: Sequence[str], maps: dict[str, GroupMap], cell_area: float
) -> np.ndarray:
    """:func:`pixel_weights` of the coarsest native pixel among the indicators that make the
    ``groups`` anomalous at each cell."""

    shape = next(iter(maps.values())).observed.shape
    coarsest = np.full(shape, np.nan)
    for group in groups:
        found = maps[group]
        if found.pixel is not None:
            coarsest = np.fmax(coarsest, np.where(found.anomalous, found.pixel, np.nan))
    return pixel_weights(coarsest, cell_area, shape)


class Limits(NamedTuple):
    """The least a connected part must hold to be kept: ``cells`` grid cells and ``pixels``
    native pixels (the sum of its cells' :func:`native_weights`)."""

    cells: int
    pixels: float


def large_parts(
    cells: np.ndarray, weights: np.ndarray, limits: Limits
) -> tuple[np.ndarray, np.ndarray, int]:
    """The connected parts of ``cells`` (touching by a side or a corner) that reach ``limits``:
    where they lie, every part's label and the number of labels."""

    from scipy.ndimage import label

    labels, count = label(cells, structure=np.ones((3, 3)))
    flat = labels.ravel()
    size = np.bincount(flat, minlength=count + 1)
    pixels = np.bincount(flat, weights=weights.ravel(), minlength=count + 1)
    keep = (size >= limits.cells) & (pixels >= limits.pixels - 1e-9)
    keep[0] = False
    return keep[labels], labels, count


def candidate_cells(
    groups: list[str],
    minimum: int,
    maps: dict[str, GroupMap],
    inside: np.ndarray,
    cell_area: float,
    limits: Limits,
    support: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray, int]:
    """A system's candidate areas: connected cells observed inside the area where at least
    ``minimum`` of its ``groups`` are anomalous, each feature and acquisition counted once
    (``support``, counted here where not given), that reach ``limits`` in cells and in native
    pixels (:func:`large_parts`); where they lie, the labels and their number."""

    observed = np.zeros(inside.shape, bool)
    for group in groups:
        observed |= maps[group].observed
    if support is None:
        support = feature_support(groups, maps, inside.shape)
    return large_parts(
        observed & inside & (support >= minimum), native_weights(groups, maps, cell_area), limits
    )


def shown_by_part(
    groups: Sequence[str], maps: dict[str, GroupMap], labels: np.ndarray, count: int
) -> list[dict[str, set[Response]]]:
    """For each labelled part (index = label; the first, the ground between parts, empty) the
    groups present in it, each with the responses it is present through: a group observed in
    the part and anomalous in at least ``GROUP_PRESENCE_SHARE`` of its cells, through each
    response that reaches that share alone, or the largest where only together they do."""

    flat = labels.ravel()
    size = np.bincount(flat, minlength=count + 1)
    needed = GROUP_PRESENCE_SHARE * size
    found: list[dict[str, set[Response]]] = [{} for _ in range(count + 1)]
    for g in groups:
        seen = np.bincount(flat[maps[g].observed.ravel()], minlength=count + 1) > 0
        union = np.bincount(flat[maps[g].anomalous.ravel()], minlength=count + 1)
        per_response = {
            r: np.bincount(flat[a.ravel()], minlength=count + 1)
            for r, a in sorted(maps[g].responses.items())
        }
        for k in np.flatnonzero(seen & (union >= needed) & (size > 0)):
            if k == 0:
                continue
            reaching = {r for r, n in per_response.items() if n[k] >= needed[k]}
            found[k][g] = reaching or {max(per_response, key=lambda r: (per_response[r][k], r))}
    return found


def _shared(present: dict[str, set[Response]], acquisitions: bool) -> str:
    users: dict[str, list[str]] = {}
    for group, responses in present.items():
        for token in sorted({t for response in responses for t in response}):
            if token.startswith(ACQUISITION) == acquisitions:
                users.setdefault(token.removeprefix(ACQUISITION), []).append(group)
    return "; ".join(
        f"{token} ({', '.join(groups)})" for token, groups in users.items() if len(groups) > 1
    )


def shared_features(present: dict[str, set[Response]]) -> str:
    """The features to which the indicators of more than one present group respond, each with
    those groups, as ``feature (group, group)``."""

    return _shared(present, acquisitions=False)


def shared_acquisitions(present: dict[str, set[Response]]) -> str:
    """The acquisitions from which more than one present group is read, each with those groups,
    as ``acquisition (group, group)``."""

    return _shared(present, acquisitions=True)


def zone_share(declared: list[str], shown: dict[str, set[Response]]) -> tuple[float, int]:
    """How much of a system's ``declared`` assemblage a zone showing ``shown`` (each group with
    the responses it is present through) holds, and how many of its groups count.

    The share is the Jaccard similarity of the two sets, the groups both hold over the groups
    either holds, with each feature and acquisition counted once (:func:`independent_count`):
    two groups the zone shows through one shared feature or one acquisition are one group
    present, and the declared group that response cannot also carry counts as not shown.
    Without shared features or acquisitions it is the plain Jaccard similarity.
    """

    present = {g: r for g, r in shown.items() if g in declared}
    matched = independent_count(present)
    return matched / (len(declared) + independent_count(shown) - matched), matched


@dataclass(frozen=True)
class Zone:
    """One ranked zone: its ``label`` among the zone labels, its ``cells``, the groups it shows,
    every observed system's ``scores`` as (share, matched groups, system) in the order the
    systems are given, and the systems with a candidate area in it (``candidates``), the only
    systems it may be labelled with."""

    label: int
    cells: int
    shown: dict[str, set[Response]]
    scores: tuple[tuple[float, int, str], ...]
    candidates: tuple[str, ...]

    @property
    def best(self) -> float | None:
        """The best share of a system with a candidate area here, rounded as recorded."""

        shares = [round(s, SHARE_DECIMALS) for s, _, name in self.scores if name in self.candidates]
        return max(shares) if shares else None

    @property
    def most_like(self) -> tuple[str, ...]:
        """The systems with a candidate area here that share the best share: a tie is reported
        as a tie, never broken by name."""

        best = self.best
        return tuple(
            name
            for share, _, name in self.scores
            if name in self.candidates and round(share, SHARE_DECIMALS) == best
        )


def zones(
    declared: dict[str, list[str]],
    maps: dict[str, GroupMap],
    candidates: dict[str, np.ndarray],
) -> tuple[np.ndarray, list[Zone]]:
    """The ranked zones: connected parts of the systems' candidate areas (``candidates``, each
    system's cells), each with the groups it shows and every observed system's share of its
    ``declared`` assemblage (:func:`zone_share`). Every zone holds a candidate area, so it can be
    labelled with a system whose own criterion it meets; its labels and every zone's."""

    from scipy.ndimage import label

    union = np.zeros(next(iter(maps.values())).observed.shape, bool)
    for cells in candidates.values():
        union |= cells
    labels, count = label(union, structure=np.ones((3, 3)))
    if not count:
        return labels, []
    flat = labels.ravel()
    every = list(dict.fromkeys(g for groups in declared.values() for g in groups))
    shown = shown_by_part(every, maps, labels, count)
    size = np.bincount(flat, minlength=count + 1)
    seen = {g: np.bincount(flat[maps[g].observed.ravel()], minlength=count + 1) > 0 for g in every}
    holds = {
        name: np.bincount(flat[cells.ravel()], minlength=count + 1) > 0
        for name, cells in candidates.items()
    }
    found = []
    for k in range(1, count + 1):
        scores = tuple(
            (*zone_share(groups, shown[k]), name)
            for name, groups in declared.items()
            if any(seen[g][k] for g in groups)
        )
        found.append(
            Zone(
                k,
                int(size[k]),
                shown[k],
                scores,
                tuple(name for name in declared if name in holds and holds[name][k]),
            )
        )
    return labels, found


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
    anomalous: np.ndarray,
    limits: Limits,
    minimum_length: float,
    minimum_elongation: float,
    weights: np.ndarray | None = None,
    *,
    moments: str = "cell_areas",
) -> tuple[np.ndarray, list[ElongatePart]]:
    """The connected parts of ``anomalous`` (cells touching by a side or a corner) that reach
    ``limits`` (``weights`` the cells' native weights, one each where none are given) and whose
    principal-axis length reaches ``minimum_length`` cells and is at least
    ``minimum_elongation`` times their width; with the label of every cell.

    ``moments`` says how a part's length and width are measured. ``cell_areas``, the method
    since the owner's decision of 15 December 2026 (audit SAT-04), takes the second moments of
    the cells' areas, the population covariance of their centres plus each unit cell's own
    1/12, so a filled L x W rectangle is L x W at any sampling. ``cell_centres``, the method
    before, takes the sample covariance of the cells' centres and adds one cell to each length,
    so a 300 x 90 m bar is 333.6 m long on 30 m cells and 315.9 m on 15 m cells.

    Every part's second moments are summed at once, so the count is cheap enough to repeat on
    the surrogate maps of the chance test.
    """

    from scipy.ndimage import label

    labels, count = label(anomalous, structure=np.ones((3, 3)))
    rows, columns = np.nonzero(labels)
    part = labels[rows, columns]
    cells = np.bincount(part, minlength=count + 1)

    def summed(weights: np.ndarray) -> np.ndarray:
        return np.bincount(part, weights=weights, minlength=count + 1)

    pixels = cells if weights is None else summed(weights[rows, columns])
    with np.errstate(invalid="ignore", divide="ignore"):
        centre_x, centre_y = summed(columns) / cells, summed(rows) / cells
        x, y = columns - centre_x[part], rows - centre_y[part]
        if moments == "cell_areas":
            # A unit cell's own second moment, 1/12 along every direction, is added to the
            # population covariance of the centres; a uniform bar of length L then has
            # variance L^2/12 along it exactly.
            xx, yy, xy = (summed(w) / cells for w in (x * x, y * y, x * y))
            xx, yy = xx + 1.0 / 12.0, yy + 1.0 / 12.0
            added = 0.0
        elif moments == "cell_centres":
            # The sample covariance of the cells' centres, as numpy.cov gives it.
            xx, yy, xy = (summed(w) / (cells - 1) for w in (x * x, y * y, x * y))
            added = 1.0
        else:
            raise ValueError(f"unknown elongation moments {moments!r}")
        mean, spread = (xx + yy) / 2.0, np.hypot((xx - yy) / 2.0, xy)
        # A uniform bar of length L has variance L^2/12 along it.
        length = np.sqrt(12.0 * np.maximum(mean + spread, 0.0)) + added
        width = np.sqrt(12.0 * np.maximum(mean - spread, 0.0)) + added
        keep = (
            (cells >= max(2, limits.cells))
            & (pixels >= limits.pixels - 1e-9)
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
