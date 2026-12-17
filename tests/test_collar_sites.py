"""Where a proposed collar or trench may stand (``core.drilling.collar_sites``): the declared
access (no-go areas, and the farthest a collar may stand from a track) and a finer declared site
terrain the collars and trenches stand on where it covers, both off unless a specification
declares them (the owner's request of 2 December 2026)."""

from __future__ import annotations

import json
import math
import warnings
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from rasterio.transform import from_origin
from shapely.geometry import LineString, Point, box

from mining_pipeline.core.drilling.collar_sites import (
    ACCESS_FIELDS,
    MEETS,
    SITE_COLUMNS,
    SITE_FIELDS,
    SITE_FLAG,
    SITES_FILE,
    Sites,
    declared_sites,
    extent_vertical_datum,
    read_access,
    read_site_terrain,
    site_paths,
    site_words,
)
from mining_pipeline.core.drilling.contracts import Rig, TrajectorySearch
from mining_pipeline.core.drilling.planning import (
    collar_slopes,
    declared_design,
    search_region,
    slopes_on_inset,
    trajectories_below_terrain,
)
from mining_pipeline.core.drilling.trajectories import directions
from mining_pipeline.core.drilling.trench_design import ACCESS_REFUSALS, TRENCH_COLUMNS
from mining_pipeline.core.interpretation.target_model import target_regions
from tests.helpers.rasters import write_raster
from tests.test_hole_tiers import GRID, GROUND, SPEC, _model, _terrain

EPSG = 32649
RIGS = [Rig("C1300", {"HQ": 800}, 1200)]
#: South of the target region, where its best collars stand without an access.
NO_GO = box(450, 300, 600, 420)
#: A track running east-west farther south, and how far from it a collar may stand: the best
#: collars without an access stand up to 263 m from it.
TRACK = LineString([(0, 150), (1000, 150)])
REACH = 200.0


def _vector(path: Path, geometries, *, crs: str | None = f"EPSG:{EPSG}", layer=None) -> Path:
    frame = gpd.GeoDataFrame(geometry=list(geometries), crs=crs)  # ty: ignore[no-matching-overload]
    frame.to_file(path, layer=layer)
    return path


def _access(tmp_path: Path, **changes) -> dict[str, Any]:
    _vector(tmp_path / "no_go.gpkg", [NO_GO], layer="camps")
    _vector(tmp_path / "tracks.gpkg", [TRACK])
    block: dict[str, Any] = {
        "no_go": [{"path": "no_go.gpkg", "layer": "camps", "name": "winter camps"}],
        "tracks": {"path": "tracks.gpkg", "max_distance_m": REACH},
        "basis": "test: camps and tracks drawn from the field team's map",
    }
    block.update(changes)
    return block


def _read(tmp_path: Path, block):
    return read_access(block, epsg=EPSG, resolve=lambda value: tmp_path / value)


def _raster(path: Path, values, *, west=0.0, north=1000.0, cell=10.0, units="metre",
            crs: str | None = f"EPSG:{EPSG}") -> Path:  # fmt: skip
    return write_raster(
        path,
        np.asarray(values, dtype="float32"),
        crs=crs,
        transform=from_origin(west, north, cell, cell),
        units=units,
    )


def _site_terrain(tmp_path: Path, values, **changes) -> dict[str, Any]:
    _raster(tmp_path / "dtm.tif", values, **changes.pop("raster", {}))
    block = {"path": "dtm.tif", "vertical_datum": "EGM2008", "basis": "test: a drone DTM"}
    block.update(changes)
    return block


def _inset(tmp_path: Path, block, *, base=_terrain, extent_datum="EGM2008"):
    return read_site_terrain(
        block,
        epsg=EPSG,
        resolve=lambda value: tmp_path / value,
        base=base,
        extent_datum=extent_datum,
    )


@pytest.fixture(scope="module")
def model():
    return _model()


def _region(model) -> dict[str, Any]:
    regions, _ = target_regions(model, persistence_threshold=0.5, minimum_cells=4)
    return dict(regions[0])


