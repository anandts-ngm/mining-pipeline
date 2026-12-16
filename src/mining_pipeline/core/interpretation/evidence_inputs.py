"""The common form every reader of the deposit evidence reads: the targets (a declared detail
area or a 3-D body), the cells of the magnetic and IP models with the ground each interprets,
the system rasters of a mineral-systems run, the rock units of the declared maps and the rule by
which the geophysical readers count model cells, with the plan and elevation geometry they share.

The inputs are put in this form by ``deposit_sources``, which places of several models of the
same readings are each read from is decided by ``evidence_ownership``, the geophysical readers
are ``geophysical_levels`` and the rest of the evidence is read and assembled by
``deposit_evidence``.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Literal

import numpy as np

from mining_pipeline.core.interpretation.detection_capability import (
    NEGATIVE_SUPPORT,
    NegativeSupport,
)
from mining_pipeline.core.interpretation.evidence_contract import Observation
from mining_pipeline.core.processing_standard import operation_standard

__all__ = [
    "AREA",
    "BODY",
    "NOT_OBSERVED",
    "OWNERSHIP",
    "REPRESENTATION",
    "SECTION_METHODS",
    "Cells",
    "EvidenceInputs",
    "Geology",
    "Ownership",
    "ReadingRule",
    "SystemRaster",
    "Target",
    "cell_xyz",
    "inside_footprint",
    "unobserved",
]

AREA, BODY = "area", "body"


@dataclass(frozen=True)
class Target:
    """An area or a body: its plan ``footprint`` in the licence's CRS and the depths below ground
    it spans. ``area`` is the detail area it lies in (an area's own name). ``geometry`` holds a
    body's shape class, dip, longest principal span in 3-D (``length_m``) and depth to top, and
    is empty for an area.

    A body also carries its own cell centres (``points``: easting, northing, elevation), their
    size (``cell_m``) and, where its inventory gave them, each centre's depth below the model's
    ground (``depths``), and the models are read in those cells: the prism of a dipping sheet's
    footprint between its top and base holds far more ground than the sheet.

    ``selected`` names the kind of evidence a body was drawn for and the levels drawing it
    implies (``deposit_sources.SELECTED_BY``); an area was drawn for nothing.
    """

    key: str
    kind: str
    name: str
    area: str | None
    footprint: Any
    depth_from_m: float
    depth_to_m: float
    geometry: Mapping[str, Any] = field(default_factory=dict)
    points: np.ndarray | None = None
    cell_m: float = 0.0
    selected: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    depths: np.ndarray | None = None


def unobserved(reason: str, **measure) -> Observation:
    return Observation(None, reason, measure)


#: The methods whose cells are a 2.5-D section's: each stands for an area in its line's plane,
#: not a volume.
SECTION_METHODS = frozenset({"ip_2d"})


#: What the evidence calls each method's model where it names the representation it scored.
REPRESENTATION = {
    "magnetic": "3-D magnetic model",
    "ip_3d": "joint 3-D model",
    "ip_2d": "2.5-D section",
    "resistivity_3d": "joint 3-D model's resistivity",
}


#: How a place several models of the same readings interpret is read: by every model that
#: interprets it (``off``, the method of record), or by one of them
#: (``evidence_ownership.one_per_place``), given by the provisional rule or by its reverse, for
#: the sensitivity of the results to the rule (the owner's decision of 10 December 2026: the
#: rule is provisional, for the comparison only; reading each place once is a scientific-method
#: change, off until the owner approves it). The specifications of deposit hypotheses and
#: deposit maps choose it (``ownership``, ``off`` by default).
Ownership = Literal["off", "provisional", "reversed"]


#: The keys of each rule in the order they are compared, as each is recorded with the places it
#: decided (:attr:`Cells.owner_rule`).
OWNERSHIP: dict[str, tuple[str, ...]] = {
    "provisional": (
        "3-D model before 2.5-D section",
        "finer inversion cell",
        "nearer core centre",
        "model name",
    ),
    "reversed": (
        "2.5-D section before 3-D model",
        "coarser inversion cell",
        "farther core centre",
        "model name",
    ),
}


@dataclass(frozen=True)
class Cells:
    """One model's cells in a common form.

    ``value`` is the model's own quantity: susceptibility in SI for a magnetic model,
    chargeability in mV/V for an IP one, resistivity in ohm m for a joint 3-D model's resistivity
    (``method`` ``resistivity_3d``); ``supported`` marks the cells its depth of investigation and
    support admit for it. An IP model also carries its ``resistivity`` (ohm m) with the cells its
    resistivity DOI admits (``dc_supported``), its run's chargeable threshold and the resistivity
    dividing conductive from resistive chargeable cells; a joint model's resistivity carries the
    levels of the conductor and resistor shells its run drew (``None`` where it drew none).
    ``z`` is each cell centre's elevation, by which a body's own cells are found and every
    distance in three dimensions is measured.

    ``cell_m`` is each cell's edge (a lattice cell's, a section cell's; one number or one per
    cell): a cell's physical support is its volume, or for a 2.5-D section its area in the
    line's plane (:meth:`support`), so a model's share of anything is a share of ground and not
    of cells. ``model_cell_m`` is the edge of the inversion's own cell each was read from, the
    inversion's discretisation there, which says nothing of what the model resolves.
    ``readings`` names the readings the model was fitted to (each
    source file by its hash), by which two models are known to stand for the same readings.
    Where they do, ``owner`` says which of this model's places another of them owns
    (``evidence_ownership.one_per_place``): -1 where this model owns the place, else the index in
    ``owners`` of the model that does; ``None`` where no other model stands for its readings.
    ``owner_rule`` says, for each place another model owns, which key of the rule in force
    (``ownership``, :data:`OWNERSHIP`) gave it that place, -1 elsewhere. ``ahead`` says, for
    each model of ``owners`` (rows) and each place (columns), whether that model interprets the
    place and the rule puts it before this one, so the place goes to the first of the models
    judging a target, whichever of them abstain (:meth:`owned`).
    """

    source: str
    method: str
    x: np.ndarray
    y: np.ndarray
    depth: np.ndarray
    value: np.ndarray
    supported: np.ndarray
    resistivity: np.ndarray | None = None
    dc_supported: np.ndarray | None = None
    chargeable_mv_v: float | None = None
    resistivity_split_ohm_m: float | None = None
    conductor_ms_m: float | None = None
    resistor_ohm_m: float | None = None
    z: np.ndarray | None = None
    cell_m: Any = None
    model_cell_m: np.ndarray | None = None
    readings: tuple[str, ...] = ()
    owner: np.ndarray | None = None
    owners: tuple[str, ...] = ()
    owner_rule: np.ndarray | None = None
    ownership: Ownership = "provisional"
    ahead: np.ndarray | None = None

    @property
    def section(self) -> bool:
        return self.method in SECTION_METHODS

    def support(self) -> np.ndarray:
        """Each cell's physical support: its volume in m³, or a section cell's area in m²
        (equal where no cell size is given)."""

        count = self.value.size
        if self.cell_m is None:
            return np.ones(count)
        edge = np.broadcast_to(np.asarray(self.cell_m, dtype=float), (count,))
        return edge ** (2 if self.section else 3)

    def owned(self, judging: Collection[str] | None = None) -> np.ndarray:
        """The cells this model scores: those whose place it owns, and, where ``judging`` names
        the models that judge the present target, those where no model judging it comes before
        this one (:attr:`ahead`), so that ground the owner does not judge (a model of which the
        target holds most, say) is read by the next representation of the same readings, one
        of them, rather than by none or by every one (audit HYP-13)."""

        count = self.value.size
        if self.owner is None:
            return np.ones(count, dtype=bool)
        mine = self.owner < 0
        if judging is None:
            return mine
        judges = np.array([name in judging for name in self.owners], dtype=bool)
        if self.ahead is not None:
            return ~self.ahead[judges].any(axis=0) if judges.any() else np.ones(count, bool)
        index = np.where(mine, 0, self.owner)
        return mine | (~judges[index] if judges.size else mine)

    def owned_by(self, mask: np.ndarray) -> list[dict[str, Any]]:
        """Which models own the places of the cells ``mask`` marks, each with the key of the
        rule that gave them those places (:attr:`owner_rule`) and how many cells: one entry per
        model and key, in the order of their names. Empty where no other model stands for this
        model's readings."""

        if self.owner is None:
            return []
        taken = np.asarray(mask, dtype=bool) & (self.owner >= 0)
        rule = self.owner_rule if self.owner_rule is not None else np.full(self.owner.size, -1)
        keys = OWNERSHIP[self.ownership]
        found = Counter(zip(self.owner[taken].tolist(), rule[taken].tolist(), strict=True))
        return [
            {"model": self.owners[k], "rule": keys[r] if r >= 0 else None, "cells": count}
            for (k, r), count in sorted(
                found.items(), key=lambda item: (self.owners[item[0][0]], item[0][1])
            )
        ]


