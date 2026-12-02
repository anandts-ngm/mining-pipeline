"""The catalogue of hydrothermal alteration types, and the logged codes each type allows.

The catalogue (``config/methodology/alteration_types.json``) describes every alteration type a
cell may be classed as, once for every licence: ten types and ``unaltered``, each with its
diagnostic minerals, chemistry and signatures. For each kind of evidence it gives, per member and
type, a likelihood row over the member's levels beside its basis, the way the deposit catalogue
(``deposit_models.json``) does for deposit models; a row may be conditioned on the host class
where the host itself shows the evidence (marble shows carbonate whether altered or not). It also
holds the prior rule, P(type | host class, intrusion band), and the vocabularies that turn what a
geologist logged into the types it allows.

A logged code that cannot tell two types apart allows both: alunite recognised by eye allows
advanced argillic or argillic, sericite allows phyllic or greisen. A label with several codes
allows the union of their types, and is scored by the sum of their probabilities. A code that
names no type (``Other``, a crushed zone) is listed with the reason it allows none, so a code the
table lacks is refused rather than silently read as nothing.

Nothing here maps a licence: the mapping operation is later work. This module only reads and
checks the catalogue, and gives the rows, the prior and the labels a reader will need.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import Contract
from mining_pipeline.core.interpretation.deposit_models import LEVELS as DEPOSIT_LEVELS
from mining_pipeline.core.interpretation.deposit_models import Cut

__all__ = [
    "CATALOGUE",
    "HOST_CLASSES",
    "INTRUSION_BANDS",
    "MEMBER_LEVELS",
    "SATELLITE_LEVELS",
    "SCHEMA",
    "AlterationCatalogue",
    "Label",
    "as_rows",
    "load_catalogue",
    "logged_likelihood",
]

SCHEMA = "mining-pipeline.alteration-types.v1"
#: The methodology resource holding the catalogue.
CATALOGUE = "alteration_types.json"
#: The host classes and intrusion bands of the deposit catalogue, which the governing map gives a
#: cell: the prior is read on them, and a row may be conditioned on the host.
HOST_CLASSES = DEPOSIT_LEVELS["host_rock"]
INTRUSION_BANDS = DEPOSIT_LEVELS["intrusion_proximity"]
#: Every satellite member (one per group of the mineral-systems library) takes these levels.
SATELLITE_LEVELS = ("anomalous", "not_anomalous")
#: The members of the scored families other than the satellite, and the levels each takes. The
#: readers that will observe these levels are written against this table, so a catalogue must
#: declare exactly these.
MEMBER_LEVELS: dict[str, dict[str, tuple[str, ...]]] = {
    "laboratory_majors": {
        "molar_ratios": ("feldspar", "k_rich", "white_mica", "alkali_depleted"),
        "ishikawa_ai": ("low", "least_altered", "high"),
        "ccpi": ("low", "least_altered", "high"),
        "sr_loss": ("depleted", "retained"),
        "k_rb": ("low", "normal"),
        "ca_mn_added": ("added", "not_added"),
        "immobile_dilution": ("diluted", "not_diluted"),
    },
    "magnetics": {"within_unit": ("low", "normal", "high")},
    "ip": {
        "chargeability": ("chargeable", "not_chargeable"),
        "resistivity": ("conductive", "neutral", "resistive"),
    },
}
_PERCENTILES = frozenset({"low_below_percentile", "high_from_percentile"})
_TOLERANCE = 1e-6
_ID = re.compile(r"^[a-z][a-z0-9_]*$")


def _weight(cut: Cut, name: str, *, upper_open: bool = False) -> Cut:
    if not 0.0 < cut.value <= 1.0 or (upper_open and cut.value >= 1.0):
        bound = "(0, 1)" if upper_open else "(0, 1]"
        raise ValueError(f"{name} is a weight and must lie in {bound}")
    return cut


class TypeEntry(Contract):
    """One class a cell may take: what it is made of and how it shows."""

    label: str = Field(min_length=1)
    minerals: tuple[str, ...] = Field(min_length=1)
    chemistry: str = Field(min_length=1)
    signatures: dict[str, str] = Field(min_length=1)
    zoning: str = Field(min_length=1)
    references: tuple[str, ...] = Field(min_length=1)


class Subsumed(Contract):
    """A type the literature names that is not mapped as a class of its own: the classes it is
    read as (none, for one that is not hydrothermal alteration) and why."""

    read_as: tuple[str, ...] = ()
    basis: str = Field(min_length=1)


class TypeRow(Contract):
    """The probability of each level of one member under each of ``types``, and why. Types that
    share a row share its basis; every class is covered by exactly one row of a member."""

    types: tuple[str, ...] = Field(min_length=1)
    likelihood: dict[str, float]
    basis: str = Field(min_length=1)

    @field_validator("likelihood")
    @classmethod
    def _proper(cls, value: dict[str, float]) -> dict[str, float]:
        for level, probability in value.items():
            if not math.isfinite(probability) or not 0.0 <= probability <= 1.0:
                raise ValueError(f"P({level}) must lie between 0 and 1")
        if abs(sum(value.values()) - 1.0) > _TOLERANCE:
            raise ValueError(f"the row sums to {sum(value.values()):g} over its levels, not 1")
        return value


class Member(Contract):
    """One member of a family: its levels, how a measurement becomes one, its cut values, the
    elements a chemical member needs, and its rows (``given_host``: the rows under a host class
    that shows the evidence itself)."""

    definition: str = Field(min_length=1)
    levels: tuple[str, ...] = ()
    elements: tuple[str, ...] = ()
    cuts: dict[str, Cut] = Field(default_factory=dict)
    rows: tuple[TypeRow, ...] = Field(min_length=1)
    given_host: dict[str, tuple[TypeRow, ...]] = Field(default_factory=dict)


class Family(Contract):
    """A kind of evidence scored by rows. Its members share one weight (``family_weight``), as the
    deposit catalogue's families do, and its likelihood is raised to a reliability fitted on the
    labels and shrunk towards ``reliability_prior``. ``medium_reliability`` weighs a sample by
    its medium (rock or soil) where the family reads samples."""

    definition: str = Field(min_length=1)
    support: str = Field(min_length=1)
    family_weight: Cut
    reliability_prior: Cut
    levels: tuple[str, ...] = ()
    medium_reliability: dict[str, Cut] = Field(default_factory=dict)
    members: dict[str, Member] = Field(min_length=1)

    @model_validator(mode="after")
    def _weights(self):
        _weight(self.family_weight, "family_weight")
        _weight(self.reliability_prior, "reliability_prior")
        for medium, cut in self.medium_reliability.items():
            _weight(cut, f"medium_reliability.{medium}")
        return self


class BorrowedFamily(Contract):
    """A family scored by another family's rows (``reads_rows_of``) for the ``members`` it can
    observe: pXRF reads the laboratory's rows for the indices its gated elements give."""

    definition: str = Field(min_length=1)
    support: str = Field(min_length=1)
    reads_rows_of: str = Field(min_length=1)
    members: tuple[str, ...] = Field(min_length=1)
    family_weight: Cut
    reliability_prior: Cut

    @model_validator(mode="after")
    def _weights(self):
        _weight(self.family_weight, "family_weight")
        _weight(self.reliability_prior, "reliability_prior")
        return self


