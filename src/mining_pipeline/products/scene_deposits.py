"""A licence's deposit hypotheses in its 3-D view: the bodies a deposit-hypotheses run ranks.

``interpretation.deposit-hypotheses`` scores every body the body inventory draws
(``body_inventory.volume_inventory``, base bodies) in the magnetic models and the joint 3-D IP
chargeability fits it reads, and records each body's ranking of the deposit models with its plan
footprint and depths, not its cells. The view finds each body in the same model of its own
magnetic and joint 3-D IP runs, painted as the inventory paints it, and draws it only where the
body found there has the footprint and depths the run recorded, so the drawn body is the ground
the run scored. A body is drawn as every body of the view is (``scene_solids.cell_surface``): as
the surface where its model's value crosses the body's level between the cell centres
(``LatticeBody.field``), nothing smoothed, or as its cells (``scene_compose.cell_record``) while
the reader asks for blocks. Every body opens shown, solid in
the colour of the quantity it was found in (``color_ramps.BODY_FILL_COLOURS``), its leading
deposit model's colour on its label, glowing white as strongly as the evidence for that model
against barren ground is (``GLOW_RULE``). The bands are ``core.interpretation.deposit_bands``',
which the drill calculation reads too, proposing a hole through every glowing body its run ranks
a deposit model first for. A body is a piece of a shell of the inversion it was found in, the
shell hidden when the page opens (``SHELL_RULE``), and each piece of a shell names the bodies it
holds (:func:`held_bodies`). A deposit-maps run's maps are not drawn in the view: they are
interpolated surfaces, which stay in their package and its QGIS project.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.crossings import TRACE_STEP_M
from mining_pipeline.core.interpretation.deposit_bands import (
    EVIDENCE_BANDS,
    band_bounds,
    evidence_band,
    glow_band,
    ranked_bodies,
)
from mining_pipeline.core.interpretation.inventory_volumes import SUPPORT_OF_RECORD, BodySupport

__all__ = [
    "CROSSING_NOTE",
    "DEPOSIT_METHOD",
    "DEPOSIT_NOTE",
    "EVIDENCE_BANDS",
    "GLOW_RULE",
    "OPENING_RULE",
    "SHELL_RULE",
    "FoundBody",
    "body_fill",
    "deposit_bodies",
    "evidence_band",
    "held_bodies",
    "hole_crossings",
    "model_colour",
    "node_id",
    "painted_models",
    "ranked_bodies",
    "same_ground",
    "scored_bodies",
]

#: How the layer tree and a body's details head the bodies of a deposit-hypotheses run.
DEPOSIT_METHOD = "deposit hypotheses"
#: The bodies the view opens with: all of them (the owner's decision of 24 November 2026, "show
#: all deposit hypotheses on by default"), their evidence told by their glow (``GLOW_RULE``). The
#: ranks are the bodies' labels, which every body carries at opening, its band of evidence in
#: them (the owner's decisions of 4 December 2026).
OPENING_RULE = (
    "Within each area a deposit-hypotheses run assigned bodies to (the bodies it assigned to no "
    "area form one group of their own), the bodies are ranked by the weighted support ratio against barren "
    "ground of their leading deposit model, the model the run ranks highest other than barren "
    "ground, highest first, equal ratios sharing a rank. Every body is shown when the page "
    "opens, and carries its label in the scene, its band of evidence in it."
)
#: How a body is drawn (the owner's requests of 24 and 30 November and 9 December 2026 and
#: decisions of 3 and 7 December 2026): its leading deposit model in that model's colour
#: (``color_ramps.DEPOSIT_MODEL_COLOURS``) on its label's dot, its details, the legend and the
#: layer tree, and as its fill when the page opens; switched off, in the colour of the quantity of
#: the model it was found in (``color_ramps.BODY_FILL_COLOURS``), so its hue says what was
#: measured, as a shell's does; glowing white by the band of that model's support ratio alone
#: (``deposit_bands.glow_band``), so the glow says how strong the evidence is; solid whether it
#: glows or not. The bands' bounds are filled in from ``deposit_bands`` (``band_bounds``), here
#: and in ``DEPOSIT_NOTE``, so the words say what the code does.
GLOW_RULE = (
    "Each deposit-hypothesis body is drawn in the colour of the quantity it was found in: "
    "a chargeable body yellow, a magnetic body red (a body of a resistivity model would be "
    "green), so its colour says what was measured, as a shell's does. Its leading deposit model, "
    "the model its run ranks highest other than barren ground, is named on its label after a dot "
    "in that model's colour; Colour bodies by deposit model, under Display and on when the page "
    "opens, fills the bodies in their models' colours instead. It glows white as strongly as that model's weighted support ratio "
    "against barren ground: no glow below {weak_below}, a faint glow from {positive_from} to "
    "{strong_from} (positive evidence in the categories Kass and Raftery, 1995, give for a Bayes "
    "factor, a convention here since this ratio is not one), a bright glow from "
    "{strong_from} to {very_strong_from} (strong) and the brightest from {very_strong_from} (very "
    "strong). Every body is drawn solid, whether it glows or not. A body the run "
    "ranks barren ground first for "
    "(barren ground likelier than every deposit model) is drawn as the rest are and glows by the "
    "same rule; its details say barren ground is first."
).format_map(band_bounds())
#: How a shown body and the shells it came from are drawn (the owner's decision of 14 December
#: 2026, where both opened shown from 9 December and the shells of a body's inversion hidden from
#: 3 December). A body is the body inventory's base body of its model, at the model's 90th
#: percentile or its floor, so it lies on that model's own cells at its 90th-percentile and
#: chargeable-threshold levels; both are drawn on the cells, the body over its shell where their
#: faces meet, and the piece of the shell at the body's own level names the body
#: (:func:`held_bodies`).
SHELL_RULE = (
    "A deposit-hypothesis body is a piece of a shell of the inversion it was found in (a "
    "magnetic run's block, or a joint 3-D IP run's chargeability fits and its conductor, resistor "
    "and class shells), so the two occupy the same cells. The body is shown when the page opens "
    "and the shell hidden, as every shell is, one tick away; with both shown the body is drawn "
    "over its shell where their faces meet. Where the view draws a shell of the body's own "
    "run, model and quantity at its level, the piece of that shell holding the body's cells "
    "names the body in its details; a shell at any other level names none."
)
#: The note behind About on the bodies.
DEPOSIT_NOTE = (
    "Deposit-hypothesis bodies are the bodies a deposit-hypotheses run ranked: each the body "
    "inventory's base body of a magnetic model or a joint 3-D IP chargeability fit (its "
    "interpretable cells at or above the model's 90th percentile, or the model's floor where that "
    "is higher), found in the same model of this view's runs and drawn only where it holds the "
    "footprint and depths the run recorded, drawn as every body is: the surface where its "
    "model's value crosses the body's level between the cell centres, nothing smoothed, or its "
    "cells while Show bodies as blocks, under Display, is on. "
    "Each is labelled with its rank in its area, its leading deposit model, that model's weighted support "
    "ratio against barren ground (SR) and the band of its evidence (very strong, strong, "
    "positive or weak, the bands of the glow below), and where bodies of equal evidence share a "
    "rank and model, so that two labels would read the same, with its name too, as the list and "
    "its details name it; the models' weights, and whether its run ranks barren ground first "
    "with barren ground's weight, are in its details. In each area the bodies are ranked "
    "by their leading deposit model's weighted support ratio against barren ground, highest first, equal "
    "ratios sharing a rank; the bodies the run assigned to no area are ranked among themselves. "
    "Every body is shown when the page opens, solid whether it glows or not. Its colour can say "
    "what was measured: each is "
    "filled in the colour of the quantity of the model it was found in, chargeability yellow and "
    "magnetic susceptibility or magnetisation red (resistivity or conductivity green), one colour "
    "for each quantity and not by value. Its deposit type is the dot on its label, in its leading "
    "deposit model's colour, which the legend and the layer tree give too; Colour bodies by "
    "deposit model, under Display, fills the bodies in their models' colours instead, and is on "
    "when the page opens. Its white glow says how strong the evidence is, "
    "by that model's weighted support ratio against barren ground: no glow below {weak_below}, a faint glow "
    "from {positive_from} to {strong_from} (positive evidence in the categories Kass and Raftery, "
    "1995, give for a Bayes factor, a convention here since this ratio is not one), a bright glow from {strong_from} to {very_strong_from} (strong) and the brightest from "
    "{very_strong_from} (very strong). A body the run ranks barren ground first "
    "for, barren ground likelier than every deposit model, is drawn as the rest are and glows "
    "by the same rule; its details say barren ground is first. Every body shown is labelled, "
    "whatever its support ratio, and with Label every anomaly body, under Display, off, one too "
    "weak to glow only while the pointer is over it or its details are open; where the labels "
    "crowd, the label of a "
    "body whose run ranks barren ground first gives way to the others, and the card the pointer "
    "shows over a body names it. The glow is "
    "presentation only: its white "
    "lies on the body and in a halo about fifteen pixels wide around it on the screen, and is no "
    "part of the data. A support ratio says how many times likelier the body's evidence is under the model "
    "than under a barren rock unit, by the catalogue's drafted likelihoods alone; a relative "
    "weight is conditional on those likelihoods and the licence's priors. Neither is the "
    "probability that a deposit exists. Lowering the opacity of bodies and shells, under "
    "Display, draws them see-through, still glowing. A body is a piece of a shell of the "
    "inversion it was found in, so the two occupy the same cells: the body is shown when the "
    "page opens and the shell hidden, one tick away under Geophysics, and with both shown the "
    "body is drawn over its shell. Where the view draws the shell at the body's own level, the "
    "piece of it that holds the body names the body in its details, with a link to it."
).format_map(band_bounds())
#: The note behind About on the holes drawn through the bodies (``hole_crossings``).
CROSSING_NOTE = (
    "Where a drill hole passes through a deposit-hypothesis body, that stretch of the hole is "
    "drawn thicker, in the body's colour with a dark rim, through the body's surface, while the "
    "body is shown. A stretch is found as the deposit check finds it: a sample every "
    f"{TRACE_STEP_M:g} m down the hole's drawn path is inside the body where it lies in one of the "
    "body's own cells (inside its footprint between its top and base where the run recorded no "
    "cells), and a stretch runs from the top of its first sample inside to the base of its last. "
    "Each hole's details list its stretches with the body's rank, id and leading deposit model."
)
#: Why a body of the run is not drawn, and the note behind About naming the bodies left out so.
NOT_HELD = "no run of the view holds its model"
NOT_READ = "its model could not be read"
MOVED = "its model now draws other ground than the run scored"
NO_MODEL = "its run ranks no deposit model for it"
REASON_NOTES = {
    NOT_HELD: "Deposit-hypothesis bodies not drawn, since no run of the view holds their model: {0}.",
    NOT_READ: "Deposit-hypothesis bodies not drawn, since their model could not be read: {0}.",
    MOVED: "Deposit-hypothesis bodies not drawn, since their model now draws other ground than "
    "the run scored: {0}.",
    NO_MODEL: "Deposit-hypothesis bodies not drawn, since their run ranks no deposit model for "
    "them: {0}.",
}
#: The most a body's depths may differ from those the run recorded, in metres: they are measured
#: from the same cells and terrain, so only a changed model moves them.
DEPTH_TOLERANCE_M = 0.01


def body_fill(quantity: str) -> tuple[float, float, float]:
    """A body's fill: the colour of the quantity of the model it was found in, whatever deposit
    model its run ranks first (``color_ramps.body_fill_colour``, which refuses a quantity with no
    fill), so its hue says what was measured, as a shell's does."""

    from mining_pipeline.products import color_ramps

    return color_ramps.hex_to_rgb(color_ramps.body_fill_colour(quantity))


