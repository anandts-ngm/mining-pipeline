"""Trenches as a field programme (``core.drilling.trench_design``, ``trench_grounds``): what a
trench reads of the realisations, the grounds it is aimed at, how each line is dug on the
terrain, its volume, samples and cost, what it would settle, and the designs stage that writes
them (``engine.workflows.drill_trenches``)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from shapely.geometry import LineString, box

from mining_pipeline.core.drilling.trench_design import (
    PIT,
    STEPPED,
    TRENCH,
    TRENCH_COLUMNS,
    design_trenches,
    dig_plan,
    reach_cells,
)
from mining_pipeline.core.drilling.trench_grounds import (
    NEAR_MISS_GROUND,
    SHARED_GROUND,
    TARGET_GROUND,
    TrenchLayer,
    cell_grounds,
    load_trench_inputs,
    save_trench_inputs,
    shared_grounds,
)
from mining_pipeline.core.drilling.trench_settings import TrenchSearch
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


def _model(target: np.ndarray, terrain=_flat, *, groups=None, support=None):
    """A realisation set holding ``target`` (realisations x cells), and each cell centre's
    depth below its column's ground. ``groups`` splits the realisations into competing
    interpretations; ``support`` gives sources' mean target and against masses."""

    count = len(target)
    packed = PackedTargets.empty(count, GRID.count)
    for row in range(count):
        packed.set_row(row, target[row])
    e, n, z = GRID.centres()
    ground = terrain(*np.meshgrid(e, n, indexing="ij"))
    depth = (ground[:, :, None] - z[None, None, :]).ravel()
    weights = np.full(count, 1.0 / count)
    persistence = np.clip(weights @ target, 0.0, 1.0)
    groups = np.zeros(count, int) if groups is None else np.asarray(groups)
    support = support or {}
    model = RealisationSet(
        grid=GRID,
        target=packed,
        geology_index=np.zeros(count, int),
        classes=np.zeros((1, GRID.count), np.int8),
        class_names=("rock",),
        weights=weights,
        groups=groups,
        group_names=tuple(f"g{g}" for g in range(int(groups.max()) + 1)),
        belief_mean=0.6 * persistence,
        plausibility_mean=np.ones(GRID.count),
        conflict_mean=np.zeros(GRID.count),
        persistence=persistence,
        below_ground=depth > 0,
        source_target_mean={name: value[0] for name, value in support.items()},
        source_against_mean={name: value[1] for name, value in support.items()},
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
    # These models hold one interpretation group unless a test gives them more, so no trench
    # would settle anything in them; the tests of the geometry take every trench.
    changes.setdefault("minimum_information_nats", 0.0)
    return TrenchSearch(**changes)


def _grounds(model, depth, layer, kind=TARGET_GROUND):
    regions, _ = target_regions(model, persistence_threshold=0.5, minimum_cells=4)
    return cell_grounds(model, layer, depth, regions, kind=kind)


def _trench(model, depth, *, terrain=_flat, boundary=None, dilation=0, grounds=None,
            measured=None, traces=None, **changes):  # fmt: skip
    search = _search(**changes)
    layer = TrenchLayer.build(model, depth, search.reach_m)
    return design_trenches(
        layer,
        _grounds(model, depth, layer) if grounds is None else grounds(layer),
        terrain=terrain,
        boundary=boundary if boundary is not None else box(0, 0, 600, 600),
        search=search,
        dilation_cells=dilation,
        information_samples=256,
        measured=measured,
        traces=traces,
    )


def test_a_trench_reads_each_column_s_uppermost_ground_cell_and_what_lies_within_its_reach():
    model, depth = _model(_target(BLOCK))
    reach = reach_cells(model, depth, 3.0).reshape(GRID.shape)
    # The uppermost ground cell of every column, whose centre lies 2.5 m down, and nothing
    # below it: the next cell's top lies 15 m down.
    assert reach[:, :, 5].all() and not reach[:, :, :5].any()
    # On a grid the reach spans more of, the cells whose tops lie within it are read too.
    assert reach_cells(model, depth, 16.0).reshape(GRID.shape)[:, :, 4].all()


def test_the_layer_holds_what_a_trench_reads_of_every_column_and_round_trips(tmp_path):
    from mining_pipeline.core.drilling.information import LoggingChannel

    model, depth = _model(_target(BLOCK))
    layer = TrenchLayer.build(model, depth, 3.0)
    assert len(layer.columns) == 24 * 24
    position = layer.lookup()[10 * 24 + 10]
    # A column of the block is target in the first 80 realisations, a column off it in none.
    assert layer.targets([position])[:, 0].tolist() == [True] * 80 + [False] * 20
    assert layer.persistence[position] == pytest.approx(0.8)
    assert layer.persistence[layer.lookup()[0]] == 0.0
    assert layer.top_depth_m[position] == pytest.approx(-10.0)
    grounds = _grounds(model, depth, layer)
    channel = LoggingChannel(0.1, 0.7, 0.2)
    save_trench_inputs(tmp_path / "Trench_Layer.npz", layer, grounds, channel)
    again, kept, read = load_trench_inputs(tmp_path / "Trench_Layer.npz")
    assert read == channel
    assert np.array_equal(again.target, layer.target) and again.shape == layer.shape
    assert [g.ground_id for g in kept] == ["TV01"]
    assert np.array_equal(kept[0].columns, grounds[0].columns)
    # Trenched from the stored layer, a run gives the trenches it gave from its realisations.
    first, _ = design_trenches(layer, grounds, terrain=_flat, boundary=box(0, 0, 600, 600),
                               search=_search(), dilation_cells=0, channel=channel,
                               information_samples=128)  # fmt: skip
    second, _ = design_trenches(again, kept, terrain=_flat, boundary=box(0, 0, 600, 600),
                                search=_search(), dilation_cells=0, channel=read,
                                information_samples=128)  # fmt: skip
    pd.testing.assert_frame_equal(first, second)


def test_a_near_surface_region_gets_a_trench_across_it_inside_the_boundary():
    model, depth = _model(_target(STRIP))
    table, records = _trench(model, depth)
    assert list(table.columns) == list(TRENCH_COLUMNS)
    (record,) = records
    assert record["status"] == "trenched" and record["footprint_columns"] == 6
    programme = table[table.programme]
    (best,) = programme.to_dict("records")
    assert best["trench_id"] == "TR-01" and best["region_id"] == "TV01"
    assert best["ground_kind"] == TARGET_GROUND
    # The longest crossing runs along the strip, east-west through 150 m of it, and on 10 m into
    # background past each end; the region holds the target in 80 of the 100 realisations.
    assert best["azimuth_deg"] == pytest.approx(90.0)
    assert best["orientation"] == "along the region's long axis"
    assert best["footprint_m"] == pytest.approx(150.0)
    assert best["length_m"] == best["line_length_m"] == pytest.approx(170.0)
    assert (best["start_easting"], best["end_easting"]) == pytest.approx((190.0, 360.0))
    assert best["start_northing"] == best["end_northing"] == pytest.approx(262.5)
    assert best["expected_target_m"] == pytest.approx(120.0)
    assert (best["target_m_p10"], best["target_m_p90"]) == pytest.approx((0.0, 150.0))
    assert best["crossing_fraction"] == pytest.approx(0.8)
    assert best["regions_crossed"] == "TV01"
    assert json.loads(best["target_m_by_region"]) == {"TV01": pytest.approx(120.0)}
    assert best["slope_handling"] == "trench" and best["pits"] == 0
    assert json.loads(best["pieces"]) == [[0.0, 170.0, "trench"]]
    assert best["start_rl_m"] == best["end_rl_m"] == GROUND
    # Dug to its 3 m reach, a metre wide, its walls sloped 1:1 below 1.52 m: 12 m2 a metre.
    assert best["volume_m3"] == pytest.approx(170.0 * 12.0)
    # 1 m channel samples across the 150 m of the strip, 2 m in the 20 m of background.
    assert best["samples"] == 150 + 10 and best["pit_samples"] == 0
    assert best["cost_usd"] is None and "no cost" in best["cost_basis"]
    assert best["purpose"].startswith("Tests target volume TV01")
    lines = [
        LineString([(r.start_easting, r.start_northing), (r.end_easting, r.end_northing)])
        for r in table.itertuples()
    ]
    assert len(table) == 3 and table.option_rank.tolist() == [1, 2, 3]
    assert all(
        a.hausdorff_distance(b) >= GRID.cell for k, a in enumerate(lines) for b in lines[k + 1 :]
    )
    assert all(box(0, 0, 600, 600).covers(line) for line in lines)


def test_declared_prices_cost_the_trench_and_say_what_they_leave_out():
    model, depth = _model(_target(STRIP))
    costs = {"per_m_usd": 10.0, "per_sample_usd": 30.0, "basis": "contractor quote"}
    table, _ = _trench(model, depth, costs=costs)
    best = table.iloc[0]
    assert best.cost_usd == pytest.approx(170.0 * 10.0 + 160 * 30.0)
    assert "170 m at USD 10" in best.cost_basis and "160 samples at USD 30" in best.cost_basis
    with pytest.raises(ValueError, match="basis"):
        TrenchSearch.declared({"costs": {"per_m3_usd": 4.0}})


def test_steep_ground_is_dug_stepped_then_pitted_then_left_never_refused_outright():
    search = _search()
    slopes = np.array([5.0] * 12 + [25.0] * 12 + [32.0] * 25 + [40.0] * 5 + [10.0] * 12)
    in_ground = np.zeros(len(slopes), bool)
    in_ground[5:60] = True
    plan = dig_plan(slopes, in_ground, 1.0, search)
    assert plan is not None
    kind, dug = plan["kind"], plan["dug"]
    assert (
        set(kind[:12]) == {TRENCH} and set(kind[12:24]) == {STEPPED} and set(kind[24:49]) == {PIT}
    )
    # Trench and stepped trench where an excavator works, pits every 10 m on the steeper
    # ground, nothing steeper than the pit limit.
    assert dug[:24].all() and not dug[24:54].any() and dug[54:].all()
    assert plan["pits"] == [26, 36, 46]
    # A background end too steep for a trench is cut short, not refused.
    ends = np.array([30.0] * 3 + [40.0] * 5 + [5.0] * 20 + [40.0] * 5)
    inside = np.zeros(len(ends), bool)
    inside[8:28] = True
    plan = dig_plan(ends, inside, 1.0, search)
    assert plan["dug"][8:28].all() and not plan["dug"][:8].any() and not plan["dug"][28:].any()
    # A few metres of ground too steep for a trench, within the pit limit, between two dug
    # stretches are dug through, stepped.
    gap = np.array([5.0] * 15 + [32.0] * 3 + [5.0] * 15)
    plan = dig_plan(gap, np.ones(len(gap), bool), 1.0, search)
    assert plan["dug"].all() and set(plan["kind"][15:18]) == {STEPPED} and plan["pits"] == []
    # Ground everywhere steeper than the pit limit cannot be dug at all.
    assert dig_plan(np.full(20, 45.0), np.ones(20, bool), 1.0, search) is None


@pytest.mark.parametrize("spacing", [0.5, 1.0, 2.0])
def test_ground_steeper_than_the_pit_limit_is_never_dug_however_short_the_gap(spacing):
    """TRN-01: a short gap between two dug stretches is bridged as a stepped trench only where
    none of it is steeper than the pit limit, the slope above which ground is left undug."""

    search = _search()
    limit = search.pit_slope_deg
    side, short = int(round(15 / spacing)), max(1, int(round(3 / spacing)))
    for steep, bridged in ((limit, True), (float(np.nextafter(limit, 90.0)), False), (60.0, False)):
        slopes = np.array([5.0] * side + [steep] * short + [5.0] * side)
        plan = dig_plan(slopes, np.ones(len(slopes), bool), spacing, search)
        assert plan["dug"][side : side + short].all() == bridged
        assert plan["dug"][:side].all() and plan["dug"][side + short :].all()
        assert not (plan["dug"] & (slopes > limit)).any()
        assert plan["pits"] == []
    # One sample above the limit among pit-steep ones keeps the whole gap undug; the rest of it
    # is pitted, the steep sample neither dug nor pitted.
    slopes = np.array([5.0] * side + [32.0] * short + [50.0] + [32.0] * short + [5.0] * side)
    plan = dig_plan(slopes, np.ones(len(slopes), bool), spacing, search)
    steep = int(np.flatnonzero(slopes > limit)[0])
    assert not plan["dug"][side : side + 2 * short + 1].any()
    assert steep not in plan["pits"] and plan["pits"]
    # With no terrain between two valid stretches of the line (its samples off the ground model),
    # nothing is assumed diggable there either.
    slopes = np.array([5.0] * side + [np.nan] * short + [5.0] * side)
    plan = dig_plan(slopes, np.ones(len(slopes), bool), spacing, search)
    assert not plan["dug"][side : side + short].any()


def test_a_steep_notch_between_dug_stretches_adds_no_metres_volume_samples_or_cost(monkeypatch):
    """TRN-01: the metres, volume, samples and cost of a trench count only what it digs; a
    notch steeper than the pit limit splits it rather than being dug through."""

    from mining_pipeline.core.drilling import trench_design

    def notched(x, y):
        x = np.asarray(x, float)
        return np.where((x >= 296.0) & (x < 300.0), 60.0, 2.0) + 0.0 * np.asarray(y, float)

    monkeypatch.setattr(trench_design, "collar_slopes", lambda terrain, x, y: notched(x, y))
    model, depth = _model(_target(STRIP))
    costs = {"per_m_usd": 10.0, "per_sample_usd": 30.0, "basis": "contractor quote"}
    table, _ = _trench(model, depth, costs=costs, strike_tolerance_deg=None)
    across = table[
        (table[["start_easting", "end_easting"]].min(axis=1) < 290.0)
        & (table[["start_easting", "end_easting"]].max(axis=1) > 305.0)
        & (table.azimuth_deg % 180.0 == 90.0)
    ]
    assert len(across)
    for _index, row in across.iterrows():
        pieces = json.loads(row.pieces)
        assert len(pieces) == 2
        assert row.trench_m == pytest.approx(row.length_m - 4.0)
        assert row.stepped_m == 0.0 and row.undug_m == pytest.approx(4.0)
        assert row.trench_volume_m3 == pytest.approx(row.trench_m * 12.0)
        assert row.cost_usd == pytest.approx(row.trench_m * 10.0 + row.samples * 30.0)


def test_a_line_over_steep_ground_is_stepped_pitted_or_shortened_and_costed_as_dug():
    # The ground east of 300 m rises at 35 degrees, too steep even for pits; the block runs to
    # 350 m, so its eastern end is left undug and every trench stops at 300 m.
    def ridge(x, y):
        x = np.asarray(x, float)
        return GROUND + np.where(x > 300.0, 0.7 * (x - 300.0), 0.0) + 0.0 * np.asarray(y, float)

    model, depth = _model(_target(BLOCK), terrain=ridge)
    table, (record,) = _trench(model, depth, terrain=ridge)
    # Only the lines lying wholly on the ridge, with nothing they could dig, are refused.
    assert len(table) and 0 < record["too_steep"] < record["candidates"]
    # Nothing is dug on the ridge: every trench stops within half a slope baseline of its foot.
    assert (table[["start_easting", "end_easting"]].max(axis=1) <= 300.0 + 12.5).all()
    cut = table[table.undug_m > 0]
    assert len(cut) and cut.slope_handling.str.contains("too steep to dig").all()
    # The volume is that of the metres dug, on their ground length.
    assert (table.volume_m3 >= table.trench_m * 12.0 - 1e-6).all()


def test_ranking_follows_what_a_trench_would_settle():
    # Two competing interpretations. The west half of the block is target in one of them only,
    # the east half in both: a trench across the east crosses more target, but only one across
    # the west tells the interpretations apart.
    west = _cells(slice(10, 12), slice(10, 12), slice(4, 6))
    east = _cells(slice(12, 14), slice(10, 12), slice(4, 6))
    target = _target(west, share=0.5) | _target(east, share=1.0)
    groups = np.repeat([0, 1], REALISATIONS // 2)
    model, depth = _model(target, groups=groups)
    table, _ = _trench(model, depth, maximum_length_m=70.0)
    best = table.iloc[0]
    assert best.information_gain_nats > 0.3
    assert min(best.start_easting, best.end_easting) < 300.0
    # A trench through the east half alone, however much target it crosses, settles nothing.
    layer = TrenchLayer.build(model, depth, 3.0)
    positions = layer.lookup()[np.array([12 * 24 + 10, 12 * 24 + 11])]
    from mining_pipeline.core.drilling.information import expected_information_gain

    outcome = layer.units(positions) * 2 + layer.targets(positions)
    assert expected_information_gain(outcome, layer.weights, layer.groups, classes=2).nats == 0.0


def test_a_trench_is_laid_across_the_strike_of_the_measured_or_mapped_structure():
    model, depth = _model(_target(BLOCK))
    # Two veins near the block dipping steeply south-east, striking 045.
    measured = pd.DataFrame(
        {
            "type": ["vein", "vein", "joint"],
            "dip_direction_deg": [135.0, 137.0, 10.0],
            "dip_deg": [80.0, 78.0, 30.0],
            "easting": [300.0, 320.0, 300.0],
            "northing": [300.0, 250.0, 300.0],
            "georeference": ["recorded", "measured", "recorded"],
        }
    )
    table, (record,) = _trench(model, depth, measured=measured)
    assert record["strike_source"] == "measured attitudes"
    assert record["strike_deg"] == pytest.approx(46.0, abs=0.5)
    assert json.loads(record["strike_record"])["logged_in_trenches"] == 1
    assert (table.angle_to_strike_deg >= 60.0 - 1e-6).all()
    # Without attitudes, a mapped vein trace gives the strike.
    import geopandas as gpd

    traces = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"type": ["vein"]}, geometry=[LineString([(250, 150), (250, 400)])], crs="EPSG:32647"
    )
    table, (record,) = _trench(model, depth, traces=traces)
    assert record["strike_source"] == "mapped traces"
    assert record["strike_deg"] == pytest.approx(0.0, abs=1e-6)
    assert (table.angle_to_strike_deg >= 60.0 - 1e-6).all()


