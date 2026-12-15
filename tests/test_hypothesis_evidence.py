"""interpretation.hypothesis-evidence: each scored body's evidence package, read from its run
and checked against it, its sensitivities scored by the run's own scorer."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pandas as pd
import pytest

from mining_pipeline.core.interpretation import evidence_account as account_of
from mining_pipeline.core.interpretation import evidence_contract as contract

DECLARED = {"value": 1.0, "basis": "declared"}


def _observation(levels, **extra) -> contract.Observation:
    return contract.Observation.from_record(
        {"levels": levels, "reason": "test", "reliability": DECLARED, **extra}
    )


@pytest.fixture
def compiled(tmp_path):
    from mining_pipeline.core.interpretation.deposit_models import load_licence
    from tests.test_deposit_hypotheses_operation import _specification

    _specification(tmp_path)
    return load_licence(tmp_path / "test_deposit_priors.json")


def test_a_family_left_out_is_scored_again_not_subtracted_when_its_group_shares_renormalise(
    compiled,
):
    """The IP and the resistivity of a chargeable body read by the split are one dependency
    group, each weighing half. Leaving the IP out leaves the resistivity a group of its own at
    its whole weight, so the score without the IP is the resistivity scored alone, and not the
    full score less the IP's contribution."""

    observations = {
        "ip": _observation(["chargeable_resistive"]),
        "resistivity": _observation(["resistive"]),
        "depth": _observation(["near_surface"]),
    }
    full = contract.score(compiled, observations)
    assert full["groups"]["ip"] == full["groups"]["resistivity"] == contract.ELECTRICAL
    left = account_of.leave_family_out(compiled, observations)
    without_ip = next(item for item in left if item["family"] == "ip")
    assert without_ip["left_out"] == ["ip"]
    alone = contract.score(
        compiled, {name: observations[name] for name in ("resistivity", "depth")}
    )
    assert without_ip["scored"]["support_ratios"] == pytest.approx(
        alone["support_ratios"], rel=1e-12
    )
    factors = account_of.log10_factors(full, compiled.barren)
    subtracted = {
        key: math.log10(full["support_ratios"][key]) - factors["ip"][key]
        for key in compiled.model.keys
    }
    found = {
        key: math.log10(value) for key, value in without_ip["scored"]["support_ratios"].items()
    }
    assert any(abs(found[key] - subtracted[key]) > 1e-3 for key in compiled.model.keys)


def test_an_unobserved_family_contributes_nothing_and_is_not_scored_again(compiled):
    observations = {
        "depth": _observation(["near_surface"]),
        "rock_geochemistry:porphyry_cu_mo": _observation(None),
    }
    scored = contract.score(compiled, observations)
    factors = account_of.log10_factors(scored, compiled.barren)
    assert "rock_geochemistry:porphyry_cu_mo" not in factors
    assert [item["family"] for item in account_of.leave_family_out(compiled, observations)] == [
        "geometry"
    ]
    families = account_of.family_factors(factors)
    assert set(families) == {"geometry"}


def test_a_family_no_record_names_is_refused():
    with pytest.raises(ValueError, match="no family"):
        contract.without({"depth": _observation(["near_surface"])}, {"drill core"})


def test_the_separation_of_two_models_is_their_factor_ratio_in_kass_and_raftery_bands():
    found = account_of.separation({"a": 12.116518, "b": 10.424751}, "a", "b")
    assert found["ratio"] == pytest.approx(1.1623, abs=1e-4)
    assert found["band"] == "weak" and found["favours"] == "a"
    assert account_of.separation({"a": 3.0, "b": 90.0}, "a", "b")["band"] == "strong"


def test_a_scoring_that_does_not_give_the_runs_numbers_is_refused(compiled):
    observations = {"depth": _observation(["near_surface"])}
    scored = contract.score(compiled, observations)
    factors = dict(scored["support_ratios"])
    account_of.reproduce(compiled, observations, factors=factors, weights=scored["probabilities"])
    moved = {key: value * (1 + 1e-6) for key, value in factors.items()}
    with pytest.raises(ValueError, match="does not give the run's numbers"):
        account_of.reproduce(compiled, observations, factors=moved, weights=scored["probabilities"])


@pytest.fixture
def packaged(tmp_path):
    """A synthetic deposit-hypotheses run and the packages of every body it scored."""

    from mining_pipeline.engine.workflows.deposit_hypotheses import execute
    from mining_pipeline.engine.workflows.hypothesis_evidence import licence_as_scored
    from mining_pipeline.products.deposit_hypotheses import read_results
    from mining_pipeline.products.hypothesis_evidence import EvidenceSpec, write_package
    from tests.test_deposit_hypotheses_operation import _runs, _specification

    runs = _runs(tmp_path)
    spec = _specification(tmp_path)

    def scored(out: Path, **left):
        given = {**runs, **left}
        execute(
            spec,
            out,
            **{key: [Path(p) for p in given[key]] for key in given if key != "mineral_systems_run"},
            mineral_systems_run=Path(given["mineral_systems_run"]),
        )
        (out / "Operation_Facts.json").write_text(
            json.dumps({"operation": "interpretation.deposit-hypotheses"}), encoding="utf-8"
        )
        return read_results(out)

    run = scored(tmp_path / "out")
    compiled = licence_as_scored(run, tmp_path / "test_deposit_priors.json")
    evidence = EvidenceSpec(
        project="Test licence", epsg=32649, hypotheses=str(tmp_path / "test_deposit_priors.json"),
        variants=False, notes=("A note the records do not hold.",),
    )  # fmt: skip
    facts = write_package(run, tmp_path / "evidence", evidence, compiled=compiled)
    return run, compiled, facts, tmp_path / "evidence" / "package", scored


