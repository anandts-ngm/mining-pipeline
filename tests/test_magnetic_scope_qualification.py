import geopandas as gpd
import pytest
from shapely.geometry import Point

from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError
from mining_pipeline.core.magnetics.inversion_scopes import _regional_inversion_scopes
from mining_pipeline.core.magnetics.numerical_inversion import run_inversions


@pytest.mark.parametrize("block_ids", [None, ["B01"] * 3, ["B01"] * 3 + ["B02"] * 3])
def test_every_airborne_scope_requires_the_configured_number_of_lines(block_ids):
    count = len(block_ids) if block_ids is not None else 3
    observations = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"line_id": [f"L{i}" for i in range(count)]},
        geometry=[Point(500_000 + i * 10, 5_500_000) for i in range(count)],
        crs=32649,
    )
    if block_ids is not None:
        observations["block_id"] = block_ids

    scopes, skipped = _regional_inversion_scopes(
        observations, None, CampaignSettings(target_epsg=32649, inversion_min_lines_per_scope=4)
    )

    assert scopes == []
    assert skipped == (tuple(sorted(set(block_ids))) if block_ids is not None else ("regional",))


def test_qualified_single_block_keeps_regional_scope_and_original_observations():
    observations = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"line_id": ["L1", "L2", "L3", "L4"], "block_id": ["B01"] * 4},
        geometry=[Point(500_000 + i * 10, 5_500_000) for i in range(4)],
        crs=32649,
    )
    scopes, skipped = _regional_inversion_scopes(
        observations, None, CampaignSettings(target_epsg=32649, inversion_min_lines_per_scope=4)
    )
    assert [scope[0] for scope in scopes] == ["regional"]
    assert scopes[0][1] is observations
    assert skipped == ()


def test_inversion_still_rejects_campaign_with_no_qualified_air_or_ground(tmp_path):
    observations = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"line_id": ["L1"], "block_id": ["B01"]},
        geometry=[Point(500_000, 5_500_000)],
        crs=32649,
    )
    with pytest.raises(MagneticCampaignError, match="no survey block has enough production lines"):
        run_inversions(
            observations,
            None,
            tmp_path,
            CampaignSettings(target_epsg=32649, inversion_min_lines_per_scope=4),
            mode="both",
            render_products=lambda *args, **kwargs: (),
        )
