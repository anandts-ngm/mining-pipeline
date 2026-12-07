"""Tests for ``tools/git-local-docs``, which carries the local-only documents into worktrees and back.

Each test runs the script with a POSIX bash against a scratch repository and a real linked
worktree of it, with git configuration isolated from the machine's. The scratch architecture.md
mixes CRLF and LF lines and holds non-ASCII text, as the workstation's does, so every check of
the documents compares bytes.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.helpers import bash
from tests.helpers.bash import Shell, isolated_environment, require_shell

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPOSITORY_ROOT / "tools" / "git-local-docs"
ARCHITECTURE = (
    "# Architecture\r\n"
    "\r\n"
    "## Intake\r\n"
    "\r\n"
    "Intake reads text and numeric files.\r\n"
    "\r\n"
    "## Publishing\r\n"
    "\r\n"
    "`git publish` publishes committed main.\r\n"
    "\r\n"
    "## Viewer\r\n"
    "\n"
    "The view draws shells for Нэргүй Өндөр.\n"
    "\n"
    "It draws the holes.\n"
).encode()
AGENTS = (
    b"# AGENTS.md\n"
    b"\n"
    b"- Test every change.\n"
    b"\n"
    b"- Run the checks:\n"
    b"\n"
    b"  ```text\n"
    b"  uv run ruff check .\n"
    b"  ```\n"
)
IGNORED = "AGENTS.md\narchitecture.md\n/config/*\nnotes/\n"


@dataclass(frozen=True)
class Checkouts:
    """A scratch repository's main checkout and one linked worktree of it."""

    main: Path
    worktree: Path
    env: dict[str, str]
    shell: Shell

    def git(self, *args: str, cwd: Path | None = None) -> str:
        result = subprocess.run(
            ["git", *args], cwd=cwd or self.main, env=self.env, capture_output=True, check=True
        )
        return result.stdout.decode("utf-8").strip()

    def run(self, *args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            [str(self.shell.bash), SCRIPT.as_posix(), *args],
            cwd=cwd,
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

    def pull(self) -> subprocess.CompletedProcess[str]:
        return self.run("pull", cwd=self.worktree)

    def merge(self, *args: str) -> subprocess.CompletedProcess[str]:
        return self.run("merge", *args, cwd=self.main)

    def git_dir(self, checkout: Path) -> Path:
        return Path(self.git("rev-parse", "--absolute-git-dir", cwd=checkout))

    def base(self, name: str) -> Path:
        return self.git_dir(self.worktree) / "local-docs" / "base" / name

    def backups(self, checkout: Path) -> list[Path]:
        root = self.git_dir(checkout) / "local-docs" / "backup"
        return sorted(path for path in root.rglob("*") if path.is_file()) if root.exists() else []

    def replace(self, checkout: Path, name: str, old: bytes, new: bytes) -> None:
        """Edit a document in place, as an editor keeping its line endings would."""
        path = checkout / name
        content = path.read_bytes()
        assert content.count(old) == 1
        path.write_bytes(content.replace(old, new))


@pytest.fixture(scope="module")
def shell() -> Shell:
    return require_shell("git local-docs")


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory, shell: Shell) -> Path:
    """A main checkout with one commit and its local-only documents, built once and copied."""
    root = tmp_path_factory.mktemp("git_local_docs")
    env = isolated_environment(root, shell)
    main = root / "main"

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=main, env=env, capture_output=True, check=True)

    main.mkdir()
    git("init", "-q", "--template=", "-b", "main")
    git("config", "user.name", "Scratch Author")
    git("config", "user.email", "author@example.invalid")
    # The workstation's git converts line endings on checkout; the documents must not be.
    git("config", "core.autocrlf", "true")
    (main / ".gitignore").write_text(IGNORED, encoding="utf-8", newline="\n")
    (main / "README.txt").write_text("scratch repository\n", encoding="utf-8", newline="\n")
    git("add", "-A")
    git("commit", "-q", "-m", "Start the scratch project")
    (main / "architecture.md").write_bytes(ARCHITECTURE)
    (main / "AGENTS.md").write_bytes(AGENTS)
    return root


@pytest.fixture
def checkouts(template: Path, tmp_path: Path, shell: Shell) -> Checkouts:
    """The template's main checkout with a fresh linked worktree, ``wt``, beside it."""
    shutil.copytree(template, tmp_path, dirs_exist_ok=True)
    env = isolated_environment(tmp_path, shell)
    found = Checkouts(tmp_path / "main", tmp_path / "wt", env, shell)
    found.git("worktree", "add", "-q", "-b", "feature", str(found.worktree))
    return found