def test_a_tabular_region_is_trenched_across_its_own_strike_where_none_is_measured():
    # A vertical sheet one column wide striking north, six columns long and four layers deep.
    sheet = _cells(12, slice(8, 14), slice(2, 6))
    model, depth = _model(_target(sheet))
    across, records = _trench(model, depth)
    assert records[0]["strike_deg"] == pytest.approx(0.0, abs=1e-6)
    assert records[0]["strike_source"] == "the ground's tabular shape"
    assert (across.angle_to_strike_deg >= 60.0 - 1e-6).all()
    straight = _trench(model, depth, strike_tolerance_deg=0.0)[0]
    assert set(straight.orientation) == {"across strike"}


def test_a_shallow_near_miss_and_a_shared_anomaly_are_trenched_under_their_own_ids():
    # A near miss in the top cell, target in a quarter of the realisations; and to the north
    # ground where the IP and the soil both argue for a target though no realisation makes one.
    near = _cells(slice(4, 6), 4, 5)
    ip = np.zeros(GRID.count)
    soil = np.zeros(GRID.count)
    anomaly = _cells(slice(10, 13), slice(18, 20), 5)
    ip[anomaly], soil[anomaly] = 0.4, 0.6
    support = {"ip": (ip, np.full(GRID.count, 0.1)), "surface": (soil, np.full(GRID.count, 0.2))}
    model, depth = _model(_target(near, share=0.25), support=support)

    def grounds(layer):
        found = cell_grounds(
            model, layer, depth,
            [{"region_id": "NM01", "cells": np.flatnonzero(near), "status": "near miss"}],
            kind=NEAR_MISS_GROUND,
        )  # fmt: skip
        shared, record = shared_grounds(
            layer, _search().shared_evidence, minimum=2, maximum=6,
            taken=np.concatenate([g.columns for g in found]),
        )  # fmt: skip
        assert record["families"]["mapped veins"]["sources_absent"] == ["structure"]
        return found + shared

    table, records = _trench(model, depth, grounds=grounds)
    assert [r["ground_kind"] for r in records] == [NEAR_MISS_GROUND, SHARED_GROUND]
    assert records[1]["families"] == "IP sections; soil anomalies"
    programme = table[table.programme.astype(bool)]
    assert set(programme.trench_id) == {"TR-NM01", "TR-SA01"}
    near_row = programme[programme.trench_id == "TR-NM01"].iloc[0]
    assert near_row.crossing_fraction == pytest.approx(0.25)
    assert near_row.purpose.startswith("Tests near miss NM01, ground whose persistence came near")
    assert "NOT A TARGET" in near_row.purpose
    shared_row = programme[programme.trench_id == "TR-SA01"].iloc[0]
    # No realisation makes a target there: it tests what the surface evidence shares.
    assert shared_row.expected_target_m == 0.0 and shared_row.belief_m == 0.0
    assert "IP sections and soil anomalies argue for a target" in shared_row.purpose
    # The programme is ranked by what each trench would settle.
    assert programme.programme_rank.tolist() == [1, 2]
    assert programme.iloc[0].trench_id == "TR-NM01"


