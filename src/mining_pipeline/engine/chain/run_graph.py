"""A licence's run graph: every step of its processing named once, with the run it last sealed.

The graph is captured from chains that have run, so nobody writes it by hand. Each step is kept as
its chain declares it (configuration, operation, invocation, work root, the inputs it takes from
other steps and the run folders it reads in place of those its invocation names), with the stem
its runs are numbered from, without the tag of the chain that ran it, and the step's latest
successful run in its runs root. Capturing a later chain into the same graph replaces the steps
it reran and adds the others. An update (``engine/chain/update.py``) reads the graph to write the
next chain.

The graph lives in ``config/pipelines/<licence>.json``, local and outside version control like
every licence configuration; the code reads whichever file it is given.
"""

from __future__ import annotations

import fnmatch
import os
from collections import Counter
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path, PurePath
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, model_validator

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.paths import comparison_key
from mining_pipeline.engine.chain.chain_file import Chain, ChainStep, StepName, load_chain
from mining_pipeline.engine.chain.code import CodeFolder, locate_code
from mining_pipeline.engine.storage.run_inventory import (
    RunFolder,
    latest_successful_run,
    run_succeeded,
)
from mining_pipeline.strict_json import StrictJSONError, dump_json, load_json

GRAPH_FORMAT = "mining-pipeline/run-graph-1"
#: Where each licence's graph is, named by the licence with underscores.
PIPELINES = Path("config/pipelines")


class SealedRun(BaseModel):
    """A step's latest successful run."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: str
    runs_root: Path

    @property
    def folder(self) -> RunFolder:
        return RunFolder(self.runs_root, self.run_id)


class GraphStep(ChainStep):
    """A chain step with the run it last sealed. ``run_id_stem`` carries no chain's tag."""

    run: SealedRun
    #: The chain that ran it.
    chain: str