@pytest.fixture
def pulled(checkouts: Checkouts) -> Checkouts:
    result = checkouts.pull()
    assert result.returncode == 0, result.stderr
    return checkouts


def _passages(directory: Path, text: str) -> Path:
    path = directory / "PASSAGES.md"
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def test_script_is_tracked_executable_with_lf_line_endings() -> None:
    assert bash.tracked_script_violations(REPOSITORY_ROOT, "tools/git-local-docs") == []


def test_git_runs_the_script_as_its_local_docs_subcommand(checkouts: Checkouts) -> None:
    env = dict(checkouts.env, PATH=os.pathsep.join([str(SCRIPT.parent), checkouts.env["PATH"]]))

    result = subprocess.run(
        ["git", "local-docs", "-h"], cwd=checkouts.main, env=env, capture_output=True, text=True
    )

    assert result.returncode == 0, result.stderr
    assert "Usage: git local-docs <command>" in result.stdout


def test_pull_copies_main_documents_byte_for_byte_and_records_their_base(
    checkouts: Checkouts,
) -> None:
    result = checkouts.pull()

    assert result.returncode == 0, result.stderr
    assert "architecture.md: copied from the main checkout" in result.stdout
    assert (checkouts.worktree / "architecture.md").read_bytes() == ARCHITECTURE
    assert (checkouts.worktree / "AGENTS.md").read_bytes() == AGENTS
    assert checkouts.base("architecture.md").read_bytes() == ARCHITECTURE
    assert checkouts.base("AGENTS.md").read_bytes() == AGENTS
    assert checkouts.git("status", "--porcelain", "--ignored=no", cwd=checkouts.worktree) == ""


def test_merge_keeps_both_the_worktree_edits_and_main_edits_made_since_the_pull(
    pulled: Checkouts,
) -> None:
    pulled.replace(
        pulled.worktree, "architecture.md", b"It draws the holes.\n", b"It draws holes, too.\n"
    )
    pulled.replace(
        pulled.main, "architecture.md", b"numeric files.\r\n", b"numeric files only.\r\n"
    )
    main_before = (pulled.main / "architecture.md").read_bytes()

    result = pulled.merge("wt")

    assert result.returncode == 0, result.stderr
    expected = ARCHITECTURE.replace(b"numeric files.\r\n", b"numeric files only.\r\n").replace(
        b"It draws the holes.\n", b"It draws holes, too.\n"
    )
    assert (pulled.main / "architecture.md").read_bytes() == expected
    assert "architecture.md: merged from wt; merged three-way" in result.stdout
    assert "+1 -1 lines, in 1 place:" in result.stdout
    assert "(## Viewer)" in result.stdout
    assert "AGENTS.md: unchanged in the worktree" in result.stdout
    assert [path.read_bytes() for path in pulled.backups(pulled.main)] == [main_before]
    # main now holds the worktree's edits, so they are the base of the next merge.
    assert (
        pulled.base("architecture.md").read_bytes()
        == (pulled.worktree / "architecture.md").read_bytes()
    )
    assert pulled.merge("wt").stdout.strip() == (
        "architecture.md: unchanged in the worktree\n"
        "AGENTS.md: unchanged in the worktree\n"
        "Nothing to merge from wt."
    )


def test_merge_takes_the_worktree_copy_where_main_has_not_moved(pulled: Checkouts) -> None:
    pulled.replace(
        pulled.worktree,
        "AGENTS.md",
        b"- Test every change.\n",
        b"- Test every change.\n- Pull the documents first.\n",
    )

    result = pulled.merge(str(pulled.worktree))

    assert result.returncode == 0, result.stderr
    assert "AGENTS.md: merged from wt; main's copy has not changed since the pull" in result.stdout
    assert (pulled.main / "AGENTS.md").read_bytes() == (pulled.worktree / "AGENTS.md").read_bytes()
    assert (pulled.main / "architecture.md").read_bytes() == ARCHITECTURE


def _saved_with_lf(checkout: Path, name: str, old: bytes, new: bytes) -> None:
    """Edit a document as an editor that writes LF on every line would save it."""
    path = checkout / name
    content = path.read_bytes().replace(b"\r\n", b"\n")
    assert content.count(old) == 1
    path.write_bytes(content.replace(old, new))


