"""Satellite mineral-system evidence is one more tested source of the drill calculation."""

from __future__ import annotations

import dataclasses
import json

import numpy as np
import pytest
from pydantic import ValidationError
from pyproj import CRS
from rasterio.transform import from_origin

from mining_pipeline.core.interpretation import evidence_sources
from mining_pipeline.core.interpretation.target_model import SourceModel
from mining_pipeline.core.interpretation.target_sources import (
    depth_below_ground,
    satellite_source,
)
from mining_pipeline.core.interpretation.volume_stack import BeliefLayer, VoxelGrid
from mining_pipeline.core.remote_sensing.assemblage_support import (
    SatelliteSource,
    assemblage_columns,
)
from mining_pipeline.core.spatial.raster_writers import write_index_raster
from mining_pipeline.engine.workflows import drill_holdout, drill_targeting
from tests.test_grade_model import GRID, GROUND, _evidence, _terrain

EPSG = 32649
# A mineral-systems grid of 10 x 10 cells of 30 m whose south-west corner is (X0, Y0).
X0, Y0, CELL, SIZE = 600000.0, 5402700.0, 30.0, 10
GROUPS = ["sericite", "kaolinite", "ferric_oxide"]
COLUMNS = VoxelGrid(origin=(X0, Y0, 0.0), cell=CELL, shape=(SIZE, SIZE, 4))


def _mineral_systems(folder, anomalous, *, unobserved=(), independent=None):
    """A mineral-systems run's folder: ``anomalous`` maps each group to its anomalous cells as
    (row, column) with rows north to south; every group is observed except at ``unobserved``.
    ``independent`` maps a cell to the independent count the system raster holds there, where
    groups anomalous in one acquisition's feature count once."""

    profile = {
        "crs": CRS.from_epsg(EPSG),
        "transform": from_origin(X0, Y0 + SIZE * CELL, CELL, CELL),
    }
    seen = np.ones((SIZE, SIZE), bool)
    for cell in unobserved:
        seen[cell] = False
    count = np.zeros((SIZE, SIZE), np.uint8)
    for group in GROUPS:
        flags = np.zeros((SIZE, SIZE), np.uint8)
        for cell in anomalous.get(group, ()):
            flags[cell] = 1
        count += flags
        write_index_raster(
            np.where(seen, flags, 255).astype(np.uint8), profile, folder / "groups" / f"{group}.tif"
        )
    for cell, value in (independent or {}).items():
        count[cell] = value
    write_index_raster(
        np.where(seen, count, 255).astype(np.uint8), profile, folder / "systems" / "porphyry.tif"
    )
    record = {
        "percentile": 95.0,
        "grid": {"resolution_m": CELL},
        "systems": {"porphyry": {"groups": GROUPS, "minimum_groups": 2}},
        "groups": {group: {"observed_fraction": float(seen.mean())} for group in GROUPS},
        "qualification": "relative to the area",
    }
    (folder / "Mineral_Systems.json").write_text(json.dumps(record), encoding="utf-8")
    return folder


def _block(folder, **changes):
    return SatelliteSource.model_validate(
        {
            "folder": str(folder),
            "system": "porphyry",
            "decay_lengths_m": [0.0],
            "reliability": 0.2,
            "fit_prior_count": 5,
            "basis": "test",
            **changes,
        }
    )


# Sericite and kaolinite together at row 1, column 2 (grid column 2, 8); ferric oxide alone at
# row 6, column 7 (grid column 7, 3); nothing observed at row 9, column 0 (grid column 0, 0).
ANOMALOUS = {"sericite": [(1, 2)], "kaolinite": [(1, 2)], "ferric_oxide": [(6, 7)]}


