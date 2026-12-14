"""Candidate surveys over the ground that came close to a target and what each would change
(``core.drilling.survey_design``, ``core.drilling.survey_value``), and the designs stage that
writes them (``engine.workflows.drill_surveys``)."""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest
from shapely.geometry import LineString, box

from mining_pipeline.core.drilling.survey_design import (
    EDWARDS_MEDIAN_DEPTH,
    GridGround,
    IPLines,
    MagneticInfill,
    SoilInfill,
    SurveySearch,
    focus_regions,
    ip_candidates,
    ip_readings,
    magnetic_candidates,
    soil_candidates,
)
from mining_pipeline.core.drilling.survey_value import (
    Economics,
    SurveyReading,
    prepare_valuation,
    survey_reading,
    survey_results,
    value_survey,
)
from mining_pipeline.core.economics.deposit_value import Decision
from mining_pipeline.core.interpretation.target_model import (
    PackedTargets,
    PersistenceRule,
    RealisationSet,
    SourceModel,
)
from mining_pipeline.core.interpretation.volume_stack import BeliefLayer, VoxelGrid

GRID = VoxelGrid(origin=(0.0, 0.0, 0.0), cell=25.0, shape=(24, 24, 8))
#: The ground stands 2.5 m above the top cells' centres: cell k's centre lies 2.5 + 25 (7 - k) m
#: down.
GROUND = 190.0
REALISATIONS = 400
RULE = PersistenceRule(0.01, 0.95)
BAR, MINIMUM = 0.3, 8


def _cells(i, j, k) -> np.ndarray:
    mask = np.zeros(GRID.shape, bool)
    mask[i, j, k] = True
    return mask.ravel()


#: A near miss: 3 by 2 columns, two layers 27.5 and 52.5 m down, 12 cells, a target in a quarter
#: of the realisations (persistence 0.25 against the bar of 0.3).
NEAR = _cells(slice(10, 13), slice(10, 12), slice(5, 7))
SHARE = 0.25


def _model(target: np.ndarray, draws=None) -> tuple[RealisationSet, np.ndarray]:
    count = len(target)
    packed = PackedTargets.empty(count, GRID.count)
    for row in range(count):
        packed.set_row(row, target[row])
    _, _, z = GRID.centres()
    depth = np.broadcast_to(GROUND - z, GRID.shape).ravel().copy()
    weights = np.full(count, 1.0 / count)
    persistence = weights @ target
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
        draws=draws or {},
    )
    return model, depth


def _near_miss(share: float = SHARE):
    target = np.zeros((REALISATIONS, GRID.count), bool)
    target[: int(share * REALISATIONS)] |= NEAR[None, :]
    return _model(target)


def _focus(model, depth, regions=()):
    focus, _ = focus_regions(
        model, depth, floor=0.1, dilation=1, regions=list(regions), undecided=[], maximum=6
    )
    return focus


def _valuation(model, focus, *, scenarios=1024, readings=40, economics=None):
    return prepare_valuation(
        model,
        focus,
        bar=BAR,
        minimum_cells=MINIMUM,
        rule=RULE,
        evaluation_floor=0.01,
        maximum_cells=20000,
        scenarios=scenarios,
        readings=readings,
        seed=(1, 93),
        economics=economics,
    )


def _ip(**changes) -> IPLines:
    """A dipole-dipole line of 25 m dipoles to n = 6, 500 m long, reading 25 m either side."""

    from dataclasses import replace

    line = IPLines(
        array="dipole-dipole",
        electrode_spacing_m=25.0,
        maximum_n=6,
        length_m=500.0,
        lateral_support_m=25.0,
    )
    return replace(line, **changes)


def _reading(model, reliability=0.6, base_rate=0.1) -> SurveyReading:
    return SurveyReading("ip", reliability, base_rate, np.ones(model.count, bool))


#: An east-west line along row j = 10.5 (northing 262.5 m), crossing the near miss, and one 200 m
#: north of it, which reads no cell any realisation holds.
CROSSING = LineString([(50.0, 262.5), (550.0, 262.5)])
MISSING = LineString([(50.0, 462.5), (550.0, 462.5)])


