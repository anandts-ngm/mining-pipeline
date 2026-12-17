"""Plan a licence's update: rerun the steps a change reaches, every other input its sealed run.

A change is a step of the run graph (its invocation or code changed), a new sealed run (an
inversion rerun outside the graph, or every run of a chain that has run) or a raw input file or
folder (a delivery filed in the archive). What each step's last run read is taken from its
manifest: every file its input snapshot bound, and so every run folder and raw file. Runs are
one series when they share a producer: their runs root, operation and invocation file. A step's
series is its invocation's and, when the graph holds a run made from a copy of the invocation
(recorded from an earlier pairing), that copy's too. A new run replaces the runs of its series
that steps read, and a run named as ``<new run>=<earlier run>`` those of the earlier run's
series, for a rerun made from a copy of the invocation; a raw input reaches the steps whose last
run read a file under it; and a step that reads any run of a rerun step's series is rerun after
it.

Each rerun step reads the steps rerun before it through ``{"step": ...}`` references and every
other step through the run the graph holds for it. A run folder its invocation or native
specification names literally is read in the new run of its series through the chain's
``rebind``, with one exception: a native specification the rerun shares with a step it reads
whose run the update does not make (a reused step, one the changes do not reach, or one a changed
run replaces) is read as that step's run read it, each run folder it names in the run of its
series that run read, because an operation may require the specification to be the one that run
was made with. A step that read a changed series in a file neither names cannot be pointed at the
new run, and the update is refused, as it is when a folder the shared specification names is
named by the invocation too and must be read in two runs, when a step read a run no step of the
graph makes that itself read a run the update replaces (nothing would rerun it, and the step
would read it beside the new runs), when a step's last run is not sealed, or when an input its
rerun needs is missing.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.fingerprints import sha256_bytes
from mining_pipeline.core.datasets.paths import beside, comparison_key
from mining_pipeline.engine import phase_registry
from mining_pipeline.engine.chain.chain_file import (
    CHAIN_SPEC_SUFFIX,
    ChainCode,
    ChainFile,
    ChainStep,
    RunValue,
    StepRun,
    load_chain,
)
from mining_pipeline.engine.chain.run_graph import GraphStep, RunGraph, plain
from mining_pipeline.engine.input_snapshot import NATIVE_SOURCE
from mining_pipeline.engine.storage.run_inventory import (
    RunFolder,
    is_run_folder,
    read_manifest,
    succeeded,
)
from mining_pipeline.engine.storage.run_manifest import RunManifest
from mining_pipeline.strict_json import StrictJSONError, dump_json, load_json

UPDATE_FORMAT = "mining-pipeline/update-1"
#: The record an update writes beside its chain, which ``update_record`` reads after the run.
UPDATE_SUFFIX = "_update.json"


@dataclass(frozen=True)
class Producer:
    """What makes runs one series: their runs root, operation and invocation file."""

    runs_root: str
    workflow: str
    spec: str

    def describe(self) -> str:
        return f"{self.workflow} from {self.spec} in {self.runs_root}"


def _producer(runs_root: Path, workflow: str, spec: str, run_id: str | None = None) -> Producer:
    name = os.path.normcase(Path(spec).name)
    record = os.path.normcase(f".{run_id}{CHAIN_SPEC_SUFFIX}") if run_id else None
    if record and name.endswith(record):
        name = name[: -len(record)] + ".json"
    return Producer(cast(str, comparison_key(os.path.abspath(runs_root))), workflow, name)


def step_producer(step: GraphStep) -> Producer:
    return _producer(step.run.runs_root, step.workflow, str(step.spec))


class RunReader:
    """Run folders found from the paths that name them, with their manifests."""

    def __init__(self) -> None:
        self._folders: dict[str, RunFolder | None] = {}
        self._manifests: dict[RunFolder, RunManifest | None] = {}

    def named(self, text: str) -> RunFolder | None:
        """The run folder ``text`` lies in or names, if it is one."""

        key = comparison_key(text)
        if key is None:
            return None
        plain = text[4:] if text.startswith("\\\\?\\") else text
        keys, parts = Path(key).parts, Path(os.path.normpath(plain)).parts
        if len(keys) != len(parts):
            parts = keys
        ends = [index for index, part in enumerate(keys) if part == "phases"]
        if not Path(key).suffix:
            ends.append(len(keys))
        for end in ends:
            if end < 2:
                continue
            folder = os.path.join(*keys[:end])
            if folder not in self._folders:
                path = Path(*parts[:end])
                self._folders[folder] = (
                    RunFolder(path.parent, path.name) if is_run_folder(path) else None
                )
            if self._folders[folder] is not None:
                return self._folders[folder]
        return None

    def manifest(self, run: RunFolder) -> RunManifest | None:
        if run not in self._manifests:
            self._manifests[run] = read_manifest(run)
        return self._manifests[run]

    def producer(self, run: RunFolder) -> Producer | None:
        manifest = self.manifest(run)
        workflow = manifest.workflow if manifest is not None else None
        if not workflow or not isinstance(workflow.get("spec"), str):
            return None
        return _producer(run.runs_root, str(workflow["id"]), str(workflow["spec"]), run.run_id)


@dataclass
class _Step:
    """A graph step and what its last run read."""

    graph: GraphStep
    producer: Producer
    files: tuple[str, ...]
    reads: dict[RunFolder, Producer | None]


@dataclass
class UpdatePlan:
    """The chain an update writes, why each of its steps is rerun, and what it replaces."""

    graph: RunGraph
    chain_path: Path
    chain: ChainFile
    record: dict[str, Any]
    affected: dict[str, str]
    reused: dict[str, str] = field(default_factory=dict)

    @property
    def record_path(self) -> Path:
        return update_record_path(self.chain_path)


def update_record_path(chain_path: Path) -> Path:
    return chain_path.with_name(chain_path.name.removesuffix("_chain.json") + UPDATE_SUFFIX)


def chain_path(graph: RunGraph, tag: str, folder: Path | None = None) -> Path:
    name = f"{graph.prefix}_{tag}".replace("-", "_")
    return Path(folder or graph.folder) / f"{name}_chain.json"


def _strings(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in cast(dict[str, Any], value).values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _bound_entries(manifest: RunManifest) -> Iterator[tuple[str, tuple[str, ...]]]:
    """Each file the run's input snapshots hold, with the inputs it was read through."""

    for snapshot in manifest.input_snapshots:
        for entry in snapshot.entries:
            text = entry.configured_path
            if comparison_key(text) is None and entry.resolved_path:
                text = entry.resolved_path
            if comparison_key(text) is not None:
                yield text, tuple(entry.source_keys)


