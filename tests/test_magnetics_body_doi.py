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
    lines = gpd.GeoDataFrame(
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

    assert "data constrain 10% of the inverted core" in record["facts"]
    assert "180 m" in record["facts"]
    assert "the rest is regularisation" in record["facts"]


def test_a_zero_doi_depth_is_reported_as_a_finding_not_as_zero_metres():
    """Zero means under half the cells are constrained in the shallowest bin.

    Printing "to about 0 m" reads as a formatting fault and invites a reader to discount it.
    """

    lines = gpd.GeoDataFrame(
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
    lines = gpd.GeoDataFrame(
        {"block_id": ["MAG_B02"]},
        geometry=[LineString([(0, 0), (1000, 0)])],
        crs="EPSG:32649",
    )

    (record,) = block_summaries(lines, {"block_MAG_B02_scalar_normalized_rmse": 1.1})

    assert "regularisation" not in record["facts"]
    assert "constrain" not in record["facts"]


def test_a_proposed_hole_carries_the_constrained_share_of_what_it_targets():
    """A collar listed without it invites the reader to assume the whole target was measured."""

    from mining_pipeline.products.magnetic_followup import _doi_of

    assert _doi_of({"doi_constrained_fraction": 0.0956}) == 0.096
    assert _doi_of({"doi_constrained_fraction": 0.85}) == 0.85
    # An inversion run without a DOI pair reports nothing rather than a flattering default.
    assert _doi_of({}) is None
    assert _doi_of({"doi_constrained_fraction": None}) is None
    assert _doi_of({"doi_constrained_fraction": float("nan")}) is None


def test_the_collar_schema_carries_the_doi_column():
    """The column has to exist in the contract, or the value is dropped on write."""

    from mining_pipeline.products.magnetic_followup import _COLLAR_COLUMNS

    assert "target_doi_constrained_fraction" in _COLLAR_COLUMNS
