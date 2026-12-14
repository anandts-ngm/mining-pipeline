"""The tier of every hole a drill calculation proposes: a target hole, a near-miss hole, a
deposit-body hole or a best exploration hole.

A calculation always proposes holes where its evidence allows (the owner's decision of 24
November 2026), in these tiers:

- **target**: the holes designed into the target volumes, the cells whose persistence is decided
  at or above the bar. They are the programme the calculation has always chosen.
- **near miss**: holes designed by the same search into each ground the calculation calls a
  near miss: a connected group of cells whose persistence reaches the survey design's floor and
  holds no cell of a target or undecided volume (``survey_design.focus_regions``), and each
  undecided volume, whose persistence could reach the bar but is not decided to, which is nearer
  still. They are proposed beside the target holes where there are any (the owner's decision of
  24 November 2026), and in their place where there are none. A near miss is drilled at every
  one of its cells, however shallow (the owner's decision of 7 December 2026), where a target
  volume is drilled only at its cells at or below the minimum target depth; a near miss that
  reaches the ground is trenched too (``trench_design``).
- **deposit body**: where the specification links its realisations to the deposit models, a
  hole through each deposit-hypothesis body that glows in the 3-D view and that no hole proposed
  before it tests (``body_holes``, the owner's request of 30 November 2026), ranked after the
  target and near-miss holes.
- **best exploration**: only where the calculation proposes no target, near-miss or
  deposit-body hole (the owner's decision of 7 December 2026), the hole aimed at the ground
  closest to being a target, with the next two options behind it. Closest is the highest
  persistence among the cells a hole can reach or, where none of them has any, the highest mean
  combined belief; a ground is the connected cells around a peak that stand at or above half its
  height over the background. A specification switches this tier off with
  ``designs.tiers.exploration_holes`` 0 and the basis it states in ``designs.tiers.basis`` (the
  owner's decision of 14 December 2026); its run then searches no exploration ground, and where
  it proposes no other hole it says that the tier is switched off and quotes that basis
  (:func:`exploration_switched_off`).

A near-miss or best exploration hole is aimed only at ground at least two kinds of evidence read
(``designs.tiers.minimum_kinds``, the owner's decision of 1 December 2026, as a trench needs two
kinds of surface evidence); ground one kind of data alone reads gets no hole and waits for a
second kind.

What a target is changes in no tier: the bar, the target volumes, the hold-out and every chance
of meeting target are the calculation's own. A hole's chance of meeting target is the share of
the plausible realisations in which it crosses target, as for every design, and it may be small
or nothing; the tier says how the hole was chosen, never that it holds a target. Every hole
carries its tier, and the id of a near-miss or best exploration hole carries its tier's code.
Nothing here is drawn at random.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any

import numpy as np
import pandas as pd

__all__ = [
    "DEPOSIT_BODY",
    "EXPLORATION",
    "EXPLORATION_ORDER",
    "GROUND_COLUMNS",
    "NEAR_MISS",
    "TARGET",
    "TIERS",
    "TIER_BASES",
    "TIER_CODES",
    "HoleTiers",
    "aim_values",
    "evidence_kinds",
    "exploration_grounds",
    "exploration_switched_off",
    "ground_row",
    "kinds_agreeing",
    "kinds_in",
    "named_near_misses",
    "near_miss_grounds",
    "path_aim",
    "pick_apart",
    "rank_exploration",
    "tier_of",
]

TARGET, NEAR_MISS, EXPLORATION = "target", "near miss", "best exploration"
DEPOSIT_BODY = "deposit body"
#: The tiers in the order their holes are ranked in a programme.
TIERS = (TARGET, NEAR_MISS, DEPOSIT_BODY, EXPLORATION)
#: The code a tier's grounds and holes are named with (``NM01``, ``<prefix>-NM01``), so a hole's
#: id says its tier wherever it is quoted. ``DB`` (deposit body) is taken by no other id the
#: calculation writes: target volumes are ``TV``, shared surface anomalies ``SA``, trenches
#: ``TR``, and no licence's area or hole prefix holds it.
TIER_CODES = {NEAR_MISS: "NM", DEPOSIT_BODY: "DB", EXPLORATION: "EX"}


def tier_of(value) -> str:
    """A design's tier as its row records it; a row from a run made before the tiers, which
    designed target holes only, is a target hole."""

    return value if isinstance(value, str) and value in TIERS else TARGET


@dataclass(frozen=True)
class HoleTiers:
    """How the near-miss and best exploration holes are chosen (``designs.tiers``); every
    default's basis is in :data:`TIER_BASES`. Where a near miss lies and how many grounds are
    near misses are the survey design's settings (``designs.surveys.persistence_floor`` and
    ``maximum_regions``, their defaults where the block is not declared), so the holes are aimed
    at the grounds the calculation already calls near misses. ``deposit_bodies`` names the
    deposit-hypotheses run and area whose glowing bodies the deposit-body holes go through where
    the specification declares no deposit-type link (``body_holes.DeclaredBodies``); none by
    default. ``exploration_holes`` 0 switches the best exploration holes off (:attr:`explores`),
    and is refused without a ``basis`` saying why, so an area never loses the tier silently."""

    holes_per_near_miss: int = 1
    exploration_grounds: int = 3
    exploration_holes: int = 3
    half_maximum: float = 0.5
    minimum_kinds: int = 2
    deposit_bodies: dict[str, Any] | None = None
    basis: str = field(default="", compare=False)

    def __post_init__(self) -> None:
        # The search reads these counts and the run's record and its no-hole sentence read them
        # again, so each must be the one whole number both read: int(0.5) or int("0") would
        # switch the search off while the record still read the tier as on.
        for name, least in (
            ("holes_per_near_miss", 1),
            ("exploration_grounds", 1),
            ("minimum_kinds", 1),
            ("exploration_holes", 0),
        ):
            if type(getattr(self, name)) is not int:
                raise ValueError(f"designs.tiers.{name} must be a whole number")
            if getattr(self, name) < least:
                raise ValueError(
                    f"designs.tiers.{name} must be " + ("at least one" if least else "zero or more")
                )
        if not self.explores and not (isinstance(self.basis, str) and self.basis.strip()):
            raise ValueError(
                "designs.tiers.exploration_holes 0 switches the best exploration holes off, and "
                "designs.tiers.basis must say why"
            )
        half = self.half_maximum
        if isinstance(half, bool) or not isinstance(half, int | float) or not 0.0 < half < 1.0:
            raise ValueError("designs.tiers.half_maximum must lie strictly between 0 and 1")
        if self.deposit_bodies is not None:
            from mining_pipeline.core.drilling.body_holes import DeclaredBodies

            DeclaredBodies.model_validate(self.deposit_bodies)

    @classmethod
    def declared(cls, block: dict[str, Any] | None) -> HoleTiers:
        """The settings ``designs.tiers`` declares, the defaults where it declares none."""

        return cls(**(block or {}))

    @property
    def explores(self) -> bool:
        """Whether the run proposes best exploration holes where it proposes no other hole."""

        return self.exploration_holes > 0

    def record(self) -> dict[str, Any]:
        values = asdict(self)
        values.pop("basis")
        return values


def exploration_switched_off(record: dict[str, Any] | None) -> str | None:
    """The sentence saying that the area's specification switched the best exploration holes
    off, quoting the basis it states, read from the tiers' record (``hole_tiers`` in
    ``Designs_Summary.json``, with its ``settings`` and ``declared_basis``); None where the tier
    is on, as in every run made before it could be switched off."""

    record = record or {}
    if (record.get("settings") or {}).get("exploration_holes", 1) != 0:
        return None
    basis = str(record.get("declared_basis") or "").strip().rstrip(".")
    return (
        "Best exploration holes are switched off in the area's specification "
        f'(designs.tiers.exploration_holes is 0), on the basis it states: "{basis}".'
    )


#: Why each setting and rule has its default; a specification states its own values' basis in
#: ``basis``.
TIER_BASES = {
    "tiers": (
        "The owner's decisions of 24 November 2026: where the calculation finds a target, its "
        "target holes are proposed, with the near misses drilled beside them; where it finds "
        "none, the near misses are drilled. The owner's decision of 7 December 2026: the closest "
        "and best exploration hole, with the next two options behind it, is proposed only where "
        "no target, near-miss or deposit-body hole is, so a calculation that drills the "
        "deposit-hypothesis bodies proposes no exploration hole beside them. The persistence bar "
        "and what a target is stay as they are."
    ),
    "near_miss": (
        "A near miss is a ground the calculation's survey design names (survey_design."
        "focus_regions): the 26-connected cells whose persistence reaches designs.surveys."
        "persistence_floor (0.1 unless declared, a third of the scout bar of 0.3, a judgement) "
        "and that hold no cell of a target or undecided volume, among the designs.surveys."
        "maximum_regions (6) grounds with the most expected target cells. An undecided volume, "
        "whose persistence could reach the bar at the upper end of its interval but is not "
        "decided to, is nearer than a near miss and is drilled in this tier too (judgement)."
    ),
    "near_miss_depth": (
        "The owner's decision of 7 December 2026: a near miss gets a hole at any depth, beside "
        "the trench designed across it where it reaches the ground. Its hole search is aimed at "
        "every one of its cells below the ground and counts target metres in them, however "
        "shallow, where a target volume is drilled only at its cells at or below "
        "designs.minimum_target_depth_m (planning.admit_regions); the near miss needs "
        "targets.minimum_cells cells or, where it has fewer, all of them, read by the kinds of "
        "evidence minimum_kinds asks for. It replaces the decision of 24 November 2026, under "
        "which a near miss above the minimum target depth was trenched and not drilled."
    ),
    "holes_per_near_miss": (
        "Judgement: one hole tests whether a near miss holds target, chosen from the near "
        "miss's searched designs by the programme's own greedy utility; a second hole would be "
        "planned on its result."
    ),
    "exploration_aim": (
        "Judgement: the cells closest to being a target are those a target is made in most "
        "often (persistence); where no cell a hole can reach has any persistence, those whose "
        "evidence comes nearest the belief cutoff that makes a target, the mean combined belief "
        "over the realisations. A hole can reach the cells below ground in the analysis extent "
        "and at or below designs.minimum_target_depth_m."
    ),
    "half_maximum": (
        "Judgement, on the half-maximum convention by which an anomaly's extent is read where it "
        "stands at least half its peak above the background (its half-width; Telford, Geldart "
        "and Sheriff 1990, Applied Geophysics, 2nd edition): a ground is the 26-connected cells "
        "around a peak whose aim reaches the background plus half the peak's height above it, "
        "the background being the median of the aim over the cells a hole can reach, and its "
        "holes count it grown by designs.search.region_dilation_cells, as every region and focus "
        "region is grown."
    ),
    "minimum_kinds": (
        "The owner's decision of 1 December 2026: a near-miss or best exploration hole is aimed "
        "only at ground at least two kinds of evidence read, so a hole is never chosen on one "
        "kind of data alone, as a trench needs two kinds of surface evidence (the owner's "
        "decision of 27 November 2026). A kind reads a cell where it commits any mass there, to "
        "target or against it (ground a survey cannot see is uncommitted); a group of dependent "
        "sources (targets.dependent_sources) counts once, as it counts once in the combination. "
        "Whether the kinds agree is weighed by the combined belief that picks the ground. A near "
        "miss is drilled only where as many of its cells as it needs for a hole are read by "
        "that many kinds; the best exploration ground is sought only among such cells. Ground "
        "one kind alone reads waits for a second; target and deposit-body holes are chosen by "
        "their own tests."
    ),
    "exploration_grounds": (
        "Judgement: the three highest distinct peaks are searched, each ground taken out with "
        "the cells its growth reaches before the next peak is found, so the options behind the "
        "best hole may lie on other ground."
    ),
    "exploration_holes": (
        "The owner's decision of 24 November 2026: the best exploration hole and the next two "
        "options behind it, each at least designs.search.minimum_separation_m from those before "
        "it, as programme holes keep apart; proposed only where no target, near-miss or "
        "deposit-body hole is (the owner's decision of 7 December 2026)."
    ),
    "exploration_ranking": (
        "Judgement: best exploration designs are ranked by the aim along them (the aim of the "
        "cells of their ground summed over the planned path's samples, in aim-metres), then by "
        "information gain, then by shorter length. Where no plausible model makes a target, a "
        "hole meets none in any, and the target utility the programme is chosen by cannot rank "
        "them."
    ),
    "chance": (
        "Every hole states its chance of meeting target as every design does: the share of the "
        "plausible realisations in which it crosses at least designs.search.minimum_target_m of "
        "target true width in the ground it is aimed at (hit_fraction, and over its deviated "
        "paths deviated_hit_fraction), with its expected target metres and their P10/P50/P90. "
        "The ground interval is where the planned path passes through that ground (the cells it "
        "counts), so a hole that meets target in no model still states the interval it tests."
    ),
}

#: The columns of ``Hole_Tier_Grounds.csv``, so a run with no ground still writes them.
GROUND_COLUMNS = (
    "region_id",
    "tier",
    "ground_status",
    "focus_id",
    "holds",
    "cells",
    "deep_cells",
    "expected_target_cells",
    "persistence_max",
    "aim_measure",
    "aim_peak",
    "aim_floor",
    "belief_max",
    "depth_top_m",
    "depth_bottom_m",
    "centroid_easting",
    "centroid_northing",
    "centroid_elevation_m",
    "status",
    "reason",
    "feasible_designs",
    "holes",
)


def _centroid(model, cells: np.ndarray, weight: np.ndarray) -> np.ndarray:
    weight = np.maximum(np.asarray(weight, float), 1e-12)
    return (model.centres()[cells] * weight[:, None]).sum(axis=0) / weight.sum()


def ground_row(model, depth, cells, **values) -> dict[str, Any]:
    """A row of ``Hole_Tier_Grounds.csv`` for the ground of ``cells``, its persistence, belief
    and depths read from ``model``, with ``values`` set."""

    persistence = np.asarray(model.persistence, float)
    belief = np.asarray(model.belief_mean, float)
    cell = model.grid.cell
    found = dict.fromkeys(GROUND_COLUMNS)
    found.update(
        cells=int(len(cells)),
        persistence_max=float(persistence[cells].max()) if len(cells) else math.nan,
        belief_max=float(belief[cells].max()) if len(cells) else math.nan,
        depth_top_m=float(depth[cells].min() - cell / 2.0) if len(cells) else math.nan,
        depth_bottom_m=float(depth[cells].max() + cell / 2.0) if len(cells) else math.nan,
        feasible_designs=0,
        holes="",
    )
    found.update(values)
    return found


def evidence_kinds(model) -> tuple[list[str], list[np.ndarray]]:
    """Each kind of evidence the target model reads and the cells it reads: every source, a
    group of dependent sources counted once, as the cautious rule counts it once in the
    combination.

    A source reads a cell where it commits any mass there, to target or against it, in any
    realisation (its mean target or against mass is above nothing). Ground a survey cannot see is
    uncommitted, so a cell no IP line or magnetic model reaches is not read by IP or magnetics,
    and a source declared with no trust (reliability 0) reads nothing. Whether the kinds that
    read a cell agree is the combined belief's to weigh, which picks the ground."""

    target = model.source_target_mean
    against = model.source_against_mean
    grouped = {name: group for group in getattr(model, "dependent", ()) for name in group}
    names, masks, seen = [], [], set()
    for name in target:
        if name in seen:
            continue
        members = [m for m in grouped.get(name, (name,)) if m in target]
        seen.update(members)
        names.append(" + ".join(members))
        masks.append(
            np.logical_or.reduce(
                [
                    (np.asarray(target[m], float) > 0)
                    | (np.asarray(against.get(m, 0.0), float) > 0)
                    for m in members
                ]
            )
        )
    return names, masks


