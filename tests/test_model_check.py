"""The geophysical models sampled along drilled holes and judged against their logs and core pXRF."""

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.drilling.crossings import hole_samples
from mining_pipeline.core.drilling.model_check import (
    MINIMUM_HOLES_WITH_BOTH,
    CheckSettings,
    ModelSeries,
    check_holes,
    collars_on_terrain,
    ensemble_agreement,
    ip_line_series,
    ip_volume_series,
    magnetic_series,
)
from tests.helpers.ip import ELIGIBLE_SUPPORT

BASIS = "synthetic"


def _settings(**comparison) -> CheckSettings:
    return CheckSettings.model_validate(
        {
            "minimum_pairs": 3,
            "comparisons": [
                {"name": "magnetite", "quantity": "susceptibility_si", "features": ["magnetite"],
                 "level": 2, "elements": ["Fe"], **comparison}
            ],
            "basis": BASIS,
        }
    )  # fmt: skip


def _hole(length: float = 20.0) -> pd.DataFrame:
    collars = pd.DataFrame(
        {"hole_id": ["H1"], "easting": [100.0], "northing": [200.0], "elevation_m": [50.0],
         "azimuth_deg": [0.0], "dip_deg": [90.0], "length_m": [length]}
    )  # fmt: skip
    return hole_samples(collars, 2.0)


def _series(values, inside, threshold=0.01, members=None, parts=None) -> ModelSeries:
    n = len(values)
    return ModelSeries(
        quantity="susceptibility_si",
        source="magnetics 3-D",
        value=np.asarray(values, float),
        doi=np.where(inside, 0.1, 0.9),
        inside=np.asarray(inside, bool),
        threshold=np.full(n, threshold),
        part=np.full(n, "B01", dtype=object) if parts is None else np.asarray(parts, object),
        members=None if members is None else np.asarray(members, float),
    )


def test_a_hole_is_sampled_at_the_centre_of_every_step_down_its_trace():
    samples = _hole(19.0)
    assert samples.depth_m.tolist() == [1.0, 3.0, 5.0, 7.0, 9.0, 11.0, 13.0, 15.0, 17.0, 18.5]
    # A vertical hole keeps its collar position and drops by its depth.
    assert np.allclose(samples.easting, 100.0) and np.allclose(samples.northing, 200.0)
    assert np.allclose(samples.elevation_m, 50.0 - samples.depth_m)


def _flat(elevation: float):
    return lambda easting, northing: np.full(np.shape(easting), elevation)


def test_a_hole_is_read_by_depth_below_the_terrain_not_from_its_collar_sheets_elevation():
    # The models hang from the terrain. One collar sheet writes a Z 28 m above it and another
    # 14.5 m below, each more than a 25 m cell's half from where the hole really starts.
    collars = pd.DataFrame(
        {"hole_id": ["HIGH", "LOW", "NEAR"], "easting": [0.0, 100.0, 200.0], "northing": 0.0,
         "elevation_m": [1028.0, 985.5, 1000.4], "elevation_sd_m": [3.0, 3.0, 3.0],
         "azimuth_deg": 0.0, "dip_deg": 90.0, "length_m": 10.0}
    )  # fmt: skip
    grounded = collars_on_terrain(collars, _flat(1000.0))
    assert grounded.elevation_m.tolist() == [1000.0, 1000.0, 1000.0]
    assert grounded.recorded_elevation_m.tolist() == [1028.0, 985.5, 1000.4]
    assert grounded.recorded_minus_terrain_m.tolist() == pytest.approx([28.0, -14.5, 0.4])
    # Only a difference beyond the hole's recorded elevation uncertainty is flagged.
    assert grounded.off_terrain.tolist() == [True, True, False]
    samples = hole_samples(grounded, 2.0)
    assert np.allclose(samples.elevation_m, 1000.0 - samples.depth_m)
    # The database's own table is left as it was read.
    assert collars.elevation_m.tolist() == [1028.0, 985.5, 1000.4]
    # A database that records no uncertainty states its elevations exactly, so any difference
    # from the terrain shows.
    bare = collars_on_terrain(collars.drop(columns="elevation_sd_m"), _flat(1000.0))
    assert bare.off_terrain.tolist() == [True, True, True]
    assert bare.elevation_sd_m.isna().all()
    with pytest.raises(ValueError, match="LOW, NEAR: the terrain has no elevation at the collar"):
        collars_on_terrain(collars, lambda e, n: np.where(np.asarray(e) > 50.0, np.nan, 1000.0))


def test_the_log_explains_an_intersection_sample_by_sample_and_never_reads_an_unlogged_mineral():
    samples = _hole()
    # Samples at 1, 3, ..., 19 m. The model is strong at 5 and 7 m inside its DOI, at 15 m inside
    # and at 19 m beyond it.
    values = [0.001, 0.001, 0.02, 0.02, 0.001, 0.001, 0.001, 0.02, 0.001, 0.05]
    inside = [True] * 9 + [False]
    features = pd.DataFrame(
        {"hole_id": "H1", "from_m": [0.0, 4.0, 6.0, 8.0], "to_m": [4.0, 6.0, 8.0, 14.0],
         "feature": "magnetite", "intensity": [0, 3, 0, 0]}
    )  # fmt: skip
    composites = pd.DataFrame(
        {"hole_id": "H1", "from_m": np.arange(0.0, 20.0, 2.0), "to_m": np.arange(2.0, 22.0, 2.0),
         "element": "Fe", "value_ppm": [1e4, 1e4, 9e4, 8e4, 1e4, 1e4, 1e4, 7e4, 1e4, 1e4],
         "censored": False}
    )  # fmt: skip
    # Nine ensemble members: all strong at 5 and 15 m, five of nine at 7 m.
    members = np.full((9, 10), 0.001)
    members[:, [2, 7, 9]] = 0.02
    members[:5, 3] = 0.02
    tables = check_holes(
        samples, [_series(values, inside, members=members)], features, composites, _settings()
    )
    crossings = tables["intersections"]
    # 5 m is explained by logged magnetite, 7 m is logged without it, 15 m is past the log's
    # end, and 19 m lies beyond the model's depth of investigation, so it is not judged.
    assert crossings[["from_m", "to_m", "verdict"]].values.tolist() == [
        [4.0, 6.0, "explained"],
        [6.0, 8.0, "not_explained"],
        [14.0, 16.0, "not_logged"],
    ]
    assert crossings.Fe_mean_ppm.tolist() == [9e4, 8e4, 7e4]
    # Every ensemble member sees the explained 5 m sample; five of nine the 7 m one.
    assert crossings.ensemble_agreement.tolist() == pytest.approx([1.0, 5 / 9, 1.0])
    zones = tables["logged_zones"]
    assert zones[["from_m", "to_m", "verdict"]].values.tolist() == [[4.0, 6.0, "seen"]]
    row = tables["comparisons"].iloc[0]
    assert row.inside_doi == 9 and row.Fe_pairs == 9
    # Inside the DOI the model gives three runs of one value, three model cells: 1-3 m (0.001,
    # ruled out), 5-7 m (0.02, which the log explains at 5 m, so the cell is logged with) and
    # 9-13 m (0.001, ruled out). Seven judged samples are three units, not seven.
    assert (row.positive_units, row.negative_units) == (1, 2)
    assert "auc" not in tables["comparisons"]
    skill = tables["skill"].iloc[0]
    assert (skill.holes, skill.holes_with_both_classes) == (1, 1)
    assert (skill.positive_units, skill.negative_units) == (1, 2)
    # One hole is one independent unit: its counts are given and no AUC is.
    assert np.isnan(skill.auc) and np.isnan(skill.within_hole_auc)
    assert row.rank_vs_Fe == pytest.approx(
        pd.Series(values[:9])
        .rank()
        .corr(pd.Series([1e4, 1e4, 9e4, 8e4, 1e4, 1e4, 1e4, 7e4, 1e4]).rank())
    )
    # A second mineral the hole never logs leaves the strong ground at 7 m undecided.
    either = _settings(features=["magnetite", "pyrite"])
    verdicts = check_holes(samples, [_series(values, inside)], features, composites, either)[
        "intersections"
    ].verdict.tolist()
    assert verdicts == ["explained", "not_logged", "not_logged"]


