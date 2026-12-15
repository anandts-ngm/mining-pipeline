"""The company's processing standard: the settings every licence's processing starts from.

``config/methodology/processing_standard.json`` is tracked with the code and shipped in the
package. Its ``area`` sections lie under every licence config (``config.load_config``) and its
``operations`` sections under every operation's native specification
(:func:`standard_specification`), so the same data are processed the same way on every licence.
A document keeps what only its licence can know (paths, names, populations, outlines) and may
change a standard value only by naming its dotted path under ``standard_exceptions`` with a
reason. A changed value without one is refused, and so is an exception that names no change, so
a stale reason cannot hide a later change.

An operation's section holds the values laid under its specification (``specification``) and,
beside them, the reason for each (``basis``, by the same dotted path), which are never laid
under anything. The reasons for the ``area`` values stand in ``area_basis``, by their dotted
path under ``area``, outside the sections a config is laid over. A value without a published
source says so: its reason begins "Judgement:". The pXRF laboratory gate is read by the code
that applies it, the rules by which grids are drawn between their cell centres
(``map_display``, a specification and its basis as an operation's section) by the code that
draws them, the ``structure_declaration`` section under every licence's structure declaration
(``structures.load``), and ``pending`` holds values decided for operations that do not read them yet, laid
under nothing.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from copy import deepcopy
from functools import cache
from pathlib import Path
from typing import Any, cast

from mining_pipeline.core.methodology import methodology_resource_bytes
from mining_pipeline.strict_json import load_json

__all__ = [
    "EXCEPTIONS",
    "STANDARD_FILE",
    "STRUCTURE_DECLARATION",
    "lay_standard",
    "operation_standard",
    "processing_standard",
    "read_specification",
    "standard_specification",
    "standard_value",
]

STANDARD_FILE = "processing_standard.json"
#: The section of the rules by which grids are drawn between their cell centres.
MAP_DISPLAY = "map_display"
#: The section laid under every licence's structure declaration (``structures.load``).
STRUCTURE_DECLARATION = "structure_declaration"
#: Where a licence config, a native specification or an invocation names the standard values
#: it changes, each by its dotted path, with the reason.
EXCEPTIONS = "standard_exceptions"
#: A standard key ending so (``populations[]``) lays its values under every item of the list of
#: that name; an exception names one item by its ``id`` or position
#: (``populations[soil].maximum_repeat_position_distance_m``).
EVERY_ITEM = "[]"
#: A standard key ending so (``lineaments?``) is laid under the document's mapping of that name
#: only where the document has one, so an optional block keeps being switched on by its licence.
WHERE_PRESENT = "?"


@cache
def processing_standard() -> dict[str, Any]:
    """The processing standard as shipped with the code, its sections checked."""

    document = json.loads(methodology_resource_bytes(STANDARD_FILE))
    if not isinstance(document.get("area"), dict):
        raise ValueError(f"{STANDARD_FILE} holds no area sections")
    if not isinstance(document.get("area_basis"), dict):
        raise ValueError(f"{STANDARD_FILE}: area_basis must give the reason for each area value")
    _check_bases("area", document["area"], document["area_basis"])
    operations = document.get("operations", {})
    if not isinstance(operations, dict):
        raise ValueError(f"{STANDARD_FILE}: operations must map operation ids to sections")
    for operation, section in operations.items():
        _check_section(operation, section)
    # How grids are drawn between their cell centres, read by the code that draws them
    # (``products.between_centres``), and the rules laid under every structure declaration.
    for name in (MAP_DISPLAY, STRUCTURE_DECLARATION):
        if name in document:
            _check_section(name, document[name])
    # Values decided for an operation that does not read them yet: checked alike, laid under
    # nothing until the operation adopts them and they move to ``operations``.
    pending = document.get("pending", {})
    if not isinstance(pending, dict):
        raise ValueError(f"{STANDARD_FILE}: pending must map operation ids to sections")
    for operation, section in pending.items():
        if operation != "description":
            _check_section(operation, section)
    return document


def _check_section(operation: str, section: object) -> None:
    if not isinstance(section, dict) or set(section) != {"specification", "basis"}:
        raise ValueError(
            f"{STANDARD_FILE}: the {operation} section holds its specification and basis only"
        )
    declared = cast(dict[str, Any], section)
    values, basis = declared["specification"], declared["basis"]
    if not isinstance(values, dict) or not isinstance(basis, dict):
        raise ValueError(f"{STANDARD_FILE}: the {operation} specification and basis are mappings")
    _check_bases(operation, cast(dict[str, Any], values), cast(dict[str, Any], basis))


def _check_bases(label: str, values: Mapping[str, Any], basis: Mapping[str, Any]) -> None:
    """Every value of ``values`` has its reason in ``basis`` by its dotted path, and every
    reason names a value that is there."""

    for path, reason in basis.items():
        if not (isinstance(reason, str) and reason.strip()):
            raise ValueError(f"{STANDARD_FILE}: the basis of {label} {path} is blank")
        try:
            standard_value(values, path)
        except KeyError:
            raise ValueError(
                f"{STANDARD_FILE}: the basis of {label} names {path}, which it does not hold"
            ) from None
    # A value that is itself an explanation (``basis``, ``judging_basis``) needs none, and one
    # basis may explain a whole block (``fences``) by naming the block.
    missing = sorted(
        path
        for path in _leaf_paths(values)
        if not path.rsplit(".", 1)[-1].endswith("basis")
        and not any(path == named or path.startswith(f"{named}.") for named in basis)
    )
    if missing:
        raise ValueError(f"{STANDARD_FILE}: {label} values without a basis: {missing}")


def _leaf_paths(values: Mapping[str, Any], prefix: str = "") -> list[str]:
    """The dotted path of every value a section lays, a mapping's inner values in its place."""

    paths = []
    for key, value in values.items():
        if isinstance(value, Mapping) and value:
            paths.extend(_leaf_paths(value, f"{prefix}{key}."))
        else:
            paths.append(f"{prefix}{key}")
    return paths