def test_edwards_depth_of_investigation_shallows_toward_the_line_ends():
    ip = _ip(electrode_spacing_m=100.0, maximum_n=8, length_m=1500.0)
    # Edwards (1977) via Loke's Table 2.1: 2.236 a at n = 8 for the dipole-dipole.
    assert ip.depth == pytest.approx(223.6)
    assert EDWARDS_MEDIAN_DEPTH["pole-dipole"][7] == 3.247
    # n = 8 needs (8 + 2) a = 1000 m of active electrodes, centred: 500 m from either end.
    depths = ip.depth_along(np.array([0.0, 100.0, 300.0, 500.0, 750.0, 1450.0]), 1500.0)
    assert depths[0] == 0.0
    assert depths[1] == 0.0  # 2 x 100 / 100 - 2 = 0: no separation fits yet
    assert depths[2] == pytest.approx(100 * EDWARDS_MEDIAN_DEPTH["dipole-dipole"][3])
    assert depths[3] == pytest.approx(223.6)
    assert depths[4] == pytest.approx(223.6)
    assert depths[5] == 0.0
    # A declared depth scales the profile.
    declared = _ip(
        electrode_spacing_m=100.0, maximum_n=8, length_m=1500.0, depth_of_investigation_m=150.0
    )
    assert declared.depth_along(np.array([750.0]), 1500.0)[0] == pytest.approx(150.0)


def test_the_ground_in_question_is_each_group_of_cells_at_or_above_the_floor():
    model, depth = _near_miss()
    (focus,) = _focus(model, depth)
    assert focus.focus_id == "F01" and focus.status == "near miss"
    assert set(focus.cells) == set(np.flatnonzero(NEAR))
    assert focus.persistence_max == pytest.approx(SHARE)
    # Grown by a cell in every direction, within the ground.
    assert len(focus.grown) > len(focus.cells) and set(focus.cells) <= set(focus.grown)
    assert focus.depth_top_m == pytest.approx(15.0) and focus.depth_bottom_m == pytest.approx(65.0)


def test_a_line_crossing_the_near_miss_is_worth_more_than_one_that_misses_it():
    model, depth = _near_miss()
    focus = _focus(model, depth)
    ground = GridGround(GRID, depth, depth > 0)
    ip = _ip()
    valuation = _valuation(model, focus)
    reading = _reading(model)
    crossing = value_survey(valuation, model, ip_readings(CROSSING, ground, ip), reading, "F01")
    missing = value_survey(valuation, model, ip_readings(MISSING, ground, ip), reading, "F01")
    assert crossing["information_gain_nats"] > 0.05
    assert crossing["p_focus_changes"] > 0.1
    # The crossing line can lift the near miss over the bar: in the scenarios where its
    # readings support, the realisations holding it carry the weight.
    assert crossing["p_focus_target_after"] == crossing["p_focus_changes"]
    assert crossing["focus_peak_after_p90"] > BAR > crossing["focus_peak_after_p10"]
    assert missing["information_gain_nats"] == pytest.approx(0.0, abs=1e-12)
    assert missing["p_focus_changes"] == 0.0
    assert missing["focus_peak_after_p50"] == pytest.approx(SHARE)
    assert not crossing["focus_target_now"]


def test_a_source_with_no_reliability_gives_a_survey_no_value():
    model, depth = _near_miss()
    focus = _focus(model, depth)
    ground = GridGround(GRID, depth, depth > 0)
    readings = ip_readings(CROSSING, ground, _ip())
    found = value_survey(_valuation(model, focus), model, readings, _reading(model, 0.0), "F01")
    assert found["information_gain_nats"] == pytest.approx(0.0, abs=1e-12)
    assert found["p_focus_changes"] == 0.0 and found["p_regions_change"] == 0.0
    assert found["focus_peak_change_mean_abs"] == pytest.approx(0.0, abs=1e-6)