def _holes(names, length: float = 8.0) -> pd.DataFrame:
    count = len(names)
    collars = pd.DataFrame(
        {"hole_id": names, "easting": 100.0 + 200.0 * np.arange(count), "northing": 200.0,
         "elevation_m": 50.0, "azimuth_deg": 0.0, "dip_deg": 90.0, "length_m": length}
    )  # fmt: skip
    return hole_samples(collars, 2.0)


def _magnetite_at_3m(names, bare=()) -> pd.DataFrame:
    """Logs that write magnetite over 2-4 m of each hole of ``names`` and nowhere in ``bare``."""

    rows = [(hole, 0.0, 2.0, 0) for hole in (*names, *bare)]
    rows += [(hole, 2.0, 4.0, 3) for hole in names] + [(hole, 2.0, 4.0, 0) for hole in bare]
    rows += [(hole, 4.0, 8.0, 0) for hole in (*names, *bare)]
    return pd.DataFrame(rows, columns=["hole_id", "from_m", "to_m", "intensity"]).assign(
        feature="magnetite"
    )


def test_skill_sets_a_cell_only_against_its_own_model_and_within_holes_against_its_own_hole():
    samples = _holes(["H1", "H2", "H3", "H4"])
    # H1 to H3 log magnetite at 3 m only, H4 none. They lie in ever more magnetic ground, but
    # the model is weakest in each exactly at its logged 3 m.
    features = _magnetite_at_3m(["H1", "H2", "H3"], bare=["H4"])
    values = [
        *(0.03, 0.02, 0.03, 0.03),
        *(0.05, 0.04, 0.05, 0.05),
        *(0.07, 0.06, 0.07, 0.07),
        *(0.001, 0.002, 0.001, 0.001),
    ]
    inside = [True] * 16

    def skill(parts=None):
        series = _series(values, inside, parts=parts)
        tables = check_holes(samples, [series], features, pd.DataFrame(), _settings())
        return tables["skill"].iloc[0], tables["comparisons"]

    one, per_hole = skill()
    # A hole's last two samples share a value, one model cell: three cells a hole, one of
    # them logged with magnetite in H1 to H3.
    assert (one.holes, one.holes_with_both_classes) == (4, 3)
    assert (one.positive_units, one.negative_units) == (3, 9)
    assert per_hole.positive_units.tolist() == [1, 1, 1, 0]
    assert per_hole.negative_units.tolist() == [2, 2, 2, 3]
    # One model over every hole: the logged cells outrank H4's three cells and the weaker
    # holes' (3, 5 and 7 of the 9 cells without), but none of their own hole's.
    assert one.auc == pytest.approx(15 / 27)
    assert one.within_hole_auc == pytest.approx(0.0)
    # The interval resamples the four holes: no resample orders a hole's own cells rightly.
    assert 0.0 <= one.auc_low <= one.auc <= one.auc_high <= 1.0
    assert one.auc_high - one.auc_low > 0.1
    assert (one.within_hole_auc_low, one.within_hole_auc_high) == (0.0, 0.0)
    # Two inversions on their own scales: H4's weak values are another model's and say nothing
    # about the others', so only cells of H1 to H3 are set against each other.
    two, _ = skill(parts=["AIR"] * 12 + ["GROUND"] * 4)
    assert (two.positive_units, two.negative_units) == (3, 9)
    assert two.auc == pytest.approx(6 / 18)


def test_no_auc_is_given_where_fewer_than_three_holes_hold_both_classes():
    assert MINIMUM_HOLES_WITH_BOTH == 3
    samples = _holes(["H1", "H2", "H3"])
    values = [0.01, 0.05, 0.01, 0.01] * 3
    series = _series(values, [True] * 12)

    def skill(logged, bare):
        features = _magnetite_at_3m(logged, bare=bare)
        return check_holes(samples, [series], features, pd.DataFrame(), _settings())["skill"].iloc[
            0
        ]

    # Two holes log magnetite where the model is highest and one logs none. Whatever the
    # ordering, it rests on two holes, so the counts are given and no figure.
    two = skill(["H1", "H2"], ["H3"])
    assert (two.holes, two.holes_with_both_classes) == (3, 2)
    assert (two.positive_units, two.negative_units) == (2, 7)
    for column in ("auc", "auc_low", "auc_high", "within_hole_auc", "within_hole_auc_low"):
        assert np.isnan(two[column]), column
    three = skill(["H1", "H2", "H3"], [])
    assert three.holes_with_both_classes == 3
    assert (three.auc, three.within_hole_auc) == (1.0, 1.0)
    assert (three.auc_low, three.auc_high) == (1.0, 1.0)


def test_a_run_of_samples_in_one_model_cell_is_one_unit_however_many_samples_it_holds():
    # A 24 m hole in two 12 m model cells, six 2 m samples each, in three holes. The upper
    # cell is logged with magnetite over its whole length.
    samples = _holes(["H1", "H2", "H3"], length=24.0)
    features = pd.DataFrame(
        [(hole, start, end, level) for hole in ("H1", "H2", "H3")
         for start, end, level in ((0.0, 12.0, 3), (12.0, 24.0, 0))],
        columns=["hole_id", "from_m", "to_m", "intensity"],
    ).assign(feature="magnetite")  # fmt: skip
    series = _series(([0.04] * 6 + [0.002] * 6) * 3, [True] * 36)
    skill = check_holes(samples, [series], features, pd.DataFrame(), _settings())["skill"].iloc[0]
    # 18 samples with and 18 without are three cells with and three without.
    assert (skill.positive_units, skill.negative_units) == (3, 3)
    assert skill.auc == 1.0


