"""Prune superseded runs under work roots: keep what is wanted and all it reads, delete the rest.

The runs to keep start from those named (by run id or folder), the latest successful run of each
step of the given chains and of each chain still running, the runs a chain has made while its
chain file exists (the owner's decision of 15 December 2026: a finished chain's runs stay, recorded
or not, until its chain file is removed, which releases them), the runs the scanned
configurations, invocations, deliverables registers and run graphs name, and any run whose lock is
held by a running process. Every run a kept run read is kept in turn, followed
through its manifest (the predecessors it recorded, the run folders its operation recorded and the
files its input snapshot bound) and the ``Operation_*.json`` records of its sealed phases, to any
depth and across work roots: a path inside a run folder of any work root leads to that run, and
its runs root is then read too. A run is also kept while a run that will remain reads it or a
consumer that is not to be deleted left a note in it (``run_manifest.record_consumer``).

Who may read a run is found from every run the plan knows: those under the roots, those under the
reader roots (the folders that may hold a run reading one under the roots, the configured work
root among them), and those of every runs root a record, a run's records or a consumer note
reaches. A run made before readers left notes, which read a file of another run by its path alone,
is found only this way, by its own records, so the reader roots must hold every runs root the
plan comes to know: a runs root outside the roots and the reader roots shows that a reader could
lie where the plan does not look, and blocks.

Pruning fails closed. The files it reads to decide what to keep, its protection records, must
each be readable, valid JSON, a JSON object and of a size a record can have; every deliverables
register and run graph must be well formed and name only run folders that exist; each licence a
licence-level area configuration declares (``areas/<licence>.json``) must have its register read
and valid, which a register left out of the scan therefore fails, and a register listing no
deliverables must say why (``none_delivered``), since an emptied register would otherwise read as
a licence that delivered nothing; each run graph must be of a declared licence; every chain state
must be readable, name its chain file and record each step's run with its runs root; and a running
chain's chain file, and a finished chain's where it exists, must be readable. Every folder the
plan lists (the roots, the reader roots, each runs root, each run's phases and consumer notes, the
chain logs and the configurations scanned) must be listable, and every known run's manifest and
operation records readable, since a run whose reads cannot be traced may be a reader that remains.
Otherwise the plan lists what blocks it and nothing may be deleted. A plan is bound to the SHA-256
of every record it read. Deleting first makes the plan again from the same request and refuses
everything unless the records, the blockers and the runs to delete are unchanged; before each
deletion it checks the records, the running chains, the folders it could list and every known
run's manifest and consumer notes again, and any change stops the deletions.

Runs are deleted readers first, each logged with its size, and removed without following links:
a symbolic link or junction inside a run folder is removed itself, never entered
(``paths.remove_tree``). Only run folders are ever deleted; runs roots, locks, caches, raw inputs
and code snapshots stay. Each run's sealed files are compared with its seal by presence and size,
and a run that is incomplete is reported, never repaired.
"""

from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from pydantic import ValidationError

from mining_pipeline.config import ProjectMeta
from mining_pipeline.core.datasets import paths
from mining_pipeline.core.datasets.run_artifacts import RunOutputArtifact, has_symlink_component
from mining_pipeline.core.datasets.run_records import RunStorageError
from mining_pipeline.engine.chain.chain_file import (
    CHAIN_SPEC_SUFFIX,
    Chain,
    ChainFile,
    load_chain,
    pending_recordings,
)
from mining_pipeline.engine.chain.code import locate_code
from mining_pipeline.engine.chain.run_graph import GRAPH_FORMAT, RunGraph
from mining_pipeline.engine.storage.run_inventory import (
    MANIFEST_NAME,
    RunFolder,
    folders_under,
    is_run_folder,
    is_runs_root,
    other_folders,
    run_holding,
    run_succeeded,
    runs_in,
    series_number,
)
from mining_pipeline.engine.storage.run_manifest import bound_run_folders, noted_consumers
from mining_pipeline.engine.storage.run_storage import (
    check_sealed_artifacts,
    read_execution_lock,
    read_process_lock,
)
from mining_pipeline.strict_json import StrictJSONError, parse_json

#: The records a sealed phase keeps of what its operation was asked to read.
_OPERATION_RECORDS = (
    "Operation_Invocation.json",
    "Operation_Spec.json",
    "Operation_Native_Spec.json",
)
#: A protection record larger than this is refused rather than read. No configuration, register,
#: run graph or chain state comes near it (the largest configuration was 0.15 MB in December
#: 2026), so a file this large is not one; deleting is then refused, not the file skipped.
_LARGEST_RECORD = 64 * 1024**2
#: Where a licence's deliverables register lies: ``<configuration>/deliverables/<licence>.json``.
_REGISTERS = "deliverables"
#: Where the licences are declared, one licence-level area configuration each (no ``extends``):
#: ``<configuration>/areas/<licence>.json``. Each needs its register, graph or none.
_AREAS = "areas"
_REGISTER, _GRAPH, _SPECIFICATION = "deliverables register", "run graph", "specification"
_AREA = "area configuration"
_CHAIN, _CHAIN_STATE = "chain file", "chain state"
_STATE_SUFFIX = ".state.json"
#: What a register listing no deliverables says to show it is empty on purpose.
NONE_DELIVERED = "none_delivered"


class PruneRefused(ValueError):
    """Deleting was refused as a whole; nothing was removed."""


class _Unread:
    """A protection record that could not be had as a JSON object; why is among the blockers."""


#: Kept apart from None, which is what a record holding JSON ``null`` decodes to: taking the one
#: for the other let a register reading ``null`` pass unchecked (REP-08, 16 December 2026).
_UNREAD = _Unread()


def _strings(value: object) -> Iterator[str]:
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            yield item
        elif isinstance(item, dict):
            pending.extend(cast(dict[Any, Any], item).keys())
            pending.extend(cast(dict[Any, Any], item).values())
        elif isinstance(item, list):
            pending.extend(item)


def _run_record(path: Path) -> tuple[dict[str, Any] | None, str]:
    """The JSON object a run's record ``path`` holds and ""; or None and why it cannot be had.
    A record that is absent is None and "", for the caller to judge."""

    try:
        data = paths.accessible_path(path, resolve=False).read_bytes()
    except FileNotFoundError, NotADirectoryError:
        return None, ""
    except OSError as exc:
        return None, f"{path} cannot be read ({type(exc).__name__}: {exc})"
    try:
        value = parse_json(data, label=str(path))
    except StrictJSONError as exc:
        return None, f"{path} is no valid JSON: {exc}"
    if not isinstance(value, dict):
        return None, f"{path} is no JSON object"
    return cast(dict[str, Any], value), ""


