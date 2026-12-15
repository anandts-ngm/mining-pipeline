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
its runs root is then read too. A run is also kept while a run that will remain reads it (any run
read, under the roots or not) or a consumer that is not to be deleted left a note in it
(``run_manifest.record_consumer``).

Pruning fails closed. The files it reads to decide what to keep, its protection records, must
each be readable, valid JSON and of a size a record can have; every deliverables register and run
graph must be well formed and name only run folders that exist; at least one deliverables register
must be read, and each licence a run graph is of must have its register among them; every chain
state must be readable and name its chain file; and a running chain's chain file, and a finished
chain's where it exists, must be readable. Otherwise the plan lists what blocks it and nothing
may be deleted. A plan is bound to the SHA-256 of every record it read. Deleting first makes the
plan again from the same request and refuses everything unless the records, the blockers and the
runs to delete are unchanged; before each deletion it checks the records, the running chains and
every known run's manifest and consumer notes again, and any change stops the deletions.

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
_REGISTER, _GRAPH, _SPECIFICATION = "deliverables register", "run graph", "specification"
_CHAIN, _CHAIN_STATE = "chain file", "chain state"
_STATE_SUFFIX = ".state.json"


class PruneRefused(ValueError):
    """Deleting was refused as a whole; nothing was removed."""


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


def _read_json(path: Path) -> object | None:
    try:
        return parse_json(paths.accessible_path(path, resolve=False).read_bytes(), label=str(path))
    except OSError, StrictJSONError:
        return None


def _key(path: Path | str) -> str:
    return cast(str, paths.comparison_key(os.path.abspath(path)))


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
    """The protection records one plan read, each read once, and what blocks deleting."""

    def __init__(self) -> None:
        self.read: dict[str, ProtectionRecord] = {}
        self.blockers: list[str] = []
        self._documents: dict[str, object] = {}

    def block(self, reason: str) -> None:
        if reason not in self.blockers:
            self.blockers.append(reason)

    def document(self, path: Path, kind: str) -> object | None:
        """The JSON ``path`` holds, its bytes bound to the plan; None, blocking, if it cannot be
        read, is too large or is no JSON."""

        path = Path(os.path.abspath(path))
        key = _key(path)
        if key in self.read:
            return self._documents.get(key)
        data, problem = b"", ""
        try:
            access = paths.accessible_path(path, resolve=False)
            size = access.stat().st_size
            if size > _LARGEST_RECORD:
                problem = f"is {size} bytes, more than a {kind} can be ({_LARGEST_RECORD})"
            else:
                data = access.read_bytes()
        except FileNotFoundError:
            problem = "is missing"
        except OSError as exc:
            problem = f"cannot be read ({type(exc).__name__}: {exc})"
        self.read[key] = ProtectionRecord(
            path, kind, "" if problem else hashlib.sha256(data).hexdigest()
        )
        if problem:
            self.block(f"the {kind} {path} {problem}")
            return None
        try:
            document = parse_json(data, label=str(path))
        except StrictJSONError as exc:
            self.block(f"the {kind} {path} is no valid JSON: {exc}")
            return None
        self._documents[key] = document
        return document

    def present(self, path: Path, kind: str) -> bool:
        """Whether ``path`` exists, read as :meth:`document` reads it where it does. A missing file
        is bound to the plan as missing (no SHA-256) without blocking, so that its return after the
        plan stops the deletions."""

        path = Path(os.path.abspath(path))
        key = _key(path)
        if key not in self.read and not paths.accessible_path(path, resolve=False).exists():
            self.read[key] = ProtectionRecord(path, kind, "")
            return False
        return self.document(path, kind) is not None

    def name(self, path: Path, kind: str) -> None:
        key = _key(path)
        self.read[key] = replace(self.read[key], kind=kind)

    def of_kind(self, kind: str) -> list[ProtectionRecord]:
        return [record for record in self.read.values() if record.kind == kind]


class _Runs:
    """Every run known so far, by run folder and by run id, and the runs roots they lie in."""

    def __init__(self) -> None:
        self.folders: dict[str, RunFolder] = {}
        self.by_id: dict[str, list[RunFolder]] = {}
        self.roots: dict[str, Path] = {}
        #: Every known runs root followed by a separator, to reject other paths quickly.
        self._prefixes: tuple[str, ...] = ()
        self._looked: set[str] = set()

    def add_root(self, root: Path) -> None:
        key = paths.comparison_key(str(Path(os.path.abspath(root))))
        if key is None or key in self.roots:
            return
        self.roots[key] = Path(os.path.abspath(root))
        self._prefixes = (*self._prefixes, key.rstrip(os.sep) + os.sep)
        for run in runs_in(root):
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