def test_a_logged_zone_is_seen_missed_deep_or_outside_the_models():
    samples = _hole()
    features = pd.DataFrame(
        {"hole_id": "H1", "from_m": [0.0, 4.0, 8.0, 12.0, 16.0], "to_m": [4.0, 6.0, 10.0, 14.0, 20.0],
         "feature": "magnetite", "intensity": [2, 0, 2, 2, 2]}
    )  # fmt: skip
    values = [0.02, 0.001, 0.001, 0.001, 0.001, 0.001, 0.02, 0.001, np.nan, np.nan]
    inside = [True, True, True, True, False, True, False, True, True, True]
    zones = check_holes(samples, [_series(values, inside)], features, pd.DataFrame(), _settings())[
        "logged_zones"
    ]
    assert zones[["from_m", "verdict"]].values.tolist() == [
        [0.0, "seen"],
        [8.0, "beyond_doi"],
        [12.0, "beyond_doi"],
        [16.0, "outside_model"],
    ]
    missed = check_holes(
        samples, [_series(np.full(10, 0.001), [True] * 10)], features, pd.DataFrame(), _settings()
    )["logged_zones"]
    assert set(missed.verdict) == {"missed"}


def _model(path: Path, origin, cell: float, chi, doi=None, members=()) -> Path:
    import pyvista as pv

    grid = pv.ImageData(dimensions=(3, 3, 3), spacing=(cell,) * 3, origin=origin)
    grid.cell_data["susceptibility_si"] = np.asarray(chi, float)
    for k, member in enumerate(members, start=1):
        grid.cell_data[f"susceptibility_si_member_{k:02d}"] = np.asarray(member, float)
    if doi is not None:
        grid.cell_data["sensitivity_doi_index"] = np.asarray(doi, float)
    path.parent.mkdir(parents=True, exist_ok=True)
    grid.cast_to_unstructured_grid().save(str(path))
    return path


def test_magnetic_models_give_each_point_their_finest_cell_and_their_own_threshold(tmp_path):
    coarse = _model(
        tmp_path / "coarse.vtu", (0.0, 0.0, 0.0), 10.0, np.arange(8) / 100, np.full(8, 0.1)
    )
    fine = _model(tmp_path / "fine.vtu", (0.0, 0.0, 0.0), 5.0, np.full(8, 0.5))
    points = np.array([[2.0, 2.0, 2.0], [15.0, 15.0, 15.0], [50.0, 50.0, 50.0]])
    series = magnetic_series([coarse, fine], ["coarse", "fine"], points, "susceptibility_si", 0.2)
    # The fine model covers the first point only; the third lies outside both.
    assert series.value[:2].tolist() == [0.5, 0.07] and np.isnan(series.value[2])
    assert series.part.tolist() == ["fine", "coarse", ""]
    # Each model's threshold is the 90th percentile of its own cells inside its DOI, or of all
    # its cells where it has no DOI index (then no value counts as inside it).
    assert series.threshold[1] == pytest.approx(np.percentile(np.arange(8) / 100, 90))
    assert series.threshold[0] == pytest.approx(0.5)
    assert series.inside.tolist() == [False, True, False]
    # Without an ensemble no members are read.
    assert series.members is None
    chi = np.arange(8) / 100
    members = [chi, chi * 0.5, chi * 2.0]
    ensemble = _model(
        tmp_path / "ensemble.vtu", (0.0, 0.0, 0.0), 10.0, chi, np.full(8, 0.1), members
    )
    top = np.array([[15.0, 15.0, 15.0]])
    read = magnetic_series([ensemble], ["B01"], top, "susceptibility_si", 0.2)
    assert read.members is not None and read.members[:3, 0].tolist() == pytest.approx(
        [0.07, 0.035, 0.14]
    )
    # Against the model's own 90th percentile (0.0630) the half-strength member falls short, so two
    # members of three agree; against a declared 0.03 all three do.
    assert ensemble_agreement(read.members, read.threshold).tolist() == pytest.approx([2 / 3])
    assert ensemble_agreement(read.members, np.array([0.03])).tolist() == pytest.approx([1.0])


def _database(folder: Path) -> Path:
    csv = folder / "csv"
    csv.mkdir(parents=True)
    # H2 lies outside every model. H1's collar sheet writes a Z 12 m above the terrain, which
    # is at 20 m; its recorded uncertainty is 3 m.
    pd.DataFrame(
        {"hole_id": ["H1", "H2"], "easting": [5.0, 60.0], "northing": [5.0, 60.0],
         "elevation_m": [32.0, 20.0], "elevation_sd_m": [3.0, 3.0],
         "azimuth_deg": [0.0, 0.0], "dip_deg": [90.0, 90.0], "length_m": [20.0, 20.0]}
    ).to_csv(csv / "Collars.csv", index=False)  # fmt: skip
    pd.DataFrame(
        {"hole_id": "H1", "from_m": [0.0, 6.0], "to_m": [6.0, 20.0], "feature": "magnetite",
         "group": "mineral", "intensity": [3, 0], "level": ["strong", "none"]}
    ).to_csv(csv / "Log_Features.csv", index=False)  # fmt: skip
    pd.DataFrame(
        {"hole_id": "H1", "from_m": np.arange(0.0, 20.0, 2.0), "to_m": np.arange(2.0, 22.0, 2.0),
         "element": "Fe", "value_ppm": np.linspace(9e4, 1e4, 10), "censored": False,
         "series": "Vanta"}
    ).to_csv(csv / "pXRF_Composites.csv", index=False)  # fmt: skip
    summary = {
        "core_pxrf": {"reference": "Vanta"},
        "log_features": {"levels": {"0": "none", "3": "strong"}},
    }
    (folder / "Drillhole_Database.json").write_text(json.dumps(summary), encoding="utf-8")
    return folder


def _magnetics_run(run: Path) -> Path:
    """A magnetics run of one block, magnetic in its upper cells, near the collars."""

    chi = np.full(8, 0.001)
    chi[4:] = 0.05
    _model(run / "inversion" / "block_B01" / "block_B01_Scalar_Susceptibility_Model_v01.vtu",
           (0.0, 0.0, 0.0), 10.0, chi, np.full(8, 0.1))  # fmt: skip
    (run / "Operation_Facts.json").write_text(json.dumps({"operation": "magnetics.process"}))
    return run