def _key(path: Path | str) -> str:
    return cast(str, paths.comparison_key(os.path.abspath(path)))


def _within(key: str, folders: Sequence[str]) -> bool:
    return any(
        key == folder or key.startswith(folder.rstrip(os.sep) + os.sep) for folder in folders
    )


def _json_name(name: str) -> str:
    return "null" if name == "NoneType" else name


@dataclass(frozen=True)
class ProtectionRecord:
    """A file pruning read to decide what to keep, by the SHA-256 of the bytes it read ("" when
    they could not be read)."""

    path: Path
    kind: str
    sha256: str

    def as_dict(self) -> dict[str, str]:
        return {"path": str(self.path), "kind": self.kind, "sha256": self.sha256}


class _Records:
    """The protection records one plan read, each read once, and what blocks deleting.

    ``unlisted`` collects each folder the plan could not list (``paths.folder_entries``); each
    becomes a blocker, since what such a folder holds (a reader, a consumer note, a register, a
    chain state) is unknown.
    """

    def __init__(self) -> None:
        self.read: dict[str, ProtectionRecord] = {}
        self.blockers: list[str] = []
        self.unlisted: list[str] = []
        self._documents: dict[str, object] = {}

    def block(self, reason: str) -> None:
        if reason not in self.blockers:
            self.blockers.append(reason)

    def document(self, path: Path, kind: str) -> object:
        """The JSON object ``path`` holds, its bytes bound to the plan; ``_UNREAD``, blocking, if
        it cannot be read, is too large, is no JSON or is JSON but no object (every protection
        record is an object, so ``null``, a list or a number is a damaged one)."""

        path = Path(os.path.abspath(path))
        key = _key(path)
        if key in self.read:
            return self._documents.get(key, _UNREAD)
        data, problem = b"", ""
        try:
            access = paths.accessible_path(path, resolve=False)
            size = access.stat().st_size
            if size > _LARGEST_RECORD:
                problem = f"is {size} bytes, more than a {kind} can be ({_LARGEST_RECORD})"
            else:
                data = access.read_bytes()
        except FileNotFoundError, NotADirectoryError:
            problem = "is missing"
        except OSError as exc:
            problem = f"cannot be read ({type(exc).__name__}: {exc})"
        self.read[key] = ProtectionRecord(
            path, kind, "" if problem else hashlib.sha256(data).hexdigest()
        )
        if problem:
            self.block(f"the {kind} {path} {problem}")
            return _UNREAD
        try:
            document = parse_json(data, label=str(path))
        except StrictJSONError as exc:
            self.block(f"the {kind} {path} is no valid JSON: {exc}")
            return _UNREAD
        if not isinstance(document, dict):
            name = _json_name(type(document).__name__)
            self.block(f"the {kind} {path} is no JSON object: it holds {name}")
            return _UNREAD
        self._documents[key] = document
        return document

    def present(self, path: Path, kind: str) -> bool:
        """Whether ``path`` exists, read as :meth:`document` reads it where it does. A missing file
        is bound to the plan as missing (no SHA-256) without blocking, so that its return after the
        plan stops the deletions; one whose presence cannot be told blocks."""

        path = Path(os.path.abspath(path))
        key = _key(path)
        if key not in self.read:
            try:
                os.stat(paths.windows_long_path(path, resolve=False))
            except FileNotFoundError, NotADirectoryError:
                self.read[key] = ProtectionRecord(path, kind, "")
                return False
            except OSError:
                pass
        return not isinstance(self.document(path, kind), _Unread)

    def name(self, path: Path, kind: str) -> None:
        key = _key(path)
        self.read[key] = replace(self.read[key], kind=kind)

    def of_kind(self, kind: str) -> list[ProtectionRecord]:
        return [record for record in self.read.values() if record.kind == kind]


class _Runs:
    """Every run known so far, by run folder and by run id, and the runs roots they lie in. A runs
    root, or a folder in it, that cannot be read is said in ``unlisted``."""

    def __init__(self, unlisted: list[str]) -> None:
        self.folders: dict[str, RunFolder] = {}
        self.by_id: dict[str, list[RunFolder]] = {}
        self.roots: dict[str, Path] = {}
        self.unlisted = unlisted
        #: Every known runs root followed by a separator, to reject other paths quickly.
        self._prefixes: tuple[str, ...] = ()
        self._looked: set[str] = set()

    def add_root(self, root: Path) -> None:
        key = paths.comparison_key(str(Path(os.path.abspath(root))))
        if key is None or key in self.roots:
            return
        self.roots[key] = Path(os.path.abspath(root))
        self._prefixes = (*self._prefixes, key.rstrip(os.sep) + os.sep)
        for run in runs_in(root, self.unlisted):
            run_key = cast(str, paths.comparison_key(str(run.path)))
            self.folders[run_key] = run
            self.by_id.setdefault(run.run_id, []).append(run)

    def learn(self, text: str, *, folders: bool) -> None:
        """Learn the runs root of the run whose sealed phases hold the path ``text``, and with
        ``folders`` also the runs root ``text`` is or holds as a run folder.

        A run's records name what it read inside other runs by paths under their ``phases``; a
        register or graph names a run folder or a runs root itself. Only the paths that can be
        either are looked at, since a run's records also name thousands of raw files.
        """

        key = paths.comparison_key(text)
        if key is None or key.startswith(self._prefixes) or key in self.roots:
            return
        if key in self._looked:
            return
        self._looked.add(key)
        path = Path(os.path.abspath(text))
        if "phases" in {part.casefold() for part in path.parts}:
            run = run_holding(path)
            if run is not None and is_runs_root(run.runs_root):
                self.add_root(run.runs_root)
        elif folders and is_run_folder(path) and is_runs_root(path.parent):
            self.add_root(path.parent)
        elif folders and is_runs_root(path):
            self.add_root(path)

    def at(self, text: str) -> RunFolder | None:
        """The known run whose folder holds the path ``text``."""

        key = paths.comparison_key(text)
        if key is None or not key.startswith(self._prefixes):
            return None
        while key is not None:
            if key in self.folders:
                return self.folders[key]
            parent = os.path.dirname(key)
            key = parent if parent != key else None
        return None

    def run(self, runs_root: Path, run_id: str) -> RunFolder | None:
        """The run ``run_id`` of ``runs_root``, learning that runs root; None if it is gone."""

        self.add_root(runs_root)
        return self.folders.get(
            cast(str, paths.comparison_key(str(Path(os.path.abspath(runs_root)) / run_id)))
        )


