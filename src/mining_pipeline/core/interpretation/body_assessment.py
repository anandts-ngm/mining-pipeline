"""What each inventory body shows as evidence, and the deposit-model posterior it leads to.

A body's evidence is read from the inventory itself: its shape and dip, its plan size and depth
to top from its geometry, its magnetic strength or the magnetic body it meets, its own
chargeability and conductivity or the chargeable body it meets (``body_relations``), the rock
classes of the IP section cells it holds (``rock_classes``), and which elements the composites
near it carry above their fences (``body_geochemistry``). The levels and the posterior come from
``deposit_hypotheses``; nothing here holds a probability.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from mining_pipeline.core.interpretation import body_geochemistry, rock_classes
from mining_pipeline.core.interpretation import deposit_hypotheses as hypotheses
from mining_pipeline.core.interpretation.body_inventory import InventoryBody, ModelBodies

__all__ = ["assess_bodies", "body_observations"]


def _conductive(record: Mapping[str, Any], split: float | None) -> bool | None:
    rho = record.get("resistivity_median_ohm_m")
    if split is None or not isinstance(rho, int | float):
        return None
    return bool(rho < split)


def _chargeable_levels(conductive: bool | None) -> tuple[str, ...]:
    if conductive is None:
        return ("chargeable_conductive", "chargeable_resistive")
    return ("chargeable_conductive",) if conductive else ("chargeable_resistive",)


def body_observations(
    body: InventoryBody,
    relation: Mapping[str, Any],
    records: Mapping[str, InventoryBody],
    split: float | None,
    cuts: Mapping[str, Mapping[str, float]],
    *,
    geometry: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The evidence levels a body shows; ``geometry`` (one variant) replaces its base geometry.

    A 2.5-D zone shows neither shape nor size: one line sees nothing across itself, and the
    width it crosses depends on the angle it crosses at. A chargeable body without a
    resistivity (a 3-D chargeability body) is conductive or resistive, and is scored as
    allowing both.
    """

    geometry = geometry or {}
    attitude = body.attitude
    volume = body.kind == "3-D volume"
    found: dict[str, Any] = {
        "shape": hypotheses.shape_level(
            str(geometry.get("shape", attitude.get("shape"))),
            str(geometry.get("shape_class", attitude.get("shape_class", ""))),
            geometry.get("dip_deg", attitude.get("dip_deg")),
            cuts["shape"],
        ),
        "size": hypotheses.level_of(
            "size", geometry.get("length_m", body.ranges["length_m"]["base"]), cuts["size"]
        )
        if volume
        else None,
        "top": hypotheses.level_of(
            "top",
            geometry.get("depth_to_top_m", body.ranges["depth_to_top_m"]["base"]),
            cuts["top"],
        ),
    }
    state = str(relation.get("relation"))
    partners = [records[key] for key in relation.get("partners", ()) if key in records]
    if body.method == "magnetic":
        found["magnetic"] = ("strong",) if body.record.get("strong") else ("moderate",)
        if state == "overlapping":
            levels: set[str] = set()
            for partner in partners:
                levels.update(_chargeable_levels(_conductive(partner.record, split)))
            found["ip"] = tuple(sorted(levels)) or None
        else:
            found["ip"] = {
                "adjacent": ("adjacent_chargeable",),
                "separate": ("not_chargeable",),
            }.get(state)
    else:
        found["ip"] = _chargeable_levels(_conductive(body.record, split))
        if state == "overlapping":
            strong = any(partner.record.get("strong") for partner in partners)
            found["magnetic"] = ("strong",) if strong else ("moderate",)
        else:
            found["magnetic"] = {"adjacent": ("adjacent",), "separate": ("absent",)}.get(state)
    return found


def assess_bodies(
    results: Sequence[ModelBodies],
    relations: Mapping[str, Mapping[str, Any]],
    *,
    classes,
    composites,
    fences: Mapping[str, Mapping[str, Any]],
    reach_m: float,
    split_ohm_m: float | None,
    model: hypotheses.HypothesisModel,
) -> list[dict[str, Any]]:
    """Every body with its relation, rock classes, element association and posterior.

    The posterior is also scored on every geometry variant the body is present in, with the
    relation, classes and elements held, and its spread is kept beside it.
    """

    lattices = {result.key: result for result in results}
    bodies = [body for result in results for body in result.bodies]
    records = {body.body_id: body for body in bodies}
    assessed = []
    for body in bodies:
        relation = relations.get(body.body_id, {"relation": "untested", "partners": []})
        states = (
            body_geochemistry.element_states(
                composites, body.points, body.cell, reach_m=reach_m, fences=fences
            )
            if composites is not None
            else {}
        )
        evidence = body_geochemistry.element_evidence(states)
        observed = body_observations(body, relation, records, split_ohm_m, model.cuts)
        scored = hypotheses.posterior(model, observed, evidence)
        spans: dict[str, list[float]] = {}
        for variant in body.variants:
            if not variant.get("present"):
                continue
            varied = body_observations(
                body, relation, records, split_ohm_m, model.cuts, geometry=variant
            )
            for key, value in hypotheses.posterior(model, varied, evidence)[
                "probabilities"
            ].items():
                spans.setdefault(key, []).append(value)
        scored["variant_span"] = {
            key: [
                min(values + [scored["probabilities"][key]]),
                max(values + [scored["probabilities"][key]]),
            ]
            for key, values in spans.items()
        }
        assessed.append(
            {
                "body": body,
                "relation": dict(relation),
                "rock_classes": rock_classes.class_shares(
                    body, classes, lattices.get(body.model_key)
                ),
                "elements": states,
                "element_association": body_geochemistry.association_text(states)
                if composites is not None
                else "no drilling specification declared",
                "observations": observed,
                "hypotheses": scored,
            }
        )
    return assessed
