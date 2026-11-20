from __future__ import annotations

from dataclasses import replace
from typing import Any

import numpy as np
import pytest

from mining_pipeline.core.magnetics import base_fits, ensemble, fit_workers
from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError

GIB = 2**30


def _block():
    """A buried susceptible block under nine readings, with its base scalar and vector fits."""

    pytest.importorskip("simpeg")
    from discretize import TensorMesh
    from simpeg import maps
    from simpeg.potential_fields import magnetics

    from mining_pipeline.core.magnetics.solvers import _survey

    mesh = TensorMesh([[(20.0, 6)], [(20.0, 6)], [(20.0, 5)]], x0=(-60, -60, -100))
    active = mesh.cell_centers[:, 2] < 0
    count = int(active.sum())
    east, north = np.meshgrid((-40.0, 0.0, 40.0), (-40.0, 0.0, 40.0))
    prepared = {
        "locations": np.column_stack((east.ravel(), north.ravel(), np.full(9, 20.0))),
        "topography": np.column_stack((east.ravel(), north.ravel(), np.zeros(9))),
        "observed": np.zeros(9),
        "uncertainty": np.ones(9),
        "amplitude": 59_200.0,
        "inclination": 69.0,
        "declination": -8.8,
    }
    survey, _data = _survey(prepared)
    simulation = magnetics.simulation.Simulation3DIntegral(
        survey=survey,
        mesh=mesh,
        chiMap=maps.IdentityMap(nP=count),
        active_cells=active,
        engine="choclo",
    )
    centres = mesh.cell_centers[active]
    block = np.zeros(count)
    block[
        (np.abs(centres[:, 0]) <= 20) & (np.abs(centres[:, 1]) <= 20) & (centres[:, 2] >= -60)
    ] = 0.03
    prepared["observed"] = simulation.dpred(block)
    return mesh, active, prepared


def _survey_block():
    """Two buried blocks under 441 readings over 10,528 active cells: large enough that the
    BLAS pool splits the fits' products between its threads."""

    pytest.importorskip("simpeg")
    from simpeg import maps
    from simpeg.potential_fields import magnetics

    from mining_pipeline.core.magnetics import numerical_inversion
    from mining_pipeline.core.magnetics.solvers import _survey

    axis = np.arange(-200.0, 201.0, 20.0)
    east, north = np.meshgrid(axis, axis)
    ground = 5.0 * np.sin(east / 150.0) * np.cos(north / 170.0)
    locations = np.column_stack((east.ravel(), north.ravel(), ground.ravel() + 25.0))
    topography = np.column_stack((east.ravel(), north.ravel(), ground.ravel()))
    mesh, active = numerical_inversion._mesh(locations, topography, 10.0, 300.0, 300.0)
    prepared = {
        "locations": locations,
        "topography": topography,
        "observed": np.zeros(len(locations)),
        "uncertainty": np.full(len(locations), 2.0),
        "amplitude": 59_200.0,
        "inclination": 69.0,
        "declination": -8.8,
    }
    survey, _data = _survey(prepared)
    count = int(active.sum())
    simulation = magnetics.simulation.Simulation3DIntegral(
        survey=survey,
        mesh=mesh,
        chiMap=maps.IdentityMap(nP=count),
        active_cells=active,
        engine="choclo",
    )
    x, y, z = mesh.cell_centers[active].T
    model = np.zeros(count)
    model[(np.abs(x - 40) <= 60) & (np.abs(y + 20) <= 40) & (z <= -40) & (z >= -160)] = 0.03
    model[(np.abs(x + 100) <= 30) & (np.abs(y - 80) <= 30) & (z <= -20) & (z >= -80)] = 0.015
    noise = np.random.default_rng(7).normal(0.0, 2.0, len(locations))
    prepared["observed"] = simulation.dpred(model) + noise
    return mesh, active, prepared


def _run(settings, mesh, active, prepared):
    return ensemble.run(
        mesh,
        active,
        prepared,
        settings,
        scalar=np.full(int(active.sum()), 0.01),
        vector=np.full((int(active.sum()), 3), 0.01),
        baseline_quality={
            "scalar": {"status": "FIT_TARGET_REACHED"},
            "mvi": {"status": "FIT_TARGET_REACHED"},
        },
        scalar_options={},
    )


