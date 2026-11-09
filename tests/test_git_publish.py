"""Tests for ``tools/git-publish``, the ``git publish`` command shared by the owner's repositories.

Each test runs the script with a POSIX bash against scratch repositories, with local bare
repositories standing in for GitHub (``origin``) and GitLab (``gitlab``), and git configuration
isolated from the machine's. Without a bash the tests skip, except where
``MINING_PIPELINE_REQUIRE_BASH=1`` (as in CI), where they fail.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPOSITORY_ROOT / "tools" / "git-publish"
BASE_FILES = {
    "README.txt": "scratch repository\n",
    "src/app.py": "print('hello')\n",
    ".github/workflows/ci.yml": "name: CI\n",
}


@dataclass(frozen=True)
class Shell:
    bash: Path
    #: Put first on PATH, so the script finds git, grep, sed, tr and mktemp beside its bash.
    tool_directories: tuple[Path, ...] = ()


def _git_for_windows_shell() -> Shell | None:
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


def _require_shell() -> Shell:
    if os.name == "nt":
        found = _git_for_windows_shell()
        reason = "no Git for Windows bash beside the git on PATH"
    else:
        which = shutil.which("bash")
        found = Shell(Path(which)) if which else None
        reason = "no bash on PATH"
    if found is None:
        message = f"git publish is a bash script and needs a POSIX bash: {reason}"
        if os.environ.get("MINING_PIPELINE_REQUIRE_BASH") == "1":
            pytest.fail(message)
        pytest.skip(message)
    return found


@pytest.fixture(scope="module")
def shell() -> Shell:
    return _require_shell()


@dataclass(frozen=True)
class Scratch:
    work: Path
    origin: Path
    gitlab: Path
    env: dict[str, str]
    shell: Shell

    def git(self, *args: str, cwd: Path | None = None) -> str:
        result = subprocess.run(
            ["git", *args],
            cwd=cwd or self.work,
            env=self.env,
            capture_output=True,
            check=True,
        )
        return result.stdout.decode("utf-8").strip()

    def bare(self, remote: Path, *args: str) -> str:
        return self.git("--git-dir", remote.as_posix(), *args, cwd=remote)

    def commit(self, message: str, files: dict[str, str | None]) -> str:
        """Write (or, for None, delete) ``files`` and commit them on main."""
        for name, text in files.items():
            path = self.work / name
            if text is None:
                path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8", newline="\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "refs/heads/main")

    def publish(self, *args: str) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            [str(self.shell.bash), SCRIPT.as_posix(), *args],
            cwd=self.work,
            env=self.env,
            capture_output=True,
            timeout=120,
        )
        return subprocess.CompletedProcess(
            result.args,
            result.returncode,
            result.stdout.decode("utf-8", errors="replace"),
            result.stderr.decode("utf-8", errors="replace"),
        )

    def head(self, remote: Path) -> str | None:
        result = subprocess.run(
            [
                "git",
                "--git-dir",
                remote.as_posix(),
                "rev-parse",
                "--verify",
                "--quiet",
                "refs/heads/main",
            ],
            env=self.env,
            capture_output=True,
            text=True,
        )
        return result.stdout.strip() or None

    def tree_paths(self, remote: Path) -> set[str]:
        listing = self.bare(remote, "ls-tree", "-r", "-z", "--name-only", "main")
        return {path for path in listing.split("\0") if path}

    def message(self, remote: Path) -> str:
        return self.bare(remote, "log", "-1", "--format=%B", "main")

    def _ref(self, name: str) -> str | None:
        result = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", name],
            cwd=self.work,
            env=self.env,
            capture_output=True,
            text=True,
        )
        return result.stdout.strip() or None

    def publish_record(self) -> str | None:
        """The local commit last published to GitLab."""
        return self._ref("refs/publish/gitlab")

    def snapshot_record(self) -> str | None:
        """The GitLab commit the last publish made."""
        return self._ref("refs/publish/gitlab-snapshot")

    def state(self) -> tuple[str | None, ...]:
        """GitHub's main, GitLab's main and the local records of the last GitLab publish."""
        return (
            self.head(self.origin),
            self.head(self.gitlab),
            self.publish_record(),
            self.snapshot_record(),
        )

    def edit_on_gitlab(self) -> str:
        """Push a commit onto GitLab's main, as an edit on the website would make, and return it."""
        self.git("fetch", "-q", "gitlab", "+refs/heads/main:refs/remotes/gitlab/main")
        edited = self.git(
            "commit-tree",
            "refs/heads/main^{tree}",
            "-p",
            "refs/remotes/gitlab/main",
            "-m",
            "Edited on the website",
        )
        self.git("push", "-q", "gitlab", f"{edited}:refs/heads/main")
        return edited

    def drop_from_gitlab(self, *paths: str) -> None:
        """Set publish.gitlabDrop to ``paths``, which replace the default .github."""
        for path in paths:
            self.git("config", "--add", "publish.gitlabDrop", path)


