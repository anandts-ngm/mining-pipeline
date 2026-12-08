"""A licence's deposit hypotheses in its 3-D view: the bodies a deposit-hypotheses run ranks, as
solids, and a deposit-maps run's rasters, as ground images.

``interpretation.deposit-hypotheses`` scores every body the body inventory draws
(``body_inventory.volume_inventory``, base bodies) in the magnetic models and the joint 3-D IP
chargeability fits it reads, and records each body's ranking of the deposit models with its plan
footprint and depths, not its cells. The view finds each body in the same model of its own
magnetic and joint 3-D IP runs, painted as the inventory paints it, and draws it only where the
body found there has the footprint and depths the run recorded, so the solid is the ground the run
scored. A body is contoured as a coincidence volume is (``scene_coincidence.cell_surface``): its
model's value over the body's level, on a grid twice as fine as its cells interpolated linearly
between their centres, neither the model nor the surface smoothed. Every body opens shown, solid
in the colour of the quantity it was found in (``color_ramps.BODY_FILL_COLOURS``), its leading
deposit model's colour on its label, glowing white as strongly as the evidence for that model
against barren ground is (``GLOW_RULE``). The bands are
``core.interpretation.deposit_bands``', which the drill calculation reads too, proposing a hole
through every glowing body its run ranks a deposit model first for. A body is a piece of a shell
of the inversion it was found in, so the shells of that inversion open hidden (``SHELL_RULE``).

An ``interpretation.deposit-maps`` run's rasters lie on the ground as its package draws them: each
deposit model's log10 Bayes factor against the other models and against barren ground and each
model's relative weight on the limits the run recorded, on the palette the colour standard now
gives the quantity, and the model ranked first and the number of families of evidence observing
each cell in the package's class colours. As on the package's pages they are drawn between the
cell centres (``between_centres``, the owner's decision of 2 December 2026): a map is a surface
(``ImageKind.SURFACE``) the page draws from its values between its cells' centres
(``scene_value_drape``), a Bayes factor against barren ground and a relative weight contoured on
it at the package's levels (:func:`map_contour_levels`), and the model ranked first and the
families observing are drawn from the areas the package draws, at an eighth of a cell. The
package's contours and areas are also outline layers (``deposit_map_outlines``), each model's
Bayes factor against barren ground and relative weight together, as its sheets draw them over the
model's maps, and the edges of the ground each model ranks first, all hidden when the page opens.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.deposit_check import TRACE_STEP_M
from mining_pipeline.core.interpretation.deposit_bands import (
    EVIDENCE_BANDS,
    evidence_band,
    glow_band,
    ranked_bodies,
)

__all__ = [
    "CROSSING_NOTE",
    "DEPOSIT_MAPS_BETWEEN_NOTE",
    "DEPOSIT_MAPS_NOTE",
    "DEPOSIT_METHOD",
    "DEPOSIT_NOTE",
    "EVIDENCE_BANDS",
    "GLOW_RULE",
    "OPENING_RULE",
    "SHELL_RULE",
    "SOURCES_HIDDEN",
    "body_fill",
    "deposit_bodies",
    "deposit_map_drapes",
    "deposit_map_outlines",
    "evidence_band",
    "hole_crossings",
    "map_contour_levels",
    "model_colour",
    "ranked_bodies",
]

#: How the layer tree and a body's details head the bodies of a deposit-hypotheses run.
DEPOSIT_METHOD = "deposit hypotheses"
#: The bodies the view opens with: all of them (the owner's decision of 24 November 2026, "show
#: all deposit hypotheses on by default"), their evidence told by their glow (``GLOW_RULE``). The
#: ranks are the bodies' labels, which every body carries at opening, its band of evidence in
#: them (the owner's decisions of 4 December 2026).
OPENING_RULE = (
    "Within each area a deposit-hypotheses run assigned bodies to (the bodies it assigned to no "
    "area form one group of their own), the bodies are ranked by the Bayes factor against barren "
    "ground of their leading deposit model, the model the run ranks highest other than barren "
    "ground, highest first, equal factors sharing a rank. Every body is shown when the page "
    "opens, and carries its label in the scene, its band of evidence in it."
)
#: How a body is drawn (the owner's requests of 24 and 30 November 2026 and decisions of 3 and 7
#: December 2026): in the colour of the quantity of the model it was found in
#: (``color_ramps.BODY_FILL_COLOURS``), so its hue says what was measured, as a shell's does; its
#: leading deposit model in that model's colour (``color_ramps.DEPOSIT_MODEL_COLOURS``) on its
#: label's dot, its details, the legend and the layer tree, and as its fill while the reader asks
#: for it; glowing white by the band of that model's Bayes factor alone
#: (``deposit_bands.glow_band``), so the glow says how strong the evidence is; solid where it
#: glows and see-through where it does not, so what lies inside a body too weak to glow shows.
GLOW_RULE = (
    "Each deposit-hypothesis body is drawn in the colour of the quantity it was found in: "
    "a chargeable body yellow, a magnetic body red (a body of a resistivity model would be "
    "green), so its colour says what was measured, as a shell's does. Its leading deposit model, "
    "the model its run ranks highest other than barren ground, is named on its label after a dot "
    "in that model's colour; Colour bodies by deposit model, under Display, fills the bodies in "
    "their models' colours instead. It glows white as strongly as that model's Bayes factor "
    "against barren ground: no glow below 3, a faint glow from 3 to 20 (positive evidence on the "
    "scale of Kass and Raftery, 1995), a bright glow from 20 to 150 (strong) and the brightest "
    "above 150 (very strong). A body that glows is drawn solid, and one that does not "
    "see-through, so what lies inside it shows. A body the run ranks barren ground first for "
    "(barren ground likelier than every deposit model) is drawn as the rest are and glows by the "
    "same rule; its details say barren ground is first."
)
#: How a shown body and the shells it came from are drawn (the owner's decision of 3 December
#: 2026). A body is the body inventory's base body of its model, at the model's 90th percentile or
#: its floor, so it lies on that model's own 90th-percentile and chargeable-threshold shells;
#: drawn together, both solid, the two surfaces would cut through each other.
SHELL_RULE = (
    "A deposit-hypothesis body is a piece of a shell of the inversion it was found in (a "
    "magnetic run's block, or a joint 3-D IP run's chargeability fits and its conductor, resistor "
    "and class shells), so the two occupy the same ground. The view opens with the bodies shown "
    "and every shell of an inversion a body was found in hidden, a tick away; a shell switched on "
    "is drawn solid, as every shell is."
)
#: Why a shell opens hidden whose inversion holds a body the view opens with (``SHELL_RULE``),
#: recorded on the shell as ``hidden_at_opening``.
SOURCES_HIDDEN = (
    "A deposit-hypothesis body found in this inversion is shown when the page opens and occupies "
    "the ground of its shells, so they open hidden, a tick away (the owner's decision of 3 "
    "December 2026)."
)
#: The note behind About on the bodies.
DEPOSIT_NOTE = (
    "Deposit-hypothesis bodies are the bodies a deposit-hypotheses run ranked: each the body "
    "inventory's base body of a magnetic model or a joint 3-D IP chargeability fit (its "
    "interpretable cells at or above the model's 90th percentile, or the model's floor where that "
    "is higher), found in the same model of this view's runs and drawn only where it holds the "
    "footprint and depths the run recorded, contoured on its cells as a coincidence volume is. "
    "Each is labelled with its rank in its area, its leading deposit model, that model's Bayes "
    "factor against barren ground (BF) and the band of its evidence (very strong, strong, "
    "positive or weak, the bands of the glow below), and where bodies of equal evidence share a "
    "rank and model, so that two labels would read the same, with its name too, as the list and "
    "its details name it; the models' weights, and whether its run ranks barren ground first "
    "with barren ground's weight, are in its details. In each area the bodies are ranked "
    "by their leading deposit model's Bayes factor against barren ground, highest first, equal "
    "factors sharing a rank; the bodies the run assigned to no area are ranked among themselves. "
    "Every body is shown when the page opens, solid if it glows and see-through if it does not, "
    "so what lies inside it shows. Its colour says what was measured: each is "
    "filled in the colour of the quantity of the model it was found in, chargeability yellow and "
    "magnetic susceptibility or magnetisation red (resistivity or conductivity green), one colour "
    "for each quantity and not by value. Its deposit type is the dot on its label, in its leading "
    "deposit model's colour, which the legend and the layer tree give too; Colour bodies by "
    "deposit model, under Display, fills the bodies in their models' colours instead. Its white "
    "glow says how strong the evidence is, "
    "by that model's Bayes factor against barren ground: no glow below 3, a faint glow from 3 to "
    "20 (positive evidence on the scale of Kass and Raftery, 1995), a bright glow from 20 to 150 "
    "(strong) and the brightest above 150 (very strong). A body the run ranks barren ground first "
    "for, barren ground likelier than every deposit model, is drawn as the rest are and glows "
    "by the same rule; its details say barren ground is first. Every body is labelled; where the "
    "labels crowd, the label of a body whose run ranks barren ground first and that does not glow "
    "gives way to the others, and the card the pointer shows over the body names it. The glow is "
    "presentation only: its white "
    "lies on the body and in a halo about fifteen pixels wide around it on the screen, and is no "
    "part of the data. A Bayes factor says how many times likelier the body's evidence is under the model "
    "than under a barren rock unit, by the catalogue's drafted likelihoods alone; a relative "
    "weight is conditional on those likelihoods and the licence's priors. Neither is the "
    "probability that a deposit exists. The bodies are drawn so whatever the shell opacity. A "
    "body is a piece of a shell of the inversion it was found in, so the two occupy the same "
    "ground: the page opens with the bodies shown and their inversions' shells hidden, and a "
    "shell switched on is drawn solid."
)
#: The note behind About on the holes drawn through the bodies (``hole_crossings``).
CROSSING_NOTE = (
    "Where a drill hole passes through a deposit-hypothesis body, that stretch of the hole is "
    "drawn thicker, in the body's colour with a dark rim, through the body's surface, while the "
    "body is shown solid; through a body drawn see-through, one that does not glow, the hole "
    "itself shows. A stretch is found as the deposit check finds it: a sample every "
    f"{TRACE_STEP_M:g} m down the hole's drawn path is inside the body where it lies in one of the "
    "body's own cells (inside its footprint between its top and base where the run recorded no "
    "cells), and a stretch runs from the top of its first sample inside to the base of its last. "
    "Each hole's details list its stretches with the body's rank, id and leading deposit model."
)
DEPOSIT_MAPS_NOTE = (
    "Deposit maps lie on the ground as their package draws them, each cell scored as the centre "
    "of a window treated as a detail area is: a deposit model's log10 Bayes factor against the "
    "other models together and against barren ground, from -2 to 2 on one diverging scale, each "
    "model's relative weight from 0 to 1, the model ranked first and how many families of "
    "evidence observe each cell. A map is not the probability that a deposit exists."
)
#: What the view says of the deposit maps drawn between their cell centres.
DEPOSIT_MAPS_BETWEEN_NOTE = (
    "Deposit maps and their outlines are drawn between the cell centres, as their package "
    "draws them (the owner's decision of 2 December 2026): each map's colours are blended "
    "linearly between its cells' centres, the model ranked first and the families observing "
    "are drawn as the areas the package contours there, and the outlines (each model's Bayes "
    "factor against barren ground and relative weight at the processing standard's levels, each "
    "named in its legend, and the edges of the ground each model ranks first) are contoured "
    "between the centres, never into a cell nothing observes; a display only. The cells, in the "
    "package's rasters, are the values."
)
#: Why a body of the run is not drawn, and the note behind About naming the bodies left out so.
NOT_HELD = "no run of the view holds its model"
NOT_READ = "its model could not be read"
MOVED = "its model now draws other ground than the run scored"
NO_SURFACE = "its cells make no closed surface"
NO_MODEL = "its run ranks no deposit model for it"
REASON_NOTES = {
    NOT_HELD: "Deposit-hypothesis bodies not drawn, since no run of the view holds their model: {0}.",
    NOT_READ: "Deposit-hypothesis bodies not drawn, since their model could not be read: {0}.",
    MOVED: "Deposit-hypothesis bodies not drawn, since their model now draws other ground than "
    "the run scored: {0}.",
    NO_SURFACE: "Deposit-hypothesis bodies not drawn, since their cells make no closed surface: "
    "{0}.",
    NO_MODEL: "Deposit-hypothesis bodies not drawn, since their run ranks no deposit model for "
    "them: {0}.",
}
#: The most a body's depths may differ from those the run recorded, in metres: they are measured
#: from the same cells and terrain, so only a changed model moves them.
DEPTH_TOLERANCE_M = 0.01
MAP_NAMES = {
    "against_others": "Bayes factor against the other models (log10)",
    "against_barren": "Bayes factor against barren ground (log10)",
    "weight": "relative weight",
}
MAP_NOTES = {
    "against_others": "log10 of the Bayes factor of each cell's evidence under the model against "
    "the licence's other models together, each weighted by its prior: 0 favours neither, 2 is a "
    "factor of 100, where Jeffreys calls evidence decisive; larger factors saturate. Drawn "
    "between the cell centres; the cells are the values.",
    "against_barren": "log10 of the Bayes factor of each cell's evidence under the model against "
    "barren ground: 0 favours neither, 2 is a factor of 100, where Jeffreys calls evidence "
    "decisive; larger factors saturate. Drawn between the cell centres; the cells are the "
    "values.",
    "weight": "The model's relative weight under the catalogue's drafted likelihoods and the "
    "licence's priors; not the probability that a deposit exists. Drawn between the cell "
    "centres; the cells are the values.",
}
LEADING_MAP = "Deposit model ranked first"
#: The outline layers of a deposit-maps run (``deposit_map_outlines``): a model's two kinds of
#: contours, each named after the model, and the edges of the ground each model ranks first.
FACTOR_CONTOURS = "Bayes factor against barren ground, contours"
WEIGHT_CONTOURS = "relative weight, contours"
LEADING_OUTLINES = "Deposit model ranked first, outlines"
LEADING_NOTE = (
    "The model with the greatest relative weight, its weight interpolated between the cell "
    "centres; the cells are the values."
)
FAMILIES_MAP = "Families of evidence observing each cell"
FAMILIES_NOTE = (
    "How many families of evidence observe each cell's window, the count interpolated between "
    "the cell centres; the cells are the values."
)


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


def _painted(magnetics_runs, ip_volume_runs, wanted: set[tuple[str, str]]):
    """The ``wanted`` models (run id, model key) of the view's runs, painted as the body
    inventory paints them for the deposit hypotheses, and each run whose models could not be
    read, with why. Each base body is the one the deposit hypotheses scored; its variants (the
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
                for model, _ in run_models(kind, Path(run)):
                    if (run_id, model.key) in wanted:
                        painted[run_id, model.key] = PaintedModel(
                            f"{run_id}: {model.key}", model, inventory.volume_inventory(model)
                        )
            except (OSError, ValueError, KeyError) as error:
                unread[run_id] = str(error)
    return painted, unread


def _same_ground(body, row) -> bool:
    """Whether an inventory body has the footprint and depths the run recorded for it."""

    from mining_pipeline.core.interpretation.deposit_sources import body_target

    target = body_target(body, "", None)
    apart = target.footprint.symmetric_difference(row.geometry).area
    return (
        apart <= 0.5 * float(body.cell) ** 2
        and abs(target.depth_from_m - float(row.depth_from_m)) <= DEPTH_TOLERANCE_M
        and abs(target.depth_to_m - float(row.depth_to_m)) <= DEPTH_TOLERANCE_M
    )


def _record(hypotheses, row, lattice, body, rank, ranking, surface, refine, areas) -> dict:
    """A drawn body as the scene writer takes it, with what its details show (``deposit``)."""

    from mining_pipeline.core.interpretation.body_characteristics import (
        INTERPRETED_BODY,
        of_inventory_body,
    )
    from mining_pipeline.core.interpretation.body_dimensions import of_cells
    from mining_pipeline.core.interpretation.target_table import magnetic_body_words
    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.scene_coincidence import cell_record
    from mining_pipeline.products.scene_compose import DEPOSIT_QUANTITY, surface_smoothing
    from mining_pipeline.products.sheet_package import safe_name

    model = lattice.painted
    size = of_cells(body.points, body.cell)
    target = str(row.target)
    area = rank["area"]
    leading = ranking["leading"]
    barren_first = bool(ranking["top"] and ranking["top"]["barren"])
    factor = leading["bayes_factor_vs_barren"]
    band = evidence_band(factor, barren_first)
    record = {
        "run": hypotheses.run_id,
        "target": target,
        "body": lattice.body_id,
        # What the view calls it: a magnetic body in words, as the line sheets name it; any other
        # by its id.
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
        f"leading deposit model {leading['label']}, Bayes factor {leading['factor_text']} "
        f"against barren ground, relative weight {leading['relative_weight']:.2f}"
    )
    if barren_first and ranking["barren_weight"] is not None:
        named = (
            f"barren ground ranked first, relative weight {ranking['barren_weight']:.2f}; {named}"
        )
    return {
        "surface": (np.asarray(surface.points, float), surface.faces.reshape(-1, 4)[:, 1:]),
        "node_id": f"deposit:{hypotheses.run_id}:{target}",
        "stem": safe_name(target, "body"),
        "label": lattice.body_id,
        "quantity": DEPOSIT_QUANTITY,
        "unit": model.model.unit,
        "level": float(lattice.level),
        "level_kind": "absolute",
        "level_tag": DEPOSIT_METHOD,
        "visible_default": True,
        "display_colour": body_fill(model.model.quantity),
        "leading": True,
        "scope": f"Deposit hypotheses: {hypotheses.run_id}",
        **({"scope_area": area} if area in areas else {}),
        "scope_method": DEPOSIT_METHOD,
        "run_id": hypotheses.run_id,
        "depth_to_top_m": float(row.depth_from_m),
        "volume_m3": record["volume_m3"],
        "drawn_surface": surface_smoothing(0.0, smoothed_surface=False, refine=refine),
        "cell_mask": cell_record(body.points, body.cell),
        "description": f"Body {lattice.body_id} of {model.label}, ranked {rank['rank']} of "
        f"{rank['ranked']} in {area or 'no area'} by {hypotheses.run_id}: {named}.",
        "deposit": record,
        **model.model.support.fields(),
    }


def _inversion(run_id: str, scope: str) -> str:
    """The inversion a shell or model of ``scope`` in the run ``run_id`` belongs to: a joint 3-D
    IP run's chargeability fits and its conductor, resistor and class shells are one inversion
    of its readings, and each block of a magnetic run is one of its own."""

    from mining_pipeline.core.ip.contracts import IP3D_SCOPE

    return f"{run_id}: {IP3D_SCOPE if scope.startswith(IP3D_SCOPE) else scope}"


def _inversion_of(shell: dict) -> str:
    """The inversion of one of the view's shells, which are headed ``<run>: <scope>`` and carry
    their ``run_id``."""

    scope = str(shell.get("scope") or "").rpartition(": ")[2]
    return _inversion(str(shell.get("run_id") or ""), scope)


def _hide_sources(shown: set[str], shells: Sequence[dict]) -> None:
    """Open hidden each of the view's ``shells`` that would open shown in an inversion of
    ``shown``, those holding a body the view opens with (``SHELL_RULE``), recording why; a shell
    already hidden keeps its own reason."""

    for shell in shells:
        if shell.get("visible_default", True) and _inversion_of(shell) in shown:
            shell["visible_default"] = False
            shell["hidden_at_opening"] = SOURCES_HIDDEN


def deposit_bodies(
    run: Path,
    magnetics_runs: Sequence[tuple[str, Path]],
    ip_volume_runs: Sequence[tuple[str, Path]],
    areas: Sequence[str],
    shells: Sequence[dict] = (),
    headings: Mapping[str, Mapping[str, Any]] | None = None,
    cells: list[tuple[dict, np.ndarray]] | None = None,
) -> tuple[list[dict], dict[str, Any], list[str]]:
    """The bodies a deposit-hypotheses run (its scientific folder) ranked, as shells the scene
    writer draws, each found in the model of the view's magnetic or joint 3-D IP runs (each given
    as its run id and its scientific folder) the run drew it from; what the view records of them
    (the opening and glow rules, every body's rank, those drawn and shown, each one's band of
    evidence, the inversion each was found in, and those not drawn with why); and the notes
    behind About. ``areas`` are the view's: a body is listed under the area the run assigned it
    to where the view has it, else under the area whose survey made it, the area heading the
    inversion it was found in (``headings``, by each inversion's ``<run>: <scope>``, as the view
    heads its shells), else licence-wide. Each of the view's ``shells`` in the inversion of
    a body shown opens hidden (``SHELL_RULE``). Every body opens shown (``OPENING_RULE``), solid
    in its quantity's colour, its leading deposit model's colour recorded beside it, and glowing
    by the band of that model's factor (``GLOW_RULE``). Where ``cells`` is given, each drawn
    body's characteristics are added to it with the centres of its cells, for what the view's
    models read there (``scene_characteristics.read_properties``)."""

    from mining_pipeline.core.interpretation.body_coincidence import inventory_bodies
    from mining_pipeline.products.deposit_hypotheses import read_results
    from mining_pipeline.products.scene_coincidence import cell_surface

    hypotheses = read_results(Path(run))
    barren = str(hypotheses.facts["licence"]["barren"])
    frame = hypotheses.bodies
    ranks = ranked_bodies(frame)
    held = [run_id for run_id, _ in (*magnetics_runs, *ip_volume_runs)]
    sources: dict[str, tuple[str, str, str]] = {}
    for row in frame.itertuples():
        target = str(row.target)
        run_id = next((item for item in held if target.startswith(f"{item} ")), None)
        if run_id is not None:
            sources[target] = (run_id, str(row.model), target.removeprefix(f"{run_id} "))
    painted, unread = _painted(
        magnetics_runs, ip_volume_runs, {source[:2] for source in sources.values()}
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
    inversions: dict[str, str] = {}
    not_drawn: dict[str, str] = {}
    for row in frame.itertuples():
        target = str(row.target)
        source = sources.get(target)
        if source is None or source[:2] not in painted:
            not_drawn[target] = NOT_HELD if source is None else NOT_READ
            continue
        model = painted[source[:2]]
        body = next((item for item in model.result.bodies if item.body_id == source[2]), None)
        lattice = lattices[source[:2]].get(source[2])
        if body is None or lattice is None or not _same_ground(body, row):
            not_drawn[target] = MOVED
            continue
        ranking = hypotheses.ranking(target, "body", barren)
        if ranking["leading"] is None:
            not_drawn[target] = NO_MODEL
            continue
        surface, refine = cell_surface(*lattice.field())
        if surface is None:
            not_drawn[target] = NO_SURFACE
            continue
        record = _record(
            hypotheses, row, lattice, body, ranks[target], ranking, surface, refine, areas
        )
        if cells is not None:
            cells.append((record["deposit"]["characteristics"], body.points))
        inversions[record["node_id"]] = _inversion(source[0], model.model.scope)
        if "scope_area" not in record and inversions[record["node_id"]] in heads:
            record["scope_area"] = heads[inversions[record["node_id"]]]
        records.append(record)
    shown = [record for record in records if record["visible_default"]]
    hidden = {inversions[record["node_id"]] for record in shown}
    _hide_sources(hidden, shells)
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
        "hidden_at_opening": sorted(hidden & {_inversion_of(shell) for shell in shells}),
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
    (``deposit_check.body_crossings`` against the run's body cells, or the prism of a body that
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
    """The stretches of ``samples`` (down each line, ``deposit_check.body_crossings``'s
    columns) inside the bodies ``drawn`` (by target) of the deposit-hypotheses run ``run``, by
    line id, each with its body, colour and node as the page draws it, in order along the
    line."""

    from matplotlib.colors import to_hex

    from mining_pipeline.core.drilling.deposit_check import body_crossings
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


def _class_drape(name: str, group: str, extent, image, legend: dict) -> dict:
    """A class map of the deposit maps as a ground image, hidden when the page opens."""

    from mining_pipeline.products.scene_compose import ground_image

    return {
        "name": name,
        "group": group,
        "extent": extent,
        **ground_image(image, extent, classes=True),
        "role": "interpretation",
        "legend": legend,
        "visible_default": False,
    }


#: The edge each Bayes factor contour is drawn over, and each relative weight contour, as the
#: package's sheets draw them (``deposit_maps._draw_contours``).
FACTOR_HALO = "#202020"
WEIGHT_HALO = "#ffffff"


def map_contour_levels(quantity: str):
    """The contours the page draws on a deposit model's map of ``quantity``
    (``scene_value_drape``), at the levels the package contours its maps at
    (``map_display.deposit_maps``): a Bayes factor against barren ground at the log10 of each
    factor level, in the factor scale's colours over a dark edge, the strongest heavier; a
    relative weight at each weight level in the weight scale's colours, dashed over a white edge;
    none on the Bayes factor against the other models, which the package does not contour."""

    from mining_pipeline.products import between_centres
    from mining_pipeline.products.scene_value_drape import DrapeContours

    levels = between_centres.display_standard().deposit_maps
    if quantity == "against_barren":
        factors = tuple(math.log10(level) for level in levels.factor_levels)
        return DrapeContours(
            factors,
            tuple(level == max(factors) for level in factors),
            colouring="scale",
            halo=FACTOR_HALO,
        )
    if quantity == "weight":
        weights = tuple(float(level) for level in levels.weight_levels)
        return DrapeContours(
            weights, (False,) * len(weights), colouring="scale", halo=WEIGHT_HALO, dashed=True
        )
    return None


#: A model ranked first and a count of families are drawn on squares this many to a cell side,
#: the image the areas between the cell centres are drawn on (``deposit_maps.map_contours``).
AREA_PIXELS_PER_CELL = 8
#: The longest side, in pixels, of an image drawn from those areas: a texture side every WebGL
#: device accepts (``scene_imagery.GEOLOGY_DRAPE_PIXELS``).
AREA_IMAGE_PIXELS = 4096


def _transform(values: np.ndarray, extent):
    from affine import Affine

    west, south, east, north = (float(value) for value in extent)
    rows, columns = values.shape
    return Affine((east - west) / columns, 0.0, west, 0.0, -(north - south) / rows, north)


def _area_image(areas: Sequence[tuple[int, Any]], shape, transform) -> tuple[np.ndarray, Any]:
    """``areas`` (code, geometry) drawn as class codes on squares an
    ``AREA_PIXELS_PER_CELL``-th of a cell across (fewer where the image would pass
    ``AREA_IMAGE_PIXELS``), NaN where no area lies; with the image's transform."""

    from affine import Affine
    from rasterio.features import rasterize

    rows, columns = shape
    factor = max(1, min(AREA_PIXELS_PER_CELL, AREA_IMAGE_PIXELS // max(rows, columns)))
    fine = Affine(transform.a / factor, 0.0, transform.c, 0.0, transform.e / factor, transform.f)
    drawn = [(geometry, code) for code, geometry in areas if not geometry.is_empty]
    out = np.full((rows * factor, columns * factor), np.nan)
    if drawn:
        codes = rasterize(
            drawn, out_shape=out.shape, transform=fine, fill=-1, dtype="int32", all_touched=False
        )
        out = np.where(codes >= 0, codes.astype(float), np.nan)
    return out, fine


def deposit_map_drapes(run: Path, epsg: int) -> tuple[list[dict], str]:
    """A deposit-maps run's rasters (its scientific folder) as ground images in the view's
    ``epsg``, hidden when the page opens, with the run's id: each model's maps on the limits the
    run recorded, drawn between their cell centres (``ImageKind.SURFACE``), then the model ranked
    first and the families of evidence observing each cell in the package's classes, drawn from
    the areas the package contours between the cell centres. Cells outside the licence and where
    nothing is observed are clear."""

    from mining_pipeline.products import between_centres, color_ramps, mineral_systems
    from mining_pipeline.products.deposit_maps import SUMMARY_FILE, coverage_classes, map_contours
    from mining_pipeline.products.licence_scene import legend
    from mining_pipeline.products.map_sheets import raster_in_crs
    from mining_pipeline.products.scene_imagery import class_legend
    from mining_pipeline.products.scene_value_drape import surface_drape
    from mining_pipeline.products.sheet_package import run_folder

    folder, run_id = run_folder(Path(run), "interpretation.deposit-maps", SUMMARY_FILE)
    summary = json.loads((folder / SUMMARY_FILE).read_text(encoding="utf-8"))
    group = f"Deposit maps ({run_id})"
    labels = {item["model"]: item["label"] for item in summary["models"]}
    rasters = summary["rasters"]
    drapes = []
    for model in labels:
        for quantity, name in MAP_NAMES.items():
            if quantity not in rasters.get(model, {}):
                continue
            item = rasters[model][quantity]
            values, extent = raster_in_crs(folder / item["path"], [1], epsg)
            recorded = item["colour_scale"]
            style = color_ramps.quantity_style(
                recorded["quantity"],
                unit=recorded["unit"],
                signed=recorded["normalization"] == "symmetric",
            )
            scale = color_ramps.resolve_scale(
                style, values[0], limits=(recorded["minimum"], recorded["maximum"])
            )
            drapes.append(
                {
                    "name": f"{labels[model]} · {name}",
                    "group": group,
                    "extent": extent,
                    **surface_drape(
                        values[0], extent, scale, contours=map_contour_levels(quantity)
                    ),
                    "role": "interpretation",
                    "legend": legend(scale, note=MAP_NOTES[quantity]),
                    "visible_default": False,
                }
            )
    coverage = rasters.get("coverage") or {}
    weights = _model_grids(folder, rasters, "weight", epsg)
    areas: dict[str, list[tuple[int, Any]]] = {}
    if weights:
        grid, extent = next(iter(weights.values()))
        transform = _transform(grid, extent)
        contours = map_contours(
            list(weights), _barren(summary), {},
            {model: values for model, (values, _) in weights.items()}, transform,
        )  # fmt: skip
        # The codes of the run's leading-model raster (deposit_maps._leading_classes): barren
        # ground 0, every other model its place among the run's models from 1.
        order = list(labels)
        barren = _barren(summary)
        areas["leading_model"] = [
            (0 if model == barren else order.index(model) + 1, region)
            for model, region in contours.regions.items()
        ]
    if "families_observed" in coverage:
        values, extent = raster_in_crs(folder / coverage["families_observed"], [1], epsg)
        count = np.where(values[0] == 255, np.nan, values[0])
        transform = _transform(count, extent)
        areas["families_observed"] = [
            (code, between_centres.band(count, transform, code - 0.5, code + 0.5))
            for code, _label, _colour in coverage_classes(len(coverage.get("bands") or []))
        ]
    for key, name, note, found in (
        ("leading_model", LEADING_MAP, LEADING_NOTE, coverage.get("leading_classes") or []),
        (
            "families_observed",
            FAMILIES_MAP,
            FAMILIES_NOTE,
            coverage_classes(len(coverage.get("bands") or [])),
        ),
    ):
        if key not in coverage or not found or key not in areas:
            continue
        values, extent = raster_in_crs(folder / coverage[key], [1], epsg)
        codes, _fine = _area_image(areas[key], values[0].shape, _transform(values[0], extent))
        classes = {int(code): (str(colour), 1.0, str(label)) for code, label, colour in found}
        image = mineral_systems.class_rgba(codes, classes, np.isfinite(codes))
        drapes.append(_class_drape(name, group, extent, image, class_legend(classes, note=note)))
    return drapes, run_id


def _barren(summary: dict) -> str:
    """The model a deposit-maps run's record names barren ground: its licence's, else the one
    model it mapped by its relative weight alone (the run maps no Bayes factor of barren ground
    against itself)."""

    named = (summary.get("licence") or {}).get("barren")
    if named:
        return str(named)
    return next(
        model
        for model, items in summary["rasters"].items()
        if model != "coverage" and "against_others" not in items
    )


def _model_grids(folder: Path, rasters: dict, quantity: str, epsg: int) -> dict[str, tuple]:
    """Each model's raster of ``quantity`` the run recorded, in ``epsg``: (values, extent)."""

    from mining_pipeline.products.map_sheets import raster_in_crs

    found = {}
    for model, items in rasters.items():
        if model == "coverage" or quantity not in items:
            continue
        values, extent = raster_in_crs(folder / items[quantity]["path"], [1], epsg)
        found[model] = (values[0], extent)
    return found


def deposit_map_outlines(run: Path, epsg: int) -> list[dict]:
    """A deposit-maps run's contours and areas as outline layers on the ground, as its package
    draws them between the cell centres (``deposit_maps.map_contours``, from the run's rasters
    in the view's ``epsg``), all hidden when the page opens: per deposit model its Bayes factor
    against barren ground at the processing standard's levels, in the colours of the factor
    scale, and its relative weight, in the weight scale's; then the edges of the ground each model
    ranks first, in the model's colour."""

    from mining_pipeline.products import between_centres, color_ramps
    from mining_pipeline.products.deposit_maps import (
        SUMMARY_FILE,
        contour_label,
        factor_colour,
        map_contours,
        weight_colour,
    )
    from mining_pipeline.products.sheet_package import run_folder

    folder, _run_id = run_folder(Path(run), "interpretation.deposit-maps", SUMMARY_FILE)
    summary = json.loads((folder / SUMMARY_FILE).read_text(encoding="utf-8"))
    labels = {item["model"]: item["label"] for item in summary["models"]}
    barren = _barren(summary)
    rasters = summary["rasters"]
    weights = _model_grids(folder, rasters, "weight", epsg)
    factors = _model_grids(folder, rasters, "against_barren", epsg)
    if not weights:
        return []
    grid, extent = next(iter(weights.values()))
    contours = map_contours(
        list(weights), barren,
        {model: values for model, (values, _) in factors.items()},
        {model: values for model, (values, _) in weights.items()},
        _transform(grid, extent),
    )  # fmt: skip
    layers = []
    for model in contours.weights:
        for quantity, found, colour_of, name in (
            ("against_barren", contours.factors.get(model, []), factor_colour, FACTOR_CONTOURS),
            ("weight", contours.weights[model], weight_colour, WEIGHT_CONTOURS),
        ):
            layers.append(
                between_centres.outline_layer(
                    f"{labels[model]} · {name}",
                    [
                        (
                            f"{quantity}:{item.level:g}",
                            contour_label(quantity, item.level),
                            colour_of(item.level),
                            item.geometry,
                        )
                        for item in found
                    ],
                )  # fmt: skip
            )
    layers.append(
        between_centres.outline_layer(
            LEADING_OUTLINES,
            [
                (
                    model,
                    labels[model],
                    color_ramps.deposit_colour(model, barren=model == barren),
                    region,
                )
                for model, region in contours.regions.items()
            ],
            line_width=between_centres.AREA_LINE_WIDTH,
        )  # fmt: skip
    )
    return [layer for layer in layers if layer is not None]
