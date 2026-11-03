"""Laboratory populations as a run of their own, and the package that draws them beside the pXRF."""

import json
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest

from tests.helpers.assays import laboratory
from tests.helpers.pxrf_campaign import spec_for


def test_an_assay_run_writes_every_population_with_its_fences_and_controls(tmp_path):
    from mining_pipeline.engine.workflows.assay_process import TABLES, execute

    result = execute(laboratory(tmp_path / "lab"), tmp_path / "out")
    assert result["populations"] == ["soil"]
    out = tmp_path / "out"
    observations = pd.read_csv(out / "Assay_Observations.csv")
    fences = pd.read_csv(out / "Assay_Fences.csv").set_index("element")
    # Ten molybdenum results lie below detection and enter the fence as their limits.
    assert fences.loc["Mo", "below_detection"] == 10
    fence = fences.loc["Mo", "threshold_ppm"]
    molybdenum = observations[observations.element == "Mo"]
    flagged = molybdenum.anomalous.astype("string").str.casefold()
    assert set(molybdenum[flagged.eq("true").fillna(False)].sample_id) == set(
        molybdenum[molybdenum.value_ppm > fence].sample_id
    )
    # Below a limit under the fence a result is certainly not anomalous.
    assert flagged[molybdenum.censored].eq("false").all()
    # An element the controls could not fence says why and marks nothing.
    assert pd.isna(fences.threshold_ppm["Au"])
    assert "detection" in str(fences.loc["Au", "reason"])
    for name in TABLES:
        assert set(pd.read_csv(out / f"Assay_{name}.csv").population) == {"soil"}
    summary = json.loads((out / "Assay_Summary.json").read_text(encoding="utf-8"))
    stated = {item["element"]: item for item in summary["populations"]["soil"]["fences"]}
    assert stated["Mo"]["threshold_ppm"] == pytest.approx(fence)
    assert stated["Mo"]["method"] == "IC40M"


def test_a_fence_needs_a_background_above_detection():
    from mining_pipeline.core.geochemistry.assay_populations import element_fences

    rng = np.random.default_rng(3)
    values = rng.lognormal(np.log(5.0), 0.4, 40)
    censored = np.zeros(40, bool)
    frame = pd.DataFrame(
        {
            "element": "Cu",
            "method": "IC40A",
            "value_ppm": values,
            "censored": censored,
            "detection_limit_ppm": 0.5,
            "over_limit": False,
        }
    )
    assert element_fences(frame).threshold_ppm.iloc[0] > 0
    # Half the results below detection: the lower quartile is unknown, so no fence is drawn.
    censored[:20] = True
    frame = frame.assign(censored=censored, value_ppm=np.where(censored, np.nan, values))
    fenced = element_fences(frame).iloc[0]
    assert pd.isna(fenced.threshold_ppm) and "below detection" in fenced.reason


def _runs(tmp_path):
    from mining_pipeline.core.geochemistry.pxrf_campaign import process_campaign
    from mining_pipeline.engine.workflows.assay_process import execute
    from mining_pipeline.products import pxrf

    pxrf_root = tmp_path / "pxrf_inputs"
    pxrf_root.mkdir()
    pxrf.write_delivery(process_campaign(spec_for(pxrf_root)), tmp_path / "pxrf_run")
    execute(laboratory(tmp_path / "lab"), tmp_path / "assay_run")
    spec = tmp_path / "package.json"
    spec.write_text(
        json.dumps({"project": "Test", "epsg": 32649, "elements": ["Cu", "Mo", "Zn"]}),
        encoding="utf-8",
    )
    return spec


