"""interpretation.deposit-maps: every cell of a licence scored as the centre of a window read as
a detail area is read, under the evidence contract the area ranking scores by, with the coverage
of each family, the evidence without a reliability (the satellite systems) set aside, and each
map tested on the drilled holes."""

from __future__ import annotations

import itertools
import json
import math
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from shapely.geometry import MultiPolygon, box

from mining_pipeline.core.interpretation import deposit_map_validation as check
from mining_pipeline.core.interpretation import deposit_maps as maps
from mining_pipeline.core.interpretation import evidence_contract
from mining_pipeline.core.interpretation.evidence_inputs import Cells, EvidenceInputs
from mining_pipeline.core.qaqc import Decision
from tests.test_deposit_hypotheses_operation import EPSG, _runs, _specification

STEM = "Test_licence_Deposit_Maps"
#: The synthetic runs' ground: the magnetic slab and joint 3-D IP block near 5,000,000 N, the
#: soils and IP line near 5,400,000 N and the mineral systems near 5,402,000 N.
SLAB = box(599_900, 4_999_900, 600_900, 5_000_700)
SOILS = box(599_800, 5_399_800, 601_200, 5_402_600)
#: The pages of the maps that read the deposit models apart from barren ground, in their order.
BESIDE_BARREN = ("Deposit_Models_Against_Barren", "Leading_Deposit_Model", "Leading_Over_Second")
#: Every page that draws a map: the summary, the coverage, those three and each model's.
MAP_PAGES = ("_Summary", "_Coverage", *(f"_{name}" for name in BESIDE_BARREN), "_Model_")


def _map_specification(tmp_path: Path, **changes) -> Path:
    native = json.loads(_specification(tmp_path).read_text(encoding="utf-8"))
    gpd.GeoDataFrame(
        {"name": ["licence"]}, geometry=[MultiPolygon([SLAB, SOILS])], crs=EPSG
    ).to_file(  # ty: ignore[no-matching-overload]
        tmp_path / "licence.gpkg"
    )
    native.update(
        boundary="licence.gpkg",
        grid={"cell_m": 200.0},
        standard_exceptions={
            "grid.cell_m": "test: a coarse grid keeps the test quick",
            **(
                {"validation.draws": "test: fewer draws keep the test quick"}
                if "validation" in changes
                else {}
            ),
        },
        **changes,
    )
    path = tmp_path / "deposit_maps.json"
    path.write_text(json.dumps(native, ensure_ascii=False), encoding="utf-8")
    return path


def _database(tmp_path: Path) -> Path:
    """The deposit-check helper's three holes moved onto the synthetic porphyry block: SKARN
    carries Zn and Pb, GRANITE and BLIND background."""

    from tests.helpers import deposit_runs

    folder = deposit_runs.database_run(tmp_path / "database")
    collars = pd.read_csv(folder / "csv" / "Collars.csv")
    collars["easting"] = [600_700.0, 600_100.0, 601_000.0]
    collars["northing"] = [5_402_100.0, 5_400_100.0, 5_401_300.0]
    collars.to_csv(folder / "csv" / "Collars.csv", index=False)
    return folder


VALIDATION = {
    "mineralised": {
        "Zn": {"ppm": 3_000.0, "basis": "test"},
        "Pb": {"ppm": 400.0, "basis": "test"},
        "Cu": {"ppm": 1_000.0, "basis": "test"},
    },
    "draws": 99,
    "basis": "test",
}


@pytest.fixture
def mapped(tmp_path):
    from mining_pipeline.engine.workflows.deposit_maps import execute

    runs = _runs(tmp_path)
    spec = _map_specification(tmp_path, validation=VALIDATION)
    out = tmp_path / "out"
    result = execute(
        spec,
        out,
        assay_runs=[Path(p) for p in runs["assay_runs"]],
        pxrf_runs=[Path(p) for p in runs["pxrf_runs"]],
        mineral_systems_run=Path(runs["mineral_systems_run"]),
        magnetic_runs=[Path(p) for p in runs["magnetic_runs"]],
        ip_volume_runs=[Path(p) for p in runs["ip_volume_runs"]],
        ip_runs=[Path(p) for p in runs["ip_runs"]],
        database_run=_database(tmp_path),
    )
    return result, out


def test_a_cell_is_scored_as_the_area_ranking_scores_its_window(tmp_path):
    """A cell's log-likelihoods are the area ranking's for its window: the same readers, the same
    weights, and no number of the map's own."""

    from mining_pipeline.core.interpretation.deposit_models import load_licence
    from mining_pipeline.core.interpretation.deposit_sources import system_rasters
    from mining_pipeline.engine.workflows.deposit_hypotheses import read_samples

    runs = _runs(tmp_path)
    spec = _specification(tmp_path)
    compiled = load_licence(tmp_path / "test_deposit_priors.json")
    notes: list[str] = []
    native = json.loads(spec.read_text(encoding="utf-8"))
    from mining_pipeline.engine.workflows.deposit_hypotheses import PopulationChoice

    surface = read_samples(
        [Path(p) for p in runs["assay_runs"]], [Path(p) for p in runs["pxrf_runs"]],
        PopulationChoice.model_validate(native["geochemistry"]),
        compiled.kind_cuts("geochemistry"), notes,
    )  # fmt: skip
    systems = system_rasters(Path(runs["mineral_systems_run"]), EPSG, list(compiled.systems))
    inputs = EvidenceInputs(
        samples=surface.soils, rocks=surface.rocks, systems=systems, unjudged=surface.unjudged
    )
    grid = maps.MapGrid.over(box(600_000, 5_399_800, 601_000, 5_402_400), 400.0, EPSG)
    cells = maps.evaluate(grid, inputs, compiled, radius_m=300.0)
    scores = maps.decompose(compiled, cells)
    total = scores.log_likelihood()
    for index, observations in enumerate(cells):
        expected = evidence_contract.score(compiled, observations)["log_likelihood"]
        found = dict(zip(scores.models, total[:, index], strict=True))
        assert found == pytest.approx(expected), index
    # Some window shows a soil suite, scored with its support, and some a satellite system,
    # which holds no reliability and is set aside in the map as in the area ranking.
    assert scores.observed["soils"].any()
    assert scores.set_aside["satellite"].any() and not scores.observed["satellite"].any()
    index = int(np.flatnonzero(scores.observed["soils"])[0])
    (suite,) = [
        item
        for name, item in cells[index].items()
        if name.startswith("geochemistry:") and item.scored
    ][:1]
    assert suite.support is not None and 0 < suite.support.weight < 1
    # The window's weighted support ratio against barren ground is the area ranking's, per model.
    values = scores.maps()
    index = int(np.flatnonzero(scores.observed["soils"])[0])
    factors = evidence_contract.score(compiled, cells[index])["support_ratios"]
    for row, model in enumerate(scores.models):
        assert 10 ** values.against_barren[row, index] == pytest.approx(factors[model])


def test_the_maps_and_the_hypotheses_read_the_same_evidence_from_one_specification(
    tmp_path, monkeypatch
):
    """A cell of a map is scored on the evidence an area or a body is: from the evidence part of
    one specification and the same runs, the deposit hypotheses and the deposit maps compile the
    same hypotheses and read the same inputs, the maps reading the soils and rock chips only in
    the elements of some model's suite."""

    import copy
    import pickle
    from dataclasses import fields

    from mining_pipeline.core.interpretation import deposit_evidence
    from mining_pipeline.engine.workflows import deposit_hypotheses, deposit_maps

    runs = _runs(tmp_path)
    arguments: dict[str, Any] = {
        key: Path(value) if isinstance(value, str) else [Path(item) for item in value]
        for key, value in runs.items()
    }
    maps_spec = _map_specification(tmp_path)
    native = json.loads(maps_spec.read_text(encoding="utf-8"))
    shared = set(deposit_hypotheses.EvidenceSpec.model_fields)
    assert set(native) - shared == {"grid"}
    hypotheses_spec = tmp_path / "deposit_hypotheses.json"
    hypotheses_spec.write_text(
        json.dumps(
            {
                **{key: value for key, value in native.items() if key in shared},
                "standard_exceptions": {},
            }
        ),
        encoding="utf-8",
    )
    read: dict[str, tuple] = {}
    assemble, evaluate = deposit_evidence.assemble, maps.evaluate

    def hypotheses_read(target, inputs, compiled):
        read.setdefault("hypotheses", (copy.deepcopy(inputs), compiled))
        return assemble(target, inputs, compiled)

    def maps_read(grid, inputs, compiled, **settings):
        read["maps"] = (copy.deepcopy(inputs), compiled)
        return evaluate(grid, inputs, compiled, **settings)

    monkeypatch.setattr(deposit_evidence, "assemble", hypotheses_read)
    deposit_hypotheses.execute(hypotheses_spec, tmp_path / "hypotheses", **arguments)
    # The maps read each window through the same assemble, so it is watched no longer.
    monkeypatch.setattr(deposit_evidence, "assemble", assemble)
    monkeypatch.setattr(maps, "evaluate", maps_read)
    deposit_maps.execute(maps_spec, tmp_path / "maps", **arguments)

    (by_area, compiled), (by_cell, compiled_too) = read["hypotheses"], read["maps"]
    assert pickle.dumps(compiled) == pickle.dumps(compiled_too)
    suites = {element for elements in compiled.suites.values() for element in elements}
    assert by_area.magnetic and by_area.ip and by_area.samples is not None
    for item in fields(by_area):
        if item.name == "cache":
            continue
        expected = getattr(by_area, item.name)
        if item.name in ("samples", "rocks") and expected is not None:
            expected = expected[expected["element"].isin(suites)].reset_index(drop=True)
            pd.testing.assert_frame_equal(getattr(by_cell, item.name), expected, check_exact=True)
        else:
            assert pickle.dumps(getattr(by_cell, item.name)) == pickle.dumps(expected), item.name


def test_the_support_ratio_against_the_others_weighs_the_other_models_by_their_priors():
    scores = maps.Scores(
        models=("a", "b", "barren"),
        barren="barren",
        priors=np.array([0.2, 0.3, 0.5]),
        families={"geology": np.log(np.array([[0.6], [0.3], [0.1]]))},
        observed={name: np.array([name == "geology"]) for name in maps.FAMILIES},
    )
    total = scores.log_likelihood()
    others = 10 ** scores.against_others(total)[:, 0]
    assert others[0] == pytest.approx(0.6 / ((0.3 * 0.3 + 0.5 * 0.1) / 0.8))
    assert others[2] == pytest.approx(0.1 / ((0.2 * 0.6 + 0.3 * 0.3) / 0.5))
    weights = scores.weights(total)[:, 0]
    assert weights.sum() == pytest.approx(1.0)
    assert weights[0] == pytest.approx(0.12 / (0.12 + 0.09 + 0.05))


