"""Strict JSON: loading repository configuration and packaged contracts, and writing records
(facts, summaries) that hold no NaN."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import fields, is_dataclass
from pathlib import Path
from typing import Any, cast, overload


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


@overload
def finite_or_none(value: Mapping[Any, Any]) -> dict[str, Any]: ...


@overload
def finite_or_none(value: list[Any] | tuple[Any, ...]) -> list[Any]: ...


@overload
def finite_or_none(value: object) -> Any: ...


def finite_or_none(value: object) -> Any:
    """A copy of ``value`` that strict JSON can hold, for :func:`dump_json`.

    Every number that is not finite becomes None: a figure that could not be computed (the RMS
    of no crossovers, an interval the data never close) is unknown, and JSON writes an unknown
    number as null, never NaN, which browsers, QGIS and :func:`parse_json` refuse. NumPy scalars
    and arrays become Python numbers and lists, tuples lists, sets sorted lists and keys the text
    JSON writes for them, so the copy is what a reader of the file gets back; any other object
    JSON has no form for (a path, a date) is written as its text.
    """

    if value is None or isinstance(value, str | bool | int):
        return value
    if isinstance(value, float):
        return float(value) if math.isfinite(value) else None
    if isinstance(value, Mapping):
        return {_json_key(key): finite_or_none(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [finite_or_none(item) for item in value]
    if isinstance(value, set | frozenset):
        return [finite_or_none(item) for item in sorted(value, key=str)]
    # A NumPy scalar's ``tolist`` is its Python value, an array's its nested lists.
    tolist = getattr(value, "tolist", None)
    if callable(tolist):
        return finite_or_none(tolist())
    return str(value)


def _json_key(key: object) -> str:
    """A key as JSON writes it, so the copy holds what a reader of the file gets back."""

    if isinstance(key, str):
        return key
    tolist = getattr(key, "tolist", None)
    if callable(tolist):
        key = tolist()
    if key is None or isinstance(key, bool | int | float):
        return json.dumps(key)
    return str(key)


def write_json(path: Path, value: object) -> None:
    """Write ``value`` to ``path`` atomically as strict, readable JSON: :func:`dump_json` of
    :func:`finite_or_none`, so a facts or summary file never holds NaN."""

    from mining_pipeline.core.datasets.atomic import atomic_bytes

    atomic_bytes(Path(path), dump_json(finite_or_none(value)).encode("utf-8"))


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
