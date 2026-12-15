"""Trenches across the deposit-hypothesis bodies that glow in the 3-D view and come within a
trench's reach of the ground: the deposit-body tier of the trenches a drill calculation
proposes (the owner's request of 1 December 2026, mirroring the deposit-body holes of
``body_holes``).

A body a deposit-body hole aims at (``deposit_bands.glows_in_view``: its leading deposit model's
weighted support ratio against barren ground is 3 or more, in the area the calculation's deposit-type link
reads; a body whose run ranks barren ground first too, after the others and flagged so, as its
hole is: ``body_holes.body_flag``) is a trench ground where at least one of the
calculation's grid cells inside it (``body_holes.ground_cells``) is a cell a trench reads
(``trench_grounds.reach_cells``: the uppermost ground cell of its column, or a cell whose top lies
within the trench's reach of the ground). Its ground is the plan columns of those cells, searched
by the trench search every trench is designed with. A body too shallow for a hole is trenched,
which is the point of the tier; a body that also has a deposit-body hole gets both, the trench
testing its top cheaply.

A body trench is judged by what its channel samples would tell about its body, not by what they
would tell about the calculation's target model: a line is kept only where its dug samples or
pits read at least one of the body's own columns, and the minimum information a trench must give
in the calculation's models (``trench_settings.TrenchSearch.minimum_information_nats``) does not
drop it. What it would tell about the body in money, its cost and its class are
``drilling.hole-value``'s, which values it as it values a deposit-body hole.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import numpy as np

from mining_pipeline.core.drilling.information import information_words
from mining_pipeline.core.drilling.trench_grounds import (
    DEPOSIT_BODY_GROUND,
    GROUND_CODES,
    TrenchGround,
    TrenchLayer,
    cell_grounds,
)

__all__ = [
    "BODY_GROUND_FIELDS",
    "BODY_TRENCH_BASES",
    "BODY_TRENCH_FIELDS",
    "BODY_TRENCH_METHOD",
    "BODY_TRENCH_RULE",
    "body_grounds",
    "body_purpose",
]

#: The columns a deposit-body trench's rows of ``Trench_Designs.csv`` carry beyond those of every
#: trench; written only by a run that has a deposit-body ground.
BODY_TRENCH_FIELDS = (
    "body_target",
    "body_id",
    "body_area",
    "body_area_rank",
    "body_area_ranked",
    "body_model",
    "body_model_label",
    "body_support_ratio",
    "body_band",
    "body_flag",
    "body_hole",
    "body_m",
    "body_crossing_share",
)
#: The columns a deposit-body ground's row of ``Trench_Grounds.csv`` carries beyond those of every
#: ground.
BODY_GROUND_FIELDS = (
    "body_target",
    "body_id",
    "body_area",
    "body_area_rank",
    "body_area_ranked",
    "body_model",
    "body_model_label",
    "body_support_ratio",
    "body_band",
    "body_flag",
    "body_hole",
    "body_hole_status",
)

BODY_TRENCH_RULE = (
    "Across each deposit-hypothesis body a deposit-body hole aims at (its leading deposit "
    "model's weighted support ratio against barren ground is at least 3, in the linked area), brightest "
    "first, the bodies whose run ranks a deposit model first before those whose run ranks "
    "barren ground first (trenched on their evidence and flagged so), whose top comes within "
    "the trench's reach of the "
    "ground: at least one of the calculation's grid cells inside it is one a trench reads (the "
    "uppermost ground cell of its column, or a cell whose top lies within reach_m of the "
    "ground). Its ground is those cells' columns, named after its deposit-body hole's ground "
    "where it has one (DB01 is the same body in <hole prefix>-DB01 and <trench prefix>-DB01), "
    "else with the next code after those of its group. A body too shallow for a hole is "
    "trenched; one that "
    "also has a hole gets both. A line counts for a body only where its dug samples or pits read "
    "at least one of the body's own columns, and its trench is proposed whatever it would tell "
    "the calculation's models: what it tells about the body is valued by drilling.hole-value."
)

BODY_TRENCH_METHOD = (
    " Deposit-body trenches: across each deposit-hypothesis body a deposit-body hole aims at "
    "whose top comes within the trench's reach (at least one of the grid cells inside it is a "
    "cell a trench reads), a trench is searched the same way, its lines kept only where their "
    "channel samples read the body's own columns and ranked by the information they give the "
    "calculation's models, then by the metres they expose across the body. It is proposed "
    "whatever that information: its channel samples settle something in the deposit models of "
    "its body, whose value, cost and class drilling.hole-value gives. A deposit-body trench is "
    "not a target trench."
)

#: Why each rule of the tier has its value.
BODY_TRENCH_BASES = {
    "tier": (
        "The owner's request of 1 December 2026: the deposit-hypothesis bodies with a good "
        "chance, the ones that glow, get trenches where a trench can reach them, as the "
        "deposit-body holes (the owner's request of 30 November 2026) drill those a hole can "
        "reach; at Buduunkhad BT-1 the strongest body, IP3D-04 (greisen Sn-W, support ratio 22.5), "
        "is too shallow for a hole and had no test at all."
    ),
    "bodies": (
        "The bodies the deposit-body holes aim at, read from the same deposit-hypotheses run in "
        "the same area, brightest first (body_holes.BODY_BASES glow, area, order): every body "
        "that glows, those whose run ranks barren ground first after the others, trenched on "
        "their evidence and flagged so (the owner's decision of 8 December 2026)."
    ),
    "reach": (
        "The trench's own reach (designs.trenches.reach_m and trench_grounds.reach_cells), as "
        "for every other ground: a body is within reach where at least one of the grid cells "
        "inside it (body_holes.ground_cells: a cell whose centre lies in one of the body's own "
        "cells or holds one of their centres) is the uppermost ground cell of its column or has "
        "its top within reach_m of the ground. One cell suffices, judgement: a trench across one "
        "grid column exposes the body's top over a cell's width, the most the grid resolves."
    ),
    "crossing": (
        "Judgement: a line tests a body only where its dug samples or pits read at least one of "
        "the body's own columns (body_m above zero), as a deposit-body hole tests a body only "
        "where its path runs through the body's own cells; a trench is dug where it is set out, "
        "so its share crossing the body (body_crossing_share) is one where it does."
    ),
    "minimum_information": (
        "The owner's decision of 25 November 2026 drops a trench whose channel samples would "
        "settle nothing in the models. A body trench's samples read its body, whose deposit "
        "models it is aimed at: its leading model is at least 3 times likelier than barren "
        "ground and barren ground is not ruled out, so a reading of the body moves their "
        "weights and settles something in those models whatever the calculation's realisations "
        "hold (none holds a target at BT-1). It is therefore not held to "
        "minimum_information_nats, which measures information about the calculation's target "
        "model; that information is still recorded and still ranks its lines and the programme."
    ),
    "ranking": (
        "Judgement: a body's lines are screened by the metres they expose across its own columns "
        "and ranked by the information they give the calculation's models, then by those "
        "metres, then as every trench (expected target metres, mean belief, metres per metre, "
        "shorter)."
    ),
    "naming": (
        "<trench prefix>-DB01 names a body trench as <prefix>-NM01 names a near-miss trench; the "
        "code is the body's deposit-body hole ground where it has one, so a body's hole and "
        "trench share it. The bodies whose run ranks barren ground first take their codes after "
        "every code of the others, as their holes do, so their trenches change no other "
        "trench's code."
    ),
}


def _codes(bodies: Sequence[tuple[Any, dict[str, Any]]]) -> dict[str, str]:
    """Each aimed body's ground code: its deposit-body hole ground's where it has one, else the
    next after the largest used, brightest first, group by group: the bodies whose run ranks a
    deposit model first, then those whose run ranks barren ground first, whose hole grounds the
    hole tier numbers after every code of the first group (``drill_body_holes``)."""

    prefix = GROUND_CODES[DEPOSIT_BODY_GROUND]
    found: dict[str, str] = {}
    count = 0
    for second in (False, True):
        group = [(body, row) for body, row in bodies if body.barren_first == second]
        used = {
            str(row["region_id"])
            for _body, row in group
            if isinstance(row.get("region_id"), str) and row["region_id"]
        }
        numbers = [int(code[len(prefix) :]) for code in used if code[len(prefix) :].isdigit()]
        count = max(count, *numbers) if numbers else count
        for body, row in group:
            code = row.get("region_id")
            if isinstance(code, str) and code:
                found[body.target] = code
                continue
            count += 1
            found[body.target] = f"{prefix}{count:02d}"
    return found


def _hole(row: dict[str, Any]) -> tuple[str, str]:
    """The hole that tests a body beside its trench and the body's status in the hole tier."""

    hole = row.get("hole") or row.get("tested_by") or ""
    return (str(hole) if isinstance(hole, str) else ""), str(row.get("status") or "")