def test_merge_gives_a_copy_saved_with_lf_its_base_line_endings_again(pulled: Checkouts) -> None:
    _saved_with_lf(
        pulled.worktree,
        "architecture.md",
        b"numeric files.\n",
        b"numeric files.\nIt refuses scans.\n",
    )

    result = pulled.merge("wt")

    assert result.returncode == 0, result.stderr
    assert "each line takes the base's ending" in result.stdout
    assert "architecture.md: merged from wt; main's copy has not changed since the pull" in (
        result.stdout
    )
    assert "+1 -0 lines, in 1 place:" in result.stdout
    assert (pulled.main / "architecture.md").read_bytes() == ARCHITECTURE.replace(
        b"numeric files.\r\n", b"numeric files.\r\nIt refuses scans.\r\n"
    )
    assert pulled.merge("wt").stdout.startswith("architecture.md: unchanged in the worktree")


def test_merge_of_a_copy_saved_with_lf_keeps_main_edits_without_conflict(
    pulled: Checkouts,
) -> None:
    _saved_with_lf(pulled.worktree, "architecture.md", b"the holes.\n", b"the holes in colour.\n")
    pulled.replace(pulled.main, "architecture.md", b"## Viewer\r\n", b"## The 3-D view\r\n")

    result = pulled.merge("wt")

    assert result.returncode == 0, result.stderr
    assert (pulled.main / "architecture.md").read_bytes() == ARCHITECTURE.replace(
        b"## Viewer\r\n", b"## The 3-D view\r\n"
    ).replace(b"the holes.\n", b"the holes in colour.\n")


def test_merge_gives_an_lf_document_saved_with_crlf_its_lf_again(pulled: Checkouts) -> None:
    path = pulled.worktree / "AGENTS.md"
    path.write_bytes(
        AGENTS.replace(b"- Test every change.\n", b"- Test every change.\n- Pull first.\n").replace(
            b"\n", b"\r\n"
        )
    )

    result = pulled.merge("wt")

    assert result.returncode == 0, result.stderr
    assert (pulled.main / "AGENTS.md").read_bytes() == AGENTS.replace(
        b"- Test every change.\n", b"- Test every change.\n- Pull first.\n"
    )


def test_a_copy_saved_with_lf_alone_is_unchanged(pulled: Checkouts) -> None:
    _saved_with_lf(pulled.worktree, "architecture.md", b"# Architecture\n", b"# Architecture\n")

    status = pulled.run("status", cwd=pulled.main)
    merged = pulled.merge("wt")

    assert "architecture.md: unchanged in the worktree since its last pull or merge" in (
        status.stdout
    )
    assert "Nothing to merge from wt." in merged.stdout
    assert (pulled.main / "architecture.md").read_bytes() == ARCHITECTURE


def test_pull_gives_a_copy_saved_with_lf_its_base_line_endings_and_merges_main(
    pulled: Checkouts,
) -> None:
    _saved_with_lf(pulled.worktree, "architecture.md", b"the holes.\n", b"the holes in colour.\n")
    pulled.replace(pulled.main, "architecture.md", b"## Viewer\r\n", b"## The 3-D view\r\n")

    result = pulled.pull()

    assert result.returncode == 0, result.stderr
    assert "each line takes the base's ending again" in result.stdout
    assert "architecture.md: main's changes merged into the edits here" in result.stdout
    assert (pulled.worktree / "architecture.md").read_bytes() == ARCHITECTURE.replace(
        b"## Viewer\r\n", b"## The 3-D view\r\n"
    ).replace(b"the holes.\n", b"the holes in colour.\n")


def test_conflicting_edits_refuse_and_leave_main_untouched(pulled: Checkouts) -> None:
    old = b"`git publish` publishes committed main.\r\n"
    pulled.replace(
        pulled.worktree, "architecture.md", old, b"`git publish` publishes to GitLab.\r\n"
    )
    pulled.replace(pulled.main, "architecture.md", old, b"`git publish` publishes to GitHub.\r\n")
    # A clean change to another document is held back too: a merge writes everything or nothing.
    pulled.replace(pulled.worktree, "AGENTS.md", b"- Test every change.\n", b"- Test it.\n")
    main_before = {
        name: (pulled.main / name).read_bytes() for name in ("architecture.md", "AGENTS.md")
    }

    result = pulled.merge("wt")

    assert result.returncode == 1
    conflict = pulled.git_dir(pulled.worktree) / "local-docs" / "conflict" / "architecture.md"
    assert f"the conflicted merge is {conflict.as_posix()}" in result.stderr
    assert "nothing was merged and main's documents are untouched" in result.stderr
    assert {name: (pulled.main / name).read_bytes() for name in main_before} == main_before
    assert pulled.backups(pulled.main) == []
    merged = conflict.read_bytes()
    assert b"<<<<<<< main checkout\r\n`git publish` publishes to GitHub.\r\n" in merged
    assert b"=======\r\n`git publish` publishes to GitLab.\r\n>>>>>>> wt\r\n" in merged


