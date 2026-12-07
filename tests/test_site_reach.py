"""Where a vehicle can drive to a collar or a trench from the open plain
(``designs.search.reachability``, ``core.drilling.site_reach``), on synthetic terrain."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
import rasterio
from shapely.geometry import LineString, box

from mining_pipeline.core.drilling.collar_sites import (
    SITE_COLUMNS,
    SITES_FILE,
    Sites,
    declared_sites,
    site_paths,
    site_words,
)
from mining_pipeline.core.drilling.contracts import TrajectorySearch
from mining_pipeline.core.drilling.site_reach import (
    REACH_FIELDS,
    REACH_FILES,
    ReachRule,
    build_reach,
    reach_words,
    read_reachability,
)
from mining_pipeline.core.drilling.trench_design import TRENCH_COLUMNS
from tests.helpers.rasters import write_raster
from tests.test_collar_sites import EPSG, RIGS, _chain, _read, _region, _search_region, _vector
from tests.test_hole_tiers import GROUND, SPEC, _model

LICENCE = box(0, 0, 1000, 1000)
MARGIN = 500.0
RULE = ReachRule(travel_grade_deg=15.0, side_slope_deg=10.0, entry_margin_m=MARGIN, wet_share=0.5)
#: A flat-topped hill over the middle of the licence, 60 m above the plain and ringed by cliffs.
TOP = 60.0


def _xy(x, y):
    return np.broadcast_arrays(np.asarray(x, float), np.asarray(y, float))


def _plateau(x, y):
    x, y = _xy(x, y)
    on = (x >= 300) & (x <= 700) & (y >= 300) & (y <= 700)
    return np.where(on, GROUND + TOP, GROUND)


def _ramped(degrees: float):
    """The plateau with a 200 m wide ramp down its east side to the plain at ``degrees``."""

    fall = math.tan(math.radians(degrees))

    def terrain(x, y):
        x, y = _xy(x, y)
        ramp = (x > 700) & (y >= 400) & (y <= 600)
        return np.where(ramp, np.maximum(GROUND, GROUND + TOP - (x - 700) * fall), _plateau(x, y))

    return terrain


def _at(reach, east: float, north: float) -> dict[str, Any]:
    (fields,) = reach.fields([east], [north])
    return fields


def _class_at(reach, east: float, north: float) -> int:
    row = int((reach.north - north) // reach.cell)
    col = int((east - reach.west) // reach.cell)
    return int(reach.classes[row, col])


def test_a_plateau_ringed_by_cliffs_is_cut_off_and_a_gentle_ramp_reaches_it():
    cliffs = build_reach(_plateau, rule=RULE, licence=LICENCE, epsg=EPSG)
    top = _at(cliffs, 500.0, 500.0)
    assert top["reachable"] is False and math.isnan(top["route_length_m"])
    assert _class_at(cliffs, 500.0, 500.0) == 4
    # The plain at the cliff's foot is reached; only the top is cut off.
    assert _at(cliffs, 710.0, 500.0)["reachable"] is True
    plain = _at(cliffs, 110.0, 500.0)
    # The route is measured from the reached ground outside the licence, 125 m west of the cell.
    assert plain["reachable"] is True and plain["route_length_m"] == pytest.approx(125.0, abs=1)
    summary = cliffs.summary
    assert summary["entry_margin_reached_m"] == MARGIN
    assert summary["cells_in_licence"]["drivable, not reached from the open plain"] > 0
    assert 0 < summary["share_of_licence_reached"] < 1
    ramp = build_reach(_ramped(8.0), rule=RULE, licence=LICENCE, epsg=EPSG)
    top = _at(ramp, 500.0, 500.0)
    # Down the ramp and east to the licence's edge, 1,000 m east.
    assert top["reachable"] is True and 500 < top["route_length_m"] < 520
    steep = build_reach(_ramped(20.0), rule=RULE, licence=LICENCE, epsg=EPSG)
    assert _at(steep, 500.0, 500.0)["reachable"] is False


def test_a_vehicle_climbs_straight_up_a_slope_it_cannot_drive_across(tmp_path):
    # Ground rising north at 14.5 degrees everywhere, and walls of no-go areas leaving only a
    # band from the western edge of the ground read: going east along it means driving across
    # the slope.
    def slope(x, y):
        x, y = _xy(x, y)
        return GROUND + y * math.tan(math.radians(14.5)) + 0.0 * x

    walls = box(-600, -600, 1600, 1600).difference(box(-600, 400, 1000, 600))
    _vector(tmp_path / "walls.gpkg", [walls])
    access = _read(tmp_path, {"no_go": {"path": "walls.gpkg"}, "basis": "test"})
    across = build_reach(slope, rule=RULE, licence=LICENCE, access=access, epsg=EPSG)
    assert _at(across, -480.0, 500.0)["reachable"] is True
    assert _at(across, 900.0, 500.0)["reachable"] is False
    assert _class_at(across, 900.0, 900.0) == 2
    wide = ReachRule(
        travel_grade_deg=15.0, side_slope_deg=20.0, entry_margin_m=MARGIN, wet_share=0.5
    )
    sideways = build_reach(slope, rule=wide, licence=LICENCE, access=access, epsg=EPSG)
    assert _at(sideways, 900.0, 500.0)["reachable"] is True


def _lake(tmp_path: Path) -> Path:
    """A Sentinel-2 water mask (10 m pixels: 1 water, 0 dry, NaN unread) with a lake across the
    ramp's lower half and a stream one pixel wide across the plain south of the plateau."""

    from rasterio.transform import from_origin

    values = np.zeros((200, 200), dtype="float32")
    east = np.arange(200) * 10.0 - 495.0
    north = 1495.0 - np.arange(200) * 10.0
    x, y = np.meshgrid(east, north)
    values[(x > 800) & (x < 1200) & (y > 380) & (y < 620)] = 1.0
    values[(np.abs(y - 155.0) < 5.0)] = 1.0
    values[:5, :5] = np.nan
    folder = tmp_path / "S2_L2A_20260914"
    folder.mkdir()
    return write_raster(
        folder / "WaterMask.tif",
        values,
        crs=f"EPSG:{EPSG}",
        transform=from_origin(-500.0, 1500.0, 10.0, 10.0),
        nodata=float("nan"),
    )


