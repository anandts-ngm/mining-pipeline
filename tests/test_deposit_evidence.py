"""Deposit-hypothesis evidence: each kind of evidence turned into the catalogue's levels by its
declared cuts, read from the runs as they lie, and left out where it was not observed."""

from __future__ import annotations

import json
import math
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from shapely.geometry import box

from mining_pipeline.core.interpretation import deposit_evidence as evidence
from mining_pipeline.core.interpretation import deposit_sources as sources
from mining_pipeline.core.interpretation import (
    evidence_contract,
    evidence_inputs,
    evidence_ownership,
    geophysical_levels,
)
from mining_pipeline.core.interpretation.deposit_models import (
    LICENCE_SCHEMA,
    Catalogue,
    LicenceHypotheses,
    compile_hypotheses,
)
from mining_pipeline.core.interpretation.evidence_inputs import Cells, Target

ROOT = Path(__file__).resolve().parents[1]
CATALOGUE = ROOT / "config" / "methodology" / "deposit_models.json"
LIBRARY = ROOT / "config" / "methodology" / "mineral_systems.json"
CELL = 25.0


def _compiled(models=None, evidence_cuts=None):
    library = json.loads(LIBRARY.read_text(encoding="utf-8"))
    licence = LicenceHypotheses.model_validate(
        {
            "schema": LICENCE_SCHEMA,
            "project": "Test",
            "status": "test",
            "basis": "test",
            "catalogue": str(CATALOGUE),
            "models": {
                key: {"prior": prior, "basis": "test", "basis_kind": ["uninformative"]}
                for key, prior in (
                    models or {"porphyry_mo": 0.25, "cu_au_skarn": 0.25, "barren_lithology": 0.5}
                ).items()
            },
            "evidence": evidence_cuts or {},
        }
    )
    return compile_hypotheses(
        Catalogue.model_validate_json(CATALOGUE.read_text(encoding="utf-8")),
        licence,
        {key: tuple(item["groups"]) for key, item in library["systems"].items()},
    )


CUTS = _compiled()
#: The reading rule before the owner's decision of 15 December 2026, every setting off, named
#: explicitly by a test of that method now that the standard's rule reads otherwise; each change
#: below is that rule with one setting, or the review's pair, on.
BEFORE = evidence_inputs.ReadingRule(
    ground_weighting=False,
    ip_partial_coverage=False,
    resistivity_sensitivity_floor=False,
    rock_identified_tails=False,
    exact_coverage=False,
    geology_support_weight=False,
)
#: The external review's changes of 10 December 2026 to how the evidence is read
#: (``deposit_hypotheses.EvidenceSettings``): every cell counted by its size
#: (``ground_weighting``), the IP with no half-plan gate (``ip_partial_coverage``), and the
#: acquisition and morphology dependency groups.
GROUND = replace(BEFORE, ground_weighting=True)
PARTIAL = replace(BEFORE, ip_partial_coverage=True)
REVIEWED_RULE = replace(BEFORE, ground_weighting=True, ip_partial_coverage=True)
REVIEWED = replace(
    CUTS, dependence=frozenset({evidence_contract.ACQUISITION, evidence_contract.MORPHOLOGY})
)


def _cells(value, *, supported=None, method="magnetic", ground=None, **extra) -> Cells:
    """A 1 km square of 25 m columns from 12.5 to 187.5 m deep, its values a function of
    easting, northing and depth, under flat ground at 1,000 m (``ground``, a function of
    easting and northing, for another)."""

    axis = np.arange(CELL / 2, 1000.0, CELL)
    depth = np.arange(CELL / 2, 200.0, CELL)
    x, y, d = (a.ravel() for a in np.meshgrid(axis, axis, depth, indexing="ij"))
    values = np.asarray(value(x, y, d), dtype=float) * np.ones(x.size)
    keep = np.ones(x.size, bool) if supported is None else supported(x, y, d)
    surface = np.full(x.size, 1000.0) if ground is None else ground(x, y)
    extra.setdefault("z", surface - d)
    extra.setdefault("cell_m", CELL)
    return Cells("model", method, x, y, d, values, keep, **extra)


AREA = Target("area:A", evidence_inputs.AREA, "A", "A", box(400, 400, 600, 600), 0.0, 200.0)


def _band(x, low, high):
    return (x > low) & (x < high)


# --------------------------------------------------------------------------- magnetics


def _ground(x, y, d):
    """Weakly magnetic ground rising smoothly eastward, so each run's percentiles fall between
    columns rather than on ties."""

    return 0.004 * x / 1000.0


def _with_body(west, east, south=0.0, north=1000.0):
    def value(x, y, d):
        return np.where(_band(x, west, east) & _band(y, south, north), 0.05, _ground(x, y, d))

    return value


@pytest.mark.parametrize(
    ("value", "level"),
    [
        # A magnetic body under a quarter of the area's columns.
        (_with_body(450, 550, 450, 550), "direct"),
        # A magnetic body under the area's eastern edge (an eighth of its columns), most of its
        # ground below the run's median and within 150 m of the body.
        (_with_body(575, 650), "halo"),
        # A magnetic body 200 m east of the area, none of its low ground near it.
        (_with_body(800, 850), "adjacent"),
        # Only the eastern edge of the model reaches its 90th percentile, 300 m away.
        (_ground, "absent"),
    ],
)
def test_the_magnetic_level_is_read_against_the_runs_own_percentiles(value, level):
    cells = _cells(value)
    found = geophysical_levels.magnetic_level(
        AREA, [cells], CUTS.kind_cuts("magnetic"), rule=GROUND
    )
    assert found.levels == (level,)
    assert found.measure["cells"] == 8 * 8 * 8
    # The levels the run gave, in its own unit, stand with the observation.
    (record,) = found.measure["models"]
    supported = cells.value[cells.supported]
    # Percentiles by volume, each a cell's own value: equal cells, so the 90th is the value of
    # the cell nine tenths of the run's cells lie at or below.
    ordered = np.sort(supported)
    assert record["direct_from"] == ordered[int(np.ceil(0.9 * ordered.size)) - 1]
    assert record["halo_below"] == ordered[int(np.ceil(0.5 * ordered.size)) - 1]
    assert found.measure["direct_from_percentile"] == 90.0
    # So do the shares of the run's ground outside the area and the ratios the area's own
    # shares bear to them.
    high = (cells.value >= record["direct_from"]) & (cells.value > record["halo_below"])
    outside = ~(_band(cells.x, 400, 600) & _band(cells.y, 400, 600))
    assert record["run_direct_share"] == pytest.approx(high[outside].mean())
    assert record["share_of_run"] == pytest.approx(0.04)
    assert found.measure["direct_ratio"] == pytest.approx(
        found.measure["direct_share"] / found.measure["run_direct_share"]
    )


def test_without_ground_weighting_a_magnetic_runs_levels_are_the_percentiles_of_its_cells():
    """The method before 15 December 2026 (``ground_weighting`` off): a run's levels are
    numpy's percentiles of its interpreted cells, linear between ranks, and the target's high
    share is the share of its cells."""

    cells = _cells(_with_body(450, 550, 450, 550))
    found = geophysical_levels.magnetic_level(
        AREA, [cells], CUTS.kind_cuts("magnetic"), rule=BEFORE
    )
    assert found.levels == ("direct",)
    (record,) = found.measure["models"]
    supported = cells.value[cells.supported]
    assert record["direct_from"] == float(np.percentile(supported, 90.0))
    assert record["halo_below"] == float(np.percentile(supported, 50.0))
    high = (cells.value >= record["direct_from"]) & (cells.value > record["halo_below"])
    inside = _band(cells.x, 400, 600) & _band(cells.y, 400, 600)
    assert found.measure["direct_share"] == high[inside].mean()
    assert found.measure["run_direct_share"] == high[~inside].mean()


def _strip(share: float) -> Target:
    """An area holding ``share`` of the test model's cells: a strip across the square, centred
    on its middle."""

    half = 500.0 * share
    return Target(
        "area:S", evidence_inputs.AREA, "S", "S", box(500 - half, 0, 500 + half, 1000), 0.0, 200.0
    )


@pytest.mark.parametrize("share", [1.0, 0.8, 0.6])
def test_an_area_holding_most_of_a_magnetic_run_is_not_judged_by_it(share):
    # A magnetic body fills a tenth of the run, and the area holds most of the run: the ground
    # left outside it is too little to say what the run's ordinary ground is.
    cells = _cells(_with_body(450, 550))
    found = geophysical_levels.magnetic_level(_strip(share), [cells], CUTS.kind_cuts("magnetic"))
    assert found.levels is None and "more than half" in found.reason
    (run,) = found.measure["models_not_judging"]
    assert run["share_of_run"] == pytest.approx(share)


def test_magnetic_ground_is_judged_against_the_runs_ground_outside_the_area():
    # The area holds half the run and four fifths of its magnetic ground: a tenth of the run in
    # a body under it, and a column beside it. Against the whole run, the area included, its
    # 20 % of high ground is 1.6 times the run's 12.5 % and never twice it; against the ground
    # outside it, it is four times the 5 % there.
    def value(x, y, d):
        return np.where(_band(x, 450, 550) | _band(x, 900, 925), 0.05, _ground(x, y, d))

    found = geophysical_levels.magnetic_level(
        _strip(0.5), [_cells(value)], CUTS.kind_cuts("magnetic")
    )
    assert found.levels == ("direct",)
    assert found.measure["direct_share"] == pytest.approx(0.2)
    assert found.measure["run_direct_share"] == pytest.approx(0.05)
    assert found.measure["direct_ratio"] == pytest.approx(4.0)


def test_a_uniform_model_shows_no_magnetic_enrichment():
    # One value everywhere: its percentiles coincide, so it has no high and no low ground.
    flat = geophysical_levels.magnetic_level(
        AREA, [_cells(lambda x, y, d: np.full(x.shape, 0.01))], CUTS.kind_cuts("magnetic")
    )
    assert flat.levels == ("absent",)
    assert flat.measure["direct_ratio"] == 0.0 and flat.measure["halo_ratio"] == 0.0
    # Values without spatial structure: the area holds its run's own shares of high and of halo
    # ground, so neither is enriched; only the high cells scattered nearby remain.
    noise = geophysical_levels.magnetic_level(
        AREA,
        [_cells(lambda x, y, d: np.random.default_rng(3).random(x.shape))],
        CUTS.kind_cuts("magnetic"),
    )
    assert noise.levels == ("adjacent",)
    assert 0.5 < noise.measure["direct_ratio"] < 1.5
    assert 0.5 < noise.measure["halo_ratio"] < 1.5


def test_the_same_ground_reads_differently_in_a_more_magnetic_run():
    # The quiet ground of the absent case, in a run whose eastern half is strongly magnetic:
    # its 90th percentile now lies in that half and the area sits beside it.
    quiet = geophysical_levels.magnetic_level(AREA, [_cells(_ground)], CUTS.kind_cuts("magnetic"))
    assert quiet.levels == ("absent",)
    loud = geophysical_levels.magnetic_level(
        AREA, [_cells(_with_body(650, 1000))], CUTS.kind_cuts("magnetic")
    )
    assert loud.levels in {("halo",), ("adjacent",)}
    assert loud.measure["models"][0]["direct_from"] > quiet.measure["models"][0]["direct_from"]


def test_a_licence_may_set_the_magnetic_percentiles_with_their_basis():
    compiled = _compiled(
        evidence_cuts={
            "magnetic": {"halo_below_percentile": {"value": 10.0, "basis": "a narrower low band"}}
        }
    )
    cuts = compiled.kind_cuts("magnetic")
    assert compiled.cuts["magnetic"]["halo_below_percentile"]["set_by"] == "licence"
    # With only the run's lowest tenth counted low, none of the area's ground is a halo, and the
    # magnetic body beside it makes it adjacent.
    found = geophysical_levels.magnetic_level(AREA, [_cells(_with_body(575, 650))], cuts)
    assert found.levels == ("adjacent",)
    with pytest.raises(ValueError, match="percentile"):
        _compiled(
            evidence_cuts={
                "magnetic": {"direct_from_percentile": {"value": 100.0, "basis": "too high"}}
            }
        )


def test_the_halo_is_measured_beside_its_own_high_level_and_moves_nothing_else():
    def cuts(**declared):
        # A wider low band than the catalogue's, so that low ground comes within the halo
        # distance of the high ground in this field.
        found = {"halo_below_percentile": {"value": 80.0, "basis": "a wider low band"}}
        found.update({name: {"value": value, "basis": "test"} for name, value in declared.items()})
        return _compiled(evidence_cuts={"magnetic": found}).kind_cuts("magnetic")

    # Highest at the square's centre and falling away in plan, alike at every depth.
    cells = _cells(lambda x, y, d: -np.hypot(x - 500.0, y - 500.0))
    base = geophysical_levels.magnetic_background(cells, cuts())
    # The catalogue declares one high level for both: the halo lies beside the very ground the
    # direct level calls high.
    assert CUTS.kind_cuts("magnetic")["halo_high_percentile"] == 90.0
    assert base.halo_high == base.direct_from
    # At the drilling specifications' 95th percentile only the halo moves: it lies beside the
    # higher ground alone, a part of the halo beside the 90th.
    higher = geophysical_levels.magnetic_background(cells, cuts(halo_high_percentile=95.0))
    assert (higher.direct_from, higher.halo_below) == (base.direct_from, base.halo_below)
    assert np.array_equal(higher.high, base.high) and higher.halo_high > base.halo_high
    assert base.halo.any() and higher.halo.any()
    assert not (higher.halo & ~base.halo).any() and higher.halo.sum() < base.halo.sum()
    ring = Target(
        "area:ring", evidence_inputs.AREA, "ring", "ring", box(740, 450, 790, 550), 0.0, 200.0
    )
    read = {
        q: geophysical_levels.magnetic_level(ring, [cells], cuts(halo_high_percentile=q))
        for q in (90.0, 95.0)
    }
    assert read[90.0].measure["direct_share"] == read[95.0].measure["direct_share"]
    assert read[90.0].measure["models"][0]["halo_high_from"] == base.halo_high
    assert read[95.0].measure["halo_high_percentile"] == 95.0


def test_low_ground_outside_the_interpretable_mask_is_unknown_not_halo():
    from dataclasses import replace

    # West of a magnetic body, the ground under the area lies below the run's median and within
    # 150 m of the body: a halo.
    west = Target("area:W", evidence_inputs.AREA, "W", "W", box(400, 400, 560, 600), 0.0, 200.0)
    cells = _cells(_with_body(575, 650))
    cuts = CUTS.kind_cuts("magnetic")
    assert geophysical_levels.magnetic_level(west, [cells], cuts).levels == ("halo",)
    # The inventory's mask leaves out the cells a fit held at its floor
    # (test_body_inventory.test_cells_a_fit_held_at_a_bound_are_left_out_of_the_bodies_and_their_level);
    # that low ground is then unknown, out of the run's percentiles, and only the body beside
    # the area remains.
    held = _band(cells.x, 400, 500) & _band(cells.y, 400, 600)
    found = geophysical_levels.magnetic_level(west, [replace(cells, supported=~held)], cuts)
    assert found.levels == ("adjacent",)
    assert found.measure["cells"] == 128
    (record,) = found.measure["models"]
    assert record["direct_from"] == pytest.approx(np.percentile(cells.value[~held], 90))
    assert record["halo_below"] == pytest.approx(np.percentile(cells.value[~held], 50))


def test_ground_no_magnetic_model_interprets_is_not_observed():
    cells = _cells(lambda x, y, d: np.full(x.shape, 0.05), supported=lambda x, y, d: x > 700)
    found = geophysical_levels.magnetic_level(AREA, [cells], CUTS.kind_cuts("magnetic"))
    assert found.levels is None and "interprets" in found.reason


# --------------------------------------------------------------------------- IP and resistivity


def _ip(charge, rho, **extra) -> Cells:
    """IP cells judged at 10 mV/V, split conductive from resistive at 200 ohm m, every cell
    inside both depths of investigation."""

    resistivity = _cells(rho).value
    return _cells(
        charge,
        method="ip_3d",
        resistivity=resistivity,
        dc_supported=np.ones(resistivity.size, bool),
        chargeable_mv_v=10.0,
        resistivity_split_ohm_m=200.0,
        **extra,
    )


def _hot(x, y, d):
    return np.where(_band(x, 450, 550) & _band(y, 450, 550), 30.0, 2.0)


@pytest.mark.parametrize(
    ("rho", "level"),
    [
        (lambda x, y, d: np.where(_band(x, 450, 550), 50.0, 500.0), "chargeable_conductive"),
        (lambda x, y, d: np.where(_band(x, 450, 550), 2000.0, 100.0), "chargeable_resistive"),
    ],
)
def test_chargeable_ground_is_conductive_or_resistive_by_its_models_split(rho, level):
    found = geophysical_levels.ip_level(AREA, [_ip(_hot, rho)], CUTS.kind_cuts("ip"))
    assert found.levels == (level,)
    assert found.measure["chargeable_share"] == pytest.approx(16 / 64)


def test_the_ip_split_reads_only_chargeable_cells_inside_the_resistivity_doi():
    from dataclasses import replace

    # Conductive above 75 m and resistive below: the median of every chargeable cell under the
    # area is resistive, of those inside a resistivity DOI reaching 75 m conductive.
    deep = _ip(_hot, lambda x, y, d: np.where(d < 75.0, 50.0, 2000.0))
    assert geophysical_levels.ip_level(AREA, [deep], CUTS.kind_cuts("ip")).levels == (
        "chargeable_resistive",
    )
    shallow = replace(deep, dc_supported=deep.depth < 75.0)
    found = geophysical_levels.ip_level(AREA, [shallow], CUTS.kind_cuts("ip"))
    assert found.levels == ("chargeable_conductive",)
    # Sixteen chargeable columns, three of their cells inside the DOI.
    assert found.measure["split_cells"] == 16 * 3
    outside = replace(deep, dc_supported=np.zeros(deep.depth.size, bool))
    found = geophysical_levels.ip_level(AREA, [outside], CUTS.kind_cuts("ip"))
    assert found.levels == evidence_contract.SPLIT_BY_RESISTIVITY
    assert "resistivity DOI" in found.reason


def test_ip_fits_speak_for_the_share_of_a_targets_plan_they_see():
    # A fit interpreting only the ground west of 425 m sees the western 2 of the area's 8
    # lattice columns closer than 50 m: it speaks for that quarter of its plan and no more.
    strip = _ip(_hot, lambda *a: 100.0, supported=lambda x, y, d: x < 425.0)
    found = geophysical_levels.ip_level(AREA, [strip], CUTS.kind_cuts("ip"), rule=PARTIAL)
    assert found.levels == ("not_chargeable",)
    assert found.measure["covered_share"] == pytest.approx(2 / 8)
    assert found.support.weight == pytest.approx(2 / 8)
    # The method before 15 December 2026: a fit seeing less than half the plan does not speak
    # for it.
    gated = geophysical_levels.ip_level(AREA, [strip], CUTS.kind_cuts("ip"), rule=BEFORE)
    assert gated.levels is None and "less than the 50 % needed" in gated.reason
    assert gated.measure["covered_share"] == pytest.approx(2 / 8)
    whole = geophysical_levels.ip_level(AREA, [_ip(_hot, lambda *a: 100.0)], CUTS.kind_cuts("ip"))
    assert whole.support.covered_share == whole.support.weight == pytest.approx(1.0)
    assert whole.support.unit == "cells" and whole.source == ("model",)
    # A magnetic model seeing part of a target counts as that part of one observation.
    magnetic = _cells(_with_body(450, 550, 450, 550), supported=lambda x, y, d: x < 525.0)
    found = geophysical_levels.magnetic_level(AREA, [magnetic], CUTS.kind_cuts("magnetic"))
    assert found.observed
    assert found.support.weight == pytest.approx(found.support.covered_share)
    assert found.support.covered_share == pytest.approx(6 / 8)


