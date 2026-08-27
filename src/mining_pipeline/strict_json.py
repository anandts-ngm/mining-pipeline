"""Strict JSON loading for repository configuration and packaged contracts."""

from __future__ import annotations

import json
from pathlib import Path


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