@dataclass(frozen=True)
class SystemRaster:
    """A mineral-systems run's raster of one system: the groups anomalous in each cell (255 where
    the run does not count the cell as covered), its grid, the run's minimum number of groups for
    the system and the share of the run's covered cells that reach it. ``coverage`` names what a
    covered cell is: ``observed`` (any of the system's groups is), the method of record, or
    ``testable`` (at least its minimum of groups could count once), where the run was made under
    the alternative of audit SAT-02 (``mineral_systems.covered_cells``)."""

    system: str
    counts: np.ndarray
    transform: Any
    minimum_groups: int
    run_share: float
    source: str
    coverage: str = "observed"


#: A system raster's value where no group is observed.
NOT_OBSERVED = 255


@dataclass(frozen=True)
class Geology:
    """The rock units of the declared maps: ``units`` holds each polygon's ``map``, ``area`` (the
    detail area its map belongs to, ``None`` for a licence map), ``host`` (a catalogue host class,
    ``None`` for cover) and ``intrusive``.

    ``governing`` is the map the evidence reads: every detail area's maps where they cover, and
    the licence maps on the ground no area map covers (each licence polygon cut to that ground).
    The more detailed map decides wherever it is drawn, and both the host classes and the
    intrusions come from it, so the two kinds of geological evidence never read two maps that
    disagree: a target an area map draws as carbonate is not also inside the licence map's
    granite. ``intrusive`` is the union of the governing map's intrusive polygons."""

    units: Any
    governing: Any
    intrusive: Any
    coverage: Any
    #: What every target reads alike (the host units, the intrusions' buffers), built once: a
    #: licence-wide map scores thousands of windows against the same maps.
    _kept: dict = field(default_factory=dict, compare=False, repr=False)

    @classmethod
    def of(cls, units) -> Geology:
        import pandas as pd
        from shapely import difference, union_all

        detailed = units[units["area"].notna()]
        licence = units[units["area"].isna()]
        governing = units
        if len(detailed) and len(licence):
            drawn = union_all(detailed.geometry.to_numpy())
            # Only the licence polygons that reach an area map need cutting.
            reach = np.zeros(len(licence), dtype=bool)
            reach[licence.sindex.query(drawn, predicate="intersects")] = True
            geometry = licence.geometry.to_numpy().copy()
            geometry[reach] = difference(geometry[reach], drawn)
            cut = licence.set_geometry(list(geometry), crs=licence.crs)
            cut = cut[~cut.geometry.is_empty & (cut.geometry.area > 0)]
            governing = pd.concat([detailed, cut]).reset_index(drop=True)
        intrusive = governing[governing["intrusive"].astype(bool)]
        return cls(
            units=units,
            governing=governing,
            intrusive=union_all(intrusive.geometry.to_numpy()) if len(intrusive) else None,
            coverage=union_all(units.geometry.to_numpy()),
        )

    def host_units(self):
        """The governing map's classed rock (cover left out), which every target reads its host
        from."""

        if "host" not in self._kept:
            governing = self.governing
            self._kept["host"] = governing[governing["host"].notna()]
        return self._kept["host"]

    def intrusions_within(self, distance: float):
        """The ground within ``distance`` of a mapped intrusion."""

        key = ("buffer", float(distance))
        if key not in self._kept:
            self._kept[key] = self.intrusive.buffer(distance)
        return self._kept[key]


