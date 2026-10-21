import numpy as np

from mining_pipeline.core.interpretation.target_sources import downhole_source
from mining_pipeline.core.interpretation.volume_stack import VoxelGrid


def _flat(grid, i, j, k):
    return int(np.ravel_multi_index((i, j, k), grid.shape))


def test_an_intercept_speaks_for_nearby_ground_only_under_a_continuity_option():
    grid = VoxelGrid(origin=(0.0, 0.0, 0.0), cell=25.0, shape=(9, 9, 9))
    centre = _flat(grid, 4, 4, 4)
    source = downhole_source(
        "drilling",
        grid,
        cell_draws=np.full((1, 4), centre),
        favour=np.array([0.9]),
        reliability=np.array([0.75]),
        continuity_m=(0.0, 100.0),
    )

    alone, spread = source.layer(0), source.layer(1)
    neighbour = _flat(grid, 5, 4, 4)
    beyond = _flat(grid, 8, 4, 4)
    assert alone.target[centre] == spread.target[centre] > 0
    assert alone.target[neighbour] == 0
    assert 0 < spread.target[neighbour] < spread.target[centre]
    assert spread.target[beyond] == 0
    assert np.allclose(source.option_weights, 0.5)


def test_a_value_below_a_limit_above_the_threshold_commits_nothing_against_the_target():
    grid = VoxelGrid(origin=(0.0, 0.0, 0.0), cell=25.0, shape=(3, 3, 3))
    centre = _flat(grid, 1, 1, 1)
    source = downhole_source(
        "drilling",
        grid,
        cell_draws=np.array([[centre], [centre]]),
        favour=np.array([0.0, 0.0]),
        favour_upper=np.array([1.0, 0.1]),
        reliability=np.array([1.0, 1.0]),
    )

    layer = source.layer(0)
    # Averaged in the cell: the open reading gives nothing either way, the bounded one 0.9
    # against, so the cell holds half of that against and no target.
    assert layer.target[centre] == 0
    assert np.isclose(layer.against[centre], 0.45)


def test_a_barren_hole_beside_an_intercept_is_averaged_not_ignored():
    grid = VoxelGrid(origin=(0.0, 0.0, 0.0), cell=25.0, shape=(9, 3, 3))
    ore, barren, between = _flat(grid, 2, 1, 1), _flat(grid, 6, 1, 1), _flat(grid, 4, 1, 1)
    source = downhole_source(
        "drilling",
        grid,
        cell_draws=np.array([[ore], [barren]]),
        favour=np.array([1.0, 0.0]),
        reliability=np.array([1.0, 1.0]),
        continuity_m=(100.0,),
    )

    layer = source.layer(0)
    assert np.isclose(layer.target[between], layer.against[between])