def body_grounds(
    model, layer: TrenchLayer, depth: np.ndarray, bodies: Sequence[tuple[Any, dict[str, Any]]]
) -> tuple[list[TrenchGround], dict[str, Any]]:
    """The trench grounds of the deposit-body tier and its record.

    ``bodies`` are the bodies the hole tier read, each a ``body_holes.DepositBody`` with its row
    of ``Deposit_Body_Holes.csv`` (``status``, ``region_id``, ``hole``, ``tested_by``), in the
    order the tier took them; those a hole aims at are taken, brightest first. A body with no
    grid cell in reach makes no ground and is recorded with why."""

    from mining_pipeline.core.drilling.body_holes import body_flag, ground_cells

    aimed = [(body, row) for body, row in bodies if body.aimed]
    codes = _codes(aimed)
    grounds: list[TrenchGround] = []
    record: dict[str, Any] = {
        "rule": BODY_TRENCH_RULE,
        "bases": BODY_TRENCH_BASES,
        "aimed_at": [body.target for body, _row in aimed],
        "barren_first": [body.target for body, _row in aimed if body.barren_first],
        "grounds": {},
        "out_of_reach": {},
    }
    eligible = np.ones(int(np.asarray(depth).size), bool)
    for body, row in aimed:
        cells, _ = ground_cells(model, body, depth, eligible)
        hole, status = _hole(row)
        code = codes[body.target]
        (ground,) = cell_grounds(
            model, layer, depth,
            [{"region_id": code, "cells": cells, "status": "glowing body", "holds": (body.target,)}],
            kind=DEPOSIT_BODY_GROUND,
        )  # fmt: skip
        if not len(ground.columns):
            record["out_of_reach"][body.target] = (
                "none of its grid cells lies in the calculation's grid"
                if not len(cells)
                else f"none of its {len(cells)} grid cells is one a trench reads (the uppermost "
                f"ground cell of its column, or a cell whose top lies within "
                f"{layer.reach_m:g} m of the ground)"
            )
            continue
        # Every column of a body's footprint counts alike: the target model's persistence, which
        # weights the other grounds' footprints, says nothing of a deposit model's body.
        ground.weight = np.ones(len(ground.columns))
        ground.record |= {
            "body_target": body.target,
            "body_id": body.body,
            "body_area": body.area,
            "body_area_rank": body.rank,
            "body_area_ranked": body.ranked,
            "body_model": body.model,
            "body_model_label": body.label,
            "body_support_ratio": body.factor,
            "body_band": body.band,
            "body_flag": body_flag(body, trench=True),
            "body_hole": hole,
            "body_hole_status": status,
        }
        record["grounds"][code] = body.target
        grounds.append(ground)
    return grounds, record