def _base(settings, mesh, active, prepared, *, depth=100.0):
    from mining_pipeline.core.magnetics.depth_of_investigation import assessment_region

    _depths, core = assessment_region(mesh, active, prepared, footprint=None, core_depth_m=depth)
    return base_fits.fit(
        mesh,
        active,
        prepared,
        settings,
        options={"reference_model": None, "initial_model": None, "lower": 0.0, "upper": 1.0},
        core=core,
        footprint=None,
        depth=depth,
        vector=True,
    )


@pytest.fixture
def ample_memory(monkeypatch):
    """Memory for every worker a test asks for, so the workers it compares do start, whatever
    else the machine is running; a worker on these blocks holds under 1 GB."""

    from mining_pipeline.core import resource_budget

    monkeypatch.setattr(resource_budget, "available_memory_bytes", lambda: 64 * GIB)


def _assert_same_fits(one, two):
    """Two schedules' base fits and pair, bit for bit."""

    for kind in ("scalar", "mvi"):
        for name in ("model", "predicted", "sensitivity"):
            np.testing.assert_array_equal(two[kind][name], one[kind][name])
        assert one[kind]["posterior_fields"].keys() == two[kind]["posterior_fields"].keys()
        for name, values in one[kind]["posterior_fields"].items():
            np.testing.assert_array_equal(two[kind]["posterior_fields"][name], values)
    (one_fields, one_record), (two_fields, two_record) = one["pair"], two["pair"]
    assert one_record["status"] == two_record["status"]
    assert one_record.get("reference_models_si") == two_record.get("reference_models_si")
    assert one_fields.keys() == two_fields.keys()
    for name, values in one_fields.items():
        np.testing.assert_array_equal(two_fields[name], values)


def test_members_fitted_side_by_side_are_the_members_fitted_one_after_another(ample_memory):
    mesh, active, prepared = _block()
    serial = CampaignSettings(target_epsg=32649, inversion_max_iterations=5)
    side_by_side = CampaignSettings(
        target_epsg=32649,
        inversion_max_iterations=5,
        inversion_ensemble_workers=2,
        inversion_numba_threads=2,
    )

    one_fields, one = _run(serial, mesh, active, prepared)
    two_fields, two = _run(side_by_side, mesh, active, prepared)

    assert one["schedule"]["workers"] == 1
    assert two["schedule"]["workers"] == 2 and two["schedule"]["threads_per_worker"] == 1
    assert [m["fit"] for m in one["members"]] == [m["fit"] for m in two["members"]]
    assert one["outcomes"] == two["outcomes"]
    assert one_fields.keys() == two_fields.keys()
    for kind, fields in one_fields.items():
        assert fields.keys() == two_fields[kind].keys()
        for name, values in fields.items():
            np.testing.assert_array_equal(two_fields[kind][name], values)


def test_base_fits_side_by_side_are_the_base_fits_one_after_another(ample_memory):
    mesh, active, prepared = _block()
    common: dict[str, Any] = {
        "target_epsg": 32649,
        "inversion_max_iterations": 5,
        "doi_method": "both",
        "inversion_posterior_sd": "both",
    }

    one, one_schedule, _peak = _base(CampaignSettings(**common), mesh, active, prepared)
    two, two_schedule, _peak = _base(
        CampaignSettings(**common, inversion_ensemble_workers=3, inversion_numba_threads=3),
        mesh,
        active,
        prepared,
    )

    assert one_schedule["workers"] == 1 and one_schedule["fits"] == ["scalar", "pair", "mvi"]
    assert two_schedule["workers"] == 3 and two_schedule["threads_per_worker"] == 1
    assert two_schedule["memory_basis"] == fit_workers.ESTIMATED
    # The vector fit takes longest, so it starts first.
    assert two_schedule["fits"] == ["mvi", "pair", "scalar"]
    assert one["scalar"]["posterior"] is not None and one["pair"][1]["status"]
    _assert_same_fits(one, two)