def _bound_files(manifest: RunManifest) -> Iterator[str]:
    for text, _keys in _bound_entries(manifest):
        yield text


def runs_read(
    run: RunFolder, manifest: RunManifest, runs: RunReader
) -> dict[RunFolder, Producer | None]:
    """The other run folders ``run`` read, each with the producer of its series."""

    reads: dict[RunFolder, Producer | None] = {}
    for text in _bound_files(manifest):
        found = runs.named(text)
        if found is not None and found != run and found not in reads:
            reads[found] = runs.producer(found)
    return reads


def _read_step(graph_step: GraphStep, runs: RunReader) -> _Step:
    run = graph_step.run.folder
    manifest = runs.manifest(run)
    if manifest is None or not succeeded(manifest):
        state = (
            "has no readable manifest"
            if manifest is None
            else f"did not succeed ({manifest.error or 'unfinished, failed or a dry run'})"
        )
        raise ValueError(
            f"step {graph_step.name}'s last run {run.run_id} in {run.runs_root} {state}; it is "
            "not sealed. Capture the pipeline again from a chain whose runs are sealed."
        )
    files = tuple(cast(str, comparison_key(text)) for text in _bound_files(manifest))
    return _Step(graph_step, step_producer(graph_step), files, runs_read(run, manifest, runs))


@dataclass
class _Changes:
    """What the changes named: steps, new runs by the series they replace, raw inputs."""

    steps: dict[str, str] = field(default_factory=dict)
    runs: dict[Producer, RunFolder] = field(default_factory=dict)
    inputs: list[Path] = field(default_factory=list)


def _chain_runs(path: Path) -> list[RunFolder]:
    chain = load_chain(path)
    try:
        state = load_json(chain.state_path, label="chain state")
    except StrictJSONError as exc:
        raise ValueError(f"chain {chain.name} has not run: {exc}") from exc
    records = state.get("steps") if isinstance(state, dict) else None
    found: list[RunFolder] = []
    for step in chain.steps:
        record = records.get(step.name) if isinstance(records, dict) else None
        data = cast(dict[str, Any], record) if isinstance(record, dict) else {}
        if data.get("state") != "succeeded" or not data.get("run_id"):
            raise ValueError(
                f"step {step.name} of chain {chain.name} is {data.get('state', 'not run')}, so "
                f"its run is not sealed{': ' + data['reason'] if data.get('reason') else ''}"
            )
        found.append(RunFolder(Path(data["runs_root"]), data["run_id"]))
    return found