def _search_region(model, *, terrain=_terrain, access=None, reach=None):
    region = _region(model)
    depth = GROUND - model.centres()[:, 2]
    designs, _ = search_region(
        model,
        region,
        eligible=depth >= 30.0,
        terrain=terrain,
        boundary=box(0, 0, 1000, 1000),
        rigs=RIGS,
        search=TrajectorySearch.declared(SPEC["designs"]["search"]),
        seed=(7, 71),
        access=access,
        reach=reach,
    )
    return designs, region["collar_sites"]


def _steep_east(x, y):
    """Flat at the grid's ground, rising at 31 degrees east of 750 m."""

    x = np.asarray(x, float)
    return np.where(x > 750.0, GROUND + 0.6 * (x - 750.0), GROUND) + 0.0 * np.asarray(y, float)


def test_the_access_keeps_collars_out_of_no_go_areas_and_near_a_track_and_counts_each_rule(
    tmp_path, model
):
    access = _read(tmp_path, _access(tmp_path))
    free, free_counts = _search_region(model, terrain=_steep_east)
    held, counts = _search_region(model, terrain=_steep_east, access=access)
    # Without the access some designs stand in the camps or far from the track.
    collars = [Point(e, n) for e, n in free[["easting", "northing"]].to_numpy()]
    assert any(NO_GO.intersects(p) or TRACK.distance(p) > REACH for p in collars)
    assert len(held)
    for east, north in held[["easting", "northing"]].to_numpy():
        assert not NO_GO.intersects(Point(east, north))
        assert TRACK.distance(Point(east, north)) <= REACH
    assert set(held.access_status) == {MEETS}
    assert (held.track_distance_m <= REACH).all()
    # Each rule is counted on what the rules before it left, so the counts add up to the sites.
    removed = ("outside_boundary", "off_terrain", "too_steep", "in_no_go", "beyond_track")
    assert counts["sites"] == sum(counts[key] for key in removed) + counts["kept"]
    assert counts["too_steep"] > 0 and counts["in_no_go"] > 0 and counts["beyond_track"] > 0
    assert counts["too_steep"] == free_counts["too_steep"]
    assert free_counts["kept"] == counts["kept"] + counts["in_no_go"] + counts["beyond_track"]
    assert "in_no_go" not in free_counts and not set(ACCESS_FIELDS) & set(free.columns)


def test_a_declared_hole_breaking_the_access_is_scored_where_it_is_declared_and_says_how(
    tmp_path, model
):
    from mining_pipeline.engine.workflows.drill_declared import DrillRegion, declared_designs
    from mining_pipeline.engine.workflows.drill_targeting import Context

    access = _read(tmp_path, _access(tmp_path))
    region = _region(model)
    search = TrajectorySearch.declared(SPEC["designs"]["search"])
    depth = GROUND - model.centres()[:, 2]
    hole = {"hole_id": "CAMP-1", "easting": 520.0, "northing": 400.0, "azimuth_deg": 0.0,
            "dip_deg": -70.0, "length_m": 400.0, "region_id": region["region_id"]}  # fmt: skip
    row, _ = declared_design(
        model, region, hole, eligible=depth >= 30.0, terrain=_terrain,
        boundary=box(0, 0, 1000, 1000), rigs=RIGS, search=search, seed=(7, 71), access=access,
    )  # fmt: skip
    assert (row["easting"], row["northing"]) == (520.0, 400.0)
    assert row["access_status"].startswith("inside no-go area winter camps")
    assert "250 m from the nearest track, beyond the 200 m declared" in row["access_status"]
    assert row["track_distance_m"] == pytest.approx(250.0)
    ctx = Context(spec={"seed": 7}, spec_dir=tmp_path, output=tmp_path,
                  rng=np.random.default_rng(0), terrain=_terrain)  # fmt: skip
    table, _ = declared_designs(
        ctx, [hole], {region["region_id"]: DrillRegion.target(region, depth >= 30.0, search)},
        model, None,
        boundary=box(0, 0, 1000, 1000), rigs=RIGS, search=search,
        channel=search.declared_channel(), sites=Sites(terrain=_terrain, access=access),
        out=tmp_path,
    )  # fmt: skip
    assert table.status.tolist() == ["evaluated"]
    assert any("CAMP-1 (inside no-go area winter camps" in note for note in ctx.notes)