def test_the_readings_follow_the_channel_and_the_reweighting_keeps_the_persistence_on_average():
    model, depth = _near_miss()
    focus = _focus(model, depth)
    ground = GridGround(GRID, depth, depth > 0)
    readings = ip_readings(CROSSING, ground, _ip())
    valuation = _valuation(model, focus, scenarios=20000)
    reading = _reading(model, 0.5, 0.2)
    results = survey_results(valuation, model, readings, reading)
    truth = results.flags[valuation.realisation]
    observed = results.observed.astype(bool)
    on, off = reading.channel.on_target, reading.channel.off_target
    assert on == pytest.approx(0.2 + 0.5 * 0.8)
    # A reading supports at the channel's chance on the realisation's target and off it.
    assert observed[truth].mean() == pytest.approx(on, abs=0.01)
    assert observed[~truth].mean() == pytest.approx(off, abs=0.01)
    # Bayes' rule moves no cell's persistence on average over the results it draws.
    near = np.flatnonzero(NEAR)
    after = (
        results.after[results.which] @ valuation.targets[:, np.searchsorted(valuation.cells, near)]
    )
    assert after.mean() == pytest.approx(SHARE, abs=0.01)


def test_a_realisation_whose_source_says_nothing_cannot_show_its_target():
    model, depth = _near_miss()
    silent = np.zeros(GRID.count)
    loud = np.where(NEAR, 0.3, 0.0)
    against = np.where(~NEAR & (depth > 0), 0.3, 0.0)
    source = SourceModel(
        "magnetics",
        [
            BeliefLayer("core", "magnetics", "volume", loud, against),
            BeliefLayer("non-magnetic", "magnetics", "volume", silent, silent),
        ],
        np.array([0.5, 0.5]),
        ["core", "non-magnetic"],
    )
    draws = {"magnetics": np.arange(REALISATIONS) % 2}
    model = _model(np.asarray(model.target), draws)[0]
    reading = survey_reading(
        "magnetics",
        model,
        source,
        reliability=None,
        base_rate=None,
        run_reliability=0.3,
        reliability_basis="declared",
    )
    assert reading.reliability == 0.3
    # The base rate is the share of the cells the source sees that it supports.
    seen = (depth > 0).sum()
    assert reading.base_rate == pytest.approx(NEAR.sum() / seen)
    # Half the realisations draw the reading that commits nothing: the survey cannot see their
    # target.
    assert reading.visible.tolist() == (np.arange(REALISATIONS) % 2 == 0).tolist()
    assert reading.record["realisations_that_cannot_show_their_target"] == pytest.approx(0.5)


def test_the_economics_values_a_survey_that_can_turn_the_decision_to_go():
    model, depth = _near_miss()
    focus = _focus(model, depth)
    ground = GridGround(GRID, depth, depth > 0)
    held = np.arange(REALISATIONS) < SHARE * REALISATIONS
    economics = Economics(
        value_usd=np.where(held, 200e6, 0.0),
        paying=held.astype(float),
        not_valued=np.zeros(REALISATIONS),
        rule=Decision(
            resource_floor=0.3, margin=0.1, exploration_floor=0.1, minimum_value_usd=50e6
        ),
    )
    valuation = _valuation(model, focus, economics=economics)
    readings = ip_readings(CROSSING, ground, _ip())
    found = value_survey(valuation, model, readings, _reading(model), "F01")
    # Now: P(economic) 0.25 is below the go floor of 0.4, so the ground is not drilled.
    assert found["decision_now"] == "undecided"
    # Readings that support turn the decision to go, worth the value less the minimum.
    assert found["p_decision_changes"] > 0.1
    assert found["value_of_information_usd"] > 5e6
    assert found["value_of_information_se_usd"] < found["value_of_information_usd"] / 3
    # A survey that cannot read the target is worth nothing.
    blind = value_survey(valuation, model, readings, _reading(model, 0.0), "F01")
    assert blind["value_of_information_usd"] == 0.0 and blind["p_decision_changes"] == 0.0


