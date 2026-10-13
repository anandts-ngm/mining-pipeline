import numpy as np
import pytest

from mining_pipeline.core.interpretation.target_sources import (
    GridMember,
    depth_below_ground,
    downhole_source,
    geophysical_source,
    halo_values,
    host_rock_source,
    surface_source,
)
from mining_pipeline.core.interpretation.volume_stack import VoxelGrid

GRID = VoxelGrid(origin=(0.0, 0.0, 0.0), cell=10.0, shape=(10, 10, 10))


def test_geophysical_options_cover_every_member_and_bracket_with_their_own_thresholds():
    values = np.arange(GRID.count, dtype=float)
    supported = np.ones(GRID.count, bool)
    members = [GridMember("m1", values, supported), GridMember("m2", values * 2, supported)]
    source = geophysical_source(
        "ip",
        members,
        threshold_percentiles=(80, 90),
        reliability=0.8,
        width_fraction=0.25,
        groups=["a", "b"],
    )
    assert len(source.options) == 4
    assert source.option_groups == ["a", "a", "b", "b"]
    layer = source.layer(1)
    at_threshold = int(np.argmin(np.abs(values - np.percentile(values, 90))))
    assert layer.target[at_threshold] == pytest.approx(0.4, abs=0.01)
    assert layer.source == "ip"


def test_halo_marks_low_cells_beside_a_high_and_nothing_far_away():
    values = np.zeros(GRID.shape)
    values[4:6, 4:6, 4:6] = 10.0
    values[0, 0, 0] = -1.0
    member = GridMember("mag", values.ravel(), np.ones(GRID.count, bool))
    halo = halo_values(member, GRID, high_percentile=99.5, low_percentile=60, distance_m=15.0)
    grid = halo.values.reshape(GRID.shape)
    assert grid[3, 4, 4] == 1.0
    assert grid[5, 5, 5] == 0.0
    assert grid[0, 9, 9] == 0.0


def test_host_rock_reaches_its_contact_distance_and_commits_less_against():
    classes = np.zeros((1, GRID.count), dtype=np.int8)
    body = np.zeros(GRID.shape, bool)
    body[5, 5, 5] = True
    classes[0, body.ravel()] = 1
    source = host_rock_source(
        "geology",
        classes,
        np.ones(1),
        ["base"],
        GRID,
        host_classes=[1],
        supported=np.ones(GRID.count, bool),
        contact_distance_m=15.0,
        reliability=0.6,
        absence_reliability=0.1,
    )
    layer = source.layer(0)
    target = layer.target.reshape(GRID.shape)
    against = layer.against.reshape(GRID.shape)
    assert target[5, 5, 5] == 0.6 and target[6, 5, 5] == 0.6
    assert target[9, 9, 9] == 0.0 and against[9, 9, 9] == 0.1


def test_surface_evidence_stays_at_the_ground_or_decays_with_depth():
    ground = np.full((10, 10), 75.0)
    depth = depth_below_ground(GRID, ground)
    probability = np.full((10, 10), 0.8)
    supported = np.zeros((10, 10), bool)
    supported[2, 2] = True
    source = surface_source(
        "soil",
        GRID,
        depth=depth,
        probability=probability,
        supported=supported,
        reliability=0.5,
        decay_lengths_m=(0, 50),
    )
    shallow = source.layer(0).target.reshape(GRID.shape)
    # The uppermost cell whose centre is below the 75 m ground is the one centred at 65 m.
    assert shallow[2, 2, 6] == pytest.approx(0.4)
    assert shallow[2, 2, 5] == 0.0
    assert shallow[3, 3, 7] == 0.0
    deep = source.layer(1).target.reshape(GRID.shape)
    assert deep[2, 2, 2] == pytest.approx(0.4 * np.exp(-50 / 50))
    assert deep[2, 2, 9] == 0.0


def test_downhole_samples_share_their_mass_between_the_cells_their_draws_reach():
    first, second = 5, 6
    draws = np.array([[first, second, first, second], [first, first, first, first]])
    source = downhole_source(
        "history",
        GRID,
        cell_draws=draws,
        favour=np.array([1.0, 0.0]),
        reliability=np.array([0.8, 0.8]),
    )
    layer = source.layer(0)
    # Cell 5 holds half of sample one and all of sample two: their share-weighted mean.
    assert layer.target[first] == pytest.approx(0.8 * (0.5 * 1.0) / 1.5)
    assert layer.against[first] == pytest.approx(0.8 * (1.0 * 1.0) / 1.5)
    assert layer.target[second] == pytest.approx(0.5 * 0.8)
    assert layer.against[second] == 0.0