def test_a_region_whose_cells_lie_below_the_trench_s_reach_is_recorded_as_not_reached():
    deep = _cells(slice(10, 14), slice(10, 12), slice(1, 3))
    model, depth = _model(_target(deep))
    table, (record,) = _trench(model, depth)
    assert table.empty and record["status"] == "not reached"
    assert "within the trench's reach" in record["reason"]


def test_nothing_is_designed_where_the_boundary_forbids_it():
    model, depth = _model(_target(BLOCK))
    licence = box(0, 0, 600, 600).difference(box(240, 240, 360, 310))
    table, (record,) = _trench(model, depth, boundary=licence)
    assert table.empty and list(table.columns) == list(TRENCH_COLUMNS)
    assert record["status"] == "no feasible trench"
    assert record["outside_boundary"] == record["candidates"] > 0
    assert "leaving the licence or the analysis extent" in record["reason"]


def test_a_trench_counts_the_target_beside_its_region():
    # The strip, and the cell east of it, target in 40 of the realisations: too seldom for the
    # region, but a trench reads it wherever it digs.
    beside = _cells(14, 10, 5)
    target = _target(STRIP) | _target(beside, share=0.4)
    model, depth = _model(target)
    plain, _ = _trench(model, depth)
    # The best trench ends 10 m into that cell.
    assert plain.iloc[0].end_easting == pytest.approx(360.0)
    assert plain.iloc[0].expected_target_m == pytest.approx(120.0 + 4.0)


