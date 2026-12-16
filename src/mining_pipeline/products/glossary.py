"""The glossary: one plain explanation of each term the 3-D view and the packages show, in English
and Mongolian, for a reader who is not a geologist.

``glossary.json`` beside this module holds every term once: its name, the strings that stand for
it on screen and in the packages (``aliases``), what it is, why it matters, what it does not mean
(required for every scientific term), and the basis of the definition. Every entry is a draft
until a company geologist has reviewed it (``review``).

The file never restates what the code or the deposit catalogue already holds. It names the thing
instead (``refers``) and :func:`load` fills it in:

- a deposit model (``deposit_model``, a key of ``config/methodology/deposit_models.json``) takes
  its names in English and Mongolian from ``products.model_names`` (the short name the packages
  and the view give it), its catalogue label and that label's Mongolian
  (``model_names.MODEL_MONGOLIAN``) as aliases, its references as its published basis, and its commodities and expected signatures
  as its ``source``;
- a magnetic grid (``magnetic_grid``, a product of ``core.magnetics.interpretation``) takes its
  title, unit, technical definition and reference;
- a band of evidence (``evidence_band``) takes its name from
  ``core.interpretation.deposit_bands``.

The bands' bounds are written in every text as placeholders (``{positive_from}``,
``{strong_from}``, ``{very_strong_from}``, ``{weak_below}``) filled from
``deposit_bands.EVIDENCE_BANDS``, and a bound written as a number is refused, so the glossary
holds no threshold of its own.

:meth:`Glossary.spans` finds the terms a text uses by their aliases, the one matching rule: a
package's "Terms used" page selects its terms by it (:meth:`Glossary.used_in`), and the 3-D view,
which every page carries the glossary into (:func:`payload`), runs the same rule ported to its
script (``viewer/scene_glossary.ts``), which a test holds to this one.
"""

from __future__ import annotations

import re
import string
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from mining_pipeline.core.interpretation import deposit_bands
from mining_pipeline.products.model_names import MODEL_MONGOLIAN, SHORT_NAMES_MN, short_label
from mining_pipeline.strict_json import StrictJSONError, load_json

__all__ = [
    "GLOSSARY",
    "LANGUAGES",
    "PROVENANCE_ASSETS",
    "Glossary",
    "GlossaryError",
    "Term",
    "Words",
    "load",
    "payload",
    "placeholders",
    "read",
]

PROVENANCE_ASSETS = ("glossary.json",)
GLOSSARY = Path(__file__).with_name("glossary.json")
#: The languages every entry is written in.
LANGUAGES = ("en", "mn")
#: The folder the ``shown`` places and ``basis.pipeline.code`` paths are relative to.
PACKAGE_ROOT = Path(__file__).resolve().parents[1]
#: The place ``shown`` names for the 3-D view: its dictionary's words.
VIEW = "view"
#: Signs of a formula, which a definition meant for a non-specialist does not hold.
_FORMULA = re.compile(r"[=<>≤≥^√∑×*]")
#: A full stop, question or exclamation mark followed by the capital of a new sentence.
_SENTENCE_BREAK = re.compile(r"[.!?]\s+[A-ZА-ЯЁӨҮ]")
#: The longest ``what`` the view's hover shows on its card, in characters (judgement: about two
#: lines of the card; Mongolian runs about a third longer than English).
WHAT_LIMIT = {"en": 250, "mn": 330}


class GlossaryError(ValueError):
    """The glossary file is malformed, or an entry breaks one of its rules."""


class _Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _Text(_Contract):
    en: str = Field(min_length=1)
    mn: str = Field(min_length=1)


class _Name(_Contract):
    """A term's name, in each language the file gives it: where the entry refers to a thing that
    names itself (a deposit model in both languages, a magnetic grid and a band in English), the
    file gives no name in that language."""

    en: str | None = Field(default=None, min_length=1)
    mn: str | None = Field(default=None, min_length=1)


class _Aliases(_Contract):
    en: tuple[str, ...] = ()
    mn: tuple[str, ...] = ()


