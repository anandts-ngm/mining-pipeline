import geopandas as gpd
import numpy as np
import pytest
from shapely.geometry import LineString, box

from mining_pipeline.core.interpretation.analysis_extent import evidence_extent


def test_the_extent_is_the_buffered_union_of_declared_footprints_inside_the_boundary(tmp_path):
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["survey"]}, geometry=[box(0, 0, 1000, 1000)], crs=32649
    ).to_file(tmp_path / "coverage.gpkg", layer="coverage", driver="GPKG")
    # A survey line added later, reaching beyond the first coverage.
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["line"]}, geometry=[LineString([(500, 1500), (1800, 1500)])], crs=32649
    ).to_file(tmp_path / "line.gpkg", layer="lines", driver="GPKG")
    extent, records = evidence_extent(
        [
            {"vector": "coverage.gpkg", "layer": "coverage"},
            {"vector": "line.gpkg", "layer": "lines"},
        ],
        epsg=32649,
        resolve=lambda value: tmp_path / value,
        buffer_m=100.0,
        boundary=box(-50, -50, 1500, 2000),
    )
    assert extent.contains(box(0, 0, 1000, 1000))
    # The new line widens the extent instead of being dropped, up to the boundary.
    assert extent.covers(LineString([(500, 1500), (1499, 1500)]))
    assert extent.bounds[2] == pytest.approx(1500.0)
    assert extent.bounds[0] == pytest.approx(-50.0)
    assert records[1]["area_only_this_footprint_m2"] > 0


def test_a_footprint_outside_the_boundary_is_an_error(tmp_path):
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["far"]}, geometry=[box(5000, 5000, 6000, 6000)], crs=32649
    ).to_file(tmp_path / "far.gpkg", layer="far", driver="GPKG")
    with pytest.raises(ValueError, match="do not reach inside the boundary"):
        evidence_extent(
            [{"vector": "far.gpkg", "layer": "far"}],
            epsg=32649,
            resolve=lambda value: tmp_path / value,
            buffer_m=10.0,
            boundary=box(0, 0, 100, 100),
        )


def test_a_vector_footprint_can_take_one_feature_of_a_layer_of_several_areas(tmp_path):
    # Two areas delivered as unnamed outlines of one layer, 5 km apart.
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["first", "second"]},
        geometry=[box(0, 0, 1000, 1000), box(6000, 0, 7000, 1000)],
        crs=32649,
    ).to_file(tmp_path / "areas.gpkg", layer="areas", driver="GPKG")
    second, _ = evidence_extent(
        [{"vector": "areas.gpkg", "layer": "areas", "feature": 2, "basis": "the second area"}],
        epsg=32649,
        resolve=lambda value: tmp_path / value,
        buffer_m=100.0,
    )
    assert second.bounds == pytest.approx((5900.0, -100.0, 7100.0, 1100.0))
    both, _ = evidence_extent(
        [{"vector": "areas.gpkg", "layer": "areas"}],
        epsg=32649,
        resolve=lambda value: tmp_path / value,
        buffer_m=100.0,
    )
    assert both.area > 1.9 * second.area
    with pytest.raises(ValueError, match="holds 2 features, not feature 3"):
        evidence_extent(
            [{"vector": "areas.gpkg", "layer": "areas", "feature": 3}],
            epsg=32649,
            resolve=lambda value: tmp_path / value,
            buffer_m=100.0,
        )


def test_a_footprint_key_the_reader_does_not_know_is_refused_not_ignored(tmp_path):
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["area"]}, geometry=[box(0, 0, 1000, 1000)], crs=32649
    ).to_file(tmp_path / "areas.gpkg", layer="areas", driver="GPKG")
    with pytest.raises(ValueError, match=r"unknown keys \['fid'\]"):
        evidence_extent(
            [{"vector": "areas.gpkg", "layer": "areas", "fid": 1}],
            epsg=32649,
            resolve=lambda value: tmp_path / value,
            buffer_m=100.0,
        )


def test_a_study_window_narrows_the_extent_but_never_widens_it(tmp_path):
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["line"]}, geometry=[LineString([(0, 500), (2000, 500)])], crs=32649
    ).to_file(tmp_path / "line.gpkg", layer="lines", driver="GPKG")
    footprint = {"vector": "line.gpkg", "layer": "lines"}
    extent, records = evidence_extent(
        [footprint],
        epsg=32649,
        resolve=lambda value: tmp_path / value,
        buffer_m=100.0,
        window=box(-500, 0, 1200, 1000),
    )
    # Clipped to the window along the line, but not widened across it: ground the line's
    # buffer does not reach stays outside.
    assert extent.bounds == pytest.approx((-100.0, 400.0, 1200.0, 600.0))
    assert records[0]["area_only_this_footprint_m2"] == pytest.approx(extent.area)
    with pytest.raises(ValueError, match="inside the study window"):
        evidence_extent(
            [footprint],
            epsg=32649,
            resolve=lambda value: tmp_path / value,
            buffer_m=100.0,
            window=box(5000, 5000, 6000, 6000),
        )


def test_a_magnetic_model_is_outlined_by_its_core_and_not_by_its_padding(tmp_path):
    import pyvista as pv

    # Eight by eight columns of 100 m, two cells deep; the core is the four by four in the
    # middle, and everything around it is the mesh's padding.
    grid = pv.ImageData(dimensions=(9, 9, 3), spacing=(100.0,) * 3, origin=(0.0, 0.0, 0.0))
    centres = np.asarray(grid.cell_centers().points)
    core = (np.abs(centres[:, 0] - 400.0) < 200.0) & (np.abs(centres[:, 1] - 400.0) < 200.0)
    grid.cell_data["susceptibility_si"] = np.zeros(grid.n_cells)
    grid.cast_to_unstructured_grid().save(str(tmp_path / "padded.vtu"))
    grid.cell_data["in_core"] = core.astype(float)
    grid.cast_to_unstructured_grid().save(str(tmp_path / "marked.vtu"))

    def extent(name):
        found, _ = evidence_extent(
            [{"magnetic_models": [name]}],
            epsg=32649,
            resolve=lambda value: tmp_path / value,
            buffer_m=0.0,
        )
        return found

    # Cell centres of the core run from 250 to 550 m; without the mark the outline takes the
    # whole mesh, 50 to 750 m.
    assert extent("marked.vtu").bounds == pytest.approx((250.0, 250.0, 550.0, 550.0))
    assert extent("padded.vtu").bounds == pytest.approx((50.0, 50.0, 750.0, 750.0))