#: The operation whose section of the processing standard sets the evidence settings' values;
#: the deposit maps' section sets the same values (``tests/test_processing_standard.py``).
EVIDENCE_STANDARD = "interpretation.deposit-hypotheses"


def standard_setting(name: str) -> Any:
    """The processing standard's value of the evidence setting ``name``: the one default of
    the setting, read wherever a reading rule or a deposit specification is made without it."""

    return operation_standard(EVIDENCE_STANDARD)[name]


def _standard(name: str) -> Any:
    return field(default_factory=partial(standard_setting, name))


@dataclass(frozen=True)
class ReadingRule:
    """How the readers count model cells and rock chips, where the method before the external
    review of 10 December 2026 and the audit of 13 December 2026 and their changes differ. Each
    change is a scientific-method change, set by the deposit specifications' setting of the same
    name; each field's default is the processing standard's value (:func:`standard_setting`).
    The owner's decision of 15 December 2026 switched on ``ground_weighting``,
    ``ip_partial_coverage``, ``resistivity_sensitivity_floor`` and ``rock_identified_tails``;
    ``exact_coverage`` and ``geology_support_weight`` stay off.

    ``ground_weighting`` (fix 6): within a model every cell counts by its physical support (a
    volume, a 2.5-D section cell's area; :meth:`Cells.support`), models are pooled by the share
    of a target's plan each sees, and a magnetic run's levels are percentiles of its ground by
    volume (``section_products.weighted_percentile``); off, every cell counts once, the models'
    cells are pooled as one population, and a run's levels are percentiles of its cells
    (``numpy.percentile``, linear between ranks).

    ``ip_partial_coverage``: the IP counts as the share of a target's plan its fits see, however
    small; off, it is not observed where they see less than the catalogue's
    ``minimum_coverage`` of it.

    ``resistivity_sensitivity_floor`` says whether the resistivity layers were cut to their DC
    fit's sensitivity floor (``deposit_sources.resistivity_keep``), which the workflow does
    before the readers see them; the resistivity reader only names it when it says why it read
    nothing.

    ``rock_identified_tails`` (the audit's CHEM-02) says whether the rock chips were judged at
    percentiles their populations identify, with each population's share at or above each
    level (``deposit_sources.judged_rocks``' ``tails``): a chip is then read at each level it is
    known at, each level's share over the chips known there, against the background share of
    the chips' own populations (``deposit_evidence.rock_suite_levels``); off, a chip is read
    only where both levels know it, against the share each percentile nominally leaves above
    it.

    ``exact_coverage`` (the audit's HYP-11): the share of a target's plan a model's cells see is
    measured as an area (``geophysical_levels.exact_coverage``); off, it is sampled on a lattice
    of half the coverage distance, which a thin target can fall between.

    ``geology_support_weight`` (the audit's HYP-06): the host rock counts as the share of a
    target's plan the governing map draws as classed rock, and the intrusion proximity as the
    share it draws at all (``deposit_evidence.geology_levels``); off, each counts as one
    observation however little of the plan is drawn.

    ``negative_support`` (the audit's HYP-04): ``detection`` keeps a magnetic or IP level that
    rests on a missing response only where a detection test shows the target would have been
    seen (``detection_capability.censored``); ``value``, the method of record, scores it as
    read."""

    ground_weighting: bool = _standard("ground_weighting")
    ip_partial_coverage: bool = _standard("ip_partial_coverage")
    resistivity_sensitivity_floor: bool = _standard("resistivity_sensitivity_floor")
    rock_identified_tails: bool = _standard("rock_identified_tails")
    exact_coverage: bool = _standard("exact_coverage")
    geology_support_weight: bool = _standard("geology_support_weight")
    negative_support: NegativeSupport = _standard("negative_support")

    def __post_init__(self) -> None:
        if self.negative_support not in NEGATIVE_SUPPORT:
            raise ValueError(
                f"negative_support must be one of {', '.join(NEGATIVE_SUPPORT)}, "
                f"not {self.negative_support!r}"
            )

    def weights(self, cells: Cells, keep: np.ndarray) -> np.ndarray:
        """Each cell's weight in its model's shares: its physical support, or 1, and 0 outside
        ``keep``."""

        return np.where(keep, cells.support() if self.ground_weighting else 1.0, 0.0)