def model_colour(model: str) -> str:
    """A body's leading deposit model's colour, on its label's dot, its details, the legend and
    the layer tree, and its fill while the reader colours the bodies by deposit model
    (``color_ramps.deposit_colour``, which refuses a model with no colour). No body is drawn
    grey (the owner's decision of 3 December 2026), so a body its run ranks no deposit model for
    is not drawn at all (``NO_MODEL``)."""

    from mining_pipeline.products import color_ramps

    return color_ramps.deposit_colour(model)


def painted_models(
    magnetics_runs,
    ip_volume_runs,
    wanted: set[tuple[str, str]],
    *,
    support: BodySupport = SUPPORT_OF_RECORD,
):
    """The ``wanted`` models (run id, model key) of ``magnetics_runs`` and ``ip_volume_runs``
    (each a run id and its scientific folder), painted as the body inventory paints them for the
    deposit hypotheses, under the body support the run read them with (``support``,
    ``HypothesesRun.body_support``), and each run whose model files could not be read, with why; any other
    error fails the caller, since it is a defect or a model the code no longer reads, not a
    missing file. The 3-D view and the deposit-hypothesis evidence packages
    (``products.hypothesis_evidence``) find a deposit-hypotheses run's bodies in them. Each base
    body is the one the deposit hypotheses scored; its variants (the
    inventory's cutoffs, other depth of investigation and ensemble members) say how its depths
    and volume move and how certain it is (``body_characteristics.of_inventory_body``)."""

    from mining_pipeline.core.interpretation import body_inventory as inventory
    from mining_pipeline.core.interpretation.body_coincidence import PaintedModel
    from mining_pipeline.products.scene_characteristics import run_models

    painted, unread = {}, {}
    for kind, runs in (("magnetic", magnetics_runs), ("electrical", ip_volume_runs)):
        for run_id, run in runs:
            if not any(key[0] == run_id for key in wanted):
                continue
            try:
                for model in run_models(kind, Path(run)):
                    if (run_id, model.key) in wanted:
                        painted[run_id, model.key] = PaintedModel(
                            f"{run_id}: {model.key}",
                            model,
                            inventory.volume_inventory(model, support=support),
                        )
            except (OSError, json.JSONDecodeError) as error:
                unread[run_id] = str(error)
    return painted, unread


