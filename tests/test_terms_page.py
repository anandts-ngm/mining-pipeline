"""Every package ends with a "Terms used" page (``products.terms_page``): the glossary's
explanation of the terms its other pages print, and only those, held to its own wording rule so it
can deny what the JORC Code reserves."""

from __future__ import annotations

import re

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
import pytest

from mining_pipeline.products import sheet_package, terms_page
from mining_pipeline.products.glossary import load
from mining_pipeline.products.jorc_words import check_wording
from mining_pipeline.products.sheet_package import Sheet, drawn_text, write_document, write_sheets


def _sheet(name: str, text: str) -> Sheet:
    def draw():
        figure = plt.figure(figsize=(4, 3))
        figure.text(0.1, 0.5, text)
        return figure

    return Sheet(name, draw)


def _text_of(sheet: Sheet) -> str:
    figure = sheet.draw()
    try:
        return "\n".join(drawn_text(figure))
    finally:
        plt.close(figure)


def test_a_package_ends_with_the_terms_its_pages_print(tmp_path):
    sheets = [
        _sheet("map", "Anomaly body 3 glows:\nSR 25 (strong evidence)"),
        _sheet("notes", "Drawn at 1:5000."),
    ]
    described = []
    pages = write_sheets(
        sheets,
        tmp_path,
        tmp_path / "package.pdf",
        file_name=sheet_package.numbered("P"),
        describe=lambda sheet: described.append(sheet.name) or {"layer": sheet.name},
    )

    assert [page["sheet"] for page in pages] == ["map", "notes", "Terms_Used"]
    # The caller describes its own sheets alone: a package that keeps what its last sheet drew
    # (the magnetics package's records) would otherwise give that to the terms page.
    assert described == ["map", "notes"]
    assert [page.get("layer") for page in pages] == ["map", "notes", None]
    assert (tmp_path / "P_03_Terms_Used.png").is_file()
    assert len(re.findall(rb"/Type\s*/Page(?!s)", (tmp_path / "package.pdf").read_bytes())) == 3
    used = [
        term.id
        for term in terms_page.terms_used(["Anomaly body 3 glows:\nSR 25 (strong evidence)"])
    ]
    assert used == [term.id for term in load().terms if term.id in set(used)]
    assert {"anomaly_body", "glow", "support_ratio", "strong_evidence"} <= set(used)
    text = _text_of(terms_page.sheets(["Anomaly body 3 glows", "SR 25 (strong evidence)"])[0])
    assert "Terms used" in text and "What it does not mean" in text
    assert "awaiting review by a company geologist" in " ".join(text.split())
    # A term the pages do not print is not listed.
    assert "Trench" not in text


def test_a_package_printing_no_term_gets_no_terms_page(tmp_path):
    pages = write_sheets(
        [_sheet("notes", "Drawn at 1:5000.")],
        tmp_path,
        tmp_path / "package.pdf",
        file_name=sheet_package.numbered("P"),
    )

    assert [page["sheet"] for page in pages] == ["notes"]


def test_a_document_ends_with_its_terms_too(tmp_path, monkeypatch):
    drawn = []
    original = terms_page.sheets
    monkeypatch.setattr(
        terms_page, "sheets", lambda texts: drawn.append(list(texts)) or original(texts)
    )
    write_document([_sheet("summary", "The near miss NM-1")], tmp_path / "document.pdf")

    assert drawn == [["The near miss NM-1"]]


def test_every_term_runs_on_over_as_many_pages_as_it_takes():
    texts = [term.term.en for term in load().terms]
    sheets = terms_page.sheets(texts)

    assert len(sheets) > 1
    assert [sheet.name for sheet in sheets] == [f"Terms_Used_{k + 1}" for k in range(len(sheets))]
    shown = " ".join(" ".join(_text_of(sheet).split()) for sheet in sheets)
    for term in load().terms:
        assert term.what.en.split()[0] in shown


@pytest.mark.parametrize(
    ("text", "refused"),
    [
        ("A body is not a deposit.", False),
        ("No score is the chance that a deposit exists.", False),
        ("Body 3 is a copper deposit.", True),
        ("The anomaly is mineralisation; it is shown in red.", True),
        ("The glow says how strong the evidence is.", False),
    ],
)
def test_the_page_names_a_reserved_word_only_to_deny_it(text, refused):
    if refused:
        with pytest.raises(ValueError, match="outside a denial"):
            terms_page.check_terms_wording(text, "Terms used")
    else:
        terms_page.check_terms_wording(text, "Terms used")


def test_the_page_states_the_jorc_denials_the_evidence_pages_may_not_print():
    terms_page.check_terms_wording(terms_page.NOTE, "Terms used")
    for term in load().terms:
        if term.not_ is not None:
            terms_page.check_terms_wording(term.not_.en, term.id)

    with pytest.raises(ValueError, match="JORC"):
        check_wording(terms_page.NOTE, "Terms used")


def test_the_page_takes_no_heavy_code_into_every_packages_identity():
    """Every package writes through ``sheet_package`` and so binds the terms page, the glossary
    and what they read into its code identity: none of it may reach the inversions, the drill
    design, the economics, the area ranking or the evidence pages, or a change there would make
    every package's identity new."""

    from mining_pipeline.core.datasets.code_identity import static_dependency_records

    modules = {
        record.module
        for record in static_dependency_records(["mining_pipeline.products.terms_page"])
    }
    assert "mining_pipeline.products.glossary" in modules
    heavy = (
        "mining_pipeline.core.ip.inversion",
        "mining_pipeline.core.ip.solvers",
        "mining_pipeline.core.drilling.planning",
        "mining_pipeline.core.economics",
        "mining_pipeline.products.area_ranking",
        "mining_pipeline.products.hypothesis_evidence",
        "mining_pipeline.products.drill_package",
    )
    assert not sorted(module for module in modules if module.startswith(heavy))
