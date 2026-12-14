"""The chain file: a run chain's steps, their order, prerequisites and references to each other.

A chain file is JSON. Each step names the project configuration, the registered operation and its
invocation, the work root its run is written under, the stem its run ids are numbered from (or a
pinned run id), the steps it needs and the free memory it waits for. A step's ``inputs`` replace
inputs of its invocation, and an input may be ``{"step": "<name>"}``: the run folder of that
earlier step's run, so a rerun of the earlier step reaches the later one without editing a path.
An invocation that names a run folder literally keeps meaning exactly that folder, unless the
step's ``rebind`` names that folder: then every path inside it, in the invocation and in its native
specification, is read inside the run given in its place.
"""

from __future__ import annotations

import fnmatch
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Annotated

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from mining_pipeline.core.datasets.paths import beside, comparison_key
from mining_pipeline.core.datasets.run_records import RunStorageError, validate_run_id
from mining_pipeline.strict_json import load_json

#: A step name is matched as text, never read as a number: ``3d`` is the step named "3d".
StepName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")]

#: The unit of the memory thresholds, as Windows counts available memory.
GIB = 1024**3
#: The suffix of the invocations a chain writes beside a step's specification, one per run whose
#: inputs refer to other steps. Each records what one run read; none says what to run next.
CHAIN_SPEC_SUFFIX = ".chain.json"
#: The suffix of a recording of a chain's runs that is under way or was interrupted, beside the
#: chain's state. While one exists the licence's deliverables and graph may disagree.
RECORDING_SUFFIX = ".recording.json"


def pending_recordings(logs: Path) -> list[Path]:
    """The recordings under way or interrupted in a chains' logs folder."""

    folder = Path(logs)
    return sorted(folder.glob(f"*{RECORDING_SUFFIX}")) if folder.is_dir() else []


class StepRun(BaseModel):
    """The run folder of an earlier step's run, or a path inside that folder."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    step: StepName
    path: str | None = None

    @field_validator("path")
    @classmethod
    def _inside_the_run(cls, value: str | None) -> str | None:
        if value is None:
            return None
        relative = PurePosixPath(value.replace("\\", "/"))
        if not relative.parts or relative.is_absolute() or ".." in relative.parts or ":" in value:
            raise ValueError(f"a step run's path must lie inside its run folder: {value!r}")
        return relative.as_posix()


InputValue = str | StepRun | list[str | StepRun] | None
#: The run read in place of a run folder: a run folder, or the run of a step.
RunValue = str | StepRun


class ChainStep(BaseModel):
    """One operation run of a chain."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: StepName
    #: The project configuration and the invocation. Relative paths resolve in the code folder
    #: the steps run in (the frozen snapshot, else the repository), as the run command reads them.
    config: Path
    workflow: str
    spec: Path
    #: The ``MINING_PIPELINE_WORK_ROOT`` of the step's run.
    work_root: Path
    #: Run ids are the stem's next free ``-r<n>`` in the step's runs root unless ``run_id`` pins one.
    run_id_stem: str | None = None
    run_id: str | None = None
    #: Steps that must succeed first, besides those the inputs refer to.
    needs: tuple[StepName, ...] = ()
    #: Inputs replacing those of the invocation, key by key.
    inputs: dict[str, InputValue] = Field(default_factory=dict)
    #: Run folders the invocation or its native specification names, each mapped to the run read
    #: in its place.
    rebind: dict[str, RunValue] = Field(default_factory=dict)
    #: Available memory, in GiB, the step waits for before it starts; the chain's when absent.
    min_free_memory_gb: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _one_way_to_name_runs(self) -> ChainStep:
        if (self.run_id_stem is None) == (self.run_id is None):
            raise ValueError(f"step {self.name} gives either run_id_stem or a pinned run_id")
        try:
            validate_run_id(self.run_id or f"{self.run_id_stem}-r1")
        except RunStorageError as exc:
            raise ValueError(f"step {self.name}: {exc}") from exc
        return self

    @field_validator("rebind")
    @classmethod
    def _rebinds_whole_runs(cls, value: dict[str, RunValue]) -> dict[str, RunValue]:
        for folder, run in value.items():
            if comparison_key(folder) is None:
                raise ValueError(f"a rebound run folder must be an absolute path: {folder!r}")
            if isinstance(run, StepRun) and run.path is not None:
                raise ValueError(f"{folder} is rebound to the whole run of {run.step}, not a path")
            if isinstance(run, str) and comparison_key(run) is None:
                raise ValueError(f"{folder} must be rebound to an absolute run folder: {run!r}")
        return value

    def references(self) -> tuple[StepRun, ...]:
        found: list[StepRun] = []
        for value in (*self.inputs.values(), *self.rebind.values()):
            for item in value if isinstance(value, list) else (value,):
                if isinstance(item, StepRun):
                    found.append(item)
        return tuple(found)

    def prerequisites(self) -> tuple[str, ...]:
        """The steps that must succeed first: those it needs and those its inputs refer to."""

        return tuple(dict.fromkeys((*self.needs, *(item.step for item in self.references()))))


