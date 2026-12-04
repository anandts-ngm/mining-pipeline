"""Run the repository's bash tools (``tools/git-publish``, ``tools/git-local-docs``) in tests.

The tools are bash scripts. Without a POSIX bash their tests skip, except where
``MINING_PIPELINE_REQUIRE_BASH=1`` (as in CI), where they fail. Scratch repositories get a git
configuration isolated from the machine's.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest


@dataclass(frozen=True)
class Shell:
    bash: Path
    #: Put first on PATH, so a script finds git, grep, sed, awk, perl and the rest beside its bash.
    tool_directories: tuple[Path, ...] = ()


def git_for_windows_shell() -> Shell | None:
    # C:\Windows\System32\bash.exe starts WSL, a different machine with its own git and paths, so
    # bash is taken from the Git installation itself: git --exec-path is
    # <root>/mingw64/libexec/git-core, and the root holds bin/bash.exe or usr/bin/bash.exe. The
    # other tools are in usr/bin and git in mingw64/bin, which a plain Windows PATH may lack.
    try:
        exec_path = subprocess.run(
            ["git", "--exec-path"], capture_output=True, text=True, check=True
        ).stdout.strip()
    except OSError, subprocess.CalledProcessError:
        return None
    platform = Path(exec_path).parents[1]
    root = platform.parent
    for candidate in (root / "bin" / "bash.exe", root / "usr" / "bin" / "bash.exe"):
        if candidate.is_file():
            return Shell(candidate, (root / "usr" / "bin", platform / "bin"))
    return None


def require_shell(tool: str) -> Shell:
    """The bash to run ``tool`` with, or a skip (a failure where CI requires bash)."""
    if os.name == "nt":
        found = git_for_windows_shell()
        reason = "no Git for Windows bash beside the git on PATH"
    else:
        which = shutil.which("bash")
        found = Shell(Path(which)) if which else None
        reason = "no bash on PATH"
    if found is None:
        message = f"{tool} is a bash script and needs a POSIX bash: {reason}"
        if os.environ.get("MINING_PIPELINE_REQUIRE_BASH") == "1":
            pytest.fail(message)
        pytest.skip(message)
    return found


def isolated_environment(root: Path, shell: Shell) -> dict[str, str]:
    """The environment for git and the tools in scratch repositories under ``root``."""
    # Variables such as GIT_DIR or GIT_INDEX_FILE, set when the suite runs inside a git hook,
    # would point the scratch commands at the real repository.
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    global_config = root / "gitconfig"
    global_config.write_text("", encoding="utf-8")
    env["GIT_CONFIG_GLOBAL"] = str(global_config)
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["PATH"] = os.pathsep.join([*map(str, shell.tool_directories), env.get("PATH", "")])
    return env


def tracked_script_violations(repository: Path, script: str) -> list[str]:
    """How a tracked bash script under ``repository`` breaks the way such scripts are kept."""
    path = repository / script
    violations = []
    if b"\r" in path.read_bytes():
        violations.append("holds a carriage return")
    if not path.read_bytes().startswith(b"#!/usr/bin/env bash\n"):
        violations.append("does not start with #!/usr/bin/env bash")
    listing = subprocess.run(
        ["git", "ls-files", "--stage", "--", script],
        cwd=repository,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    if not listing.startswith("100755 "):
        violations.append(f"is not tracked as executable: {listing.strip() or 'untracked'}")
    attributes = subprocess.run(
        ["git", "check-attr", "eol", "--", script],
        cwd=repository,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    if not attributes.strip().endswith("eol: lf"):
        violations.append(f"is not checked out with LF: {attributes.strip()}")
    return violations
