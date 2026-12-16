"""The readings' test of a target body where a member cannot see the ground."""

from __future__ import annotations

from typing import Any

import numpy as np
import pytest

from mining_pipeline.core.interpretation.body_detection import (
    BodyBound,
    excluded_share,
    fit_background,
    matern,
    vector_excluded_share,
)


def _bump(x, centre, width):
    return np.exp(-0.5 * ((x - centre) / width) ** 2)


def _readings(body_amplitude: float, *, seed: int = 3):
    """Readings along a 2 km line: a slope, a smooth background field, noise and maybe a body."""

    from scipy.linalg import cholesky

    rng = np.random.default_rng(seed)
    x = np.linspace(0.0, 2000.0, 400)
    field = cholesky(
        30.0**2 * matern(np.abs(x[:, None] - x[None, :]) / 300.0, 2.5) + 1e-9 * np.eye(x.size),
        lower=True,
    ) @ rng.standard_normal(x.size)
    signature = _bump(x, 1000.0, 40.0)
    observed = 5.0 + 0.01 * x + field + body_amplitude * signature + rng.normal(0, 1.0, x.size)
    return x, observed, signature


def test_the_background_is_fitted_to_the_readings_and_recovers_a_body_present():
    x, observed, signature = _readings(80.0)
    background = fit_background(
        x[:, None], observed, np.ones_like(x), np.column_stack([np.ones_like(x), x / 1000.0])
    )
    assert background.smoothness in (0.5, 1.5, 2.5)
    record = background.record()
    assert record["readings"] == 400 and record["fitted_readings"] == 400
    estimate, information = background.estimates(signature[:, None])
    se = 1.0 / np.sqrt(information[0])
    # The body is found within a few standard errors, and a body that size is well seen.
    assert abs(estimate[0] - 80.0) < 4.0 * se
    assert se < 20.0
    # So nothing rules out the body that is there.
    assert excluded_share(80.0, estimate, information)[0] < 0.5


def test_a_large_block_is_tested_on_an_even_share_of_its_readings():
    x, observed, signature = _readings(80.0)
    trend = np.column_stack([np.ones_like(x), x / 1000.0])
    whole = fit_background(x[:, None], observed, np.ones_like(x), trend)
    thinned = fit_background(x[:, None], observed, np.ones_like(x), trend, test_readings=200)
    assert thinned.record()["tested_readings"] == 200 and thinned.record()["readings"] == 400
    # Responses are given for every reading; the background keeps its own share of them.
    estimate, information = thinned.estimates(signature[:, None])
    _, full_information = whole.estimates(signature[:, None])
    se = 1.0 / np.sqrt(information[0])
    assert abs(estimate[0] - 80.0) < 4.0 * se
    # Half the readings carry less information about the body, not more.
    assert information[0] < full_information[0]
    with pytest.raises(ValueError, match="responses cover"):
        thinned.estimates(signature[:200, None])


def test_a_kept_fit_gives_the_background_a_new_fit_gives_and_other_readings_fit_anew(
    monkeypatch,
):
    from mining_pipeline.core.interpretation import body_detection
    from mining_pipeline.core.interpretation.body_test_cache import BodyTestCache

    fits = []
    covariance = body_detection._covariance

    def counted(*args, **kwargs):
        fits.append(1)
        return covariance(*args, **kwargs)

    monkeypatch.setattr(body_detection, "_covariance", counted)
    x, observed, signature = _readings(80.0)
    trend = np.column_stack([np.ones_like(x), x / 1000.0])
    cache = BodyTestCache()
    first = fit_background(x[:, None], observed, np.ones_like(x), trend, cache=cache)
    # The same readings tested on fewer of them reuse the fit; the fit is the whole of it.
    kept = fit_background(
        x[:, None], observed, np.ones_like(x), trend, test_readings=200, cache=cache
    )
    alone = fit_background(x[:, None], observed, np.ones_like(x), trend, test_readings=200)
    assert len(fits) == 2 and cache.counts["background covariance"] == {"computed": 1, "reused": 1}
    assert kept.record() == alone.record()
    for name in ("rows", "factor", "trend", "residual"):
        assert np.array_equal(getattr(kept, name), getattr(alone, name))
    assert np.array_equal(
        kept.estimates(signature[:, None])[0], alone.estimates(signature[:, None])[0]
    )
    assert first.record()["tested_readings"] == 400
    # One reading changed is other readings: fitted again.
    changed = observed.copy()
    changed[7] += 1e-9
    fit_background(x[:, None], changed, np.ones_like(x), trend, cache=cache)
    assert len(fits) == 3