def test_the_site_terrain_gives_collars_their_ground_and_slope_where_it_covers(tmp_path, model):
    # A drone DTM south of 750 m north, where the target's collars stand, 3 m above the global
    # model, with a slope rising 40 m between 600 and 680 m east (27 degrees) that the global
    # model does not hold.
    x = np.arange(100) * 10.0 + 5.0
    rise = np.clip((x - 600.0) / 80.0, 0.0, 1.0) * 40.0
    values = np.tile(GROUND + 3.0 + rise, (75, 1))
    found = _inset(tmp_path, _site_terrain(tmp_path, values, raster={"north": 750.0}))
    assert found is not None
    terrain, record = found
    assert record["vertical_offset_m"] == 0.0 and record["resolution_m"] == pytest.approx(10.0)
    assert terrain.resolution_m == pytest.approx(10.0)
    assert terrain(np.array([100.0, 100.0]), np.array([800.0, 200.0])).tolist() == [500.0, 503.0]
    # A site 5 m inside the DTM's edge stands on it but is sloped on the global model alone: a
    # baseline across the edge would read the 3 m step between the two as slope.
    edge = (np.array([300.0]), np.array([745.0]))
    assert terrain(*edge)[0] == 503.0
    assert collar_slopes(terrain, *edge)[0] == 0.0 and not slopes_on_inset(terrain, *edge)[0]
    assert collar_slopes(terrain, np.array([640.0]), np.array([300.0]))[0] > 15.0
    designs, counts = _search_region(model, terrain=terrain)
    plain, plain_counts = _search_region(model)
    assert counts["too_steep"] > plain_counts["too_steep"] == 0
    assert 0 < counts["kept_on_site_terrain"] < counts["kept"]
    on = designs[designs.collar_terrain == "site"]
    assert len(on) and np.allclose(on.rl_m, terrain(on.easting, on.northing))
    assert set(designs.collar_terrain) <= {"site", "extent"}
    sloped = designs[designs.slope_terrain == "site"]
    assert not ((sloped.easting > 612.5) & (sloped.easting < 667.5)).any()
    assert "collar_terrain" not in plain.columns
    # The path is checked against the finer ground: a flat hole from the top of the slope comes
    # out of the hillside, a steep one stays in it.
    top = np.array([[690.0, 300.0, float(terrain(np.array([690.0]), np.array([300.0]))[0])]])
    flat, steep = (
        trajectories_below_terrain(top, directions(270.0, dip), np.array([50.0]), terrain,
                                   step=2.5)[0]
        for dip in (10.0, 60.0)
    )  # fmt: skip
    assert not flat and steep


@pytest.mark.parametrize(
    ("changes", "refusal"),
    [
        ({"basis": ""}, "needs a basis"),
        ({"no_go": None, "tracks": None}, "declares neither"),
        ({"roads": []}, r"unknown keys \['roads'\]"),
        ({"tracks": {"path": "tracks.gpkg"}}, "needs max_distance_m"),
        ({"tracks": {"path": "tracks.gpkg", "max_distance_m": 0}}, "must be positive"),
        ({"tracks": {"path": "tracks.gpkg", "max_distance_m": "far"}}, "finite number"),
        ({"no_go": [{"path": "tracks.gpkg"}]}, "holds LineString features; a no-go area"),
        ({"tracks": {"path": "no_go.gpkg", "max_distance_m": 5}}, "holds Polygon features"),
        ({"no_go": [{"path": "missing.gpkg"}]}, "does not exist"),
        ({"no_go": [{"path": "bare.shp"}]}, "declares no CRS"),
    ],
)
def test_an_access_that_cannot_be_read_is_refused_naming_the_problem(tmp_path, changes, refusal):
    block = _access(tmp_path, **changes)
    with warnings.catch_warnings():
        # Written without a CRS on purpose, which GDAL warns of.
        warnings.simplefilter("ignore", UserWarning)
        _vector(tmp_path / "bare.shp", [NO_GO], crs=None)
    with pytest.raises((ValueError, FileNotFoundError), match=refusal):
        _read(tmp_path, block)


