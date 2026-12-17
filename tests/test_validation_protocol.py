"""The frozen validation protocol (audit VAL-06 and VAL-11): its file, its freeze, the refusals
it adds to the scorecard, and its endpoint, grouping, null and acceptance on known answers."""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.interpretation import hypotheses_scorecard as card
from mining_pipeline.core.interpretation import validation_protocol as vp
from tests.test_hypotheses_scorecard import (
    _scored_with,
    said,
    signed_protocol,
    unsigned_protocol,
)


def test_the_protocol_file_is_the_one_frozen_and_every_number_has_a_basis():
    from mining_pipeline.core.methodology import methodology_resource_bytes

    protocol, digest = vp.load_protocol()
    # Changing the file without a new version and registration fails here first.
    assert vp.FROZEN[protocol.version] == digest
    # Signed 17 December 2026; the signature is outside the frozen digest.
    assert protocol.signed
    document = json.loads(methodology_resource_bytes(vp.FILE))
    assert set(protocol.applies_to) == {"independent", "prospective"}
    assert set(protocol.applies_to) < set(card.ROLES)
    with pytest.raises(ValueError, match="gives no basis for acceptance.significance"):
        vp.Protocol.model_validate(
            {**document, "basis": {k: v for k, v in document["basis"].items()
                                   if k != "acceptance.significance"}}
        )  # fmt: skip
    with pytest.raises(ValueError, match="unknown independence links"):
        vp.Protocol.model_validate(
            {**document, "independence": {**document["independence"], "links": ["nearby"]}}
        )
    # The owner's signature changes no digest; any other change does.
    signed = {**document, "signature": {"signed_by": "owner", "signed_on": "2026-12-18"}}
    assert vp.digest(signed) == digest
    moved = {**document, "acceptance": {**document["acceptance"], "significance": 0.1}}
    assert vp.digest(moved) != digest


def test_a_protocol_unfrozen_unsigned_changed_or_not_the_benchmarks_is_refused():
    protocol, digest = signed_protocol()
    frozen = vp.record(protocol, digest)
    assert vp.refusal(protocol, digest, frozen) is None
    assert "never frozen" in said(vp.refusal(protocol, digest, frozen, registry={}))
    changed = said(vp.refusal(protocol, digest, frozen, registry={protocol.version: "0" * 64}))
    assert "changed after its freeze" in changed
    unsigned, _ = unsigned_protocol()
    assert "awaits the owner's signature" in said(vp.refusal(unsigned, digest, frozen))
    assert "frozen under no validation protocol" in said(vp.refusal(protocol, digest, None))
    other = {**frozen, "version": "0.9.0", "sha256": "f" * 64}
    assert "frozen under validation protocol 0.9.0" in said(vp.refusal(protocol, digest, other))


def test_every_metric_but_the_endpoint_is_refused_on_the_independent_dataset(monkeypatch, tmp_path):
    from mining_pipeline.engine.storage import run_scorecard as rs

    method = rs._method([{"run_id": "c", "workflow": rs.HYPOTHESES,
                          "finished_at": "2025-12-01T00:00:00+00:00"}])  # fmt: skip
    result, _ = _scored_with(monkeypatch, tmp_path, frozen_method=method)
    independent = [row for row in result["rows"] if row["role"] == "independent"]
    assert independent and all(row["status"] == "refused" for row in independent)
    assert all("not the endpoint of the frozen validation protocol" in row["reason"]
               for row in independent)  # fmt: skip
    # The development holes are scored as they were.
    development = [row for row in result["rows"] if row["role"] == "development"]
    assert any(row["status"] == "measured" for row in development)
    assert result["validation"]["protocol"]["refusal"] is None


def test_an_unsigned_protocol_refuses_the_independent_dataset_before_any_label(
    monkeypatch, tmp_path
):
    from mining_pipeline.engine.storage import run_scorecard as rs

    method = rs._method([{"run_id": "c", "workflow": rs.HYPOTHESES,
                          "finished_at": "2025-12-01T00:00:00+00:00"}])  # fmt: skip
    result, frozen = _scored_with(
        monkeypatch, tmp_path, frozen_method=method, protocol=unsigned_protocol()
    )
    independent = [row for row in result["rows"] if row["role"] == "independent"]
    assert independent and all(
        "awaits the owner's signature" in row["reason"] for row in independent
    )
    assert result["regression"]["datasets_left_out"] == ["independent"]
    # Refused before any label was read, so no reading is logged.
    assert not (tmp_path / "frozen.json.looks.json").exists()


def test_a_prospective_hole_started_before_the_freeze_is_refused():
    from mining_pipeline.engine.storage import run_scorecard as rs

    protocol, _ = signed_protocol()
    identities = {"maps": {"finished_at": "2026-01-01T00:00:00+00:00"}}

    def guard(started: str, **given) -> str | None:
        units = pd.DataFrame([{"unit": "P0", "group": "P0", "holes": "H0",
                               "role": "prospective", "started": started}])  # fmt: skip
        series = card.Series("deposit maps", "m · against_barren", "core_pxrf_cut",
                             "log10_support_ratio", units)  # fmt: skip
        found = rs._role_guards(series, frozen_method=None, method="m", looks=[],
                                identities=identities, lineage=[], **given)  # fmt: skip
        return found["prospective"]

    assert "before the validation protocol was frozen" in said(
        guard("2026-12-01", protocol=protocol)
    )
    assert guard("2027-03-01", protocol=protocol) is None
    assert "awaits the owner's signature" in said(
        guard("2027-03-01", protocol=protocol, protocol_refusal="awaits the owner's signature")
    )
    assert "no validation protocol" in said(guard("2027-03-01"))