def _spec(folder: Path, comparisons=(), **changes) -> Path:
    """The check's specification in ``folder``, beside its terrain, flat at 20 m; it compares
    susceptibility with logged magnetite and core Fe, then ``comparisons``."""

    from rasterio.transform import from_origin

    from tests.helpers.rasters import write_raster

    write_raster(
        folder / "ground.tif",
        np.full((20, 20), 20.0, dtype="float32"),
        crs="EPSG:32649",
        transform=from_origin(-50.0, 150.0, 10.0, 10.0),
    )
    spec = folder / "spec.json"
    spec.write_text(
        json.dumps(
            {"project": "Test", "epsg": 32649, "terrain": "ground.tif", "minimum_pairs": 3,
             "comparisons": [{"name": "magnetite", "quantity": "susceptibility_si",
                              "features": ["magnetite"], "elements": ["Fe"]}, *comparisons],
             "basis": BASIS, **changes}
        ),
        encoding="utf-8",
    )  # fmt: skip
    return spec


def test_the_operation_writes_its_tables_and_sheets(tmp_path):
    from mining_pipeline.engine.phase_registry import operation_spec
    from mining_pipeline.engine.workflows.model_check import CheckSpec, execute

    assert operation_spec("drilling.model-check").native_keys == set(CheckSpec.model_fields)
    database = _database(tmp_path / "database")
    run = _magnetics_run(tmp_path / "magnetics")
    spec = _spec(tmp_path)
    result = execute(spec, tmp_path / "out", database_run=database, magnetics_runs=[run])
    out = tmp_path / "out"
    crossings = pd.read_csv(out / "Model_Check_Intersections.csv")
    # The top 10 m below the terrain are magnetic in the model; the log has strong magnetite
    # over the top 6 m. Read from the collar sheet's Z, 12 m higher, the hole's first 12 m
    # would lie above the model and its magnetic cells at 12-22 m.
    assert crossings[["from_m", "to_m", "verdict"]].values.tolist() == [
        [0.0, 6.0, "explained"],
        [6.0, 10.0, "not_explained"],
    ]
    summary = json.loads((out / "Model_Check_Summary.json").read_text(encoding="utf-8"))
    assert summary["database_run"] == "database" and summary["holes"] == ["H1", "H2"]
    assert result["intersections"] == 2
    # Each hole's recorded elevation is set beside the terrain it is read below, and flagged
    # where they differ by more than the hole's recorded uncertainty.
    collars = pd.read_csv(out / "Model_Check_Collars.csv").set_index("hole_id")
    assert collars.elevation_m.tolist() == [20.0, 20.0]
    assert collars.recorded_elevation_m.tolist() == [32.0, 20.0]
    assert collars.recorded_minus_terrain_m.tolist() == [12.0, 0.0]
    assert collars.off_terrain.tolist() == [True, False]
    assert summary["collars_off_terrain"] == ["H1"] and result["collars_off_terrain"] == ["H1"]
    assert summary["auc"]["minimum_holes_with_both_classes"] == 3
    skill = pd.read_csv(out / "Model_Check_Skill.csv").iloc[0]
    assert (skill.positive_units, skill.negative_units, skill.holes_with_both_classes) == (1, 1, 1)
    assert np.isnan(skill.auc)
    assert (out / "package" / "Test_Model_Check.pdf").stat().st_size > 0
    _check_package(out / "package", spec)
    with pytest.raises(ValueError, match="at least one magnetics or IP run"):
        execute(spec, tmp_path / "none", database_run=database)
    # A database whose holes have neither log features nor core pXRF is still checked and drawn.
    (database / "csv" / "Log_Features.csv").unlink()
    (database / "csv" / "pXRF_Composites.csv").unlink()
    bare = execute(spec, tmp_path / "bare", database_run=database, magnetics_runs=[run])
    verdicts = pd.read_csv(tmp_path / "bare" / "Model_Check_Intersections.csv").verdict
    assert bare["intersections"] == 1 and verdicts.tolist() == ["not_logged"]
    assert (tmp_path / "bare" / "package" / "Test_Model_Check.pdf").stat().st_size > 0


def _check_package(package: Path, spec: Path) -> None:
    """The package's standard outputs beside its sheets, for the run of
    ``test_the_operation_writes_its_tables_and_sheets``."""

    import sqlite3

    import geopandas as gpd

    from mining_pipeline.products.qgis_project import read_qgz_layers

    facts = json.loads((package / "Test_Model_Check_Facts.json").read_text(encoding="utf-8"))
    summary = json.loads((package.parent / "Model_Check_Summary.json").read_text(encoding="utf-8"))
    assert facts == summary
    sheets = [page["sheet"] for page in facts["pages"]]
    # The hole no model reaches has no sheet; the report closes with its Methods and Sources and
    # the terms its pages print.
    assert sheets == ["Summary", "Hole_H1", "Methods", "Sources", "Terms_Used"]
    index = json.loads((package / "Test_Model_Check_Index.json").read_text(encoding="utf-8"))
    roles = {item["file"]: item["role"] for item in index["outputs"]}
    assert roles["Test_Model_Check.gpkg"] == "layers"
    assert roles["Test_Model_Check.qgz"] == "project"
    assert roles["Test_Model_Check_Sources.csv"] == "sources"
    assert roles["Test_Model_Check_Facts.json"] == "facts"
    assert roles["Test_Model_Check.pdf"] == "report"
    assert {
        "tables/intersections.csv",
        "tables/logged_zones.csv",
        "tables/skill.csv",
        "tables/collars.csv",
    } <= set(roles)
    sources = pd.read_csv(package / "Test_Model_Check_Sources.csv")
    assert sources.path.str.endswith(spec.name).any()

    gpkg = package / "Test_Model_Check.gpkg"
    # Each intersection is its hole's trace from and to its depths, in 3-D, with its verdict.
    cut = gpd.read_file(gpkg, layer="intersections_magnetite_magnetics_3_d")
    assert np.allclose(
        [line.coords for line in cut.geometry],
        [[(5.0, 5.0, 20.0), (5.0, 5.0, 14.0)], [(5.0, 5.0, 14.0), (5.0, 5.0, 10.0)]],
    )
    assert cut.verdict.tolist() == ["explained", "not_explained"]
    assert {"hole_id", "comparison", "source", "peak", "threshold", "Fe_mean_ppm"} <= set(cut)
    zones = gpd.read_file(gpkg, layer="logged_zones_magnetite_magnetics_3_d")
    assert zones[["from_m", "to_m", "verdict"]].values.tolist() == [[0.0, 6.0, "seen"]]
    # One 3-D point per sample with each model's value, DOI index and threshold.
    samples = gpd.read_file(gpkg, layer="samples")
    model = "susceptibility_si_magnetics_3_d"
    assert len(samples) == 10 and samples.geometry.has_z.all()
    assert {model, f"{model}_doi_index", f"{model}_inside_doi", f"{model}_threshold"} <= set(
        samples
    )
    assert np.allclose(samples.geometry.z, 20.0 - samples.depth_m)
    # The collars stand on the terrain the holes are read below, each with its recorded
    # elevation and whether that lies off the terrain.
    collars = gpd.read_file(gpkg, layer="collars")
    assert collars.hole_id.tolist() == ["H1", "H2"]
    assert collars.geometry.z.tolist() == [20.0, 20.0]
    assert collars.recorded_elevation_m.tolist() == [32.0, 20.0]
    assert collars.off_terrain.astype(bool).tolist() == [True, False]
    # Each table carries its style; the samples are coloured on susceptibility's colour standard.
    connection = sqlite3.connect(gpkg)
    try:
        styles = dict(connection.execute("SELECT f_table_name, styleQML FROM layer_styles"))
    finally:
        connection.close()
    assert set(styles) == {
        "samples",
        "intersections_magnetite_magnetics_3_d",
        "logged_zones_magnetite_magnetics_3_d",
        "collars",
        "traces",
    }
    assert 'type="graduatedSymbol"' in styles["samples"] and f'attr="{model}"' in styles["samples"]
    assert 'attr="verdict"' in styles["intersections_magnetite_magnetics_3_d"]

    # The project groups the layers by comparison and model, every path relative to it.
    layers = read_qgz_layers(package / "Test_Model_Check.qgz")
    assert {(layer["group"], layer["name"]) for layer in layers} == {
        ("magnetite: magnetics 3-D", "Samples: susceptibility (SI)"),
        ("magnetite: magnetics 3-D", "Intersections by verdict"),
        ("magnetite: magnetics 3-D", "Logged zones by verdict"),
        ("Holes", "Collars"),
        ("Holes", "Traces"),
    }
    assert all(layer["datasource"].startswith(f"{gpkg.name}|layername=") for layer in layers)


