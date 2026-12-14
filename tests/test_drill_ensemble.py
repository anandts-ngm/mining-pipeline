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


RULES = [{"name": "granite", "map_codes": ["γ"]}, {"name": "volcanic", "map_codes": ["D₁ul"]}]


def _two_scenario_ensemble(tmp_path, monkeypatch, holes, notes, manifest=None):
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
    block.cell_data["geological_support"] = np.ones(block.n_cells, np.uint8)
    voxels = tmp_path / "model.vtu"
    block.cast_to_unstructured_grid().save(voxels)
    model = SimpleNamespace(
        voxels=voxels,
        manifest_path=None,
        units=[SimpleNamespace(code="γ₂C₂b"), SimpleNamespace(code="D₁ul")],
        manifest={
            "scenarios": [{"field": "scenario_000", "id": 0}, {"field": "scenario_001", "id": 1}],
            "resolution": {"cell_m": 50.0},
            **(manifest or {}),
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


def _two_logged_holes():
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
    return holes


def test_a_scenario_set_no_better_than_the_logged_proportions_is_reported(tmp_path, monkeypatch):
    # Both holes log granite over 100 m above volcanic rock over 50 m, but each scenario is one
    # rock throughout: under neither weighting do the models forecast a withheld hole better
    # than the other hole's logged proportions, which know nothing of where the rocks lie.
    import pandas as pd

    holes = _two_logged_holes()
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


def _support_block(support):
    """A 5 x 1 x 2 voxel block: the lower layer rock of unit 0, the upper layer air, with the
    model's per-column ``geological_support`` (``None`` writes a block without the field)."""

    import pyvista as pv

    block = pv.ImageData(dimensions=(6, 2, 3), spacing=(10.0, 10.0, 10.0), origin=(0.0, 0.0, 0.0))
    block.cell_data["unit_index"] = np.zeros(10, dtype=int)
    block.cell_data["scenario_01_unit_index"] = np.zeros(10, dtype=np.int16)
    block.cell_data["above_ground"] = np.r_[np.zeros(5), np.ones(5)].astype(np.uint8)
    if support is not None:
        block.cell_data["geological_support"] = np.tile(np.asarray(support, np.uint8), 2)
    return block.cast_to_unstructured_grid()


def test_a_cell_the_model_does_not_support_gives_no_rock_class():
    """STR-06: the class lookup read every below-ground cell, so a column on filled terrain or
    unqualified cover gave the drill likelihood and the target grid a confident class. One
    supported, one filled-terrain, one unqualified-cover column, air and a point outside."""

    from mining_pipeline.core.geology import drill_ensemble as de
    from mining_pipeline.core.geology.scenario_weighting import OUTSIDE

    unit_class = np.array([3])
    block = _support_block([1, 0, 0, 1, 1])
    flat = np.array([0, 1, 2, 5, -1])  # cells 0-2 rock, cell 5 air above cell 0, outside
    assert list(de.voxel_classes(block, "unit_index", flat, unit_class)) == [3] + [OUTSIDE] * 4
    # The magnetic mesh's lookup takes the same support; its top-of-column rule stays explicit:
    # a point above the ground reads the rock at the top of its column, where that is supported.
    units = de._voxel_units(
        block,
        ["scenario_01_unit_index"],
        (5, 1, 2),
        (0.0, 50.0, 0.0, 10.0, 0.0, 20.0),
        10.0,
        geology=None,
        reach=None,
    )
    points = np.array([[5.0, 5.0, 5.0], [15.0, 5.0, 5.0], [25.0, 5.0, 15.0], [5.0, 5.0, 15.0]])
    assert list(units.locate(points)) == [0, -1, -1, 0]
    # A block written without the support field supports nothing.
    legacy = _support_block(None)
    assert list(de.voxel_classes(legacy, "unit_index", flat, unit_class)) == [OUTSIDE] * 5


def test_a_hole_whose_log_pinned_the_cover_is_not_an_independent_score(tmp_path, monkeypatch):
    """STR-08: a hole that pinned the models' cover shaped every scenario, so leaving its
    likelihood out of the weighting does not hold it out. It is marked conditioned, as a hole
    with logged contacts is, and the weighting decision is scored without it."""

    import pandas as pd

    pinned = {
        "cover_model": {
            "holes_pinning": 1,
            "observations": [
                {"hole_id": "A", "state": "accepted"},
                {"hole_id": "B", "state": "withheld_bracketed_contact"},
            ],
        }
    }
    geology, _ = _two_scenario_ensemble(tmp_path, monkeypatch, _two_logged_holes(), [], pinned)
    table = pd.read_csv(tmp_path / "geology" / "Geology_Leave_One_Hole_Out.csv")
    assert dict(zip(table["hole_id"], table["conditioned"], strict=True)) == {"A": True, "B": False}
    summary = geology["summary"]
    assert summary["conditioned_holes"] == ["A"]
    assert summary["cover_pinning_holes"] == ["A"]
    assert geology["conditioning_holes"] == ["A"]


@pytest.mark.parametrize(
    "intervals",
    [
        [(0.0, 6.0, 1)],
        [(0.0, 3.0, 1), (3.0, 6.0, 1)],
        [(0.0, 2.0, 1), (2.0, 4.0, 1), (4.0, 6.0, 1)],
        # A second version of the same log repeats its rows: one rock is counted once.
        [(0.0, 6.0, 1), (0.0, 3.0, 1), (3.0, 6.0, 1)],
    ],
)
def test_logged_metres_do_not_depend_on_where_the_log_splits_its_intervals(intervals):
    """STR-05: sampling restarted half a step inside every interval and gave each sample the
    whole step, so 6 m of one rock logged once, as 3 + 3 or as 2 + 2 + 2 counted 5, 10 or 0 m
    at a 5 m step. One partition per hole from the collar counts 6 m every way, and a constant
    forecast scores the same."""

    from mining_pipeline.core.geology.drill_ensemble import partition_log
    from mining_pipeline.core.geology.scenario_weighting import LoggedClasses, drill_log_likelihood

    depths, classes, lengths = partition_log(intervals, 5.0)
    assert depths == pytest.approx([2.5, 5.5]) and classes == [1, 1]
    assert lengths == pytest.approx([5.0, 1.0])
    logged = LoggedClasses(np.array(["H"] * 2), np.array(classes), np.array(lengths))
    constant = np.full((1, 1, 2), 0)
    score = drill_log_likelihood(
        constant, logged, categories=2, error_by_hole=0.1, correlation_length_m=10.0
    )
    assert score[0, 0] == pytest.approx(0.6 * np.log(0.1))


def test_a_logged_gap_and_a_thin_contact_keep_their_own_metres():
    from mining_pipeline.core.geology.drill_ensemble import partition_log

    depths, classes, lengths = partition_log([(0.0, 2.0, 0), (4.0, 6.0, 0)], 5.0)
    assert sum(lengths) == pytest.approx(4.0)  # the unlogged 2-4 m is not counted
    # Each logged stretch keeps its own middle: no sample stands in the gap.
    assert classes == [0, 0, 0] and depths == pytest.approx([1.0, 4.5, 5.5])
    depths, classes, lengths = partition_log([(0.0, 4.9, 0), (4.9, 5.1, 1), (5.1, 10.0, 0)], 5.0)
    assert sum(lengths) == pytest.approx(10.0)
    by_class = {c: sum(n for k, n in zip(classes, lengths, strict=True) if k == c) for c in (0, 1)}
    assert by_class == pytest.approx({0: 9.8, 1: 0.2})
    # A hole logged from 12.5 m keeps its first bin's partial support at the right depth.
    depths, classes, lengths = partition_log([(12.5, 20.0, 2)], 5.0)
    assert depths == pytest.approx([13.75, 17.5]) and lengths == pytest.approx([2.5, 5.0])
