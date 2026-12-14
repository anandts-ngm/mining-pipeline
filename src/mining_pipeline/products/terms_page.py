"""The "Terms used" page every package ends with (``sheet_package.write_sheets`` and
``write_document`` add it): the glossary's plain explanation (``products.glossary``) of each term
the package's other pages print, what it is and what it does not mean, in the glossary's order.

The terms are those the pages' drawn text uses, found by the glossary's one rule
(``Glossary.used_in``), so the page lists what the reader met and nothing else, and a package
whose pages use no term gets no page.

The evidence pages are refused where they use a word the JORC Code reserves
(``jorc_words.check_wording``), but this page has to name those words to deny them
("a body is not a deposit"). It is held to its own rule instead (:func:`check_terms_wording`): a
reserved word may stand only in a sentence that denies, or in the glossary's definition of a term,
which defines a word in general and says nothing of any body.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from mining_pipeline.products.glossary import Term, load
from mining_pipeline.products.jorc_words import FORBIDDEN
from mining_pipeline.products.sheet_package import Sheet

__all__ = ["NAME", "NOTE", "TITLE", "check_terms_wording", "sheets", "terms_used"]

#: The page's sheet name, and its title.
NAME = "Terms_Used"
TITLE = "Terms used"
#: The note under the title. The JORC Code's denials are said once for the whole package.
NOTE = (
    "What the terms printed in this package mean, in plain words, from the pipeline's glossary, "
    "with what each does not mean. Under the JORC Code every body, score, map and proposed hole "
    "here is an exploration result: a geophysical anomaly is not mineralisation, a body is not "
    "a deposit, and no score is the chance that a deposit exists."
)
#: Said after the note while a listed term's wording is a draft no geologist has reviewed.
DRAFT = "The wording is a draft awaiting review by a company geologist."
#: The columns: the term, what it is and what it does not mean, by share of the page's width.
COLUMNS = (
    ("Term", 0.16, "term"),
    ("What it is", 0.42, "what"),
    ("What it does not mean", 0.42, "not"),
)
#: A sentence that denies.
_DENIES = re.compile(r"\b(?:not|no|never|neither|nor|cannot|none)\b|n't\b", re.IGNORECASE)
#: Where one sentence ends and the next starts.
_SENTENCES = re.compile(r"(?<=[.!?])\s+")


def terms_used(texts: Iterable[str]) -> list[Term]:
    """The terms ``texts`` use, each once, in the glossary's order; text broken over lines reads
    as one line, as the page shows it."""

    return load().used_in((" ".join(text.split()) for text in texts), "en")


def check_terms_wording(text: str, name: str) -> None:
    """Refuse ``text`` (the page's note, or what a term does not mean) where a word the JORC Code
    reserves stands in a sentence that does not deny, naming the page and the sentence."""

    for sentence in _SENTENCES.split(text):
        if FORBIDDEN.search(sentence) and not _DENIES.search(sentence):
            raise ValueError(
                f"{name} uses words the JORC Code reserves outside a denial: {sentence}"
            )


def _rows(terms: list[Term]) -> list[dict[str, str]]:
    rows = []
    for term in terms:
        denial = term.not_.en if term.not_ is not None else ""
        check_terms_wording(denial, f"{TITLE} ({term.id})")
        rows.append({"term": term.term.en, "what": term.what.en, "not": denial})
    return rows


def _figures(rows: list[dict[str, str]], note: str) -> list:
    from mining_pipeline.products.package_pages import table_pages

    return table_pages(TITLE, list(COLUMNS), rows, subtitle=note)


def sheets(texts: Iterable[str]) -> list[Sheet]:
    """The "Terms used" pages for a package whose pages print ``texts``: none where they use no
    term of the glossary, else one sheet for each page the table runs to."""

    terms = terms_used(texts)
    if not terms:
        return []
    note = NOTE + (f" {DRAFT}" if any(term.review != "reviewed" for term in terms) else "")
    check_terms_wording(note, TITLE)
    rows = _rows(terms)
    count = _closed(_figures(rows, note), keep=None)

    def page(k: int):
        # A table's rows run on from page to page, so each page is drawn with the whole table
        # and the others closed: a sheet draws one figure, when its turn comes.
        return lambda: _closed(_figures(rows, note), keep=k)

    return [Sheet(NAME if count == 1 else f"{NAME}_{k + 1}", page(k)) for k in range(count)]


def _closed(figures: list, keep: int | None):
    """Close every figure but the one at ``keep``, returned; with ``keep`` None, close them all
    and return how many there were."""

    import matplotlib.pyplot as plt

    for k, figure in enumerate(figures):
        if k != keep:
            plt.close(figure)
    return len(figures) if keep is None else figures[keep]
