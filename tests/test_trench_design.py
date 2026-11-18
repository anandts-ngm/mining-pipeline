"""Trenches across the near-surface footprint of target volumes (``core.drilling.trench_design``)
and the designs stage that writes them (``engine.workflows.drill_trenches``)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from shapely.geometry import LineString, box

from mining_pipeline.core.drilling.trench_design import (
    TRENCH_COLUMNS,
    TrenchSearch,
    design_trenches,
    reach_cells,
)
from mining_pipeline.core.interpretation.target_model import (
    PackedTargets,
    RealisationSet,
    target_regions,
)
from mining_pipeline.core.interpretation.volume_stack import VoxelGrid

GRID = VoxelGrid(origin=(0.0, 0.0, 0.0), cell=25.0, shape=(24, 24, 6))
#: The ground stands 2.5 m above the top cells' centres, so every column's uppermost ground
#: cell is its sixth.
GROUND = 140.0
REALISATIONS = 100


def _flat(x, y):
    return np.full(np.shape(x), GROUND, dtype=float)


def _model(target: np.ndarray, terrain=_flat) -> tuple[RealisationSet, np.ndarray]:
    """A realisation set holding ``target`` (realisations x cells), and each cell centre's
    depth below its column's ground."""

    count = len(target)
    packed = PackedTargets.empty(count, GRID.count)
    for row in range(count):
        packed.set_row(row, target[row])
    e, n, z = GRID.centres()
    ground = terrain(*np.meshgrid(e, n, indexing="ij"))
    depth = (ground[:, :, None] - z[None, None, :]).ravel()
    weights = np.full(count, 1.0 / count)
    persistence = np.clip(weights @ target, 0.0, 1.0)
    model = RealisationSet(
        grid=GRID,
        target=packed,
        geology_index=np.zeros(count, int),
        classes=np.zeros((1, GRID.count), np.int8),
        class_names=("rock",),
        weights=weights,
        groups=np.zeros(count, int),
        group_names=("all",),
        belief_mean=0.6 * persistence,
        plausibility_mean=np.ones(GRID.count),
        conflict_mean=np.zeros(GRID.count),
        persistence=persistence,
        below_ground=depth > 0,
        source_target_mean={},
        source_against_mean={},
        belief_threshold=0.5,
        draws={},
    )
    return model, depth


def _cells(i, j, k) -> np.ndarray:
    mask = np.zeros(GRID.shape, bool)
    mask[i, j, k] = True
    return mask.ravel()


def _target(*blocks, share=0.8) -> np.ndarray:
    """Each block is target in the first ``share`` of the realisations."""

    target = np.zeros((REALISATIONS, GRID.count), bool)
    for block in blocks:
        target[: int(share * REALISATIONS)] |= block[None, :]
    return target


#: A block four columns east-west by two north-south, in the top two layers: 100 m by 50 m on the
#: plan, a volume rather than a sheet.
BLOCK = _cells(slice(10, 14), slice(10, 12), slice(4, 6))
#: A strip six columns east-west by one, in the top two layers: 150 m by 25 m on the plan, a volume
#: whose longest crossing runs along it.
STRIP = _cells(slice(8, 14), 10, slice(4, 6))


def _search(**changes) -> TrenchSearch:
    return TrenchSearch(**changes)


def _trench(model, depth, *, terrain=_flat, boundary=None, dilation=0, **changes):
    regions, _ = target_regions(model, persistence_threshold=0.5, minimum_cells=4)
    return design_trenches(
        model,
        regions,
        depth,
        terrain=terrain,
        boundary=boundary if boundary is not None else box(0, 0, 600, 600),
        search=_search(**changes),
        dilation_cells=dilation,
    )


def test_a_trench_reads_each_column_s_uppermost_ground_cell_and_what_lies_within_its_reach():
    model, depth = _model(_target(BLOCK))
    reach = reach_cells(model, depth, 3.0).reshape(GRID.shape)
    # The uppermost ground cell of every column, whose centre lies 2.5 m down, and nothing
    # below it: the next cell's top lies 15 m down.
    assert reach[:, :, 5].all() and not reach[:, :, :5].any()
    # On a grid the reach spans more of, the cells whose tops lie within it are read too.
    assert reach_cells(model, depth, 16.0).reshape(GRID.shape)[:, :, 4].all()


