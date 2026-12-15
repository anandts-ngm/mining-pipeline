"""The glossary in the 3-D view: every page carries the glossary the pipeline holds and nothing
else of it; the view finds a text's terms by the Python rule, ported; its sentences about the bands
of evidence say the bounds the code uses; a term in a feature's details, the legend or the guide
gives its meaning on hover, a label names its model and band by the body's data, and the Glossary
panel lists, finds and explains every term in English and in Mongolian, saying the wording is a
draft while it is one."""

from __future__ import annotations

import json
import re

from mining_pipeline.core.interpretation import deposit_bands
from mining_pipeline.products import glossary
from mining_pipeline.products.glossary import LANGUAGES, load
from mining_pipeline.products.model_names import SHORT_NAMES, SHORT_NAMES_MN
from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import (
    SRC_PRODUCTS,
    before_first_draw,
    browser_result,
    require_browser,
    require_node,
    run_node,
    viewer_scripts,
)
from tests.helpers.scenes import _scene
from tests.helpers.viewer_words import viewer_words

#: Texts at the edges of the rule: an abbreviation in another case or inside a word of either
#: script, after a digit, an underscore or a character outside the Basic Multilingual Plane; a
#: Mongolian alias running on into a suffix; the longest alias at one place.
EDGES = {
    "en": [
        "SR 25 (strong)",
        "sr 25, a SRG",
        "éSR 3SR _SR SR_ SR-2",
        "the DOI. DOI-limited, doi",
        "seashells and shellfish",
        "Porphyry Cu-Mo(-Au) stockwork",
        "GLOW, glow and Glow",
        "anomaly bodies; Anomaly Body",
        "the best exploration hole",
        "\U0001d401F and \U0001f600 glow",
    ],
    "mn": [
        "ӨТ-ийн огтлол",
        "аӨТ ӨТа ӨТ",
        "Хүдэржилтгүй чулуулаг",
        "хүдэржилтгүй чулуулгийн ХҮДЭРЖИЛТ",
        "судалгааны гүнээс доош",
        "\U0001f600гэрэлтэлт",
    ],
}


#: The bounds a sentence about the bands holds in its slots {0} to {3} (SceneGlossary.bands).
SLOTS = ("weak_below", "positive_from", "strong_from", "very_strong_from")


def _filled(template: str, values: list[str]) -> str | None:
    """``template`` with ``values`` in its slots; None where it has other braces or slots."""

    try:
        return template.format(*values)
    except IndexError, KeyError, ValueError:
        return None


def _page_glossary(page: str) -> dict:
    found = re.search(r'<script id="glossary-data" type="application/json">(.*?)</script>', page)
    assert found is not None
    return json.loads(found.group(1))


def test_every_page_carries_the_glossary_the_pipeline_holds():
    page = render_scene_html(_scene())

    assert _page_glossary(page) == json.loads(json.dumps(glossary.payload()))
    assert _page_glossary(page)["bounds"] == deposit_bands.band_bounds()


def test_no_viewer_script_holds_the_glossarys_words():
    """The view's scripts hold none of the glossary's explanations: the page carries them (the
    deposit models' Mongolian names likewise, test_model_names)."""

    texts = {
        words[language]
        for term in load().terms
        for words in (term.what, term.why, term.not_, term.more)
        if words is not None
        for language in LANGUAGES
    }
    assert len(texts) > 200
    for script in sorted((SRC_PRODUCTS / "viewer").glob("scene_*.ts")):
        source = script.read_text(encoding="utf-8")
        assert not [text for text in texts if text in source], script.name


def _texts() -> dict[str, list[str]]:
    """Every text of the view's dictionary, the deposit models' names, the glossary's own texts
    and the edge cases, by language."""

    terms = load().terms
    texts: dict[str, list[str]] = {
        "en": [english for english, _ in viewer_words()] + list(SHORT_NAMES.values()),
        "mn": [mongolian for _, mongolian in viewer_words()] + list(SHORT_NAMES_MN.values()),
    }
    for language in LANGUAGES:
        texts[language] += [
            words[language]
            for term in terms
            for words in (term.what, term.why, term.not_, term.more)
            if words is not None
        ]
        texts[language] += EDGES[language]
    return texts