def test_a_site_terrain_must_state_its_crs_unit_and_datum(tmp_path):
    flat = np.full((10, 10), 500.0)
    with pytest.raises(ValueError, match="declares no coordinate reference system"):
        _inset(tmp_path, _site_terrain(tmp_path, flat, raster={"crs": None}))
    with pytest.raises(ValueError, match="elevation unit cannot be read"):
        _inset(tmp_path, _site_terrain(tmp_path, flat, raster={"units": None}))
    with pytest.raises(ValueError, match="unsupported elevation unit"):
        _inset(tmp_path, _site_terrain(tmp_path, flat, raster={"units": "furlong"}))
    with pytest.raises(ValueError, match="needs vertical_datum"):
        _inset(tmp_path, _site_terrain(tmp_path, flat, vertical_datum=""))
    with pytest.raises(ValueError, match="needs a basis"):
        _inset(tmp_path, _site_terrain(tmp_path, flat, basis=" "))
    ellipsoid = _site_terrain(tmp_path, flat, vertical_datum="WGS 84 ellipsoid")
    with pytest.raises(ValueError, match="on WGS 84 ellipsoid and the extent's terrain on EGM2008"):
        _inset(tmp_path, ellipsoid)
    with pytest.raises(ValueError, match="states no vertical datum"):
        _inset(tmp_path, _site_terrain(tmp_path, flat), extent_datum=None)
    # Shifted by a declared offset, it stands on the extent terrain's datum.
    found = _inset(tmp_path, dict(ellipsoid, vertical_offset_m=-35.5))
    assert found is not None
    terrain, record = found
    assert terrain(np.array([50.0]), np.array([950.0]))[0] == pytest.approx(464.5)
    assert record["vertical_offset_m"] == -35.5 and record["extent_vertical_datum"] == "EGM2008"
    # EPSG:3855 is EGM2008; a raster's own declaration must agree with the specification's.
    assert _inset(tmp_path, _site_terrain(tmp_path, flat, vertical_datum="EPSG:3855")) is not None
    (tmp_path / "dtm.tif.terrain-source.json").write_text(
        json.dumps({"vertical_datum": "EGM96"}), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="its own source declaration says EGM96"):
        _inset(tmp_path, _site_terrain(tmp_path, flat))


def test_the_extent_datum_is_its_terrain_s_declaration_or_the_specification_s_label(tmp_path):
    def resolve(value):
        return tmp_path / value

    spec: dict[str, Any] = {"terrain": "dem.tif", "vertical_datum": "EGM2008 (GEDTM30 v1.1)"}
    assert extent_vertical_datum(spec, resolve) == "EGM2008"
    (tmp_path / "dem.tif.terrain-source.json").write_text(
        json.dumps({"vertical_datum": "EGM96/EPSG:5773"}), encoding="utf-8"
    )
    assert extent_vertical_datum(spec, resolve) == "EGM96"
    assert extent_vertical_datum({}, resolve) is None


def test_a_site_terrain_records_its_cover_and_one_covering_none_of_the_grid_is_refused(tmp_path):
    def sites(path: str) -> Sites:
        block = {"path": path, "vertical_datum": "EGM2008", "basis": "test"}
        spec = {"epsg": EPSG, "vertical_datum": "EGM2008",
                "designs": {"search": {"site_terrain": block}}}  # fmt: skip
        return declared_sites(spec, resolve=lambda value: tmp_path / value, base=_terrain,
                              extent=box(0, 0, 1000, 1000), grid=GRID)  # fmt: skip

    _raster(tmp_path / "far.tif", np.full((10, 10), 500.0), west=5000.0)
    with pytest.raises(ValueError, match="covers none of the analysis grid"):
        sites("far.tif")
    # 100 m square, 1 m above the global model: four by four of the 25 m grid's columns.
    _raster(tmp_path / "near.tif", np.full((10, 10), 501.0))
    record = sites("near.tif").site_terrain
    assert record is not None
    assert record["coverage"]["grid_columns_covered"] == 16
    assert record["coverage"]["minus_extent_terrain_m"]["median"] == pytest.approx(1.0)


def _trenches(model, depth, access=None):
    from mining_pipeline.core.drilling.trench_design import design_trenches
    from mining_pipeline.core.drilling.trench_grounds import TrenchLayer
    from tests.test_trench_design import _flat, _grounds, _search

    search = _search()
    layer = TrenchLayer.build(model, depth, search.reach_m)
    return design_trenches(
        layer, _grounds(model, depth, layer), terrain=_flat, boundary=box(0, 0, 600, 600),
        search=search, dilation_cells=0, information_samples=256, access=access,
    )  # fmt: skip