def test_a_decided_target_can_fall_below_the_bar_after_a_survey():
    target = np.zeros((REALISATIONS, GRID.count), bool)
    target[: int(0.45 * REALISATIONS)] |= NEAR[None, :]
    model, depth = _model(target)
    region = {"region_id": "TV01", "cells": np.flatnonzero(NEAR)}
    (focus,) = _focus(model, depth, [region])
    assert focus.status == "target" and focus.holds == ("TV01",)
    ground = GridGround(GRID, depth, depth > 0)
    valuation = _valuation(model, [focus])
    assert valuation.held_now.tolist() == [True]
    found = value_survey(
        valuation, model, ip_readings(CROSSING, ground, _ip()), _reading(model), "F01"
    )
    assert found["focus_target_now"]
    assert found["p_region_lost"] > 0.2
    assert found["p_focus_changes"] == pytest.approx(1.0 - found["p_focus_target_after"])


def _line(azimuth_deg: float, length: float = 400.0, *, reverse: bool = False) -> LineString:
    import math

    end = (
        length * math.sin(math.radians(azimuth_deg)),
        length * math.cos(math.radians(azimuth_deg)),
    )
    ends = [(300.0, 300.0), (300.0 + end[0], 300.0 + end[1])]
    return LineString(ends[::-1] if reverse else ends)


def test_existing_lines_whose_directions_cancel_give_no_parallel_direction():
    """GEO-08: one north and one east line of equal length have no mean axis; rounding once
    chose 45 or 135 degrees by which end a line was drawn from."""

    from mining_pipeline.core.drilling.survey_design import _lines_azimuth

    for turn in (0.0, 17.0, 60.0):
        crossed = [_line(turn), _line(turn + 90.0)]
        assert _lines_azimuth(crossed) is None
        assert _lines_azimuth([crossed[0], _line(turn + 90.0, reverse=True)]) is None
        assert _lines_azimuth(crossed[::-1]) is None
    # Each line counts once, whatever its length, as the candidates have always read them.
    assert _lines_azimuth([_line(30.0), _line(120.0, length=100.0)]) is None
    assert _lines_azimuth([_line(30.0), _line(50.0, length=100.0)]) == pytest.approx(40.0)
    assert _lines_azimuth([_line(170.0, reverse=True)]) == pytest.approx(170.0)
    cluster = [_line(a) for a in (33.0, 35.0, 36.0, 37.0, 38.5)]
    assert _lines_azimuth(cluster) == pytest.approx(35.9, abs=0.01)
    assert _lines_azimuth(cluster[::-1]) == pytest.approx(_lines_azimuth(cluster))
    assert _lines_azimuth([]) is None


def test_crossed_existing_lines_suppress_no_candidate_direction():
    model, depth = _near_miss()
    (focus,) = _focus(model, depth)
    ground = GridGround(GRID, depth, depth > 0)
    licence = box(0, 0, 600, 600)
    crossed = [LineString([(0.0, 50.0), (0.0, 450.0)]), LineString([(100.0, 0.0), (500.0, 0.0)])]
    flipped = [crossed[0], LineString(list(crossed[1].coords)[::-1])]

    found = [
        ip_candidates(focus, model, ground, _ip(), existing=lines, boundary=licence)[0]
        for lines in (crossed, flipped)
    ]

    for made in found:
        assert "parallel to the area's IP lines" not in {c.orientation for c in made}
    assert [c.geometry.wkt for c in found[0]] == [c.geometry.wkt for c in found[1]]