def test_a_fit_is_the_same_bit_for_bit_however_many_fits_run_beside_it(ample_memory):
    """At this size the BLAS pool splits the products between its threads, and a fit's
    numbers follow the pool's size. Each fit holds it to ``inversion_blas_threads`` wherever it
    runs, so one after another in this process, whose pool starts at whatever size its
    environment gives it, and two or three at once in workers give the same fits."""

    mesh, active, prepared = _survey_block()
    common: dict[str, Any] = {
        "target_epsg": 32649,
        "inversion_data_loss": "huber",
        "inversion_max_iterations": 20,
        "inversion_irls_iterations": 0,
        "inversion_tile_size_m": 250.0,
        "inversion_tile_buffer_m": 100.0,
        "doi_method": "both",
        "inversion_posterior_sd": "both",
        "inversion_numba_threads": 4,
    }
    one, _schedule, _peak = _base(CampaignSettings(**common), mesh, active, prepared)
    assert (
        one["scalar"]["diagnostics"]["blas_threads"]
        == CampaignSettings(target_epsg=32649).inversion_blas_threads
    )
    for workers in (2, 3):
        settings = CampaignSettings(**common, inversion_ensemble_workers=workers)
        two, schedule, peak = _base(settings, mesh, active, prepared)
        assert schedule["workers"] == workers
        # Each worker read its own peak, which holds at least the readings and the kernel.
        assert peak > fit_workers.fit_bytes(mesh, active, prepared, settings, ["mvi"])
        _assert_same_fits(one, two)


def test_members_are_fitted_one_after_another_where_memory_allows_no_second(monkeypatch):
    from mining_pipeline.core import resource_budget

    monkeypatch.setattr(resource_budget, "available_memory_bytes", lambda: 10 * GIB)
    settings = CampaignSettings(
        target_epsg=32649, inversion_ensemble_workers=3, inversion_numba_threads=12
    )

    def scheduled(per_worker):
        return fit_workers.schedule(
            settings, 16, worker_bytes=lambda: per_worker, memory_basis="mocked"
        )

    # 60 % of 10 GiB holds one 4 GiB worker, which takes every thread a fit alone would.
    schedule = scheduled(4 * GIB)
    assert schedule["workers"] == 1 and schedule["threads_per_worker"] == 12
    assert schedule["workers_requested"] == 3

    monkeypatch.setattr(resource_budget, "available_memory_bytes", lambda: 40 * GIB)
    schedule = scheduled(4 * GIB)
    assert schedule["workers"] == 3 and schedule["threads_per_worker"] == 4
    assert schedule["memory_per_worker_gib"] == 4.0 and schedule["memory_basis"] == "mocked"
    # 24 GiB hold two 10 GiB workers.
    schedule = scheduled(10 * GIB)
    assert schedule["workers"] == 2 and schedule["threads_per_worker"] == 6


def test_before_any_fit_a_worker_is_taken_to_need_this_process_s_private_memory_and_a_kernel(
    monkeypatch,
):
    from mining_pipeline.core import resource_budget

    mesh, active, prepared = _block()
    settings = CampaignSettings(target_epsg=32649)
    private = {False: 3 * GIB, True: 5 * GIB}
    monkeypatch.setattr(
        resource_budget, "private_memory_bytes", lambda *, peak=False: private[peak]
    )
    kernel = fit_workers.fit_bytes(mesh, active, prepared, settings, ["mvi"])
    assert fit_workers.estimated_bytes(mesh, active, prepared, settings, ["mvi"]) == (
        3 * GIB + kernel
    )


def test_members_are_taken_to_need_what_the_base_fits_held_not_a_trimmed_working_set(
    monkeypatch,
):
    """As the Nudengiin Khar licence-wide ensemble started (18 November 2026, the workstation,
    about 55 GiB available) Windows had trimmed the running process's working set to 1.09 GB,
    while each of its workers then held about 9.2 GB private: taken as each worker's need, the
    working set would have let ``auto`` start every member at once. The members are instead
    taken to need the most private memory a process held that made the base fits, which no
    trimming lowers."""

    from mining_pipeline.core import resource_budget

    mesh, active, prepared = _block()
    held = {False: int(1.09 * GIB), True: int(9.2 * GIB)}
    monkeypatch.setattr(resource_budget, "private_memory_bytes", lambda *, peak=False: held[peak])
    monkeypatch.setattr(resource_budget, "available_memory_bytes", lambda: 55 * GIB)
    settings = CampaignSettings(target_epsg=32649, inversion_max_iterations=5)

    _fitted, schedule, peak = _base(settings, mesh, active, prepared)
    assert peak == held[True] and schedule["peak_private_memory_gib"] == pytest.approx(9.2)

    # The workstation's 28 threads.
    auto = replace(settings, inversion_ensemble_workers="auto", inversion_numba_threads=28)
    members = fit_workers.schedule(
        auto, 16, worker_bytes=lambda: peak, memory_basis=fit_workers.MEASURED
    )
    # 60 % of 55 GiB holds three 9.2 GiB workers; the working set would have allowed 16.
    assert members["limits"] == {"fits": 16, "threads": 28, "memory": 3}
    assert members["workers"] == 3 and members["memory_basis"] == fit_workers.MEASURED
    trimmed = fit_workers.schedule(
        auto, 16, worker_bytes=lambda: held[False], memory_basis="working set"
    )
    assert trimmed["workers"] == 16