def test_the_views_rule_finds_the_terms_the_pythons_finds(tmp_path):
    """Over the whole dictionary, both languages, the view finds the same terms at the same
    places as Glossary.spans."""

    node = require_node("the glossary's rule in the view")
    texts, terms = _texts(), load()
    expected = {
        language: [
            [[term.id, start, end] for start, end, term in terms.spans(text, language)]
            for text in texts[language]
        ]
        for language in LANGUAGES
    }
    out = tmp_path / "spans.json"
    checks = f"""
const fs=require('fs'),texts={json.dumps(texts, ensure_ascii=False)};
// The place of each UTF-16 unit that starts a character, as Python counts characters.
const points=text=>{{const at=new Map();let unit=0,point=0;for(const ch of text){{at.set(unit,point);unit+=ch.length;point++;}}at.set(unit,point);return at;}};
const found={{}};
for(const language of ['en','mn'])found[language]=texts[language].map(text=>{{const at=points(text);
 return SceneGlossary.spans(text,language).map(span=>[span.term.id,at.get(span.start),at.get(span.end)]);}});
fs.writeFileSync({json.dumps(str(out))},JSON.stringify(found));
"""
    run_node(node, tmp_path, viewer_scripts() + checks, timeout=120)
    found = json.loads(out.read_text(encoding="utf-8"))

    assert sum(len(spans) for spans in expected["en"]) > 500
    assert sum(len(spans) for spans in expected["mn"]) > 500
    for language in LANGUAGES:
        differ = [
            (text, found[language][k], expected[language][k])
            for k, text in enumerate(texts[language])
            if found[language][k] != expected[language][k]
        ]
        assert not differ, differ[:5]


def test_the_views_band_sentences_say_the_bounds_its_page_carries(tmp_path, monkeypatch):
    """The legend's, the details' and the guide's sentences about the bands, and the notes the
    pipeline writes about them, take the bounds the page carries in both languages: bounds moved
    in deposit_bands move every one; the very strong band reads from its bound, which it holds."""

    from mining_pipeline.products.proposed_holes import PROPOSED_NOTE
    from mining_pipeline.products.proposed_trenches import PROPOSED_TRENCH_NOTE
    from mining_pipeline.products.scene_deposits import DEPOSIT_NOTE

    # Each note is its dictionary's pattern with the bounds in its slots, in the slots' order.
    bounds = deposit_bands.band_bounds()
    order = [bounds[name] for name in SLOTS]
    notes = []
    for note in (DEPOSIT_NOTE, PROPOSED_NOTE, PROPOSED_TRENCH_NOTE):
        (template,) = [english for english, _ in viewer_words() if _filled(english, order) == note]
        notes.append((note, _filled(template, ["4", "4", "40", "400"])))
    assert (
        "the brightest from 150 (very strong)" in DEPOSIT_NOTE and "above 150" not in DEPOSIT_NOTE
    )

    node = require_node("the bands' sentences")
    moved = ((400.0, "very strong"), (40.0, "strong"), (4.0, "positive"))
    monkeypatch.setattr(deposit_bands, "EVIDENCE_BANDS", moved)
    monkeypatch.setattr(deposit_bands, "WEAK_BELOW", 4.0)
    out = tmp_path / "bands.json"
    checks = f"""
const fs=require('fs'),notes={json.dumps([moved for _, moved in notes], ensure_ascii=False)};
const read=()=>({{bands:['weak','positive','strong','very strong'].map(band=>SceneInspection.evidenceWords(band)),
 none:SceneGlossary.bands('below {{0}}: no glow'),notes:notes.map(note=>SceneI18n.t(note))}});
const english=read();SceneI18n.set('mn');
fs.writeFileSync({json.dumps(str(out))},JSON.stringify({{english,mongolian:read()}}));
"""
    run_node(node, tmp_path, viewer_scripts("scene_inspection.js") + checks)
    result = json.loads(out.read_text(encoding="utf-8"))

    english, mongolian = result["english"], result["mongolian"]
    assert english["bands"] == [
        "a support ratio below 4, not worth more than a bare mention: no glow",
        "positive, a support ratio of 4 to 40: faint glow",
        "strong, a support ratio of 40 to 400: bright glow",
        "very strong, a support ratio of 400 or more: brightest glow",
    ]
    assert english["none"] == "below 4: no glow" and mongolian["none"] == "4-аас бага: гэрэлтэхгүй"
    assert (
        mongolian["bands"][3]
        == "маш хүчтэй, дэмжлэгийн харьцаа 400 ба түүнээс их: хамгийн тод гэрэлтэлт"
    )
    assert english["notes"] == [moved for _, moved in notes]
    assert all(
        "4-аас" in note and not note.startswith(("Deposit", "Proposed"))
        for note in mongolian["notes"]
    )
    assert "40-оос 400 тод гэрэлтэлт (хүчтэй), 400-аас эхлэн хамгийн тод" in mongolian["notes"][0]