def _scratch_in(root: Path, shell: Shell) -> Scratch:
    # Variables such as GIT_DIR or GIT_INDEX_FILE, set when the suite runs inside a git hook,
    # would point the scratch commands at the real repository.
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    global_config = root / "gitconfig"
    global_config.write_text("", encoding="utf-8")
    env["GIT_CONFIG_GLOBAL"] = str(global_config)
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["PATH"] = os.pathsep.join([*map(str, shell.tool_directories), env.get("PATH", "")])
    return Scratch(root / "work", root / "origin.git", root / "gitlab.git", env, shell)


@pytest.fixture(scope="module")
def templates(tmp_path_factory: pytest.TempPathFactory, shell: Shell) -> tuple[Path, Path]:
    """Two starting states, built once and copied by each test, since every git call costs.

    The first has main's first commit on GitHub and an empty GitLab; the second has that commit
    published to GitLab as well.
    """
    fresh = tmp_path_factory.mktemp("git_publish_fresh")
    repository = _scratch_in(fresh, shell)
    # An empty template leaves out git's sample hooks, which only slow the copies down.
    for remote in (repository.origin, repository.gitlab):
        repository.git("init", "-q", "--template=", "--bare", "-b", "main", str(remote), cwd=fresh)
    repository.git("init", "-q", "--template=", "-b", "main", str(repository.work), cwd=fresh)
    repository.git("config", "user.name", "Scratch Author")
    repository.git("config", "user.email", "author@example.invalid")
    repository.git("remote", "add", "origin", repository.origin.as_posix())
    repository.git("remote", "add", "gitlab", repository.gitlab.as_posix())
    repository.commit("Start the scratch project", dict(BASE_FILES))
    repository.git("push", "-q", "origin", "main")

    published = tmp_path_factory.mktemp("git_publish_published")
    first = _copy_of(fresh, published, shell)
    result = first.publish()
    assert result.returncode == 0, result.stderr
    return fresh, published


def _copy_of(template: Path, root: Path, shell: Shell) -> Scratch:
    shutil.copytree(template, root, dirs_exist_ok=True)
    repository = _scratch_in(root, shell)
    repository.git("remote", "set-url", "origin", repository.origin.as_posix())
    repository.git("remote", "set-url", "gitlab", repository.gitlab.as_posix())
    return repository


@pytest.fixture
def scratch(templates: tuple[Path, Path], tmp_path: Path, shell: Shell) -> Scratch:
    """A repository whose main is on GitHub and not yet on GitLab, which is empty."""
    return _copy_of(templates[0], tmp_path, shell)


@pytest.fixture
def published(templates: tuple[Path, Path], tmp_path: Path, shell: Shell) -> Scratch:
    """A repository whose main is on GitHub and was published to GitLab."""
    return _copy_of(templates[1], tmp_path, shell)