@dataclass
class PrunedRun:
    """One run under the work roots and what pruning does with it."""

    run: RunFolder
    outcome: str
    size_bytes: int = 0
    #: Bytes in files that have other hard links; deleting the run frees them only where none of
    #: their other links remain.
    shared_bytes: int = 0
    keep: list[str] = field(default_factory=list)
    #: How its sealed files stand against its seal, by presence and size; None when its manifest
    #: lists no seal that could be read.
    seal: dict[str, object] | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "run": str(self.run.path),
            "run_id": self.run.run_id,
            "outcome": self.outcome,
            "size_bytes": self.size_bytes,
            "shared_bytes": self.shared_bytes,
            "seal": self.seal,
            "decision": "keep" if self.keep else "delete",
            "reasons": self.keep or ["nothing kept reads it and no remaining run binds it"],
        }


@dataclass(frozen=True)
class PruneRequest:
    """What a plan was asked for, so that it can be made again just before deleting."""

    roots: tuple[Path, ...]
    keep: tuple[str, ...]
    chains: tuple[Path, ...]
    specifications: tuple[Path, ...]
    readers: tuple[Path, ...] = ()


@dataclass(frozen=True)
class _State:
    """What a plan rests on that can change while runs are deleted."""

    records: tuple[tuple[str, str], ...]
    running_chains: tuple[str, ...]
    #: Each known run folder: its manifest's size and time, and its consumer notes.
    runs: dict[str, tuple[int, int, tuple[str, ...]]]
    #: The folders that could not be listed.
    unlisted: tuple[str, ...] = ()


@dataclass
class PrunePlan:
    request: PruneRequest
    roots: list[Path]
    runs_roots: list[Path]
    runs: dict[RunFolder, PrunedRun]
    #: The runs to delete, each before every run it reads.
    order: list[RunFolder]
    readers: dict[RunFolder, set[RunFolder]]
    left: list[Path]
    scanned: list[Path]
    warnings: list[str]
    #: Every protection record read, by its path's comparison key.
    records: dict[str, ProtectionRecord]
    #: Why nothing may be deleted; empty when deleting may go ahead.
    blockers: list[str]
    #: Every runs root whose runs were read, under the roots or not.
    known_roots: list[Path]
    chain_logs: list[Path]
    state: _State
    #: The scanned configurations, invocations, registers and graphs that name each run.
    named: dict[RunFolder, list[Path]] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        kept = [entry for entry in self.runs.values() if entry.keep]
        doomed = [self.runs[run] for run in self.order]
        return {
            "roots": [str(root) for root in self.roots],
            "runs_roots": [str(root) for root in self.runs_roots],
            "reader_roots": [str(root) for root in self.request.readers],
            "runs_roots_read": [str(root) for root in self.known_roots],
            "deletable": not self.blockers,
            "blockers": self.blockers,
            "specifications_scanned": len(self.scanned),
            "protection_records": [
                record.as_dict() for _key, record in sorted(self.records.items())
            ],
            "runs": [self.runs[run].as_dict() for run in sorted(self.runs)],
            "left_alone": [
                {"folder": str(path), "reason": "no run manifest beside phases/"}
                for path in self.left
            ],
            "warnings": self.warnings,
            "kept": {"runs": len(kept), "size_bytes": sum(item.size_bytes for item in kept)},
            "to_delete": {
                "runs": len(doomed),
                "size_bytes": sum(item.size_bytes for item in doomed),
                "shared_bytes": sum(item.shared_bytes for item in doomed),
            },
        }


def _outcome(manifest: object) -> str:
    if not isinstance(manifest, dict):
        return "unreadable"
    data = cast(dict[str, Any], manifest)
    if not data.get("finished_at"):
        return "unfinished"
    phases = data.get("phases")
    ok = (
        isinstance(phases, list)
        and bool(phases)
        and all(isinstance(item, dict) and item.get("status") == "ok" for item in phases)
    )
    return "succeeded" if ok and not data.get("error") and not data.get("dry_run") else "failed"


def _size(path: Path, warnings: list[str]) -> tuple[int, int]:
    """The bytes in a run folder's files and those shared by hard links; a link is not followed."""

    total = shared = 0
    try:
        for item, status in paths.tree_entries(path):
            if paths.is_link(status):
                warnings.append(
                    f"{item} is a link inside run folder {path}; deleting the run removes the link "
                    "and leaves what it points at"
                )
            elif stat.S_ISREG(status.st_mode):
                total += status.st_size
                if status.st_nlink > 1:
                    shared += status.st_size
    except OSError as exc:
        warnings.append(f"{path} could not be measured: {exc}")
    return total, shared


def _seal(run: RunFolder, manifest: object, warnings: list[str]) -> dict[str, object] | None:
    """How the run's sealed phases stand against its seal, by presence and size."""

    phases = manifest.get("phases") if isinstance(manifest, dict) else None
    if not isinstance(phases, list):
        return None
    sealed = [
        phase.get("sealed_files")
        for phase in phases
        if isinstance(phase, dict) and phase.get("status") == "ok"
    ]
    try:
        artifacts = [
            RunOutputArtifact.model_validate(item)
            for files in sealed
            for item in (files if isinstance(files, list) else ())
        ]
        check = check_sealed_artifacts(run.layout, artifacts, hashes=False)
    except (RunStorageError, ValidationError, OSError) as exc:
        warnings.append(f"the seal of {run.path} could not be checked: {exc}")
        return None
    return check.as_dict()


def _reads(
    run: RunFolder, manifest: dict[str, Any] | None, runs: _Runs, warnings: list[str]
) -> tuple[set[RunFolder], list[str]]:
    """The runs ``run`` read, as its manifest and its operation records name them, and what of
    those records could not be read (then what it read is not known whole)."""

    found: set[RunFolder] = set()
    problems: list[str] = []
    named: list[tuple[Path, str]] = []
    data = manifest or {}
    for binding in data.get("source_phases") or ():
        if isinstance(binding, dict) and isinstance(binding.get("source_run_id"), str):
            named.append((run.runs_root, binding["source_run_id"]))
    for run_id, runs_root in bound_run_folders(data.get("phases")):
        if isinstance(run_id, str) and isinstance(runs_root, str):
            named.append((Path(runs_root), run_id))
    for runs_root, run_id in named:
        bound = runs.run(runs_root, run_id)
        if bound is None:
            warnings.append(f"{run.path} read run {run_id} of {runs_root}, which no longer exists")
        else:
            found.add(bound)
    documents: list[object] = [data]
    for phase in paths.folder_entries(run.path / "phases", problems):
        if not phase.is_dir(follow_symlinks=False) or phase.is_junction():
            continue
        for name in _OPERATION_RECORDS:
            record, problem = _run_record(run.path / "phases" / phase.name / "scientific" / name)
            if problem:
                problems.append(problem)
            elif record is not None:
                documents.append(record)
    texts = [text for document in documents for text in _strings(document)]
    for text in texts:
        runs.learn(text, folders=False)
    for text in texts:
        hit = runs.at(text)
        if hit is not None:
            found.add(hit)
        found.update(runs.by_id.get(text, ()))
    found.discard(run)
    return found, problems


