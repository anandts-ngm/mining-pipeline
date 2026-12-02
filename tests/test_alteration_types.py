"""The alteration-type catalogue: its rows, its prior and the logged codes each type allows."""

from __future__ import annotations

import copy
import json
import math
import re
from pathlib import Path

import pytest

from mining_pipeline.core.interpretation import alteration_types as module
from mining_pipeline.core.interpretation.alteration_types import (
    HOST_CLASSES,
    INTRUSION_BANDS,
    AlterationCatalogue,
    as_rows,
    load_catalogue,
    logged_likelihood,
)

ROOT = Path(__file__).resolve().parents[1]
CATALOGUE = ROOT / "config" / "methodology" / "alteration_types.json"
LIBRARY = ROOT / "config" / "methodology" / "mineral_systems.json"
#: The QField wall-panel template's alteration lookup (lu_alteration), as Nergui Undur's 2026
#: returns hold it.
WALL_PANEL_CODES = (
    "NONE", "SIL", "ARG", "PHY", "POT", "PRP", "SER", "CHL", "CRB", "EPI", "TUR", "FLU", "SKN",
    "GOS", "ALU", "ZEO", "HEM", "OTH",
)  # fmt: skip
#: A basis is a citation (an author and year), a pointer to the repository's own record, or a
#: judgement stated as such.
CITED = re.compile(r"(Judgement|judgement|\b(19|20)\d\d\b|deposit_models\.json|architecture)")


def _document() -> dict:
    return json.loads(CATALOGUE.read_text(encoding="utf-8"))


def _catalogue(document: dict | None = None) -> AlterationCatalogue:
    return AlterationCatalogue.model_validate(document or _document())


def test_the_shipped_catalogue_loads_against_the_mineral_systems_library():
    catalogue = load_catalogue()
    library = json.loads(LIBRARY.read_text(encoding="utf-8"))
    assert catalogue.classes[-1] == "unaltered"
    assert len(catalogue.altered) == 10
    assert set(catalogue.evidence.satellite.members) == set(library["groups"])
    assert load_catalogue(CATALOGUE) == catalogue


def test_every_row_is_a_proper_distribution_beside_its_basis():
    catalogue = _catalogue()
    rows = as_rows(catalogue)
    assert rows
    for name, by_class in rows.items():
        assert set(by_class) == set(catalogue.classes), name
        for kind, row in by_class.items():
            assert math.isclose(sum(row["likelihood"].values()), 1.0, abs_tol=1e-9), (name, kind)
            assert CITED.search(row["basis"]), (name, kind, row["basis"])
    for family in catalogue.evidence.scored().values():
        for cut in (family.family_weight, family.reliability_prior):
            assert CITED.search(cut.basis)
        for member in family.members.values():
            for cut in member.cuts.values():
                assert CITED.search(cut.basis), cut.basis
    for vocabulary in catalogue.vocabularies.values():
        assert CITED.search(vocabulary.reliability.basis)


def _set(document: dict, path: tuple, value) -> dict:
    changed = copy.deepcopy(document)
    target = changed
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return changed


SERICITE = ("evidence", "satellite", "members", "sericite", "rows")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            lambda d: _set(
                d, (*SERICITE, 0, "likelihood"), {"anomalous": 0.5, "not_anomalous": 0.4}
            ),
            "sums to",
        ),
        (
            lambda d: _set(
                d, SERICITE, d["evidence"]["satellite"]["members"]["sericite"]["rows"][1:]
            ),
            "missing",
        ),
        (lambda d: _set(d, (*SERICITE, 0, "types"), ["phyllic", "greisen", "phyllic"]), "repeated"),
        (lambda d: _set(d, (*SERICITE, 0, "basis"), ""), "basis"),
        (
            lambda d: _set(
                d, ("vocabularies", "qfield_wall_panel", "codes", "SER", "allows"), ["sericitic"]
            ),
            "lacks",
        ),
        (
            lambda d: _set(
                d, ("vocabularies", "qfield_wall_panel", "codes", "OTH"), {"basis": "x"}
            ),
            "either allows",
        ),
        (
            lambda d: _set(d, ("vocabularies", "qfield_wall_panel", "codes", "POT", "basis"), ""),
            "needs its basis",
        ),
        (lambda d: _set(d, ("priors", "types", "skarn", "base"), 0.5), "sum to"),
        (
            lambda d: _set(d, ("priors", "altered_share", "inside", "value"), 0.9),
            "below its minimum",
        ),
        (
            lambda d: _set(
                d,
                ("evidence", "satellite", "members", "silica", "given_host", "marble"),
                d["evidence"]["satellite"]["members"]["silica"]["rows"],
            ),
            "not a host class",
        ),
        (
            lambda d: _set(d, ("evidence", "pxrf", "members"), ["sr_loss", "isocon"]),
            "does not declare",
        ),
        (
            lambda d: _set(
                d,
                (
                    "evidence",
                    "magnetics",
                    "members",
                    "within_unit",
                    "cuts",
                    "low_below_percentile",
                    "value",
                ),
                125.0,
            ),
            "percentile",
        ),
        (
            lambda d: _set(
                d, ("vocabularies", "field_words", "words", "limonite", "match"), ["Лимонит"]
            ),
            "lower case",
        ),
        (
            lambda d: _set(d, ("vocabularies", "qfield_wall_panel", "reliability", "value"), 1.0),
            "weight",
        ),
    ],
)
def test_an_improper_or_unexplained_catalogue_is_refused(change, message):
    with pytest.raises(ValueError, match=message):
        _catalogue(change(_document()))


