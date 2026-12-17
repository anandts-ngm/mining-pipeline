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
from mining_pipeline.core.datasets.shared_results import producing

from .contracts import POSTERIOR_SETTINGS, UNFITTED_SETTINGS
from .solvers import FitResult

#: The checkpoint format: each file holds what it was written for (its key, stage and kind) inside
#: the content its digest covers, and is read only for that request. Files of the first format
#: recorded neither and are computed again (the audit of 13cc647d, REP-01).
CHECKPOINT_FORMAT = "mining-pipeline/ip-checkpoint-2"
#: The key's own format: the reading frames hashed value by value as their types hold them
#: (REP-02), not through 15-digit JSON, which let two readings one float apart share a key. Since
#: the third, a key holds only what its fits read (PER-01): no setting of ``UNFITTED_SETTINGS``,
#: and of the readings only the columns the fits are handed (``inversion.fitted_readings``).
_KEY_FORMAT = b"mining-pipeline/ip-checkpoint-key-3"
#: Frame attributes that name where a table was read from on this machine, not what it holds.
_LOCAL_ATTRIBUTES = frozenset({"normalized_dataset"})


def fingerprint(settings, arrays, frames=()):
    fitted = {k: v for k, v in settings.record().items() if k not in UNFITTED_SETTINGS}
    digest = hashlib.sha256(_KEY_FORMAT)
    digest.update(json.dumps(fitted, sort_keys=True).encode())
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
        _hash_frame(digest, frame)
    return digest.hexdigest()


def _hash_frame(digest, frame) -> None:
    """Every value of ``frame`` as its type holds it, in order: the index and each column with
    its name, type and length; numbers by their bytes, so adjacent floats differ, and other
    values tagged with their type (a float by its exact hexadecimal form). The table's recorded
    identity (its scientific contract: units, coordinates) is included, its local path is not."""

    attributes = {
        key: value for key, value in sorted(frame.attrs.items()) if key not in _LOCAL_ATTRIBUTES
    }
    digest.update(b"frame|" + json.dumps(attributes, sort_keys=True, default=str).encode())
    series = [("index", frame.index.to_series()), *(("column", frame[c]) for c in frame.columns)]
    for (role, values), name in zip(series, [None, *frame.columns], strict=True):
        dtype = values.dtype
        digest.update(json.dumps([role, str(name), str(dtype), len(values)]).encode())
        if isinstance(dtype, np.dtype) and dtype.kind in "biufcmM":
            digest.update(np.ascontiguousarray(values.to_numpy()).tobytes())
        else:
            digest.update(json.dumps([_typed(value) for value in values.to_numpy()]).encode())


def _typed(value) -> list:
    if value is None or (not isinstance(value, str | bytes) and _missing(value)):
        return ["null"]
    if isinstance(value, bool | np.bool_):
        return ["bool", bool(value)]
    if isinstance(value, int | np.integer):
        return ["int", int(value)]
    if isinstance(value, float | np.floating):
        return ["float", float(value).hex()]
    if isinstance(value, str):
        return ["str", value]
    return [type(value).__name__, repr(value)]


def _missing(value) -> bool:
    import pandas as pd

    try:
        return bool(pd.isna(value))
    except TypeError, ValueError:
        return False


def _identity(kind: str, key: str, stage: str) -> dict:
    return {"format": CHECKPOINT_FORMAT, "kind": kind, "key": key, "stage": stage}


def _content_digest(identity: dict, record: dict, arrays) -> str:
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode())
    digest.update(json.dumps(record, sort_keys=True).encode())
    for value in arrays:
        array = np.ascontiguousarray(value)
        digest.update(str((array.shape, array.dtype)).encode())
        digest.update(array.tobytes())
    return digest.hexdigest()


def _checkpoint_path(directory, key, stage) -> Path:
    if not all(re.fullmatch(r"[A-Za-z0-9_-]+", part) for part in (key, stage)):
        raise ValueError("checkpoint key and stage must be single safe path components")
    return Path(directory) / key / f"{stage}.npz"


def _reuse(path: Path, stage: str, read):
    """``read(saved)``'s result from the checkpoint at ``path``, or None where there is none
    or it is not this request's or not whole."""

    if not path.is_file():
        return None
    log = logging.getLogger(__name__)
    try:
        with destination_lock(path, wait_seconds=30), np.load(path, allow_pickle=False) as saved:
            if "identity" not in saved.files:
                raise ValueError(f"written before {CHECKPOINT_FORMAT}, it records no identity")
            result = read(saved, json.loads(str(saved["identity"].item())))
        log.info("IP stage %s: loaded completed checkpoint", stage)
        return result
    except (OSError, ValueError, KeyError, BadZipFile, EOFError) as exc:
        log.warning("IP stage %s: checkpoint not reused; recomputing (%s)", stage, exc)
        return None


