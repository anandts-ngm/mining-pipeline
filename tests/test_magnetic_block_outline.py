"""A block's coverage polygon is what keeps its grid on ground that was surveyed."""

from __future__ import annotations

import geopandas as gpd
import pytest
from shapely.geometry import box

from mining_pipeline.core.magnetics.contracts import MagneticCampaignError
from mining_pipeline.core.magnetics.interpretation import block_outline


def _coverage(*block_ids: str) -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"block_id": list(block_ids)},
        geometry=[box(0, 0, 100, 100) for _ in block_ids],
        crs="EPSG:32649",
    )


def test_a_blocks_outline_is_returned_when_coverage_carries_it():
    outline = block_outline(_coverage("MAG_B01", "MAG_B02"), "MAG_B02")

    assert outline.bounds == (0.0, 0.0, 100.0, 100.0)


def test_a_block_with_no_coverage_polygon_is_named_not_an_index_error():
    """The unguarded lookup raised IndexError from inside the gridding.

    That told a reader neither which block was missing nor what coverage did hold, and it
    arrived after the grids had already been computed.
    """

    coverage = _coverage("MAG_B01")

    with pytest.raises(MagneticCampaignError) as raised:
        block_outline(coverage, "MAG_B99")

    message = str(raised.value)
    assert "MAG_B99" in message
    assert "MAG_B01" in message
    assert "surveyed" in message


def test_empty_coverage_is_the_same_fault_and_says_so():
    with pytest.raises(MagneticCampaignError, match="MAG_B01"):
        block_outline(_coverage(), "MAG_B01")