def test_a_kept_body_test_cannot_be_changed_by_one_caller_for_the_next():
    """A caller that wrote into a kept result changed what every later caller read (REP-04)."""

    from mining_pipeline.core.interpretation.body_test_cache import BodyTestCache

    def make() -> dict[str, Any]:
        return {"estimate": np.zeros(3), "record": {}}

    cache = BodyTestCache()
    first = cache.remember(("ip volume", "a"), make)
    with pytest.raises(ValueError, match="read-only"):
        first["estimate"][0] = 1.0
    first["record"]["changed"] = True
    first["estimate"] = np.ones(3)

    again = cache.remember(("ip volume", "a"), lambda: pytest.fail("kept result made again"))

    assert again["record"] == {} and not again["estimate"].any()


def test_callers_asking_for_one_body_test_at_once_compute_it_once():
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from mining_pipeline.core.interpretation.body_test_cache import BodyTestCache

    cache, made, start = BodyTestCache(), [], threading.Barrier(4)

    def make():
        made.append(1)
        return {"estimate": np.arange(4.0)}

    def ask(key):
        start.wait(timeout=10)
        return cache.remember(("ip volume", key), make)

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(ask, ["a", "a", "a", "b"]))

    assert len(made) == 2
    assert cache.counts == {"ip volume": {"computed": 2, "reused": 2}}
    assert all(np.array_equal(result["estimate"], np.arange(4.0)) for result in results)


def test_a_caller_held_after_its_miss_takes_the_body_test_another_computed_meanwhile():
    """Held between its miss and its claim, a caller recomputed what the other had just kept
    (the review of 31c3a68f, REP-03: two computations per pair)."""

    from mining_pipeline.core.interpretation.body_test_cache import BodyTestCache
    from tests.helpers.shared_results import paused_on_entry

    cache, made = BodyTestCache(), []

    def make() -> dict[str, Any]:
        made.append(1)
        return {"estimate": np.arange(4.0)}

    second, first = paused_on_entry(lambda: cache.remember(("magnetic block", "a"), make))

    assert len(made) == 1 and cache.counts == {"magnetic block": {"computed": 1, "reused": 1}}
    assert np.array_equal(first["estimate"], second["estimate"])


def test_a_kept_body_test_is_detached_from_storage_its_producer_or_a_caller_holds():
    """The review of 31c3a68f (REP-04): writing into the producer's array behind a kept view
    changed the kept value from 2 to 832, and a caller that set its copy writable again changed
    the next caller's from 0 to 73."""

    from mining_pipeline.core.interpretation.body_test_cache import BodyTestCache

    cache, raw = BodyTestCache(), np.arange(100_000.0)
    kept = cache.remember(("magnetic block", "view"), lambda: {"estimate": raw[:4]})
    raw[2] = 832.0
    with pytest.raises(ValueError, match="WRITEABLE"):
        kept["estimate"].setflags(write=True)
    owner = kept["estimate"].base
    while isinstance(owner, np.ndarray):
        with pytest.raises(ValueError, match="WRITEABLE"):
            owner.setflags(write=True)
        owner = owner.base

    again = cache.remember(("magnetic block", "view"), lambda: pytest.fail("made again"))

    assert again["estimate"].tolist() == [0.0, 1.0, 2.0, 3.0]


