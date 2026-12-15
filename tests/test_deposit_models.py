"""The general deposit-model catalogue, a licence's choice among it, and the posterior they give."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from mining_pipeline.core.interpretation import deposit_hypotheses as hypotheses
from mining_pipeline.core.interpretation import deposit_models as catalogue_module
from mining_pipeline.core.interpretation.deposit_models import (
    CUTS,
    LEVELS,
    Catalogue,
    LicenceHypotheses,
    compile_hypotheses,
    load_catalogue,
    load_licence,
)

ROOT = Path(__file__).resolve().parents[1]
CATALOGUE = ROOT / "config" / "methodology" / "deposit_models.json"
LIBRARY = ROOT / "config" / "methodology" / "mineral_systems.json"
NUDENGIIN_KHAR = ROOT / "config" / "interpretation" / "nudengiin_khar_deposit_priors.json"


def _document() -> dict:
    return json.loads(CATALOGUE.read_text(encoding="utf-8"))


def _groups() -> dict[str, tuple[str, ...]]:
    library = json.loads(LIBRARY.read_text(encoding="utf-8"))
    return {key: tuple(item["groups"]) for key, item in library["systems"].items()}


def _licence(models: dict[str, float], kinds=("uninformative",), **extra) -> LicenceHypotheses:
    return LicenceHypotheses.model_validate(
        {
            "schema": catalogue_module.LICENCE_SCHEMA,
            "project": "Test",
            "status": "test",
            "basis": "test",
            "catalogue": str(CATALOGUE),
            "models": {
                key: {"prior": prior, "basis": "test", "basis_kind": list(kinds)}
                for key, prior in models.items()
            },
            **extra,
        }
    )


def _compiled(models: dict[str, float], **extra):
    return compile_hypotheses(
        Catalogue.model_validate(_document()), _licence(models, **extra), _groups()
    )


# --------------------------------------------------------------------------- the scorer


def test_a_model_scores_the_evidence_and_levels_it_declares():
    model = hypotheses.HypothesisModel(
        hypotheses={"a": {"label": "A"}, "b": {"label": "B"}},
        priors={"a": 0.5, "b": 0.5},
        likelihoods={"colour": {"a": {"red": 0.8, "blue": 0.2}, "b": {"red": 0.2, "blue": 0.8}}},
        elements={},
        cuts={},
        document={},
        levels={"colour": ("red", "blue")},
    )
    scored = hypotheses.posterior(model, {"colour": "red"})
    assert scored["probabilities"] == pytest.approx({"a": 0.8, "b": 0.2})
    assert scored["contributions"]["colour"]["relative"]["a"] == pytest.approx(1.6)
    with pytest.raises(ValueError, match="no level"):
        hypotheses.posterior(model, {"colour": "green"})


def test_observations_sharing_a_weight_count_as_one():
    model = hypotheses.HypothesisModel(
        hypotheses={"a": {"label": "A"}, "b": {"label": "B"}},
        priors={"a": 0.5, "b": 0.5},
        likelihoods={
            name: {"a": {"red": 0.8, "blue": 0.2}, "b": {"red": 0.2, "blue": 0.8}}
            for name in ("one", "two")
        },
        elements={},
        cuts={},
        document={},
        levels={"one": ("red", "blue"), "two": ("red", "blue")},
    )
    twice = hypotheses.posterior(model, {"one": "red", "two": "red"})
    assert twice["probabilities"]["a"] == pytest.approx(0.64 / 0.68)
    # The same fact read twice, each at half weight, scores as the fact read once.
    once = hypotheses.posterior(
        model, {"one": "red", "two": "red"}, weights={"one": 0.5, "two": 0.5}
    )
    assert once["probabilities"]["a"] == pytest.approx(0.8)
    assert once["contributions"]["one"]["weight"] == 0.5
    assert once["contributions"]["one"]["likelihood"]["a"] == pytest.approx(0.8**0.5)
    with pytest.raises(ValueError, match="weight"):
        hypotheses.posterior(model, {"one": "red"}, weights={"one": 2.0})


def test_an_observation_is_scored_given_the_levels_its_target_was_selected_for():
    model = hypotheses.HypothesisModel(
        hypotheses={"a": {"label": "A"}, "b": {"label": "B"}},
        priors={"a": 0.5, "b": 0.5},
        likelihoods={
            "ip": {
                "a": {"conductive": 0.6, "resistive": 0.2, "quiet": 0.2},
                "b": {"conductive": 0.1, "resistive": 0.1, "quiet": 0.8},
            }
        },
        elements={},
        cuts={},
        document={},
        levels={"ip": ("conductive", "resistive", "quiet")},
    )
    # Scored as a target in general, a chargeable body counts its being chargeable for "a".
    plain = hypotheses.posterior(model, {"ip": "conductive"})
    assert plain["probabilities"]["a"] == pytest.approx(0.6 / 0.7)
    # Given that it was drawn as chargeable, only conductive against resistive counts.
    given = hypotheses.posterior(
        model, {"ip": "conductive"}, given={"ip": ("conductive", "resistive")}
    )
    assert given["contributions"]["ip"]["likelihood"] == pytest.approx({"a": 0.75, "b": 0.5})
    assert given["contributions"]["ip"]["given"] == ["conductive", "resistive"]
    assert given["probabilities"]["a"] == pytest.approx(0.75 / 1.25)
    # A level that is its whole selection says nothing.
    whole = hypotheses.posterior(
        model, {"ip": ("conductive", "resistive")}, given={"ip": ("conductive", "resistive")}
    )
    assert whole["probabilities"] == pytest.approx(model.priors)
    assert whole["log_likelihood"] == pytest.approx({"a": 0.0, "b": 0.0})
    with pytest.raises(ValueError, match="outside the selection"):
        hypotheses.posterior(model, {"ip": "quiet"}, given={"ip": ("conductive", "resistive")})


def test_the_log_likelihood_gives_support_ratios_that_do_not_depend_on_the_priors():
    from mining_pipeline.core.interpretation.evidence_contract import (
        support_ratios,
    )

    compiled = _compiled({"porphyry_mo": 0.2, "cu_zn_vms": 0.2, "barren_lithology": 0.6})
    observed = {"ip": "chargeable_resistive", "host_rock": "felsic_intrusive"}
    scored = hypotheses.posterior(compiled.model, observed)
    factors = support_ratios(scored["log_likelihood"], compiled.barren)
    rows = compiled.model.likelihoods
    expected = (
        rows["ip"]["porphyry_mo"]["chargeable_resistive"]
        * rows["host_rock"]["porphyry_mo"]["felsic_intrusive"]
    ) / (
        rows["ip"]["barren_lithology"]["chargeable_resistive"]
        * rows["host_rock"]["barren_lithology"]["felsic_intrusive"]
    )
    assert factors["porphyry_mo"] == pytest.approx(expected)
    assert factors["barren_lithology"] == 1.0
    # The same ratio is the posterior odds over the prior odds.
    p, prior = scored["probabilities"], compiled.model.priors
    assert factors["porphyry_mo"] == pytest.approx(
        (p["porphyry_mo"] / prior["porphyry_mo"]) / (p["barren_lithology"] / 0.6)
    )


# --------------------------------------------------------------------------- the catalogue


def test_the_shipped_catalogue_holds_every_model_the_licences_name():
    catalogue, library = load_catalogue(CATALOGUE)
    # Nergui Undur's eight readings (its Ag-base-metal vein is the polymetallic vein and its Fe-Zn
    # skarn lens the Fe-Zn skarn) and the models Nudengiin Khar's sub-area specifications name.
    assert {
        "porphyry_cu_mo",
        "fe_zn_skarn",
        "buried_intrusion",
        "polymetallic_vein",
        "epithermal_ag_au",
        "greisen",
        "intrusion_related_gold",
        "barren_lithology",
        "porphyry_mo",
        "cu_au_skarn",
        "cu_zn_vms",
        "pyritic_silicified_replacement",
    } <= set(catalogue.models)
    assert "owner's review" in catalogue.status
    for key, model in catalogue.models.items():
        assert set(model.mineral_systems) <= set(library.systems), key
        assert set(model.alteration_groups) <= set(library.groups), key
        assert model.grade_tonnage.basis and model.references, key


def test_every_row_of_the_catalogue_is_a_proper_distribution_beside_its_basis():
    catalogue, _ = load_catalogue(CATALOGUE)
    rows = [("unlinked.geochemistry", "geochemistry", catalogue.unlinked.geochemistry)]
    rows.append(("unlinked.mineral_system", "mineral_system", catalogue.unlinked.mineral_system))
    for key, model in catalogue.models.items():
        for name, row in model.likelihoods.rows().items():
            kind = name.split(":", 1)[0].removesuffix("_other")
            rows.append((f"{key}.{name}", kind, row))
    assert len(rows) > 12 * len(catalogue_module.SINGLE)
    for where, kind, row in rows:
        assert set(row.likelihood) == set(LEVELS[kind]), where
        assert sum(row.likelihood.values()) == pytest.approx(1.0), where
        assert row.basis.strip(), where
    for kind, item in catalogue.evidence.items():
        assert item.levels == LEVELS[kind] and item.definition
        assert set(item.cuts) == set(CUTS[kind])
        assert all(cut.basis.strip() for cut in item.cuts.values()), kind


def _break(document: dict, change) -> dict:
    document = copy.deepcopy(document)
    change(document)
    return document


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            lambda d: d["models"]["greisen"]["likelihoods"]["ip"]["likelihood"].update(
                not_chargeable=0.9
            ),
            "sums to",
        ),
        (lambda d: d["models"]["greisen"]["likelihoods"]["ip"].pop("basis"), "basis"),
        (
            lambda d: d["models"]["greisen"]["likelihoods"]["magnetic"]["likelihood"].update(
                strong=0.0
            ),
            "levels",
        ),
        (lambda d: d["evidence"]["magnetic"]["cuts"].pop("direct_from_percentile"), "cuts"),
        (
            lambda d: d["evidence"]["size"]["cuts"].update(
                giant_from_m={"value": 5000, "basis": "x"}
            ),
            "cuts",
        ),
        (lambda d: d["evidence"]["size"]["cuts"]["small_below_m"].pop("basis"), "basis"),
        (lambda d: d["models"]["greisen"]["mineral_systems"].append("skarn"), "mineral_system row"),
        (lambda d: d["models"]["greisen"]["grade_tonnage"].pop("basis"), "basis"),
        # A model naming neither its grade-tonnage models nor a no_model entry would go unvalued
        # without a reason; one naming both is ambiguous.
        (lambda d: d["models"]["greisen"]["grade_tonnage"].update(models=[]), "either"),
        (
            lambda d: d["models"]["greisen"]["grade_tonnage"].update(no_model="w_greisen"),
            "either",
        ),
        (lambda d: d["evidence"]["ip"]["cuts"].pop("chargeable_from_ratio"), "cuts"),
        (lambda d: d["priors"]["basis_kinds"].update(soils="the soils"), "basis kinds"),
        (lambda d: d["priors"]["barren"].update(model="rock"), "barren model"),
        (lambda d: d["priors"]["barren"]["minimum"].update(value=1.0), "barren minimum"),
        (
            lambda d: d["priors"]["barren"]["from_map"]["generic_share"].update(value=1.0),
            "generic share",
        ),
        (lambda d: d["priors"]["barren"]["from_map"].pop("basis"), "basis"),
        (lambda d: d.pop("priors"), "priors"),
        (lambda d: d["evidence"]["intrusion_proximity"]["given"].pop("basis"), "basis"),
        (
            lambda d: d["evidence"]["intrusion_proximity"]["given"]["implies"].update(
                granite="inside"
            ),
            "no level",
        ),
        (
            lambda d: d["evidence"]["intrusion_proximity"]["given"]["implies"].update(
                volcanic="beside"
            ),
            "no level",
        ),
        (
            lambda d: d["evidence"]["intrusion_proximity"]["given"].update(kind="geochemistry"),
            "single kind",
        ),
        (
            lambda d: d["evidence"]["host_rock"].update(
                given={
                    "kind": "magnetic",
                    "implies": {"direct": "felsic_intrusive"},
                    "basis": "x",
                }
            ),
            "itself conditioned",
        ),
    ],
)
def test_an_improper_or_unexplained_catalogue_is_refused(change, message):
    with pytest.raises(ValueError, match=message):
        Catalogue.model_validate(_break(_document(), change))


def test_the_catalogue_scores_proximity_given_the_host_rock():
    # The same map polygons give both kinds, so the catalogue scores the band given the host:
    # an intrusive host fixes it at inside, and the host rows are kept as stated.
    compiled = _compiled({"greisen": 0.25, "porphyry_mo": 0.25, "barren_lithology": 0.5})
    link = compiled.model.conditionals["intrusion_proximity"]
    assert link.given == "host_rock"
    assert link.implies == {"felsic_intrusive": "inside", "intermediate_mafic_intrusive": "inside"}
    for key in compiled.model.keys:
        marginal = hypotheses.marginal_row(compiled.model, "intrusion_proximity", key)
        host = compiled.model.likelihoods["host_rock"][key]
        assert sum(marginal.values()) == pytest.approx(1.0)
        assert marginal["inside"] == pytest.approx(
            host["felsic_intrusive"] + host["intermediate_mafic_intrusive"]
        )


def test_barren_ground_takes_its_map_rows_from_the_licences_own_shares():
    from mining_pipeline.core.interpretation.evidence_contract import (
        Observation,
        score,
    )

    models = {"greisen": 0.25, "epithermal_ag_au": 0.25, "barren_lithology": 0.5}
    compiled = _compiled(models)
    rule = compiled.catalogue.priors.barren.from_map
    assert rule is not None and rule.basis.strip() and rule.generic_share.basis.strip()
    weight = rule.generic_share.value
    generic = dict(compiled.model.likelihoods["host_rock"]["barren_lithology"])
    shares = {
        "host_rock": {"felsic_intrusive": 0.6, "volcanic": 0.3, "carbonate": 0.1},
        "intrusion_proximity": {"inside": 0.6, "proximal": 0.1, "distal": 0.1, "remote": 0.2},
    }
    local = catalogue_module.barren_from_shares(compiled, shares, source="a test map")
    row = local.model.likelihoods["host_rock"]["barren_lithology"]
    # The map's shares, with the declared share of the catalogue's generic row mixed in, so a
    # class the map does not draw stays possible.
    assert row["felsic_intrusive"] == pytest.approx(
        (1 - weight) * 0.6 + weight * generic["felsic_intrusive"]
    )
    assert row["clastic"] == pytest.approx(weight * generic["clastic"]) and row["clastic"] > 0
    assert sum(row.values()) == pytest.approx(1.0)
    # The deposit models keep their rows: they describe a deposit type wherever it occurs.
    for key in ("greisen", "epithermal_ag_au"):
        for kind in catalogue_module.MAP_KINDS:
            assert local.model.likelihoods[kind][key] == compiled.model.likelihoods[kind][key]
    assert "a test map" in local.bases["host_rock"]["barren_lithology"]
    assert local.barren_rows is not None
    assert local.barren_rows["shares"]["host_rock"]["felsic_intrusive"] == pytest.approx(0.6)
    # On a licence that is mostly granite, ground on granite favours greisen far less than
    # against the generic row (0.8 / 0.15, about 5.3 times).
    granite = {
        "host_rock": Observation(("felsic_intrusive",), "test"),
        "intrusion_proximity": Observation(("inside",), "test"),
    }
    before = score(compiled, granite)["support_ratios"]["greisen"]
    after = score(local, granite)["support_ratios"]["greisen"]
    assert before == pytest.approx(0.8 / generic["felsic_intrusive"])
    assert after == pytest.approx(0.8 / row["felsic_intrusive"])
    assert after < before / 3


def test_barren_ground_keeps_the_catalogues_rows_without_the_rule_or_the_map():
    document = _document()
    document["priors"]["barren"].pop("from_map")
    compiled = compile_hypotheses(
        Catalogue.model_validate(document),
        _licence({"greisen": 0.5, "barren_lithology": 0.5}),
        _groups(),
    )
    shares = {"host_rock": {"felsic_intrusive": 1.0}}
    assert catalogue_module.barren_from_shares(compiled, shares, source="x") is compiled
    declared = _compiled({"greisen": 0.5, "barren_lithology": 0.5})
    unchanged = catalogue_module.barren_from_shares(declared, {}, source="x")
    assert unchanged is declared and unchanged.barren_rows is None
    with pytest.raises(ValueError, match="not shares"):
        catalogue_module.barren_from_shares(declared, {"host_rock": {"granite": 1.0}}, source="x")


def test_a_runs_barren_rows_are_applied_as_recorded_and_checked():
    compiled = _compiled({"greisen": 0.5, "barren_lithology": 0.5})
    local = catalogue_module.barren_from_shares(
        compiled, {"host_rock": {"volcanic": 0.7, "felsic_intrusive": 0.3}}, source="x"
    )
    record = json.loads(json.dumps(local.barren_rows))
    again = catalogue_module.with_barren_rows(compiled, record)
    assert again.model.likelihoods == local.model.likelihoods
    assert (
        again.model.likelihoods["intrusion_proximity"]
        == (compiled.model.likelihoods["intrusion_proximity"])
    )
    record["rows"]["host_rock"]["volcanic"] += 0.1
    with pytest.raises(ValueError, match="sums to"):
        catalogue_module.with_barren_rows(compiled, record)


def test_a_model_linking_a_system_the_library_lacks_is_refused(tmp_path):
    document = _document()
    model = document["models"]["greisen"]
    model["mineral_systems"] = ["tin_cap"]
    model["likelihoods"]["mineral_system"] = {
        "tin_cap": model["likelihoods"]["mineral_system"]["greisen"]
    }
    path = tmp_path / "deposit_models.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    (tmp_path / "mineral_systems.json").write_text(LIBRARY.read_text(encoding="utf-8"), "utf-8")
    with pytest.raises(ValueError, match="tin_cap"):
        load_catalogue(path)


# --------------------------------------------------------------------------- a licence


def test_a_licence_needs_proper_priors_known_models_and_explained_changes():
    with pytest.raises(ValueError, match="priors sum"):
        _licence({"greisen": 0.5, "barren_lithology": 0.3})
    with pytest.raises(ValueError, match="lacks"):
        _compiled({"tin_cap": 0.5, "barren_lithology": 0.5})
    with pytest.raises(ValueError, match="no alteration groups are known for the systems"):
        compile_hypotheses(
            Catalogue.model_validate(_document()),
            _licence({"greisen": 0.5, "barren_lithology": 0.5}),
            {**_groups(), "greisen": ()},
        )
    with pytest.raises(ValueError, match="no cut"):
        _licence(
            {"greisen": 0.5, "barren_lithology": 0.5},
            evidence={"size": {"giant_from_m": {"value": 1.0, "basis": "x"}}},
        )
    with pytest.raises(ValueError, match="levels"):
        _licence(
            {"greisen": 0.5, "barren_lithology": 0.5},
            overrides={
                "greisen": {"ip": {"likelihood": {"strong": 1.0}, "basis": "a local reason"}}
            },
        )


def test_a_prior_may_rest_only_on_evidence_the_scoring_does_not_read():
    catalogue = Catalogue.model_validate(_document())
    assert set(catalogue.priors.basis_kinds) == set(catalogue_module.PRIOR_BASES)
    assert catalogue.priors.barren.model == "barren_lithology"
    compiled = _compiled(
        {"greisen": 0.2, "porphyry_mo": 0.2, "barren_lithology": 0.6},
        kinds=("regional_setting", "belt_deposits"),
    )
    assert compiled.barren == "barren_lithology"
    assert compiled.model.hypotheses["greisen"]["prior_basis_kind"] == [
        "regional_setting",
        "belt_deposits",
    ]
    # A prior argued from the rock chips or the IP would count them twice.
    for cited in ("rock_chips", "ip", "drilling"):
        with pytest.raises(ValueError, match="only evidence the scoring does not read"):
            _licence({"greisen": 0.4, "barren_lithology": 0.6}, kinds=(cited,))
    with pytest.raises(ValueError, match="basis_kind"):
        LicenceHypotheses.model_validate(
            {
                "schema": catalogue_module.LICENCE_SCHEMA,
                "project": "Test",
                "status": "test",
                "basis": "test",
                "catalogue": str(CATALOGUE),
                "models": {
                    "greisen": {"prior": 0.4, "basis": "test"},
                    "barren_lithology": {"prior": 0.6, "basis": "test"},
                },
            }
        )
    # Most ground and most bodies are rock units: barren ground takes at least half.
    with pytest.raises(ValueError, match="at least 0.5"):
        _compiled({"greisen": 0.7, "barren_lithology": 0.3})
    with pytest.raises(ValueError, match="must weigh barren ground"):
        _compiled({"greisen": 0.5, "porphyry_mo": 0.5})


def test_a_licence_cut_that_restates_the_catalogue_says_whether_it_is_pinned():
    """CFG-03: a licence value equal to the catalogue's shadows any later change to the
    catalogue, so the compiled cuts say whether it was pinned on purpose, and show the
    catalogue's value beside a licence value that departs from it."""

    document = _document()
    shared = document["evidence"]["magnetic"]["cuts"]["direct_from_percentile"]["value"]
    restated = {"value": shared, "basis": "a historical reason"}
    evidence = {
        "magnetic": {
            "direct_from_percentile": restated,
            "halo_below_percentile": {"value": 20.0, "basis": "pinned", "pinned": True},
        }
    }
    licence = _licence({"greisen": 0.5, "barren_lithology": 0.5}, evidence=evidence)
    cuts = compile_hypotheses(Catalogue.model_validate(document), licence, _groups()).cuts
    direct = cuts["magnetic"]["direct_from_percentile"]
    assert direct["relation"] == "restates the catalogue, not pinned"
    assert direct["catalogue_value"] == shared
    assert cuts["magnetic"]["halo_below_percentile"]["relation"] == "pinned"
    inherited = cuts["magnetic"]["halo_high_percentile"]
    assert inherited["set_by"] == "catalogue" and "relation" not in inherited

    # The catalogue moves: an inherited cut follows it, a licence's own value stays and its
    # departure is visible.
    document["evidence"]["magnetic"]["cuts"]["direct_from_percentile"]["value"] = shared - 1.0
    document["evidence"]["magnetic"]["cuts"]["halo_high_percentile"]["value"] = 77.0
    cuts = compile_hypotheses(Catalogue.model_validate(document), licence, _groups()).cuts
    direct = cuts["magnetic"]["direct_from_percentile"]
    assert direct["value"] == shared and direct["catalogue_value"] == shared - 1.0
    assert direct["relation"] == "departs from the catalogue"
    assert cuts["magnetic"]["halo_high_percentile"]["value"] == 77.0