def scored_bodies(
    frame, magnetics_runs, ip_volume_runs, *, support: BodySupport = SUPPORT_OF_RECORD
):
    """Each body of a deposit-hypotheses run's body layer ``frame`` found in the model of
    ``magnetics_runs`` or ``ip_volume_runs`` (each a run id and its scientific folder) the run
    drew it from, painted again under the run's body support (:func:`painted_models`,
    ``support``): by target, the key of its painted
    model (run id, model key) and its inventory body. Also the bodies not found, by target with
    why (:data:`NOT_HELD`, :data:`NOT_READ` or :data:`MOVED`, a body the model now draws over
    other ground than the run scored, :func:`same_ground`), the painted models by key, and the
    runs whose models could not be read, with why."""

    held = [run_id for run_id, _ in (*magnetics_runs, *ip_volume_runs)]
    sources: dict[str, tuple[str, str, str]] = {}
    for row in frame.itertuples():
        target = str(row.target)
        run_id = next((item for item in held if target.startswith(f"{item} ")), None)
        if run_id is not None:
            sources[target] = (run_id, str(row.model), target.removeprefix(f"{run_id} "))
    painted, unread = painted_models(
        magnetics_runs,
        ip_volume_runs,
        {source[:2] for source in sources.values()},
        support=support,
    )
    found: dict[str, tuple[tuple[str, str], Any]] = {}
    missing: dict[str, str] = {}
    for row in frame.itertuples():
        target = str(row.target)
        source = sources.get(target)
        if source is None or source[:2] not in painted:
            missing[target] = NOT_HELD if source is None else NOT_READ
            continue
        body = next(
            (item for item in painted[source[:2]].result.bodies if item.body_id == source[2]),
            None,
        )
        if body is None or not same_ground(body, row):
            missing[target] = MOVED
            continue
        found[target] = (source[:2], body)
    return found, missing, painted, unread