def test_a_near_surface_region_gets_a_trench_across_it_inside_the_boundary_under_the_slope_limit():
    model, depth = _model(_target(STRIP))
    table, records = _trench(model, depth)
    assert list(table.columns) == list(TRENCH_COLUMNS)
    (record,) = records
    assert record["status"] == "trenched" and record["footprint_columns"] == 6
    programme = table[table.programme]
    (best,) = programme.to_dict("records")
    assert best["trench_id"] == "TR-01" and best["region_id"] == "TV01"
    # The longest crossing runs along the strip, east-west through 150 m of it, and on 10 m into
    # background past each end; the region holds the target in 80 of the 100 realisations.
    assert best["azimuth_deg"] == pytest.approx(90.0)
    assert best["orientation"] == "along the region's long axis"
    assert best["footprint_m"] == pytest.approx(150.0)
    assert best["length_m"] == pytest.approx(170.0)
    assert (best["start_easting"], best["end_easting"]) == pytest.approx((190.0, 360.0))
    assert best["start_northing"] == best["end_northing"] == pytest.approx(262.5)
    assert best["expected_target_m"] == pytest.approx(120.0)
    assert (best["target_m_p10"], best["target_m_p90"]) == pytest.approx((0.0, 150.0))
    assert best["expected_target_m_per_m"] == pytest.approx(120.0 / 170.0)
    assert best["crossing_fraction"] == pytest.approx(0.8)
    assert best["regions_crossed"] == "TV01"
    assert json.loads(best["target_m_by_region"]) == {"TV01": pytest.approx(120.0)}
    assert best["slope_max_deg"] == pytest.approx(0.0)
    assert best["start_rl_m"] == best["end_rl_m"] == GROUND
    # The options are distinct trenches, ranked by expected target metres.
    assert len(table) == 3 and table.option_rank.tolist() == [1, 2, 3]
    assert table.expected_target_m.is_monotonic_decreasing
    lines = [
        LineString([(r.start_easting, r.start_northing), (r.end_easting, r.end_northing)])
        for r in table.itertuples()
    ]
    assert all(
        a.hausdorff_distance(b) >= GRID.cell for k, a in enumerate(lines) for b in lines[k + 1 :]
    )
    assert all(box(0, 0, 600, 600).covers(line) for line in lines)


def test_ranking_prefers_the_trench_crossing_more_target():
    # The western half of the block holds the target in every realisation, the eastern in a
    # fifth: a trench across the western columns crosses more target than one across the east.
    west = _cells(slice(10, 12), slice(10, 12), slice(4, 6))
    east = _cells(slice(12, 14), slice(10, 12), slice(4, 6))
    target = _target(west, share=1.0) | _target(east, share=0.2)
    model, depth = _model(target)
    table, _ = _trench(model, depth, maximum_length_m=70.0)
    # No trench may run the block's whole length, so each crosses it north to south.
    assert (table.length_m <= 70.0 + 1e-9).all()
    best = table.iloc[0]
    assert best["expected_target_m"] > table.iloc[1:].expected_target_m.max() - 1e-9
    assert (best["start_easting"] + best["end_easting"]) / 2 < 300.0
    # Across the western columns: about 50 m of target in every realisation.
    assert best["expected_target_m"] == pytest.approx(50.0, abs=1.0)
    east = table[(table.start_easting + table.end_easting) / 2 > 300.0]
    assert (east.expected_target_m < best["expected_target_m"]).all()


def test_a_tabular_region_is_trenched_across_its_strike():
    # A vertical sheet one column wide striking north, six columns long and four layers deep.
    sheet = _cells(12, slice(8, 14), slice(2, 6))
    model, depth = _model(_target(sheet))
    across, records = _trench(model, depth)
    assert records[0]["strike_deg"] == pytest.approx(0.0, abs=1e-6)
    # Only within 30 degrees of across strike, the straight crossing among them.
    assert (across.angle_to_strike_deg >= 60.0 - 1e-6).all()
    straight = _trench(model, depth, strike_tolerance_deg=0.0)[0]
    assert set(straight.orientation) == {"across strike"}
    assert straight.iloc[0].azimuth_deg == pytest.approx(90.0)
    # Searched in every direction, the trench along strike crosses the most target metres.
    along, _ = _trench(model, depth, strike_tolerance_deg=None)
    assert along.iloc[0].azimuth_deg == pytest.approx(0.0)
    assert along.iloc[0].expected_target_m > across.iloc[0].expected_target_m


