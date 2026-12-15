"""A pXRF element reaches fences, maps, indices and evidence only where the laboratory results of
the same samples support it (US EPA Method 6200, the company processing standard's rule)."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.geochemistry import pxrf_accuracy as gate
from tests.helpers.laboratory import laboratory_run, results

RULE = gate.GateRule(minimum_pairs=10, minimum_r=0.7, log_transform_span=10.0, basis="test")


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
    assert (rule.minimum_pairs, rule.minimum_r, rule.log_transform_span) == (10, 0.7, 10.0)
    assert any("Method 6200" in reference for reference in rule.references)
    # The method gives the level of r, not how many pairs it takes: the ten are a judgement,
    # resting on the fewest standards its section 10.3 asks of an empirical calibration.
    assert "Judgement: ten pairs" in rule.basis and "section 10.3" in rule.basis


def _correlated(target: float, count: int, element: str = "Cu", seed: int = 4):
    """``count`` pairs whose least-squares line has exactly the correlation ``target``."""

    lab = np.linspace(50.0, 150.0, count)
    centred = lab - lab.mean()
    noise = np.random.default_rng(seed).normal(0.0, 1.0, count)
    noise -= noise.mean() + (noise - noise.mean()) @ centred / (centred**2).sum() * centred
    spread = np.std(lab) * np.sqrt(1 / target**2 - 1) / np.std(noise) if target < 1 else 0.0
    return _pairs(lab, lab + spread * noise, element)


def test_an_elements_reliability_is_the_chance_its_r_reaches_the_rule():
    """A marginal pass counts as less of a laboratory result than a settled one: the
    probability, by Fisher's z with the standard error the recorded interval gives back, that
    the correlation reaches the rule's 0.7."""

    def reliability(r: float, pairs: int) -> float | None:
        low, _high = gate._interval(r, pairs)
        return gate.element_reliability(r, low, RULE)

    settled, marginal = reliability(0.75, 400), reliability(0.75, 60)
    assert settled is not None and marginal is not None
    assert settled > 0.97 > marginal > 0.5
    se = 1.0 / np.sqrt(60 - 3)
    expected = 0.5 * (1.0 + math.erf((np.arctanh(0.75) - np.arctanh(0.7)) / se / np.sqrt(2.0)))
    assert marginal == pytest.approx(expected, rel=1e-6)
    # A pass at the rule's r itself is even odds.
    assert reliability(0.7, 30) == pytest.approx(0.5)
    assert gate.element_reliability(1.0, 0.9, RULE) == 1.0
    assert gate.element_reliability(0.8, -1.0, RULE) is None
    assert gate.element_reliability(float("nan"), 0.5, RULE) is None


def test_r_is_recorded_with_its_confidence_interval_and_a_verdict_it_spans_is_marginal():
    """Fisher's z transform: artanh(r) is nearly normal with standard error 1/sqrt(n - 3). With
    r 0.75 on 60 pairs the 95 % interval is 0.61-0.84, which spans 0.7, so the element passes
    but the pairs do not settle it; on 400 pairs the same r is settled."""

    rows = [
        gate.accuracy(*_correlated(0.75, 60, "Cu"), rule=RULE),
        gate.accuracy(*_correlated(0.75, 400, "Zn"), rule=RULE),
        gate.accuracy(*_correlated(0.6, 60, "Pb"), rule=RULE),
        gate.accuracy(*_correlated(0.4, 60, "Mo"), rule=RULE),
        gate.accuracy(*_correlated(1.0, 12, "Fe"), rule=RULE),
    ]
    compared = pd.concat(rows, ignore_index=True).assign(laboratory_population="lab")
    by_element = compared.set_index("element")
    half = 1.959964 / np.sqrt(60 - 3)
    assert by_element.r["Cu"] == pytest.approx(0.75)
    assert by_element.r_low["Cu"] == pytest.approx(np.tanh(np.arctanh(0.75) - half), abs=1e-6)
    assert by_element.r_high["Cu"] == pytest.approx(np.tanh(np.arctanh(0.75) + half), abs=1e-6)
    assert (by_element.r_low["Cu"], by_element.r_high["Cu"]) == pytest.approx(
        (0.613, 0.843), abs=1e-3
    )
    assert by_element.marginal.to_dict() == {
        "Cu": True, "Zn": False, "Pb": True, "Mo": False, "Fe": False,
    }  # fmt: skip
    assert (by_element.r_low["Fe"], by_element.r_high["Fe"]) == pytest.approx((1.0, 1.0))
    judged = gate.element_gate(compared, list(by_element.index), rule=RULE).set_index("element")
    assert judged.passes.to_dict() == {
        "Cu": True, "Zn": True, "Pb": False, "Mo": False, "Fe": True,
    }  # fmt: skip
    assert judged.marginal.to_dict() == by_element.marginal.to_dict()
    assert judged.r_low["Cu"] == pytest.approx(by_element.r_low["Cu"])
    assert "95 % interval 0.61 to 0.84" in judged.reason["Cu"]
    assert "marginal" in judged.reason["Cu"] and "marginal" in judged.reason["Pb"]
    assert "marginal" not in judged.reason["Zn"] and "marginal" not in judged.reason["Mo"]
    # An element no comparison judges has no interval and nothing marginal about it.
    unjudged = gate.element_gate(compared, ["Bi"], rule=RULE).iloc[0]
    assert unjudged.r_low is None and not unjudged.marginal
    # Three pairs leave no degree of freedom for the interval: it is the whole range.
    three = gate.GateRule(minimum_pairs=3, minimum_r=0.7, log_transform_span=10.0, basis="t")
    few = gate.accuracy(*_pairs(np.array([1.0, 2.0, 4.0]), np.array([1.0, 2.5, 3.0])), rule=three)
    assert (few.r_low[0], few.r_high[0]) == (-1.0, 1.0) and bool(few.marginal[0])