def node_id(run_id: str, target: str) -> str:
    """The stable reference of a deposit-hypothesis body of the run ``run_id``: its node in the
    3-D view, and the name its evidence package (``products.hypothesis_evidence``) is indexed
    by, so either can find the other."""

    return f"deposit:{run_id}:{target}"


def same_ground(body, row) -> bool:
    """Whether an inventory body has the footprint and depths the run recorded for it."""

    from mining_pipeline.core.interpretation.deposit_sources import body_target

    target = body_target(body, "", None)
    apart = target.footprint.symmetric_difference(row.geometry).area
    return (
        apart <= 0.5 * float(body.cell) ** 2
        and abs(target.depth_from_m - float(row.depth_from_m)) <= DEPTH_TOLERANCE_M
        and abs(target.depth_to_m - float(row.depth_to_m)) <= DEPTH_TOLERANCE_M
    )


def _record(hypotheses, row, lattice, body, rank, ranking, areas) -> dict:
    """A drawn body as the scene writer takes it, with what its details show (``deposit``)."""

    from mining_pipeline.core.interpretation.body_characteristics import (
        INTERPRETED_BODY,
        of_inventory_body,
    )
    from mining_pipeline.core.interpretation.body_dimensions import of_cells
    from mining_pipeline.core.interpretation.target_table import magnetic_body_words
    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.model_names import short_label
    from mining_pipeline.products.scene_compose import DEPOSIT_QUANTITY, cell_record
    from mining_pipeline.products.scene_solids import cell_surface
    from mining_pipeline.products.sheet_package import safe_name

    model = lattice.painted
    size = of_cells(body.points, body.cell)
    target = str(row.target)
    area = rank["area"]
    for item in ranking["models"]:
        # The leading and top models are among these, so each carries its short name too.
        item["short_label"] = short_label(item["model"], item["label"])
    leading = ranking["leading"]
    barren_first = bool(ranking["top"] and ranking["top"]["barren"])
    factor = leading["support_ratio_vs_barren"]
    band = evidence_band(factor, barren_first)
    record = {
        "run": hypotheses.run_id,
        "target": target,
        "body": lattice.body_id,
        # What the view calls it: a magnetic body in words (``magnetic_body_words``); any other by
        # its id.
        "name": (
            magnetic_body_words(lattice.body_id, model.model.scope, model.model.tag)
            if body.method == "magnetic"
            else None
        )
        or lattice.body_id,
        **rank,
        "method": body.method,
        "model": model.label,
        "fill": color_ramps.body_fill(model.model.quantity),
        "model_colour": model_colour(leading["model"]),
        "level": float(lattice.level),
        "unit": model.model.unit,
        "level_basis": lattice.level_basis,
        "cells": lattice.cells,
        "cell_m": model.cell,
        "volume_m3": lattice.cells * model.cell**3,
        "depth_from_m": float(row.depth_from_m),
        "depth_to_m": float(row.depth_to_m),
        # Measured on the body's own cells as the deposit-hypotheses package measures them
        # (``body_dimensions``); the bearing is null where the footprint is nearly round.
        "vertical_extent_m": size.vertical_extent_m,
        "mean_vertical_thickness_m": size.mean_vertical_thickness_m,
        "plan_length_m": size.plan_length_m,
        "plan_width_m": size.plan_width_m,
        "long_axis_bearing_deg": size.long_axis_bearing_deg,
        "evidence": band,
        "glow": glow_band(factor),
        "barren_first": barren_first,
        # Where it lies, how it lies, its shape and how certain it is, read from the same cells
        # by the inventory's rules; what the view's models read in it is added once every body
        # of the view is known (``scene_characteristics.read_properties``).
        "characteristics": {
            "kind": INTERPRETED_BODY,
            **of_inventory_body(body, model.model.judged),
        },
        **ranking,
    }
    named = (
        f"leading deposit model {leading['label']}, support ratio {leading['factor_text']} "
        f"against barren ground, relative weight {leading['relative_weight']:.2f}"
    )
    if barren_first and ranking["barren_weight"] is not None:
        named = (
            f"barren ground ranked first, relative weight {ranking['barren_weight']:.2f}; {named}"
        )
    mask = cell_record(body.points, body.cell)
    # Contoured on the field at or above 1 in exactly its cells: its model's value over the
    # body's level, the model's other bodies blank, so between the cell centres the surface
    # follows the model as a shell's does.
    surface = cell_surface(mask, (*lattice.field(), 1.0))
    return {
        "node_id": node_id(hypotheses.run_id, target),
        "stem": safe_name(target, "body"),
        "label": lattice.body_id,
        "quantity": DEPOSIT_QUANTITY,
        "unit": model.model.unit,
        "level": float(lattice.level),
        "level_kind": "absolute",
        "level_tag": DEPOSIT_METHOD,
        "visible_default": True,
        "display_colour": body_fill(model.model.quantity),
        "scope": f"Deposit hypotheses: {hypotheses.run_id}",
        **({"scope_area": area} if area in areas else {}),
        "scope_method": DEPOSIT_METHOD,
        "run_id": hypotheses.run_id,
        "depth_to_top_m": float(row.depth_from_m),
        "volume_m3": record["volume_m3"],
        "cell_mask": mask,
        **({"surface": surface} if surface else {}),
        "description": f"Body {lattice.body_id} of {model.label}, ranked {rank['rank']} of "
        f"{rank['ranked']} in {area or 'no area'} by {hypotheses.run_id}: {named}.",
        "deposit": record,
        **model.model.support.fields(),
    }


