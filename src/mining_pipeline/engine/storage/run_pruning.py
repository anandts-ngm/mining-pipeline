"""Prune superseded runs under work roots: keep what is wanted and all it reads, delete the rest.

The runs to keep start from those named (by run id or folder), the latest successful run of each
step of the given chains, the runs the given configurations and invocations name, and any run
whose lock is held by a running process. Every run a kept run read is kept in turn, followed
through its manifest (the predecessors it recorded, the run folders its operation recorded and
the files its input snapshot bound) and the ``Operation_*.json`` records of its sealed phases, to
any depth and across work roots. A run is also kept while a run that will remain reads it: one
in the same runs root that recorded it, or one anywhere that left a consumer note in it
(``run_manifest.record_consumer``).

Everything else under the work roots is deleted, readers before the runs they read, and only on
request: without it the plan is only listed. Each deletion is checked again just before it, and
logged with its size. Only run folders are ever deleted; runs roots, locks, caches, raw inputs and
code snapshots stay.
"""

from __future__ import annotations

import os
import shutil
import stat
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from mining_pipeline.core.datasets import paths
from mining_pipeline.core.datasets.run_artifacts import has_symlink_component
from mining_pipeline.engine.chain.chain_file import CHAIN_SPEC_SUFFIX, Chain
from mining_pipeline.engine.chain.code import locate_code
from mining_pipeline.engine.storage.run_inventory import (
    MANIFEST_NAME,
    RunFolder,
    find_runs_roots,
    is_run_folder,
    other_folders,
    run_succeeded,
    runs_in,
    series_number,
)
from mining_pipeline.engine.storage.run_manifest import bound_run_folders, noted_consumers
from mining_pipeline.engine.storage.run_storage import read_execution_lock
from mining_pipeline.strict_json import StrictJSONError, parse_json

#: The records a sealed phase keeps of what its operation was asked to read.
_OPERATION_RECORDS = (
    "Operation_Invocation.json",
    "Operation_Spec.json",
    "Operation_Native_Spec.json",
)
#: A specification larger than this is no hand-written invocation; it is skipped with a warning.
_LARGEST_SPECIFICATION = 64 * 1024**2
_EXTENDED_PREFIX = "\\\\?\\"


def _key(text: str) -> str | None:
    """A path's spelling for comparison: absolute, normalised, case-folded where the platform
    folds case, without Windows' extended-length prefix. None for text that is no absolute path."""

    if not text or len(text) > 4096 or "\n" in text:
        return None
    if text.startswith(_EXTENDED_PREFIX):
        text = text[len(_EXTENDED_PREFIX) :]
        if text[:4].casefold() == "unc\\":
            text = "\\\\" + text[4:]
    if not os.path.isabs(text):
        return None
    return os.path.normcase(os.path.normpath(text))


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


class _Runs:
    """Every run known so far, by run folder and by run id, and the runs roots they lie in."""

    def __init__(self) -> None:
        self.folders: dict[str, RunFolder] = {}
        self.by_id: dict[str, list[RunFolder]] = {}
        self.roots: set[str] = set()
        #: Every known runs root followed by a separator, to reject other paths quickly.
        self._prefixes: tuple[str, ...] = ()

    def add_root(self, root: Path) -> None:
        key = _key(str(Path(os.path.abspath(root))))
        if key is None or key in self.roots:
            return
        self.roots.add(key)
        self._prefixes = (*self._prefixes, key.rstrip(os.sep) + os.sep)
        for run in runs_in(root):
            run_key = cast(str, _key(str(run.path)))
            self.folders[run_key] = run
            self.by_id.setdefault(run.run_id, []).append(run)

    def at(self, text: str) -> RunFolder | None:
        """The known run whose folder holds the path ``text``."""

        key = _key(text)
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
        return self.folders.get(cast(str, _key(str(Path(os.path.abspath(runs_root)) / run_id))))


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

    def as_dict(self) -> dict[str, Any]:
        return {
            "run": str(self.run.path),
            "run_id": self.run.run_id,
            "outcome": self.outcome,
            "size_bytes": self.size_bytes,
            "shared_bytes": self.shared_bytes,
            "decision": "keep" if self.keep else "delete",
            "reasons": self.keep or ["nothing kept reads it and no remaining run binds it"],
        }


