"""A pXRF element reaches fences, maps, indices and evidence only where the laboratory results of
the same samples support it (US EPA Method 6200, the company processing standard's rule)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.geochemistry import pxrf_accuracy as gate
from tests.helpers.laboratory import laboratory_run, results

RULE = gate.GateRule(minimum_pairs=10, minimum_r2=0.7, log_transform_span=10.0, basis="test")


def _pairs(laboratory: np.ndarray, reading: np.ndarray, element: str = "Cu"):
    ids = [f"S{n}" for n in range(len(laboratory))]
    lab = pd.DataFrame(
        {
            "sample_id": ids,
            "element": element,
            "method": "IC40A",
            "value_ppm": laboratory,
            "censored": False,
        }
    )
    pxrf = lab.drop(columns="method").assign(value_ppm=reading)
    return pxrf, lab


def test_the_shipped_standard_holds_the_rule_with_its_reference():
    rule = gate.standard_rule()
    assert (rule.minimum_pairs, rule.minimum_r2, rule.log_transform_span) == (10, 0.7, 10.0)
    assert any("Method 6200" in reference for reference in rule.references)


def test_the_line_is_fitted_to_logarithms_only_where_the_laboratory_spans_an_order_of_magnitude():
    # Values from 10 to 1,000 ppm read with a constant factor: on logarithms the line is exact.
    wide = np.geomspace(10.0, 1000.0, 12)
    row = gate.accuracy(*_pairs(wide, wide * 0.8), rule=RULE).iloc[0]
    assert row.regression_scale == "log10" and row.r2 == pytest.approx(1.0)
    # Within a factor of ten the line is fitted to the values as read.
    narrow = np.linspace(50.0, 120.0, 12)
    noisy = narrow + np.where(np.arange(12) % 2, 30.0, -30.0)
    row = gate.accuracy(*_pairs(narrow, noisy), rule=RULE).iloc[0]
    assert row.regression_scale == "linear"
    assert row.r2 == pytest.approx(np.corrcoef(narrow, noisy)[0, 1] ** 2)


def test_an_element_passes_only_where_enough_pairs_follow_the_laboratory():
    rng = np.random.default_rng(0)
    lab = np.geomspace(5.0, 500.0, 40)
    tracked = gate.accuracy(*_pairs(lab, lab * rng.lognormal(0, 0.1, 40)), rule=RULE)
    scattered = gate.accuracy(*_pairs(lab, rng.permutation(lab), "Mo"), rule=RULE)
    few = gate.accuracy(*_pairs(lab[:6], lab[:6], "W"), rule=RULE)
    compared = pd.concat([tracked, scattered, few], ignore_index=True).assign(
        laboratory_population="soil_lab"
    )
    judged = gate.element_gate(compared, ["Cu", "Mo", "W", "Bi"], rule=RULE).set_index("element")
    assert bool(judged.passes["Cu"]) and "reaching 0.7" in judged.reason["Cu"]
    assert not judged.passes["Mo"] and "below 0.7" in judged.reason["Mo"]
    assert not judged.passes["W"] and "6 laboratory pairs, fewer than the 10" in judged.reason["W"]
    assert (
        not judged.passes["Bi"]
        and judged.reason["Bi"] == "no laboratory result of the same samples"
    )
    # A second laboratory population that judges the element and disagrees holds it out.
    other = scattered.assign(element="Cu", laboratory_population="rock_lab")
    both = gate.element_gate(pd.concat([compared, other]), ["Cu"], rule=RULE).iloc[0]
    assert not both.passes and "rock_lab" in both.reason


def test_a_population_naming_laboratory_populations_needs_the_run_that_holds_them():
    pxrf, _ = _pairs(np.geomspace(5.0, 500.0, 12), np.geomspace(5.0, 500.0, 12))
    with pytest.raises(ValueError, match="bind the assays.process run"):
        gate.judge_population(pxrf, None, ("lab",), ["Cu"], rule=RULE, pxrf_population="soil")
    laboratory = gate.Laboratory("lab-run", results("other", {"Cu": {"S0": 5.0}}))
    with pytest.raises(ValueError, match="holds no population 'lab'"):
        gate.judge_population(pxrf, laboratory, ("lab",), ["Cu"], rule=RULE, pxrf_population="soil")
    # Naming none, the population is compared with nothing and no element passes.
    _, judged = gate.judge_population(
        pxrf, laboratory, (), ["Cu"], rule=RULE, pxrf_population="soil"
    )
    assert not judged.passes.any()


def _campaign(tmp_path: Path, **population):
    """A campaign of 40 soil samples whose Cu follows the laboratory and whose Mo does not."""

    from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import (
        CampaignSpec,
        Population,
        Source,
    )

    tmp_path.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(1)
    ids = [f"S{n:02d}" for n in range(40)]
    copper = np.round(np.geomspace(10.0, 100.0, 40), 1)
    copper[-2:] = (4000.0, 6000.0)
    molybdenum = np.round(rng.uniform(5.0, 50.0, 40), 1)
    pd.DataFrame(
        {
            "Instrument Serial Num": 801119,
            "Reading #": range(1, 41),
            "Date": "2026-09-01",
            "Time": "11:00:00",
            "Units": "PPM",
            "Sample ID": ids,
            "Cu Concentration": copper,
            "Cu Error1s": 1.0,
            "Mo Concentration": molybdenum,
            "Mo Error1s": 1.0,
            "Easting_UTM49N": 600000.0 + 50.0 * np.arange(40),
            "Northing_UTM49N": 5400000.0,
        }
    ).to_excel(tmp_path / "vanta.xlsx", index=False)
    spec = CampaignSpec(
        name="Gate",
        epsg=32649,
        input_root=tmp_path,
        elements=("Cu", "Mo"),
        populations=(
            Population(
                id="soil",
                name="Soil",
                sources=(Source(id="main", path=Path("vanta.xlsx")),),
                **population,
            ),
        ),
    )
    lab = results(
        "soil_lab",
        {
            "Cu": dict(zip(ids, copper * 1.1, strict=True)),
            "Mo": dict(zip(ids, rng.uniform(0.5, 5.0, 40), strict=True)),
        },
    )
    return spec, laboratory_run(tmp_path / "assay_run", lab)


def test_the_campaign_fences_only_the_elements_its_laboratory_supports(tmp_path):
    from mining_pipeline.core.geochemistry.pxrf_campaign import process_campaign
    from mining_pipeline.engine.workflows.assay_process import laboratory_results
    from mining_pipeline.products import pxrf
    from mining_pipeline.products.geochemistry_package import read_pxrf_run

    spec, assay_run = _campaign(tmp_path, laboratory_populations=("soil_lab",))
    data = process_campaign(spec, laboratory_results(assay_run))
    fences = data.thresholds.set_index("element")
    assert fences.screenable["Cu"] and fences.threshold_ppm["Cu"] > 0
    assert not fences.screenable["Mo"] and pd.isna(fences.threshold_ppm["Mo"])
    assert fences.reason["Mo"].startswith("held out by the laboratory gate: r2")
    # The held-out element stays in the samples table with its values.
    assert data.samples.Mo_ppm.notna().all()
    assert data.provenance["laboratory_gate"]["assay_run"] == "assay_run"
    assert set(data.provenance["populations"]["soil"]["elements_held_out"]) == {"Mo"}
    pxrf.write_delivery(data, tmp_path / "pxrf_run")
    soil = read_pxrf_run(tmp_path / "pxrf_run")[0]
    assert set(soil.excluded) == {"Mo"} and soil.compared_with == "assay_run"
    assert set(soil.values.element) == {"Cu", "Mo"} and set(soil.evidence.element) == {"Cu"}
    assert set(soil.accuracy.laboratory_population) == {"soil_lab"}
    # Without laboratory results nothing supports an element, so nothing is fenced.
    bare, _ = _campaign(tmp_path / "bare")
    unjudged = process_campaign(bare)
    assert not unjudged.thresholds.screenable.any()
    assert unjudged.samples.anomalous_elements.eq("").all()


def test_the_pxrf_operation_binds_its_laboratory_run_and_the_assay_operation_none():
    from mining_pipeline.engine.workflows.adapters import assays_process, pxrf_process

    assert pxrf_process.OPERATION.input_keys == ("input_root", "assay_run")
    assert pxrf_process.OPERATION.run_folder_inputs == ("assay_run",)
    assert assays_process.OPERATION.input_keys == ("input_root",)
    assert assays_process.OPERATION.run_folder_inputs == ()
