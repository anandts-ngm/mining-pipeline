"""The glossary (``products/glossary.json``, read by ``products/glossary.py``): every entry is
complete in both languages, defined once, agrees with the names the view and the packages show,
and takes what the code already holds (deposit models, magnetic grids, bands of evidence) from
the code rather than restating it."""

from __future__ import annotations

import copy
import json
import re
from collections import defaultdict
from pathlib import Path

import pytest

import mining_pipeline
from mining_pipeline.core.interpretation import deposit_bands
from mining_pipeline.products.glossary import (
    GLOSSARY,
    LANGUAGES,
    PACKAGE_ROOT,
    VIEW,
    GlossaryError,
    Term,
    load,
    read,
)
from mining_pipeline.products.model_names import SHORT_NAMES, SHORT_NAMES_MN
from tests.helpers.viewer_words import viewer_words

ARCHITECTURE = Path(__file__).resolve().parents[1] / "architecture.md"
RAW = json.loads(GLOSSARY.read_text(encoding="utf-8"))
#: The entries a small glossary for the counterexamples is made of: plain, scientific, referring
#: to a deposit model, a magnetic grid and a band, and one with placeholders.
SAMPLE = ("glow", "support_ratio", "positive_evidence", "porphyry_cu_mo", "residual_tmi", "trench")


def _view_words() -> tuple[tuple[str, str], ...]:
    """Every pair of words the view shows, English first: its dictionary's, and the deposit
    models' short names, which the view learns from the glossary every page carries rather than
    from its dictionary."""

    names = tuple((SHORT_NAMES[key], SHORT_NAMES_MN[key]) for key in SHORT_NAMES)
    return viewer_words() + names


def _sample() -> dict:
    source = copy.deepcopy(RAW)
    source["terms"] = [entry for entry in source["terms"] if entry["id"] in SAMPLE]
    return source


def _entry(source: dict, term_id: str) -> dict:
    return next(entry for entry in source["terms"] if entry["id"] == term_id)


def _read(tmp_path: Path, source: dict) -> list[Term]:
    path = tmp_path / "glossary.json"
    path.write_text(json.dumps(source, ensure_ascii=False), encoding="utf-8")
    return list(read(path).terms)


def test_the_shipped_glossary_is_complete_in_both_languages_and_all_draft():
    glossary = load()

    assert len(glossary.terms) >= 40
    assert {term.review for term in glossary.terms} == {"draft"}
    assert {term.group for term in glossary.terms} == set(glossary.groups)
    for term in glossary.terms:
        for language in LANGUAGES:
            assert term.term[language] and term.what[language] and term.why[language], term.id
            assert term.aliases[language], (term.id, language)
        assert term.published or term.architecture or term.code, term.id
        assert term.not_ is not None or not term.scientific, term.id


def test_a_terms_mongolian_meaning_holds_no_english_words():
    """The one-line meaning the view's hover shows in Mongolian holds no English word but an
    abbreviation or a unit the view keeps as written (pXRF, JORC, ppm); the panel's longer texts
    may give a term's English original in brackets, as a glossary does."""

    for term in load().terms:
        english = re.findall(r"[A-Za-z]+", term.what.mn)
        assert not [
            word for word in english if word.islower() and len(word) > 2 and word != "ppm"
        ], term.id


#: Mongolian words the view and the glossary once used beside the forms they now use for the same
#: thing, each with the form kept: the glossary's name of the term (found 14 December 2026).
REPLACED_FORMS = {
    "цэнэгжих": "chargeability",
    "эрдэсж": "mineralisation",
    "аномали": "anomaly_body",
}


def test_the_view_and_the_glossary_word_each_thing_one_way_in_mongolian():
    texts = [mn for _, mn in _view_words()]
    for term in load().terms:
        texts += [term.term.mn, *term.aliases["mn"], term.what.mn, term.why.mn]
        texts += [text.mn for text in (term.not_, term.more) if text is not None]
    for replaced, kept in REPLACED_FORMS.items():
        assert not [text for text in texts if replaced in text.lower()], (replaced, kept)
    assert load()["chargeability"].term.mn == "Цэнэглэгдэх чадвар"
    assert load()["mineralisation"].term.mn == "Хүдэржилт"
    assert load()["anomaly_body"].term.mn.startswith("Гажл")


