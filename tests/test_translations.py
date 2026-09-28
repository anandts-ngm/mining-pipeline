"""Mongolian labels for the QGIS project and the 3-D view a field team reads."""

from __future__ import annotations

import xml.etree.ElementTree as ET
import zipfile

import pytest

from mining_pipeline.products import translations

GLOSSARY = [
    ("magnetic susceptibility", "соронзон мэдрэмж"),
    ("susceptibility", "соронзон мэдрэмж"),
    ("inversion", "урвуу бодолт"),
    ("Historical trench", "Түүхэн шуудуу"),
    ("Draped image", "Нөмрүүлсэн зураг"),
    ("north-west of the survey centre", "судалгааны төвөөс баруун хойд"),
    ("by body, largest first", "биетээр, томоос нь эхлэн"),
    ("line", "шугам"),
]


@pytest.fixture
def glossary():
    return sorted(GLOSSARY, key=lambda pair: -len(pair[0]))


def test_the_shipped_glossary_is_readable_and_complete_enough_to_use():
    """The file a geologist corrects has to parse, and to say something about every row."""

    pairs = translations.load_glossary("mn")

    assert len(pairs) > 150
    assert all(english and mongolian for english, mongolian in pairs)
    # Longest first, so a phrase is replaced before any of the words inside it.
    assert [len(e) for e, _m in pairs] == sorted((len(e) for e, _m in pairs), reverse=True)
    terms = dict(pairs)
    assert terms["susceptibility"] == "соронзон мэдрэмж"
    assert "урвуу бодолт" in terms["inversion"]
    # Every translation is actually Cyrillic, not an untranslated copy left in the column.
    latin_only = [e for e, m in pairs if m.isascii()]
    assert latin_only == [], latin_only


def test_a_phrase_beats_the_words_inside_it(glossary):
    """`magnetic susceptibility` must not come out as `magnetic` plus `susceptibility` twice."""

    assert translations.translate_name("magnetic susceptibility", glossary) == "соронзон мэдрэмж"
    assert translations.translate_name("Historical trench", glossary) == "Түүхэн шуудуу"
    # Case is ignored on the way in; a name that opened with a capital keeps one, and one that
    # did not is left as the glossary wrote it, so a mid-sentence term stays mid-sentence.
    assert translations.translate_name("Susceptibility", glossary) == "Соронзон мэдрэмж"


def test_names_the_pipeline_builds_from_a_file_name_are_left_alone(glossary):
    """A layer named for its raster has to stay matchable against the folder."""

    for name in (
        "block MAG B01 MVI Amplitude Depth 050m v01",
        "block_MAG_B02: susceptibility p97 body (3D)",
        "XV023099_Nergui_Undur_Phase11_Magnetic_residual_tmi_v01",
    ):
        assert translations.translate_name(name, glossary) == name


def test_the_scene_translator_cannot_reach_a_javascript_identifier(glossary):
    """`line` is a label in one place and a variable in another; only phrases are substituted."""

    html = "<script>const line=1;for(const body of line){}</script><div>Draped image <select>"

    out, replaced = translations.translate_scene_html(html, glossary)

    assert "const line=1" in out and "of line" in out
    assert "Нөмрүүлсэн зураг <select>" in out
    assert replaced == 1


def test_the_scene_translator_reaches_headings_carried_as_data(glossary):
    """The block headings arrive as JSON values, not markup, and still have to be read."""

    html = '{"title": "Flight block MAG-B01, north-west of the survey centre", "facts": "x"}'

    out, _replaced = translations.translate_scene_html(html, glossary)

    assert "судалгааны төвөөс баруун хойд" in out
    # The key is untouched, so the page can still find it.
    assert '"title":' in out


def test_a_phrase_split_around_an_interpolated_number_is_still_translated(glossary):
    """`Measured parts (74) by body ...` has no delimiter around the half that needs translating."""

    html = "<h2>Measured parts (74) by body, largest first</h2>"

    out, _replaced = translations.translate_scene_html(html, glossary)

    assert "биетээр, томоос нь эхлэн" in out
    assert "(74)" in out


def test_the_translated_project_reads_exactly_the_same_data(tmp_path, glossary):
    """A second reader's copy, not a second dataset: only the names may differ."""

    qgs = (
        "<qgis><projectlayers>"
        "<maplayer><id>a</id><layername>Historical trench</layername>"
        "<datasource>./data/trench.gpkg|layername=trench</datasource></maplayer>"
        "</projectlayers>"
        '<layer-tree-group name=""><layer-tree-group name="Historical trench">'
        '<layer-tree-layer id="a" name="Historical trench"/></layer-tree-group></layer-tree-group>'
        "</qgis>"
    )
    source = tmp_path / "project.qgz"
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("project.qgs", qgs)

    target, renamed = translations.translate_qgis_project(
        source, tmp_path / "project_mn.qgz", glossary
    )

    assert renamed == 3
    with zipfile.ZipFile(target) as archive:
        root = ET.fromstring(archive.read(archive.namelist()[0]))
    assert root.findtext(".//layername") == "Түүхэн шуудуу"
    assert [g.get("name") for g in root.iter("layer-tree-group")] == ["", "Түүхэн шуудуу"]
    # The one thing that must never change.
    assert root.findtext(".//datasource") == "./data/trench.gpkg|layername=trench"


def test_a_missing_glossary_says_so_rather_than_writing_english_silently():
    with pytest.raises(FileNotFoundError, match="no glossary"):
        translations.load_glossary("xx")