def _specification_files(
    sources: Sequence[Path], runs_roots: Sequence[Path], problems: list[str]
) -> list[Path]:
    """Every JSON file of ``sources`` (files, and folders walked whole without entering a link)
    outside the runs roots, but no chain's record of what a run read. A source that is missing
    or cannot be walked is said in ``problems``."""

    inside = [cast(str, paths.comparison_key(str(root))) for root in runs_roots]
    files: list[Path] = []
    for source in sources:
        source = Path(os.path.abspath(source))
        try:
            status = os.stat(paths.windows_long_path(source, resolve=False))
        except FileNotFoundError, NotADirectoryError:
            problems.append(f"the {_SPECIFICATION} source {source} is missing")
            continue
        except OSError as exc:
            problems.append(f"the {_SPECIFICATION} source {source} cannot be read ({exc})")
            continue
        if stat.S_ISDIR(status.st_mode):
            candidates = sorted(
                path
                for path, entry in paths.tree_entries(source, problems)
                if stat.S_ISREG(entry.st_mode) and path.suffix.casefold() == ".json"
            )
        else:
            candidates = [source]
        for path in candidates:
            key = cast(str, paths.comparison_key(str(path)))
            if path.name.endswith(CHAIN_SPEC_SUFFIX) or any(
                key.startswith(root + os.sep) for root in inside
            ):
                continue
            files.append(path)
    return list(dict.fromkeys(files))


def _chain_sources(chain: Chain) -> list[Path]:
    """The configurations, invocations and native specifications of the chain's steps; one that
    is missing is listed all the same, so that scanning it blocks."""

    code = locate_code(chain)
    found: list[Path] = []
    for step in chain.steps:
        spec = paths.beside(step.spec, code)
        found.extend([paths.beside(step.config, code), spec])
        invocation, _problem = _run_record(spec)
        native = invocation.get("source_spec") if invocation is not None else None
        if isinstance(native, str):
            found.append(paths.beside(native, spec.parent))
    return found


def _chain_seeds(chain: Chain, runs_roots: Sequence[Path]) -> Iterator[tuple[RunFolder, str]]:
    """The latest successful run of each step, in every runs root under its work root."""

    for step in chain.steps:
        work_root = cast(
            str, paths.comparison_key(str(Path(os.path.abspath(chain.work_root(step)))))
        )
        for root in runs_roots:
            root_key = cast(str, paths.comparison_key(str(root)))
            if root_key != work_root and not root_key.startswith(work_root + os.sep):
                continue
            if step.run_id is not None:
                candidates = [step.run_id]
            else:
                numbered = [
                    (number, run.run_id)
                    for run in runs_in(root)
                    if (number := series_number(run.run_id, cast(str, step.run_id_stem)))
                    is not None
                ]
                candidates = [run_id for _number, run_id in sorted(numbered, reverse=True)]
            for run_id in candidates:
                if run_succeeded(root, run_id):
                    reason = f"latest successful run of step {step.name} of chain {chain.name}"
                    yield RunFolder(root, run_id), reason
                    break


def _check_register(path: Path, document: dict[str, Any], records: _Records) -> bool:
    """Whether the register is valid: it lists deliverables, each naming a run folder of its run
    id, or lists none and says why. Each fault blocks."""

    entries = document.get("deliverables")
    if not isinstance(entries, list):
        records.block(f"the {_REGISTER} {path} lists no deliverables")
        return False
    reason = document.get(NONE_DELIVERED)
    if not entries and not (isinstance(reason, str) and reason.strip()):
        records.block(
            f"the {_REGISTER} {path} lists no deliverables and does not say why: a licence that "
            f'has delivered nothing says so with "{NONE_DELIVERED}": "<why>", so that a register '
            "emptied by mistake is not taken for one"
        )
        return False
    valid = True
    for entry in entries:
        data = cast(dict[str, Any], entry) if isinstance(entry, dict) else {}
        run_id, folder = data.get("run_id"), data.get("run")
        if not isinstance(run_id, str) or not isinstance(folder, str):
            records.block(f"the {_REGISTER} {path} has a deliverable without a run_id and a run")
            valid = False
            continue
        run = paths.beside(folder, path.parent)
        if run.name != run_id or not is_run_folder(run):
            records.block(
                f"the {_REGISTER} {path} names run {run_id} at {run}, which is no run folder of "
                "that id: the register is stale"
            )
            valid = False
    return valid


def _licence(path: Path, document: dict[str, Any], records: _Records) -> str | None:
    """The licence a licence-level area configuration declares, as its register is named (its
    storage slug, with underscores); None for a survey area's (``extends``) or a machine's local
    overlay (``*.local.json``). A licence-level one naming no valid project blocks."""

    if path.name.casefold().endswith(".local.json") or "extends" in document:
        return None
    try:
        slug = ProjectMeta.model_validate(document.get("project")).storage_slug
    except (ValidationError, ValueError) as exc:
        records.block(f"the {_AREA} {path} names no licence: {exc}")
        return None
    return slug.replace("-", "_")


def _check_graph(path: Path, document: object, records: _Records) -> RunGraph | None:
    """The graph, unless it is malformed or holds a run that is gone (both block)."""

    try:
        graph = RunGraph.model_validate(document)
    except ValidationError as exc:
        records.block(f"the {_GRAPH} {path} is malformed: {exc.errors()[0]['msg']}")
        return None
    for step in graph.steps:
        if not is_run_folder(step.run.folder.path):
            records.block(
                f"the {_GRAPH} {path} holds run {step.run.run_id} of step {step.name} at "
                f"{step.run.folder.path}, which is no run folder: the graph is stale"
            )
    return graph