def _scores(priors, likelihoods, models=("a", "b", "barren")) -> maps.Scores:
    """Scores of cells whose only evidence is the geology, with ``likelihoods`` (models by
    cells) its likelihood under each model."""

    likelihoods = np.asarray(likelihoods, dtype=float)
    with np.errstate(divide="ignore"):
        logged = np.log(likelihoods)
    return maps.Scores(
        models=tuple(models),
        barren="barren",
        priors=np.asarray(priors, dtype=float),
        families={"geology": logged},
        observed={name: np.full(likelihoods.shape[1], name == "geology") for name in maps.FAMILIES},
    )


def test_the_deposit_models_together_against_barren_ground_leave_out_the_prior_odds():
    """The map of the deposit models together against barren ground is a support ratio: the
    evidence's likelihood under the deposit models, each weighted by its share of their priors,
    over its likelihood under barren ground. Moving the licence's prior odds of barren ground
    leaves it where it is, while the odds under the priors (the weights) move; it is barren
    ground's support ratio against the others turned over."""

    values = _scores([0.2, 0.3, 0.5], [[0.6], [0.3], [0.1]]).maps()
    expected = ((0.2 * 0.6 + 0.3 * 0.3) / 0.5) / 0.1
    assert 10 ** values.deposits_against_barren[0] == pytest.approx(expected)
    assert values.deposits_against_barren[0] == -values.against_others[2, 0]
    # Barren ground's prior moved from 0.5 to 0.8, the deposit models keeping their ratio.
    moved = _scores([0.08, 0.12, 0.8], [[0.6], [0.3], [0.1]]).maps()
    assert moved.deposits_against_barren[0] == pytest.approx(values.deposits_against_barren[0])
    odds = values.weights[:2, 0].sum() / values.weights[2, 0]
    odds_moved = moved.weights[:2, 0].sum() / moved.weights[2, 0]
    assert odds == pytest.approx(expected * 0.5 / 0.5)
    assert odds_moved == pytest.approx(expected * 0.2 / 0.8)


def test_under_uniform_priors_the_maps_are_the_evidences_alone():
    """With every model at one prior, the deposit models together are their mean likelihood
    over barren ground's, and the leading model's weight over the second's is the support ratio
    between the two."""

    values = _scores([1 / 3] * 3, [[0.6, 0.2], [0.3, 0.5], [0.1, 0.3]]).maps()
    assert 10**values.deposits_against_barren == pytest.approx([4.5, 35 / 30])
    assert list(values.leading_deposit) == [0, 1] and list(values.second_deposit) == [1, 0]
    assert 10**values.leading_over_second == pytest.approx([2.0, 2.5])
    between = values.against_barren[0] - values.against_barren[1]
    assert values.leading_over_second == pytest.approx(np.abs(between))


def test_the_leading_deposit_model_is_the_summarys_wherever_a_deposit_model_leads_it():
    """Barren ground left out, the model ranked first is the summary's model ranked first
    wherever that is a deposit model; the second is the next by weight, and the ratio is never
    below one. Unequal priors among the deposit models enter the ratio as they enter the
    weights."""

    random = np.random.default_rng(0)
    likelihoods = random.uniform(0.01, 1.0, size=(4, 500))
    priors = np.array([0.1, 0.25, 0.15, 0.5])
    scores = _scores(priors, likelihoods, models=("a", "b", "c", "barren"))
    values = scores.maps()
    deposit = values.leading != 3
    assert deposit.any() and (~deposit).any()
    assert (values.leading_deposit[deposit] == values.leading[deposit]).all()
    weighted = priors[:3, None] * likelihoods[:3]
    order = np.argsort(-weighted, axis=0, kind="stable")
    assert (values.leading_deposit == order[0]).all()
    assert (values.second_deposit == order[1]).all()
    expected = np.log10(np.take_along_axis(weighted, order[:2], axis=0))
    assert values.leading_over_second == pytest.approx(expected[0] - expected[1])
    assert (values.leading_over_second >= 0).all()


def test_tied_deposit_models_rank_in_the_licences_order_and_a_tie_separates_nothing():
    values = _scores([0.25, 0.25, 0.5], [[0.4, 0.2], [0.4, 0.2], [0.2, 0.6]]).maps()
    assert list(values.leading_deposit) == [0, 0] and list(values.second_deposit) == [1, 1]
    assert list(values.leading_over_second) == [0.0, 0.0]
    # Barren ground leads the second cell, and the deposit models are still ranked there.
    assert list(values.leading) == [0, 2]


def test_a_licence_of_one_deposit_model_has_no_second():
    values = _scores([0.4, 0.6], [[0.3], [0.1]], models=("a", "barren")).maps()
    assert values.deposits_against_barren == pytest.approx(values.against_barren[0])
    assert list(values.leading_deposit) == [0] and list(values.second_deposit) == [-1]
    assert np.isnan(values.leading_over_second).all()


def test_evidence_ruling_out_deposit_models_ranks_none_of_them():
    """Where the evidence rules out every deposit model (all barren), no deposit model ranks
    first and the deposit models together are infinitely less likely than barren ground; where
    it leaves one, that one has no second and stands infinitely above any."""

    values = _scores([0.25, 0.25, 0.5], [[0.0, 0.3], [0.0, 0.0], [0.4, 0.4]]).maps()
    assert values.deposits_against_barren[0] == -np.inf
    assert list(values.leading_deposit) == [-1, 0] and list(values.second_deposit) == [-1, -1]
    # Audit MAP-03: with no second model there is no separation to measure, as for a licence
    # of one deposit model, so the ratio is empty, not infinite, and no count takes it as one.
    assert np.isnan(values.leading_over_second).all()
    assert values.deposits_against_barren[1] == pytest.approx(np.log10(0.3 / 2 / 0.4))


def test_the_counts_of_the_ranking_agree_on_which_cells_have_a_second_model():
    from types import SimpleNamespace

    from mining_pipeline.products.deposit_maps import _deposit_facts

    # One cell with two ranked models, one with a single model the evidence leaves, one with
    # none, and one two models tie at.
    values = _scores(
        [0.25, 0.25, 0.5], [[0.6, 0.3, 0.0, 0.2], [0.1, 0.0, 0.0, 0.2], [0.4, 0.4, 0.4, 0.4]]
    ).maps()
    facts = _deposit_facts(values, SimpleNamespace(barren="barren"), {})
    assert list(values.second_deposit) == [1, -1, -1, 1]
    assert facts["cells_with_second"] == int((~np.isnan(values.leading_over_second)).sum()) == 2
    assert facts["cells_single_deposit"] == 1
    assert facts["cells_separation_weak"] == 1


def test_a_faint_cell_still_counts_a_deposit_model_strong_on_its_own():
    """Audit MAP-01: two deposit models of one prior, five times and half as likely as barren
    ground. Together they stand 2.75 times above it, below the weak bound, while the first alone
    stands 5 times above it: the facts count such cells and define faint as the models
    together."""

    from types import SimpleNamespace

    from mining_pipeline.products.deposit_maps import _deposit_facts

    values = _scores([0.25, 0.25, 0.5], [[0.5, 0.1], [0.05, 0.1], [0.1, 0.1]]).maps()
    assert 10**values.deposits_against_barren == pytest.approx([2.75, 1.0])
    assert 10 ** values.against_barren[0] == pytest.approx([5.0, 1.0])
    facts = _deposit_facts(values, SimpleNamespace(barren="barren"), {})
    assert facts["cells_faint"] == 2
    assert facts["cells_faint_with_a_model_strong_alone"] == 1
    assert "together" in facts["definitions"]["faint"]
    assert "one deposit model alone" in facts["definitions"]["faint"]


def test_a_part_of_the_map_is_scored_as_the_same_cells_of_the_whole():
    # Audit MAP-02: a slice of one cell asked for every cell's shape and repeated its score.
    scores = _scores([0.2, 0.3, 0.5], np.random.default_rng(1).uniform(0.1, 1.0, size=(3, 6)))
    whole = scores.log_likelihood()
    mask = np.array([True, False, True, False, False, True])
    for cells in (
        slice(0, 1), slice(0, 2), slice(2, None), slice(None, None, 2), slice(None, None, -1),
        slice(3, 3), np.array([4, 1]), mask, np.zeros(6, bool),
    ):  # fmt: skip
        assert np.array_equal(scores.log_likelihood(cells), whole[:, cells])
    # A family scoring nothing leaves every selected cell neutral, in the selection's shape.
    empty = maps.Scores(
        models=("a", "barren"), barren="barren", priors=np.array([0.5, 0.5]), families={},
        observed={name: np.zeros(4, bool) for name in maps.FAMILIES},
    )  # fmt: skip
    assert empty.log_likelihood(slice(1, 3)).shape == (2, 2)
    assert empty.log_likelihood(np.array([True, False, False, True])).shape == (2, 2)


def test_a_cell_nothing_observes_holds_no_deposit_ranking():
    scores = _scores([0.2, 0.3, 0.5], [[0.6, 0.6], [0.3, 0.3], [0.1, 0.1]])
    scores.observed["geology"][1] = False
    scores.families["geology"][:, 1] = 0.0
    values = scores.maps()
    assert np.isfinite(values.deposits_against_barren[0])
    assert np.isnan(values.deposits_against_barren[1]) and np.isnan(values.leading_over_second[1])
    assert values.leading_deposit[1] == -1 and values.second_deposit[1] == -1


def test_a_maps_weak_band_is_the_bodies_weak_band():
    """The deposit maps mark weak evidence by the bands the 3-D view glows bodies by: a factor
    below 3, one at 3 up to rounding reaching it."""

    from mining_pipeline.core.interpretation.deposit_bands import (
        TIE,
        WEAK_BAND,
        WEAK_BELOW,
        below_bands,
        glow_band,
    )

    finite = [0.0, 0.5, 1.0, 2.9, 3.0 * (1 - 1e-6), 3.0 * (1 - TIE / 2), 3.0, 3.0001, 20.0, 1e6]
    assert list(below_bands(finite)) == [glow_band(value) == WEAK_BAND for value in finite]
    assert WEAK_BELOW == 3.0
    assert list(below_bands([np.nan, np.inf, -np.inf, 0.0])) == [False, False, True, True]


def test_a_family_that_observes_nothing_leaves_the_cell_unscored(tmp_path):
    from mining_pipeline.core.interpretation.deposit_models import load_licence

    _specification(tmp_path)
    compiled = load_licence(tmp_path / "test_deposit_priors.json")
    unseen = {
        name: evidence_contract.Observation(None, "test") for name in compiled.model.likelihoods
    }
    system = next(name for name in compiled.model.likelihoods if name.startswith("mineral_"))
    cells = [
        unseen,
        {**unseen, "host_rock": evidence_contract.Observation(("felsic_intrusive",), "test")},
        # Only a satellite system, read without a reliability: set aside, so nothing scores.
        {**unseen, system: evidence_contract.Observation(
            ("strong",), "test", reliability=evidence_contract.SATELLITE_SET_ASIDE
        )},
    ]  # fmt: skip
    scores = maps.decompose(compiled, cells)
    values = scores.maps()
    assert np.isnan(values.against_barren[:, 0]).all() and np.isnan(values.weights[:, 2]).all()
    assert list(values.leading)[0] == -1 and list(values.leading)[2] == -1
    assert list(values.families_observed) == [0, 1, 0]
    assert list(scores.set_aside["satellite"]) == [False, False, True]
    assert scores.family_weight["geology"][1] == pytest.approx(1.0)


