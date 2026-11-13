"""The outputs of ``drilling.hole-value``: every candidate hole of a drill calculation with its
class, the value of the targets it tests, the value of what it would learn and its cost.

Written beside the operation's records, as the drill calculation writes its tables:

- ``Hole_Values.csv``: every candidate (programme holes, the other searched options and the
  declared holes), ranked by class and then by the value of its information less its cost;
- ``Target_Information.csv``: every target a candidate tests, with its value and decision, the
  value of a crossing hole's information about it, the evidence a hole reads that the target
  has not already shown, whether the floor on P(economic) alone holds it back, and how far the
  family-weighted update drifts from an exact one;
- ``Hole_Value_Facts.json`` (everything above with every setting, cost and source) and
  ``Hole_Value_Summary.md``.

These are the owner's tables. A drill package draws only the resource and exploration holes,
from ``read_hole_values``; the holes not worth drilling are listed here alone. Nothing here
computes a value: the workflow and ``core.economics.information_value`` do.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd

from mining_pipeline.core.datasets.atomic import atomic_bytes

__all__ = [
    "FACTS",
    "HOLES",
    "QUALIFICATION",
    "TARGETS",
    "HoleValues",
    "read_hole_values",
    "write_hole_values",
]

HOLES = "Hole_Values.csv"
TARGETS = "Target_Information.csv"
FACTS = "Hole_Value_Facts.json"
SUMMARY = "Hole_Value_Summary.md"
QUALIFICATION = (
    "Value of information before drilling. Each target's value is the deposit-value run's "
    "conditional value: what a deposit of each type its deposit-hypotheses run ranks would be "
    "worth, each deposit drawn from the published USGS grade-tonnage models and valued as a "
    "mine by its after-tax net present value at the decision to pursue the target (initial and "
    "sustaining capital, operating costs, royalty and income tax, discounted at a real rate; "
    "nothing where that value is not positive), mixed by the run's relative weights (its "
    "posterior under the catalogue's drafted likelihoods and the licence's priors), which are "
    "not probabilities of discovery. What a hole would learn is drawn from the same drafted "
    "likelihoods for the kinds of evidence a drilled hole shows and its target has not already "
    "shown, and the share of plausible models in which the hole meets its target is the drill "
    "calculation's hit fraction, a frequency over the stated models. The go rule's minimum "
    "value is read as the cost of pursuing a target. Nothing here is a resource or a reserve, "
    "and no tonnage comes from geophysics."
)


def _number(value: Any) -> float:
    try:
        return float(value)
    except TypeError, ValueError:
        return math.nan


def _millions(value: Any) -> str:
    number = _number(value)
    return f"{number / 1e6:,.1f}" if math.isfinite(number) else "-"


def _thousands(value: Any) -> str:
    number = _number(value)
    return f"{number / 1e3:,.0f}" if math.isfinite(number) else "-"


def _summary(facts: Mapping[str, Any], holes: pd.DataFrame, targets: pd.DataFrame) -> str:
    drilling = facts["drilling"]
    lines = [
        f"# {facts['project']}: drill holes by value of information",
        "",
        facts["status"],
        "",
        QUALIFICATION,
        "",
        f"Runs: drill calculation {facts['runs']['drill_run']}, deposit value "
        f"{facts['runs']['value_run']}, deposit hypotheses {facts['runs']['hypotheses_run']}.",
        "",
        "## Method",
        "",
        *(f"- {item}" for item in facts["method"]),
        "",
        "## Classes",
        "",
        *(f"- **{name}**: {rule}" for name, rule in facts["classes"].items()),
        "",
        f"Cost of a hole: USD {drilling['cost_per_m']['value']:,.0f} per metre and USD "
        f"{drilling['mobilisation_per_hole']['value']:,.0f} per hole "
        f"({drilling['cost_per_m']['review']}).",
        "",
        "## Holes",
        "",
        "| Rank | Hole | Candidate | Class | Target tested (decision) | Target value, mean "
        "(P10-P90), USD M | Share meeting target | Value of information, USD M | Cost, USD k |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for row in holes.itertuples():
        target = f"{row.target} ({row.target_decision})" if isinstance(row.target, str) else "none"
        lines.append(
            f"| {row.rank} | {row.hole_id} | {row.candidate} | {row.hole_class} | {target} | "
            f"{_millions(row.target_value_mean_usd)} ({_millions(row.target_value_p10_usd)}-"
            f"{_millions(row.target_value_p90_usd)}) | {row.crossing_share:.2f} | "
            f"{_millions(row.value_of_information_usd)} | {_thousands(row.hole_cost_usd)} |"
        )
    if len(targets):
        lines += [
            "",
            "## Targets tested",
            "",
            "| Target | Kind | Decision | Mean value, USD M | Value of a crossing hole's "
            "information, USD M | Share of results changing the decision | Evidence a hole "
            "reads that the target has not shown |",
            "|---|---|---|---|---|---|---|",
        ]
        for row in targets.itertuples():
            lines.append(
                f"| {row.target} | {row.kind} | {row.decision} | "
                f"{_millions(row.value_mean_usd)} | "
                f"{_millions(row.value_of_information_given_crossing_usd)} | "
                f"{row.share_changing_decision:.3f} | {row.evidence_read or 'none'} |"
            )
    return "\n".join(lines) + "\n"


def write_hole_values(
    output: Path, *, holes: pd.DataFrame, targets: pd.DataFrame, facts: Mapping[str, Any]
) -> dict[str, Any]:
    """Write the tables, facts and summary into ``output``; return what the run records."""

    from mining_pipeline.strict_json import dump_json, finite_or_none

    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    for name, frame in ((HOLES, holes), (TARGETS, targets)):
        atomic_bytes(output / name, frame.to_csv(index=False, lineterminator="\n").encode("utf-8"))
    record = {
        **facts,
        "holes": holes.to_dict("records"),
        "targets": targets.to_dict("records"),
        "qualification": QUALIFICATION,
    }
    atomic_bytes(
        output / FACTS,
        dump_json(finite_or_none(json.loads(json.dumps(record, default=_plain)))).encode("utf-8"),
    )
    atomic_bytes(output / SUMMARY, _summary(facts, holes, targets).encode("utf-8"))
    counts = holes["hole_class"].value_counts().to_dict() if len(holes) else {}
    return {
        "status": facts["status"],
        "classes": {name: int(counts.get(name, 0)) for name in facts["classes"]},
        "holes": [
            {
                "hole": row["hole_id"],
                "class": row["hole_class"],
                "value_of_information_usd_m": round(row["value_of_information_usd"] / 1e6, 3),
                "cost_usd_k": round(row["hole_cost_usd"] / 1e3, 1),
            }
            for row in holes.to_dict("records")
        ],
        "outputs": [HOLES, TARGETS, FACTS, SUMMARY],
        "qualification": QUALIFICATION,
    }


def _plain(value):
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if hasattr(value, "item"):
        return value.item()
    return str(value)


@dataclass(frozen=True)
class HoleValues:
    """A finished ``drilling.hole-value`` run: its id, the drill run it valued, and every
    candidate hole's row (``Hole_Values.csv``)."""

    run_id: str
    drill_run: str
    holes: pd.DataFrame

    def drawn(self, design_ids: Sequence[str]) -> list[str]:
        """Those of ``design_ids`` worth putting in a package: the resource and exploration
        holes."""

        keep = set(self.holes.loc[self.holes["hole_class"] != "not worth drilling", "design_id"])
        return [design for design in design_ids if design in keep]


def read_hole_values(folder: Path) -> HoleValues:
    """The run in ``folder`` (its scientific folder)."""

    from mining_pipeline.products import sheet_package

    folder, run_id = sheet_package.run_folder(Path(folder), "drilling.hole-value", FACTS)
    facts = json.loads((folder / FACTS).read_text(encoding="utf-8"))
    holes = pd.read_csv(folder / HOLES, dtype={"design_id": str, "hole_id": str})
    return HoleValues(run_id, str(facts["runs"]["drill_run"]), holes)