def test_a_column_takes_the_share_of_its_assemblage_anomalous_and_none_where_unobserved(tmp_path):
    folder = _mineral_systems(tmp_path / "ms", ANOMALOUS, unobserved=[(9, 0)])
    support, record = assemblage_columns(_block(folder), folder, COLUMNS, epsg=EPSG)
    assert support.shape == (SIZE, SIZE)
    assert support[2, 8] == pytest.approx(2 / 3)
    assert support[7, 3] == pytest.approx(1 / 3)
    assert np.isnan(support[0, 0])
    assert support[5, 5] == 0.0
    assert record["groups"] == GROUPS
    assert record["columns_observed"] == SIZE * SIZE - 1
    assert record["columns_with_support"] == 2
    # A declared minimum leaves a lone group out.
    support, _ = assemblage_columns(_block(folder, minimum_groups=2), folder, COLUMNS, epsg=EPSG)
    assert support[2, 8] == pytest.approx(2 / 3) and support[7, 3] == 0.0
    # A column outside the analysis extent is not read.
    active = np.ones(COLUMNS.shape, bool)
    active[2, 8, :] = False
    support, _ = assemblage_columns(_block(folder), folder, COLUMNS, epsg=EPSG, active=active)
    assert np.isnan(support[2, 8]) and support[7, 3] == pytest.approx(1 / 3)


def test_an_assemblage_counts_the_same_whether_named_or_listed(tmp_path):
    """SAT-01: listing a system's groups summed the group rasters, which carry no acquisition,
    so two groups anomalous in one acquisition's feature counted twice where the named system
    counts them once (the audit: 149 against 717 epithermal cells at Buduunkhad). A listed
    assemblage is now the mapped system with those groups, in any order, read from its own
    count; a list that is no mapped system is refused."""

    folder = _mineral_systems(
        tmp_path / "ms", ANOMALOUS, unobserved=[(9, 0)], independent={(1, 2): 1}
    )
    named, named_record = assemblage_columns(_block(folder), folder, COLUMNS, epsg=EPSG)
    assert named[2, 8] == pytest.approx(1 / 3)
    for order in (GROUPS, GROUPS[::-1], [GROUPS[1], GROUPS[2], GROUPS[0]]):
        listed, record = assemblage_columns(
            _block(folder, system=None, groups=order), folder, COLUMNS, epsg=EPSG
        )
        np.testing.assert_array_equal(listed, named)
        assert record["system"] == "porphyry" and record["declared_groups"] == order
        assert record["groups"] == named_record["groups"]
        assert record["files"] == named_record["files"]
    pair = _block(folder, system=None, groups=["sericite", "kaolinite"])
    with pytest.raises(ValueError, match="no system .* maps; .*declare the assemblage as a system"):
        assemblage_columns(pair, folder, COLUMNS, epsg=EPSG)
    with pytest.raises(ValueError, match="no system .* maps"):
        pair.files(folder)


def test_a_block_its_folder_cannot_answer_is_refused(tmp_path):
    folder = _mineral_systems(tmp_path / "ms", ANOMALOUS)
    with pytest.raises(ValueError, match="'epithermal' is not a system"):
        assemblage_columns(_block(folder, system="epithermal"), folder, COLUMNS, epsg=EPSG)
    with pytest.raises(ValueError, match="does not map"):
        assemblage_columns(
            _block(folder, system=None, groups=["alunite"]), folder, COLUMNS, epsg=EPSG
        )
    with pytest.raises(ValueError, match="exceeds"):
        assemblage_columns(_block(folder, minimum_groups=4), folder, COLUMNS, epsg=EPSG)
    far = VoxelGrid(origin=(X0 + 10_000.0, Y0, 0.0), cell=CELL, shape=(SIZE, SIZE, 4))
    with pytest.raises(ValueError, match="do not overlap the analysis extent"):
        assemblage_columns(_block(folder), folder, far, epsg=EPSG)
    (folder / "systems" / "porphyry.tif").unlink()
    with pytest.raises(FileNotFoundError, match="porphyry.tif"):
        assemblage_columns(_block(folder), folder, COLUMNS, epsg=EPSG)
    with pytest.raises(ValidationError, match="either a system or its groups"):
        _block(folder, groups=["sericite"])
    with pytest.raises(ValidationError, match="fit_prior_count"):
        SatelliteSource.model_validate(
            {"folder": "x", "system": "porphyry", "decay_lengths_m": [0], "reliability": 0.2}
            | {"basis": "an untested satellite source is not admitted"}
        )


