"""Laboratory populations as a run of their own, and the package that draws them beside the pXRF."""

import json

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
    assert set(molybdenum[molybdenum.anomalous.astype(bool)].sample_id) == set(
        molybdenum[molybdenum.value_ppm > fence].sample_id
    )
    assert not molybdenum[molybdenum.censored].anomalous.astype(bool).any()
    # An element the controls could not fence says why and marks nothing.
    assert pd.isna(fences.threshold_ppm["Au"])
    assert "detection" in str(fences.loc["Au", "reason"])
    for name in TABLES:
        assert set(pd.read_csv(out / f"Assay_{name}.csv").population) == {"soil"}
    summary = json.loads((out / "Assay_Summary.json").read_text(encoding="utf-8"))
    assert summary["populations"]["soil"]["fences"]["Mo"]["threshold_ppm"] == pytest.approx(fence)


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
    assert sheets[:2] == ["Summary", "Plan"]
    assert "assay_soil_Cu_Mo_Zn" in sheets and "assay_soil_QAQC" in sheets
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
    assert operation_spec("assays.process").input_keys == ("input_root",)


def test_only_control_results_a_rule_judged_are_counted():
    from mining_pipeline.products.geochemistry_package import Population, _judged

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
        "assay/x", "X", "laboratory", "r1", pd.DataFrame(), pd.DataFrame(), controls, pd.DataFrame()
    )
    assert _judged(population) == ("1 / 0 / 1", "1 / 1")
    unjudged = controls.assign(verdict=["NOT_CERTIFIED"] * 3 + ["NO_CERTIFICATE"] * 4)
    population.controls = unjudged
    assert _judged(population) == ("-", "-")