def test_a_body_test_cache_bounds_the_storage_it_retains_not_the_views_it_was_handed():
    """A 32-byte view kept its producer's 800,000-byte array under a 64-byte limit (the review
    of 31c3a68f, REP-05)."""

    from mining_pipeline.core.interpretation.body_test_cache import BodyTestCache

    cache, raw = BodyTestCache(limit_bytes=64), np.arange(100_000.0)
    kept = cache.remember(("magnetic block", "view"), lambda: {"estimate": raw[:4]})
    owner: Any = kept["estimate"]
    while isinstance(owner, np.ndarray):
        owner = owner.base
    assert len(owner) == 32 and cache.held_bytes == 32
    held = []
    for name, size in [("b", 4), ("c", 2), ("d", 9), ("e", 4)]:
        cache.remember(("magnetic block", name), lambda size=size: {"estimate": np.zeros(size)})
        held.append(cache.held_bytes)
    # b fits beside the view; c pushes the view out; d, 72 bytes, is handed back but not kept;
    # e pushes b out.
    assert held == [64, 48, 48, 48]
    assert cache.peak_bytes == 64 and (cache.dropped, cache.declined) == (2, 1)
    assert list(cache._entries) == [("magnetic block", "c"), ("magnetic block", "e")]


def test_a_body_test_cache_drops_its_least_recently_used_results_past_its_limit():
    from mining_pipeline.core.interpretation.body_test_cache import BodyTestCache, digest

    cache = BodyTestCache(limit_bytes=3 * 8000)
    made = []

    def make(name):
        def build():
            made.append(name)
            return {"estimate": np.zeros(1000)}

        return build

    for name in "abc":
        cache.remember(("ip line offset", name), make(name))
    cache.remember(("ip line offset", "a"), make("a"))
    # Over the limit, the least recently used ("b") goes; a dropped result is made again.
    cache.remember(("ip line offset", "d"), make("d"))
    cache.remember(("ip line offset", "a"), make("a"))
    cache.remember(("ip line offset", "b"), make("b"))
    assert made == ["a", "b", "c", "d", "b"]
    assert cache.counts == {"ip line offset": {"computed": 5, "reused": 2}}
    # A result larger than the whole limit is handed back but not kept, and drops nothing kept.
    big = cache.remember(("ip line offset", "big"), lambda: {"estimate": np.zeros(4000)})
    assert big["estimate"].size == 4000
    assert cache.get(("ip line offset", "big")) is None
    assert [key[1] for key in cache._entries] == ["d", "a", "b"] and cache.held_bytes == 24000
    assert digest(np.zeros(2), 1.0) != digest(np.zeros(2, dtype=np.float32), 1.0)
    assert digest(np.zeros(2), 1.0) != digest(np.zeros((2, 1)), 1.0)


def test_readings_without_the_body_rule_it_out_and_unseen_ground_commits_nothing():
    x, observed, signature = _readings(0.0)
    background = fit_background(
        x[:, None], observed, np.ones_like(x), np.column_stack([np.ones_like(x), x / 1000.0])
    )
    estimate, information = background.estimates(np.column_stack([signature, 1e-6 * signature]))
    shares = excluded_share(80.0, estimate, information)
    # A strong body the readings would have seen is ruled out; a body whose signature is a
    # millionth as strong (ground the readings cannot see) is not.
    assert shares[0] > 0.95
    assert shares[1] < 0.01


def test_the_belief_against_is_shafers_likelihood_reading_of_the_estimate():
    estimate, information = np.array([0.0, 0.0, 3.0]), np.array([1.0, 4.0, 1.0])
    shares = excluded_share(2.0, estimate, information)
    # Two standard errors above the estimate, then four, then one below it.
    assert shares == pytest.approx([1 - np.exp(-2.0), 1 - np.exp(-8.0), 0.0])
    # Below the background the comparison is with no body at all, not with a deficit: a body
    # far weaker than its standard error is not ruled out by readings that happen to fall low.
    assert excluded_share(0.05, -1.0, 1.0) == pytest.approx(1 - np.exp(-0.05 * 2.05 / 2))
    assert excluded_share(0.05, -1.0, 1.0) < 0.06
    assert excluded_share(1.0, -2.0, 1.0) == pytest.approx(1 - np.exp(-(9.0 - 4.0) / 2))
    # A threshold at or below the background is never ruled out.
    assert excluded_share(np.array([0.0, -1.0]), -3.0, 1.0) == pytest.approx([0.0, 0.0])