def test_the_methods_state_the_sampling_the_doi_levels_the_verdicts_and_the_auc():
    from mining_pipeline.products.model_check_sheets import methods

    text = " ".join(methods(_settings(), Path("ground.tif")))
    assert "centre of every 2 m" in text
    # Every hole is read below the terrain, whatever models are read.
    assert "from the terrain at its collar (ground.tif)" in text
    assert "by depth below the terrain" in text and "Model_Check_Collars.csv" in text
    assert "at most 0.2 for a magnetic model" in text and "0.4 for an IP model" in text
    assert "within 50 m of its line, hung from the same terrain" in text
    # IP models are read as the drill calculation reads them.
    assert "outside the electrode span of the readings its chargeability fit used" in text
    assert "diagnostic only is left out unless" in text and "No IP model given was left out" in text
    assert (
        "magnetite, susceptibility (SI) against logged magnetite at level 2 or above, with core "
        "pXRF Fe" in text
    )
    assert "explained where" in text and "seen where" in text
    assert "Every hole together" in text and "within holes" in text
    # The AUC's unit, its interval and the holes it needs are stated.
    assert "one unit per hole and model cell" in text
    assert "95 % interval" in text and "2000 resamples of the holes" in text
    assert "fewer than 3 holes" in text
    assert f"Basis: {BASIS}" in text


def test_a_3d_ip_model_is_judged_at_its_recorded_threshold_and_a_cell_at_a_bound_is_unknown(
    tmp_path,
):
    import pyvista as pv

    grid = pv.ImageData(dimensions=(3, 3, 3), spacing=(10.0,) * 3, origin=(0.0, 0.0, 0.0))
    charge = np.array([5.0, 8.0, 12.0, 20.0, 6.0, 9.0, 15.0, 100.0])
    grid.cell_data["chargeability_mv_v"] = charge
    grid.cell_data["resistivity_ohm_m"] = np.full(8, 300.0)
    grid.cell_data["sensitivity_doi_ip_index"] = np.full(8, 0.1)
    grid.cell_data["sensitivity_doi_dc_index"] = np.full(8, 0.1)
    grid.cell_data["in_core"] = np.ones(8)
    path = tmp_path / "IP_3D_Chargeability_Model_v01.vtu"
    grid.cast_to_unstructured_grid().save(str(path))
    # The run's own threshold (floored above its 90th percentile) and its fits' bounds: the
    # chargeability ceiling of 0.1 V/V is 100 mV/V.
    metadata = {
        "chargeable_threshold_mv_v": 25.0,
        "dc": {"bounds": [-12.0, 2.0]},
        "ip": {"bounds": [0.0, 0.1]},
    }
    points = np.array([[15.0, 15.0, 5.0], [15.0, 15.0, 15.0]])
    (charge_series, _), record = ip_volume_series(path, points, 0.4, metadata)
    assert charge_series.threshold.tolist() == [25.0, 25.0]
    # The upper cell sits at the chargeability ceiling, a value the bound set, so it is unknown.
    # A model written before the runs marked their held cells is read by its record's bounds.
    assert charge_series.value[0] == 20.0 and np.isnan(charge_series.value[1])
    assert record["held_at_bound_read_from"] == "the record's bounds"
    assert record["set_aside_samples"] == {"at_resistivity_bound": 0, "at_chargeability_bound": 1}
    # Without a recorded threshold the model's in-core cells inside the DOI give their 90th
    # percentile, as a 2.5-D section's do.
    (fallback, _), _ = ip_volume_series(path, points, 0.4, {})
    assert fallback.threshold[0] == pytest.approx(np.percentile(charge, 90))