def test_the_package_draws_each_population_as_its_run_wrote_it(tmp_path):
    from mining_pipeline.engine.workflows.geochemistry_package import execute
    from mining_pipeline.products.geochemistry_package import read_assay_run, read_pxrf_run

    spec = _runs(tmp_path)
    result = execute(
        spec, tmp_path / "out", pxrf_run=tmp_path / "pxrf_run", assay_run=tmp_path / "assay_run"
    )
    assert result["populations"] == ["pxrf/area", "assay/soil"]
    facts = json.loads(
        (tmp_path / "out" / "package" / "Test_Geochemistry_Package_Facts.json").read_text(
            encoding="utf-8"
        )
    )
    sheets = [page["sheet"] for page in facts["pages"]]
    assert sheets[:2] == ["Summary", "Plan"] and sheets[-2:] == ["Methods", "Sources"]
    assert "assay_soil_Cu_Mo_Zn" in sheets and "assay_soil_QAQC" in sheets
    # The package's standard outputs lie beside its sheets.
    package = tmp_path / "out" / "package"
    index = json.loads(
        (package / "Test_Geochemistry_Package_Index.json").read_text(encoding="utf-8")
    )
    roles = {item["file"]: item["role"] for item in index["outputs"]}
    assert roles["Test_Geochemistry_Package.gpkg"] == "layers"
    assert roles["Test_Geochemistry_Package.qgz"] == "project"
    assert roles["Test_Geochemistry_Package_Sources.csv"] == "sources"
    assert roles["tables/fences.csv"] == "table"
    samples = gpd.read_file(package / "Test_Geochemistry_Package.gpkg", layer="samples_assay_soil")
    assert {"sample_id", "Cu_ppm", "Cu_censored", "Cu_anomalous"} <= set(samples.columns)
    assert len(samples) == len(read_assay_run(tmp_path / "assay_run")[0].samples)
    assert facts["populations"]["assay/soil"]["elements_mapped"] == ["Cu", "Mo", "Zn"]
    assert (tmp_path / "out" / "package" / "Test_Geochemistry_Package.pdf").stat().st_size > 0
    soil = read_assay_run(tmp_path / "assay_run")[0]
    observed = pd.read_csv(tmp_path / "assay_run" / "Assay_Observations.csv")
    assert int(soil.values.censored.sum()) == int(observed.censored.sum())
    assert soil.fence("Mo") == pytest.approx(
        pd.read_csv(tmp_path / "assay_run" / "Assay_Fences.csv")
        .set_index("element")
        .threshold_ppm["Mo"]
    )
    area = read_pxrf_run(tmp_path / "pxrf_run")[0]
    assert set(area.values.element) == {"Cu"} and area.method.startswith("pXRF")


def test_a_run_of_another_operation_is_refused(tmp_path):
    from mining_pipeline.products.geochemistry_package import read_assay_run

    (tmp_path / "Operation_Facts.json").write_text(
        json.dumps({"operation": "pxrf.process"}), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="not a assays.process run|not an assays.process run"):
        read_assay_run(tmp_path)


def test_the_operations_take_their_declared_settings_and_runs():
    from mining_pipeline.engine.phase_registry import operation_spec
    from mining_pipeline.products.geochemistry_package import PackageSpec

    package = operation_spec("geochemistry.package")
    assert package.native_keys == set(PackageSpec.model_fields)
    assert set(package.run_folder_inputs) == {"pxrf_run", "assay_run"}
    assays = operation_spec("assays.process")
    assert assays.input_keys == ("input_root", "pxrf_run")
    assert assays.run_folder_inputs == ("pxrf_run",)


def test_only_control_results_a_rule_judged_are_counted():
    from mining_pipeline.products.geochemistry_package import Population, _controls, _judged

    controls = pd.DataFrame(
        {
            "kind": ["crm", "crm", "crm", "blank", "blank", "blank", "blank"],
            "verdict": [
                "PASS", "NOT_CERTIFIED", "FAIL", "NON_DETECT", "ABOVE_CERTIFIED", "NO_CERTIFICATE",
                "UNASSESSABLE",
            ],
        }
    )  # fmt: skip
    population = Population(
        "assay/x",
        "X",
        "laboratory",
        "r1",
        pd.DataFrame(),
        pd.DataFrame(),
        _controls(controls),
        pd.DataFrame(),
    )
    assert _judged(population) == ("1 / 0 / 1", "1 / 1")
    unjudged = controls.assign(verdict=["NOT_CERTIFIED"] * 3 + ["NO_CERTIFICATE"] * 4)
    population.controls = _controls(unjudged)
    assert _judged(population) == ("-", "-")


