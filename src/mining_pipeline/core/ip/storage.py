"""Complete, verified IP result collections; numerical caches remain outside them."""

from __future__ import annotations

import json
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.directory_transaction import (
    destination_lock,
    install_directory,
    recover_directory,
)
from mining_pipeline.core.datasets.run_artifacts import sha256_file

MANIFEST = "IP_Collection.json"
_READS: ContextVar[frozenset[str]] = ContextVar("ip_collection_reads", default=frozenset())


def collection_scope(output: Path, prefix: str, method: str) -> Path:
    """Resolve the current collection, with a read-only adapter for older deliveries."""
    if method not in {"2D", "3D"}:
        raise ValueError(f"Unknown IP method: {method}")
    scope = Path(output) / "inversion" / f"IP_{method}"
    manifest = scope / MANIFEST
    if manifest.is_file():
        payload = verify_collection(scope)
        if payload.get("prefix") != prefix or payload.get("method") != method:
            raise ValueError(f"IP collection identity does not match {prefix}/{method}: {manifest}")
        return scope
    if method == "2D" and scope.is_dir() and any(scope.iterdir()):
        raise ValueError(f"Managed IP collection is missing its manifest: {scope}")
    return Path(output) if method == "2D" else scope


@contextmanager
def read_collection(output: Path, prefix: str, method: str):
    """Hold one method's result membership stable across a consumer's file reads."""
    managed = Path(output) / "inversion" / f"IP_{method}"
    key = str(managed.resolve())
    if key in _READS.get():
        yield collection_scope(output, prefix, method)
        return
    managed.parent.mkdir(parents=True, exist_ok=True)
    recover_directory(managed)
    with destination_lock(managed, wait_seconds=5):
        read_context = _READS.set(_READS.get() | {key})
        try:
            yield collection_scope(output, prefix, method)
        finally:
            _READS.reset(read_context)


def verify_collection(scope: Path) -> dict:
    document = json.loads((scope / MANIFEST).read_text(encoding="utf8"))
    if document.get("version") != 1 or document.get("method") not in {"2D", "3D"}:
        raise ValueError("Unsupported IP collection manifest")
    entries = document["files"]
    actual = {p.relative_to(scope).as_posix() for p in scope.rglob("*") if p.is_file()}
    if actual != set(entries) | {MANIFEST}:
        raise ValueError("IP collection inventory differs from its manifest")
    for name, identity in entries.items():
        path = scope / name
        if path.is_symlink() or not path.resolve().is_relative_to(scope.resolve()):
            raise ValueError("Unsafe IP collection member")
        if path.stat().st_size != identity["bytes"] or sha256_file(path) != identity["sha256"]:
            raise ValueError(f"IP collection member changed: {name}")
    return document


def publish_collection(stage: Path, output: Path, prefix: str, method: str, line_ids) -> Path:
    """Replace one method's complete membership only after every product verifies."""
    files = {
        p.relative_to(stage).as_posix(): {"bytes": p.stat().st_size, "sha256": sha256_file(p)}
        for p in sorted(stage.rglob("*"))
        if p.is_file()
    }
    if not files:
        raise ValueError("Cannot publish an empty IP collection")
    document = {
        "version": 1,
        "prefix": prefix,
        "method": method,
        "line_ids": sorted(map(str, line_ids)),
        "files": files,
    }
    atomic_bytes(stage / MANIFEST, (json.dumps(document, indent=2) + "\n").encode())
    destination = Path(output) / "inversion" / f"IP_{method}"

    def validate_destination(path):
        if (path / MANIFEST).is_file():
            existing = verify_collection(path)
            if existing["prefix"] != prefix or existing["method"] != method:
                raise ValueError("IP collection identity differs from the existing destination")
        elif method == "2D" and path.is_dir() and any(path.iterdir()):
            raise ValueError("Managed IP collection is missing its manifest")

    install_directory(
        stage, destination, verify_collection, validate_destination=validate_destination
    )
    return destination


def collection_files(output: Path, prefix: str, method: str) -> tuple[Path, ...]:
    scope = collection_scope(output, prefix, method)
    if (scope / MANIFEST).is_file():
        document = verify_collection(scope)
        return tuple(scope / name for name in document["files"])
    return ()
