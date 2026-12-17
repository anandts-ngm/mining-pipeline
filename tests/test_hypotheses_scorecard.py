import json
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.datasets.value_comparison import Tolerance
from mining_pipeline.core.drilling import validation
from mining_pipeline.core.interpretation import hypotheses_scorecard as card


@pytest.fixture(scope="module")
def settings():
    found, _ = card.load_settings()
    # Fewer draws keep the tests quick; the rules under test do not depend on the count.
    return found.model_copy(update={"bootstrap": {"draws": 300, "seed": 0}})


def metric(settings, name):
    return next(item for item in settings.metrics() if item.name == name)


def said(reason: str | None) -> str:
    assert reason is not None
    return reason


def places(scores, labels, *, holes=None, abstained=None):
    n = len(scores)
    return pd.DataFrame(
        {
            "unit": [f"P{k}" for k in range(n)],
            "group": [f"P{k}" for k in range(n)],
            "holes": holes or [f"H{k}" for k in range(n)],
            "role": "development",
            "label": labels,
            "score": np.asarray(scores, dtype=float),
            "abstained": abstained if abstained is not None else [False] * n,
            "retrospective": True,
        }
    )


# ---- the shared metrics -----------------------------------------------------------------------
def test_tied_units_are_taken_in_every_order_alike():
    scores = [3.0, 2.0, 2.0, 2.0, 1.0]
    labels = [False, True, False, False, True]
    # Two of the three tied units fill the top three: two thirds of a positive expected.
    assert validation.precision_at(scores, labels, 3) == pytest.approx((0 + 2 / 3) / 3)
    assert validation.lift_at(scores, labels, 3) == pytest.approx((2 / 9) / (2 / 5))
    # The first unit is a miss; among the tied three one positive comes first on average after
    # two negatives each before it with chance 1/2: rank 1 + 2/2 + 1.
    assert validation.to_first_success(scores, labels) == pytest.approx(3.0)
    metres = [100.0, 50.0, 200.0, 300.0, 10.0]
    assert validation.to_first_success(scores, labels, metres) == pytest.approx(
        100 + (200 + 300) / 2 + 50
    )
    assert validation.cost_per_success_at(scores, labels, metres, 1) is None
    assert validation.precision_at(scores, labels, 6) is None


def test_average_precision_has_known_answers():
    assert validation.average_precision([3, 2, 1], [True, False, True]) == pytest.approx(
        0.5 * 1.0 + 0.5 * (2 / 3)
    )
    assert validation.average_precision([1, 1], [True, False]) == pytest.approx(0.5)
    assert validation.average_precision([1, 2], [False, False]) is None


def test_classification_metrics_have_known_answers():
    p = np.array([[0.6, 0.3, 0.1], [0.2, 0.5, 0.3], [0.4, 0.4, 0.2]])
    observed = np.array([0, 2, 1])
    # The third row ties classes 0 and 1 for first: kept at top-1 half the time.
    assert validation.top_k_accuracy(p, observed, 1) == pytest.approx((1 + 0 + 0.5) / 3)
    assert validation.top_k_accuracy(p, observed, 2) == pytest.approx((1 + 1 + 1) / 3)
    matrix = validation.confusion_matrix(["a", "b", "b"], ["a", "a", "b"], ["a", "b"])
    assert matrix.tolist() == [[1, 1], [0, 1]]
    assert validation.macro_f1(["a", "b", "b"], ["a", "a", "b"], ["a", "b"]) == pytest.approx(
        np.mean([2 / 3, 2 / 3])
    )
    found = validation.precision_recall_f1([True, True, False], [True, False, True])
    assert found == {"precision": 0.5, "recall": 0.5, "f1": 0.5}
    table = validation.calibration_table([0.1, 0.15, 0.9, 1.0], [False, True, True, True], 2)
    assert [row["units"] for row in table] == [2, 2]
    assert table[0]["happened"] == pytest.approx(0.5)