class LoggedFamily(Contract):
    """The logged alteration: its likelihood is the observer-error rule (``rule``), with each
    vocabulary's own reliability, not rows."""

    definition: str = Field(min_length=1)
    rule: str = Field(min_length=1)
    support: str = Field(min_length=1)
    family_weight: Cut

    @model_validator(mode="after")
    def _weights(self):
        _weight(self.family_weight, "family_weight")
        return self


class Evidence(Contract):
    logged: LoggedFamily
    satellite: Family
    laboratory_majors: Family
    pxrf: BorrowedFamily
    magnetics: Family
    ip: Family

    def scored(self) -> dict[str, Family]:
        return {
            "satellite": self.satellite,
            "laboratory_majors": self.laboratory_majors,
            "magnetics": self.magnetics,
            "ip": self.ip,
        }


class TypePrior(Contract):
    """An altered type's share of a band's altered ground: its ``base`` share, times a factor for
    the cell's host class and one for its intrusion band, each between 0 and 1."""

    base: float = Field(ge=0.0, le=1.0)
    host: dict[str, float]
    band: dict[str, float]
    basis: str = Field(min_length=1)

    @model_validator(mode="after")
    def _factors(self):
        if set(self.host) != set(HOST_CLASSES):
            raise ValueError(f"give a host factor for each of {HOST_CLASSES}, and no other")
        if set(self.band) != set(INTRUSION_BANDS):
            raise ValueError(f"give a band factor for each of {INTRUSION_BANDS}, and no other")
        for name, value in (*self.host.items(), *self.band.items()):
            if not math.isfinite(value) or not 0.0 <= value <= 1.0:
                raise ValueError(f"the factor for {name} must lie between 0 and 1")
        if not any(self.host.values()) or not any(self.band.values()):
            raise ValueError("a type needs at least one host and one band where it can occur")
        return self