def test_a_conflict_is_resolved_in_the_worktree_and_then_merges(pulled: Checkouts) -> None:
    old = b"`git publish` publishes committed main.\r\n"
    pulled.replace(
        pulled.worktree, "architecture.md", old, b"`git publish` publishes to GitLab.\r\n"
    )
    pulled.replace(pulled.main, "architecture.md", old, b"`git publish` publishes to GitHub.\r\n")
    assert pulled.merge("wt").returncode == 1

    pulled_again = pulled.pull()

    assert pulled_again.returncode == 1
    assert "merged into the edits here with 1 conflict(s)" in pulled_again.stdout
    marked = (pulled.worktree / "architecture.md").read_bytes()
    assert b"<<<<<<< this worktree\r\n`git publish` publishes to GitLab.\r\n" in marked
    refused = pulled.merge("wt")
    assert refused.returncode == 1
    assert "holds unresolved conflict markers" in refused.stderr

    resolved = b"`git publish` publishes to GitLab, and to GitHub when asked.\r\n"
    (pulled.worktree / "architecture.md").write_bytes(ARCHITECTURE.replace(old, resolved))
    result = pulled.merge("wt")

    assert result.returncode == 0, result.stderr
    assert (pulled.main / "architecture.md").read_bytes() == ARCHITECTURE.replace(old, resolved)
    assert not (
        pulled.git_dir(pulled.worktree) / "local-docs" / "conflict" / "architecture.md"
    ).exists()


def test_pull_again_brings_main_forward_and_keeps_the_edits_made_here(pulled: Checkouts) -> None:
    pulled.replace(
        pulled.main, "architecture.md", b"numeric files.\r\n", b"numeric files only.\r\n"
    )

    refreshed = pulled.pull()

    assert refreshed.returncode == 0, refreshed.stderr
    assert "architecture.md: updated to main's current copy" in refreshed.stdout
    first = ARCHITECTURE.replace(b"numeric files.\r\n", b"numeric files only.\r\n")
    assert (pulled.worktree / "architecture.md").read_bytes() == first

    pulled.replace(pulled.worktree, "architecture.md", b"the holes.\n", b"the holes in colour.\n")
    pulled.replace(pulled.main, "architecture.md", b"## Viewer\r\n", b"## The 3-D view\r\n")
    merged = pulled.pull()

    assert merged.returncode == 0, merged.stderr
    assert "architecture.md: main's changes merged into the edits here" in merged.stdout
    both = first.replace(b"the holes.\n", b"the holes in colour.\n").replace(
        b"## Viewer\r\n", b"## The 3-D view\r\n"
    )
    assert (pulled.worktree / "architecture.md").read_bytes() == both
    assert (
        pulled.base("architecture.md").read_bytes()
        == (pulled.main / "architecture.md").read_bytes()
    )


def test_pull_refuses_a_copy_it_did_not_make(checkouts: Checkouts) -> None:
    (checkouts.worktree / "architecture.md").write_bytes(b"# Written by hand\n")

    result = checkouts.pull()

    assert result.returncode == 1
    assert "architecture.md is in this worktree but was not pulled" in result.stderr
    assert (checkouts.worktree / "architecture.md").read_bytes() == b"# Written by hand\n"
    assert not (checkouts.worktree / "AGENTS.md").exists()


def test_merge_refuses_a_copy_that_was_not_pulled(checkouts: Checkouts) -> None:
    (checkouts.worktree / "architecture.md").write_bytes(b"# Written by hand\n")

    result = checkouts.merge("wt")

    assert result.returncode == 1
    assert "architecture.md in wt was not pulled with git local-docs" in result.stderr
    assert (checkouts.main / "architecture.md").read_bytes() == ARCHITECTURE


