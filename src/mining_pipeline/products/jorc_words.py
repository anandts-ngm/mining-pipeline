"""The words the JORC Code reserves, which no page may use of a body (:data:`FORBIDDEN`).

A body is an anomaly body of an inversion model and its ranking an exploration result (JORC Code
2012, clauses 18 and 19), not a deposit, mineralisation, an orebody, a resource, a reserve or an
Exploration Target. The evidence pages are refused where they use the words at all
(:func:`check_wording`, ``hypothesis_evidence_pages.checked``); the "Terms used" page, which has to
name them to deny them, only in a sentence that denies (``terms_page.check_terms_wording``). The
module imports nothing of the pipeline, so every package that ends with the "Terms used" page
can hold the rule without taking the evidence pages' code into its code identity.
"""

from __future__ import annotations

import re

__all__ = ["FORBIDDEN", "check_wording"]

#: The reserved words. ``deposit`` is allowed only as part of the name of the method
#: (``deposit model``, ``deposit hypotheses``, ``deposit type``, ``deposit-check``, ``deposit
#: band``) and of a body's reference (``deposit:<run>:<body>``).
FORBIDDEN = re.compile(
    r"\b(?:ore\s*bod(?:y|ies)|ores?|mineralis(?:ation|ed)|mineraliz(?:ation|ed)|resources?|"
    r"reserves?|exploration\s+targets?|deposits?(?!\s*[- ]?(?:models?|hypothes[ie]s|types?|"
    r"check|bands?)\b|:))\b",
    re.IGNORECASE,
)


def check_wording(text: str, name: str) -> None:
    """Refuse a page whose text says what a body is beyond an anomaly body and its ranked
    explanations (:data:`FORBIDDEN`), naming the page and the words."""

    found = sorted({hit.group(0) for hit in FORBIDDEN.finditer(text)})
    if found:
        raise ValueError(f"{name} uses words the JORC Code reserves: {', '.join(found)}")
