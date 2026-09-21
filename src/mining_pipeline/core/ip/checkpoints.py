"""Resume completed numerical stages only when inputs, settings and solver code match."""

from __future__ import annotations

import hashlib
import json
import logging
from contextlib import suppress
from dataclasses import asdict
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

import numpy as np

from .solvers import FitResult


def fingerprint(settings, arrays, frames=()):
    digest = hashlib.sha256(json.dumps(asdict(settings), sort_keys=True).encode())
    for source in sorted(Path(__file__).parent.glob("*.py")):
        digest.update(source.name.encode())
        digest.update(source.read_bytes())
    for package in ("simpeg", "discretize", "numpy", "pymatsolver", "pydiso", "pypardiso", "mkl"):
        with suppress(PackageNotFoundError):
            digest.update(f"{package}={version(package)}".encode())
    for value in arrays:
        array = np.ascontiguousarray(value)
        digest.update(str((array.shape, array.dtype)).encode())
        digest.update(array.tobytes())
    for frame in frames:
        digest.update(frame.to_json(orient="split", double_precision=15).encode())
    return digest.hexdigest()


def cached_fit(directory, key, stage, compute):
    path = Path(directory) / key / f"{stage}.npz" if directory is not None else None
    log = logging.getLogger(__name__)
    if path is not None and path.is_file():
        with np.load(path, allow_pickle=False) as saved:
            result = FitResult(
                saved["model"],
                saved["predicted"],
                saved["sensitivity"],
                json.loads(str(saved["metadata"].item())),
            )
        log.info("IP stage %s: loaded completed checkpoint", stage)
        return result
    log.info("IP stage %s: computing", stage)
    result = compute()
    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".npz.tmp")
        with temporary.open("wb") as stream:
            np.savez_compressed(
                stream,
                model=result.model,
                predicted=result.predicted,
                sensitivity=result.sensitivity,
                metadata=json.dumps(result.metadata),
            )
        temporary.replace(path)
    return result