def test_chargeable_ground_without_resistivity_allows_both_and_nearby_ground_is_adjacent():
    cells = _ip(_hot, lambda x, y, d: np.full(x.shape, np.nan))
    found = geophysical_levels.ip_level(AREA, [cells], CUTS.kind_cuts("ip"))
    assert found.levels == ("chargeable_conductive", "chargeable_resistive")
    beside = _ip(lambda x, y, d: np.where(_band(x, 650, 680), 30.0, 2.0), lambda *a: 100.0)
    assert geophysical_levels.ip_level(AREA, [beside], CUTS.kind_cuts("ip")).levels == (
        "adjacent_chargeable",
    )
    quiet = _ip(lambda x, y, d: np.full(x.shape, 2.0), lambda *a: 100.0)
    assert geophysical_levels.ip_level(AREA, [quiet], CUTS.kind_cuts("ip")).levels == (
        "not_chargeable",
    )


def test_an_area_holding_its_fits_own_share_of_chargeable_ground_is_not_chargeable():
    from dataclasses import replace

    # A fit thresholded at its own 90th percentile: a tenth of its ground is chargeable wherever
    # the chargeability has no structure, the area included.
    noise = _ip(lambda x, y, d: np.random.default_rng(5).random(x.shape), lambda *a: 100.0)
    noise = replace(noise, chargeable_mv_v=float(np.percentile(noise.value, 90)))
    found = geophysical_levels.ip_level(AREA, [noise], CUTS.kind_cuts("ip"))
    assert found.measure["chargeable_share"] >= CUTS.cut("ip", "chargeable_minimum_share")
    assert found.measure["run_chargeable_share"] == pytest.approx(0.1, abs=0.01)
    assert 0.5 < found.measure["chargeable_ratio"] < 1.5
    assert found.levels == ("adjacent_chargeable",)
    (record,) = found.measure["models"]
    assert record["run_chargeable_share"] == pytest.approx(0.1, abs=0.01)
    # Twice the share of the fit's ground outside the area makes it chargeable: half the area
    # against a twelfth of the ground outside it.
    hot = _ip(lambda x, y, d: np.where(_band(x, 400, 500), 30.0, 2.0), lambda *a: 100.0)
    rich = geophysical_levels.ip_level(AREA, [hot], CUTS.kind_cuts("ip"))
    assert rich.measure["run_chargeable_share"] == pytest.approx(1 / 12)
    assert rich.measure["chargeable_ratio"] == pytest.approx(6.0)
    assert rich.levels == ("chargeable_conductive",)


def _survey_body(x, y, d):
    """A 60 mV/V body filling a tenth of the survey, in 5 mV/V ground."""

    return np.where(_band(x, 450, 550), 60.0, 5.0)


@pytest.mark.parametrize("share", [1.0, 0.8, 0.6])
def test_an_area_holding_most_of_an_ip_fit_is_not_judged_by_it(share):
    # Against the whole fit, the area included, the area's chargeable share can be at most
    # 1/share times the fit's own: never twice it, whatever the area holds, so it could only
    # read not chargeable, and that counted against every sulphide model. The fit says nothing
    # of the area instead.
    found = geophysical_levels.ip_level(
        _strip(share), [_ip(_survey_body, lambda *a: 100.0)], CUTS.kind_cuts("ip"), adjacency=False
    )
    assert found.levels is None and "more than half" in found.reason
    (fit,) = found.measure["fits_not_judging"]
    assert fit["share_of_fit"] == pytest.approx(share)
    # Evidence not observed leaves the models' weights where the priors put them.
    assert evidence_contract.score(CUTS, {"ip": found})["probabilities"] == pytest.approx(
        CUTS.model.priors
    )


def test_chargeable_ground_is_judged_against_the_fits_ground_outside_the_area():
    # The area holds half its survey and four fifths of the chargeable ground: the body under
    # it, and a column beside it. Against the whole fit its 20 % is 1.6 times the fit's 12.5 %;
    # against the ground outside it, four times the 5 % there.
    def charge(x, y, d):
        return np.where(_band(x, 450, 550) | _band(x, 900, 925), 60.0, 5.0)

    cuts = CUTS.kind_cuts("ip")
    found = geophysical_levels.ip_level(
        _strip(0.5), [_ip(charge, lambda *a: 100.0)], cuts, adjacency=False
    )
    assert found.levels == ("chargeable_conductive",)
    assert found.measure["chargeable_share"] == pytest.approx(0.2)
    assert found.measure["run_chargeable_share"] == pytest.approx(0.05)
    assert found.measure["chargeable_ratio"] == pytest.approx(4.0)
    # The body alone, wholly inside the area: no chargeable ground lies outside to compare with.
    alone = geophysical_levels.ip_level(
        _strip(0.5), [_ip(_survey_body, lambda *a: 100.0)], cuts, adjacency=False
    )
    assert alone.levels == ("chargeable_conductive",)
    assert alone.measure["chargeable_ratio"] == math.inf


def test_an_area_is_judged_only_by_the_fits_that_reach_beyond_it():
    from dataclasses import replace

    # A line lying wholly inside the area cannot judge it; a survey reaching well beyond it can,
    # and the area is read from that survey's cells alone.
    line = replace(
        _ip(
            _hot,
            lambda *a: 100.0,
            supported=lambda x, y, d: _band(x, 400, 600) & _band(y, 400, 600),
        ),
        source="line L1",
    )
    cuts = CUTS.kind_cuts("ip")
    found = geophysical_levels.ip_level(AREA, [line, _ip(_hot, lambda *a: 100.0)], cuts)
    assert found.levels == ("chargeable_conductive",)
    assert found.measure["cells"] == 512
    assert [item["model"] for item in found.measure["models"]] == ["model"]
    assert [item["model"] for item in found.measure["fits_not_judging"]] == ["line L1"]
    alone = geophysical_levels.ip_level(AREA, [line], cuts)
    assert alone.levels is None and "line L1" in alone.reason


def test_an_area_reads_only_chargeable_or_not_and_a_body_keeps_its_neighbours():
    from dataclasses import replace

    compiled = _compiled()
    rows = compiled.model.likelihoods["ip"]
    # A chargeable band from 150 m east of the area: beside it, not under it.
    beside = _ip(lambda x, y, d: np.where(_band(x, 750, 850), 30.0, 2.0), lambda *a: 100.0)
    inputs = evidence_inputs.EvidenceInputs(ip=[beside])
    area = evidence.assemble(AREA, inputs, compiled)["ip"]
    assert area.levels == ("adjacent_chargeable", "not_chargeable")
    assert "chargeable or not only" in area.reason
    # Scored as one minus the model's chargeable levels: the catalogue's rows as drafted.
    scored = evidence_contract.score(compiled, {"ip": area})
    for key, row in rows.items():
        chargeable = row["chargeable_conductive"] + row["chargeable_resistive"]
        assert scored["contributions"]["ip"]["likelihood"][key] == pytest.approx(1 - chargeable)
    # A body the same distance away reads the chargeable ground beside it.
    body = replace(
        AREA, kind=evidence_inputs.BODY, footprint=box(600, 400, 700, 600), depth_to_m=200.0
    )
    near = evidence.assemble(body, inputs, compiled)["ip"]
    assert near.levels == ("adjacent_chargeable",)
    # A concentrated band under the area still reads chargeable.
    under = _ip(lambda x, y, d: np.where(_band(x, 450, 550), 30.0, 2.0), lambda *a: 100.0)
    rich = evidence.assemble(AREA, evidence_inputs.EvidenceInputs(ip=[under]), compiled)["ip"]
    assert rich.levels == ("chargeable_conductive",)


def test_each_line_is_judged_against_its_own_background():
    from dataclasses import replace

    # Two fits under the area: one chargeable over its whole interpretable core (its background
    # is everything) and one with a narrow chargeable band under the area. The area's share is
    # judged against the share its cells' fits hold outside it.
    everywhere = _ip(lambda x, y, d: np.full(x.shape, 30.0), lambda *a: 100.0)
    band = replace(
        _ip(lambda x, y, d: np.where(_band(x, 450, 550), 30.0, 2.0), lambda *a: 100.0),
        source="line L2",
    )
    alone = geophysical_levels.ip_level(AREA, [band], CUTS.kind_cuts("ip"))
    assert alone.levels == ("chargeable_conductive",)
    both = geophysical_levels.ip_level(AREA, [everywhere, band], CUTS.kind_cuts("ip"))
    shares = {item["model"]: item["run_chargeable_share"] for item in both.measure["models"]}
    assert shares == pytest.approx({"model": 1.0, "line L2": 1 / 12})
    expected = (1.0 * 512 + 512 / 12) / 1024
    assert both.measure["run_chargeable_share"] == pytest.approx(expected)
    assert both.measure["chargeable_ratio"] == pytest.approx(0.75 / expected)
    assert both.levels == ("adjacent_chargeable",)


def test_each_cell_is_judged_by_its_own_runs_threshold():
    from dataclasses import replace

    cells = _ip(_hot, lambda *a: 100.0)
    unjudged = replace(cells, chargeable_mv_v=None, source="line L9")
    found = geophysical_levels.ip_level(AREA, [unjudged], CUTS.kind_cuts("ip"))
    assert found.levels is None and "line L9" in found.reason
    high = replace(cells, chargeable_mv_v=50.0)
    assert geophysical_levels.ip_level(AREA, [high], CUTS.kind_cuts("ip")).levels == (
        "not_chargeable",
    )


def _resistivity(rho, **extra) -> Cells:
    """A joint 3-D model's resistivity as the evidence reads it, every cell inside its
    resistivity DOI."""

    return _cells(rho, method="resistivity_3d", **extra)


def test_resistivity_is_read_against_the_shells_the_run_drew():
    from dataclasses import replace

    conductive = _resistivity(lambda x, y, d: np.where(_band(x, 400, 550), 50.0, 500.0))
    cuts = CUTS.kind_cuts("resistivity")
    no_shell = geophysical_levels.resistivity_level(AREA, [conductive], cuts)
    assert no_shell.levels is None and "conductor shell" in no_shell.reason
    shelled = replace(conductive, conductor_ms_m=10.0)
    assert geophysical_levels.resistivity_level(AREA, [shelled], cuts).levels == ("conductive",)
    resistive = replace(shelled, value=np.full(shelled.value.size, 500.0))
    # Without a resistor shell, ground outside the conductors is resistive or neutral.
    assert geophysical_levels.resistivity_level(AREA, [resistive], cuts).levels == (
        "resistive",
        "neutral",
    )
    assert geophysical_levels.resistivity_level(
        AREA, [replace(resistive, resistor_ohm_m=400.0)], cuts
    ).levels == ("resistive",)
    assert geophysical_levels.resistivity_level(
        AREA, [replace(resistive, resistor_ohm_m=1000.0)], cuts
    ).levels == ("neutral",)


# --------------------------------------------------------------------------- geochemistry


def _population(element, values, *, censored=(), limit=1.0, x0=450.0, flags=None):
    count = len(values)
    hidden = np.zeros(count, bool)
    hidden[list(censored)] = True
    return pd.DataFrame(
        {
            "sample_id": [f"{element}{index}" for index in range(count)],
            "easting": x0 + np.arange(count) * 1.0,
            "northing": np.full(count, 500.0),
            "element": element,
            "value_ppm": np.where(hidden, np.nan, np.asarray(values, float)),
            "censored": hidden,
            "limit_ppm": np.where(hidden, limit, 0.5),
            "anomalous": flags if flags is not None else np.zeros(count, bool),
        }
    )


def _fences(*rows):
    return pd.DataFrame(rows, columns=["element", "method", "threshold_ppm", "reason"])


def test_each_result_is_judged_against_the_fence_its_run_drew_or_the_fallback():
    cuts = CUTS.kind_cuts("geochemistry")
    values = pd.concat(
        [
            _population("Cu", [5.0, 15.0, 0.0], censored=(2,), limit=2.0),
            _population("Ag", [1.0, 1.0], censored=(1,), limit=20.0),
            _population("Mo", [5.0, 500.0]),
            _population("Au", np.arange(1.0, 31.0)),
            _population("Sb", np.arange(1.0, 31.0), censored=range(20), limit=40.0),
            _population("Zn", [10.0, 900.0], flags=np.array([False, True])),
        ],
        ignore_index=True,
    )
    fences = _fences(
        ("Cu", "IC40A", 10.0, ""),
        ("Ag", "IC40A", 10.0, ""),
        (
            "Mo",
            "IC40M",
            np.nan,
            "fence 9,999 ppm is at or above the observed maximum 500 ppm; no reading could exceed it",
        ),
        ("Au", "FAE303", np.nan, "background quartiles are below detection limits"),
        ("Sb", "IC40M", np.nan, "only 10 detection(s); too few"),
        ("Zn", "IC40A", 100.0, ""),
        ("Zn", "ICP90A", 1000.0, ""),
    )
    judged = sources.judged_samples([("assay/rock", values, fences)], cuts)

    def flags(element):
        rows = judged[judged.element == element]
        return [None if pd.isna(value) else bool(value) for value in rows.anomalous]

    assert flags("Cu") == [False, True, False]
    # A result below a detection limit above its fence cannot be judged.
    assert flags("Ag") == [False, None]
    # The run's fence lies above every result: nothing is anomalous.
    assert flags("Mo") == [False, False]
    # No fence: the population's 95th percentile stands in.
    au = judged[judged.element == "Au"]
    assert au.fence_rule.iloc[0] == "percentile"
    assert au.fence_ppm.iloc[0] == pytest.approx(np.percentile(np.arange(1.0, 31.0), 95))
    assert flags("Au").count(True) == 2
    # A percentile below the detection limits judges nothing.
    assert set(flags("Sb")) == {None}
    # A fence per method: the run's own flag on each result.
    assert flags("Zn") == [False, True]


def test_a_result_no_fence_of_its_method_judged_stays_unknown_under_a_fence_per_method():
    """With a fence per method the run's own verdicts are read, and a result the run could not
    judge (its method has no fence, or its range ceiling lies below the fence) is unknown: read
    as not anomalous it would count against the element in the suite's share."""

    cuts = CUTS.kind_cuts("geochemistry")
    flags = pd.array([False, True, pd.NA, pd.NA], dtype="boolean")
    values = _population("Zn", [10.0, 900.0, 40.0, 10_000.0], flags=flags)
    fences = _fences(
        ("Zn", "IC40A", 100.0, ""),
        ("Zn", "ICP90A", 1000.0, ""),
        ("Zn", "ME-MS61", np.nan, "only 3 detection(s); too few"),
    )
    judged = sources.judged_samples([("assay/rock", values, fences)], cuts)
    assert judged.fence_rule.unique().tolist() == ["run_per_method"]
    assert [None if pd.isna(v) else bool(v) for v in judged.anomalous] == [False, True, None, None]


def test_one_methods_fence_never_judges_another_methods_results():
    """An element analysed by two methods of which the run fenced one: each result keeps the
    run's own verdict, so a result of the unfenced method is unjudged rather than judged against
    the other method's fence, and a result below a limit under its own method's fence is not
    above it."""

    cuts = CUTS.kind_cuts("geochemistry")
    flags = pd.array([False, True, None, False], dtype="boolean")
    values = _population("Zn", [50.0, 500.0, 5000.0, 0.0], censored=(3,), limit=5.0, flags=flags)
    fences = _fences(
        ("Zn", "IC40A", 100.0, ""),
        ("Zn", "ICP90A", np.nan, "only 1 detection(s); too few to describe a background"),
    )
    judged = sources.judged_samples([("assay/rock", values, fences)], cuts)
    assert judged.fence_rule.unique().tolist() == ["run_per_method"]
    assert [None if pd.isna(v) else bool(v) for v in judged.anomalous] == [
        False,
        True,
        None,
        False,
    ]


def test_a_suite_is_as_strong_as_the_share_of_its_elements_anomalous_in_the_target():
    cuts = CUTS.kind_cuts("geochemistry")
    values = pd.concat(
        [
            _population("Mo", [1.0, 1.0, 9.0, 9.0]),
            _population("W", [1.0, 1.0, 1.0, 1.0]),
            _population("Cu", [1.0, 1.0, 1.0, 1.0]),
            _population("Bi", [1.0, 1.0, 1.0, 1.0]),
            _population("Au", [9.0, 9.0], x0=700.0),
        ],
        ignore_index=True,
    )
    fences = _fences(*((element, "x", 5.0, "") for element in ("Mo", "W", "Cu", "Bi", "Au")))
    judged = sources.judged_samples([("assay/soil", values, fences)], cuts)
    found = evidence.geochemistry_levels(
        AREA.footprint,
        judged,
        {"mo": ["Mo", "W"], "wide": ["Mo", "W", "Cu", "Bi"], "quiet": ["W", "Cu"], "au": ["Au"]},
        cuts,
    )
    assert found["mo"].levels == ("strong",)
    assert found["wide"].levels == ("moderate",)
    assert found["quiet"].levels == ("absent",)
    # The gold samples lie outside the area: the suite is not observed there, not absent.
    assert found["au"].levels is None and "needed" in found["au"].reason
    mo = found["mo"].measure["elements"]["Mo"]
    assert mo["populations"] == {"assay/soil": {"judged": 4, "anomalous": 2}}
    assert (mo["results"], mo["anomalous_share"]) == (4, 0.5)
    assert found["mo"].measure["elements_not_observed"] == {}
    assert found["au"].measure["elements_not_observed"] == {"Au": "no judged result inside"}
    # Four judged results per element against k = 10: the suite counts as 4 / 14 of one.
    support = found["mo"].support
    assert support is not None
    assert support.count == 4.0
    assert support.weight == pytest.approx(4 / 14)
    assert found["mo"].source == ("assay/soil",)


def test_the_same_samples_in_a_second_population_add_no_independent_result():
    """CHEM-05: another export of the same samples is not more samples. Two samples of two
    elements are too few for the suite; repeating them in a second population must not make
    them enough, and a sample spelled differently is still the same sample."""

    cuts = {**CUTS.kind_cuts("geochemistry"), "minimum_samples": 3}
    fences = _fences(("Mo", "x", 5.0, ""), ("W", "x", 5.0, ""))
    once = pd.concat(
        [_population("Mo", [9.0, 9.0]), _population("W", [9.0, 9.0])], ignore_index=True
    )
    again = once.assign(sample_id=once.sample_id.str.lower() + " ")
    suites = {"mo": ["Mo", "W"]}
    alone = sources.judged_samples([("assay/soil", once, fences)], cuts)
    assert evidence.geochemistry_levels(AREA.footprint, alone, suites, cuts)["mo"].levels is None
    twice = sources.judged_samples(
        [("assay/soil", once, fences), ("assay/soil_export", again, fences)], cuts
    )
    found = evidence.geochemistry_levels(AREA.footprint, twice, suites, cuts)["mo"]
    assert found.levels is None and "needed" in found.reason
    mo = found.measure["elements"]["Mo"]
    assert mo["results"] == 2 and mo["weighted"] == pytest.approx(2.0)
    assert mo["populations"]["assay/soil_export"]["judged"] == 2
    # Another campaign that numbered alike, elsewhere, and distinct samples of a second
    # population still count.
    elsewhere = once.assign(northing=once.northing + 1.0)
    found = evidence.geochemistry_levels(
        AREA.footprint,
        sources.judged_samples(
            [("assay/soil", once, fences), ("assay/soil_2027", elsewhere, fences)], cuts
        ),
        suites,
        cuts,
    )["mo"]
    assert found.levels == ("strong",)
    other = once.assign(sample_id=once.sample_id + "B")
    distinct = sources.judged_samples(
        [("assay/soil", once, fences), ("assay/soil_b", other, fences)], cuts
    )
    found = evidence.geochemistry_levels(AREA.footprint, distinct, suites, cuts)["mo"]
    assert found.levels == ("strong",)
    assert found.measure["elements"]["Mo"]["results"] == 4