def test_a_body_of_unknown_direction_is_ruled_out_only_as_far_as_every_direction_is():
    from scipy.optimize import minimize

    rng = np.random.default_rng(7)
    bodies = 8
    a = rng.normal(size=(bodies, 3, 3))
    information = np.einsum("bij,bkj->bik", a, a) + 0.1 * np.eye(3)
    estimate = rng.normal(scale=0.5, size=(bodies, 3))
    amplitude = 2.0
    shares = vector_excluded_share(amplitude, estimate, information)
    # The closest contrast of that length, by a constrained optimiser from several starts (a
    # longer one is never closer, as every estimate lies inside the sphere).
    for body in range(bodies):
        best = np.inf
        for _ in range(10):
            start = rng.normal(size=3)
            fit = minimize(
                lambda c, body=body: (
                    (c - estimate[body]) @ information[body] @ (c - estimate[body])
                ),
                amplitude * start / np.linalg.norm(start),
                method="SLSQP",
                constraints=[{"type": "eq", "fun": lambda c: c @ c - amplitude**2}],
                options={"ftol": 1e-12, "maxiter": 500},
            )
            best = min(best, fit.fun)
        assert shares[body] == pytest.approx(1 - np.exp(-best / 2), abs=1e-6)
    # An estimate already that strong rules nothing out.
    strong = np.array([[3.0, 0.0, 0.0]])
    assert vector_excluded_share(2.0, strong, np.eye(3)[None])[0] == 0.0


def test_a_direction_the_readings_cannot_see_can_hold_the_body():
    information = np.diag([100.0, 100.0, 0.0])[None]
    assert vector_excluded_share(5.0, np.zeros((1, 3)), information)[0] == pytest.approx(0.0)
    seen = np.diag([100.0, 100.0, 100.0])[None]
    assert vector_excluded_share(5.0, np.zeros((1, 3)), seen)[0] == pytest.approx(1.0)


def test_a_bound_measures_the_body_from_the_members_background_on_its_own_scale():
    bound = BodyBound(
        cells=np.array([4, 9]),
        background=np.array([6.0, 6.0]),
        estimate=np.array([0.0, 0.0]),
        information=np.array([1.0, 1.0]),
        # A rank threshold read as a chargeability, different on each cell's line.
        absolute=lambda threshold: np.array([8.0, 7.0]) * threshold,
    )
    # Contrasts of 2 and 1 mV/V above the background, each with a standard error of 1.
    assert bound.against(1.0) == pytest.approx([1 - np.exp(-2.0), 1 - np.exp(-0.5)])
    with pytest.raises(ValueError):
        BodyBound(np.array([1]), np.zeros(2), np.zeros(1), np.ones(1))


def test_a_member_commits_only_against_a_target_in_the_cells_it_bounds():
    from mining_pipeline.core.interpretation.target_sources import GridMember, geophysical_source

    values = np.array([1.0, 2.0, 3.0, 4.0, np.nan, np.nan])
    supported = np.array([True, True, True, True, False, False])
    bound = BodyBound(
        cells=np.array([4, 5]),
        background=np.array([2.0, 2.0]),
        estimate=np.array([0.0, 10.0]),
        information=np.array([4.0, 4.0]),
    )
    source = geophysical_source(
        "ip",
        [GridMember("m", values, supported, bound)],
        threshold_percentiles=[75.0],
        reliability=0.6,
        width_fraction=0.25,
    )
    layer = source.layer(0)
    threshold = np.percentile(values[:4], 75.0)
    assert layer.target[4:] == pytest.approx([0.0, 0.0])
    assert layer.against[4] == pytest.approx(
        0.6 * (1 - np.exp(-0.5 * ((threshold - 2.0) * 2.0) ** 2))
    )
    # The readings show a body stronger than the threshold there: nothing against it.
    assert layer.against[5] == pytest.approx(0.0)
    overlapping = BodyBound(np.array([3]), np.zeros(1), np.zeros(1), np.ones(1))
    with pytest.raises(ValueError, match="reads"):
        geophysical_source(
            "ip",
            [GridMember("m", values, supported, overlapping)],
            threshold_percentiles=[75.0],
            reliability=0.6,
            width_fraction=0.25,
        )