def _check_licences(
    licences: dict[str, Path],
    registers: dict[str, Path],
    graphs: Sequence[tuple[Path, RunGraph]],
    records: _Records,
    warnings: list[str],
) -> None:
    """Block unless every licence the area configurations declare has its valid register, and
    every run graph is of a declared licence that has one.

    The licences come from the area configurations, not from the registers found, so that a
    register missing from the scan (moved, deleted, or in a folder not read) is found missing even
    where no run graph names its licence and other registers were read (REP-08).
    """

    if not licences:
        records.block(
            f"no licence configuration ({_AREAS}/<licence>.json, a licence's area configuration) "
            "was read, so which deliverables registers must exist is unknown: run from the "
            "repository folder, whose config/ is always read, or name the configuration with "
            "--specs"
        )
    if not registers:
        records.block(
            "no deliverables register was read, so nothing shows which runs were delivered: run "
            "from the repository folder, whose config/ is always read, or name the registers "
            "with --specs"
        )
    for licence, area in sorted(licences.items()):
        if licence not in registers:
            records.block(
                f"licence {licence} ({area}) has no valid deliverables register: "
                f"{_REGISTERS}/{licence}.json was not read or is invalid; a licence that has "
                f'delivered nothing records one with no deliverables and "{NONE_DELIVERED}": '
                '"<why>"'
            )
    for licence, path in sorted(registers.items()):
        if licence not in licences:
            warnings.append(
                f"the {_REGISTER} {path} is of a licence no area configuration declares; the runs "
                "it names are kept all the same"
            )
    for path, graph in graphs:
        licence = graph.licence.replace("-", "_")
        if licence not in licences:
            records.block(
                f"the {_GRAPH} {path} is of licence {graph.licence}, which no area configuration "
                f"({_AREAS}/{licence}.json) declares"
            )
        if licence not in registers:
            records.block(
                f"the {_GRAPH} {path} is of licence {graph.licence}, whose {_REGISTER} "
                f"({_REGISTERS}/{licence}.json) was not read"
            )


def _running_chains(
    logs: Path, records: _Records, warnings: list[str]
) -> Iterator[tuple[Chain, Path, dict[str, Any]]]:
    """Each chain whose lock in ``logs`` a running process holds, its state file and state.

    A running chain's later steps read the runs its earlier steps made, which no register or
    graph names yet, so its state is a protection record: it blocks when it cannot be read.
    """

    for lock in _files_in(logs, ".lock", records.unlisted):
        record = read_process_lock(lock)
        if record is None:
            continue
        if not record.running:
            warnings.append(f"stale chain lock {lock}: {record.describe()}")
            continue
        state_path = Path(logs) / f"{lock.stem}{_STATE_SUFFIX}"
        state = records.document(state_path, _CHAIN_STATE)
        if isinstance(state, _Unread):
            continue
        state = cast(dict[str, Any], state)
        chain_file = state.get("chain_file")
        if not isinstance(chain_file, str):
            records.block(f"the {_CHAIN_STATE} {state_path} of a running chain names no chain file")
            continue
        document = records.document(Path(chain_file), _CHAIN)
        if isinstance(document, _Unread):
            continue
        try:
            chain = Chain(Path(chain_file).absolute(), ChainFile.model_validate(document))
        except ValidationError as exc:
            records.block(f"the {_CHAIN} {chain_file} is malformed: {exc.errors()[0]['msg']}")
            continue
        yield chain, state_path, state


def _finished_chains(
    logs: Path, records: _Records, running: set[str], warnings: list[str]
) -> Iterator[tuple[str, Path, dict[str, Any]]]:
    """Each chain state in ``logs`` that no running chain holds and whose chain file exists: the
    chain's name, its state file and state.

    A finished chain's runs stay while its chain file exists, whether or not the chain was
    recorded, since superseded is not disposable; removing the chain file releases them (the
    owner's decision of 15 December 2026, audit REP-08). The state is a protection record and
    blocks when it cannot be read; the chain file is one too, bound as missing where it is gone.
    """

    for state_path in _files_in(logs, _STATE_SUFFIX, records.unlisted):
        if _key(state_path) in running:
            continue
        state = records.document(state_path, _CHAIN_STATE)
        if isinstance(state, _Unread):
            continue
        data = cast(dict[str, Any], state)
        chain_file = data.get("chain_file")
        if not isinstance(chain_file, str):
            records.block(f"the {_CHAIN_STATE} {state_path} names no chain file")
            continue
        if not records.present(Path(chain_file), _CHAIN):
            warnings.append(
                f"the {_CHAIN} {chain_file} of {state_path} is gone, so the runs its chain made "
                "are released"
            )
            continue
        name = data.get("chain")
        if not isinstance(name, str):
            name = state_path.name.removesuffix(_STATE_SUFFIX)
        yield name, state_path, data


def _files_in(folder: Path, suffix: str, unlisted: list[str]) -> list[Path]:
    """The files in ``folder`` whose names end in ``suffix``; a folder that cannot be listed is
    said in ``unlisted``."""

    return [
        Path(folder) / entry.name
        for entry in paths.folder_entries(Path(folder), unlisted)
        if entry.name.casefold().endswith(suffix) and not entry.is_dir(follow_symlinks=False)
    ]


def _made_runs(
    state: dict[str, Any],
    state_path: Path,
    known: _Runs,
    why: str,
    warnings: list[str],
    records: _Records,
) -> Iterator[tuple[RunFolder, str]]:
    """Each run a chain's state says its steps made, with the reason ``made by step <name> <why>``;
    a run that is gone is a warning. A state that does not record its steps as a chain records
    them (each step's run id with its runs root, or neither for a step not yet run) is incomplete
    and blocks, since the runs it made are then unknown."""

    steps = state.get("steps")
    if not isinstance(steps, dict):
        records.block(
            f"the {_CHAIN_STATE} {state_path} is incomplete: its steps are no mapping of each "
            "step to its run"
        )
        return
    for name, step in cast(dict[str, Any], steps).items():
        if not isinstance(step, dict):
            records.block(
                f"the {_CHAIN_STATE} {state_path} is incomplete: step {name} is no record"
            )
            continue
        run_id, runs_root = step.get("run_id"), step.get("runs_root")
        if run_id is None and runs_root is None:
            continue
        if not (isinstance(run_id, str) and run_id and isinstance(runs_root, str) and runs_root):
            records.block(
                f"the {_CHAIN_STATE} {state_path} is incomplete: step {name} records run "
                f"{run_id!r} in runs root {runs_root!r}, not a run with its runs root"
            )
            continue
        made = known.run(Path(runs_root), run_id)
        if made is not None:
            yield made, f"made by step {name} {why}"
        else:
            warnings.append(f"{state_path}: step {name}'s run {run_id} is missing")