class FoundBody(NamedTuple):
    """A deposit-hypothesis body the view draws, as the shells of its model know it: its
    ``node_id``, the view's scope of the model it was found in (``<run id>: <scope>``, as the
    shells of that model are scoped), the page's name of the model's quantity
    (``scene_characteristics.QUANTITIES``), the level it was cut at and its cells' centres
    (easting, northing, elevation)."""

    node_id: str
    scope: str
    quantity: str
    level: float
    centres: np.ndarray


#: How far apart a body's level and a shell's may lie, as a fraction of the level, for the shell to
#: be the one the body was cut from: the same number written once by the run and read again, as
#: ``licence_scene`` matches a declared magnetic level. A shell of the same model at any other
#: level, a percentile shell a hair above the chargeable threshold among them, is another shell.
LEVEL_TOLERANCE = 1e-6


def held_bodies(shells: Sequence[dict], bodies: Sequence[FoundBody]) -> dict[str, list]:
    """Give each piece of each shell the deposit-hypothesis bodies it holds, so the page names
    them in the piece's details rather than guess them (the owner's decision of 14 December
    2026): a column of the shell's ``solid_pieces``, ``deposits``, holding for each piece the
    ``node_id`` of every body it holds, none for a piece that holds none. Returns, for each
    body, the shell (its page ``node_id``) and the place among its pieces of every piece holding
    it.

    A body is drawn from a piece of a shell: the shell of the same run and model (``scope``),
    quantity and level (within :data:`LEVEL_TOLERANCE`), whose cells the body's lie on. A piece
    holds a body where one of the body's cells has its centre in one of the piece's cells, read
    on the cells both were drawn as, never on a surface. A body the inventory joins through a
    cell's edge or corner may lie across two pieces, which are joined only through their faces,
    and both name it. A certainty shell is a shell's ensemble, not the shell the body was cut
    from, and a shell of another run, model, quantity or level gains nothing; nor does a shell no
    body was found in, so its pieces say nothing of the bodies."""

    from mining_pipeline.core.datasets.values import optional_finite
    from mining_pipeline.products.scene_compose import body_node_id, mask_cells
    from mining_pipeline.products.scene_solids import cell_pieces

    holding: dict[str, list] = {}
    for shell in shells:
        pieces = shell.get("solid_pieces")
        level = optional_finite(shell.get("level"))
        if shell.get("certainty") or not shell.get("cell_mask") or not pieces or level is None:
            continue
        quantity = str(shell.get("quantity") or "").casefold()
        own = [
            body
            for body in bodies
            if body.scope == shell.get("scope")
            and body.quantity == quantity
            and math.isclose(body.level, level, rel_tol=LEVEL_TOLERANCE)
        ]
        if not own:
            continue
        held, _, origin, cell = mask_cells(shell["cell_mask"])
        flats = cell_pieces(held)
        if [len(flat) for flat in flats] != list(pieces["cells"]):
            raise ValueError(f"{body_node_id(shell)}: its cells' pieces are not those it records")
        owner = np.full(held.size, -1, dtype=np.int64)
        for k, flat in enumerate(flats):
            owner[flat] = k
        owner = owner.reshape(held.shape)
        column: list[list[str]] = [[] for _ in flats]
        for body in own:
            index = np.floor((np.asarray(body.centres, dtype=float) - origin) / cell).astype(int)
            inside = ((index >= 0) & (index < held.shape[::-1])).all(axis=1)
            found = owner[index[inside, 2], index[inside, 1], index[inside, 0]]
            for k in np.unique(found[found >= 0]).tolist():
                column[k].append(body.node_id)
                holding.setdefault(body.node_id, []).append((body_node_id(shell), k))
        pieces["deposits"] = column
    return holding