def test_trenches_keep_out_of_no_go_areas_and_within_reach_of_a_track(tmp_path):
    from tests.test_trench_design import STRIP, _target
    from tests.test_trench_design import _model as strip_model

    model, depth = strip_model(_target(STRIP))
    # A camp across the middle of the strip, which every line along it would cross.
    camp = box(260, 0, 290, 600)
    _vector(tmp_path / "camp.gpkg", [camp])
    _vector(tmp_path / "road.gpkg", [LineString([(0, 262.5), (600, 262.5)])])
    access = _read(tmp_path, {"no_go": {"path": "camp.gpkg"},
                              "tracks": {"path": "road.gpkg", "max_distance_m": 30.0},
                              "basis": "test"})  # fmt: skip
    table, records = _trenches(model, depth, access)
    assert len(table) and list(table.columns) == [*TRENCH_COLUMNS, *ACCESS_FIELDS]
    for row in table.itertuples():
        line = LineString([(row.start_easting, row.start_northing),
                           (row.end_easting, row.end_northing)])  # fmt: skip
        assert not line.intersects(camp)
    assert (table.track_distance_m <= 30.0).all() and set(table.access_status) == {MEETS}
    (record,) = records
    assert record["in_no_go"] > 0 and record["status"] == "trenched"
    # A track no trench comes near refuses every line, and the ground says why.
    _vector(tmp_path / "far.gpkg", [LineString([(0, 590), (600, 590)])])
    far = _read(tmp_path, {"tracks": {"path": "far.gpkg", "max_distance_m": 30.0}, "basis": "t"})
    table, (record,) = _trenches(model, depth, far)
    assert table.empty and record["beyond_track"] > 0 and record["feasible"] == 0
    assert "farther than 30 m from every declared track" in record["reason"]
    plain, (bare,) = _trenches(model, depth)
    assert list(plain.columns) == list(TRENCH_COLUMNS) and not set(ACCESS_REFUSALS) & set(bare)


def _chain(folder: Path, spec, model, *, terrain=_terrain):
    """The designs stage, the tiers and the trenches over ``model`` on ``terrain``, as the
    calculation runs them; returns the designs folder and the run's notes."""

    from mining_pipeline.engine.workflows.drill_targeting import Context, design_programme
    from mining_pipeline.engine.workflows.drill_tiers import hole_tiers
    from mining_pipeline.engine.workflows.drill_trenches import trench_programme

    folder.mkdir(parents=True, exist_ok=True)
    rigs = {"rigs": [{"name": "C1300", "capacities_m": {"HQ": 800}, "wireline_rope_m": 1200}]}
    (folder / "rigs.json").write_text(json.dumps(rigs), encoding="utf-8")
    _vector(folder / "boundary.gpkg", [box(0, 0, 1000, 1000)])
    ctx = Context(
        spec=spec,
        spec_dir=folder,
        output=folder / "run",
        rng=np.random.default_rng(0),
        terrain=terrain,
        extent=box(0, 0, 1000, 1000),
        grid=GRID,
        ground=np.full(GRID.shape[:2], GROUND),
    )
    regions, _ = target_regions(model, persistence_threshold=0.5, minimum_cells=4)
    targets = {"model": model, "regions": [dict(region) for region in regions]}
    holes: Any = SimpleNamespace(records=[])
    designs = design_programme(ctx, holes, targets)
    tiers = hole_tiers(ctx, targets, designs)
    trench_programme(ctx, targets, designs, tiers["near_misses"], tiers["deposit_bodies"])
    return folder / "run" / "06_designs", ctx.notes