def test_an_elements_judgements_are_pooled_over_its_populations_by_their_support():
    cuts = CUTS.kind_cuts("geochemistry")
    fences = _fences(("Au", "FAE303", 1.0, ""), ("Bi", "IC40M", 1.0, ""))
    # Four gold-bearing stations of a detailed soil grid among a hundred of a regional one: four
    # of the area's 104 gold results stand above their fences, below the share of a tenth.
    detail = pd.concat([_population("Au", [9.0] * 4), _population("Bi", [0.5] * 4)])
    regional = pd.concat([_population("Au", [0.5] * 100), _population("Bi", [0.5] * 100)])
    # The two grids are different samples, as their ids must say.
    regional["sample_id"] = "R" + regional.sample_id
    judged = sources.judged_samples(
        [("assay/soil_detail", detail, fences), ("assay/soil", regional, fences)], cuts
    )
    found = evidence.geochemistry_levels(AREA.footprint, judged, {"gold": ["Au", "Bi"]}, cuts)
    assert found["gold"].levels == ("absent",)
    gold = found["gold"].measure["elements"]["Au"]
    assert gold["populations"]["assay/soil"] == {"judged": 100, "anomalous": 0}
    assert gold["anomalous_share"] == pytest.approx(4 / 104)
    # Twelve regional results carrying gold make the share of the pooled 104 reach a tenth.
    richer = pd.concat([_population("Au", [9.0] * 12 + [0.5] * 88), _population("Bi", [0.5] * 100)])
    richer["sample_id"] = "R" + richer.sample_id
    judged = sources.judged_samples(
        [("assay/soil_detail", detail, fences), ("assay/soil", richer, fences)], cuts
    )
    found = evidence.geochemistry_levels(AREA.footprint, judged, {"gold": ["Au", "Bi"]}, cuts)
    assert found["gold"].levels == ("strong",)
    assert found["gold"].measure["anomalous_elements"] == ["Au"]


def test_a_pxrf_result_counts_at_its_elements_reliability_in_the_pooled_share():
    cuts = CUTS.kind_cuts("geochemistry")
    fences = _fences(("Au", "FAE303", 1.0, ""))
    # Ten laboratory results, none anomalous, and ten pXRF results, all anomalous, of other
    # samples: whole, the pXRF results would make half the gold anomalous; at a reliability of
    # 0.1 they make 1 of 11.
    lab = _population("Au", [0.5] * 10)
    pxrf = _population("Au", [9.0] * 10)
    pxrf["sample_id"] = [f"P{i}" for i in range(10)]
    judged = sources.judged_samples(
        [("assay/soil", lab, fences), ("pxrf/soil", pxrf, fences)],
        cuts,
        {"pxrf/soil": {"Au": 0.1}},
    )
    assert set(judged.loc[judged.population == "pxrf/soil", "reliability"]) == {0.1}
    assert set(judged.loc[judged.population == "assay/soil", "reliability"]) == {1.0}
    found = evidence.geochemistry_levels(AREA.footprint, judged, {"gold": ["Au"]}, cuts)
    gold = found["gold"].measure["elements"]["Au"]
    assert gold["weighted"] == pytest.approx(11.0)
    assert gold["anomalous_share"] == pytest.approx(1 / 11)
    assert found["gold"].levels == ("absent",)
    assert gold["populations"]["pxrf/soil"]["reliability"] == pytest.approx(0.1)
    # The suite rests on 11 results' worth: it counts as 11 / 21 of one observation.
    support = found["gold"].support
    assert support is not None and support.weight == pytest.approx(11 / 21)


def test_a_pxrf_result_gives_way_to_the_laboratory_result_of_the_same_sample():
    cuts = CUTS.kind_cuts("geochemistry")
    fences = _fences(("Au", "FAE303", 1.0, ""), ("Cu", "IC40A", 10.0, ""))
    lab = _population("Au", [0.5, 0.5, 9.0])
    lab["sample_id"] = ["NK26-001", "NK26-002", "NK26-003"]
    pxrf = pd.concat([_population("Au", [9.0, 9.0, 9.0, 9.0]), _population("Cu", [50.0] * 2)])
    # Two of the pXRF samples are the laboratory's, written differently; the copper result of
    # one of them has no laboratory result to give way to.
    pxrf["sample_id"] = ["nk26-001", "NK-26-002", "NK26-010", "NK26-011", "nk26-001", "NK26-012"]
    judged = sources.judged_samples(
        [("assay/soil", lab, fences), ("pxrf/soil", pxrf, fences)], cuts
    )
    kept, left = sources.prefer_laboratory(judged, ["assay/soil"])
    assert left.to_dict("records") == [
        {"population": "pxrf/soil", "element": "Au", "left_for_laboratory": 2}
    ]
    pxrf_gold = kept[(kept.population == "pxrf/soil") & (kept.element == "Au")]
    assert sorted(pxrf_gold.sample_id) == ["NK26-010", "NK26-011"]
    assert len(kept[(kept.population == "pxrf/soil") & (kept.element == "Cu")]) == 2
    assert len(kept[kept.population == "assay/soil"]) == 3


def test_a_pxrf_interval_gives_way_to_the_laboratory_composite_of_its_trench():
    cuts = CUTS.kind_cuts("geochemistry")
    lab = _population("Zn", [500.0])
    lab["sample_id"] = ["NK26-CH001"]
    pxrf = _population("Zn", [480.0, 520.0, 900.0])
    pxrf["sample_id"] = ["NK26-CH001-01", "nk26-ch001-02", "NK26-CH009-01"]
    judged = sources.judged_rocks(
        [("assay/channel", lab, _fences()), ("pxrf/channel", pxrf, _fences())], cuts, tails=False
    )
    units = {"NK26-CH001-01": "NK26-CH001", "NK26-CH001-02": "NK26-CH001"}
    kept, left = sources.prefer_laboratory(judged, ["assay/channel"], units)
    assert left.to_dict("records") == [
        {"population": "pxrf/channel", "element": "Zn", "left_for_laboratory": 2}
    ]
    assert sorted(kept.sample_id) == ["NK26-CH001", "NK26-CH009-01"]


def test_the_levels_table_records_each_populations_fences_and_why_an_element_is_unjudged():
    cuts = CUTS.kind_cuts("geochemistry")
    soils = pd.concat(
        [
            _population("Au", np.arange(1.0, 31.0)),
            _population("Ag", [1.0, 1.0, 1.0], censored=(0, 1, 2), limit=2.0),
        ]
    )
    fences = _fences(("Au", "FAE303", np.nan, "below detection"), ("Ag", "IC40A", 0.5, ""))
    judged_soils = sources.judged_samples([("assay/soil", soils, fences)], cuts)
    chips = _population("Au", np.arange(1.0, 41.0))
    judged_chips = sources.judged_rocks([("assay/rock_chip", chips, _fences())], cuts, tails=False)
    levels = sources.judged_levels(
        judged_soils,
        judged_chips,
        left={("soil", "assay/soil", "Au"): 0, ("rock chip", "pxrf/channel", "Zn"): 7},
        held_out={("soil", "pxrf/soil", "Zn"): "r 0.41 below 0.7"},
    )
    rows = {(row.role, row.population, row.element): row for row in levels.itertuples()}
    gold = rows[("soil", "assay/soil", "Au")]
    assert gold.fence_rule == "percentile"
    assert gold.fence_ppm == pytest.approx(np.percentile(np.arange(1.0, 31.0), 95))
    assert (gold.results, gold.judged, gold.anomalous) == (30, 30, 2)
    silver = rows[("soil", "assay/soil", "Ag")]
    assert silver.judged == 0 and "3 of 3 results below detection" in silver.reason
    chip = rows[("rock chip", "assay/rock_chip", "Au")]
    assert chip.moderate_ppm == pytest.approx(np.percentile(np.arange(1.0, 41.0), 75))
    assert chip.strong_ppm == pytest.approx(np.percentile(np.arange(1.0, 41.0), 90))
    assert "pXRF laboratory gate" in rows[("soil", "pxrf/soil", "Zn")].reason
    # A pXRF element whose every result gave way to the laboratory's still has its row.
    channel = rows[("rock chip", "pxrf/channel", "Zn")]
    assert (channel.results, channel.left_for_laboratory) == (0, 7)
    assert channel.fence_rule == "left for laboratory" and "7 results" in channel.reason
    unjudged = sources.unjudged(levels, "soil")
    assert set(unjudged) == {"Ag", "Zn"}
    assert "below detection" in unjudged["Ag"]
    # A suite whose silver is judged nowhere says why, from the licence's own populations.
    found = evidence.geochemistry_levels(
        AREA.footprint, judged_soils, {"silver": ["Ag", "Au"]}, cuts, unjudged=unjudged
    )
    assert "below detection" in found["silver"].measure["elements_not_observed"]["Ag"]


def _chips():
    """Forty chips of one population across the licence: thirty outside the area, and inside it
    the ten richest in gold and the ten poorest in bismuth."""

    gold = np.arange(1.0, 41.0)
    return pd.concat(
        [
            _population("Au", gold[:30], x0=700.0),
            _population("Au", gold[30:]),
            _population("Bi", gold[10:], x0=700.0),
            _population("Bi", gold[:10]),
        ],
        ignore_index=True,
    )


def test_rock_chips_count_only_at_their_own_populations_higher_percentiles():
    cuts = CUTS.kind_cuts("geochemistry")
    judged = sources.judged_rocks([("assay/rock_chip", _chips(), _fences())], cuts, tails=False)
    gold = judged[judged.element == "Au"]
    assert gold.moderate_ppm.iloc[0] == pytest.approx(np.percentile(np.arange(1.0, 41.0), 75))
    assert gold.strong_ppm.iloc[0] == pytest.approx(np.percentile(np.arange(1.0, 41.0), 90))
    found = evidence.rock_levels(AREA.footprint, judged, {"gold": ["Au", "Bi"]}, cuts, rule=BEFORE)
    # Four of the area's ten chips reach the 90th percentile, twice the tenth it leaves above
    # it; none of its bismuth reaches even the 75th.
    assert found["gold"].levels == ("strong",)
    assert found["gold"].measure["strong_elements"] == ["Au"]
    gold = found["gold"].measure["elements"]["Au"]
    assert gold["strong_share"] == 0.4
    assert gold["populations"]["assay/rock_chip"] == {"judged": 10, "moderate": 10, "strong": 4}
    # Ten chips against k = 1 / (1 - 0.9) = 10: the suite counts as half of one observation.
    support = found["gold"].support
    assert support is not None and support.weight == pytest.approx(0.5)
    quiet = evidence.rock_levels(AREA.footprint, judged, {"bismuth": ["Bi"]}, cuts, rule=BEFORE)
    assert quiet["bismuth"].levels == ("absent",)


def test_a_rock_chip_population_too_small_for_its_percentiles_judges_nothing():
    cuts = CUTS.kind_cuts("geochemistry")
    few = _population("Au", [1.0, 2.0, 30.0, 40.0, 0.0], censored=(4,), limit=0.5)
    judged = sources.judged_rocks([("assay/rock_chip", few, _fences())], cuts, tails=False)
    assert judged.strong.isna().all() and judged.strong_ppm.isna().all()
    found = evidence.rock_levels(AREA.footprint, judged, {"gold": ["Au"]}, cuts)
    assert found["gold"].levels is None
    many = _population("Au", np.arange(1.0, 21.0), censored=(0, 1), limit=0.5)
    flags = sources.judged_rocks([("assay/rock_chip", many, _fences())], cuts, tails=False).strong
    # A result below a detection limit under the percentile is below it.
    assert not pd.isna(flags.iloc[0]) and not bool(flags.iloc[0])


def _above_maximum_population():
    """A hundred detections from 1 to 5 ppm, with a result below a limit of 80 ppm, one over a
    ceiling of 4, one never read, and one below a limit of 3, and the fence background_fence
    suppresses for lying above every detection."""

    from mining_pipeline.core.geochemistry import geochem

    detected = np.linspace(1.0, 5.0, 100)
    values = _population("Sn", [*detected, 0.0, 4.0, np.nan, 0.0], censored=(100, 103))
    values.loc[100, "limit_ppm"] = 80.0
    values.loc[103, "limit_ppm"] = 3.0
    values["over_range"] = [*([False] * 101), True, False, False]
    fence, reason = geochem.background_fence(
        detected, detection_limits=[80.0, 3.0], rule=geochem.FenceRule(iqr_multiple=4.0)
    )
    assert fence is None and geochem.fence_status(reason) == geochem.ABOVE_MAXIMUM
    return values, reason


def _states(judged) -> list[bool | None]:
    return [None if pd.isna(value) else bool(value) for value in judged.anomalous]


def test_a_fence_above_every_detection_clears_only_what_its_results_settle():
    """CHEM-10: a fence above every detection says no detection exceeds it. It says nothing of a
    result below a limit above the detections, over a ceiling, or never read, so those stay
    unknown rather than becoming negative evidence."""

    cuts = CUTS.kind_cuts("geochemistry")
    values, reason = _above_maximum_population()
    judged = sources.judged_samples(
        [("assay/soil", values, _fences(("Sn", "IC40A", np.nan, reason)))], cuts
    )
    assert set(judged.fence_rule) == {"above_maximum"}
    states = _states(judged)
    assert states[:100] == [False] * 100
    assert states[100:] == [None, None, None, False]


def test_an_above_maximum_status_is_read_from_its_template_not_from_any_prose():
    from mining_pipeline.core.geochemistry import geochem

    cuts = CUTS.kind_cuts("geochemistry")
    values, reason = _above_maximum_population()
    other = "too few detections; not at or above the observed maximum of anything"
    assert geochem.fence_status(other) is None
    judged = sources.judged_samples(
        [("assay/soil", values, _fences(("Sn", "IC40A", np.nan, other)))], cuts
    )
    assert "above_maximum" not in set(judged.fence_rule)


def test_one_methods_fence_above_its_detections_does_not_judge_another_methods_results():
    cuts = CUTS.kind_cuts("geochemistry")
    values, reason = _above_maximum_population()
    fences = _fences(("Sn", "IC40A", np.nan, reason), ("Sn", "XRF15B", np.nan, "1 detection(s)"))
    judged = sources.judged_samples([("assay/soil", values, fences)], cuts)
    assert "above_maximum" not in set(judged.fence_rule)
    both = _fences(("Sn", "IC40A", np.nan, reason), ("Sn", "XRF15B", np.nan, reason))
    judged = sources.judged_samples([("assay/soil", values, both)], cuts)
    states = _states(judged)
    # Each detection is at most its own method's maximum, so under its own method's fence;
    # which method a result below a limit belongs to is not known here, so it stays unknown.
    assert states[:100] == [False] * 100 and states[100:] == [None] * 4


def test_an_over_range_chip_is_judged_by_what_its_ceiling_settles():
    """CHEM-03: a chip over a ceiling is known only to exceed it. Under a percentile it may lie
    on either side (1.1 or 300 ppm are both over a ceiling of 1), so it is unknown there, not
    below; at or over a ceiling at or above the percentile it reaches it."""

    cuts = CUTS.kind_cuts("geochemistry")
    values = [1.0, *np.arange(2.0, 21.0)]
    low = _population("Au", values)
    low["over_range"] = [True, *([False] * 19)]
    judged = sources.judged_rocks([("assay/rock_chip", low, _fences())], cuts, tails=False)
    strong = judged.strong_ppm.iloc[0]
    assert strong == pytest.approx(np.percentile(values, 90))
    assert pd.isna(judged.moderate.iloc[0]) and pd.isna(judged.strong.iloc[0])
    assert judged.strong.iloc[1:].notna().all(), "the measured chips are judged as before"

    high = _population("Au", [*np.arange(1.0, 20.0), 50.0])
    high["over_range"] = [*([False] * 19), True]
    judged = sources.judged_rocks([("assay/rock_chip", high, _fences())], cuts, tails=False)
    assert bool(judged.strong.iloc[-1]) and bool(judged.moderate.iloc[-1])

    tied = [*np.arange(1.0, 18.0), 18.0, 18.0, 20.0]
    at = _population("Au", tied)
    at["over_range"] = [*([False] * 18), True, False]
    judged = sources.judged_rocks([("assay/rock_chip", at, _fences())], cuts, tails=False)
    assert judged.strong_ppm.iloc[0] == pytest.approx(18.0)
    assert bool(judged.strong.iloc[18]), "over a ceiling at the percentile reaches it"


#: CHEM-02 (``EvidenceSettings.rock_identified_tails``): each rock-chip percentile drawn only
#: where its population's results identify it, each level's share taken over the chips known at
#: that level, against the share of the population at or above it, ties included.
TAILS = replace(BEFORE, rock_identified_tails=True)


def _audit_silver():
    """The external audit's Nudengiin Khar 2025 silver: 123 of 157 chips below a 2 ppm limit
    and 34 detections from 2 ppm up, every chip inside the area."""

    detected = [2.0, 2.0, 2.0, 3.0, 3.0, 3.0, 3.0, 3.0, 3.0, 4.0, 4.0, 4.0, 4.0, 5.0, 5.0, 6.0]
    detected += [6.0, 7.0, 7.0, 8.0, 9.0, 11.0, 12.0, 14.0, 15.0, 18.0, 21.0, 25.0, 30.0]
    detected += [38.0, 45.0, 60.0, 90.0, 140.0]
    assert len(detected) == 34
    return _population("Ag", [0.0] * 123 + detected, censored=range(123), limit=2.0, x0=420.0)


def test_a_uniform_rock_population_is_no_anomaly_under_identified_tails():
    """CHEM-02: every chip of a uniform population lies at its percentiles, so the inclusive
    comparison flags all of them and the earlier method reads a strong suite from a medium
    with no contrast at all. Measured against the share of its own population at or above
    each level, ties included, the target holds no more than background and is absent."""

    cuts = CUTS.kind_cuts("geochemistry")
    flat = pd.concat(
        [_population("Au", [5.0] * 20), _population("Bi", [5.0] * 20)], ignore_index=True
    )
    suites = {"gold": ["Au", "Bi"]}
    recorded = sources.judged_rocks([("assay/rock_chip", flat, _fences())], cuts, tails=False)
    assert recorded.strong.all(), "the earlier method flags every chip"
    found = evidence.rock_levels(AREA.footprint, recorded, suites, cuts, rule=BEFORE)
    assert found["gold"].levels == ("strong",)

    judged = sources.judged_rocks([("assay/rock_chip", flat, _fences())], cuts, tails=True)
    assert judged.strong.all() and (judged.strong_tail == 1.0).all()
    found = evidence.rock_levels(AREA.footprint, judged, suites, cuts, rule=TAILS)["gold"]
    assert found.levels == ("absent",)
    gold = found.measure["elements"]["Au"]
    assert gold["strong_share"] == 1.0 and gold["strong_expected"] == 1.0
    assert found.measure["shares_needed"]["Au"]["strong"] == pytest.approx(2.0)


