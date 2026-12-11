"""One rule outlines the target and undecided volumes (``target_model.volume_labels``): the
calculation's tables, the survey design, the run's stored numbers and the packages' readers of a
sealed run all give the same cells under the same names."""

from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.drilling.survey_design import undecided_cells
from mining_pipeline.core.drilling.target_volumes import region_ranks, run_volumes
from mining_pipeline.core.interpretation.target_model import (
    VOLUME_ARRAYS,
    model_volume_labels,
    persistence_rule,
    stored_volume_labels,
    target_regions,
    undecided_regions,
    volume_labels,
)
from tests.test_realisation_planning import GRID, _block, _model

BAR, MINIMUM = 0.3, 8
SPEC = {"targets": {"persistence_threshold": BAR, "minimum_cells": MINIMUM}}


def _ground():
    """A model whose persistence holds, at 512 realisations against a bar of 0.3: a decided
    group of 64 cells and a smaller decided one of 27; an undecided group of 64 cells at 0.32;
    an undecided group joined to the large decided one, which therefore makes no undecided
    volume; and an undecided group of 4 cells, below the minimum."""

    persistence = np.zeros(GRID.count)
    clear = _block(700, 800, 700, 800, 200, 300).ravel()
    small = _block(100, 175, 100, 175, 200, 275).ravel()
    near = _block(400, 500, 400, 500, 200, 300).ravel()
    joined = _block(800, 900, 700, 800, 200, 300).ravel()
    tiny = _block(200, 250, 600, 650, 200, 225).ravel()
    persistence[near] = persistence[joined] = persistence[tiny] = 0.32
    persistence[clear] = persistence[small] = 0.6
    model = replace(_model(), persistence=persistence, target=np.zeros((512, GRID.count), bool))
    return model, {"clear": clear, "small": small, "near": near, "joined": joined, "tiny": tiny}


def test_the_tables_outline_and_name_the_volumes_by_the_shared_rule():
    rule = persistence_rule()
    model, groups = _ground()
    target, undecided = model_volume_labels(
        model, persistence_threshold=BAR, minimum_cells=MINIMUM, rule=rule
    )
    regions, table = target_regions(
        model, persistence_threshold=BAR, minimum_cells=MINIMUM, rule=rule
    )
    # Largest first: the 64 decided cells are TV01 and the 27 are TV02.
    assert list(table.region_id) == ["TV01", "TV02"] and list(table.cells) == [64, 27]
    assert set(np.flatnonzero(target == 1)) == set(np.flatnonzero(groups["clear"]))
    assert set(np.flatnonzero(target == 2)) == set(np.flatnonzero(groups["small"]))
    for rank, region in enumerate(regions, start=1):
        assert np.array_equal(region["cells"], np.flatnonzero(target == rank))
    # The undecided group joined to TV01 and the one below the minimum make no undecided volume.
    found = undecided_regions(model, persistence_threshold=BAR, minimum_cells=MINIMUM, rule=rule)
    assert list(found.region_id) == ["UV01"] and list(found.cells) == [64]
    assert set(np.flatnonzero(undecided == 1)) == set(np.flatnonzero(groups["near"]))
    assert not undecided[groups["joined"] | groups["tiny"]].any()
    # The survey design searches the same undecided volumes under the same names.
    searched = undecided_cells(model, bar=BAR, minimum_cells=MINIMUM, rule=rule)
    assert [u["region_id"] for u in searched] == list(found.region_id)
    for rank, volume in enumerate(searched, start=1):
        assert np.array_equal(volume["cells"], np.flatnonzero(undecided == rank))


def test_without_an_interval_the_persistence_is_both_ends_and_nothing_is_undecided():
    model, groups = _ground()
    target, undecided = model_volume_labels(
        model, persistence_threshold=BAR, minimum_cells=MINIMUM, rule=None
    )
    # Every group at or above the bar is a target volume: 64 + 64 joined, 64 near, 27 small.
    _, table = target_regions(model, persistence_threshold=BAR, minimum_cells=MINIMUM)
    assert list(table.cells) == [128, 64, 27]
    assert np.bincount(target).tolist()[1:] == [128, 64, 27]
    assert not undecided.any()