def test_the_settings_are_refused_where_they_make_no_trench():
    for changes in (
        {"reach_m": 0.0},
        {"maximum_slope_deg": 95.0},
        {"stepped_slope_deg": 15.0},
        {"pit_slope_deg": 25.0},
        {"strike_tolerance_deg": 120.0},
        {"options_per_region": 0},
        {"trench_id_prefix": "TR 1"},
        {"shared_evidence": {"IP": {"lines": ["ip"]}}},
    ):
        with pytest.raises(ValueError):
            TrenchSearch.declared(changes)
    assert TrenchSearch.declared(None) == TrenchSearch()
    assert TrenchSearch.declared({"reach_m": 2.0, "basis": "why"}).reach_m == 2.0


# ---- trenches along a ground's strike ------------------------------------------------------------

#: Attitudes of a vein striking north, which gives the sheets below their strike.
NORTH_VEIN = pd.DataFrame(
    {
        "type": ["vein", "vein"],
        "dip_direction_deg": [90.0, 90.0],
        "dip_deg": [80.0, 80.0],
        "easting": [310.0, 110.0],
        "northing": [300.0, 120.0],
        "georeference": ["recorded", "recorded"],
    }
)


class _NoVehicle:
    """A vehicle reach that reaches no line."""

    def line_refusal(self, line):
        return "unreachable"

    def line_fields(self, line):
        return {"reachable": False, "route_length_m": float("nan")}


