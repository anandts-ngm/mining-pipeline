"""The outputs of ``interpretation.deposit-value``: each area and body ranked by what a deposit
of its ranked types would be worth, with its go/no-go.

Written to ``package/`` beside the operation's records, the way every package writes
(``package_outputs``):

- ``<stem>.gpkg``: the areas and the bodies' plan footprints of the deposit-hypotheses run, each
  with its value, probability of being economic, decision and the condition that decided it
  (``decision_basis``: the go floor, the exploration band or the exploration floor), styled by
  the decision;
- ``tables/area_values.csv`` and ``tables/body_values.csv``: every target ranked by its mean
  conditional value; ``tables/target_types.csv``: each target's types with their relative weight
  and Bayes factor against barren ground, the mining method, the share of a type's draws that pay
  and its mean value;
  ``tables/type_values.csv``: each deposit type's valuation by each method, or why it has none;
  ``tables/economic_inputs.csv``: every declared price, recovery, cost, rate and threshold with
  its source and review state;
- ``<stem>_Draws.parquet``: every draw of every valued type by each method it may be mined by:
  its grade-tonnage model, tonnage and grades, production rate, life, initial capital, yearly
  operating cash flow and income tax, closure cost, pre-tax and after-tax net present value at
  the decision, after-tax net present value at the start of construction, internal rate of
  return, and value;
- ``<stem>.xlsx``, ``<stem>_Summary.md``, ``<stem>_Facts.json``, ``<stem>_Sources.csv``,
  ``<stem>.qgz`` and ``<stem>_Index.json``.

The types are presented as the deposit-hypotheses package presents them: each by its relative
weight (the run's posterior) and its Bayes factor against barren ground, never as a probability
of discovery; the probability of being economic is stated as computed over those weights.
Nothing here computes a value: the draws and the mixtures are the workflow's.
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
from mining_pipeline.products import color_ramps, package_outputs, sheet_package
from mining_pipeline.products.deposit_hypotheses import factor_text

__all__ = [
    "DECISIONS",
    "FOLDER",
    "QUALIFICATION",
    "ValueRun",
    "DECISION_COLOURS",
    "decision_colours",
    "decision_style",
    "economic_inputs",
    "read_results",
    "write_values",
]

FOLDER = package_outputs.FOLDER
QUALIFICATION = (
    "Conditional value: what a deposit of each type the deposit-hypotheses run ranks would be "
    "worth if the target holds one, drawn from the published USGS grade-tonnage models of that "
    "type, never from the target's geophysics, each draw truncated at the largest recorded "
    "deposit of its model (or a declared percentile where none is published), and valued as a "
    "simple mine: a production rate and life from the drawn tonnage by a published "
    "capacity-tonnage relation, initial capital scaled from published studies by that rate, "
    "recovered metal at a fixed real price less mining and processing cost, sustaining capital, "
    "the Mongolian royalty with its surtax and corporate income tax, discounted at a real rate "
    "to the decision to pursue the target, a declared lead time before construction starts (no "
    "smelter terms or financing). A deposit whose after-tax net present "
    "value is not positive would not be built and is worth nothing; it is economic where that "
    "value is positive. The types are mixed by the run's relative weights, its posterior under the "
    "catalogue's drafted likelihoods and the licence's priors, which rank explanations for the "
    "owner's review and are not probabilities of discovery; each type also carries its Bayes "
    "factor against barren ground. The probability of being economic (P(economic), as bounds) is "
    "computed over those relative weights, so it holds only as far as the drafted likelihoods and "
    "the priors do. Nothing here is a resource or a reserve."
)
#: The mine each draw is valued as (``core.economics.cash_flow``), as the facts and the summary
#: state it.
MINE_MODEL = (
    "Rate: the mining method's capacity-tonnage relation (production.<method>) on the drawn "
    "tonnage; life: the tonnage over the rate.",
    "Initial capital: the method's mining capital plus the process route's plant and site "
    "capital, each a published study's capital times (rate / the study's capacity) raised to "
    "that part's own exponent (capital.mining.<method>, capital.processing.<route>).",
    "Operating cash flow a year: the rate times the net value of a tonne (recovered metal at its "
    "price less royalty and surtax) less the mining and processing cost and the sustaining "
    "capital per tonne.",
    "Income tax a year: the declared brackets on the operating cash flow less the initial "
    "capital depreciated straight-line over the life; none on a loss.",
    "Schedule: construction starts the lead time (finance.lead_time_years) after the decision; "
    "the initial capital is spent evenly over the construction years, then constant production "
    "for the life, and the closure cost (a share of the initial capital) at its end; real terms, "
    "each cash flow at the end of its year, discounted at the real rate to the decision.",
    "Draws: tonnage and each grade from the model's fitted distribution, independently, each "
    "truncated at its ceiling (the largest recorded deposit, else the declared percentile): a "
    "draw beyond it is drawn again between the highest printed percentile below the ceiling and "
    "the ceiling, so every printed percentile below the ceiling is reproduced.",
    "Value of a draw: its after-tax net present value where positive, zero where the deposit "
    "would not be built; economic where the after-tax net present value is positive.",
)
DECISIONS = ("go", "undecided", "no-go")
_VALUE_COLUMNS = (
    "value_mean_usd",
    "value_p10_usd",
    "value_p50_usd",
    "value_p90_usd",
    "p_economic_low",
    "p_economic_high",
    "weight_valued",
    "weight_worthless",
    "weight_not_valued",
)


def _millions(value: float) -> str:
    return f"{value / 1e6:,.1f}" if math.isfinite(value) else "n/a"


def _ranked(targets: Sequence[Mapping[str, Any]], kind: str, labels, areas) -> pd.DataFrame:
    rows = []
    for item in targets:
        if item["kind"] != kind:
            continue
        weights = item["weights"]
        top = max(weights, key=weights.__getitem__)
        rows.append(
            {
                "target": item["target"],
                "area": areas.get(item["target"], item["target"] if kind == "area" else None),
                "decision": item["decision"],
                "decision_basis": item["decision_basis"],
                **{column: item[column] for column in _VALUE_COLUMNS},
                "top_type": top,
                "top_label": labels[top],
                "top_weight": weights[top],
                "top_bayes_factor": item["bayes_factors"][top],
                "depth_to_top_m": item["depth_to_top_m"],
            }
        )
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    frame = frame.sort_values("value_mean_usd", ascending=False, kind="stable")
    return frame.assign(rank=range(1, len(frame) + 1)).reset_index(drop=True)


def _target_types(targets, types, mapped, worthless, labels) -> pd.DataFrame:
    rows = []
    for item in targets:
        for key, weight in sorted(item["weights"].items(), key=lambda kv: -kv[1]):
            row: dict[str, Any] = {
                "target": item["target"],
                "kind": item["kind"],
                "type": key,
                "label": labels[key],
                "relative_weight": weight,
                "bayes_factor_vs_barren": item["bayes_factors"][key],
            }
            if key in types:
                method = item["methods"][key]
                summary = types[key].summary(method)
                row.update(
                    valued="valued",
                    method=method,
                    p_economic_given_type=summary["p_economic"],
                    value_mean_given_type_usd=summary["value_mean_usd"],
                    npv_after_tax_p50_given_type_usd=summary["npv_after_tax_p50_usd"],
                    contribution_usd=weight * summary["value_mean_usd"],
                )
            else:
                row.update(
                    valued="worthless" if key in worthless else "not valued",
                    reason=mapped[key][1],
                )
            rows.append(row)
    return pd.DataFrame(rows)


def _type_values(types, mapped, worthless, labels) -> pd.DataFrame:
    rows = []
    for key, (models, basis) in mapped.items():
        if key not in types:
            rows.append(
                {
                    "type": key,
                    "label": labels[key],
                    "valued": "worthless" if key in worthless else "not valued",
                    "basis": basis,
                }
            )
            continue
        for method in types[key].value_usd:
            rows.append(
                {
                    "type": key,
                    "label": labels[key],
                    "valued": "valued",
                    "method": method,
                    "grade_tonnage_models": ", ".join(m.key for m in models),
                    "draws": len(types[key].tonnage_mt),
                    **types[key].summary(method),
                    "basis": basis,
                    "notes": "; ".join(types[key].notes),
                }
            )
    return pd.DataFrame(rows)


def _draws(types) -> pd.DataFrame:
    """Every draw of every valued type by each method it may be mined by, with its mine."""

    frames = []
    for key, item in types.items():
        for method in item.value_usd:
            columns = item.draws(method)
            frame = pd.DataFrame(columns)
            frame.insert(0, "draw", range(len(frame)))
            frame.insert(0, "method", method)
            frame.insert(0, "type", key)
            frames.append(frame)
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def economic_inputs(economics) -> pd.DataFrame:
    """Every declared economic input with its value, unit, period, product, source and review."""

    rows = []
    for name, item in economics.values().items():
        value = getattr(item, "value", None)
        if hasattr(item, "schedule_text"):
            value = item.schedule_text()
        rows.append(
            {
                "input": name,
                "value": value,
                "unit": getattr(item, "unit", None),
                "period": getattr(item, "period", None),
                "product": getattr(item, "product", None),
                "source": item.source,
                "review": item.review,
            }
        )
    return pd.DataFrame(rows)


#: The colour each go rule decision is drawn in, from Okabe and Ito's colour-universal-design
#: palette (Okabe and Ito 2008, Color Universal Design; Wong 2011, Nature Methods 8, 441): go
#: blue, undecided orange, no-go vermillion. Readers with protan or deutan colour vision tell
#: every two apart (at least 13 apart in OKLab x 100 as such a reader sees them), where tab10's
#: orange and green, drawn before 24 November 2026, were 0.7 apart for a protanope.
DECISION_COLOURS = {"go": "#0072B2", "undecided": "#E69F00", "no-go": "#D55E00"}
#: The decision drawn hatched as well as coloured, so it is not read from colour alone.
HATCHED = "no-go"


def decision_colours() -> dict[str, str]:
    """The colour each go rule decision is drawn in, on every layer and sheet that draws one."""

    return dict(DECISION_COLOURS)


def decision_style(colours: Mapping[str, str] | None = None, *, width_mm: float = 0.4) -> str:
    """A QGIS style of polygons categorised by their ``decision``, each in its colour
    (``colours``, :func:`decision_colours` by default), ``HATCHED`` drawn as hatching rather
    than a fill."""

    from mining_pipeline.products.qgis_project import categorized_qml, polygon_fill

    categories = []
    for decision, colour in (colours or decision_colours()).items():
        red, green, blue = (int(round(255 * part)) for part in color_ramps.hex_to_rgb(colour))
        hatched = decision == HATCHED
        fill = polygon_fill(
            f"{red},{green},{blue},{255 if hatched else 110}",
            f"{red},{green},{blue},255",
            width_mm,
            style="b_diagonal" if hatched else "solid",
        )
        categories.append((decision, decision, fill))
    return categorized_qml("decision", categories, geometry_type=2)


def _layer(frame: pd.DataFrame, features, epsg: int):
    import geopandas as gpd

    if frame.empty:
        return gpd.GeoDataFrame(frame, geometry=[], crs=f"EPSG:{epsg}")  # ty: ignore[no-matching-overload]
    shapes = dict(zip(features["target"].astype(str), features.geometry, strict=True))
    # The label names the decision as well as the target, so it is never read from colour alone.
    labelled = frame.assign(
        label=frame["target"].astype(str) + " (" + frame["decision"].astype(str) + ")"
    )
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        labelled, geometry=[shapes[str(name)] for name in frame["target"]], crs=f"EPSG:{epsg}"
    )


def _summary(project, status, rule, areas, bodies, type_values) -> str:
    lines = [f"# {project}: conditional value before drilling", "", status, "", QUALIFICATION, ""]
    lines += [
        "Decision, on P(economic), the share of the relative weight on deposits whose after-tax "
        "net present value is positive (types not valued counted as uneconomic), and on the mean "
        "conditional value:",
        "",
        *(f"- **{name}**: {text}." for name, text in rule["states"].items()),
        "",
        "Resource definition asks for stronger support than further exploration, and the margin "
        "keeps a go from resting on a P(economic) that a small change in the inputs would take "
        "back below the resource floor. A deposit's value is its after-tax net present value "
        "where positive and zero where it would not be built. P(economic) is computed over the "
        "relative weights of the deposit-hypotheses run (its posterior under drafted likelihoods "
        "and the priors), not over probabilities of discovery.",
        "",
        "## Areas, by mean conditional value",
        "",
        "| Rank | Area | Decision | Why | Mean (USD M) | P10-P50-P90 (USD M) | P(economic) | "
        "Weight not valued | Top type (relative weight, Bayes factor against barren ground) |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for row in areas.itertuples():
        lines.append(
            f"| {row.rank} | {row.target} | {row.decision} | {row.decision_basis} | "
            f"{_millions(row.value_mean_usd)} | "
            f"{_millions(row.value_p10_usd)}-{_millions(row.value_p50_usd)}-"
            f"{_millions(row.value_p90_usd)} | {row.p_economic_low:.2f}-{row.p_economic_high:.2f}"
            f" | {row.weight_not_valued:.2f} | {row.top_label} ({row.top_weight:.2f}, "
            f"{factor_text(row.top_bayes_factor)}) |"
        )
    lines += ["", "## Mine model", "", *(f"- {line}" for line in MINE_MODEL)]
    lines += ["", "## Deposit types", ""]
    valued = type_values[type_values["valued"] == "valued"]
    for row in valued.itertuples():
        irr = row.irr_after_tax_p50_economic
        lines.append(
            f"- {row.label}, {row.method.replace('_', ' ')}: after-tax NPV positive in "
            f"{row.p_economic:.0%} of draws (pre-tax {row.p_pre_tax_positive:.0%}); after-tax NPV "
            f"P10-P50-P90 USD {_millions(row.npv_after_tax_p10_usd)} to "
            f"{_millions(row.npv_after_tax_p50_usd)} to {_millions(row.npv_after_tax_p90_usd)} M "
            f"(pre-tax median {_millions(row.npv_pre_tax_p50_usd)} M), mean value USD "
            f"{_millions(row.value_mean_usd)} M. Median draw: {row.tonnage_p50_mt:,.1f} Mt mined "
            f"at {row.rate_p50_mtpa:,.2f} Mt a year for {row.life_p50_years:,.1f} years on USD "
            f"{_millions(row.initial_capital_p50_usd)} M of initial capital, net USD "
            f"{row.net_per_t_p50_usd:,.0f}/t against a cost leaving USD "
            f"{row.margin_per_t_p50_usd:,.0f}/t"
            + (f"; after-tax IRR of the economic draws {irr:.0%}" if math.isfinite(irr) else "")
            + f" ({row.grade_tonnage_models})."
        )
    for row in type_values[type_values["valued"] != "valued"].itertuples():
        lines.append(f"- {row.label}: {row.valued}. {row.basis}")
    if not bodies.empty:
        counts = bodies["decision"].value_counts()
        lines += [
            "",
            "## Bodies",
            "",
            f"{len(bodies)} bodies: "
            + ", ".join(f"{counts.get(d, 0)} {d}" for d in DECISIONS)
            + ". The ten of highest mean conditional value:",
            "",
        ]
        for row in bodies.head(10).itertuples():
            area = row.area if isinstance(row.area, str) else "no detail area"
            lines.append(
                f"- {row.target} ({area}): {row.decision}, mean USD "
                f"{_millions(row.value_mean_usd)} M, P(economic) "
                f"{row.p_economic_low:.2f}-{row.p_economic_high:.2f}, top {row.top_label}."
            )
    return "\n".join(lines) + "\n"


def write_values(
    output: Path,
    *,
    project: str,
    epsg: int,
    run,
    compiled,
    library,
    economics,
    mapped: Mapping[str, tuple[Sequence[Any], str]],
    worthless: set[str],
    types: Mapping[str, Any],
    targets: Sequence[Mapping[str, Any]],
    settings: Mapping[str, Any],
    provenance: tuple[Sequence[Any], Sequence[Any]],
) -> dict[str, Any]:
    """Write every output of the valued ``targets`` to ``output/package`` and return the
    facts."""

    from mining_pipeline.products.workbooks import write_workbook
    from mining_pipeline.strict_json import dump_json, finite_or_none

    folder = Path(output) / FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{sheet_package.safe_name(project, 'Licence')}_Deposit_Value"
    labels = {key: item["label"] for key, item in compiled.model.hypotheses.items()}
    unconfirmed = economics.unconfirmed()
    status = (
        f"PROVISIONAL: {len(unconfirmed)} economic inputs await the owner's confirmation"
        if unconfirmed
        else "Every economic input is confirmed by the owner"
    )
    body_areas = {str(row.target): row.area for row in run.bodies.itertuples()}
    areas = _ranked(targets, "area", labels, {})
    bodies = _ranked(targets, "body", labels, body_areas)
    type_values = _type_values(types, mapped, worthless, labels)
    tables = {
        "area_values": areas,
        "body_values": bodies,
        "target_types": _target_types(targets, types, mapped, worthless, labels),
        "type_values": type_values,
        "economic_inputs": economic_inputs(economics),
    }
    style = decision_style()
    layers = [
        package_outputs.Layer(
            name=name,
            frame=_layer(frame, features, epsg),
            title=title,
            group="Conditional value",
            style=style,
            label="label",
            label_scale=package_outputs.AREA_LABEL_SCALE,
        )
        for name, frame, features, title in (
            ("areas", areas, run.areas, "Areas by go/no-go"),
            ("bodies", bodies, run.bodies, "Bodies by go/no-go"),
        )
    ]
    runs, files = provenance
    package_outputs.write_outputs(
        folder,
        stem,
        title=f"{project}: conditional value before drilling",
        epsg=epsg,
        layers=layers,
        tables=[package_outputs.Table(name, frame) for name, frame in tables.items()],
        files=files,
    )
    write_workbook(folder / f"{stem}.xlsx", tables)
    _draws(types).to_parquet(folder / f"{stem}_Draws.parquet", index=False)
    atomic_bytes(
        folder / f"{stem}_Summary.md",
        _summary(project, status, settings["decision_rule"], areas, bodies, type_values).encode(
            "utf-8"
        ),
    )
    facts = {
        "project": project,
        "epsg": epsg,
        "status": status,
        "qualification": QUALIFICATION,
        "hypotheses_run": run.run_id,
        "licence": {
            "path": compiled.paths.get("licence"),
            "status": compiled.licence.status,
            "priors": {key: item.prior for key, item in compiled.licence.models.items()},
            "barren": compiled.barren,
        },
        "weights": "Each type's relative weight is the deposit-hypotheses run's posterior under "
        "the catalogue's drafted likelihoods and the licence's priors, and its Bayes factor is "
        "taken against barren ground; P(economic) is computed over the relative weights.",
        "catalogue": {"version": compiled.catalogue.version, "status": compiled.catalogue.status},
        "grade_tonnage": {
            "path": str(library.path),
            "status": library.document.get("status"),
            "truncation": library.document.get("truncation"),
        },
        "economics": {"status": economics.status, "unconfirmed": unconfirmed},
        "mine_model": list(MINE_MODEL),
        "settings": dict(settings),
        "types": {
            key: {
                "valued": key in types,
                "worthless": key in worthless,
                "models": [m.key for m in models],
                "basis": basis,
                **(
                    {method: types[key].summary(method) for method in types[key].value_usd}
                    if key in types
                    else {}
                ),
                "drawn_as": types[key].drawn_as if key in types else {},
                "notes": types[key].notes if key in types else [],
            }
            for key, (models, basis) in mapped.items()
        },
        "areas": [
            {
                "name": row["target"],
                "rank": int(row["rank"]),
                "decision": row["decision"],
                "decision_basis": row["decision_basis"],
                **{column: row[column] for column in _VALUE_COLUMNS},
            }
            for row in areas.to_dict("records")
        ],
        "bodies": {
            "count": len(bodies),
            "decisions": {d: int((bodies["decision"] == d).sum()) for d in DECISIONS}
            if len(bodies)
            else {},
        },
        "runs": [getattr(item, "run_id", str(item)) for item in runs],
    }
    atomic_bytes(
        folder / f"{stem}_Facts.json",
        dump_json(finite_or_none(json.loads(json.dumps(facts, default=_plain)))).encode("utf-8"),
    )
    package_outputs.write_index(folder, stem, project=project, package="deposit value")
    outputs = sorted(path.relative_to(Path(output)).as_posix() for path in folder.rglob("*"))
    return {
        "status": status,
        "areas": [
            {
                "name": row["target"],
                "decision": row["decision"],
                "decision_basis": row["decision_basis"],
                "value_mean_usd_m": round(row["value_mean_usd"] / 1e6, 1),
                "p_economic": [round(row["p_economic_low"], 3), round(row["p_economic_high"], 3)],
            }
            for row in areas.to_dict("records")
        ],
        "outputs": [name for name in outputs if "." in name.rsplit("/", 1)[-1]],
    }


def _plain(value):
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if hasattr(value, "item"):
        return value.item()
    return str(value)


@dataclass(frozen=True)
class ValueRun:
    """A finished ``interpretation.deposit-value`` run as its package wrote it: every area and
    body with its value and decision (``targets``, with ``kind``), each target's types with their
    relative weight, mean value and share paying (``target_types``), the economic inputs it
    valued with, and its facts."""

    folder: Path
    run_id: str
    facts: dict[str, Any]
    targets: pd.DataFrame
    target_types: pd.DataFrame
    economic_inputs: pd.DataFrame

    def decision_rule(self) -> dict[str, float]:
        """The go rule the run decided by: its thresholds (``DECISION_SETTINGS``) by name."""

        rule = self.facts["settings"]["decision"]
        return {name: float(rule[name]["value"]) for name in DECISION_SETTINGS}

    def draws_file(self) -> Path:
        """The run's ``<stem>_Draws.parquet``."""

        found = sorted((self.folder / FOLDER).glob("*_Deposit_Value_Draws.parquet"))
        if len(found) != 1:
            raise ValueError(f"{self.run_id} holds {len(found)} draws files, not 1")
        return found[0]

    def draws(self, columns=None) -> pd.DataFrame:
        """Every draw the run valued, by type and method, with the ``columns`` asked for."""

        return pd.read_parquet(
            self.draws_file(), columns=None if columns is None else list(columns)
        )