@dataclass(frozen=True)
class _State:
    """What a plan rests on that can change while runs are deleted."""

    records: tuple[tuple[str, str], ...]
    running_chains: tuple[str, ...]
    #: Each known run folder: its manifest's size and time, and its consumer notes.
    runs: dict[str, tuple[int, int, tuple[str, ...]]]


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


def _reads(run: RunFolder, manifest: object, runs: _Runs, warnings: list[str]) -> set[RunFolder]:
    """The runs ``run`` read, as its manifest and its operation records name them."""

    found: set[RunFolder] = set()
    named: list[tuple[Path, str]] = []
    data = cast(dict[str, Any], manifest) if isinstance(manifest, dict) else {}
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
    documents = [manifest]
    phases = paths.accessible_path(run.path / "phases", resolve=False)
    for name in _OPERATION_RECORDS:
        documents.extend(_read_json(path) for path in sorted(phases.glob(f"*/scientific/{name}")))
    texts = [text for document in documents for text in _strings(document)]
    for text in texts:
        runs.learn(text, folders=False)
    for text in texts:
        hit = runs.at(text)
        if hit is not None:
            found.add(hit)
        found.update(runs.by_id.get(text, ()))
    found.discard(run)
    return found


def _specification_files(sources: Sequence[Path], runs_roots: Sequence[Path]) -> list[Path]:
    inside = [cast(str, paths.comparison_key(str(root))) for root in runs_roots]
    files: list[Path] = []
    for source in sources:
        candidates = [source] if source.is_file() else sorted(source.rglob("*.json"))
        for path in candidates:
            key = cast(str, paths.comparison_key(str(path.absolute())))
            if path.name.endswith(CHAIN_SPEC_SUFFIX) or any(
                key.startswith(root + os.sep) for root in inside
            ):
                continue
            files.append(path.absolute())
    return list(dict.fromkeys(files))


def _chain_sources(chain: Chain) -> list[Path]:
    """The configurations, invocations and native specifications of the chain's steps."""

    code = locate_code(chain)
    found: list[Path] = []
    for step in chain.steps:
        for value in (step.config, step.spec):
            path = paths.beside(value, code)
            if path.is_file():
                found.append(path)
        invocation = _read_json(paths.beside(step.spec, code))
        native = invocation.get("source_spec") if isinstance(invocation, dict) else None
        if isinstance(native, str):
            path = paths.beside(native, paths.beside(step.spec, code).parent)
            if path.is_file():
                found.append(path)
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


def _check_register(path: Path, document: object, records: _Records) -> None:
    """Block unless the register lists deliverables, each naming a run folder of its run id."""

    entries = document.get("deliverables") if isinstance(document, dict) else None
    if not isinstance(entries, list):
        records.block(f"the {_REGISTER} {path} lists no deliverables")
        return
    for entry in entries:
        data = cast(dict[str, Any], entry) if isinstance(entry, dict) else {}
        run_id, folder = data.get("run_id"), data.get("run")
        if not isinstance(run_id, str) or not isinstance(folder, str):
            records.block(f"the {_REGISTER} {path} has a deliverable without a run_id and a run")
            continue
        run = paths.beside(folder, path.parent)
        if run.name != run_id or not is_run_folder(run):
            records.block(
                f"the {_REGISTER} {path} names run {run_id} at {run}, which is no run folder of "
                "that id: the register is stale"
            )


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


