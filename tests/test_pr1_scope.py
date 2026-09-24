from __future__ import annotations

import subprocess
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


def test_only_agents_is_tracked_markdown() -> None:
    result = subprocess.run(
        ["git", "ls-files"],
        cwd=REPOSITORY_ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    markdown_suffixes = (".md", ".markdown", ".mdown", ".mdwn")
    tracked_markdown = [
        path
        for path in result.stdout.splitlines()
        if path.lower().endswith(markdown_suffixes) and (REPOSITORY_ROOT / path).is_file()
    ]
    assert sorted(tracked_markdown) == ["AGENTS.md"], (
        "Keep executable contracts and tests in source; do not add documentation archives. "
        f"Found: {sorted(tracked_markdown)}"
    )