def test_nothing_is_designed_where_the_boundary_or_the_slope_forbids_it():
    model, depth = _model(_target(BLOCK))
    # The footprint lies outside the licence.
    licence = box(0, 0, 600, 600).difference(box(240, 240, 360, 310))
    table, (record,) = _trench(model, depth, boundary=licence)
    assert table.empty and list(table.columns) == list(TRENCH_COLUMNS)
    assert record["status"] == "no feasible trench"
    assert record["outside_boundary"] == record["candidates"] > 0
    assert "leaving the licence or the analysis extent" in record["reason"]

    def steep(x, y):
        return GROUND + 0.5 * np.asarray(x, float)

    model, depth = _model(_target(BLOCK), terrain=steep)
    table, (record,) = _trench(model, depth, terrain=steep)
    assert table.empty and record["too_steep"] == record["candidates"] > 0
    assert "steeper than 20 degrees" in record["reason"]


def test_a_trench_keeps_off_ground_steeper_than_its_limit():
    # The ground rises steeply from 345 m east, where an east-west trench would end: none of the
    # trenches designed reaches it.
    def ridge(x, y):
        x = np.asarray(x, float)
        return GROUND + np.where(x > 345.0, 0.6 * (x - 345.0), 0.0) + 0.0 * np.asarray(y, float)

    model, depth = _model(_target(BLOCK), terrain=ridge)
    table, (record,) = _trench(model, depth, terrain=ridge)
    assert len(table) and record["too_steep"] > 0
    assert (table.slope_max_deg <= 20.0).all()
    assert (table[["start_easting", "end_easting"]].max(axis=1) < 345.0).all()


def test_a_region_whose_cells_lie_below_the_trench_s_reach_is_recorded_as_not_reached():
    deep = _cells(slice(10, 14), slice(10, 12), slice(1, 3))
    model, depth = _model(_target(deep))
    table, (record,) = _trench(model, depth)
    assert table.empty and record["status"] == "not reached"
    assert "within the trench's reach" in record["reason"]


def test_a_trench_counts_the_target_beside_its_region_as_a_hole_counts_its_grown_region():
    # The strip, and the cell east of it, target in 40 of the realisations: too seldom for the
    # region, but grown by one cell its footprint counts it, as a hole's grown region would.
    beside = _cells(14, 10, 5)
    target = _target(STRIP) | _target(beside, share=0.4)
    model, depth = _model(target)
    plain, _ = _trench(model, depth)
    grown, _ = _trench(model, depth, dilation=1)
    # The best trench ends 10 m into that cell.
    assert grown.iloc[0].end_easting == plain.iloc[0].end_easting == pytest.approx(360.0)
    assert grown.iloc[0].expected_target_m == pytest.approx(plain.iloc[0].expected_target_m + 4.0)


def test_the_settings_are_refused_where_they_make_no_trench():
    for changes in (
        {"reach_m": 0.0},
        {"maximum_slope_deg": 95.0},
        {"strike_tolerance_deg": 120.0},
        {"options_per_region": 0},
        {"trench_id_prefix": "TR 1"},
    ):
        with pytest.raises(ValueError):
            TrenchSearch.declared(changes)
    assert TrenchSearch.declared(None) == TrenchSearch()
    assert TrenchSearch.declared({"reach_m": 2.0, "basis": "why"}).reach_m == 2.0


# ---- the designs stage ---------------------------------------------------------------------------


