"""The keys runs wrote under an earlier name, and the one translation every reader applies.

A sealed run is never rewritten, so a key renamed after a run was written stays under its old
name in that run's tables, layers, records and 3-D view. Every reader of a run's outputs takes
them through :func:`read_table` or :func:`current_columns` (a table or a layer) and
:func:`read_record` or :func:`current_keys` (a JSON record or a scene), which give each old key
its current name, so that a reader is written against the current names alone and keeps no list
of its own. A frozen record that names a renamed quantity in its values (a validation
benchmark's series) is read through :func:`current_text`.

- The weighted support ratio against barren ground (the audit of checkpoint 13cc647d, HYP-01;
  the owner's decision of 15 December 2026) was written as a Bayes factor (``bayes_factor`` and
  every key built on it) by every run before that day. The quantity is unchanged: each deposit
  model's likelihood of a target's evidence over barren ground's, every kind of evidence's
  drafted likelihood raised to its weight (``evidence_contract.support_ratios``). It is not a
  ratio of marginal likelihoods, and so not a Bayes factor.

The drill calculation's test of its target model against a null writes ``log_bayes_factor``
(``core.drilling.target_test``): a ratio of leave-one-out predictive likelihoods (Geisser and
Eddy's cross-validated, pseudo-Bayes factor), another quantity under its own name, which this
table leaves alone.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

__all__ = [
    "RENAMED",
    "RENAMED_WORDS",
    "current_columns",
    "current_keys",
    "current_name",
    "current_text",
    "read_record",
    "read_table",
]

#: Each old key, written by runs before its rename, and its current name.
RENAMED: Mapping[str, str] = MappingProxyType(
    {
        old: old.replace("bayes_factor", "support_ratio")
        for old in (
            "bayes_factor",
            "bayes_factors",
            "bayes_factor_vs_barren",
            "log_bayes_factor_vs_barren",
            "top_bayes_factor",
            "second_bayes_factor",
            "leading_bayes_factor",
            "leading_bayes_factor_p05",
            "leading_bayes_factor_p50",
            "leading_bayes_factor_p95",
            "drilled_leading_bayes_factor",
            "drilled_bayes_factor_vs_barren",
            "holes_bayes_factor_vs_barren",
            "hole_moving_most_bayes_factor",
            "hole_bayes_factor_vs_barren",
            "leading_log_bayes_factor_vs_null",
            "body_bayes_factor",
            "hole_top_bayes_factor",
            "hole_bayes_factors",
            "favoured_bayes_factor",
            "log_bayes_factor_vs_uniform",
            "log_bayes_factor_vs_null",
            "cumulative_log_bayes_factor_vs_uniform",
            "cumulative_log_bayes_factor_vs_null",
            "before_leading_bayes_factor",
            "after_leading_bayes_factor",
        )
    }
)

#: Each name of a renamed quantity a frozen record holds as a value, by the words it was written
#: in, and its current words: the validation scorecard's prediction kind and its series of the
#: area ratio (``engine.storage.run_scorecard``), which a benchmark frozen before the rename
#: names under the old words.
RENAMED_WORDS: Mapping[str, str] = MappingProxyType(
    {
        "log10_bayes_factor": "log10_support_ratio",
        "area log10 Bayes factor against barren ground": (
            "area log10 weighted support ratio against barren ground"
        ),
    }
)


def current_name(name: Any) -> Any:
    """``name`` under its current name; anything that is not an old key as it is."""

    return RENAMED.get(name, name) if isinstance(name, str) else name


def current_columns[Frame](frame: Frame) -> Frame:
    """``frame`` (a pandas or GeoPandas frame) with each old column under its current name.

    A frame holding a column under both names was not written by one run, and is refused rather
    than one of the two dropped."""

    columns = list(frame.columns)  # ty: ignore[unresolved-attribute]
    renamed = {name: RENAMED[name] for name in columns if name in RENAMED}
    if not renamed:
        return frame
    _refuse_both(renamed, columns)
    return frame.rename(columns=renamed)  # ty: ignore[unresolved-attribute]


def current_keys(value: Any) -> Any:
    """``value`` (a JSON value: a record, a list of them or a scene) with every key of every
    mapping in it under its current name, at any depth; the values themselves are unchanged.
    A value holding no old key is given back as it is, not copied, since a scene can hold
    millions of numbers."""

    if isinstance(value, Mapping):
        renamed = {name: RENAMED[name] for name in value if name in RENAMED}
        _refuse_both(renamed, value)
        items = {name: current_keys(item) for name, item in value.items()}
        if not renamed and all(items[name] is item for name, item in value.items()):
            return value
        return {current_name(name): item for name, item in items.items()}
    if isinstance(value, list | tuple):
        items = [current_keys(item) for item in value]
        if all(new is old for new, old in zip(items, value, strict=True)):
            return value
        return items
    return value


def current_text(value: Any) -> Any:
    """``value`` with each of :data:`RENAMED_WORDS` in it under its current words; anything that
    is not a text as it is."""

    if not isinstance(value, str):
        return value
    for old, new in RENAMED_WORDS.items():
        value = value.replace(old, new)
    return value


def read_table(path, **options):
    """The CSV table at ``path`` (``pandas.read_csv`` with ``options``), its columns under their
    current names (:func:`current_columns`)."""

    import pandas as pd

    return current_columns(pd.read_csv(path, **options))


def read_record(path) -> Any:
    """The JSON record at ``path``, its keys under their current names (:func:`current_keys`)."""

    import json
    from pathlib import Path

    return current_keys(json.loads(Path(path).read_text(encoding="utf-8")))


def _refuse_both(renamed: Mapping[str, str], names) -> None:
    both = sorted(old for old, new in renamed.items() if new in names)
    if both:
        raise ValueError(
            "a record holds both the old and the current name of "
            + ", ".join(f"{old} ({renamed[old]})" for old in both)
        )