def kinds_agreeing(model) -> np.ndarray:
    """How many kinds of evidence (:func:`evidence_kinds`) read each cell."""

    _names, masks = evidence_kinds(model)
    if not masks:
        return np.zeros(model.grid.count, np.int16)
    return np.sum(masks, axis=0, dtype=np.int16)


def kinds_in(model, cells: np.ndarray) -> list[str]:
    """The kinds of evidence that read any of ``cells``."""

    names, masks = evidence_kinds(model)
    return [name for name, mask in zip(names, masks, strict=True) if mask[cells].any()]


def named_near_misses(
    model,
    depth: np.ndarray,
    *,
    floor: float,
    dilation: int,
    regions,
    undecided,
    maximum: int,
):
    """The near misses and undecided volumes the tiers name (``NM01``, ...), most expected
    target cells first, each with its ``survey_design.FocusRegion``; and the record of those
    left beyond ``maximum``. The grounds are the survey design's (``survey_design.focus_regions``
    with ``floor``, ``dilation`` and ``maximum``); its target volumes are the target tier's and
    are left out."""

    from mining_pipeline.core.drilling.survey_design import focus_regions

    focus, left = focus_regions(
        model,
        depth,
        floor=floor,
        dilation=dilation,
        regions=regions,
        undecided=undecided,
        maximum=maximum,
    )
    named = [
        (f"{TIER_CODES[NEAR_MISS]}{k:02d}", f)
        for k, f in enumerate((f for f in focus if f.status != "target"), start=1)
    ]
    return named, [item for item in left if item["status"] != "target"]


