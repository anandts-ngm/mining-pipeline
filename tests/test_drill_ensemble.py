import geopandas as gpd
import numpy as np
from shapely.geometry import box

from mining_pipeline.core.geology.drill_ensemble import beyond_map


def test_ground_beyond_the_map_reach_is_unknown_rock():
    geology = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"code": ["gd", "gp"]}, geometry=[box(0, 0, 100, 100), box(100, 0, 200, 100)], crs=32649
    )
    points = np.array([[50.0, 50.0, 900.0], [150.0, 120.0, 900.0], [150.0, 400.0, 900.0]])
    assert beyond_map(geology, points, 50.0).tolist() == [False, False, True]


def test_a_saved_ensemble_is_reused_only_for_the_ground_it_was_built_over():
    from mining_pipeline.core.geology.drill_ensemble import built_elsewhere

    manifest = {"extent": {"xmin": 500.0, "ymin": 500.0, "xmax": 3500.0, "ymax": 2500.0}}
    same = (1000.0, 1000.0, 3000.0, 2000.0)
    assert not built_elsewhere(manifest, same, margin_m=500.0, cell_m=50.0)
    wider = (1000.0, -4000.0, 3000.0, 2000.0)
    assert built_elsewhere(manifest, wider, margin_m=500.0, cell_m=50.0)
    assert built_elsewhere({}, same, margin_m=500.0, cell_m=50.0)