#: The go rule's settings, as the facts record them.
DECISION_SETTINGS = ("resource_floor", "margin", "exploration_floor", "minimum_value_usd")


def read_results(folder: Path) -> ValueRun:
    """The run in ``folder`` (its scientific folder), read back from its package."""

    folder, run_id = sheet_package.run_folder(
        Path(folder), "interpretation.deposit-value", "Operation_Facts.json"
    )
    package = folder / FOLDER
    facts_files = sorted(package.glob("*_Deposit_Value_Facts.json"))
    if len(facts_files) != 1:
        raise ValueError(f"{package} holds {len(facts_files)} deposit-value facts files, not 1")

    def table(name: str) -> pd.DataFrame:
        # A run with no body writes its body table without columns.
        try:
            return pd.read_csv(package / "tables" / f"{name}.csv")
        except pd.errors.EmptyDataError:
            return pd.DataFrame()

    targets = [
        frame.assign(kind=kind)
        for kind, name in (("area", "area_values"), ("body", "body_values"))
        if not (frame := table(name)).empty
    ]
    return ValueRun(
        folder=folder,
        run_id=run_id,
        facts=json.loads(facts_files[0].read_text(encoding="utf-8")),
        targets=pd.concat(targets, ignore_index=True) if targets else pd.DataFrame(),
        target_types=table("target_types"),
        economic_inputs=table("economic_inputs"),
    )