def _inversion(run_id: str, scope: str) -> str:
    """The inversion a shell or model of ``scope`` in the run ``run_id`` belongs to: a joint 3-D
    IP run's chargeability fits and its conductor, resistor and class shells are one inversion
    of its readings, and each block of a magnetic run is one of its own."""

    from mining_pipeline.core.ip.contracts import IP3D_SCOPE

    return f"{run_id}: {IP3D_SCOPE if scope.startswith(IP3D_SCOPE) else scope}"


def deposit_bodies(
    run: Path,
    magnetics_runs: Sequence[tuple[str, Path]],
    ip_volume_runs: Sequence[tuple[str, Path]],
    areas: Sequence[str],
    headings: Mapping[str, Mapping[str, Any]] | None = None,
    cells: list[tuple[dict, np.ndarray]] | None = None,
    shells: Sequence[dict] = (),
) -> tuple[list[dict], dict[str, Any], list[str]]:
    """The bodies a deposit-hypotheses run (its scientific folder) ranked, as shells the scene
    writer draws, each found in the model of the view's magnetic or joint 3-D IP runs (each given
    as its run id and its scientific folder) the run drew it from; what the view records of them
    (the opening and glow rules, every body's rank, those drawn and shown, each one's band of
    evidence, the inversion each was found in, and those not drawn with why); and the notes
    behind About. ``areas`` are the view's: a body is listed under the area the run assigned it
    to where the view has it, else under the area whose survey made it, the area heading the
    inversion it was found in (``headings``, by each inversion's ``<run>: <scope>``, as the view
    heads its shells), else licence-wide. Every body opens shown (``OPENING_RULE``), solid
    in its quantity's colour, its leading deposit model's colour recorded beside it, and glowing
    by the band of that model's factor (``GLOW_RULE``). Where ``cells`` is given, each drawn
    body's characteristics are added to it with the centres of its cells, for what the view's
    models read there (``scene_characteristics.read_properties``). Each piece of the view's
    ``shells`` names the bodies it holds (:func:`held_bodies`), and the record gives each body's
    pieces (``held_by``: each shell and its piece's number, from 1, as the page numbers it)."""

    from mining_pipeline.core.interpretation.body_coincidence import inventory_bodies
    from mining_pipeline.products.deposit_hypotheses import read_results
    from mining_pipeline.products.scene_characteristics import QUANTITIES

    hypotheses = read_results(Path(run))
    barren = str(hypotheses.facts["licence"]["barren"])
    frame = hypotheses.bodies
    ranks = ranked_bodies(frame)
    found, missing, painted, unread = scored_bodies(
        frame, magnetics_runs, ip_volume_runs, support=hypotheses.body_support
    )
    lattices = {
        key: {item.body_id: item for item in inventory_bodies(model)}
        for key, model in painted.items()
    }
    heads: dict[str, str] = {}
    for scope, heading in (headings or {}).items():
        run_id, _, within = str(scope).partition(": ")
        if heading.get("scope_area"):
            heads.setdefault(_inversion(run_id, within), str(heading["scope_area"]))
    records: list[dict] = []
    found_in: list[FoundBody] = []
    inversions: dict[str, str] = {}
    not_drawn: dict[str, str] = {}
    for row in frame.itertuples():
        target = str(row.target)
        if target in missing:
            not_drawn[target] = missing[target]
            continue
        key, body = found[target]
        model = painted[key]
        lattice = lattices[key].get(body.body_id)
        if lattice is None:
            not_drawn[target] = MOVED
            continue
        ranking = hypotheses.ranking(target, "body", barren)
        if ranking["leading"] is None:
            not_drawn[target] = NO_MODEL
            continue
        record = _record(hypotheses, row, lattice, body, ranks[target], ranking, areas)
        found_in.append(
            FoundBody(
                record["node_id"],
                f"{key[0]}: {model.model.scope}",
                QUANTITIES.get(model.model.quantity, model.model.quantity),
                float(lattice.level),
                body.points,
            )
        )
        if cells is not None:
            cells.append((record["deposit"]["characteristics"], body.points))
        inversions[record["node_id"]] = _inversion(key[0], model.model.scope)
        if "scope_area" not in record and inversions[record["node_id"]] in heads:
            record["scope_area"] = heads[inversions[record["node_id"]]]
        records.append(record)
    holding = held_bodies(shells, found_in)
    shown = [record for record in records if record["visible_default"]]
    notes = [DEPOSIT_NOTE] if records else []
    for reason, template in REASON_NOTES.items():
        left = [target for target, why in not_drawn.items() if why == reason]
        if left:
            notes.append(template.format(", ".join(left)))
    drawn = [record["deposit"]["target"] for record in records]
    facts = {
        "run": hypotheses.run_id,
        "rule": OPENING_RULE,
        "glow_rule": GLOW_RULE,
        "shell_rule": SHELL_RULE,
        "bodies": len(frame),
        "drawn": drawn,
        "shown": [record["deposit"]["target"] for record in shown],
        "evidence": {
            record["deposit"]["target"]: record["deposit"]["evidence"] for record in records
        },
        "glow": {record["deposit"]["target"]: record["deposit"]["glow"] for record in records},
        "fill": {record["deposit"]["target"]: record["deposit"]["fill"] for record in records},
        "barren_first": [
            record["deposit"]["target"] for record in records if record["deposit"]["barren_first"]
        ],
        "inversions": {
            record["deposit"]["target"]: inversions[record["node_id"]] for record in records
        },
        "held_by": {
            record["deposit"]["target"]: [
                {"shell": shell, "piece": piece + 1}
                for shell, piece in holding.get(record["node_id"], [])
            ]
            for record in records
        },
        "not_drawn": not_drawn,
        "unread": unread,
        "ranks": [{"target": target, **rank} for target, rank in ranks.items()],
    }
    return records, facts, notes