def test_a_cluster_bootstrap_keeps_each_group_whole():
    groups = np.array(["A", "A", "B", "C", "C", "C"])
    seen = []

    def statistic(rows):
        drawn = groups[rows]
        for name, size in (("A", 2), ("C", 3)):
            assert (drawn == name).sum() % size == 0
        seen.append(len(rows))
        return float(len(rows))

    found = validation.cluster_bootstrap(statistic, groups, draws=50, seed=1)
    assert found["groups"] == 3 and found["resamples"] == 50 and found["value"] == 6.0


# ---- the scorecard's rules --------------------------------------------------------------------
def test_holes_of_one_place_count_once(settings):
    units = places([3, 2, 1, -1, -2, -3, 0.5, -0.5], [True] * 3 + [False] * 3 + [True, False])
    # A second hole drilled into the first place adds a row to its group, not a place.
    twin = units.iloc[[0]].assign(unit="P0b", holes="H0b")
    both = pd.concat([units, twin], ignore_index=True)
    found = card.measure(metric(settings, "roc_auc"), both, settings)
    assert found["places"] == 8 and found["holes"] == 9 and found["units"] == 9


def test_intervals_widen_with_fewer_places(settings):
    rng = np.random.default_rng(4)
    labels = np.tile([True, False], 20)
    scores = labels * 1.0 + rng.normal(size=40)
    many = card.measure(metric(settings, "roc_auc"), places(scores, labels), settings)
    few = card.measure(metric(settings, "roc_auc"), places(scores[:8], labels[:8]), settings)
    assert few["interval"][1] - few["interval"][0] > many["interval"][1] - many["interval"][0]
    assert many["interval_reliable"] and not few["interval_reliable"]


def test_too_few_places_of_an_outcome_are_not_measured(settings):
    found = card.measure(metric(settings, "roc_auc"), places([1, 2, 3, 4], [1, 0, 0, 0]), settings)
    assert found["value"] is None and "at least 3 of each" in found["reason"]


def test_the_population_stays_fixed_when_a_hard_place_is_dropped(settings):
    labels = [True, True, True, True, False, False, False, False]
    base = places([2.0, 1.5, 1.2, -3.0, -1.0, -1.2, -1.5, -2.0], labels)
    # The candidate no longer predicts the hard place P3 (a positive scored lowest): its fallback
    # of a support ratio of one would lift the AUC to 1, but the place stays in the population and
    # the abstention is counted against it.
    dropped = base.copy()
    dropped.loc[3, ["score", "abstained"]] = [0.0, True]
    found = card.compare(metric(settings, "roc_auc"), base, dropped, settings, Tolerance())
    assert found["candidate"]["units"] == len(base) and found["candidate"]["abstentions"] == 1
    assert found["candidate"]["value"] == pytest.approx(1.0)
    assert found["abstentions_counted_wrong"] == 1
    assert found["difference"] == pytest.approx(0.0)
    assert found["verdict"] != "better"


def test_an_abstention_both_methods_share_is_not_counted_wrong_a_second_time(settings):
    # Audit VAL-09: ten places, both methods abstain at P0 (each scored on its fallback), and
    # the candidate newly abstains at P9. Only P9 may be counted wrong.
    labels = [True] * 5 + [False] * 5
    scores = [0.0, 4.0, 3.5, 3.0, 2.5, -1.0, -1.5, -2.0, -2.5, -3.0]
    shared = [True] + [False] * 9
    base = places(scores, labels, abstained=shared)
    candidate = base.copy()
    candidate.loc[9, ["score", "abstained"]] = [0.0, True]
    judged = card.pessimistic(candidate, candidate["abstained"].to_numpy(bool) & ~np.array(shared))
    assert judged.loc[0, "score"] == 0.0 and judged.loc[9, "score"] == np.inf
    found = card.compare(metric(settings, "roc_auc"), base, candidate, settings, Tolerance())
    assert found["abstentions_counted_wrong"] == 1
    # The baseline ranks P0 (a positive at 0) above every negative; so does the candidate once
    # its shared abstention keeps its fallback, and P9 (a negative) counted above every
    # positive costs it 5 of the 25 pairs.
    assert found["baseline"]["value"] == pytest.approx(1.0)
    assert found["difference"] == pytest.approx(-5 / 25)
    # Nothing newly dropped: nothing is counted wrong.
    found = card.compare(metric(settings, "roc_auc"), base, base.copy(), settings, Tolerance())
    assert found["abstentions_counted_wrong"] == 0 and found["difference"] == pytest.approx(0.0)