def _names_a_chain(path: Path) -> bool:
    """Whether ``path`` is meant as a chain file: a ``*_chain.json`` (as ``update`` writes them),
    or a JSON object whose ``steps`` are objects with a ``run_id_stem``. Any other JSON file,
    a settings file or catalogue a step read, is a changed input like any other file; one meant
    as a chain that does not load as one is refused by :func:`_chain_runs` with its reason."""

    if path.suffix.casefold() != ".json" or not path.is_file():
        return False
    if path.name.casefold().endswith("_chain.json"):
        return True
    try:
        document = load_json(path, label="changed file")
    except StrictJSONError:
        return False
    steps = document.get("steps") if isinstance(document, dict) else None
    return (
        isinstance(steps, list)
        and bool(steps)
        and all(isinstance(step, dict) and "run_id_stem" in step for step in steps)
    )


def _run_folder(path: Path) -> RunFolder:
    return RunFolder(Path(os.path.abspath(path)).parent, path.name)


def _sealed_producer(run: RunFolder, runs: RunReader, role: str) -> Producer:
    manifest = runs.manifest(run)
    if manifest is None or not succeeded(manifest):
        raise ValueError(f"the {role} run {run.run_id} in {run.runs_root} is not sealed")
    producer = runs.producer(run)
    if producer is None:
        raise ValueError(
            f"the {role} run {run.run_id} records no operation and invocation, so the runs it "
            "replaces cannot be told"
        )
    return producer


def _paired_runs(pairing: str, runs: RunReader) -> tuple[Producer, RunFolder]:
    """The series ``<new run>=<earlier run>`` names and its new run: a run made from another
    invocation (a copy run elsewhere, say) taking the place of the earlier run's series."""

    new_text, _, old_text = pairing.partition("=")
    new, old = Path(new_text), Path(old_text)
    if not (is_run_folder(new) and is_run_folder(old)):
        raise ValueError(f"{pairing}: <new run>=<earlier run> names two run folders")
    run = _run_folder(new)
    made = _sealed_producer(run, runs, "changed")
    replaced = _sealed_producer(_run_folder(old), runs, "earlier")
    if made.workflow != replaced.workflow:
        raise ValueError(
            f"{pairing}: a run of {made.workflow} cannot replace a run of {replaced.workflow}"
        )
    return replaced, run


def _resolve_changes(named: Sequence[str], steps: dict[str, _Step], runs: RunReader) -> _Changes:
    changes = _Changes()
    for change in named:
        if change in steps:
            changes.steps[change] = "named as changed"
            continue
        path = Path(change)
        if _names_a_chain(path):
            found = _chain_runs(path)
        elif is_run_folder(path):
            found = [_run_folder(path)]
        elif path.exists():
            changes.inputs.append(Path(os.path.abspath(path)))
            continue
        elif "=" in change:
            producer, run = _paired_runs(change, runs)
            changes.runs[producer] = run
            continue
        else:
            raise ValueError(
                f"{change} names no step of the pipeline, and no run, chain, file or folder "
                f"that exists; the steps are {', '.join(steps)}"
            )
        for run in found:
            changes.runs[_sealed_producer(run, runs, "changed")] = run
    return changes


def _readers_of_input(path: Path, steps: dict[str, _Step]) -> list[str]:
    key = cast(str, comparison_key(str(path)))
    return [
        name
        for name, step in steps.items()
        if any(item == key or item.startswith(key + os.sep) for item in step.files)
    ]


def _direct(
    changes: _Changes, steps: dict[str, _Step], owners: dict[Producer, str]
) -> tuple[dict[str, str], dict[str, RunFolder]]:
    """The steps a change reaches directly, and the graph steps a new run replaces."""

    direct = dict(changes.steps)
    replaced: dict[str, RunFolder] = {}
    for producer, run in changes.runs.items():
        owner = owners.get(producer)
        if owner is not None:
            if steps[owner].graph.run.folder == run:
                raise ValueError(f"{run.run_id} is already the run the graph holds for {owner}")
            replaced[owner] = run
        readers = {
            name: old
            for name, step in steps.items()
            if name != owner
            for old, read in step.reads.items()
            if read == producer and old != run
        }
        for name, step in steps.items():
            if owner is not None and owner in step.graph.prerequisites():
                readers.setdefault(name, steps[owner].graph.run.folder)
        if not readers:
            current = [name for name, step in steps.items() if run in step.reads]
            raise ValueError(
                f"steps {', '.join(current)} already read {run.run_id}, and no other step reads "
                "its series"
                if current
                else f"no step of the pipeline read a run of the series of {run.run_id} "
                f"({producer.describe()}); capture the chains whose steps read it"
            )
        for name, old in readers.items():
            direct.setdefault(name, f"read {old.run_id}, which {run.run_id} replaces")
    for path in changes.inputs:
        readers = _readers_of_input(path, steps)
        if not readers:
            hint = next(
                (parent for parent in path.parents if _readers_of_input(parent, steps)), None
            )
            near = f"; steps read files under {hint}" if hint else ""
            raise ValueError(f"no step's last run read a file under {path}{near}")
        for name in readers:
            direct.setdefault(name, f"read files under {path}")
    return direct, replaced


