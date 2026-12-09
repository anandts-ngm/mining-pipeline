"""What a drill programme asks of a collar and a hole, as the licence 3-D view's hole sketch reads
it: the run's slope limit and the rigs it read. The view lays no ground image of a programme's
vehicle reach or collar slope (the owner's decision of 9 December 2026)."""

from types import SimpleNamespace
from typing import Any

from mining_pipeline.products.scene_sites import collar_rules
from tests.helpers.proposed import RIGS, drill_run, with_rigs

EPSG = 32649
WEST, NORTH = 500_000.0, 5_000_000.0


def test_a_runs_collar_rules_are_its_limit_and_the_rigs_it_read(tmp_path):
    """What the view's hole sketch reads a sketched hole by: the run's slope limit and the rigs
    of the equipment file the run read, each with the bounds Rig.accepts holds a hole to at the
    run's core size."""

    from mining_pipeline.core.drilling.contracts import Rig

    designed = with_rigs(drill_run(tmp_path / "designed", WEST, NORTH, epsg=EPSG))
    (rules,) = collar_rules([designed])
    assert rules == {
        "run_id": "designed",
        "maximum_terrain_slope_deg": 15.0,
        "core_size": "HQ",
        "rigs": [
            {"name": "C1300", "minimum_inclination_deg": 60.0, "maximum_inclination_deg": 90.0,
             "depth_limit_m": 800.0},
            {"name": "C1800G", "minimum_inclination_deg": 60.0, "maximum_inclination_deg": 90.0,
             "depth_limit_m": 1300.0},
        ],
    }  # fmt: skip
    for bounds, rig in zip(rules["rigs"], [Rig(**item) for item in RIGS], strict=True):
        for inclination in (45.0, 59.99, 60.0, 75.0, 90.0):
            for length in (100.0, 800.0, 800.01, 1300.0, 1300.01):
                held = (
                    bounds["minimum_inclination_deg"] <= inclination
                    <= bounds["maximum_inclination_deg"]
                    and 0 < length <= bounds["depth_limit_m"]
                )  # fmt: skip
                assert held == rig.accepts("HQ", inclination, length)


def test_a_run_whose_rigs_cannot_be_read_says_so(tmp_path):
    """An equipment file that no longer holds the bytes the run read gives no rigs, rather than
    the view guessing them; a run naming no equipment declares none."""

    designed = with_rigs(drill_run(tmp_path / "designed", WEST, NORTH, epsg=EPSG))
    (tmp_path / "designed" / "config" / "equipment" / "rigs.json").write_text(
        '{"rigs": []}', encoding="utf-8"
    )
    (rules,) = collar_rules([designed])
    assert rules["rigs"] is None
    assert rules["rigs_note"] == "rigs.json on this machine is not the file the run read"
    (bare,) = collar_rules([drill_run(tmp_path / "bare", WEST, NORTH, epsg=EPSG)])
    assert bare["rigs"] is None
    assert bare["rigs_note"] == "the run names no equipment file"
    assert bare["maximum_terrain_slope_deg"] == 15.0


def test_the_view_binds_the_equipment_file_each_drill_runs_rigs_are_read_from(tmp_path):
    """The view's run binds the file its rigs are read from, where it is the one the run read,
    and no terrain of the run, which it no longer reads."""

    from mining_pipeline.engine.workflows.adapters.interpretation_scene import OPERATION

    designed = drill_run(tmp_path / "designed", WEST, NORTH, epsg=EPSG)
    operation: Any = SimpleNamespace(
        paths=lambda key: [designed] if key == "drill_runs" else [],
        path=lambda key, optional=False: None,
    )
    assert OPERATION.extra_inputs is not None
    assert list(OPERATION.extra_inputs(operation)) == []
    with_rigs(designed)
    assert list(OPERATION.extra_inputs(operation)) == [
        ("drill_runs equipment", tmp_path / "designed" / "config" / "equipment" / "rigs.json")
    ]