def body_purpose(
    row: dict[str, Any],
    record: dict[str, Any],
    across: str,
    interpretations: dict[str, Any] | None = None,
) -> str:
    """Why a deposit-body trench is proposed and what it tests, in plain words; ``across`` is how
    it is laid, and ``interpretations`` what its information gain is worded against
    (``trench_words.purpose``)."""

    from mining_pipeline.core.drilling.body_holes import evidence_words
    from mining_pipeline.core.interpretation.deposit_bands import factor_text

    factor = record.get("body_support_ratio")
    factor = float(factor) if isinstance(factor, int | float) else math.nan
    hole = record.get("body_hole") or ""
    status = str(record.get("body_hole_status") or "")
    beside = (
        f"also drilled by {hole}"
        if hole
        else f"no hole tests it ({status})"
        if status
        else "no hole tests it"
    )
    return (
        f"Tests deposit-hypothesis body {record.get('body_id')} ({record.get('body_model_label')}, "
        f"support ratio {factor_text(factor)} against barren ground, {evidence_words(record)}; "
        f"{record.get('body_area_rank')} of {record.get('body_area_ranked')} in "
        f"{record.get('body_area')}), whose top comes within the trench's reach; NOT A TARGET; "
        f"{beside}; {across}; it exposes {float(row['body_m']):.0f} m across the body's own "
        "columns, and its channel samples are "
        + information_words(
            row["information_gain_nats"],
            what="the calculation's competing interpretations",
            **(interpretations or {}),
        )
        + "; what they would tell about the body is valued by drilling.hole-value."
    )