def test_a_specification_without_access_or_site_terrain_designs_as_before(tmp_path):
    """Nothing declared, the designs are the search's alone: no table gains a column, and the
    same specification with an access and a site terrain that bind nothing (a camp far outside,
    a track within reach of everything, a DTM at the same height) designs the same holes and
    trenches, the new columns aside. Against the code before the change the tables of the
    synthetic calculations were compared byte for byte (C:/MINING_PIPELINE_WORK/
    collar_access_20261202/scripts)."""

    model = _model((1.0, 1.0, 1.0, 1.0, 2.0), second=12.0)
    spec = json.loads(json.dumps(SPEC))
    spec["designs"]["trenches"] = {"trench_id_prefix": "TR", "basis": "test"}
    plain, plain_notes = _chain(tmp_path / "plain", json.loads(json.dumps(spec)), model)
    folder = tmp_path / "declared"
    folder.mkdir()
    _vector(folder / "camp.gpkg", [box(5000, 5000, 5100, 5100)])
    _vector(folder / "track.gpkg", [LineString([(0, 500), (1000, 500)])])
    _raster(folder / "dtm.tif", np.full((100, 100), GROUND))
    spec["vertical_datum"] = "EGM2008"
    spec["designs"]["search"]["access"] = {
        "no_go": [{"path": "camp.gpkg"}],
        "tracks": {"path": "track.gpkg", "max_distance_m": 5000.0},
        "basis": "test",
    }
    spec["designs"]["search"]["site_terrain"] = {
        "path": "dtm.tif", "vertical_datum": "EGM2008", "basis": "test",
    }  # fmt: skip
    declared, notes = _chain(folder, spec, model)
    # Every design table carries the site flag, whatever is declared: it is empty wherever a
    # site met the slope limit and the vehicle reach.
    new = [key for key in (*SITE_FIELDS, *ACCESS_REFUSALS) if key != SITE_FLAG]
    tables = sorted(path.name for path in plain.glob("*.csv"))
    assert sorted(path.name for path in declared.glob("*.csv")) == tables
    assert {"Drill_Programme.csv", "Design_Options.csv", "Trench_Grounds.csv"} <= set(tables)
    for name in tables:
        if name == SITES_FILE:
            continue
        before = pd.read_csv(plain / name)
        assert not set(new) & set(before.columns), name
        after = pd.read_csv(declared / name)
        pd.testing.assert_frame_equal(before, after.drop(columns=[c for c in new if c in after]))
    programme = pd.read_csv(declared / "Drill_Programme.csv")
    assert set(programme.access_status) == {MEETS} and set(programme.collar_terrain) == {"site"}
    sites = pd.read_csv(plain / SITES_FILE)
    assert list(sites.columns) == list(SITE_COLUMNS) and set(sites.tier) >= {"target"}
    summary = json.loads((plain / "Designs_Summary.json").read_text(encoding="utf-8"))
    assert summary["collar_sites"]["access"] is None
    assert summary["collar_sites"]["totals"]["kept"] == int(sites.kept.sum())
    assert not any(note.startswith("Collar sites") for note in plain_notes)
    assert any(note.startswith("Collar sites (Collar_Sites.csv)") for note in notes)


def test_the_search_settings_and_the_site_declarations_are_read_apart(tmp_path):
    block = {"maximum_terrain_slope_deg": 12.0, "basis": "b", "access": {}, "site_terrain": {}}
    assert TrajectorySearch.declared(block).maximum_terrain_slope_deg == 12.0
    assert TrajectorySearch.declared(None) == TrajectorySearch()
    access = _access(tmp_path)
    terrain = _site_terrain(tmp_path, np.full((10, 10), 500.0))
    spec = {"epsg": EPSG, "vertical_datum": "EGM2008",
            "designs": {"search": {"access": access, "site_terrain": terrain}}}  # fmt: skip
    bound = site_paths(spec, lambda value: tmp_path / value)
    assert bound == [tmp_path / "no_go.gpkg", tmp_path / "tracks.gpkg", tmp_path / "dtm.tif"]
    assert site_paths({"designs": {"search": {}}}, lambda value: tmp_path / value) == []
    broken = json.loads(json.dumps(spec))
    broken["designs"]["search"]["access"]["basis"] = ""
    with pytest.raises(ValueError, match="needs a basis"):
        site_paths(broken, lambda value: tmp_path / value)


def test_a_sensitivity_variant_cannot_move_the_collars_sites():
    from mining_pipeline.engine.workflows.drill_targeting import variant_rebuilds

    for dotted in ("designs.search.access", "designs.search.site_terrain.path"):
        with pytest.raises(ValueError, match="cannot override"):
            variant_rebuilds({dotted: None})
    assert variant_rebuilds({"designs.search.maximum_terrain_slope_deg": 20.0}) == set()