def test_a_square_grid_holds_its_stations_within_the_lattice_reach():
    reach = [maps.lattice_reach(k) for k in (1, 2, 3)]
    assert reach == pytest.approx([math.sqrt(0.5), 1.0, math.sqrt(5.0) / 2.0])
    assert [maps.lattice_neighbour(k) for k in (1, 3, 4, 5)] == pytest.approx(
        [1.0, 1.0, 1.0, math.sqrt(2.0)]
    )


def _soil_grid(spacing: float, count: int, across: float | None = None) -> pd.DataFrame:
    """A soil population on a regular grid, ``spacing`` east-west and ``across`` (the same
    where not given) north-south, every porphyry suite element judged at every station."""

    rows = []
    for column in range(count):
        for row in range(count):
            for element in ("Cu", "Mo", "Au", "Bi", "W"):
                rows.append(
                    {
                        "population": "assay/soil",
                        "sample_id": f"S{column}-{row}",
                        "easting": column * spacing,
                        "northing": row * (across or spacing),
                        "element": element,
                        "anomalous": element == "Cu" and (column + row) % 4 == 0,
                    }
                )
    frame = pd.DataFrame(rows)
    frame["anomalous"] = frame["anomalous"].astype("boolean")
    return frame


@pytest.mark.parametrize("across", [300.0, 330.0])
def test_a_station_grid_wider_than_the_window_is_read_without_a_lattice(tmp_path, across):
    """A population whose stations lie farther apart than the window holds the catalogue's
    minimum of results is read over a window of its own spacing: its evidence covers its
    sampled ground continuously and stops beyond it, on a square grid and on one longer
    across than along. At the map's window alone it switches on and off with where each cell
    falls among the stations."""

    from mining_pipeline.core.interpretation.deposit_models import load_licence

    _specification(tmp_path)
    compiled = load_licence(tmp_path / "test_deposit_priors.json")
    spacing, count = 300.0, 8
    samples = _soil_grid(spacing, count, across)
    inputs = EvidenceInputs(samples=samples)
    grid = maps.MapGrid.over(box(-900, -900, 3_200, 3_200), 100.0, EPSG)
    reach = maps.surface_reach(samples, "soil", 250.0, 3)
    (soil,) = reach.values()
    # The third nearest station of a grid's inner stations lies at its longer side.
    assert soil.spacing_m == pytest.approx(across) and soil.set_by == "station spacing"
    assert soil.radius_m == pytest.approx(across * math.sqrt(5.0) / 2.0)
    x, y = grid.centres()
    east, north = (count - 1) * spacing, (count - 1) * across
    inside = (x >= 0) & (x <= east) & (y >= 0) & (y <= north)
    beyond = (np.minimum(x, y) < -across) | (x > east + across) | (y > north + across)

    def observed(cells):
        return np.array([item["geochemistry:porphyry_cu_mo"].observed for item in cells])

    read = observed(maps.evaluate(grid, inputs, compiled, radius_m=250.0))
    assert read[inside].all() and not read[beyond].any()
    window_only = {
        "assay/soil": maps.SurfaceReach("assay/soil", "soil", count**2, spacing, 250.0, "test")
    }
    lattice = observed(maps.evaluate(grid, inputs, compiled, radius_m=250.0, reach=window_only))
    assert 0 < lattice[inside].mean() < 0.5
    # A population sampled more closely than the window keeps the window, as before.
    close = maps.surface_reach(_soil_grid(100.0, 4), "soil", 250.0, 3)
    assert close["assay/soil"].radius_m == 250.0 and close["assay/soil"].set_by == "map window"
    # Rock chips are not taken on a grid: however far apart, they keep the map's window.
    scattered = maps.surface_reach(_soil_grid(400.0, 4), "rock chip", 250.0, 3)
    (chips,) = scattered.values()
    assert chips.spacing_m == pytest.approx(400.0)
    assert chips.radius_m == 250.0 and chips.set_by == "map window"


def test_the_boundary_is_its_named_polygon_layer_or_the_first_reprojected(tmp_path):
    from shapely.geometry import LineString

    from mining_pipeline.engine.workflows.deposit_hypotheses import licence_boundary

    path = tmp_path / "boundary.gpkg"
    utm = box(600_000, 5_000_000, 603_000, 5_002_000)
    projected = gpd.GeoDataFrame({"name": ["licence"]}, geometry=[utm], crs=EPSG)  # ty: ignore[no-matching-overload]
    projected.to_crs(4326).to_file(path, layer="licence_wgs84")
    gpd.GeoDataFrame({"name": ["licence"]}, geometry=[utm], crs=EPSG).to_file(  # ty: ignore[no-matching-overload]
        path, layer="licence_utm"
    )
    ring = LineString(utm.exterior.coords)
    gpd.GeoDataFrame({"name": ["outline"]}, geometry=[ring], crs=EPSG).to_file(  # ty: ignore[no-matching-overload]
        path, layer="licence_line"
    )
    vertices = LineString(list(utm.exterior.coords)[:-1])
    gpd.GeoDataFrame({"name": ["vertices"]}, geometry=[vertices], crs=EPSG).to_file(  # ty: ignore[no-matching-overload]
        path, layer="licence_open_line"
    )
    first, record = licence_boundary(path, None, EPSG)
    named, _ = licence_boundary(path, "licence_utm", EPSG)
    assert record["layer"] == "licence_wgs84" and "4326" in str(record["layer_crs"])
    assert first.symmetric_difference(named).area < 1.0
    # A closed outline encloses the licence, as every boundary reader reads it
    # (vector_io.read_boundary); an open line encloses nothing and is refused.
    outlined, _ = licence_boundary(path, "licence_line", EPSG)
    assert outlined.symmetric_difference(named).area < 1.0
    with pytest.raises(ValueError, match="boundary_layer"):
        licence_boundary(path, "licence_open_line", EPSG)


def test_ground_no_inverted_magnetic_model_covers_is_not_observed_by_the_magnetics(tmp_path):
    """A map reads magnetics only from models allowed to score: a window none covers is
    magnetics-unobserved, and a specification offering a 2-D grid in their place is refused."""

    from pydantic import ValidationError

    from mining_pipeline.core.interpretation.deposit_models import load_licence
    from mining_pipeline.engine.workflows.deposit_maps import DepositMapsSpec

    _specification(tmp_path)
    compiled = load_licence(tmp_path / "test_deposit_priors.json")
    inverted = Cells(
        source="inverted", method="magnetic",
        x=np.repeat(np.linspace(600_400, 600_600, 9), 9),
        y=np.tile(np.linspace(5_000_400, 5_000_600, 9), 9),
        depth=np.full(81, 50.0), value=np.linspace(0, 1, 81),
        supported=np.ones(81, dtype=bool), z=np.full(81, 950.0),
    )  # fmt: skip
    grid = maps.MapGrid.over(box(600_000, 5_000_000, 601_000, 5_001_000), 250.0, EPSG)
    cells = maps.evaluate(grid, EvidenceInputs(magnetic=[inverted]), compiled, radius_m=150.0)
    x, y = grid.centres()
    far = (np.abs(x - 600_500) > 300) | (np.abs(y - 5_000_500) > 300)
    assert far.any()
    for item, away in zip(cells, far, strict=True):
        if away:
            assert not item["magnetic"].observed
    native = json.loads(_map_specification(tmp_path).read_text(encoding="utf-8"))
    for key, value in (
        ("magnetic_grid", {"quantity": "analytic_signal", "scope": "ground"}),
        ("satellite", {"reliability": 0.2, "fit_prior_count": 5, "basis": "test"}),
    ):
        with pytest.raises(ValidationError, match=key):
            DepositMapsSpec.model_validate({**native, key: value})


def test_drilled_intervals_are_judged_against_their_cuts_and_label_the_holes():
    collars = pd.DataFrame(
        {
            "hole_id": ["A", "B"], "easting": [0.0, 100.0], "northing": [0.0, 0.0],
            "elevation_m": [500.0, 500.0], "azimuth_deg": [0.0, 0.0], "dip_deg": [90.0, 90.0],
            "length_m": [300.0, 300.0],
        }
    )  # fmt: skip
    composites = pd.DataFrame(
        {
            "hole_id": ["A", "A", "A", "B", "B", "B", "B"],
            "from_m": [8.0, 18.0, 248.0, 8.0, 8.0, 18.0, 28.0],
            "to_m": [12.0, 22.0, 252.0, 12.0, 12.0, 22.0, 32.0],
            "element": ["Zn", "Zn", "Zn", "Zn", "Cu", "Cu", "Cu"],
            "value": [6_000.0, 100.0, 9_000.0, 50.0, 0.0, 0.0, 600.0],
            "censored_bound": [0.0, 0.0, 0.0, 0.0, 50.0, 5_000.0, np.nan],
        }
    )  # fmt: skip
    cuts = {"Zn": 5_000.0, "Cu": 1_000.0}
    intervals = check.drilled_intervals(
        collars, composites, cuts, depth_from_m=0.0, depth_to_m=200.0
    )
    # The composite at 248-252 m lies below the map's evidence and is not read.
    assert sorted(intervals.depth_m[intervals.hole_id == "A"]) == [10.0, 20.0]
    row = intervals.set_index(["hole_id", "depth_m"])
    assert bool(row.loc[("A", 10.0), check.REACHES])
    assert (row.loc[("A", 10.0), "from_m"], row.loc[("A", 10.0), "to_m"]) == (8.0, 12.0)
    # Readings below a detection limit under the cut leave the composite below it; a limit
    # above the cut, or one nobody recorded, leaves it open, as the back-test judges it.
    assert row.loc[("B", 10.0), "Cu"] == False  # noqa: E712
    assert pd.isna(row.loc[("B", 20.0), "Cu"]) and pd.isna(row.loc[("B", 20.0), check.REACHES])
    assert pd.isna(row.loc[("B", 30.0), "Cu"])
    labels = check.hole_labels(intervals, {"skarn": ("Zn", "Fe"), "gold": ("Au",)})
    # B's Cu is below the cut at 10 m, but its Zn is not judged there and both are open below:
    # its result depends on what was not judged, so it is open, not barren (audit VAL-10). A
    # commodity no composite holds is required all the same, so no hole is judged on it.
    assert labels == {"skarn": {"A": True, "B": None}, "gold": {"A": None, "B": None}}