def test_a_uniform_grid_makes_one_volume_or_none():
    shape = GRID.shape
    everywhere = np.ones(GRID.count)
    target, undecided = volume_labels(
        everywhere, everywhere, shape, persistence_threshold=BAR, minimum_cells=MINIMUM
    )
    assert set(np.unique(target)) == {1} and not undecided.any()
    nowhere = np.zeros(GRID.count)
    target, undecided = volume_labels(
        nowhere, nowhere, shape, persistence_threshold=BAR, minimum_cells=MINIMUM
    )
    assert not target.any() and not undecided.any()


def _run_model(tmp_path):
    """A drill calculation's targets stage on the satellite-source test's holes, and its
    ``Target_Model.npz`` as written."""

    from mining_pipeline.engine.workflows import drill_targeting
    from tests.test_satellite_source import (
        DRILLED,
        SATELLITE,
        SOURCES,
        _anomalous_above,
        _context,
        _evidence,
        _shared,
    )

    evidence = _evidence(DRILLED)
    sources = {**SOURCES, "satellite": SATELLITE}
    shared = _shared(evidence, sources, satellite=_anomalous_above(410.0))
    ctx = _context(tmp_path, sources)
    built = drill_targeting.target_model(ctx, evidence, shared, rng=np.random.default_rng(5))
    return ctx, built, ctx.output / "05_targets"


def test_a_run_stores_the_volumes_it_outlined_and_its_readers_read_them(tmp_path):
    ctx, built, folder = _run_model(tmp_path)
    spec = ctx.spec
    with np.load(folder / "Target_Model.npz") as saved:
        arrays = {name: saved[name] for name in saved.files}
    assert set(VOLUME_ARRAYS) <= set(arrays)
    target, undecided = arrays[VOLUME_ARRAYS[0]], arrays[VOLUME_ARRAYS[1]]
    assert built["regions"], "the fixture outlines a target volume"
    for rank, region in enumerate(built["regions"], start=1):
        assert np.array_equal(region["cells"], np.flatnonzero(target == rank))
    table = pd.read_csv(folder / "Target_Regions.csv")
    assert np.bincount(target).tolist()[1:] == table.cells.tolist()
    assert int(undecided.max()) == len(pd.read_csv(folder / "Undecided_Regions.csv"))

    # A sealed run written before the numbers were stored is outlined again by the same rule
    # from the interval it stored, and gives the same volumes here.
    class Sealed(dict):
        @property
        def files(self):
            return list(self)

    sealed = Sealed({k: v for k, v in arrays.items() if k not in VOLUME_ARRAYS})
    bar = spec["targets"]["persistence_threshold"]
    minimum = spec["targets"]["minimum_cells"]
    rebuilt = stored_volume_labels(sealed, persistence_threshold=bar, minimum_cells=minimum)
    assert np.array_equal(rebuilt[0], target)
    assert rebuilt[1] is not None and np.array_equal(rebuilt[1], undecided)
    assert np.array_equal(region_ranks(spec, sealed, table), target)
    # One written before the interval drew its volumes on the persistence and outlined no
    # undecided volume.
    older = Sealed(
        {k: v for k, v in sealed.items() if k not in ("persistence_lower", "persistence_upper")}
    )
    assert run_volumes(spec, older)[1] is None

    # Where a run stored its numbers, they are read as stored and never outlined again.
    moved = Sealed({**arrays, VOLUME_ARRAYS[0]: np.roll(target, 1)})
    assert np.array_equal(run_volumes(spec, moved)[0], np.roll(target, 1))
    # A volume whose cells differ in number from the run's table is refused.
    wrong = table.assign(cells=table.cells + 1)
    with pytest.raises(ValueError, match="TV01: .* cells read, .* in Target_Regions.csv"):
        region_ranks(spec, Sealed(arrays), wrong)
