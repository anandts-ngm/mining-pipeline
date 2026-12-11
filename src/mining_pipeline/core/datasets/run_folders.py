"""The scientific folder of a finished run that an operation reads, checked as that operation's."""

from __future__ import annotations

from pathlib import Path

__all__ = ["run_folder"]


def run_folder(folder: Path, operation: str, marker: str) -> tuple[Path, str]:
    """``folder``, the scientific folder of a finished ``operation`` run, and the run's id.

    The folder must hold ``marker``; an ``Operation_Facts.json`` beside it must name the
    operation. A sealed run's scientific folder is ``<run id>/phases/<phase>/scientific``; a
    folder outside that layout is its own id.
    """

    import json

    folder = Path(folder)
    facts = folder / "Operation_Facts.json"
    if facts.is_file():
        found = json.loads(facts.read_text(encoding="utf-8")).get("operation")
        if found != operation:
            raise ValueError(f"{folder} is a {found} run, not a {operation} run")
    if not (folder / marker).is_file():
        raise ValueError(f"{folder} is not a {operation} run: no {marker}")
    parents = folder.parents
    sealed = len(parents) >= 3 and parents[1].name == "phases"
    return folder, parents[2].name if sealed else folder.name