def test_an_unrelated_hole_never_decides_whether_a_metal_not_judged_is_a_negative():
    # Audit VAL-10: hole A has Cu judged below the cut and no Zn. Alone it was labelled
    # negative for the Cu-or-Zn outcome; beside a hole B with a Zn result it was open.
    both = pd.DataFrame(
        {
            "hole_id": ["A", "B"],
            "from_m": [0.0, 0.0],
            "to_m": [10.0, 10.0],
            "Cu": [False, False],
            "Zn": [None, True],
        }
    )
    outcome = {"either": ("Cu", "Zn")}
    together = check.hole_labels(both, outcome, minimum_intersection_m=10.0)
    alone = check.hole_labels(both.iloc[:1], outcome, minimum_intersection_m=10.0)
    assert together == {"either": {"A": None, "B": True}}
    assert alone == {"either": {"A": None}}
    assert pd.isna(check._flags(both.iloc[:1], ["Cu", "Zn"])[0])
    # Judged in both metals, A is a negative alone and beside B alike.
    judged = both.assign(Zn=[False, True])
    assert check.hole_labels(judged.iloc[:1], outcome, minimum_intersection_m=10.0) == {
        "either": {"A": False}
    }
    assert check.hole_labels(judged, outcome, minimum_intersection_m=10.0)["either"]["A"] is False


def test_ground_of_the_tested_stretch_no_composite_judges_can_hold_the_intersection():
    # Audit VAL-10: a hole drilled to 40 m with only its first 12 m judged barren. Without its
    # stretch the 28 m below counted for nothing and the hole was a negative.
    top = _metal_runs("H", {"Cu": [False] * 6, "Zn": [False] * 6})
    outcome = {"either": ("Cu", "Zn")}
    assert check.hole_labels(top, outcome, minimum_intersection_m=10.0) == {"either": {"H": False}}
    open_below = check.hole_labels(
        top, outcome, minimum_intersection_m=10.0, domains={"H": (0.0, 40.0)}
    )
    assert open_below == {"either": {"H": None}}
    # A stretch the composites fill leaves nothing unjudged; 8 m below them cannot hold 10 m.
    assert check.hole_labels(
        top, outcome, minimum_intersection_m=10.0, domains={"H": (0.0, 12.0)}
    ) == {"either": {"H": False}}
    assert check.hole_labels(
        top, outcome, minimum_intersection_m=10.0, domains={"H": (0.0, 20.0)}
    ) == {"either": {"H": False}}
    # Unjudged ground above the first composite counts as well.
    low = top.assign(from_m=top.from_m + 28.0, to_m=top.to_m + 28.0)
    assert check.hole_labels(
        low, outcome, minimum_intersection_m=10.0, domains={"H": (0.0, 40.0)}
    ) == {"either": {"H": None}}


def test_a_holes_tested_stretch_is_fixed_by_its_collar_and_length_before_any_composite():
    collars = pd.DataFrame(
        {
            "hole_id": ["DEEP", "SHORT", "INCLINED", "SHALLOW"],
            "easting": 0.0, "northing": 0.0, "elevation_m": 500.0, "azimuth_deg": 0.0,
            "dip_deg": [90.0, 90.0, 30.0, 90.0], "length_m": [300.0, 105.0, 400.0, 40.0],
        }
    )  # fmt: skip
    found = check.evaluation_domains(collars, depth_from_m=50.0, depth_to_m=100.0, composite_m=10.0)
    # Composites whose middles lie 50-100 m below the collar: 50-60 to 90-100 m straight down,
    # 100-110 to 190-200 m along a hole dipping 30 degrees; the short hole's last stops at its end.
    assert found["DEEP"] == (50.0, 100.0)
    assert found["SHORT"] == (50.0, 100.0)
    assert found["INCLINED"] == pytest.approx((100.0, 200.0))
    assert "SHALLOW" not in found
    shallow = check.evaluation_domains(
        collars, depth_from_m=0.0, depth_to_m=200.0, composite_m=10.0
    )
    assert shallow["SHORT"] == (0.0, 105.0) and shallow["SHALLOW"] == (0.0, 40.0)


def _metal_runs(hole: str, flags: dict[str, list]) -> pd.DataFrame:
    """2 m composites of ``hole`` from 0 m, each element's flag given per composite (None where
    it is not judged)."""

    count = len(next(iter(flags.values())))
    frame = pd.DataFrame(
        {"hole_id": hole, "from_m": np.arange(count) * 2.0, "to_m": np.arange(count) * 2.0 + 2.0}
    )
    for element, values in flags.items():
        frame[element] = pd.array(values, dtype="boolean")
    return frame


def test_a_hole_is_barren_only_where_no_unjudged_stretch_could_hold_the_intersection():
    # Audit VAL-10, with a 10 m intersection required and the Cu-Zn union as the event.
    no, yes, open_ = False, True, None
    intervals = pd.concat(
        [
            # Cu below the cut, Zn not judged anywhere in the hole: open throughout.
            _metal_runs("MISSING_ZN", {"Cu": [no] * 10, "Zn": [open_] * 10}),
            # Judged barren but for 4 m at the cut: no 10 m run is possible.
            _metal_runs("SHORT", {"Cu": [no] * 3 + [yes] * 2 + [no] * 5, "Zn": [no] * 10}),
            # Every metal unjudged: open, and a place holding it is open too.
            _metal_runs("NONE", {"Cu": [open_] * 5, "Zn": [open_] * 5}),
            # Cu and Zn at the cut in turn along 12 m: the any-metal union reaches it.
            _metal_runs(
                "ALTERNATE", {"Cu": [yes, no] * 3 + [no] * 4, "Zn": [no, yes] * 3 + [no] * 4}
            ),  # fmt: skip
            # 12 m judged at the cut.
            _metal_runs("POSITIVE", {"Cu": [yes] * 6 + [no] * 4, "Zn": [no] * 10}),
            # 4 m at the cut beside 8 m left open: 12 m could hold it.
            _metal_runs(
                "BESIDE_OPEN", {"Cu": [yes] * 2 + [open_] * 4 + [no] * 4, "Zn": [no] * 10}
            ),  # fmt: skip
        ],
        ignore_index=True,
    )
    intervals[check.REACHES] = check._flags(intervals, ["Cu", "Zn"])
    labels = check.hole_labels(intervals, {"skarn": ("Cu", "Zn")}, minimum_intersection_m=10.0)
    assert labels == {
        "skarn": {
            "MISSING_ZN": None,
            "SHORT": False,
            "NONE": None,
            "ALTERNATE": True,
            "POSITIVE": True,
            "BESIDE_OPEN": None,
        }
    }
    # A gap between composites is unjudged ground too.
    gapped = _metal_runs("GAP", {"Cu": [no] * 10, "Zn": [no] * 10})
    gapped = gapped[(gapped.from_m < 6.0) | (gapped.from_m >= 16.0)]
    found = check.hole_labels(gapped, {"skarn": ("Cu", "Zn")}, minimum_intersection_m=10.0)
    assert found == {"skarn": {"GAP": None}}
    found = check.hole_labels(gapped, {"skarn": ("Cu", "Zn")}, minimum_intersection_m=12.0)
    assert found == {"skarn": {"GAP": False}}


def _readings_down(hole: str, values: list[float], element: str = "Zn") -> pd.DataFrame:
    """One reading of ``element`` a metre apart down ``hole`` from 0.5 m, each value given, as a
    drilling database keeps its reference-scale series."""

    depths = np.arange(len(values)) + 0.5
    return pd.DataFrame(
        {
            "hole_id": hole, "depth_m": depths, "element": element, "value_ppm": values,
            "censored": False, "detection_limit_ppm": np.nan, "instrument": "T", "mode": "test",
            "sample_id": [f"{hole}-{depth:g}" for depth in depths], "source_file": "core.csv",
            "converted": False, "conversion_factor": 1.0, "conversion_log_sd": 0.0,
        }
    )  # fmt: skip


def test_a_hole_reaches_the_cut_on_the_composites_and_length_the_back_test_counts():
    """The holes are read on the drilling database's reference-scale series, composited by the
    code that composites the drill calculation's analyses, and a hole reaches the cut where its
    composites reach it along at least the declared length without a break: the drill
    back-test's ``hole_outcomes`` counts the same composites alike at every minimum, and one
    rich reading no longer labels a hole once a length is declared."""

    from mining_pipeline.core.drilling.backtest import hole_outcomes
    from mining_pipeline.core.drilling.drillholes import intersections
    from mining_pipeline.core.drilling.hole_evidence import database_evidence

    collars = pd.DataFrame(
        {
            "hole_id": ["LONG", "SPOT", "LOW"], "easting": [0.0, 100.0, 200.0],
            "northing": 0.0, "elevation_m": 500.0, "azimuth_deg": 0.0, "dip_deg": 90.0,
            "length_m": 40.0, "position_sd_m": 5.0, "elevation_sd_m": 3.0,
            "position_basis": "test",
        }
    )  # fmt: skip
    high, low = 1_500.0, 10.0
    series = pd.concat(
        [
            # Eight metres at the cut, from 2 to 10 m, then background.
            _readings_down("LONG", [low, low, *[high] * 8, *[low] * 10]),
            # One reading at the cut among background ones, rich enough to carry its composite.
            _readings_down("SPOT", [low] * 5 + [high] + [low] * 14),
            _readings_down("LOW", [low] * 20),
        ]
    )
    composites = database_evidence(
        collars, pd.DataFrame(columns=["hole_id", "from_m", "to_m", "text"]), series,
        reference="T", spacing=dict.fromkeys(collars.hole_id, 1.0),
        elements={"Zn": {"unit": "ppm", "factor": 1.0, "reliability": 0.7}}, source="core pXRF",
        rules=(), composite_length_m=2.0, minimum_coverage=0.5,
    ).composites  # fmt: skip
    intervals = check.drilled_intervals(
        collars, composites, {"Zn": 500.0}, depth_from_m=0.0, depth_to_m=200.0
    )
    rule = {"Zn": {"threshold": 500.0, "width_log10": 0.1}}
    expected = {
        0.0: {"LONG": True, "SPOT": True, "LOW": False},
        8.0: {"LONG": True, "SPOT": False, "LOW": False},
        10.0: {"LONG": False, "SPOT": False, "LOW": False},
    }
    for minimum, labels in expected.items():
        found = check.hole_labels(intervals, {"skarn": ("Zn",)}, minimum_intersection_m=minimum)
        assert found == {"skarn": labels}, minimum
        outcomes = hole_outcomes(composites, rule, 0.5, minimum_intersection_m=minimum)
        assert {str(hole): bool(m > 0) for hole, m in outcomes.mineralised_m.items()} == labels
    # Per composite, only those inside an intersection of the length count: 2-10 m of LONG.
    inside = check.reaching(intervals, ["Zn"], 8.0).fillna(False).to_numpy(bool)
    assert set(intervals.hole_id[inside]) == {"LONG"}
    assert sorted(intervals.from_m[inside]) == [2.0, 4.0, 6.0, 8.0]
    assert check.rule_text(10.0, 2.0).endswith(
        "along at least 10 m of 2 m composites without a break"
    )
    # Stretches meeting only to rounding are one run, and a run at the minimum counts.
    assert intersections([(0.0, 1.0), (1.0 + 1e-12, 2.0)], 2.0) == [(0.0, 2.0)]
    assert intersections([(0.0, 1.0), (1.5, 2.0)], 1.0) == [(0.0, 1.0)]