def standard_value(values: Mapping[str, Any], path: str) -> Any:
    """The value at a dotted ``path`` of ``values``; a :class:`KeyError` where none lies."""

    found: Any = values
    for key in path.split("."):
        if not isinstance(found, Mapping) or key not in found:
            raise KeyError(path)
        found = found[key]
    return found


def operation_standard(operation: str) -> dict[str, Any]:
    """The values the standard lays under ``operation``'s native specification; empty for an
    operation it holds nothing for."""

    section = processing_standard().get("operations", {}).get(operation)
    return deepcopy(section["specification"]) if section else {}


def lay_standard(
    document: Mapping[str, Any], standard: Mapping[str, Any], *, label: str
) -> dict[str, Any]:
    """``document`` laid over ``standard``, mapping by mapping.

    A value the document leaves out takes the standard's, and one it restates unchanged is
    refused, so a licence holds no copy of the standard; a mapping in both is laid key by key,
    so the document adds what only it can know; a standard key ending in ``[]`` is laid under
    every item of the document's list of that name, and one ending in ``?`` under its mapping of
    that name where it has one; any other value, a list among them, is compared whole. A value that differs from the standard's is refused unless the document's
    ``standard_exceptions`` names its dotted path with a reason, and an exception naming a value
    the document does not change is refused too. The exceptions stay in the result, which
    holds every standard value and so is never laid again. ``label`` names the document in the
    refusals ("config", "specification").
    """

    exceptions = dict(document.get(EXCEPTIONS) or {})
    used: set[str] = set()
    merged = _lay(document, standard, "", exceptions, used)
    stale = sorted(set(exceptions) - used)
    if stale:
        raise ValueError(f"{EXCEPTIONS} name values the {label} does not change: {stale}")
    return merged


def _lay(
    own: Mapping[str, Any],
    standard: Mapping[str, Any],
    prefix: str,
    exceptions: Mapping[str, Any],
    used: set[str],
) -> dict[str, Any]:
    merged = dict(own)
    for key, value in standard.items():
        if key.endswith(EVERY_ITEM):
            name = key.removesuffix(EVERY_ITEM)
            if isinstance(own.get(name), list):
                merged[name] = [
                    _lay(
                        item,
                        value,
                        f"{prefix}{name}[{_item_label(item, index)}].",
                        exceptions,
                        used,
                    )
                    if isinstance(item, Mapping)
                    else item
                    for index, item in enumerate(own[name])
                ]
            continue
        if key.endswith(WHERE_PRESENT):
            name = key.removesuffix(WHERE_PRESENT)
            if isinstance(own.get(name), Mapping):
                merged[name] = _lay(own[name], value, f"{prefix}{name}.", exceptions, used)
            continue
        path = f"{prefix}{key}"
        if key not in own:
            merged[key] = deepcopy(value)
            continue
        declared = own[key]
        if isinstance(value, Mapping) and isinstance(declared, Mapping):
            merged[key] = _lay(declared, value, f"{path}.", exceptions, used)
            continue
        if declared == value:
            # A copy would hide a later change of the standard behind the licence's own value.
            raise ValueError(
                f"{path} restates the processing standard's {value!r}; leave it to the standard"
            )
        reason = exceptions.get(path)
        if not (isinstance(reason, str) and reason.strip()):
            raise ValueError(
                f"{path} is {declared!r} where the processing standard sets {value!r}; name it "
                f"under {EXCEPTIONS} with its reason or leave it to the standard"
            )
        used.add(path)
    return merged


def _item_label(item: Mapping[str, Any], index: int) -> str:
    """How an exception names one item of a list: by its ``id`` where it has one, else by its
    position from 0."""

    identity = item.get("id")
    return identity if isinstance(identity, str) and identity else str(index)


def standard_specification(operation: str, document: Mapping[str, Any]) -> dict[str, Any]:
    """An operation's native specification laid over the standard's section for it.

    Every reader of the specification's file lays it once, so the operation reads the same
    values wherever it is read from; a laid specification is passed on as it is, never laid
    again. A specification of an operation the standard holds nothing for may name no
    exception.
    """

    return lay_standard(document, operation_standard(operation), label="specification")


def read_specification(path: Path, operation: str) -> dict[str, Any]:
    """The native specification at ``path`` (a JSON object), laid over ``operation``'s section
    of the standard."""

    document = load_json(Path(path))
    if not isinstance(document, dict):
        raise ValueError(f"{Path(path).name} is not a JSON object")
    return standard_specification(operation, cast(dict[str, Any], document))