def test_a_satellite_member_the_library_lacks_is_refused(tmp_path):
    document = _document()
    members = document["evidence"]["satellite"]["members"]
    members["jarosite"] = members["alunite"]
    (tmp_path / "alteration_types.json").write_text(json.dumps(document), encoding="utf-8")
    (tmp_path / "mineral_systems.json").write_text(LIBRARY.read_text(encoding="utf-8"), "utf-8")
    with pytest.raises(ValueError, match="unknown \\['jarosite'\\]"):
        load_catalogue(tmp_path / "alteration_types.json")


def test_the_prior_is_a_distribution_with_unaltered_at_least_its_minimum():
    catalogue = _catalogue()
    rule = catalogue.priors
    floor = rule.generic_share.value / len(catalogue.classes)
    for host in (None, *HOST_CLASSES):
        for band in (None, *INTRUSION_BANDS):
            prior = catalogue.prior(host, band)
            assert math.isclose(sum(prior.values()), 1.0, abs_tol=1e-12)
            assert prior["unaltered"] >= rule.unaltered_minimum.value
            assert min(prior.values()) >= floor - 1e-12
    # Skarn needs carbonate rock beside an intrusion; greisen a felsic intrusion.
    assert (
        catalogue.prior("carbonate", "proximal")["skarn"]
        > 3 * catalogue.prior("felsic_intrusive", "proximal")["skarn"]
    )
    assert (
        catalogue.prior("felsic_intrusive", "inside")["greisen"]
        > catalogue.prior("volcanic", "inside")["greisen"]
    )
    assert (
        catalogue.prior(None, "remote")["unaltered"]
        > catalogue.prior(None, "proximal")["unaltered"]
    )
    with pytest.raises(ValueError, match="not a host class"):
        catalogue.prior("granite", None)


def test_the_unaltered_share_follows_the_band_and_the_generic_share():
    catalogue = _catalogue()
    rule = catalogue.priors
    mixed, uniform = rule.generic_share.value, 1 / len(catalogue.classes)
    for band in INTRUSION_BANDS:
        altered = rule.altered_share[band].value
        expected = (1 - mixed) * (1 - altered) + mixed * uniform
        assert math.isclose(catalogue.prior("volcanic", band)["unaltered"], expected)


def test_a_label_with_several_codes_allows_the_union_of_their_types():
    catalogue = _catalogue()
    label = catalogue.label_codes("qfield_wall_panel", ["GOS", "SKN", "OTH"])
    assert label.allowed == {"iron_oxide", "skarn"}
    assert label.read == ("GOS", "SKN")
    assert label.unmapped == ("OTH",)
    # The owner's choices of 2 December 2026: a code that cannot tell two types apart allows both.
    assert catalogue.label_codes("qfield_wall_panel", ["ALU"]).allowed == {
        "advanced_argillic",
        "argillic",
    }
    assert catalogue.label_codes("qfield_wall_panel", ["SER"]).allowed == {"phyllic", "greisen"}
    assert catalogue.label_codes("qfield_wall_panel", ["NONE"]).allowed == {"unaltered"}
    assert catalogue.label_codes("qfield_wall_panel", ["OTH"]).allowed == frozenset()


