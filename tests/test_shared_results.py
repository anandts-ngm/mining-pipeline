"""A kept result is computed once per key and no one but the cache can reach its storage."""

from __future__ import annotations

import dataclasses
import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, NamedTuple

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.datasets.shared_results import (
    SingleFlight,
    freeze,
    handed,
    retained_bytes,
)


def test_a_caller_that_missed_before_another_kept_the_value_takes_it_instead_of_computing():
    """Between a caller's miss and its claim another caller computed and kept the value; the
    first claimed a key nobody held any longer and computed it again (REP-03)."""

    flight, kept, made = SingleFlight(), {}, []
    missed, resume = threading.Event(), threading.Event()

    def find(pause: bool) -> int | None:
        found = kept.get("key")
        if pause and found is None and not missed.is_set():
            missed.set()
            assert resume.wait(timeout=30)
        return found

    def compute() -> int:
        made.append(1)
        kept["key"] = 7
        return 7

    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(flight.run, "key", lambda: find(True), compute)
        assert missed.wait(timeout=30)
        second = flight.run("key", lambda: find(False), compute)
        resume.set()
        assert first.result(timeout=30) == (7, False)
    assert second == (7, True) and made == [1]


def test_a_failed_producer_keeps_its_error_and_a_waiting_caller_computes_in_its_place():
    flight, started, release = SingleFlight(), threading.Event(), threading.Event()

    def failing() -> int:
        started.set()
        assert release.wait(timeout=30)
        raise RuntimeError("producer failed")

    with ThreadPoolExecutor(max_workers=2) as pool:
        owner = pool.submit(flight.run, "key", lambda: None, failing)
        assert started.wait(timeout=30)
        waiter = pool.submit(flight.run, "key", lambda: None, lambda: 5)
        release.set()
        with pytest.raises(RuntimeError, match="producer failed"):
            owner.result(timeout=30)
        assert waiter.result(timeout=30) == (5, True)


def test_unrelated_keys_are_computed_at_the_same_time():
    flight, both = SingleFlight(), threading.Barrier(2)

    def compute(value: int) -> int:
        both.wait(timeout=30)
        return value

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda v: flight.run(v, lambda: None, lambda: compute(v)), [1, 2]))
    assert results == [(1, True), (2, True)]


def _storage(array: np.ndarray) -> Any:
    owner: Any = array
    while isinstance(owner, np.ndarray):
        with pytest.raises(ValueError, match="WRITEABLE"):
            owner.setflags(write=True)
        owner = owner.base
    return owner


def test_a_kept_view_is_detached_from_the_writable_owner_its_producer_still_holds():
    """A read-only view kept the producer's writable array as its owner: writing into that
    owner changed the kept value from 2 to 832, and the 32 bytes counted held 800,000 (the
    review of 31c3a68f, REP-04 and REP-05)."""

    raw = np.arange(100_000.0)
    kept = freeze({"estimate": raw[:4]})
    raw[2] = 832.0
    assert kept["estimate"].tolist() == [0.0, 1.0, 2.0, 3.0]
    assert retained_bytes(kept) == 32
    assert isinstance(_storage(kept["estimate"]), bytes)


def test_no_caller_can_make_a_kept_array_writable_again():
    """An array that owned its storage could be made writable again by any caller holding it
    (REP-04); kept storage is bytes, which no flag makes writable."""

    kept = freeze({"estimate": np.arange(4.0)})
    for copy in (kept, handed(kept), handed(kept)):
        with pytest.raises(ValueError, match="read-only"):
            copy["estimate"][0] = 73.0
        assert isinstance(_storage(copy["estimate"]), bytes)
    assert handed(kept)["estimate"].tolist() == [0.0, 1.0, 2.0, 3.0]


@dataclasses.dataclass
class _Draw:
    latent: np.ndarray
    weight: float = 1.0


@dataclasses.dataclass
class _Model:
    xyz: np.ndarray
    hole: np.ndarray
    variograms: pd.DataFrame
    draws: tuple[_Draw, ...]
    summary: dict[str, Any]
    _systems: dict[str, Any] = dataclasses.field(default_factory=dict, init=False)


class _Pair(NamedTuple):
    left: np.ndarray
    right: np.ndarray