def test_a_percentile_set_by_results_below_detection_is_not_drawn_and_counts_no_chip():
    """CHEM-02, the audit's silver: the 75th percentile lies among the chips below 2 ppm, so it
    could be anywhere from 0 to 2 ppm and is not identified, while the 90th lies among the
    detections. The earlier method leaves every chip below the limit out of both levels
    (unknown at the 75th) and reads 17 of 34 at the 90th; read per level, those chips are known
    to lie under the 90th and count in its share, which is then the population's own."""

    cuts = CUTS.kind_cuts("geochemistry")
    silver = _audit_silver()
    suites = {"silver": ["Ag"]}
    single = {**cuts, "minimum_elements": 1}
    recorded = sources.judged_rocks(
        [("assay/rock_chip_2025", silver, _fences())], cuts, tails=False
    )
    assert recorded.moderate_ppm.iloc[0] == 2.0 and recorded.moderate.isna().sum() == 123
    found = evidence.rock_levels(AREA.footprint, recorded, suites, single, rule=BEFORE)["silver"]
    above = int(recorded.strong.fillna(False).sum())
    assert found.measure["elements"]["Ag"]["strong_share"] == pytest.approx(above / 34)
    assert found.levels == ("strong",)

    judged = sources.judged_rocks([("assay/rock_chip_2025", silver, _fences())], cuts, tails=True)
    assert judged.moderate_ppm.isna().all() and judged.moderate.isna().all()
    assert "not identified" in judged.percentile_note.iloc[0]
    assert judged.strong_ppm.iloc[0] == recorded.strong_ppm.iloc[0]
    # A chip below a 2 ppm limit is below a 90th percentile above it.
    assert judged.strong.notna().all()
    found = evidence.rock_levels(AREA.footprint, judged, suites, single, rule=TAILS)["silver"]
    silver_read = found.measure["elements"]["Ag"]
    assert silver_read["results_strong"] == 157 and silver_read["results_moderate"] == 0
    assert silver_read["strong_share"] == pytest.approx(above / 157)
    assert silver_read["strong_expected"] == pytest.approx(above / 157)
    assert found.levels == ("absent",)
    levels = sources.judged_levels(None, judged)
    assert "not identified" in levels.percentile_note.iloc[0]


def test_identified_tails_still_read_a_target_that_stands_out_and_a_tied_maximum():
    """CHEM-02: the alternative still finds what stands out. Forty chips with the ten richest
    in the area read strong as before; a tied maximum leaves more than a tenth at the 90th
    percentile, which the background share then says; chips over a ceiling at the top leave
    the 90th percentile unidentified."""

    cuts = CUTS.kind_cuts("geochemistry")
    judged = sources.judged_rocks([("assay/rock_chip", _chips(), _fences())], cuts, tails=True)
    found = evidence.rock_levels(AREA.footprint, judged, {"gold": ["Au", "Bi"]}, cuts, rule=TAILS)
    assert found["gold"].levels == ("strong",)
    assert found["gold"].measure["elements"]["Au"]["strong_expected"] == pytest.approx(0.1)

    tied = _population("Au", [*np.arange(1.0, 18.0), 20.0, 20.0, 20.0])
    judged = sources.judged_rocks([("assay/rock_chip", tied, _fences())], cuts, tails=True)
    assert judged.strong_ppm.iloc[0] == 20.0
    assert judged.strong_tail.iloc[0] == pytest.approx(3 / 20)

    capped = _population("Au", np.arange(1.0, 21.0))
    capped["over_range"] = [*([False] * 17), True, True, True]
    judged = sources.judged_rocks([("assay/rock_chip", capped, _fences())], cuts, tails=True)
    assert judged.strong_ppm.isna().all() and judged.strong.isna().all()
    assert np.isfinite(judged.moderate_ppm.iloc[0])
    assert bool(judged.moderate.iloc[-1]), "over a ceiling above the 75th reaches it"


# --------------------------------------------------------------------------- mineral systems


def _system(counts, *, minimum=2):
    from rasterio.transform import from_origin

    counts = np.asarray(counts, dtype=np.uint8)
    observed = counts != evidence_inputs.NOT_OBSERVED
    return evidence_inputs.SystemRaster(
        "porphyry",
        counts,
        from_origin(0.0, 1000.0, 10.0, 10.0),
        minimum,
        float(np.mean(counts[observed] >= minimum)),
        "test",
    )


def test_a_system_is_expressed_where_it_stands_above_its_runs_own_share():
    counts = np.ones((100, 100), dtype=np.uint8)
    counts[40:60, 40:60] = 3  # rows 40-60 run from 600 m down to 400 m north
    counts[:, 90:] = evidence_inputs.NOT_OBSERVED
    system = _system(counts)
    cuts = CUTS.kind_cuts("mineral_system")
    inside = evidence.mineral_system_levels(AREA.footprint, {"porphyry": system}, cuts)
    assert inside["porphyry"].levels == ("expressed",)
    assert inside["porphyry"].measure["ratio"] > 2
    elsewhere = evidence.mineral_system_levels(box(0, 0, 200, 200), {"porphyry": system}, cuts)
    assert elsewhere["porphyry"].levels == ("not_expressed",)
    unseen = evidence.mineral_system_levels(box(920, 0, 1000, 200), {"porphyry": system}, cuts)
    assert unseen["porphyry"].levels is None


# --------------------------------------------------------------------------- geology


TABLE = sources.RockUnits.model_validate(
    {
        "units": [
            {"name": "cover", "tokens": ["Q"], "host": None},
            {"name": "granite", "tokens": ["γ"], "host": "felsic_intrusive", "intrusive": True},
            {
                "name": "diorite",
                "tokens": ["δ"],
                "host": "intermediate_mafic_intrusive",
                "intrusive": True,
            },
            {"name": "volcanic", "tokens": ["D₁ul"], "host": "volcanic"},
        ],
        "basis": "test legend",
    }
)


def _map(rows):
    import geopandas as gpd

    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"unit": [code for code, _ in rows]}, geometry=[shape for _, shape in rows], crs=32649
    )


def _geology(with_area_map: bool = True):
    licence = _map(
        [
            ("γ₂C₂b", box(0, 0, 300, 1000)),
            ("D₁ul", box(300, 0, 1000, 900)),
            ("apQ₂", box(300, 900, 1000, 1000)),
        ]
    )
    layers = [("licence", None, licence)]
    if with_area_map:
        layers.append(
            (
                "area A",
                "A",
                _map([("δ₁C₂b", box(400, 400, 450, 600)), ("D₁ul", box(450, 400, 600, 600))]),
            )
        )
    return sources.rock_units(layers, TABLE)


def test_both_geology_kinds_come_from_the_most_detailed_map_that_covers_the_ground():
    found = evidence.geology_levels(
        AREA.footprint,
        _geology(),
        CUTS.kind_cuts("intrusion_proximity"),
        CUTS.kind_cuts("host_rock"),
    )
    assert found["host_rock"].levels == ("intermediate_mafic_intrusive", "volcanic")
    assert found["host_rock"].measure["shares"]["volcanic"] == pytest.approx(0.75)
    # The area map's diorite puts a quarter of the area inside an intrusion; the rest is within
    # 300 m of it.
    assert found["intrusion_proximity"].levels == ("inside", "proximal")
    # Beyond the area map the licence map gives both; the area map's diorite still counts as an
    # intrusion where it is drawn, 350 m and more from this ground.
    licence_only = evidence.geology_levels(
        box(800, 400, 1000, 600),
        _geology(),
        CUTS.kind_cuts("intrusion_proximity"),
        CUTS.kind_cuts("host_rock"),
    )
    assert licence_only["host_rock"].levels == ("volcanic",)
    assert licence_only["intrusion_proximity"].levels == ("distal",)
    cover = evidence.geology_levels(
        box(400, 920, 600, 1000),
        _geology(),
        CUTS.kind_cuts("intrusion_proximity"),
        CUTS.kind_cuts("host_rock"),
    )
    assert cover["host_rock"].levels is None


def test_barren_grounds_map_rows_are_the_governing_maps_own_shares_inside_the_licence():
    geology = _geology()
    cuts = CUTS.kind_cuts("intrusion_proximity")
    whole = evidence.mapped_shares(geology, cuts)
    # The licence map's granite (0.3 km²) and volcanic rock (0.63 km²), with the area map's
    # diorite (0.01 km²) and volcanic rock in place of the licence map's beneath them; the
    # cover is left out of the host classes, as a target's host leaves it out.
    classed = 0.3 + 0.63
    assert whole["host_rock"] == pytest.approx(
        {
            "felsic_intrusive": 0.3 / classed,
            "intermediate_mafic_intrusive": 0.01 / classed,
            "volcanic": 0.62 / classed,
        }
    )
    # The bands are shares of all the ground drawn, cover included.
    assert whole["intrusion_proximity"]["inside"] == pytest.approx(0.31)
    assert sum(whole["intrusion_proximity"].values()) == pytest.approx(1.0)
    # Inside a licence outline only its own ground counts; an intrusion outside it still sets
    # the bands of the ground beside it: the granite west of this strip makes its western 300 m
    # proximal and the rest distal.
    outline = box(300, 0, 1000, 100)
    inside = evidence.mapped_shares(geology, cuts, outline)
    assert inside["host_rock"] == pytest.approx({"volcanic": 1.0})
    assert inside["intrusion_proximity"] == pytest.approx(
        {"inside": 0.0, "proximal": 3 / 7, "distal": 4 / 7, "remote": 0.0}, abs=1e-6
    )
    compiled = _compiled({"greisen": 0.25, "epithermal_ag_au": 0.25, "barren_lithology": 0.5})
    local = evidence.barren_from_map(compiled, geology, outline)
    row = local.model.likelihoods["host_rock"]["barren_lithology"]
    weight = compiled.catalogue.priors.barren.from_map.generic_share.value
    generic = compiled.model.likelihoods["host_rock"]["barren_lithology"]
    assert row["volcanic"] == pytest.approx((1 - weight) + weight * generic["volcanic"])
    assert local.barren_rows is not None
    assert "inside the licence outline" in local.barren_rows["source"]
    # Ground of the licence's commonest rock says little: the epithermal model's volcanic host
    # (0.6) against barren ground's 0.2 in the catalogue, against nearly all of it here.
    volcanic = {"host_rock": evidence_contract.Observation(("volcanic",), "test")}
    before = evidence_contract.score(compiled, volcanic)["support_ratios"]["epithermal_ag_au"]
    after = evidence_contract.score(local, volcanic)["support_ratios"]["epithermal_ag_au"]
    assert before == pytest.approx(0.6 / generic["volcanic"])
    assert after == pytest.approx(0.6 / row["volcanic"]) and after < 1.0


def test_an_area_map_overrides_the_licence_maps_intrusion_beneath_it():
    # The licence map draws granite over the whole west strip; an area map, the more detailed,
    # draws volcanic rock over its southern part. There the target is volcanic and outside the
    # intrusion, as the area map says, not volcanic and inside the licence map's granite.
    licence = _map([("γ₂C₂b", box(0, 0, 300, 1000)), ("D₁ul", box(300, 0, 1000, 1000))])
    area = _map([("D₁ul", box(0, 0, 300, 300))])
    geology = sources.rock_units([("licence", None, licence), ("area Z", "Z", area)], TABLE)
    cuts = (CUTS.kind_cuts("intrusion_proximity"), CUTS.kind_cuts("host_rock"))
    under = evidence.geology_levels(box(0, 0, 300, 250), geology, *cuts)
    assert under["host_rock"].levels == ("volcanic",)
    assert under["intrusion_proximity"].levels == ("proximal",)
    # A footprint across the area map's edge reads each half from its own map, alike for both.
    across = evidence.geology_levels(box(0, 200, 300, 400), geology, *cuts)
    assert across["host_rock"].measure["shares"] == pytest.approx(
        {"volcanic": 0.5, "felsic_intrusive": 0.5}
    )
    assert across["intrusion_proximity"].measure["shares"]["inside"] == pytest.approx(0.5)


def test_proximity_is_scored_given_the_host_rock_so_the_two_count_once():
    from mining_pipeline.core.interpretation.deposit_hypotheses import posterior

    compiled = _compiled({"greisen": 0.25, "cu_au_skarn": 0.25, "barren_lithology": 0.5})
    model = compiled.model
    rows = model.likelihoods
    inside = posterior(
        model, {"host_rock": ("felsic_intrusive",), "intrusion_proximity": ("inside",)}
    )
    host = posterior(model, {"host_rock": ("felsic_intrusive",)})
    # Inside an intrusion is the felsic host read again: it adds nothing to the host's factor.
    assert inside["log_likelihood"] == pytest.approx(host["log_likelihood"])
    assert inside["contributions"]["intrusion_proximity"]["likelihood"] == pytest.approx(
        dict.fromkeys(model.keys, 1.0)
    )
    # Outside an intrusion the band takes its row without the inside share.
    outside = posterior(model, {"host_rock": ("volcanic",), "intrusion_proximity": ("proximal",)})
    for key in model.keys:
        band = rows["intrusion_proximity"][key]
        expected = math.log(rows["host_rock"][key]["volcanic"]) + math.log(
            band["proximal"] / (1.0 - band["inside"])
        )
        assert outside["log_likelihood"][key] == pytest.approx(expected)
    # Without the host the band is the link's marginal: inside as often as an intrusive host.
    alone = posterior(model, {"intrusion_proximity": ("inside",)})
    for key in model.keys:
        host_row = rows["host_rock"][key]
        assert math.exp(alone["log_likelihood"][key]) == pytest.approx(
            host_row["felsic_intrusive"] + host_row["intermediate_mafic_intrusive"]
        )
    contribution = outside["contributions"]["intrusion_proximity"]
    assert (contribution["given_by"], contribution["given_levels"]) == ("host_rock", ["volcanic"])


def test_a_proximity_the_host_rules_out_is_left_out_and_the_host_kept():
    found = evidence.conditioned(
        {
            "host_rock": evidence_contract.Observation(("felsic_intrusive",), "test"),
            "intrusion_proximity": evidence_contract.Observation(("proximal",), "test"),
        },
        CUTS.model,
    )
    assert found["host_rock"].levels == ("felsic_intrusive",)
    assert not found["intrusion_proximity"].observed
    assert "left out" in found["intrusion_proximity"].reason
    # A host that allows a non-intrusive class leaves the band possible.
    kept = evidence.conditioned(
        {
            "host_rock": evidence_contract.Observation(("felsic_intrusive", "volcanic"), "test"),
            "intrusion_proximity": evidence_contract.Observation(("proximal",), "test"),
        },
        CUTS.model,
    )
    assert kept["intrusion_proximity"].levels == ("proximal",)


@pytest.mark.parametrize(
    ("ip", "resistivity", "weight"),
    [
        (("chargeable_conductive",), ("conductive",), 0.5),
        (("chargeable_resistive",), ("resistive", "neutral"), 0.5),
        (("chargeable_conductive", "chargeable_resistive"), ("conductive",), 1.0),
        (("not_chargeable",), ("conductive",), 1.0),
        (("chargeable_conductive",), None, 1.0),
    ],
)
def test_ip_and_resistivity_count_once_where_the_ip_reads_the_resistivity_split(
    ip, resistivity, weight
):
    observations = {
        "ip": evidence_contract.Observation(ip, "test"),
        "resistivity": evidence_contract.Observation(resistivity, "test"),
    }
    weights = evidence_contract.weights(CUTS, observations)
    assert weights["ip"] == weight
    if resistivity is not None:
        assert weights["resistivity"] == weight
        group = "electrical" if weight < 1.0 else "ip"
        assert evidence_contract.dependency_group("ip", observations) == group
    else:
        assert "resistivity" not in weights


def test_ip_and_resistivity_read_from_one_survey_count_once_whatever_the_ip_reads(tmp_path):
    from mining_pipeline.engine.workflows.deposit_hypotheses import read_ip

    def observations(ip_readings, rho_readings):
        return {
            "ip": evidence_contract.Observation(("not_chargeable",), "t", readings=ip_readings),
            "resistivity": evidence_contract.Observation(
                ("conductive",), "t", readings=rho_readings
            ),
        }

    # A joint model's chargeability fit of line T1 and the model's resistivity of T1 to T3:
    # one acquisition, so one weight shared, though the IP reads no split.
    same = observations(("sha256:T1",), ("sha256:T1", "sha256:T2", "sha256:T3"))
    group = evidence_contract.dependency_group("ip", same, REVIEWED.dependence)
    assert group == evidence_contract.ELECTRICAL
    assert evidence_contract.weights(REVIEWED, same) == pytest.approx(
        {"ip": 0.5, "resistivity": 0.5}
    )
    # Without the acquisition group: the IP reading no split, the two count apart.
    assert evidence_contract.dependency_group("ip", same) == "ip"
    assert evidence_contract.weights(CUTS, same) == pytest.approx({"ip": 1.0, "resistivity": 1.0})
    # Another survey's line: independent evidence, each counted whole.
    apart = observations(("sha256:L9",), ("sha256:T1", "sha256:T2"))
    assert evidence_contract.weights(REVIEWED, apart) == pytest.approx(
        {"ip": 1.0, "resistivity": 1.0}
    )
    # The record keeps the readings, so a run read back weighs them as it did.
    back = {
        name: evidence_contract.Observation.from_record(json.loads(json.dumps(item.record())))
        for name, item in same.items()
    }
    assert evidence_contract.weights(REVIEWED, back) == evidence_contract.weights(REVIEWED, same)
    # As read: a joint model's east fit and its resistivity name their common line.
    fits, layers, _bodies, _facts = read_ip([_grouped_ip3d_run(tmp_path, (0, 1))], [], 32648, [])
    east = Target(
        "area:east", evidence_inputs.AREA, "east", "east",
        box(600_125, 5_000_050, 600_200, 5_000_150), 0.0, 200.0,
    )  # fmt: skip
    read = {
        "ip": geophysical_levels.ip_level(east, fits, CUTS.kind_cuts("ip"), rule=REVIEWED_RULE),
        "resistivity": geophysical_levels.resistivity_level(
            east, layers, CUTS.kind_cuts("resistivity"), rule=REVIEWED_RULE
        ),
    }
    assert read["ip"].scored and read["resistivity"].scored
    # The east fit reads the area, and the west fit's chargeable cells beside it make it
    # adjacent: both lines' readings are what the level rests on (audit HYP-09).
    assert read["ip"].levels == ("adjacent_chargeable",)
    assert read["ip"].readings == ("sha256:T1-hash", "sha256:T2-hash")
    group = evidence_contract.dependency_group("ip", read, REVIEWED.dependence)
    assert group == evidence_contract.ELECTRICAL


def test_a_map_code_no_rock_unit_matches_is_refused():
    with pytest.raises(ValueError, match="C₁"):
        sources.rock_units([("licence", None, _map([("C₁", box(0, 0, 10, 10))]))], TABLE)


def test_a_digitised_polygon_that_crosses_itself_is_measured_on_its_repaired_outline():
    from shapely.geometry import Polygon

    # A bow tie drawn as one ring: two 100 m triangles meeting at a point.
    bow_tie = Polygon([(0, 0, 5), (100, 100, 5), (100, 0, 5), (0, 100, 5), (0, 0, 5)])
    geology = sources.rock_units([("licence", None, _map([("D₁ul", bow_tie)]))], TABLE)
    assert not geology.units.geometry.has_z.any()
    found = evidence.geology_levels(
        box(0, 0, 100, 100),
        geology,
        CUTS.kind_cuts("intrusion_proximity"),
        CUTS.kind_cuts("host_rock"),
    )
    assert found["host_rock"].levels == ("volcanic",)
    assert found["intrusion_proximity"].levels == ("remote",)


# --------------------------------------------------------------------------- bodies


