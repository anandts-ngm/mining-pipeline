"""Edit a package module as its code identity reads it, leaving the file untouched."""

from functools import cache
from pathlib import Path

import mining_pipeline
from mining_pipeline.core.datasets import normalized_data


def add_comment(monkeypatch, module: str) -> None:
    """Make every code identity read ``module`` (a path under the package) with a comment
    appended, and forget the reader identities this process has already worked out."""

    target = (Path(mining_pipeline.__file__).parent / module).resolve()
    assert target.is_file(), target
    read_bytes = Path.read_bytes

    def read(path):
        content = read_bytes(path)
        return content + b"\n# A comment a test added.\n" if path.resolve() == target else content

    monkeypatch.setattr(Path, "read_bytes", read)
    # A fresh memo for this test alone; the process's own memo comes back when the test ends.
    monkeypatch.setattr(
        normalized_data, "_reader_identity", cache(normalized_data._reader_identity.__wrapped__)
    )
