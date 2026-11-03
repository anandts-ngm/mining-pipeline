"""The geophysical models sampled along drilled holes and judged against their logs and core pXRF."""

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.drilling.model_check import (
    CheckSettings,
    ModelSeries,
    check_holes,
    ensemble_agreement,
    hole_samples,
    ip_volume_series,
    magnetic_series,
)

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
    # Inside the DOI the log explains one sample (5 m, 0.02) and rules out six (1, 3, 7, 9, 11 and
    # 13 m); only 7 m (0.02) ties it, so the model orders them 5.5 times out of 6.
    assert (row.positives, row.negatives) == (1, 6)
    assert row.auc == pytest.approx(5.5 / 6)
    skill = tables["skill"].iloc[0]
    assert (skill.positives, skill.negatives, skill.auc) == (1, 6, pytest.approx(5.5 / 6))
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


def test_skill_sets_a_sample_only_against_its_own_model_and_within_holes_against_its_own_hole():
    collars = pd.DataFrame(
        {"hole_id": ["H1", "H2"], "easting": [100.0, 300.0], "northing": [200.0, 200.0],
         "elevation_m": [50.0, 50.0], "azimuth_deg": [0.0, 0.0], "dip_deg": [90.0, 90.0],
         "length_m": [8.0, 8.0]}
    )  # fmt: skip
    samples = hole_samples(collars, 2.0)
    # H1 logs magnetite at 3 m only, H2 none. H1 lies in strongly magnetic ground, but the
    # model is weakest in it exactly at the logged 3 m.
    features = pd.DataFrame(
        {"hole_id": ["H1", "H1", "H1", "H2"], "from_m": [0.0, 2.0, 4.0, 0.0],
         "to_m": [2.0, 4.0, 8.0, 8.0], "feature": "magnetite", "intensity": [0, 3, 0, 0]}
    )  # fmt: skip
    values = [0.03, 0.02, 0.03, 0.03, 0.001, 0.002, 0.001, 0.001]
    inside = [True] * 8

    def skill(parts=None):
        series = _series(values, inside, parts=parts)
        row = check_holes(samples, [series], features, pd.DataFrame(), _settings())["skill"]
        return row.iloc[0]

    # One model over both holes: 3 m outranks H2's four samples but none of H1's other three.
    one = skill()
    assert (one.positives, one.negatives) == (1, 7)
    assert one.auc == pytest.approx(4 / 7)
    assert one.within_hole_auc == pytest.approx(0.0)
    # Two inversions on their own scales: H2's weak values are another model's and say nothing
    # about H1's, so only H1's samples are set against each other.
    two = skill(parts=["AIR"] * 4 + ["GROUND"] * 4)
    assert (two.positives, two.negatives) == (1, 7)
    assert two.auc == pytest.approx(0.0)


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
    # H2 lies outside every model.
    pd.DataFrame(
        {"hole_id": ["H1", "H2"], "easting": [5.0, 60.0], "northing": [5.0, 60.0],
         "elevation_m": [20.0, 20.0], "azimuth_deg": [0.0, 0.0], "dip_deg": [90.0, 90.0],
         "length_m": [20.0, 20.0]}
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


def test_the_operation_writes_its_tables_and_sheets(tmp_path):
    from mining_pipeline.engine.phase_registry import operation_spec
    from mining_pipeline.engine.workflows.model_check import CheckSpec, execute

    assert operation_spec("drilling.model-check").native_keys == set(CheckSpec.model_fields)
    database = _database(tmp_path / "database")
    run = tmp_path / "magnetics"
    chi = np.full(8, 0.001)
    chi[4:] = 0.05  # the upper cells: magnetic near the collar
    _model(run / "inversion" / "block_B01" / "block_B01_Scalar_Susceptibility_Model_v01.vtu",
           (0.0, 0.0, 0.0), 10.0, chi, np.full(8, 0.1))  # fmt: skip
    (run / "Operation_Facts.json").write_text(json.dumps({"operation": "magnetics.process"}))
    spec = tmp_path / "spec.json"
    spec.write_text(
        json.dumps(
            {"project": "Test", "epsg": 32649, "terrain": "unused.tif", "minimum_pairs": 3,
             "comparisons": [{"name": "magnetite", "quantity": "susceptibility_si",
                              "features": ["magnetite"], "elements": ["Fe"]}],
             "basis": BASIS}
        ),
        encoding="utf-8",
    )  # fmt: skip
    result = execute(spec, tmp_path / "out", database_run=database, magnetics_runs=[run])
    out = tmp_path / "out"
    crossings = pd.read_csv(out / "Model_Check_Intersections.csv")
    # The top 10 m are magnetic in the model; the log has strong magnetite over the top 6 m.
    assert crossings[["from_m", "to_m", "verdict"]].values.tolist() == [
        [0.0, 6.0, "explained"],
        [6.0, 10.0, "not_explained"],
    ]
    summary = json.loads((out / "Model_Check_Summary.json").read_text(encoding="utf-8"))
    assert summary["database_run"] == "database" and summary["holes"] == ["H1", "H2"]
    assert result["intersections"] == 2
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
    # The hole no model reaches has no sheet; the report closes with its Methods and Sources.
    assert sheets == ["Summary", "Hole_H1", "Methods", "Sources"]
    index = json.loads((package / "Test_Model_Check_Index.json").read_text(encoding="utf-8"))
    roles = {item["file"]: item["role"] for item in index["outputs"]}
    assert roles["Test_Model_Check.gpkg"] == "layers"
    assert roles["Test_Model_Check.qgz"] == "project"
    assert roles["Test_Model_Check_Sources.csv"] == "sources"
    assert roles["Test_Model_Check_Facts.json"] == "facts"
    assert roles["Test_Model_Check.pdf"] == "report"
    assert {"tables/intersections.csv", "tables/logged_zones.csv", "tables/skill.csv"} <= set(roles)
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
    assert gpd.read_file(gpkg, layer="collars").hole_id.tolist() == ["H1", "H2"]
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
    assert "at most 0.2 for a magnetic model" in text and "0.4 for an IP model" in text
    assert "within 50 m of its line, hung from ground.tif" in text
    assert (
        "magnetite, susceptibility (SI) against logged magnetite at level 2 or above, with core "
        "pXRF Fe" in text
    )
    assert "explained where" in text and "seen where" in text
    assert "Every hole together" in text and "within holes" in text
    assert f"Basis: {BASIS}" in text
    # Without 2.5-D sections no terrain is named.
    assert "hung from" not in " ".join(methods(_settings()))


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
    charge_series, _ = ip_volume_series(path, points, 0.4, metadata)
    assert charge_series.threshold.tolist() == [25.0, 25.0]
    # The upper cell sits at the chargeability ceiling, a value the bound set, so it is unknown.
    assert charge_series.value[0] == 20.0 and np.isnan(charge_series.value[1])
    # Without a recorded threshold the model's in-core cells inside the DOI give their 90th
    # percentile, as a 2.5-D section's do.
    fallback, _ = ip_volume_series(path, points, 0.4, {})
    assert fallback.threshold[0] == pytest.approx(np.percentile(charge, 90))


def test_a_database_without_mineral_logs_or_core_pxrf_is_still_checked():
    samples = _hole()
    tables = check_holes(
        samples, [_series(np.full(10, 0.05), [True] * 10)], pd.DataFrame(), pd.DataFrame(),
        _settings(),
    )  # fmt: skip
    crossings = tables["intersections"]
    assert crossings.verdict.tolist() == ["not_logged"] and crossings.logged.tolist() == [""]
    assert tables["logged_zones"].empty