def _observe(
    records: Sequence[Path],
    specification_sources: Sequence[Path],
    runs_roots: Sequence[Path],
    chain_logs: Sequence[Path],
    known_roots: Sequence[Path],
) -> _State:
    """The records' bytes, the specifications scanned, the running chains, each known run's
    manifest and consumer notes, and the folders that cannot be listed, as they are now."""

    def digest(path: Path) -> str:
        try:
            return hashlib.sha256(
                paths.accessible_path(path, resolve=False).read_bytes()
            ).hexdigest()
        except OSError:
            return ""

    unlisted: list[str] = []
    scanned = _specification_files(specification_sources, runs_roots, unlisted)
    current = {_key(path): digest(path) for path in [*records, *scanned]}
    running = []
    for logs in chain_logs:
        for path in _files_in(logs, ".lock", unlisted):
            lock = read_process_lock(path)
            if lock is not None and lock.running:
                running.append(_key(path))
    runs: dict[str, tuple[int, int, tuple[str, ...]]] = {}
    for root in known_roots:
        for run in runs_in(root, unlisted):
            try:
                status = paths.accessible_path(run.path / MANIFEST_NAME, resolve=False).stat()
            except OSError:
                continue
            notes = tuple(_files_in(run.layout.consumers_dir, ".json", unlisted))
            runs[_key(run.path)] = (
                status.st_size,
                status.st_mtime_ns,
                tuple(p.name for p in notes),
            )
    return _State(
        tuple(sorted(current.items())), tuple(sorted(running)), runs, tuple(sorted(unlisted))
    )


def plan_prune(
    roots: Sequence[Path],
    *,
    keep: Sequence[str] = (),
    chains: Sequence[Chain] = (),
    specifications: Sequence[Path] = (),
    readers: Sequence[Path] = (),
    measure: bool = True,
) -> PrunePlan:
    """What pruning ``roots`` keeps and deletes, why, and what blocks deleting. Nothing is changed.

    ``readers`` are the folders, besides the roots, that may hold a run reading a run under the
    roots; every runs root in them is read for readers, and any runs root the plan comes to know
    outside the roots and these blocks. ``measure`` sizes each run and compares its sealed files
    with its seal; the plan made again just before deleting leaves that out.
    """

    roots = [Path(os.path.abspath(root)) for root in roots]
    for root in roots:
        if not root.is_dir():
            raise ValueError(f"{root} is no folder")
        if any(is_run_folder(folder) for folder in (root, *root.parents)):
            raise ValueError(f"{root} lies inside a run folder; give the work root that holds it")
    request = PruneRequest(
        tuple(roots),
        tuple(keep),
        tuple(chain.path for chain in chains),
        tuple(Path(os.path.abspath(path)) for path in specifications),
        tuple(Path(os.path.abspath(path)) for path in readers),
    )
    warnings: list[str] = []
    records = _Records()
    found_roots: set[Path] = set()
    chain_logs: set[Path] = set()
    for root in roots:
        for folder, runs_root in folders_under(root, records.unlisted):
            if runs_root:
                found_roots.add(folder)
            elif folder.name == "logs":
                chain_logs.add(folder)
    runs_roots = sorted(found_roots)
    known = _Runs(records.unlisted)
    for runs_root in runs_roots:
        known.add_root(runs_root)
    inside = {run for run in known.folders.values() if run.runs_root in found_roots}
    for folder in request.readers:
        if not os.path.isdir(paths.windows_long_path(folder, resolve=False)):
            records.block(f"the reader root {folder} is no folder")
            continue
        for found, runs_root in folders_under(folder, records.unlisted):
            if runs_root:
                known.add_root(found)
    # Why the records of a run could not be read whole: such a run's reads are not known, and it
    # may be a reader that remains, so it blocks (REP-08).
    untraced: dict[RunFolder, list[str]] = {}
    manifests: dict[RunFolder, dict[str, Any] | None] = {}

    def manifest_of(run: RunFolder) -> dict[str, Any] | None:
        if run not in manifests:
            manifests[run], problem = _run_record(run.path / MANIFEST_NAME)
            if manifests[run] is None:
                problem = problem or f"{run.path / MANIFEST_NAME} is missing"
                untraced.setdefault(run, []).append(problem)
        return manifests[run]

    entries = {run: PrunedRun(run, _outcome(manifest_of(run))) for run in inside}

    seeds: list[tuple[RunFolder, str]] = []
    for token in keep:
        folder = known.at(str(Path(token).absolute()))
        matched = known.by_id.get(token) or ([folder] if folder is not None else [])
        if not matched and records.unlisted:
            # The run may lie in a folder that could not be listed; the listing problem is the
            # cause, and it blocks below.
            records.block(f"--keep {token}: no run of that id or folder was found")
            continue
        if not matched:
            raise ValueError(f"--keep {token}: no run of that id or folder under the roots")
        seeds.extend((run, "named to keep") for run in matched)

    documents: list[tuple[Path, dict[str, Any]]] = []
    graphs: list[tuple[Path, RunGraph]] = []
    scanned: list[Path] = []
    #: Each licence a licence-level area configuration declares, and that configuration.
    licences: dict[str, Path] = {}
    #: Each valid deliverables register, by the licence its name gives.
    registers: dict[str, Path] = {}

    def scan(sources: Sequence[Path]) -> None:
        unlisted: list[str] = []
        for path in _specification_files(sources, runs_roots, unlisted):
            if path in scanned:
                continue
            scanned.append(path)
            kind = {_REGISTERS: _REGISTER, _AREAS: _AREA}.get(path.parent.name, _SPECIFICATION)
            document = records.document(path, kind)
            if isinstance(document, _Unread):
                continue
            document = cast(dict[str, Any], document)
            documents.append((path, document))
            if kind == _REGISTER:
                if _check_register(path, document, records):
                    registers.setdefault(path.stem, path)
            elif kind == _AREA:
                if licence := _licence(path, document, records):
                    licences.setdefault(licence, path)
            elif document.get("format") == GRAPH_FORMAT:
                records.name(path, _GRAPH)
                graph = _check_graph(path, document, records)
                if graph is not None:
                    graphs.append((path, graph))
                    chain_logs.add(Path(os.path.abspath(graph.logs)))
        for problem in unlisted:
            records.block(problem)

    def take_chain(chain: Chain) -> None:
        chain_logs.add(Path(os.path.abspath(chain.logs)))
        scan(_chain_sources(chain))
        seeds.extend(_chain_seeds(chain, runs_roots))

    for chain in chains:
        records.document(chain.path, _CHAIN)
        take_chain(chain)
    scan(request.specifications)
    for logs in sorted(chain_logs):
        for recording in pending_recordings(logs):
            records.block(
                f"the recording {recording} was interrupted, so a licence's deliverables register "
                "and run graph may disagree: record its chain again to finish it"
            )
        running: set[str] = set()
        for chain, state_path, state in _running_chains(logs, records, warnings):
            running.add(_key(state_path))
            take_chain(chain)
            why = f"of chain {chain.name}, which is running"
            seeds.extend(_made_runs(state, state_path, known, why, warnings, records))
        for name, state_path, state in _finished_chains(logs, records, running, warnings):
            why = f"of chain {name}, whose chain file {state['chain_file']} is present"
            seeds.extend(_made_runs(state, state_path, known, why, warnings, records))
    _check_licences(licences, registers, graphs, records, warnings)

    texts = [(path, text) for path, document in documents for text in _strings(document)]
    for path, text in texts:
        if paths.comparison_key(text) is not None:
            known.learn(text, folders=True)
        elif "/" in text or "\\" in text:
            known.learn(os.path.join(path.parent, text), folders=True)
    named: dict[RunFolder, list[Path]] = {}
    for path, text in texts:
        relative = None if paths.comparison_key(text) else os.path.join(path.parent, text)
        hits = [known.at(text), known.at(relative) if relative else None]
        for hit in [*hits, *known.by_id.get(text, ())]:
            if hit is not None:
                seeds.append((hit, f"named by {path}"))
                if path not in named.setdefault(hit, []):
                    named[hit].append(path)
    for runs_root in runs_roots:
        lock = read_execution_lock(runs_root)
        if lock is None:
            continue
        if lock.running and lock.run_id and (hit := known.run(runs_root, lock.run_id)):
            seeds.append((hit, f"running: {lock.describe()}"))
        elif not lock.running:
            warnings.append(
                f"stale lock {lock.path}: {lock.describe()}; remove it with: mining-pipeline "
                f'runs locks "{runs_root}" --remove-stale'
            )

    kept: dict[RunFolder, list[str]] = {}
    reads: dict[RunFolder, set[RunFolder]] = {}

    def reads_of(run: RunFolder) -> set[RunFolder]:
        if run not in reads:
            reads[run], problems = _reads(run, manifest_of(run), known, warnings)
            if problems:
                untraced.setdefault(run, []).extend(problems)
        return reads[run]

    def keep_run(run: RunFolder, reason: str) -> None:
        pending = [(run, reason)]
        while pending:
            current, why = pending.pop()
            first = current not in kept
            kept.setdefault(current, [])
            if why not in kept[current]:
                kept[current].append(why)
            if first:
                pending.extend(
                    (read, f"read by {current.run_id} ({current.runs_root})")
                    for read in reads_of(current)
                )

    for run, reason in seeds:
        keep_run(run, reason)
    # A consumer note names a reader in another runs root; that runs root is read for readers
    # like any other, so its other runs are seen too, and the scope check below covers it.
    notes = {
        run: noted_consumers(run.runs_root, run.run_id, records.unlisted) for run in sorted(inside)
    }
    for consumers in notes.values():
        for consumer in consumers:
            if paths.comparison_key(consumer) is not None:
                known.learn(consumer, folders=True)
    # Every known run, under the roots or not, is a reader that may remain; reading them can
    # make more runs roots known, so this goes on until no run is left unread.
    while unread := [run for run in known.folders.values() if run not in reads]:
        for run in unread:
            reads_of(run)
    readers: dict[RunFolder, set[RunFolder]] = {run: set() for run in known.folders.values()}
    for reader, read_runs in reads.items():
        for read in read_runs:
            readers.setdefault(read, set()).add(reader)
    for run, problems in sorted(untraced.items()):
        records.block(
            f"what run {run.run_id} ({run.runs_root}) read cannot be traced, so a run it read "
            f"could be deleted while it remains: {'; '.join(dict.fromkeys(problems))}"
        )
    scope = [_key(folder) for folder in (*roots, *request.readers)]
    for runs_root in sorted(known.roots.values()):
        if not _within(_key(runs_root), scope):
            records.block(
                f"the runs root {runs_root} is reached from the records but lies outside the "
                "roots and the reader roots, so a run beside it that read a run under the roots "
                "by its path alone, and left no note, would not be seen: give the work root "
                "holding it as a reader root (--readers)"
            )
    for problem in records.unlisted:
        records.block(problem)
    changed = True
    while changed:
        changed = False
        for run in sorted(inside - set(kept)):
            protector = _protector(run, readers[run], notes[run], inside - set(kept), known)
            if protector:
                keep_run(run, protector)
                changed = True

    for run, reasons in kept.items():
        if run in entries:
            entries[run].keep = reasons
    if measure:
        for entry in entries.values():
            entry.size_bytes, entry.shared_bytes = _size(entry.run.path, warnings)
            entry.seal = _seal(entry.run, manifest_of(entry.run), warnings)
            if entry.keep and entry.seal is not None and not entry.seal["complete"]:
                warnings.append(
                    f"kept run {entry.run.path} is incomplete against its seal (by presence and "
                    f"size): {len(cast(list, entry.seal['missing']))} of "
                    f"{entry.seal['sealed_files']} sealed files missing, "
                    f"{len(cast(list, entry.seal['changed']))} changed in size, "
                    f"{len(cast(list, entry.seal['unsealed']))} not sealed"
                )
    doomed = inside - set(kept)
    known_roots = sorted(known.roots.values())
    logs = sorted(chain_logs)
    return PrunePlan(
        request=request,
        roots=roots,
        runs_roots=runs_roots,
        runs=entries,
        order=_readers_first(doomed, readers),
        readers=readers,
        left=[folder for runs_root in runs_roots for folder in other_folders(runs_root)],
        scanned=scanned,
        warnings=list(dict.fromkeys(warnings)),
        records=dict(records.read),
        blockers=list(records.blockers),
        known_roots=known_roots,
        chain_logs=logs,
        state=_observe(
            [record.path for record in records.read.values()],
            request.specifications,
            runs_roots,
            logs,
            known_roots,
        ),
        named=named,
    )