def test_a_logged_level_given_a_chance_above_one_is_refused(settings):
    # Audit VAL-17: an observed-event chance is no categorical row, and one above one is no
    # chance at all.
    units = pd.DataFrame({"p_observed": [0.5, 1.25], "group": ["P0", "P1"]})
    with pytest.raises(ValueError):
        metric(settings, "log_loss").compute(units)
    units = pd.DataFrame({"p_observed": [0.5, 0.25], "group": ["P0", "P1"]})
    assert metric(settings, "log_loss").compute(units) == pytest.approx(
        -(np.log(0.5) + np.log(0.25)) / 2
    )


def test_a_candidate_within_the_tolerance_is_unchanged_and_other_labels_are_refused(settings):
    labels = [True, True, True, False, False, False]
    base = places([3, 2, 1, -1, -2, -3], labels)
    same = base.assign(score=base["score"] * (1 + 1e-12))
    found = card.compare(metric(settings, "roc_auc"), base, same, settings, Tolerance())
    assert found["verdict"] == "unchanged"
    relabelled = base.assign(label=[True, True, False, False, False, True])
    found = card.compare(metric(settings, "roc_auc"), base, relabelled, settings, Tolerance())
    assert found["verdict"] == "refused" and "labels of 2 units differ" in found["reason"]


def test_a_clearly_better_ranking_is_better(settings):
    labels = np.tile([True, False], 12)
    base = places(np.where(labels, -1.0, 1.0) + np.arange(24) * 0.01, labels)
    better = base.assign(score=np.where(labels, 1.0, -1.0) + np.arange(24) * 0.01)
    found = card.compare(metric(settings, "roc_auc"), base, better, settings, Tolerance())
    assert found["verdict"] == "better" and found["difference"] == pytest.approx(1.0)
    found = card.compare(metric(settings, "roc_auc"), better, base, settings, Tolerance())
    assert found["verdict"] == "worse"


def test_metrics_are_refused_on_labels_or_predictions_not_of_their_kind(settings):
    def reason(name, label, prediction, **kwargs):
        return card.refusal(metric(settings, name), label, prediction, **kwargs)

    # A support ratio and a relative weight rank; neither is a probability of an outcome.
    assert "probability" in reason("log_loss", "logged_level", "log10_support_ratio")
    assert "probability" in reason("brier_top_level", "logged_level", "relative_weight")
    assert reason("log_loss", "logged_level", "level_probability") is None
    # The catalogue's reading of a hole is not a deposit-type label.
    assert "independently" in reason("top_1_accuracy", "catalogue_reading", "relative_weight")
    assert "deposit-type label" in reason("macro_f1", "core_pxrf_cut", "relative_weight")
    assert reason("top_1_accuracy", "independent_type", "relative_weight") is None
    assert "probability" in reason("multiclass_log_loss", "independent_type", "relative_weight")
    # No decision threshold is declared, and a colour limit is not one.
    assert "decision threshold" in reason("precision", "core_pxrf_cut", "log10_support_ratio")
    assert reason("pr_auc", "core_pxrf_cut", "log10_support_ratio") is None
    assert "metres" in reason("metres_to_first_success", "core_pxrf_cut", "log10_support_ratio")
    assert (
        reason("metres_to_first_success", "core_pxrf_cut", "log10_support_ratio", has_cost=True)
        is None
    )


