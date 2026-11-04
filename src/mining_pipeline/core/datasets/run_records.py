"""Immutable predecessor identities and portable run identifiers."""

from __future__ import annotations

import re

from pydantic import field_validator

from mining_pipeline.core.datasets.sealed_records import Sha256, StrictRecord

_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

#: Every phase id a sealed run may record, in workflow order. It includes the ids of phases that
#: have since been removed from the registry (00, 01, 03, 04, 05, 08, 10 and 99), so the runs that
#: recorded them stay readable.
RECORDED_PHASE_IDS: tuple[str, ...] = (*(f"{value:02d}" for value in range(12)), "99")


class RunStorageError(RuntimeError):
    """Raised when run-local storage cannot be used without ambiguity or mutation."""


class SourcePhaseBinding(StrictRecord):
    """Stable identity of one sealed predecessor phase consumed by another run."""

    phase_id: str
    source_run_id: str
    source_manifest_sha256: Sha256
    source_phase_sha256: Sha256

    @field_validator("phase_id")
    @classmethod
    def _valid_phase_id(cls, value: str) -> str:
        _validate_phase_id(value)
        return value

    @field_validator("source_run_id")
    @classmethod
    def _valid_source_run_id(cls, value: str) -> str:
        return validate_run_id(value)


def validate_run_id(value: str) -> str:
    stem = value.split(".", 1)[0].upper() if value else ""
    reserved = stem in {"CON", "PRN", "AUX", "NUL"} or (
        re.fullmatch(r"(?:COM|LPT)[1-9]", stem) is not None
    )
    if (
        not value
        or len(value) > 96
        or value in {".", ".."}
        or value.endswith(".")
        or reserved
        or _RUN_ID_RE.fullmatch(value) is None
    ):
        raise RunStorageError("run ID must be one safe portable path component")
    return value


def _validate_phase_id(value: str) -> None:
    if value not in RECORDED_PHASE_IDS:
        raise RunStorageError(f"invalid phase ID: {value}")