def test_pooled_bounds_skip_supported_cells_and_keep_the_first_line_that_holds_a_cell():
    from mining_pipeline.core.interpretation.geophysical_members import _BoundPiece, _pooled_bound

    first = _BoundPiece(
        np.array([1, 2, 3]),
        5.0,
        np.array([0.1, 0.2, 0.3]),
        np.ones(3),
        np.array([0.5, 1.0]),
        np.array([4.0, 9.0]),
    )
    second = _BoundPiece(
        np.array([3, 4]), 7.0, np.array([0.4, 0.5]), np.ones(2), np.array([1.0]), np.array([20.0])
    )
    supported = np.zeros(6, dtype=bool)
    supported[1] = True
    bound = _pooled_bound([first, second], supported)
    assert bound is not None
    assert bound.cells.tolist() == [2, 3, 4]
    assert bound.background.tolist() == [5.0, 5.0, 7.0]
    assert bound.estimate.tolist() == [0.2, 0.3, 0.5]
    assert bound.absolute is not None
    # Each line turns the rank threshold into its own chargeability.
    assert bound.absolute(0.75).tolist() == [6.5, 6.5, 20.0]


def test_a_cell_two_lines_reach_is_read_and_bounded_by_the_nearer_whichever_is_listed_first():
    from mining_pipeline.core.interpretation.geophysical_members import (
        _BoundPiece,
        _line_options,
        _LineCells,
    )

    nan = np.nan
    seen = np.array([True, True, False, False])
    # Line A reaches grid cells 0-3 from 1 m away and sees the first two; line B reaches cells
    # 1-4, sees the first and last of them, and is 3 m from cells 1-2 and 0.5 m from cells 3-4.
    first = _LineCells(
        ("A", "a"),
        np.arange(4),
        np.arange(4),
        np.ones(4),
        [np.array([0.25, 0.5, nan, nan])],
        [seen],
        [
            (
                _BoundPiece(
                    np.array([2, 3]), 5.0, np.array([0.2, 0.3]), np.ones(2), distance=np.ones(2)
                ),
            )
        ],
    )
    second = _LineCells(
        ("B", "b"),
        np.arange(1, 5),
        np.arange(4),
        np.array([3.0, 3.0, 0.5, 0.5]),
        [np.array([1.0, nan, nan, 0.75])],
        [seen[[0, 2, 3, 1]]],
        [
            (
                _BoundPiece(
                    np.array([2, 3]),
                    7.0,
                    np.array([0.7, 0.8]),
                    np.ones(2),
                    distance=np.array([3, 0.5]),
                ),
            )
        ],
    )
    for lines in ([first, second], [second, first]):
        (member,) = _line_options(lines, 6)
        assert member.supported.tolist() == [True, True, False, False, True, False]
        # Both lines see cell 1: it is read from A, the nearer.
        assert member.values[member.supported].tolist() == [0.25, 0.5, 0.75]
        bound = member.bound
        assert bound is not None
        # Neither sees cells 2 and 3: each is bounded by the line nearer to it.
        held = sorted(zip(bound.cells, bound.background, bound.estimate, strict=True))
        assert held == [(2, 5.0, 0.2), (3, 7.0, 0.8)]