def test_holes_reading_the_same_cells_are_one_place():
    """Two holes drilled into the same ground read the same cells: they are one place, scored
    once over the cells of both and reaching the cut where either does; a hole sharing a little
    of another's cells stays its own place."""

    grid = maps.MapGrid.over(box(0, 0, 1_000, 100), 100.0, EPSG)
    intervals = pd.DataFrame(
        {
            "hole_id": ["A", "A", "B", "B", "C", "C", "C", "C", "C"],
            "easting": [150.0, 250.0, 160.0, 240.0, 250.0, 350.0, 450.0, 550.0, 650.0],
            "northing": 50.0,
        }
    )
    assert check.drilled_places(intervals, grid) == [("A", "B"), ("C",)]
    scores = _scored_line(np.arange(10, dtype=float))
    intervals["from_m"] = np.arange(len(intervals), dtype=float)
    intervals["to_m"] = intervals["from_m"] + 1.0
    intervals["Zn"] = pd.array([False, False, True, False, False, False, False, False, False])
    found = check.validate(scores, grid, intervals, {"model": ("Zn",)}, cuts=["Zn"], draws=19)
    places = {row["place"]: row for row in found["places"]}
    assert set(places) == {"A + B", "C"} and found["unit"] == "places"
    assert places["A + B"]["holes"] == ["A", "B"] and places["A + B"]["reaches:model"] is True
    assert places["C"]["reaches:model"] is False
    # One score over the cells of both holes.
    assert places["A + B"]["against_barren:model"] == pytest.approx(
        np.mean([1.0, 2.0, 1.0, 2.0]) / math.log(10)
    )


def test_a_place_with_an_open_hole_is_open_unless_one_of_its_holes_reaches_the_cut():
    # Audit VAL-10: P1 and P2 read the same cells, as do Q1 and Q2; P1 and Q1 are not judged.
    grid = maps.MapGrid.over(box(0, 0, 1_000, 100), 100.0, EPSG)
    intervals = pd.DataFrame(
        {
            "hole_id": ["P1", "P2", "Q1", "Q2", "R"],
            "easting": [150.0, 160.0, 550.0, 560.0, 850.0],
            "northing": 50.0,
            "from_m": 0.0,
            "to_m": 1.0,
            "Zn": pd.array([None, False, None, True, False], dtype="boolean"),
        }
    )
    found = check.validate(
        _scored_line(np.arange(10, dtype=float)), grid, intervals, {"model": ("Zn",)},
        cuts=["Zn"], draws=19,
    )  # fmt: skip
    places = {row["place"]: row["reaches:model"] for row in found["places"]}
    assert places == {"P1 + P2": None, "Q1 + Q2": True, "R": False}
    result = found["results"][0]
    assert result["open_places"] == ["P1 + P2"] and result["places"] == 2
    assert "left open" in found["open_rule"]


def _scored_line(values: np.ndarray) -> maps.Scores:
    """One model and barren ground over a row of cells, the model favoured by ``values``."""

    count = len(values)
    families = {name: np.zeros((2, count)) for name in maps.FAMILIES}
    families["geology"][0] = values
    observed = {name: np.full(count, name == "geology") for name in maps.FAMILIES}
    return maps.Scores(
        models=("model", "barren"), barren="barren", priors=np.array([0.5, 0.5]),
        families=families, observed=observed,
    )  # fmt: skip


def _line_holes(reaching: list[bool]) -> pd.DataFrame:
    """One reading per hole, 250 m apart along the line's cells, reaching the Zn cut or not."""

    count = len(reaching)
    return pd.DataFrame(
        {
            "hole_id": [f"H{k}" for k in range(count)],
            "easting": [50.0 + 250 * k for k in range(count)],
            "northing": [50.0] * count,
            "from_m": 0.0,
            "to_m": 1.0,
            "Zn": pd.array(reaching, dtype="boolean"),
        }
    )


def test_each_map_is_tested_on_the_drilled_holes_against_two_chance_references():
    grid = maps.MapGrid.over(box(0, 0, 2_000, 100), 100.0, EPSG)
    values = np.where(np.arange(20) < 10, 2.0, -2.0)
    scores = _scored_line(values)
    intervals = _line_holes([k < 4 for k in range(8)])
    found = check.validate(scores, grid, intervals, {"model": ("Zn",)}, cuts=["Zn"], draws=199)
    (row,) = [r for r in found["results"] if r["score"] == "against_others"]
    assert row["auc"] == 1.0 and (row["reaching"], row["not_reaching"]) == (4, 4)
    assert row["permutation_p_value"] < 0.05 and row["permutation_median"] < 0.8
    assert 0.0 <= row["shift_p_value"] <= 1.0
    assert found["unit"] == "holes" and row["reaching_places"] == ["H0", "H1", "H2", "H3"]
    assert all("satellite_weights" not in place for place in found["places"])


def test_each_outcome_needs_three_places_and_the_reason_names_the_few():
    """Nergui Undur's first test gave an AUC over 16 holes reaching the cut and the one that did
    not: the gate asks for three places of each outcome, and the reason counts both and names
    the smaller."""

    grid = maps.MapGrid.over(box(0, 0, 2_000, 100), 100.0, EPSG)
    scores = _scored_line(np.where(np.arange(20) < 10, 2.0, -2.0))
    lopsided = check.validate(
        scores, grid, _line_holes([True] * 7 + [False]), {"model": ("Zn",)}, cuts=["Zn"],
        draws=19,
    )  # fmt: skip
    assert all(row["auc"] is None for row in lopsided["results"])
    assert lopsided["results"][0]["reason"] == (
        "7 holes reach the cut and 1 does not (H7); the test needs at least 3 of each"
    )
    over = check.validate(
        scores, grid, _line_holes([True] * 7 + [False]), {"model": ("Zn",)}, cuts=["Zn"],
        minimum_intersection_m=10.0, draws=19,
    )  # fmt: skip
    assert over["results"][0]["reason"].startswith(
        "0 holes reach the cut over at least 10 m and 8 do not;"
    )
    three = check.validate(
        scores, grid, _line_holes([True] * 5 + [False] * 3), {"model": ("Zn",)}, cuts=["Zn"],
        draws=19,
    )  # fmt: skip
    assert all(row["auc"] is not None for row in three["results"])
    assert {row["verdict"] for row in three["results"]} <= {"above chance", "undecided"}


def test_a_model_with_no_cut_commodity_says_which_it_lacks():
    """The deposit maps of Nergui Undur ended four model pages with 'Not yet tested on drilled
    holes: .': a model none of whose commodities has a declared cut now says so, naming them."""

    grid = maps.MapGrid.over(box(0, 0, 2_000, 100), 100.0, EPSG)
    scores = _scored_line(np.zeros(20))
    found = check.validate(
        scores, grid, _line_holes([True] * 4 + [False] * 4), {"model": ("Mo", "W")},
        cuts=["Zn", "Cu"], draws=19,
    )  # fmt: skip
    assert [row["reason"] for row in found["results"]] == [
        "none of its commodities (Mo, W) has a declared cut; cuts are declared for Zn, Cu"
    ] * 2


def test_the_test_sheet_names_each_model_in_its_own_sentence():
    """Each model's sentence on the test sheet starts with its name, whether or not it was
    tested, and the models no declared cut can test share one sentence naming their commodities
    (Nergui Undur's has four, which a sentence each crowded the places off the page)."""

    from types import SimpleNamespace

    from mining_pipeline.products import deposit_map_test_sheet as sheet

    tested = {
        score: {"auc": 0.46, "permutation_p_value": 0.6, "shift_p_value": 0.59,
                "verdict": "undecided", "reaching": 3, "not_reaching": 13, "elements": ["Zn"]}
        for score in check.SCORES
    }  # fmt: skip
    sentence = sheet.model_sentence("Polymetallic vein", tested, "places")
    assert sentence.startswith("Polymetallic vein: AUC 0.46 against the other models (p 0.60")
    assert "over 3 places that reach the cut and 13 that do not" in sentence
    assert "cannot decide" in sentence
    untested = {score: {"auc": None, "reason": "why"} for score in check.SCORES}
    assert sheet.model_sentence("Greisen", untested, "places") == "Greisen is not tested: why."
    compiled = SimpleNamespace(
        model=SimpleNamespace(hypotheses={"greisen": {"label": "Greisen Sn-W"},
                                          "gold": {"label": "Intrusion-related gold"}}),
        catalogue=SimpleNamespace(models={"greisen": SimpleNamespace(commodities=("Sn", "W")),
                                          "gold": SimpleNamespace(commodities=("Au",))}),
    )  # fmt: skip
    context = {"compiled": compiled, "drilling": {"cuts": {"Cu": {}, "Pb": {}, "Zn": {}}}}
    assert sheet.uncut_sentence(context, ["greisen", "gold"]) == (
        "Not tested, since no cut is declared for any of their commodities: Greisen Sn-W, with "
        "Sn, W; Intrusion-related gold, with Au. Cuts are declared for Cu, Pb, Zn."
    )


