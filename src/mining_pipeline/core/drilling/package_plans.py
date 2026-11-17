"""What a drill package reads of a run's contingent plans and economic layer, and which designs
it draws given hole values.

A drill calculation draws a geological contingent plan on the hole search's own score
(``Adaptive_Programme.csv``) and, where its deposit-type link's economics is on, an economic one
on the value of information in USD (``Adaptive_Programme_Economic.csv``), and records under
``economics`` in ``Designs_Summary.json`` which mode it used and why. A run made before the
economic layer drew one plan, in money where it was linked, as ``Adaptive_Programme.csv``.

Given a ``drilling.hole-value`` run of the calculation, a package draws, by default, the
programme, the Pareto-optimal options and every design either plan names, each with its class
and value where the hole values give one: the values inform and choose nothing while the
economic inputs are provisional and deposit types the value run does not value count as worth
nothing. With ``economics_filter`` it draws only the programme holes and Pareto-optimal options
the hole values class as resource or exploration holes (``information_value.worth_drilling``),
with the plans' holes among those, as packages did before the economic layer.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

__all__ = [
    "ECONOMIC_PLAN",
    "GEOLOGICAL_PLAN",
    "RunPlans",
    "drawn_designs",
    "read_plans",
    "with_planned",
]

GEOLOGICAL_PLAN = "Adaptive_Programme"
ECONOMIC_PLAN = "Adaptive_Programme_Economic"


@dataclass(frozen=True)
class RunPlans:
    """A run's contingent plans as a package reads them, each table empty where the run drew
    none, with the values its record compares the plan with (``values`` of its JSON record),
    and the run's economics record (``None`` for a run without a deposit-type link or made
    before the economic layer)."""

    geological: pd.DataFrame = field(default_factory=pd.DataFrame)
    geological_values: dict[str, Any] = field(default_factory=dict)
    economic: pd.DataFrame = field(default_factory=pd.DataFrame)
    economic_values: dict[str, Any] = field(default_factory=dict)
    economics: dict[str, Any] | None = None

    @property
    def planned(self) -> set[str]:
        """Every design either plan names."""

        holes = [*self.geological.get("hole", []), *self.economic.get("hole", [])]
        return {str(hole) for hole in holes} - {"stop"}

    def drawn(self) -> list[tuple[str, pd.DataFrame, dict[str, Any]]]:
        """The plans the run drew, the geological first, each with its kind by its reward
        (``economic`` in USD, else ``geological``, so a single plan in money of a run made
        before the economic layer is named so), its table and its values."""

        return [
            ("economic" if str(table["unit"].iloc[0]) == "USD" else "geological", table, values)
            for table, values in (
                (self.geological, self.geological_values),
                (self.economic, self.economic_values),
            )
            if not table.empty
        ]


def read_plans(
    folder: Path,
    read: Callable[[str], pd.DataFrame],
    inputs: list,
    *,
    declared: bool,
) -> RunPlans:
    """The plans and economics record in the run's ``06_designs`` ``folder``; ``read`` reads a
    table by name (an empty frame where there is none) and every record read is added to
    ``inputs``. A package of declared holes draws no plan."""

    def record(name: str) -> dict[str, Any] | None:
        path = folder / name
        if not path.is_file():
            return None
        inputs.append((f"designs: {name}", path, True))
        return json.loads(path.read_text(encoding="utf-8"))

    found: list[Any] = []
    for stem in (GEOLOGICAL_PLAN, ECONOMIC_PLAN):
        table = pd.DataFrame() if declared else read(f"{stem}.csv")
        values = (record(f"{stem}.json") or {}).get("values") if not table.empty else None
        found += [table, values or {}]
    summary = folder / "Designs_Summary.json"
    economics = (
        json.loads(summary.read_text(encoding="utf-8")).get("economics")
        if summary.is_file()
        else None
    )
    if economics:
        inputs.append(("designs: Designs_Summary.json", summary, True))
    return RunPlans(*found, economics=economics or None)


def with_planned(held: pd.DataFrame, whole: pd.DataFrame, planned: set[str]) -> pd.DataFrame:
    """``held`` with the rows of ``whole`` the contingent plans name that it left out, in
    ``whole``'s order."""

    if not len(whole) or not planned:
        return held
    ids = set(held["design_id"].astype(str)) if len(held) else set()
    wanted = whole["design_id"].astype(str)
    order = {design: i for i, design in enumerate(wanted)}
    added = whole[wanted.isin(planned - ids)]
    if not len(added):
        return held
    joined = pd.concat([held, added], ignore_index=True)
    return joined.iloc[np.argsort([order[str(d)] for d in joined["design_id"]], kind="stable")]


def drawn_designs(
    programme: pd.DataFrame,
    pareto: pd.DataFrame,
    options: pd.DataFrame,
    values: pd.DataFrame | None,
    plans: RunPlans,
    *,
    filtered: bool,
    run_id: str,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """The programme holes and the other designs a package draws, given the hole-value table
    ``values`` (``None``: the programme and Pareto-optimal options as the run gives them).

    By default (``filtered`` false) every programme hole and Pareto-optimal option is drawn,
    and with them every design of the run's design ``options`` a contingent plan names, each
    with its row of ``values`` under ``value`` where it has one. With ``filtered`` only the
    programme holes and options the hole values class as resource or exploration holes are
    drawn, with the plans' holes among the programme and options, which carry no row."""

    if values is None:
        return programme, pareto
    planned = plans.planned
    if filtered:
        from mining_pipeline.core.economics.information_value import worth_drilling

        kept = worth_drilling(values, run_id, programme, pareto)
        # A hole a contingent plan names is drawn whatever the hole values class it as: the plan
        # may drill it, and a package that told the reader to drill a hole it does not show
        # would be incomplete. Such a hole carries no class or value, as the package names no
        # hole not worth drilling.
        drawn = (
            with_planned(held, whole, planned)
            for held, whole in zip(kept, (programme, pareto), strict=True)
        )
        return next(drawn), next(drawn)
    rows = {str(row["design_id"]): row for row in values.to_dict("records")}

    def valued(frame: pd.DataFrame) -> pd.DataFrame:
        if not len(frame):
            return frame
        found = [rows.get(str(design)) for design in frame["design_id"]]
        return frame.assign(value=pd.Series(found, index=frame.index, dtype=object))

    return valued(programme), valued(with_planned(pareto, options, planned))