def test_each_command_runs_only_where_it_belongs(pulled: Checkouts) -> None:
    in_main = pulled.run("pull", cwd=pulled.main)
    in_worktree = pulled.run("merge", "wt", cwd=pulled.worktree)
    itself = pulled.merge(str(pulled.main))

    assert in_main.returncode == 1
    assert "pull runs in a linked worktree" in in_main.stderr
    assert in_worktree.returncode == 1
    assert "merge runs in the main checkout" in in_worktree.stderr
    assert itself.returncode == 1
    assert "is the main checkout, not a linked worktree" in itself.stderr


def test_merge_dry_run_writes_nothing(pulled: Checkouts) -> None:
    pulled.replace(pulled.worktree, "architecture.md", b"the holes.\n", b"the holes in colour.\n")

    result = pulled.merge("--dry-run", "wt")

    assert result.returncode == 0, result.stderr
    assert "(dry run) architecture.md: would merge from wt" in result.stdout
    assert (pulled.main / "architecture.md").read_bytes() == ARCHITECTURE
    assert pulled.base("architecture.md").read_bytes() == ARCHITECTURE
    assert pulled.backups(pulled.main) == []


def test_status_tells_what_each_side_changed_since_the_pull(pulled: Checkouts) -> None:
    pulled.replace(pulled.worktree, "architecture.md", b"the holes.\n", b"the holes in colour.\n")
    pulled.replace(
        pulled.main, "architecture.md", b"numeric files.\r\n", b"numeric files only.\r\n"
    )

    from_main = pulled.run("status", cwd=pulled.main)
    from_worktree = pulled.run("status", cwd=pulled.worktree)

    assert from_main.returncode == 0, from_main.stderr
    assert from_main.stdout == from_worktree.stdout
    lines = from_main.stdout.splitlines()
    assert lines[0].endswith("/wt:")
    assert lines[1:] == [
        "  architecture.md: changed in the worktree since its last pull or merge (+1 -1 lines); "
        "main changed since then; would merge cleanly",
        "  AGENTS.md: unchanged in the worktree since its last pull or merge; "
        "main unchanged since then",
    ]


def test_documents_are_read_from_git_config(checkouts: Checkouts) -> None:
    (checkouts.main / "notes").mkdir()
    (checkouts.main / "notes" / "plan.md").write_bytes(b"# Plan\r\n")
    checkouts.git("config", "--add", "localDocs.document", "notes/plan.md")

    result = checkouts.pull()

    assert result.returncode == 0, result.stderr
    assert (checkouts.worktree / "notes" / "plan.md").read_bytes() == b"# Plan\r\n"
    assert not (checkouts.worktree / "architecture.md").exists()


@pytest.mark.parametrize(
    ("document", "reason"),
    [
        ("config/nergui.json", "is under config/, which this command never carries"),
        ("README.txt", "is tracked, so git carries it with the commits"),
        ("plan.md", "is not ignored by git"),
        ("../outside.md", "is not a path from the top level"),
    ],
)
def test_a_document_this_command_must_not_carry_is_refused(
    checkouts: Checkouts, document: str, reason: str
) -> None:
    checkouts.git("config", "--add", "localDocs.document", "architecture.md")
    checkouts.git("config", "--add", "localDocs.document", document)

    result = checkouts.pull()

    assert result.returncode == 1
    assert reason in result.stderr
    assert not (checkouts.worktree / "architecture.md").exists()


def test_apply_inline_pairs_keeps_each_stretch_line_endings(checkouts: Checkouts) -> None:
    passages = _passages(
        checkouts.main.parent,
        "1. OLD: Intake reads text and numeric files.\n"
        "   NEW: Intake reads text and numeric files.\n"
        "Spreadsheets are read sheet by sheet.\n"
        "\n"
        "2. OLD (heading): ## Publishing\n"
        "   NEW: ## Publishing and sharing\n"
        "\n"
        "3. OLD: It draws the holes.\n"
        "   NEW: It draws the holes.\n"
        "It draws the trenches.\n",
    )

    # A Windows path, with backslashes, as the coordinator would type it.
    result = checkouts.run("apply", str(passages), cwd=checkouts.main)

    assert result.returncode == 0, result.stderr
    expected = (
        ARCHITECTURE.replace(
            b"numeric files.\r\n", b"numeric files.\r\nSpreadsheets are read sheet by sheet.\r\n"
        )
        .replace(b"## Publishing\r\n", b"## Publishing and sharing\r\n")
        .replace(b"the holes.\n", b"the holes.\nIt draws the trenches.\n")
    )
    assert (checkouts.main / "architecture.md").read_bytes() == expected
    assert "pair 1, line 5: 1 line(s) replaced by 2, keeping its OLD" in result.stdout
    assert [path.read_bytes() for path in checkouts.backups(checkouts.main)] == [ARCHITECTURE]