class _PipelineBasis(_Contract):
    """Where the pipeline defines the term: sections of architecture.md, by heading, and
    modules, by path from the package's folder; at least one of either."""

    architecture: tuple[str, ...] = ()
    code: tuple[str, ...] = ()


class _Basis(_Contract):
    published: tuple[str, ...] = ()
    pipeline: _PipelineBasis | None = None


class _Refers(_Contract):
    deposit_model: str | None = None
    magnetic_grid: str | None = None
    evidence_band: str | None = None


class _Entry(_Contract):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    group: str
    scientific: bool
    term: _Name = Field(default_factory=_Name)
    aliases: _Aliases
    what: _Text
    why: _Text
    not_: _Text | None = Field(default=None, alias="not")
    more: _Text | None = None
    basis: _Basis
    refers: _Refers | None = None
    shown: tuple[str, ...] = Field(min_length=1)
    review: Literal["draft", "reviewed"]


class _Group(_Contract):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    name: _Text


class _Source(_Contract):
    format_version: Literal["1.0.0"]
    about: str = Field(min_length=1)
    groups: tuple[_Group, ...] = Field(min_length=1)
    terms: tuple[_Entry, ...] = Field(min_length=1)


@dataclass(frozen=True)
class Words:
    """One text in English and Mongolian."""

    en: str
    mn: str

    def __getitem__(self, language: str) -> str:
        return getattr(self, language)


@dataclass(frozen=True)
class Term:
    """One entry of the glossary with what it refers to filled in.

    ``aliases`` are by language; ``source`` is what the thing referred to records of itself (a
    deposit model's catalogue label, commodities and expected signatures; a magnetic grid's
    title, unit and technical definition; a band's bounds), for the Glossary panel to show beside
    the plain words, never in their place."""

    id: str
    group: str
    scientific: bool
    term: Words
    aliases: Mapping[str, tuple[str, ...]]
    what: Words
    why: Words
    not_: Words | None
    more: Words | None
    published: tuple[str, ...]
    architecture: tuple[str, ...]
    code: tuple[str, ...]
    refers: Mapping[str, str]
    source: Mapping[str, Any]
    shown: tuple[str, ...]
    review: str