def test_a_licence_replaces_a_row_and_a_cut_and_says_it_did():
    row = {"direct": 0.1, "halo": 0.1, "adjacent": 0.1, "absent": 0.7}
    compiled = _compiled(
        {"greisen": 0.5, "barren_lithology": 0.5},
        overrides={"greisen": {"magnetic": {"likelihood": row, "basis": "a local reason"}}},
        evidence={
            "magnetic": {"direct_from_percentile": {"value": 95.0, "basis": "a local survey"}}
        },
    )
    assert compiled.model.likelihoods["magnetic"]["greisen"] == row
    assert compiled.bases["magnetic"]["greisen"] == "a local reason"
    assert compiled.cut("magnetic", "direct_from_percentile") == 95.0
    assert compiled.cuts["magnetic"]["direct_from_percentile"]["set_by"] == "licence"
    assert compiled.cuts["magnetic"]["halo_below_percentile"]["set_by"] == "catalogue"
    # The rock-chip suites are scored by their soil suites' rows.
    assert (
        compiled.model.likelihoods["rock_geochemistry:greisen"]
        == (compiled.model.likelihoods["geochemistry:greisen"])
    )
    with pytest.raises(ValueError, match="weight"):
        _compiled(
            {"greisen": 0.5, "barren_lithology": 0.5},
            evidence={"geochemistry": {"rock_family_weight": {"value": 1.5, "basis": "x"}}},
        )


