"""Delivery copies and atomic publication retain the source bytes."""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.engine.publication.delivery_refresh import (
    clone_delivery,
    contained,
)


@pytest.mark.parametrize("read_error", [PermissionError, FileNotFoundError])
def test_atomic_publication_retries_when_a_competing_writer_prevents_reading(
    tmp_path, monkeypatch, read_error
):
    from mining_pipeline.core.datasets import atomic

    target = tmp_path / "dataset.json"
    target.write_bytes(b"previous complete contents")
    replace = atomic.os.replace
    read = Path.read_bytes
    blocked = True

    def competing_replace(source, destination):
        nonlocal blocked
        if blocked:
            blocked = False
            raise PermissionError("destination held by another publisher")
        return replace(source, destination)

    def competing_read(path):
        if path == target:
            raise read_error("destination changes during the fallback read")
        return read(path)

    monkeypatch.setattr(atomic.os, "replace", competing_replace)
    monkeypatch.setattr(Path, "read_bytes", competing_read)
    atomic_bytes(target, b"new complete contents")
    assert read(target) == b"new complete contents"
    assert set(tmp_path.iterdir()) == {target}


def test_atomic_publication_preserves_previous_bytes_if_destination_stays_locked(
    tmp_path, monkeypatch
):
    from mining_pipeline.core.datasets import atomic

    target = tmp_path / "dataset.json"
    target.write_bytes(b"previous complete contents")
    read = Path.read_bytes

    def locked(*args):
        raise PermissionError("destination remains locked")

    monkeypatch.setattr(atomic.os, "replace", locked)
    monkeypatch.setattr(Path, "read_bytes", locked)
    monkeypatch.setattr(atomic.time, "sleep", lambda _: None)
    with pytest.raises(PermissionError, match="destination remains locked"):
        atomic_bytes(target, b"new complete contents")
    assert read(target) == b"previous complete contents"
    assert set(tmp_path.iterdir()) == {target}


def test_editing_a_cloned_database_preserves_the_previous_delivery(tmp_path):
    base = tmp_path / "base"
    base.mkdir()
    with closing(sqlite3.connect(base / "samples.gpkg")) as connection:
        connection.execute("CREATE TABLE samples(value REAL)")
        connection.execute("INSERT INTO samples VALUES (1)")
        connection.commit()
    output = tmp_path / "updated"
    clone_delivery(base, output)
    with closing(sqlite3.connect(output / "samples.gpkg")) as connection:
        connection.execute("UPDATE samples SET value=999")
        connection.commit()
    with closing(sqlite3.connect(base / "samples.gpkg")) as connection:
        assert connection.execute("SELECT value FROM samples").fetchone() == (1,)


def test_clone_and_containment_refuse_path_escape(tmp_path):
    base = tmp_path / "base"
    base.mkdir()
    (base / "model.npy").write_bytes(b"original")
    output = tmp_path / "output"
    clone_delivery(base, output)
    with pytest.raises(ValueError, match="inside"):
        contained(output, "../escape")
    with pytest.raises(ValueError, match="outside"):
        clone_delivery(base, base / "nested")
