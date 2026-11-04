"""The code a chain's steps run: a commit frozen into a snapshot, or a repository as it stands.

A long chain must not be reached by edits made while it runs. A chain that names a commit runs
every step in ``code_<sha>``, the commit's files written by ``git archive`` into the snapshots
folder, with ``PYTHONPATH`` set to the snapshot's ``src``. A snapshot that already exists is
compared with the commit file by file before it is used; files it gained since, such as Python's
caches and the invocations a chain writes beside its specifications, are allowed.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from mining_pipeline.config import PIPELINE_WORK_ROOT_ENV, PROJECT_ROOT_ENV, WORK_ROOT_ENV
from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.engine.chain.chain_file import Chain

#: Reads each step's runs root with the step's own code, which may be another commit than the
#: chain's: its configuration schema may differ, so the chain cannot read the configuration itself.
_RUNS_ROOT_PROBE = (
    "import json, os, sys\n"
    "from mining_pipeline.config import load_config\n"
    "roots = []\n"
    "for config, work_root in json.load(sys.stdin):\n"
    "    os.environ['MINING_PIPELINE_WORK_ROOT'] = work_root\n"
    "    roots.append(str(load_config(config).runs_root.absolute()))\n"
    "print(json.dumps(roots))\n"
)


@dataclass(frozen=True)
class CodeFolder:
    """The folder a chain's steps run in, holding ``src/mining_pipeline``."""

    path: Path
    #: The frozen commit, or None for a repository as it stands.
    commit: str | None

    @property
    def source(self) -> Path:
        return self.path / "src"

    def resolve(self, value: Path) -> Path:
        """A step's configuration or invocation path: relative ones lie in this folder."""

        return beside(value, self.path)

    def environment(self, work_root: Path | None) -> dict[str, str]:
        """The environment a step runs in: this code, and its runs under ``work_root``.

        The exact work root and the project root would override the work root, so they are not
        passed on.
        """

        environment = dict(os.environ)
        for name in (WORK_ROOT_ENV, PROJECT_ROOT_ENV):
            environment.pop(name, None)
        if work_root is not None:
            environment[PIPELINE_WORK_ROOT_ENV] = str(work_root)
        environment["PYTHONPATH"] = str(self.source)
        environment["PYTHONUNBUFFERED"] = "1"
        return environment

    def runs_roots(self, places: Sequence[tuple[Path, Path]]) -> list[Path]:
        """The runs root of each (configuration, work root), as this code resolves it."""

        if not places:
            return []
        environment = self.environment(None)
        environment["PYTHONIOENCODING"] = "utf-8"
        completed = subprocess.run(
            [sys.executable, "-c", _RUNS_ROOT_PROBE],
            input=json.dumps([[str(config), str(root)] for config, root in places]),
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=self.path,
            env=environment,
            timeout=600,
            check=False,
        )
        lines = completed.stdout.strip().splitlines()
        if completed.returncode != 0 or not lines:
            raise ValueError(
                f"the step code in {self.path} could not read the steps' configurations: "
                f"{completed.stderr.strip()[-2000:]}"
            )
        return [Path(value) for value in json.loads(lines[-1])]


def _git(repository: Path, *arguments: str) -> bytes:
    completed = subprocess.run(
        ["git", "-C", str(repository), *arguments], capture_output=True, check=False
    )
    if completed.returncode != 0:
        message = completed.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(f"git {' '.join(arguments)} failed in {repository}: {message}")
    return completed.stdout


def resolve_commit(repository: Path, commit: str) -> str:
    """The full id of the commit ``commit`` names in ``repository``."""

    return _git(repository, "rev-parse", "--verify", f"{commit}^{{commit}}").decode().strip()


def _commit_files(repository: Path, sha: str) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(_git(repository, "archive", "--format=tar", sha))) as tar:
        for member in tar.getmembers():
            if member.isdir():
                continue
            name = PurePosixPath(member.name)
            stream = tar.extractfile(member) if member.isfile() else None
            if stream is None or name.is_absolute() or ".." in name.parts:
                raise ValueError(f"commit {sha} holds {member.name}, which is no plain file")
            files[name.as_posix()] = stream.read()
    return files


def _holds(path: Path, data: bytes) -> bool:
    try:
        return path.is_file() and path.read_bytes() == data
    except OSError:
        return False


def freeze(repository: Path, sha: str, snapshots: Path) -> Path:
    """The snapshot ``code_<sha[:7]>`` of the commit under ``snapshots``, written if missing.

    A snapshot is written into a temporary folder and renamed into place, so a folder of that
    name is always complete. An existing one is used only if every file of the commit is in it
    unchanged.
    """

    files = _commit_files(repository, sha)
    target = snapshots / f"code_{sha[:7]}"
    if not target.exists():
        partial = snapshots / f".code_{sha[:7]}.{os.getpid()}.partial"
        if partial.exists():
            shutil.rmtree(partial)
        for name, data in files.items():
            path = partial / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        try:
            partial.rename(target)
        except OSError:
            # Another chain wrote the same snapshot first; it is compared below.
            shutil.rmtree(partial, ignore_errors=True)
            if not target.exists():
                raise
    differing = sorted(name for name, data in files.items() if not _holds(target / name, data))
    if differing:
        raise ValueError(
            f"{target} is not commit {sha}: {len(differing)} of its files differ or are missing, "
            f"among them {', '.join(differing[:3])}"
        )
    return target


def _repository(chain: Chain) -> Path:
    configured = chain.document.code.repository
    return chain.beside(configured) if configured is not None else Path.cwd()


def _snapshots(chain: Chain) -> Path:
    configured = chain.document.code.snapshots
    return chain.beside(configured) if configured is not None else chain.folder


def prepare_code(chain: Chain) -> CodeFolder:
    """The code the chain's steps run, freezing its commit into a snapshot when it names one."""

    repository = _repository(chain).absolute()
    commit = chain.document.code.commit
    if commit is None:
        folder = CodeFolder(repository, None)
    else:
        sha = resolve_commit(repository, commit)
        folder = CodeFolder(freeze(repository, sha, _snapshots(chain)), sha)
    if not (folder.source / "mining_pipeline" / "__init__.py").is_file():
        raise ValueError(f"{folder.path} holds no src/mining_pipeline for the steps to run")
    return folder


def locate_code(chain: Chain) -> Path:
    """Where the chain's relative step paths resolve, without writing a snapshot: the commit's
    snapshot where it exists, else the repository."""

    repository = _repository(chain).absolute()
    commit = chain.document.code.commit
    if commit is not None:
        try:
            snapshot = _snapshots(chain) / f"code_{resolve_commit(repository, commit)[:7]}"
        except ValueError, OSError:
            return repository
        if snapshot.is_dir():
            return snapshot
    return repository