def test_another_models_suite_is_scored_by_the_elements_the_two_share():
    compiled = _compiled(
        {"porphyry_mo": 0.2, "porphyry_cu_mo": 0.15, "cu_zn_vms": 0.15, "barren_lithology": 0.5}
    )
    catalogue, _ = load_catalogue(CATALOGUE)
    likelihood = compiled.model.likelihoods["geochemistry:porphyry_mo"]
    own = catalogue.models["porphyry_cu_mo"].likelihoods.geochemistry.likelihood
    other = catalogue.unlinked.geochemistry.likelihood
    # Mo, W, Bi and Cu: the Cu-Mo porphyry's own suite holds all four.
    assert likelihood["porphyry_cu_mo"] == pytest.approx(own)
    # The massive sulphide's suite shares Cu alone, a quarter of the Mo suite.
    vms = catalogue.models["cu_zn_vms"].likelihoods.geochemistry.likelihood
    assert likelihood["cu_zn_vms"] == pytest.approx(
        {level: 0.25 * vms[level] + 0.75 * other[level] for level in vms}
    )
    # Barren ground has no suite: its one row scores every suite.
    barren = catalogue.models["barren_lithology"].likelihoods.geochemistry.likelihood
    assert likelihood["barren_lithology"] == pytest.approx(barren)
    assert "geochemistry:barren_lithology" not in compiled.model.likelihoods
    for name, rows in compiled.model.likelihoods.items():
        for key, row in rows.items():
            assert sum(row.values()) == pytest.approx(1.0), (name, key)