def test_under_detection_an_option_tests_the_cells_it_reads_apart_from_those_it_bounds():
    """HYP-04 and DRL-09: with negative_support detection a line's pieces hold every cell of its
    corridor, the cells an option reads make its detection test and the rest its bound, as
    without it; the method of record carries no detection test."""

    from mining_pipeline.core.interpretation.geophysical_members import (
        _BoundPiece,
        _line_options,
        _LineCells,
    )

    line = _LineCells(
        ("A", "a"),
        np.arange(4),
        np.arange(4),
        np.ones(4),
        [np.array([0.25, 0.5, np.nan, np.nan])],
        [np.array([True, True, False, False])],
        [
            (
                _BoundPiece(
                    np.arange(4),
                    5.0,
                    np.array([0.1, 0.2, 0.3, 0.4]),
                    np.ones(4),
                    distance=np.ones(4),
                ),
            )
        ],
    )
    (record,) = _line_options([line], 5)
    (tested,) = _line_options([line], 5, negatives="detection")
    assert record.detection is None
    assert record.bound is not None and tested.bound is not None
    assert record.bound.cells.tolist() == tested.bound.cells.tolist() == [2, 3]
    assert tested.detection is not None
    assert tested.detection.cells.tolist() == [0, 1]
    assert tested.detection.estimate.tolist() == [0.1, 0.2]
    assert tested.reads()[tested.detection.cells].all()


def test_a_cube_far_from_the_readings_looks_like_a_dipole():
    from mining_pipeline.core.magnetics.body_response import (
        BlockReadings,
        cube_anomalies,
        field_direction,
    )

    receivers = np.array([[30.0, -20.0, 30.0], [200.0, 100.0, 25.0], [-150.0, 80.0, 40.0]])
    readings = BlockReadings(receivers, np.zeros(3), np.ones(3), 69.0, -10.6, 47.1)
    centre = np.array([[0.0, 0.0, -250.0]])
    size = 10.0
    scalar = cube_anomalies(readings, centre, size)
    vector = cube_anomalies(readings, centre, size, vector=True)
    direction = field_direction(69.0, -10.6)
    mu0 = 4e-7 * np.pi
    for k, receiver in enumerate(receivers):
        offset = receiver - centre[0]
        r = np.linalg.norm(offset)
        unit = offset / r

        def dipole(magnetisation, unit=unit, r=r):
            moment = magnetisation * size**3
            field = mu0 / (4 * np.pi) * (3 * unit * (unit @ moment) - moment) / r**3
            return field @ direction * 1e9

        assert scalar[k, 0] == pytest.approx(dipole(47.1 * direction), rel=1e-3)
        for axis in range(3):
            assert vector[k, 0, axis] == pytest.approx(dipole(47.1 * np.eye(3)[axis]), rel=1e-3)
    # The induced response is the vector response along the field.
    assert scalar[:, 0] == pytest.approx(vector[:, 0] @ direction)