def _block(**changes) -> dict[str, Any]:
    block: dict[str, Any] = {
        "travel_grade_deg": 15.0,
        "side_slope_deg": 10.0,
        "entry_margin_m": MARGIN,
        "wet_share": 0.5,
        "water": {"masks": ["S2_*/WaterMask.tif"], "basis": "test: a lake mapped in September"},
    }
    block.update(changes)
    return block


def test_a_lake_blocks_the_route_and_a_declared_track_across_it_opens_it(tmp_path):
    mask = _lake(tmp_path)
    rule = read_reachability(_block(), resolve=lambda value: tmp_path / value)
    assert rule is not None and rule.masks == (mask,)
    lake = build_reach(_ramped(8.0), rule=rule, licence=LICENCE, epsg=EPSG)
    assert _at(lake, 500.0, 500.0)["reachable"] is False
    assert _class_at(lake, 1000.0, 500.0) == 1
    # A stream narrower than half a cell does not block the plain south of the plateau.
    assert _at(lake, 500.0, 150.0)["reachable"] is True
    (water,) = lake.summary["water"]
    assert water["cells_wet"] > 0 and water["cells_read"] < 80 * 80
    _vector(tmp_path / "track.gpkg", [LineString([(1300, 500), (750, 500)])])
    access = _read(tmp_path, {"tracks": {"path": "track.gpkg", "max_distance_m": 5000.0},
                              "basis": "test"})  # fmt: skip
    tracked = build_reach(_ramped(8.0), rule=rule, licence=LICENCE, access=access, epsg=EPSG)
    top = _at(tracked, 500.0, 500.0)
    assert top["reachable"] is True and top["route_length_m"] < 300.0
    assert tracked.summary["track_cells"] > 0


def test_the_hole_search_refuses_collars_no_vehicle_can_reach_and_counts_them():
    model = _model()
    reach = build_reach(_plateau, rule=RULE, licence=LICENCE, epsg=EPSG)
    free, free_counts = _search_region(model, terrain=_plateau)
    held, counts = _search_region(model, terrain=_plateau, reach=reach)

    def on_top(table):
        east, north = table.easting, table.northing
        return (east > 300) & (east < 700) & (north > 300) & (north < 700)

    assert on_top(free).any() and len(held) and not on_top(held).any()
    assert held.reachable.all() and (held.route_length_m > 0).all()
    removed = ("outside_boundary", "off_terrain", "too_steep", "unreachable")
    assert counts["sites"] == sum(counts[key] for key in removed) + counts["kept"]
    assert (
        counts["unreachable"] > 0 and free_counts["kept"] == counts["kept"] + counts["unreachable"]
    )
    assert not set(REACH_FIELDS) & set(free.columns)


