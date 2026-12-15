"""Holes through the deposit-hypothesis bodies that glow in the 3-D view: the deposit-body tier
of the holes a drill calculation proposes (the owner's request of 30 November 2026, "link the
two", and decisions of 8 December 2026).

The 3-D view draws every body a deposit-hypotheses run ranks, solid, and glows it by its leading
deposit model's weighted support ratio against barren ground (``deposit_bands``) whatever its run ranks
first: not below 3, faintly from 3, brightly from 20 and brightest above 150. The calculation's
own tiers place holes where its sources make, or nearly make, a target, which no deposit model
decides, so a body could glow with no hole through it.
This tier proposes a hole through each body that glows (``deposit_bands.glows_in_view``: its
leading deposit model's factor is 3 or more) in the area the calculation's deposit-type link
reads, brightest first: first the bodies whose run ranks a deposit model above barren ground,
then those whose run ranks barren ground first, each of whose holes is drilled on its body's
evidence and flagged so (:data:`BARREN_FIRST_HOLE`; the owner's decision of 8 December 2026,
"include them anyway"):

- A body is tested already where a hole proposed before it (a target, near-miss or earlier
  deposit-body hole) runs at least ``designs.search.minimum_target_m`` through its own cells; it
  gets no hole of its own.
- Otherwise its ground is the calculation's grid cells inside it that a hole can reach, searched
  by the hole search every hole is designed with (``planning.search_region``: collars inside the
  boundary and off steep ground, inclinations the rigs accept and the processing standard allows,
  60 degrees below horizontal at the flattest, the rigs' depth limits and the terrain), its paths
  screened on how far they run through those cells.
- Of the feasible designs, those that run at least the minimum target metres through the body's
  own cells, read as ``drilling.deposit-check`` and the 3-D view read a hole against a body
  (``crossings.body_crossings``), are ranked by those metres, then by how near they pass the
  body's centre, then by the shorter hole, and the first is proposed (:func:`rank_body_designs`).

A body a hole aims at and that gets no hole is recorded with why: tested by another hole, outside the
calculation's ground, too shallow for a hole, or no design inside the licence running through it.
A body no design meeting every limit runs through is still drilled (the owner's decisions of 8
December 2026, "keep the drillhole regardless"): its hole is the best design found with the slope
limit and the vehicle reach set aside, or failing that with every limit but the licence boundary
set aside (the maximum length, the rigs and the separation from other holes too), the design
breaking fewest of the hole's limits first; its row's status says so and its ``site_flag`` names
each limit it breaks. The licence boundary is never set aside: a hole outside the licence cannot be
drilled.
A deposit-body hole is not a target hole: it tests a deposit-hypothesis body on that body's own
evidence, not the calculation's target, so it is named by the body's evidence
(:func:`body_evidence`); its chance of meeting the target is recorded as every hole's is, in the
columns that state it. Nothing here is drawn at random but the deviated paths, whose generator
the caller gives.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd
from pydantic import Field

from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import Contract
from mining_pipeline.core.interpretation.deposit_bands import BARREN_BAND, glows_in_view

__all__ = [
    "BARREN_FIRST_HOLE",
    "BARREN_FIRST_TRENCH",
    "BODY_BASES",
    "BODY_COLUMNS",
    "BODY_DESIGN_ORDER",
    "BODY_FLAG",
    "BODY_RULE",
    "NOT_GLOWING",
    "NOT_IN_GROUND",
    "NO_COLLAR",
    "NO_CROSSING",
    "PROPOSED",
    "TESTED",
    "TOO_SHALLOW",
    "VARIANT_COLUMNS",
    "DeclaredBodies",
    "DepositBody",
    "body_evidence",
    "body_flag",
    "body_metres",
    "brightest_first",
    "crossing_frames",
    "deviated_crossing",
    "evidence_words",
    "ground_cells",
    "path_crossings",
    "rank_body_designs",
    "tested_by",
    "variant_metres",
]

#: What became of a body of the linked area, as ``Deposit_Body_Holes.csv`` records it.
PROPOSED = "hole proposed"
NOT_GLOWING = "not glowing"
TESTED = "tested by another hole"
NOT_IN_GROUND = "outside the calculation's ground"
TOO_SHALLOW = "too shallow for a hole"
NO_COLLAR = "no feasible collar"
NO_CROSSING = "no design runs through it"
#: The field a deposit-body hole's or trench's rows, and its body's row of
#: ``Deposit_Body_Holes.csv``, carry where its body's run ranks barren ground first: what every
#: table, page and the 3-D view say of it (the view's dictionary holds the Mongolian); empty
#: otherwise.
BODY_FLAG = "body_flag"
#: Its words for a hole and for a trench (the owner's decision of 8 December 2026).
BARREN_FIRST_HOLE = (
    "barren ground ranked first; drilled on its evidence (owner's decision of 8 December 2026)"
)
BARREN_FIRST_TRENCH = (
    "barren ground ranked first; trenched on its evidence (owner's decision of 8 December 2026)"
)

#: The columns of ``Deposit_Body_Holes.csv``: every body of the linked area, glowing or not.
BODY_COLUMNS = (
    "target",
    "body",
    "area",
    "area_rank",
    "area_ranked",
    "leading_model",
    "leading_label",
    "support_ratio",
    "band",
    "glows",
    "aimed_at",
    "read_by",
    "depth_from_m",
    "depth_to_m",
    "status",
    "reason",
    "region_id",
    "grid_cells",
    "reachable_cells",
    "feasible_designs",
    "crossing_designs",
    "hole",
    "site_flag",
    "body_flag",
    "tested_by",
    "from_m",
    "to_m",
    "metres",
    "crossing_share",
)

#: The tier's rule in words, as the run records it.
BODY_RULE = (
    "Through each deposit-hypothesis body of the deposit-type link's deposit-hypotheses run that "
    "lies in the linked area and that glows in the 3-D view (its leading deposit model's weighted support "
    "ratio against barren ground at least 3), brightest first, the bodies whose run ranks a "
    "deposit model above barren ground before those whose run ranks barren ground first, the run "
    "proposes one deposit-body hole, unless a hole proposed before it already runs at least the "
    "minimum target metres through the body's own cells. Each is designed by the hole search "
    "every hole is designed with, under the same collar, boundary, slope, rig, inclination, "
    "length and separation rules, and the design running furthest through the body's own cells "
    "is proposed, then the one passing nearest its centre, then the shorter. Where no design "
    "meets every rule, the best design found with the slope limit and the vehicle reach set "
    "aside is proposed, or failing that with every rule but the licence boundary set aside, the "
    "design breaking fewest of the hole's rules first, and the hole is flagged with each rule it "
    "breaks; the licence boundary is never set aside. A deposit-body hole is not a target hole. "
    "A hole through a body whose run ranks barren ground first is drilled on the body's evidence "
    "and flagged so."
)

#: Why each rule has its value; the owner's request and the judgements behind it.
BODY_BASES = {
    "tier": (
        "The owner's request of 30 November 2026 ('link the two'): the holes should test the "
        "deposit-hypothesis bodies that glow in the 3-D view, which the calculation's own tiers "
        "do not read."
    ),
    "glow": (
        "A hole aims at a body whose leading deposit model's weighted support ratio against barren ground "
        "is at least 3, positive evidence in the categories Kass and Raftery (1995, Journal of the "
        "American Statistical Association 90, 773-795, section 3.2) give for a Bayes factor, used "
        "as a display and selection convention on this ratio, which is not one, so their meaning "
        "as evidence does not carry over exactly: the bodies that glow in the 3-D view "
        "(deposit_bands.glows_in_view), which glows a body by its ratio alone, whatever "
        "its run ranks first. A body whose run ranks barren ground first is drilled too (the "
        "owner's decision of 8 December 2026, 'include them anyway'), its hole flagged that "
        "barren ground is still ranked first and that it is drilled on its evidence."
    ),
    "area": (
        "The bodies the deposit-hypotheses run assigns to the linked area (the area its "
        "footprint shares most), the ground the specification calculates; where the link names "
        "a body, the bodies of that body's area, or that body alone where it lies in none. A "
        "specification without a link names the run and the area for the tier alone "
        "(designs.tiers.deposit_bodies; the owner's decision of 30 November 2026, for areas such "
        "as Buduunkhad BT-1 that can declare no link)."
    ),
    "order": (
        "Brightest first, by the leading support ratio, so where two bodies could share a hole "
        "the brighter one is drilled and the other is tested by its hole; the bodies whose run "
        "ranks a deposit model first before those whose run ranks barren ground first, whose "
        "holes and grounds are numbered after theirs, so drilling the second group (the owner's "
        "decision of 8 December 2026) changes no hole, ground or id of the first."
    ),
    "limits": (
        "The owner's decisions of 8 December 2026 ('keep the drillhole regardless', extended to "
        "every limit): a glowing body no design meeting every limit runs through keeps the best "
        "design found with the limits set aside, flagged with each limit it breaks. The slope "
        "limit and the vehicle reach are set aside first, as for every tier; then the hole's "
        "limits too (the maximum length, the rigs and the separation from other holes), the "
        "design breaking fewest of them first (judgement: each is a limit the owner can weigh "
        "and lift for one hole), then as any. The licence boundary, the terrain, a declared "
        "access and a path below the ground are never set aside: a hole outside the licence "
        "cannot be drilled."
    ),
    "tested": (
        "A body is tested by a hole proposed before it where that hole's planned path runs at "
        "least designs.search.minimum_target_m through the body's own cells, the length the "
        "calculation asks of a hole meeting target, and gets no hole of its own."
    ),
    "ranking": (
        "Judgement: a hole tests a body best where it runs furthest through the body's own cells "
        "and passes nearest its centre (the mean of its cells), the shorter hole breaking ties; "
        "a design running less than the minimum target metres through it is not taken to test "
        "it."
    ),
    "programme": (
        "Judgement: deposit-body holes follow the target and near-miss holes, whose ground the "
        "calculation's own evidence makes or nearly makes a target; their programme ranks "
        "continue in that order, and each keeps the programme's separation from the holes "
        "proposed before it. Where any is proposed no best exploration hole is, whose ground no "
        "plausible model makes a target and no deposit model's evidence singles out (the "
        "owner's decision of 7 December 2026)."
    ),
    "chance": (
        "Each states its chance of meeting the calculation's target as every hole does, in the "
        "ground of the body; its crossing share is the share of its plausible deviated paths "
        "(the forecast's own) that run at least the minimum target metres through the body's "
        "own cells."
    ),
}


class DeclaredBodies(Contract):
    """The deposit-hypotheses run whose solid glowing bodies a specification drills where it declares no
    deposit-type link (``designs.tiers.deposit_bodies``): the run's scientific folder
    (``hypotheses_run``), the area of it whose bodies are read (``area``, required without a link;
    with one it must be the link's area where given) and why (``basis``). Where a link is also
    declared it must name the same run, which the tier then reads as the link's: a specification
    naming two different runs is refused, since the realisations and the deposit-body holes would
    read two rankings of the same bodies."""

    hypotheses_run: str = Field(min_length=1)
    area: str | None = Field(default=None, min_length=1)
    basis: str = Field(min_length=1)


@dataclass(frozen=True)
class DepositBody:
    """A body of a deposit-hypotheses run as the tier reads it: its key in the run (``target``,
    ``<run id> <body id>``) and id, the area the run assigns it to with its rank there by the
    leading support ratio (``ranked`` bodies in all), its leading deposit model with that model's
    weighted support ratio against barren ground and band of evidence, its depths, plan footprint and its
    own cells (``centres``, ``cell_m``; none for a run written before 20 November 2026, whose
    bodies are read as the prism of their footprint between their top and base)."""

    target: str
    body: str
    area: str | None
    rank: int
    ranked: int
    model: str | None
    label: str | None
    factor: float | None
    band: str
    depth_from_m: float
    depth_to_m: float
    footprint: Any = None
    centres: np.ndarray | None = None
    cell_m: float = 0.0

    @property
    def glows(self) -> bool:
        """Whether the 3-D view glows it: its leading factor alone (``glows_in_view``)."""

        return glows_in_view(self.factor)

    @property
    def aimed(self) -> bool:
        """Whether a deposit-body hole aims at it: every body that glows, whatever its run ranks
        first (the owner's decision of 8 December 2026)."""

        return self.glows

    @property
    def barren_first(self) -> bool:
        """Whether its run ranks barren ground above every deposit model (its band reads
        ``barren``): a body drilled, where it glows, on its evidence and after the others."""

        return self.band == BARREN_BAND

    @property
    def has_cells(self) -> bool:
        return self.centres is not None and len(self.centres) > 0

    def centre(self) -> np.ndarray:
        """The body's centre: the mean of its own cells, or, read as a prism, its footprint's
        centroid with no height."""

        if self.has_cells:
            assert self.centres is not None
            return np.asarray(self.centres, float).mean(axis=0)
        point = self.footprint.centroid
        return np.array([point.x, point.y, np.nan])

    def record(self) -> dict[str, Any]:
        """The body's columns of ``Deposit_Body_Holes.csv``."""

        from mining_pipeline.core.drilling.crossings import READ_BY_CELLS, READ_BY_PRISM

        return dict.fromkeys(BODY_COLUMNS) | {
            "target": self.target,
            "body": self.body,
            "area": self.area,
            "area_rank": self.rank,
            "area_ranked": self.ranked,
            "leading_model": self.model,
            "leading_label": self.label,
            "support_ratio": self.factor,
            "band": self.band,
            "glows": self.glows,
            "aimed_at": self.aimed,
            BODY_FLAG: body_flag(self) if self.aimed else None,
            "read_by": READ_BY_CELLS if self.has_cells else READ_BY_PRISM,
            "depth_from_m": self.depth_from_m,
            "depth_to_m": self.depth_to_m,
        }


def body_evidence(row: dict[str, Any]) -> str:
    """The body a deposit-body hole runs through with its own evidence, as every page and note
    names the hole by it (the owner's decision of 7 December 2026): its id, its leading deposit
    model, that model's weighted support ratio against barren ground and the band of evidence the 3-D view
    glows it in, ``IP3D-01 (Polymetallic vein, support ratio 47, strong)``; where its run ranks
    barren ground first, its flag in place of the band (:data:`BODY_FLAG`), so every page says
    plainly that barren ground is still ranked first. ``row`` is a hole's row of the programme
    (``body_id``, ``body_model_label``, ``body_support_ratio``, ``body_band``, ``body_flag``)."""

    from mining_pipeline.core.datasets.values import as_float
    from mining_pipeline.core.interpretation.deposit_bands import factor_text

    factor = factor_text(as_float(row.get("body_support_ratio")))
    flag = row.get(BODY_FLAG)
    band = flag if isinstance(flag, str) and flag.strip() else row.get("body_band")
    return f"{row.get('body_id')} ({row.get('body_model_label')}, support ratio {factor}, {band})"


def evidence_words(row: dict[str, Any]) -> str:
    """How a deposit-body hole's or trench's page names its body's evidence: ``strong evidence``
    by its band, or where its run ranks barren ground first, its flag (:data:`BODY_FLAG`)."""

    flag = row.get(BODY_FLAG)
    return flag if isinstance(flag, str) and flag.strip() else f"{row.get('body_band')} evidence"


def body_flag(body: DepositBody, *, trench: bool = False) -> str | None:
    """What a deposit-body hole or trench through ``body`` says of it where its run ranks barren
    ground first (:data:`BARREN_FIRST_HOLE`, :data:`BARREN_FIRST_TRENCH`); None otherwise."""

    if not body.barren_first:
        return None
    return BARREN_FIRST_TRENCH if trench else BARREN_FIRST_HOLE


def brightest_first(bodies: Sequence[DepositBody]) -> list[DepositBody]:
    """``bodies`` in the order the tier takes them: those a hole aims at (they glow) whose run
    ranks a deposit model first, then those whose run ranks barren ground first, then the
    others, each group by its leading support ratio (highest first), then its rank in its area,
    then its key."""

    def key(body: DepositBody):
        factor = body.factor if body.factor is not None and math.isfinite(body.factor) else -1.0
        return (not body.aimed, body.aimed and body.barren_first, -factor, body.rank, body.target)

    return sorted(bodies, key=key)


def crossing_frames(bodies: Sequence[DepositBody]) -> tuple[pd.DataFrame, pd.DataFrame | None]:
    """``bodies`` as ``crossings.body_crossings`` reads them: their footprints and depths,
    and their own cells where any records some."""

    frame = pd.DataFrame(
        {
            "target": [body.target for body in bodies],
            "geometry": [body.footprint for body in bodies],
            "depth_from_m": [body.depth_from_m for body in bodies],
            "depth_to_m": [body.depth_to_m for body in bodies],
        }
    )
    cells = [
        pd.DataFrame(
            np.asarray(body.centres, float), columns=["easting", "northing", "elevation_m"]
        ).assign(target=body.target, cell_m=float(body.cell_m))
        for body in bodies
        if body.has_cells
    ]
    return frame, (pd.concat(cells, ignore_index=True) if cells else None)


def _samples(rows: pd.DataFrame, step_m: float) -> tuple[pd.DataFrame, dict[str, float]]:
    """Samples every ``step_m`` along each design's planned path (``rows``: ``design_id``,
    collar ``easting``, ``northing``, ``rl_m``, ``azimuth_deg``, ``dip_deg`` negative down,
    ``planned_depth_m``), keyed by design, and each design's collar elevation."""

    from mining_pipeline.core.drilling.crossings import design_collars, hole_samples

    collars = design_collars(rows)
    ground = dict(zip(collars["hole_id"], collars["elevation_m"], strict=True))
    return hole_samples(collars, step_m), ground


def path_crossings(
    rows: pd.DataFrame, bodies: Sequence[DepositBody], step_m: float, *, exact: bool = False
) -> pd.DataFrame:
    """Every stretch of each design's planned path (``rows``) inside one of ``bodies``, keyed by
    ``design_id`` in ``hole_id`` (``crossings.CROSSING_COLUMNS``), sampled every ``step_m`` or
    measured exactly through the bodies' cells (``exact``, ``TrajectorySearch.exact_crossings``)."""

    from mining_pipeline.core.drilling.crossings import CROSSING_COLUMNS, body_crossings

    if not len(rows) or not len(bodies):
        return pd.DataFrame(columns=list(CROSSING_COLUMNS))
    samples, ground = _samples(rows, step_m)
    frame, cells = crossing_frames(bodies)
    return body_crossings(samples, ground, frame, cells, exact=exact)


def body_metres(
    rows: pd.DataFrame, body: DepositBody, step_m: float, *, exact: bool = False
) -> pd.DataFrame:
    """For each design of ``rows``: how far its planned path runs through ``body``'s own cells
    in all (``body_m``, the sum of its stretches inside) and in its longest unbroken stretch
    (``body_longest_m``), from where to where along the hole (``body_from_m``, ``body_to_m``,
    the top of its first stretch inside and the base of its last), and how near it passes the
    body's centre (``body_core_distance_m``: in plan alone for a body read as a prism), sampled
    every ``step_m``, the stretches measured exactly through the cells where ``exact``
    (``crossings.body_crossings``)."""

    from mining_pipeline.core.drilling.crossings import body_crossings

    samples, ground = _samples(rows, step_m)
    frame, cells = crossing_frames([body])
    stretches = body_crossings(samples, ground, frame, cells, exact=exact)
    centre = body.centre()
    points = samples[["easting", "northing", "elevation_m"]].to_numpy(float)
    reach = (
        np.linalg.norm(points[:, :2] - centre[:2], axis=1)
        if not math.isfinite(centre[2])
        else np.linalg.norm(points - centre, axis=1)
    )
    nearest = pd.Series(reach, index=samples["hole_id"].to_numpy()).groupby(level=0).min()
    found = stretches.assign(metres=stretches["to_m"] - stretches["from_m"]).groupby("hole_id")
    designs = rows["design_id"].astype(str)
    metres = found["metres"].sum()
    return pd.DataFrame(
        {
            "design_id": designs.to_numpy(),
            "body_m": designs.map(metres).fillna(0.0).to_numpy(float),
            "body_longest_m": designs.map(found["metres"].max()).fillna(0.0).to_numpy(float),
            "body_from_m": designs.map(found["from_m"].min()).to_numpy(float),
            "body_to_m": designs.map(found["to_m"].max()).to_numpy(float),
            "body_core_distance_m": designs.map(nearest).to_numpy(float),
        }
    )


_KEYS = ("hole", "body_target")
_VARIANT_MEASURES = ("body_m", "body_longest_m", "body_from_m", "body_to_m")
#: The columns of ``Deposit_Body_Hole_Variants.csv``: each proposed deposit-body hole measured
#: against its body in each of the body's inventory variants (:func:`variant_metres`).
VARIANT_COLUMNS = (
    "hole",
    "body_target",
    "variant",
    "family",
    "tests",
    "present",
    "topology",
    "variant_cells",
    *_VARIANT_MEASURES,
)


def variant_metres(
    rows: pd.DataFrame,
    body: DepositBody,
    variants: pd.DataFrame,
    step_m: float,
    *,
    exact: bool = False,
) -> pd.DataFrame:
    """Each design of ``rows`` measured against ``body`` in each of its inventory variants
    (``variants``: the body's rows of the deposit-hypotheses run's variant cells,
    ``body_inventory.VARIANT_CELL_COLUMNS``) by :func:`body_metres`, as its own cells are: how
    far its planned path runs through the region the variant matches to the body, and from where
    to where along the hole; nothing where the body is absent from the variant. ``tests`` is
    false for a variant that tests nothing (a cutoff coinciding with another level). A record
    beside the ranking: no design is chosen or ranked by it (audit finding GEO-04)."""

    from dataclasses import replace

    found = []
    designs = rows["design_id"].astype(str).tolist()
    for (name, family), part in variants.groupby(["variant", "family"], sort=False):
        located = part[["easting", "northing", "elevation_m"]].dropna()
        present = bool(part["present"].iloc[0]) and len(located) > 0
        topology = part["topology"].iloc[0] if "topology" in part else None
        common = {
            "variant": name,
            "family": family,
            "tests": bool(part["tests"].iloc[0]),
            "present": present,
            "topology": topology if isinstance(topology, str) else None,
            "variant_cells": int(len(located)),
        }
        if not present:
            found += [
                {
                    "design_id": design,
                    **common,
                    "body_m": 0.0,
                    "body_longest_m": 0.0,
                    "body_from_m": np.nan,
                    "body_to_m": np.nan,
                }
                for design in designs
            ]
            continue
        cells = replace(
            body,
            centres=located.to_numpy(float),
            cell_m=float(part["cell_m"].iloc[0]),
        )
        measured = body_metres(rows, cells, step_m, exact=exact)
        found += [
            {
                "design_id": str(item["design_id"]),
                **common,
                **{column: item[column] for column in _VARIANT_MEASURES},
            }
            for item in measured.to_dict("records")
        ]
    return pd.DataFrame(
        found, columns=["design_id", *(name for name in VARIANT_COLUMNS if name not in _KEYS)]
    )


def rank_body_designs(table: pd.DataFrame) -> pd.DataFrame:
    """A body's designs, best first (``BODY_DESIGN_ORDER``): those breaking fewest of the hole's
    limits (``limits_broken``: the length, the rigs and the separation, which only a design kept
    with every limit but the boundary set aside breaks; ``collar_sites.SITE_FLAG``), then, where
    a declared plane of the mineralisation applies to the body's ground, by the true thickness
    they cross (``body_true_m``, empty without one), then furthest through the body's own cells
    (``body_m``), then nearest its centre (``body_core_distance_m``), then shorter, then by id;
    with ``pareto_optimal`` over those metres, the information gain and the length, as the other
    tiers mark theirs."""

    from mining_pipeline.core.drilling.collar_sites import broken_limits
    from mining_pipeline.core.drilling.planning import in_order, pareto_front

    if table.empty:
        return table
    frame = table.assign(
        pareto_optimal=pareto_front(table, maximise=("body_m", "information_gain_nats")),
        limits_broken=[len(broken_limits(row)) for row in table.to_dict("records")],
        body_true_m=table.get("body_true_m", np.nan),
    )
    return in_order(frame, BODY_DESIGN_ORDER)


#: The order :func:`rank_body_designs` puts a body's designs in, best first: each column with
#: whether it ascends.
BODY_DESIGN_ORDER = (
    ("limits_broken", True),
    ("body_true_m", False),
    ("body_m", False),
    ("body_core_distance_m", True),
    ("planned_depth_m", True),
    ("design_id", True),
)


def ground_cells(
    model, body: DepositBody, depth: np.ndarray, eligible: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """The calculation's grid cells inside ``body`` (flat indices), and those of them a hole can
    reach: below ground and ``eligible`` (at or below the minimum target depth). A cell is inside
    where its centre lies in one of the body's own cells or holds one of their centres, so a grid
    finer or coarser than the body's lattice keeps all of it; a body read as a prism holds the
    cells whose centres lie in its footprint between its top and base below the ground
    (``depth``, each cell centre's depth below its column's ground)."""

    from shapely import contains_xy

    from mining_pipeline.core.drilling.crossings import in_cells

    centres = model.centres()
    if body.has_cells:
        assert body.centres is not None
        own = np.asarray(body.centres, float)
        inside = in_cells(centres, own, float(body.cell_m))
        held = np.asarray(model.cell_index(own))
        inside[held[held >= 0]] = True
    else:
        inside = (
            contains_xy(body.footprint, centres[:, 0], centres[:, 1])
            & (depth >= body.depth_from_m)
            & (depth <= body.depth_to_m)
        )
    cells = np.flatnonzero(inside)
    below = np.asarray(model.below_ground, bool).reshape(-1)
    reach = cells[below[cells] & np.asarray(eligible, bool)[cells]]
    return cells, reach


def tested_by(
    holes: pd.DataFrame, body: DepositBody, step_m: float, minimum_m: float, *, exact: bool = False
) -> dict[str, Any] | None:
    """The first of ``holes`` (proposed before the body is searched, in programme order, with
    ``drill_hole_id`` and their planned paths) whose planned path runs at least ``minimum_m``
    through ``body``'s own cells, with how far and where; ``None`` where none does."""

    if not len(holes):
        return None
    found = body_metres(
        holes.assign(design_id=holes["drill_hole_id"].astype(str)), body, step_m, exact=exact
    )
    for row in found.to_dict("records"):
        if row["body_m"] >= minimum_m:
            return {
                "hole": row["design_id"],
                "metres": float(row["body_m"]),
                "from_m": float(row["body_from_m"]),
                "to_m": float(row["body_to_m"]),
            }
    return None


def deviated_crossing(row: dict, body: DepositBody, search, *, rng, minimum_m: float) -> dict:
    """How far ``row``'s plausible deviated paths (``planning.deviated_paths`` from ``rng``, the
    generator the hole's forecast draws its paths from, so these are the forecast's own paths)
    run through ``body``'s own cells: the share running at least ``minimum_m``
    (``body_crossing_share``) and the 10th, 50th and 90th percentiles of the metres."""

    from mining_pipeline.core.drilling.crossings import body_crossings
    from mining_pipeline.core.drilling.planning import deviated_paths

    depths, paths = deviated_paths(row, search, rng=rng)
    draws = paths.shape[0]
    step = float(search.step_m)
    samples = pd.DataFrame(
        {
            "hole_id": np.repeat(np.arange(draws).astype(str), len(depths)),
            "from_m": np.tile(depths - step / 2, draws),
            "to_m": np.tile(depths + step / 2, draws),
            "easting": paths[:, :, 0].ravel(),
            "northing": paths[:, :, 1].ravel(),
            "elevation_m": paths[:, :, 2].ravel(),
        }
    )
    ground = {str(k): float(row["rl_m"]) for k in range(draws)}
    frame, cells = crossing_frames([body])
    stretches = body_crossings(samples, ground, frame, cells)
    metres = (
        (stretches["to_m"] - stretches["from_m"])
        .groupby(stretches["hole_id"])
        .sum()
        .reindex([str(k) for k in range(draws)], fill_value=0.0)
        .to_numpy(float)
    )
    p10, p50, p90 = np.percentile(metres, [10, 50, 90])
    return {
        "body_crossing_share": float(np.mean(metres >= minimum_m)),
        "deviated_body_m_p10": float(p10),
        "deviated_body_m_p50": float(p50),
        "deviated_body_m_p90": float(p90),
    }