def test_every_body_is_packaged_and_its_contributions_sum_to_its_recorded_score(packaged):
    from mining_pipeline.products.hypothesis_evidence import account

    run, compiled, facts, folder, _ = packaged
    assert {item["target"] for item in facts["bodies"]} == set(run.bodies["target"])
    barren_first = [item for item in facts["bodies"] if item["ranked_first"] == compiled.barren]
    assert barren_first, "the synthetic run has no barren-first body to package"
    for item in facts["bodies"]:
        assert (folder / item["pdf"]).is_file()
        assert item["reconciled_within"] < 1e-9
        assert item["reference"] == f"deposit:{run.run_id}:{item['target']}"
    target = barren_first[0]["target"]
    result = account(run, compiled, target)
    assert result.barren_first
    for key in compiled.model.keys:
        total = sum(row.get(key, 0.0) for row in result.factors.values())
        assert total == pytest.approx(math.log10(result.recorded[key]), abs=1e-9)
    index = pd.read_csv(folder / "tables" / "evidence_packages.csv")
    assert set(index["reference"]) == {item["reference"] for item in facts["bodies"]}
    workbook = pd.ExcelFile(folder / "Test_licence_Hypothesis_Evidence.xlsx")
    assert workbook.sheet_names[0] == "evidence_packages"
    assert {"body_rankings", "contributions", "Methods", "Sources"} <= set(workbook.sheet_names)


def test_a_body_read_back_scores_as_its_run_scored_it(packaged):
    run, compiled, _facts, _folder, _ = packaged
    for target in run.bodies["target"]:
        found = contract.score(compiled, run.observations(target, "body"))
        assert found["probabilities"] == pytest.approx(run.posteriors(target, "body"), rel=1e-9)


def test_leaving_the_magnetics_out_scores_as_a_run_that_never_read_them(packaged, tmp_path):
    """The engine's sensitivity without the magnetics gives an IP body exactly the factors a
    run given no magnetic run scores it at."""

    from mining_pipeline.products.hypothesis_evidence import account

    run, compiled, _facts, _folder, scored = packaged
    ip = [target for target in run.bodies["target"] if "IP3D" in target]
    assert ip
    result = account(run, compiled, ip[0])
    if "magnetics" not in [item["family"] for item in result.leave_out]:
        pytest.skip("the synthetic IP body has no magnetic observation to leave out")
    without = next(item for item in result.leave_out if item["family"] == "magnetics")
    blind = scored(tmp_path / "blind", magnetic_runs=[])
    assert without["scored"]["support_ratios"] == pytest.approx(
        blind.support_ratios(ip[0], compiled.barren), rel=1e-9
    )


def test_an_unobserved_family_is_listed_unobserved_and_contributes_nothing(packaged):
    from mining_pipeline.products.hypothesis_evidence import account
    from mining_pipeline.products.hypothesis_evidence_pages import (
        family_rows,
        matrix_rows,
        stance_rows,
    )

    run, compiled, _facts, _folder, _ = packaged
    for target in run.bodies["target"]:
        result = account(run, compiled, target)
        unseen = [name for name, item in result.observations.items() if not item.observed]
        if not unseen:
            continue
        stances = {row["evidence"]: row for row in stance_rows(result)}
        matrix = {row["evidence"]: row for row in matrix_rows(result)}
        for name in unseen:
            assert stances[name]["vs_barren"] == "unobserved"
            assert name not in result.factors
            assert all(
                matrix[name][key] == "not scored" for key in result.ranked if key != compiled.barren
            )
        rows = {row["family"]: row for row in family_rows(result, [])}
        assert rows["Trench channels"]["status"] == "read with the rock chips"
        assert rows["Drilling"]["status"] == "not read by this scoring"
        return
    pytest.fail("no body of the synthetic run left a kind unobserved")


def test_a_variant_no_run_scored_reads_not_tested(packaged):
    from mining_pipeline.products.hypothesis_evidence import account
    from mining_pipeline.products.hypothesis_evidence_pages import NOT_TESTED, variant_rows

    run, compiled, _facts, _folder, _ = packaged
    result = account(run, compiled, str(run.bodies["target"].iloc[0]))
    result.geometry = {
        "variants": [
            {"family": "doi", "name": "sensitivity", "level": 8.0, "present": True,
             "kept_share": 0.12, "jaccard": 0.113, "depth_to_top_m": 6.1,
             "depth_to_base_m": 56.1, "volume_m3": 140625.0}
        ]
    }  # fmt: skip
    result.coinciding = [{"name": "cutoff p80", "level": 8.0, "with": "base"}]
    rows = variant_rows(result)
    assert rows[0]["ranking"] == NOT_TESTED and rows[0]["jaccard"] == "0.113"
    assert "tests nothing" in rows[1]["ranking"]


def test_the_pages_never_call_a_body_what_the_jorc_code_reserves():
    from mining_pipeline.products.jorc_words import check_wording

    check_wording(
        "Leading deposit model porphyry Mo; deposit-hypotheses run; deposit:run:IP3D-01; "
        "the deposit type and deposit-check",
        "page",
    )
    for claim in (
        "This body is a deposit.",
        "mineralisation at depth",
        "an orebody",
        "a resource of 2 Mt",
        "an Exploration Target",
        "ore grade",
    ):
        with pytest.raises(ValueError, match="JORC"):
            check_wording(claim, "page")


def test_the_operation_is_registered_with_its_run_folder_input():
    from mining_pipeline.engine.workflows.adapters.interpretation_hypothesis_evidence import (
        OPERATION,
    )

    assert OPERATION.id == "interpretation.hypothesis-evidence"
    assert OPERATION.run_folder_inputs == ("hypotheses_run",)
