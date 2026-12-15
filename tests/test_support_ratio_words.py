"""No product or view calls the weighted support ratio against barren ground a Bayes factor
(audit HYP-01, the owner's decision of 15 December 2026): each deposit model's likelihood of a
target's evidence over barren ground's, every kind of evidence's drafted likelihood raised to its
weight, is not a ratio of marginal likelihoods. The words a reader sees are written in the code
the packages, the view and the glossary are drawn from, so the code is searched for them; the
generated viewer scripts are checked against their TypeScript elsewhere."""

from __future__ import annotations

import json
import re
from pathlib import Path

import mining_pipeline

SOURCE = Path(mining_pipeline.__file__).parent
#: The drill calculation's test of its target model against a null computes a cross-validated
#: (pseudo-) Bayes factor, a ratio of leave-one-out predictive likelihoods (Geisser and Eddy
#: 1979), another quantity rightly called one; the table of renamed keys names the old words.
OTHER_QUANTITY = {
    "core/drilling/target_test.py",
    "engine/workflows/drill_falsification.py",
    "core/datasets/renamed_keys.py",
}
#: The only ways the words may stand beside the support ratio: saying it is not a Bayes factor,
#: or citing the categories Kass and Raftery (1995) and Jeffreys (1961) give for one, which the
#: bands follow as a convention.
ALLOWED = (
    r"not a Bayes factor",
    r"(give|categories) for (a )?Bayes factors?",
    r"calls a Bayes factor decisive",
    r"a Bayes factor below 3 is not worth",
    r"Bayes factors\. Journal",
    r"Байесийн фактор биш",
    r"Байесийн факторт өгсөн",
)
#: The words, also where a phrase runs on across two pieces of a string or a comment's lines.
WORDS = re.compile(r"Bayes[\s\"'#:/*]+factors?|Байесийн[\s\"'#:/*]+фактор", re.IGNORECASE)
ABBREVIATION = re.compile(r"(?<![A-Za-z0-9_])BF(?![A-Za-z0-9_])")


def _sources():
    for path in sorted(SOURCE.rglob("*")):
        if path.suffix in (".py", ".ts", ".json") and "node_modules" not in path.parts:
            yield path.relative_to(SOURCE).as_posix(), path.read_text(encoding="utf-8")


def _flat(text: str) -> str:
    return re.sub(r"[\s\"'#:/*]+", " ", text)


def _unexplained(text: str) -> list[int]:
    """Where ``text`` names a Bayes factor in none of the :data:`ALLOWED` ways, by offset."""

    text = re.sub(r"[\"']\n\s*[fr]?[\"']", "\n", text)
    return [
        match.start()
        for match in WORDS.finditer(text)
        if not any(
            re.search(_flat(allowed), _flat(text[max(0, match.start() - 80) : match.end() + 60]))
            for allowed in ALLOWED
        )
    ]


def test_the_search_finds_the_words_however_a_line_breaks_them():
    assert _unexplained("by its leading deposit model's Bayes factor against barren ground")
    assert _unexplained('label = (\n    f"{model}, Bayes "\n    f"factor {value}"\n)')
    assert _unexplained("# its Bayes\n# factor")
    assert _unexplained("тэргүүлэх загварын Байесийн фактороор")
    assert not _unexplained("the ratio is not a Bayes factor, so the categories do not carry over")
    assert not _unexplained('"the categories Kass and Raftery (1995) give for a Bayes "\n"factor"')


def test_no_text_calls_the_support_ratio_a_bayes_factor():
    found = [
        f"{name}: ...{_flat(text[offset : offset + 40])}"
        for name, text in _sources()
        if name not in OTHER_QUANTITY
        for offset in _unexplained(text)
    ]
    assert not found, found


def test_no_label_abbreviates_the_support_ratio_as_bf():
    found = [
        f"{name}:{text.count(chr(10), 0, match.start()) + 1}"
        for name, text in _sources()
        for match in ABBREVIATION.finditer(text)
    ]
    assert not found, found


def test_the_glossary_says_what_the_ratio_is_not():
    entries = json.loads((SOURCE / "products" / "glossary.json").read_text(encoding="utf-8"))
    terms = entries["terms"] if isinstance(entries, dict) else entries
    (entry,) = [term for term in terms if term["id"] == "support_ratio"]
    assert entry["term"]["en"] == "Weighted support ratio against barren ground"
    assert "SR" in entry["aliases"]["en"] and "дэмжлэгийн харьцаа" in entry["aliases"]["mn"]
    assert entry["not"]["en"].startswith("It is not a Bayes factor")
    assert "Байесийн фактор биш" in entry["not"]["mn"]
    assert "does not carry over exactly" in entry["more"]["en"]