def _along(bits, *, short=False, boundary=None, reach=None, measured=NORTH_VEIN, **changes):
    """Trenches across a near-miss sheet one column wide running north from 100 m north, 50 m
    (two rows) per entry of ``bits``, each 50 m target in the realisations whose number has that
    entry's bit set, or, for an entry that is a list, in the realisations it lists; each
    realisation is its own interpretation, so a trench across a stretch reads its bit. With
    ``short``, a second sheet 50 m long beside it. The table and the grounds' records by id."""

    r = np.arange(REALISATIONS)
    target = np.zeros((REALISATIONS, GRID.count), bool)
    for n, bit in enumerate(bits):
        stretch = _cells(12, slice(4 + 2 * n, 6 + 2 * n), slice(2, 6))
        where = np.isin(r, bit) if isinstance(bit, list) else ((r >> bit) & 1).astype(bool)
        target[where] |= stretch[None, :]
    sheet = _cells(12, slice(4, 4 + 2 * len(bits)), slice(2, 6))
    regions = [{"region_id": "NM01", "cells": np.flatnonzero(sheet), "status": "near miss"}]
    if short:
        stub = _cells(4, slice(4, 6), slice(2, 6))
        target[(r & 1).astype(bool)] |= stub[None, :]
        regions.append({"region_id": "NM02", "cells": np.flatnonzero(stub), "status": "near miss"})
    model, depth = _model(target, groups=r)
    changes.setdefault("minimum_information_nats", 0.0001)
    search = _search(strike_tolerance_deg=0.0, **changes)
    layer = TrenchLayer.build(model, depth, search.reach_m)
    table, records = design_trenches(
        layer, cell_grounds(model, layer, depth, regions, kind=NEAR_MISS_GROUND), terrain=_flat,
        boundary=box(0, 0, 600, 600) if boundary is None else boundary, search=search,
        dilation_cells=0, information_samples=256, measured=measured, reach=reach,
    )  # fmt: skip
    return table, {record["ground_id"]: record for record in records}


def _programme(table, ground="NM01"):
    chosen = table[table.programme.astype(bool) & (table.region_id == ground)]
    return chosen.sort_values("along_strike_m").reset_index(drop=True)


#: A sheet 300 m along its strike whose every 50 m tells something of its own.
SIX = [0, 1, 2, 3, 4, 5]


def test_a_long_ground_is_trenched_along_its_strike_and_a_short_one_once():
    table, records = _along(SIX, short=True)
    long, short = _programme(table, "NM01"), _programme(table, "NM02")
    # Every station 50 m apart (the follow-up stage's spacing) where a line still crosses the
    # 300 m sheet is taken: each reads 50 m of it the others do not.
    assert records["NM01"]["strike_length_m"] == pytest.approx(300.0)
    assert records["NM01"]["stations"] == len(long) == 6
    assert np.allclose(np.diff(long.along_strike_m), 50.0)
    assert np.allclose(long.azimuth_deg, 90.0) and np.allclose(np.diff(long.start_northing), 50.0)
    assert (long.added_information_nats >= 0.0001).all()
    assert "6 trenches 50 m apart along its 300 m strike length" in records["NM01"]["count_reason"]
    assert "enough to test its continuity along strike" in records["NM01"]["count_reason"]
    # A 50 m sheet has no second station 50 m along it.
    assert len(short) == 1 and records["NM02"]["stations"] == 1
    assert records["NM02"]["count_reason"].endswith(
        "no line 50 m along strike from its first trench still crosses it"
    )
    # The programme ranks every trench by what it adds to its ground's trenches chosen before it.
    programme = table[table.programme.astype(bool)].sort_values("programme_rank")
    assert list(programme.programme_rank) == list(range(1, 8))
    assert programme.added_information_nats.round(4).is_monotonic_decreasing
    second = long[long.ground_trench == 2].iloc[0]
    assert "It is trench 2 of the 6 across NM01 along its strike" in second.purpose
    assert "to test the ground's continuity" in second.purpose


def test_the_further_trenches_are_named_after_the_first_in_order_along_the_strike():
    table, records = _along(SIX)
    long = _programme(table)
    first = long[long.ground_trench == 1].iloc[0]
    assert first.trench_id == "TR-NM01" and first.design_id == "NM01-TR01"
    assert first.along_strike_m == 0.0 and first.option_rank == 1
    further = long[long.ground_trench > 1]
    assert list(further.ground_trench) == list(range(2, 7))
    assert list(further.trench_id) == [f"TR-NM01-{n}" for n in range(2, 7)]
    options = records["NM01"]["options"]
    assert list(further.design_id) == [f"NM01-TR{options + n - 1:02d}" for n in range(2, 7)]
    assert further.option_rank.isna().all()
    assert records["NM01"]["programme_trench"] == "TR-NM01"
    assert records["NM01"]["programme_trenches"] == "; ".join(long.trench_id)


def test_the_count_stops_where_the_next_trench_would_add_less_than_the_minimum():
    # Every 50 m of this sheet tells the same as every other: once one trench reads it, the next
    # adds nothing.
    table, records = _along([0] * 6, minimum_information_nats=0.01)
    record = records["NM01"]
    assert len(_programme(table)) == 1 and record["stations"] > 1
    assert "would add 0.0000 nats" in record["count_reason"]
    assert (
        "to what the first tells, below the 0.01 nats a trench must add" in record["count_reason"]
    )
    assert "too few to test its continuity along strike (at least 2)" in record["count_reason"]
    # The same sheet whose stretches each tell their own gets a trench at every station.
    table, records = _along(SIX, minimum_information_nats=0.01)
    assert len(_programme(table)) == records["NM01"]["stations"]