@dataclass
class EvidenceInputs:
    """Every input the evidence is read from; ``missing`` says why an absent one is absent.

    ``ip`` holds the chargeability fits and the 2.5-D sections, ``resistivity`` each joint 3-D
    model's resistivity, read once per model as a layer of its own whatever its chargeability
    fits (``deposit_sources.resistivity_cells``). ``rule`` says how the geophysical readers
    count cells (:class:`ReadingRule`)."""

    magnetic: Sequence[Cells] = ()
    ip: Sequence[Cells] = ()
    resistivity: Sequence[Cells] = ()
    samples: Any = None
    rocks: Any = None
    systems: Mapping[str, SystemRaster] = field(default_factory=dict)
    geology: Geology | None = None
    missing: Mapping[str, str] = field(default_factory=dict)
    #: Why an element of the soils (``geochemistry``) or the rock chips (``rock_geochemistry``)
    #: can be judged in none of its populations, licence-wide (no fence and no usable
    #: percentile, every result below a detection limit above the fence, held out by the pXRF
    #: gate), which each suite's observation records for its elements judged nowhere in it.
    unjudged: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    #: Each magnetic run's background, computed once and kept between targets.
    cache: dict = field(default_factory=dict)
    rule: ReadingRule = field(default_factory=ReadingRule)


# --------------------------------------------------------------------------- shared geometry


def inside_footprint(footprint, x: np.ndarray, y: np.ndarray) -> np.ndarray:
    import shapely

    found = np.zeros(len(x), dtype=bool)
    if not len(x) or footprint is None or footprint.is_empty:
        return found
    west, south, east, north = footprint.bounds
    box = (x >= west) & (x <= east) & (y >= south) & (y <= north)
    found[box] = shapely.contains_xy(footprint, x[box], y[box])
    return found


def cell_xyz(cells: Cells, mask: np.ndarray | None = None) -> np.ndarray:
    """Easting, northing and elevation of the cells of ``mask`` (all where ``None``). Distances
    in three dimensions are measured in elevation, never in depth below ground: under sloping
    ground two cells at one depth can lie far apart, and two at different depths side by side."""

    if cells.z is None:
        raise ValueError(
            f"{cells.source}: its cells carry no elevation, so no distance in three dimensions "
            "can be measured between them"
        )
    if mask is None:
        return np.column_stack((cells.x, cells.y, cells.z))
    return np.column_stack((cells.x[mask], cells.y[mask], cells.z[mask]))
