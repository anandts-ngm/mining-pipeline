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
between their centres, neither the model nor the surface smoothed. Every body opens shown, in its
leading deposit model's colour, glowing as strongly as the evidence for that model against barren
ground is (``GLOW_RULE``). While a body is shown, the shells of the inversion it was found in are
drawn translucent around it (``SHELL_RULE``).

An ``interpretation.deposit-maps`` run's rasters lie on the ground as its package draws them: each
deposit model's log10 Bayes factor against the other models and against barren ground and each
model's relative weight on the limits the run recorded, on the palette the colour standard now
gives the quantity, and the model ranked first and the number of families of evidence observing
each cell in the package's class colours.
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.drilling.deposit_check import TRACE_STEP_M

__all__ = [
    "CROSSING_NOTE",
    "DEPOSIT_MAPS_NOTE",
    "DEPOSIT_METHOD",
    "DEPOSIT_NOTE",
    "EVIDENCE_BANDS",
    "GLOW_RULE",
    "OPENING_RULE",
    "SHELL_RULE",
    "body_colour",
    "deposit_bodies",
    "deposit_map_drapes",
    "evidence_band",
    "hole_crossings",
    "ranked_bodies",
]

#: How the layer tree and a body's details head the bodies of a deposit-hypotheses run.
DEPOSIT_METHOD = "deposit hypotheses"
#: The bodies the view opens with: all of them (the owner's decision of 24 November 2026, "show
#: all deposit hypotheses on by default"), their evidence told by their glow (``GLOW_RULE``). The
#: ranks are the bodies' labels.
OPENING_RULE = (
    "Within each area a deposit-hypotheses run assigned bodies to (the bodies it assigned to no "
    "area form one group of their own), the bodies are ranked by the Bayes factor against barren "
    "ground of their leading deposit model, the model the run ranks highest other than barren "
    "ground, highest first, equal factors sharing a rank. Every body is shown when the page opens."
)
#: The bands of evidence a Bayes factor falls in, by its lower bound, on the scale of Kass and
#: Raftery (1995, Journal of the American Statistical Association 90: 773-795, section 3.2):
#: below 3 not worth more than a bare mention, 3 to 20 positive, 20 to 150 strong, above 150 very
#: strong. A factor at a bound up to rounding (``TIE``) is in the band above it.
EVIDENCE_BANDS = ((150.0, "very strong"), (20.0, "strong"), (3.0, "positive"))
#: A body whose run ranks barren ground first, whatever its leading deposit model's factor.
BARREN_BAND = "barren"
#: A body whose leading deposit model's factor is below every band, or not recorded.
WEAK_BAND = "weak"
#: How a body is drawn (the owner's request of 24 November 2026: "instead of white ... making the
#: bodies glow"): in its leading deposit model's colour (``color_ramps.DEPOSIT_MODEL_COLOURS``),
#: glowing by its evidence band, and dim grey where barren ground leads.
GLOW_RULE = (
    "Each deposit-hypothesis body is drawn in the colour of its leading deposit model and glows "
    "as strongly as that model's Bayes factor against barren ground: no glow below 3, faint from "
    "3 to 20 (positive evidence on the scale of Kass and Raftery, 1995), bright from 20 to 150 "
    "(strong) and brightest above 150 (very strong). A body the run ranks barren ground first "
    "for is drawn dim grey without glow, whatever its leading deposit model."
)
#: How a shown body and the shells around it are drawn. A body lies at its model's 90th
#: percentile, almost the surface of that model's own 90th-percentile and chargeable-threshold
#: shells, which open shown too; drawn opaque together, the two surfaces cut through each other.
SHELL_RULE = (
    "While a deposit-hypothesis body is shown, every shell of the inversion it was found in (a "
    "magnetic run's block, or a joint 3-D IP run's chargeability fits and its conductor, resistor "
    "and class shells) is drawn translucent, as a shell whose certain core is shown is, so the "
    "solid body reads inside them; hiding the body draws them as before."
)
#: The note behind About on the bodies.
DEPOSIT_NOTE = (
    "Deposit-hypothesis bodies are the bodies a deposit-hypotheses run ranked: each the body "
    "inventory's base body of a magnetic model or a joint 3-D IP chargeability fit (its "
    "interpretable cells at or above the model's 90th percentile, or the model's floor where that "
    "is higher), found in the same model of this view's runs and drawn only where it holds the "
    "footprint and depths the run recorded, contoured on its cells as a coincidence volume is. "
    "Each is labelled with its rank in its area, its leading deposit model and that model's "
    "relative weight. In each area the bodies are ranked by their leading deposit model's Bayes "
    "factor against barren ground, highest first, equal factors sharing a rank; the bodies the "
    "run assigned to no area are ranked among themselves. Every body is shown when the page "
    "opens. Each is drawn in its leading deposit model's colour and glows as strongly as that "
    "model's Bayes factor against barren ground: no glow below 3, faint from 3 to 20 (positive "
    "evidence on the scale of Kass and Raftery, 1995), bright from 20 to 150 (strong) and "
    "brightest above 150 (very strong); a body the run ranks barren ground first for is drawn "
    "dim grey without glow. The glow is presentation only: its colour lies on the body and in a "
    "halo a few pixels wide around it on the screen, and is no part of the data. A Bayes factor "
    "says how many times likelier the body's evidence is under the model than under a barren rock "
    "unit, by the catalogue's drafted likelihoods alone; a relative weight is conditional on "
    "those likelihoods and the licence's priors. Neither is the probability that a deposit "
    "exists. The bodies are drawn solid whatever the shell opacity. A body lies close to its "
    "model's own shells, so while it is shown every shell of the inversion it was found in is "
    "drawn translucent and the body reads inside them: the page opens with the bodies shown and "
    "their inversions' shells translucent, and hiding a body draws its inversion's shells as "
    "before."
)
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
DEPOSIT_MAPS_NOTE = (
    "Deposit maps lie on the ground as their package draws them, each cell scored as the centre "
    "of a window treated as a detail area is: a deposit model's log10 Bayes factor against the "
    "other models together and against barren ground, from -2 to 2 on one diverging scale, each "
    "model's relative weight from 0 to 1, the model ranked first and how many families of "
    "evidence observe each cell. A map is not the probability that a deposit exists."
)
#: Why a body of the run is not drawn, and the note behind About naming the bodies left out so.
NOT_HELD = "no run of the view holds its model"
NOT_READ = "its model could not be read"
MOVED = "its model now draws other ground than the run scored"
NO_SURFACE = "its cells make no closed surface"
REASON_NOTES = {
    NOT_HELD: "Deposit-hypothesis bodies not drawn, since no run of the view holds their model: {0}.",
    NOT_READ: "Deposit-hypothesis bodies not drawn, since their model could not be read: {0}.",
    MOVED: "Deposit-hypothesis bodies not drawn, since their model now draws other ground than "
    "the run scored: {0}.",
    NO_SURFACE: "Deposit-hypothesis bodies not drawn, since their cells make no closed surface: "
    "{0}.",
}
#: Two Bayes factors within a part in a billion are one: bodies whose evidence the run read at
#: the same levels score the same factor up to rounding, and share a rank; a factor recorded at
#: a band's bound up to rounding reaches it.
TIE = 1e-9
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
    "factor of 100, where Jeffreys calls evidence decisive; larger factors saturate.",
    "against_barren": "log10 of the Bayes factor of each cell's evidence under the model against "
    "barren ground: 0 favours neither, 2 is a factor of 100, where Jeffreys calls evidence "
    "decisive; larger factors saturate.",
    "weight": "The model's relative weight under the catalogue's drafted likelihoods and the "
    "licence's priors; not the probability that a deposit exists.",
}
LEADING_MAP = "Deposit model ranked first"
LEADING_NOTE = "The model with the greatest relative weight at each cell."
FAMILIES_MAP = "Families of evidence observing each cell"
FAMILIES_NOTE = "How many families of evidence observe each cell's window."


