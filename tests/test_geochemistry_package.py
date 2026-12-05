"""Laboratory populations as a run of their own, and the package that draws them beside the pXRF."""

import json
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest

from mining_pipeline.products import sheet_tables
from tests.helpers.assays import laboratory
from tests.helpers.pxrf_campaign import spec_for


def _rule():
    from mining_pipeline.core.geochemistry.pxrf_accuracy import standard_rule

    return standard_rule()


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
    from mining_pipeline.engine.workflows.assay_process import execute, laboratory_results
    from mining_pipeline.products import pxrf

    pxrf_root = tmp_path / "pxrf_inputs"
    pxrf_root.mkdir()
    execute(laboratory(tmp_path / "lab"), tmp_path / "assay_run")
    # The laboratory analysed none of the pXRF samples, so the pXRF run holds every element out.
    data = process_campaign(spec_for(pxrf_root), laboratory_results(tmp_path / "assay_run"))
    pxrf.write_delivery(data, tmp_path / "pxrf_run")
    spec = tmp_path / "package.json"
    spec.write_text(
        json.dumps(
            {
                "project": "Test",
                "epsg": 32649,
                "elements": ["Cu", "Mo", "Zn"],
                "standard_exceptions": {"elements": "the elements the test runs hold"},
            }
        ),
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
    # The pXRF copper no laboratory result supports is kept in the samples layer but drawn on
    # no sheet and in no project layer, and the facts and gate table say why.
    assert area.excluded == {"Cu": "no laboratory result of the same samples"}
    assert facts["populations"]["pxrf/area"]["elements_mapped"] == []
    assert facts["populations"]["pxrf/area"]["elements_held_out"] == area.excluded
    assert not any(sheet.startswith("pxrf_area_") and "QAQC" not in sheet for sheet in sheets)
    held = gpd.read_file(package / "Test_Geochemistry_Package.gpkg", layer="samples_pxrf_area")
    assert "Cu_ppm" in held.columns
    gate = pd.read_csv(package / "tables" / "pxrf_element_gate.csv")
    assert gate.reason.tolist() == ["no laboratory result of the same samples"]
    assert "Runs assay_run, pxrf_run" in json.dumps(facts) or "assay_run" in facts["runs"]


def test_a_named_satellite_run_lies_faded_beneath_the_maps_and_the_project(tmp_path):
    from mining_pipeline.engine.workflows.geochemistry_package import execute
    from tests.helpers.natural_colour import CLEAR, satellite_run

    spec = _runs(tmp_path)
    satellite = satellite_run(tmp_path / "satellite-r1", west=599_500, north=5_401_000, cells=60,
                              cell=25.0)  # fmt: skip
    execute(
        spec, tmp_path / "out", pxrf_run=tmp_path / "pxrf_run",
        assay_run=tmp_path / "assay_run", satellite_run=satellite,
    )  # fmt: skip
    package = tmp_path / "out" / "package"
    facts = json.loads((package / "Test_Geochemistry_Package_Facts.json").read_text("utf-8"))
    assert facts["background"]["run_id"] == "satellite-r1"
    assert facts["background"]["scene"] == CLEAR
    layers = _index(package)["qgis_project"]["layers"]
    assert layers[-1]["group"] == "Background"
    assert layers[-1]["source"] == f"rasters/background_{CLEAR}.tif"
    assert (package / layers[-1]["source"]).is_file()
    assert [page["sheet"] for page in facts["pages"]][:2] == ["Summary", "Plan"]


def _table1(package: Path) -> pd.DataFrame:
    return pd.read_csv(
        package / "Test_Geochemistry_Package_JORC_Table1.csv", dtype=str, encoding="utf-8-sig"
    ).fillna("")


def _held(table: pd.DataFrame, criterion: str) -> str:
    return " ".join(table[table.criterion == criterion].statement)


def test_the_package_gathers_what_its_runs_record_under_each_criterion_of_table_1(tmp_path):
    from mining_pipeline.engine.workflows.geochemistry_package import execute
    from mining_pipeline.products import table1

    spec = _runs(tmp_path)
    execute(
        spec, tmp_path / "out", pxrf_run=tmp_path / "pxrf_run", assay_run=tmp_path / "assay_run"
    )
    package = tmp_path / "out" / "package"
    table = _table1(package)
    assert list(dict.fromkeys(table.criterion)) == [name for _, name in table1.CRITERIA]
    assert _roles(package)["Test_Geochemistry_Package_JORC_Table1.csv"] == "jorc table 1"
    # The table is a file of its own, not sheets of the PDF, which closes with Methods and Sources.
    facts = json.loads((package / "Test_Geochemistry_Package_Facts.json").read_text("utf-8"))
    sheets = [page["sheet"] for page in facts["pages"]]
    assert not any(sheet.startswith("Table1") for sheet in sheets)
    assert sheets[-2:] == ["Methods", "Sources"]
    # Each population's own records: its samples and register, its controls by material with
    # their verdicts, each batch's status, the laboratory's methods and the pXRF's insertions.
    sampling = _held(table, table1.SAMPLING)
    assert "60 routine samples located" in sampling and "register.xlsx" in sampling
    assert "2 samples" in sampling and "vanta.xlsx" in sampling
    quality = _held(table, table1.QUALITY)
    assert "reference material 999x (2 insertions): 8 results, 6 pass" in quality
    assert "blank 9z" in quality and "reference material 502d" in quality and "21f" in quality
    assert "UB000001: 3 passed, 1 not judged" in quality and "Mo by IC40M" in quality
    assert "laboratory replicates" in _held(table, table1.SUBSAMPLING)
    # The samples lie on a 50 m grid; the register places them in the package's coordinates.
    assert "nearest other one is 50 m" in _held(table, table1.SPACING)
    location = _held(table, table1.LOCATION)
    assert "EPSG:32649" in location and "5 as easting and northing" in location
    assert "Mo 3.69 (IC40M)" in _held(table, table1.AGGREGATION)
    assert "X1-SS, Z9-SS" in _held(table, table1.VERIFICATION)
    assert "Soil 60" in _held(table, table1.BALANCED)
    sources = table[table.criterion == table1.QUALITY].source
    assert any(source.endswith("Assay_QC_Batches.csv") for source in sources)
    for criterion in (table1.DRILLING, table1.SECURITY, table1.TENURE, table1.FURTHER):
        assert _held(table, criterion) == table1.NOT_HELD


def _roles(package: Path) -> dict[str, str]:
    index = json.loads((package / "Test_Geochemistry_Package_Index.json").read_text("utf-8"))
    return {item["file"]: item["role"] for item in index["outputs"]}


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
    assert set(package.run_folder_inputs) == {
        "pxrf_run",
        "assay_run",
        "zonation_run",
        "satellite_run",
    }
    assert set(package.input_keys) == set(package.run_folder_inputs)
    # The laboratory run comes first; the pXRF run is judged against it.
    assays = operation_spec("assays.process")
    assert assays.input_keys == ("input_root",) and assays.run_folder_inputs == ()
    pxrf = operation_spec("pxrf.process")
    assert pxrf.run_folder_inputs == ("assay_run",)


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
    # Buduunkhad's 2026 soils counted "1174 / 2 / 3" reference results (documents audit of 5
    # December 2026, N-L12): a count is written with its thousands separated.
    many = pd.DataFrame({"kind": ["crm"] * 1176 + ["blank"], "verdict": ["PASS"] * 1174
                         + ["FAIL"] * 2 + ["PASS"]})  # fmt: skip
    population.controls = _controls(many)
    assert _judged(population) == ("1,174 / 0 / 2", "1 / 0")


def test_an_element_panel_names_its_fence_or_why_it_has_none():
    """Nudengiin Khar's and Buduunkhad's element panels headed an element without a fence
    "fence -" (documents audit of 5 December 2026): a panel gives the fence, says each method has
    its own, or says briefly why the run screens against none."""

    from mining_pipeline.products.geochemistry_package import Population, _fence_words

    fences = pd.DataFrame(
        {
            "element": ["Cu", "Mo", "Mo", "Bi", "Pb", "Sn"],
            "method": ["IC40A", "IC40A", "AR", "IC40A", "IC40A", "IC40A"],
            "threshold_ppm": [120.0, 4.0, 2.5, np.nan, np.nan, np.nan],
            "reason": [
                "", "", "", "",
                "fence 23 ppm is at or above the observed maximum 18 ppm; no reading could "
                "exceed it",
                "background quartiles are below detection limits and cannot be estimated",
            ],
        }
    )  # fmt: skip
    empty = pd.DataFrame()
    population = Population("assay/soil_2025", "Soil 2025", "laboratory", "r1", empty, fences,
                            empty, empty)  # fmt: skip
    assert _fence_words(population, "Cu") == "fence 120"
    assert _fence_words(population, "Mo") == "fence by method"
    assert _fence_words(population, "Pb") == "fence above every result"
    assert _fence_words(population, "Sn") == "no fence: quartiles below detection"
    assert _fence_words(population, "Bi") == "no fence"
    assert _fence_words(population, "Au") == "no fence"


def test_a_zonation_that_read_no_hole_says_so():
    """Buduunkhad's zonation summary read "Drill holes: 0, with ." (documents audit of 5
    December 2026)."""

    from mining_pipeline.products.geochemistry_zonation import drill_words

    assert drill_words({}) == "No drill hole was read."
    assert drill_words({"holes": 0, "intervals_by_source": {}}) == "No drill hole was read."
    assert drill_words({"holes": 3}) == "Drill holes: 3."
    assert drill_words({"holes": 12, "intervals_by_source": {"core pXRF": 1508}}) == (
        "Drill holes: 12, with 1,508 intervals of core pXRF."
    )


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
    row = accuracy(pxrf, lab, rule=_rule()).set_index("element").loc["Cu"]
    assert row.pairs == 11 and row.method == "IC40A"
    assert row.pxrf_over_laboratory == pytest.approx(0.7)
    assert row.within_window == 0.0 and row.within_window_after_factor == 1.0
    assert row.rank_correlation == pytest.approx(1.0)
    few = accuracy(pxrf.head(5), lab, rule=_rule()).set_index("element").loc["Cu"]
    # Four detected pairs of the first five (one was below detection) describe no relation.
    assert few.pairs == 4 and pd.isna(few.pxrf_over_laboratory)
    # A result over the method's range holds its ceiling, not a value, so it pairs with nothing.
    capped = lab.assign(over_limit=lab.index == 11)
    assert accuracy(pxrf, capped, rule=_rule()).pairs.tolist() == [10]
    # Two methods are compared each on its own scale, never pooled.
    second = lab.assign(method="FAA", value_ppm=lab.value_ppm * 2)
    both = accuracy(pxrf, pd.concat([lab, second]), rule=_rule()).set_index("method")
    assert both.pxrf_over_laboratory.to_dict() == pytest.approx({"FAA": 0.35, "IC40A": 0.7})
    with pytest.raises(ValueError, match="more than one result"):
        accuracy(pxrf, pd.concat([lab, lab.head(1)]), rule=_rule())
    with pytest.raises(ValueError, match="no sample"):
        accuracy(pxrf.assign(sample_id="other"), lab, rule=_rule())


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
    row = accuracy(pxrf, lab, rule=_rule()).iloc[0]
    assert row.within_window == 0.5 and row.within_window_after_factor == 0.0


def test_a_pxrf_population_is_compared_with_the_laboratory_of_the_same_samples(tmp_path):
    from types import SimpleNamespace

    from mining_pipeline.core.geochemistry.pxrf_accuracy import judge_population
    from mining_pipeline.engine.workflows.assay_process import execute, laboratory_results
    from mining_pipeline.products.geochemistry_package import (
        Population,
        _accuracy_blocks,
        read_assay_run,
        write_package,
    )

    first = execute(laboratory(tmp_path / "lab"), tmp_path / "assay_run")
    assert first["populations"] == ["soil"]
    lab = laboratory_results(tmp_path / "assay_run")
    assert lab.run_id == "assay_run"
    observed = lab.observations
    copper = observed[(observed.element == "Cu") & ~observed.censored.astype(bool)]
    readings = pd.DataFrame(
        {
            "sample_id": copper.sample_id,
            "element": "Cu",
            "value_ppm": copper.value_ppm * 0.7,
            "censored": False,
        }
    )
    compared, gate = judge_population(
        readings, lab, ("soil",), ["Cu"], rule=_rule(), pxrf_population="field"
    )
    row = compared.set_index("element").loc["Cu"]
    assert row.laboratory_population == "soil" and row.method == "IC40A"
    assert row.pxrf_over_laboratory == pytest.approx(0.7) and row.r2 == pytest.approx(1.0)
    assert bool(gate.passes.iloc[0])
    with pytest.raises(ValueError, match="holds no population 'absent'"):
        judge_population(readings, lab, ("absent",), ["Cu"], rule=_rule(), pxrf_population="f")
    elsewhere = readings.assign(sample_id="OTHER-" + readings.sample_id.astype(str))
    with pytest.raises(ValueError, match="'field' against soil: no sample"):
        judge_population(elsewhere, lab, ("soil",), ["Cu"], rule=_rule(), pxrf_population="field")
    # A laboratory and a pXRF population may share an id; the laboratory column names the
    # laboratory one.
    soil = read_assay_run(tmp_path / "assay_run")[0]
    soil.key = "assay/field"
    field = Population(
        "pxrf/field", "Field (Bruker)", "pXRF", "r1", pd.DataFrame(), pd.DataFrame(),
        pd.DataFrame(), pd.DataFrame(), accuracy=compared.assign(laboratory_population="field"),
        compared_with="assay_run", gate=gate,
    )  # fmt: skip
    context = SimpleNamespace(populations=[field, soil], spec=SimpleNamespace(elements=("Cu",)))
    rows = _accuracy_blocks(context)[0]  # ty: ignore[invalid-argument-type]
    assert rows[0][:6] == (soil.name, "Field (Bruker)", "Cu", "IC40A", str(len(copper)), "0.70")
    assert rows[0][-2:] == ("1.00", "used")
    # An r whose confidence interval spans the gate's level is marked on the sheet.
    field.accuracy = field.accuracy.assign(r=0.72, marginal=True)
    assert _accuracy_blocks(context)[0][0][-2] == "0.72*"  # ty: ignore[invalid-argument-type]
    # The package draws the comparison only beside the laboratory run it was measured against.
    soil.run_id = "another_assay_run"
    with pytest.raises(ValueError, match="compared with assay run assay_run, but the package"):
        write_package(tmp_path / "package", None, [field, soil])  # ty: ignore[invalid-argument-type]


def test_table_1_states_each_comparison_s_r_with_its_interval_and_says_where_it_is_marginal():
    from types import SimpleNamespace

    from mining_pipeline.products import table1

    accuracy = pd.DataFrame(
        [
            {
                "laboratory_population": "soil", "element": "Cu", "method": "IC40A", "pairs": 12,
                "pxrf_over_laboratory": 0.9, "within_window": 0.5,
                "within_window_after_factor": 0.75, "rank_correlation": 0.8,
                "regression_scale": "log10", "r": 0.72, "r2": 0.5184, "r_low": 0.25,
                "r_high": 0.92, "marginal": True,
            }
        ]
    )  # fmt: skip
    population = SimpleNamespace(name="Field", accuracy=accuracy, compared_with="assay_run")
    (row,) = table1._accuracy(population, "pxrf.process run r1", ["Cu"], {})
    assert "r 0.72 (r2 0.52, 95 % interval 0.25 to 0.92) on logarithms, marginal" in row.statement
    # A run made before the interval was recorded states r alone.
    population.accuracy = accuracy.drop(columns=["r_low", "r_high", "marginal"])
    (row,) = table1._accuracy(population, "pxrf.process run r1", ["Cu"], {})
    assert row.statement.endswith("r 0.72 (r2 0.52) on logarithms.")


def test_the_comparison_runs_onto_further_sheets_keeping_each_pair_together():
    from types import SimpleNamespace

    from mining_pipeline.products.geochemistry_package import (
        ACCURACY_ROOM,
        ACCURACY_SIZE,
        _accuracy_pages,
        _spanned,
    )

    elements = [f"E{n}" for n in range(50)]

    def compared(count: int, laboratory: str) -> pd.DataFrame:
        return pd.DataFrame(
            {"element": elements[:count], "method": "M", "pairs": 0,
             "laboratory_population": laboratory}
        )  # fmt: skip

    def pages(*blocks: pd.DataFrame) -> list[list[tuple[str, ...]]]:
        population = SimpleNamespace(
            key="pxrf/field", name="Field", accuracy=pd.concat(blocks, ignore_index=True),
            excluded={},
        )  # fmt: skip
        context = SimpleNamespace(populations=[population], spec=SimpleNamespace(elements=elements))
        return _accuracy_pages(context)  # ty: ignore[invalid-argument-type]

    def counts(*blocks: pd.DataFrame) -> list[int]:
        return [len(page) for page in pages(*blocks)]

    # A sheet holds what 36 rows of one line take under a heading of one.
    line = sheet_tables.table_line(ACCURACY_SIZE)
    assert line * (1 + sheet_tables.HEADING_GAP + 36) == pytest.approx(ACCURACY_ROOM)
    assert counts(compared(12, "a"), compared(12, "b"), compared(12, "c")) == [36]
    assert counts(compared(20, "a"), compared(20, "b")) == [20, 20]
    assert counts(compared(50, "a")) == [36, 14]
    # A laboratory population's long name is written once down its rows, a line to a row, so
    # its rows stay one line each and the sheet still holds them all.
    name = "Accredited laboratory four-acid digest with ICP-MS finish, 2026 resampling"
    (page,) = pages(compared(10, name))
    spanned = _spanned(page)
    assert page[0][0].count("\n") >= 1
    assert all(cell.count("\n") == 0 for row in spanned for cell in row)
    assert " ".join(row[0] for row in spanned if row[0]) == page[0][0].replace("\n", " ")
    assert [row[2] for row in spanned] == elements[:10]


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


def _index(package: Path) -> dict:
    return json.loads((package / "Test_Geochemistry_Package_Index.json").read_text("utf-8"))


def test_a_zonation_run_is_drawn_as_a_section_of_the_package(tmp_path, monkeypatch):
    import rasterio

    from mining_pipeline.engine.workflows.geochemistry_package import execute
    from mining_pipeline.products import package_outputs
    from tests.helpers.sheets import a4_landscape, record
    from tests.helpers.zonation import zonation_run

    panels = record(monkeypatch)
    spec = _runs(tmp_path)
    zonation = zonation_run(tmp_path)
    result = execute(spec, tmp_path / "out", pxrf_run=tmp_path / "pxrf_run", zonation_run=zonation)
    assert result["zonation"] == "zonation_run" and "zonation_run" in result["runs"]
    package = tmp_path / "out" / "package"
    facts = json.loads((package / "Test_Geochemistry_Package_Facts.json").read_text("utf-8"))
    sheets = [page["sheet"] for page in facts["pages"]]
    section = [name for name in sheets if name.startswith("Zonation")]
    assert section == [
        "Zonation_Summary", "Zonation_soil_Index", "Zonation_soil_Cu_Zn",
        "Zonation_soil_Cu_Zn_Variance", "Zonation_soil_Zn_Pb", "Zonation_soil_Zn_Pb_Variance",
    ]  # fmt: skip
    # The section follows the populations and the report still closes with its sources.
    assert sheets.index("Zonation_Summary") > sheets.index("Plan")
    assert sheets[-2:] == ["Methods", "Sources"]
    assert facts["zonation"]["surfaces"] == {"soil": ["Cu_Zn", "Zn_Pb"]}
    # Every map and inset takes its whole panel, whatever the shape of the population's grid,
    # and every page is A4 landscape.
    assert not [(p.sheet, p.title) for p in panels if p.equal and p.shrunk]
    # A P50's relative kriging variance has a map of its own the size of the P50's, so each of
    # its cells gets the pixels the P50's do; as an inset a 12 m cell got less than one.
    maps = {p.sheet: p.drawn for p in panels if p.equal and "Zonation_soil_Cu_Zn" in p.sheet}
    p50 = next(box for sheet, box in maps.items() if sheet.endswith("_Zonation_soil_Cu_Zn.png"))
    variance = next(box for sheet, box in maps.items() if sheet.endswith("_Cu_Zn_Variance.png"))
    assert variance[2:] == pytest.approx(p50[2:])
    assert a4_landscape(package / "Test_Geochemistry_Package.pdf")
    # Each grid is the run's own, cell for cell, on the colours of its sheet.
    cells = gpd.read_file(zonation / "T_Geochemical_Zonation.gpkg", layer="soil_grid")
    cell = cells.iloc[len(cells) // 3]
    with rasterio.open(package / "rasters" / "zonation_soil_Cu_Zn_p50.tif") as grid:
        (value,) = next(grid.sample([(cell.easting, cell.northing)]))
    assert value == pytest.approx(cell.Cu_Zn_p50, rel=1e-5)
    records = {layer["title"]: layer for layer in _index(package)["qgis_project"]["layers"]}
    p50 = records["Soil, Vanta: Cu/Zn P50"]
    assert p50["group"] == "Zonation" and p50["source"] == "rasters/zonation_soil_Cu_Zn_p50.tif"
    assert package_outputs.raster_style(p50["raster_style"]).color_scale.normalization == "log"
    index = package_outputs.raster_style(records["Soil, Vanta: proximity index"]["raster_style"])
    assert index.minimum == pytest.approx(-index.maximum)
    variance = records["Soil, Vanta: Cu/Zn relative kriging variance"]["raster_style"]
    assert (variance["minimum"], variance["maximum"]) == (0.0, 1.0)
    # The arrows, highs and samples are layers of the package's GeoPackage, styled.
    layers = set(gpd.list_layers(package / "Test_Geochemistry_Package.gpkg").name)
    assert {"zonation_vectors_soil", "zonation_highs_soil", "zonation_samples_soil"} <= layers
    zoned = [layer for layer in records.values() if layer["group"] == "Zonation"]
    assert all(layer["qml"] or layer["raster_style"] for layer in zoned)
    assert records["Soil, Vanta: proximity index highs"]["label"] == "rank"
    highs = pd.read_csv(package / "tables" / "zonation_index_highs.csv")
    summary = json.loads((zonation / "T_Geochemical_Zonation_Summary.json").read_text("utf-8"))
    stated = summary["surface"][0]["vectors"]["proximity_index"]["highs"]
    assert highs["rank"].tolist() == [high["rank"] for high in stated]
    surfaces = pd.read_csv(package / "tables" / "zonation_surfaces.csv")
    assert surfaces.quantity.tolist() == ["Cu_Zn", "Zn_Pb"]
    # The project lists the populations, then the zonation (this package draws no outlines).
    groups = list(dict.fromkeys(layer["group"] for layer in records.values()))
    assert groups == ["Area", "Zonation"]


def test_a_zonation_map_names_its_areas_once_its_lines_are_drawn():
    """The zonation's maps named their areas as the map panel was opened, before the surface's
    contour lines, which then ran under the names (documents audit of 5 December 2026). A
    zonation map opens without names and names its areas once drawn, off its lines."""

    from types import SimpleNamespace
    from typing import Any, cast

    from matplotlib.text import Text
    from shapely.geometry import LineString, box

    from mining_pipeline.products import geochemistry_zonation, map_sheets

    area = box(272_500.0, 5_011_500.0, 273_500.0, 5_012_500.0)
    run = cast(
        Any, SimpleNamespace(traces=pd.DataFrame(), trench_lines=pd.DataFrame(), hole_sources={})
    )
    layout = geochemistry_zonation.zonation_layout(
        "P", epsg=32647, run=run, boundary=[], areas=[("Zuun", area)], shade=lambda frame: None
    )
    figure = map_sheets.new_sheet()
    frame = (271_000.0, 275_000.0, 5_010_000.0, 5_014_000.0)
    axes = layout.map_axes(figure, (0.05, 0.09, 0.5, 0.8), frame, True)
    assert "Zuun" not in [text.get_text() for text in axes.texts]
    # A contour just over the outline, where the name is tried first.
    contour = LineString([(271_500.0, 5_012_600.0), (274_500.0, 5_012_600.0)])
    map_sheets.draw_lines(axes, contour, colour="#7a0019", width=1.4, halo="#202020")
    layout.name_areas(axes)
    (name,) = [text for text in axes.texts if text.get_text() == "Zuun"]
    figure.canvas.draw()
    corners = Text.get_window_extent(name, figure.canvas.get_renderer()).get_points()
    (x0, y0), (x1, y1) = axes.transData.inverted().transform(corners)
    assert not box(x0, y0, x1, y1).intersects(contour)


def test_the_zonation_is_contoured_between_its_cell_centres_at_the_standards_levels(tmp_path):
    """Each population's surfaces and proximity index are contoured between their cell centres:
    a P50 at the median and 90th percentile of its own mapped cells, the index at 0 and its
    quantiles above 0. The lines enter no unmapped cell, are styled tables of the package's and
    the zonation's own GeoPackage, and the sheets record what they drew."""

    import shapely
    from rasterio.features import shapes
    from shapely.geometry import shape

    from mining_pipeline.engine.workflows.geochemistry_package import execute
    from mining_pipeline.products import between_centres, zonation_sheets
    from mining_pipeline.products.geochemistry_zonation import read_zonation_run
    from tests.helpers.zonation import zonation_run

    spec = _runs(tmp_path)
    zonation = zonation_run(tmp_path)
    execute(spec, tmp_path / "out", pxrf_run=tmp_path / "pxrf_run", zonation_run=zonation)
    run = read_zonation_run(zonation)
    population, surface = run.mapped[0]
    lines = zonation_sheets.surface_contours(population, surface)
    p50 = np.flipud(surface.layers["p50"])
    mapped = p50[np.isfinite(p50)]
    quantiles = between_centres.display_standard().zonation.cell_quantiles
    assert [line.level for line in lines] == pytest.approx(
        [float(np.quantile(mapped, q)) for q in quantiles]
    )
    assert [line.rule for line in lines] == ["median", "90th percentile"]
    transform = zonation_sheets.grid_transform(population)
    area = shapely.union_all(
        [shape(g) for g, v in shapes(np.isfinite(p50).astype("uint8"), transform=transform) if v]
    )
    for line in lines:
        assert area.buffer(1e-6).contains(line.geometry)
    index = zonation_sheets.index_contours(population)
    assert index and index[0].level == 0.0 and all(line.level > 0 for line in index[1:])
    package = tmp_path / "out" / "package" / "Test_Geochemistry_Package.gpkg"
    table = gpd.read_file(package, layer="zonation_contours_soil")
    assert set(table.key) == {line.key for line in [*index, *lines]} | {
        line.key for line in zonation_sheets.surface_contours(population, run.mapped[1][1])
    }
    styled = set(gpd.read_file(package, layer="layer_styles").f_table_name)
    assert "zonation_contours_soil" in styled
    # The zonation's own GeoPackage holds the same lines.
    own = gpd.read_file(zonation / "T_Geochemical_Zonation.gpkg", layer="soil_contours")
    assert set(own.key) == set(table.key)
    facts = json.loads(
        (tmp_path / "out" / "package" / "Test_Geochemistry_Package_Facts.json").read_text("utf-8")
    )
    assert "Drawn between cell centres" in json.dumps(facts)
    # A reader is told how the map is drawn, not who chose it when.
    assert "owner" not in json.dumps(facts)


def test_a_population_without_an_index_draws_no_index_and_steers_none(tmp_path):
    from mining_pipeline.products import geochemistry_zonation as section
    from tests.helpers.zonation import zonation_run, zonation_spec

    one = zonation_spec()["quantities"][:1]
    run = section.read_zonation_run(zonation_run(tmp_path, quantities=one))
    # The run lists its one signed quantity as the index's, but one is too few for an index.
    assert run.populations[0].index_quantities == ("Cu_Zn",) and run.indexed() == []
    assert section._surface_rows(run).in_index.tolist() == [False]
    assert section._high_rows(run).empty
    names = [sheet.name for sheet in section.zonation_sheets(run, None, project="Test")]  # ty: ignore[invalid-argument-type]
    assert names == ["Zonation_Summary", "Zonation_soil_Cu_Zn", "Zonation_soil_Cu_Zn_Variance"]


def test_the_zonation_summary_names_each_population_whole_and_explains_only_what_it_drew(
    tmp_path,
):
    from dataclasses import replace

    from mining_pipeline.products import geochemistry_zonation as section
    from tests.helpers.zonation import zonation_run

    run = section.read_zonation_run(zonation_run(tmp_path))
    long = "Buduunkhad soil, Vanta pXRF (8-11 June 2026, the 50 x 25 m grid of the south block)"
    run = replace(run, populations=[replace(p, label=long) for p in run.populations])

    def texts(zonation):
        figure = section._summary_sheet(zonation, "Test")
        return [" ".join(text.get_text().split()) for text in figure.texts]

    # The population is named whole on every row it heads, and no cell is cut.
    drawn = texts(run)
    assert drawn.count(long) == len(section._surface_rows(run)) + len(section._high_rows(run))
    assert not [text for text in drawn if text.endswith("...")]
    # A run that read no hole says so, and does not explain an intrusion-affinity table it
    # does not have; one that screened holes explains it.
    assert "No drill hole was read." in drawn
    assert not [text for text in drawn if "Intrusion affinity counts" in text]
    assert [text for text in texts(_with_holes(run)) if "Intrusion affinity counts" in text]


def test_the_package_summary_names_each_population_and_method_whole(tmp_path):
    """Buduunkhad's geochemistry summary cut its populations to "Soil, 8-11 June 2026 (Olympus
    Vanta 840502, Geo..." and their methods likewise (documents audit of 5 December 2026,
    NU-L8): both tables wrap a long name instead."""

    from dataclasses import replace

    import matplotlib.pyplot as plt

    from mining_pipeline.products import geochemistry_package as package

    spec = package.PackageSpec.model_validate_json(_runs(tmp_path).read_text(encoding="utf-8"))
    long = "2026 hand specimens, штуф (SGS GE_ICP40Q12, GE_IMS40Q12, FAA303 and the 2025 repeats)"
    soil = replace(package.read_assay_run(tmp_path / "assay_run")[0], name=long)
    context = package._Context(
        spec=spec, populations=[soil], boundary=[], areas=[], shade=None,  # ty: ignore[invalid-argument-type]
        colours={}, created="2026-12-05",
    )  # fmt: skip
    figure = package._summary_sheet(context)
    drawn = [" ".join(text.get_text().split()) for text in figure.texts]
    plt.close(figure)
    assert drawn.count(long) == 2
    assert not [text for text in drawn if text.endswith("...")]


def test_an_element_panel_counts_its_results_above_its_map_not_on_it(tmp_path):
    """Buduunkhad's element panels wrote "26 detected, 0 below detection" in the map's lower
    right, where the licence boundary and the areas' outlines ran through it (the documents
    re-audit of 5 December 2026): the counts now stand between the heading and the map."""

    import matplotlib.pyplot as plt

    from mining_pipeline.products import geochemistry_package as package

    spec = package.PackageSpec.model_validate_json(_runs(tmp_path).read_text(encoding="utf-8"))
    soil = package.read_assay_run(tmp_path / "assay_run")[0]

    class Shade:
        credit = ""

        def __call__(self, frame):
            return None

    context = package._Context(
        spec=spec, populations=[soil], boundary=[], areas=[], shade=Shade(),  # ty: ignore[invalid-argument-type]
        colours={}, created="2026-12-05",
    )  # fmt: skip
    figure = package._element_sheet(context, soil, ["Cu", "Mo"])
    renderer = figure.canvas.get_renderer()
    maps = [axes for axes in figure.axes if axes.get_title(loc="left")]
    assert len(maps) == 2
    for axes in maps:
        (counts,) = [text for text in axes.texts if "below detection" in text.get_text()]
        seen, frame = counts.get_window_extent(renderer), axes.get_window_extent(renderer)
        heading = axes._left_title
        assert frame.y1 <= seen.y0
        assert seen.y1 <= heading.get_window_extent(renderer).y0
    plt.close(figure)


def test_without_a_zonation_run_the_package_draws_no_zonation(tmp_path):
    from mining_pipeline.engine.workflows.geochemistry_package import execute

    spec = _runs(tmp_path)
    result = execute(spec, tmp_path / "out", pxrf_run=tmp_path / "pxrf_run")
    assert "zonation" not in result
    package = tmp_path / "out" / "package"
    facts = json.loads((package / "Test_Geochemistry_Package_Facts.json").read_text("utf-8"))
    assert "zonation" not in facts
    assert not any(page["sheet"].startswith("Zonation") for page in facts["pages"])
    assert not (package / "rasters").exists()
    assert sorted(path.stem for path in (package / "tables").glob("*.csv")) == [
        "controls", "duplicates", "fences", "populations", "pxrf_element_gate",
        "pxrf_vs_laboratory",
    ]  # fmt: skip
    assert (
        _held(_table1(package), "Other substantive exploration data") == "Not held in this package."
    )
    assert {layer["group"] for layer in _index(package)["qgis_project"]["layers"]} <= {
        "Area", "Outlines"
    }  # fmt: skip


def _with_holes(run):
    """``run`` with three drilled holes, their medians and a screened affinity table."""

    from dataclasses import replace

    holes = ("H1", "H2", "H3")
    collars = {
        "H1": (600300.0, 5400300.0),
        "H2": (600600.0, 5400600.0),
        "H3": (600900.0, 5400200.0),
    }
    rows = []
    for hole in holes:
        east, north = collars[hole]
        for depth, source, label in ((5.0, "core", "core pXRF"), (15.0, "lab", "lab")):
            rows.append(
                {"hole_id": hole, "source": source, "label": label, "sample_id": f"{hole}-{depth}",
                 "mid_m": depth, "from_m": depth - 1, "to_m": depth + 1, "reread": 0,
                 "instrument": "Vanta" if source == "core" else None, "easting": east,
                 "northing": north, "elevation": 1000.0 - depth, "log_class": "granodiorite",
                 "Cu_Zn_value": 0.5 + depth / 20, "Cu_Zn_state": "measured",
                 "Zn_Pb_value": 2.0, "Zn_Pb_state": "measured"}
            )  # fmt: skip
    drilled = pd.DataFrame(rows)
    summary = pd.DataFrame(
        [
            {"hole_id": hole, "source": label, "intervals": 1, "from_m": 4.0, "to_m": 16.0,
             "collar_easting": collars[hole][0], "collar_northing": collars[hole][1],
             "Cu_Zn_measured": 1, "Cu_Zn_median": 0.6 + 0.1 * n, "Zn_Pb_measured": 1,
             "Zn_Pb_median": 2.0}
            for n, hole in enumerate(holes)
            for label in ("core pXRF", "lab")
        ]
    )  # fmt: skip
    traces = pd.DataFrame(
        {
            "hole_id": list(holes),
            "collar_easting": [collars[h][0] for h in holes],
            "collar_northing": [collars[h][1] for h in holes],
            "path": [[list(collars[h]), [collars[h][0], collars[h][1] + 50.0]] for h in holes],
        }
    )
    affinity = drilled[drilled.source.eq("core")][
        ["hole_id", "sample_id", "from_m", "to_m", "log_class", "easting", "northing"]
    ].assign(
        as_read_affinity=["Cu-Mo", "Cu-Mo", "neither"],
        corrected_affinity=["Cu-Mo", "neither", "neither"],
        as_read_K_Rb=[200.0, 210.0, 140.0],
        as_read_Rb_Sr=[0.2, 0.1, 1.5],
        as_read_Sr_Y=[90.0, 80.0, 10.0],
    )
    ratios = {
        "K_Rb": {"level": 150.0, "side": "below", "points_to": "Sn-W"},
        "Rb_Sr": {"level": 1.0, "side": "above", "points_to": "Sn-W"},
        "Sr_Y": {"level": 35.0, "side": "above", "points_to": "Cu-Mo"},
    }
    classes = ("Cu-Mo", "Sn-W", "mixed", "neither", "indeterminate")
    by_hole = {
        hole: {
            "intervals": 1, "from_m": 4.0, "to_m": 6.0,
            "as_read": {k: int(k == value) for k in classes},
            "corrected": {k: int(k == fixed) for k in classes},
            "median_ratios": {"Sr_Y": sr_y},
        }
        for hole, value, fixed, sr_y in zip(
            holes, affinity.as_read_affinity, affinity.corrected_affinity, affinity.as_read_Sr_Y,
            strict=True,
        )
    }  # fmt: skip
    statement = {
        "screened_intervals": 3,
        "intervals_by_class": {"granodiorite": 3},
        "core_pxrf_not_screened": {},
        "as_read": {"verdict": "2 of 3 read Cu-Mo", "ratios": ratios},
        "corrected": {"verdict": "2 of 3 read neither"},
        "by_hole": by_hole,
    }
    return replace(
        run,
        drilled=drilled,
        hole_summary=summary,
        traces=traces,
        affinity=affinity,
        summary=run.summary | {"affinity": statement},
        hole_sources={"core": {"label": "core pXRF", "kind": "pxrf"},
                      "lab": {"label": "lab", "kind": "laboratory"}},
    )  # fmt: skip


def test_the_section_draws_the_holes_in_plan_and_down_the_holes(tmp_path):
    from mining_pipeline.products.geochemistry_package import PackageSpec, write_package
    from mining_pipeline.products.geochemistry_zonation import read_zonation_run
    from tests.helpers.zonation import zonation_run

    run = _with_holes(read_zonation_run(zonation_run(tmp_path)))
    _runs(tmp_path)
    from mining_pipeline.products.geochemistry_package import read_pxrf_run

    spec = PackageSpec(project="Test", epsg=32649, elements=("Cu",))
    facts = write_package(
        tmp_path / "out", spec, read_pxrf_run(tmp_path / "pxrf_run"), zonation=run
    )
    sheets = [page["sheet"] for page in facts["pages"]]
    assert {
        "Zonation_Hole_Medians", "Zonation_Downhole_Cu_Zn", "Zonation_Downhole_Zn_Pb",
        "Zonation_Intrusion_Affinity",
    } <= set(sheets)  # fmt: skip
    package = tmp_path / "out" / "package"
    medians = gpd.read_file(
        package / "Test_Geochemistry_Package.gpkg", layer="zonation_hole_medians"
    )
    assert sorted(set(medians.hole_id)) == ["H1", "H2", "H3"]
    assert {"zonation_affinity", "zonation_hole_traces"} <= set(
        gpd.list_layers(package / "Test_Geochemistry_Package.gpkg").name
    )
    by_hole = pd.read_csv(package / "tables" / "zonation_affinity_by_hole.csv")
    assert by_hole["as_read_Cu-Mo"].tolist() == [1, 1, 0]
    # Table 1 gives the zonation's surfaces, the holes it draws with their collars and the logged
    # classes its affinity screen read.
    table = _table1(package)
    assert "Cu/Zn" in _held(table, "Other substantive exploration data")
    assert "H1 (600,300 E, 5,400,300 N)" in _held(table, "Drill hole information")
    assert "3 granodiorite" in _held(table, "Logging")


def test_the_zonation_layers_travel_to_the_licence_project(tmp_path):
    from mining_pipeline.engine.workflows.geochemistry_package import execute
    from mining_pipeline.products import licence_project
    from tests.helpers.zonation import zonation_run

    spec = _runs(tmp_path)
    execute(
        spec, tmp_path / "out", pxrf_run=tmp_path / "pxrf_run", zonation_run=zonation_run(tmp_path)
    )
    package = licence_project.read_package(tmp_path / "out")
    boundary = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=gpd.points_from_xy([600000.0], [5400000.0]).buffer(3000.0), crs=32649
    )
    facts = licence_project.write_licence_project(
        tmp_path / "licence",
        licence_project.LicenceProjectSpec(project="Test", epsg=32649, boundary="licence.shp"),
        [package], run_ids=["geochem-r1"], boundary=boundary, areas=[], terrain=None,
        provenance=([], []),
    )  # fmt: skip
    assert facts
    folder = tmp_path / "licence" / licence_project.FOLDER
    index = json.loads((folder / "Test_Licence_Index.json").read_text("utf-8"))
    zoned = [layer for layer in index["qgis_project"]["layers"] if "Zonation" in layer["group"]]
    sources = {layer["source"].partition("|")[0] for layer in zoned}
    stem = "data/Test_Geochemistry_Package"
    assert f"{stem}/rasters/zonation_soil_proximity_index.tif" in sources
    assert f"{stem}/Test_Geochemistry_Package.gpkg" in sources
    assert all(layer["group"][0] == "Geochemistry" for layer in zoned)
    assert (folder / stem / "rasters" / "zonation_soil_Cu_Zn_p50.tif").is_file()