def _protector(
    run: RunFolder,
    readers: set[RunFolder],
    notes: tuple[str, ...],
    doomed: set[RunFolder],
    known: _Runs,
) -> str:
    """Why ``run`` must stay although nothing kept reads it: a reader that remains, or a consumer
    note naming one, or a note that cannot be read."""

    for reader in sorted(readers - doomed):
        return f"still read by {reader.run_id} ({reader.runs_root})"
    for consumer in notes:
        noted = _noted_run(run, consumer, known)
        if noted is None or noted == run or noted not in doomed:
            return f"still bound by {consumer}, which left a consumer note"
    return ""


def _noted_run(run: RunFolder, consumer: str, known: _Runs) -> RunFolder | None:
    """The known run a consumer note in ``run`` names (``run_manifest.noted_consumers``): by run
    id in its runs root, or by folder in another. A note that cannot be read is named by its own
    path, inside ``run``, and so comes out as ``run`` itself, which callers take as a consumer
    that may still bind it."""

    if paths.comparison_key(consumer):
        return known.at(consumer)
    return known.run(run.runs_root, consumer)


def _readers_first(
    doomed: set[RunFolder], readers: dict[RunFolder, set[RunFolder]]
) -> list[RunFolder]:
    order: list[RunFolder] = []
    remaining = set(doomed)
    while remaining:
        ready = sorted(run for run in remaining if not (readers[run] & remaining))
        # A cycle cannot arise between finished runs; if one did, its runs go last, and the
        # check before each deletion refuses any whose reader is still there.
        batch = ready or sorted(remaining)
        order.extend(batch)
        remaining -= set(batch)
    return order