def test_candidates_are_laid_over_the_ground_and_refused_where_they_repeat_a_line():
    model, depth = _near_miss()
    (focus,) = _focus(model, depth)
    ground = GridGround(GRID, depth, depth > 0)
    licence = box(0, 0, 600, 600)
    existing = [LineString([(0.0, 262.5), (600.0, 262.5)])]
    found, refused = ip_candidates(focus, model, ground, _ip(), existing=existing, boundary=licence)
    assert found and refused["repeats_existing_line"] >= 1
    assert all(c.geometry.distance(existing[0]) >= 12.5 - 1e-9 for c in found if
               c.orientation == "parallel to the area's IP lines")  # fmt: skip
    assert {c.orientation for c in found} >= {"parallel to the area's IP lines"}
    assert all(licence.covers(c.geometry) for c in found)
    # Magnetic infill halves a 100 m spacing and reads to 50 m below the sensor, 2 m up.
    mag = MagneticInfill(line_spacing_m=100.0, line_azimuth_deg=0.0)
    (infill,), _ = magnetic_candidates(focus, model, ground, mag, boundary=licence)
    assert mag.reach == 48.0
    assert depth[infill.cells].max() <= 48.0 and infill.amount > 0
    # The near miss lies 15-65 m down, below the uppermost ground cells a soil station reads,
    # so soil infill over it reads none of it and is refused.
    soil = SoilInfill(station_spacing_m=50.0)
    none, why = soil_candidates(focus, model, ground, soil, depth=depth, boundary=licence)
    assert not none and why["reads_no_ground"] == 1
    # Over ground at the surface each new station reads its window's uppermost ground cells:
    # three of every four nodes of the half-spacing grid.
    shallow = _cells(slice(10, 13), slice(10, 12), slice(6, 8))
    target = np.zeros((REALISATIONS, GRID.count), bool)
    target[:100] |= shallow[None, :]
    shallow_model, _ = _model(target)
    (shallow_focus,) = _focus(shallow_model, depth)
    (grid,), _ = soil_candidates(
        shallow_focus, shallow_model, ground, soil, depth=depth, boundary=licence
    )
    assert np.allclose(depth[grid.cells], 2.5)
    assert all(len(cells) == 1 for cells in grid.readings)
    stations = np.asarray([(p.x, p.y) for p in grid.geometry.geoms])
    centre = shallow_focus.centroid
    nodes = np.round((stations - centre) / 25.0).astype(int)
    assert not ((nodes % 2 == 0).all(axis=1)).any()
    assert grid.amount == len(stations)


def test_survey_settings_take_the_run_s_lateral_support_and_refuse_what_cannot_be_read():
    search = SurveySearch.declared(
        {
            "ip": {
                "array": "pole-dipole",
                "electrode_spacing_m": 50,
                "maximum_n": 8,
                "length_m": 800,
            }
        },
        ip_lateral_support_m=50.0,
    )
    assert search is not None and search.ip is not None
    assert search.ip.lateral == 50.0 and search.ip.depth == pytest.approx(3.247 * 50)
    assert SurveySearch.declared(None) is None
    with pytest.raises(ValueError, match="lateral_support_m is needed"):
        SurveySearch.declared(
            {"ip": {"array": "dipole-dipole", "electrode_spacing_m": 50, "maximum_n": 8,
                    "length_m": 800}}
        )  # fmt: skip
    with pytest.raises(ValueError, match="array"):
        _ip(array="wenner")
    with pytest.raises(ValueError, match="maximum_n"):
        _ip(maximum_n=9)


def _stage_context(tmp_path, *, surveys, economics=False):
    import geopandas as gpd

    from mining_pipeline.engine.workflows.drill_context import Context

    boundary = tmp_path / "licence.gpkg"
    licence = gpd.GeoDataFrame(geometry=[box(0, 0, 600, 600)], crs="EPSG:32648")  # ty: ignore[no-matching-overload]
    licence.to_file(boundary, driver="GPKG")
    spec = {
        "seed": 7,
        "epsg": 32648,
        "boundary": str(boundary),
        "geophysics": {"ip": {"lateral_support_m": 25.0}},
        "targets": {
            "persistence_threshold": BAR,
            "minimum_cells": MINIMUM,
            "persistence_decision": {"maximum_standard_error": 0.01, "confidence": 0.95},
            "sources": {"ip": {"reliability": 0.6}},
        },
        "designs": {"search": {"region_dilation_cells": 1}, "surveys": surveys},
    }
    ctx = Context(
        spec=spec, spec_dir=tmp_path, output=tmp_path / "run", rng=np.random.default_rng(1)
    )
    ctx.ground = np.full(GRID.shape[0] * GRID.shape[1], GROUND)
    return ctx