def hole_crossings(holes: Sequence[dict], run: Path, records: Sequence[dict]) -> dict[str, list]:
    """Where each of ``holes`` (the view's hole records) passes through one of the bodies the
    view draws of the deposit-hypotheses run ``run`` (``records``, :func:`deposit_bodies`), by
    hole id: each stretch's depths along the hole, the body (its target, id, rank and leading
    deposit model), its colour and node, and how it was read.

    The stretches are found as ``drilling.deposit-check`` finds them
    (``crossings.body_crossings`` against the run's body cells, or the prism of a body that
    records none), on samples every ``TRACE_STEP_M`` down the path the page draws the hole on
    (``drill_style.drillhole_path``: its surveys where it has them), so the view colours the
    stretches the check reads. A hole the page draws no path for (a collar-only hole) crosses
    nothing."""

    from mining_pipeline.products.drill_style import drillhole_path

    drawn = {str(record["deposit"]["target"]): record for record in records}
    samples, collars = [], {}
    for hole in holes:
        path = drillhole_path(hole) if not hole.get("collar_only") else None
        if path is None:
            continue
        points = np.asarray(path["points"], float)
        depths = np.asarray(path["depths_m"], float)
        tops = np.arange(0.0, depths[-1], TRACE_STEP_M)
        if not len(tops):
            continue
        bottoms = np.minimum(tops + TRACE_STEP_M, depths[-1])
        middle = (tops + bottoms) / 2
        name = str(hole["id"])
        collars[name] = float(points[0, 2])
        samples.append(
            pd.DataFrame(
                {
                    "hole_id": name,
                    "from_m": tops,
                    "to_m": bottoms,
                    "easting": np.interp(middle, depths, points[:, 0]),
                    "northing": np.interp(middle, depths, points[:, 1]),
                    "elevation_m": np.interp(middle, depths, points[:, 2]),
                }
            )
        )
    if not drawn or not samples:
        return {}
    return _crossings(pd.concat(samples, ignore_index=True), collars, run, drawn)


