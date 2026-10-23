"""Strict JSON loading for repository configuration and packaged contracts."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import fields, is_dataclass
from pathlib import Path
from typing import Any, cast


class StrictJSONError(ValueError):
    """JSON is malformed, contains duplicate keys, or uses non-finite numbers."""


def parse_json(text: str | bytes, *, label: str = "JSON") -> object:
    """Parse standards-compliant JSON while rejecting ambiguous object keys."""

    def unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise StrictJSONError(f"{label} contains duplicate key {key!r}")
            result[key] = value
        return result

    def reject_constant(value: str) -> object:
        raise StrictJSONError(f"{label} contains non-finite number {value}")

    try:
        return json.loads(
            text,
            object_pairs_hook=unique_object,
            parse_constant=reject_constant,
        )
    except UnicodeError as exc:
        raise StrictJSONError(f"{label} is not valid UTF-8") from exc
    except json.JSONDecodeError as exc:
        raise StrictJSONError(f"{label} is invalid: {exc}") from exc


def load_json(path: Path, *, label: str = "JSON") -> object:
    """Read and strictly parse one UTF-8 JSON file."""

    try:
        payload = path.read_bytes()
    except OSError as exc:
        raise StrictJSONError(f"cannot read {label} {path}: {exc}") from exc
    return parse_json(payload, label=f"{label} {path}")


def dump_json(value: object) -> str:
    """Render deterministic, readable repository JSON."""

    return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def finite_or_none(value: object) -> object:
    """A copy for :func:`dump_json` in which every non-finite number is None.

    A figure that could not be computed (the RMS of no crossovers, an interval the data never
    close) is unknown, and JSON writes an unknown number as null, not NaN.
    """

    if isinstance(value, Mapping):
        return {key: finite_or_none(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [finite_or_none(item) for item in value]
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    return value


#: Returned by :func:`json_facts` for a value with no JSON representation, so a caller can
#: substitute its own summary instead of serialising something misleading.
JSON_UNSUPPORTED = object()

#: Tables are summarised rather than copied whole; the full table stays in its own artifact.
_FACT_TABLE_ROWS = 200


def json_facts(value: object) -> object:
    """Convert a domain result into values that strict JSON can record.

    A missing measurement is recorded as ``null`` rather than NaN, because the manifests are
    written with ``allow_nan=False`` and one NaN would otherwise stop a run after its phase is
    sealed. Members without a JSON form are dropped; a top-level value without one returns
    :data:`JSON_UNSUPPORTED`.
    """

    if value is None or isinstance(value, str | bool | int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Path):
        return str(value)
    if is_dataclass(value) and not isinstance(value, type):
        value = {field.name: getattr(value, field.name) for field in fields(value)}
    if isinstance(value, Mapping):
        return {
            str(key): item
            for key, source in value.items()
            if (item := json_facts(source)) is not JSON_UNSUPPORTED
        }
    if isinstance(value, list | tuple | set | frozenset):
        items = sorted(value, key=str) if isinstance(value, set | frozenset) else value
        return [item for source in items if (item := json_facts(source)) is not JSON_UNSUPPORTED]
    if hasattr(value, "columns") and hasattr(value, "__len__") and hasattr(value, "head"):
        table = cast(Any, value)
        return {
            "total_rows": len(table),
            "omitted_rows": max(0, len(table) - _FACT_TABLE_ROWS),
            "columns": [str(column) for column in table.columns],
            "rows": json_facts(table.head(_FACT_TABLE_ROWS).to_dict("records")),
        }
    if hasattr(value, "item"):
        try:
            return json_facts(cast(Any, value).item())
        except TypeError, ValueError:
            pass
    return JSON_UNSUPPORTED
