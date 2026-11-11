"""Published grade-tonnage models of the deposit types the hypotheses name, read and checked.

The reference (``config/methodology/grade_tonnage_models.json``) transcribes USGS grade-tonnage
models. For each deposit type it gives the number of well-explored deposits, the 10th, 50th and
90th percentiles of their tonnage and of each commodity's grade, how many deposits report each
grade, and, for the Bulletin 1693 models, the mean and standard deviation the plotted curves
were drawn from. Every number names the table or figure it was read from. Nothing here prices or
sizes a deposit; the pre-drilling economic calculation is to read these distributions.

Percentiles are stored in the ordinary sense, so p10 <= p50 <= p90. The USGS counts them from
the largest deposit, so what it prints as the 90th percentile is stored as p10. It also counts a
grade a deposit does not report as zero, so a by-product's lower percentiles are 0 or, where the
figure does not draw them, None.

Every distribution has a ceiling (``Ceiling``) that no draw may pass, because a draw beyond every
deposit a model was built from describes no deposit the model knows: the largest recorded
deposit (``maximum``, with the figure, table or file it was read from) where the source gives it,
else the declared percentile of the fitted distribution (the document's ``truncation`` rule,
with its basis).
"""

from __future__ import annotations

import itertools
import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = [
    "Ceiling",
    "Distribution",
    "GradeTonnageLibrary",
    "GradeTonnageModel",
    "grade_tonnage_from",
    "hypothesis_models",
    "load_grade_tonnage",
]

SCHEMA = "mining-pipeline.grade-tonnage-models.v2"
PERCENTILES = ("p10", "p50", "p90")
TONNAGE_UNITS = frozenset({"Mt"})
GRADE_UNITS = frozenset({"%", "g/t"})


@dataclass(frozen=True)
class Ceiling:
    """The largest value a draw may take: the largest recorded deposit (``maximum``, in the
    distribution's unit) or, where the source gives none, the ``percentile`` of the fitted
    distribution; ``source`` says which and where it comes from."""

    maximum: float | None
    percentile: float | None
    source: str


@dataclass(frozen=True)
class Distribution:
    """One tonnage or grade distribution: its percentiles, unit and where they come from, and
    the ceiling its draws are truncated at."""

    unit: str
    percentiles: dict[str, float | None]
    percentiles_source: str | None
    deposits_reporting: int
    statistics: dict[str, Any] | None
    ceiling: Ceiling


@dataclass(frozen=True)
class GradeTonnageModel:
    key: str
    label: str
    usgs_model: str
    citation: str
    source: str
    deposits: int
    tonnage: Distribution
    grades: dict[str, Distribution]

    def share_reporting(self, commodity: str) -> float:
        """The share of the model's deposits that report a grade of ``commodity``."""

        return self.grades[commodity].deposits_reporting / self.deposits


@dataclass(frozen=True)
class GradeTonnageLibrary:
    """The models, the deposit types with no published model and the cited sources."""

    models: dict[str, GradeTonnageModel]
    no_model: dict[str, dict[str, Any]]
    sources: dict[str, dict[str, Any]]
    document: dict[str, Any]
    path: Path | None = None