def _crossings(samples: pd.DataFrame, collars: dict, run: Path, drawn: dict) -> dict[str, list]:
    """The stretches of ``samples`` (down each line, ``crossings.body_crossings``'s
    columns) inside the bodies ``drawn`` (by target) of the deposit-hypotheses run ``run``, by
    line id, each with its body, colour and node as the page draws it, in order along the
    line."""

    from matplotlib.colors import to_hex

    from mining_pipeline.core.drilling.crossings import body_crossings
    from mining_pipeline.products.deposit_hypotheses import read_results

    hypotheses = read_results(Path(run))
    bodies = hypotheses.bodies[hypotheses.bodies["target"].astype(str).isin(drawn)]
    crossings = body_crossings(samples, collars, bodies, hypotheses.body_cells)
    found: dict[str, list] = {}
    for row in crossings.to_dict("records"):
        record = drawn[str(row["target"])]
        deposit = record["deposit"]
        leading = deposit.get("leading") or {}
        found.setdefault(str(row["hole_id"]), []).append(
            {
                "from_m": round(float(row["from_m"]), 2),
                "to_m": round(float(row["to_m"]), 2),
                "target": str(row["target"]),
                "body": str(deposit["body"]),
                "rank": int(deposit["rank"]),
                "ranked": int(deposit["ranked"]),
                "area": deposit.get("area"),
                "leading_model": leading.get("label"),
                "colour": to_hex(record["display_colour"]),
                "node_id": str(record["node_id"]),
                "read_by": str(row["read_by"]),
            }
        )
    for stretches in found.values():
        stretches.sort(key=lambda item: (item["from_m"], item["target"]))
    return found


def trench_crossings(
    trenches: Sequence[dict], run: Path, records: Sequence[dict], ground
) -> dict[str, list]:
    """Where each of ``trenches`` (the view's trench records: ``id``, ``line`` and the
    ``proposed`` design's ``depth_m``) opens one of the bodies the view draws of the
    deposit-hypotheses run ``run`` (``records``), by trench id: each stretch's chainage along its
    line, read as :func:`hole_crossings` reads a hole's, the body, its colour and node.

    A trench exposes the cells its cut passes through, from the ground (``ground(x, y)``, the
    ground the page draws) down to its floor, as its design reads the cells within its reach.
    A cell is taller than any trench is deep, so the cut passes through a body's cell exactly
    where the ground or the floor lies in it: the line is sampled every ``TRACE_STEP_M`` both
    just below the ground and at the floor, and a stretch of either lies in the body."""

    drawn = {str(record["deposit"]["target"]): record for record in records}
    samples, collars = [], {}
    for trench in trenches:
        line = np.asarray(trench.get("line") or [], float)
        depth = (trench.get("proposed") or {}).get("depth_m")
        if len(line) < 2 or not depth:
            continue
        legs = np.hypot(*np.diff(line[:, :2], axis=0).T)
        chainage = np.r_[0.0, np.cumsum(legs)]
        tops = np.arange(0.0, chainage[-1], TRACE_STEP_M)
        if not len(tops):
            continue
        bottoms = np.minimum(tops + TRACE_STEP_M, chainage[-1])
        middle = (tops + bottoms) / 2
        east, north = (
            np.interp(middle, chainage, line[:, 0]),
            np.interp(middle, chainage, line[:, 1]),
        )
        surface = np.asarray(ground(east, north), float)
        for level, below in (("ground", 0.01), ("floor", float(depth))):
            name = f"{trench['id']}|{level}"
            collars[name] = float(surface[0])
            samples.append(
                pd.DataFrame(
                    {
                        "hole_id": name,
                        "from_m": tops,
                        "to_m": bottoms,
                        "easting": east,
                        "northing": north,
                        "elevation_m": surface - below,
                    }
                )
            )
    if not drawn or not samples:
        return {}
    found: dict[str, list] = {}
    for name, stretches in _crossings(
        pd.concat(samples, ignore_index=True), collars, run, drawn
    ).items():
        found.setdefault(name.rsplit("|", 1)[0], []).extend(stretches)
    return {trench: _united(stretches) for trench, stretches in found.items()}


def _united(stretches: list[dict]) -> list[dict]:
    """Stretches of one line, those of one body that overlap or touch made one."""

    united: list[dict] = []
    for item in sorted(stretches, key=lambda item: (item["target"], item["from_m"])):
        last = united[-1] if united else None
        if last is not None and last["target"] == item["target"] and item["from_m"] <= last["to_m"]:
            last["to_m"] = max(last["to_m"], item["to_m"])
        else:
            united.append(dict(item))
    return sorted(united, key=lambda item: (item["from_m"], item["target"]))