def _edges(steps: dict[str, _Step], owners: dict[Producer, str]) -> dict[str, set[str]]:
    """For each step, the steps whose runs it read."""

    edges: dict[str, set[str]] = {}
    for name, step in steps.items():
        found = set(step.graph.prerequisites())
        found.update(
            owners[read] for read in step.reads.values() if read is not None and read in owners
        )
        found.discard(name)
        edges[name] = found
    return edges


def _affected(
    direct: dict[str, str], edges: dict[str, set[str]], reuse: Sequence[str], order: list[str]
) -> tuple[list[tuple[str, str]], dict[str, str]]:
    """The steps to rerun, each after every rerun step it reads, with the reason; and the
    reused steps the changes reached, which keep their runs."""

    reasons = {name: reason for name, reason in direct.items() if name not in reuse}
    held = {name: reason for name, reason in direct.items() if name in reuse}
    pending = list(reasons)
    while pending:
        source = pending.pop(0)
        for name in order:
            if source not in edges[name] or name in reasons:
                continue
            if name in reuse:
                held.setdefault(name, f"reads step {source}")
                continue
            reasons[name] = f"reads step {source}"
            pending.append(name)
    placed: list[str] = []
    while len(placed) < len(reasons):
        ready = [
            name
            for name in order
            if name in reasons
            and name not in placed
            and all(other in placed for other in edges[name] if other in reasons)
        ]
        if not ready:
            left = sorted(set(reasons) - set(placed))
            raise ValueError(f"the steps {', '.join(left)} read one another in a cycle")
        placed.append(ready[0])
    return [(name, reasons[name]) for name in placed], held


@dataclass(frozen=True)
class _Named:
    """The run folders a step's invocation, with its chain inputs, names and those its native
    specification names, each by its comparison key, the comparison key of that
    specification's file and the inputs the invocation, with its chain inputs, gives."""

    invocation: dict[str, RunFolder]
    native: dict[str, RunFolder]
    native_file: str | None
    inputs: frozenset[str] = frozenset()


def _native_path(spec: Path, invocation: object) -> Path | None:
    native = invocation.get("source_spec") if isinstance(invocation, dict) else None
    return beside(native, spec.parent) if isinstance(native, str) else None