def test_the_maps_rasters_coverage_and_drilled_test_are_written(mapped):
    import rasterio

    result, out = mapped
    summary = json.loads((out / "Deposit_Maps.json").read_text(encoding="utf-8"))
    package = out / "package"
    for name in (".pdf", ".qgz", ".gpkg", "_Facts.json", "_Index.json", "_Sources.csv"):
        assert (package / f"{STEM}{name}").is_file(), name
    assert not list(package.glob("*_JORC_Table1.csv"))
    models = {"porphyry_cu_mo", "cu_au_skarn", "polymetallic_vein"}
    for model in models:
        record = summary["rasters"][model]["against_others"]
        with rasterio.open(out / record["path"]) as dataset:
            assert dataset.crs.to_epsg() == EPSG and dataset.dtypes[0] == "float32"
            data = dataset.read(1)
        assert np.isfinite(data).any() and np.isnan(data).any()
        assert record["colour_scale"]["minimum"] == -2.0
    assert "against_others" not in summary["rasters"]["barren_lithology"]
    # The model ranked first takes each model's own colour, as every view and sheet draws it.
    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.deposit_maps import NO_EVIDENCE

    classes = summary["rasters"]["coverage"]["leading_classes"]
    leading = {code: colour for code, _label, colour in classes}
    assert leading[0] == color_ramps.DEPOSIT_BARREN_COLOUR
    drawn = {model for model in summary["rasters"] if model not in ("barren_lithology", "coverage")}
    assert {colour for code, colour in leading.items() if 0 < code < NO_EVIDENCE} == {
        color_ramps.deposit_colour(model) for model in drawn
    }
    with rasterio.open(package / "rasters" / "coverage.tif") as dataset:
        assert dataset.count == len(maps.FAMILIES)
        assert list(dataset.descriptions) == list(maps.FAMILIES)
    families = {row["family"]: row for row in summary["families"]}
    assert families["magnetics"]["cells_observed"] > 0 and families["soils"]["cells_observed"] > 0
    assert summary["grid"]["cells_with_evidence"] <= summary["grid"]["cells_scored"]
    reach = {item["population"]: item for item in summary["inputs"]["surface_reach"]}
    # The pXRF rock chips' suite elements are all held out by the laboratory gate, so only the
    # soil is read, at least within the map's window.
    assert set(reach) == {"assay/soil"} and reach["assay/soil"]["role"] == "soil"
    assert reach["assay/soil"]["radius_m"] >= 250.0
    assert (package / "tables" / "surface_reach.csv").is_file()
    cells = pd.read_parquet(out / "Deposit_Maps_Cells.parquet")
    assert "factor:soils:porphyry_cu_mo" in cells and "weight:soils" in cells
    # The three holes stand on the grid: each model is tested or says why.
    results = {(row["model"], row["score"]): row for row in summary["validation"]["results"]}
    vein = results[("polymetallic_vein", "against_others")]
    assert (vein["reaching"], vein["reaching_places"]) == (1, ["SKARN"])
    assert vein["auc"] is None and "the test needs at least 3 of each" in vein["reason"]
    porphyry = results[("porphyry_cu_mo", "against_others")]
    assert porphyry["auc"] is None and porphyry["reaching"] == 0
    assert all(row.get("reason") or row.get("auc") is not None for row in results.values())
    drilling = summary["inputs"]["drilling"]
    assert drilling["minimum_intersection_m"] == 0.0 and drilling["intervals_reaching_cut"] > 0
    # The database declared 2 m composites, and the holes are read on them.
    assert drilling["composite_m"] == 2.0 and drilling["reference_scale"] == "Vanta T"
    places = pd.read_csv(package / "tables" / "validation_places.csv")
    assert set(places.place) == {"SKARN", "GRANITE", "BLIND"}
    assert set(places["reaches:polymetallic_vein"]) == {"reaches", "does not"}
    # The holes are drawn at their collars with their straight traces in plan.
    gpkg = package / f"{STEM}.gpkg"
    collars = gpd.read_file(gpkg, layer="drilled_holes").set_index("hole_id")
    assert collars.loc["SKARN"].geometry.x == 600_700.0
    traces = gpd.read_file(gpkg, layer="drilled_hole_traces").set_index("hole_id")
    # GRANITE dips 60 degrees east over 100 m: its trace ends 50 m east of its collar.
    assert traces.loc["GRANITE"].geometry.length == pytest.approx(50.0)
    assert "satellite" not in summary["inputs"] and "satellite_reliabilities" not in summary
    levels = pd.read_csv(package / "tables" / "geochemistry_levels.csv")
    assert {"role", "population", "element", "fence_rule", "judged", "reason"} <= set(levels)
    assert result["cells_scored"] == summary["grid"]["cells_scored"]
    index = json.loads((package / f"{STEM}_Index.json").read_text(encoding="utf-8"))
    titles = {layer["title"] for layer in index["qgis_project"]["layers"]}
    assert "Families observing each cell" in titles and "Model ranked first" in titles


def test_the_drilled_test_sheet_states_its_rule_and_names_models_and_places(tmp_path, monkeypatch):
    """The documents audit of 5 December 2026 found the test sheet giving raw model ids, an
    abbreviated header, '---' for a missing interval and two headers run together, and four model
    sheets ending 'Not yet tested on drilled holes: .': the sheet now states the rule and the
    cuts, names each model as the licence does, writes no word over another, and every model
    sheet says what the test found or why it did not run; every map keys the drilled holes."""

    from matplotlib.text import Text

    from mining_pipeline.engine.workflows.deposit_maps import execute
    from mining_pipeline.products import sheet_package

    pages: dict[str, tuple[list[str], list[str], list]] = {}
    original = sheet_package.save_sheet

    def saving(figure, destination, **kwargs):
        figure.canvas.draw()
        renderer = figure.canvas.get_renderer()
        words = [text for text in figure.texts if text.get_text().strip()]
        keys = [text.get_text() for legend in figure.legends for text in legend.get_texts()]
        extents = [Text.get_window_extent(text, renderer) for text in words]
        clashes = [
            (words[a].get_text()[:30], words[b].get_text()[:30])
            for a, b in itertools.combinations(range(len(words)), 2)
            if extents[a].overlaps(extents[b])
        ]
        pages[Path(destination).name] = ([t.get_text() for t in words], keys, clashes)
        return original(figure, destination, **kwargs)

    monkeypatch.setattr(sheet_package, "save_sheet", saving)
    runs = _runs(tmp_path)
    spec = _map_specification(tmp_path, validation=VALIDATION)
    out = tmp_path / "out"
    execute(
        spec, out, assay_runs=[Path(p) for p in runs["assay_runs"]],
        pxrf_runs=[Path(p) for p in runs["pxrf_runs"]],
        magnetic_runs=[Path(p) for p in runs["magnetic_runs"]], database_run=_database(tmp_path),
    )  # fmt: skip
    summary = json.loads((out / "Deposit_Maps.json").read_text(encoding="utf-8"))
    labels = {row["model"]: row["label"] for row in summary["models"]}
    (test,) = [name for name in pages if name.endswith("_Drilled_Test.png")]
    words, _keys, clashes = pages[test]
    text = " ".join(words)
    assert clashes == []
    assert "Cuts: Zn 3000 ppm, Pb 400 ppm, Cu 1000 ppm" in text and "JORC" in text
    assert labels["polymetallic_vein"] in words and "polymetallic_vein" not in words
    assert "---" not in text and "Mineral." not in words and "mineralised" not in text
    assert "1 hole reaches the cut (SKARN) and 2 do not (BLIND, GRANITE)" in text
    assert "one of its 2 m composites of core pXRF reaches the declared cut" in text
    assert "2 m composites of core pXRF in that depth on the Vanta T scale" in text
    for name, (words, keys, _clashes) in pages.items():
        if "_Model_" in name:
            assert not any(word.endswith("drilled holes: .") for word in words), name
            assert any(word.startswith(("Drilled test", "Not tested")) for word in words), name
        if any(part in name for part in MAP_PAGES):
            assert "Drilled hole tested: collar and straight trace in plan" in keys, name


def test_the_drilled_tests_counts_are_written_with_thousands_separators():
    """Nergui Undur's test sheet read "17 holes with 1762 2 m composites", the count running
    into the composites' length; a count is written with its thousands separated (N-L12)."""

    from mining_pipeline.products.deposit_map_test_sheet import drilled_test_rules

    drilling = {
        "read": True, "run": "nu-drillholes-r1", "holes_with_intervals": 17, "intervals": 1762,
        "composite_m": 2.0, "reference_scale": "Vanta T", "intervals_reaching_cut": 1243,
        "intervals_in_intersections": 73, "cuts": {"Cu": {"ppm": 81.0}}, "depth_m": [0, 200],
    }  # fmt: skip
    validation = {"rule": "core pXRF reaches the cut", "minimum_intersection_m": 10.0}
    text = " ".join(drilled_test_rules({"validation": validation, "drilling": drilling}))
    assert "17 holes with 1,762 2 m composites" in text
    assert "1,243 of them reach a cut, 73 of them in runs of at least 10 m" in text


def test_the_maps_are_drawn_as_images_and_the_cells_stay_the_values(mapped):
    """Nothing contours the maps: the GeoPackage holds no contour or area layer, only the
    licence and the holes tested; the facts and the Methods say the sheets draw images between
    the cell centres without contours; the rasters hold the run's cells, and the ground each
    model ranks first is counted in them."""

    import rasterio

    from mining_pipeline.products.deposit_maps import NO_EVIDENCE, OUTSIDE

    _result, out = mapped
    package = out / "package"
    gpkg = package / f"{STEM}.gpkg"
    summary = json.loads((out / "Deposit_Maps.json").read_text(encoding="utf-8"))
    tables = set(gpd.list_layers(gpkg).name)
    assert {"licence", "drilled_holes", "drilled_hole_traces"} <= tables
    assert not [table for table in tables if "contour" in table or "region" in table]
    index = json.loads((package / f"{STEM}_Index.json").read_text(encoding="utf-8"))
    titles = {layer["title"] for layer in index["qgis_project"]["layers"]}
    assert not [title for title in titles if "contour" in title.lower()]
    assert "Licence boundary" in titles
    facts = summary["between_centres"]
    assert set(facts) == {"rule", "note"}
    assert "Drawn between cell centres" in facts["note"] and "without contours" in facts["note"]
    # The rasters keep the cells, exactly as the run scored them.
    deposit = [m for m in summary["rasters"] if m not in ("coverage", "barren_lithology")]
    cells = pd.read_parquet(out / "Deposit_Maps_Cells.parquet")
    with rasterio.open(out / summary["rasters"][deposit[0]]["against_others"]["path"]) as source:
        rows, columns = rasterio.transform.rowcol(source.transform, cells.easting, cells.northing)
        drawn = source.read(1)[np.asarray(rows), np.asarray(columns)]
    assert drawn == pytest.approx(cells[f"against_others:{deposit[0]}"].to_numpy(), nan_ok=True)
    with rasterio.open(package / "rasters" / "leading_model.tif") as source:
        leading = source.read(1)
    ranked = sum(row["cells_ranked_first"] for row in summary["models"])
    assert ranked == int(((leading != NO_EVIDENCE) & (leading != OUTSIDE)).sum()) > 0
    cell = summary["grid"]["cell_m"]
    for row in summary["models"]:
        assert row["area_ranked_first_ha"] == pytest.approx(
            row["cells_ranked_first"] * cell**2 / 1e4
        )


def test_the_maps_beside_barren_ground_are_columns_rasters_and_pages(mapped):
    """The deposit models together against barren ground, the deposit model ranked first with
    barren ground left out and how far it stands above the second are columns of the cells
    table after every column written before them, rasters holding the same cells, and three
    pages after the coverage; the run records which of its bound catalogue's models it did not
    score."""

    import rasterio

    from mining_pipeline.products.deposit_maps import NO_EVIDENCE

    result, out = mapped
    summary = json.loads((out / "Deposit_Maps.json").read_text(encoding="utf-8"))
    cells = pd.read_parquet(out / "Deposit_Maps_Cells.parquet")
    added = [
        "deposit_models_against_barren", "leading_deposit_model", "second_deposit_model",
        "leading_over_second",
    ]  # fmt: skip
    assert list(cells.columns[-4:]) == added
    together = cells["deposit_models_against_barren"].to_numpy()
    assert np.array_equal(together, -cells["against_others:barren_lithology"], equal_nan=True)
    records = summary["deposit_models_together"]
    with rasterio.open(out / records["deposit_models_against_barren"]["path"]) as source:
        rows, columns = rasterio.transform.rowcol(source.transform, cells.easting, cells.northing)
        rows, columns = np.asarray(rows), np.asarray(columns)
        assert source.read(1)[rows, columns] == pytest.approx(together, nan_ok=True)
    with rasterio.open(out / records["leading_over_second"]["path"]) as source:
        drawn = source.read(1)[rows, columns]
    assert drawn == pytest.approx(cells["leading_over_second"].to_numpy(), nan_ok=True)
    with rasterio.open(out / records["leading_deposit_model"]["path"]) as source:
        codes = source.read(1)[rows, columns]
    named = [result["models"][code - 1] if code != NO_EVIDENCE else None for code in codes]
    assert named == list(cells["leading_deposit_model"])
    assert "barren_lithology" not in set(cells["leading_deposit_model"])
    assert records["cells_faint"] <= sum(records["cells_ranked_first"].values())
    assert records["weak_below"] == 3.0
    pages = [page.removeprefix(f"{STEM}_") for page in summary["pages"]]
    assert pages[:5] == [
        "01_Summary.png", "02_Coverage.png", *(f"{3 + n:02d}_{name}.png"
                                              for n, name in enumerate(BESIDE_BARREN)),
    ]  # fmt: skip
    # The models the run scored are its result's; those it did not, its bound catalogue's rest.
    catalogue = json.loads(Path(summary["catalogue"]["path"]).read_text(encoding="utf-8"))
    unscored = [key for key in catalogue["models"] if key not in result["models"]]
    assert [row["model"] for row in summary["models_not_scored"]] == unscored
    assert {row["status"] for row in summary["models_not_scored"]} == {
        "not scored for this licence"
    }
    index = json.loads((out / "package" / f"{STEM}_Index.json").read_text(encoding="utf-8"))
    titles = {layer["title"] for layer in index["qgis_project"]["layers"]}
    assert "Deposit model ranked first, barren ground left out" in titles