class ChainCode(BaseModel):
    """The code the steps run: a commit frozen into a snapshot, else a repository as it stands."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    #: The git repository; the current folder when absent.
    repository: Path | None = None
    commit: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._/^~-]*$")] | None = (
        None
    )
    #: The folder holding the snapshots ``code_<sha>``; the chain file's folder when absent.
    snapshots: Path | None = None

    @model_validator(mode="after")
    def _snapshots_need_a_commit(self) -> ChainCode:
        if self.snapshots is not None and self.commit is None:
            raise ValueError("code.snapshots holds frozen commits; name the commit to freeze")
        return self


class ChainFile(BaseModel):
    """The chain file as written."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    #: Names the chain's status lines, state and hold files; the file's stem when absent.
    name: StepName | None = None
    code: ChainCode = Field(default_factory=ChainCode)
    #: The folder of the status log, the state and each run's output; ``logs`` beside the file.
    logs: Path | None = None
    #: While this file exists no further step starts; ``<logs>/<name>.hold`` when absent.
    hold_file: Path | None = None
    min_free_memory_gb: float = Field(default=0.0, ge=0)
    steps: tuple[ChainStep, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _prerequisites_come_first(self) -> ChainFile:
        earlier: set[str] = set()
        for step in self.steps:
            if step.name in earlier:
                raise ValueError(f"step name {step.name} is used twice")
            for name in step.prerequisites():
                if name not in earlier:
                    raise ValueError(f"step {step.name} needs {name}, which is no earlier step")
            earlier.add(step.name)
        return self


@dataclass(frozen=True)
class Chain:
    """A chain file read from disk. The paths it names resolve beside it."""

    path: Path
    document: ChainFile

    @property
    def name(self) -> str:
        return self.document.name or self.path.stem

    @property
    def folder(self) -> Path:
        return self.path.parent

    @property
    def steps(self) -> tuple[ChainStep, ...]:
        return self.document.steps

    def beside(self, value: Path) -> Path:
        return beside(value, self.folder)

    @property
    def logs(self) -> Path:
        return self.beside(self.document.logs or Path("logs"))

    @property
    def hold_file(self) -> Path:
        configured = self.document.hold_file
        return self.beside(configured) if configured else self.logs / f"{self.name}.hold"

    @property
    def status_log(self) -> Path:
        """One status file per logs folder, as several chains may share one."""

        return self.logs / "status.txt"

    @property
    def state_path(self) -> Path:
        return self.logs / f"{self.name}.state.json"

    @property
    def recording_path(self) -> Path:
        """The record of recording this chain's runs while it is under way
        (``update_record``)."""

        return self.logs / f"{self.name}{RECORDING_SUFFIX}"

    def step(self, name: str) -> ChainStep:
        return next(step for step in self.steps if step.name == name)

    def work_root(self, step: ChainStep) -> Path:
        return self.beside(step.work_root)

    def min_free_bytes(self, step: ChainStep) -> int:
        gib = step.min_free_memory_gb
        return int((self.document.min_free_memory_gb if gib is None else gib) * GIB)

    def select(self, only: Sequence[str] = (), start: str | None = None) -> tuple[ChainStep, ...]:
        """The steps to run: those ``only`` matches (names or wildcards, comma-separated or
        repeated), or those from ``start`` on, or all. A pattern that matches no step is refused.
        """

        names = [step.name for step in self.steps]
        patterns = [part.strip() for value in only for part in value.split(",") if part.strip()]
        if patterns and start is not None:
            raise ValueError("choose the steps either by name or by the step to start from")
        if start is not None:
            if start not in names:
                raise ValueError(f"no step is named {start!r}; the steps are {', '.join(names)}")
            return self.steps[names.index(start) :]
        if not patterns:
            return self.steps
        for pattern in patterns:
            if not any(fnmatch.fnmatchcase(name, pattern) for name in names):
                raise ValueError(f"no step matches {pattern!r}; the steps are {', '.join(names)}")
        return tuple(
            step
            for step in self.steps
            if any(fnmatch.fnmatchcase(step.name, pattern) for pattern in patterns)
        )


def load_chain(path: Path) -> Chain:
    path = Path(path).absolute()
    return Chain(path, ChainFile.model_validate(load_json(path, label="chain file")))