class Priors(Contract):
    """The prior rule: how much of a band's ground is altered (``altered_share``, with an
    ``unknown`` share where no map gives the band), how it divides among the altered types, the
    uniform share mixed in, and the least share unaltered takes."""

    rule: str = Field(min_length=1)
    unaltered: str = Field(min_length=1)
    unaltered_minimum: Cut
    generic_share: Cut
    altered_share: dict[str, Cut]
    types: dict[str, TypePrior]
    base_basis: str = Field(min_length=1)

    @model_validator(mode="after")
    def _shares(self):
        if set(self.altered_share) != {*INTRUSION_BANDS, "unknown"}:
            raise ValueError(f"give the altered share of each of {INTRUSION_BANDS} and 'unknown'")
        for band, cut in self.altered_share.items():
            if not 0.0 <= cut.value < 1.0:
                raise ValueError(f"the altered share of {band} must lie in [0, 1)")
        if not 0.0 <= self.generic_share.value < 1.0:
            raise ValueError("the generic share is a weight and must lie in [0, 1)")
        if not 0.0 < self.unaltered_minimum.value < 1.0:
            raise ValueError("the unaltered minimum is a prior and must lie in (0, 1)")
        total = sum(item.base for item in self.types.values())
        if abs(total - 1.0) > _TOLERANCE:
            raise ValueError(f"the altered types' base shares sum to {total:g}, not 1")
        return self


class Code(Contract):
    """What one logged code allows (``allows``, with its basis), or why it allows nothing
    (``unmapped``)."""

    allows: tuple[str, ...] = ()
    unmapped: str | None = None
    basis: str = ""

    @model_validator(mode="after")
    def _one(self):
        if bool(self.allows) == (self.unmapped is not None):
            raise ValueError("a code either allows types or says why it allows none")
        if self.allows and not self.basis.strip():
            raise ValueError("a code that allows types needs its basis")
        if self.unmapped is not None and not self.unmapped.strip():
            raise ValueError("a code that allows no type needs the reason")
        return self


class Word(Code):
    """A word read in free text: found where one of its stems (``match``) begins a word, or where
    the whole entry is one of ``whole``. A ``generic`` word (altered, type unnamed) counts only
    where no specific word is found."""

    match: tuple[str, ...] = ()
    whole: tuple[str, ...] = ()
    generic: bool = False

    @model_validator(mode="after")
    def _found(self):
        if not self.match and not self.whole:
            raise ValueError("a word needs the stems it is found by (match) or whole entries")
        for text in (*self.match, *self.whole):
            if not text.strip() or text != text.casefold():
                raise ValueError(f"the stem {text!r} must be non-empty and in lower case")
        if self.generic and not self.allows:
            raise ValueError("a generic word allows types")
        return self


class Vocabulary(Contract):
    """The codes (or the words) of one logging scheme, each with what it allows, and how often
    such a log is right (``reliability``). ``unlisted`` says why a code the table does not list
    is no label (a rock code naming a rock); without it such a code is refused."""

    label: str = Field(min_length=1)
    used_by: str = Field(min_length=1)
    kind: Literal["codes", "words"]
    reliability: Cut
    unlisted: str | None = None
    codes: dict[str, Code] = Field(default_factory=dict)
    words: dict[str, Word] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _entries(self):
        _weight(self.reliability, "reliability", upper_open=True)
        if self.kind == "codes" and (not self.codes or self.words):
            raise ValueError("a code vocabulary lists codes and no words")
        if self.kind == "words" and (not self.words or self.codes or self.unlisted):
            raise ValueError("a word vocabulary lists words, and no codes or unlisted rule")
        if self.unlisted is not None and not self.unlisted.strip():
            raise ValueError("say why an unlisted code is no label")
        return self