def test_a_system_a_model_does_not_link_is_scored_by_the_groups_they_share():
    compiled = _compiled(
        {"porphyry_cu_mo": 0.25, "epithermal_ag_au": 0.25, "barren_lithology": 0.5}
    )
    catalogue, _ = load_catalogue(CATALOGUE)
    groups = _groups()
    shared = len(set(groups["epithermal"]) & set(groups["porphyry"])) / len(groups["epithermal"])
    porphyry = catalogue.models["porphyry_cu_mo"].likelihoods.mineral_system["porphyry"].likelihood
    other = catalogue.unlinked.mineral_system.likelihood
    assert 0 < shared < 1
    assert compiled.model.likelihoods["mineral_system:epithermal"][
        "porphyry_cu_mo"
    ] == pytest.approx(
        {level: shared * porphyry[level] + (1 - shared) * other[level] for level in other}
    )
    assert compiled.systems == {
        key: groups[key] for key in ("epithermal", "porphyry", "quartz_veins")
    }


# --------------------------------------------------------------------------- the posterior


def test_unobserved_evidence_is_left_out_and_partial_evidence_sums_its_levels():
    compiled = _compiled({"porphyry_mo": 0.25, "cu_zn_vms": 0.25, "barren_lithology": 0.5})
    model = compiled.model
    prior = hypotheses.posterior(model, {"magnetic": None, "geochemistry:porphyry_mo": None})
    assert prior["probabilities"] == pytest.approx(model.priors)
    assert prior["contributions"] == {}
    both = hypotheses.posterior(model, {"resistivity": ("resistive", "neutral")})
    expected = {
        key: model.priors[key]
        * (
            model.likelihoods["resistivity"][key]["resistive"]
            + model.likelihoods["resistivity"][key]["neutral"]
        )
        for key in model.keys
    }
    total = sum(expected.values())
    assert both["probabilities"] == pytest.approx({k: v / total for k, v in expected.items()})


