"""Geological age terms read as intervals of the ICS International Chronostratigraphic Chart.

A map legend names an age ("Precambrian", "Дунд девон", "верхнеюрский", "Upper Jurassic -
Lower Cretaceous"); a model needs to know which interval that is and where the term came from.
Reading it as a point age invents precision the legend never had, and searching for period names
as substrings reads "precambrian" and "докембрий" as Cambrian because the younger name sits inside
the older one. Terms are matched here as whole words or word stems (Mongolian and Russian inflect
their period names), the longest phrase winning at each position, and every match in the text is
kept, so a legend that spans two periods gives the union of both.

Boundaries are the ICS chart v2026/06 (Cohen, Harper, Gibbard & Car 2025, updated; CHART_URL),
whose change log (CHANGE_LOG_URL) lists every age moved since v2023/09: the v2024/12 resync with
the Geologic Time Scale 2020 and the v2026/06 Anisian, Olenekian and Wuchiapingian ages. The
informal Precambrian runs from the base of the Cambrian to the age of the Earth. The
Carboniferous carries the Russian and Mongolian three-fold subdivision used on Mongolian maps
(lower = Mississippian, middle = Bashkirian-Moscovian, upper = Kasimovian-Gzhelian) beside the
two ICS subperiods. The Silurian carries the same maps' two-fold subdivision (lower = Llandovery
and Wenlock, upper = Ludlow and Pridoli).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

CHART = "ICS International Chronostratigraphic Chart v2026/06"
CHART_URL = "https://stratigraphy.org/ICSchart/ChronostratChart2026-06.pdf"
CHANGE_LOG_URL = "https://stratigraphy.org/ICSchart/ChangeLog2012-2026.txt"
COLOUR_REFERENCE = "https://stratigraphy.org/ICSchart/CGMW_ICS_colour_codes.xlsx"
COLOUR_REFERENCE_SHA256 = "d44337cd068c518288a939038201dae4b76d00ea7d02c8f9e42753a02b76bb20"

#: Qualifier words for early / middle / late (lower / middle / upper), English, Mongolian and
#: Russian. Russian also writes them fused to the period ("нижнепермский"), see _FUSED.
_EARLY = ("early", "lower", "доод", "нижн", "ранн")
_MIDDLE = ("middle", "дунд", "средн")
_LATE = ("late", "upper", "дээд", "верхн", "поздн")
_FUSED = {"early": ("нижне", "ранне"), "middle": ("средне",), "late": ("верхне", "поздне")}


@dataclass(frozen=True)
class _Unit:
    name: str
    younger_ma: float
    older_ma: float
    #: Word stems naming the unit; a tuple of stems is a phrase of consecutive words.
    names: tuple[tuple[str, ...], ...]
    colour: str | None = None
    #: Subdivisions as ``(qualifier, name, younger, older, colour)``.
    parts: tuple[tuple[str, str, float, float, str | None], ...] = ()


#: Youngest first. RGB codes follow the CGMW/ICS workbook modified 2022-02-09,
#: pinned by COLOUR_REFERENCE_SHA256; the workbook ICS distributes with v2026/06 has the same
#: hash, so the colours did not change with the ages. Regional subdivisions without a matching
#: chart unit retain the parent colour; their labels still distinguish their ages.
_UNITS: tuple[_Unit, ...] = (
    _Unit("Holocene", 0.0, 0.0117, (("holocene",), ("голоцен",)), "#FEEBD2"),
    _Unit("Pleistocene", 0.0117, 2.58, (("pleistocene",), ("плейстоцен",)), "#FFEFAF"),
    _Unit("Quaternary", 0.0, 2.58, (("quaternary",), ("дөрөвдөгч",), ("четвертичн",)), "#F9F97F"),
    _Unit("Pliocene", 2.58, 5.333, (("pliocene",), ("плиоцен",)), "#FFFF99"),
    _Unit("Miocene", 5.333, 23.04, (("miocene",), ("миоцен",)), "#FFFF00"),
    _Unit("Neogene", 2.58, 23.04, (("neogene",), ("неоген",)), "#FFE619"),
    _Unit("Oligocene", 23.04, 33.9, (("oligocene",), ("олигоцен",)), "#FEC07A"),
    _Unit("Eocene", 33.9, 56.0, (("eocene",), ("эоцен",)), "#FDB46C"),
    _Unit("Paleocene", 56.0, 66.0, (("paleocene",), ("palaeocene",), ("палеоцен",)), "#FDA75F"),
    _Unit("Paleogene", 23.04, 66.0, (("paleogene",), ("palaeogene",), ("палеоген",)), "#FD9A52"),
    _Unit(
        "Cretaceous",
        66.0,
        143.1,
        (("cretaceous",), ("цэрд",), ("мелов",)),
        "#7FC64E",
        (
            ("late", "Late Cretaceous", 66.0, 100.5, "#A6D84A"),
            ("early", "Early Cretaceous", 100.5, 143.1, "#8CCD57"),
        ),
    ),
    _Unit(
        "Jurassic",
        143.1,
        201.4,
        (("jurassic",), ("юра",), ("юри",), ("юрск",)),
        "#34B2C9",
        (
            ("late", "Late Jurassic", 143.1, 161.5, "#B3E3EE"),
            ("middle", "Middle Jurassic", 161.5, 174.7, "#80CFD8"),
            ("early", "Early Jurassic", 174.7, 201.4, "#42AED0"),
        ),
    ),
    _Unit(
        "Triassic",
        201.4,
        251.902,
        (("triassic",), ("триас",)),
        "#812B92",
        (
            ("late", "Late Triassic", 201.4, 237.0, "#BD8CC3"),
            ("middle", "Middle Triassic", 237.0, 247.0, "#B168B1"),
            ("early", "Early Triassic", 247.0, 251.902, "#983999"),
        ),
    ),
    _Unit(
        "Permian",
        251.902,
        298.9,
        (("permian",), ("перм",)),
        "#F04028",
        (
            ("late", "Late Permian (Lopingian)", 251.902, 259.857, "#FBA794"),
            ("middle", "Middle Permian (Guadalupian)", 259.857, 274.4, "#FB745C"),
            ("early", "Early Permian (Cisuralian)", 274.4, 298.9, "#EF5845"),
        ),
    ),
    _Unit("Lopingian", 251.902, 259.857, (("lopingian",),), "#FBA794"),
    _Unit("Guadalupian", 259.857, 274.4, (("guadalupian",),), "#FB745C"),
    _Unit("Cisuralian", 274.4, 298.9, (("cisuralian",),), "#EF5845"),
    _Unit(
        "Carboniferous",
        298.9,
        358.86,
        (("carboniferous",), ("карбон",), ("каменноуголь",)),
        "#67A599",
        (
            ("late", "Late Carboniferous", 298.9, 307.0, None),
            ("middle", "Middle Carboniferous", 307.0, 323.4, None),
            ("early", "Early Carboniferous", 323.4, 358.86, "#678F66"),
        ),
    ),
    _Unit("Pennsylvanian", 298.9, 323.4, (("pennsylvanian",),), "#7EBCC6"),
    _Unit("Mississippian", 323.4, 358.86, (("mississippian",),), "#678F66"),
    _Unit(
        "Devonian",
        358.86,
        419.62,
        (("devonian",), ("девон",)),
        "#CB8C37",
        (
            ("late", "Late Devonian", 358.86, 382.31, "#F1E19D"),
            ("middle", "Middle Devonian", 382.31, 393.47, "#F1C868"),
            ("early", "Early Devonian", 393.47, 419.62, "#E5AC4D"),
        ),
    ),
    _Unit(
        "Silurian",
        419.62,
        443.1,
        (("silurian",), ("силур",)),
        "#B3E1B6",
        (
            ("late", "Late Silurian", 419.62, 426.7, None),
            ("early", "Early Silurian", 426.7, 443.1, None),
        ),
    ),
    _Unit(
        "Ordovician",
        443.1,
        486.85,
        (("ordovician",), ("ордовик",)),
        "#009270",
        (
            ("late", "Late Ordovician", 443.1, 458.2, "#7FCA93"),
            ("middle", "Middle Ordovician", 458.2, 471.3, "#4DB47E"),
            ("early", "Early Ordovician", 471.3, 486.85, "#1A9D6F"),
        ),
    ),
    _Unit(
        "Cambrian",
        486.85,
        538.8,
        (("cambrian",), ("кембри",)),
        "#7FA056",
        (
            ("late", "Late Cambrian (Furongian)", 486.85, 497.0, "#B3E095"),
            ("middle", "Middle Cambrian (Miaolingian)", 497.0, 506.5, "#A6CF86"),
            ("early", "Early Cambrian", 506.5, 538.8, None),
        ),
    ),
    _Unit(
        "Precambrian",
        538.8,
        4567.0,
        (
            ("precambrian",),
            ("pre$", "cambrian"),
            ("докембр",),
            ("өмнөкембри",),
            ("кембри", "өмнөх"),
        ),
        "#F74370",
    ),
    _Unit("Neoproterozoic", 538.8, 1000.0, (("neoproterozoic",), ("неопротерозой",)), "#FEB342"),
    _Unit(
        "Mesoproterozoic", 1000.0, 1600.0, (("mesoproterozoic",), ("мезопротерозой",)), "#FDB462"
    ),
    _Unit(
        "Paleoproterozoic",
        1600.0,
        2500.0,
        (("paleoproterozoic",), ("palaeoproterozoic",), ("палеопротерозой",)),
        "#F74370",
    ),
    _Unit("Proterozoic", 538.8, 2500.0, (("proterozoic",), ("протерозой",)), "#F73563"),
    _Unit("Archean", 2500.0, 4031.0, (("archean",), ("archaean",), ("архей",)), "#F0047F"),
    _Unit("Cenozoic", 0.0, 66.0, (("cenozoic",), ("cainozoic",), ("кайнозой",)), "#F2F91D"),
    _Unit("Mesozoic", 66.0, 251.902, (("mesozoic",), ("мезозой",)), "#67C5CA"),
    _Unit("Paleozoic", 251.902, 538.8, (("paleozoic",), ("palaeozoic",), ("палеозой",)), "#99C08D"),
)

_QUALIFIERS = {"early": _EARLY, "middle": _MIDDLE, "late": _LATE}
#: Words joining a list of qualifiers: "Early and Middle Jurassic", "Доод ба дунд девон".
_CONNECTORS = frozenset({"and", "to", "or", "ба", "болон", "буюу", "и", "или"})


@dataclass(frozen=True)
class _Pattern:
    stems: tuple[str, ...]
    name: str
    younger_ma: float
    older_ma: float
    colour: str | None


def _cyrillic(text: str) -> bool:
    return any("CYRILLIC" in unicodedata.name(ch, "") for ch in text)


def _patterns() -> tuple[_Pattern, ...]:
    patterns: list[_Pattern] = []
    for unit in _UNITS:
        for stems in unit.names:
            patterns.append(_Pattern(stems, unit.name, unit.younger_ma, unit.older_ma, unit.colour))
        for qualifier, name, younger, older, colour in unit.parts:
            for stems in unit.names:
                for word in _QUALIFIERS[qualifier]:
                    patterns.append(
                        _Pattern((word, *stems), name, younger, older, colour or unit.colour)
                    )
                # Russian fuses the qualifier to a one-word period name: "среднедевонский".
                if len(stems) == 1 and _cyrillic(stems[0]):
                    for prefix in _FUSED[qualifier]:
                        patterns.append(
                            _Pattern(
                                (prefix + stems[0],), name, younger, older, colour or unit.colour
                            )
                        )
    # Longest phrase first, then the longer (more specific) stem, so "early permian" beats
    # "permian" and "докембр" beats a bare "кембри" that could never match it anyway.
    return tuple(sorted(patterns, key=lambda p: (-len(p.stems), -sum(map(len, p.stems)))))


_PATTERN_TABLE = _patterns()
_WORD = re.compile(r"[^\W\d_]+")


def _stem_matches(word: str, stem: str) -> bool:
    """A stem matches a word it starts; a stem ending in ``$`` must be the whole word."""

    return word == stem[:-1] if stem.endswith("$") else word.startswith(stem)


def _qualifier(word: str) -> str | None:
    for qualifier, stems in _QUALIFIERS.items():
        if any(word.startswith(stem) for stem in stems):
            return qualifier
    return None


def _qualified_run(words: list[str], position: int) -> tuple[list[_Pattern], int] | None:
    """``Early and Middle Jurassic``: one term per qualifier in a run, all on the same period.

    Returns the terms and the position after the period word, or None when the qualifiers are
    not followed by a period that has those subdivisions.
    """

    qualifiers: list[str] = []
    cursor = position
    while cursor < len(words):
        qualifier = _qualifier(words[cursor])
        if qualifier is not None:
            qualifiers.append(qualifier)
            cursor += 1
        elif qualifiers and words[cursor] in _CONNECTORS:
            cursor += 1
        else:
            break
    if len(qualifiers) < 2 or cursor >= len(words):
        return None
    for unit in _UNITS:
        if not unit.parts or not any(
            len(stems) == 1 and _stem_matches(words[cursor], stems[0]) for stems in unit.names
        ):
            continue
        parts = {part[0]: part for part in unit.parts}
        if not all(qualifier in parts for qualifier in qualifiers):
            return None
        found = [
            _Pattern((), parts[q][1], parts[q][2], parts[q][3], parts[q][4] or unit.colour)
            for q in qualifiers
        ]
        return found, cursor + 1
    return None


@dataclass(frozen=True)
class AgeReading:
    """What an age text says, as an interval, and which terms in it said so."""

    source: str
    terms: tuple[str, ...]
    younger_ma: float
    older_ma: float
    colour: str | None

    @property
    def term(self) -> str:
        # ASCII separator: the term is printed on PDF sheets whose base font is Latin-1.
        return " - ".join(self.terms)

    @property
    def interval_ma(self) -> tuple[float, float]:
        return (self.younger_ma, self.older_ma)


def _words(text: str) -> list[str]:
    return _WORD.findall(unicodedata.normalize("NFKC", str(text or "")).casefold())


def read_age(text) -> AgeReading | None:
    """The interval an age text names, or None when it names no recognised term.

    Words are matched left to right; at each position the longest phrase whose stems start the
    next words wins and its words are consumed, so "Upper Jurassic - Lower Cretaceous" reads as
    two terms and the result spans both. A text naming nothing recognisable is unknown, never a
    guessed age.
    """

    words = _words(text)
    found: list[_Pattern] = []
    position = 0
    while position < len(words):
        run = _qualified_run(words, position)
        if run is not None:
            found.extend(run[0])
            position = run[1]
            continue
        for pattern in _PATTERN_TABLE:
            span = len(pattern.stems)
            if position + span <= len(words) and all(
                _stem_matches(words[position + offset], stem)
                for offset, stem in enumerate(pattern.stems)
            ):
                found.append(pattern)
                position += span
                break
        else:
            position += 1
    if not found:
        return None
    terms = tuple(dict.fromkeys(pattern.name for pattern in found))
    youngest = min(found, key=lambda pattern: pattern.younger_ma)
    return AgeReading(
        source=str(text),
        terms=terms,
        younger_ma=min(pattern.younger_ma for pattern in found),
        older_ma=max(pattern.older_ma for pattern in found),
        colour=youngest.colour,
    )


def intervals_overlap(
    first: tuple[float, float] | None, second: tuple[float, float] | None
) -> bool:
    """True when two intervals share time, or either is unknown: their order is then open."""

    if first is None or second is None:
        return True
    return first[0] < second[1] and second[0] < first[1]


@dataclass(frozen=True)
class NumericAgeReading:
    """An explicit numerical age; stated uncertainty does not define hard age bounds."""

    source: str
    central_ma: float
    interval_ma: tuple[float, float] | None
    uncertainty_ma: float | None = None
    uncertainty_basis: str = ""

    @property
    def term(self) -> str:
        if self.uncertainty_ma is not None:
            return f"{self.central_ma:g} +/- {self.uncertainty_ma:g} Ma ({self.uncertainty_basis})"
        if self.interval_ma and self.interval_ma[0] != self.interval_ma[1]:
            return f"{self.interval_ma[0]:g}-{self.interval_ma[1]:g} Ma (stated range)"
        return f"{self.central_ma:g} Ma (stated)"


def read_numeric_age(text) -> NumericAgeReading | None:
    """Read one complete Ma expression, refusing partial matches and undefined units."""

    import math

    source = str(text or "").strip()
    normal = unicodedata.normalize("NFKC", source).casefold().replace("–", "-").replace("—", "-")
    number = r"(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?"
    uncertainty = re.fullmatch(
        rf"({number})\s*(ma)?\s*(?:±|\+\s*/\s*-)\s*({number})\s*(ma)?\s*(?:\(([^()]*)\))?",
        normal,
    )
    if uncertainty:
        central, unit, error, error_unit, convention = uncertainty.groups()
        if not (unit or error_unit) or not all(math.isfinite(float(v)) for v in (central, error)):
            return None
        return NumericAgeReading(
            source,
            float(central),
            None,
            float(error),
            convention.strip()
            if convention
            else "stated uncertainty; coverage convention unspecified",
        )
    interval = re.fullmatch(rf"({number})\s*(?:ma)?\s*(?:-|to)\s*({number})\s*ma", normal)
    if interval:
        limits = sorted(float(v) for v in interval.groups())
        if not all(math.isfinite(v) for v in limits):
            return None
        return NumericAgeReading(source, 0.5 * sum(limits), (limits[0], limits[1]))
    point = re.fullmatch(rf"({number})\s*ma", normal)
    if point and math.isfinite(float(point.group(1))):
        age = float(point.group(1))
        return NumericAgeReading(source, age, (age, age))
    return None