def test_what_no_series_can_feed_is_named(settings):
    series = [
        card.Series("deposit maps", "m", "core_pxrf_cut", "log10_support_ratio", places([1], [1]))
    ]
    missing = {item["metric"]: item for item in card.unmeasurable(settings.metrics(), series)}
    assert {"top_1_accuracy", "brier", "interval_iou", "precision"} <= set(missing)
    assert "roc_auc" not in missing


def test_a_prediction_after_the_hole_was_started_is_refused():
    started = datetime(2026, 10, 1, tzinfo=UTC)
    assert "postdates its label" in said(
        card.prospective_refusal(datetime(2026, 12, 6, tzinfo=UTC), started)
    )
    assert card.prospective_refusal(datetime(2026, 9, 1, tzinfo=UTC), started) is None
    assert "no recorded start" in said(
        card.prospective_refusal(datetime(2026, 9, 1, tzinfo=UTC), None)
    )


def test_a_prediction_that_read_its_labels_is_refused():
    lineage = {
        "maps-1": [("database_run", "db-1"), ("pxrf_runs", "pxrf-1")],
        "pxrf-1": [],
        "hyp-1": [("zonation_run", "zon-1")],
        "zon-1": [("database_run", "db-1")],
    }
    # The maps read the database only to test themselves.
    assert card.label_source_refusal(lineage, "maps-1", "db-1", ("database_run",)) is None
    assert "maps-1 <- db-1" in said(card.label_source_refusal(lineage, "maps-1", "db-1"))
    # A run read through another run is not exempt.
    found = said(card.label_source_refusal(lineage, "hyp-1", "db-1", ("database_run",)))
    assert "hyp-1 <- zon-1 <- db-1" in found


def test_independent_places_are_read_once_by_a_frozen_method():
    assert "no method was frozen" in said(card.independent_refusal(None, "m1", []))
    assert "not the one frozen" in said(card.independent_refusal("m0", "m1", []))
    assert card.independent_refusal("m1", "m1", [card.Look("2026-12-11", "m1")]) is None
    found = said(card.independent_refusal("m1", "m1", [card.Look("2026-12-11", "m0")]))
    assert "development data" in found


def test_a_frozen_benchmark_refuses_tampering_and_other_settings(tmp_path):
    from mining_pipeline.core.datasets.fingerprints import sha256_json
    from mining_pipeline.engine.storage import run_scorecard

    _, digest = card.load_settings()
    content = {"schema": run_scorecard.FROZEN_SCHEMA, "settings": {"sha256": digest}}
    path = tmp_path / "frozen.json"
    path.write_text(json.dumps({"content": content, "content_sha256": sha256_json(content)}))
    assert run_scorecard.read_frozen(path) == content
    path.write_text(
        json.dumps({"content": {**content, "x": 1}, "content_sha256": sha256_json(content)})
    )
    with pytest.raises(ValueError, match="changed after it was frozen"):
        run_scorecard.read_frozen(path)
    other = {**content, "settings": {"sha256": "0" * 64}}
    path.write_text(json.dumps({"content": other, "content_sha256": sha256_json(other)}))
    with pytest.raises(ValueError, match="other scorecard settings"):
        run_scorecard.read_frozen(path)


def test_a_check_unit_the_candidate_lacks_falls_back_and_a_renumbered_body_does_not():
    from mining_pipeline.engine.storage.run_scorecard import _fixed

    def units(rows):
        return pd.DataFrame(
            [
                {"unit": unit, "group": unit.split(" · ")[0], "holes": unit.split(" · ")[0],
                 "role": "development", "observed": "inside", "label_source": "recent",
                 "p_observed": p, "p_mode": p, "mode_observed": 1.0, "abstained": False,
                 "retrospective": True}
                for unit, p in rows
            ]
        )  # fmt: skip

    base = card.Series("deposit check", "logged levels · body", "logged_level",
                       "level_probability", units([("H1 · ip · B-01", 0.6), ("H2 · ip · B-02", 0.7)]))  # fmt: skip
    candidate = [
        card.Series("deposit check", "logged levels · body", "logged_level", "level_probability",
                    units([("H1 · ip · B-09", 0.5)])),
        card.Series("deposit check", "logged levels · area", "logged_level", "level_probability",
                    units([("H2 · ip · Zuun", 0.3)])),
    ]  # fmt: skip
    fixed = _fixed(base, candidate)
    assert fixed["unit"].tolist() == base.units["unit"].tolist()
    assert fixed["abstained"].tolist() == [False, True]
    assert fixed["p_observed"].tolist() == [0.5, 0.3]


