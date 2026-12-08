"""A drill programme's collar ground as the licence's 3-D view lists it: the vehicle reach its run
wrote and the collar slope its search read, over the ground its collars were searched in."""

import base64
import io
import math
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from PIL import Image
from rasterio.transform import from_origin

from mining_pipeline.products.scene_sites import (
    REACH_COLOURS,
    REACH_NAME,
    SLOPE_COLOURS,
    SLOPE_NAME,
    collar_rules,
    site_drapes,
    slope_classes,
    surface_paths,
)
from mining_pipeline.products.scene_values import read_value_grid
from tests.helpers.proposed import RIGS, drill_run, with_collar_ground, with_rigs
from tests.helpers.rasters import write_raster

EPSG = 32649
WEST, NORTH = 500_000.0, 5_000_000.0
#: Level ground west of KINK, a slope of one in five (11.31 degrees) from it to STEEP, and one in
#: two (26.57 degrees) east of STEEP.
KINK = WEST + 500.0
STEEP = WEST + 600.0
GENTLE_DEG = math.degrees(math.atan(0.2))
RAMP_DEG = math.degrees(math.atan(0.5))
#: The analysis extent, off the reach grid's 25 m cells on every side; drawn over the reach
#: cells holding it: 40 columns from WEST and 41 rows from NORTH.
BOUNDS = (WEST + 10.0, NORTH - 1010.0, WEST + 990.0, NORTH - 10.0)
WINDOW = [WEST, NORTH - 1025.0, WEST + 1000.0, NORTH]


def _terrain(path: Path) -> Path:
    """Five-metre cells from a metre off the reach grid, so no baseline end falls between two
    cells: level at 1000 m west of KINK, rising one in five to STEEP and one in two east of it."""

    west, north = WEST - 101.0, NORTH + 101.0
    east = west + 2.5 + 5.0 * np.arange(300)
    row = (
        1000.0 + 0.2 * np.clip(east - KINK, 0.0, STEEP - KINK) + 0.5 * np.maximum(0.0, east - STEEP)
    )
    return write_raster(
        path,
        np.tile(row, (300, 1)).astype("float32"),
        crs=f"EPSG:{EPSG}",
        transform=from_origin(west, north, 5.0, 5.0),
        units="metre",
    )


def _run(tmp_path: Path) -> Path:
    """A run whose vehicle reaches the level ground and is stopped by the slope; the ground west
    of WEST, outside its analysis extent, is drivable but not reached."""

    east = WEST - 100.0 + 12.5 + 25.0 * np.arange(56)
    row = np.where(east < WEST, 4, np.where(east < KINK, 5, 3))
    designed = drill_run(tmp_path / "designed", WEST + 300.0, NORTH - 500.0, epsg=EPSG)
    return with_collar_ground(
        designed,
        _terrain(tmp_path / "dem.tif"),
        np.tile(row, (56, 1)).astype("uint8"),
        west=WEST - 100.0,
        north=NORTH + 100.0,
        bounds=BOUNDS,
    )


def _pixels(drape: dict) -> np.ndarray:
    data = base64.b64decode(drape["image"].split(",", 1)[1])
    return np.asarray(Image.open(io.BytesIO(data)).convert("RGBA"))