def test_the_leading_deposit_map_keys_its_models_and_draws_weak_ground_faint(tmp_path, monkeypatch):
    """The map of the deposit model ranked first with barren ground left out colours each point
    as the summary does among the deposit models, faint where the evidence for the deposit
    models together against barren ground is weak: two images that never colour one point, the
    key naming the models they draw and the faint ground, and the notes saying it names the
    relatively most plausible model, not that the ground is mineralised."""

    from mining_pipeline.engine.workflows.deposit_maps import execute
    from mining_pipeline.products import map_sheets, sheet_package
    from mining_pipeline.products.deposit_maps import MAP_OPACITY, WEAK_OPACITY

    seen: dict[str, Any] = {}
    original = sheet_package.save_sheet

    def saving(figure, destination, **kwargs):
        if Path(destination).name.endswith("_Leading_Deposit_Model.png"):
            (axes,) = [item for item in figure.axes if item.get_aspect() == 1.0]
            images = [(image.get_alpha(), np.asarray(image.get_array())) for image in axes.images]
            keys = [
                (text.get_text(), handle)
                for legend in figure.legends
                for text, handle in zip(legend.get_texts(), legend.legend_handles, strict=True)
            ]
            seen.update(images=images, keys=keys, text=" ".join(t.get_text() for t in figure.texts))
        return original(figure, destination, **kwargs)

    monkeypatch.setattr(sheet_package, "save_sheet", saving)
    runs = _runs(tmp_path)
    execute(
        _map_specification(tmp_path), tmp_path / "out",
        mineral_systems_run=Path(runs["mineral_systems_run"]),
        assay_runs=[Path(p) for p in runs["assay_runs"]],
        pxrf_runs=[Path(p) for p in runs["pxrf_runs"]],
        magnetic_runs=[Path(p) for p in runs["magnetic_runs"]],
    )  # fmt: skip
    (strong, strong_image), (faint, faint_image) = seen["images"][-2:]
    assert (strong, faint) == (MAP_OPACITY, WEAK_OPACITY)
    assert not ((strong_image[..., 3] > 0) & (faint_image[..., 3] > 0)).any()

    def colours(image) -> set[tuple[int, ...]]:
        return {tuple(int(part) for part in pixel[:3]) for pixel in image[image[..., 3] > 0]}

    drawn = colours(strong_image) | colours(faint_image)
    outlines = (map_sheets.LICENCE_KEY, map_sheets.AREAS_KEY)
    keyed = {
        tuple(round(255 * part) for part in handle.get_facecolor()[:3])
        for text, handle in seen["keys"]
        if text not in outlines and not text.startswith(("Faint", "Drilled"))
    }
    assert drawn and keyed == drawn
    assert [text for text, _ in seen["keys"] if text.startswith("Faint")]
    summary = json.loads((tmp_path / "out" / "Deposit_Maps.json").read_text(encoding="utf-8"))
    together = summary["deposit_models_together"]
    assert f"Faint: {together['cells_faint']:,} of" in seen["text"]
    assert "not that the ground is mineralised" in " ".join(seen["text"].split())


def test_the_licence_project_files_the_maps_under_targeting(mapped):
    from mining_pipeline.products import licence_project

    _result, out = mapped
    package = licence_project.read_package(out / "package")
    assert (package.kind, package.category) == ("deposit maps", "Targeting")


def test_the_satellite_is_read_and_set_aside_and_the_maps_say_so(tmp_path):
    from mining_pipeline.engine.workflows.deposit_maps import execute

    runs = _runs(tmp_path)
    spec = _map_specification(tmp_path)
    result = execute(
        spec, tmp_path / "out", mineral_systems_run=Path(runs["mineral_systems_run"]),
        assay_runs=[Path(p) for p in runs["assay_runs"]],
        pxrf_runs=[Path(p) for p in runs["pxrf_runs"]],
    )  # fmt: skip
    summary = json.loads((tmp_path / "out" / "Deposit_Maps.json").read_text(encoding="utf-8"))
    (satellite,) = [row for row in summary["families"] if row["family"] == "satellite"]
    assert satellite["cells_observed"] == 0 and satellite["cells_set_aside"] > 0
    assert result["validation_reason"] == "no drilling database was given for this licence"


def test_every_map_takes_its_whole_panel(tmp_path, monkeypatch):
    from mining_pipeline.engine.workflows.deposit_maps import execute
    from tests.helpers.sheets import a4_landscape, record

    panels = record(monkeypatch)
    runs = _runs(tmp_path)
    spec = _map_specification(tmp_path)
    execute(
        spec, tmp_path / "out", mineral_systems_run=Path(runs["mineral_systems_run"]),
        assay_runs=[Path(p) for p in runs["assay_runs"]],
        pxrf_runs=[Path(p) for p in runs["pxrf_runs"]],
    )  # fmt: skip
    maps = [panel for panel in panels if panel.equal]
    assert maps and not [(panel.sheet, panel.title) for panel in maps if panel.shrunk]
    assert len({tuple(round(value, 2) for value in panel.drawn) for panel in maps}) == 1
    # Every map stands where the shared map page puts it, as the other packages' maps do.
    from mining_pipeline.products import sheet_package

    width, height = maps[0].page
    left, bottom, across, up = sheet_package.MAP_RECT
    assert maps[0].slot == pytest.approx(
        (left * width, bottom * height, across * width, up * height)
    )
    (pdf,) = (tmp_path / "out" / "package").glob("*.pdf")
    assert a4_landscape(pdf)


def test_a_deposit_map_writes_its_bar_notes_and_area_names_apart(tmp_path, monkeypatch):
    """Nudengiin Khar's model sheets wrote the colour bar's two-line title over the first lines
    of the notes beside it, and every area's name across its own outline (documents audit, 5
    December 2026): on every page the bar's title and values stand clear of the notes, and each
    area's name keeps off every outline, contour line and symbol drawn."""

    from matplotlib.text import Text
    from shapely.geometry import box

    from mining_pipeline.engine.workflows.deposit_maps import execute
    from mining_pipeline.products import sheet_labels, sheet_package

    names = {"Slab", "Soils", "Porphyry"}
    pages: dict[str, tuple[list, list, int]] = {}
    original = sheet_package.save_sheet

    def saving(figure, destination, **kwargs):
        figure.canvas.draw()
        renderer = figure.canvas.get_renderer()
        notes = [text for text in figure.texts if text.get_text()]
        clashes, crossing, named = [], [], 0
        for axes in figure.axes:
            if axes.get_title(loc="left").startswith("log10 support ratio"):
                own = [child for child in axes.get_children() if isinstance(child, Text)]
                for word in [*own, *axes.yaxis.get_ticklabels()]:
                    if not word.get_text():
                        continue
                    extent = word.get_window_extent(renderer)
                    clashes += [
                        (word.get_text(), note.get_text()[:30])
                        for note in notes
                        if extent.overlaps(note.get_window_extent(renderer))
                    ]
            marks = sheet_labels.drawn_marks(axes)
            for text in axes.texts:
                if text.get_text() not in names:
                    continue
                named += 1
                extent = Text.get_window_extent(text, renderer)
                shape = box(extent.x0, extent.y0, extent.x1, extent.y1)
                crossing += [text.get_text() for mark in marks if shape.intersects(mark)]
        pages[Path(destination).name] = (clashes, crossing, named)
        return original(figure, destination, **kwargs)

    monkeypatch.setattr(sheet_package, "save_sheet", saving)
    runs = _runs(tmp_path)
    spec = _map_specification(tmp_path)
    execute(
        spec, tmp_path / "out", mineral_systems_run=Path(runs["mineral_systems_run"]),
        assay_runs=[Path(p) for p in runs["assay_runs"]],
        pxrf_runs=[Path(p) for p in runs["pxrf_runs"]],
    )  # fmt: skip
    models = [name for name in pages if "_Model_" in name]
    assert models and all(pages[name][2] == len(names) for name in models)
    assert {name: page[:2] for name, page in pages.items() if page[0] or page[1]} == {}


def test_the_summary_maps_key_lists_only_the_models_it_colours(tmp_path, monkeypatch):
    """Buduunkhad's summary map keyed all twelve deposit models of the catalogue where three
    colours were drawn (documents audit of 5 December 2026). The key lists the models whose
    colour the map draws, and no other, beside the licence; so does the coverage's key."""

    from mining_pipeline.engine.workflows.deposit_maps import execute
    from mining_pipeline.products import map_sheets, sheet_package

    def rgb(colour) -> tuple[int, ...]:
        return tuple(round(255 * part) for part in colour[:3])

    keyed: dict[str, tuple[set, set]] = {}
    original = sheet_package.save_sheet

    def saving(figure, destination, **kwargs):
        name = Path(destination).name
        if name.endswith(("_Summary.png", "_Coverage.png")):
            handles = [
                (text.get_text(), handle)
                for legend in figure.legends
                for text, handle in zip(legend.get_texts(), legend.legend_handles, strict=True)
                if text.get_text() not in (map_sheets.LICENCE_KEY, map_sheets.AREAS_KEY)
            ]
            (axes,) = [item for item in figure.axes if item.get_aspect() == 1.0]
            image = np.asarray(axes.images[-1].get_array())
            drawn = {tuple(int(part) for part in pixel[:3]) for pixel in image[image[..., 3] > 0]}
            keyed[name] = ({rgb(handle.get_facecolor()) for _, handle in handles}, drawn)
        return original(figure, destination, **kwargs)

    monkeypatch.setattr(sheet_package, "save_sheet", saving)
    runs = _runs(tmp_path)
    execute(
        _map_specification(tmp_path), tmp_path / "out",
        mineral_systems_run=Path(runs["mineral_systems_run"]),
        assay_runs=[Path(p) for p in runs["assay_runs"]],
        pxrf_runs=[Path(p) for p in runs["pxrf_runs"]],
    )  # fmt: skip
    summary = json.loads((tmp_path / "out" / "Deposit_Maps.json").read_text(encoding="utf-8"))
    assert len(keyed) == 2
    for name, (key, drawn) in keyed.items():
        assert drawn and key == drawn, name
    (summary_page,) = [name for name in keyed if name.endswith("_Summary.png")]
    assert len(keyed[summary_page][0]) < len(summary["models"])