def test_a_bodys_shape_size_and_depth_follow_the_cuts_and_an_area_shows_none():
    body = Target(
        "body:b",
        evidence_inputs.BODY,
        "b",
        "A",
        box(0, 0, 10, 10),
        10.0,
        200.0,
        {"shape": "tabular", "shape_class": "tabular", "dip_deg": 70.0, "length_m": 900.0,
         "depth_to_top_m": 10.0},
    )  # fmt: skip
    found = evidence.body_levels(body, CUTS)
    assert (found["shape"].levels, found["size"].levels, found["depth"].levels) == (
        ("tabular_steep",),
        ("large",),
        ("near_surface",),
    )
    from dataclasses import replace

    open_body = evidence.body_levels(
        replace(body, geometry={**body.geometry, "shape": "open"}), CUTS
    )
    assert open_body["shape"].levels is None
    assert all(item.levels is None for item in evidence.body_levels(AREA, CUTS).values())


@pytest.mark.parametrize(
    ("length", "size"), [(249.9, "small"), (250.0, "medium"), (300.0, "medium"), (750.0, "large")]
)
def test_a_bodys_size_is_read_on_its_longest_span_in_three_dimensions_and_says_so(length, size):
    """GEO-03: the size row is scored on a body's longest principal span in 3-D (``length_m``),
    which for an upright column 300 m tall and 100 m long in plan is 300 m, medium where its
    plan length would be small; its reason called that span a plan length."""

    body = Target(
        "body:b",
        evidence_inputs.BODY,
        "b",
        "A",
        box(0, 0, 100, 25),
        0.0,
        300.0,
        {"shape": "volume", "shape_class": "rod-like", "dip_deg": None, "length_m": length,
         "depth_to_top_m": 0.0},
    )  # fmt: skip

    found = evidence.body_levels(body, CUTS)["size"]

    assert found.levels == (size,)
    assert f"longest principal span in 3-D {length} m" in found.reason
    assert "plan length" not in found.reason


# --------------------------------------------------------------------------- assembly and score


def test_evidence_not_observed_is_left_out_of_the_posterior_with_its_reason():
    compiled = _compiled()
    inputs = evidence_inputs.EvidenceInputs(
        magnetic=[_cells(_ground)],
        missing={"geochemistry": "no assay or pXRF run was supplied"},
    )
    observations = evidence.assemble(AREA, inputs, compiled)
    assert set(observations) == set(compiled.model.likelihoods)
    observed = {name for name, item in observations.items() if item.observed}
    assert observed == {"magnetic"}
    assert observations["geochemistry:porphyry_mo"].reason == "no assay or pXRF run was supplied"
    scored = evidence_contract.score(compiled, observations)
    assert set(scored["contributions"]) == {"magnetic"}
    only = {
        key: compiled.model.priors[key] * compiled.model.likelihoods["magnetic"][key]["absent"]
        for key in compiled.model.keys
    }
    total = sum(only.values())
    assert scored["probabilities"] == pytest.approx({k: v / total for k, v in only.items()})
    assert scored["expected_levels"]["magnetic"]["cu_au_skarn"] == "direct"


def test_the_suites_read_from_the_same_samples_count_together_as_one_observation():
    compiled = _compiled()
    model = compiled.model
    absent = evidence_contract.Observation(("absent",), "nothing above its fences")
    observations = {
        "geochemistry:porphyry_mo": absent,
        "geochemistry:cu_au_skarn": absent,
        "mineral_system:porphyry": evidence_contract.Observation(("weak",), "test"),
        "magnetic": evidence_contract.Observation(("direct",), "test"),
        "ip": evidence_contract.Observation(None, "no line"),
    }
    assert evidence_contract.weights(compiled, observations) == {
        "geochemistry:porphyry_mo": 0.5,
        "geochemistry:cu_au_skarn": 0.5,
        "mineral_system:porphyry": 1.0,
        "magnetic": 1.0,
    }
    scored = evidence_contract.score(compiled, observations)
    assert scored["groups"] == {
        "geochemistry:porphyry_mo": "geochemistry",
        "geochemistry:cu_au_skarn": "geochemistry",
        "mineral_system:porphyry": "mineral_system",
        "magnetic": "magnetic",
    }
    expected = {
        key: model.priors[key]
        * (
            model.likelihoods["geochemistry:porphyry_mo"][key]["absent"]
            * model.likelihoods["geochemistry:cu_au_skarn"][key]["absent"]
        )
        ** 0.5
        * model.likelihoods["mineral_system:porphyry"][key]["weak"]
        * model.likelihoods["magnetic"][key]["direct"]
        for key in model.keys
    }
    total = sum(expected.values())
    assert scored["probabilities"] == pytest.approx({k: v / total for k, v in expected.items()})
    assert scored["contributions"]["geochemistry:cu_au_skarn"]["weight"] == 0.5


def test_the_rock_chip_suites_together_weigh_the_declared_fraction_of_one_observation():
    compiled = _compiled()
    model = compiled.model
    strong = evidence_contract.Observation(("strong",), "rich chips")
    observations = {
        "rock_geochemistry:porphyry_mo": strong,
        "rock_geochemistry:cu_au_skarn": strong,
    }
    assert compiled.cut("geochemistry", "rock_family_weight") == 0.5
    assert (
        model.likelihoods["rock_geochemistry:porphyry_mo"]
        == (model.likelihoods["geochemistry:porphyry_mo"])
    )
    scored = evidence_contract.score(compiled, observations)
    assert scored["contributions"]["rock_geochemistry:porphyry_mo"]["weight"] == 0.25
    expected = {
        key: model.priors[key]
        * (
            model.likelihoods["rock_geochemistry:porphyry_mo"][key]["strong"]
            * model.likelihoods["rock_geochemistry:cu_au_skarn"][key]["strong"]
        )
        ** 0.25
        for key in model.keys
    }
    total = sum(expected.values())
    assert scored["probabilities"] == pytest.approx({k: v / total for k, v in expected.items()})
    lighter = _compiled(
        evidence_cuts={
            "geochemistry": {"rock_family_weight": {"value": 0.2, "basis": "a licence's choice"}}
        }
    )
    assert evidence_contract.score(lighter, observations)["contributions"][
        "rock_geochemistry:cu_au_skarn"
    ]["weight"] == pytest.approx(0.1)


def test_an_observations_weight_is_its_groups_share_times_its_support_and_reliability():
    compiled = _compiled()
    model = compiled.model
    few = evidence_contract.Support(4.0, "judged results per element", 0.4, "test")
    half = evidence_contract.Reliability(0.5, "test")
    seen = evidence_contract.Support(120.0, "cells", 0.8, "test", covered_share=0.8)
    observations = {
        "geochemistry:porphyry_mo": evidence_contract.Observation(("strong",), "test", support=few),
        "geochemistry:cu_au_skarn": evidence_contract.Observation(
            ("absent",), "test", reliability=half
        ),
        "magnetic": evidence_contract.Observation(("direct",), "test", support=seen),
    }
    weights = evidence_contract.weights(compiled, observations)
    assert weights == pytest.approx(
        {"geochemistry:porphyry_mo": 0.2, "geochemistry:cu_au_skarn": 0.25, "magnetic": 0.8}
    )
    scored = evidence_contract.score(compiled, observations)
    expected = {
        key: model.priors[key]
        * model.likelihoods["geochemistry:porphyry_mo"][key]["strong"] ** 0.2
        * model.likelihoods["geochemistry:cu_au_skarn"][key]["absent"] ** 0.25
        * model.likelihoods["magnetic"][key]["direct"] ** 0.8
        for key in model.keys
    }
    total = sum(expected.values())
    assert scored["probabilities"] == pytest.approx({k: v / total for k, v in expected.items()})


def test_an_observation_without_a_reliability_is_recorded_and_set_aside():
    compiled = _compiled()
    direct = evidence_contract.Observation(("direct",), "test")
    system = evidence_contract.Observation(
        ("strong",), "test", reliability=evidence_contract.SATELLITE_SET_ASIDE
    )
    observations = {"magnetic": direct, "mineral_system:porphyry": system}
    assert (direct.status, system.status) == ("observed", "set aside")
    assert system.observed and not system.scored and system.weight == 0.0
    assert evidence_contract.Observation(None, "test").status == "not observed"
    assert set(evidence_contract.weights(compiled, observations)) == {"magnetic"}
    scored = evidence_contract.score(compiled, observations)
    alone = evidence_contract.score(compiled, {"magnetic": direct})
    assert set(scored["contributions"]) == {"magnetic"}
    assert scored["probabilities"] == pytest.approx(alone["probabilities"])
    with pytest.raises(ValueError, match="support weight"):
        evidence_contract.Support(3.0, "cells", 0.0, "test")
    with pytest.raises(ValueError, match="reliability"):
        evidence_contract.Reliability(1.5, "test")


def test_an_observation_is_read_back_from_its_record_exactly():
    item = evidence_contract.Observation(
        ("strong",),
        "test",
        {"cells": 3},
        given=("strong",),
        support=evidence_contract.Support(
            7.0, "judged results per element", 0.41, "b", covered_share=None
        ),
        source=("assay/soil", "pxrf/soil"),
        reliability=evidence_contract.Reliability(0.62, "a pXRF element"),
    )
    back = evidence_contract.Observation.from_record(json.loads(json.dumps(item.record())))
    assert back == replace(item, measure={})
    aside = evidence_contract.Observation(
        ("weak",), "test", reliability=evidence_contract.SATELLITE_SET_ASIDE
    )
    assert evidence_contract.Observation.from_record(aside.record()).status == "set aside"
    unseen = evidence_contract.Observation(None, "no run")
    assert evidence_contract.Observation.from_record(unseen.record()) == unseen


# --------------------------------------------------------------------------- from runs


def test_a_magnetic_runs_lattice_cells_and_bodies_give_their_levels(tmp_path):
    from mining_pipeline.core.interpretation import body_inventory as inventory
    from tests.test_body_inventory import CENTRE, _models, _write_scope

    (model,) = _models(_write_scope(tmp_path))
    result = inventory.volume_inventory(model)
    _owner, cells = sources.lattice_cells(model, result, "MAG:SCALAR")
    assert cells.supported.any() and np.nanmax(cells.value) == pytest.approx(0.05)
    over = Target(
        "area:slab",
        evidence_inputs.AREA,
        "slab",
        "slab",
        box(CENTRE[0] - 60, CENTRE[1] - 60, CENTRE[0] + 60, CENTRE[1] + 60),
        0.0,
        400.0,
    )
    # The column over the sheet holds about twice the run's share of high ground: only the
    # ground near the sheet is constrained, so the sheet is a sixth of the run's core.
    column = geophysical_levels.magnetic_level(over, [cells], CUTS.kind_cuts("magnetic"))
    assert column.measure["direct_ratio"] > 1.5
    (body,) = result.bodies
    target = sources.body_target(body, "body:slab", "slab")
    assert target.footprint.contains(over.footprint.centroid)
    # The run's own body, read in its own cells, is all of the run's high ground: none lies
    # outside it. Read as the prism of its footprint between its top and base, the dipping
    # sheet would take in most of the run's core, the ground above and below it, and the run
    # could not judge it.
    own = geophysical_levels.magnetic_level(target, [cells], CUTS.kind_cuts("magnetic"))
    assert own.levels == ("direct",) and own.measure["direct_share"] == 1.0
    assert own.measure["run_direct_share"] == 0.0
    from dataclasses import replace

    prism = geophysical_levels.magnetic_level(
        replace(target, points=None), [cells], CUTS.kind_cuts("magnetic")
    )
    assert prism.levels is None and "more than half" in prism.reason
    levels = evidence.body_levels(target, CUTS)
    assert levels["shape"].levels == ("tabular_moderate",)


def _ip3d_run(tmp_path):
    import pyvista as pv

    from tests.helpers.ip import _write_ip3d_scope

    metadata = {
        "scope": "IP_3D",
        "dc": {"status": "FIT_TARGET_REACHED"},
        "ip": {"status": "FIT_TARGET_REACHED"},
        "settings": {"doi": True},
        "depth_of_investigation": {
            "threshold": 0.4,
            "basis": {"dc": "reference_pair", "ip": "reference_pair"},
            "ip": {"usable": True},
            "dc": {"usable": True},
        },
    }
    run = _write_ip3d_scope(tmp_path / "ip3d", metadata, doi_value=0.1)
    scope = run / "inversion" / "IP_3D"
    path = scope / "IP_3D_Chargeability_Model_v01.vtu"
    grid = pv.read(path)
    charge = np.asarray(grid.cell_data["chargeability_mv_v"])
    # The chargeable block is conductive, the rest resistive; the resistivity DOI admits all.
    grid.cell_data["resistivity_ohm_m"] = np.where(charge >= 10.0, 20.0, 800.0)
    grid.cell_data["doi_dc_index"] = np.full(grid.n_cells, 0.1)
    grid.save(path)
    (scope / "IP_3D_Conductors_Inversion_Bodies_v01.json").write_text(
        json.dumps(
            {
                "bodies": [
                    {"quantity": "conductivity", "percentile": 90.0, "level": 10.0},
                    {"quantity": "conductivity", "percentile": 97.0, "level": 40.0},
                ]
            }
        ),
        encoding="utf-8",
    )
    return run, metadata


def test_a_joint_3d_runs_cells_carry_its_threshold_split_and_conductor_shell(tmp_path):
    from mining_pipeline.core.interpretation import body_inventory as inventory
    from mining_pipeline.core.interpretation import inventory_volumes

    run, _ = _ip3d_run(tmp_path)
    scope = run / "inversion" / "IP_3D"
    metadata = json.loads((scope / "IP_3D_Inversion_Metadata_v01.json").read_text("utf-8"))
    (model,) = inventory_volumes.ip_volume_models(
        scope / "IP_3D_Chargeability_Model_v01.vtu", metadata
    )
    result = inventory.volume_inventory(model)
    shells = sources.shell_levels(scope)
    assert shells == {"conductor_ms_m": 10.0}
    cells = sources.ip_volume_cells(model, result, metadata, "IP3D")
    assert cells.chargeable_mv_v == 5.0 and cells.resistivity_split_ohm_m == 800.0
    layer = sources.resistivity_cells(model, metadata, shells, "IP3D resistivity")
    assert layer is not None and layer.conductor_ms_m == 10.0 and cells.conductor_ms_m is None
    # The chargeable block: columns 2-5 of the 25 m grid from 600,000 E and 5,000,000 N.
    block = Target(
        "area:block", evidence_inputs.AREA, "block", "block",
        box(600_050, 5_000_050, 600_150, 5_000_150), 0.0, 200.0,
    )  # fmt: skip
    ip = geophysical_levels.ip_level(block, [cells], CUTS.kind_cuts("ip"))
    assert ip.levels == ("chargeable_conductive",)
    resistivity = geophysical_levels.resistivity_level(
        block, [layer], CUTS.kind_cuts("resistivity")
    )
    assert resistivity.levels == ("conductive",)
    # The chargeability fit's cells are no resistivity evidence of their own.
    assert (
        geophysical_levels.resistivity_level(block, [cells], CUTS.kind_cuts("resistivity")).levels
        is None
    )


def _grouped_ip3d_run(tmp_path, order):
    """The joint 3-D run of :func:`_ip3d_run` with its chargeability fitted in two groups,
    line T1's west of 600,100 E and line T2's east of it, recorded in ``order``, and a
    resistivity-only line beside them."""

    import pyvista as pv

    run, metadata = _ip3d_run(tmp_path)
    scope = run / "inversion" / "IP_3D"
    path = scope / "IP_3D_Chargeability_Model_v01.vtu"
    grid = pv.read(path)
    east = np.asarray(grid.cell_centers().points)[:, 0] >= 600_100.0
    grid.cell_data["chargeability_group"] = np.where(east, 2.0, 1.0)
    grid.save(path)
    groups = [
        {"group": 1, "scope": "IP_3D", "lines": ["T1"], "chargeable_threshold_mv_v": 5.0},
        {"group": 2, "scope": "IP_3D_G2", "lines": ["T2"], "chargeable_threshold_mv_v": 5.0},
    ]
    record = json.loads((scope / "IP_3D_Inversion_Metadata_v01.json").read_text("utf-8"))
    record["lines"] = [
        {"line_id": line, "source_sha256": f"{line}-hash"} for line in ("T1", "T2", "T3")
    ]
    record["resistivity_only_lines"] = ["T3"]
    record["chargeability_groups"] = [groups[index] for index in order]
    (scope / "IP_3D_Inversion_Metadata_v01.json").write_text(json.dumps(record), "utf-8")
    return run


def test_a_joint_models_resistivity_is_read_once_whatever_the_order_of_its_fits(tmp_path):
    from mining_pipeline.engine.workflows.deposit_hypotheses import read_ip

    # Ground under the east fit's line only: read with the first fit's lattice, the
    # resistivity there was lost whenever the west fit came first.
    east = Target(
        "area:east", evidence_inputs.AREA, "east", "east",
        box(600_125, 5_000_050, 600_200, 5_000_150), 0.0, 200.0,
    )  # fmt: skip
    cuts = CUTS.kind_cuts("resistivity")
    found = []
    for order in ((0, 1), (1, 0)):
        notes: list[str] = []
        fits, layers, _bodies, facts = read_ip(
            [_grouped_ip3d_run(tmp_path / str(order[0]), order)], [], 32648, notes
        )
        assert len(fits) == 2 and len(layers) == 1
        (layer,) = layers
        assert layer.method == "resistivity_3d"
        # Every line's readings, the resistivity-only line's too; each fit its own line's.
        assert layer.readings == ("sha256:T1-hash", "sha256:T2-hash", "sha256:T3-hash")
        assert sorted(fit.readings for fit in fits) == [("sha256:T1-hash",), ("sha256:T2-hash",)]
        assert any(item["model"] == "resistivity" and item["read"] for item in facts)
        found.append(geophysical_levels.resistivity_level(east, [layer], cuts))
    first, second = found
    assert first.observed and first.levels == second.levels
    assert first.measure == second.measure
    assert first.support == second.support


def test_a_joint_models_resistivity_is_read_only_where_its_dc_fit_sees_the_ground(tmp_path):
    import pyvista as pv

    from mining_pipeline.core.interpretation import body_inventory as inventory
    from mining_pipeline.core.interpretation import inventory_volumes

    run, _ = _ip3d_run(tmp_path)
    scope = run / "inversion" / "IP_3D"
    path = scope / "IP_3D_Chargeability_Model_v01.vtu"
    grid = pv.read(path)
    # The DC fit barely sees the westmost column, an eighth of the core; the chargeability
    # fit's own sensitivity is the same everywhere.
    grid.cell_data["sensitivity_dc"] = np.where(
        np.asarray(grid.cell_centers().points)[:, 0] < 600_025.0, 1e-6, 1.0
    )
    grid.save(path)
    metadata = json.loads((scope / "IP_3D_Inversion_Metadata_v01.json").read_text("utf-8"))
    (model,) = inventory_volumes.ip_volume_models(path, metadata)
    west = np.asarray(model.centres)[:, 0] < 600_025.0
    keep = sources.resistivity_keep(model, metadata, sensitivity_floor=True)
    assert not keep[west].any() and keep[~west].all()
    # The method before 15 December 2026 reads the resistivity inside its DOI and core whatever
    # its sensitivity; the standard's floor is the default.
    assert sources.resistivity_keep(model, metadata, sensitivity_floor=False).all()
    assert (sources.resistivity_keep(model, metadata) == keep).all()
    # The chargeability is judged by its own fit's sensitivity and is read there.
    painted = inventory.painted(model)
    assert painted.keep is not None and painted.keep[west].all()
    layer = sources.resistivity_cells(
        model, metadata, sources.shell_levels(scope), "IP3D rho", sensitivity_floor=True
    )
    assert layer is not None
    assert not layer.supported[layer.x < 600_025.0].any()
    assert layer.supported[layer.x > 600_025.0].all()
    strip = Target(
        "area:strip", evidence_inputs.AREA, "strip", "strip",
        box(600_000, 5_000_000, 600_020, 5_000_200), 0.0, 200.0,
    )  # fmt: skip
    floored = replace(BEFORE, resistivity_sensitivity_floor=True)
    found = geophysical_levels.resistivity_level(
        strip, [layer], CUTS.kind_cuts("resistivity"), rule=floored
    )
    assert found.levels is None and "sensitivity floor" in found.reason
    unfloored = geophysical_levels.resistivity_level(
        strip, [layer], CUTS.kind_cuts("resistivity"), rule=BEFORE
    )
    assert unfloored.reason == "no joint 3-D model's resistivity DOI reaches the ground under it"