def test_a_code_the_table_lacks_is_refused_unless_unlisted_codes_name_rocks():
    catalogue = _catalogue()
    with pytest.raises(ValueError, match="has no code 'KAO'"):
        catalogue.label_codes("qfield_wall_panel", ["KAO"])
    label = catalogue.label_codes("drill_log_rock_codes", ["GD", "SK"])
    assert label.allowed == {"skarn"}
    assert label.unlisted == ("GD",)
    with pytest.raises(ValueError, match="lists codes, not words"):
        catalogue.label_words("qfield_wall_panel", "limonite")


def test_every_code_of_the_wall_panel_template_is_in_the_table():
    codes = _catalogue().vocabularies["qfield_wall_panel"].codes
    assert set(codes) == set(WALL_PANEL_CODES)
    for code in WALL_PANEL_CODES:
        assert codes[code].allows or codes[code].unmapped


def test_the_drill_log_assemblages_are_the_databases_and_each_is_mapped():
    codes = _catalogue().vocabularies["drill_log_assemblages"].codes
    assert set(codes) == {
        "potassic", "phyllic", "propylitic", "argillic", "silicified", "carbonate", "none_reached",
    }  # fmt: skip
    assert all(entry.allows for entry in codes.values())


@pytest.mark.parametrize(
    ("text", "allowed", "unmapped"),
    [
        ("Лимонитжсон, гематитжсан", {"iron_oxide"}, ()),
        # A specific word wins over the generic one: limonite alteration is iron oxide.
        ("Лимонитын хувирал", {"iron_oxide"}, ()),
        ("метасоматоз хувирал", None, ()),
        ("Байхгүй", {"unaltered"}, ()),
        ("Gossan; Moderate; Skarn; Moderate", {"iron_oxide", "skarn"}, ("intensity",)),
        # A stem matches the start of a word only: халькопирит does not hold the word пирит.
        ("халькопирит", set(), ("sulphide",)),
        ("Гранит", set(), ()),
        ("Лимонит, беризит", {"iron_oxide", "phyllic", "carbonate"}, ()),
    ],
)
def test_free_text_is_read_by_its_words(text, allowed, unmapped):
    catalogue = _catalogue()
    label = catalogue.label_words("field_words", text)
    expected = set(catalogue.altered) if allowed is None else allowed
    assert label.allowed == expected
    assert label.unmapped == unmapped


def test_the_logged_likelihood_is_a_proper_observer_error_model():
    catalogue = _catalogue()
    classes = catalogue.classes
    reliability = catalogue.reliability("qfield_wall_panel")
    allowed = {"phyllic", "greisen"}
    inside = logged_likelihood(classes, allowed, reliability)
    outside = logged_likelihood(classes, set(classes) - allowed, reliability)
    for kind in classes:
        assert math.isclose(inside[kind] + outside[kind], 1.0)
    other = (1 - reliability) / (len(classes) - 1)
    assert math.isclose(inside["phyllic"], reliability + other)
    assert math.isclose(inside["unaltered"], 2 * other)
    sole = logged_likelihood(classes, {"skarn"}, reliability)
    assert math.isclose(sum(sole.values()), reliability + (len(classes) - 1) * other)
    with pytest.raises(ValueError, match="reliability"):
        logged_likelihood(classes, allowed, 1.0)
    with pytest.raises(ValueError, match="no class"):
        logged_likelihood(classes, set(), reliability)


def test_a_row_is_read_given_the_host_and_pxrf_reads_the_laboratorys_rows():
    catalogue = _catalogue()
    plain = catalogue.likelihood("satellite", "carbonate", "anomalous")
    marble = catalogue.likelihood("satellite", "carbonate", "anomalous", host="carbonate")
    assert marble["unaltered"] > 5 * plain["unaltered"]
    assert catalogue.likelihood("satellite", "carbonate", "anomalous", host="volcanic") == plain
    borrowed = catalogue.likelihood("pxrf", "sr_loss", "depleted")
    assert borrowed == catalogue.likelihood("laboratory_majors", "sr_loss", "depleted")
    with pytest.raises(ValueError, match="pxrf observes no member"):
        catalogue.likelihood("pxrf", "molar_ratios", "feldspar")
    with pytest.raises(ValueError, match="no level"):
        catalogue.likelihood("ip", "chargeability", "conductive")


def test_the_catalogue_is_the_packaged_methodology_resource():
    assert CATALOGUE.name == module.CATALOGUE
    assert load_catalogue().version == _document()["version"]