def _refusal(run: RunFolder, plan: PrunePlan, remaining: set[RunFolder], known: _Runs) -> str:
    """Why ``run`` may not be deleted now, after the runs before it were; "" when it may."""

    try:
        status = os.lstat(paths.windows_long_path(run.path, resolve=False))
    except OSError:
        return "it is no longer there"
    if paths.is_link(status) or not is_run_folder(run.path) or has_symlink_component(run.path):
        return "it is no plain run folder"
    lock = read_execution_lock(run.runs_root)
    if lock is not None and lock.running and lock.run_id == run.run_id:
        return f"its lock is held: {lock.describe()}"
    still = sorted(reader for reader in plan.readers[run] if reader in remaining)
    if still:
        return f"{still[0].run_id} still reads it and was not deleted"
    unlisted: list[str] = []
    consumers = noted_consumers(run.runs_root, run.run_id, unlisted)
    if unlisted:
        return f"its consumer notes cannot be read: {unlisted[0]}"
    for consumer in consumers:
        noted = _noted_run(run, consumer, known)
        if noted is None or noted == run or noted in remaining:
            return f"{consumer} still binds it"
    return ""


def _replan(plan: PrunePlan) -> PrunePlan:
    request = plan.request
    try:
        chains = [load_chain(path) for path in request.chains]
        return plan_prune(
            request.roots,
            keep=request.keep,
            chains=chains,
            specifications=request.specifications,
            readers=request.readers,
            measure=False,
        )
    except (ValueError, OSError) as exc:
        raise PruneRefused(f"nothing is deleted: the plan cannot be made again ({exc})") from exc


def _changes(plan: PrunePlan, fresh: PrunePlan) -> list[str]:
    """What differs between a plan and the same plan made again: records, blockers, deletions."""

    changes: list[str] = []
    for key in sorted(set(plan.records) | set(fresh.records)):
        before, after = plan.records.get(key), fresh.records.get(key)
        if before is None:
            changes.append(f"{cast(ProtectionRecord, after).path} is read now and was not before")
        elif after is None:
            changes.append(f"{before.path} is no longer read")
        elif before.sha256 != after.sha256:
            changes.append(f"{before.path} changed")
    changes.extend(fresh.blockers)
    planned, now = set(plan.order), set(fresh.order)
    for run in sorted(planned - now):
        reasons = fresh.runs[run].keep if run in fresh.runs else ["it is no longer under the roots"]
        changes.append(f"{run.path} is kept now: {'; '.join(reasons)}")
    changes.extend(f"{run.path} would be deleted now too" for run in sorted(now - planned))
    return changes


def _drift(baseline: _State, now: _State, deleted: set[str]) -> str:
    """What changed since ``baseline``, besides the runs deleted since; "" when nothing did."""

    if now.records != baseline.records:
        changed = sorted({key for key, _ in set(now.records) ^ set(baseline.records)})
        return f"the protection record {changed[0]} changed, appeared or went"
    if now.running_chains != baseline.running_chains:
        return "a chain started or stopped"
    if now.unlisted != baseline.unlisted:
        return "a folder the plan lists could no longer be listed, or could again"
    expected = {key: value for key, value in baseline.runs.items() if key not in deleted}
    differing = sorted(
        key for key in set(now.runs) | set(expected) if now.runs.get(key) != expected.get(key)
    )
    if differing:
        return f"the run folder {differing[0]} appeared, went or changed its manifest or notes"
    return ""


def execute_prune(
    plan: PrunePlan, log: Path, *, remove: Callable[[Path], None] = paths.remove_tree
) -> list[dict[str, Any]]:
    """Delete the plan's runs, readers first, logging each with its size; return what was done.

    Nothing is deleted while the plan has blockers, or when the plan made again from the same
    request differs from it (``PruneRefused``). Before each deletion the records, the running
    chains and the known runs are checked again, and any change stops the deletions; and each
    run is checked again: a run whose lock is now held, which a reader that could not be deleted
    still reads, or which a run has since noted it binds, stays. ``remove`` deletes one run
    folder; it is replaced only to check what would be removed.
    """

    if plan.blockers:
        raise PruneRefused("nothing is deleted: " + "; ".join(plan.blockers))
    fresh = _replan(plan)
    changes = _changes(plan, fresh)
    if changes:
        raise PruneRefused(
            "nothing is deleted, since what the plan rests on changed after it was made: "
            + "; ".join(changes)
            + "; make the plan again"
        )
    baseline = fresh.state
    # A folder that can no longer be listed shows in the state observed before each deletion.
    known = _Runs([])
    for runs_root in fresh.known_roots:
        known.add_root(runs_root)
    record_paths = [record.path for record in fresh.records.values()]
    # Runs that still exist: everything kept, and every planned deletion not yet done.
    remaining = set(plan.runs)
    deleted: set[str] = set()
    stopped = ""
    done: list[dict[str, Any]] = []
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as stream:
        stream.write(
            f"# runs prune {datetime.now().isoformat(timespec='seconds')} under "
            + ", ".join(str(root) for root in plan.roots)
            + "\n"
        )
        for run in plan.order:
            entry = plan.runs[run]
            if not stopped:
                now = _observe(
                    record_paths,
                    fresh.request.specifications,
                    fresh.runs_roots,
                    fresh.chain_logs,
                    fresh.known_roots,
                )
                drift = _drift(baseline, now, deleted)
                if drift:
                    stopped = f"{drift} after the plan was checked, so nothing more is deleted"
            refusal = stopped or _refusal(run, fresh, remaining - {run}, known)
            if refusal:
                action, detail = "refused", refusal
            else:
                try:
                    remove(run.path)
                except OSError as exc:
                    action, detail = "failed", f"{type(exc).__name__}: {exc}"
                else:
                    gone = not paths.accessible_path(run.path, resolve=False).exists()
                    action, detail = ("deleted", "") if gone else ("failed", "the folder remains")
            if action == "deleted":
                remaining.discard(run)
                deleted.add(_key(run.path))
            stream.write(
                f"{datetime.now().isoformat(timespec='seconds')}\t{action}\t"
                f"{entry.size_bytes}\t{run.path}" + (f"\t{detail}" if detail else "") + "\n"
            )
            stream.flush()
            done.append(
                {"run": str(run.path), "action": action, "size_bytes": entry.size_bytes}
                | ({"detail": detail} if detail else {})
            )
    return done