def _running_chains(
    logs: Path, records: _Records, warnings: list[str]
) -> Iterator[tuple[Chain, Path, dict[str, Any]]]:
    """Each chain whose lock in ``logs`` a running process holds, its state file and state.

    A running chain's later steps read the runs its earlier steps made, which no register or
    graph names yet, so its state is a protection record: it blocks when it cannot be read.
    """

    try:
        locks = sorted(paths.accessible_path(logs, resolve=False).glob("*.lock"))
    except OSError:
        return
    for access in locks:
        lock = Path(logs) / access.name
        record = read_process_lock(lock)
        if record is None:
            continue
        if not record.running:
            warnings.append(f"stale chain lock {lock}: {record.describe()}")
            continue
        state_path = Path(logs) / f"{lock.stem}{_STATE_SUFFIX}"
        state = records.document(state_path, _CHAIN_STATE)
        if state is None:
            continue
        chain_file = state.get("chain_file") if isinstance(state, dict) else None
        if not isinstance(chain_file, str):
            records.block(f"the {_CHAIN_STATE} {state_path} of a running chain names no chain file")
            continue
        document = records.document(Path(chain_file), _CHAIN)
        if document is None:
            continue
        try:
            chain = Chain(Path(chain_file).absolute(), ChainFile.model_validate(document))
        except ValidationError as exc:
            records.block(f"the {_CHAIN} {chain_file} is malformed: {exc.errors()[0]['msg']}")
            continue
        yield chain, state_path, cast(dict[str, Any], state)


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

    try:
        states = sorted(paths.accessible_path(logs, resolve=False).glob(f"*{_STATE_SUFFIX}"))
    except OSError:
        return
    for access in states:
        state_path = Path(logs) / access.name
        if _key(state_path) in running:
            continue
        state = records.document(state_path, _CHAIN_STATE)
        if state is None:
            continue
        data = cast(dict[str, Any], state) if isinstance(state, dict) else {}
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
            name = access.name.removesuffix(_STATE_SUFFIX)
        yield name, state_path, data


def _made_runs(
    state: dict[str, Any], state_path: Path, known: _Runs, why: str, warnings: list[str]
) -> Iterator[tuple[RunFolder, str]]:
    """Each run a chain's state says its steps made, with the reason ``made by step <name> <why>``;
    a run that is gone is a warning."""

    for name, step in (state.get("steps") or {}).items():
        data = cast(dict[str, Any], step) if isinstance(step, dict) else {}
        if not isinstance(data.get("run_id"), str) or not data.get("runs_root"):
            continue
        made = known.run(Path(str(data["runs_root"])), data["run_id"])
        if made is not None:
            yield made, f"made by step {name} {why}"
        else:
            warnings.append(f"{state_path}: step {name}'s run {data['run_id']} is missing")


def _observe(
    records: Sequence[Path],
    specification_sources: Sequence[Path],
    runs_roots: Sequence[Path],
    chain_logs: Sequence[Path],
    known_roots: Sequence[Path],
) -> _State:
    """The records' bytes, the specifications scanned, the running chains and each known run's
    manifest and consumer notes, as they are now."""

    def digest(path: Path) -> str:
        try:
            return hashlib.sha256(
                paths.accessible_path(path, resolve=False).read_bytes()
            ).hexdigest()
        except OSError:
            return ""

    scanned = _specification_files(
        [source for source in specification_sources if source.exists()], runs_roots
    )
    current = {_key(path): digest(path) for path in [*records, *scanned]}
    running = []
    for logs in chain_logs:
        for access in sorted(paths.accessible_path(logs, resolve=False).glob("*.lock")):
            lock = read_process_lock(Path(logs) / access.name)
            if lock is not None and lock.running:
                running.append(_key(Path(logs) / access.name))
    runs: dict[str, tuple[int, int, tuple[str, ...]]] = {}
    for root in known_roots:
        for run in runs_in(root):
            try:
                status = paths.accessible_path(run.path / MANIFEST_NAME, resolve=False).stat()
            except OSError:
                continue
            consumers = paths.accessible_path(run.layout.consumers_dir, resolve=False)
            notes = tuple(sorted(item.name for item in consumers.glob("*.json")))
            runs[_key(run.path)] = (status.st_size, status.st_mtime_ns, notes)
    return _State(tuple(sorted(current.items())), tuple(sorted(running)), runs)