def test_the_check_and_the_ip_package_read_a_3d_model_by_its_judged_doi(tmp_path):
    """A joint model records the DOI index that judged it (its reference pair's, where usable)
    beside its sensitivity index. The model check and the IP package's sections read the judged
    one, as the view's solids and the package's depth slices do, so one model is checked and
    drawn with one depth of investigation; the sensitivity index only where a model records no
    judged one."""

    from types import SimpleNamespace

    import pyvista as pv

    from mining_pipeline.core.ip.package import sample_volume

    def model(name: str, judged: bool) -> Path:
        grid = pv.ImageData(dimensions=(3, 3, 3), spacing=(10.0,) * 3, origin=(0.0, 0.0, 0.0))
        grid.cell_data["chargeability_mv_v"] = np.full(8, 10.0)
        grid.cell_data["resistivity_ohm_m"] = np.full(8, 300.0)
        grid.cell_data["in_core"] = np.ones(8)
        # The pair sees the whole model and the sensitivity index none of it.
        grid.cell_data["sensitivity_doi_ip_index"] = np.full(8, 0.9)
        grid.cell_data["sensitivity_doi_dc_index"] = np.full(8, 0.8)
        if judged:
            grid.cell_data["doi_ip_index"] = np.full(8, 0.1)
            grid.cell_data["doi_dc_index"] = np.full(8, 0.2)
        path = tmp_path / name / "IP_3D_Chargeability_Model_v01.vtu"
        path.parent.mkdir()
        grid.cast_to_unstructured_grid().save(str(path))
        return path

    points = np.array([[15.0, 15.0, 5.0], [15.0, 15.0, 15.0]])
    metadata = {"dc": {"bounds": [-12.0, 2.0]}, "ip": {"bounds": [0.0, 0.5]}}
    judged = model("judged", True)
    (charge, rho), _ = ip_volume_series(judged, points, 0.4, metadata)
    assert charge.doi.tolist() == [0.1, 0.1] and charge.inside.all()
    assert rho.doi.tolist() == [0.2, 0.2] and rho.inside.all()
    drawn = sample_volume(SimpleNamespace(model=judged), points)  # ty: ignore[invalid-argument-type]
    assert drawn["doi_ip"].tolist() == [0.1, 0.1] and drawn["doi_dc"].tolist() == [0.2, 0.2]

    sensitivity_only = model("sensitivity", False)
    (charge, _), _ = ip_volume_series(sensitivity_only, points, 0.4, metadata)
    assert charge.doi.tolist() == [0.9, 0.9] and not charge.inside.any()
    drawn = sample_volume(SimpleNamespace(model=sensitivity_only), points)  # ty: ignore[invalid-argument-type]
    assert drawn["doi_ip"].tolist() == [0.9, 0.9]


def test_a_3d_ip_model_is_read_fit_by_fit_and_by_the_cells_its_run_marked_held(tmp_path):
    import pyvista as pv

    from mining_pipeline.core.interpretation.section_cells import (
        CHARGEABILITY_AT_BOUND,
        RESISTIVITY_AT_BOUND,
    )
    from mining_pipeline.core.ip.contracts import CHARGEABILITY_GROUP_FIELD

    grid = pv.ImageData(dimensions=(3, 2, 3), spacing=(10.0,) * 3, origin=(0.0, 0.0, 0.0))
    # Four cells, west and east, lower and upper: the west ones belong to the first fit, the east
    # ones to the second. The run marked the upper west cell held at the chargeability ceiling and
    # the lower east cell at a resistivity bound; its record's bounds would hold neither.
    grid.cell_data["chargeability_mv_v"] = np.array([5.0, 40.0, 30.0, 6.0])
    grid.cell_data["resistivity_ohm_m"] = np.full(4, 300.0)
    grid.cell_data["sensitivity_doi_ip_index"] = np.full(4, 0.1)
    grid.cell_data["sensitivity_doi_dc_index"] = np.full(4, 0.1)
    grid.cell_data["in_core"] = np.ones(4)
    grid.cell_data[CHARGEABILITY_GROUP_FIELD] = np.array([1.0, 2.0, 1.0, 2.0])
    grid.cell_data[CHARGEABILITY_AT_BOUND] = np.array([0.0, 0.0, 1.0, 0.0])
    grid.cell_data[RESISTIVITY_AT_BOUND] = np.array([0.0, 1.0, 0.0, 0.0])
    path = tmp_path / "IP_3D_Chargeability_Model_v01.vtu"
    grid.cast_to_unstructured_grid().save(str(path))
    metadata = {
        "chargeable_threshold_mv_v": 25.0,
        "chargeability_held_at_bound": {"field": CHARGEABILITY_AT_BOUND},
        "dc": {"bounds": [-12.0, 2.0]},
        "ip": {"bounds": [0.0, 0.5]},
        "chargeability_groups": [
            {"group": 1, "scope": "IP_3D", "lines": ["L1"], "chargeable_threshold_mv_v": 25.0},
            {"group": 2, "scope": "IP_3D_2", "lines": ["L2"], "chargeable_threshold_mv_v": 4.0},
        ],
    }
    points = np.array([[5.0, 5.0, 5.0], [15.0, 5.0, 5.0], [5.0, 5.0, 15.0], [15.0, 5.0, 15.0]])
    (charge_series, rho_series), record = ip_volume_series(path, points, 0.4, metadata)
    # Each sample is judged at the threshold of the fit whose ground holds it.
    assert charge_series.threshold.tolist() == [25.0, 4.0, 25.0, 4.0]
    assert charge_series.part.tolist() == ["IP_3D", "IP_3D_2", "IP_3D", "IP_3D_2"]
    assert record["chargeable_threshold_mv_v"] == {"IP_3D": 25.0, "IP_3D_2": 4.0}
    # The marked cells are unknown in both quantities, and each rule's samples are counted.
    assert np.isnan(charge_series.value[[1, 2]]).all() and np.isnan(rho_series.value[[1, 2]]).all()
    assert charge_series.value[[0, 3]].tolist() == [5.0, 6.0]
    assert record["held_at_bound_read_from"] == "cells the run marked held at a bound"
    assert record["set_aside_samples"] == {"at_resistivity_bound": 1, "at_chargeability_bound": 1}


DIAGNOSTIC = {
    **ELIGIBLE_SUPPORT,
    "decision_use": "diagnostic_only",
    "decision_basis": "L1: ambiguous station geometry at chainage 60 m. Drawn for diagnosis, not "
    "for decisions.",
}


def _section(folder: Path, support=ELIGIBLE_SUPPORT) -> Path:
    """L1's 2.5-D model, the line running east along northing 5 with its electrodes from 0 to
    100 m east: 10 m cells from 40 m west of its first electrode to 40 m east of its last, to
    30 m below a ground at 20 m, chargeability rising east and held at its 100 mV/V ceiling in
    the cells 45 m along. Its run records the decision state ``support``."""

    folder.mkdir(parents=True)
    along, depth = (
        values.ravel() for values in np.meshgrid(np.arange(-35.0, 140.0, 10.0), [5.0, 15.0, 25.0])
    )
    pd.DataFrame(
        {"line_id": "L1", "along_m": along, "easting": along, "northing": 5.0, "in_core": True,
         "depth_m": depth, "elevation_m": 20.0 - depth, "cell_m": 10.0,
         "chargeability_mv_v": np.where(along == 45.0, 100.0, 10.0 + 0.1 * along),
         "resistivity_ohm_m": 300.0, "metal_factor": 0.0, "doi_ip_index": 0.1,
         "doi_dc_index": 0.1}
    ).to_parquet(folder / "L1_Model_v01.parquet")  # fmt: skip
    electrodes = np.arange(0.0, 101.0, 20.0)
    pd.DataFrame(
        {"x_a": electrodes[:-2], "x_m": electrodes[1:-1], "x_n": electrodes[2:], "x_b": 99999.99,
         "remote_b": True, "remote_n": False, "use_ip": True}
    ).to_parquet(folder / "L1_Data_v01.parquet")  # fmt: skip
    (folder / "L1_Metadata_v01.json").write_text(
        json.dumps(
            {"class_section": {"chargeable_threshold_mv_v": 15.0,
                               "weakly_chargeable_threshold_mv_v": 7.5},
             "model_support": support,
             "dc": {"status": "FIT_TARGET_REACHED", "bounds": [-12.0, 2.0]},
             "ip": {"status": "FIT_TARGET_REACHED", "bounds": [0.0, 0.1]}}
        ),
        encoding="utf-8",
    )  # fmt: skip
    return folder / "L1_Model_v01.parquet"