def _text(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{where} must be stated")
    return value


def _number(value: Any, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{where} must be a number")
    if not math.isfinite(float(value)):
        raise ValueError(f"{where} must be finite")
    return float(value)


def _count(value: Any, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{where} must be a positive count of deposits")
    return value


def _percentiles(item: Mapping[str, Any], where: str) -> dict[str, float | None]:
    values: dict[str, float | None] = {}
    for name in PERCENTILES:
        value = item.get(name)
        if value is not None:
            value = _number(value, f"{where} {name}")
            if value < 0:
                raise ValueError(f"{where} {name} must not be negative")
        values[name] = value
    present = [value for value in values.values() if value is not None]
    if any(low > high for low, high in itertools.pairwise(present)):
        raise ValueError(f"{where} percentiles must increase from p10 to p90")
    return values


def _statistics(item: Any, where: str) -> dict[str, Any] | None:
    if item is None:
        return None
    if not isinstance(item, Mapping):
        raise ValueError(f"{where} statistics must be a table")
    if item.get("scale") not in ("log10", "linear"):
        raise ValueError(f"{where} statistics scale must be log10 or linear")
    sd = item.get("sd")
    # Appendix B prints no standard deviation for a grade only one deposit reports.
    if sd is not None and _number(sd, f"{where} statistics sd") <= 0:
        raise ValueError(f"{where} statistics sd must be positive")
    return {
        "scale": item["scale"],
        "unit": _text(item.get("unit"), f"{where} statistics unit"),
        "mean": _number(item.get("mean"), f"{where} statistics mean"),
        "sd": None if sd is None else float(sd),
        "source": _text(item.get("source"), f"{where} statistics source"),
    }


def _ceiling(item: Any, where: str, percentiles: Mapping[str, float | None], rule: Ceiling):
    """The declared largest recorded deposit, else the document's truncation percentile."""

    if item is None:
        return rule
    if not isinstance(item, Mapping):
        raise ValueError(f"{where} maximum must be a table of value and source")
    value = _number(item.get("value"), f"{where} maximum value")
    # A small model's fitted curve can put its 90th percentile above its largest deposit (Climax
    # Mo's nine deposits: 890 Mt against Climax's 800), so only the median bounds the maximum.
    median = percentiles.get("p50")
    if value <= 0 or (median is not None and value < median):
        raise ValueError(f"{where} maximum must be positive and not below its printed median")
    return Ceiling(value, None, _text(item.get("source"), f"{where} maximum source"))


def _truncation(item: Any) -> Ceiling:
    if not isinstance(item, Mapping):
        raise ValueError(
            "declare the truncation rule (truncation: percentile and basis) for the "
            "distributions whose largest deposit the sources do not give"
        )
    percentile = _number(item.get("percentile"), "truncation percentile")
    if not 0.5 < percentile < 1.0:
        raise ValueError("the truncation percentile must lie above 0.5 and below 1")
    basis = _text(item.get("basis"), "truncation basis")
    return Ceiling(None, percentile, f"the fitted distribution's {percentile:g} quantile: {basis}")


def _distribution(
    item: Any, where: str, *, units: frozenset[str], deposits_reporting: int, rule: Ceiling
) -> Distribution:
    if not isinstance(item, Mapping):
        raise ValueError(f"{where} is not declared")
    unit = item.get("unit")
    if unit not in units:
        raise ValueError(f"{where} unit must be one of {sorted(units)}, not {unit!r}")
    percentiles = _percentiles(item, where)
    drawn = any(value is not None for value in percentiles.values())
    statistics = _statistics(item.get("statistics"), where)
    if not drawn and statistics is None:
        raise ValueError(f"{where} gives neither percentiles nor statistics")
    return Distribution(
        unit=str(unit),
        percentiles=percentiles,
        percentiles_source=_text(item.get("percentiles_source"), f"{where} percentiles_source")
        if drawn
        else None,
        deposits_reporting=deposits_reporting,
        statistics=statistics,
        ceiling=_ceiling(item.get("maximum"), where, percentiles, rule),
    )


def _model(key: str, item: Any, sources: Mapping[str, Any], rule: Ceiling) -> GradeTonnageModel:
    where = f"model {key}"
    if not isinstance(item, Mapping):
        raise ValueError(f"{where} must be a table")
    if item.get("source") not in sources:
        raise ValueError(f"{where} names no declared source")
    deposits = _count(item.get("deposits"), f"{where} deposits")
    _text(item.get("deposits_source"), f"{where} deposits_source")
    tonnage = _distribution(
        item.get("tonnage"),
        f"{where} tonnage",
        units=TONNAGE_UNITS,
        deposits_reporting=deposits,
        rule=rule,
    )
    values = [tonnage.percentiles[name] for name in PERCENTILES]
    if any(value is None or value <= 0 for value in values):
        raise ValueError(f"{where} tonnage must give p10, p50 and p90 above zero")
    grades = item.get("grades")
    if not isinstance(grades, Mapping) or not grades:
        raise ValueError(f"{where} declares no grades")
    distributions = {}
    for commodity, grade in grades.items():
        label = f"{where} grade {commodity}"
        if not isinstance(grade, Mapping):
            raise ValueError(f"{label} must be a table")
        reporting = _count(grade.get("deposits_reporting"), f"{label} deposits_reporting")
        if reporting > deposits:
            raise ValueError(f"{label} is reported by more deposits than the model holds")
        _text(grade.get("deposits_reporting_source"), f"{label} deposits_reporting_source")
        distributions[str(commodity)] = _distribution(
            grade, label, units=GRADE_UNITS, deposits_reporting=reporting, rule=rule
        )
    return GradeTonnageModel(
        key=key,
        label=_text(item.get("label"), f"{where} label"),
        usgs_model=_text(item.get("usgs_model"), f"{where} usgs_model"),
        citation=_text(item.get("citation"), f"{where} citation"),
        source=str(item["source"]),
        deposits=deposits,
        tonnage=tonnage,
        grades=distributions,
    )


def load_grade_tonnage(path: Path) -> GradeTonnageLibrary:
    """Read the grade-tonnage reference and refuse anything unsourced, unitless or disordered."""

    path = Path(path)
    return grade_tonnage_from(json.loads(path.read_text(encoding="utf-8")), path=path)


def grade_tonnage_from(
    document: Mapping[str, Any], *, path: Path | None = None
) -> GradeTonnageLibrary:
    if document.get("schema") != SCHEMA:
        raise ValueError(f"the grade-tonnage reference must declare schema {SCHEMA}")
    _text(document.get("status"), "status")
    sources = document.get("sources")
    if not isinstance(sources, Mapping) or not sources:
        raise ValueError("declare the sources the numbers are read from")
    for key, source in sources.items():
        if not isinstance(source, Mapping):
            raise ValueError(f"source {key} must be a table")
        _text(source.get("citation"), f"source {key} citation")
        _text(source.get("url"), f"source {key} url")
    rule = _truncation(document.get("truncation"))
    models = document.get("models")
    if not isinstance(models, Mapping) or not models:
        raise ValueError("declare at least one grade-tonnage model")
    no_model = document.get("no_model") or {}
    shared = {str(key) for key in models} & {str(key) for key in no_model}
    if shared:
        raise ValueError(f"{sorted(shared)} are declared both as models and as no_model")
    for key, item in no_model.items():
        _text(item.get("label"), f"no_model {key} label")
        _text(item.get("reason"), f"no_model {key} reason")
        unknown = [name for name in item.get("sources", []) if name not in sources]
        if unknown:
            raise ValueError(f"no_model {key} cites undeclared sources {unknown}")
    newer = document.get("newer_compilations_without_percentiles") or {}
    for item in newer.get("items", []):
        if item.get("source") not in sources:
            raise ValueError(f"newer compilation {item.get('source')!r} is not a declared source")
        unknown = [name for name in item.get("types", []) if name not in models]
        if unknown:
            raise ValueError(f"newer compilation {item['source']} names unknown models {unknown}")
    return GradeTonnageLibrary(
        models={str(key): _model(str(key), item, sources, rule) for key, item in models.items()},
        no_model={str(key): dict(item) for key, item in no_model.items()},
        sources={str(key): dict(item) for key, item in sources.items()},
        document=dict(document),
        path=path,
    )


def hypothesis_models(
    hypotheses: Mapping[str, Mapping[str, Any]], library: GradeTonnageLibrary
) -> dict[str, tuple[GradeTonnageModel, ...]]:
    """The grade-tonnage models each deposit hypothesis names, empty where it names none.

    Every hypothesis declares ``grade_tonnage`` with its basis and either the library models it
    maps to or the ``no_model`` entry that says why no published model applies.
    """

    found: dict[str, tuple[GradeTonnageModel, ...]] = {}
    for key, item in hypotheses.items():
        where = f"hypothesis {key}"
        block = item.get("grade_tonnage")
        if not isinstance(block, Mapping):
            raise ValueError(f"{where} maps to no grade-tonnage model")
        _text(block.get("basis"), f"{where} grade_tonnage basis")
        names = list(block.get("models") or [])
        reason = block.get("no_model")
        if bool(names) == (reason is not None):
            raise ValueError(f"{where} must name either grade-tonnage models or a no_model entry")
        if reason is not None and reason not in library.no_model:
            raise ValueError(f"{where} names no_model {reason!r}, which the library does not hold")
        unknown = [name for name in names if name not in library.models]
        if unknown:
            raise ValueError(f"{where} names models {unknown}, which the library does not hold")
        found[str(key)] = tuple(library.models[name] for name in names)
    return found
