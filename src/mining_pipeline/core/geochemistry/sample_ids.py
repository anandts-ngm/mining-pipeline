"""Sample identifiers, across every way this project has spelled them.

A sample id is written by hand at least three times - in QField, on the bag, in the lab
submission - and the campaign's files prove it: the same sample appears as ``BK26-180``,
``Bk-26-180`` and ``Bk26-180``, registers hold combined cells like ``BK26-280, 280-1SS``, and
the capture layers carry bare stubs (``BK26-``, ``BK26-S``) where an id was started and never
finished. Every phase that joins field data to lab data crosses this, so the vocabulary lives
here once.

The module normalises and parses; it never guesses. A stub is rejected rather than treated as a
key - two records sharing ``BK26-`` are not the same sample - and two ids that differ by more
than spelling stay unmatched. Where a genuine alias exists (a typo verified against the register
by a person), the caller passes it in; shipping unverified aliases would silently rewrite the
campaign's identifiers.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

__all__ = [
    "SampleId",
    "match_status",
    "normalise",
    "parse",
]

#: ``BK-26-180`` -> ``BK26-180``: a hyphen between the alpha prefix and the campaign number,
#: only in the three-part form. ``BK-10RC`` is left alone - collapsing it would merge a
#: different campaign's numbering into this one's.
_PREFIX_HYPHEN = re.compile(r"^([A-Z]+)-(\d+)-")

#: ``BK26-303``, ``BK26-303SP``, ``BK26-303-1SS``, ``BK-10RC``, ``BK-10/1``.
_ID = re.compile(
    r"^(?P<campaign>[A-Z]+\d*)-(?P<sequence>\d+)(?:[-/](?P<subsample>\d+))?(?P<kind>[A-Z]*)$"
)


@dataclass(frozen=True)
class SampleId:
    """One parsed identifier: ``BK26-303-1SS`` -> campaign BK26, sequence 303, sub 1, kind SS."""

    raw: str
    campaign: str
    sequence: int
    subsample: int | None
    kind: str

    @property
    def normalised(self) -> str:
        sub = f"-{self.subsample}" if self.subsample is not None else ""
        return f"{self.campaign}-{self.sequence}{sub}{self.kind}"


def normalise(raw: str) -> str:
    """One spelling: uppercase, no stray whitespace, the prefix hyphen collapsed.

    Deliberately shallow. It fixes what is provably the same id written differently and nothing
    else - it does not strip suffixes, renumber, or repair typos, because each of those turns
    two samples into one without anyone deciding they are.
    """

    text = re.sub(r"\s+", "", raw.strip().upper())
    return _PREFIX_HYPHEN.sub(r"\1\2-", text)


def parse(raw: str) -> SampleId | None:
    """The identifier's parts, or ``None`` for a stub or an unrecognised shape.

    ``None`` rather than an exception: callers walk registers where malformed cells are data
    quality findings to report, not crashes. A stub like ``BK26-`` parses to ``None`` because it
    carries no sequence - the campaign's capture layers hold such stubs on records kilometres
    apart, and treating one as a key is how distinct field measurements get merged.
    """

    matched = _ID.match(normalise(raw))
    if matched is None:
        return None
    return SampleId(
        raw=raw,
        campaign=matched["campaign"],
        sequence=int(matched["sequence"]),
        subsample=int(matched["subsample"]) if matched["subsample"] else None,
        kind=matched["kind"],
    )


def match_status(left: str, right: str, *, aliases: dict[str, str] | None = None) -> str:
    """How two identifiers relate: ``exact``, ``normalised``, ``alias`` or ``unmatched``.

    The gradation matters downstream: an exact match needs no note, a normalised one is a
    spelling observation, an alias is a correction someone signed off, and unmatched is a real
    join failure - never to be papered over by loosening this function.
    """

    if left == right:
        return "exact"
    a, b = normalise(left), normalise(right)
    if a == b:
        return "normalised"
    if aliases and (aliases.get(a) == b or aliases.get(b) == a):
        return "alias"
    return "unmatched"