def plan_prune(
    roots: Sequence[Path],
    *,
    keep: Sequence[str] = (),
    chains: Sequence[Chain] = (),
    specifications: Sequence[Path] = (),
    measure: bool = True,
) -> PrunePlan:
    """What pruning ``roots`` keeps and deletes, why, and what blocks deleting. Nothing is changed.

    ``measure`` sizes each run and compares its sealed files with its seal; the plan made again
    just before deleting leaves that out.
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
    )
    warnings: list[str] = []
    records = _Records()
    found_roots: set[Path] = set()
    chain_logs: set[Path] = set()
    for root in roots:
        for folder, runs_root in folders_under(root):
            if runs_root:
                found_roots.add(folder)
            elif folder.name == "logs":
                chain_logs.add(folder)
    runs_roots = sorted(found_roots)
    known = _Runs()
    for runs_root in runs_roots:
        known.add_root(runs_root)
    inside = {run for runs_root in runs_roots for run in runs_in(runs_root)}
    manifests = {run: _read_json(run.path / MANIFEST_NAME) for run in inside}
    entries = {run: PrunedRun(run, _outcome(manifests[run])) for run in inside}

    seeds: list[tuple[RunFolder, str]] = []
    for token in keep:
        folder = known.at(str(Path(token).absolute()))
        matched = known.by_id.get(token) or ([folder] if folder is not None else [])
        if not matched:
            raise ValueError(f"--keep {token}: no run of that id or folder under the roots")
        seeds.extend((run, "named to keep") for run in matched)

    documents: list[tuple[Path, object]] = []
    graphs: list[tuple[Path, RunGraph]] = []
    scanned: list[Path] = []

    def scan(sources: Sequence[Path]) -> None:
        for path in _specification_files(sources, runs_roots):
            if path in scanned:
                continue
            scanned.append(path)
            kind = _REGISTER if path.parent.name == _REGISTERS else _SPECIFICATION
            document = records.document(path, kind)
            if document is None:
                continue
            documents.append((path, document))
            if kind == _REGISTER:
                _check_register(path, document, records)
            elif isinstance(document, dict) and document.get("format") == GRAPH_FORMAT:
                records.name(path, _GRAPH)
                graph = _check_graph(path, document, records)
                if graph is not None:
                    graphs.append((path, graph))
                    chain_logs.add(Path(os.path.abspath(graph.logs)))

    def take_chain(chain: Chain) -> None:
        chain_logs.add(Path(os.path.abspath(chain.logs)))
        scan(_chain_sources(chain))
        seeds.extend(_chain_seeds(chain, runs_roots))

    for source in request.specifications:
        if not paths.accessible_path(source, resolve=False).exists():
            records.block(f"the {_SPECIFICATION} source {source} is missing")
    for chain in chains:
        records.document(chain.path, _CHAIN)
        take_chain(chain)
    scan([source for source in request.specifications if source.exists()])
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
            seeds.extend(_made_runs(state, state_path, known, why, warnings))
        for name, state_path, state in _finished_chains(logs, records, running, warnings):
            why = f"of chain {name}, whose chain file {state['chain_file']} is present"
            seeds.extend(_made_runs(state, state_path, known, why, warnings))
    registers = {record.path.stem for record in records.of_kind(_REGISTER)}
    if not registers:
        records.block(
            "no deliverables register was read, so nothing shows which runs were delivered: run "
            "from the repository folder, whose config/ is always read, or name the registers "
            "with --specs"
        )
    for path, graph in graphs:
        if graph.licence not in registers:
            records.block(
                f"the {_GRAPH} {path} is of licence {graph.licence}, whose {_REGISTER} "
                f"({_REGISTERS}/{graph.licence}.json) was not read"
            )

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
            manifest = manifests[run] if run in manifests else _read_json(run.path / MANIFEST_NAME)
            reads[run] = _reads(run, manifest, known, warnings)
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
    # Every known run, under the roots or not, is a reader that may remain; reading them can
    # make more runs roots known, so this goes on until no run is left unread.
    while unread := [run for run in known.folders.values() if run not in reads]:
        for run in unread:
            reads_of(run)
    readers: dict[RunFolder, set[RunFolder]] = {run: set() for run in known.folders.values()}
    for reader, read_runs in reads.items():
        for read in read_runs:
            readers.setdefault(read, set()).add(reader)
    notes = {run: noted_consumers(run.runs_root, run.run_id) for run in inside - set(kept)}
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
            entry.seal = _seal(entry.run, manifests[entry.run], warnings)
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
    """Why ``run`` must stay although nothing kept reads it: a reader that remains."""

    for reader in sorted(readers - doomed):
        return f"still read by {reader.run_id} ({reader.runs_root})"
    for consumer in notes:
        noted = (
            known.at(consumer)
            if paths.comparison_key(consumer)
            else known.run(run.runs_root, consumer)
        )
        if noted is None or noted not in doomed:
            return f"still bound by {consumer}, which left a consumer note"
    return ""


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
    for consumer in noted_consumers(run.runs_root, run.run_id):
        noted = (
            known.at(consumer)
            if paths.comparison_key(consumer)
            else known.run(run.runs_root, consumer)
        )
        if noted is None or noted in remaining:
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
    known = _Runs()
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
