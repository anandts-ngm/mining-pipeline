"""Plan a licence's update: rerun the steps a change reaches, every other input its sealed run.

A change is a step of the run graph (its invocation or code changed), a new sealed run (an
inversion rerun outside the graph, or every run of a chain that has run) or a raw input file or
folder (a delivery filed in the archive). What each step's last run read is taken from its
manifest: every file its input snapshot bound, and so every run folder and raw file. Runs are
one series when they share a producer: their runs root, operation and invocation file. A new run
replaces the runs of its series that steps read, and a run named as ``<new run>=<earlier run>``
those of the earlier run's series, for a rerun made from a copy of the invocation; a raw input
reaches the steps whose last run read a file under it; and a step that reads any run of a rerun
step's series is rerun after it.

Each rerun step reads the steps rerun before it through ``{"step": ...}`` references and every
other step through the run the graph holds for it. A run folder its invocation or native
specification names literally is read in the new run of its series through the chain's
``rebind``. A step that read a changed series in a file neither names cannot be pointed at the
new run, and the update is refused, as it is when a step's last run is not sealed or an input
its rerun needs is missing.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.paths import beside, comparison_key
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


class _Runs:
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


def _read_step(graph_step: GraphStep, runs: _Runs) -> _Step:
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
    files: list[str] = []
    reads: dict[RunFolder, Producer | None] = {}
    for snapshot in manifest.input_snapshots:
        for entry in snapshot.entries:
            text = entry.configured_path
            if comparison_key(text) is None and entry.resolved_path:
                text = entry.resolved_path
            key = comparison_key(text)
            if key is None:
                continue
            files.append(key)
            found = runs.named(text)
            if found is not None and found != run and found not in reads:
                reads[found] = runs.producer(found)
    return _Step(graph_step, step_producer(graph_step), tuple(files), reads)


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


def _run_folder(path: Path) -> RunFolder:
    return RunFolder(Path(os.path.abspath(path)).parent, path.name)


def _sealed_producer(run: RunFolder, runs: _Runs, role: str) -> Producer:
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


def _paired_runs(pairing: str, runs: _Runs) -> tuple[Producer, RunFolder]:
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


def _resolve_changes(named: Sequence[str], steps: dict[str, _Step], runs: _Runs) -> _Changes:
    changes = _Changes()
    for change in named:
        if change in steps:
            changes.steps[change] = "named as changed"
            continue
        path = Path(change)
        if path.suffix.casefold() == ".json" and path.is_file():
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


@dataclass
class _Binding:
    """How the reruns read the other steps."""

    steps: dict[str, _Step]
    owners: dict[Producer, str]
    affected: set[str]
    replaced: dict[str, RunFolder]
    external: dict[Producer, RunFolder]
    runs: _Runs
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
        if isinstance(value, StepRun):
            return self.steps[value.step].producer
        run = self.runs.named(value)
        if run is None:
            return None
        # A new run paired with an earlier one stands for the earlier run's series.
        key = comparison_key(str(run.path))
        for producer, new in self.external.items():
            if comparison_key(str(new.path)) == key:
                return producer
        return self.runs.producer(run)

    def named_runs(self, step: GraphStep) -> set[RunFolder]:
        """The run folders the step's invocation, with its chain inputs, and its native
        specification name, as the chain runner will hand them to the run."""

        spec = beside(step.spec, self.repository)
        if not spec.is_file():
            return set()
        try:
            invocation = load_json(spec, label="invocation")
        except StrictJSONError as exc:
            self.problems.append(f"step {step.name}: its invocation cannot be read: {exc}")
            return set()
        current = invocation.get("inputs", {}) if isinstance(invocation, dict) else None
        if not isinstance(current, dict):
            self.problems.append(f"step {step.name}: its invocation {spec} is no JSON object")
            return set()
        given = step.model_dump(mode="json")["inputs"]
        merged = {**cast(dict[str, Any], invocation), "inputs": {**current, **given}}
        documents: list[object] = [merged]
        native = merged.get("source_spec")
        if isinstance(native, str):
            try:
                documents.append(load_json(beside(native, spec.parent), label="native spec"))
            except StrictJSONError as exc:
                self.problems.append(f"step {step.name}: its native specification: {exc}")
        named = {self.runs.named(text) for document in documents for text in _strings(document)}
        return {run for run in named if run is not None}

    def rebind(self, step: _Step) -> tuple[dict[str, RunValue], dict[str, RunValue]]:
        """The run folders the rerun reads in place of those its invocation names, as the chain
        binds them and as the graph keeps them."""

        folders: dict[str, tuple[str, RunValue | None, Producer | None]] = {}
        for run in self.named_runs(step.graph):
            key = cast(str, comparison_key(str(run.path)))
            folders[key] = (run.path.as_posix(), None, self.runs.producer(run))
        for folder, given in step.graph.rebind.items():
            key = cast(str, comparison_key(folder))
            folders[key] = (folder, given, self.producer_of(given))
        bound: dict[str, RunValue] = {}
        kept: dict[str, RunValue] = dict(step.graph.rebind)
        for folder, given, producer in folders.values():
            if producer is None or producer == step.producer:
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
        return bound, kept

    def check(self, step: _Step, bound: dict[str, RunValue]) -> None:
        changed = {self.steps[name].producer for name in self.affected | set(self.replaced)}
        changed |= set(self.external)
        covered = {self.producer_of(value) for value in bound.values()}
        covered |= {
            self.steps[ref.step].producer
            for ref in step.graph.references()
            if ref.step in self.affected or ref.step in self.replaced
        }
        for run, producer in step.reads.items():
            if producer is None or producer == step.producer:
                continue
            if producer in changed and producer not in covered:
                self.problems.append(
                    f"step {step.graph.name} read {run.run_id} ({producer.describe()}) through "
                    "a file that neither its invocation nor its native specification names, so "
                    "the update cannot point it at the new run"
                )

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


def _ordered_owners(steps: dict[str, _Step]) -> dict[Producer, str]:
    owners: dict[Producer, str] = {}
    for name, step in steps.items():
        if step.producer in owners:
            raise ValueError(
                f"steps {owners[step.producer]} and {name} run one operation from one invocation "
                "in one runs root, so their runs cannot be told apart; keep one in the graph"
            )
        owners[step.producer] = name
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
    runs = _Runs()
    steps = {step.name: _read_step(step, runs) for step in graph.steps}
    for name in reuse:
        if name not in steps:
            raise ValueError(f"--reuse names {name}, which is no step of the pipeline")
    owners = _ordered_owners(steps)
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
        steps, owners, {name for name, _ in affected}, replaced, external, runs, graph.repository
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
    atomic_bytes(plan.chain_path, dump_json(plain(plan.chain)).encode("utf-8"))
    atomic_bytes(plan.record_path, dump_json(plan.record).encode("utf-8"))