# ---- the scorecard's guards (audit VAL-08) ----------------------------------------------------
def _level_units(prefix: str, role: str, p: float) -> list[dict]:
    return [
        {"unit": f"{prefix}{k} · ip · licence priors", "group": f"{prefix}{k}",
         "holes": f"{prefix}{k}", "role": role, "observed": "inside", "label_source": "recent",
         "p_observed": p, "p_mode": p, "mode_observed": float(k % 2), "abstained": False,
         "retrospective": True, "started": "2026-01-01"}
        for k in range(6)
    ]  # fmt: skip


def signed_protocol():
    """The protocol in force, signed: the owner's signature changes no digest."""

    from mining_pipeline.core.interpretation import validation_protocol as vp

    protocol, digest = vp.load_protocol()
    signature = vp.Signature(signed_by="test owner", signed_on=protocol.frozen_on)
    return protocol.model_copy(update={"signature": signature}), digest


def unsigned_protocol():
    """The protocol in force with its signature taken off: what the scorecard refuses."""

    from mining_pipeline.core.interpretation import validation_protocol as vp

    protocol, digest = vp.load_protocol()
    return protocol.model_copy(update={"signature": vp.Signature()}), digest


def _scored_with(monkeypatch, tmp_path, *, frozen_method=None, fail=False, protocol=None):
    from mining_pipeline.core.interpretation import validation_protocol as vp
    from mining_pipeline.engine.storage import run_scorecard as rs

    protocol, protocol_digest = protocol or signed_protocol()
    monkeypatch.setattr(vp, "load_protocol", lambda: (protocol, protocol_digest))

    name = "logged levels · licence priors"
    base = pd.DataFrame(
        _level_units("D", "development", 0.6) + _level_units("I", "independent", 0.6)
    )
    # The candidate changes only its predictions of the independent holes.
    changed = base.copy()
    changed.loc[changed["role"] == "independent", ["p_observed", "p_mode"]] = 0.1
    _, digest = card.load_settings()
    content = {
        "declaration": {
            "schema": "mining-pipeline.hypotheses-benchmark.v1", "name": "t", "licence": "t",
            "baseline": {"approved": "test"},
            "roles": {"default": "development", "basis": "test",
                      "holes": {f"I{k}": "independent" for k in range(6)}},
            "independent": {"frozen_method": frozen_method},
        },
        "tolerance": {"absolute": 1e-9, "relative": 1e-9},
        "record": {"check": {"leading": {"D0": "a", "I0": "a"}, "falsified": {"uniform": []}}},
        "series": [{"source": "deposit check", "name": name, "label_kind": "logged_level",
                    "prediction_kind": "level_probability", "provenance": {"sources": []},
                    "has_cost": False, "units": base.to_dict("records")}],
        "baseline": {}, "frozen_at": "2026-12-01T00:00:00+00:00",
        "settings": {"sha256": digest},
        "protocol": vp.record(protocol, protocol_digest),
    }  # fmt: skip
    candidate = card.Series("deposit check", name, "logged_level", "level_probability", changed)
    record = {"check": {"leading": {"D0": "a", "I0": "b"}, "falsified": {"uniform": ["b"]}}}

    def side_series(*_args, **_kwargs):
        if fail:
            raise RuntimeError("the candidate's runs could not be read")
        return [candidate], record

    monkeypatch.setattr(rs, "read_frozen", lambda path: content)
    monkeypatch.setattr(rs, "_read", lambda path, workflow, base=None: path and object())
    monkeypatch.setattr(
        rs,
        "identity",
        lambda run: {
            "run_id": "c",
            "workflow": rs.HYPOTHESES,
            "finished_at": "2025-12-01T00:00:00+00:00",
        },
    )
    monkeypatch.setattr(rs, "_leakage", lambda side: [])
    monkeypatch.setattr(rs, "_side_series", side_series)
    frozen = tmp_path / "frozen.json"
    return rs.score(frozen, hypotheses=tmp_path, check=tmp_path), frozen


