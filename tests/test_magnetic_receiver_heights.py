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


def test_a_bin_above_the_ground_discloses_a_reading_that_could_not_be_placed():
    """MAG-02: two readings averaged into one bin whose mean stands above the ground, one of
    them recorded below the terrain inside a ground cell. The fit's own placement passes the
    bin, so the record of the original readings must name the one the original-response check
    refuses, by the same rule."""

    from mining_pipeline.core.magnetics.receiver_heights import original_readings

    mesh, active, locations, terrain = _walked_block()
    row = 40
    pair = np.vstack((locations[row], locations[row])) + np.array(
        [[0.0, 0.0, 28.0], [3.0, 0.0, 0.0]]
    )
    pair[1, 2] = terrain[row] - 20.0
    pair_terrain = np.array([terrain[row], terrain[row]])
    assert (pair[:, 2] - pair_terrain).mean() > 0
    mean = pair.mean(axis=0, keepdims=True)
    placed, _bin = stand_above_ground(mean, pair_terrain[:1], mesh, active)
    assert placed.shape == (1, 3)

    others = np.delete(np.arange(len(locations)), row)
    readings = np.vstack((locations[others], pair))
    heights = np.concatenate((terrain[others], pair_terrain))
    membership = np.concatenate((np.arange(len(others)), [len(others), len(others)]))
    lines = np.array(["L1"] * len(others) + ["L7", "L9"])
    record = original_readings(readings, heights, membership, mesh, active, lines=lines)

    assert record["readings"] == len(readings)
    assert record["recorded_at_or_below_terrain"] == 1
    assert record["not_placeable"] == 1
    assert record["observations_holding_unplaceable_readings"] == 1
    assert record["lines_with_unplaceable_readings"] == ["L9"]
    assert record["lowest_recorded_height_m"] == pytest.approx(-20.0)
    assert record["status"] == "UNPLACEABLE_READINGS_AVERAGED"
    with pytest.raises(MagneticCampaignError, match="1 of 2 receivers"):
        stand_above_ground(pair, pair_terrain, mesh, active)

    # Order of the readings changes nothing.
    order = np.random.default_rng(3).permutation(len(readings))
    again = original_readings(
        readings[order], heights[order], membership[order], mesh, active, lines=lines[order]
    )
    assert again == record


def test_readings_left_out_of_every_observation_are_not_counted():
    from mining_pipeline.core.magnetics.receiver_heights import original_readings

    mesh, active, locations, terrain = _walked_block()
    lifted = locations + np.array([0.0, 0.0, 10.0])
    lifted[3, 2] = terrain[3] - 20.0
    membership = np.arange(len(lifted))
    membership[3] = -1
    record = original_readings(lifted, terrain, membership, mesh, active)
    assert record["readings"] == len(lifted) - 1
    assert record["not_placeable"] == 0 and record["status"] == "ALL_PLACEABLE"
    assert record["lowest_recorded_height_m"] == pytest.approx(SENSOR + 10.0)


def _bin_hiding_an_unplaceable_reading():
    from mining_pipeline.core.magnetics.receiver_heights import original_readings

    mesh, active, locations, terrain = _walked_block()
    row = 40
    pair = np.vstack((locations[row], locations[row])) + np.array(
        [[0.0, 0.0, 28.0], [3.0, 0.0, 0.0]]
    )
    pair[1, 2] = terrain[row] - 20.0
    others = np.delete(np.arange(len(locations)), row)
    readings = np.vstack((locations[others], pair))
    heights = np.concatenate((terrain[others], [terrain[row], terrain[row]]))
    membership = np.concatenate((np.arange(len(others)), [len(others), len(others)]))
    lines = np.array(["L1"] * len(others) + ["L7", "L9"])
    hidden = original_readings(readings, heights, membership, mesh, active, lines=lines)
    lifted = locations + np.array([0.0, 0.0, 10.0])
    clean = original_readings(lifted, terrain, np.arange(len(lifted)), mesh, active)
    return hidden, clean


def test_a_fit_uses_a_bin_hiding_an_unplaceable_reading_only_under_a_declared_disposition():
    """MAG-02 (review of 16 December 2026): recording an unplaceable reading averaged into a bin
    did not stop the fit using the bin. Now the fit stops unless the scope declares what was
    decided about such readings, after reviewing the campaign's vertical reference: ``accepted``
    with the review's basis, carried in the scope's record. No reading is dropped or moved by
    this; dropping or correcting them waits on the vertical datum."""

    from mining_pipeline.core.magnetics.contracts import CampaignSettings
    from mining_pipeline.core.magnetics.receiver_heights import disposed

    hidden, clean = _bin_hiding_an_unplaceable_reading()
    assert hidden["status"] == "UNPLACEABLE_READINGS_AVERAGED"
    with pytest.raises(MagneticCampaignError, match="inversion_unplaceable_readings") as refused:
        disposed(hidden, "refuse", None)
    assert "L9" in str(refused.value) and "1 reading" in str(refused.value)
    accepted = disposed(hidden, "accepted", "reviewed against the walking readings on the DEM")
    assert accepted["status"] == "UNPLACEABLE_READINGS_ACCEPTED"
    assert accepted["disposition"] == {
        "decision": "accepted",
        "basis": "reviewed against the walking readings on the DEM",
    }
    assert accepted["not_placeable"] == hidden["not_placeable"] == 1
    assert hidden["status"] == "UNPLACEABLE_READINGS_AVERAGED"
    assert disposed(clean, "refuse", None)["disposition"] == {"decision": "none needed"}
    assert disposed(clean, "refuse", None)["status"] == "ALL_PLACEABLE"

    assert CampaignSettings(target_epsg=32649).inversion_unplaceable_readings == "refuse"
    for wrong in (
        {"inversion_unplaceable_readings": "exclude"},
        {"inversion_unplaceable_readings": "accepted"},
        {"inversion_unplaceable_readings": "accepted", "inversion_unplaceable_readings_basis": " "},
    ):
        with pytest.raises(MagneticCampaignError, match="unplaceable"):
            CampaignSettings(target_epsg=32649, **wrong)  # ty: ignore[invalid-argument-type]
    declared = CampaignSettings(
        target_epsg=32649,
        inversion_unplaceable_readings="accepted",
        inversion_unplaceable_readings_basis="reviewed",
    )
    assert declared.inversion_unplaceable_readings_basis == "reviewed"