@dataclass
class PrunePlan:
    roots: list[Path]
    runs_roots: list[Path]
    runs: dict[RunFolder, PrunedRun]
    #: The runs to delete, each before every run it reads.
    order: list[RunFolder]
    readers: dict[RunFolder, set[RunFolder]]
    left: list[Path]
    scanned: list[Path]
    warnings: list[str]

    def as_dict(self) -> dict[str, Any]:
        kept = [entry for entry in self.runs.values() if entry.keep]
        doomed = [self.runs[run] for run in self.order]
        return {
            "roots": [str(root) for root in self.roots],
            "runs_roots": [str(root) for root in self.runs_roots],
            "specifications_scanned": len(self.scanned),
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


def _size(path: Path) -> tuple[int, int]:
    total = shared = 0
    for folder, _folders, files in os.walk(paths.windows_long_path(path, resolve=False)):
        for name in files:
            try:
                status = os.stat(os.path.join(folder, name), follow_symlinks=False)
            except OSError:
                continue
            total += status.st_size
            if status.st_nlink > 1:
                shared += status.st_size
    return total, shared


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
    for document in documents:
        for text in _strings(document):
            hit = runs.at(text)
            if hit is not None:
                found.add(hit)
            found.update(runs.by_id.get(text, ()))
    found.discard(run)
    return found


def _specification_files(sources: Sequence[Path], runs_roots: Sequence[Path]) -> list[Path]:
    inside = [cast(str, _key(str(root))) for root in runs_roots]
    files: list[Path] = []
    for source in sources:
        candidates = [source] if source.is_file() else sorted(source.rglob("*.json"))
        for path in candidates:
            key = cast(str, _key(str(path.absolute())))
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
        work_root = cast(str, _key(str(Path(os.path.abspath(chain.work_root(step))))))
        for root in runs_roots:
            root_key = cast(str, _key(str(root)))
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


def plan_prune(
    roots: Sequence[Path],
    *,
    keep: Sequence[str] = (),
    chains: Sequence[Chain] = (),
    specifications: Sequence[Path] = (),
) -> PrunePlan:
    """What pruning ``roots`` keeps and deletes, and why. Nothing is changed."""

    roots = [Path(os.path.abspath(root)) for root in roots]
    for root in roots:
        if not root.is_dir():
            raise ValueError(f"{root} is no folder")
        if any(is_run_folder(folder) for folder in (root, *root.parents)):
            raise ValueError(f"{root} lies inside a run folder; give the work root that holds it")
    warnings: list[str] = []
    runs_roots = sorted({found for root in roots for found in find_runs_roots(root)})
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
    sources = [path for chain in chains for path in _chain_sources(chain)]
    for chain in chains:
        seeds.extend(_chain_seeds(chain, runs_roots))
    scanned = _specification_files([*sources, *specifications], runs_roots)
    for path in scanned:
        try:
            if path.stat().st_size > _LARGEST_SPECIFICATION:
                warnings.append(f"{path} is too large for a specification and was not read")
                continue
        except OSError:
            continue
        document = _read_json(path)
        if document is None:
            warnings.append(f"{path} could not be read as JSON")
            continue
        for text in _strings(document):
            relative = None if _key(text) else os.path.join(path.parent, text)
            for hit in (known.at(text), known.at(relative) if relative else None):
                if hit is not None:
                    seeds.append((hit, f"named by {path}"))
            seeds.extend((run, f"named by {path}") for run in known.by_id.get(text, ()))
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
    for run in inside:
        reads_of(run)
    readers: dict[RunFolder, set[RunFolder]] = {run: set() for run in inside}
    for reader in inside:
        for read in reads[reader]:
            if read in readers:
                readers[read].add(reader)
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
    for entry in entries.values():
        entry.size_bytes, entry.shared_bytes = _size(entry.run.path)
    doomed = inside - set(kept)
    return PrunePlan(
        roots=roots,
        runs_roots=runs_roots,
        runs=entries,
        order=_readers_first(doomed, readers),
        readers=readers,
        left=[folder for runs_root in runs_roots for folder in other_folders(runs_root)],
        scanned=scanned,
        warnings=list(dict.fromkeys(warnings)),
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
        noted = known.at(consumer) if _key(consumer) else known.run(run.runs_root, consumer)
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


def _remove(path: Path) -> None:
    def writable_again(function: Any, name: str, _error: BaseException) -> None:
        os.chmod(name, stat.S_IWRITE)
        function(name)

    shutil.rmtree(paths.windows_long_path(path, resolve=False), onexc=writable_again)


def _refusal(run: RunFolder, plan: PrunePlan, remaining: set[RunFolder], known: _Runs) -> str:
    """Why ``run`` may not be deleted now, after the runs before it were; "" when it may."""

    if not is_run_folder(run.path) or has_symlink_component(run.path):
        return "it is no plain run folder"
    if os.path.isjunction(run.path):
        return "it is a junction"
    lock = read_execution_lock(run.runs_root)
    if lock is not None and lock.running and lock.run_id == run.run_id:
        return f"its lock is held: {lock.describe()}"
    still = sorted(reader for reader in plan.readers[run] if reader in remaining)
    if still:
        return f"{still[0].run_id} still reads it and was not deleted"
    for consumer in noted_consumers(run.runs_root, run.run_id):
        noted = known.at(consumer) if _key(consumer) else known.run(run.runs_root, consumer)
        if noted is None or noted in remaining:
            return f"{consumer} still binds it"
    return ""


def execute_prune(plan: PrunePlan, log: Path) -> list[dict[str, Any]]:
    """Delete the plan's runs, readers first, logging each with its size; return what was done.

    Each run is checked again just before it is deleted: a run whose lock is now held, which a
    reader that could not be deleted still reads, or which a run has since noted it binds, stays.
    """

    known = _Runs()
    for runs_root in plan.runs_roots:
        known.add_root(runs_root)
    # Runs that still exist: everything kept, and every planned deletion not yet done.
    remaining = set(plan.runs)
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
            refusal = _refusal(run, plan, remaining - {run}, known)
            if refusal:
                action, detail = "refused", refusal
            else:
                try:
                    _remove(run.path)
                except OSError as exc:
                    action, detail = "failed", f"{type(exc).__name__}: {exc}"
                else:
                    gone = not paths.accessible_path(run.path, resolve=False).exists()
                    action, detail = ("deleted", "") if gone else ("failed", "the folder remains")
            if action == "deleted":
                remaining.discard(run)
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
