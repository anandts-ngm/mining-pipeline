from __future__ import annotations

import numpy as np
import pytest

from mining_pipeline.core.magnetics import ensemble
from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError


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


def test_members_fitted_side_by_side_are_the_members_fitted_one_after_another():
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
    assert [m["fit"] for m in one["members"]] == pytest.approx(
        [m["fit"] for m in two["members"]], rel=1e-6
    )
    assert one["outcomes"] == two["outcomes"]
    assert one_fields.keys() == two_fields.keys()
    for kind, fields in one_fields.items():
        assert fields.keys() == two_fields[kind].keys()
        for name, values in fields.items():
            np.testing.assert_allclose(two_fields[kind][name], values, rtol=1e-6, atol=1e-12)


def test_members_are_fitted_one_after_another_where_memory_allows_no_second(monkeypatch):
    from mining_pipeline.core import resource_budget

    monkeypatch.setattr(resource_budget, "process_memory_bytes", lambda: 4 * 2**30)
    monkeypatch.setattr(resource_budget, "available_memory_bytes", lambda: 10 * 2**30)
    settings = CampaignSettings(
        target_epsg=32649, inversion_ensemble_workers=3, inversion_numba_threads=12
    )
    schedule = ensemble._schedule(settings, fits=16)
    # 60 % of 10 GiB holds one 4 GiB worker, which takes every thread a fit alone would.
    assert schedule["workers"] == 1 and schedule["threads_per_worker"] == 12
    assert schedule["workers_requested"] == 3

    monkeypatch.setattr(resource_budget, "available_memory_bytes", lambda: 40 * 2**30)
    schedule = ensemble._schedule(settings, fits=16)
    assert schedule["workers"] == 3 and schedule["threads_per_worker"] == 4


def test_the_worker_count_must_be_a_positive_integer():
    with pytest.raises(MagneticCampaignError, match="inversion_ensemble_workers"):
        CampaignSettings(target_epsg=32649, inversion_ensemble_workers=0)
