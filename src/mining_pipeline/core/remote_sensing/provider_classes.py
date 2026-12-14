"""A provider's class legend, read one way by the screening rules, the mosaics and the drawings.

EMIT L2B lists the spectral library records it matched as parallel ``index``, ``name`` and
``group`` arrays; other categorical products carry a ``code_labels`` mapping. A code the legend
does not list names no provider class: EMIT writes 0 where it fitted no feature of the group, a
retrieval that found nothing, which is never a mineral identification. A library record of the
other group is not a class of this product either: EMIT's two groups are fitted separately.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ProviderClass:
    code: int
    name: str
    #: The provider's group of the record (EMIT L2B: 1 or 2); None where the legend has none.
    group: int | None = None


def _code(value: object) -> int:
    number = float(str(value))
    if number != int(number):
        raise ValueError(f"a provider class code must be an integer, not {value!r}")
    return int(number)


def provider_classes(legend: Any) -> dict[int, ProviderClass]:
    """The classes a legend lists by code; empty where the contract holds no legend."""

    if not isinstance(legend, dict):
        return {}
    index: Any = legend.get("index")
    names: Any = legend.get("name")
    if isinstance(index, list) and isinstance(names, list):
        groups: Any = legend.get("group")
        if len(index) != len(names) or (
            groups is not None and (not isinstance(groups, list) or len(groups) != len(index))
        ):
            raise ValueError("a provider class legend lists its codes, names and groups unevenly")
        codes = [_code(value) for value in index]
        return {
            code: ProviderClass(
                code=code, name=str(names[i]), group=None if groups is None else int(groups[i])
            )
            for i, code in enumerate(codes)
        }
    labels = legend.get("code_labels")
    if isinstance(labels, dict):
        return {
            _code(code): ProviderClass(code=_code(code), name=str(label))
            for code, label in labels.items()
        }
    return {}


def product_group(parameters: dict) -> int | None:
    """The provider group a class product holds: recorded with its legend, or read from the
    provider's dataset name (``group_1_mineral_id``) for products written before it was."""

    legend = parameters.get("class_legend")
    if isinstance(legend, dict) and isinstance(legend.get("product_group"), int):
        return legend["product_group"]
    match = re.search(r"group_(\d+)_mineral_id", str(parameters.get("dataset") or ""))
    return int(match.group(1)) if match else None


def require_classes(codes, parameters: dict) -> tuple[ProviderClass, ...]:
    """The provider classes ``codes`` name in a class product, refusing a code that names none."""

    classes = provider_classes(parameters.get("class_legend"))
    if not classes:
        raise ValueError("mineral identifiers cannot be screened without their provider taxonomy")
    group = product_group(parameters)
    named = []
    for value in codes:
        if value != int(value):
            raise ValueError("mineral identifiers require explicit integer provider codes")
        found = classes.get(int(value))
        if found is None:
            raise ValueError(
                f"code {int(value)} is not a class of the provider's legend: it names no mineral "
                "identification (EMIT writes 0 where it fitted no feature of the group)"
            )
        if found.group is not None and found.group != group:
            raise ValueError(
                f"code {found.code} ({found.name}) is a class of group {found.group} of the "
                f"provider's legend, not of the product's group "
                f"{'unknown' if group is None else group}"
            )
        named.append(found)
    return tuple(named)