@dataclass
class _Binding:
    """How the reruns read the other steps."""

    steps: dict[str, _Step]
    owners: dict[Producer, str]
    edges: dict[str, set[str]]
    affected: set[str]
    replaced: dict[str, RunFolder]
    external: dict[Producer, RunFolder]
    runs: RunReader
    repository: Path
    problems: list[str] = field(default_factory=list)

    def run_of(self, name: str) -> RunValue:
        if name in self.affected:
            return StepRun(step=name)
        run = self.replaced.get(name) or self.steps[name].graph.run.folder
        return run.path.as_posix()

    def value(self, item: object) -> object:
        if not isinstance(item, StepRun):
            return item
        bound = self.run_of(item.step)
        if isinstance(bound, StepRun):
            return item
        return f"{bound}/{item.path}" if item.path else bound

    def producer_of(self, value: RunValue) -> Producer | None:
        producers = self.producers_of(value)
        return producers[0] if producers else None

    def producers_of(self, value: RunValue) -> list[Producer]:
        """The producers of the series a bound value stands for: a new run paired with earlier
        runs stands for each of their series (one run may take the place of two, such as a
        line fit with its ensembles replacing a fit and an ensemble made from it)."""

        if isinstance(value, StepRun):
            return [self.steps[value.step].producer]
        run = self.runs.named(value)
        if run is None:
            return []
        key = comparison_key(str(run.path))
        paired = [
            producer
            for producer, new in self.external.items()
            if comparison_key(str(new.path)) == key
        ] + [
            self.steps[owner].producer
            for owner, new in self.replaced.items()
            if comparison_key(str(new.path)) == key
        ]
        if paired:
            return paired
        own = self.runs.producer(run)
        return [own] if own is not None else []

    def named_runs(self, step: GraphStep) -> _Named:
        """The run folders the step's invocation, with its chain inputs, and its native
        specification name, as the chain runner will hand them to the run."""

        nothing = _Named({}, {}, None)
        spec = beside(step.spec, self.repository)
        if not spec.is_file():
            return nothing
        try:
            invocation = load_json(spec, label="invocation")
        except StrictJSONError as exc:
            self.problems.append(f"step {step.name}: its invocation cannot be read: {exc}")
            return nothing
        current = invocation.get("inputs", {}) if isinstance(invocation, dict) else None
        if not isinstance(current, dict):
            self.problems.append(f"step {step.name}: its invocation {spec} is no JSON object")
            return nothing
        given = step.model_dump(mode="json")["inputs"]
        inputs: dict[str, Any] = {**cast(dict[str, Any], current), **given}
        merged = {**cast(dict[str, Any], invocation), "inputs": inputs}
        native_path = _native_path(spec, merged)
        native: object = None
        if native_path is not None:
            try:
                native = load_json(native_path, label="native spec")
            except StrictJSONError as exc:
                self.problems.append(f"step {step.name}: its native specification: {exc}")
        return _Named(
            self._folders(merged),
            self._folders(native),
            comparison_key(str(native_path)) if native_path is not None else None,
            frozenset(inputs),
        )

    def _folders(self, document: object) -> dict[str, RunFolder]:
        named = (self.runs.named(text) for text in _strings(document))
        return {cast(str, comparison_key(str(run.path))): run for run in named if run is not None}

    def native_file(self, step: GraphStep) -> str | None:
        """The comparison key of the native specification the step's invocation names; None
        when it names none or cannot be read."""

        spec = beside(step.spec, self.repository)
        try:
            path = _native_path(spec, load_json(spec, label="invocation"))
        except StrictJSONError:
            return None
        return comparison_key(str(path)) if path is not None else None

    def reads_of(self, name: str) -> dict[RunFolder, Producer | None]:
        """What the run the reruns read for step ``name`` read: its changed run's, else its
        sealed run's."""

        run = self.replaced.get(name)
        if run is None:
            return self.steps[name].reads
        return runs_read(run, cast(RunManifest, self.runs.manifest(run)), self.runs)

    def sharing(self, step: _Step, native_file: str | None) -> list[str]:
        """The steps ``step`` reads that share its native specification and whose runs this
        update does not make."""

        if native_file is None:
            return []
        return [
            name
            for name in self.steps
            if name in self.edges[step.graph.name]
            and name not in self.affected
            and self.native_file(self.steps[name].graph) == native_file
        ]

    def rebind(self, step: _Step) -> tuple[dict[str, RunValue], dict[str, RunValue]]:
        """The run folders the rerun reads in place of those its invocation names, as the chain
        binds them and as the graph keeps them."""

        named = self.named_runs(step.graph)
        folders: dict[str, tuple[str, RunValue | None, Producer | None]] = {}
        for key, run in (named.invocation | named.native).items():
            folders[key] = (run.path.as_posix(), None, self.runs.producer(run))
        for folder, given in step.graph.rebind.items():
            key = cast(str, comparison_key(folder))
            folders[key] = (folder, given, self.producer_of(given))
        sharing = self.sharing(step, named.native_file)
        read: dict[str | Producer, dict[str, RunFolder]] = {}
        for name in sharing:
            for run, producer in self.reads_of(name).items():
                if producer is not None:
                    key = cast(str, comparison_key(str(run.path)))
                    read.setdefault(self.series(producer), {})[key] = run
        bound: dict[str, RunValue] = {}
        kept: dict[str, RunValue] = dict(step.graph.rebind)
        for key, (folder, given, producer) in folders.items():
            if producer is None or self.series(producer) == step.graph.name:
                continue
            owner = self.owners.get(producer)
            if owner is not None and owner in self.affected:
                bound[folder] = kept[folder] = StepRun(step=owner)
            elif owner is not None and owner in self.replaced:
                bound[folder] = self.replaced[owner].path.as_posix()
                kept[folder] = StepRun(step=owner)
            elif producer in self.external:
                bound[folder] = kept[folder] = self.external[producer].path.as_posix()
            elif given is not None:
                bound[folder] = cast(RunValue, self.value(given))
            if key in named.native and (runs := read.get(self.series(producer))):
                # The graph keeps the binding above: once the sharing steps rerun too, they
                # read the series' new run again, as the step does.
                self.as_shared(step, folder, key in named.invocation, sharing, runs, bound)
        return bound, kept

    def as_shared(
        self,
        step: _Step,
        folder: str,
        in_invocation: bool,
        sharing: list[str],
        runs: dict[str, RunFolder],
        bound: dict[str, RunValue],
    ) -> None:
        """Bind ``folder``, named in the native specification the step shares with the steps
        ``sharing``, to the run of its series their runs read in its place. An operation may
        require that one specification be the one a run it reads was made with (a drill
        package and its drill calculation), so the specification is read as those runs read
        it even where its folder's series is rerun."""

        current = bound.get(folder, folder)
        reads = self.runs.named(current) if isinstance(current, str) else None
        if reads is not None and comparison_key(str(reads.path)) in runs:
            return
        if len(runs) != 1:
            return
        (run,) = runs.values()
        if in_invocation:
            names = ", ".join(sharing)
            self.problems.append(
                f"step {step.graph.name} names {Path(folder).name} in its invocation and in the "
                f"native specification it shares with step {names}, whose run read "
                f"{run.run_id} in its place; one rebind serves both files, so the specification "
                f"cannot be read as that run read it: name {names} as changed too, or name the "
                "run in one of the two files only"
            )
            return
        bound[folder] = run.path.as_posix()

    def series(self, producer: Producer) -> str | Producer:
        """The step whose runs the producer makes, or the producer itself when no step does."""

        return self.owners.get(producer, producer)

    def changed(self) -> set[str | Producer]:
        return {*self.affected, *self.replaced, *self.external}

    def superseded(self, run: RunFolder, producer: Producer | None) -> bool:
        """Whether this update replaces ``run``: a run of a rerun step's series, or an earlier
        run of a series a changed run replaces."""

        if producer is None:
            return False
        series = self.series(producer)
        if series not in self.changed():
            return False
        new = self.replaced.get(series) if isinstance(series, str) else self.external.get(series)
        return run != new

    def check(self, step: _Step, bound: dict[str, RunValue]) -> None:
        changed = self.changed()
        covered = {
            self.series(producer)
            for value in bound.values()
            for producer in self.producers_of(value)
        }
        covered |= {
            ref.step
            for ref in step.graph.references()
            if ref.step in self.affected or ref.step in self.replaced
        }
        for run, producer in step.reads.items():
            if producer is None or self.series(producer) == step.graph.name:
                continue
            if self.series(producer) in changed and self.series(producer) not in covered:
                if self.through_dropped_inputs(step, run):
                    continue
                self.problems.append(
                    f"step {step.graph.name} read {run.run_id} ({producer.describe()}) through "
                    "a file that neither its invocation nor its native specification names, so "
                    "the update cannot point it at the new run"
                )

    def through_dropped_inputs(self, step: _Step, run: RunFolder) -> bool:
        """Whether the step's last run read ``run`` only through inputs its operation no longer
        declares. An operation refuses an input it does not declare, so its rerun cannot read
        ``run`` that way: the reading went with the input (the 3-D view stopped taking the
        ground images' runs on 9 December 2026, say), rather than through a file the update
        cannot see. An input still declared but no longer given is not enough, since an
        operation may find a run another way where an input is left out."""

        try:
            declared = set(phase_registry.operation_spec(step.graph.workflow).input_keys)
        except ValueError, ImportError:
            return False
        through = self._read_through(step, run)
        return bool(through) and all(keys and not set(keys) & declared for keys in through)

    def no_longer_given(self, step: _Step, run: RunFolder) -> bool:
        """Whether the rerun of ``step`` is given, by name, every input its last run read
        ``run`` through, and neither those inputs nor its native specification name ``run``
        any more (a view whose graph now gives ``hole_value_runs: []`` after the valuations were
        switched off), nor any run they name read it. Such a rerun cannot read ``run``. The
        native specification is given whole, so what the last run read through it, it reads
        again only where the specification still names it (a drill calculation's value run,
        which the processing standard leaves unbound while economics is off). An input that is
        merely left out is not enough, since the operation may then find the run another way;
        and a run still named that read ``run`` may lead the operation back to it."""

        named = self.named_runs(step.graph)
        key = comparison_key(str(run.path))
        if key in named.invocation or key in named.native:
            return False
        seen: set[RunFolder] = set()
        if any(
            self._read_by(folder, run, seen)
            for folder in (named.invocation | named.native).values()
        ):
            return False
        given = named.inputs | ({NATIVE_SOURCE} if named.native_file is not None else set())
        through = self._read_through(step, run)
        return bool(through) and all(keys and set(keys) <= given for keys in through)

    def _read_by(self, folder: RunFolder, run: RunFolder, seen: set[RunFolder]) -> bool:
        """Whether ``folder`` read ``run``, itself or through the runs it read; ``seen`` holds
        the runs already followed, which did not."""

        seen.add(folder)
        manifest = self.runs.manifest(folder)
        if manifest is None:
            return False
        return any(
            read == run or (read not in seen and self._read_by(read, run, seen))
            for read in runs_read(folder, manifest, self.runs)
        )

    def _read_through(self, step: _Step, run: RunFolder) -> list[tuple[str, ...]]:
        """The inputs through which each file of ``run`` that the step's last run bound came."""

        manifest = self.runs.manifest(step.graph.run.folder)
        if manifest is None:
            return []
        return [keys for text, keys in _bound_entries(manifest) if self.runs.named(text) == run]

    def stale(self, step: _Step) -> None:
        """Refuse a run the step read that no step of the pipeline makes when it read, itself or
        through other such runs, a run this update replaces: no rerun can bring it up to date,
        and a step that reads it beside the new runs would mix the two. A rerun no longer given
        that run is not refused."""

        rerun = step.graph.name in self.affected
        for run, producer in step.reads.items():
            if producer is None or producer in self.owners or producer in self.external:
                continue
            if (through := self._replaced_under(run, set())) is not None:
                if rerun and self.no_longer_given(step, run):
                    continue
                self.problems.append(
                    f"step {step.graph.name} read {run.run_id} ({producer.describe()}), which "
                    f"read {through.run_id} that this update replaces, and no step of the "
                    f"pipeline makes {run.run_id}'s series; capture the chain that made it, or "
                    f"pair a rerun of it with --changed <new run>={run.path.as_posix()}"
                )

    def _replaced_under(self, run: RunFolder, seen: set[RunFolder]) -> RunFolder | None:
        seen.add(run)
        manifest = self.runs.manifest(run)
        if manifest is None:
            return None
        for read, producer in runs_read(run, manifest, self.runs).items():
            if read in seen:
                continue
            if self.superseded(read, producer):
                return read
            # A run a step makes is that step's to bring up to date; only runs no step makes are
            # followed further.
            owned = producer is not None and (producer in self.owners or producer in self.external)
            if not owned and (found := self._replaced_under(read, seen)) is not None:
                return found
        return None

    def missing(self, step: GraphStep, inputs: dict[str, Any], bound: dict[str, Any]) -> None:
        for label, value in (("configuration", step.config), ("invocation", step.spec)):
            if not beside(value, self.repository).is_file():
                self.problems.append(f"step {step.name}: its {label} {value} is missing")
        rebound = {comparison_key(folder) for folder in bound}
        for text in (*_strings(inputs), *(v for v in bound.values() if isinstance(v, str))):
            key = comparison_key(text)
            if key is None or any(key.startswith(f"{old}{os.sep}") for old in rebound if old):
                continue
            if key not in rebound and not Path(text).exists():
                self.problems.append(f"step {step.name}: its input {text} is missing")