def test_the_ranking_follows_the_evidence_and_says_what_moved_it():
    compiled = _compiled({"porphyry_mo": 0.25, "cu_zn_vms": 0.25, "barren_lithology": 0.5})
    model = compiled.model
    stockwork = hypotheses.posterior(
        model,
        {
            "geochemistry:porphyry_mo": "strong",
            "ip": "chargeable_resistive",
            "resistivity": "resistive",
            "magnetic": "halo",
        },
    )
    assert stockwork["ranked"][0] == "porphyry_mo"
    assert stockwork["contributions"]["resistivity"]["relative"]["porphyry_mo"] > 1.0
    assert stockwork["contributions"]["resistivity"]["relative"]["cu_zn_vms"] < 1.0
    sulphide = hypotheses.posterior(
        model,
        {
            "geochemistry:cu_zn_vms": "strong",
            "ip": "chargeable_conductive",
            "resistivity": "conductive",
            "host_rock": "volcanic",
        },
    )
    assert sulphide["ranked"][0] == "cu_zn_vms"
    nothing = hypotheses.posterior(
        model,
        {
            "geochemistry:porphyry_mo": "absent",
            "geochemistry:cu_zn_vms": "absent",
            "ip": "not_chargeable",
        },
    )
    assert nothing["ranked"][0] == "barren_lithology"