def test_a_section_cell_past_the_electrode_span_or_held_at_a_bound_is_unknown(tmp_path):
    from mining_pipeline.core.drilling.package_models import read_ip_line

    path = _section(tmp_path / "ip" / "inversion" / "IP_2D")
    line = read_ip_line(path, lambda e, n: np.full(np.shape(e), 20.0), 50.0, 0.4, None)
    # On the line 8 m below the ground: inside the electrode span, in a cell held at the
    # chargeability ceiling, and 21 m past the last electrode, where the section's core runs on
    # but no electrode stood.
    points = np.array([[6.0, 5.0, 12.0], [46.0, 5.0, 12.0], [121.0, 5.0, 12.0]])
    (charge, rho), record = ip_line_series([line], points, 50.0, 0.4)
    assert charge.value[0] == pytest.approx(10.5) and rho.value[0] == 300.0
    assert np.isnan(charge.value[1:]).all() and np.isnan(rho.value[1:]).all()
    assert charge.threshold.tolist() == [15.0] * 3 and charge.inside.all()
    assert record == {
        "samples_reached": 3,
        "set_aside_samples": {"outside_electrode_span": 1, "held_at_bound": 1},
        "electrode_span_m": {"L1": [0.0, 100.0]},
    }


def test_a_section_without_its_class_thresholds_is_refused(tmp_path):
    """A section's chargeable and weakly chargeable thresholds are the ones its class section
    records (the area-weighted P90 inside the DOI over the definition's floor, without the cells
    held at the ceiling, and its declared fraction of that). No other rule stands in for them, so
    a section recording neither, or only one, is refused rather than given a threshold of the
    reader's own (an unweighted P90 with no floor, and half of it)."""

    from mining_pipeline.core.drilling.package_models import read_ip_line

    for name, classes in (("none", None), ("chargeable", {"chargeable_threshold_mv_v": 15.0})):
        path = _section(tmp_path / name / "ip" / "inversion" / "IP_2D")
        record = path.with_name("L1_Metadata_v01.json")
        meta = json.loads(record.read_text(encoding="utf-8"))
        if classes is None:
            meta.pop("class_section")
        else:
            meta["class_section"] = classes
        record.write_text(json.dumps(meta), encoding="utf-8")
        with pytest.raises(ValueError, match="records no chargeable and weakly chargeable"):
            read_ip_line(path, lambda e, n: np.full(np.shape(e), 20.0), 50.0, 0.4, None)


def _joint(folder: Path, support) -> Path:
    """A finished joint 3-D IP run's folder: 10 m cells from the ground at 20 m to the surface at
    0 m under the collar of H1, its run recording the decision state ``support``."""

    import pyvista as pv

    scope = folder / "runs" / "ip-3d" / "phases" / "11" / "scientific"
    (scope / "inversion" / "IP_3D").mkdir(parents=True)
    grid = pv.ImageData(dimensions=(3, 3, 3), spacing=(10.0,) * 3, origin=(0.0, 0.0, 0.0))
    grid.cell_data["chargeability_mv_v"] = np.arange(8.0) * 5.0
    grid.cell_data["resistivity_ohm_m"] = np.full(8, 300.0)
    grid.cell_data["sensitivity_doi_ip_index"] = np.full(8, 0.1)
    grid.cell_data["sensitivity_doi_dc_index"] = np.full(8, 0.1)
    model = scope / "inversion" / "IP_3D" / "IP_3D_Chargeability_Model_v01.vtu"
    grid.cast_to_unstructured_grid().save(str(model))
    (scope / "inversion" / "IP_3D" / "IP_3D_Inversion_Metadata_v01.json").write_text(
        json.dumps(
            {"chargeable_threshold_mv_v": 25.0, "dc": {"status": "FIT_TARGET_REACHED"},
             "ip": {"status": "FIT_TARGET_REACHED"}, "model_support": support}
        ),
        encoding="utf-8",
    )  # fmt: skip
    (scope / "Operation_Facts.json").write_text(json.dumps({"operation": "ip.process"}))
    return scope


def test_an_ip_model_its_run_records_as_diagnostic_only_is_left_out_unless_admitted(tmp_path):
    from pydantic import ValidationError

    from mining_pipeline.engine.workflows.model_check import execute
    from mining_pipeline.products.model_check_sheets import methods

    database = _database(tmp_path / "database")
    magnetics = _magnetics_run(tmp_path / "magnetics")
    ip = tmp_path / "ip"
    _section(ip / "inversion" / "IP_2D", DIAGNOSTIC)
    (ip / "Operation_Facts.json").write_text(json.dumps({"operation": "ip.process"}))
    joint = _joint(tmp_path / "ip3d", DIAGNOSTIC)
    runs = {"database_run": database, "ip_runs": [ip], "ip_volume_run": joint}
    pyrite = {"name": "pyrite", "quantity": "chargeability_mv_v", "features": ["pyrite"]}
    spec = _spec(tmp_path, [pyrite])

    left = execute(spec, tmp_path / "left", magnetics_runs=[magnetics], **runs)
    summary = json.loads((tmp_path / "left" / "Model_Check_Summary.json").read_text("utf-8"))
    assert [
        (item.get("line_id") or item.get("volume_id"), item["reason"], item["decision_use"])
        for item in summary["ip_left_out"]
    ] == [
        ("L1", "diagnostic only", "diagnostic_only"),
        ("ip-3d", "diagnostic only", "diagnostic_only"),
    ]
    assert summary["ip_left_out"][0]["decision_basis"] == DIAGNOSTIC["decision_basis"]
    assert left["models"] == {"magnetics": 1, "ip_sections": 0, "ip_volume": 0}
    assert summary["ip_section_reading"] is None and summary["ip_volume_reading"] is None
    samples = pd.read_csv(tmp_path / "left" / "Model_Check_Samples.csv")
    assert set(samples.source) == {"magnetics 3-D"}
    text = " ".join(methods(_settings(), Path("ground.tif"), left_out=summary["ip_left_out"]))
    assert "Left out: L1 (diagnostic only: L1: ambiguous station geometry" in text

    basis = "its unplaced stations lie 60 m from the holes"
    admitted = tmp_path / "admitted"
    admitted.mkdir()
    spec = _spec(admitted, [pyrite], ip_admit_diagnostic={"L1": basis, "ip-3d": basis})
    read = execute(spec, tmp_path / "read", magnetics_runs=[magnetics], **runs)
    summary = json.loads((tmp_path / "read" / "Model_Check_Summary.json").read_text("utf-8"))
    assert summary["ip_left_out"] == []
    assert read["models"] == {"magnetics": 1, "ip_sections": 1, "ip_volume": 1}
    assert summary["settings"]["ip_admit_diagnostic"] == {"L1": basis, "ip-3d": basis}
    assert summary["ip_section_reading"]["electrode_span_m"] == {"L1": [0.0, 100.0]}
    samples = pd.read_csv(tmp_path / "read" / "Model_Check_Samples.csv")
    assert {"IP 2.5-D", "IP 3-D"} <= set(samples.source)

    # With every model it is given left out, nothing is left to check; and an admission needs
    # its basis.
    with pytest.raises(ValueError, match="no model given is left to check"):
        execute(tmp_path / "spec.json", tmp_path / "none", **runs)
    with pytest.raises(ValidationError, match="ip_admit_diagnostic"):
        CheckSettings.model_validate(
            {"comparisons": [pyrite], "basis": BASIS, "ip_admit_diagnostic": {"L1": " "}}
        )