def test_the_source_lends_target_mass_down_its_column_and_never_counts_against():
    grid = VoxelGrid(origin=(0.0, 0.0, 0.0), cell=10.0, shape=(10, 10, 10))
    depth = depth_below_ground(grid, np.full((10, 10), 75.0))
    support = np.zeros((10, 10))
    support[2, 2] = 2 / 3
    support[5, 5] = np.nan
    source = satellite_source(
        "satellite", grid, depth=depth, support=support, reliability=0.3, decay_lengths_m=(0, 50)
    )
    top = source.layer(0)
    target = top.target.reshape(grid.shape)
    # The uppermost cell whose centre lies below the 75 m ground is the one centred at 65 m.
    assert target[2, 2, 6] == pytest.approx(0.2)
    assert target[2, 2, 5] == 0.0
    assert not target[5, 5].any() and not target[7, 7].any()
    deep = source.layer(1).target.reshape(grid.shape)
    assert deep[2, 2, 2] == pytest.approx(0.2 * np.exp(-50 / 50))
    for index in range(2):
        assert not source.layer(index).against.any()


# Holes A and B start in the vein where it reaches the ground, about 410 m east, and leave it
# within about 14 m; holes C and D, 655 m east, stay above it for their whole 260 m.
DRILLED = {"A": (410.0, 300.0), "B": (410.0, 600.0), "C": (655.0, 300.0), "D": (655.0, 600.0)}
SOURCES = {
    "ip": {},
    "magnetics": {},
    "downhole": {"groups": {}, "elements": {"Ag": {"threshold": 10.0, "width_log10": 0.25}}},
}
SATELLITE = {"reliability": 0.2, "fit_prior_count": 5, "decay_lengths_m": [0.0]}
NO_GEOPHYSICS = {"ip": {"members": []}, "magnetics": {"members": {"scalar": [], "mvi": []}}}


def _shared(evidence, sources_spec, *, surface=None, satellite=None):
    nx, ny = GRID.shape[:2]
    depth = depth_below_ground(GRID, np.full((nx, ny), GROUND))
    fixed = evidence_sources.fixed_sources(
        sources_spec,
        GRID,
        depth=depth,
        geophysics=NO_GEOPHYSICS,
        surface=surface or {"results": {}},
        satellite=satellite,
    )
    targets = {"sources": sources_spec, "calibration": {"outcome_sources": ["assay"]}}
    intervals = evidence_sources.outcome_intervals(evidence, targets)
    cells = evidence_sources.interval_cells(
        evidence, intervals, GRID, terrain=_terrain, draws=2, rng=np.random.default_rng(1)
    )
    empty = np.zeros(GRID.count)
    return drill_targeting.SharedEvidence(
        geology={"classes": np.zeros((1, GRID.count), dtype=np.int8)},
        geology_layer=SourceModel(
            "geology", [BeliefLayer("g", "geology", "volume", empty, empty)], np.ones(1), ["g"]
        ),
        fixed=fixed,
        depth=depth,
        below=depth > 0,
        intervals=intervals,
        cells=cells,
        support=evidence_sources.measured_support(fixed, sources_spec, cells),
    )


def _context(tmp_path, sources_spec):
    spec = {
        "seed": 3,
        "targets": {
            "realisations": 8,
            "belief_threshold": 0.3,
            "persistence_threshold": 0.5,
            "minimum_cells": 2,
            "sources": sources_spec,
            "calibration": {"outcome_sources": ["assay"]},
        },
        "holdout": {
            "fold_realisations": 4,
            "position_draws": 2,
            "workers": 1,
            "bootstrap_draws": 50,
        },
    }
    return drill_targeting.Context(
        spec=spec,
        spec_dir=tmp_path,
        output=tmp_path / "run",
        rng=np.random.default_rng(0),
        terrain=_terrain,
        grid=GRID,
    )


