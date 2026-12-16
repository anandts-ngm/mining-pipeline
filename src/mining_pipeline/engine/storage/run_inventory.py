"""The runs on disk: where their runs roots are, how a series of runs is numbered, which succeeded.

A run folder is ``<runs root>/<run id>/`` holding ``run_manifest.json`` beside ``phases/``. A
delivery's ``provenance`` folder holds copies laid out the same way, so a folder counts as a runs
root only by what a run leaves in its runs root and nowhere else: the execution lock or the input
hash cache. A runs root of the standard layouts is also recognised by its name, ``runs``, when it
holds a run folder.

A series of runs is a stem and its numbered reruns ``<stem>-r1``, ``<stem>-r2``, ...
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from mining_pipeline.core.datasets import paths
from mining_pipeline.core.datasets.paths import comparison_key
from mining_pipeline.core.datasets.run_records import RunStorageError, validate_run_id
from mining_pipeline.engine.input_snapshot import InputSnapshotEntry
from mining_pipeline.engine.storage.run_manifest import RunManifest, load_run_manifest
from mining_pipeline.engine.storage.run_storage import (
    EXECUTION_LOCK_NAME,
    INPUT_HASH_CACHE_NAME,
    RunLayout,
)

MANIFEST_NAME = "run_manifest.json"


@dataclass(frozen=True, order=True)
class RunFolder:
    """One run: its runs root and run id."""

    runs_root: Path
    run_id: str

    @property
    def path(self) -> Path:
        return self.runs_root / self.run_id

    @property
    def layout(self) -> RunLayout:
        return RunLayout(self.runs_root, self.run_id)


def is_run_folder(path: Path) -> bool:
    try:
        validate_run_id(path.name)
    except RunStorageError:
        return False
    access = paths.accessible_path(path, resolve=False)
    return (access / MANIFEST_NAME).is_file() and (access / "phases").is_dir()


def run_holding(path: Path) -> RunFolder | None:
    """The run whose folder holds ``path``: the run folder itself or a path under its ``phases``.

    A run of any work root is laid out the same way, ``<runs root>/<run id>/run_manifest.json``
    beside ``phases/``, so the run is found from the path alone. A path elsewhere in a folder that
    carries a manifest (a copied delivery, say) names no run.
    """

    path = Path(os.path.abspath(path))
    for folder in (path, *path.parents):
        if not (folder / MANIFEST_NAME).is_file():
            continue
        inside = path.relative_to(folder).parts
        try:
            validate_run_id(folder.name)
        except ValueError, RunStorageError:
            return None
        if not (folder / "phases").is_dir() or (inside and inside[0] != "phases"):
            return None
        return RunFolder(folder.parent, folder.name)
    return None


def runs_read_by_path(entries: Iterable[InputSnapshotEntry]) -> list[RunLayout]:
    """The runs, in any runs root, holding a file an input snapshot lists (``run_holding``).

    Only a folder that is a runs root (``is_runs_root``) holds runs, so a delivery's copied run
    records, laid out like runs, are not taken for runs.
    """

    return [layout for layout, _ in phases_read_by_path(entries)]


def phases_read_by_path(
    entries: Iterable[InputSnapshotEntry],
) -> list[tuple[RunLayout, frozenset[str]]]:
    """Each run ``runs_read_by_path`` finds, with the ids of the sealed phases whose files the
    snapshot lists."""

    by_folder: dict[str, RunLayout | None] = {}
    found: dict[str, tuple[RunLayout, set[str]]] = {}
    for entry in entries:
        text = entry.resolved_path or entry.configured_path
        if not text or comparison_key(text) is None:
            continue
        folder = os.path.dirname(os.path.abspath(text))
        key = cast(str, comparison_key(folder))
        if key not in by_folder:
            run = run_holding(Path(text))
            by_folder[key] = run.layout if run is not None and is_runs_root(run.runs_root) else None
        bound = by_folder[key]
        if bound is None:
            continue
        _, phases = found.setdefault(cast(str, comparison_key(str(bound.run_dir))), (bound, set()))
        inside = Path(os.path.abspath(text)).relative_to(os.path.abspath(bound.run_dir)).parts
        if len(inside) > 2 and inside[0] == "phases":
            phases.add(inside[1])
    return [(layout, frozenset(phases)) for layout, phases in found.values()]


def _child_folders(folder: Path, problems: list[str] | None = None) -> list[Path]:
    """The folders directly in ``folder``, without following links or junctions. A folder that
    cannot be read has none; where ``problems`` is given that is said there
    (``paths.folder_entries``)."""

    try:
        entries = paths.folder_entries(folder, problems)
    except PermissionError:
        return []
    return [
        folder / entry.name
        for entry in entries
        if entry.is_dir(follow_symlinks=False) and not entry.is_junction()
    ]


def _undecided(folder: Path) -> str:
    """Why it cannot be told whether ``folder`` is a run folder; "" when it can."""

    access = paths.accessible_path(folder, resolve=False)
    for name in (MANIFEST_NAME, "phases"):
        try:
            os.stat(access / name)
        except FileNotFoundError, NotADirectoryError:
            continue
        except OSError as exc:
            return f"{folder / name} cannot be read ({type(exc).__name__}: {exc})"
    return ""


def is_runs_root(folder: Path) -> bool:
    access = paths.accessible_path(folder, resolve=False)
    if (access / EXECUTION_LOCK_NAME).is_file() or (access / INPUT_HASH_CACHE_NAME).is_file():
        return True
    return folder.name == "runs" and any(is_run_folder(child) for child in _child_folders(folder))


def folders_under(root: Path, problems: list[str] | None = None) -> Iterator[tuple[Path, bool]]:
    """Each folder at or below ``root`` and whether it is a runs root; a runs root is not entered,
    nor is any link. A folder that cannot be listed is said in ``problems`` where given."""

    pending = [Path(os.path.abspath(root))]
    while pending:
        folder = pending.pop()
        runs_root = is_runs_root(folder)
        yield folder, runs_root
        if not runs_root:
            pending.extend(_child_folders(folder, problems))


def find_runs_roots(root: Path) -> list[Path]:
    """Every runs root at or below ``root``. Run folders are not entered and links not followed."""

    return sorted(folder for folder, runs_root in folders_under(root) if runs_root)


def runs_in(runs_root: Path, problems: list[str] | None = None) -> list[RunFolder]:
    """The run folders of a runs root, by run id.

    Where ``problems`` is given, a runs root that cannot be listed, and a folder in it whose
    manifest or ``phases`` cannot be read (so that whether it is a run is unknown), are said there.
    """

    root = Path(os.path.abspath(runs_root))
    found = []
    for child in _child_folders(root, problems):
        if is_run_folder(child):
            found.append(RunFolder(root, child.name))
        elif problems is not None and (reason := _undecided(child)):
            problems.append(reason)
    return found


def other_folders(runs_root: Path) -> list[Path]:
    """Folders of a runs root that are no run folder, such as a run that failed to start."""

    return [child for child in _child_folders(Path(runs_root)) if not is_run_folder(child)]


def series_number(run_id: str, stem: str) -> int | None:
    """The rerun number of ``run_id`` in the series of ``stem``; None outside the series."""

    match = re.fullmatch(re.escape(stem) + r"-r([0-9]+)", run_id)
    return int(match.group(1)) if match else None


def next_run_id(runs_root: Path, stem: str) -> str:
    """The first run id of the series not yet taken in the runs root: one past the highest."""

    try:
        names = os.listdir(paths.windows_long_path(Path(runs_root), resolve=False))
    except FileNotFoundError:
        names = []
    taken = [number for name in names if (number := series_number(name, stem)) is not None]
    return validate_run_id(f"{stem}-r{max(taken, default=0) + 1}")


def succeeded(manifest: RunManifest) -> bool:
    """Whether a run finished, sealed every phase it ran and recorded no error."""

    return (
        bool(manifest.finished_at)
        and not manifest.error
        and not manifest.dry_run
        and bool(manifest.phases)
        and all(phase.status == "ok" for phase in manifest.phases)
    )


def read_manifest(run: RunFolder) -> RunManifest | None:
    """The run's manifest, read without hashing its seals; None if it cannot be read."""

    try:
        return load_run_manifest(run.layout, verify=False)
    except RunStorageError, OSError, ValueError:
        return None


def run_succeeded(runs_root: Path, run_id: str) -> bool:
    manifest = read_manifest(RunFolder(Path(runs_root), run_id))
    return manifest is not None and succeeded(manifest)


def latest_successful_run(runs_root: Path, stem: str) -> str | None:
    """The highest-numbered run of the series that succeeded; None if none did."""

    numbered = [
        (number, run.run_id)
        for run in runs_in(runs_root)
        if (number := series_number(run.run_id, stem)) is not None
    ]
    for _number, run_id in sorted(numbered, reverse=True):
        if run_succeeded(runs_root, run_id):
            return run_id
    return None