@dataclass(frozen=True)
class Label:
    """What a log allows: the classes (``allowed``, empty where nothing maps), the codes or words
    that allowed them (``read``), those recognised that allow none (``unmapped``), and the rock
    codes a vocabulary leaves unlisted (``unlisted``)."""

    allowed: frozenset[str]
    read: tuple[str, ...] = ()
    unmapped: tuple[str, ...] = ()
    unlisted: tuple[str, ...] = ()


class AlterationCatalogue(Contract):
    """The catalogue, as read and checked."""

    schema_id: Literal["mining-pipeline.alteration-types.v1"] = Field(alias="schema")
    version: str = Field(min_length=1)
    status: str = Field(min_length=1)
    basis: str = Field(min_length=1)
    mineral_systems: str = Field(min_length=1)
    references: tuple[str, ...] = Field(min_length=1)
    types: dict[str, TypeEntry] = Field(min_length=2)
    subsumed: dict[str, Subsumed] = Field(default_factory=dict)
    evidence: Evidence
    priors: Priors
    vocabularies: dict[str, Vocabulary] = Field(min_length=1)

    @model_validator(mode="after")
    def _complete(self):
        classes = tuple(self.types)
        for key in classes:
            if not _ID.match(key):
                raise ValueError(f"type id {key!r} is not a lower-case identifier")
        if self.priors.unaltered not in self.types:
            raise ValueError(f"the unaltered class {self.priors.unaltered!r} is not a type")
        altered = {key for key in classes if key != self.priors.unaltered}
        if set(self.priors.types) != altered:
            raise ValueError(f"give the prior of each altered type {sorted(altered)}, and no other")
        for key, item in self.subsumed.items():
            _known(item.read_as, classes, f"subsumed.{key}")
        self._check_families(classes)
        for key, vocabulary in self.vocabularies.items():
            for code, entry in (*vocabulary.codes.items(), *vocabulary.words.items()):
                _known(entry.allows, classes, f"vocabulary {key}, {code}")
        for host in (None, *HOST_CLASSES):
            for band in (None, *INTRUSION_BANDS):
                share = self.prior(host, band)[self.priors.unaltered]
                if share < self.priors.unaltered_minimum.value - _TOLERANCE:
                    raise ValueError(
                        f"unaltered takes {share:.3f} of the prior on {host} ground {band}, "
                        f"below its minimum {self.priors.unaltered_minimum.value:g}: "
                        f"{self.priors.unaltered_minimum.basis}"
                    )
        return self

    def _check_families(self, classes: tuple[str, ...]) -> None:
        for name, family in self.evidence.scored().items():
            if name == "satellite":
                if family.levels != SATELLITE_LEVELS:
                    raise ValueError(f"satellite members take the levels {SATELLITE_LEVELS}")
                expected = dict.fromkeys(family.members, SATELLITE_LEVELS)
            else:
                expected = MEMBER_LEVELS[name]
                if set(family.members) != set(expected):
                    raise ValueError(
                        f"{name} declares the members {sorted(expected)}, and no other"
                    )
            for key, member in family.members.items():
                where = f"{name}.{key}"
                if member.levels and member.levels != expected[key]:
                    raise ValueError(f"{where} takes the levels {expected[key]}")
                _covers(member.rows, classes, expected[key], where)
                for host, rows in member.given_host.items():
                    if host not in HOST_CLASSES:
                        raise ValueError(f"{where} is conditioned on {host!r}, not a host class")
                    _covers(rows, classes, expected[key], f"{where} given {host}")
                for cut_name, cut in member.cuts.items():
                    if cut_name in _PERCENTILES and not 0.0 < cut.value < 100.0:
                        raise ValueError(f"{where}.{cut_name} is a percentile in (0, 100)")
        borrowed = self.evidence.pxrf
        lender = self.evidence.scored().get(borrowed.reads_rows_of)
        if lender is None or borrowed.reads_rows_of == "satellite":
            raise ValueError(f"pxrf reads the rows of {borrowed.reads_rows_of!r}, not a family")
        unknown = sorted(set(borrowed.members) - set(lender.members))
        if unknown:
            raise ValueError(f"pxrf reads members {unknown} its lender does not declare")

    @property
    def classes(self) -> tuple[str, ...]:
        """Every class a cell may take, in the catalogue's order."""

        return tuple(self.types)

    @property
    def altered(self) -> tuple[str, ...]:
        return tuple(key for key in self.types if key != self.priors.unaltered)

    def prior(self, host: str | None = None, band: str | None = None) -> dict[str, float]:
        """P(class | host class, intrusion band) by the catalogue's prior rule. A host or band
        that is not known (``None``) leaves its factor out, so the prior is not conditioned on
        it."""

        if host is not None and host not in HOST_CLASSES:
            raise ValueError(f"{host!r} is not a host class {HOST_CLASSES}")
        if band is not None and band not in INTRUSION_BANDS:
            raise ValueError(f"{band!r} is not an intrusion band {INTRUSION_BANDS}")
        rule = self.priors
        weights = {
            key: item.base
            * (item.host[host] if host is not None else 1.0)
            * (item.band[band] if band is not None else 1.0)
            for key, item in rule.types.items()
        }
        total = sum(weights.values())
        if total <= 0.0:
            raise ValueError(f"no altered type can occur on {host} ground {band}")
        altered = rule.altered_share[band if band is not None else "unknown"].value
        mixed, uniform = rule.generic_share.value, 1.0 / len(self.types)
        found = {
            key: (1.0 - mixed) * altered * weights[key] / total + mixed * uniform
            for key in self.altered
        }
        found[rule.unaltered] = (1.0 - mixed) * (1.0 - altered) + mixed * uniform
        return {key: found[key] for key in self.types}

    def likelihood(
        self, family: str, member: str, level: str, *, host: str | None = None
    ) -> dict[str, float]:
        """P(level | class) of one member's level for every class, read from the rows given the
        cell's host class where the member is conditioned on it. pXRF reads its lender's rows."""

        scored = self.evidence.scored()
        if family == "pxrf":
            if member not in self.evidence.pxrf.members:
                raise ValueError(f"pxrf observes no member {member!r}")
            family = self.evidence.pxrf.reads_rows_of
        if family not in scored or member not in scored[family].members:
            raise ValueError(f"the catalogue scores no {family}.{member}")
        item = scored[family].members[member]
        rows = item.given_host.get(host, item.rows) if host is not None else item.rows
        found = {kind: row.likelihood for row in rows for kind in row.types}
        if level not in next(iter(found.values())):
            raise ValueError(f"{family}.{member} has no level {level!r}")
        return {key: float(found[key][level]) for key in self.types}

    def label_codes(self, vocabulary: str, codes: Iterable[str]) -> Label:
        """The classes a log's codes allow together: the union of each code's. A code the
        vocabulary lacks is refused, unless the vocabulary says why unlisted codes are no
        label (rock codes), in which case it is kept in ``unlisted``."""

        table = self._vocabulary(vocabulary, "codes")
        allowed: set[str] = set()
        read: list[str] = []
        unmapped: list[str] = []
        unlisted: list[str] = []
        for raw in codes:
            code = str(raw).strip()
            entry = table.codes.get(code)
            if entry is None:
                if table.unlisted is None:
                    raise ValueError(
                        f"vocabulary {vocabulary} has no code {code!r}: list it with the types it "
                        "allows, or with the reason it allows none"
                    )
                unlisted.append(code)
            elif entry.allows:
                allowed.update(entry.allows)
                read.append(code)
            else:
                unmapped.append(code)
        return Label(frozenset(allowed), tuple(read), tuple(unmapped), tuple(unlisted))

    def label_words(self, vocabulary: str, text: str) -> Label:
        """The classes a free-text entry allows: the union of the specific words found in it, or,
        where none is, of the generic ones (altered, type unnamed). Words recognised that name no
        type are kept in ``unmapped``."""

        table = self._vocabulary(vocabulary, "words")
        normal = " ".join(str(text).casefold().split())
        bare = normal.strip(" .,;:!?")
        specific: list[str] = []
        generic: list[str] = []
        unmapped: list[str] = []
        for key, word in table.words.items():
            found = bare in word.whole or any(_begins_word(normal, stem) for stem in word.match)
            if not found:
                continue
            if word.unmapped is not None:
                unmapped.append(key)
            elif word.generic:
                generic.append(key)
            else:
                specific.append(key)
        chosen = specific or generic
        allowed = {kind for key in chosen for kind in table.words[key].allows}
        return Label(frozenset(allowed), tuple(chosen), tuple(unmapped))

    def reliability(self, vocabulary: str) -> float:
        return float(self._vocabulary(vocabulary, None).reliability.value)

    def _vocabulary(self, name: str, kind: str | None) -> Vocabulary:
        table = self.vocabularies.get(name)
        if table is None:
            raise ValueError(f"the catalogue has no vocabulary {name!r}")
        if kind is not None and table.kind != kind:
            raise ValueError(f"vocabulary {name} lists {table.kind}, not {kind}")
        return table


