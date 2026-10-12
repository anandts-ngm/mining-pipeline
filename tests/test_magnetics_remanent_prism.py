"""An independent prism forward model exercises the spherical MVI path."""

import numpy as np


def test_remanent_prism_forward_units_and_nonlinear_sensitivity_updates(monkeypatch):
    import harmonica as hm
    from discretize import TensorMesh
    from simpeg import directives, maps
    from simpeg.potential_fields import magnetics

    from mining_pipeline.core.magnetics import solvers, units
    from mining_pipeline.core.magnetics.contracts import CampaignSettings

    mesh = TensorMesh([[(20.0, 6)], [(20.0, 6)], [(20.0, 5)]], x0=(-60, -60, -100))
    active = mesh.cell_centers[:, 2] < 0
    centres = mesh.cell_centers[active]
    body = (np.abs(centres[:, 0]) < 20) & (np.abs(centres[:, 1]) < 20)
    body &= (centres[:, 2] > -60) & (centres[:, 2] < -20)
    count = int(active.sum())
    ee, nn = np.meshgrid(np.linspace(-70, 70, 8), np.linspace(-70, 70, 8))
    locations = np.c_[ee.ravel(), nn.ravel(), np.full(ee.size, 25.0)]
    direction = units.field_unit_vector(-10.0, 65.0)
    magnetisation = 0.03 * units.field_h_a_per_m(59_200.0) * direction
    field = np.column_stack(
        hm.prism_magnetic(
            tuple(locations.T),
            [[-20, 20, -20, 20, -60, -20]],
            tuple(np.array([v]) for v in magnetisation),
            field="b",
        )
    )
    observed = field @ units.field_unit_vector(69.0, -8.8)
    prepared = {
        "locations": locations,
        "observed": observed,
        "uncertainty": np.ones(ee.size),
        "amplitude": 59_200.0,
        "inclination": 69.0,
        "declination": -8.8,
    }
    survey, _ = solvers._survey(prepared)
    simulation = magnetics.simulation.Simulation3DIntegral(
        survey=survey,
        mesh=mesh,
        active_cells=active,
        chiMap=maps.IdentityMap(nP=3 * count),
        model_type="vector",
        engine="choclo",
    )
    true_vector = body[:, None] * 0.03 * direction[None, :]
    assert np.allclose(
        simulation.dpred(true_vector.ravel(order="F")), observed, rtol=1e-5, atol=1e-5
    )

    snapshots = []
    original = directives.UpdateSensitivityWeights.update

    def tracked_update(self):
        original(self)
        if isinstance(self.simulation[0].chiMap, maps.SphericalSystem):
            snapshots.append(self.simulation[0].getJtJdiag(self.invProb.model).copy())

    monkeypatch.setattr(directives.UpdateSensitivityWeights, "update", tracked_update)
    vector, prediction, sensitivity = solvers._vector_inversion(
        mesh,
        active,
        prepared,
        settings=CampaignSettings(target_epsg=32649, inversion_numba_threads=1),
    )
    assert np.isfinite(vector).all() and np.all(sensitivity > 0)
    assert np.sqrt(np.mean((prediction - observed) ** 2)) < 1.5
    assert len(snapshots) > 2
    assert not np.allclose(snapshots[0], snapshots[-1])
    recovered_direction = units.mean_direction(vector)
    assert recovered_direction is not None
    recovered = recovered_direction[2]
    angle = np.degrees(np.arccos(np.clip(recovered @ direction / np.linalg.norm(recovered), -1, 1)))
    assert angle < 30.0

    # Check predictions between the stations used by the solver, against the independent prism.
    he, hn = np.meshgrid(np.linspace(-60, 60, 7), np.linspace(-60, 60, 7))
    held_locations = np.c_[he.ravel(), hn.ravel(), np.full(he.size, 25.0)]
    held_field = np.column_stack(
        hm.prism_magnetic(
            tuple(held_locations.T),
            [[-20, 20, -20, 20, -60, -20]],
            tuple(np.array([v]) for v in magnetisation),
            field="b",
        )
    ) @ units.field_unit_vector(69.0, -8.8)
    held_survey, _ = solvers._survey(
        {
            **prepared,
            "locations": held_locations,
            "observed": held_field,
            "uncertainty": np.ones(he.size),
        }
    )
    held_simulation = magnetics.simulation.Simulation3DIntegral(
        survey=held_survey,
        mesh=mesh,
        active_cells=active,
        chiMap=maps.IdentityMap(nP=3 * count),
        model_type="vector",
        engine="choclo",
    )
    held_prediction = held_simulation.dpred(vector.ravel(order="F"))
    assert np.sqrt(np.mean((held_prediction - held_field) ** 2)) < 2.0