def _anomalous_above(east):
    """Support 1 above the column holding ``east`` and 0, observed and not anomalous, elsewhere."""

    support = np.zeros(GRID.shape[:2])
    support[int((east - GRID.origin[0]) // GRID.cell)] = 1.0
    return {"support": support}


def test_the_drilled_holes_fit_its_reliability_up_where_it_predicts_and_down_where_not(tmp_path):
    evidence = _evidence(DRILLED)
    sources = {**SOURCES, "satellite": SATELLITE}
    fitted: dict[str, float] = {}
    in_folds: dict[str, tuple[float, float]] = {}
    for name, east in (("over the vein", 410.0), ("beside it", 655.0)):
        shared = _shared(evidence, sources, satellite=_anomalous_above(east))
        mineralised = shared.intervals.groupby("hole_id").mineralised.sum()
        assert mineralised["A"] > 0 and mineralised["C"] == mineralised["D"] == 0
        ctx = _context(tmp_path / name.replace(" ", "_"), sources)
        model = drill_targeting.target_model(ctx, evidence, shared, rng=np.random.default_rng(5))
        (fit,) = model["fits"]
        assert fit.source == "satellite"
        fitted[name] = fit.fitted
        written = json.loads((ctx.output / "05_targets" / "Target_Summary.json").read_text())
        assert written["reliability_fits"][0]["fitted_reliability"] == fit.fitted
        assert any(note.startswith("Fitted reliability of satellite: ") for note in ctx.notes)
        # Every hold-out fold refits it, and the summary reports it beside any other source.
        holdout = drill_holdout.historical_holdout(
            ctx, evidence, shared, out=ctx.stage("07_holdout")
        )
        assert "reliability_satellite" in holdout["table"]
        (folds,) = holdout["summary"]["fold_reliabilities"]
        assert folds["source"] == "satellite" and folds["folds"] == len(DRILLED)
        assert folds["declared_reliability"] == 0.2
        in_folds[name] = (folds["fitted_min"], folds["fitted_max"])
    # Declared at 0.2. Under the anomaly over the vein, four of each hole's six composites in
    # the uppermost ground cell are mineralised; under the one beside it, none are.
    assert fitted["over the vein"] > 0.35
    assert fitted["beside it"] < 0.1
    assert in_folds["over the vein"][0] > 0.2 > in_folds["beside it"][1]


def test_where_no_drilled_interval_lies_under_it_the_run_says_its_reliability_is_untested(
    tmp_path,
):
    evidence = _evidence(DRILLED)
    sources = {**SOURCES, "satellite": SATELLITE}
    shared = _shared(evidence, sources, satellite=_anomalous_above(550.0))
    ctx = _context(tmp_path, sources)
    model = drill_targeting.target_model(ctx, evidence, shared, rng=np.random.default_rng(5))
    assert model["fits"][0].fitted == 0.2
    assert any("cannot test it" in note for note in ctx.notes)


def test_a_specification_without_the_block_gives_the_results_it_gave_before(tmp_path):
    """The grade-model holes with a soil source and no satellite block, pinned to the results
    of the calculation without a satellite source.

    The soil anomaly lies beside the vein: 0.139 of the intervals under it are mineralised
    against 0.149 of them all, so the fit over every hole gives the source no reliability and
    the model commits nothing. The folds that withhold H3 or H6 fit it just above zero, and
    the hold-out's beliefs are theirs.
    """

    nx, ny = GRID.shape[:2]
    east = GRID.origin[0] + (np.arange(nx) + 0.5) * GRID.cell
    probability = np.where((east > 450) & (east < 540), 0.9, 0.15)[:, None] * np.ones((1, ny))
    supported = np.ones((nx, ny), bool)
    supported[:, :3] = False
    surface = {
        "elements": ["Ag"],
        "results": {"Ag": {"probability": probability, "supported": supported}},
    }
    sources = {
        **SOURCES,
        "surface": {"reliability": 0.4, "fit_prior_count": 5, "decay_lengths_m": [0, 100]},
    }
    evidence = _evidence()
    # Columns read for a satellite source do nothing unless the specification declares it.
    for satellite in (None, _anomalous_above(410.0)):
        shared = _shared(evidence, sources, surface=surface, satellite=satellite)
        assert [source.name for source in shared.fixed] == ["surface"]
        ctx = _context(tmp_path, sources)
        assert drill_targeting.satellite_evidence(ctx) is None
        model = drill_targeting.target_model(
            ctx, evidence, shared, rng=np.random.default_rng(5), write=False
        )
        (fit,) = model["fits"]
        assert fit.precision == pytest.approx(0.13856413556430003, rel=1e-9)
        assert fit.base_rate == pytest.approx(58 / 390)
        assert fit.lift == pytest.approx(-0.011927672078081292, rel=1e-9)
        assert fit.fitted == 0.0
        assert fit.support == pytest.approx(56.84389938132924, rel=1e-9)
        assert model["model"].belief_mean.sum() == 0.0
        table = drill_holdout.holdout_predictions(ctx, evidence, shared)
        assert len(table) == 390 and int(table.mineralised.sum()) == 58
        assert table.belief_without_hole.sum() == pytest.approx(0.1938695595599711, rel=1e-9)
        assert sorted(set(table.reliability_surface.round(12))) == pytest.approx(
            [0.0, 0.007389547444]
        )
    assert not (tmp_path / "run" / "04_surface").exists()


def test_the_stage_reads_the_folder_records_it_and_binds_its_files(tmp_path):
    folder = _mineral_systems(tmp_path / "ms", ANOMALOUS, unobserved=[(9, 0)])
    block = {
        "folder": "ms",
        "system": "porphyry",
        "decay_lengths_m": [0.0, 100.0],
        "reliability": 0.2,
        "fit_prior_count": 10,
        "basis": "test",
    }
    spec = {
        "epsg": EPSG,
        "targets": {"sources": {"satellite": block}},
        "sensitivity": {
            "variants": [
                {"name": "no_satellite", "overrides": {"targets.sources.satellite": None}},
                {
                    "name": "listed_groups",
                    "overrides": {
                        "targets.sources.satellite": {
                            **{key: value for key, value in block.items() if key != "system"},
                            "groups": ["ferric_oxide", "kaolinite", "sericite"],
                        }
                    },
                },
            ]
        },
    }
    ctx = drill_targeting.Context(
        spec=spec,
        spec_dir=tmp_path,
        output=tmp_path / "run",
        rng=np.random.default_rng(0),
        grid=COLUMNS,
    )
    satellite = drill_targeting.satellite_evidence(ctx)
    assert satellite is not None
    assert satellite["support"][2, 8] == pytest.approx(2 / 3)
    out = tmp_path / "run" / "04_surface"
    written = json.loads((out / "Satellite_Summary.json").read_text())
    assert written["system"] == "porphyry" and "never counts against" in written["belief_rule"]
    assert np.load(out / "Satellite_Support.npz")["support"].shape == (SIZE, SIZE)
    assert ctx.notes[-1].startswith("Satellite source: porphyry (3 mineral groups)")
    # A variant that drops or changes the block reads its own columns; the run binds the
    # files of every assemblage it reads.
    rebuilds = drill_targeting.variant_rebuilds
    assert rebuilds({"targets.sources.satellite": None}) == {"satellite"}
    assert rebuilds({"targets.sources.satellite.reliability": 0.1}) == {"satellite"}
    assert rebuilds({"targets.sources.surface.reliability": 0.1}) == set()
    assert rebuilds({"targets.sources": {}}) == {"satellite"}
    assert rebuilds({"targets": {}}) == {"satellite"}
    bound = drill_targeting.satellite_source_paths(spec, lambda value: tmp_path / value)
    assert bound == [
        folder / "Mineral_Systems.json",
        folder / "systems" / "porphyry.tif",
        folder / "Mineral_Systems.json",
        folder / "systems" / "porphyry.tif",
    ]
    dropped = drill_targeting._with_overrides(spec, {"targets.sources.satellite": None})
    assert drill_targeting.satellite_evidence(dataclasses.replace(ctx, spec=dropped)) is None
    # A base that declares the block null leaves the source out; a variant can still add it,
    # and the run binds the files that variant reads.
    base = {
        **spec,
        "targets": {"sources": {"satellite": None}},
        "sensitivity": {
            "variants": [
                {"name": "with_satellite", "overrides": {"targets.sources.satellite": block}}
            ]
        },
    }
    added = drill_targeting._with_overrides(base, {"targets.sources.satellite": block})
    assert drill_targeting.satellite_evidence(dataclasses.replace(ctx, spec=base)) is None
    assert drill_targeting.satellite_evidence(dataclasses.replace(ctx, spec=added)) is not None
    assert drill_targeting.satellite_source_paths(base, lambda value: tmp_path / value) == [
        folder / "Mineral_Systems.json",
        folder / "systems" / "porphyry.tif",
    ]


def test_a_variant_that_could_not_run_is_refused_before_the_run_starts(tmp_path):
    _mineral_systems(tmp_path / "ms", ANOMALOUS)
    record = json.loads((tmp_path / "ms" / "Mineral_Systems.json").read_text())
    record["systems"]["veins"] = {"groups": ["sericite"], "minimum_groups": 1}
    (tmp_path / "ms" / "Mineral_Systems.json").write_text(json.dumps(record), encoding="utf-8")
    write_index_raster(
        np.zeros((SIZE, SIZE), np.uint8),
        {"crs": CRS.from_epsg(EPSG), "transform": from_origin(X0, Y0 + SIZE * CELL, CELL, CELL)},
        tmp_path / "ms" / "systems" / "veins.tif",
    )
    block = {
        "folder": "ms",
        "system": "porphyry",
        "minimum_groups": 2,
        "decay_lengths_m": [0.0],
        "reliability": 0.2,
        "fit_prior_count": 10,
        "basis": "test",
    }

    def ctx(overrides):
        return drill_targeting.Context(
            spec={
                "epsg": EPSG,
                "grid": {"cell_m": 25.0},
                "targets": {"sources": {"satellite": block}},
                "sensitivity": {"variants": [{"name": "other_reading", "overrides": overrides}]},
            },
            spec_dir=tmp_path,
            output=tmp_path / "run",
            rng=np.random.default_rng(0),
        )

    # A one-group system under the base's minimum of two groups: the run that prompted the
    # check found this only when the variant ran, after every other stage.
    with pytest.raises(ValueError, match="'other_reading' cannot run: .*minimum_groups 2 exceeds"):
        drill_holdout.check_variants(ctx({"targets.sources.satellite.system": "veins"}))
    drill_holdout.check_variants(
        ctx(
            {
                "targets.sources.satellite.system": "veins",
                "targets.sources.satellite.minimum_groups": 1,
            }
        )
    )
    with pytest.raises(ValueError, match="'other_reading' cannot run: .*not a system"):
        drill_holdout.check_variants(ctx({"targets.sources.satellite.system": "skarn"}))
    with pytest.raises(ValueError, match="'other_reading' cannot run: .*undeclared setting"):
        drill_holdout.check_variants(ctx({"targets.sources.satellite.trust": 0.1}))
    with pytest.raises(ValueError, match="'other_reading' cannot run: .*built once and shared"):
        drill_holdout.check_variants(ctx({"grid.cell_m": 50.0}))
    drill_holdout.check_variants(ctx({"targets.sources.satellite": None}))
    assert not (tmp_path / "run").exists()


def test_a_listed_assemblage_no_system_maps_is_refused_before_a_run_exists(tmp_path):
    """SAT-01: the files a specification binds are read before a run exists, and a satellite
    block, the run's own or a sensitivity variant's, whose listed groups are the groups of no
    mapped system is refused there, not hours later when its stage or variant runs. A folder
    without its record is left to the missing-input check."""

    folder = _mineral_systems(tmp_path / "ms", ANOMALOUS)
    block = {
        "folder": "ms",
        "system": "porphyry",
        "decay_lengths_m": [0.0],
        "reliability": 0.2,
        "fit_prior_count": 10,
        "basis": "test",
    }
    listed = {key: value for key, value in block.items() if key != "system"}

    def spec(satellite, variant):
        return {
            "targets": {"sources": {"satellite": satellite}},
            "sensitivity": {
                "variants": [
                    {"name": "no_satellite", "overrides": {"targets.sources.satellite": None}},
                    {"name": "with_satellite", "overrides": {"targets.sources.satellite": variant}},
                ]
            },
        }

    def bind(declared):
        return drill_targeting.satellite_source_paths(declared, lambda value: tmp_path / value)

    unmapped = {**listed, "groups": ["sericite", "ferric_oxide"]}
    with pytest.raises(ValueError, match="'with_satellite' cannot run: .*no system .* maps"):
        bind(spec(None, unmapped))
    with pytest.raises(ValueError, match="'with_satellite' cannot run: .*no system .* maps"):
        bind(spec(block, unmapped))
    with pytest.raises(ValueError, match="no system .* maps") as refused:
        bind(spec(unmapped, None))
    assert "sensitivity variant" not in str(refused.value)
    # The mapped set, in any order, binds the system's own raster.
    mapped = {**listed, "groups": ["ferric_oxide", "kaolinite", "sericite"]}
    assert bind(spec(None, mapped)) == [
        folder / "Mineral_Systems.json",
        folder / "systems" / "porphyry.tif",
    ]
    # A missing record is reported by the missing-input check, not here.
    elsewhere = {**unmapped, "folder": "nowhere"}
    assert bind(spec(None, elsewhere)) == [tmp_path / "nowhere" / "Mineral_Systems.json"]