def test_a_declared_hole_on_the_cut_off_plateau_is_scored_where_it_is_declared_and_flagged(
    tmp_path,
):
    from mining_pipeline.engine.workflows.drill_targeting import Context, declared_designs

    model = _model()
    reach = build_reach(_plateau, rule=RULE, licence=LICENCE, epsg=EPSG)
    region = _region(model)
    search = TrajectorySearch.declared(SPEC["designs"]["search"])
    depth = GROUND - model.centres()[:, 2]
    hole = {"hole_id": "TOP-1", "easting": 500.0, "northing": 500.0, "azimuth_deg": 0.0,
            "dip_deg": -70.0, "length_m": 400.0, "region_id": region["region_id"]}  # fmt: skip
    ctx = Context(spec={"seed": 7}, spec_dir=tmp_path, output=tmp_path,
                  rng=np.random.default_rng(0), terrain=_plateau)  # fmt: skip
    table, _ = declared_designs(
        ctx, [hole], {region["region_id"]: region}, model, None, eligible=depth >= 30.0,
        boundary=LICENCE, rigs=RIGS, search=search, channel=search.declared_channel(),
        sites=Sites(terrain=_plateau, reach=reach), out=tmp_path,
    )  # fmt: skip
    assert len(table) == 1
    row: dict[str, Any] = {str(key): value for key, value in table.iloc[0].items()}
    assert (row["easting"], row["northing"]) == (500.0, 500.0)
    assert row["status"] == "evaluated" and not row["reachable"]
    assert math.isnan(row["route_length_m"])
    assert site_words(row) == "no vehicle route from the open plain"
    assert any("designs.search.reachability" in note and "TOP-1" in note for note in ctx.notes)


def _trenches(reach):
    from mining_pipeline.core.drilling.trench_design import design_trenches
    from mining_pipeline.core.drilling.trench_grounds import TrenchLayer
    from tests.test_trench_design import STRIP, _flat, _grounds, _search, _target
    from tests.test_trench_design import _model as strip_model

    model, depth = strip_model(_target(STRIP))
    search = _search()
    layer = TrenchLayer.build(model, depth, search.reach_m)
    return design_trenches(
        layer, _grounds(model, depth, layer), terrain=_flat, boundary=box(0, 0, 600, 600),
        search=search, dilation_cells=0, information_samples=256, reach=reach,
    )  # fmt: skip


def test_a_trench_is_reachable_where_one_point_of_its_dug_stretch_is(tmp_path):
    from tests.test_trench_design import _flat

    cut_off = build_reach(_plateau, rule=RULE, licence=LICENCE, epsg=EPSG)
    assert cut_off.line_refusal(LineString([(400, 500), (600, 500)])) == "unreachable"
    over_the_edge = LineString([(500, 500), (900, 500)])
    assert cut_off.line_refusal(over_the_edge) is None
    assert cut_off.line_fields(over_the_edge)["reachable"] is True
    # The trench strip (200-350 m east, 250-275 m north) inside a fenced compound of no-go
    # areas, and the same compound with a gate in its western side.
    fence = box(100, 150, 500, 400).difference(box(125, 175, 475, 375))
    gate = fence.difference(box(90, 250, 130, 300))
    licence = box(0, 0, 600, 600)
    for name, ring in (("fence", fence), ("gate", gate)):
        _vector(tmp_path / f"{name}.gpkg", [ring])
    fenced = _read(tmp_path, {"no_go": {"path": "fence.gpkg"}, "basis": "test"})
    gated = _read(tmp_path, {"no_go": {"path": "gate.gpkg"}, "basis": "test"})
    shut = build_reach(_flat, rule=RULE, licence=licence, access=fenced, epsg=EPSG)
    table, (record,) = _trenches(shut)
    assert table.empty and record["unreachable"] > 0 and record["feasible"] == 0
    assert "no vehicle can drive to any point of its dug stretch" in record["reason"]
    open_ = build_reach(_flat, rule=RULE, licence=licence, access=gated, epsg=EPSG)
    table, (record,) = _trenches(open_)
    assert len(table) and list(table.columns) == [*TRENCH_COLUMNS, *REACH_FIELDS]
    assert table.reachable.all() and (table.route_length_m > 0).all()
    assert record["status"] == "trenched" and record["unreachable"] == 0