def _stage(tmp_path, target):
    """A context and targets a designs stage runs on, for an undrilled area of one region."""

    import geopandas as gpd

    from mining_pipeline.engine.workflows.drill_context import Context

    boundary = tmp_path / "licence.gpkg"
    gpd.GeoDataFrame(geometry=[box(0, 0, 600, 600)], crs="EPSG:32647").to_file(boundary)  # ty: ignore[no-matching-overload]
    equipment = tmp_path / "rigs.json"
    equipment.write_text(
        json.dumps(
            {"rigs": [{"name": "C1300", "capacities_m": {"HQ": 800}, "wireline_rope_m": 900}]}
        ),
        encoding="utf-8",
    )
    spec = {
        "epsg": 32647,
        "seed": 3,
        "boundary": str(boundary),
        "equipment": str(equipment),
        "geophysics": {},
        "targets": {"minimum_cells": 4},
        "designs": {
            "search": {
                "collar_spacing_m": 50.0,
                "inclinations_deg": [60, 70, 80, 90],
                "screen_paths": 20,
                "information_samples": 64,
                "maximum_length_m": 300.0,
            },
            "minimum_target_depth_m": 30.0,
            "designs_per_region": 5,
            "trenches": {"trench_id_prefix": "NTTR", "basis": "synthetic"},
        },
    }
    model, depth = _model(target)
    ground = np.full(GRID.shape[:2], GROUND)
    ctx = Context(
        spec=spec,
        spec_dir=tmp_path,
        output=tmp_path / "run",
        rng=np.random.default_rng(0),
        terrain=_flat,
        grid=GRID,
        ground=ground,
        extent=box(0, 0, 600, 600),
    )
    regions, _ = target_regions(model, persistence_threshold=0.5, minimum_cells=4)
    return ctx, {"model": model, "regions": regions, "summary": {}}


def test_a_run_whose_regions_are_all_trench_targets_designs_no_hole_but_its_trenches(tmp_path):
    import geopandas as gpd

    from mining_pipeline.engine.workflows.drill_targeting import design_programme

    ctx, targets = _stage(tmp_path, _target(BLOCK))
    designs = design_programme(ctx, SimpleNamespace(records=[]), targets)  # ty: ignore[invalid-argument-type]
    assert designs["programme"].empty
    out = ctx.output / "06_designs"
    coverage = pd.read_csv(out / "Search_Coverage.csv")
    assert coverage.status.tolist() == ["trench_target"]
    summary = json.loads((out / "Designs_Summary.json").read_text(encoding="utf-8"))
    assert summary["designs"] == 0 and summary["trench_targets"] == ["TV01"]
    trenches = summary["trenches"]
    assert [t["trench_id"] for t in trenches["programme"]] == ["NTTR-01"]
    assert trenches["regions"][0]["status"] == "trenched"
    assert set(trenches["basis"]) >= set(trenches["settings"]) - {"basis"}
    assert trenches["declared_basis"] == "synthetic"
    assert trenches["files"] == ["Trench_Designs.csv", "Trench_Designs.gpkg"]
    table = pd.read_csv(out / "Trench_Designs.csv")
    assert table.programme.sum() == 1 and len(table) == 3
    lines = gpd.read_file(out / "Trench_Designs.gpkg", layer="trench_designs")
    assert len(lines) == 3 and lines.crs.to_epsg() == 32647
    assert designs["trenches"].trench_id.tolist() == ["NTTR-01"]
    assert any(
        note.startswith("Trench designs (Trench_Designs.csv): NTTR-01") for note in ctx.notes
    )


def test_a_run_with_no_region_writes_an_empty_trench_table(tmp_path):
    from mining_pipeline.engine.workflows.drill_targeting import design_programme

    ctx, targets = _stage(tmp_path, np.zeros((REALISATIONS, GRID.count), bool))
    design_programme(ctx, SimpleNamespace(records=[]), targets)  # ty: ignore[invalid-argument-type]
    out = ctx.output / "06_designs"
    table = pd.read_csv(out / "Trench_Designs.csv")
    assert table.empty and list(table.columns) == list(TRENCH_COLUMNS)
    assert not (out / "Trench_Designs.gpkg").exists()
    summary = json.loads((out / "Designs_Summary.json").read_text(encoding="utf-8"))
    assert summary["trenches"]["programme"] == [] and summary["trenches"]["regions"] == []