def test_a_run_with_no_target_volume_still_values_its_surveys(tmp_path):
    from mining_pipeline.engine.workflows.drill_surveys import survey_options

    model, depth = _near_miss()
    model = _model(np.asarray(model.target), {"ip": np.zeros(REALISATIONS, int)})[0]
    against = np.where(~NEAR & (depth > 0), 0.6, 0.0)
    source = SourceModel(
        "ip",
        [BeliefLayer("member", "ip", "volume", np.where(NEAR, 0.6, 0.0), against)],
        np.ones(1),
        ["member"],
    )
    ctx = _stage_context(
        tmp_path,
        surveys={
            "scenarios": 512,
            "ip": {
                "array": "dipole-dipole",
                "electrode_spacing_m": 25.0,
                "maximum_n": 6,
                "length_m": 500.0,
                "cost_per_line_km_usd": 3000.0,
                "basis": "test",
            },
            "soil": {
                "station_spacing_m": 50.0,
                "cost_per_sample_usd": 40.0,
                "reliability": 0.35,
                "base_rate": 0.1,
            },
        },
    )
    geophysics = {"ip": {"footprints": [LineString([(0.0, 362.5), (600.0, 362.5)])]}}
    found = survey_options(
        ctx, {"model": model, "regions": [], "sources": [source], "fits": []}, geophysics
    )
    record = found["surveys"]
    table = pd.read_csv(ctx.output / "06_designs" / "Survey_Options.csv")
    assert set(table.kind) == {"ip"}  # the soil reads none of a near miss 15-65 m down
    assert record["refused"]["soil"]["reads_no_ground"] == 1
    best = table[table.recommended]
    assert len(best) == 1 and best.iloc[0].survey_id.startswith("F01-IP")
    assert best.iloc[0].p_focus_changes > 0.1
    assert best.iloc[0].survey_cost_usd == pytest.approx(3000.0 * best.iloc[0].amount)
    assert record["readings"]["ip"]["reliability_from"] == "declared in targets.sources.ip"
    assert record["focus_regions"][0]["status"] == "near miss"
    assert (ctx.output / "06_designs" / "Survey_Options.gpkg").is_file()
    summary = json.loads((ctx.output / "06_designs" / "Designs_Summary.json").read_text("utf-8"))
    assert summary["surveys"]["recommended"][0]["survey_id"] == best.iloc[0].survey_id
    assert any(
        note.startswith("Surveys (Survey_Options.csv): F01 (near miss") for note in ctx.notes
    )
    # Without a designs.surveys block nothing is designed.
    ctx.spec["designs"].pop("surveys")
    assert survey_options(ctx, {"model": model, "regions": []}, geophysics) == {}


def test_a_target_volume_and_its_undecided_neighbour_are_decided_apart():
    """As at Nogoon Tolgoi, where TV01 has an undecided neighbour: each is a ground of its own,
    so a survey that would make the neighbour a target is credited for it although the volume
    beside it is decided already."""

    from mining_pipeline.core.drilling.survey_design import undecided_cells

    target = np.zeros((REALISATIONS, GRID.count), bool)
    decided = _cells(slice(10, 13), slice(10, 12), slice(5, 7))
    # Two cells east of it: touching, the two would make one group that could reach the bar.
    neighbour = _cells(slice(15, 18), slice(10, 12), slice(5, 7))
    target[: int(0.5 * REALISATIONS)] |= decided[None, :]
    target[: int(0.29 * REALISATIONS)] |= neighbour[None, :]
    model, depth = _model(target)
    region = {"region_id": "TV01", "cells": np.flatnonzero(decided)}
    undecided = undecided_cells(model, bar=BAR, minimum_cells=MINIMUM, rule=RULE)
    assert [u["region_id"] for u in undecided] == ["UV01"]
    focus, _ = focus_regions(
        model, depth, floor=0.1, dilation=1, regions=[region], undecided=undecided, maximum=6
    )
    assert [(f.status, f.holds) for f in focus] == [
        ("target", ("TV01",)),
        ("undecided", ("UV01",)),
    ]
    ground = GridGround(GRID, depth, depth > 0)
    valuation = _valuation(model, focus)
    assert valuation.held_now.tolist() == [True, False]
    found = value_survey(
        valuation, model, ip_readings(CROSSING, ground, _ip()), _reading(model), "F02"
    )
    assert found["p_focus_changes"] > 0.1 and found["p_focus_target_after"] > 0.1
    assert json.loads(found["by_region"])["F01"]["target_now"] is True
