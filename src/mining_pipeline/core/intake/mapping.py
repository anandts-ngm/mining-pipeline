"""The declared mapping of one raw-data pull: where a source tree's files go and what is taken.

Everything that belongs to one licence or one delivery (folder names, the archive layout, which
contractor folders hold raw dumps and which hold compilations) lives in this file, not in code.
Paths are written with forward slashes relative to the source root or the archive root.
"""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path, PurePosixPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from mining_pipeline.strict_json import load_json


def portable(value: str) -> PurePosixPath:
    """A relative path as the mapping compares it: NFC text, forward slashes, no ``..``."""

    text = unicodedata.normalize("NFC", str(value)).replace("\\", "/").strip("/")
    path = PurePosixPath(text) if text else PurePosixPath()
    if path.is_absolute() or ".." in path.parts or re.match(r"^[A-Za-z]:", text):
        raise ValueError(f"{value!r} must be a relative path below its root")
    return path


def as_text(path: PurePosixPath) -> str:
    """A relative path as written in the mapping and manifests; the root itself is empty."""

    return "/".join(path.parts)


def _key(path: PurePosixPath) -> tuple[str, ...]:
    return tuple(part.casefold() for part in path.parts)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Disposition(_Strict):
    """What happens to a file: taken into the archive or excluded, with the reason recorded."""

    take: bool
    #: The class written to the manifest: raw, processed, not-data, ambiguous, reference...
    classification: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    #: Hash an excluded file too, so the manifest says whether the archive already holds it.
    hash: bool = False


class Rule(Disposition):
    """A disposition for every source path that one of ``match`` (glob patterns) matches.

    Patterns are compared case-insensitively with the whole source-relative path; ``**``
    spans any number of folders.
    """

    match: tuple[str, ...] = Field(min_length=1)

    @field_validator("match", mode="before")
    @classmethod
    def _one_or_many(cls, value: object) -> object:
        return (value,) if isinstance(value, str) else value

    def matches(self, path: PurePosixPath) -> bool:
        return any(
            path.full_match(unicodedata.normalize("NFC", pattern), case_sensitive=False)
            for pattern in self.match
        )


class Route(_Strict):
    """Files below ``source`` go below ``destination`` with the rest of their path unchanged.

    A route marked ``archive_copies`` names a folder of superseded or archived copies (a Drive
    ``99. Archive``): its files are inventoried and compared with the live files, never taken.
    """

    source: str = ""
    destination: str | None = None
    archive_copies: bool = False

    @field_validator("source", "destination")
    @classmethod
    def _relative(cls, value: str | None) -> str | None:
        return None if value is None else as_text(portable(value))

    @model_validator(mode="after")
    def _one_purpose(self) -> Route:
        if self.archive_copies == (self.destination is not None):
            raise ValueError(
                "a route either names a destination or marks archive copies, not both or neither"
            )
        return self

    @property
    def source_path(self) -> PurePosixPath:
        return portable(self.source)


class Source(_Strict):
    #: The source tree's root folder; the command line may name another.
    root: Path | None = None
    #: Drive id of the root folder, from which every file's Drive id is resolved.
    drive_folder_id: str | None = None
    #: Written before every source-relative path in the manifest's Drive path column.
    drive_path: str = ""


class Archive(_Strict):
    #: The archive folder the routes' destinations are relative to.
    root: Path
    #: A wider folder searched for files already held; the archive root when not given.
    held_root: Path | None = None
    #: Archive-relative folder the pull manifest is written into.
    manifest_folder: str = ""

    @field_validator("manifest_folder")
    @classmethod
    def _relative(cls, value: str) -> str:
        return as_text(portable(value))

    @property
    def search_root(self) -> Path:
        return self.held_root or self.root


class IntakeMapping(_Strict):
    format_version: Literal["1.0.0"]
    #: Names the manifest, e.g. PULL_MANIFEST_2026-11-04_<label>.csv.
    label: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
    source: Source = Source()
    archive: Archive
    #: What a taken file whose destination already holds other bytes (and whose own bytes the
    #: archive holds nowhere) does: "stop" the pull, or be filed beside it as a "dated-version",
    #: "<name> (<date>)<suffix>", where a source keeps revising files under one name.
    changed_files: Literal["stop", "dated-version"] = "stop"
    #: Regular expressions on folder names (case-insensitive): such folders are listed, never
    #: entered, e.g. "restricted" or "personal data".
    skip_folders: tuple[str, ...] = ()
    routes: tuple[Route, ...] = Field(min_length=1)
    rules: tuple[Rule, ...] = ()
    #: The disposition of a file no rule matches.
    default: Disposition = Disposition(
        take=False, classification="unclassified", reason="no declared rule matches; review"
    )

    @field_validator("skip_folders")
    @classmethod
    def _patterns(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for pattern in value:
            re.compile(pattern)
        return value

    @model_validator(mode="after")
    def _distinct_routes(self) -> IntakeMapping:
        sources = [_key(route.source_path) for route in self.routes]
        if len(set(sources)) != len(sources):
            raise ValueError("two routes start from the same source folder")
        return self

    def skips(self, folder_name: str) -> str | None:
        """The skip pattern a folder name matches, if any."""

        for pattern in self.skip_folders:
            if re.search(pattern, unicodedata.normalize("NFC", folder_name), re.IGNORECASE):
                return pattern
        return None

    def route(self, path: PurePosixPath) -> Route | None:
        """The route with the longest source folder that holds ``path``."""

        key = _key(path)
        found = [
            route
            for route in self.routes
            if key[: len(_key(route.source_path))] == _key(route.source_path)
        ]
        if not found:
            return None
        return max(found, key=lambda route: len(route.source_path.parts))

    def destination(self, path: PurePosixPath, route: Route) -> PurePosixPath:
        assert route.destination is not None
        rest = path.parts[len(route.source_path.parts) :]
        return portable(route.destination).joinpath(*rest)

    def disposition(self, path: PurePosixPath) -> Disposition:
        """The first rule that matches, else the default."""

        return next((rule for rule in self.rules if rule.matches(path)), self.default)


def load_mapping(path: Path) -> IntakeMapping:
    """Read a mapping file, refusing duplicate keys, unknown keys and malformed paths."""

    return IntakeMapping.model_validate(load_json(Path(path), label=f"intake mapping {path}"))