def test_a_joint_models_chargeable_floors_move_none_of_its_resistivity(tmp_path):
    """The other way round from the drill members' test: however high the floors its
    chargeability is held to (a fit's definition's, a section's, the run's own setting), a joint
    model's resistivity is read in the same cells, those its DC fit sees above the DC fit's own
    sensitivity floor (``deposit_sources.resistivity_keep``). The two floors act on two
    quantities and never on the same one twice."""

    import pyvista as pv

    from mining_pipeline.core.interpretation import inventory_volumes
    from mining_pipeline.core.ip.contracts import recorded_chargeable_floor

    run, _ = _ip3d_run(tmp_path)
    scope = run / "inversion" / "IP_3D"
    path = scope / "IP_3D_Chargeability_Model_v01.vtu"
    grid = pv.read(path)
    west = np.asarray(grid.cell_centers().points)[:, 0] < 600_025.0
    grid.cell_data["sensitivity_dc"] = np.where(west, 1e-6, 1.0)
    grid.save(path)
    metadata = json.loads((scope / "IP_3D_Inversion_Metadata_v01.json").read_text("utf-8"))
    (model,) = inventory_volumes.ip_volume_models(path, metadata)
    keep = sources.resistivity_keep(model, metadata, sensitivity_floor=True)
    assert keep.any() and not keep[np.asarray(model.centres)[:, 0] < 600_025.0].any()
    floored = {
        **metadata,
        "chargeable_zones": {"floor_mv_v": 1e6},
        "chargeable_floor_mv_v": 1e6,
        "settings": {**metadata.get("settings", {}), "chargeable_min_mv_v": 1e6},
    }
    assert recorded_chargeable_floor(floored) == 1e6
    assert np.array_equal(sources.resistivity_keep(model, floored, sensitivity_floor=True), keep)
    unfloored = sources.resistivity_keep(model, metadata)
    assert np.array_equal(sources.resistivity_keep(model, floored), unfloored)


def test_a_body_is_not_credited_with_the_property_it_was_drawn_for(tmp_path):
    from mining_pipeline.core.interpretation import body_inventory as inventory
    from mining_pipeline.core.interpretation import inventory_volumes
    from tests.test_body_inventory import _models, _write_scope

    compiled = _compiled()
    rows = compiled.model.likelihoods
    # A chargeable body is chargeable by its drawing; only conductive against resistive counts.
    run, _ = _ip3d_run(tmp_path)
    scope = run / "inversion" / "IP_3D"
    metadata = json.loads((scope / "IP_3D_Inversion_Metadata_v01.json").read_text("utf-8"))
    (model,) = inventory_volumes.ip_volume_models(
        scope / "IP_3D_Chargeability_Model_v01.vtu", metadata
    )
    result = inventory.volume_inventory(model)
    cells = sources.ip_volume_cells(model, result, metadata, "IP3D")
    body = sources.body_target(result.bodies[0], "body:ip", "block")
    assert body.selected == {"ip": ("chargeable_conductive", "chargeable_resistive")}
    found = evidence.assemble(body, evidence_inputs.EvidenceInputs(ip=[cells]), compiled)
    assert found["ip"].levels == ("chargeable_conductive",)
    assert found["ip"].given == ("chargeable_conductive", "chargeable_resistive")
    scored = evidence_contract.score(compiled, found)
    for key in compiled.model.keys:
        row = rows["ip"][key]
        assert scored["contributions"]["ip"]["likelihood"][key] == pytest.approx(
            row["chargeable_conductive"]
            / (row["chargeable_conductive"] + row["chargeable_resistive"])
        )
    # A magnetic body's level is its selection, and says nothing of the model.
    (magnetic,) = _models(_write_scope(tmp_path / "magnetics"))
    drawn = inventory.volume_inventory(magnetic)
    _owner, lattice = sources.lattice_cells(magnetic, drawn, "MAG:SCALAR")
    sheet = sources.body_target(drawn.bodies[0], "body:sheet", "slab")
    assert sheet.selected == {"magnetic": ("direct",)}
    found = evidence.assemble(sheet, evidence_inputs.EvidenceInputs(magnetic=[lattice]), compiled)
    assert found["magnetic"].levels == found["magnetic"].given == ("direct",)
    scored = evidence_contract.score(compiled, {"magnetic": found["magnetic"]})
    assert set(scored["contributions"]["magnetic"]["likelihood"].values()) == {1.0}
    assert scored["support_ratios"] == pytest.approx(dict.fromkeys(compiled.model.keys, 1.0))
    assert scored["probabilities"] == pytest.approx(compiled.model.priors)
    # Read otherwise by the evidence's own threshold, the kind it was drawn for is left out.
    halo = evidence.given_selection(
        evidence_contract.Observation(("halo",), "its cells read halo"), "magnetic", ("direct",)
    )
    assert halo.levels is None and "left out" in halo.reason


def test_a_resistor_shell_is_read_by_the_quantity_it_was_contoured_on(tmp_path):
    run, _ = _ip3d_run(tmp_path)
    scope = run / "inversion" / "IP_3D"
    # A resistor body set as runs since 9 November 2026 write it beside the conductors: shells
    # of resistivity at its upper percentiles; only the 90th-percentile level is read.
    (scope / "IP_3D_Resistors_Inversion_Bodies_v01.json").write_text(
        json.dumps(
            {
                "bodies": [
                    {"quantity": "resistivity", "percentile": 90.0, "level": 750.0},
                    {"quantity": "resistivity", "percentile": 97.0, "level": 790.0},
                    {"quantity": "resistivity", "level_kind": "absolute", "level": 1000.0},
                ]
            }
        ),
        encoding="utf-8",
    )
    assert sources.shell_levels(scope) == {"conductor_ms_m": 10.0, "resistor_ohm_m": 750.0}


def test_a_section_judges_its_own_cells_by_its_own_threshold(tmp_path):
    from mining_pipeline.core.ip.package import read_runs
    from tests.test_ip_package import E0, EPSG, N0, _ip_run

    (line,) = read_runs([_ip_run(tmp_path, "L1")], EPSG)
    cells = sources.section_cells(line, "L1")
    assert cells.chargeable_mv_v == 10.0
    assert cells.supported.sum() == np.count_nonzero(sources.section_support(line, "ip"))
    assert cells.resistivity_split_ohm_m is not None
    over = Target(
        "area:l", evidence_inputs.AREA, "l", "l", box(E0, N0 - 50, E0 + 200, N0 + 50), 0, 200
    )
    found = geophysical_levels.ip_level(over, [cells], CUTS.kind_cuts("ip"))
    assert found.levels is not None and found.measure["cells"] > 0
    # An area over most of the line leaves too little of the line outside it to judge it by.
    most = Target(
        "area:l", evidence_inputs.AREA, "l", "l", box(E0, N0 - 50, E0 + 500, N0 + 50), 0, 200
    )
    assert geophysical_levels.ip_level(most, [cells], CUTS.kind_cuts("ip")).levels is None
    # A line draws no shells, so it says nothing of the resistivity evidence.
    assert (
        geophysical_levels.resistivity_level(over, [cells], CUTS.kind_cuts("resistivity")).levels
        is None
    )


def test_a_section_reads_only_the_cells_its_readings_determine(tmp_path):
    """IP-01: a section's cells beyond its end electrodes or held at an inversion bound are no
    evidence in the deposit hypotheses and maps, as in every other reader of its cells
    (``section_cells.set_aside``), in the target's count and in its fit's background alike."""

    from mining_pipeline.core.interpretation.section_cells import OUTSIDE_SPAN, set_aside
    from mining_pipeline.core.ip.package import read_runs
    from tests.test_ip_package import E0, EPSG, N0, _ip_run

    (line,) = read_runs([_ip_run(tmp_path, "L1")], EPSG)
    frame = line.cells
    along, depth = frame["along_m"].to_numpy(float), frame["depth_m"].to_numpy(float)

    def cell(at, deep):
        return (along == at) & (depth == deep)

    # Inside the IP DOI (to 80 m): a high value past the last electrode (500 m), a value held at
    # the chargeability ceiling (0.5 V/V), a physical zero, and a resistivity held at its bound
    # far from the target, which only the fit's background would count.
    frame.loc[cell(537.5, 37.5), "chargeability_mv_v"] = 400.0
    frame.loc[cell(137.5, 37.5), "chargeability_mv_v"] = 500.0
    frame.loc[cell(237.5, 37.5), "chargeability_mv_v"] = 0.0
    frame.loc[cell(62.5, 62.5), ["chargeability_mv_v", "resistivity_ohm_m"]] = (90.0, 1e5)
    doi = line.admitted("ip")
    assert doi[cell(537.5, 37.5)].all() and doi[cell(137.5, 37.5)].all()
    oracle = (
        doi
        & (along >= 0.0)
        & (along <= 500.0)
        & ~cell(137.5, 37.5)
        & ~cell(62.5, 62.5)
        # The resistivity the fixture holds at its 0.1 ohm m bound inside the top layer.
        & ~((depth < 20.0) & (along > 200.0) & (along < 300.0))
    )
    cells = sources.section_cells(line, "L1")
    np.testing.assert_array_equal(cells.supported, oracle)
    assert cells.supported[cell(237.5, 37.5)].all()
    np.testing.assert_array_equal(cells.dc_supported, line.admitted("dc") & oracle)
    shared = set_aside(frame, (line.electrode_from, line.electrode_to), line.bounds)
    np.testing.assert_array_equal(cells.supported, doi & ~shared.cells)
    # Without recorded bounds only the electrode span sets cells aside.
    unbounded = replace(line, bounds=None)
    np.testing.assert_array_equal(
        sources.section_cells(unbounded, "L1").supported,
        doi & ~set_aside(frame, (0.0, 500.0), None).by_rule[OUTSIDE_SPAN],
    )
    # A target over the ground past the last electrode holds no cell the readings determine.
    beyond = Target(
        "area:b", evidence_inputs.AREA, "b", "b", box(E0 + 510, N0 - 50, E0 + 600, N0 + 50), 0, 200
    )
    assert geophysical_levels.ip_level(beyond, [cells], CUTS.kind_cuts("ip")).levels is None
    # The fit's background is the valid cells' chargeable share alone.
    over = Target(
        "area:l", evidence_inputs.AREA, "l", "l", box(E0, N0 - 50, E0 + 200, N0 + 50), 0, 200
    )
    found = geophysical_levels.ip_level(over, [cells], CUTS.kind_cuts("ip"))
    under = cells.supported & (cells.x <= E0 + 200)
    outside = cells.supported & ~under
    chargeable = cells.value >= cells.chargeable_mv_v
    assert found.measure["run_chargeable_share"] == pytest.approx(
        np.count_nonzero(outside & chargeable) / np.count_nonzero(outside)
    )


def test_an_assay_runs_soils_give_the_molybdenum_suite_its_strength(tmp_path):
    from mining_pipeline.core.geochemistry.runs import read_assay_run
    from mining_pipeline.engine.workflows.assay_process import execute
    from tests.helpers.assays import laboratory

    execute(laboratory(tmp_path / "lab"), tmp_path / "assay_run")
    (population,) = read_assay_run(tmp_path / "assay_run")
    cuts = CUTS.kind_cuts("geochemistry")
    judged = sources.judged_samples([(population.key, population.values, population.fences)], cuts)
    # Stations S1-S4 lie 50 m apart along 5,400,000 N; S1 and S2 carry 8 and 9 ppm Mo.
    found = evidence.geochemistry_levels(
        box(599_990, 5_399_990, 600_160, 5_400_010), judged, {"mo": ["Mo", "Cu"]}, cuts
    )
    assert found["mo"].levels == ("strong",)
    assert found["mo"].measure["anomalous_elements"] == ["Mo"]


def test_a_mineral_systems_runs_rasters_are_read_with_the_runs_own_minimum(tmp_path):
    import geopandas as gpd

    from mining_pipeline.core.remote_sensing import mineral_systems as ms
    from tests.test_mineral_systems import CELL as MS_CELL
    from tests.test_mineral_systems import EPSG, LIBRARY, SIZE, X0, Y1, _scene, _spec

    area = gpd.GeoDataFrame(
        geometry=[box(X0, Y1 - SIZE * MS_CELL, X0 + SIZE * MS_CELL, Y1)], crs=EPSG
    )  # ty: ignore[no-matching-overload]
    out = tmp_path / "mineral_systems"
    ms.map_mineral_systems(
        _spec(), ms.load_library(LIBRARY), area, _scene(tmp_path), out, read_vector=None
    )
    rasters = sources.system_rasters(out, EPSG, ["porphyry", "skarn"])
    assert rasters["porphyry"].minimum_groups == 3
    with pytest.raises(ValueError, match="EPSG"):
        sources.system_rasters(out, 32647, ["porphyry"])
    block = box(X0 + 20 * MS_CELL, Y1 - 35 * MS_CELL, X0 + 35 * MS_CELL, Y1 - 20 * MS_CELL)
    found = evidence.mineral_system_levels(block, rasters, CUTS.kind_cuts("mineral_system"))
    assert found["porphyry"].levels == ("expressed",)
    assert math.isfinite(found["porphyry"].measure["ratio"])
    # The satellite holds no reliability: the system is read and recorded, and set aside.
    assert found["porphyry"].status == "set aside"
    assert found["porphyry"].reliability == evidence_contract.SATELLITE_SET_ASIDE
    assert found["porphyry"].source and str(out) in found["porphyry"].source[0]


def test_the_magnetic_level_keeps_what_does_not_depend_on_the_target_between_targets(monkeypatch):
    cells = _cells(_with_body(575, 650))
    cuts = CUTS.kind_cuts("magnetic")
    cache: dict = {}
    first = geophysical_levels.magnetic_level(AREA, [cells], cuts, cache)
    built = []
    real = geophysical_levels.magnetic_background
    monkeypatch.setattr(
        geophysical_levels, "magnetic_background", lambda *a: built.append(1) or real(*a)
    )
    again = geophysical_levels.magnetic_level(AREA, [cells], cuts, cache)
    assert built == []
    assert (again.levels, again.measure) == (first.levels, first.measure)
    assert geophysical_levels.magnetic_level(AREA, [cells], cuts).levels == first.levels


# --------------------------------------------------------------------------- one reading per place


def _section(value, *, cell=CELL, northing=500.0, readings=(), source="line L", **extra) -> Cells:
    """A 2.5-D section along ``northing`` across the 1 km square, ``cell`` m cells from the
    ground (flat at 1,000 m) to 200 m deep, judged at 10 mV/V and split at 200 ohm m."""

    along = np.arange(cell / 2, 1000.0, cell)
    depth = np.arange(cell / 2, 200.0, cell)
    x, d = (a.ravel() for a in np.meshgrid(along, depth, indexing="ij"))
    y = np.full(x.size, northing)
    values = np.asarray(value(x, y, d), dtype=float) * np.ones(x.size)
    return Cells(
        source, "ip_2d", x, y, d, values, np.ones(x.size, bool),
        resistivity=np.full(x.size, 100.0), dc_supported=np.ones(x.size, bool),
        chargeable_mv_v=10.0, resistivity_split_ohm_m=200.0, z=1000.0 - d, cell_m=cell,
        model_cell_m=np.full(x.size, cell), readings=tuple(readings), **extra,
    )  # fmt: skip


def _refined(cells: Cells) -> Cells:
    """``cells`` with every cell split into its eight halves (a section's into its four), each
    holding its parent's values: the same model on a finer mesh."""

    half = float(cells.cell_m) / 4.0
    sides = (-half, half)
    if cells.section:
        offsets = [(dx, 0.0, dd) for dx in sides for dd in sides]
    else:
        offsets = [(dx, dy, dd) for dx in sides for dy in sides for dd in sides]
    count = len(offsets)

    def spread(array):
        return None if array is None else np.repeat(np.asarray(array), count)

    shift = np.tile(np.asarray(offsets), (cells.value.size, 1))
    depth = spread(cells.depth) + shift[:, 2]
    return replace(
        cells,
        x=spread(cells.x) + shift[:, 0],
        y=spread(cells.y) + shift[:, 1],
        depth=depth,
        z=spread(cells.z) - shift[:, 2],
        value=spread(cells.value),
        supported=spread(cells.supported),
        resistivity=spread(cells.resistivity),
        dc_supported=spread(cells.dc_supported),
        cell_m=float(cells.cell_m) / 2.0,
        model_cell_m=None,
    )


def _same_reading(first, second) -> None:
    assert first.levels == second.levels
    assert first.support.weight == pytest.approx(second.support.weight)
    for name in ("chargeable_share", "run_chargeable_share", "chargeable_ratio", "direct_share",
                 "run_direct_share", "conductor_shell_share"):  # fmt: skip
        if name in first.measure:
            assert first.measure[name] == pytest.approx(second.measure[name]), name


def test_refining_a_mesh_changes_no_share_of_ground():
    cuts = CUTS.kind_cuts("ip")

    def ip(models):
        return geophysical_levels.ip_level(AREA, models, cuts, rule=GROUND)

    coarse = _ip(_hot, lambda x, y, d: np.where(_band(x, 450, 550), 50.0, 500.0))
    fine = _refined(coarse)
    assert fine.value.size == 8 * coarse.value.size
    _same_reading(ip([coarse]), ip([fine]))
    line = _section(lambda x, y, d: np.where(_band(x, 450, 550), 30.0, 2.0))
    _same_reading(ip([line]), ip([_refined(line)]))
    # Pooled, the section and the 3-D model of other readings weigh by the plan each sees,
    # never by their cells: refining either leaves the pooled reading as it was.
    _same_reading(ip([coarse, line]), ip([fine, _refined(line)]))
    magnetic = _cells(_with_body(450, 550, 450, 550))
    cuts = CUTS.kind_cuts("magnetic")
    _same_reading(
        geophysical_levels.magnetic_level(AREA, [magnetic], cuts, rule=GROUND),
        geophysical_levels.magnetic_level(AREA, [_refined(magnetic)], cuts, rule=GROUND),
    )
    # The method before 15 December 2026 counts cells: the refined section's eight cells to the
    # 3-D model's one move the pooled share, the defect ground_weighting corrects.
    cuts = CUTS.kind_cuts("ip")
    by_count = geophysical_levels.ip_level(AREA, [coarse, _refined(line)], cuts, rule=BEFORE)
    plain = geophysical_levels.ip_level(AREA, [coarse, line], cuts, rule=BEFORE)
    assert by_count.measure["chargeable_share"] != plain.measure["chargeable_share"]