def _known(types: Iterable[str], classes: tuple[str, ...], where: str) -> None:
    unknown = sorted(set(types) - set(classes))
    if unknown:
        raise ValueError(f"{where} names types the catalogue lacks: {unknown}")


def _covers(
    rows: tuple[TypeRow, ...], classes: tuple[str, ...], levels: tuple[str, ...], where: str
) -> None:
    covered = [kind for row in rows for kind in row.types]
    _known(covered, classes, where)
    repeated = sorted({kind for kind in covered if covered.count(kind) > 1})
    missing = sorted(set(classes) - set(covered))
    if repeated or missing:
        raise ValueError(
            f"{where} must give each class one row: repeated {repeated}, missing {missing}"
        )
    for row in rows:
        if set(row.likelihood) != set(levels):
            raise ValueError(f"{where} rows give the levels {levels}")


def _begins_word(text: str, stem: str) -> bool:
    """Whether ``stem`` begins a word of ``text``: Mongolian words take suffixes (лимонитжсон,
    limonitised), so a stem matches their start, but not the middle of another word
    (халькопирит does not hold the word пирит)."""

    return re.search(r"(?<!\w)" + re.escape(stem), text) is not None


def logged_likelihood(
    classes: Iterable[str], allowed: Iterable[str], reliability: float
) -> dict[str, float]:
    """P(a label allowing ``allowed`` | class) for every class, under a symmetric observer-error
    model with one accuracy (Dawid and Skene 1979): the logger perceives the true class with
    probability ``reliability``, else any other class alike, and writes a code allowing the
    class perceived."""

    keys = tuple(classes)
    allowed_set = set(allowed) & set(keys)
    if not 0.0 < reliability < 1.0:
        raise ValueError("a reliability lies in (0, 1)")
    if not allowed_set:
        raise ValueError("a label allowing no class says nothing; leave it out")
    other = (1.0 - reliability) / (len(keys) - 1)
    held = len(allowed_set)
    return {
        key: reliability + (held - 1) * other if key in allowed_set else held * other
        for key in keys
    }


