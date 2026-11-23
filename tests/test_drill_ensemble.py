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


RULES = [{"name": "granite", "map_codes": ["γ"]}, {"name": "volcanic", "map_codes": ["D₁ul"]}]


def _two_scenario_ensemble(tmp_path, monkeypatch, holes, notes):
    """The ensemble of a 4 x 4 x 3 block of 50 m cells (x and y 0-200 m, 800-950 m elevation)
    under ground at 1,000 m, from two scenarios: all granite in one, all basalt in the other.
    Returns it and what the stubbed model builder was given."""

    from types import SimpleNamespace

    import pyvista as pv

    from mining_pipeline.core.geology import geological_model
    from mining_pipeline.core.geology.drill_ensemble import geology_ensemble
    from mining_pipeline.core.interpretation.volume_stack import VoxelGrid

    _write_map(
        tmp_path / "map.gpkg",
        ["γ₂C₂b", "D₁ul"],
        ["granite", "basalt"],
        [box(0, 0, 100, 200), box(100, 0, 200, 200)],
    )
    block = pv.ImageData(dimensions=(5, 5, 4), spacing=(50.0, 50.0, 50.0), origin=(0, 0, 800))
    block.cell_data["scenario_000"] = np.zeros(block.n_cells, int)
    block.cell_data["scenario_001"] = np.ones(block.n_cells, int)
    block.cell_data["above_ground"] = np.zeros(block.n_cells, bool)
    voxels = tmp_path / "model.vtu"
    block.cast_to_unstructured_grid().save(voxels)
    model = SimpleNamespace(
        voxels=voxels,
        units=[SimpleNamespace(code="γ₂C₂b"), SimpleNamespace(code="D₁ul")],
        manifest={
            "scenarios": [{"field": "scenario_000", "id": 0}, {"field": "scenario_001", "id": 1}],
            "resolution": {"cell_m": 50.0},
        },
    )
    built = {}

    def build(*args, historical, logged_contacts, **kwargs):
        built.update(historical=historical, logged_contacts=logged_contacts)
        return model

    monkeypatch.setattr(geological_model, "build_geological_model", build)
    likelihood = {
        "sample_step_m": 5.0,
        "correlation_length_m": 10.0,
        "historical_error_rate": 0.2,
        "recent_error_rate": 0.1,
        "position_draws": 4,
        "minimum_ess_fraction": 0.25,
    }
    out = tmp_path / "geology"
    out.mkdir()
    geology = geology_ensemble(
        {
            "map": _source(tmp_path / "map.gpkg", tokens=(("C₂b", "Middle Carboniferous"),)),
            "model_settings": {"cell_m": 50.0},
            "likelihood": likelihood,
            "effective_sample_size_flag_fraction": 0.5,
        },
        holes,
        VoxelGrid(origin=(0.0, 0.0, 800.0), cell=50.0, shape=(4, 4, 3)),
        terrain=lambda e, n: np.full(np.broadcast(np.asarray(e), np.asarray(n)).shape, 1000.0),
        epsg=32649,
        out=out,
        resolve=lambda value: value,
        notes=notes,
        rng=np.random.default_rng(0),
    )
    return geology, built


def test_where_no_hole_is_logged_every_geological_model_counts_the_same(tmp_path, monkeypatch):
    # An area never drilled: the models are built from the map alone and nothing weighs them.
    from mining_pipeline.core.drilling.hole_evidence import class_rules, no_hole_evidence

    holes = no_hole_evidence(class_rules(RULES))
    geology, built = _two_scenario_ensemble(tmp_path, monkeypatch, holes, [])
    assert built == {"historical": None, "logged_contacts": None}
    assert geology["weights"].tolist() == [0.5, 0.5]
    assert geology["log_likelihood"].shape == (2, 0)
    assert not geology["weighting_applied"] and geology["holes"] == []
    assert geology["summary"]["logged_samples"] == 0
    assert geology["summary"]["held_out_brier_structure_free"] is None
    assert geology["summary"]["beats_structure_free"] is None
    assert geology["classes"][0].tolist() == [0] * 48
    assert geology["classes"][1].tolist() == [1] * 48


def test_a_scenario_set_no_better_than_the_logged_proportions_is_reported(tmp_path, monkeypatch):
    # Both holes log granite over 100 m above volcanic rock over 50 m, but each scenario is one
    # rock throughout: under neither weighting do the models forecast a withheld hole better
    # than the other hole's logged proportions, which know nothing of where the rocks lie.
    import pandas as pd

    from mining_pipeline.core.drilling.hole_evidence import HoleEvidence, class_rules
    from mining_pipeline.core.drilling.positions import HolePosition

    collars = {"A": (50.0, 50.0), "B": (150.0, 150.0)}
    records = [
        {
            "position": HolePosition(hole, x, y, 0.0, 0.0, 0.0, 0.0, 90.0, 200.0, None, "test"),
            "role": "recent",
        }
        for hole, (x, y) in collars.items()
    ]
    holes = HoleEvidence(
        records=records,
        holes=pd.DataFrame(
            {
                "hole_id": list(collars),
                "easting": [x for x, _ in collars.values()],
                "northing": [y for _, y in collars.values()],
            }
        ),
        classes=pd.DataFrame(
            {
                "hole_id": ["A", "A", "B", "B"],
                "from_m": [50.0, 150.0, 50.0, 150.0],
                "to_m": [150.0, 200.0, 150.0, 200.0],
                "class_index": [0, 1, 0, 1],
                "class_name": ["granite", "volcanic", "granite", "volcanic"],
                "source": "test",
                "text": ["granite", "basalt", "granite", "basalt"],
            }
        ),
        analyses=pd.DataFrame(),
        composites=pd.DataFrame(),
        rules=class_rules(RULES),
    )
    notes = []
    geology, _ = _two_scenario_ensemble(tmp_path, monkeypatch, holes, notes)
    summary = geology["summary"]
    # The weighting rule is untouched: the log weights forecast worse than equal weights.
    assert not geology["weighting_applied"]
    assert summary["held_out_brier_equal"] == pytest.approx(0.5)
    assert summary["held_out_brier_weighted"] > summary["held_out_brier_equal"]
    # Each hole is forecast by the other's two thirds granite: 2/3 * 2/9 + 1/3 * 8/9.
    assert summary["held_out_brier_structure_free"] == pytest.approx(4 / 9)
    assert summary["beats_structure_free"] is False
    assert "does not beat a structure-free forecast" in summary["structure_free_finding"]
    assert summary["structure_free_finding"] in notes
    table = pd.read_csv(tmp_path / "geology" / "Geology_Leave_One_Hole_Out.csv")
    assert table["brier_null"].tolist() == pytest.approx([4 / 9, 4 / 9])