def test_a_small_sample_of_the_file_reads(tmp_path):
    assert [term.id for term in _read(tmp_path, _sample())] == list(SAMPLE)


def _set(path: str, value):
    def change(source: dict) -> None:
        term_id, *keys = path.split(".")
        target = _entry(source, term_id)
        for key in keys[:-1]:
            target = target[key]
        if value is None:
            del target[keys[-1]]
        else:
            target[keys[-1]] = value

    return change


def _copy_of(term_id: str, new_id: str, **fields):
    def change(source: dict) -> None:
        entry = copy.deepcopy(_entry(source, term_id))
        entry.update(id=new_id, **fields)
        source["terms"].append(entry)

    return change


@pytest.mark.parametrize(
    ("change", "refused"),
    [
        pytest.param(_copy_of("trench", "trench"), "claimed by", id="an id twice"),
        pytest.param(
            _set("trench.aliases.en", ["trench", "GLOW"]), "claimed by", id="an alias of another"
        ),
        pytest.param(
            _set("trench.aliases.mn", ["суваг", "дэмжлэгийн харьцаа"]),
            "claimed by",
            id="a Mongolian alias of another",
        ),
        pytest.param(
            _copy_of("porphyry_cu_mo", "porphyry_again", aliases={"en": [], "mn": []}),
            "claimed by",
            id="a deposit model referred to twice",
        ),
        pytest.param(
            _set("porphyry_cu_mo.term", {"mn": "Өөр нэр"}),
            "takes its Mongolian name from what it refers to",
            id="a deposit model named in the file",
        ),
        pytest.param(
            _set("trench.term", {"en": "Trench"}),
            "has no Mongolian name",
            id="a term without its Mongolian name",
        ),
        pytest.param(
            _set("porphyry_cu_mo.aliases.en", ["porphyry cu-mo"]),
            "already names",
            id="an alias the reference supplies",
        ),
        pytest.param(_set("glow.not", None), "does not mean", id="a scientific term without not"),
        pytest.param(_set("glow.what.mn", None), "what", id="a text without Mongolian"),
        pytest.param(
            _set("porphyry_cu_mo.refers", {"deposit_model": "copper_mountain"}),
            "no model",
            id="an unknown deposit model",
        ),
        pytest.param(
            _set(
                "porphyry_cu_mo.refers",
                {"deposit_model": "porphyry_cu_mo", "magnetic_grid": "residual_tmi"},
            ),
            "exactly one",
            id="two things referred to",
        ),
        pytest.param(
            _set("residual_tmi.refers", {"magnetic_grid": "gravity"}),
            "no magnetic grid",
            id="an unknown magnetic grid",
        ),
        pytest.param(
            _set("positive_evidence.refers", {"evidence_band": "decisive"}),
            "no band",
            id="an unknown band",
        ),
        pytest.param(
            _set("porphyry_cu_mo.term", {"en": "Porphyry", "mn": "Порфирын Cu-Mo"}),
            "must not give one",
            id="an English name beside a reference",
        ),
        pytest.param(_set("trench.term", {"mn": "Суваг"}), "no English name", id="no English"),
        pytest.param(
            _set("glow.why.en", "It glows from {strongest}."),
            "unknown placeholder",
            id="an unknown placeholder",
        ),
        pytest.param(
            _set("glow.why.en", "A body glows from a support ratio of 3."),
            "bound 3",
            id="a band's bound written as a number",
        ),
        pytest.param(
            _set("glow.more.mn", "Хүчтэй нь 20 буюу түүнээс их."),
            "bound 20",
            id="a bound written in the Mongolian of more",
        ),
        pytest.param(
            _set("support_ratio.what.en", "The factor, where SR > 1 favours the model."),
            "formula",
            id="a formula",
        ),
        pytest.param(
            _set("trench.what.en", "A ditch. It is long."), "one sentence", id="two sentences"
        ),
        pytest.param(_set("trench.what.en", "A ditch"), "full stop", id="no full stop"),
        pytest.param(
            _set("trench.what.en", "A ditch " + "that runs on " * 30 + "."),
            "more than the",
            id="a what too long for the hover",
        ),
        pytest.param(
            _set("trench.shown", ["view", "products/nowhere.py"]),
            "not a module",
            id="an unknown place",
        ),
        pytest.param(_set("trench.group", "nowhere"), "no group", id="an unknown group"),
        pytest.param(_set("trench.aliases.en", [" trench"]), "padded", id="a padded alias"),
        pytest.param(_set("trench.aliases.mn", []), "no alias in mn", id="no Mongolian alias"),
        pytest.param(_set("trench.basis", {}), "no basis", id="no basis"),
        pytest.param(
            _set("trench.basis", {"pipeline": {}}), "names no section", id="an empty basis"
        ),
        pytest.param(_set("trench.review", "approved"), "review", id="an unknown review state"),
    ],
)
def test_a_broken_entry_is_refused(tmp_path, change, refused):
    source = _sample()
    change(source)

    with pytest.raises(GlossaryError, match=refused):
        _read(tmp_path, source)