def test_a_refused_dataset_enters_no_part_of_the_scorecard(monkeypatch, tmp_path):
    result, frozen = _scored_with(monkeypatch, tmp_path)
    independent = [row for row in result["rows"] if row["role"] == "independent"]
    assert independent and all(row["status"] == "refused" for row in independent)
    # The independent holes' changed predictions reach no regression, calibration or change.
    assert result["regression"]["numerical"] == []
    assert result["regression"]["interpretive"] == []
    assert result["regression"]["datasets_left_out"] == ["independent"]
    for table in result["calibration"]:
        assert sum(row["units"] for row in table["table"]) == 6
    assert not Path(str(frozen) + ".looks.json").exists()


def test_a_reading_of_the_independent_dataset_is_logged_before_its_labels_are_read(
    monkeypatch, tmp_path
):
    from mining_pipeline.engine.storage import run_scorecard as rs

    method = rs._method([{"run_id": "c", "workflow": rs.HYPOTHESES,
                          "finished_at": "2025-12-01T00:00:00+00:00"}])  # fmt: skip
    with pytest.raises(RuntimeError):
        _scored_with(monkeypatch, tmp_path, frozen_method=method, fail=True)
    looks = json.loads((tmp_path / "frozen.json.looks.json").read_text("utf-8"))
    assert [look["method"] for look in looks] == [method]
    assert not (tmp_path / "frozen.json.looks.lock").exists()


def test_a_prospective_series_is_dated_by_its_own_prediction_run():
    from mining_pipeline.engine.storage import run_scorecard as rs

    units = pd.DataFrame([{"unit": "P0", "group": "P0", "holes": "H0", "role": "prospective",
                           "started": "2026-02-01"}])  # fmt: skip
    maps = card.Series("deposit maps", "m · s", "core_pxrf_cut", "log10_support_ratio", units)
    identities = {
        "maps": {"finished_at": "2026-03-01T00:00:00+00:00"},
        "hypotheses": {"finished_at": "2026-01-01T00:00:00+00:00"},
    }
    protocol, _ = signed_protocol()
    guards = rs._role_guards(maps, frozen_method=None, method="m", looks=[],
                             identities=identities, lineage=[], protocol=protocol)  # fmt: skip
    assert "postdates its label" in said(guards["prospective"])
    # A prediction whose lineage reaches its labels is refused in every dataset.
    development = card.Series("deposit maps", "m · s", "core_pxrf_cut", "log10_support_ratio",
                              units.assign(role="development"))  # fmt: skip
    guards = rs._role_guards(development, frozen_method=None, method="m", looks=[],
                             identities=identities, lineage=["run: read its labels"])  # fmt: skip
    assert "read the run its labels come from" in said(guards["development"])


def test_the_method_digest_changes_with_every_part_that_changes_a_prediction():
    from mining_pipeline.engine.storage import run_scorecard as rs

    item = {"workflow": rs.HYPOTHESES, "workflow_code_sha256": "c",
            "methodology_contract_sha256": "m", "native_specification_sha256": "s",
            "bound_configuration_sha256": {"deposit_models/a.json": "1"},
            "run_id": "r1", "finished_at": "2026-01-01"}  # fmt: skip
    method = rs._method([item])
    assert rs._method([{**item, "run_id": "r2", "finished_at": "2026-02-01"}]) == method
    for part, value in (
        ("methodology_contract_sha256", "m2"),
        ("native_specification_sha256", "s2"),
        ("bound_configuration_sha256", {"deposit_models/a.json": "1", "other/a.json": "2"}),
    ):
        assert rs._method([{**item, part: value}]) != method
