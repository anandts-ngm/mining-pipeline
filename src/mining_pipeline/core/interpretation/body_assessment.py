"""What each inventory body shows as evidence, and the deposit-model posterior it leads to.

A body's evidence is read from the inventory itself: its shape and dip, its plan size and depth
to top from its geometry, its magnetic strength or the magnetic body it meets, its own
chargeability and conductivity or the chargeable body it meets (``body_relations``), the rock
classes of the IP section cells it holds (``rock_classes``), and which elements the composites
near it carry above their fences (``body_geochemistry``). The levels and the posterior come from
``deposit_hypotheses``; nothing here holds a probability.

Every body stays in the inventory's table, GeoPackage and cells. Only a body the declared
:class:`SheetRule` selects, one detected in the variants that test something or whose model may
carry a drill decision, also gets a report sheet, and the reason is recorded with it.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from mining_pipeline.core.interpretation import body_geochemistry, rock_classes
from mining_pipeline.core.interpretation import deposit_hypotheses as hypotheses
from mining_pipeline.core.interpretation.body_inventory import InventoryBody, ModelBodies
from mining_pipeline.core.interpretation.body_stability import persistence, tested_variants

__all__ = ["SheetRule", "assess_bodies", "body_observations"]


@dataclass(frozen=True)
class SheetRule:
    """Which bodies get a report sheet: those that persist, and those fit for a drill decision.

    A body persists where the share of the variants that test something it is present in
    (:func:`persistence`) reaches ``minimum_persistence``: a share of detections, one shared cell
    making a body present, which says nothing of how much of it each variant keeps (that is
    ``body_stability.stability``). A body none of whose variants tests anything, every cutoff
    coinciding with its level and no other variant drawn, is not called persistent. A body is
    fit for a decision where its model's decision use is one of ``decision_uses``. Either earns a
    sheet, and the reasons travel with the body.
    """

    minimum_persistence: float
    decision_uses: tuple[str, ...]
    basis: str

    def __post_init__(self) -> None:
        if not 0.0 < self.minimum_persistence <= 1.0:
            raise ValueError("sheets.minimum_persistence must lie in (0, 1]")
        if not self.basis.strip():
            raise ValueError("the sheet rule needs its basis")

    @classmethod
    def from_spec(cls, spec: Mapping[str, Any]) -> SheetRule:
        return cls(
            minimum_persistence=float(spec["minimum_persistence"]),
            decision_uses=tuple(str(use) for use in spec["decision_use"]),
            basis=str(spec.get("basis", "")),
        )

    def reasons(self, body: InventoryBody) -> list[str]:
        found = []
        share = persistence(body)
        tested = tested_variants(body.variants)
        present = sum(1 for variant in tested if variant.get("present"))
        if share is not None and share >= self.minimum_persistence - 1e-9:
            found.append(
                f"persistent: detected in {present} of the {len(tested)} variants that test "
                "something"
            )
        use = str(body.record.get("decision_use") or "")
        if use in self.decision_uses:
            found.append(f"decision use {use}")
        return found

    def statement(self) -> str:
        share = (
            "every variant that tests something"
            if math.isclose(self.minimum_persistence, 1.0)
            else f"at least {100 * self.minimum_persistence:g} % of the variants that test something"
        )
        return (
            f"a sheet for a body detected in {share} (a cutoff that coincides with the body's "
            "level tests nothing; a detection is one shared cell, and how much of the body each "
            f"variant keeps is its stability), or whose decision use is "
            f"{' or '.join(self.decision_uses)} ({self.basis})"
        )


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
    allowing both. Only a ``separate`` body, one the other method tested over at least half of
    it and found nothing in, is scored as not chargeable or not magnetic; a body it reached in
    part (``partly_tested``) or not at all is left unobserved by that method.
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
    sheets: SheetRule,
) -> list[dict[str, Any]]:
    """Every body with its relation, rock classes, element association and posterior.

    The posterior is also scored on every geometry variant the body is present in, with the
    relation, classes and elements held, and its spread is kept beside it. ``sheet`` lists why
    the body gets a report sheet, and is empty where it gets none.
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
        for variant in tested_variants(body.variants):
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
                "sheet": sheets.reasons(body),
            }
        )
    return assessed
