"""The scientific folder of a finished run that an operation reads, checked as that operation's,
and the id of the run that holds a folder."""

from __future__ import annotations

import json
import os
from pathlib import Path

__all__ = ["recorded_run_id", "run_folder", "run_identity"]

#: The record a sealed run keeps at its folder's root, beside ``phases/``.
MANIFEST = "run_manifest.json"


def run_folder(folder: Path, operation: str, marker: str) -> tuple[Path, str]:
    """``folder``, the scientific folder of a finished ``operation`` run, and the run's id
    (:func:`run_identity`).

    The folder must hold ``marker``; an ``Operation_Facts.json`` beside it must name the
    operation.
    """

    folder = Path(folder)
    facts = folder / "Operation_Facts.json"
    if facts.is_file():
        found = json.loads(facts.read_text(encoding="utf-8")).get("operation")
        if found != operation:
            raise ValueError(f"{folder} is a {found} run, not a {operation} run")
    if not (folder / marker).is_file():
        raise ValueError(f"{folder} is not a {operation} run: no {marker}")
    return folder, run_identity(folder)


def recorded_run_id(path: Path) -> str | None:
    """The id of the sealed run whose folder is ``path`` or holds it in its ``phases``, as the
    run's own manifest records it; ``None`` for a path in no run.

    The run is the nearest folder at or above ``path`` that holds a run manifest, so neither a
    work root nested in another run's folder, nor a runs root of another name or capitalisation,
    nor a second work root changes which run it is (audit REL-07: the first folder named
    ``runs`` once named a nested work root's parent). The manifest's id must be its folder's
    name, compared as the file system compares names: a run folder copied or renamed under
    another id has no verified identity and is refused rather than named by either id.
    """

    from mining_pipeline.core.datasets.run_records import RunStorageError, validate_run_id

    path = Path(os.path.abspath(path))
    for folder in (path, *path.parents):
        manifest = folder / MANIFEST
        if not manifest.is_file():
            continue
        inside = path.relative_to(folder).parts
        if inside and inside[0].casefold() != "phases":
            return None
        try:
            recorded = json.loads(manifest.read_text(encoding="utf-8")).get("run_id")
            validate_run_id(recorded)
        except (OSError, ValueError, AttributeError, TypeError, RunStorageError) as exc:
            raise ValueError(
                f"the run manifest {manifest} cannot be read, so the run's identity cannot be "
                "verified"
            ) from exc
        if os.path.normcase(recorded) != os.path.normcase(folder.name):
            raise ValueError(
                f"the run folder {folder} holds the manifest of run {recorded}: a run copied or "
                "renamed under another id has no verified identity"
            )
        return recorded
    return None


def run_identity(path: Path, *, otherwise: str | None = None) -> str:
    """The id of the run holding ``path`` (:func:`recorded_run_id`).

    A path in no sealed run (a calculation written outside the run store, as tests and scratch
    work write them) has no recorded identity and is named as the run layout names it: the
    folder above its nearest ``phases`` folder, or below its nearest runs root, whatever their
    capitalisation; else ``otherwise`` or, without it, its own name. The release check admits
    only sealed runs (``engine/chain/release_set``), so no such name reaches a field release.
    """

    recorded = recorded_run_id(path)
    if recorded is not None:
        return recorded
    parts = Path(path).parts
    for index in range(len(parts) - 1, 0, -1):
        if parts[index].casefold() == "phases":
            return parts[index - 1]
        if parts[index - 1].casefold() == "runs":
            return parts[index]
    return Path(path).name if otherwise is None else otherwise
