"""Which cells of a DC/IP model its readings determine, as every reader of the cells applies it.

The inversion writes a section's core two electrode spacings past either end electrode, where no
electrode stood, so no reading speaks for a cell there. A cell the inversion held at a resistivity
bound or at the chargeability ceiling carries the value of a limit the inversion was given, not
one the readings asked for. A cell held at zero chargeability is kept: zero is the physical floor,
so the readings asked for as little chargeability as there can be. Every reader that takes
section cells as evidence sets the others aside (:func:`set_aside`): the drill calculation's
members (``geophysical_members.ip_section_members``), the IP target table's decision support
(``target_table``), the body inventory's zones (``inventory_sections.section_model``), and the
drill design package's sections and the model check's (``drilling.package_models.read_ip_line``).
The
rules are the inversion's own (``ip.model_support.chargeability_electrode_span``,
``member_bounds``, ``at_bound``), read from the run's record of its readings and fits.

A joint 3-D model marks the cells each of its fits held at a bound itself, each fit by its own
bounds, and every reader of its cells sets them aside by those marks (:func:`volume_set_aside`):
the drill calculation's members (``geophysical_members.ip_volume_members``), the target table's
joint-model bodies (``target_table.ip3d_targets``), the body inventory's (``body_inventory``)
and the model check's reading (``drilling.model_check.ip_volume_series``).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

import numpy as np

from mining_pipeline.core.ip.model_support import (
    BOUND_RELATIVE_TOLERANCE,
    ELECTRODE_SPAN_COLUMNS,
    MemberBounds,
    at_bound,
    chargeability_electrode_span,
    member_bounds,
)

__all__ = [
    "BOUND_RULES",
    "CHARGEABILITY_AT_BOUND",
    "OUTSIDE_SPAN",
    "RESISTIVITY_AT_BOUND",
    "RULES",
    "SectionSetAside",
    "SetAside",
    "base_bounds",
    "read_electrode_span",
    "section_set_aside",
    "set_aside",
    "volume_set_aside",
]

#: The rule that sets aside the cells outside the electrode span.
OUTSIDE_SPAN = "outside_electrode_span"
#: Each bound rule with the model field whose value it tests, which is also the name of the
#: matching :class:`~mining_pipeline.core.ip.model_support.MemberBounds` entry.
BOUND_RULES = (
    ("at_resistivity_bound", "resistivity_ohm_m"),
    ("at_chargeability_bound", "chargeability_mv_v"),
)
#: Every rule, each a key of the counts a reader records.
RULES = (OUTSIDE_SPAN, *(rule for rule, _ in BOUND_RULES))
#: The joint 3-D model's fields marking the cells its fits held at a resistivity bound and at the
#: chargeability ceiling, 1 where held (``core/ip/volume_bodies.py``). They are spelled here
#: rather than imported: the module that defines them loads the inversion as it is imported, and
#: ``core/ip/contracts.py``, where shared names otherwise live, is inside the code digest every
#: IP fit's checkpoint is keyed on, so moving them there would make every IP inversion refit from
#: the start. A test holds them equal.
RESISTIVITY_AT_BOUND = "resistivity_at_bound"
CHARGEABILITY_AT_BOUND = "chargeability_at_bound"


def read_electrode_span(model_path) -> tuple[float, float]:
    """The electrode span of the section whose model is at ``model_path``, read from only the
    electrode columns of the fitted readings written beside it (``*_Data_v01.parquet``)."""

    import pandas as pd

    readings = str(model_path).replace("_Model_v01.parquet", "_Data_v01.parquet")
    return chargeability_electrode_span(
        pd.read_parquet(readings, columns=list(ELECTRODE_SPAN_COLUMNS))
    )


def base_bounds(metadata: Mapping[str, Any]) -> MemberBounds | None:
    """The bounds a section's base model was fitted within, from its run's records of its DC and
    IP fits, or ``None`` where they record none."""

    return member_bounds({"dc_fit": metadata.get("dc"), "ip_fit": metadata.get("ip")})


@dataclass(frozen=True)
class SetAside:
    """The cells of one model of a section (its base model or one ensemble member) that each rule
    sets aside, by rule (:data:`RULES`), and whether its fits recorded the bounds the bound rules
    read. A model that records none has no cell set aside for sitting at one."""

    by_rule: Mapping[str, np.ndarray]
    bounded: bool

    @property
    def cells(self) -> np.ndarray:
        """The cells any rule sets aside."""

        return np.logical_or.reduce(list(self.by_rule.values()))

    def counts(self, admitted) -> dict[str, int]:
        """How many of the ``admitted`` cells each rule sets aside; a cell can count under
        several rules."""

        admitted = np.asarray(admitted, dtype=bool)
        return {rule: int((admitted & mask).sum()) for rule, mask in self.by_rule.items()}


def set_aside(cells, span, bounds: MemberBounds | None, suffix: str | None = None) -> SetAside:
    """The cells of one model of a section the rules set aside: those whose ``along_m`` lies
    outside the electrode ``span`` (metres along the line), and, where ``bounds`` were recorded,
    those its fits held at one. ``suffix`` names an ensemble member's fields
    (``chargeability_mv_v_<suffix>``); ``None`` reads the base model's."""

    along = np.asarray(cells["along_m"], dtype=float)
    first, last = span
    by_rule = {OUTSIDE_SPAN: ~((along >= first) & (along <= last))}
    for rule, name in BOUND_RULES:
        by_rule[rule] = (
            np.zeros(len(along), dtype=bool)
            if bounds is None
            else at_bound(
                cells[name if suffix is None else f"{name}_{suffix}"], getattr(bounds, name)
            )
        )
    return SetAside(by_rule, bounds is not None)