def test_an_element_judged_by_two_comparisons_is_marginal_where_its_verdict_could_change():
    settled = gate.accuracy(*_correlated(0.95, 60), rule=RULE).assign(laboratory_population="a")
    close = gate.accuracy(*_correlated(0.75, 60), rule=RULE).assign(laboratory_population="b")
    failed = gate.accuracy(*_correlated(0.4, 60), rule=RULE).assign(laboratory_population="c")
    near = gate.accuracy(*_correlated(0.6, 60), rule=RULE).assign(laboratory_population="d")

    def judged(*parts):
        return gate.element_gate(pd.concat(parts, ignore_index=True), ["Cu"], rule=RULE).iloc[0]

    # Passing on both, but one comparison's interval reaches below the level.
    assert judged(settled, close).passes and judged(settled, close).marginal
    # Failing on a comparison whose interval lies wholly below the level is settled.
    assert not judged(settled, failed).passes and not judged(settled, failed).marginal
    assert not judged(near, failed).marginal
    # Failing only on comparisons whose intervals reach the level could still pass.
    assert not judged(settled, near).passes and judged(settled, near).marginal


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
    assert row.r == pytest.approx(np.corrcoef(narrow, noisy)[0, 1])
    assert row.r2 == pytest.approx(row.r**2)


def test_screening_level_is_a_correlation_of_seven_tenths_and_definitive_is_never_claimed():
    """Method 6200 writes the threshold on r: readings with r 0.75 (r2 0.56) are screening-level
    data; r 0.6 is not; r 1.0 is still called screening, as no equivalence test is run."""

    rng = np.random.default_rng(4)
    lab = np.linspace(50.0, 150.0, 60)
    rows = []
    for element, target in (("Cu", 0.75), ("Zn", 0.6), ("Pb", 1.0)):
        noise = rng.normal(0.0, 1.0, 60)
        noise -= noise @ (lab - lab.mean()) / ((lab - lab.mean()) ** 2).sum() * (lab - lab.mean())
        spread = np.std(lab) * np.sqrt(1 / target**2 - 1) / np.std(noise) if target < 1 else 0
        rows.append(gate.accuracy(*_pairs(lab, lab + spread * noise, element), rule=RULE))
    compared = pd.concat(rows, ignore_index=True).assign(laboratory_population="lab")
    judged = gate.element_gate(compared, ["Cu", "Zn", "Pb"], rule=RULE).set_index("element")
    assert judged.r["Cu"] == pytest.approx(0.75) and judged.r2["Cu"] == pytest.approx(0.5625)
    assert judged.level.to_dict() == {
        "Cu": "screening", "Zn": "below screening", "Pb": "screening",
    }  # fmt: skip
    assert judged.passes.to_dict() == {"Cu": True, "Zn": False, "Pb": True}
    assert (judged.pairs == 60).all()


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


