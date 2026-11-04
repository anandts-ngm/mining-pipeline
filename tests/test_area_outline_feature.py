"""An area delivered as one unnamed outline among several in a layer is taken by its position."""

from __future__ import annotations

import geopandas as gpd
import pytest
from pydantic import ValidationError
from shapely.geometry import box

from mining_pipeline.core.spatial.vector_io import read_layer_in
from mining_pipeline.engine.workflows.package_layers import presentation_layers
from mining_pipeline.products import ip_package, magnetics_package, sheet_package

EPSG = 32647


@pytest.fixture
def three_areas(tmp_path):
    """Three unnamed squares in one layer, as Nudengiin Khar's Detailed Areas KMZ holds six."""

    path = tmp_path / "areas.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"description": ["Unknown Area Type"] * 3},
        geometry=[box(96.09 + 0.01 * i, 45.21, 96.095 + 0.01 * i, 45.215) for i in range(3)],
        crs=4326,
    ).to_file(path, layer="Area Features")
    return path


def test_a_feature_is_taken_by_its_position_counting_from_one(three_areas):
    whole = read_layer_in(three_areas, "Area Features", EPSG)
    second = read_layer_in(three_areas, "Area Features", EPSG, feature=2)

    assert len(whole) == 3 and len(second) == 1
    assert sorted(item.name for item in three_areas.parent.iterdir()) == ["areas.gpkg"]
    assert second.crs.to_epsg() == EPSG
    assert second.geometry.iloc[0].equals_exact(whole.geometry.iloc[1], 1e-6)
    with pytest.raises(ValueError, match="holds 3 features, not feature 4"):
        read_layer_in(three_areas, "Area Features", EPSG, feature=4)


def test_only_the_columns_and_features_asked_for_are_read(three_areas):
    """The one reader serves the magnetics package too, which reads a run's survey lines by
    their columns and its Euler solutions inside a frame (in the file's own CRS)."""

    west = read_layer_in(
        three_areas, "Area Features", EPSG, columns=[], bbox=(96.09, 45.21, 96.096, 45.216)
    )

    assert len(west) == 1 and list(west.columns) == ["geometry"]
    assert west.crs.to_epsg() == EPSG
    assert sorted(item.name for item in three_areas.parent.iterdir()) == ["areas.gpkg"]


def test_every_package_area_declaration_takes_a_feature(three_areas):
    with pytest.raises(ValidationError):
        sheet_package.AreaOutline(name="Area 0", path=str(three_areas), feature=0)
    detail = ip_package.DetailArea(name="Nogoon Tolgoi", path="a.kmz", feature=1, lines=("Line-1",))
    assert detail.feature == 1 and detail.lines == ("Line-1",)
    assert magnetics_package.DetailArea(name="Altan Jim", path="a.kmz", feature=6).feature == 6

    spec = sheet_package.PresentationSpec(
        project="Test",
        epsg=EPSG,
        areas=(
            sheet_package.AreaOutline(name="West", path=str(three_areas), feature=1),
            sheet_package.AreaOutline(name="East", path=str(three_areas), feature=3),
        ),
        elements=("Cu",),
    )
    areas = dict(presentation_layers(spec, three_areas.parent)["areas"])
    whole = read_layer_in(three_areas, None, EPSG)
    assert areas["West"].equals_exact(whole.geometry.iloc[0], 1e-6)
    assert areas["East"].equals_exact(whole.geometry.iloc[2], 1e-6)


def test_an_outline_with_heights_is_drawn_flat_in_the_scene():
    """The Detailed Areas KMZ gives every vertex a height; the scene drapes the outline itself."""

    from shapely.geometry import Polygon

    from mining_pipeline.products.licence_scene import outline_overlay

    raised = Polygon([(0, 0, 1500), (100, 0, 1510), (100, 100, 1520), (0, 0, 1500)])
    overlay = outline_overlay("Areas", [("Area 3", raised)], "#000000")

    assert overlay is not None
    (ring,) = overlay["rings"]
    assert ring["pts"] == [[0.0, 0.0], [100.0, 0.0], [100.0, 100.0], [0.0, 0.0]]
