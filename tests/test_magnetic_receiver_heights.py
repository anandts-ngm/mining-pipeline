"""A magnetic receiver stands above the model's ground, never inside one of its cells."""

from __future__ import annotations

import numpy as np
import pytest

from mining_pipeline.core.magnetics.contracts import MagneticCampaignError
from mining_pipeline.core.magnetics.numerical_inversion import _mesh
from mining_pipeline.core.magnetics.receiver_heights import inside_ground, stand_above_ground

CELL = 25.0
SENSOR = 2.0


def _walked_block(slope: float = 0.08):
    """Walked bins on a 25 m lattice over terrain sloping east, their sensor 2 m above it."""

    x, y = np.meshgrid(np.arange(0.0, 601.0, CELL) + 7.0, np.arange(0.0, 401.0, CELL) + 11.0)
    x, y = x.ravel(), y.ravel()
    terrain = 1200.0 + slope * x + 0.03 * y
    topography = np.c_[x, y, terrain]
    locations = np.c_[x, y, terrain + SENSOR]
    mesh, active = _mesh(locations, topography, CELL, 200.0)
    return mesh, active, locations, terrain


def test_walked_receivers_are_raised_out_of_the_ground_cells_they_lay_in():
    mesh, active, locations, terrain = _walked_block()
    before = inside_ground(mesh, active, locations)
    # A cell is ground when its centre is below the terrain, so it stands up to half a cell
    # above it: about four receivers in ten at 2 m lie inside one.
    assert 0.25 < before.mean() < 0.6

    placed, record = stand_above_ground(locations, terrain, mesh, active)

    assert not inside_ground(mesh, active, placed).any()
    assert placed[:, :2] == pytest.approx(locations[:, :2])
    # Only the receivers that lay in the ground move, each to 2 m above the top of its cell.
    assert placed[~before] == pytest.approx(locations[~before])
    cells = np.asarray(mesh.point2index(locations[before]))
    tops = mesh.cell_centers[cells, 2] + mesh.h_gridded[cells, 2] / 2.0
    assert placed[before, 2] == pytest.approx(tops + SENSOR)
    lift = placed[before, 2] - locations[before, 2]
    assert (lift > 0).all() and lift.max() <= CELL / 2.0 + 1e-9
    assert record["receivers"] == len(locations) and record["raised"] == int(before.sum())
    assert record["lift_median_m"] == pytest.approx(float(np.median(lift)))
    assert record["lift_maximum_m"] == pytest.approx(float(lift.max()))


def test_a_flown_receiver_keeps_its_recorded_altitude():
    mesh, active, locations, terrain = _walked_block()
    flown = locations + np.array([0.0, 0.0, 40.0 - SENSOR])
    placed, record = stand_above_ground(flown, terrain, mesh, active)
    assert placed == pytest.approx(flown) and record["raised"] == 0


def test_a_susceptible_cell_reads_positive_at_the_receiver_raised_above_it():
    from simpeg import maps
    from simpeg.potential_fields import magnetics

    mesh, active, locations, terrain = _walked_block()
    inside = np.flatnonzero(inside_ground(mesh, active, locations))
    placed, _record = stand_above_ground(locations, terrain, mesh, active)
    row = inside[len(inside) // 2]
    cell = int(np.asarray(mesh.point2index(locations[row : row + 1])).ravel()[0])
    model = np.zeros(int(active.sum()))
    model[np.flatnonzero(active) == cell] = 0.01

    def response(receivers):
        source = magnetics.sources.UniformBackgroundField(
            receiver_list=[magnetics.receivers.Point(receivers, components=["tmi"])],
            amplitude=58000.0,
            inclination=90.0,
            declination=0.0,
        )
        return magnetics.simulation.Simulation3DIntegral(
            survey=magnetics.survey.Survey(source),
            mesh=mesh,
            chiMap=maps.IdentityMap(nP=len(model)),
            active_cells=active,
            engine="choclo",
        ).dpred(model)

    # Off the cell's node planes, as the fit places every receiver.
    nudge = np.array([0.013, 0.017, 0.0])
    assert response(locations[row : row + 1] + nudge)[0] < 0
    assert response(placed[row : row + 1] + nudge)[0] > 0


def test_a_receiver_recorded_below_the_terrain_is_refused():
    mesh, active, locations, terrain = _walked_block()
    # Deeper than a cell's half height, so it lies in a ground cell wherever the mesh falls.
    locations[5, 2] = terrain[5] - 20.0
    with pytest.raises(MagneticCampaignError, match="below the terrain"):
        stand_above_ground(locations, terrain, mesh, active)