def test_a_key_given_twice_is_refused(tmp_path):
    path = tmp_path / "glossary.json"
    text = json.dumps(_sample(), ensure_ascii=False)
    path.write_text(text[:-1] + ', "about": "again"}', encoding="utf-8")

    with pytest.raises(GlossaryError, match="about"):
        read(path)


def test_three_d_and_other_numbers_are_not_taken_for_a_bound(tmp_path):
    source = _sample()
    _entry(source, "trench")["why"]["en"] = "A 3-D view draws it 1.3 m wide, 150.5 m long."
    _entry(source, "trench")["why"]["mn"] = "3D харагдац үүнийг зурна."

    _read(tmp_path, source)


def test_the_bands_bounds_are_filled_from_deposit_bands(tmp_path, monkeypatch):
    shipped = load()["glow"].more
    assert shipped is not None
    for bound, _ in deposit_bands.EVIDENCE_BANDS:
        assert f"{bound:g}" in shipped.en and f"{bound:g}" in shipped.mn

    moved = ((400.0, "very strong"), (40.0, "strong"), (4.0, "positive"))
    monkeypatch.setattr(deposit_bands, "EVIDENCE_BANDS", moved)
    monkeypatch.setattr(deposit_bands, "WEAK_BELOW", 4.0)
    terms = {term.id: term for term in _read(tmp_path, _sample())}
    glow = terms["glow"].more
    assert glow is not None

    assert "a faint glow from 4 (positive evidence)" in glow.en
    assert "a bright glow from 40" in glow.en and "the brightest from 400" in glow.en
    assert terms["positive_evidence"].source == {"band": "positive", "from": 4.0, "below": 40.0}


def test_every_band_and_deposit_model_has_one_entry_named_as_the_code_names_it():
    from mining_pipeline.core.interpretation.deposit_models import load_catalogue
    from mining_pipeline.core.magnetics.interpretation import grid_product
    from mining_pipeline.core.methodology import methodology_resource_path
    from mining_pipeline.products.model_names import MODEL_MONGOLIAN, short_label

    terms = load().terms
    catalogue = load_catalogue(methodology_resource_path("deposit_models.json"))[0]
    referred = defaultdict(dict)
    for term in terms:
        for kind, key in term.refers.items():
            referred[kind][key] = term

    assert set(referred["deposit_model"]) == set(catalogue.models)
    for key, term in referred["deposit_model"].items():
        label = catalogue.models[key].label
        assert term.term.en == short_label(key, label) and term.term.mn == SHORT_NAMES_MN[key]
        assert label in term.aliases["en"] and MODEL_MONGOLIAN[label] in term.aliases["mn"]
        assert SHORT_NAMES_MN[key] in term.aliases["mn"]
        assert set(catalogue.models[key].references) <= set(term.published)
    bands = {band for _, band in deposit_bands.EVIDENCE_BANDS} | {deposit_bands.WEAK_BAND}
    assert set(referred["evidence_band"]) == bands
    for key, term in referred["magnetic_grid"].items():
        assert term.term.en == grid_product(key).title
        assert grid_product(key).reference in term.published


def test_no_entry_copies_a_description_the_code_holds():
    for term in load().terms:
        held = [value for value in term.source.values() if isinstance(value, str)]
        held += [str(value) for value in term.source.get("expected", {}).values()]
        texts = [
            words[language]
            for words in (term.what, term.why, term.not_, term.more)
            if words is not None
            for language in LANGUAGES
        ]
        for description in held:
            if len(description) > 30:
                assert not any(description in text for text in texts), (term.id, description)