def _area(value) -> str | None:
    if value is None or (isinstance(value, float) and math.isnan(value)) or str(value) == "":
        return None
    return str(value)


def evidence_band(factor: float | None, barren_first: bool) -> str:
    """The band of evidence (``EVIDENCE_BANDS``) a body's leading deposit model's Bayes factor
    against barren ground falls in; ``barren`` where its run ranks barren ground first, ``weak``
    below 3 or where no factor is recorded."""

    if barren_first:
        return BARREN_BAND
    if factor is None or not math.isfinite(factor):
        return WEAK_BAND
    for bound, band in EVIDENCE_BANDS:
        if factor >= bound or math.isclose(factor, bound, rel_tol=TIE):
            return band
    return WEAK_BAND


def body_colour(model: str | None, barren_first: bool) -> tuple[float, float, float]:
    """A body's colour: its leading deposit model's (``color_ramps.DEPOSIT_MODEL_COLOURS``), or
    the dim grey of a body its run ranks barren ground first for. A model the colour standard
    names no colour for is refused, so a new model of the catalogue is given one before a view
    draws it."""

    from mining_pipeline.products import color_ramps

    if barren_first:
        return color_ramps.hex_to_rgb(color_ramps.DEPOSIT_BARREN_COLOUR)
    if model not in color_ramps.DEPOSIT_MODEL_COLOURS:
        raise ValueError(
            f"deposit model {model!r} has no colour in color_ramps.DEPOSIT_MODEL_COLOURS"
        )
    return color_ramps.hex_to_rgb(color_ramps.DEPOSIT_MODEL_COLOURS[str(model)])