def _rows(scores, labels, *, groups=None, model="m", abstained=None) -> pd.DataFrame:
    count = len(scores)
    return pd.DataFrame(
        {
            "model": model,
            "unit": [f"{model}-P{k}" for k in range(count)],
            "group": groups if groups is not None else [f"G{k}" for k in range(count)],
            "label": labels,
            "score": scores,
            "abstained": abstained if abstained is not None else [False] * count,
        }
    )


def test_the_endpoint_on_known_rankings():
    labels = [True] * 6 + [False] * 6
    perfect = _rows(np.arange(12, 0, -1.0), labels)
    assert vp.endpoint(perfect) == 1.0
    assert vp.endpoint(perfect.assign(score=-perfect["score"])) == 0.0
    assert vp.endpoint(perfect.assign(score=1.0)) == 0.5
    # Two models are ranked each on its own scale: a model whose scores all exceed the other's
    # gains nothing from it.
    shifted = pd.concat([perfect, _rows(np.arange(12, 0, -1.0) + 100.0, labels, model="n")])
    assert vp.endpoint(shifted) == 1.0


def test_an_abstained_place_takes_the_fallback_score_whatever_it_holds():
    protocol, _ = signed_protocol()
    labels = [True] * 6 + [False] * 6
    rows = _rows(np.r_[np.full(6, 2.0), np.full(6, -2.0)], labels)
    gaming = rows.assign(
        abstained=[True] + [False] * 11, score=np.r_[99.0, rows["score"].to_numpy()[1:]]
    )
    honest = gaming.assign(score=np.r_[0.0, rows["score"].to_numpy()[1:]])
    assert vp.evaluate(gaming, protocol)["value"] == vp.evaluate(honest, protocol)["value"]
    assert vp.evaluate(gaming, protocol)["abstained_places"] == 1


def test_holes_join_by_place_evidence_window_and_acquisition():
    collars = pd.DataFrame(
        {
            "hole_id": ["A", "B", "C", "D", "E"],
            "easting": [0.0, 400.0, 2_000.0, 5_000.0, 9_000.0],
            "northing": 0.0,
            "elevation_m": 1_000.0,
            "azimuth_deg": 0.0,
            "dip_deg": 90.0,
            "length_m": 100.0,
        }
    )
    places = [["A"], ["B"], ["C"], ["D"], ["E", "F"]]
    found = vp.independence_groups(collars, places, window_m=500.0, acquisition={"x": ["C", "D"]})
    # A and B are 400 m apart, within each other's windows; C and D share an acquisition; E and
    # F are one place, F having no collar.
    assert found == {"A": "A + B", "B": "A + B", "C": "C + D", "D": "C + D",
                     "E": "E + F", "F": "E + F"}  # fmt: skip
    apart = vp.independence_groups(collars, places, window_m=300.0, acquisition={"x": ["C", "D"]})
    assert len(set(apart.values())) == 4
    alone = vp.independence_groups(collars, places, window_m=500.0, links=("place",))
    assert len(set(alone.values())) == 5
    # An inclined hole reaches its neighbour's window along its trace, not at its collar.
    inclined = collars.assign(azimuth_deg=90.0, dip_deg=10.0, length_m=1_500.0)
    reaching = vp.independence_groups(inclined, places, window_m=500.0, links=("evidence_window",))
    assert reaching["C"] == reaching["A"]


def test_the_matched_null_exchanges_labels_only_among_groups_of_one_coverage(monkeypatch):
    abstained = [True] * 4 + [False] * 8
    labels = [True] * 4 + [True, True, False, False, False, False, True, False]
    rows = _rows(np.arange(12.0), labels, abstained=abstained)
    seen = []

    def recorded(frame):
        seen.append(frame["label"].to_numpy(bool).copy())
        return 0.5

    monkeypatch.setattr(vp, "endpoint", recorded)
    _, arrangements = vp.matched_null(rows, draws=200, seed=1)
    drawn = np.array(seen)
    # The abstained groups only ever exchange among themselves, all of them positive.
    assert drawn[:, :4].all()
    assert set(drawn[:, 4:].sum(axis=1)) == {3}
    assert arrangements == 1 * 56


def test_the_verdict_on_known_answers():
    protocol, _ = signed_protocol()
    labels = [True] * 6 + [False] * 6
    perfect = _rows(np.arange(12, 0, -1.0), labels)
    met = vp.evaluate(perfect, protocol)
    assert met["verdict"] == vp.MEETS and met["groups"] == 12
    assert met["p_value"] <= 0.05 and met["interval"][0] > met["null_median"]
    inverted = vp.evaluate(perfect.assign(score=-perfect["score"]), protocol)
    assert inverted["verdict"] == vp.DOES_NOT_MEET
    # Twelve places in six groups of two: too few independent groups, whatever the ranking.
    paired = vp.evaluate(perfect.assign(group=[f"G{k // 2}" for k in range(12)]), protocol)
    assert paired["verdict"] == vp.INSUFFICIENT and "6 independence groups" in paired["reason"]
    # Two groups of one outcome decide nothing.
    few = vp.evaluate(_rows(np.arange(12, 0, -1.0), [True] * 2 + [False] * 10), protocol)
    assert few["verdict"] == vp.INSUFFICIENT and "2 groups reach the cut" in few["reason"]
    # Groups that can exchange with no other leave the null too few arrangements.
    lonely = perfect.assign(abstained=[k % 2 == 0 for k in range(12)])
    lonely = lonely.assign(model=[f"m{k // 4}" for k in range(12)])
    found = vp.evaluate(lonely, protocol)
    assert found["null_arrangements"] < 20 and found["verdict"] == vp.INSUFFICIENT
    assert "distinct arrangements" in found["reason"]