def test_a_term_the_view_names_takes_the_views_mongolian():
    """Where the view's dictionary translates a term's English name, the glossary's Mongolian
    name is that translation, so the Glossary panel and the page never name one thing two ways."""

    translations = defaultdict(set)
    for english, mongolian in _view_words():
        translations[english.casefold()].add(mongolian.casefold())
    named = [term for term in load().terms if term.term.en.casefold() in translations]

    assert len(named) >= 30
    for term in named:
        assert term.term.mn.casefold() in translations[term.term.en.casefold()], term.id


def _places() -> dict[str, dict[str, list[str]]]:
    words = _view_words()
    places = {VIEW: {"en": [en for en, _ in words], "mn": [mn for _, mn in words]}}
    for term in load().terms:
        for place in term.shown:
            if place not in places:
                text = (PACKAGE_ROOT / place).read_text(encoding="utf-8")
                places[place] = {"en": [text], "mn": [text]}
    return places


def test_every_alias_is_shown_where_its_entry_says_and_every_place_shows_the_entry():
    """Each alias is a string the view's dictionary (English keys, Mongolian values) or a module
    the entry names actually shows, and wins there under the matching rule, so no alias is
    invented and none is always swallowed by a longer alias of another term; and each place an
    entry names shows it."""

    glossary = load()
    matched: dict[tuple[str, str], set[str]] = defaultdict(set)
    places: dict[str, set[str]] = defaultdict(set)
    for place, texts in _places().items():
        for language in LANGUAGES:
            for text in texts[language]:
                for start, end, term in glossary.spans(text, language):
                    matched[term.id, language].add(text[start:end].casefold())
                    places[term.id].add(place)

    for term in glossary.terms:
        for language in LANGUAGES:
            for alias in term.aliases[language]:
                assert alias.casefold() in matched[term.id, language], (term.id, alias)
        assert set(term.shown) <= places[term.id], term.id


@pytest.mark.parametrize(
    ("text", "language", "used"),
    [
        ("the best exploration hole of the area", "en", [("best_exploration_hole", 4, 25)]),
        ("an exploration hole", "en", [("hole_class", 3, 19)]),
        ("Хүдэржилтгүй чулуулаг", "mn", [("barren_ground", 0, 21)]),
        ("хүдэржилтгүй чулуулгийн", "mn", [("barren_ground", 0, 12)]),
        ("хүдэржилт илэрсэн", "mn", [("mineralisation", 0, 9)]),
        ("судалгааны гүнээс доош", "mn", [("depth_of_investigation", 0, 14)]),
        ("ӨТ-ийн огтлол", "mn", [("ip_section", 0, 13)]),
        ("ӨТ загвар", "mn", [("induced_polarisation", 0, 2)]),
        ("SR 25 (strong)", "en", [("support_ratio", 0, 2)]),
        ("sr 25, a SRG", "en", []),
        ("seashells and shellfish", "en", []),
        ("Porphyry Cu-Mo(-Au) stockwork", "en", [("porphyry_cu_mo", 0, 29)]),
        ("a Porphyry Cu-Mo body", "en", [("porphyry_cu_mo", 2, 16)]),
    ],
)
def test_a_text_uses_a_term_by_its_aliases_leftmost_then_longest(text, language, used):
    spans = load().spans(text, language)

    assert [(term.id, start, end) for start, end, term in spans] == used


def test_used_in_lists_each_term_once_in_the_glossarys_order():
    used = load().used_in(["Trench T1 and its collar", "a glowing body beside the trench"], "en")

    assert [term.id for term in used] == ["glow", "trench", "collar"]


def test_the_glossary_file_is_part_of_the_code_identity():
    from mining_pipeline.core.datasets.code_identity import static_dependency_records

    records = static_dependency_records(
        ("mining_pipeline.products.glossary",),
        package_name="mining_pipeline",
        package_root=Path(mining_pipeline.__file__).parent,
    )

    assert "mining_pipeline.products.glossary:glossary.json" in {
        record.module for record in records
    }


@pytest.mark.skipif(not ARCHITECTURE.is_file(), reason="architecture.md is local-only")
def test_every_section_an_entry_cites_is_a_heading_of_architecture():
    text = ARCHITECTURE.read_text(encoding="utf-8")
    headings = {match.group(1) for match in re.finditer(r"^#+\s+(.+?)\s*$", text, re.M)}

    for term in load().terms:
        for name in term.architecture:
            assert name in headings, (term.id, name)