def ranked_bodies(bodies) -> dict[str, dict[str, Any]]:
    """Each body of a deposit-hypotheses run (its ``bodies`` layer: ``target``, ``area``,
    ``leading_bayes_factor``) with the area it is ranked in, its rank there and how many bodies
    it is ranked among (``OPENING_RULE``)."""

    from mining_pipeline.core.datasets.values import optional_finite

    groups: dict[str | None, list[tuple[str, float]]] = {}
    for row in bodies.itertuples():
        factor = optional_finite(getattr(row, "leading_bayes_factor", None))
        groups.setdefault(_area(row.area), []).append(
            (str(row.target), -math.inf if factor is None else factor)
        )
    ranked = {}
    for area, members in groups.items():
        for target, factor in members:
            rank = 1 + sum(
                other > factor and not math.isclose(other, factor, rel_tol=TIE)
                for _, other in members
            )
            ranked[target] = {"area": area, "rank": rank, "ranked": len(members)}
    return ranked


def _models(kind: str, run: Path):
    """The models of a magnetic run's inversion scopes or of a joint 3-D IP run's chargeability
    fits, as the body inventory reads them."""

    from mining_pipeline.core.interpretation import body_inventory as inventory
    from mining_pipeline.core.interpretation.target_table import block_models
    from mining_pipeline.core.ip.contracts import IP3D_SCOPE

    if kind == "magnetic":
        for scope, paths, metadata in block_models(run):
            yield from inventory.magnetic_models(scope, paths, metadata)
        return
    folder = run / "inversion" / IP3D_SCOPE
    record = folder / f"{IP3D_SCOPE}_Inversion_Metadata_v01.json"
    metadata = json.loads(record.read_text(encoding="utf-8"))
    yield from inventory.ip_volume_models(
        folder / f"{IP3D_SCOPE}_Chargeability_Model_v01.vtu", metadata
    )


