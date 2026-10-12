"""A body reports how much of the ground it encloses the data actually constrain."""

from __future__ import annotations

import math

import geopandas as gpd
import numpy as np
from shapely.geometry import LineString

from mining_pipeline.core.magnetics.bodies import block_summaries, constrained_fraction


def test_constrained_fraction_counts_only_the_cells_the_body_encloses():
    """Cells below the contour level are not part of the body and must not dilute its score."""

    grid = np.array([[[9.0, 9.0], [0.0, 0.0]]])
    # The two cells the body encloses are well constrained; the two it excludes are not.
    doi = np.array([[[0.05, 0.10], [0.90, 0.90]]])

    assert constrained_fraction(grid, doi, 1.0, 0.2) == 1.0


def test_a_body_mostly_made_of_regularisation_says_so():
    """Nergui Undur's blocks come out near 0.09, which the shell alone does not convey."""

    grid = np.full((1, 1, 10), 9.0)
    doi = np.concatenate([np.zeros((1, 1, 1)), np.ones((1, 1, 9))], axis=2)

    assert constrained_fraction(grid, doi, 1.0, 0.2) == 0.1


def test_an_inversion_run_without_a_doi_pair_reports_nothing_rather_than_a_default():
    """A missing measurement must not read as 'unconstrained', nor as 'fully constrained'."""

    grid = np.full((1, 2, 2), 9.0)

    assert math.isnan(constrained_fraction(grid, None, 1.0, 0.2))
    # Nor may an all-NaN DOI cube be silently treated as constrained.
    assert math.isnan(constrained_fraction(grid, np.full_like(grid, np.nan), 1.0, 0.2))


def test_a_block_summary_states_the_constrained_share_beside_its_fit():
    lines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"block_id": ["MAG_B01"]},
        geometry=[LineString([(0, 0), (1000, 0)])],
        crs="EPSG:32649",
    )
    metrics = {
        "block_MAG_B01_scalar_normalized_rmse": 1.34,
        "block_MAG_B01_doi_constrained_fraction": 0.0956,
        "block_MAG_B01_doi_depth_m": 180.0,
    }

    (record,) = block_summaries(lines, metrics)

    assert "10% of the scalar core volume below the threshold" in record["facts"]
    assert "180 m" in record["facts"]
    assert "vector DOI not estimated" in record["facts"]


def test_a_zero_doi_depth_is_reported_as_a_finding_not_as_zero_metres():
    """Zero means under half the cells are constrained in the shallowest bin.

    Printing "to about 0 m" reads as a formatting fault and invites a reader to discount it.
    """

    lines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"block_id": ["MAG_B01"]},
        geometry=[LineString([(0, 0), (1000, 0)])],
        crs="EPSG:32649",
    )
    metrics = {
        "block_MAG_B01_doi_constrained_fraction": 0.0956,
        "block_MAG_B01_doi_depth_m": 0.0,
    }

    (record,) = block_summaries(lines, metrics)

    assert "0 m" not in record["facts"]
    assert "shallowest bin" in record["facts"]


def test_a_block_without_a_doi_measurement_claims_nothing_about_it():
    lines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"block_id": ["MAG_B02"]},
        geometry=[LineString([(0, 0), (1000, 0)])],
        crs="EPSG:32649",
    )

    (record,) = block_summaries(lines, {"block_MAG_B02_scalar_normalized_rmse": 1.1})

    assert "regularisation" not in record["facts"]
    assert "constrain" not in record["facts"]


def test_a_proposed_hole_carries_the_constrained_share_of_what_it_targets():
    """A collar listed without it invites the reader to assume the whole target was measured."""

    from mining_pipeline.core.interpretation.magnetic_followup import _doi_of

    assert _doi_of({"doi_constrained_fraction": 0.0956}) == 0.096
    assert _doi_of({"doi_constrained_fraction": 0.85}) == 0.85
    # An inversion run without a DOI pair reports nothing rather than a flattering default.
    assert _doi_of({}) is None
    assert _doi_of({"doi_constrained_fraction": None}) is None
    assert _doi_of({"doi_constrained_fraction": float("nan")}) is None


def test_the_collar_schema_carries_the_doi_column():
    """The column has to exist in the contract, or the value is dropped on write."""

    from mining_pipeline.core.interpretation.magnetic_followup import _COLLAR_COLUMNS

    assert "target_doi_constrained_fraction" in _COLLAR_COLUMNS


def test_a_body_measured_in_one_corner_is_not_reported_as_fully_constrained():
    """The reviewer's case, and the exact overstatement this function exists to prevent.

    Dividing only by the cells that carry a DOI value turns "we measured one cell of this
    body and it was constrained" into "the data constrain all of it".
    """

    grid = np.full((1, 1, 10), 9.0)
    doi = np.full((1, 1, 10), np.nan)
    doi[0, 0, 0] = 0.05

    assert constrained_fraction(grid, doi, 1.0, 0.2) == 0.1


def test_a_body_with_no_doi_measurement_at_all_is_distinguished_from_an_unconstrained_one():
    """Unmeasured and unconstrained are different findings and must not share a number."""

    grid = np.full((1, 1, 4), 9.0)

    assert math.isnan(constrained_fraction(grid, np.full((1, 1, 4), np.nan), 1.0, 0.2))
    # Measured everywhere and constrained nowhere is a real zero, not a missing value.
    assert constrained_fraction(grid, np.full((1, 1, 4), 0.9), 1.0, 0.2) == 0.0


def test_a_doi_cube_with_nan_elsewhere_still_lines_up_with_its_model():
    """build_regular_grid sizes its lattice from cells with finite values.

    A DOI cube whose NaN fall in different places than the model's would otherwise come back
    a different shape, and indexing it by the model's mask raises IndexError deep inside the
    body write - taking every body for that block with it.
    """

    from mining_pipeline.core.magnetics.bodies import build_regular_grid

    centres = np.array([[0.0, 0.0, 0.0], [100.0, 0.0, 0.0], [200.0, 0.0, 0.0]])
    widths = np.full((3, 3), 100.0)
    values = np.array([1.0, 2.0, 3.0])
    doi = np.array([0.1, 0.2, np.nan])

    grid, origin, _ = build_regular_grid(centres, widths, values, cell=100.0)
    doi_grid, _, _ = build_regular_grid(
        centres, widths, doi, cell=100.0, lattice=(origin, grid.shape)
    )

    assert doi_grid.shape == grid.shape
    # And it does not raise, which it did before the lattice was shared.
    assert 0.0 <= constrained_fraction(grid, doi_grid, 1.0, 0.2) <= 1.0