@dataclass(frozen=True)
class Glossary:
    """Every term, in the file's order, and the groups the Glossary panel lists them under."""

    groups: Mapping[str, Words]
    terms: tuple[Term, ...]
    _patterns: dict[str, tuple[tuple[re.Pattern[str], Term], ...]] = field(
        default_factory=dict, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        for language in LANGUAGES:
            self._patterns[language] = tuple(
                (_alias_pattern(alias, language), term)
                for term in self.terms
                for alias in term.aliases[language]
            )

    def __getitem__(self, term_id: str) -> Term:
        for term in self.terms:
            if term.id == term_id:
                return term
        raise KeyError(term_id)

    def spans(self, text: str, language: str) -> list[tuple[int, int, Term]]:
        """Where ``text`` uses a term, as (start, end, term), in order and never overlapping: at
        each place the leftmost alias wins, and of those starting there the longest, so "best
        exploration hole" is one term and not "exploration hole" inside it.

        An alias written without a lower-case letter (an abbreviation: SR, DOI, ӨТ) matches only
        as written; any other matches in any case. Every alias starts at the start of a word. An
        English alias, and an abbreviation, ends at the end of one; a Mongolian alias may run on
        into the suffixes Mongolian adds to a word (``судалгааны гүн`` in
        ``судалгааны гүнээс``)."""

        found = [
            (hit.start(), hit.end(), term)
            for pattern, term in self._patterns[language]
            for hit in pattern.finditer(text)
        ]
        found.sort(key=lambda hit: (hit[0], hit[0] - hit[1]))
        chosen: list[tuple[int, int, Term]] = []
        reached = 0
        for start, end, term in found:
            if start >= reached:
                chosen.append((start, end, term))
                reached = end
        return chosen

    def used_in(self, texts: Iterable[str], language: str) -> list[Term]:
        """The terms ``texts`` use (:meth:`spans`), each once, in the glossary's order."""

        used = {term.id for text in texts for _, _, term in self.spans(text, language)}
        return [term for term in self.terms if term.id in used]


def _alias_pattern(alias: str, language: str) -> re.Pattern[str]:
    abbreviation = not any(letter.islower() for letter in alias)
    ends = abbreviation or language == "en"
    body = re.escape(alias) + (r"(?!\w)" if ends else "")
    return re.compile(r"(?<!\w)" + body, 0 if abbreviation else re.IGNORECASE)


def placeholders() -> dict[str, str]:
    """The values a text may name in braces: the bounds of the bands of evidence, as
    ``deposit_bands`` holds them (``{positive_from}``, ``{strong_from}``,
    ``{very_strong_from}``, and ``{weak_below}``, below which a factor is weak)."""

    return deposit_bands.band_bounds()


def _filled(text: str, values: Mapping[str, str], where: str) -> str:
    """``text`` with its placeholders filled; an unknown one, a format given to one or a brace
    standing alone is refused, as is a band's bound written as a number."""

    try:
        parts = list(string.Formatter().parse(text))
    except ValueError as error:
        raise GlossaryError(f"{where}: {error}") from error
    for _, name, spec, conversion in parts:
        if name is None:
            continue
        if name not in values or spec or conversion:
            raise GlossaryError(f"{where}: unknown placeholder {{{name}}}")
    for name, value in values.items():
        if re.search(rf"(?<![\w.]){re.escape(value)}(?!\w|\.\d|-D\b)", text):
            raise GlossaryError(
                f"{where}: writes the bound {value} as a number; write {{{name}}}, which "
                "core.interpretation.deposit_bands fills"
            )
    return text.format_map(values)


def _plain(text: str, where: str, *, limit: int | None = None) -> None:
    """A ``what``, ``why`` or ``not`` is one sentence with no formula in it."""

    sign = _FORMULA.search(text)
    if sign is not None:
        raise GlossaryError(f"{where}: holds a formula sign ({sign.group(0)})")
    if not text.endswith("."):
        raise GlossaryError(f"{where}: is not a sentence ending in a full stop")
    if _SENTENCE_BREAK.search(text[:-1]):
        raise GlossaryError(f"{where}: is more than one sentence")
    if limit is not None and len(text) > limit:
        raise GlossaryError(f"{where}: is {len(text)} characters, more than the {limit} allowed")


@dataclass
class _Resolved:
    english: str | None = None
    mongolian: str | None = None
    aliases: dict[str, list[str]] = field(default_factory=lambda: {"en": [], "mn": []})
    published: list[str] = field(default_factory=list)
    source: dict[str, Any] = field(default_factory=dict)


# The deposit catalogue, the Mongolian model names and the magnetic grids are imported only when
# the file is read: together they pull in about a thousand modules (area_ranking_words alone takes
# over a second), which importing this module does not need.
@cache
def _catalogue():
    from mining_pipeline.core.interpretation.deposit_models import load_catalogue
    from mining_pipeline.core.methodology import methodology_resource_path

    return load_catalogue(methodology_resource_path("deposit_models.json"))[0]


def _resolve(refers: _Refers, where: str) -> tuple[dict[str, str], _Resolved]:
    named = {kind: key for kind, key in refers.model_dump().items() if key is not None}
    if len(named) != 1:
        raise GlossaryError(f"{where}: refers must name exactly one thing, not {sorted(named)}")
    (kind, key), resolved = next(iter(named.items())), _Resolved()
    if kind == "deposit_model":
        model = _catalogue().models.get(key)
        if model is None:
            raise GlossaryError(f"{where}: the deposit catalogue has no model {key!r}")
        resolved.english = short_label(key, model.label)
        resolved.mongolian = SHORT_NAMES_MN.get(key)
        resolved.aliases["en"] += [resolved.english, model.label]
        if resolved.mongolian is not None:
            resolved.aliases["mn"].append(resolved.mongolian)
        if model.label in MODEL_MONGOLIAN:
            resolved.aliases["mn"].append(MODEL_MONGOLIAN[model.label])
        resolved.published += model.references
        resolved.source = {
            "label": model.label,
            "commodities": list(model.commodities),
            "expected": dict(model.expected),
        }
    elif kind == "magnetic_grid":
        from mining_pipeline.core.magnetics.interpretation import grid_product

        try:
            product = grid_product(key)
        except (KeyError, ValueError) as error:
            raise GlossaryError(f"{where}: no magnetic grid {key!r}") from error
        resolved.english = product.title
        resolved.aliases["en"].append(product.title)
        resolved.published.append(product.reference)
        resolved.source = {
            "title": product.title,
            "unit": product.unit,
            "definition": product.definition,
        }
    else:
        bounds = list(deposit_bands.EVIDENCE_BANDS)
        if key == deposit_bands.WEAK_BAND:
            resolved.source = {"band": key, "below": deposit_bands.WEAK_BELOW}
        else:
            places = [i for i, (_, band) in enumerate(bounds) if band == key]
            if not places:
                raise GlossaryError(f"{where}: deposit_bands has no band of evidence {key!r}")
            above = bounds[places[0] - 1][0] if places[0] > 0 else None
            resolved.source = {"band": key, "from": bounds[places[0]][0], "below": above}
        resolved.english = key[0].upper() + key[1:]
    return named, resolved


def _term(entry: _Entry, groups: Mapping[str, Words], values: Mapping[str, str]) -> Term:
    where = f"glossary term {entry.id!r}"
    if entry.group not in groups:
        raise GlossaryError(f"{where}: no group {entry.group!r}")
    if entry.scientific and entry.not_ is None:
        raise GlossaryError(f"{where}: a scientific term must say what it does not mean (not)")
    refers, resolved = ({}, _Resolved()) if entry.refers is None else _resolve(entry.refers, where)
    for language, given, supplied in (
        ("English", entry.term.en, resolved.english),
        ("Mongolian", entry.term.mn, resolved.mongolian),
    ):
        if (given is None) == (supplied is None):
            raise GlossaryError(
                f"{where}: "
                + (
                    f"takes its {language} name from what it refers to ({supplied!r}); "
                    "the file must not give one"
                    if supplied is not None
                    else f"has no {language} name"
                )
            )
    pipeline = entry.basis.pipeline
    if pipeline is not None and not (pipeline.architecture or pipeline.code):
        raise GlossaryError(f"{where}: its pipeline basis names no section and no module")
    if not entry.basis.published and pipeline is None and not resolved.published:
        raise GlossaryError(f"{where}: gives no basis")
    code = entry.basis.pipeline.code if entry.basis.pipeline else ()
    for place in (*code, *(place for place in entry.shown if place != VIEW)):
        if not (PACKAGE_ROOT / place).is_file():
            raise GlossaryError(f"{where}: names {place}, which is not a module of the pipeline")

    def text(words: _Text, name: str, *, plain: bool = True) -> Words:
        filled = {}
        for language in LANGUAGES:
            place = f"{where} {name} ({language})"
            filled[language] = _filled(words.model_dump()[language], values, place)
            if plain:
                limit = WHAT_LIMIT[language] if name == "what" else None
                _plain(filled[language], place, limit=limit)
        return Words(**filled)

    aliases = {}
    for language in LANGUAGES:
        supplied = resolved.aliases[language]
        own = entry.aliases.model_dump()[language]
        if any(alias != alias.strip() or not alias for alias in own):
            raise GlossaryError(f"{where}: an alias ({language}) is blank or padded")
        repeated = {alias.casefold() for alias in supplied} & {alias.casefold() for alias in own}
        if repeated:
            raise GlossaryError(
                f"{where}: repeats {sorted(repeated)}, which what it refers to already names"
            )
        listed = [*supplied, *own]
        aliases[language] = tuple(dict.fromkeys(listed))
        if not aliases[language]:
            raise GlossaryError(f"{where}: has no alias in {language}")
    return Term(
        id=entry.id,
        group=entry.group,
        scientific=entry.scientific,
        term=Words(
            en=entry.term.en or resolved.english or "", mn=entry.term.mn or resolved.mongolian or ""
        ),
        aliases=aliases,
        what=text(entry.what, "what"),
        why=text(entry.why, "why"),
        not_=None if entry.not_ is None else text(entry.not_, "not"),
        more=None if entry.more is None else text(entry.more, "more", plain=False),
        published=(*entry.basis.published, *resolved.published),
        architecture=entry.basis.pipeline.architecture if entry.basis.pipeline else (),
        code=code,
        refers=refers,
        source=resolved.source,
        shown=entry.shown,
        review=entry.review,
    )


def _unique(terms: Iterable[Term]) -> None:
    """Nothing is defined twice: one entry for each id, and one for each name, alias and thing
    referred to, a name and an alias counting as one word in their language."""

    owners: dict[tuple[str, ...], str] = {}
    for term in terms:
        claims: list[tuple[str, ...]] = [("id", term.id)]
        claims += [("refers", kind, key) for kind, key in term.refers.items()]
        for language in LANGUAGES:
            words = (term.term[language], *term.aliases[language])
            claims += [("word", language, word.casefold()) for word in words]
        for claim in dict.fromkeys(claims):
            if claim in owners:
                raise GlossaryError(
                    f"{claim[-1]!r} is claimed by glossary terms {owners[claim]!r} and {term.id!r}"
                )
            owners[claim] = term.id


def read(path: Path) -> Glossary:
    """The glossary at ``path``, checked and with what it refers to filled in."""

    try:
        source = _Source.model_validate(load_json(path, label="glossary"))
    except (StrictJSONError, ValidationError) as error:
        raise GlossaryError(str(error)) from error
    groups = {group.id: Words(**group.name.model_dump()) for group in source.groups}
    if len(groups) != len(source.groups):
        raise GlossaryError("two glossary groups share an id")
    values = placeholders()
    terms = tuple(_term(entry, groups, values) for entry in source.terms)
    _unique(terms)
    return Glossary(groups=groups, terms=terms)


def load() -> Glossary:
    """The glossary shipped with the pipeline (:data:`GLOSSARY`), read once in a process. Each
    call notes the methodology it was read with (``model_names.PAGE_METHODOLOGY``), so every run
    that draws it binds those files, not only the first in the process."""

    from mining_pipeline.core.methodology import note_read
    from mining_pipeline.products.model_names import PAGE_METHODOLOGY

    for name in PAGE_METHODOLOGY:
        note_read(name)
    return _load()


@cache
def _load() -> Glossary:
    return read(GLOSSARY)


def payload() -> dict[str, Any]:
    """The glossary as every page of the 3-D view carries it (``scene_browser.render_scene_html``
    writes it into the page beside the scene, ``viewer/scene_glossary.ts`` reads it): its groups,
    and each term's names, aliases, what it is, why it matters, what it does not mean, more,
    published basis, what it refers to and review; and the bands' bounds as
    ``deposit_bands.band_bounds`` gives them, which the view's own sentences about the bands are
    filled with. The view holds no copy of any of it."""

    glossary = load()

    def words(value: Words | None) -> dict[str, str] | None:
        return None if value is None else {language: value[language] for language in LANGUAGES}

    return {
        "groups": [{"id": key, "name": words(name)} for key, name in glossary.groups.items()],
        "terms": [
            {
                "id": term.id,
                "group": term.group,
                "scientific": term.scientific,
                "term": words(term.term),
                "aliases": {language: list(term.aliases[language]) for language in LANGUAGES},
                "what": words(term.what),
                "why": words(term.why),
                "not": words(term.not_),
                "more": words(term.more),
                "published": list(term.published),
                "refers": dict(term.refers),
                "review": term.review,
            }
            for term in glossary.terms
        ],
        "bounds": placeholders(),
    }