def _painted(magnetics_runs, ip_volume_runs, wanted: set[tuple[str, str]]):
    """The ``wanted`` models (run id, model key) of the view's runs, painted as the body
    inventory paints them for the deposit hypotheses (base bodies, no variant), and each run
    whose models could not be read, with why."""

    from mining_pipeline.core.interpretation import body_inventory as inventory
    from mining_pipeline.core.interpretation.body_coincidence import PaintedModel

    painted, unread = {}, {}
    for kind, runs in (("magnetic", magnetics_runs), ("electrical", ip_volume_runs)):
        for run_id, run in runs:
            if not any(key[0] == run_id for key in wanted):
                continue
            try:
                for model in _models(kind, Path(run)):
                    if (run_id, model.key) in wanted:
                        painted[run_id, model.key] = PaintedModel(
                            f"{run_id}: {model.key}",
                            model,
                            inventory.volume_inventory(model, variants=False),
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


def _ranking(hypotheses, target: str, barren: str) -> dict[str, Any]:
    """A body's ranking of the deposit models, as its run recorded it: every model by rank with
    its Bayes factor against barren ground and relative weight, the leading deposit model, the
    model ranked first and barren ground's weight."""

    from mining_pipeline.products.deposit_hypotheses import factor_text

    rows = hypotheses.rankings[
        (hypotheses.rankings["target"] == target) & (hypotheses.rankings["kind"] == "body")
    ].sort_values("rank")
    weights = hypotheses.posteriors(target, "body")
    factors = hypotheses.bayes_factors(target, barren)
    models = [
        {
            "rank": int(row.rank),
            "model": str(row.model),
            "label": str(row.label),
            "barren": str(row.model) == barren,
            "bayes_factor_vs_barren": factors[str(row.model)],
            "factor_text": factor_text(factors[str(row.model)]),
            "relative_weight": weights[str(row.model)],
        }
        for row in rows.itertuples()
    ]
    leading = next((item for item in models if not item["barren"]), None)
    return {
        "leading": leading,
        "top": models[0] if models else None,
        "barren_weight": weights.get(barren),
        "models": models,
    }


def _record(hypotheses, row, lattice, body, rank, ranking, surface, refine, areas) -> dict:
    """A drawn body as the scene writer takes it, with what its details show (``deposit``)."""

    from mining_pipeline.products.scene_compose import DEPOSIT_QUANTITY, surface_smoothing
    from mining_pipeline.products.sheet_package import safe_name

    model = lattice.painted
    target = str(row.target)
    area = rank["area"]
    leading = ranking["leading"]
    barren_first = bool(ranking["top"] and ranking["top"]["barren"])
    band = evidence_band(leading["bayes_factor_vs_barren"] if leading else None, barren_first)
    record = {
        "run": hypotheses.run_id,
        "target": target,
        "body": lattice.body_id,
        **rank,
        "method": body.method,
        "model": model.label,
        "level": float(lattice.level),
        "unit": model.model.unit,
        "level_basis": lattice.level_basis,
        "cells": lattice.cells,
        "cell_m": model.cell,
        "volume_m3": lattice.cells * model.cell**3,
        "depth_from_m": float(row.depth_from_m),
        "depth_to_m": float(row.depth_to_m),
        "evidence": band,
        **ranking,
    }
    named = (
        f"leading deposit model {leading['label']}, Bayes factor {leading['factor_text']} "
        f"against barren ground, relative weight {leading['relative_weight']:.2f}"
        if leading
        else "no deposit model ranked"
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
        "display_colour": body_colour(leading["model"] if leading else None, barren_first),
        "leading": True,
        "scope": f"Deposit hypotheses: {hypotheses.run_id}",
        **({"scope_area": area} if area in areas else {}),
        "scope_method": DEPOSIT_METHOD,
        "run_id": hypotheses.run_id,
        "depth_to_top_m": float(row.depth_from_m),
        "volume_m3": record["volume_m3"],
        "drawn_surface": surface_smoothing(0.0, smoothed_surface=False, refine=refine),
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


def _glaze(inversions: dict[str, str], shells: Sequence[dict]) -> None:
    """Name on each of the view's ``shells`` the deposit-hypothesis bodies found in its
    inversion (``deposit_bodies``, their node ids; ``inversions`` gives each body's), which
    the page draws it translucent while one of them is shown (``SHELL_RULE``)."""

    bodies: dict[str, list[str]] = {}
    for node, inversion in inversions.items():
        bodies.setdefault(inversion, []).append(node)
    for shell in shells:
        found = bodies.get(_inversion_of(shell))
        if found:
            shell["deposit_bodies"] = found


def deposit_bodies(
    run: Path,
    magnetics_runs: Sequence[tuple[str, Path]],
    ip_volume_runs: Sequence[tuple[str, Path]],
    areas: Sequence[str],
    shells: Sequence[dict] = (),
) -> tuple[list[dict], dict[str, Any], list[str]]:
    """The bodies a deposit-hypotheses run (its scientific folder) ranked, as shells the scene
    writer draws, each found in the model of the view's magnetic or joint 3-D IP runs (each given
    as its run id and its scientific folder) the run drew it from; what the view records of them
    (the opening and glow rules, every body's rank, those drawn and shown, each one's band of
    evidence, the inversion each was found in, and those not drawn with why); and the notes
    behind About. ``areas`` are the view's: a body is listed under the area the run assigned it
    to where the view has it, else licence-wide. Each of the view's ``shells`` in a drawn body's
    inversion is told which bodies draw it translucent while they are shown (``SHELL_RULE``).
    Every body opens shown (``OPENING_RULE``), in its leading deposit model's colour and glowing
    by its band of evidence (``GLOW_RULE``)."""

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
        surface, refine = cell_surface(*lattice.field())
        if surface is None:
            not_drawn[target] = NO_SURFACE
            continue
        ranking = _ranking(hypotheses, target, barren)
        records.append(
            _record(hypotheses, row, lattice, body, ranks[target], ranking, surface, refine, areas)
        )
        inversions[records[-1]["node_id"]] = _inversion(source[0], model.model.scope)
    _glaze(inversions, shells)
    notes = [DEPOSIT_NOTE] if records else []
    for reason, template in REASON_NOTES.items():
        left = [target for target, why in not_drawn.items() if why == reason]
        if left:
            notes.append(template.format(", ".join(left)))
    drawn = [record["deposit"]["target"] for record in records]
    shown = [record for record in records if record["visible_default"]]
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
        "inversions": {
            record["deposit"]["target"]: inversions[record["node_id"]] for record in records
        },
        "translucent_at_opening": sorted(
            {inversions[record["node_id"]] for record in shown}
            & {_inversion_of(shell) for shell in shells}
        ),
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

    from matplotlib.colors import to_hex

    from mining_pipeline.core.drilling.deposit_check import body_crossings
    from mining_pipeline.products.deposit_hypotheses import read_results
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
    hypotheses = read_results(Path(run))
    bodies = hypotheses.bodies[hypotheses.bodies["target"].astype(str).isin(drawn)]
    crossings = body_crossings(
        pd.concat(samples, ignore_index=True), collars, bodies, hypotheses.body_cells
    )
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


def _drape(name: str, group: str, extent, image, legend: dict, *, classes: bool) -> dict:
    from mining_pipeline.products.scene_compose import ground_image

    return {
        "name": name,
        "group": group,
        "extent": extent,
        **ground_image(image, extent, classes=classes),
        "role": "interpretation",
        "legend": legend,
        "visible_default": False,
    }


def deposit_map_drapes(run: Path, epsg: int) -> tuple[list[dict], str]:
    """A deposit-maps run's rasters (its scientific folder) as ground images in the view's
    ``epsg``, hidden when the page opens, with the run's id: each model's maps on the limits the
    run recorded, then the model ranked first and the families of evidence observing each cell
    in the package's classes. Cells outside the licence and where nothing is observed are clear."""

    from mining_pipeline.products import color_ramps, mineral_systems
    from mining_pipeline.products.deposit_maps import SUMMARY_FILE, coverage_classes
    from mining_pipeline.products.licence_scene import legend
    from mining_pipeline.products.map_sheets import raster_in_crs
    from mining_pipeline.products.scene_imagery import class_legend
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
                _drape(
                    f"{labels[model]} · {name}",
                    group,
                    extent,
                    color_ramps.colourize(values[0], scale),
                    legend(scale, note=MAP_NOTES[quantity]),
                    classes=False,
                )
            )
    coverage = rasters.get("coverage") or {}
    for key, name, note, found in (
        ("leading_model", LEADING_MAP, LEADING_NOTE, coverage.get("leading_classes") or []),
        (
            "families_observed",
            FAMILIES_MAP,
            FAMILIES_NOTE,
            coverage_classes(len(coverage.get("bands") or [])),
        ),
    ):
        if key not in coverage or not found:
            continue
        values, extent = raster_in_crs(folder / coverage[key], [1], epsg)
        classes = {int(code): (str(colour), 1.0, str(label)) for code, label, colour in found}
        image = mineral_systems.class_rgba(values[0], classes, np.isfinite(values[0]))
        drapes.append(
            _drape(name, group, extent, image, class_legend(classes, note=note), classes=True)
        )
    return drapes, run_id
