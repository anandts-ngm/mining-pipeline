"""An IP checkpoint is reused only for the request it was written for, is computed once for
callers that ask at once, and is keyed on the readings exactly as the solver reads them."""

import json
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.ip import checkpoints
from mining_pipeline.core.ip.checkpoints import cached_fit, cached_spread, fingerprint
from mining_pipeline.core.ip.contracts import POSTERIOR_SETTINGS
from mining_pipeline.core.ip.solvers import FitResult
from mining_pipeline.core.linearised_posterior import SpreadEstimate


def _fit(offset: float = 0.0):
    return FitResult(np.arange(3.0) + offset, np.array([1.1, 1.9]), np.ones(3), {"status": "OK"})


def _never():
    raise AssertionError("a valid checkpoint for this request was computed again")


class Counted:
    def __init__(self, make):
        self.make, self.calls = make, 0
        self._lock = threading.Lock()

    def __call__(self):
        with self._lock:
            self.calls += 1
        return self.make()


def test_two_cold_callers_compute_one_fit_and_get_the_same_result(tmp_path):
    """The start barrier is outside the computation: both callers ask at once, one computes."""

    start = threading.Barrier(2)
    compute = Counted(_fit)

    def ask():
        start.wait(timeout=10)
        return cached_fit(tmp_path, "key", "dc", compute)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [future.result(timeout=30) for future in [pool.submit(ask) for _ in range(2)]]

    assert compute.calls == 1
    for result in results:
        np.testing.assert_array_equal(result.model, _fit().model)
    np.testing.assert_array_equal(cached_fit(tmp_path, "key", "dc", _never).model, _fit().model)


def test_a_failed_producer_keeps_its_error_and_the_next_caller_computes(tmp_path):
    def fail():
        raise RuntimeError("solver diverged")

    with pytest.raises(RuntimeError, match="solver diverged"):
        cached_fit(tmp_path, "key", "dc", fail)
    assert not (tmp_path / "key" / "dc.npz").exists()
    np.testing.assert_array_equal(cached_fit(tmp_path, "key", "dc", _fit).model, _fit().model)


def test_unrelated_keys_are_computed_side_by_side(tmp_path):
    both = threading.Barrier(2)

    def slow():
        both.wait(timeout=10)  # Only passes if the two keys compute at the same time.
        return _fit()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(cached_fit, tmp_path, key, "dc", slow) for key in ("a", "b")]
        assert all(future.result(timeout=30) is not None for future in futures)


def test_a_checkpoint_moved_to_another_key_or_stage_is_computed_again(tmp_path):
    cached_fit(tmp_path, "key1", "dc", _fit)
    for key, stage in (("key2", "dc"), ("key1", "dc_low")):
        (tmp_path / key).mkdir(exist_ok=True)
        shutil.copyfile(tmp_path / "key1" / "dc.npz", tmp_path / key / f"{stage}.npz")
        moved = Counted(lambda: _fit(10.0))

        result = cached_fit(tmp_path, key, stage, moved)

        assert moved.calls == 1, (key, stage)
        np.testing.assert_array_equal(result.model, _fit(10.0).model)
        np.testing.assert_array_equal(
            cached_fit(tmp_path, key, stage, _never).model, _fit(10.0).model
        )


def test_a_checkpoint_of_other_lengths_or_without_an_identity_is_computed_again(tmp_path):
    cached_fit(tmp_path, "key", "dc", _fit)
    longer = Counted(lambda: _fit())

    cached_fit(tmp_path, "key", "dc", longer, sizes={"model": 4})

    assert longer.calls == 1
    legacy = tmp_path / "legacy" / "dc.npz"
    legacy.parent.mkdir()
    fit = _fit()
    np.savez_compressed(
        legacy,
        model=fit.model,
        predicted=fit.predicted,
        sensitivity=fit.sensitivity,
        metadata=json.dumps(fit.metadata),
        sha256="0" * 64,
    )
    again = Counted(_fit)
    cached_fit(tmp_path, "legacy", "dc", again)
    assert again.calls == 1


def test_a_corrupt_checkpoint_is_recomputed(tmp_path):
    cached_fit(tmp_path, "key", "dc", _fit)
    (tmp_path / "key" / "dc.npz").write_bytes(b"interrupted download")
    result = cached_fit(tmp_path, "key", "dc", _fit)
    np.testing.assert_array_equal(result.model, _fit().model)


def test_a_posterior_is_read_back_only_for_its_variant_and_cells(tmp_path):
    settings = SimpleNamespace(**dict.fromkeys(POSTERIOR_SETTINGS, 1))
    # The record of an estimate made under these settings at its full rank, which is the only
    # estimate a checkpoint is read back as (``checkpoints._spread_matches``).
    made = {"max_rank": 1, "period_cells": 1, "check_cells": 1}
    record = {"settings": made, "data_directions": {"rank_cap": {"settings": 1, "used": 1}}}
    spread = SpreadEstimate(np.ones((3, 1, 1)), 2 * np.ones((3, 1, 1)), record)
    cached_spread(tmp_path, "key", "dc", settings, lambda: spread, cells=3)
    kept = cached_spread(tmp_path, "key", "dc", settings, _never, cells=3)
    np.testing.assert_array_equal(kept.blocks, spread.blocks)
    other = Counted(lambda: spread)

    cached_spread(tmp_path, "key", "dc", settings, other, cells=4)
    variant = SimpleNamespace(**dict.fromkeys(POSTERIOR_SETTINGS, 2))
    (written,) = (tmp_path / "key").glob("dc_posterior_*.npz")
    stage = checkpoints.hashlib.sha256(
        json.dumps(dict.fromkeys(sorted(POSTERIOR_SETTINGS), 2)).encode()
    ).hexdigest()[:12]
    shutil.copyfile(written, tmp_path / "key" / f"dc_posterior_{stage}.npz")
    cached_spread(tmp_path, "key", "dc", variant, other, cells=3)

    assert other.calls == 2


def _key(frame: pd.DataFrame) -> str:
    settings = SimpleNamespace(record=lambda: {"beta": 1.0})
    return fingerprint(settings, [np.arange(3.0)], (frame,))


def test_the_key_tells_readings_apart_that_json_would_round_together():
    """1.0 and the next float after it were one key through 15-digit JSON (REP-02)."""

    base = pd.DataFrame({"r_ohm": [1.0, 2.0], "line": ["L1", "L1"]})
    adjacent = base.assign(r_ohm=[np.nextafter(1.0, 2.0), 2.0])
    keys = {
        "base": _key(base),
        "adjacent": _key(adjacent),
        "permuted": _key(base.iloc[::-1].reset_index(drop=True)),
        "null": _key(base.assign(r_ohm=[np.nan, 2.0])),
        "units": _key(base.rename(columns={"r_ohm": "r_kohm"})),
        "text": _key(base.assign(line=["L1", "L2"])),
        "integer": _key(base.assign(r_ohm=[1, 2])),
    }
    assert len(set(keys.values())) == len(keys)
    assert _key(base.copy()) == keys["base"]
    located = base.copy()
    located.attrs["normalized_dataset"] = "C:/elsewhere/cache"
    assert _key(located) == keys["base"]
    contracted = base.copy()
    contracted.attrs["scientific_contract_fingerprint"] = "another survey"
    assert _key(contracted) != keys["base"]