def _export(path: Path, ids, copper, molybdenum, serial=801119) -> None:
    """A Vanta export of ``ids`` with their Cu and Mo, recording the instrument's ``serial``."""

    pd.DataFrame(
        {
            "Instrument Serial Num": serial,
            "Reading #": range(1, len(ids) + 1),
            "Date": "2026-09-01",
            "Time": "11:00:00",
            "Units": "PPM",
            "Sample ID": ids,
            "Cu Concentration": copper,
            "Cu Error1s": 1.0,
            "Mo Concentration": molybdenum,
            "Mo Error1s": 1.0,
            "Easting_UTM49N": 600000.0 + 50.0 * np.arange(len(ids)),
            "Northing_UTM49N": 5400000.0,
        }
    ).to_excel(path, index=False)


def _campaign(tmp_path: Path, *, others=(), instrument=None, **population):
    """A campaign of 40 soil samples whose Cu follows the laboratory and whose Mo does not,
    read by the declared ``instrument`` where given; ``others`` are further populations."""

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
    _export(tmp_path / "vanta.xlsx", ids, copper, molybdenum)
    spec = CampaignSpec(
        name="Gate",
        epsg=32649,
        input_root=tmp_path,
        elements=("Cu", "Mo"),
        populations=(
            Population(
                id="soil",
                name="Soil",
                sources=(Source(id="main", path=Path("vanta.xlsx"), instrument=instrument),),
                **population,
            ),
            *others,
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
    from mining_pipeline.core.geochemistry.runs import read_pxrf_run
    from mining_pipeline.engine.workflows.assay_process import laboratory_results
    from mining_pipeline.products import pxrf

    spec, assay_run = _campaign(tmp_path, laboratory_populations=("soil_lab",))
    data = process_campaign(spec, laboratory_results(assay_run))
    fences = data.thresholds.set_index("element")
    assert fences.screenable["Cu"] and fences.threshold_ppm["Cu"] > 0
    assert not fences.screenable["Mo"] and pd.isna(fences.threshold_ppm["Mo"])
    assert fences.reason["Mo"].startswith("held out by the laboratory gate: r ")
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


def test_a_failed_reference_reading_excludes_and_down_weights_no_reading(tmp_path):
    """The geochemistry package says a failed pXRF control excludes and down-weights no reading,
    the laboratory gate alone deciding which elements are used and how much they count
    (``pxrf_campaign.workflow.CONTROL_EFFECT``). A reference reading 25 % above its certified
    160 ppm fails and one 12.5 % above passes, and the samples, the comparison with the
    laboratory, the gate and the fences are the same either way."""

    from mining_pipeline.core.geochemistry.pxrf_campaign import process_campaign
    from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import Source, TableSource
    from mining_pipeline.engine.workflows.assay_process import laboratory_results

    spec, assay_run = _campaign(
        tmp_path, laboratory_populations=("soil_lab",), control_codes={"502d": "crm"}
    )
    pd.DataFrame([{"code": "502d", "element": "Cu", "unit": "ppm", "value": 160}]).to_csv(
        tmp_path / "cert.csv", index=False
    )
    (soil,) = spec.populations
    qa = Source(id="qa", path=Path("qa.xlsx"), role="qa")
    spec = spec.model_copy(
        update={
            "certificates": TableSource(path=Path("cert.csv")),
            "populations": (soil.model_copy(update={"sources": (*soil.sources, qa)}),),
        }
    )
    runs = {}
    for copper in (200.0, 180.0):
        _export(tmp_path / "qa.xlsx", ["502d"], np.array([copper]), np.array([np.nan]))
        data = process_campaign(spec, laboratory_results(assay_run))
        (verdict,) = data.crm[data.crm.element == "Cu"].verdict
        runs[verdict] = data
    failed, passed = runs["FAIL"], runs["PASS"]
    assert passed.element_gate.passes.any() and not passed.element_gate.passes.all()
    for name in ("samples", "laboratory_accuracy", "element_gate", "thresholds"):
        pd.testing.assert_frame_equal(getattr(failed, name), getattr(passed, name))


def test_the_pxrf_operation_binds_its_laboratory_run_and_the_assay_operation_none():
    from mining_pipeline.engine.workflows.adapters import assays_process, pxrf_process

    assert pxrf_process.OPERATION.input_keys == ("input_root", "assay_run")
    assert pxrf_process.OPERATION.run_folder_inputs == ("assay_run",)
    assert assays_process.OPERATION.input_keys == ("input_root",)
    assert assays_process.OPERATION.run_folder_inputs == ()


def _west(tmp_path: Path, serial: int | None, *, high: tuple[float, ...] = (5000.0,), **declared):
    """A second soil population without laboratory pairs, read by the instrument ``serial``
    (none recorded where ``None``), borrowing the soil population's gate as ``declared``. Its
    30 copper values run from 10 to 100 ppm, the last of them replaced by ``high``."""

    from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import (
        LaboratoryGateFrom,
        Population,
        Source,
    )

    tmp_path.mkdir(parents=True, exist_ok=True)
    ids = [f"W{n:02d}" for n in range(30)]
    copper = np.round(np.geomspace(10.0, 100.0, 30), 1)
    copper[-len(high) :] = high
    _export(tmp_path / "west.xlsx", ids, copper, np.full(30, 20.0), serial=serial)
    return Population(
        id="west",
        name="West",
        sources=(Source(id="main", path=Path("west.xlsx"), **declared.pop("source", {})),),
        laboratory_gate_from=LaboratoryGateFrom(population="soil", basis="the same Vanta"),
        **declared,
    )


def test_a_population_without_pairs_takes_another_s_verdicts_only_as_declared(tmp_path):
    """The west soil, read by the same serial-numbered Vanta, takes the soil population's
    verdicts with their source; another serial is refused, and so is another medium."""

    from mining_pipeline.core.geochemistry.pxrf_campaign import process_campaign
    from mining_pipeline.engine.workflows.assay_process import laboratory_results

    west = _west(tmp_path, 801119, medium="soil")
    spec, assay_run = _campaign(
        tmp_path, others=(west,), laboratory_populations=("soil_lab",), medium="Soil"
    )
    data = process_campaign(spec, laboratory_results(assay_run))
    borrowed = data.element_gate[data.element_gate.pxrf_population == "west"].set_index("element")
    assert borrowed.passes.to_dict() == {"Cu": True, "Mo": False}
    assert (borrowed.borrowed_from == "soil").all()
    assert borrowed.reason["Cu"].startswith("taken from soil (the same Vanta): r ")
    assert borrowed.level["Cu"] == "screening" and borrowed.pairs["Cu"] == 40
    record = data.provenance["populations"]["west"]["gate_rests_on"]
    assert record["laboratory_gate_from"] == "soil" and record["instrument"] == "serial 801119"
    fences = data.thresholds[data.thresholds.population == "west"].set_index("element")
    assert fences.screenable["Cu"] and not fences.screenable["Mo"]
    # Another instrument's serial refuses the borrowing.
    other = _west(tmp_path / "other", 900001, medium="soil")
    spec, _ = _campaign(
        tmp_path / "other", others=(other,), laboratory_populations=("soil_lab",), medium="soil"
    )
    with pytest.raises(ValueError, match="record instrument serials"):
        process_campaign(spec, laboratory_results(assay_run))


def test_a_gate_is_borrowed_only_within_the_range_its_laboratory_pairs_cover(tmp_path):
    """The soil population's laboratory pairs read copper from 10 to 6,000 ppm. The west soil
    takes its copper verdict where at least nine in ten of its detected values lie in that
    range, both ranges recorded; with four of thirty at 9,000 ppm, beyond any pair, the verdict
    is refused with the reason and its copper is not fenced."""

    from mining_pipeline.core.geochemistry.pxrf_campaign import process_campaign
    from mining_pipeline.engine.workflows.assay_process import laboratory_results

    assert gate.BORROW_COVERAGE == 0.9

    def borrowed(folder: str, high: tuple[float, ...]):
        west = _west(tmp_path / folder, 801119, high=high, medium="soil")
        spec, assay_run = _campaign(
            tmp_path / folder, others=(west,), laboratory_populations=("soil_lab",), medium="soil"
        )
        data = process_campaign(spec, laboratory_results(assay_run))
        gates = data.element_gate[data.element_gate.pxrf_population == "west"]
        fences = data.thresholds[data.thresholds.population == "west"]
        return gates.set_index("element").loc["Cu"], fences.set_index("element").loc["Cu"], data

    taken, fence, data = borrowed("within", (9000.0,) * 3)
    assert taken.passes and taken.share_in_range == pytest.approx(0.9)
    assert (taken.paired_low_ppm, taken.paired_high_ppm) == (10.0, 6000.0)
    assert (taken.own_low_ppm, taken.own_high_ppm) == (10.0, 9000.0)
    assert fence.screenable
    source = data.element_gate[data.element_gate.pxrf_population == "soil"].set_index("element")
    assert (source.paired_low_ppm["Cu"], source.paired_high_ppm["Cu"]) == (10.0, 6000.0)
    assert pd.isna(source.share_in_range["Cu"])
    assert data.provenance["laboratory_gate"]["borrow_coverage"] == 0.9

    refused, fence, data = borrowed("beyond", (9000.0,) * 4)
    assert not refused.passes and refused.level == "below screening"
    assert refused.share_in_range == pytest.approx(26 / 30)
    assert refused.borrowed_from == "soil"
    assert refused.reason.startswith(
        "not taken from soil: 87 % of its 30 detected values lie within the 10 to 6000 ppm"
    )
    assert "fewer than the 90 %" in refused.reason
    assert not fence.screenable
    assert fence.reason.startswith("held out by the laboratory gate: not taken from soil")
    assert set(data.provenance["populations"]["west"]["elements_held_out"]) == {"Cu", "Mo"}
    # A verdict that already holds the element out is taken as it is, whatever the range.
    molybdenum = data.element_gate[data.element_gate.pxrf_population == "west"].set_index("element")
    assert molybdenum.reason["Mo"].startswith("taken from soil (the same Vanta): r ")


def test_a_borrowing_is_refused_across_media_sources_without_pairs_and_unproven_instruments(
    tmp_path,
):
    from mining_pipeline.core.geochemistry.pxrf_campaign import process_campaign
    from mining_pipeline.engine.workflows.assay_process import laboratory_results

    with pytest.raises(ValueError, match="same sample medium"):
        _campaign(
            tmp_path / "a",
            others=(_west(tmp_path / "a", 801119, medium="rock chip"),),
            laboratory_populations=("soil_lab",),
            medium="soil",
        )
    with pytest.raises(ValueError, match="no laboratory pairs of its own"):
        _campaign(
            tmp_path / "b", others=(_west(tmp_path / "b", 801119, medium="soil"),), medium="soil"
        )
    # No serial on the borrower: the declared models must agree, and here none is declared.
    spec, assay_run = _campaign(
        tmp_path / "c",
        others=(_west(tmp_path / "c", None, medium="soil"),),
        laboratory_populations=("soil_lab",),
        medium="soil",
    )
    with pytest.raises(ValueError, match="same instrument model"):
        process_campaign(spec, laboratory_results(assay_run))
    with pytest.raises(ValueError, match="declare different instruments"):
        _campaign(
            tmp_path / "d",
            others=(_west(tmp_path / "d", None, medium="soil", source={"instrument": "Bruker"}),),
            instrument="Vanta",
            laboratory_populations=("soil_lab",),
            medium="soil",
        )
    # Where both declare the same model and no serial shows otherwise, the declaration's basis
    # carries the borrowing, and the run says so.
    spec, assay_run = _campaign(
        tmp_path / "e",
        others=(_west(tmp_path / "e", None, medium="soil", source={"instrument": "Vanta"}),),
        instrument="Vanta",
        laboratory_populations=("soil_lab",),
        medium="soil",
    )
    record = process_campaign(spec, laboratory_results(assay_run)).provenance["populations"]
    assert (
        record["west"]["gate_rests_on"]["instrument"] == "model vanta, no serial recorded on both"
    )


def test_a_campaign_taking_every_element_takes_its_declared_ones_first_and_no_balance():
    from types import SimpleNamespace
    from typing import Any, cast

    from mining_pipeline.core.geochemistry.pxrf_campaign.workflow import intake_elements

    reported = pd.DataFrame({"element": ["Zr", "Cu", "LE", "As", "Ba", None]})
    readings = SimpleNamespace(primary=SimpleNamespace(results=reported))
    spec = SimpleNamespace(elements=("Cu", "Zn"), take_all_elements=True)
    assert intake_elements(cast(Any, spec), [readings]) == ("Cu", "Zn", "As", "Ba", "Zr")
    spec.take_all_elements = False
    assert intake_elements(cast(Any, spec), [readings]) == ("Cu", "Zn")


def _gated(rows: list[dict], population: str = "soil") -> tuple[set[str], dict[str, float | None]]:
    """What a population whose run wrote the gate ``rows`` holds out and how much the
    elements it lets through count as, read as every consumer reads them."""

    from mining_pipeline.core.geochemistry.runs import Population, _gate

    values = pd.DataFrame({"element": ["Cu", "Mo", "Zn"], "sample_id": ["a", "a", "a"]})
    gates = pd.DataFrame(
        rows, columns=["pxrf_population", "element", "passes", "r", "r_low", "reason"]
    )
    frame = pd.DataFrame()
    held = Population(
        key=f"pxrf/{population}", name=population, method="pXRF", run_id="run", values=values,
        fences=frame, controls=frame, duplicates=frame, gate=_gate(gates, population, values),
    )  # fmt: skip
    return set(held.excluded), held.reliability(explained=False)


def _row(element, passes, *, population="soil", r=0.9, low=0.8):
    return {"pxrf_population": population, "element": element, "passes": passes, "r": r,
            "r_low": low, "reason": f"{element} fixture"}  # fmt: skip


def test_an_element_the_gate_gives_no_single_positive_verdict_counts_for_nothing():
    """CHEM-09: an absent or contradictory gate verdict shows no agreement with the laboratory,
    so the element is held out rather than counted as a whole laboratory result."""

    everything = {"Cu", "Mo", "Zn"}
    complete = [_row("Cu", True), _row("Mo", False), _row("Zn", True)]
    excluded, reliability = _gated(complete)
    assert excluded == {"Mo"} and set(reliability) == {"Cu", "Zn"}

    assert _gated([_row("Mo", False)]) == (everything, {}), "one unrelated element's row"
    assert _gated([_row("Cu", True, population="other")]) == (everything, {}), "no own rows"
    assert _gated([]) == (everything, {}), "a run from before the gate"
    excluded, reliability = _gated([*complete, _row("Cu", False)])
    assert excluded == {"Cu", "Mo"} and set(reliability) == {"Zn"}, "contradictory verdicts"
    excluded, _ = _gated([_row("Cu", None), _row("Mo", True), _row("Zn", True)])
    assert excluded == {"Cu"}, "a row without a verdict"
    _, reliability = _gated([_row("Cu", True, low=None), _row("Mo", True), _row("Zn", True)])
    assert reliability["Cu"] is None, "read_samples then holds it out"


def test_the_explained_weight_does_not_grow_with_the_pairs_at_a_fixed_correlation():
    """CHEM-04: the method before 15 December 2026 weighs a pXRF result by the chance its
    element's correlation reaches the gate's r, which at a fixed r = 0.75 rises from 0.61 on ten
    pairs to 0.97 on three hundred, so more pairs of the same relation make each result count
    more. The method since (``EvidenceSettings.pxrf_explained_weight``) weighs it by r2,
    the share of the laboratory's variance its readings follow: the same at any number of
    pairs, and the pairs' precision is left to the gate that admits the element."""

    def weights(r: float, pairs: int) -> tuple[float | None, float | None]:
        low, _high = gate._interval(r, pairs)
        return (
            gate.element_weight(r, low, RULE, explained=False),
            gate.element_weight(r, low, RULE, explained=True),
        )

    few, many = weights(0.75, 10), weights(0.75, 300)
    assert few[0] == pytest.approx(0.6101, abs=1e-3) and many[0] == pytest.approx(0.9657, abs=1e-3)
    assert few[1] == many[1] == pytest.approx(0.5625)
    assert gate.element_weight(1.0, 0.9, RULE, explained=True) == 1.0
    assert gate.element_weight(float("nan"), 0.5, RULE, explained=True) is None
    # Without an interval the gate's weight is unknown; r2 needs none.
    assert gate.element_weight(0.8, -1.0, RULE, explained=False) is None
    assert gate.element_weight(0.8, -1.0, RULE, explained=True) == pytest.approx(0.64)


def test_a_population_gives_the_weight_its_setting_names():
    """The gate admits the same elements either way; only how much a result counts changes."""

    from mining_pipeline.core.geochemistry.runs import Population, _gate

    values = pd.DataFrame({"element": ["Cu", "Zn"], "sample_id": ["a", "a"]})
    gates = pd.DataFrame(
        [_row("Cu", True, r=0.9, low=0.8), _row("Zn", True, r=0.75, low=None)],
        columns=["pxrf_population", "element", "passes", "r", "r_low", "reason"],
    )
    frame = pd.DataFrame()
    held = Population(
        key="pxrf/soil", name="soil", method="pXRF", run_id="run", values=values,
        fences=frame, controls=frame, duplicates=frame, gate=_gate(gates, "soil", values),
    )  # fmt: skip
    recorded = held.reliability(explained=False)
    assert set(recorded) == {"Cu", "Zn"} and recorded["Zn"] is None
    explained = held.reliability(explained=True)
    assert explained == {"Cu": pytest.approx(0.81), "Zn": pytest.approx(0.5625)}