def near_miss_grounds(
    model,
    depth: np.ndarray,
    *,
    floor: float,
    dilation: int,
    regions,
    undecided,
    maximum: int,
    minimum_cells: int,
    minimum_kinds: int = 1,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The near misses and undecided volumes to drill, most expected target cells first, and a
    row of ``Hole_Tier_Grounds.csv`` for every one of them, drilled or not.

    The grounds are :func:`named_near_misses`'. A ground is drilled at every one of its cells,
    however shallow (the owner's decision of 7 December 2026; ``depth``, each cell centre's
    depth below its column's ground, gives its rows' depths), and needs ``minimum_cells`` cells
    or, where it has fewer, all of them, read by at least ``minimum_kinds`` kinds of evidence
    (:func:`kinds_agreeing`). Each drilled ground is a region as ``planning.search_region``
    takes one (``region_id`` ``NM01``, ..., its cells and their persistence-weighted
    ``centroid``); its row's ``deep_cells`` counts the cells its holes are aimed at, every one
    of its cells."""

    named, left = named_near_misses(
        model,
        depth,
        floor=floor,
        dilation=dilation,
        regions=regions,
        undecided=undecided,
        maximum=maximum,
    )
    persistence = np.asarray(model.persistence, float)
    kinds = kinds_agreeing(model)
    grounds, rows = [], []
    for region_id, f in named:
        cells = np.asarray(f.cells)
        needed = min(int(minimum_cells), len(cells))
        agreeing = int((kinds[cells] >= int(minimum_kinds)).sum())
        row = ground_row(
            model,
            depth,
            cells,
            region_id=region_id,
            tier=NEAR_MISS,
            ground_status=f.status,
            focus_id=f.focus_id,
            holds="; ".join(f.holds),
            deep_cells=int(len(cells)),
            expected_target_cells=float(persistence[cells].sum()),
            aim_measure="persistence",
            aim_peak=float(persistence[cells].max()) if len(cells) else math.nan,
            aim_floor=float(floor),
        )
        if agreeing < needed:
            row.update(
                status="one kind of evidence",
                reason=(
                    f"{agreeing} of its cells are read by {int(minimum_kinds)} or more kinds "
                    f"of evidence and a hole needs {needed} (designs.tiers.minimum_kinds); read "
                    f"by {', '.join(kinds_in(model, cells)) or 'nothing'}"
                ),
            )
        else:
            centroid = _centroid(model, cells, persistence[cells])
            row.update(
                status="searched",
                reason="",
                centroid_easting=float(centroid[0]),
                centroid_northing=float(centroid[1]),
                centroid_elevation_m=float(centroid[2]),
            )
            grounds.append({"region_id": region_id, "cells": cells, "centroid": centroid})
        rows.append(row)
    for item in left:
        rows.append(
            dict.fromkeys(GROUND_COLUMNS)
            | {
                "region_id": "",
                "tier": NEAR_MISS,
                "ground_status": item["status"],
                "focus_id": item["focus_id"],
                "holds": "; ".join(item["holds"]),
                "cells": item["cells"],
                "persistence_max": item["persistence_max"],
                "status": "beyond the maximum",
                "reason": item["reason"],
            }
        )
    return grounds, rows


def aim_values(model, reach: np.ndarray) -> tuple[str | None, np.ndarray]:
    """What makes a cell closest to being a target, and its value in every cell: persistence
    where any cell in ``reach`` (flat, the cells a hole can reach) has some, else the mean
    combined belief; ``None`` where neither is above nothing anywhere in reach."""

    persistence = np.asarray(model.persistence, float)
    belief = np.asarray(model.belief_mean, float)
    reach = np.asarray(reach, bool)
    if (persistence[reach] > 0).any():
        return "persistence", persistence
    if (belief[reach] > 0).any():
        return "mean belief", belief
    return None, np.zeros(model.grid.count)


def exploration_grounds(
    model,
    depth: np.ndarray,
    reach: np.ndarray,
    *,
    count: int,
    half_maximum: float,
    dilation: int,
    minimum_kinds: int = 1,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """The grounds closest to being a target, highest peak first, at most ``count``; a row of
    ``Hole_Tier_Grounds.csv`` for each; and what they were found by (``aim_measure``, the
    ``background`` and why none was found where none was).

    ``reach`` (flat) holds the cells a hole can reach. Each ground is the 26-connected cells in
    reach that at least ``minimum_kinds`` kinds of evidence read (:func:`kinds_agreeing`), around the highest remaining peak of the aim (:func:`aim_values`)
    at or above the background plus ``half_maximum`` of the peak's height above it, the
    background being the median of the aim over every cell in reach. The ground and the cells
    its growth by ``dilation`` reaches are taken out before the next peak is sought, so the
    grounds are distinct; a peak no higher than the background ends the search. Each ground is a
    region as ``planning.search_region`` takes one (``EX01``, ..., with its cells, its
    aim-weighted ``centroid`` and ``aim`` the values its designs are screened and ranked on)."""

    from mining_pipeline.core.drilling.planning import dilate
    from mining_pipeline.core.interpretation.volume_stack import target_components

    shape = model.grid.shape
    reach = np.asarray(reach, bool) & np.asarray(model.below_ground, bool).reshape(-1)
    measure, values = aim_values(model, reach)
    record: dict[str, Any] = {"aim_measure": measure, "background": None, "why": ""}
    if measure is None:
        record["why"] = (
            "no source committed any belief to target in the ground a hole can reach, so no "
            "ground is closer to being a target than another"
        )
        return [], [], record
    background = float(np.median(values[reach]))
    record["background"] = background
    free = reach & (kinds_agreeing(model) >= int(minimum_kinds))
    if not free.any():
        read = kinds_in(model, np.flatnonzero(reach))
        record["why"] = (
            f"no ground a hole can reach is read by {int(minimum_kinds)} or more kinds of "
            f"evidence (designs.tiers.minimum_kinds): "
            + (f"{read[0]} alone reads it" if len(read) == 1 else
               f"{', '.join(read)} read it, never the same ground" if read else "nothing reads it")
            + ", so it waits for a second kind of evidence"
        )  # fmt: skip
        return [], [], record
    grounds, rows = [], []
    for k in range(1, int(count) + 1):
        if not free.any():
            break
        peak_cell = int(np.argmax(np.where(free, values, -np.inf)))
        peak = float(values[peak_cell])
        if peak <= background:
            if not grounds:
                record["why"] = (
                    f"no cell a hole can reach stands above the background {measure} of "
                    f"{background:.3g}"
                )
            break
        floor = background + float(half_maximum) * (peak - background)
        labels, _ = target_components((free & (values >= floor)).reshape(shape), minimum_cells=1)
        cells = np.flatnonzero(labels.ravel() == labels.ravel()[peak_cell])
        region_id = f"{TIER_CODES[EXPLORATION]}{k:02d}"
        centroid = _centroid(model, cells, values[cells])
        persistence = np.asarray(model.persistence, float)
        rows.append(
            ground_row(
                model,
                depth,
                cells,
                region_id=region_id,
                tier=EXPLORATION,
                ground_status="closest to a target",
                focus_id="",
                holds="",
                deep_cells=int(len(cells)),
                expected_target_cells=float(persistence[cells].sum()),
                aim_measure=measure,
                aim_peak=peak,
                aim_floor=floor,
                centroid_easting=float(centroid[0]),
                centroid_northing=float(centroid[1]),
                centroid_elevation_m=float(centroid[2]),
                status="searched",
                reason="",
            )
        )
        grounds.append(
            {"region_id": region_id, "cells": cells, "centroid": centroid, "aim": values}
        )
        taken = np.zeros(model.grid.count, bool)
        taken[cells] = True
        free &= ~dilate(taken.reshape(shape), int(dilation)).ravel()
    return grounds, rows, record


def path_aim(model, row, mask: np.ndarray, values: np.ndarray, search) -> dict[str, float]:
    """Along a design's planned path (``row``) through the cells ``mask`` counts: the aim summed
    over its samples (``aim_m``, in aim-metres), the largest aim it passes (``path_aim_peak``,
    where a ground's ``aim_peak`` is the largest in the ground) and the stretch along the hole
    from its first such sample to its last (``ground_from_m``, ``ground_to_m``), NaN where it
    passes none."""

    from mining_pipeline.core.drilling.planning import design_path

    points = design_path(row, search)
    depths = np.arange(search.step_m / 2, float(row["planned_depth_m"]), search.step_m)
    index = model.cell_index(points)
    safe = np.where(index >= 0, index, 0)
    on = (index >= 0) & np.asarray(mask, bool)[safe]
    nan = float("nan")
    if not on.any():
        return {"aim_m": 0.0, "path_aim_peak": nan, "ground_from_m": nan, "ground_to_m": nan}
    along = values[safe][on]
    return {
        "aim_m": float(along.sum() * search.step_m),
        "path_aim_peak": float(along.max()),
        "ground_from_m": float(depths[on][0] - search.step_m / 2),
        "ground_to_m": float(depths[on][-1] + search.step_m / 2),
    }


def rank_exploration(table: pd.DataFrame) -> pd.DataFrame:
    """Best exploration designs, best first: by their aim along the path (``aim_m``), then
    information gain, then shorter length, then id, with ``pareto_optimal`` over the aim,
    information gain and length as ``planning.rank_designs`` marks the target designs."""

    from mining_pipeline.core.drilling.planning import in_order, pareto_front

    if table.empty:
        return table
    frame = table.assign(
        pareto_optimal=pareto_front(table, maximise=("aim_m", "information_gain_nats"))
    )
    return in_order(frame, EXPLORATION_ORDER)


#: The order :func:`rank_exploration` puts the best exploration designs in, best first: each
#: column with whether it ascends.
EXPLORATION_ORDER = (
    ("aim_m", False),
    ("information_gain_nats", False),
    ("planned_depth_m", True),
    ("design_id", True),
)


def pick_apart(ranked: pd.DataFrame, count: int, search) -> pd.DataFrame:
    """The first ``count`` designs of ``ranked`` in its order whose planned paths keep at least
    ``search.minimum_separation_m`` from every one taken before them."""

    from mining_pipeline.core.drilling.planning import design_path, paths_apart

    chosen, paths = [], []
    for row in ranked.to_dict("records"):
        path = design_path(row, search)
        if all(paths_apart(path, other, search.minimum_separation_m) for other in paths):
            chosen.append(row)
            paths.append(path)
        if len(chosen) >= int(count):
            break
    return pd.DataFrame(chosen)