def test_the_view_names_the_deposit_models_in_mongolian_by_the_glossary(tmp_path):
    node = require_node("the deposit models' names")
    out = tmp_path / "names.json"
    checks = f"""
const fs=require('fs');SceneI18n.set('mn');
fs.writeFileSync({json.dumps(str(out))},JSON.stringify({json.dumps(list(SHORT_NAMES.values()))}.map(name=>SceneI18n.t(name))));
"""
    run_node(node, tmp_path, viewer_scripts() + checks)

    assert json.loads(out.read_text(encoding="utf-8")) == list(SHORT_NAMES_MN.values())


PAGE_CHECKS = r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
 try{
  const top=S.bodies.findIndex(b=>b.deposit&&b.deposit.target==='ip IP3D-01');
  draw();
  const label=()=>[...document.querySelectorAll('#labels .deposit')].find(l=>l.dataset.inspect==='body:'+top);
  const terms=root=>[...root.querySelectorAll('.term')].map(t=>[t.dataset.term,t.textContent]);
  result.label=[terms(label()),label().title];
  const underline=element=>{const style=getComputedStyle(element);return [style.textDecorationLine,style.borderBottomStyle];};
  result.labelUnderline=underline(label().querySelector('.term'));
  inspector.inspect('body:'+top);
  const panel=document.getElementById('feature-inspector');
  result.details=[...panel.querySelectorAll('.term')].map(t=>[t.dataset.term,t.textContent,t.dataset.tip,t.hasAttribute('data-open')]);
  result.detailsUnderline=underline(panel.querySelector('.term'));
  // The tooltip shows the meaning of a term the pointer rests on.
  const term=panel.querySelector('.term[data-term="support_ratio"]');
  term.dispatchEvent(new PointerEvent('pointerover',{bubbles:true,pointerType:'mouse'}));await sleep(600);
  const tooltip=document.getElementById('tooltip');result.tooltip=[tooltip.hidden,tooltip.textContent];
  term.dispatchEvent(new PointerEvent('pointerout',{bubbles:true,pointerType:'mouse'}));
  panels.show('legend');updateLegend();
  result.legend=[...new Set([...document.querySelectorAll('#legend-layers .term')].map(t=>t.dataset.term))];
  // The Glossary panel beside About.
  const dialog=document.getElementById('glossary'),entries=()=>[...dialog.querySelectorAll('details.glossary-term')].map(d=>d.dataset.term);
  document.getElementById('glossary-open').click();
  result.panel=[dialog.open,entries().length,dialog.querySelector('#glossary-draft')?.textContent,dialog.querySelector('h2').textContent,
   [...dialog.querySelectorAll('.grp')].map(g=>g.textContent)];
  const search=dialog.querySelector('#glossary-search');search.value='support ratio';search.dispatchEvent(new Event('input'));
  result.search=entries();
  search.value='zzzz';search.dispatchEvent(new Event('input'));result.none=[entries().length,dialog.querySelector('#glossary-none').hidden];
  search.value='';search.dispatchEvent(new Event('input'));
  dialog.close();
  // A click on a term in the details opens its entry.
  term.click();
  const opened=dialog.querySelector('#glossary-support_ratio');
  result.opened=[dialog.open,!!opened&&opened.open,opened&&[...opened.querySelectorAll('dt')].map(dt=>dt.textContent)];
  dialog.close();
  // In Mongolian.
  SceneI18n.set('mn');draw();
  result.mnLabel=terms(label());
  result.mnDetails=[...panel.querySelectorAll('.term')].map(t=>[t.dataset.term,t.textContent]);
  document.getElementById('glossary-open').click();
  result.mnPanel=[dialog.querySelector('h2').textContent,dialog.querySelector('#glossary-draft')?.textContent,
   dialog.querySelector('details.glossary-term summary b').textContent,dialog.querySelector('#glossary-search').placeholder];
  dialog.close();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='glossary-result';out.textContent=JSON.stringify(result);document.body.append(out);
},100));
"""


def test_the_page_explains_its_terms_and_lists_them_in_its_glossary(tmp_path):
    from tests.test_scene_deposits import _view

    browser = require_browser("the glossary in the page")
    facts, out = _view(tmp_path)
    page = before_first_draw((out / facts["html"]).read_text(encoding="utf-8"), PAGE_CHECKS)
    result = browser_result(
        browser, tmp_path, page, "glossary-result", window="1200,900", budget_ms=8000, timeout=120
    )
    assert "error" not in result, result
    terms = load()

    # The label names its model and its band by the body's data, and its hover says what each means.
    linked, title = result["label"]
    assert linked == [["porphyry_cu_mo", "Porphyry Cu-Mo"], ["positive_evidence", "positive"]]
    assert terms["porphyry_cu_mo"].what.en in title and terms["positive_evidence"].what.en in title
    # Dotted underlines; a label's as a border, since its halo, a text shadow, would be drawn
    # blurred under a text decoration again every frame the labels are written.
    assert result["labelUnderline"] == ["none", "dotted"]
    assert result["detailsUnderline"] == ["underline", "none"]
    # Each term of the details is underlined once with its meaning, and opens its entry.
    details = {term_id: (text, tip, opens) for term_id, text, tip, opens in result["details"]}
    assert len(details) == len(result["details"]) >= 5
    assert details["support_ratio"][1] == terms["support_ratio"].what.en
    assert all(tip == terms[term_id].what.en for term_id, (_, tip, _) in details.items())
    hidden, said = result["tooltip"]
    assert not hidden and said == terms["support_ratio"].what.en
    assert "positive_evidence" in result["legend"] or "glow" in result["legend"]
    # The panel lists every term by group, finds them and says the words are drafts.
    shown, count, draft, heading, groups = result["panel"]
    assert shown and count == len(terms.terms) and heading == "Glossary"
    assert draft == "Draft: these explanations await review by a company geologist."
    assert groups == [terms.groups[key].en for key in terms.groups]
    assert "support_ratio" in result["search"] and len(result["search"]) < count
    assert result["none"] == [0, False]
    sections = ["Why it matters", "What it does not mean", "More", "Sources"]
    assert terms["support_ratio"].more is not None and terms["support_ratio"].published
    assert result["opened"] == [True, True, sections]
    # In Mongolian.
    assert result["mnLabel"] == [
        ["porphyry_cu_mo", "Порфирын Cu-Mo"],
        ["positive_evidence", "эерэг"],
    ]
    assert {term_id for term_id, _ in result["mnDetails"]} >= {"support_ratio"}
    heading, draft, first, placeholder = result["mnPanel"]
    assert heading == "Нэр томьёоны тайлбар" and draft.startswith("Ноорог")
    assert first == terms.terms[0].term.mn and placeholder == "Нэр томьёо хайх"