def test_a_design_row_says_where_its_collar_stands_in_plain_words(tmp_path):
    assert site_words({"terrain_slope_deg": 3.0}) is None
    assert site_words({"access_status": MEETS, "track_distance_m": 120.4}) == (
        f"access: {MEETS}; 120 m from the nearest track"
    )
    assert site_words({"collar_terrain": "site", "slope_terrain": "extent",
                       "track_distance_m": math.nan}) == (
        "collar on the site terrain, slope on the extent terrain"
    )  # fmt: skip
    from mining_pipeline.products.drill_package_outputs import collar_methods

    (tmp_path / "06_designs").mkdir()
    search = {"maximum_terrain_slope_deg": 12.0}
    scene: Any = SimpleNamespace(designs=[{}], design_root=tmp_path, site_record={},
                                 spec={"designs": {"search": search}})  # fmt: skip
    (statement,) = collar_methods(scene)
    assert statement.startswith("Collars: every searched collar stands inside the licence")
    assert "no steeper than 12 degrees across 25 m" in statement
    # The access is stated from the run's record of it, as the trench package states it.
    access = _read(tmp_path, _access(tmp_path)).record()
    record = {"collar_sites": {"rules": "R", "access": access,
                               "totals": {"sites": 10, "too_steep": 2, "in_no_go": 3,
                                          "beyond_track": 0, "unreachable": 1}}}  # fmt: skip
    scene.site_record = record["collar_sites"]
    (statement, rules) = collar_methods(scene)
    assert statement == (
        "Collars: every searched collar stands R, and its whole hole below the ground; of the 10 "
        "candidate sites within reach of the grounds searched, 2 were too steep, 3 lay inside a "
        "no-go area, 1 could not be reached by a vehicle (Collar_Sites.csv)."
    )
    assert rules == (
        "Access (designs.search.access): every searched collar lies outside the no-go areas of "
        "winter camps and within 200 m of a track of tracks.gpkg: test: camps and tracks drawn "
        "from the field team's map"
    )
    empty: Any = SimpleNamespace(designs=[])
    assert collar_methods(empty) == []


def test_a_deposit_body_hole_kept_beyond_the_limits_names_each_one_it_breaks():
    """The owner's decisions of 8 December 2026: a deposit-body hole kept though no design met
    every limit is flagged with each limit of the hole it breaks, the hole within the separation
    of a hole proposed before it named; its footnote names the run's limits and that the licence
    boundary held, and a hole kept only for its site is told apart from it."""

    from mining_pipeline.core.drilling.collar_sites import (
        beyond_limits,
        beyond_reason,
        broken_limits,
        limit_flags,
        site_footnote,
    )
    from mining_pipeline.core.drilling.planning import design_path

    search = TrajectorySearch(maximum_length_m=300.0, minimum_separation_m=50.0)
    rigs = [Rig("C1300", {"HQ": 450}, 1200)]
    design = {"easting": 100.0, "northing": 100.0, "rl_m": 500.0, "azimuth_deg": 0.0,
              "dip_deg": -90.0, "planned_depth_m": 480.0}  # fmt: skip
    before = {**design, "drill_hole_id": "TDDH-DB01", "easting": 120.0, "planned_depth_m": 200.0}
    existing = design_path(before, search)
    assert limit_flags(design, search, rigs, [existing], [before]) == [
        "longer than the 300 m maximum",
        "no declared rig can drill it",
        "within 50 m of TDDH-DB01",
    ]
    # Near a drilled hole the search keeps clear of, which has no id.
    assert limit_flags(design, search, rigs, [existing])[-1] == (
        "within 50 m of a drilled or context hole"
    )
    short = {**design, "planned_depth_m": 280.0, "easting": 400.0}
    assert limit_flags(short, search, rigs, [existing], [before]) == []
    kept = {SITE_FLAG: "too steep; longer than the 300 m maximum"}
    assert broken_limits(kept) == ["longer than the 300 m maximum"] and beyond_limits(kept)
    assert not beyond_limits({SITE_FLAG: "too steep; unreachable"})
    assert site_words(kept) == (
        "no accessible site (too steep); beyond the search's limits (longer than the 300 m maximum)"
    )
    record = {"maximum_terrain_slope_deg": 15.0, "maximum_length_m": 300.0,
              "minimum_separation_m": 50.0}  # fmt: skip
    footnote = site_footnote(record, beyond=True)
    assert footnote.startswith("* No design for this hole meets every limit of the hole search")
    assert "the 300 m maximum hole length" in footnote and "50 m separation" in footnote
    assert "the licence boundary held" in footnote
    assert site_footnote(record) != footnote
    # Where only the licence boundary stops it, the reason says so.
    outside = beyond_reason({"sites": 40, "outside_boundary": 40, "kept": 0, "designs": 0}, 10.0)
    assert "40 of the 40 sites within reach lie outside the licence" in outside
    assert "the licence boundary, which is never set aside" in outside
    no_path = beyond_reason({"sites": 40, "outside_boundary": 10, "kept": 30, "designs": 0}, 10.0)
    assert no_path.startswith("no path from the 30 collar sites inside the licence reaches")


