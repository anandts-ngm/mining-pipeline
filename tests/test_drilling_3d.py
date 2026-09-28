"""Historical drilling delivery preserves available evidence when a log is empty."""

import json

import geopandas as gpd
import pandas as pd
import pytest
from shapely.geometry import LineString, Point

from mining_pipeline.engine.workflows.drilling_3d import write_drilling_3d


@pytest.mark.parametrize("empty_layer", ["historical_lithology", "historical_sample"])
def test_empty_optional_log_preserves_other_drilling_outputs(tmp_path, empty_layer):
    source = tmp_path / "TEST_Phase11_Historical_Workings_v01.gpkg"
    collars = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "hole_id": ["DDH-1"],
            "easting": [500000.0],
            "northing": [5100000.0],
            "elevation_m": [1000.0],
            "position_basis": ["survey"],
            "elevation_basis": ["survey"],
        },
        geometry=[Point(500000, 5100000)],
        crs=32649,
    )
    collars.to_file(source, layer="historical_collar")
    for layer in ("historical_sample", "historical_lithology"):
        frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {
                "hole_id": ["DDH-1"],
                "sample_id": ["S-1"],
                "from_m": [0.0],
                "to_m": [2.0],
                "cu_pct": [0.5],
            },
            geometry=[Point(500000, 5100000)],
            crs=32649,
        )
        if layer == empty_layer:
            frame = frame.iloc[:0]
        frame.to_file(source, layer=layer)
    trace = LineString([(500000, 5100000, 1000), (500000, 5100000, 998)])
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"hole_id": ["DDH-1"]}, geometry=[trace], crs=32649
    ).to_file(source, layer="historical_trace")

    result = write_drilling_3d(tmp_path, tmp_path / "delivery", data_prefix="TEST", epsg=32649)

    assert result.collars == 1
    has_samples = empty_layer == "historical_lithology"
    assert result.placed_samples == int(has_samples)
    assert result.intercepts == int(has_samples)
    populated = "drill_sample_interval_3d" if has_samples else "drill_lithology_interval_3d"
    intervals = gpd.read_file(result.geopackage, layer=populated)
    assert intervals.crs.to_epsg() == 32649
    assert intervals.hole_id.tolist() == ["DDH-1"]
    assert intervals.geometry.iloc[0].equals_exact(trace, tolerance=0)
    assert list(intervals.geometry.iloc[0].coords) == list(trace.coords)
    document = json.loads(result.document.read_text(encoding="utf8"))
    empty_geometry = "lithology_geometry" if has_samples else "sample_geometry"
    assert document[empty_geometry]["placed_intervals"] == 0
    if has_samples:
        intercepts = pd.read_csv(result.output_dir / "TEST_Historical_Drill_Intercepts.csv")
        copper = intercepts.loc[intercepts.element.eq("cu_pct")].iloc[0]
        assert copper.unit == "%"
        assert (copper.from_m, copper.to_m, copper.length_m, copper.grade) == (0, 2, 2, 0.5)