def test_a_section_and_a_3d_model_over_the_same_ground_pool_by_plan_never_area_with_volume():
    cuts = CUTS.kind_cuts("ip")
    # A 3-D model chargeable under a quarter of the area at every depth (its volume), and a
    # section of another survey's line across the same ground chargeable along half its length
    # (its area in the line's plane).
    model = _ip(_hot, lambda *a: 100.0, readings=("sha256:grid",))
    line = _section(
        lambda x, y, d: np.where(_band(x, 400, 500), 30.0, 2.0), readings=("sha256:line",)
    )
    own = {}
    for cells in (model, line):
        alone = geophysical_levels.ip_level(AREA, [cells], cuts, rule=GROUND)
        own[cells.source] = alone.measure["chargeable_share"]
    assert own == pytest.approx({"model": 0.25, "line L": 0.5})
    found = geophysical_levels.ip_level(
        AREA, evidence_ownership.one_per_place([model, line]), cuts, rule=GROUND
    )
    scored = {item["model"]: item for item in found.representation["scored"]}
    assert {name: item["support_unit"] for name, item in scored.items()} == {
        "model": "m3",
        "line L": "m2",
    }
    # Each model's share is a share of its own support; the shares are pooled by the share of
    # the target's plan each model sees (the whole area, a strip half its width), so square
    # metres of section are never added to cubic metres of model.
    plan = {name: item["plan_share"] for name, item in scored.items()}
    assert plan == pytest.approx({"model": 1.0, "line L": 0.5})
    pooled = sum(plan[name] * own[name] for name in own) / sum(plan.values())
    assert found.measure["chargeable_share"] == pytest.approx(pooled)
    # Added as like quantities, the model's cubic metres would drown the section's square
    # metres; counted as cells, its 512 cells would outweigh the section's 64.
    support = {cells.source: cells.support()[_under(cells)] for cells in (model, line)}
    by_support = sum(support[name].sum() * own[name] for name in own) / sum(
        item.sum() for item in support.values()
    )
    by_count = sum(support[name].size * own[name] for name in own) / sum(
        item.size for item in support.values()
    )
    assert abs(pooled - by_support) > 0.05 and abs(pooled - by_count) > 0.05
    # The method before 15 December 2026 pools the two as one population of cells: by count.
    plain = geophysical_levels.ip_level(
        AREA, evidence_ownership.one_per_place([model, line]), cuts, rule=BEFORE
    )
    assert plain.measure["chargeable_share"] == pytest.approx(by_count)
    # Refining either model's mesh, or both, over the same support changes no contribution to
    # the scores: the same reading, weight and posterior.
    before = evidence_contract.score(CUTS, {"ip": found})
    for refined in (
        [_refined(model), line],
        [model, _refined(line)],
        [_refined(model), _refined(line)],
    ):
        again = geophysical_levels.ip_level(
            AREA, evidence_ownership.one_per_place(refined), cuts, rule=GROUND
        )
        _same_reading(found, again)
        after = evidence_contract.score(CUTS, {"ip": again})
        assert evidence_contract.weights(CUTS, {"ip": again}) == pytest.approx(
            evidence_contract.weights(CUTS, {"ip": found})
        )
        assert after["log_likelihood"] == pytest.approx(before["log_likelihood"])
        assert after["probabilities"] == pytest.approx(before["probabilities"])


def _under(cells: Cells) -> np.ndarray:
    """The cells of ``cells`` under the area :data:`AREA` (400 to 600 m east and north)."""

    return _band(cells.x, 400, 600) & (np.abs(cells.y - 500.0) < 100.0)


def test_a_section_of_a_line_the_3d_model_inverted_adds_no_weight_where_the_model_reads():
    cuts = CUTS.kind_cuts("ip")
    model = _ip(_hot, lambda *a: 100.0, readings=("sha256:L",))
    # The 2.5-D section of the same line reads nothing chargeable under the area.
    line = _section(lambda x, y, d: np.full(x.shape, 2.0), readings=("sha256:L",))
    alone = geophysical_levels.ip_level(AREA, [model], cuts, rule=GROUND)
    found = geophysical_levels.ip_level(
        AREA, evidence_ownership.one_per_place([model, line]), cuts, rule=GROUND
    )
    _same_reading(alone, found)
    assert found.source == ("model",)
    record = found.representation
    assert [item["model"] for item in record["scored"]] == ["model"]
    assert record["scored"][0]["kind"] == "joint 3-D model" and record["scored"][0]["weight"] == 1
    (other,) = record["unscored"]
    assert other["model"] == "line L" and other["kind"] == "2.5-D section"
    assert other["support_unit"] == "m2"
    ((owner, rule),) = [(item["model"], item["rule"]) for item in other["owned_by"]]
    assert (owner, rule) == ("model", "3-D model before 2.5-D section")
    assert record["scored_level"] == "chargeable"
    assert record["unscored_level"] == "not chargeable" and record["disagrees"] is True
    back = evidence_contract.Observation.from_record(json.loads(json.dumps(found.record())))
    assert back.representation == record
    # A section of other readings is evidence of its own, weighed by the share of the plan it
    # sees (a strip half the area wide) against the model's whole plan, not by its cells.
    other_line = replace(line, readings=("sha256:M",))
    both = geophysical_levels.ip_level(
        AREA, evidence_ownership.one_per_place([model, other_line]), cuts, rule=GROUND
    )
    assert both.source == ("model", "line L")
    plan = {item["model"]: item["plan_share"] for item in both.representation["scored"]}
    assert plan == pytest.approx({"model": 1.0, "line L": 0.5})
    assert both.measure["chargeable_share"] == pytest.approx((1.0 * 16 / 64 + 0.5 * 0.0) / 1.5)


def test_a_section_reads_the_ground_below_the_3d_models_depth_of_investigation():
    model = _ip(_hot, lambda *a: 100.0, supported=lambda x, y, d: d < 100.0, readings=("L",))
    line = _section(lambda x, y, d: np.full(x.shape, 2.0), readings=("L",))
    model, line = evidence_ownership.one_per_place([model, line])
    assert line.owner is not None and line.owners == ("model",)
    # The model owns the section's places inside its DOI; the section keeps those below.
    assert np.array_equal(line.owner < 0, line.depth > 100.0)
    found = geophysical_levels.ip_level(AREA, [model, line], CUTS.kind_cuts("ip"))
    kinds = {item["model"]: item["kind"] for item in found.representation["scored"]}
    assert kinds == {"model": "joint 3-D model", "line L": "2.5-D section"}


def test_no_rule_gives_a_place_to_a_model_that_does_not_interpret_it():
    # A joint model admitted down to 100 m and a section of its line down to 200 m.
    model = _ip(_hot, lambda *a: 100.0, supported=lambda x, y, d: d < 100.0, readings=("L",))
    line = _section(lambda x, y, d: np.full(x.shape, 2.0), readings=("L",))
    beside = np.abs(model.y - 500.0) <= CELL / 2.0
    for ownership, first in (("provisional", "3-D model"), ("reversed", "2.5-D section")):
        owned = {
            cells.source: cells
            for cells in evidence_ownership.one_per_place([model, line], ownership)
        }
        on_model, on_line = owned["model"], owned["line L"]
        assert on_model.ownership == on_line.ownership == ownership
        # Below the model's depth of investigation the section keeps every place, whatever the
        # rule, and the model's cells there neither own nor give up a place.
        below = on_line.depth > 100.0
        assert (_owners(on_line)[below] < 0).all()
        assert (_owners(on_model)[~model.supported] < 0).all()
        # Where both interpret the ground, the rule gives it to one and records why.
        taken = _owners(on_line) >= 0 if first == "3-D model" else _owners(on_model) >= 0
        loser = on_line if first == "3-D model" else on_model
        expected = ~below if first == "3-D model" else model.supported & beside
        assert np.array_equal(taken, expected)
        rule = loser.owner_rule
        assert rule is not None and (rule[taken] == 0).all() and (rule[~taken] == -1).all()
        winner = on_model if first == "3-D model" else on_line
        assert (_owners(winner) < 0).all()
        (entry,) = loser.owned_by(np.ones(loser.value.size, bool))
        assert entry == {
            "model": winner.source,
            "rule": evidence_inputs.OWNERSHIP[ownership][0],
            "cells": int(taken.sum()),
        }
        assert entry["rule"].startswith(first)
    with pytest.raises(ValueError, match="ownership"):
        evidence_ownership.one_per_place([model, line], "finest")  # ty: ignore[invalid-argument-type]


def test_with_ownership_off_every_model_reads_every_place_it_interprets():
    """The method before 15 December 2026 (``ownership`` off): no model gives up a place to another, so a
    section of a line the 3-D model inverted is read beside the model as before the rule."""

    model = _ip(_hot, lambda *a: 100.0, readings=("L",))
    line = _section(lambda x, y, d: np.full(x.shape, 2.0), readings=("L",))
    kept = evidence_ownership.one_per_place([model, line], "off")
    assert kept == [model, line] and all(cells.owner is None for cells in kept)
    found = geophysical_levels.ip_level(AREA, kept, CUTS.kind_cuts("ip"))
    assert found.source == ("model", "line L")
    assert found.representation["unscored"] == []


def test_the_reversed_rule_reverses_each_key_but_the_name():
    west, east = _overlapping(east_cell=12.5)
    # Provisional: the finer east model owns all of the overlap, by its cell.
    first, second = evidence_ownership.one_per_place([west, east])
    assert (_owners(second) < 0).all()
    overlap = _owners(first) >= 0
    assert first.owner_rule is not None and (first.owner_rule[overlap] == 1).all()
    # Reversed: the coarser west model owns it, by its cell, so a run can show how far the
    # results rest on the rule.
    first, second = evidence_ownership.one_per_place([west, east], "reversed")
    assert (_owners(first) < 0).all()
    overlap = _owners(second) >= 0
    assert np.array_equal(overlap, east.x < 600)
    assert second.owner_rule is not None and (second.owner_rule[overlap] == 1).all()
    assert second.owned_by(overlap) == [
        {"model": "west", "rule": "coarser inversion cell", "cells": int(overlap.sum())}
    ]
    # Equal cells: each model owns the far side of the midway between the cores, by distance.
    west, east = _overlapping()
    first, second = evidence_ownership.one_per_place([west, east], "reversed")
    assert np.array_equal(_owners(first) < 0, (west.x < 400) | (west.x > 500))
    assert first.owner_rule is not None
    assert set(first.owner_rule[_owners(first) >= 0].tolist()) == {2}


def _cut(cells: Cells, keep: np.ndarray) -> Cells:
    """``cells`` holding only the cells of ``keep``: a model whose core covers that ground."""

    arrays = ("x", "y", "depth", "value", "supported", "z", "model_cell_m")
    return replace(cells, **{name: getattr(cells, name)[keep] for name in arrays})


def _overlapping(readings=("sha256:survey",), *, east_cell=None, padded=False):
    """Two magnetic models of one survey, one over the west 600 m of the square and one over
    its east 600 m, both reading the same body under the area where they overlap. ``padded``
    keeps each model's cells over the whole square, those outside its core uninterpreted."""

    value = _with_body(450, 550, 450, 550)
    whole = _cells(value, readings=readings, model_cell_m=np.full(12800, CELL))
    if padded:
        west = replace(whole, source="west", supported=whole.x < 600)
        east = replace(whole, source="east", supported=whole.x > 400)
        return west, east
    west = _cut(replace(whole, source="west"), whole.x < 600)
    east = _cut(replace(whole, source="east"), whole.x > 400)
    if east_cell is not None:
        east = replace(east, model_cell_m=np.full(east.value.size, east_cell))
    return west, east


def _owners(cells: Cells) -> np.ndarray:
    assert cells.owner is not None
    return cells.owner


def test_each_place_two_models_of_one_survey_interpret_is_read_once():
    west, east = _overlapping()
    first, second = evidence_ownership.one_per_place([west, east])
    # Equal cells: each owns the overlap on its own side of the midway between their cores.
    assert np.array_equal(_owners(first) < 0, west.x < 500)
    assert np.array_equal(_owners(second) < 0, east.x > 500)
    # The owner does not depend on the order the models were read in.
    swapped = {
        cells.source: _owners(cells) for cells in evidence_ownership.one_per_place([east, west])
    }
    assert np.array_equal(swapped["west"], _owners(first))
    assert np.array_equal(swapped["east"], _owners(second))
    # Padding outside a core moves no centre: the boundary stays midway between the cores.
    west, east = _overlapping(padded=True)
    first, second = evidence_ownership.one_per_place([west, east])
    assert np.array_equal((_owners(first) < 0) & west.supported, west.supported & (west.x < 500))
    assert np.array_equal((_owners(second) < 0) & east.supported, east.supported & (east.x > 500))
    # A finer model owns all of the overlap.
    west, east = _overlapping(east_cell=12.5)
    first, second = evidence_ownership.one_per_place([west, east])
    assert np.array_equal(_owners(first) < 0, west.x < 400) and (_owners(second) < 0).all()


def test_two_models_of_one_survey_count_the_ground_once_and_two_surveys_both_count():
    cuts = CUTS.kind_cuts("magnetic")
    west, _ = _overlapping()
    alone = geophysical_levels.magnetic_level(AREA, [west], cuts)
    # A copy of the same model, as two scopes inverting the same readings over the same ground
    # would give: read once, the reading is the model's own.
    copy = replace(west, source="copy")
    found = geophysical_levels.magnetic_level(
        AREA, evidence_ownership.one_per_place([west, copy]), cuts
    )
    _same_reading(alone, found)
    assert len(found.representation["scored"]) == 1
    (other,) = found.representation["unscored"]
    # The copy stands on the same ground with the same cells: only the name decides.
    ((owner, rule),) = [(item["model"], item["rule"]) for item in other["owned_by"]]
    assert (owner, rule) == (found.representation["scored"][0]["model"], "model name")
    assert found.representation["disagrees"] is False
    # Two surveys (a flown and a walked one) are independent readings: both are scored.
    walked = replace(west, source="walked", readings=("sha256:walked",))
    found = geophysical_levels.magnetic_level(
        AREA, evidence_ownership.one_per_place([west, walked]), cuts
    )
    assert set(found.source) == {"west", "walked"}
    assert found.representation["unscored"] == []


def test_the_halo_is_measured_in_elevation_not_depth_under_sloping_ground():
    cuts = CUTS.kind_cuts("magnetic")
    # One high cell under ground at 1,000 m; two low cells 100 m east of it: one at the same
    # depth under ground 300 m lower (adjacent in depth, 316 m away), one 300 m deeper under
    # ground 300 m higher (at the high cell's elevation, 100 m away); weakly magnetic ground
    # far away sets the run's percentiles.
    x = np.array([0.0, 100.0, 100.0, *np.full(17, 5000.0)])
    depth = np.array([12.5, 12.5, 312.5, *np.full(17, 12.5)])
    ground = np.array([1000.0, 700.0, 1300.0, *np.full(17, 1000.0)])
    value = np.array([1.0, 0.0, 0.0, *np.full(17, 0.5)])
    cells = Cells(
        "slope", "magnetic", x, np.arange(20.0) * 1000.0 * (x > 1000), depth, value,
        np.ones(20, bool), z=ground - depth, cell_m=CELL,
    )  # fmt: skip
    background = geophysical_levels.magnetic_background(cells, cuts)
    assert background.high.tolist()[:3] == [True, False, False]
    assert background.halo.tolist()[:3] == [False, False, True]
    # Cells without an elevation have no distances in three dimensions.
    with pytest.raises(ValueError, match="elevation"):
        geophysical_levels.magnetic_background(replace(cells, z=None), cuts)


def test_the_ip_counts_as_the_share_of_the_plan_it_sees_without_a_step():
    cuts = CUTS.kind_cuts("ip")
    # A 1,250 m strip of ground sampled in 50 columns; the fit sees 24 or 25 of them.
    strip = Target("area:S", evidence_inputs.AREA, "S", "S", box(0, 400, 1250, 425), 0.0, 200.0)
    found = {
        (cut, rule): geophysical_levels.ip_level(
            strip,
            [_ip(_hot, lambda *a: 100.0, supported=lambda x, y, d, c=cut: x < c)],
            cuts,
            rule=rule,
        )
        for cut in (575.0, 600.0)
        for rule in (PARTIAL, BEFORE)
    }
    assert found[(575.0, PARTIAL)].observed and found[(600.0, PARTIAL)].observed
    assert found[(575.0, PARTIAL)].levels == found[(600.0, PARTIAL)].levels
    assert found[(575.0, PARTIAL)].support.weight == pytest.approx(0.48)
    assert found[(600.0, PARTIAL)].support.weight == pytest.approx(0.50)
    # The method before 15 December 2026 steps from nothing to a half at minimum_coverage.
    assert not found[(575.0, BEFORE)].observed
    assert found[(600.0, BEFORE)] == found[(600.0, PARTIAL)]


def test_a_bodys_shape_size_and_depth_share_one_weight():
    compiled = replace(_compiled(), dependence=frozenset({evidence_contract.MORPHOLOGY}))
    observations = {
        "shape": evidence_contract.Observation(("tabular_steep",), "test"),
        "size": evidence_contract.Observation(("small",), "test"),
        "depth": evidence_contract.Observation(("near_surface",), "test"),
        "magnetic": evidence_contract.Observation(("direct",), "test"),
    }
    names = [name for name in ("shape", "size", "depth") if name in compiled.model.likelihoods]
    assert names == ["shape", "size", "depth"]
    weights = evidence_contract.weights(compiled, observations)
    assert {
        evidence_contract.dependency_group(name, observations, compiled.dependence)
        for name in names
    } == {evidence_contract.MORPHOLOGY}
    assert sum(weights[name] for name in names) == pytest.approx(1.0)
    assert weights["magnetic"] == 1.0
    # A body open at depth shows no shape: its size and depth share the group's weight.
    unseen = {**observations, "shape": evidence_contract.Observation(None, "open at depth")}
    weights = evidence_contract.weights(compiled, unseen)
    assert weights["size"] == weights["depth"] == pytest.approx(0.5)
    scored = evidence_contract.score(compiled, observations)
    assert scored["group_shares"]["shape"] == pytest.approx(1 / 3)
    # Without the morphology group: each is a group of its own and counts whole.
    apart = evidence_contract.weights(_compiled(), observations)
    assert {name: apart[name] for name in names} == {"shape": 1.0, "size": 1.0, "depth": 1.0}
    assert evidence_contract.dependency_group("shape", observations) == "shape"


def test_a_leading_deposit_model_says_when_the_evidence_prefers_none():
    """Audit HYP-07: with no observation every factor is one, and the leading deposit model of
    equal priors is the one the catalogue lists first. The record names the models tied with it
    and that the ranking is the priors' alone, in either order of declaration; one observation
    that tells the models apart leaves no tie."""

    from mining_pipeline.core.interpretation.deposit_hypotheses import (
        deposit_preference,
        posterior,
    )

    for order in (("greisen", "cu_au_skarn"), ("cu_au_skarn", "greisen")):
        priors = {order[0]: 0.25, order[1]: 0.25, "barren_lithology": 0.5}
        model = _compiled(priors).model
        found = deposit_preference(posterior(model, {}), "barren_lithology")
        assert found == {"leading": order[0], "tied_with": [order[1]], "prior_only": True}
        told = posterior(model, {"host_rock": ("felsic_intrusive",)})
        apart = deposit_preference(told, "barren_lithology")
        assert apart["tied_with"] == [] and not apart["prior_only"]
        assert apart["leading"] == "greisen"
    # A non-discriminating observation: scored, yet no preference among the tied models.
    model = _compiled({"greisen": 0.25, "cu_au_skarn": 0.25, "barren_lithology": 0.5}).model
    scored = posterior(model, {"host_rock": ("felsic_intrusive",)})
    scored["probabilities"] = {
        **scored["probabilities"],
        "cu_au_skarn": scored["probabilities"]["greisen"],
    }
    tied = deposit_preference(scored, "barren_lithology")
    assert tied["tied_with"] == ["cu_au_skarn"] and not tied["prior_only"]