def volume_set_aside(fields, count: int, item: Mapping[str, Any] | None = None) -> SetAside:
    """The cells of one model of a joint 3-D DC/IP model of ``count`` cells (``fields`` its cell
    fields by name) held at a bound, by bound rule (:data:`BOUND_RULES`). The base model
    (``item`` ``None``) reads the cells its run marked (:data:`RESISTIVITY_AT_BOUND`,
    :data:`CHARGEABILITY_AT_BOUND`), each chargeability fit by its own bounds; an ensemble member
    (``item`` its record) is judged on its own fits' recorded bounds, as a section's is. A model
    that marks or records none has no cell set aside."""

    none = {rule: np.zeros(count, dtype=bool) for rule, _ in BOUND_RULES}
    if item is None:
        marked = dict(
            zip(
                (rule for rule, _ in BOUND_RULES),
                (RESISTIVITY_AT_BOUND, CHARGEABILITY_AT_BOUND),
                strict=True,
            )
        )
        if not all(name in fields for name in marked.values()):
            return SetAside(none, False)
        return SetAside(
            {rule: np.asarray(fields[name], dtype=float) > 0.5 for rule, name in marked.items()},
            True,
        )
    bounds = member_bounds(item)
    if bounds is None:
        return SetAside(none, False)
    suffix = item["member_field_suffix"]
    return SetAside(
        {
            rule: np.asarray(at_bound(fields[f"{name}_{suffix}"], getattr(bounds, name)), bool)
            for rule, name in BOUND_RULES
        },
        True,
    )


@dataclass(frozen=True)
class SectionSetAside:
    """What the rules set aside in one section: its electrode span (metres along the line), its
    base model's cells and each accepted member's, by the member's field suffix."""

    span_m: tuple[float, float]
    base: SetAside
    members: Mapping[str, SetAside]

    def record(self, admitted) -> dict[str, Any]:
        """The span and, of the ``admitted`` cells, how many each rule set aside in the base model
        and in each member, with the models whose fits recorded no bounds."""

        models = {"base": self.base, **self.members}
        return {
            "electrode_span_m": list(self.span_m),
            "bound_relative_tolerance": BOUND_RELATIVE_TOLERANCE,
            "set_aside_cells": {name: aside.counts(admitted) for name, aside in models.items()},
            "without_recorded_bounds": [
                name for name, aside in models.items() if not aside.bounded
            ],
        }


def section_set_aside(
    cells, metadata: Mapping[str, Any], span, members: Iterable[str] = ()
) -> SectionSetAside:
    """What the rules set aside in a section's base model, by the bounds its run records for its
    fits, and in each of ``members`` (accepted ensemble members' field suffixes), by its own."""

    records = {
        str(item.get("member_field_suffix")): item
        for item in (metadata.get("sensitivity_ensemble") or {}).get("members", [])
    }
    return SectionSetAside(
        (float(span[0]), float(span[1])),
        set_aside(cells, span, base_bounds(metadata)),
        {
            suffix: set_aside(cells, span, member_bounds(records.get(suffix, {})), suffix)
            for suffix in members
        },
    )