@pytest.mark.licence_config
def test_the_nudengiin_khar_hypotheses_compile_against_the_catalogue():
    compiled = load_licence(NUDENGIIN_KHAR)
    assert "barren_lithology" in compiled.model.keys
    assert sum(compiled.model.priors.values()) == pytest.approx(1.0)
    assert all(item["prior_basis"] for item in compiled.model.hypotheses.values())


def test_every_grade_tonnage_model_the_catalogue_links_is_transcribed():
    catalogue, _ = load_catalogue(CATALOGUE)
    assert catalogue.grade_tonnage_models is not None
    path = (CATALOGUE.parent / catalogue.grade_tonnage_models).resolve()
    transcribed = json.loads(path.read_text(encoding="utf-8"))
    for key, model in catalogue.models.items():
        assert set(model.grade_tonnage.models) <= set(transcribed["models"]), key
        if model.grade_tonnage.no_model is not None:
            assert model.grade_tonnage.no_model in transcribed["no_model"], key
    # Only intrusion-related gold, for which no grade-tonnage model is published, and the
    # barren rock unit, which holds no deposit, name no model.
    assert {key for key, model in catalogue.models.items() if not model.grade_tonnage.models} == {
        "intrusion_related_gold",
        "barren_lithology",
    }
    assert catalogue.models["cu_au_skarn"].grade_tonnage.models == ("cu_skarn",)
    assert catalogue.models["cu_zn_vms"].grade_tonnage.models == (
        "vms_bimodal_mafic_2009",
        "vms_mafic_2009",
    )
    assert catalogue.models["pyritic_silicified_replacement"].grade_tonnage.models == (
        "distal_disseminated_ag_au",
    )