def _read(path: Path) -> Any:
    from mining_pipeline.strict_json import load_json

    return load_json(Path(path))


def load_catalogue(path: Path | None = None) -> AlterationCatalogue:
    """The catalogue at ``path`` (the packaged methodology resource by default), checked against
    the mineral-systems library it names: its satellite members are exactly the library's
    groups."""

    from mining_pipeline.core.methodology import methodology_resource_path
    from mining_pipeline.core.remote_sensing.mineral_systems import load_library

    path = Path(path).resolve() if path is not None else methodology_resource_path(CATALOGUE)
    catalogue = AlterationCatalogue.model_validate(_read(path))
    library = load_library((path.parent / catalogue.mineral_systems).resolve())
    declared, groups = set(catalogue.evidence.satellite.members), set(library.groups)
    if declared != groups:
        raise ValueError(
            "the satellite members must be the mineral-systems library's groups: "
            f"missing {sorted(groups - declared)}, unknown {sorted(declared - groups)}"
        )
    return catalogue


def as_rows(catalogue: AlterationCatalogue) -> Mapping[str, Mapping[str, Any]]:
    """Every scored row, by ``family.member`` (``family.member|host`` for a conditioned one), as
    class to its levels' probabilities: the table a review sheet lists."""

    found: dict[str, dict[str, Any]] = {}
    for name, family in catalogue.evidence.scored().items():
        for key, member in family.members.items():
            tables = {f"{name}.{key}": member.rows}
            tables.update(
                {f"{name}.{key}|{host}": rows for host, rows in member.given_host.items()}
            )
            for label, rows in tables.items():
                found[label] = {
                    kind: {"likelihood": dict(row.likelihood), "basis": row.basis}
                    for row in rows
                    for kind in row.types
                }
    return found