def _results(**columns):
    base = {
        "element": "Cu",
        "method": "IC40A",
        "value_ppm": np.nan,
        "censored": False,
        "detection_limit_ppm": 0.5,
        "over_limit": False,
    }
    return pd.DataFrame(base | columns)


def test_a_bound_that_cannot_settle_the_fence_leaves_the_result_unknown():
    from mining_pipeline.core.geochemistry.assay_populations import screen_results

    fences = pd.DataFrame({"element": ["Cu"], "method": ["IC40A"], "threshold_ppm": [100.0]})
    results = _results(
        value_ppm=[150.0, 50.0, 80.0, 120.0, np.nan, np.nan],
        over_limit=[False, False, True, True, False, False],
        censored=[False, False, False, False, True, True],
        detection_limit_ppm=[0.5, 0.5, 0.5, 0.5, 5.0, 200.0],
    )
    screened = screen_results(results, fences)
    # above; below; over range at a ceiling under the fence; over range above it; below a low
    # limit; below a limit above the fence.
    assert screened.tolist() == [True, False, pd.NA, True, False, pd.NA]
    no_fence = fences.assign(threshold_ppm=np.nan)
    assert screen_results(results, no_fence).isna().all()


def test_each_method_of_an_element_gets_its_own_fence_and_none_crashes_the_run(tmp_path):
    from mining_pipeline.core.geochemistry.assay_populations import element_fences

    rng = np.random.default_rng(4)
    four_acid = _results(value_ppm=[*rng.lognormal(np.log(20.0), 0.4, 30), 900.0])
    aqua_regia = _results(method="IC10A", value_ppm=[*rng.lognormal(np.log(5.0), 0.4, 30), 300.0])
    fences = element_fences(pd.concat([four_acid, aqua_regia], ignore_index=True))
    assert fences[["element", "method"]].values.tolist() == [["Cu", "IC10A"], ["Cu", "IC40A"]]
    assert fences.threshold_ppm.notna().all()
    # Too few detections for any fence: every threshold is missing, and still a number column.
    sparse = element_fences(_results(value_ppm=[3.0, 4.0]))
    assert sparse.threshold_ppm.isna().all() and sparse.threshold_ppm.dtype == float


def test_the_package_counts_pairs_of_samples_and_only_controls_that_judge():
    from mining_pipeline.products.geochemistry_package import (
        Population,
        _controls,
        _duplicate_samples,
        _judged,
        _pairs,
    )

    controls = _controls(
        pd.DataFrame(
            {
                "kind": ["crm", "crm", "blank"],
                "verdict": ["PASS", "FAIL", "PASS"],
                "judges": [True, False, True],
            }
        )
    )
    pairs = _pairs(
        pd.DataFrame(
            {
                "original_id": ["S1", "S1", "S2"],
                "duplicate_id": ["D1", "D1", "D2"],
                "element": ["Cu", "Zn", "Cu"],
            }
        )
    )
    population = Population(
        "assay/x", "X", "laboratory", "r1", pd.DataFrame(), pd.DataFrame(), controls, pairs
    )
    # The failing reference material judges nothing (its level is within the limit's reach).
    assert _judged(population) == ("1 / 0 / 0", "1 / 0")
    assert _duplicate_samples(population) == 2
    assert set(pairs.comparison_kind) == {"field_duplicate"}


