"""The deposit-type prior and the evidence the drill calculation's own sources read (audit
DRL-08): which of the linked target's observations share survey files with the calculation's
sources, and the prior scored again without them (``targets.deposit_types.prior_evidence``)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mining_pipeline.core.interpretation.deposit_models import load_licence
from mining_pipeline.core.interpretation.deposit_type_link import evidence_prior, type_prior
from mining_pipeline.core.interpretation.evidence_contract import Observation, score, without
from mining_pipeline.engine.workflows import drill_deposit_link
from mining_pipeline.engine.workflows.drill_dependence import source_readings
from mining_pipeline.products.magnetics_run import MANIFEST_SUFFIX
from tests.helpers import deposit_runs
from tests.test_deposit_type_link import AREA, TARGETS, _context, _link
from tests.test_deposit_value import PRIORS


def _licence(tmp_path: Path) -> Path:
    catalogue = deposit_runs.catalogue_with_library(tmp_path, None)
    return deposit_runs.licence(tmp_path, PRIORS, catalogue)


def _observed() -> dict[str, Observation]:
    """An area's evidence: a magnetic halo read from one walked survey file, chargeable
    resistive ground and neutral resistivity read from one IP line's file, and its geology."""

    return {
        "magnetic": Observation(("halo",), "test", readings=("sha256:walked",)),
        "ip": Observation(("chargeable_resistive",), "test", readings=("sha256:line",)),
        "resistivity": Observation(("neutral",), "test", readings=("sha256:line",)),
        "intrusion_proximity": Observation(("inside",), "test"),
        "host_rock": Observation(("felsic_intrusive",), "test"),
    }


def test_the_prior_names_the_observations_that_read_the_calculations_survey_files(tmp_path):
    compiled = load_licence(_licence(tmp_path))
    observations = _observed()
    recorded = score(compiled, observations)["probabilities"]
    readings = {"magnetics": ("sha256:walked",), "ip": ("sha256:other",)}
    weights, record = evidence_prior(
        compiled,
        observations,
        recorded,
        linked_kinds=["magnetic"],
        readings=readings,
        reading="all",
    )
    # The method of record keeps the weights as scored and records what they share.
    assert weights == recorded
    assert record["shares_readings_with_sources"] == {"magnetic": ["magnetics"]}
    assert "left_out" not in record
    # An observation set aside is not scored, so it shapes no prior and shares nothing.
    aside = {
        **observations,
        "magnetic": Observation(None, "not observed", readings=("sha256:walked",)),
    }
    _, record = evidence_prior(
        compiled, aside, recorded, linked_kinds=[], readings=readings, reading="all"
    )
    assert record["shares_readings_with_sources"] == {}


def test_leaving_the_sources_out_scores_the_target_again_without_what_they_read(tmp_path):
    compiled = load_licence(_licence(tmp_path))
    observations = _observed()
    recorded = score(compiled, observations)["probabilities"]
    readings = {"magnetics": (), "ip": ("sha256:line",)}
    weights, record = evidence_prior(
        compiled,
        observations,
        recorded,
        linked_kinds=["magnetic"],
        readings=readings,
        reading="leave_sources_out",
    )
    # The linked kind is left out by its family, though its readings name no file the
    # calculation reads; the IP and the resistivity by the line they share.
    assert record["left_out"] == ["ip", "magnetic", "resistivity"]
    kept = {k: v for k, v in observations.items() if k in ("intrusion_proximity", "host_rock")}
    assert weights == pytest.approx(score(compiled, kept)["probabilities"])
    assert weights != pytest.approx(recorded)
    assert record["weights_scored"] == recorded
    # Nothing to leave out: the prior is the run's own weights.
    plain = {k: observations[k] for k in ("intrusion_proximity", "host_rock")}
    again, record = evidence_prior(
        compiled,
        plain,
        score(compiled, plain)["probabilities"],
        linked_kinds=["magnetic"],
        readings=readings,
        reading="leave_sources_out",
    )
    assert record["left_out"] == [] and again == pytest.approx(
        score(compiled, plain)["probabilities"]
    )
    # A run whose observations scored again do not give its weights is refused.
    other = {
        model: weight * (1.2 if k == 0 else 1.0)
        for k, (model, weight) in enumerate(recorded.items())
    }
    with pytest.raises(ValueError, match="do not give its recorded weights"):
        evidence_prior(
            compiled,
            observations,
            other,
            linked_kinds=["magnetic"],
            readings=readings,
            reading="leave_sources_out",
        )


def test_the_declared_prior_is_the_licences_alone_and_every_prior_says_the_barren_weight(
    tmp_path,
):
    """DRL-08's comparison, off by default: ``declared`` reads the licence's declared priors,
    which no evidence the calculation reads has shaped, beside the weights as scored; each
    reading records the barren model's weight it leaves the types, whether or not the link
    includes the barren model, so a decision whether to drill at all can see it."""

    compiled = load_licence(_licence(tmp_path))
    observations = _observed()
    recorded = score(compiled, observations)["probabilities"]
    readings = {"magnetics": ("sha256:walked",), "ip": ()}
    found = {
        reading: evidence_prior(
            compiled,
            observations,
            recorded,
            linked_kinds=["magnetic"],
            readings=readings,
            reading=reading,
        )
        for reading in ("all", "leave_sources_out", "declared")
    }
    weights, record = found["declared"]
    priors = compiled.model.priors
    total = sum(priors.values())
    assert weights == pytest.approx({model: value / total for model, value in priors.items()})
    assert record["weights_scored"] == recorded
    barren = compiled.barren
    for reading, (weights, record) in found.items():
        assert record["barren"] == barren
        assert record["barren_weight"] == pytest.approx(weights.get(barren, 0.0)), reading
        assert record["barren_weight_scored"] == pytest.approx(recorded[barren])
    with pytest.raises(ValueError, match="prior_evidence"):
        evidence_prior(
            compiled, observations, recorded, linked_kinds=[], readings=readings, reading="x"
        )


