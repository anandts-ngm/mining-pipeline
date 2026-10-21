"""Body renderers and target geometry share the same DOI support denominator."""

import numpy as np
import pytest

from mining_pipeline.core.interpretation.target_geometry import measure_body
from mining_pipeline.core.magnetics.bodies import constrained_fraction
from mining_pipeline.core.model_support import doi_supported_fraction


@pytest.mark.parametrize(
    ("indices", "expected"),
    [
        ([0.0, 0.1, 0.2, 0.8, 1.0, np.nan, -0.1, 1.1], 3 / 8),
        ([0.1, *([np.nan] * 7)], 1 / 8),
        ([0.8] * 8, 0.0),
        ([0.2] * 8, 1.0),
        ([np.nan] * 8, np.nan),
        ([-0.1] * 8, np.nan),
        ([1.1] * 8, np.nan),
        ([np.inf] * 8, np.nan),
    ],
)
def test_both_body_paths_preserve_unknown_and_count_all_enclosed_cells(indices, expected):
    grid = np.ones((2, 2, 2))
    doi = np.asarray(indices).reshape(grid.shape)
    displayed = constrained_fraction(grid, doi, 0.5, 0.2)
    target = measure_body(
        grid.astype(bool),
        grid,
        origin=(0, 0, 0),
        cell=1.0,
        terrain_of=None,
        doi=doi,
        doi_threshold=0.2,
    )["doi_constrained_fraction"]
    np.testing.assert_allclose([displayed, target], expected, equal_nan=True)


@pytest.mark.parametrize("threshold", [-0.1, 1.1, np.nan, np.inf])
def test_invalid_threshold_cannot_establish_doi_support(threshold):
    with pytest.raises(ValueError, match="DOI threshold"):
        doi_supported_fraction([0.1], threshold)


def test_doi_in_cells_outside_the_body_cannot_improve_its_support():
    grid = np.ones((2, 2, 2))
    grid[0] = 0.0
    doi = np.zeros_like(grid)
    doi[1] = 0.9
    displayed = constrained_fraction(grid, doi, 0.5, 0.2)
    target = measure_body(
        grid.astype(bool),
        grid,
        origin=(0, 0, 0),
        cell=1.0,
        terrain_of=None,
        doi=doi,
        doi_threshold=0.2,
    )["doi_constrained_fraction"]
    assert displayed == target == 0.0