def _keep(path: Path, identity: dict, arrays: dict, record: dict, digest: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, suffix=".npz.tmp", delete=False) as stream:
            temporary = Path(stream.name)
            np.savez_compressed(
                stream,
                **arrays,
                identity=json.dumps(identity, sort_keys=True),
                record=json.dumps(record),
                sha256=digest,
            )
            stream.flush()
            os.fsync(stream.fileno())
        with destination_lock(path, wait_seconds=30):
            temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _checked(identity: dict, expected: dict, sizes: dict[str, int], arrays: dict) -> None:
    if identity != expected:
        raise ValueError(f"checkpoint was written for {identity}, not {expected}")
    for name, size in sizes.items():
        if len(arrays[name]) != size:
            raise ValueError(f"checkpoint {name} holds {len(arrays[name])} values, not {size}")


def cached_fit(directory, key, stage, compute, *, sizes: dict[str, int] | None = None):
    """``compute()``'s fit, kept under ``directory/key/stage.npz`` and read back only for the
    same key and stage and, where ``sizes`` gives them, the expected lengths of its ``model``,
    ``predicted`` or ``sensitivity``. Callers asking for one checkpoint at once compute it once
    (``shared_results.producing``)."""

    if directory is None:
        return compute()
    path = _checkpoint_path(directory, key, stage)
    expected = _identity("fit", key, stage)
    sizes = dict(sizes or {})

    def read(saved, identity):
        arrays = {name: saved[name] for name in ("model", "predicted", "sensitivity")}
        _checked(identity, expected, sizes, arrays)
        result = FitResult(
            arrays["model"],
            arrays["predicted"],
            arrays["sensitivity"],
            json.loads(str(saved["record"].item())),
        )
        if str(saved["sha256"].item()) != _result_digest(result, identity):
            raise ValueError("checkpoint content digest changed")
        return result

    found = _reuse(path, stage, read)
    if found is not None:
        return found
    with producing(path):
        found = _reuse(path, stage, read)
        if found is not None:
            return found
        logging.getLogger(__name__).info("IP stage %s: computing", stage)
        result = compute()
        _keep(
            path,
            expected,
            {
                "model": result.model,
                "predicted": result.predicted,
                "sensitivity": result.sensitivity,
            },
            result.metadata,
            _result_digest(result, expected),
        )
    return result


def cached_spread(directory, key, stage, settings, compute, *, cells: int | None = None):
    """``compute()``'s linearised posterior (a ``SpreadEstimate``), kept as a checkpoint beside
    the fits of ``key`` like ``cached_fit``'s and read back only for the same key, stage and,
    where given, number of ``cells``. The fit's key does not hold the posterior's settings, so
    the stage's name does. A checkpoint is reused only where its own record says it is the
    estimate of the requested settings at their full rank (``_spread_matches``): one made at a
    rank memory once lowered, or under other settings, is estimated again."""

    from mining_pipeline.core.linearised_posterior import SpreadEstimate

    if directory is None:
        return compute()
    chosen = json.dumps({name: getattr(settings, name) for name in sorted(POSTERIOR_SETTINGS)})
    stage = f"{stage}_posterior_{hashlib.sha256(chosen.encode()).hexdigest()[:12]}"
    path = _checkpoint_path(directory, key, stage)
    expected = _identity("posterior", key, stage)
    sizes = {} if cells is None else {"blocks": cells, "prior": cells}

    def read(saved, identity):
        arrays = {name: np.array(saved[name]) for name in ("blocks", "prior")}
        _checked(identity, expected, sizes, arrays)
        result = SpreadEstimate(
            arrays["blocks"], arrays["prior"], json.loads(str(saved["record"].item()))
        )
        if str(saved["sha256"].item()) != _spread_digest(result, identity):
            raise ValueError("checkpoint content digest changed")
        _spread_matches(result.record, settings)
        return result

    found = _reuse(path, stage, read)
    if found is not None:
        return found
    with producing(path):
        found = _reuse(path, stage, read)
        if found is not None:
            return found
        logging.getLogger(__name__).info("IP stage %s: computing", stage)
        result = compute()
        _keep(
            path,
            expected,
            {"blocks": result.blocks, "prior": result.prior},
            result.record,
            _spread_digest(result, expected),
        )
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


def _spread_digest(result, identity):
    # Held cells have no standard deviation, so the blocks may hold NaN where a fit's arrays may
    # not; the digest covers their bytes as they are.
    blocks = [np.ascontiguousarray(values, dtype=float) for values in (result.blocks, result.prior)]
    for values in blocks:
        if values.ndim != 3 or not len(values) or values.shape[1] != values.shape[2]:
            raise ValueError("checkpointed posterior blocks must be one square block per cell")
    return _content_digest(identity, result.record, blocks)


def _result_digest(result, identity):
    arrays = [np.ascontiguousarray(v) for v in (result.model, result.predicted, result.sensitivity)]
    for array in arrays:
        if array.ndim != 1 or not len(array) or not np.isfinite(array).all():
            raise ValueError("checkpoint arrays must be finite, nonempty vectors")
    if result.model.shape != result.sensitivity.shape:
        raise ValueError("checkpoint sensitivity and model lengths differ")
    return _content_digest(identity, result.metadata, arrays)