def test_a_database_without_mineral_logs_or_core_pxrf_is_still_checked():
    samples = _hole()
    tables = check_holes(
        samples, [_series(np.full(10, 0.05), [True] * 10)], pd.DataFrame(), pd.DataFrame(),
        _settings(),
    )  # fmt: skip
    crossings = tables["intersections"]
    assert crossings.verdict.tolist() == ["not_logged"] and crossings.logged.tolist() == [""]
    assert tables["logged_zones"].empty


def _model_samples(depths, values, parts, inside, *, source="IP 2.5-D") -> pd.DataFrame:
    return pd.DataFrame(
        {"hole_id": "H1", "depth_m": depths, "quantity": "resistivity_ohm_m", "source": source,
         "part": parts, "value": values, "inside_doi": inside, "threshold": np.nan}
    )  # fmt: skip


def test_a_model_curve_breaks_where_the_model_gives_no_value_or_another_part_takes_over():
    from mining_pipeline.products.model_check_sheets import model_trace

    # A 2.5-D section reaches the hole at 61 m and again from 149 m (STDH2601 at Nergui Undur),
    # and a second line takes over at 153 m.
    rows = _model_samples(
        [149.0, 61.0, 151.0, 153.0], [30.0, 10.0, 40.0, 50.0], ["L2", "L2", "L2", "L1"], True
    )
    values, depths = model_trace(rows, step_m=2.0)
    # Each sample is drawn over the 2 m it stands for, its centre in the middle.
    pieces = np.split(depths, np.flatnonzero(np.isnan(depths)))
    pieces = [piece[np.isfinite(piece)].tolist() for piece in pieces]
    assert pieces == [[60.0, 62.0], [148.0, 150.0, 150.0, 152.0], [152.0, 154.0]]
    # No line runs from 62 m to 148 m: the lone sample at 61 m is a step of its own.
    assert values[np.isfinite(values)].tolist() == [10.0, 10.0, 30.0, 30.0, 40.0, 40.0, 50.0, 50.0]


def test_a_hole_sheet_names_the_model_of_every_curve_it_draws():
    import matplotlib.pyplot as plt

    from mining_pipeline.products.model_check_sheets import Curve, _model_panel, curve_key

    settings = CheckSettings.model_validate(
        {
            "comparisons": [
                {"name": "silica", "quantity": "resistivity_ohm_m", "features": ["silica"],
                 "level": 2, "elements": ["Si"]}
            ],
            "basis": BASIS,
        }
    )  # fmt: skip
    samples = pd.concat(
        [
            _model_samples([1.0, 3.0, 5.0], [100.0, 120.0, 90.0], "ZN-L5", [True, True, False]),
            _model_samples([1.0, 3.0], [80.0, 85.0], "IP_3D", [True, True], source="IP 3-D"),
        ],
        ignore_index=True,
    ).assign(threshold=[150.0] * 3 + [np.nan] * 2)
    composites = pd.DataFrame(
        {"element": ["Si"], "censored": [False], "from_m": [0.0], "to_m": [2.0],
         "value_ppm": [250000.0]}
    )  # fmt: skip
    figure, axes = plt.subplots()
    try:
        curves = _model_panel(
            axes, settings.comparisons[0], samples, pd.DataFrame(), composites, settings
        )
    finally:
        plt.close(figure)
    key = curve_key(curves)
    assert [label for *_, label in key] == [
        "IP 2.5-D (ZN-L5): resistivity, inside its DOI",
        "IP 3-D (IP_3D): resistivity, inside its DOI",
        "IP 2.5-D (ZN-L5): beyond its DOI",
        "the threshold the model is judged at",
        "core pXRF Si (top axis), broken where not measured",
    ]
    assert [style for _colour, style, _label in key] == ["-", "--", "-", ":", "-"]
    # Two panels drawing one model in one colour and style share one entry.
    shared = curve_key(
        [
            Curve("#f2951e", "-", "susceptibility", "magnetics 3-D (MAG_B01)", "inside"),
            Curve("#f2951e", "-", "magnetisation amplitude", "magnetics 3-D (MAG_B01)", "inside"),
        ]
    )
    assert [label for *_, label in shared] == [
        "magnetics 3-D (MAG_B01): susceptibility and magnetisation amplitude, inside its DOI"
    ]


def test_the_summary_follows_the_holes_in_area_and_number_order():
    from mining_pipeline.products.model_check_sheets import _summary_rows

    register = ["ZHDH2601", "DTDH2602", "DTDH2601", "ZHDH2601", "DTDH2601"]
    sources = ["magnetics 3-D", "magnetics 3-D", "magnetics 3-D", "IP 3-D", "IP 3-D"]
    comparisons = pd.DataFrame(
        {"hole_id": register, "comparison": "magnetite", "source": sources, "parts": "B01",
         "inside_doi": 5, "rank_vs_logged": np.nan, "positive_units": 1, "negative_units": 0}
    )  # fmt: skip
    empty = pd.DataFrame()
    rows = _summary_rows(
        {"comparisons": comparisons, "intersections": empty, "logged_zones": empty}
    )
    assert [(row[0], row[2]) for row in rows] == [
        ("DTDH2601", "magnetics 3-D (B01)"),
        ("DTDH2601", "IP 3-D (B01)"),
        ("DTDH2602", "magnetics 3-D (B01)"),
        ("ZHDH2601", "magnetics 3-D (B01)"),
        ("ZHDH2601", "IP 3-D (B01)"),
    ]