def _ordered_owners(steps: dict[str, _Step], runs: RunReader) -> dict[Producer, str]:
    owners: dict[Producer, str] = {}
    for name, step in steps.items():
        if step.producer in owners:
            raise ValueError(
                f"steps {owners[step.producer]} and {name} run one operation from one invocation "
                "in one runs root, so their runs cannot be told apart; keep one in the graph"
            )
        owners[step.producer] = name
    # A step's last run may come from a copy of its invocation: recording an update that paired
    # a rerun made elsewhere (``<new run>=<earlier run>``, a run on another machine) makes that
    # run the step's. The copy's series is then the step's too, so a step that reads one of its
    # runs reads this step, and is pointed at the step's rerun.
    for name, step in steps.items():
        made_by = runs.producer(step.graph.run.folder)
        if made_by is not None:
            owners.setdefault(made_by, name)
    return owners


def plan_update(
    graph: RunGraph,
    changed: Sequence[str],
    *,
    tag: str,
    reuse: Sequence[str] = (),
    commit: str | None,
    folder: Path | None = None,
) -> UpdatePlan:
    """The chain that reruns what ``changed`` reaches, and the record of what it replaces."""

    if not changed:
        raise ValueError("name at least one changed step, run, chain or input with --changed")
    runs = RunReader()
    steps = {step.name: _read_step(step, runs) for step in graph.steps}
    for name in reuse:
        if name not in steps:
            raise ValueError(f"--reuse names {name}, which is no step of the pipeline")
    owners = _ordered_owners(steps, runs)
    changes = _resolve_changes(changed, steps, runs)
    if clash := sorted(set(changes.steps) & set(reuse)):
        raise ValueError(f"{', '.join(clash)} cannot be both changed and reused")
    direct, replaced = _direct(changes, steps, owners)
    order = [step.name for step in graph.steps]
    edges = _edges(steps, owners)
    affected, held = _affected(direct, edges, reuse, order)
    if not affected:
        raise ValueError("the changes reach no step that is not reused; nothing to rerun")
    if both := sorted({name for name, _ in affected} & set(replaced)):
        raise ValueError(
            f"{', '.join(both)} would both take a changed run and be rerun; name one of the two"
        )
    external = {p: run for p, run in changes.runs.items() if p not in owners}
    binding = _Binding(
        steps,
        owners,
        edges,
        {name for name, _ in affected},
        replaced,
        external,
        runs,
        graph.repository,
    )
    chain_steps: list[ChainStep] = []
    kept_rebinds: dict[str, dict[str, Any]] = {}
    for name, _reason in affected:
        step = steps[name]
        inputs = {
            key: [binding.value(item) for item in value]
            if isinstance(value, list)
            else binding.value(value)
            for key, value in step.graph.inputs.items()
        }
        bound, kept = binding.rebind(step)
        binding.check(step, bound)
        binding.missing(step.graph, inputs, bound)
        kept_rebinds[name] = {
            key: value.model_dump(mode="json") if isinstance(value, StepRun) else value
            for key, value in kept.items()
        }
        fields = step.graph.model_dump(exclude={"run", "chain", "run_id_stem", "inputs", "rebind"})
        fields["needs"] = [need for need in step.graph.needs if need in binding.affected]
        chain_steps.append(
            ChainStep(
                **fields,
                run_id_stem=f"{step.graph.run_id_stem}-{tag}",
                inputs=inputs,
                rebind=bound,
            )
        )
    for name, step in steps.items():
        if name not in reuse:
            binding.stale(step)
    if binding.problems:
        raise ValueError("the update is refused:\n- " + "\n- ".join(binding.problems))
    path = chain_path(graph, tag, folder)
    if path.exists():
        raise ValueError(f"{path} exists; choose another --tag")
    chain = ChainFile(
        name=f"{graph.prefix}-{tag}",
        code=ChainCode(
            repository=graph.repository,
            commit=commit,
            snapshots=graph.snapshots if commit else None,
        ),
        logs=graph.logs,
        min_free_memory_gb=graph.min_free_memory_gb,
        steps=tuple(chain_steps),
    )
    record = {
        "format": UPDATE_FORMAT,
        "written_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "chain": path.as_posix(),
        "tag": tag,
        "commit": commit,
        "changed": list(changed),
        "affected": dict(affected),
        "reused": held,
        "replaced_steps": {name: run.path.as_posix() for name, run in replaced.items()},
        "replaced": _replaced_runs(steps, binding, kept_rebinds, affected, changes),
        "rebind": kept_rebinds,
        # The run each step the update advances held when it was planned: recording refuses a
        # step the graph has since moved to another run, so an old update cannot undo a newer.
        "graph_runs": {
            step.name: step.run.folder.path.as_posix()
            for step in graph.steps
            if step.name in {name for name, _ in affected} or step.name in replaced
        },
    }
    return UpdatePlan(graph, path, chain, record, dict(affected), held)