def test_apply_fenced_pairs_to_the_document_named(checkouts: Checkouts) -> None:
    passages = _passages(
        checkouts.main.parent,
        "# AGENTS.md passages\n"
        "\n"
        "Notes before the pairs are skipped. Pair 2's texts hold a fence, so theirs is longer.\n"
        "\n"
        "1. OLD:\n"
        "\n"
        "```text\n"
        "- Test every change.\n"
        "```\n"
        "\n"
        "   NEW:\n"
        "\n"
        "```text\n"
        "- Test every change.\n"
        "- In a worktree, pull the documents first.\n"
        "```\n"
        "\n"
        "2. OLD:\n"
        "````text\n"
        "  ```text\n"
        "  uv run ruff check .\n"
        "  ```\n"
        "````\n"
        "   NEW:\n"
        "````text\n"
        "  ```text\n"
        "  uv run ruff check .\n"
        "  uv run ty check\n"
        "  ```\n"
        "````\n",
    )

    result = checkouts.run("apply", str(passages), "agents.md", cwd=checkouts.main)

    assert result.returncode == 0, result.stderr
    assert (checkouts.main / "AGENTS.md").read_bytes() == AGENTS.replace(
        b"- Test every change.\n",
        b"- Test every change.\n- In a worktree, pull the documents first.\n",
    ).replace(b"check .\n", b"check .\n  uv run ty check\n")
    assert (checkouts.main / "architecture.md").read_bytes() == ARCHITECTURE


def test_apply_matches_an_old_across_crlf_lines_and_writes_crlf(checkouts: Checkouts) -> None:
    passages = _passages(
        checkouts.main.parent,
        "1. OLD:\n"
        "```text\n"
        "## Publishing\n"
        "\n"
        "`git publish` publishes committed main.\n"
        "```\n"
        "   NEW:\n"
        "```text\n"
        "## Publishing\n"
        "\n"
        "`git publish` publishes committed main.\n"
        "\n"
        "`git local-docs` carries the local documents.\n"
        "```\n",
    )

    result = checkouts.run("apply", str(passages), cwd=checkouts.main)

    assert result.returncode == 0, result.stderr
    assert (checkouts.main / "architecture.md").read_bytes() == ARCHITECTURE.replace(
        b"committed main.\r\n",
        b"committed main.\r\n\r\n`git local-docs` carries the local documents.\r\n",
    )


@pytest.mark.parametrize(
    ("second", "reason"),
    [
        ("2. OLD: Nowhere in the document.\n   NEW: x\n", "pair 2: its OLD occurs 0 times"),
        (
            "2. OLD: draws\n   NEW: x\n",
            "pair 2: its OLD occurs 2 times in architecture.md (lines 13, 15)",
        ),
        ("2. OLD: text and numeric\n   NEW: x\n", "pair 2: its OLD overlaps pair 1's"),
        ("3. OLD: ## Viewer\n   NEW: x\n", "its pairs are numbered 1, 3"),
        ("2. OLD: ## Viewer\n", "pair 2 has no NEW"),
    ],
)
def test_apply_writes_nothing_unless_every_pair_applies_once(
    checkouts: Checkouts, second: str, reason: str
) -> None:
    passages = _passages(
        checkouts.main.parent,
        "1. OLD: Intake reads text\n   NEW: Intake reads all text\n\n" + second,
    )

    result = checkouts.run("apply", str(passages), cwd=checkouts.main)

    assert result.returncode == 1
    assert reason in result.stderr
    assert "nothing was written to architecture.md" in result.stderr
    assert (checkouts.main / "architecture.md").read_bytes() == ARCHITECTURE
    assert checkouts.backups(checkouts.main) == []


def test_apply_dry_run_writes_nothing(checkouts: Checkouts) -> None:
    passages = _passages(checkouts.main.parent, "1. OLD: ## Viewer\n   NEW: ## The 3-D view\n")

    result = checkouts.run("apply", "--dry-run", str(passages), cwd=checkouts.main)

    assert result.returncode == 0, result.stderr
    assert "every pair applies; nothing was written" in result.stdout
    assert (checkouts.main / "architecture.md").read_bytes() == ARCHITECTURE
