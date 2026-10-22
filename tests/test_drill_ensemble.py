import geopandas as gpd
import numpy as np
import pytest
from shapely.geometry import box

from mining_pipeline.core.geology.drill_ensemble import beyond_map


def test_ground_beyond_the_map_reach_is_unknown_rock():
    geology = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"code": ["gd", "gp"]}, geometry=[box(0, 0, 100, 100), box(100, 0, 200, 100)], crs=32649
    )
    points = np.array([[50.0, 50.0, 900.0], [150.0, 120.0, 900.0], [150.0, 400.0, 900.0]])
    assert beyond_map(geology, points, 50.0).tolist() == [False, False, True]


def _write_map(path, codes, names, shapes, *, code_column="CODE", name_column="NAME"):
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {code_column: codes, name_column: names}, geometry=shapes, crs=32649
    ).to_file(path, layer="geology", driver="GPKG")


def _source(path, *, code_column="CODE", name_column="NAME", tokens=(("J", "Jurassic"),), **extra):
    return {
        "path": str(path),
        "layer": "geology",
        "code_column": code_column,
        "name_column": name_column,
        "age_tokens": [list(token) for token in tokens],
        **extra,
    }


def test_a_later_map_fills_only_where_no_earlier_map_has_a_polygon(tmp_path):
    from mining_pipeline.core.geology.drill_ensemble import map_frame

    detailed, regional = tmp_path / "detailed.gpkg", tmp_path / "regional.gpkg"
    # The detailed map covers x 0-1000, including a 300 m polygon it leaves uncoded and a 2 ha
    # unit the model cannot resolve: both are still ground it has drawn.
    _write_map(
        detailed,
        ["γJ", None, "γδT"],
        ["granite", "unassigned", "granodiorite sliver"],
        [box(0, 0, 700, 1000), box(700, 0, 1000, 1000), box(0, 1000, 100, 1200)],
    )
    # The regional map covers everything, with its own code system.
    _write_map(
        regional,
        ["P₁gd", "D₂"],
        ["Gazar formation volcanics", "Middle Devonian sediments"],
        [box(0, -2000, 3000, 500), box(0, 500, 3000, 3000)],
        code_column="utga_code",
        name_column="lithology_description",
    )
    notes = []
    frame = map_frame(
        [
            _source(detailed, minimum_unit_area_ha=5.0, support_buffer_m=250.0),
            _source(
                regional,
                code_column="utga_code",
                name_column="lithology_description",
                tokens=(("P₁gd", "Early Permian"), ("D₂", "Middle Devonian")),
                minimum_unit_area_ha=5.0,
                support_buffer_m=100.0,
            ),
        ],
        (-5000, -5000, 5000, 5000),
        epsg=32649,
        resolve=lambda value: value,
        notes=notes,
    )

    first = frame[frame.map_source == 1]
    second = frame[frame.map_source == 2]
    assert first.code.tolist() == ["γJ"]  # the uncoded polygon and the 2 ha unit drop out
    assert set(second.code) == {"P₁gd", "D₂"}
    detailed_outline = box(0, 0, 1000, 1000).union(box(0, 1000, 100, 1200))
    assert second.geometry.intersection(detailed_outline).area.sum() < 1e-6
    assert second.area.sum() == pytest.approx(3000 * 5000 - detailed_outline.area)
    assert dict(zip(frame.code, frame.age_value, strict=True)) == {
        "γJ": "Jurassic",
        "P₁gd": "Early Permian",
        "D₂": "Middle Devonian",
    }
    assert frame.lithology_description[frame.code == "D₂"].iloc[0] == "Middle Devonian sediments"
    assert first.support_buffer_m.tolist() == [250.0] and set(second.support_buffer_m) == {100.0}
    assert any("map 2 (regional.gpkg) fills" in note for note in notes)

    # One source on its own reads exactly as before.
    alone = map_frame(
        _source(detailed, minimum_unit_area_ha=5.0),
        (-5000, -5000, 5000, 5000),
        epsg=32649,
        resolve=lambda value: value,
        notes=[],
    )
    assert alone.code.tolist() == ["γJ"] and alone.map_source.tolist() == [1]


def test_each_map_source_keeps_its_own_reach():
    from mining_pipeline.core.geology.drill_ensemble import map_reach, supported_extent

    geology = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"code": ["a", "b"], "support_buffer_m": [50.0, 200.0]},
        geometry=[box(0, 0, 100, 100), box(1000, 0, 1100, 100)],
        crs=32649,
    )
    points = np.array([[160.0, 50.0], [1250.0, 50.0], [1350.0, 50.0]])
    assert beyond_map(geology, points, map_reach(geology)).tolist() == [True, False, True]
    assert supported_extent(geology, (-1000, -1000, 5000, 5000)) == pytest.approx(
        (-50.0, -200.0, 1300.0, 300.0)
    )
    assert map_reach(geology.assign(support_buffer_m=np.nan)) is None


@pytest.mark.parametrize(
    ("declared", "message"),
    [
        ([], "names no map source"),
        ([{"path": "a.gpkg"}], "must declare"),
        (
            [
                _source("a.gpkg", support_buffer_m=250.0),
                _source("b.gpkg"),
            ],
            "every geology.map source declares support_buffer_m or none",
        ),
    ],
)
def test_a_map_source_list_is_checked_before_it_is_read(declared, message):
    from mining_pipeline.core.geology.drill_ensemble import map_sources

    with pytest.raises(ValueError, match=message):
        map_sources(declared)
    assert map_sources({"path": "a.gpkg"}, required={"path"}) == [{"path": "a.gpkg"}]


def test_a_saved_ensemble_is_reused_only_for_the_ground_it_was_built_over():
    from mining_pipeline.core.geology.drill_ensemble import built_elsewhere

    manifest = {"extent": {"xmin": 500.0, "ymin": 500.0, "xmax": 3500.0, "ymax": 2500.0}}
    same = (1000.0, 1000.0, 3000.0, 2000.0)
    assert not built_elsewhere(manifest, same, margin_m=500.0, cell_m=50.0)
    wider = (1000.0, -4000.0, 3000.0, 2000.0)
    assert built_elsewhere(manifest, wider, margin_m=500.0, cell_m=50.0)
    assert built_elsewhere({}, same, margin_m=500.0, cell_m=50.0)