def test_every_map_is_drawn_as_an_image_without_contours(tmp_path, monkeypatch):
    """The deposit maps are images on the sheets, contoured nowhere: each model's map, the
    model ranked first and the coverage are each one image drawn between the cell centres, with
    no contour line, filled area, contour label or contour key; a missing value prints as every
    sheet prints it."""

    from matplotlib.collections import LineCollection
    from matplotlib.patches import PathPatch

    from mining_pipeline.engine.workflows.deposit_maps import execute
    from mining_pipeline.products import deposit_map_test_sheet as test_sheet
    from mining_pipeline.products import deposit_maps as product
    from mining_pipeline.products import map_sheets, sheet_package

    seen: dict[str, tuple[list[str], int, int, int]] = {}
    original = sheet_package.save_sheet

    def saving(figure, destination, **kwargs):
        keys = [text.get_text() for legend in figure.legends for text in legend.get_texts()]
        keys += [legend.get_title().get_text() for legend in figure.legends]
        (axes,) = [item for item in figure.axes if item.get_aspect() == 1.0] or [None]
        if axes is not None:
            lines = sum(isinstance(item, LineCollection) for item in axes.collections)
            areas = sum(isinstance(item, PathPatch) for item in axes.patches)
            seen[Path(destination).name] = (keys, len(axes.images), lines, areas)
        return original(figure, destination, **kwargs)

    monkeypatch.setattr(sheet_package, "save_sheet", saving)
    runs = _runs(tmp_path)
    execute(
        _map_specification(tmp_path), tmp_path / "out",
        mineral_systems_run=Path(runs["mineral_systems_run"]),
        assay_runs=[Path(p) for p in runs["assay_runs"]],
        pxrf_runs=[Path(p) for p in runs["pxrf_runs"]],
    )  # fmt: skip
    maps = {
        name: page for name, page in seen.items()
        if any(part in name for part in MAP_PAGES)
    }  # fmt: skip
    assert len(maps) > 5
    for name, (keys, images, lines, areas) in maps.items():
        assert images >= 1 and lines == 0 and areas == 0, name
        assert not [key for key in keys if key.startswith(("Factor", "Relative weight", "Edge",
                                                            "Lines"))], name  # fmt: skip
        assert map_sheets.LICENCE_KEY in keys, name
    assert test_sheet.p_text(None) == map_sheets.MISSING
    assert not hasattr(product, "EMPTY")


def test_the_map_sheets_write_no_keys_or_change_record(tmp_path, monkeypatch):
    """The deposit-map sheets printed the catalogue's dated change record with its setting keys
    ("evidence.intrusion_proximity.given", "priors.barren.from_map"), "the owner's decision of 2
    December 2026", evidence kinds and mineral systems by their keys ("host_rock",
    "quartz_veins") and code names ("deposit_evidence.assemble") (documents audit, 5 December
    2026). Every word on the summary, coverage and model sheets is the reader's: the catalogue
    by its version, the kinds and systems by name."""

    import re

    from mining_pipeline.core.interpretation.deposit_models import load_licence
    from mining_pipeline.engine.workflows.deposit_maps import execute
    from mining_pipeline.products import sheet_package

    words: dict[str, str] = {}
    original = sheet_package.save_sheet

    def saving(figure, destination, **kwargs):
        found = [text.get_text() for text in figure.texts]
        found += [text.get_text() for legend in figure.legends for text in legend.get_texts()]
        for axes in figure.axes:
            found += [text.get_text() for text in axes.texts]
        words[Path(destination).name] = " ".join(" ".join(found).split())
        return original(figure, destination, **kwargs)

    monkeypatch.setattr(sheet_package, "save_sheet", saving)
    runs = _runs(tmp_path)
    spec = _map_specification(tmp_path)
    execute(
        spec, tmp_path / "out", mineral_systems_run=Path(runs["mineral_systems_run"]),
        assay_runs=[Path(p) for p in runs["assay_runs"]],
        pxrf_runs=[Path(p) for p in runs["pxrf_runs"]],
    )  # fmt: skip
    compiled = load_licence(tmp_path / "test_deposit_priors.json")
    pages = {
        name: text.split("Surface populations, read within:")[0]
        for name, text in words.items()
        if any(part in name for part in MAP_PAGES)
    }
    assert len(pages) > 5
    keys = {name: re.findall(r"\b[a-z]+_[a-z_]+\b|\b[a-z_]+\.[a-z_]+\b", text)
            for name, text in pages.items()}  # fmt: skip
    assert {name: found for name, found in keys.items() if found} == {}
    joined = " ".join(pages.values())
    assert "owner's decision" not in joined
    assert compiled.catalogue.status[:60] not in joined
    assert f"catalogue version {compiled.catalogue.version}" in joined
    assert "host rock, intrusion proximity" in joined
    linked = {system for item in compiled.model.hypotheses.values()
              for system in item["mineral_systems"]}  # fmt: skip
    assert linked and all(compiled.system_label(system) in joined for system in linked)
    # The Methods name the catalogue's models the licence does not score, and say only that.
    methods = "".join(text for name, text in words.items() if "_Methods" in name).replace(" ", "")
    unscored = [model.label for key, model in compiled.catalogue.models.items()
                if key not in compiled.model.keys]  # fmt: skip
    assert unscored and "modelsnotscoredforthislicence" in methods
    assert all(label.replace(" ", "") in methods for label in unscored)


def test_the_operation_binds_its_runs_and_specification(project, tmp_path):
    from mining_pipeline.engine.phase_registry import operation_spec
    from mining_pipeline.engine.run_context import RunContext
    from mining_pipeline.engine.workflows.deposit_maps import DepositMapsSpec
    from mining_pipeline.engine.workflows.operations import resolve_operation

    assert operation_spec("interpretation.deposit-maps").native_keys == set(
        DepositMapsSpec.model_fields
    )
    cfg, register, work = project
    runs = _runs(tmp_path)
    spec = _map_specification(tmp_path)
    invocation = work / "operation.json"
    invocation.write_text(
        json.dumps(
            {
                "source_spec": str(spec),
                "inputs": {key: runs[key] for key in ("assay_runs", "pxrf_runs")},
            }
        ),
        encoding="utf-8",
    )
    operation = resolve_operation("interpretation.deposit-maps", invocation)
    operation.bind_context(cfg, register)
    bound = {Path(item.path).resolve() for item in operation.input_candidates() if item.path}
    assert (tmp_path / "licence.gpkg").resolve() in bound
    assert (tmp_path / "test_deposit_priors.json").resolve() in bound
    ctx = RunContext(cfg, register, run_id="operation-test")
    operation.run(ctx)
    assert all(item.decision is Decision.PASS for item in operation.qaqc(ctx).items)


def test_the_standard_sets_the_grid_and_a_licence_changes_it_only_with_a_reason(tmp_path):
    from mining_pipeline.core.processing_standard import read_specification
    from mining_pipeline.engine.workflows.deposit_maps import OPERATION_ID, DepositMapsSpec

    path = _map_specification(tmp_path)
    native = json.loads(path.read_text(encoding="utf-8"))
    laid = DepositMapsSpec.model_validate(read_specification(path, OPERATION_ID))
    assert (laid.grid.window_radius_m, laid.grid.depth_from_m) == (250.0, 0.0)
    del native["standard_exceptions"]
    path.write_text(json.dumps(native, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="grid.cell_m"):
        read_specification(path, OPERATION_ID)
    native["grid"] = {"cell_m": 50.0, "window_radius_m": 250.0}
    path.write_text(json.dumps(native, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="restates"):
        read_specification(path, OPERATION_ID)


def test_the_surface_populations_are_named_by_their_runs_records_not_their_keys():
    """Nudengiin Khar's deposit maps listed "assay/soil_2025 (soil, 798 stations, spacing
    300 m) 336 m" (the documents re-audit of 5 December 2026, N-L13): each population is named
    as its run's records name it, a pXRF population named by its area alone with its medium and
    method added."""

    from mining_pipeline.products.deposit_maps import _reach_lines
    from mining_pipeline.products.geochemistry_sheets import reader_name

    reach = [
        {"population": "assay/soil_2025", "role": "soil", "stations": 798,
         "neighbour_spacing_m": 300.0, "radius_m": 336.0},
        {"population": "pxrf/urtiin_gol", "role": "soil", "stations": 402,
         "neighbour_spacing_m": 51.17, "radius_m": 250.0},
    ]  # fmt: skip
    populations = [
        {"population": "assay/soil_2025", "role": "soil",
         "name": "2025 contractor soil (SGS IC40A, IC40M and FAE303)",
         "method": "laboratory (FAE303, IC40A, IC40M)"},
        {"population": "pxrf/urtiin_gol", "role": "soil", "name": "Urtiin Gol",
         "method": "pXRF (Vanta)"},
    ]  # fmt: skip
    (line,) = _reach_lines(reach, populations)
    assert line == (
        "Surface populations, read within: 2025 contractor soil (SGS IC40A, IC40M and FAE303), "
        "798 soil stations 300 m apart: 336 m; Urtiin Gol soil, pXRF, 402 soil stations 51.17 m "
        "apart: 250 m."
    )
    assert "assay/" not in line and "pxrf/" not in line
    # The coverage sheet lists only the populations read beyond the window.
    (short,) = _reach_lines(reach, populations, window=250.0)
    assert short == (
        "Read beyond the 250 m window, where the stations stand too far apart for the window to "
        "hold the catalogue's minimum: 2025 contractor soil (SGS IC40A, IC40M and FAE303), 798 "
        "soil stations 300 m apart: 336 m. The other surface populations are read within the "
        "window (the Methods sheet lists each)."
    )
    assert _reach_lines(reach[1:], populations, window=250.0) == [
        "Every surface population is read within the 250 m window."
    ]
    assert reader_name("Soil (Olympus Vanta, Geochem 3-beam)", "pXRF (Vanta)") == (
        "Soil (Olympus Vanta, Geochem 3-beam), pXRF"
    )
    assert reader_name("Sant (Bruker GeoMining)", "pXRF (Bruker)") == (
        "Sant (Bruker GeoMining) soil, pXRF"
    )
    assert reader_name("Urtiin Gol soil (SGS IC40A)", "laboratory (IC40A)") == (
        "Urtiin Gol soil (SGS IC40A)"
    )
    assert reader_name("Urtiin Gol", "laboratory (IC40A)") == "Urtiin Gol soil, laboratory"