def test_the_bilinear_terrain_read_is_on_by_the_processing_standard():
    """On since the owner's decision of 17 December 2026; the standard is its one definition,
    so a search built in code and a specification leaving it out read the same."""

    from mining_pipeline.core.processing_standard import operation_standard

    standard = operation_standard("drilling.calculate")["designs?"]["search"]
    assert standard["bilinear_terrain"] is True
    assert TrajectorySearch().bilinear_terrain is True
    assert TrajectorySearch.declared({}).bilinear_terrain is True
    assert TrajectorySearch.declared({"bilinear_terrain": False}).bilinear_terrain is False
    assert TrajectorySearch.declared({"bilinear_terrain": True}).bilinear_terrain is True
    with pytest.raises(ValueError, match="bilinear_terrain must be true or false"):
        TrajectorySearch.declared({"bilinear_terrain": "yes"})


def test_off_the_sites_stand_on_the_extent_s_terrain_as_read_and_record_what_they_did(tmp_path):
    """With ``designs.search.bilinear_terrain`` off, the sites stand on the very terrain object
    the calculation read (so every collar, slope and trench reads what it read before the
    setting existed) and a declared site terrain is read cell by cell; their record and rules
    say nothing of the setting. On, or left out since it is on by the standard, the extent's
    terrain and the site terrain are both read bilinearly, and the record and rules say so."""

    from mining_pipeline.core.terrain.terrain_sampling import RasterTerrain

    _raster(tmp_path / "dem.tif", np.add.outer(np.arange(100.0), np.arange(100.0)) + 400.0)
    base = RasterTerrain(tmp_path / "dem.tif", epsg=EPSG, fallback=np.nan)
    block = _site_terrain(tmp_path, np.full((10, 10), 501.0))
    search = TrajectorySearch.declared(SPEC["designs"]["search"])

    def sites(**declared) -> Sites:
        spec = {"epsg": EPSG, "vertical_datum": "EGM2008", "designs": {"search": declared}}
        return declared_sites(spec, resolve=lambda value: tmp_path / value, base=base)

    for off in (sites(bilinear_terrain=False),):
        assert off.terrain is base and not off.bilinear
        assert "bilinear_terrain" not in off.record(search)
        assert "bilinearly" not in off.rules(search)
    for off in (sites(site_terrain=block, bilinear_terrain=False),):
        assert off.terrain.base is base and not off.terrain.inset.bilinear
        assert "bilinear_terrain" not in off.record(search)
        assert off.rules(search).startswith(
            "inside the licence within the analysis extent; where the declared site terrain "
            "where it covers and the extent's terrain elsewhere has an elevation; "
        )

    on = sites(bilinear_terrain=True)
    assert on.bilinear and on.terrain.bilinear
    assert sites().bilinear and sites().terrain.bilinear
    assert on.record(search)["bilinear_terrain"] is True
    assert "read bilinearly between the cell centres (designs.search.bilinear_terrain)" in (
        on.rules(search)
    )
    x, y = np.array([505.0, 512.5]), np.array([497.5, 503.0])
    np.testing.assert_allclose(on.terrain(x, y), base(x, y), atol=1.0)
    assert not np.array_equal(on.terrain(x, y), base(x, y))
    inset = sites(site_terrain=block, bilinear_terrain=True).terrain
    assert inset.inset.bilinear and inset.base.bilinear