def test_the_run_counts_what_the_reach_removed_and_writes_its_grids(tmp_path):
    model = _model((1.0, 1.0, 1.0, 1.0, 2.0), second=12.0)
    spec = json.loads(json.dumps(SPEC))
    spec["designs"]["trenches"] = {"trench_id_prefix": "TR", "basis": "test"}
    no_water = {key: value for key, value in _block().items() if key != "water"}
    spec["designs"]["search"]["reachability"] = no_water
    out, notes = _chain(tmp_path / "run", spec, model, terrain=_plateau)
    sites = pd.read_csv(out / SITES_FILE)
    assert list(sites.columns) == list(SITE_COLUMNS) and sites.unreachable.sum() > 0
    removed = ["outside_boundary", "off_terrain", "too_steep", "unreachable"]
    assert (sites.sites == sites[removed].sum(axis=1) + sites.kept).all()
    for name in ("Drill_Programme.csv", "Design_Options.csv"):
        table = pd.read_csv(out / name)
        assert table.reachable.all() and (table.route_length_m > 0).all(), name
    summary = json.loads((out / "Designs_Summary.json").read_text(encoding="utf-8"))
    record = summary["collar_sites"]["reachability"]
    assert record["files"] == list(REACH_FILES) and record["water_masks"] == []
    assert summary["collar_sites"]["totals"]["unreachable"] == int(sites.unreachable.sum())
    assert "15 degrees along its way and 10 degrees across it" in summary["collar_sites"]["rules"]
    with rasterio.open(out / REACH_FILES[0]) as classes:
        row, col = classes.index(500.0, 500.0)
        assert classes.read(1)[row, col] == 4 and classes.crs.to_epsg() == EPSG
    with rasterio.open(out / REACH_FILES[1]) as route:
        values = route.read(1, masked=True)
        row, col = route.index(500.0, 500.0)
        assert values.mask[row, col] and float(values.max()) > 0
    grounds = pd.read_csv(out / "Trench_Grounds.csv")
    assert "unreachable" in grounds.columns
    assert any("where no vehicle can drive from the open plain" in note for note in notes)


def test_the_standard_turns_the_reach_on_and_a_specification_can_turn_it_off(tmp_path):
    from mining_pipeline.core.processing_standard import standard_specification

    laid = standard_specification("drilling.calculate", {"designs": {"search": {}}})
    rule = read_reachability(laid["designs"]["search"]["reachability"], resolve=Path)
    assert rule is not None and rule.masks == ()
    bases = rule.record()["basis"]
    assert all(bases[key].startswith("Judgement") for key in bases)
    assert rule.words().endswith("15 degrees along its way and 10 degrees across it")
    off = {"designs": {"search": {"reachability": None}},
           "standard_exceptions": {"designs.search.reachability": "test: tracks reach every site"}}  # fmt: skip
    laid = standard_specification("drilling.calculate", off)
    assert laid["designs"]["search"]["reachability"] is None
    with pytest.raises(ValueError, match="standard_exceptions"):
        standard_specification(
            "drilling.calculate", {"designs": {"search": {"reachability": None}}}
        )
    spec = {"epsg": EPSG, "boundary": "boundary.gpkg", **laid}
    sites = declared_sites(spec, resolve=lambda v: tmp_path / v, base=_plateau, extent=LICENCE)
    assert sites.reach is None and not sites.declared