class CapturedChain(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    chain: Path
    name: str
    tag: str
    captured_at: str


class RunGraph(BaseModel):
    """The graph file as written."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    format: Literal["mining-pipeline/run-graph-1"] = GRAPH_FORMAT
    licence: str
    #: Where an update writes its chain, and the chain name's first part (``<prefix>-<tag>``).
    folder: Path
    prefix: StepName
    #: The repository whose commit an update freezes, and where its snapshots are kept.
    repository: Path
    snapshots: Path | None = None
    logs: Path
    min_free_memory_gb: float = Field(default=0.0, ge=0)
    chains: tuple[CapturedChain, ...] = ()
    steps: tuple[GraphStep, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _steps_name_each_other(self) -> RunGraph:
        names = [step.name for step in self.steps]
        if len(set(names)) != len(names):
            raise ValueError("a step is named twice in the graph")
        for step in self.steps:
            for name in step.prerequisites():
                if name not in names:
                    raise ValueError(f"step {step.name} reads step {name}, which the graph lacks")
        return self

    def step(self, name: str) -> GraphStep:
        return next(step for step in self.steps if step.name == name)


def graph_file(token: str, folder: Path = PIPELINES) -> Path:
    """The graph ``token`` names: the file itself, or a licence (``nudengiin-khar``)."""

    path = Path(token)
    if path.suffix.casefold() == ".json":
        return path
    return Path(folder) / f"{token.replace('-', '_')}.json"


def load_graph(path: Path) -> RunGraph:
    try:
        return RunGraph.model_validate(load_json(Path(path), label="run graph"))
    except (OSError, StrictJSONError) as exc:
        raise ValueError(f"cannot read the run graph {path}: {exc}") from exc


def plain(value: object) -> object:
    """``value`` as JSON, its paths written with forward slashes as the chain files write them."""

    if isinstance(value, BaseModel):
        value = value.model_dump(mode="python", exclude_none=True)
    if isinstance(value, dict):
        return {key: plain(item) for key, item in cast(dict[str, Any], value).items()}
    if isinstance(value, list | tuple):
        return [plain(item) for item in value]
    return value.as_posix() if isinstance(value, PurePath) else value


def write_graph(path: Path, graph: RunGraph) -> None:
    atomic_bytes(Path(path), dump_json(plain(graph)).encode("utf-8"))


def _series(step: ChainStep) -> str:
    return step.run_id_stem or cast(str, step.run_id).rsplit("-r", 1)[0]


def chain_tag(chain: Chain) -> str:
    """The tag a chain gave its runs: the longest hyphenated ending that more than half of the
    chain's name and its steps' stems share, each keeping a part before it."""

    names = [chain.name, *(_series(step) for step in chain.steps)]
    words = [name.split("-") for name in names]
    tag, count = "", 1
    while True:
        endings = Counter("-".join(parts[-count:]) for parts in words if len(parts) > count)
        if not endings:
            return tag
        ending, shared = endings.most_common(1)[0]
        if shared * 2 <= len(names):
            return tag
        tag, count = ending, count + 1


def _base_stem(step: ChainStep, tag: str) -> str:
    series = _series(step)
    return series.removesuffix(f"-{tag}") if tag and series.endswith(f"-{tag}") else series


def _state_steps(chain: Chain) -> dict[str, Any]:
    try:
        state = load_json(chain.state_path, label="chain state")
    except (OSError, StrictJSONError) as exc:
        raise ValueError(f"chain {chain.name} has no readable state {chain.state_path}") from exc
    steps = state.get("steps") if isinstance(state, dict) else None
    return cast(dict[str, Any], steps) if isinstance(steps, dict) else {}


def _unrun_root(chain: Chain, step: ChainStep) -> Path:
    """The runs root of a step its chain did not run, as the chain's code resolves it."""

    code = CodeFolder(locate_code(chain), None)
    return code.runs_roots([(code.resolve(step.config), chain.work_root(step))])[0]


def _sealed(chain: Chain, step: ChainStep, record: object) -> SealedRun:
    data = cast(dict[str, Any], record) if isinstance(record, dict) else {}
    root = data.get("runs_root")
    # A step the chain did not run stands, as the runner reads it, for its latest successful run.
    runs_root = Path(root) if isinstance(root, str) else _unrun_root(chain, step)
    if step.run_id is not None:
        run_id = step.run_id if run_succeeded(runs_root, step.run_id) else None
    else:
        run_id = latest_successful_run(runs_root, cast(str, step.run_id_stem))
    if run_id is None:
        raise ValueError(
            f"step {step.name} of chain {chain.name} has no sealed run in {runs_root} "
            f"({data.get('state', 'not run')}: {data.get('reason') or 'no successful run'})"
        )
    return SealedRun(run_id=run_id, runs_root=runs_root)


def _operation(workflow: str, runs_root: object, spec: Path) -> tuple[object, ...]:
    root = comparison_key(os.path.abspath(runs_root)) if isinstance(runs_root, str | Path) else None
    return workflow, root, os.path.normcase(spec.name)


def capture(
    paths: Sequence[Path],
    *,
    licence: str,
    tag: str | None = None,
    base: RunGraph | None = None,
    prefix: str | None = None,
    leave_out: Sequence[str] = (),
) -> RunGraph:
    """The graph of ``base`` (or a new one) with the steps of each chain, in order, and their
    latest successful runs. A step a later chain runs again replaces the earlier one, so only
    the last chain to run a step needs its run to be kept; a later chain that names the step
    without running it leaves it as it was. A step no chain ran is taken at its latest successful
    run, as the runner reads it. Steps whose names match a pattern of ``leave_out`` are not
    taken."""

    steps: dict[str, GraphStep | tuple[Chain, ChainStep, object, str]] = (
        {step.name: step for step in base.steps} if base else {}
    )
    operations = {
        step.name: _operation(step.workflow, step.run.runs_root, step.spec)
        for step in (base.steps if base else ())
    }
    history = list(base.chains) if base else []
    last: Chain | None = None
    first_prefix: str | None = None
    for path in paths:
        chain = load_chain(path)
        records = _state_steps(chain)
        chain_tags = tag if tag is not None else chain_tag(chain)
        if first_prefix is None:
            ending = f"-{chain_tags}"
            first_prefix = chain.name.removesuffix(ending) if chain_tags else chain.name
        for step in chain.steps:
            if any(fnmatch.fnmatchcase(step.name, pattern) for pattern in leave_out):
                continue
            record = records.get(step.name)
            root = (
                cast(dict[str, Any], record).get("runs_root") if isinstance(record, dict) else None
            )
            if root is None and step.name in steps:
                continue
            operation = _operation(step.workflow, root, step.spec)
            earlier = operations.get(step.name)
            if earlier is not None and None not in (earlier[1], root) and earlier != operation:
                raise ValueError(
                    f"step {step.name} of chain {chain.name} runs another operation, runs root or "
                    "invocation than the step of that name an earlier chain ran"
                )
            operations[step.name] = operation
            steps[step.name] = (chain, step, record, chain_tags)
        history.append(
            CapturedChain(
                chain=chain.path,
                name=chain.name,
                tag=chain_tags,
                captured_at=datetime.now().astimezone().isoformat(timespec="seconds"),
            )
        )
        last = chain
    if last is None:
        raise ValueError("name at least one chain to capture")
    code = last.document.code
    return RunGraph(
        licence=licence,
        folder=base.folder if base else last.folder,
        prefix=prefix or (base.prefix if base else cast(str, first_prefix)),
        repository=last.beside(code.repository) if code.repository else Path.cwd(),
        snapshots=last.beside(code.snapshots) if code.snapshots else None,
        logs=last.logs,
        min_free_memory_gb=last.document.min_free_memory_gb,
        chains=tuple(history),
        steps=tuple(_captured(item) for item in steps.values()),
    )


def _captured(item: GraphStep | tuple[Chain, ChainStep, object, str]) -> GraphStep:
    if isinstance(item, GraphStep):
        return item
    chain, step, record, tag = item
    return GraphStep(
        **step.model_dump(exclude={"run_id", "run_id_stem", "work_root"}),
        run_id_stem=_base_stem(step, tag),
        work_root=chain.work_root(step),
        run=_sealed(chain, step, record),
        chain=chain.name,
    )