def test_a_programme_lists_its_vehicle_reach_and_collar_slope_over_its_extent_hidden(tmp_path):
    drapes, facts = site_drapes([_run(tmp_path)], epsg=EPSG)
    reach, slope = drapes
    assert [reach["name"], slope["name"]] == [REACH_NAME, SLOPE_NAME]
    for drape in drapes:
        # Under the run's heading, closed when the page opens, over the reach cells holding the
        # run's analysis extent and no wider: the view's ground is the union of its images.
        assert drape["group"] == "Drill programme (designed)" and drape["run_id"] == "designed"
        assert drape["visible_default"] is False
        assert drape["extent"] == WINDOW and drape["pixels"] == [40, 41]
    # The reach, cell for cell as the run wrote it, lists the classes within the extent alone:
    # the drivable ground no vehicle reaches lies west of it.
    assert reach["classes"] is True and reach["interpolation"] == "nearest"
    assert [item["label"] for item in reach["legend"]["classes"]] == [
        "No move to a neighbouring cell within the limits",
        "Reached from the open plain",
    ]
    pixels = _pixels(reach)
    for column, code in ((0, 5), (19, 5), (20, 3), (39, 3)):
        colour, opacity = REACH_COLOURS[code]
        expected = [int(colour[k : k + 2], 16) for k in (1, 3, 5)] + [round(255 * opacity)]
        assert pixels[:, column].tolist() == [expected] * 41
    # Its note gives the limits the run recorded.
    assert "25 m cells" in reach["legend"]["note"]
    assert "15° along its way and 10° across it" in reach["legend"]["note"]
    # The slope the search reads for a collar at each cell's centre, across the 25 m baseline
    # the search reads it over, carried cell for cell for the pointer to read: level west of
    # KINK, one in five to STEEP (the column whose baseline ends at STEEP reads a little more)
    # and one in two east of it.
    values = read_value_grid(slope["values"])
    assert values.shape == (41, 40) and slope["values"]["unit"] == "degrees"
    assert np.allclose(values[:, :19], 0.0)
    assert np.allclose(values[:, 20:23], GENTLE_DEG, atol=1e-4)
    assert 10.0 < values[0, 23] < 15.0
    assert np.allclose(values[:, 24:], RAMP_DEG, atol=1e-4)
    # Drawn cell for cell, no surface between the cells and no contours, in the run's three
    # classes: any vehicle way up to the 10-degree side slope, a collar and a vehicle climbing
    # along the slope up to the 15-degree limits, neither beyond.
    assert slope["classes"] is True and slope["interpolation"] == "nearest"
    assert "value_drape" not in slope
    assert [item["label"] for item in slope["legend"]["classes"]] == [
        "Up to 10° · any vehicle way; a collar may stand",
        "10–15° · a collar may stand; a vehicle may climb along it but not cross it",
        "Over 15° · too steep for a collar or a vehicle",
    ]
    pixels = _pixels(slope)
    for columns, (colour, opacity) in (
        (range(20), SLOPE_COLOURS[0]),
        (range(20, 24), SLOPE_COLOURS[1]),
        (range(24, 40), SLOPE_COLOURS[-1]),
    ):
        expected = [int(colour[k : k + 2], 16) for k in (1, 3, 5)] + [round(255 * opacity)]
        for column in columns:
            assert pixels[:, column].tolist() == [expected] * 41, column
    note = slope["legend"]["note"]
    assert (
        "no steeper than 15°, and a vehicle drives between cells no steeper than 15° along" in note
    )
    assert "10° across it" in note and "The pointer reads a cell's slope." in note
    (record,) = facts
    assert record["drawn"] == [REACH_NAME, SLOPE_NAME] and record["extent"] == WINDOW
    assert record["reach"]["classes"] == {
        "no move to a neighbouring cell within the limits": 20 * 41,
        "reached from the open plain": 20 * 41,
    }
    assert record["slope"]["function"] == "planning.collar_slopes"
    assert record["slope"]["steeper_than_limit"] == 16 * 41
    assert list(record["slope"]["classes"].values()) == [20 * 41, 4 * 41, 16 * 41]


def test_the_collar_slope_is_read_on_a_declared_site_terrain_where_it_covers(tmp_path):
    import json

    designed = _run(tmp_path)
    # A finer, level survey over part of the slope, which the search reads a collar's slope on
    # where the whole baseline lies on it.
    site = write_raster(
        tmp_path / "dtm.tif",
        np.full((400, 200), 1050.0, dtype="float32"),
        crs=f"EPSG:{EPSG}",
        transform=from_origin(WEST + 700.0, NORTH + 50.0, 1.0, 1.0),
        units="metre",
    )
    spec_path = designed / "Operation_Native_Spec.json"
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    spec["designs"] = {"search": {"site_terrain": {
        "path": str(site), "vertical_datum": "EGM2008", "vertical_offset_m": 0.0,
        "basis": "test: a drone DTM",
    }}}  # fmt: skip
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    assert surface_paths(designed) == [tmp_path / "dem.tif", site]
    (_reach, slope), (record,) = site_drapes([designed], epsg=EPSG)
    values = read_value_grid(slope["values"])
    # The cells whose every baseline end lies on the survey (centres 712.5 to 862.5 m east in
    # its first 13 rows; an end on its east or south edge lies beyond it) are level, and the
    # rest of the slope keeps the extent terrain's.
    level = np.zeros(values.shape, bool)
    level[:13, 28:35] = True
    assert np.allclose(values[level], 0.0)
    assert np.allclose(values[:, 24:][~level[:, 24:]], RAMP_DEG, atol=1e-4)
    assert record["slope"]["site_terrain"] == "dtm.tif"


def test_a_run_in_another_crs_is_refused_and_a_run_naming_no_terrain_draws_nothing(tmp_path):
    with pytest.raises(ValueError, match="EPSG:32649, the view in 32650"):
        site_drapes([_run(tmp_path)], epsg=32650)
    bare = drill_run(tmp_path / "bare", WEST, NORTH, epsg=EPSG)
    assert site_drapes([bare], epsg=EPSG) == (
        [],
        [{"run": "bare", "drawn": [], "note": "the run names no terrain"}],
    )