@pytest.mark.parametrize(
    ("changes", "refusal"),
    [
        ({"speed_kmh": 10}, "unknown keys"),
        ({"travel_grade_deg": 0.0}, "must lie in"),
        ({"side_slope_deg": 75.0}, "must lie in"),
        ({"wet_share": "half"}, "finite number"),
        ({"water": {"masks": ["S2_*/WaterMask.tif"]}}, "needs a basis"),
        ({"water": {"masks": ["S2_*/NDWI.tif"], "basis": "b"}}, "nothing matches"),
        ({"water": {"masks": ["S2_*/*.tif"], "basis": "b"}}, "only the Sentinel-2"),
    ],
)
def test_a_reachability_that_cannot_be_read_is_refused_naming_the_problem(
    tmp_path, changes, refusal
):
    _lake(tmp_path)
    write_raster(tmp_path / "S2_L2A_20260914" / "NDVI.tif", np.zeros((2, 2), "float32"),
                 crs=f"EPSG:{EPSG}", transform=rasterio.transform.from_origin(0, 2, 1, 1))  # fmt: skip
    with pytest.raises((ValueError, FileNotFoundError), match=refusal):
        read_reachability(_block(**changes), resolve=lambda value: tmp_path / value)


def test_the_water_masks_are_bound_with_the_run_and_a_variant_cannot_move_them(tmp_path):
    from mining_pipeline.engine.workflows.drill_targeting import variant_rebuilds

    mask = _lake(tmp_path)
    spec = {"epsg": EPSG, "designs": {"search": {"reachability": _block()}}}
    assert site_paths(spec, lambda value: tmp_path / value) == [mask]
    with pytest.raises(ValueError, match="cannot override"):
        variant_rebuilds({"designs.search.reachability.travel_grade_deg": 20.0})


def test_the_methods_state_the_reach_with_its_bases(tmp_path):
    from mining_pipeline.products.drill_package_outputs import site_methods

    _lake(tmp_path)
    rule = read_reachability(_block(), resolve=lambda value: tmp_path / value)
    assert rule is not None
    record = build_reach(_plateau, rule=rule, licence=LICENCE, epsg=EPSG).record()
    (collar,) = site_methods({"reachability": record}, trench=False)
    assert collar.startswith(
        "Vehicle reach (designs.search.reachability): every searched collar is reachable by a "
        "vehicle from the open plain beyond the licence or a declared track, over ground no "
        "steeper than 15 degrees along its way and 10 degrees across it, never through ground "
        "at least 50% open water or wet in the declared Sentinel-2 water masks. The ground is "
        "read in 25 m cells"
    )
    assert "500 m or more beyond the licence" in collar
    assert collar.endswith("Water masks: test: a lake mapped in September")
    assert collar == "Vehicle reach (designs.search.reachability): every searched collar is " + (
        reach_words(record)
    )
    (trench,) = site_methods({"reachability": record}, trench=True)
    assert trench.startswith(
        "Vehicle reach (designs.search.reachability): every trench's dug stretch is, at one "
        "point at least, reachable by a vehicle"
    )


def test_the_reach_reads_a_raster_terrain_between_its_cell_centres(tmp_path):
    from rasterio.transform import from_origin

    from mining_pipeline.core.terrain.terrain_sampling import (
        InsetTerrain,
        RasterTerrain,
        SceneRasterTerrain,
        read_bilinear,
    )

    # A plane rising east at 13.5 degrees in 30 m cells. Read cell by cell at 25 m, a move rises
    # nothing or a whole cell's 7.2 m, 16 degrees over 25 m, steeper than the limit.
    east = -600.0 + (np.arange(110) + 0.5) * 30.0
    rise = (east + 600.0) * math.tan(math.radians(13.5))
    path = write_raster(tmp_path / "plane.tif", np.tile(GROUND + rise, (110, 1)).astype("float32"),
                        crs=f"EPSG:{EPSG}", transform=from_origin(-600.0, 1700.0, 30.0, 30.0))  # fmt: skip
    nearest = SceneRasterTerrain(path, epsg=EPSG, fallback=float("nan"))
    plane = build_reach(nearest, rule=RULE, licence=LICENCE, epsg=EPSG)
    assert plane.summary["share_of_licence_reached"] == 1.0

    def stepped(x, y):
        return nearest(x, y)

    steps = build_reach(stepped, rule=RULE, licence=LICENCE, epsg=EPSG)
    assert steps.summary["share_of_licence_reached"] < 1.0
    inset = RasterTerrain(path, epsg=EPSG, fallback=float("nan"))
    twin = read_bilinear(InsetTerrain(inset, nearest))
    assert twin.inset.bilinear and twin.base.native.bilinear and not nearest.native.bilinear
    assert read_bilinear(_plateau) is _plateau