def test_a_run_folder_outside_the_sealed_layout_is_its_own_id(tmp_path, monkeypatch):
    from mining_pipeline.products.sheet_package import run_folder

    (tmp_path / "run").mkdir()
    (tmp_path / "run" / "Assay_Summary.json").write_text("{}", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert run_folder(Path("run"), "assays.process", "Assay_Summary.json")[1] == "run"
    with pytest.raises(ValueError, match="not a assays.process run: no Missing.json"):
        run_folder(Path("run"), "assays.process", "Missing.json")


def test_pxrf_is_compared_with_the_laboratory_on_the_samples_both_detected():
    from mining_pipeline.core.geochemistry.pxrf_accuracy import accuracy

    lab = pd.DataFrame(
        {
            "sample_id": [f"NU26-{n}-SS" for n in range(1, 13)],
            "element": "Cu",
            "method": "IC40A",
            "value_ppm": np.linspace(10.0, 120.0, 12),
            "censored": False,
            "over_limit": False,
        }
    )
    # The field reads 0.7 of the laboratory, spells one id differently and misses one sample.
    pxrf = lab.drop(columns=["method", "over_limit"]).assign(value_ppm=lab.value_ppm * 0.7)
    pxrf.loc[0, "sample_id"] = "nu26-1-ss"
    pxrf.loc[1, ["value_ppm", "censored"]] = [np.nan, True]
    row = accuracy(pxrf, lab).set_index("element").loc["Cu"]
    assert row.pairs == 11 and row.method == "IC40A"
    assert row.pxrf_over_laboratory == pytest.approx(0.7)
    assert row.within_window == 0.0 and row.within_window_after_factor == 1.0
    assert row.rank_correlation == pytest.approx(1.0)
    few = accuracy(pxrf.head(5), lab).set_index("element").loc["Cu"]
    # Four detected pairs of the first five (one was below detection) describe no relation.
    assert few.pairs == 4 and pd.isna(few.pxrf_over_laboratory)
    # A result over the method's range holds its ceiling, not a value, so it pairs with nothing.
    capped = lab.assign(over_limit=lab.index == 11)
    assert accuracy(pxrf, capped).pairs.tolist() == [10]
    # Two methods are compared each on its own scale, never pooled.
    second = lab.assign(method="FAA", value_ppm=lab.value_ppm * 2)
    both = accuracy(pxrf, pd.concat([lab, second])).set_index("method")
    assert both.pxrf_over_laboratory.to_dict() == pytest.approx({"FAA": 0.35, "IC40A": 0.7})
    with pytest.raises(ValueError, match="more than one result"):
        accuracy(pxrf, pd.concat([lab, lab.head(1)]))
    with pytest.raises(ValueError, match="no sample"):
        accuracy(pxrf.assign(sample_id="other"), lab)


def test_the_one_factor_share_is_measured_on_pairs_the_factor_was_not_fitted_to():
    from mining_pipeline.core.geochemistry.pxrf_accuracy import accuracy

    lab = pd.DataFrame(
        {
            "sample_id": [f"S{n}" for n in range(10)],
            "element": "Zn",
            "method": "IC40A",
            "value_ppm": 100.0,
            "censored": False,
        }
    )
    # Half the readings agree, half read 1.5 times: fitted on all ten, the factor (1.22) puts
    # the first half within 20 %; fitted on the other nine, it sits at 1.0 or 1.5 and puts none.
    pxrf = lab.drop(columns="method").assign(value_ppm=[100.0] * 5 + [150.0] * 5)
    row = accuracy(pxrf, lab).iloc[0]
    assert row.within_window == 0.5 and row.within_window_after_factor == 0.0


def test_an_assay_run_compares_each_population_with_the_pxrf_of_the_same_samples(tmp_path):
    from mining_pipeline.engine.workflows.assay_process import execute
    from mining_pipeline.products.geochemistry_package import (
        _accuracy_blocks,
        read_assay_run,
        write_package,
    )

    spec_path = laboratory(tmp_path / "lab")
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    spec["populations"][0]["pxrf_populations"] = ["field"]
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    first = execute(spec_path, tmp_path / "first")
    lab = pd.read_csv(tmp_path / "first" / "Assay_Observations.csv")
    copper = lab[(lab.element == "Cu") & ~lab.censored.astype(bool)]
    pxrf_run = tmp_path / "pxrf_run"
    pxrf_run.mkdir()
    pd.DataFrame(
        {
            "population": "field",
            "area": "Field",
            "sample_id": copper.sample_id,
            "easting": copper.easting,
            "northing": copper.northing,
            "instrument": "Bruker",
            "Cu_ppm": copper.value_ppm * 0.7,
            "Cu_raw": (copper.value_ppm * 0.7).map("{:.6g}".format),
        }
    ).to_csv(pxrf_run / "pXRF_samples.csv", index=False)
    assert first["populations"] == ["soil"]
    execute(spec_path, tmp_path / "out", pxrf_run=pxrf_run)
    table = pd.read_csv(tmp_path / "out" / "Assay_pXRF_Accuracy.csv").set_index("element")
    assert table.loc["Cu", "pxrf_population"] == "field"
    assert table.loc["Cu", "method"] == "IC40A"
    assert table.loc["Cu", "pxrf_over_laboratory"] == pytest.approx(0.7)
    soil = read_assay_run(tmp_path / "out")[0]
    assert set(soil.accuracy.element) == {"Cu"}
    # The run records which pXRF run its laboratory was compared with.
    assert soil.compared_with == "pxrf_run"
    for named, refusal in (
        (["absent"], "holds no population 'absent'"),
        (["field", "field"], "named more than once"),
    ):
        spec["populations"][0]["pxrf_populations"] = named
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        with pytest.raises(ValueError, match=refusal):
            execute(spec_path, tmp_path / "refused", pxrf_run=pxrf_run)
    spec["populations"][0]["pxrf_populations"] = ["field"]
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    readings = pd.read_csv(pxrf_run / "pXRF_samples.csv")
    readings.assign(sample_id="OTHER-" + readings.sample_id.astype(str)).to_csv(
        elsewhere / "pXRF_samples.csv", index=False
    )
    with pytest.raises(ValueError, match="soil against pXRF 'field': no sample"):
        execute(spec_path, tmp_path / "unmatched", pxrf_run=elsewhere)
    from types import SimpleNamespace

    from mining_pipeline.products.geochemistry_package import Population

    # A laboratory and a pXRF population may share an id; the pXRF column names the pXRF one.
    soil.key, soil.accuracy = "assay/field", soil.accuracy.assign(pxrf_population="field")
    field = Population(
        "pxrf/field", "Field (Bruker)", "pXRF", "r1", pd.DataFrame(), pd.DataFrame(),
        pd.DataFrame(), pd.DataFrame(),
    )  # fmt: skip
    context = SimpleNamespace(populations=[field, soil], spec=SimpleNamespace(elements=("Cu",)))
    rows = _accuracy_blocks(context)[0]  # ty: ignore[invalid-argument-type]
    assert rows[0][1:6] == ("Field (Bruker)", "Cu", "IC40A", str(len(copper)), "0.70")
    # The package draws the comparison only beside the pXRF run it was measured against.
    with pytest.raises(ValueError, match="compared with pXRF run pxrf_run, but the package draws"):
        write_package(tmp_path / "package", None, [field, soil])  # ty: ignore[invalid-argument-type]


def test_the_comparison_runs_onto_further_sheets_keeping_each_pair_together():
    from types import SimpleNamespace

    from mining_pipeline.products.geochemistry_package import ACCURACY_ROWS, _accuracy_pages

    elements = [f"E{n}" for n in range(50)]

    def compared(count: int, pxrf_population: str) -> pd.DataFrame:
        return pd.DataFrame(
            {"element": elements[:count], "method": "M", "pairs": 0,
             "pxrf_population": pxrf_population}
        )  # fmt: skip

    def pages(*blocks: pd.DataFrame) -> list[int]:
        population = SimpleNamespace(
            key="assay/lab", name="Lab", accuracy=pd.concat(blocks, ignore_index=True)
        )
        context = SimpleNamespace(populations=[population], spec=SimpleNamespace(elements=elements))
        return [len(page) for page in _accuracy_pages(context)]  # ty: ignore[invalid-argument-type]

    assert ACCURACY_ROWS == 36
    assert pages(compared(12, "a"), compared(12, "b"), compared(12, "c")) == [36]
    assert pages(compared(20, "a"), compared(20, "b")) == [20, 20]
    assert pages(compared(50, "a")) == [36, 14]


def test_identifiers_are_read_as_written(tmp_path):
    from mining_pipeline.products.geochemistry_package import read_pxrf_run

    pd.DataFrame(
        {
            "population": ["2026"], "area": ["Area"], "sample_id": ["0123"], "easting": [1.0],
            "northing": [2.0], "instrument": ["Bruker"], "Cu_ppm": [5.0], "Cu_raw": ["5"],
        }
    ).to_csv(tmp_path / "pXRF_samples.csv", index=False)  # fmt: skip
    population = read_pxrf_run(tmp_path)[0]
    assert population.key == "pxrf/2026"
    assert population.values.sample_id.tolist() == ["0123"]
