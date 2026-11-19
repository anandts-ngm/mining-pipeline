"""What a drill package says of the calculation's target model tested against the null.

A drill calculation that held drilled holes out tests its target model against a null that
knows no target and writes ``07_holdout/Target_Model_Test.json`` (``core.drilling.target_test``).
The package opens its summary with the verdict, on top of the page where the holes falsify the
model, says on every programme hole's page whether the drilling supports the target it is aimed
at, files the verdict in the design table and in its facts, and names the deposit types the run
took up where the holes falsified the leading ones.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from mining_pipeline.core.drilling.target_test import FALSIFIED, UNTESTED, decision

__all__ = [
    "TEST_FILE",
    "design_lines",
    "facts",
    "falsified",
    "read_target_test",
    "summary_lines",
    "supported",
]

TEST_FILE = "Target_Model_Test.json"


def _decision(test: dict[str, Any]) -> dict[str, Any]:
    """What the run's decision outputs repeat: the verdict on the targets its designs are aimed
    at, the renewed types' where the deposit types were renewed."""

    return test.get("decision") or decision(test, file=TEST_FILE)


def falsified(test: dict[str, Any] | None) -> bool:
    """Whether the drilled holes falsify the targets the designs are aimed at."""

    return test is not None and _decision(test)["verdict"] == FALSIFIED


def supported(test: dict[str, Any]) -> bool | None:
    """Whether the drilling supports the targets: ``None`` where it neither supports nor
    falsifies them (``target_test.decision``)."""

    return _decision(test)["targets_supported"]


def read_target_test(folder: Path) -> dict[str, Any] | None:
    """The test in a run's ``07_holdout`` folder, or ``None`` where the run wrote none."""

    path = Path(folder) / TEST_FILE
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def summary_lines(test: dict[str, Any] | None, wrap: Callable[[str], list[str]]) -> list[str]:
    """The summary's account of the test, with its heading; nothing where there is none."""

    if test is None:
        return []
    heading = (
        "TARGETS NOT SUPPORTED BY THE DRILLING"
        if falsified(test)
        else "TARGET MODEL AGAINST THE DRILLED HOLES"
    )
    said = _decision(test)["sentence"]
    out = ["", heading, *wrap(said)]
    if said != test["sentence"]:
        out += wrap(f"Before the renewal: {test['sentence']}")
    if test["verdict"] != UNTESTED:
        out += wrap(f"Null: {test['null']}")
        out += wrap(f"Rule: {test['rule']}")
    renewed = test.get("rejuvenation") or {}
    if renewed.get("triggered"):
        out += wrap(
            f"Deposit types renewed: {renewed['why']}: {', '.join(renewed['brought_in'])} taken "
            f"up (passed over as falsified: {', '.join(renewed['passed_over_as_falsified']) or 'none'}"
            "); the target volumes and holes are those of the renewed realisations."
        )
    elif renewed.get("brought_in") == []:
        out += wrap(f"Deposit types: {renewed['why']}.")
    return out


def design_lines(test: dict[str, Any] | None) -> list[str]:
    """What a programme hole's page says first: that the drilling does not support its target,
    where the holes falsify the model; nothing otherwise."""

    if not falsified(test):
        return []
    return [
        "TARGET NOT SUPPORTED: the drilled holes falsify the target model this hole is aimed at "
        "(Target_Model_Test.json)."
    ]


def facts(test: dict[str, Any] | None) -> dict[str, Any] | None:
    """The test as the package's facts record it."""

    if test is None:
        return None
    keys = (
        "verdict",
        "holes",
        "log_bayes_factor",
        "interval",
        "share_of_resamples_at_or_below_null",
        "brier_model",
        "brier_null",
        "sentence",
        "null",
        "rule",
        "score",
        "by_type",
        "rejuvenation",
    )
    found = {key: test[key] for key in keys if key in test}
    found["targets_supported"] = supported(test)
    found["decision"] = _decision(test)
    return found