def test_a_linked_calculation_reads_its_prior_by_the_setting_and_says_what_it_shares(tmp_path):
    licence = _licence(tmp_path)
    area = TARGETS[0]
    targets = [(*area[:6], {**area[6], "magnetic": ["halo"]}), *TARGETS[1:]]
    run = deposit_runs.hypotheses_run(tmp_path / "hypotheses", licence, targets)
    runs = {"licence": licence, "hypotheses": run}

    def resolved(**changes):
        ctx = _context(tmp_path, runs, link=_link(runs, economics="off", **changes))
        return drill_deposit_link.deposit_type_link(ctx), ctx

    plain, ctx = resolved()
    left, _ = resolved(prior_evidence="leave_sources_out")
    from mining_pipeline.products.deposit_hypotheses import read_results

    hypotheses = read_results(run)
    compiled = hypotheses.scored_as(load_licence(licence))
    observed = hypotheses.observations(AREA, "area")
    barren = compiled.barren
    expected = type_prior(
        score(compiled, without(observed, ["magnetics"]))["probabilities"],
        barren,
        include_barren=False,
    )
    recorded = type_prior(hypotheses.posteriors(AREA, "area"), barren, include_barren=False)
    assert dict(zip(left.types.names, left.types.prior, strict=True)) == pytest.approx(expected)
    assert dict(zip(plain.types.names, plain.types.prior, strict=True)) == pytest.approx(recorded)
    assert expected != pytest.approx(recorded)
    assert plain.record()["prior_evidence"]["prior_evidence"] == "all"
    assert left.record()["prior_evidence"]["left_out"] == ["magnetic"]
    # The declared priors, the review's elicited comparison, under the same sources.
    declared, _ = resolved(prior_evidence="declared")
    assert dict(zip(declared.types.names, declared.types.prior, strict=True)) == pytest.approx(
        type_prior(score(compiled, {})["probabilities"], barren, include_barren=False)
    )
    assert declared.record()["prior_evidence"]["barren"] == barren
    assert declared.types.linked.keys() == plain.types.linked.keys()
    # The test's survey files are none of the run's, so nothing is shared and nothing noted.
    assert plain.record()["prior_evidence"]["shares_readings_with_sources"] == {}
    assert not any("deposit-type prior" in note for note in ctx.notes)


def test_a_drill_specification_names_the_survey_files_its_geophysical_sources_read(tmp_path):
    scientific = tmp_path / "mag" / "phases" / "11" / "scientific"
    scope = scientific / "inversion" / "block_GROUND_A"
    scope.mkdir(parents=True)
    (scope / "block_GROUND_A_Scalar_Susceptibility_Model_v01.vtu").write_bytes(b"")
    manifest = {
        "sources": [
            {"processing_disposition": "RETAINED_FOR_GROUND_INTERPRETATION", "sha256": "aa"},
            {"processing_disposition": "RETAINED_FOR_INTERPRETATION", "sha256": "flown"},
            {"processing_disposition": "EXCLUDED", "sha256": "dropped"},
        ]
    }
    (scientific / f"NK{MANIFEST_SUFFIX}").write_text(json.dumps(manifest), encoding="utf-8")
    sections = tmp_path / "ip"
    sections.mkdir()
    for line, sha in (("L1", "bb"), ("L2", "")):
        (sections / f"{line}_Model_v01.parquet").write_bytes(b"")
        (sections / f"{line}_Metadata_v01.json").write_text(
            json.dumps({"line_id": line, "source_sha256": sha}), encoding="utf-8"
        )
    spec = {
        "geophysics": {
            "magnetics": {
                "models": [{"pattern": "mag/phases/11/scientific/inversion/*/*_Model_v01.vtu"}]
            },
            "ip": {"section_models": ["ip/*_Model_v01.parquet"]},
        }
    }
    found = source_readings(spec, lambda value: tmp_path / value)
    # A walked scope names its walked files; a line without a hash is named by its id.
    assert found == {"magnetics": ("sha256:aa",), "ip": ("line:L2", "sha256:bb")}
    assert source_readings({}, lambda value: tmp_path / value) == {"magnetics": (), "ip": ()}


def test_a_plan_drawn_without_barren_ground_is_labelled_conditional_on_a_deposit():
    from mining_pipeline.core.drilling.package_scene import PackageScene
    from mining_pipeline.products.drill_package_contingent import conditional_lines
    from mining_pipeline.products.proposed_holes import PROPOSED_NOTE

    def scene(link):
        found = PackageScene()
        found.deposit_link = link
        return found

    def wrap(text):
        return [text]

    link = {"include_barren": False, "prior": {"porphyry_mo": 0.6, "intrusion_related_gold": 0.4}}
    lines = conditional_lines(scene(link), wrap)
    assert lines[1] == "CONDITIONAL ON A DEPOSIT"
    assert "(porphyry_mo, intrusion_related_gold)" in lines[2]
    assert "conditional on a deposit being present" in lines[2]
    # With barren ground among the types, or without a link, a plan weighs the chance of none.
    assert conditional_lines(scene({**link, "include_barren": True}), wrap) == []
    assert conditional_lines(scene(None), wrap) == []
    assert "plans conditional on a deposit being present" in PROPOSED_NOTE