def _nested() -> tuple[dict[str, Any], dict[str, Any]]:
    """A result shaped like a grade fit's, and its producer's own handles on its parts."""

    grid = np.arange(24.0).reshape(4, 6)
    held = {
        "xyz": np.asfortranarray(np.arange(12.0).reshape(4, 3)),
        "hole": np.array(["H1", "H1", "H2", "H3"], dtype=object),
        "variograms": pd.DataFrame({"lag": [10.0, 20.0], "hole": ["H1", "H2"]}),
        "latent": np.arange(8.0).reshape(2, 4),
        "summary": {"nugget": [0.1, 0.2]},
        "grid": grid,
    }
    model = _Model(
        held["xyz"],
        held["hole"],
        held["variograms"],
        (_Draw(held["latent"]), _Draw(held["latent"][:, ::2], 0.5)),
        held["summary"],
    )
    model._systems["kriging"] = np.zeros(3)
    value = {
        "models": OrderedDict(Ag=model),
        "pairs": [_Pair(grid[:, 0], grid[1])],
        "records": np.array([(1.5, 2), (2.5, 3)], dtype=[("x", "f8"), ("n", "i4")]),
        "scalar": np.float64(1.5),
        "where": Path("model.ubc"),
        "frozen": frozenset({"Ag"}),
        "same": (grid, grid),
    }
    return value, held


def test_every_part_of_a_nested_result_is_detached_and_handed_out_afresh():
    value, held = _nested()
    kept = freeze(value)
    model = kept["models"]["Ag"]
    # The producer changes everything it still holds; nothing kept moves.
    held["xyz"][0, 0] += 30.0
    held["hole"][0] = "H9"
    held["variograms"].loc[0, "lag"] = 99.0
    held["latent"][:] = -1.0
    held["summary"]["nugget"].append(9.0)
    held["grid"][:] = -1.0
    value["models"]["Ag"].draws[0].latent[0, 0] = 5.0
    assert model.xyz[0, 0] == 0.0 and model.hole[0] == "H1"
    assert model.variograms["lag"].tolist() == [10.0, 20.0]
    assert model.draws[0].latent.min() == 0.0 and model.draws[1].latent.tolist() == [[0, 2], [4, 6]]
    assert model.summary == {"nugget": [0.1, 0.2]} and model._systems == {}
    assert kept["pairs"][0].left.tolist() == [0.0, 6.0, 12.0, 18.0]
    assert type(kept["pairs"][0]) is _Pair and type(kept["models"]) is OrderedDict
    assert kept["same"][0] is kept["same"][1]
    # The values, types and layout are what the producer made, so a computation reading the
    # kept arrays rounds as one reading the producer's would.
    fresh, _ = _nested()
    contiguous = [fresh["models"]["Ag"].xyz, fresh["records"], fresh["same"][0]]
    for original, copy in zip(
        contiguous, [model.xyz, kept["records"], kept["same"][0]], strict=True
    ):
        assert copy.dtype == original.dtype and copy.strides == original.strides
        assert copy.tobytes() == original.tobytes()
    assert model.xyz.flags.f_contiguous
    # Each caller has its own containers, tables and object arrays; the numbers are shared.
    mine = handed(kept)
    mine["models"]["Ag"].variograms.loc[1, "lag"] = -5.0
    mine["models"]["Ag"].hole[1] = "H7"
    mine["models"]["Ag"].summary["nugget"].clear()
    mine["models"]["Ag"]._systems["kriging"] = 1
    mine["pairs"].append(None)
    with pytest.raises(ValueError, match="read-only"):
        mine["models"]["Ag"].draws[0].latent[0, 0] = 3.0
    theirs = handed(kept)
    assert theirs["models"]["Ag"].variograms["lag"].tolist() == [10.0, 20.0]
    assert theirs["models"]["Ag"].hole.tolist() == ["H1", "H1", "H2", "H3"]
    assert theirs["models"]["Ag"].summary == {"nugget": [0.1, 0.2]}
    assert theirs["models"]["Ag"]._systems == {} and len(theirs["pairs"]) == 1
    assert theirs["models"]["Ag"].xyz is model.xyz


def test_what_a_result_retains_is_counted_once_per_storage_whatever_its_views():
    grid = np.arange(1000.0)
    kept = freeze({"a": grid, "b": grid, "c": grid[:10]})
    # The same array twice is one storage; a view of part of it is a storage of its own.
    assert retained_bytes(kept) == 8000 + 80
    # A kept array handed out and kept again is shared, not copied, and counted once more.
    again = freeze({"d": handed(kept)["a"]})
    assert again["d"] is kept["a"] and retained_bytes(again) == 8000
    table = freeze(pd.DataFrame({"hole": pd.Series(["H1" * 50] * 100, dtype=object)}))
    assert retained_bytes(table) == table.memory_usage(deep=True, index=True).sum()
    assert retained_bytes(table) > table.memory_usage(deep=False, index=True).sum()


@pytest.mark.parametrize(
    "value",
    [
        object(),
        {"model": type("Model", (), {"xyz": np.zeros(3)})()},
        np.ma.masked_array([1.0, 2.0]),
        {"lazy": iter([np.zeros(2)])},
    ],
)
def test_a_result_holding_what_cannot_be_detached_is_refused(value):
    """A kept value whose parts the cache cannot copy or make immutable could still be changed
    by whoever holds them; it is refused rather than kept."""

    with pytest.raises(TypeError, match="cannot keep"):
        freeze(value)
