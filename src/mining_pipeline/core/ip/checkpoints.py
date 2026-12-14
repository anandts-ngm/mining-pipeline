"""Resume completed numerical stages only when inputs, settings and solver code match."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from contextlib import suppress
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import BadZipFile

import numpy as np

from mining_pipeline.core.datasets.code_identity import scoped_code_digest
from mining_pipeline.core.datasets.directory_transaction import destination_lock

from .contracts import POSTERIOR_SETTINGS, PRODUCT_ONLY_SETTINGS, SCHEDULING_SETTINGS
from .solvers import FitResult


def fingerprint(settings, arrays, frames=()):
    unbound = PRODUCT_ONLY_SETTINGS | SCHEDULING_SETTINGS | POSTERIOR_SETTINGS
    fitted = {k: v for k, v in settings.record().items() if k not in unbound}
    digest = hashlib.sha256(json.dumps(fitted, sort_keys=True).encode())
    digest.update(scoped_code_digest(("mining_pipeline.core.ip.inversion",)).encode())
    for package in (
        "simpeg",
        "discretize",
        "numpy",
        "scipy",
        "pymatsolver",
        "pydiso",
        "pypardiso",
        "mkl",
    ):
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
    if directory is None:
        return compute()
    if not all(re.fullmatch(r"[A-Za-z0-9_-]+", part) for part in (key, stage)):
        raise ValueError("checkpoint key and stage must be single safe path components")
    path = Path(directory) / key / f"{stage}.npz" if directory is not None else None
    log = logging.getLogger(__name__)
    if path is not None and path.is_file():
        try:
            with (
                destination_lock(path, wait_seconds=30),
                np.load(path, allow_pickle=False) as saved,
            ):
                result = FitResult(
                    saved["model"],
                    saved["predicted"],
                    saved["sensitivity"],
                    json.loads(str(saved["metadata"].item())),
                )
                if str(saved["sha256"].item()) != _result_digest(result):
                    raise ValueError("checkpoint content digest changed")
            log.info("IP stage %s: loaded completed checkpoint", stage)
            return result
        except (OSError, ValueError, KeyError, BadZipFile, EOFError) as exc:
            log.warning("IP stage %s: invalid checkpoint; recomputing (%s)", stage, exc)
    log.info("IP stage %s: computing", stage)
    result = compute()
    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with NamedTemporaryFile(dir=path.parent, suffix=".npz.tmp", delete=False) as stream:
                temporary = Path(stream.name)
                np.savez_compressed(
                    stream,
                    model=result.model,
                    predicted=result.predicted,
                    sensitivity=result.sensitivity,
                    metadata=json.dumps(result.metadata),
                    sha256=_result_digest(result),
                )
                stream.flush()
                os.fsync(stream.fileno())
            with destination_lock(path, wait_seconds=30):
                temporary.replace(path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    return result


def cached_spread(directory, key, stage, settings, compute):
    """``compute()``'s linearised posterior (a ``SpreadEstimate``), kept as a checkpoint beside
    the fits of ``key`` like ``cached_fit``'s. The fit's key does not hold the posterior's
    settings, so the stage's name does. A checkpoint is reused only where its own record says it
    is the estimate of the requested settings at their full rank (``_spread_matches``): one
    made at a rank memory once lowered, or under other settings, is estimated again."""

    from mining_pipeline.core.linearised_posterior import SpreadEstimate

    if directory is None:
        return compute()
    chosen = json.dumps({name: getattr(settings, name) for name in sorted(POSTERIOR_SETTINGS)})
    stage = f"{stage}_posterior_{hashlib.sha256(chosen.encode()).hexdigest()[:12]}"
    if not all(re.fullmatch(r"[A-Za-z0-9_-]+", part) for part in (key, stage)):
        raise ValueError("checkpoint key and stage must be single safe path components")
    path = Path(directory) / key / f"{stage}.npz"
    log = logging.getLogger(__name__)
    if path.is_file():
        try:
            with (
                destination_lock(path, wait_seconds=30),
                np.load(path, allow_pickle=False) as saved,
            ):
                result = SpreadEstimate(
                    np.array(saved["blocks"]),
                    np.array(saved["prior"]),
                    json.loads(str(saved["record"].item())),
                )
                if str(saved["sha256"].item()) != _spread_digest(result):
                    raise ValueError("checkpoint content digest changed")
                _spread_matches(result.record, settings)
            log.info("IP stage %s: loaded completed checkpoint", stage)
            return result
        except (OSError, ValueError, KeyError, BadZipFile, EOFError) as exc:
            log.warning("IP stage %s: invalid checkpoint; recomputing (%s)", stage, exc)
    log.info("IP stage %s: computing", stage)
    result = compute()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, suffix=".npz.tmp", delete=False) as stream:
            temporary = Path(stream.name)
            np.savez_compressed(
                stream,
                blocks=result.blocks,
                prior=result.prior,
                record=json.dumps(result.record),
                sha256=_spread_digest(result),
            )
            stream.flush()
            os.fsync(stream.fileno())
        with destination_lock(path, wait_seconds=30):
            temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return result


def _spread_matches(record, settings) -> None:
    """Refuse a checkpointed estimate whose record is not the requested settings' estimate."""

    wanted = {
        "max_rank": settings.posterior_max_rank,
        "period_cells": settings.posterior_period_cells,
        "check_cells": settings.posterior_check_cells,
    }
    made = {name: (record.get("settings") or {}).get(name) for name in wanted}
    if made != wanted:
        raise ValueError(f"checkpointed posterior was made under {made}, not {wanted}")
    cap = (record.get("data_directions") or {}).get("rank_cap") or {}
    if cap.get("used") != wanted["max_rank"]:
        raise ValueError(
            f"checkpointed posterior kept at most {cap.get('used')} directions, not the "
            f"{wanted['max_rank']} its settings ask for"
        )


def _spread_digest(result):
    # Held cells have no standard deviation, so the blocks may hold NaN where a fit's arrays may
    # not; the digest covers their bytes as they are.
    digest = hashlib.sha256(json.dumps(result.record, sort_keys=True).encode())
    for values in (result.blocks, result.prior):
        blocks = np.ascontiguousarray(values, dtype=float)
        if blocks.ndim != 3 or not len(blocks) or blocks.shape[1] != blocks.shape[2]:
            raise ValueError("checkpointed posterior blocks must be one square block per cell")
        digest.update(str((blocks.shape, blocks.dtype)).encode())
        digest.update(blocks.tobytes())
    return digest.hexdigest()


def _result_digest(result):
    digest = hashlib.sha256(json.dumps(result.metadata, sort_keys=True).encode())
    for value in (result.model, result.predicted, result.sensitivity):
        array = np.ascontiguousarray(value)
        if array.ndim != 1 or not len(array) or not np.isfinite(array).all():
            raise ValueError("checkpoint arrays must be finite, nonempty vectors")
        digest.update(str((array.shape, array.dtype)).encode())
        digest.update(array.tobytes())
    if result.model.shape != result.sensitivity.shape:
        raise ValueError("checkpoint sensitivity and model lengths differ")
    return digest.hexdigest()