def test_a_ground_with_a_second_station_gets_the_continuity_floor():
    # The first 50 m of this sheet tells which half of the interpretations holds (0.69 nats);
    # the next two each single out one interpretation, adding about 0.05 nats, under a tenth of
    # what the first tells but above the minimum.
    table, records = _along([0, [7], [13]])
    long, record = _programme(table), records["NM01"]
    first = long[long.ground_trench == 1].iloc[0]
    assert record["stations"] == 3 and len(long) == 2
    second = long[long.ground_trench == 2].iloc[0]
    assert 0.0001 <= second.added_information_nats < 0.1 * first.information_gain_nats
    reason = record["count_reason"]
    assert reason.startswith(
        "2 trenches 50 m apart along its 150 m strike length, enough to test its continuity "
        "along strike (at least 2); the count ends at the continuity floor: the next trench"
    )
    assert "under the 0.0693 nats a trench beyond the continuity floor must add" in reason
    assert reason.endswith(
        f"; {second.trench_id} ({second.added_information_nats:.4f} nats) is taken for the "
        "continuity floor, though under the 0.0693 nats a trench beyond it must add"
    )
    # A count the floor raised ends at the floor when the stations run out after it, too.
    table, records = _along([0, [7]])
    assert len(_programme(table)) == records["NM01"]["stations"] == 2
    assert (
        "; the count ends at the continuity floor: the one other station where a line crosses it "
        "is taken; TR-NM01-2" in records["NM01"]["count_reason"]
    )
    # A cap below the floor holds.
    table, _ = _along([0, [7], [13]], maximum_per_ground=1)
    assert len(_programme(table)) == 1


def test_beyond_the_floor_a_trench_must_add_a_share_of_what_the_first_tells():
    from mining_pipeline.core.drilling.trench_settings import trench_bases

    # Three stretches that each tell their own half of the interpretations, then two that each
    # single out one interpretation, adding under a tenth of what the first tells.
    table, records = _along([0, 1, 2, [7], [13]])
    long, record = _programme(table), records["NM01"]
    assert record["stations"] == 5 and len(long) == 3
    assert (long.added_information_nats > 0.6).all()
    assert "; the count ends at the share of the first: the next trench" in record["count_reason"]
    assert (
        "to what the 3 before it tell, under the 0.0693 nats a trench beyond the continuity floor "
        "must add, 0.1 of the 0.6931 nats its first tells alone" in record["count_reason"]
    )
    assert "taken for the continuity floor" not in record["count_reason"]
    # Two trenches that each clear the share end at the share, not the floor: the floor raised
    # nothing.
    table, records = _along([0, 1, [7]])
    assert len(_programme(table)) == 2
    assert "; the count ends at the share of the first: the next" in records["NM01"]["count_reason"]
    # With no share asked, every station that adds at least the minimum is taken.
    table, records = _along([0, 1, 2, [7], [13]], minimum_share_of_first=0.0)
    assert len(_programme(table)) == 5
    assert "the count ends with the stations exhausted" in records["NM01"]["count_reason"]
    assert TrenchSearch().minimum_share_of_first == 0.1
    assert "judgement" in trench_bases()["minimum_share_of_first"].lower()
    for share in (1.0, -0.1, float("nan")):
        with pytest.raises(ValueError, match="share of the first trench"):
            TrenchSearch.declared({"minimum_share_of_first": share})


def test_a_ground_with_no_strike_keeps_its_one_trench():
    model, depth = _model(_target(BLOCK))
    table, (record,) = _trench(model, depth)
    chosen = table[table.programme.astype(bool)]
    assert len(chosen) == 1 and record["strike_deg"] is None
    assert chosen.iloc[0].trench_id == "TR-01" and chosen.iloc[0].ground_trench == 1
    assert record["programme_trench"] == record["programme_trenches"] == "TR-01"
    assert record["count_reason"] == (
        "no strike is known, so it is crossed by one trench, which tests its width"
    )
    assert "along its strike" not in chosen.iloc[0].purpose
    assert table[~table.programme.astype(bool)].ground_trench.isna().all()


def test_trenches_along_the_strike_keep_the_boundary_and_are_kept_and_flagged_unreached():
    table, records = _along(SIX, boundary=box(0, 0, 600, 260))
    long = _programme(table)
    assert 1 < len(long) < records["NM01"]["stations"]
    assert (long[["start_northing", "end_northing"]] <= 260.0).all().all()
    assert "3 leaving the licence or the analysis extent" in records["NM01"]["count_reason"]
    # Where no vehicle reaches any line, the ground's first trench is kept and flagged (the
    # owner's decision of 8 December 2026), and so is every trench along its strike.
    table, records = _along(SIX, reach=_NoVehicle())
    long = _programme(table)
    assert records["NM01"]["fallback"] and len(long) == 6
    assert (long.status == "proposed, no accessible site").all()
    assert (long.site_flag == "unreachable").all() and not long.reachable.any()


def test_a_declared_cap_or_budget_ends_a_ground_s_count():
    table, records = _along(SIX, maximum_per_ground=2)
    assert len(_programme(table)) == 2
    assert records["NM01"]["count_reason"].endswith("designs.trenches.maximum_per_ground allows 2")
    costs = {"per_m_usd": 10.0, "basis": "test"}
    table, records = _along(SIX, costs=costs, budget_usd=2000.0)
    long = _programme(table)
    assert len(long) == 4 and long.cost_usd.sum() <= 2000.0
    assert "past its budget of USD 2,000 (USD 1,800 already)" in records["NM01"]["count_reason"]
    for changes, refusal in (
        ({"maximum_per_ground": 0}, "at least one trench"),
        ({"budget_usd": 1000.0}, "needs a trench price"),
        ({"budget_usd": -1.0, "costs": costs}, "nonnegative"),
        ({"exploration_stage": "regional"}, "none of the stages"),
        ({"stage_spacing_m": {"follow-up": 0.0}}, "must be positive"),
        ({"continuity_trenches": 1}, "at least two trenches"),
    ):
        with pytest.raises(ValueError, match=refusal):
            TrenchSearch.declared(changes)