def test_script_is_tracked_executable_with_lf_line_endings() -> None:
    assert b"\r" not in SCRIPT.read_bytes()
    assert SCRIPT.read_bytes().startswith(b"#!/usr/bin/env bash\n")
    listing = subprocess.run(
        ["git", "ls-files", "--stage", "--", "tools/git-publish"],
        cwd=REPOSITORY_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert listing.startswith("100755 ")
    attributes = subprocess.run(
        ["git", "check-attr", "eol", "--", "tools/git-publish"],
        cwd=REPOSITORY_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert attributes.strip().endswith("eol: lf")


def test_git_runs_the_script_as_its_publish_subcommand(scratch: Scratch) -> None:
    env = dict(scratch.env, PATH=os.pathsep.join([str(SCRIPT.parent), scratch.env["PATH"]]))

    # git answers `git publish --help` itself, with a manual page it does not have, so the
    # script's own help is reached with -h.
    result = subprocess.run(
        ["git", "publish", "-h"], cwd=scratch.work, env=env, capture_output=True, text=True
    )

    assert result.returncode == 0, result.stderr
    assert "Usage: git publish [--dry-run] [--github | --github-only]" in result.stdout


def test_first_publish_to_an_empty_gitlab_is_the_initial_commit(scratch: Scratch) -> None:
    result = scratch.publish()

    assert result.returncode == 0, result.stderr
    assert scratch.message(scratch.gitlab) == "Initial commit"
    assert scratch.bare(scratch.gitlab, "rev-list", "--count", "main") == "1"
    assert scratch.tree_paths(scratch.gitlab) == set(BASE_FILES) - {".github/workflows/ci.yml"}
    assert scratch.publish_record() == scratch.git("rev-parse", "main")
    assert scratch.snapshot_record() == scratch.head(scratch.gitlab)


def test_default_publishes_gitlab_only_and_pushes_nothing_to_origin(scratch: Scratch) -> None:
    origin_before = scratch.head(scratch.origin)
    scratch.commit("Add notes", {"notes.txt": "notes\n"})

    result = scratch.publish()

    assert result.returncode == 0, result.stderr
    assert "GitHub" not in result.stdout
    assert scratch.head(scratch.origin) == origin_before
    assert "notes.txt" in scratch.tree_paths(scratch.gitlab)


def test_github_pushes_origin_first_and_then_gitlab(scratch: Scratch) -> None:
    main = scratch.commit("Add notes", {"notes.txt": "notes\n"})

    result = scratch.publish("--github")

    assert result.returncode == 0, result.stderr
    assert scratch.head(scratch.origin) == main
    assert "notes.txt" in scratch.tree_paths(scratch.gitlab)
    lines = result.stdout.splitlines()
    github = next(i for i, line in enumerate(lines) if line.startswith("GitHub: pushing 1 commit"))
    gitlab = next(i for i, line in enumerate(lines) if line.startswith("GitLab: publishing"))
    assert github < gitlab


def test_github_only_leaves_gitlab_and_its_record_alone(scratch: Scratch) -> None:
    main = scratch.commit("Add notes", {"notes.txt": "notes\n"})

    result = scratch.publish("--github-only")

    assert result.returncode == 0, result.stderr
    assert scratch.head(scratch.origin) == main
    assert scratch.head(scratch.gitlab) is None
    assert scratch.publish_record() is None


def test_snapshot_leaves_out_every_gitlab_drop(scratch: Scratch) -> None:
    for drop in (".github", "docs/github", "mirror-only.txt"):
        scratch.git("config", "--add", "publish.gitlabDrop", drop)
    scratch.commit(
        "Add GitHub-only material",
        {"docs/github/pages.md": "pages\n", "docs/guide.md": "guide\n", "mirror-only.txt": "x\n"},
    )

    result = scratch.publish()

    assert result.returncode == 0, result.stderr
    assert scratch.tree_paths(scratch.gitlab) == {"README.txt", "src/app.py", "docs/guide.md"}


@pytest.mark.parametrize("path", ["docs/sub/AGENTS.md", "docs/Architecture.MD"])
def test_local_instructions_in_a_subfolder_are_refused(scratch: Scratch, path: str) -> None:
    scratch.commit("Track instructions", {path: "local only\n"})
    before = scratch.state()

    result = scratch.publish("--github")

    assert result.returncode == 1
    assert "main holds local-only files" in result.stderr
    assert path in result.stderr
    assert scratch.state() == before


def test_non_ascii_path_under_a_local_only_pattern_is_refused(scratch: Scratch) -> None:
    # git quotes such a name in its ordinary output ("config/\320\275..."), which a pattern
    # anchored at the start of the path would not match; the script reads git's NUL-separated
    # output, so the name is checked as it is.
    path = "config/нэргүй өндөр.json"
    scratch.git("config", "publish.localOnly", "^config/")
    scratch.commit("Add a licence configuration", {path: "{}\n"})
    before = scratch.state()

    result = scratch.publish()

    assert result.returncode == 1
    assert "main holds local-only files" in result.stderr
    assert path in result.stderr
    assert scratch.state() == before


def test_local_only_except_exempts_its_paths(scratch: Scratch) -> None:
    scratch.git("config", "publish.localOnly", "^config/")
    scratch.git("config", "publish.localOnlyExcept", "^config/methodology/")
    scratch.commit("Add the methodology", {"config/methodology/policy.json": "{}\n"})

    result = scratch.publish()

    assert result.returncode == 0, result.stderr
    assert "config/methodology/policy.json" in scratch.tree_paths(scratch.gitlab)


def test_local_only_except_does_not_exempt_local_instructions(scratch: Scratch) -> None:
    scratch.git("config", "publish.localOnly", "^config/")
    scratch.git("config", "publish.localOnlyExcept", "^config/methodology/")
    scratch.commit("Track instructions", {"config/methodology/AGENTS.md": "local only\n"})
    before = scratch.state()

    result = scratch.publish()

    assert result.returncode == 1
    assert "main holds local-only files" in result.stderr
    assert "config/methodology/AGENTS.md" in result.stderr
    assert scratch.state() == before


@pytest.mark.parametrize("key", ["publish.localOnly", "publish.localOnlyExcept"])
def test_a_pattern_grep_cannot_read_fails_closed(scratch: Scratch, key: str) -> None:
    scratch.git("config", key, "(unclosed")
    before = scratch.state()

    result = scratch.publish()

    assert result.returncode == 1
    assert "a pattern grep cannot read: (unclosed" in result.stderr
    assert scratch.state() == before


@pytest.mark.parametrize(
    ("path", "local_only"),
    [("AGENTS.md", None), ("config/нэргүй.json", "^config/")],
)
def test_local_only_file_in_unpushed_history_refuses_github(
    scratch: Scratch, path: str, local_only: str | None
) -> None:
    if local_only:
        scratch.git("config", "publish.localOnly", local_only)
    scratch.commit("Add a private file by mistake", {path: "local only\n"})
    scratch.commit("Remove the private file", {path: None})
    before = scratch.state()

    refused = scratch.publish("--github")

    assert refused.returncode == 1
    assert "a commit not yet on GitHub holds local-only files" in refused.stderr
    assert path in refused.stderr
    assert scratch.state() == before
    # GitLab receives main's tree only, which no longer holds the file.
    assert scratch.publish().returncode == 0


def test_origin_ahead_of_main_refuses_github(scratch: Scratch) -> None:
    remote_only = scratch.git("commit-tree", "main^{tree}", "-p", "main", "-m", "Made on GitHub")
    scratch.git("push", "-q", "origin", f"{remote_only}:refs/heads/main")
    scratch.commit("Add notes", {"notes.txt": "notes\n"})
    before = scratch.state()

    result = scratch.publish("--github")

    assert result.returncode == 1
    assert "GitHub's main has commits that local main lacks" in result.stderr
    assert scratch.state() == before


def test_a_change_made_on_gitlab_refuses(published: Scratch) -> None:
    published.edit_on_gitlab()
    published.commit("Add notes", {"notes.txt": "notes\n"})
    before = published.state()

    result = published.publish()

    assert result.returncode == 1
    assert "GitLab's main differs from the last snapshot published from here" in result.stderr
    assert published.state() == before


def test_gitlab_main_without_a_publish_record_refuses(published: Scratch) -> None:
    published.git("update-ref", "-d", "refs/publish/gitlab")
    published.commit("Add notes", {"notes.txt": "notes\n"})
    before = published.state()

    result = published.publish()

    assert result.returncode == 1
    assert "refs/publish/gitlab is not set" in result.stderr
    assert published.state() == before


def test_unreachable_gitlab_fails_instead_of_passing_for_an_empty_project(
    scratch: Scratch, tmp_path: Path
) -> None:
    scratch.git("remote", "set-url", "gitlab", (tmp_path / "missing.git").as_posix())
    before = scratch.state()

    result = scratch.publish()

    assert result.returncode == 1
    assert "could not read GitLab's main" in result.stderr
    assert scratch.state() == before


def test_dry_run_changes_nothing(published: Scratch) -> None:
    published.commit("Add notes", {"notes.txt": "notes\n"})
    before = published.state()

    result = published.publish("--dry-run", "--github")

    assert result.returncode == 0, result.stderr
    assert "(dry run) git push origin" in result.stdout
    assert "(dry run) GitLab: would publish" in result.stdout
    assert published.state() == before


def test_publish_record_follows_each_publish(published: Scratch) -> None:
    assert published.publish_record() == published.git("rev-parse", "main")
    main = published.commit("Add notes", {"notes.txt": "notes\n"})

    result = published.publish()

    assert result.returncode == 0, result.stderr
    assert published.publish_record() == main
    assert published.bare(published.gitlab, "rev-list", "--count", "main") == "2"


def test_unchanged_snapshot_is_already_up_to_date(published: Scratch) -> None:
    gitlab_before = published.head(published.gitlab)
    main = published.commit("Change the GitHub workflow only", {".github/workflows/ci.yml": "x\n"})

    result = published.publish()

    assert result.returncode == 0, result.stderr
    assert "GitLab: already up to date" in result.stdout
    assert published.head(published.gitlab) == gitlab_before
    assert published.publish_record() == main


def test_several_commits_publish_as_one_update_listing_their_subjects(published: Scratch) -> None:
    published.commit("Add notes", {"notes.txt": "notes\n"})
    published.commit("Add a guide", {"guide.txt": "guide\n"})

    result = published.publish()

    assert result.returncode == 0, result.stderr
    assert published.message(published.gitlab) == "Update: 2 changes\n\n- Add a guide\n- Add notes"
    assert published.bare(published.gitlab, "rev-list", "--count", "main") == "2"


def test_single_commit_message_loses_its_attribution_trailers(published: Scratch) -> None:
    message = (
        "Add notes\n\nThe notes explain the layout.\n\n"
        "Co-authored-by: Someone <someone@example.invalid>\n"
        "Signed-off-by: Someone Else <else@example.invalid>\n"
    )
    published.commit(message, {"notes.txt": "notes\n"})

    result = published.publish()

    assert result.returncode == 0, result.stderr
    assert published.message(published.gitlab) == "Add notes\n\nThe notes explain the layout."


def test_a_missing_bash_fails_instead_of_skipping_where_ci_requires_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys.modules[__name__], "_git_for_windows_shell", lambda: None)
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    monkeypatch.delenv("MINING_PIPELINE_REQUIRE_BASH", raising=False)
    with pytest.raises(pytest.skip.Exception, match="needs a POSIX bash"):
        _require_shell()

    monkeypatch.setenv("MINING_PIPELINE_REQUIRE_BASH", "1")
    with pytest.raises(pytest.fail.Exception, match="needs a POSIX bash"):
        _require_shell()


def test_a_branch_named_origin_main_does_not_hide_unpushed_history(scratch: Scratch) -> None:
    scratch.commit("Add a private file by mistake", {"AGENTS.md": "local only\n"})
    removed = scratch.commit("Remove the private file", {"AGENTS.md": None})
    # git reads origin/main as this local branch, refs/heads/origin/main, before the
    # remote-tracking refs/remotes/origin/main, so the history up to it would look pushed.
    scratch.git("branch", "origin/main", removed)
    scratch.commit("Add notes", {"notes.txt": "notes\n"})
    before = scratch.state()

    result = scratch.publish("--github")

    assert result.returncode == 1
    assert "a commit not yet on GitHub holds local-only files" in result.stderr
    assert "AGENTS.md" in result.stderr
    assert scratch.state() == before


def test_a_tag_named_main_does_not_stand_in_for_the_main_branch(published: Scratch) -> None:
    # git reads main as refs/tags/main before refs/heads/main.
    published.git("tag", "main", "refs/heads/main")
    main = published.commit("Add notes", {"notes.txt": "notes\n"})

    result = published.publish("--github")

    assert result.returncode == 0, result.stderr
    assert published.head(published.origin) == main
    assert "notes.txt" in published.tree_paths(published.gitlab)
    assert published.publish_record() == main


@pytest.mark.parametrize(
    ("refusal", "reason"),
    [
        ("changed on GitLab", "GitLab's main differs from the last snapshot published from here"),
        ("no publish record", "refs/publish/gitlab is not set"),
        ("unreachable", "could not read GitLab's main"),
        ("empty snapshot", "the GitLab snapshot is empty"),
    ],
)
def test_a_gitlab_refusal_leaves_github_untouched(
    published: Scratch, tmp_path: Path, refusal: str, reason: str
) -> None:
    if refusal == "changed on GitLab":
        published.edit_on_gitlab()
    elif refusal == "no publish record":
        published.git("update-ref", "-d", "refs/publish/gitlab")
    elif refusal == "unreachable":
        published.git("remote", "set-url", "gitlab", (tmp_path / "missing.git").as_posix())
    else:
        published.drop_from_gitlab(".github", "src", "README.txt", "notes.txt")
    published.commit("Add notes", {"notes.txt": "notes\n"})
    before = published.state()

    result = published.publish("--github")

    assert result.returncode == 1
    assert reason in result.stderr
    assert "GitHub: pushing" not in result.stdout
    assert published.state() == before


def test_a_changed_gitlab_drop_does_not_block_the_next_publish(published: Scratch) -> None:
    published.drop_from_gitlab(".github", "src")
    main = published.commit("Add notes", {"notes.txt": "notes\n"})

    result = published.publish()

    assert result.returncode == 0, result.stderr
    assert published.tree_paths(published.gitlab) == {"README.txt", "notes.txt"}
    assert published.publish_record() == main
    assert published.snapshot_record() == published.head(published.gitlab)


def test_a_publish_recorded_by_an_older_script_is_matched_by_rebuilding_it(
    published: Scratch,
) -> None:
    published.git("update-ref", "-d", "refs/publish/gitlab-snapshot")
    main = published.commit("Add notes", {"notes.txt": "notes\n"})

    result = published.publish()

    assert result.returncode == 0, result.stderr
    assert "refs/publish/gitlab-snapshot is not set" in result.stderr
    assert published.publish_record() == main
    assert published.snapshot_record() == published.head(published.gitlab)


def test_an_older_record_with_a_changed_drop_refuses_and_names_the_way_out(
    published: Scratch,
) -> None:
    published.git("update-ref", "-d", "refs/publish/gitlab-snapshot")
    published.drop_from_gitlab(".github", "src")
    published.commit("Add notes", {"notes.txt": "notes\n"})
    before = published.state()
    gitlab_main = str(published.head(published.gitlab))

    refused = published.publish()

    assert refused.returncode == 1
    assert "or publish.gitlabDrop has changed since that publish" in refused.stderr
    assert f"git update-ref refs/publish/gitlab-snapshot {gitlab_main}" in refused.stderr
    assert published.state() == before
    published.git("update-ref", "refs/publish/gitlab-snapshot", gitlab_main)
    assert published.publish().returncode == 0
    assert published.tree_paths(published.gitlab) == {"README.txt", "notes.txt"}


def test_publishing_again_without_a_change_is_already_up_to_date(published: Scratch) -> None:
    before = published.state()

    result = published.publish()

    assert result.returncode == 0, result.stderr
    assert "GitLab: already up to date" in result.stdout
    assert published.state() == before


def test_main_without_new_commits_is_refused_rather_than_published_empty(
    published: Scratch,
) -> None:
    published.drop_from_gitlab(".github", "src")
    before = published.state()

    result = published.publish()

    assert result.returncode == 1
    assert "main has no commits since it was last published to GitLab" in result.stderr
    assert published.state() == before


def test_main_behind_the_last_publish_is_refused(published: Scratch) -> None:
    published.commit("Add notes", {"notes.txt": "notes\n"})
    assert published.publish().returncode == 0
    published.git("reset", "-q", "--hard", "HEAD~1")
    before = published.state()

    result = published.publish()

    assert result.returncode == 1
    assert "the commit last published to GitLab; publishing it would take GitLab back" in (
        result.stderr
    )
    assert published.state() == before