def _replaced_runs(
    steps: dict[str, _Step],
    binding: _Binding,
    rebinds: dict[str, dict[str, Any]],
    affected: Iterable[tuple[str, str]],
    changes: _Changes,
) -> list[dict[str, Any]]:
    """Each earlier run the update supersedes, and the step or run that supersedes it."""

    found: dict[str, dict[str, Any]] = {}

    def add(old: RunFolder, by: dict[str, str]) -> None:
        found.setdefault(cast(str, comparison_key(str(old.path))), {"run": old.path, "by": by})

    rerun = {name for name, _reason in affected}
    for name in rerun:
        add(steps[name].graph.run.folder, {"step": name})
    for name, run in binding.replaced.items():
        add(steps[name].graph.run.folder, {"run": run.path.as_posix()})
    for rebind in rebinds.values():
        for folder, value in rebind.items():
            old = binding.runs.named(folder)
            if old is None or not isinstance(value, dict):
                continue
            if by := binding.replaced.get(value["step"]):
                add(old, {"run": by.path.as_posix()})
            elif value["step"] in rerun:
                add(old, {"step": value["step"]})
            # A rebind onto a step this update does not rerun is kept from the earlier update
            # that made the step's run, which recorded what that run superseded.
    for producer, run in changes.runs.items():
        for step in steps.values():
            for old, read in step.reads.items():
                if read == producer and old != run:
                    add(old, {"run": run.path.as_posix()})
    return [{"run": item["run"].as_posix(), "by": item["by"]} for item in found.values()]


def write_update(plan: UpdatePlan) -> None:
    """Write the chain and, beside it, the record of the update."""

    plan.chain_path.parent.mkdir(parents=True, exist_ok=True)
    chain = dump_json(plain(plan.chain)).encode("utf-8")
    atomic_bytes(plan.chain_path, chain)
    # Recording refuses a chain changed after it was planned (``update_record``).
    record = {**plan.record, "chain_sha256": sha256_bytes(chain)}
    atomic_bytes(plan.record_path, dump_json(record).encode("utf-8"))