def test_a_cube_longer_than_the_line_sees_is_the_sections_own_strip():
    import pandas as pd

    from mining_pipeline.core.ip.body_response import LineSensitivity, cube_responses

    x, z = np.meshgrid(np.arange(5.0, 200.0, 10.0), np.arange(-5.0, -100.0, -10.0))
    centres = np.column_stack([x.ravel(), z.ravel()])
    readings = pd.DataFrame(
        {
            "x_a": [20.0, 60.0, 100.0],
            "x_b": 9999.0,
            "x_m": [70.0, 160.0, 150.0],
            "x_n": 9999.0,
            "remote_b": True,
            "remote_n": True,
        }
    )
    rng = np.random.default_rng(2)
    line = LineSensitivity(
        line_id="L",
        sensitivity=rng.random((3, len(centres))),
        centres=centres,
        widths=np.full((len(centres), 2), 10.0),
        depths=-centres[:, 1],
        readings=readings,
        core_cells=np.arange(len(centres)),
        matched=len(centres),
    )
    rows = np.array([25, 60, 101])
    endless = cube_responses(line, rows, size_m=1e7, offsets_m=[0.0])[0]
    # A cube the size of the section takes every cell of each strip it covers, whole.
    middle = centres[rows]
    covered = (np.abs(centres[:, None, 0] - middle[None, :, 0]) < 5e6) & (
        np.abs(centres[:, None, 1] - middle[None, :, 1]) < 5e6
    )
    assert endless == pytest.approx(line.sensitivity @ covered, rel=1e-6)
    # Ground that reads like a uniform half-space: a deep cube, below every reading's
    # electrodes, keeps part of its strip and less of it the farther it lies across the line.
    from mining_pipeline.core.ip.body_response import _across

    area = np.full(len(centres), 100.0)
    whole = _across(readings, centres[:, 0], line.depths, -np.inf, np.inf)
    uniform = LineSensitivity(
        "L",
        whole * area / (whole * area).sum(axis=1, keepdims=True),
        centres,
        line.widths,
        line.depths,
        readings,
        line.core_cells,
        line.matched,
    )
    deep = np.array([np.flatnonzero((centres[:, 0] == 105.0) & (centres[:, 1] == -85.0))[0]])
    strip = cube_responses(uniform, deep, size_m=1e7, offsets_m=[0.0])[0]
    cubes = cube_responses(uniform, deep, size_m=10.0, offsets_m=[0.0, 20.0, 40.0])
    assert np.all(strip > 0)
    assert np.all((cubes[0] > 0) & (cubes[0] < strip))
    assert np.all(cubes[1] < cubes[0]) and np.all(cubes[2] < cubes[1])


def test_a_kept_magnetic_block_test_is_reused_only_for_the_same_cells_and_readings(
    monkeypatch, tmp_path
):
    from types import SimpleNamespace

    from mining_pipeline.core.interpretation import body_detection, body_tests
    from mining_pipeline.core.interpretation.body_test_cache import BodyTestCache
    from mining_pipeline.core.magnetics import body_response

    model = tmp_path / "BLOCK" / "BLOCK_Scalar_Model_v01.vtu"
    model.parent.mkdir()
    readings_file, record_file = body_response.block_files(model, "scalar")
    readings_file.write_bytes(b"readings")
    record_file.write_bytes(b"record")
    readings = SimpleNamespace(
        receivers=np.zeros((4, 3)), observed_nt=np.zeros(4), uncertainty_nt=np.ones(4)
    )
    background = SimpleNamespace(
        estimates=lambda responses: (responses.sum(axis=0), np.ones(responses.shape[1])),
        record=dict,
    )
    read = []
    monkeypatch.setattr(
        body_response, "block_readings", lambda path, kind: read.append(path) or readings
    )
    monkeypatch.setattr(body_detection, "fit_background", lambda *a, **k: background)
    monkeypatch.setattr(
        body_response,
        "cube_anomalies",
        lambda readings, centres, size, tops, vector: np.tile(centres[:, 0], (4, 1)),
    )
    cache = BodyTestCache()
    cells = np.array([0, 1])
    ground = np.zeros(2)

    def test(centres):
        return body_tests.magnetic_block_test(
            str(model), "scalar", {"body_size_m": 50.0}, centres, ground, cells, cache
        )

    first = test(np.array([[1.0, 0, 0], [2, 0, 0]]))
    # Another grid's cells with the same indices are tested again, not handed the first's.
    second = test(np.array([[5.0, 0, 0], [6, 0, 0]]))
    assert first["estimate"].tolist() == [4.0, 8.0]
    assert second["estimate"].tolist() == [20.0, 24.0]
    # The first cells again reuse their test (its shared, read-only arrays); changed readings
    # are tested again.
    reused = test(np.array([[1.0, 0, 0], [2, 0, 0]]))
    assert reused["estimate"] is first["estimate"] and len(read) == 2
    readings_file.write_bytes(b"other readings")
    retested = test(np.array([[1.0, 0, 0], [2, 0, 0]]))
    assert retested["estimate"] is not first["estimate"] and len(read) == 3
    assert cache.counts["magnetic block"] == {"computed": 3, "reused": 1}