def test_the_spacing_is_the_stage_of_work_s_from_the_processing_standard():
    from mining_pipeline.core.drilling.trench_settings import trench_bases
    from mining_pipeline.core.processing_standard import operation_standard

    standard = operation_standard("drilling.calculate")["designs?"]["trenches"]
    assert standard["stage_spacing_m"] == {"reconnaissance": 200.0, "follow-up": 50.0,
                                           "detailed": 25.0}  # fmt: skip
    assert TrenchSearch().exploration_stage == "follow-up"
    assert TrenchSearch().strike_spacing_m == 50.0 and TrenchSearch().continuity_trenches == 2
    detailed = TrenchSearch.declared({"exploration_stage": "detailed", "basis": "test"})
    assert detailed.strike_spacing_m == 25.0
    bases = trench_bases()
    assert "Evidence of Mineral Contents) Rules 2015" in bases["stage_spacing_m"]
    assert "TsNIGRI (1991" in bases["stage_spacing_m"] and "JORC" in bases["stage_spacing_m"]
    assert "judgement" in bases["exploration_stage"].lower()
    assert "TsNIGRI" in bases["continuity_trenches"]
    # A detailed stage lays its stations 25 m apart along the same sheet; the count stays by
    # value: a second line across a 50 m stretch another trench reads adds nothing.
    table, records = _along(SIX, exploration_stage="detailed")
    along = _programme(table).along_strike_m
    assert records["NM01"]["stations"] == 12 and len(along) == 6
    assert np.allclose(along % 25.0, 0.0) and not np.allclose(along % 50.0, 0.0)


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
            "trenches": {
                "trench_id_prefix": "NTTR",
                "minimum_information_nats": 0.0,
                "basis": "synthetic",
            },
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


def _designed(tmp_path, target):
    from mining_pipeline.engine.workflows.drill_targeting import design_programme
    from mining_pipeline.engine.workflows.drill_trenches import trench_programme

    ctx, targets = _stage(tmp_path, target)
    designs = design_programme(ctx, SimpleNamespace(records=[]), targets)  # ty: ignore[invalid-argument-type]
    found = trench_programme(ctx, targets, designs, [])
    return ctx, designs, found


def test_a_run_whose_regions_are_all_trench_targets_designs_no_hole_but_its_trenches(tmp_path):
    import geopandas as gpd

    ctx, designs, found = _designed(tmp_path, _target(BLOCK))
    assert designs["programme"].empty
    out = ctx.output / "06_designs"
    coverage = pd.read_csv(out / "Search_Coverage.csv")
    assert coverage.status.tolist() == ["trench_target"]
    summary = json.loads((out / "Designs_Summary.json").read_text(encoding="utf-8"))
    assert summary["designs"] == 0 and summary["trench_targets"] == ["TV01"]
    trenches = summary["trenches"]
    assert [t["trench_id"] for t in trenches["programme"]] == ["NTTR-01"]
    assert trenches["regions"][0]["status"] == "trenched"
    assert trenches["regions"][0]["region_id"] == trenches["regions"][0]["ground_id"] == "TV01"
    assert set(trenches["basis"]) >= set(trenches["settings"]) - {"costs_basis", "section_m2",
                                                                  "pit_m3"}  # fmt: skip
    assert trenches["declared_basis"] == "synthetic" and trenches["costs_declared"] is False
    assert trenches["files"] == [
        "Trench_Designs.csv", "Trench_Grounds.csv", "Trench_Layer.npz", "Trench_Designs.gpkg",
    ]  # fmt: skip
    table = pd.read_csv(out / "Trench_Designs.csv")
    assert table.programme.sum() == 1 and len(table) == 3
    lines = gpd.read_file(out / "Trench_Designs.gpkg", layer="trench_designs")
    assert len(lines) == 3 and lines.crs.to_epsg() == 32647
    grounds = pd.read_csv(out / "Trench_Grounds.csv")
    assert grounds.ground_id.tolist() == ["TV01"] and grounds.programme_trench[0] == "NTTR-01"
    assert found["programme"].trench_id.tolist() == ["NTTR-01"]
    assert any(
        note.startswith("Trench designs (Trench_Designs.csv): NTTR-01") for note in ctx.notes
    )
    assert any("No trench cost is declared" in note for note in ctx.notes)


def test_a_finished_run_is_trenched_again_from_its_stored_layer(tmp_path):
    import shutil

    from mining_pipeline.engine.workflows.drill_context import Context
    from mining_pipeline.engine.workflows.drill_trenches import retrench

    ctx, _, found = _designed(tmp_path, _target(BLOCK))
    again = tmp_path / "again"
    (again / "06_designs").mkdir(parents=True)
    shutil.copy(ctx.output / "06_designs" / "Trench_Layer.npz", again / "06_designs")
    spec = json.loads(json.dumps(ctx.spec))
    spec["designs"]["trenches"]["trench_id_prefix"] = "AJTR"
    later = Context(
        spec=spec, spec_dir=ctx.spec_dir, output=again, rng=np.random.default_rng(0),
        terrain=ctx.terrain, grid=ctx.grid, ground=ctx.ground, extent=ctx.extent,
    )  # fmt: skip
    redone = retrench(later)
    first, second = found["programme"].iloc[0], redone["programme"].iloc[0]
    assert second.trench_id == "AJTR-01"
    assert (second.start_easting, second.end_easting) == (first.start_easting, first.end_easting)
    assert second.information_gain_nats == first.information_gain_nats
    assert any("stored trench layer" in note for note in later.notes)
    # A changed reach needs the targets stage again.
    spec["designs"]["trenches"]["reach_m"] = 2.0
    with pytest.raises(ValueError, match="targets"):
        retrench(later)


