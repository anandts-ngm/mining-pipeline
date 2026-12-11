"""Canonical serialization and SHA-256 helpers for deterministic pipeline identities."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import Enum
from pathlib import Path, PosixPath, PurePosixPath, PureWindowsPath, WindowsPath
from typing import cast

from pydantic import BaseModel

from mining_pipeline.core.datasets import paths


class CanonicalizationError(ValueError):
    """Raised when a value cannot be represented canonically and unambiguously."""


class NaiveDatetimeError(CanonicalizationError):
    """Raised when canonicalization receives a datetime without a UTC offset."""


CanonicalNode = object


def canonical_json_bytes(value: object) -> bytes:
    """Return one unambiguous UTF-8 representation for every supported value."""

    return _node_bytes(_canonical_node(value, set()))


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def sha256_value(value: object) -> str:
    return sha256_bytes(canonical_json_bytes(value))


def sha256_json(value: object) -> str:
    """Hash compact, key-sorted JSON; run manifests and execution identities record this form."""

    return sha256_bytes(json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8"))


def sha256_file(path: Path) -> str:
    """Hash a file in 1 MiB chunks without loading it all, past ``MAX_PATH`` on Windows."""

    return sha256_and_size(path)[0]


def sha256_and_size(path: Path, *, resolve: bool = True) -> tuple[str, int]:
    """A file's SHA-256 and its size in bytes, both from one read of it, past ``MAX_PATH`` on
    Windows. ``resolve=False`` opens the path as spelt, without first following the links in it
    (``paths.windows_long_path``)."""

    digest = hashlib.sha256()
    size = 0
    with paths.accessible_path(Path(path), resolve=resolve).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def _canonical_node(value: object, active: set[int]) -> CanonicalNode:
    if isinstance(value, Enum):
        member_name = object.__getattribute__(value, "_name_")
        declared = type(value).__members__.get(member_name)
        if declared is not value:
            raise CanonicalizationError("Enum value is not a declared member")
        return _canonical_node(object.__getattribute__(value, "_value_"), active)
    if value is None:
        return ["null"]
    if type(value) is bool:
        return ["bool", value]
    if type(value) is str:
        return ["str", value]
    if type(value) is int:
        return ["int", str(value)]
    if type(value) is Decimal:
        if not value.is_finite():
            raise CanonicalizationError("Decimal values must be finite")
        return ["decimal", _normalise_decimal(value)]
    if type(value) is float:
        if not math.isfinite(value):
            raise CanonicalizationError("float values must be finite")
        normalised = 0.0 if value == 0.0 else value
        return ["float", repr(normalised)]
    if type(value) is datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise NaiveDatetimeError("datetime values must be timezone-aware")
        try:
            utc_value = value.astimezone(UTC)
        except (OverflowError, ValueError) as exc:
            raise CanonicalizationError("datetime cannot be represented in UTC") from exc
        return ["datetime", utc_value.isoformat().replace("+00:00", "Z")]
    if type(value) is date:
        return ["date", value.isoformat()]
    if type(value) in {PurePosixPath, PureWindowsPath, PosixPath, WindowsPath}:
        return ["path", cast(PurePosixPath, value).as_posix()]
    if isinstance(value, BaseModel):
        with _active_container(value, active):
            fields = {
                name: object.__getattribute__(value, name) for name in type(value).model_fields
            }
            return _canonical_mapping(fields, active)
    if type(value) is dict:
        with _active_container(value, active):
            return _canonical_mapping(cast(Mapping[str, object], value), active)
    if type(value) is tuple:
        with _active_container(value, active):
            return ["tuple", [_canonical_node(item, active) for item in value]]
    if type(value) is list:
        with _active_container(value, active):
            return ["list", [_canonical_node(item, active) for item in value]]
    if type(value) in {set, frozenset}:
        with _active_container(value, active):
            members = [_canonical_node(item, active) for item in cast(Iterable[object], value)]
            members.sort(key=_node_bytes)
            encodings = tuple(_node_bytes(member) for member in members)
            if len(set(encodings)) != len(encodings):
                raise CanonicalizationError("set contains duplicate canonical members")
            return ["set", members]
    raise CanonicalizationError(f"unsupported canonical value type: {type(value).__name__}")


class _active_container:
    def __init__(self, value: object, active: set[int]) -> None:
        self._identity = id(value)
        self._active = active

    def __enter__(self) -> None:
        if self._identity in self._active:
            raise CanonicalizationError("canonical value contains a reference cycle")
        self._active.add(self._identity)

    def __exit__(self, *_args: object) -> None:
        self._active.remove(self._identity)


def _canonical_mapping(value: Mapping[str, object], active: set[int]) -> CanonicalNode:
    entries: list[list[object]] = []
    seen: set[str] = set()
    for key, item in value.items():
        if type(key) is not str:
            raise CanonicalizationError(
                f"mapping keys must be strings, received {type(key).__name__}"
            )
        if key in seen:
            raise CanonicalizationError(f"duplicate mapping key: {key}")
        seen.add(key)
        entries.append([key, _canonical_node(item, active)])
    entries.sort(key=_mapping_entry_key)
    return ["mapping", entries]


def _mapping_entry_key(entry: list[object]) -> str:
    key = entry[0]
    if type(key) is not str:
        raise CanonicalizationError("canonical mapping entry key is not a string")
    return key


def _normalise_decimal(value: Decimal) -> str:
    sign, raw_digits, exponent = value.as_tuple()
    if not isinstance(exponent, int):
        raise CanonicalizationError("Decimal values must be finite")
    digits = list(raw_digits)
    if not digits or not any(digits):
        return "0"
    while digits and digits[-1] == 0:
        digits.pop()
        exponent += 1
    coefficient = "".join(chr(ord("0") + digit) for digit in digits)
    prefix = "-" if sign else ""
    return f"{prefix}{coefficient}e{exponent}"


def _node_bytes(node: object) -> bytes:
    return json.dumps(
        node,
        sort_keys=False,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