def _block(source, xs, sizes, *, readings=("survey",), section=False):
    """A one-row model of cubes centred at ``xs`` (easting) with edges ``sizes``, at 0 m north
    and 990 m elevation, every cell interpreted."""

    x = np.asarray(xs, float)
    return Cells(
        source, "ip_2d" if section else "magnetic", x, np.zeros(x.size), np.full(x.size, 10.0),
        np.ones(x.size), np.ones(x.size, bool), z=np.full(x.size, 990.0),
        cell_m=np.asarray(sizes, float), model_cell_m=np.asarray(sizes, float),
        readings=tuple(readings),
    )  # fmt: skip


def test_the_cell_that_holds_a_place_is_found_among_cells_of_several_sizes():
    """Audit HYP-12: a 10 m cell centred at 0 holds the point x = 4.7; a 1 m neighbour at 5.5,
    whose centre lies nearer, does not. The place is the 10 m cell's, in either order of the
    cells, wherever the pair lies; a point on a face shared by two cells is held by one of
    them, and a point no cell holds by none."""

    from mining_pipeline.core.interpretation.evidence_ownership import one_per_place

    for order in ((0.0, 5.5), (5.5, 0.0)):
        sizes = [10.0 if x == 0.0 else 1.0 for x in order]
        for shift in (0.0, 1e5):
            coarse = _block("coarse", [x + shift for x in order], sizes)
            # A finer model whose one cell, at 4.7, the coarse cell holds: the finer cell
            # is ranked first, so the coarse model gives up the cell that holds it.
            fine = _block("fine", [4.7 + shift], [0.5])
            owned_coarse, _ = one_per_place([coarse, fine])
            big = order.index(0.0)
            assert owned_coarse.owner is not None
            assert owned_coarse.owner[big] == -1  # the fine cell's centre is not in it
            _, owned_fine = one_per_place([coarse, fine], "reversed")
            # Reversed, the coarser cell comes first, and the fine model gives up its cell
            # because the coarse cell holds its centre.
            assert owned_fine.owner is not None and owned_fine.owner[0] == 0
    # A point on the face two 10 m cells share is held by one; past both, by none.
    pair = _block("pair", [0.0, 10.0, 30.0], [10.0, 10.0, 1.0])
    on_face, outside = _block("probe", [5.0], [0.5]), _block("probe", [20.0], [0.5])
    _, probed = one_per_place([pair, on_face], "reversed")
    assert probed.owner is not None and probed.owner[0] == 0
    _, alone = one_per_place([pair, outside], "reversed")
    assert alone.owner is not None and alone.owner[0] == -1


def test_a_place_goes_to_the_first_model_that_judges_the_target_whoever_abstains():
    """Audit HYP-13: three one-cell models of the same readings at one place, ranked a before b
    before c by their cell size. Whichever of them judge the target, the place is read by the
    first of those alone, never by two, in every order of the models; models of other readings
    keep every place."""

    from itertools import permutations

    from mining_pipeline.core.interpretation.evidence_ownership import one_per_place

    sizes = {"a": 1.0, "b": 2.0, "c": 3.0}
    for order in permutations("abc"):
        models = one_per_place([_block(name, [0.0], [sizes[name]]) for name in order])
        by_name = {cells.source: cells for cells in models}
        for judging in ({"a", "b", "c"}, {"b", "c"}, {"a", "c"}, {"c"}, {"a"}, {"b"}):
            readers = sorted(name for name in judging if by_name[name].owned(judging)[0])
            assert readers == [min(judging)], (order, judging, readers)
    apart = one_per_place(
        [_block("a", [0.0], [1.0]), _block("x", [0.0], [2.0], readings=("other",))]
    )
    assert all(cells.owned({"a", "x"})[0] for cells in apart)


def test_a_model_beside_the_target_that_makes_it_adjacent_is_named_among_its_sources():
    """Audit HYP-09: model A interprets the ground under the area, its high ground far west of
    it; model B interprets only the ground east of it, where a magnetic body lies 200 m away.
    The area is adjacent through B alone: B is named among the observation's sources with its
    readings and its cells nearby, and without B the area is absent."""

    def west_high(x, y, d):
        return 0.004 * (1000.0 - x) / 1000.0

    a = replace(
        _cells(west_high, supported=lambda x, y, d: x < 650), source="A", readings=("a.xyz",)
    )
    b = replace(
        _cells(_with_body(800, 850), supported=lambda x, y, d: x > 700),
        source="B",
        readings=("b.xyz",),
    )
    cuts = CUTS.kind_cuts("magnetic")
    both = geophysical_levels.magnetic_level(AREA, [a, b], cuts, rule=GROUND)
    assert both.levels == ("adjacent",)
    assert both.source == ("A", "B") and both.readings == ("a.xyz", "b.xyz")
    nearby = both.measure["nearby_models"]
    assert [item["model"] for item in nearby] == ["B"] and nearby[0]["cells"] > 0
    alone = geophysical_levels.magnetic_level(AREA, [a], cuts, rule=GROUND)
    assert alone.levels == ("absent",) and alone.source == ("A",)


def test_the_geology_says_how_much_of_a_footprint_its_maps_draw():
    """Audit HYP-06: the host shares are of the rock drawn, so a sliver reads as the whole
    footprint's host. Each observation records the footprint's share drawn by the maps, drawn
    as classed rock and drawn as cover, for a footprint wholly mapped, one with only a sliver
    on the map, one under cover and one off every map; the levels stay those of what is
    drawn."""

    from mining_pipeline.core.interpretation import evidence_inputs

    geology = _geology(with_area_map=False)
    cuts = (CUTS.kind_cuts("intrusion_proximity"), CUTS.kind_cuts("host_rock"))
    whole = evidence.geology_levels(box(400, 400, 600, 600), geology, *cuts)
    assert {key: whole["host_rock"].measure[key] for key in DRAWN} == pytest.approx(
        {"mapped_share": 1.0, "classified_share": 1.0, "cover_share": 0.0}
    )
    # A footprint reaching 10 m onto the map: one twentieth of it drawn, all volcanic.
    edge = geology.units.geometry.union_all().bounds
    sliver = box(edge[2] - 10, 400, edge[2] + 190, 600)
    found = evidence.geology_levels(sliver, geology, *cuts)
    assert found["host_rock"].levels == ("volcanic",)
    assert found["host_rock"].measure["mapped_share"] == pytest.approx(0.05)
    assert found["intrusion_proximity"].measure["classified_share"] == pytest.approx(0.05)
    under = evidence.geology_levels(box(400, 920, 600, 1000), geology, *cuts)
    assert under["host_rock"].levels is None
    assert under["intrusion_proximity"].measure["cover_share"] == pytest.approx(1.0)
    off = evidence.geology_levels(box(2000, 2000, 2100, 2100), geology, *cuts)
    assert off["intrusion_proximity"].levels is None
    assert isinstance(geology, evidence_inputs.Geology)


DRAWN = ("mapped_share", "classified_share", "cover_share")


def test_the_exact_coverage_measures_a_thin_target_whatever_its_bearing():
    """Audit HYP-11: one seen point at the centre of a 200 m by 2 m target, 10 m reach. The
    lattice reads 1 aligned and about 0.06 turned 30 degrees; the area within 10 m is 0.0998
    of it whatever the bearing. A disc inside a square, duplicate points, a footprint with a
    hole and one in two parts read their areas too, and the default stays the lattice's."""

    from shapely import affinity
    from shapely.geometry import MultiPolygon, Point

    coverage = geophysical_levels.coverage
    centre = np.array([[0.0, 0.0]])
    strip = box(-100.0, -1.0, 100.0, 1.0)
    # The area within 10 m of the centre: the strip's width 2 m over the disc's chord.
    analytic = 2 * (2 * math.sqrt(100 - 0.25) + 0.0) / 400.0
    lattice = [
        coverage(affinity.rotate(strip, angle, origin=(0, 0)), centre, 10.0) for angle in (0, 30)
    ]
    assert lattice[0] == 1.0 and lattice[1] < 0.1
    for angle in (0, 17, 30, 45, 90):
        turned = affinity.rotate(strip, angle, origin=(0, 0))
        assert coverage(turned, centre, 10.0, exact=True) == pytest.approx(analytic, rel=2e-3)
    square = box(-50, -50, 50, 50)
    disc = math.pi * 10**2 / 100**2
    assert coverage(square, centre, 10.0, exact=True) == pytest.approx(disc, rel=1e-4)
    assert coverage(square, np.repeat(centre, 3, axis=0), 10.0, exact=True) == pytest.approx(
        disc, rel=1e-4
    )
    holed = square.difference(Point(0, 0).buffer(5.0, quad_segs=64))
    ring = (math.pi * 100 - math.pi * 25) / holed.area
    assert coverage(holed, centre, 10.0, exact=True) == pytest.approx(ring, rel=1e-3)
    parts = MultiPolygon([box(-50, -50, 0, 50), box(200, -50, 250, 50)])
    assert coverage(parts, centre, 10.0, exact=True) == pytest.approx(
        (math.pi * 100 / 2) / parts.area, rel=1e-4
    )
    assert coverage(square, np.array([[500.0, 500.0]]), 10.0, exact=True) == 0.0


def test_the_exact_coverage_bounds_a_clipped_share_and_refines_until_the_bounds_agree():
    """The review of 16 December 2026 (HYP-11): two islands 1.4 mm across, one at the seen
    point and one 3 mm inside its 100 m reach, half-way between two vertices of a 256-sided
    polygon, are both wholly seen, yet the inscribed polygon misses the second and the mean of
    the two polygons read 75 %. The bounds now say how far apart they are, the sides are
    quadrupled until they agree, and a share the most sides cannot settle is marked unresolved;
    points at one position count once."""

    from shapely import affinity
    from shapely.geometry import MultiPolygon

    bounds = geophysical_levels.coverage_bounds
    reach, half = 100.0, 0.0007
    angle = math.pi / 256
    x, y = (reach - 0.003) * math.cos(angle), (reach - 0.003) * math.sin(angle)
    islands = MultiPolygon(
        [box(-half, -half, half, half), box(x - half, y - half, x + half, y + half)]
    )
    centre = np.array([[0.0, 0.0]])
    found = bounds(islands, centre, reach)
    assert found.resolved and found.sides > geophysical_levels.DISC_SIDES
    assert found.lower == pytest.approx(1.0) and found.share == pytest.approx(1.0)
    assert geophysical_levels.coverage(islands, centre, reach, exact=True) == pytest.approx(1.0)
    # A sliver 2 micrometres across straddling the reach itself: no polygon settles it.
    width = 1e-6
    sliver = affinity.rotate(
        box(reach - width, -width, reach + width, width), 180 / 16384, origin=(0, 0)
    )
    edge = MultiPolygon([box(-width, -width, width, width), sliver])
    unsettled = bounds(edge, centre, reach)
    assert unsettled.sides == geophysical_levels.DISC_SIDES_MOST and not unsettled.resolved
    assert unsettled.lower < unsettled.upper
    assert unsettled.record()["resolved"] is False
    once = bounds(box(-50, -50, 50, 50), centre, 10.0)
    assert bounds(box(-50, -50, 50, 50), np.repeat(centre, 50, axis=0), 10.0) == once
    assert once.resolved and once.lower <= math.pi / 100 <= once.upper


def test_the_exact_coverage_is_a_setting_off_by_default():
    from mining_pipeline.engine.workflows.deposit_hypotheses import EvidenceSettings

    assert EvidenceSettings().exact_coverage is False
    assert EvidenceSettings(exact_coverage=True).reading_rule().exact_coverage
    assert not evidence_inputs.ReadingRule().exact_coverage


def test_the_geology_can_count_as_the_share_of_the_plan_its_maps_draw():
    """Audit HYP-06's alternative, off by default: with ``geology_support_weight`` a footprint
    one twentieth on the map counts its host rock and intrusion proximity at 0.05 of an
    observation, a wholly mapped one at 1; the levels are those of the method of record."""

    from mining_pipeline.engine.workflows.deposit_hypotheses import EvidenceSettings

    assert EvidenceSettings().geology_support_weight is False
    assert EvidenceSettings(geology_support_weight=True).reading_rule().geology_support_weight
    geology = _geology(with_area_map=False)
    cuts = (CUTS.kind_cuts("intrusion_proximity"), CUTS.kind_cuts("host_rock"))
    edge = geology.units.geometry.union_all().bounds
    sliver = box(edge[2] - 10, 400, edge[2] + 190, 600)
    plain = evidence.geology_levels(sliver, geology, *cuts)
    weighed = evidence.geology_levels(sliver, geology, *cuts, by_support=True)
    for kind in ("host_rock", "intrusion_proximity"):
        assert weighed[kind].levels == plain[kind].levels
        assert plain[kind].support is None
        assert weighed[kind].weight == pytest.approx(0.05)
    whole = evidence.geology_levels(box(400, 400, 600, 600), geology, *cuts, by_support=True)
    assert whole["host_rock"].weight == pytest.approx(1.0)
    weights = evidence_contract.weights(CUTS, {"host_rock": weighed["host_rock"]})
    assert weights["host_rock"] == pytest.approx(0.05)


def test_suites_of_the_same_elements_split_one_share_when_counted_by_their_elements():
    """Audit HYP-08's alternative, off by default: a second model whose suite holds the same
    elements as another's (an alias) takes a share of the soils' group of its own in the method
    of record, and the third model's suite loses weight to it. Counted by their elements
    (``suite_group``) the alias splits its twin's share, and the third keeps its own."""

    from mining_pipeline.engine.workflows.deposit_hypotheses import EvidenceSettings

    assert EvidenceSettings().suite_group is False
    assert evidence_contract.SUITE in evidence_contract.dependence({"suite_group": True})
    priors = {"greisen": 0.15, "porphyry_mo": 0.15, "cu_au_skarn": 0.2, "barren_lithology": 0.5}
    compiled = _compiled(priors)
    twin = replace(compiled, suites={**compiled.suites, "porphyry_mo": compiled.suites["greisen"]})
    absent = evidence_contract.Observation(("absent",), "nothing above its fences")
    three: dict[str, evidence_contract.Observation] = {
        f"geochemistry:{key}": absent for key in ("greisen", "porphyry_mo", "cu_au_skarn")
    }
    two = {name: item for name, item in three.items() if "porphyry_mo" not in name}
    record = evidence_contract.group_shares(twin, three)
    assert record == pytest.approx(dict.fromkeys(three, 1 / 3))
    keyed = replace(twin, dependence=frozenset({evidence_contract.SUITE}))
    shares = evidence_contract.group_shares(keyed, three)
    assert shares == pytest.approx(
        {
            "geochemistry:greisen": 0.25,
            "geochemistry:porphyry_mo": 0.25,
            "geochemistry:cu_au_skarn": 0.5,
        }
    )
    without = evidence_contract.group_shares(keyed, two)
    assert without["geochemistry:cu_au_skarn"] == shares["geochemistry:cu_au_skarn"]
    # Suites of different elements are counted as before.
    apart = replace(compiled, dependence=frozenset({evidence_contract.SUITE}))
    assert evidence_contract.group_shares(apart, three) == pytest.approx(record)


def test_under_detection_a_missing_geophysical_response_is_inconclusive_without_a_capability():
    """Audit HYP-04's alternative, off by default: with ``negative_support`` ``detection`` a
    magnetic level of absent and an area's not-chargeable IP rest on missing responses and,
    with no test that the survey would have seen the target, are not observed; a body's
    adjacent chargeable reading keeps the response beside it and allows any level but
    not_chargeable under it; a measured response is read as before. The method of record scores
    every one as read."""

    from dataclasses import replace

    from mining_pipeline.engine.workflows.deposit_hypotheses import EvidenceSettings

    assert EvidenceSettings().negative_support == "value"
    assert evidence_inputs.ReadingRule().negative_support == "value"
    rule = EvidenceSettings(negative_support="detection").reading_rule()
    assert rule.negative_support == "detection"
    with pytest.raises(ValueError, match="negative_support"):
        evidence_inputs.ReadingRule(negative_support="absent")  # ty: ignore[invalid-argument-type]
    compiled = _compiled()
    beside = _ip(lambda x, y, d: np.where(_band(x, 750, 850), 30.0, 2.0), lambda *a: 100.0)

    def read(target, rule, **inputs):
        return evidence.assemble(
            target, evidence_inputs.EvidenceInputs(rule=rule, **inputs), compiled
        )

    quiet = read(AREA, BEFORE, magnetic=[_cells(_ground)], ip=[beside])
    assert quiet["magnetic"].levels == ("absent",)
    assert quiet["ip"].levels == ("adjacent_chargeable", "not_chargeable")
    tested = replace(BEFORE, negative_support="detection")
    found = read(AREA, tested, magnetic=[_cells(_ground)], ip=[beside])
    for kind in ("magnetic", "ip"):
        assert not found[kind].observed
        assert "missing response" in found[kind].reason
        assert found[kind].measure == quiet[kind].measure
    scored = evidence_contract.score(compiled, found)
    assert "magnetic" not in scored["contributions"] and "ip" not in scored["contributions"]
    body = replace(
        AREA, kind=evidence_inputs.BODY, footprint=box(600, 400, 700, 600), depth_to_m=200.0
    )
    near = read(body, BEFORE, ip=[beside])["ip"]
    widened = read(body, tested, ip=[beside])["ip"]
    assert near.levels == ("adjacent_chargeable",)
    assert widened.levels == (
        "chargeable_conductive",
        "chargeable_resistive",
        "adjacent_chargeable",
    )
    rows = compiled.model.likelihoods["ip"]
    likelihood = evidence_contract.score(compiled, {"ip": widened})["contributions"]["ip"]
    for key, row in rows.items():
        assert likelihood["likelihood"][key] == pytest.approx(1 - row["not_chargeable"])
    under = _ip(lambda x, y, d: np.where(_band(x, 450, 550), 30.0, 2.0), lambda *a: 100.0)
    measured = read(AREA, tested, ip=[under])["ip"]
    assert measured == read(AREA, BEFORE, ip=[under])["ip"]
    assert measured.levels == ("chargeable_conductive",)


def test_a_capability_record_that_shows_a_target_detectable_keeps_its_missing_response():
    from mining_pipeline.core.interpretation.detection_capability import (
        DetectionCapability,
        censored,
    )

    def capability(detectable):
        return DetectionCapability(
            method="magnetic",
            acquisition={"readings": 4000},
            contrast={"susceptibility_si": 0.01},
            geometry={"body_size_m": 50.0, "depth_m": 100.0},
            support={"supported_cells": 120},
            noise={"noise_scale": 1.0},
            criterion="a 50 m cube at 0.01 SI would stand five standard errors clear",
            detectable=detectable,
        )

    absent = evidence_contract.Observation(("absent",), "no high under it")
    levels = ("direct", "halo", "adjacent", "absent")
    assert censored(absent, "magnetic", levels, capability(True)) is absent
    assert not censored(absent, "magnetic", levels, capability(False)).observed
    assert not censored(absent, "magnetic", levels, None).observed
    adjacent = evidence_contract.Observation(("adjacent",), "a high beside it")
    assert censored(adjacent, "magnetic", levels, None).levels == ("direct", "halo", "adjacent")
    direct = evidence_contract.Observation(("direct",), "high under it")
    assert censored(direct, "magnetic", levels, None) is direct
    with pytest.raises(ValueError, match="criterion"):
        DetectionCapability("ip", {}, {}, {}, {}, {}, criterion=" ")
    record = capability(True).record()
    assert set(record) >= {"acquisition", "contrast", "geometry", "support", "noise", "criterion"}