def test_auto_takes_the_fewest_workers_the_fits_threads_and_memory_allow(monkeypatch):
    from mining_pipeline.core import resource_budget

    monkeypatch.setattr(resource_budget, "available_memory_bytes", lambda: 20 * GIB)
    auto = CampaignSettings(
        target_epsg=32649, inversion_ensemble_workers="auto", inversion_numba_threads=16
    )
    per_fit = fit_workers.THREADS_PER_FIT

    def scheduled(fits, per_worker):
        return fit_workers.schedule(
            auto, fits, worker_bytes=lambda: per_worker, memory_basis="mocked"
        )

    # The threads hold 16 // per_fit fits; the memory twelve 1 GiB workers in its 12 GiB.
    schedule = scheduled(16, 1 * GIB)
    assert schedule["limits"] == {"fits": 16, "threads": 16 // per_fit, "memory": 12}
    assert schedule["workers"] == min(16 // per_fit, 12)
    assert schedule["threads_per_worker"] == 16 // schedule["workers"]
    assert schedule["workers_requested"] == "auto" and "auto" in schedule["basis"]
    # The memory: three 4 GiB workers.
    schedule = scheduled(16, 4 * GIB)
    assert schedule["limits"]["memory"] == 3
    assert schedule["workers"] == 3 and schedule["threads_per_worker"] == 5
    # The fits: the base fits and the pair are three, which share every thread out.
    schedule = scheduled(3, 1 * GIB)
    assert schedule["workers"] == 3 and schedule["threads_per_worker"] == 5


def test_auto_fits_one_after_another_where_memory_or_threads_hold_no_second(monkeypatch):
    from mining_pipeline.core import resource_budget

    monkeypatch.setattr(resource_budget, "available_memory_bytes", lambda: 10 * GIB)
    auto = CampaignSettings(
        target_epsg=32649, inversion_ensemble_workers="auto", inversion_numba_threads=16
    )
    # 60 % of 10 GiB is less than one 7 GiB worker: one fit at a time, on every thread.
    schedule = fit_workers.schedule(auto, 16, worker_bytes=lambda: 7 * GIB, memory_basis="mocked")
    assert schedule["workers"] == 1 and schedule["threads_per_worker"] == 16
    assert schedule["limits"]["memory"] == 1

    def unasked():
        raise AssertionError("no second worker is wanted, so no fit's memory is asked for")

    alone = CampaignSettings(
        target_epsg=32649,
        inversion_ensemble_workers="auto",
        inversion_numba_threads=fit_workers.THREADS_PER_FIT,
    )
    schedule = fit_workers.schedule(alone, 16, worker_bytes=unasked, memory_basis="mocked")
    assert schedule["workers"] == 1 and schedule["limits"]["threads"] == 1


def test_a_fit_counts_its_kernel_and_its_posterior_s_directions():
    mesh, active, prepared = _block()
    settings = CampaignSettings(target_epsg=32649, inversion_posterior_max_rank=4)
    cells, readings = int(active.sum()), len(prepared["observed"])
    kernel = 4 * readings * cells
    assert fit_workers.fit_bytes(mesh, active, prepared, settings, ["scalar"]) == kernel
    assert fit_workers.fit_bytes(mesh, active, prepared, settings, ["scalar", "mvi"]) == 3 * kernel
    # At most one direction a reading, and here the rank cap of four is fewer.
    with_posterior = fit_workers.fit_bytes(
        mesh, active, prepared, settings, ["scalar", "mvi"], posterior=("mvi",)
    )
    assert with_posterior == 3 * kernel + 8 * cells * 3 * 4


def test_the_worker_count_is_a_positive_integer_or_auto():
    assert CampaignSettings(target_epsg=32649, inversion_ensemble_workers="auto")
    invalid: tuple[Any, ...] = (0, "all", True)
    for value in invalid:
        with pytest.raises(MagneticCampaignError, match="inversion_ensemble_workers"):
            CampaignSettings(target_epsg=32649, inversion_ensemble_workers=value)
    with pytest.raises(MagneticCampaignError, match="inversion_blas_threads"):
        CampaignSettings(target_epsg=32649, inversion_blas_threads=0)