def test_a_runs_collar_rules_are_its_layers_its_limit_and_the_rigs_it_read(tmp_path):
    """What the view's hole sketch reads a sketched hole by: the run's two layers, its slope
    limit, the reach layer's label of a reached cell, and the rigs of the equipment file the
    run read, each with the bounds Rig.accepts holds a hole to at the run's core size."""

    from mining_pipeline.core.drilling.contracts import Rig

    designed = with_rigs(_run(tmp_path))
    (rules,) = collar_rules([designed])
    assert rules == {
        "run_id": "designed",
        "slope_layer": SLOPE_NAME,
        "reach_layer": REACH_NAME,
        "maximum_terrain_slope_deg": 15.0,
        "reached": "Reached from the open plain",
        "core_size": "HQ",
        "rigs": [
            {"name": "C1300", "minimum_inclination_deg": 60.0, "maximum_inclination_deg": 90.0,
             "depth_limit_m": 800.0},
            {"name": "C1800G", "minimum_inclination_deg": 60.0, "maximum_inclination_deg": 90.0,
             "depth_limit_m": 1300.0},
        ],
    }  # fmt: skip
    (reach, slope), _ = site_drapes([designed], epsg=EPSG)
    assert (reach["name"], slope["name"]) == (rules["reach_layer"], rules["slope_layer"])
    assert rules["reached"] in [item["label"] for item in reach["legend"]["classes"]]
    for bounds, rig in zip(rules["rigs"], [Rig(**item) for item in RIGS], strict=True):
        for inclination in (45.0, 59.99, 60.0, 75.0, 90.0):
            for length in (100.0, 800.0, 800.01, 1300.0, 1300.01):
                held = (
                    bounds["minimum_inclination_deg"] <= inclination
                    <= bounds["maximum_inclination_deg"]
                    and 0 < length <= bounds["depth_limit_m"]
                )  # fmt: skip
                assert held == rig.accepts("HQ", inclination, length)


def test_a_run_whose_rigs_or_reach_cannot_be_read_says_so(tmp_path):
    """An equipment file that no longer holds the bytes the run read gives no rigs, and a
    run that wrote no reach gives no reach layer, rather than the view guessing either."""

    designed = with_rigs(_run(tmp_path))
    (tmp_path / "designed" / "config" / "equipment" / "rigs.json").write_text(
        '{"rigs": []}', encoding="utf-8"
    )
    (designed / "06_designs" / "Reachable_Ground.tif").unlink()
    (rules,) = collar_rules([designed])
    assert rules["rigs"] is None
    assert rules["rigs_note"] == "rigs.json on this machine is not the file the run read"
    assert (rules["slope_layer"], rules["reach_layer"]) == (SLOPE_NAME, None)
    # A run naming no terrain or equipment draws neither layer and declares no rigs; its
    # limit is its search's.
    (bare,) = collar_rules([drill_run(tmp_path / "bare", WEST, NORTH, epsg=EPSG)])
    assert (bare["slope_layer"], bare["reach_layer"], bare["rigs"]) == (None, None, None)
    assert bare["rigs_note"] == "the run names no equipment file"
    assert bare["maximum_terrain_slope_deg"] == 15.0


def test_the_view_binds_the_terrain_each_drill_runs_collar_slope_is_read_on(tmp_path):
    from mining_pipeline.engine.workflows.adapters.interpretation_scene import OPERATION

    designed = _run(tmp_path)
    operation: Any = SimpleNamespace(
        paths=lambda key: [designed] if key == "drill_runs" else [],
        path=lambda key, optional=False: None,
    )
    assert OPERATION.extra_inputs is not None
    assert list(OPERATION.extra_inputs(operation)) == [("drill_runs terrain", tmp_path / "dem.tif")]
    # and the equipment file its rigs are read from, where it is the one the run read.
    with_rigs(designed)
    assert list(OPERATION.extra_inputs(operation))[1:] == [
        ("drill_runs equipment", tmp_path / "designed" / "config" / "equipment" / "rigs.json")
    ]


@pytest.mark.parametrize(
    ("limits", "labels"),
    [
        # A collar limit below the vehicle's: the ground between them is a vehicle's, not a
        # collar's.
        (
            (12.0, 15.0, 10.0),
            [
                "Up to 10° · any vehicle way; a collar may stand",
                "10–12° · a collar may stand; a vehicle may climb along it but not cross it",
                "12–15° · a vehicle may climb along it but not cross it; too steep for a collar",
                "Over 15° · too steep for a collar or a vehicle",
            ],
        ),
        # A run that recorded no vehicle limits has the collar's alone.
        (
            (17.5, None, None),
            ["Up to 17.5° · a collar may stand", "Over 17.5° · too steep for a collar"],
        ),
    ],
)
def test_the_slope_classes_follow_the_limits_each_run_recorded(limits, labels):
    classes = slope_classes(*limits)
    assert [item["label"] for item in classes] == labels
    assert classes[0]["colour"] == SLOPE_COLOURS[0] and classes[-1]["colour"] == SLOPE_COLOURS[-1]
    assert classes[-1]["top"] == math.inf
