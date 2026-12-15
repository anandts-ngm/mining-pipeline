"""A finished drill calculation's designs as its records hold them.

``drilling.package`` draws a run's programme and Pareto-optimal options (or the holes its
specification declares) and ``interpretation.scene`` draws the same holes as proposed holes; both
read them here: the design tables (``design_tables``) in the order the package draws them
(``drawn_rows``), a programme hole's predicted log (``predicted_log``, ``merged_rocks``) and the
minerals the run's elements are carried by (``run_elements``, ``sulphides``), and the area its
programme is for (``programme_area``). Nothing is recalculated: every value is the run's.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd

from mining_pipeline.core.datasets.renamed_keys import read_table
from mining_pipeline.core.drilling.hole_tiers import DEPOSIT_BODY, EXPLORATION
from mining_pipeline.core.drilling.package_models import merged_spans

__all__ = [
    "MINERAL_OF",
    "DesignTables",
    "body_models",
    "design_tables",
    "drawn_rows",
    "merged_rocks",
    "predicted_log",
    "programme_area",
    "run_elements",
    "sulphides",
]

# The sulphide (or oxide) that carries each metal the specifications read.
MINERAL_OF = {
    "Pb": "galena (Pb)",
    "Zn": "sphalerite (Zn)",
    "Cu": "chalcopyrite (Cu)",
    "Mo": "molybdenite (Mo)",
    "Ag": "silver in galena and sulphosalts (Ag)",
    "Au": "gold with pyrite and arsenopyrite (Au)",
    "W": "scheelite (W)",
    "Sn": "cassiterite (Sn)",
    "Bi": "bismuthinite (Bi)",
    "Fe": "pyrite (Fe)",
}


def run_elements(spec: dict[str, Any]) -> list[str]:
    """The elements a drill calculation reads: its grade model's, then its surface samples'."""

    grade = list(spec.get("grade_model", {}).get("elements", {}))
    surface = list(spec.get("surface", {}).get("elements", {}))
    return list(dict.fromkeys([*grade, *surface]))


def sulphides(elements) -> list[str]:
    """The sulphide (or oxide) carrying each of ``elements`` the package names a mineral for."""

    return [MINERAL_OF[element] for element in elements if element in MINERAL_OF]


def body_models(S: Any, row: dict[str, Any], limit: int) -> list[dict[str, Any]]:
    """What a deposit body's leading deposit model and the next ones its run ranks expect (up to
    ``limit``, barren ground left out), for the trench and hole that test it to look for: each
    with the minerals that carry its pathfinder elements (:func:`sulphides`), its alteration
    groups, and the elements, setting and magnetic and IP responses the deposit catalogue
    (``config/methodology/deposit_models.json``) gives it. ``row`` is the trench's or hole's
    record of its body (``body_target``, ``body_model``, ``body_model_label``,
    ``body_support_ratio``); its run's ranking is the package's (``deposit_rankings``) where it
    holds one, else the body's leading model alone. The catalogue joins the package's inputs."""

    import math

    from mining_pipeline.core.interpretation.deposit_models import load_catalogue
    from mining_pipeline.core.methodology import methodology_resource_path

    def finite(value) -> float:
        number = float(pd.to_numeric(value, errors="coerce"))
        return number if math.isfinite(number) else math.nan

    path = methodology_resource_path("deposit_models.json")
    catalogue, library = load_catalogue(path)
    S.inputs.append(("deposit catalogue", path, True))
    ranked = (getattr(S, "deposit_rankings", None) or {}).get(str(row.get("body_target")))
    if ranked is None:
        ranked = [
            {"model": row.get("body_model"), "label": row.get("body_model_label"),
             "barren": False, "support_ratio_vs_barren": finite(row.get("body_support_ratio")),
             "rank": None}
        ]  # fmt: skip
    found = []
    for item in [m for m in ranked if not m.get("barren")][:limit]:
        model = catalogue.models.get(str(item["model"]))
        if model is None:
            continue
        found.append(
            {
                "model": str(item["model"]),
                "label": model.label,
                "rank": item.get("rank"),
                "support_ratio": finite(item.get("support_ratio_vs_barren")),
                "minerals": sulphides(model.suite.elements),
                "alteration": [
                    library.groups[group].label.split(" (")[0]
                    for group in model.alteration_groups
                    if group in library.groups
                ],
                "elements": model.expected.get("elements", ""),
                "setting": model.expected.get("geology", ""),
                "magnetic": model.expected.get("magnetic", ""),
                "ip": model.expected.get("ip", ""),
            }
        )
    return found


def programme_area(folder: Path) -> str | None:
    """The area a finished drill calculation (its scientific ``folder``) is about, which its
    programme is for wherever a hole of it is collared: the area its deposit-type link aims at
    (``targets.deposit_types``, as ``05_targets/Target_Summary.json`` records it), else the area
    its deposit-body tier reads (``Targeting_Run.json``'s ``hole_tiers``), which is also the
    area of the one body a link aims at; None where the run names no area."""

    def record(path: Path) -> dict[str, Any]:
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}

    folder = Path(folder)
    link = record(folder / "05_targets" / "Target_Summary.json").get("deposit_types") or {}
    target = link.get("target") or {}
    if (target.get("kind") or "area") == "area" and target.get("name"):
        return str(target["name"])
    tiers = record(folder / "Targeting_Run.json").get("hole_tiers") or {}
    area = (tiers.get("deposit_bodies") or {}).get("area")
    return str(area) if area else None


@dataclass(frozen=True)
class DesignTables:
    """A run's designs as its tables record them: the programme (or the declared holes in the
    order given), the Pareto-optimal options, and the predicted logs, grade intervals and grade
    bins of both."""

    programme: pd.DataFrame
    pareto: pd.DataFrame
    logs: pd.DataFrame
    grade_intervals: pd.DataFrame
    grade_bins: pd.DataFrame


def design_tables(
    folder: Path, declared: Sequence[str] = (), read: Callable[[str], pd.DataFrame] | None = None
) -> DesignTables:
    """The designs a package draws from the run's ``06_designs`` ``folder``: its programme and
    its Pareto-optimal options or, with ``declared``, those declared holes alone, scored as the
    programme would be (a declared hole the run did not evaluate is refused). ``read`` reads one
    table by name, an empty frame where the run wrote none. A run that designed no hole has an
    empty programme."""

    folder = Path(folder)

    def table(name: str) -> pd.DataFrame:
        path = folder / name
        return read_table(path) if path.is_file() else pd.DataFrame()

    read = read or table
    if declared:
        found = read("Declared_Designs.csv")
        evaluated = (
            found[found.status.astype(str) == "evaluated"].set_index("design_id")
            if len(found)
            else found
        )
        missing = [h for h in declared if h not in evaluated.index]
        if missing:
            raise ValueError(f"declared holes not evaluated in the run: {missing}")
        programme = evaluated.loc[list(declared)].reset_index()
        programme["drill_hole_id"] = programme.design_id
        programme["programme_rank"] = range(1, len(programme) + 1)
        programme["stage"] = "COMPARED"
        return DesignTables(
            programme,
            pd.DataFrame(),
            read("Declared_Predicted_Logs.csv"),
            read("Declared_Predicted_Grade_Intervals.csv"),
            read("Declared_Predicted_Grades.csv"),
        )
    programme = read("Drill_Programme.csv")
    if programme.empty:
        return DesignTables(*(pd.DataFrame() for _ in range(5)))
    options = read("Design_Options.csv")
    pareto = (
        options[options.pareto_optimal.astype(str).str.lower() == "true"]
        if len(options)
        else options
    )
    # The best exploration tier proposes its best hole and the options behind it, all in the
    # programme (``hole_tiers``); its other designs, which meet target in no plausible model, are
    # listed in the run's tables and not drawn. A deposit-body hole is its body's one best
    # design, and its other designs are listed and not drawn either.
    if len(pareto) and "tier" in pareto:
        pareto = pareto[~pareto["tier"].astype(str).isin((EXPLORATION, DEPOSIT_BODY))]
    return DesignTables(
        programme,
        pareto,
        read("Predicted_Logs.csv"),
        pd.concat(
            [read("Predicted_Grade_Intervals.csv"), read("Design_Option_Grade_Intervals.csv")],
            ignore_index=True,
        ),
        pd.concat(
            [read("Predicted_Grades.csv"), read("Design_Option_Grades.csv")], ignore_index=True
        ),
    )


def drawn_rows(programme: pd.DataFrame, pareto: pd.DataFrame) -> list[tuple[dict, bool]]:
    """The designs a package draws, in its order, each with whether it is a programme hole: the
    programme as given, then the Pareto-optimal options not in it, by their median utility."""

    rows = [(r, True) for r in programme.to_dict("records")]
    taken = set(programme.design_id) if len(programme) else set()
    if len(pareto) and "utility_median" in pareto:
        pareto = pareto.sort_values("utility_median", ascending=False)
    rows += [(r, False) for r in pareto.to_dict("records") if r["design_id"] not in taken]
    return rows


def predicted_log(
    logs: pd.DataFrame,
) -> tuple[list[tuple[float, float, str, float]], list[tuple[float, float, float, float]]]:
    """A programme hole's predicted log (``Predicted_Logs.csv`` rows of the hole): each bin the
    geological models reach with its most likely class and that class's share, and the stretches
    where the target is predicted in at least half the realisations, with the least and the
    largest share of them."""

    class_columns = [
        c for c in logs.columns if c.startswith("class_") and c != "class_outside model"
    ]
    dominant = [str(c).replace("class_", "") for c in logs[class_columns].idxmax(axis=1)]
    share = logs[class_columns].max(axis=1)
    # A bin the geological models do not reach (above their top) carries no class and is left out.
    rocks = [
        (float(a), float(b), c, float(s))
        for a, b, c, s in zip(logs.from_m, logs.to_m, dominant, share, strict=True)
        if s > 0
    ]
    targeted = logs.target_fraction.to_numpy(float) >= 0.5
    target_bins = list(
        zip(logs.from_m[targeted].tolist(), logs.to_m[targeted].tolist(), strict=True)
    )
    targets = []
    for a, b in merged_spans(target_bins):
        part = logs[(logs.from_m >= a) & (logs.to_m <= b)]
        targets.append((a, b, part.target_fraction.min(), part.target_fraction.max()))
    return rocks, targets


def merged_rocks(rows) -> list[tuple[float, float, str, float, float]]:
    """Consecutive bins of one rock class as one stretch, with the least and largest share."""

    rocks: list[tuple[float, float, str, float, float]] = []
    for a, b, cls, share in rows:
        if rocks and rocks[-1][2] == cls:
            rocks[-1] = (rocks[-1][0], b, cls, min(rocks[-1][3], share), max(rocks[-1][4], share))
        else:
            rocks.append((a, b, cls, share, share))
    return rocks