def test_a_run_with_no_region_writes_an_empty_trench_table(tmp_path):
    ctx, _, _ = _designed(tmp_path, np.zeros((REALISATIONS, GRID.count), bool))
    out = ctx.output / "06_designs"
    table = pd.read_csv(out / "Trench_Designs.csv")
    assert table.empty and list(table.columns) == list(TRENCH_COLUMNS)
    assert not (out / "Trench_Designs.gpkg").exists()
    summary = json.loads((out / "Designs_Summary.json").read_text(encoding="utf-8"))
    assert summary["trenches"]["programme"] == [] and summary["trenches"]["regions"] == []


def test_a_trench_that_would_settle_nothing_is_considered_and_not_proposed():
    from mining_pipeline.core.drilling.trench_design import CONSIDERED
    from mining_pipeline.engine.workflows.drill_trenches import _note

    # The near miss is target only in the first interpretation's realisations, so a trench
    # across it tells the two apart. No realisation makes a target in the shared anomaly, so
    # its channel samples would settle nothing (Nogoon Tolgoi, 24 November 2026).
    near = _cells(slice(4, 6), 4, 5)
    ip = np.zeros(GRID.count)
    soil = np.zeros(GRID.count)
    anomaly = _cells(slice(10, 13), slice(18, 20), 5)
    ip[anomaly], soil[anomaly] = 0.4, 0.6
    support = {"ip": (ip, np.full(GRID.count, 0.1)), "surface": (soil, np.full(GRID.count, 0.2))}
    groups = np.repeat([0, 1], REALISATIONS // 2)
    model, depth = _model(_target(near, share=0.25), groups=groups, support=support)

    def grounds(layer):
        found = cell_grounds(
            model, layer, depth,
            [{"region_id": "NM01", "cells": np.flatnonzero(near), "status": "near miss"}],
            kind=NEAR_MISS_GROUND,
        )  # fmt: skip
        shared, _ = shared_grounds(
            layer, _search().shared_evidence, minimum=2, maximum=6,
            taken=np.concatenate([g.columns for g in found]),
        )  # fmt: skip
        return found + shared

    search = TrenchSearch()
    assert search.minimum_information_nats == pytest.approx(0.0001)
    table, records = _trench(model, depth, grounds=grounds, minimum_information_nats=0.0001)
    near_record, shared_record = records
    assert near_record["status"] == "trenched" and near_record["programme_trench"] == "TR-NM01"
    assert shared_record["status"] == CONSIDERED and not shared_record["programme_trench"]
    assert "would settle nothing in the models" in shared_record["reason"]
    assert (
        "expected to tell nothing about the competing interpretations (information gain "
        "0.0000 nats" in shared_record["reason"]
    )
    assert "crosses target in 0.00 of the plausible models" in shared_record["reason"]
    # Its lines stay in the table, none of them in the programme, with the reason.
    programme = table[table.programme.astype(bool)]
    assert programme.trench_id.tolist() == ["TR-NM01"]
    assert programme.status.tolist() == ["proposed"]
    assert set(table[table.region_id == "NM01"].status) == {"proposed", "option"}
    considered = table[table.region_id == "SA01"]
    assert len(considered) and set(considered.status) == {CONSIDERED}
    assert not considered.programme.astype(bool).any()
    assert considered.trench_id.eq("").all()
    assert considered.purpose.str.startswith("Considered, not proposed: its best trench").all()
    # The run's note says so.
    note = _note(programme, records, search)
    assert "SA01 (shared anomaly) is considered, not proposed: its best trench" in note
    # With no minimum the shared anomaly is trenched, as before the owner's decision.
    table, records = _trench(model, depth, grounds=grounds, minimum_information_nats=0.0)
    assert records[1]["status"] == "trenched"
    assert set(table[table.programme.astype(bool)].trench_id) == {"TR-NM01", "TR-SA01"}
    with pytest.raises(ValueError, match="minimum information"):
        TrenchSearch(minimum_information_nats=-1.0)


def test_on_a_known_plane_a_trench_measures_its_ground_only_when_read_bilinearly(tmp_path):
    """TRN-02 (audit of 13cc647d): trenches laid on a 17 degree plane rising east, stored at 30 m
    cells, on the surface the sites stand on (``collar_sites.declared_sites``). Read
    bilinearly (``designs.search.bilinear_terrain``), every trench's ground length is its dug
    length times the plane's secant along its azimuth, and its ends stand at the plane's height.
    Read from the cell holding each point, the method of record, a line rising across the plane
    climbs a riser at every cell edge and measures more ground than there is."""

    import math

    from rasterio.transform import from_origin

    from mining_pipeline.core.drilling.collar_sites import declared_sites, extent_terrain
    from tests.helpers.rasters import write_raster

    cell, cells, rise = 30.0, 40, math.tan(math.radians(17.0))
    path = tmp_path / "plane.tif"
    write_raster(
        path, np.tile(GROUND + rise * (np.arange(cells) + 0.5) * cell, (cells, 1)),
        crs="EPSG:32647", transform=from_origin(0, cells * cell, cell, cell),
    )  # fmt: skip
    base = extent_terrain({"terrain": path, "epsg": 32647}, lambda named: named)
    model, depth = _model(_target(BLOCK))

    def trenches(bilinear):
        spec = {"epsg": 32647, "designs": {"search": {"bilinear_terrain": bilinear}}}
        terrain = declared_sites(spec, resolve=lambda named: named, base=base).terrain
        table, _ = _trench(model, depth, terrain=terrain)
        assert len(table)
        secant = np.hypot(1.0, rise * np.sin(np.radians(table.azimuth_deg.to_numpy(float))))
        return table, table.length_m.to_numpy(float) * secant

    smooth, plane = trenches(True)
    np.testing.assert_allclose(smooth.ground_length_m, plane, rtol=1e-6)
    np.testing.assert_allclose(smooth.start_rl_m, GROUND + rise * smooth.start_easting, atol=1e-4)
    np.testing.assert_allclose(smooth.end_rl_m, GROUND + rise * smooth.end_easting, atol=1e-4)

    stepped, plane = trenches(False)
    across = np.abs(np.sin(np.radians(stepped.azimuth_deg.to_numpy(float)))) > 0.5
    assert across.any()
    assert (stepped.ground_length_m.to_numpy(float)[across] > 1.05 * plane[across]).all()
