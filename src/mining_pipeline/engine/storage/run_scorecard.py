"""``runs freeze-benchmark`` and ``runs scorecard``: the deposit hypotheses' validation scorecard
read from sealed runs.

A licence's benchmark declaration (local, beside its other configuration) names the approved
baseline runs (a deposit-maps run, a deposit-hypotheses run and the deposit check made on it),
the dataset each drilled hole belongs to and, optionally, the cost of a metre drilled.
``freeze`` reads the baseline runs through their verified seals and writes one frozen record:
the populations (:class:`~mining_pipeline.core.interpretation.hypotheses_scorecard.Series`), each
unit's label with its source, the places holes are grouped into, the baseline's predictions, its
leading models, the runs' identities and the digest of the scorecard's settings. ``score`` reads
candidate runs the same way, scores them on the frozen units (the fixed population) and writes
``scorecard.csv``, ``scorecard.json`` and ``scorecard.md`` into a new or empty folder: every
metric of the baseline and the candidate with its interval and their paired difference, what
cannot be measured and why, and the frozen benchmark's regression check (R2): which predictions,
leading models and refutations changed beyond ``runs compare``'s tolerance.

The populations: the deposit maps' drilled places, scored by each model's map and labelled by
core pXRF over the maps' declared cuts; the same places scored by the deposit hypotheses' area
holding each hole; and the deposit check's holes, each kind of evidence it logged scored by the
probability the prediction (licence priors, area or body) gave the level shown. The check's
holes are grouped into places by the deposit maps' rule (``deposit_map_validation.
drilled_places``) on samples of their straight traces at the maps' cell size, joined with the
maps' own places. Nothing is written inside a run.

An independent or prospective dataset is scored only under the frozen validation protocol
(``validation_protocol``; audit VAL-06 and VAL-11): its one primary endpoint over the deposit
maps' places, grouped into independence groups, against its matched-coverage null, and every
other metric is refused on it. The frozen benchmark records the protocol in force, and a
dataset is refused under a protocol that is unsigned, unregistered or changed since, or under
a benchmark frozen with another; a prospective hole started before the protocol's freeze is
refused too. Development holes are scored as before, and their independence groups are reported
for information.
"""

from __future__ import annotations

import csv
import io
import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.fingerprints import sha256_bytes, sha256_json
from mining_pipeline.core.datasets.renamed_keys import current_text
from mining_pipeline.core.datasets.value_comparison import Rules, Tolerance, compare_tables
from mining_pipeline.core.interpretation import hypotheses_scorecard as card
from mining_pipeline.core.interpretation import validation_protocol as protocols
from mining_pipeline.core.interpretation.deposit_map_validation import SCORES
from mining_pipeline.engine.storage.run_comparison import SealedRun, read_sealed_run
from mining_pipeline.engine.storage.run_storage import ProcessLock

__all__ = [
    "BenchmarkDeclaration",
    "FROZEN_SCHEMA",
    "freeze",
    "read_frozen",
    "score",
    "write_scorecard",
]

FROZEN_SCHEMA = "mining-pipeline.hypotheses-benchmark-frozen.v1"
MAPS, HYPOTHESES, CHECK = (
    "interpretation.deposit-maps",
    "interpretation.deposit-hypotheses",
    "drilling.deposit-check",
)
#: Inputs a run reads only to test itself, never to predict: the deposit maps' drilled test.
VALIDATION_INPUTS = {MAPS: ("database_run",)}
#: The levels of the deposit check's predictions, from the most specific; a unit whose own
#: prediction the candidate lacks falls back to the next.
CHECK_LEVELS = ("body", "area", "licence priors")
#: Samples along each hole's straight trace in plan when its holes are grouped into places.
TRACE_SAMPLES = 101
#: Recent holes are labelled from the drilling database's core pXRF and logs; historical holes
#: from the register's laboratory assays and free-text logs. A series holding both says so.
SOURCES = {
    "recent": "core pXRF (reference scale) and the geologists' logs of the drilling database",
    "historical": "the historical register's laboratory assays and free-text logs",
}


class Roles(BaseModel):
    """The dataset of each drilled hole (``hypotheses_scorecard.ROLES``): ``default`` for every
    hole, ``holes`` naming the exceptions, and why (``basis``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    default: str
    holes: dict[str, str] = Field(default_factory=dict)
    basis: str = Field(min_length=1)

    def of(self, hole: str) -> str:
        role = self.holes.get(hole, self.default)
        if role not in card.ROLES:
            raise ValueError(f"{hole}: {role!r} is not a dataset ({', '.join(card.ROLES)})")
        return role


class Independent(BaseModel):
    """The method frozen for the independent holes before they are read (``frozen_method``, a
    method digest the scorecard reports), and its basis."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    frozen_method: str | None = None
    basis: str = ""


class Cost(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    value: float = Field(gt=0)
    unit: str
    basis: str = Field(min_length=1)


class Baseline(BaseModel):
    """The approved baseline's run folders (relative to the declaration or absolute) and why
    they are the approved ones."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    maps_run: str | None = None
    hypotheses_run: str | None = None
    check_run: str | None = None
    approved: str = Field(min_length=1)


class AcquisitionGroup(BaseModel):
    """Holes whose labels share their acquisition (logged, sampled or assayed in one batch, or
    placed on one survey), which the validation protocol joins into one independence group,
    and why."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    holes: tuple[str, ...] = Field(min_length=2)
    basis: str = Field(min_length=1)


class BenchmarkDeclaration(BaseModel):
    """A licence's benchmark (``config/validation/<licence>_hypotheses_benchmark.json``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_: str = Field(alias="schema", pattern=r"^mining-pipeline\.hypotheses-benchmark\.v1$")
    name: str = Field(min_length=1)
    licence: str = Field(min_length=1)
    baseline: Baseline
    roles: Roles
    independent: Independent = Field(default_factory=Independent)
    cost_per_metre: Cost | None = None
    acquisition_groups: dict[str, AcquisitionGroup] = Field(default_factory=dict)


@dataclass(frozen=True)
class Side:
    """One side's runs, read through their verified seals."""

    maps: SealedRun | None = None
    hypotheses: SealedRun | None = None
    check: SealedRun | None = None


def _read(path: str | Path | None, workflow: str, base: Path | None = None) -> SealedRun | None:
    if path is None:
        return None
    folder = Path(path) if base is None or Path(path).is_absolute() else base / path
    return read_sealed_run(folder, workflow)


def _facts(folder: Path) -> dict[str, Any]:
    path = folder / "Operation_Facts.json"
    return json.loads(path.read_text("utf-8")) if path.is_file() else {}


def _inputs(facts: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    found = []
    for key, value in (facts.get("sealed_run_inputs") or {}).items():
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, dict) and item.get("run_id"):
                found.append((key, item))
    return found


def identity(run: SealedRun) -> dict[str, Any]:
    """A run's methodology identity: its id and operation, when it ran, the digests of its
    manifest, its operation's code, the methodology contract and the specification it ran on
    (``Operation_Native_Spec.json``, with every value read over the processing standard), and
    of every configuration and methodology file it bound (the catalogue, the mineral-systems
    library, the priors), each by its path below ``config/``: two files of one name in
    different folders are two files."""

    ident = run.manifest.execution_identity or {}
    bound = {}
    for snapshot in run.manifest.input_snapshots:
        for entry in snapshot.entries:
            path = str(entry.configured_path).replace("\\", "/")
            if "/config/" in path and path.endswith(".json") and entry.sha256:
                bound[path.rsplit("/config/", 1)[-1]] = entry.sha256
    try:
        native = run.scientific / "Operation_Native_Spec.json"
    except ValueError:
        native = None
    return {
        "run_id": run.run_id,
        "workflow": run.workflow,
        "started_at": run.manifest.started_at,
        "finished_at": run.manifest.finished_at,
        "manifest_sha256": sha256_bytes((run.path / "run_manifest.json").read_bytes()),
        "workflow_code_sha256": ident.get("workflow_code_sha256"),
        "code_version": ident.get("code_version"),
        "methodology_contract_sha256": ident.get("methodology_contract_sha256"),
        "native_specification_sha256": sha256_bytes(native.read_bytes())
        if native is not None and native.is_file()
        else None,
        "bound_configuration_sha256": dict(sorted(bound.items())),
    }


#: What a method's digest is made of: every part of a prediction run's identity that can change
#: what it predicts. Its id, times and manifest are not: they change with every run.
METHOD_PARTS = (
    "workflow",
    "workflow_code_sha256",
    "methodology_contract_sha256",
    "native_specification_sha256",
    "bound_configuration_sha256",
)


def _method(identities: list[dict[str, Any]]) -> str:
    """A digest of the prediction runs' complete identity (:data:`METHOD_PARTS`): their code,
    the methodology contract, the specification each ran on and the configuration they bound,
    so that changing any setting that changes a prediction changes the method. It is what an
    independent dataset's frozen method is compared with."""

    return sha256_json(
        [
            [item.get(part) for part in METHOD_PARTS]
            for item in sorted(identities, key=lambda item: item["workflow"])
        ]
    )


def _lineage(folder: Path) -> tuple[dict[str, list[tuple[str, str]]], list[str]]:
    """Each run's sealed inputs (input name, run id) from ``folder``'s run up through every run
    it read, and the runs whose records could not be read (their lineage stays unchecked)."""

    found: dict[str, list[tuple[str, str]]] = {}
    unread: list[str] = []
    stack = [(folder, None)]
    while stack:
        current, run_id = stack.pop()
        facts = _facts(current)
        if not facts:
            if run_id:
                unread.append(run_id)
            continue
        own = run_id or current.parents[2].name
        found[own] = [(key, item["run_id"]) for key, item in _inputs(facts)]
        for _, item in _inputs(facts):
            if item["run_id"] not in found and item.get("path"):
                stack.append((Path(item["path"]), item["run_id"]))
    return found, sorted(set(unread))


def _database(folder: Path) -> tuple[SealedRun, pd.DataFrame]:
    """The drilling database run a maps or check run read, sealed, and its collars."""

    from mining_pipeline.core.drilling.database_run import read_run

    entry = dict(_inputs(_facts(folder))).get("database_run")
    if entry is None:
        raise ValueError(f"{folder} read no drilling database run")
    scientific = Path(entry["path"])
    run = read_sealed_run(scientific.parents[2])
    return run, read_run(scientific).table("Collars")


def _starts(collars: pd.DataFrame) -> dict[str, str | None]:
    """Each hole's recorded start of drilling (ISO), ``None`` where the collar sheet gives
    none."""

    found = {}
    for hole, value in zip(collars["hole_id"].astype(str), collars.get("started", pd.Series(
            [None] * len(collars))), strict=True):  # fmt: skip
        date = _date(value)
        found[hole] = date.isoformat() if date else None
    return found


def _date(value: Any) -> datetime | None:
    if value is None or (isinstance(value, float) and np.isnan(value)) or value == "":
        return None
    found = pd.Timestamp(value)
    if pd.isna(found):
        return None
    return (found.tz_localize(UTC) if found.tzinfo is None else found).to_pydatetime()


def _role(holes: list[str], roles: Roles) -> str:
    found = {roles.of(hole) for hole in holes}
    if len(found) != 1:
        raise ValueError(f"the holes of one place belong to several datasets: {sorted(found)}")
    return found.pop()


def _maps_series(run: SealedRun, roles: Roles, cost: bool) -> tuple[list[card.Series], dict]:
    """The deposit maps' drilled places, one series per tested model and score."""

    folder = run.scientific
    record = json.loads((folder / "Deposit_Maps.json").read_text("utf-8"))
    test = record.get("validation") or {}
    places = test.get("places") or []
    if not places:
        raise ValueError(f"{run.run_id} tested its maps on no drilled hole")
    database, collars = _database(folder)
    lengths = dict(zip(collars["hole_id"].astype(str), collars["length_m"].astype(float),
                       strict=True))  # fmt: skip
    starts = _starts(collars)
    spec = json.loads((folder / "Operation_Native_Spec.json").read_text("utf-8"))
    provenance = {
        "label_run": identity(database),
        "read_by": run.run_id,
        "rule": test.get("rule"),
        "minimum_intersection_m": test.get("minimum_intersection_m"),
        "composite_m": test.get("composite_m"),
        "cuts_ppm": (spec.get("validation") or {}).get("mineralised"),
        "depth": f"from {record['grid'].get('depth_from_m')} m to {record['grid'].get('depth_to_m')} m below each collar",
        "sources": [SOURCES["recent"]],
    }
    started = _date(run.manifest.started_at)
    known = _date(database.manifest.started_at)
    models = {
        item["model"]: item["elements"]
        for item in test.get("results") or []
        if item.get("elements")
    }
    series = []
    for model, elements in models.items():
        for score in SCORES:
            rows = []
            for place in places:
                label = place.get(f"reaches:{model}")
                if label is None:
                    continue
                holes = [str(hole) for hole in place["holes"]]
                rows.append(
                    {
                        "unit": place["place"],
                        "group": place["place"],
                        "holes": "; ".join(holes),
                        "role": _role(holes, roles),
                        "label": bool(label),
                        "label_source": "recent",
                        "score": float(place[f"{score}:{model}"]),
                        "abstained": int(place.get("intervals_scored", 0)) == 0,
                        "retrospective": known is None or started is None or started > known,
                        "cost": sum(lengths.get(hole, np.nan) for hole in holes),
                        "started": min((s for h in holes if (s := starts.get(h))), default=None),
                    }
                )
            series.append(
                card.Series(
                    "deposit maps",
                    f"{model} · {score}",
                    "core_pxrf_cut",
                    "log10_support_ratio",
                    pd.DataFrame(rows),
                    {**provenance, "elements": elements},
                    has_cost=cost,
                )
            )
    leading = {}
    keys = [key for key in places[0] if key.startswith("against_others:")]
    for place in places:
        values = {key.split(":", 1)[1]: place[key] for key in keys}
        leading[place["place"]] = max(values, key=lambda key: values[key]) if values else None
    return series, {"leading": leading, "cell_m": record["grid"]["cell_m"], "epsg": record["epsg"]}


def _check(run: SealedRun):
    from mining_pipeline.products.deposit_check import read_results

    return read_results(run.scientific)


def _hypotheses(run: SealedRun):
    from mining_pipeline.products.deposit_hypotheses import read_results

    return read_results(run.scientific)


def _hole_areas(check) -> dict[str, str]:
    rows = check.verdicts[check.verdicts["prediction_kind"] == "area"]
    return dict(zip(rows["hole_id"].astype(str), rows["prediction"].astype(str), strict=True))


def _area_series(
    hypotheses: SealedRun, check: SealedRun, maps: list[card.Series]
) -> tuple[list[card.Series], dict]:
    """The deposit maps' places scored by the deposit hypotheses' area holding each hole (the
    mean over a place's holes); a hole in no area of the run falls back to the licence's
    priors (a support ratio of one, the prior's weight) and a place none of whose holes lies in
    an area is an abstention."""

    run, checked = _hypotheses(hypotheses), _check(check)
    if checked.hypotheses_run != run.run_id:
        raise ValueError(
            f"{check.run_id} checked {checked.hypotheses_run}, not {run.run_id}: give the check "
            "made on the hypotheses run"
        )
    areas = _hole_areas(checked)
    known = _date(_database(check.scientific)[0].manifest.started_at)
    started = _date(hypotheses.manifest.started_at)
    retrospective = known is None or started is None or started > known
    table = run.rankings[run.rankings["kind"] == "area"]
    priors = {str(row["model"]): float(row["prior"]) for _, row in table.iterrows()}
    series = []
    for item in maps:
        if not item.name.endswith(f"· {SCORES[0]}"):
            continue
        model = item.name.split(" · ")[0]
        rows = table[table["model"] == model]
        factor = dict(zip(rows["target"], np.log10(rows["support_ratio_vs_barren"]), strict=True))
        weight = dict(zip(rows["target"], rows["relative_weight"], strict=True))
        for name, values, fallback, kind in (
            (
                "area log10 weighted support ratio against barren ground",
                factor,
                0.0,
                "log10_support_ratio",
            ),
            ("area relative weight", weight, priors.get(model, np.nan), "relative_weight"),
        ):
            units = item.units.drop(columns=["score", "abstained", "retrospective"]).copy()
            scores, held = [], []
            for holes in units["holes"]:
                found = [values[areas[h]] for h in holes.split("; ") if areas.get(h) in values]
                scores.append(float(np.mean(found)) if found else fallback)
                held.append(not found)
            units["score"], units["abstained"] = scores, held
            units["retrospective"] = retrospective
            series.append(
                card.Series("deposit hypotheses", f"{model} · {name}", "core_pxrf_cut", kind,
                            units, item.provenance, item.has_cost)
            )  # fmt: skip
    leading = {
        f"{row['kind']}:{row['target']}": str(row["model"])
        for _, row in run.rankings[run.rankings["rank"] == 1].iterrows()
    }
    return series, {"leading": leading}


def _check_places(checked, maps: dict | None, epsg: int | None, cell_m: float) -> dict[str, str]:
    """Each checked hole's place: holes joined where their straight traces' samples share the
    maps' cells (``drilled_places``), or where the maps joined them."""

    import shapely

    from mining_pipeline.core.interpretation.deposit_map_validation import drilled_places
    from mining_pipeline.core.interpretation.deposit_maps import MapGrid

    traces = checked.traces
    fractions = np.linspace(0.0, 1.0, TRACE_SAMPLES)
    rows = []
    for hole, line in zip(traces["hole_id"].astype(str), traces.geometry, strict=True):
        points = shapely.line_interpolate_point(line, fractions, normalized=True)
        rows += [{"hole_id": hole, "easting": p.x, "northing": p.y} for p in points]
    samples = pd.DataFrame(rows)
    holes = sorted(set(checked.verdicts["hole_id"].astype(str)))
    parent = {hole: hole for hole in holes}

    def root(hole: str) -> str:
        while parent[hole] != hole:
            hole = parent[hole]
        return hole

    def join(members) -> None:
        members = [hole for hole in members if hole in parent]
        for hole in members[1:]:
            parent[root(hole)] = root(members[0])

    if len(samples):
        west, east = samples["easting"].min() - cell_m, samples["easting"].max() + cell_m
        south, north = samples["northing"].min() - cell_m, samples["northing"].max() + cell_m
        frame = shapely.box(west, south, east, north)
        grid = MapGrid.over(frame, cell_m, int(epsg or 0))
        for members in drilled_places(samples, grid):
            join(list(members))
    for members in (maps or {}).values():
        join(list(members))
    groups: dict[str, list[str]] = {}
    for hole in holes:
        groups.setdefault(root(hole), []).append(hole)
    return {hole: " + ".join(members) for members in groups.values() for hole in members}


def _check_series(
    check: SealedRun, roles: Roles, places: dict[str, str], started: datetime | None
) -> tuple[list[card.Series], dict]:
    """The deposit check's holes, one series per level of prediction: each kind of evidence a
    hole showed, scored by the probability the prediction gave the level shown."""

    checked = _check(check)
    folder = check.scientific
    table = checked.table("evidence_verdicts")
    campaigns = dict(zip(checked.verdicts["hole_id"].astype(str),
                         checked.verdicts["campaign"].astype(str), strict=False))  # fmt: skip
    database, collars = _database(folder)
    known = _date(database.manifest.started_at)
    starts = _starts(collars)
    stretch = checked.facts.get("body_stretch")
    series = []
    for level in CHECK_LEVELS:
        rows = []
        for _, row in table[table["prediction_kind"] == level].iterrows():
            hole = str(row["hole_id"])
            shown = str(row["observed"]).split(" or ")
            campaign = campaigns.get(hole, "recent")
            rows.append(
                {
                    "unit": f"{hole} · {row['evidence']} · {row['prediction']}",
                    "group": places.get(hole, hole),
                    "holes": hole,
                    "role": roles.of(hole),
                    "observed": str(row["observed"]),
                    "label_source": campaign,
                    "p_observed": float(row["p_observed"]),
                    "p_mode": float(row["p_mode"]),
                    "mode_observed": float(row["predicted_mode"] in shown) if len(shown) == 1
                    else np.nan,
                    "abstained": False,
                    "started": starts.get(hole),
                    "retrospective": campaign == "historical" or known is None
                    or started is None or started > known,
                }
            )  # fmt: skip
        if rows:
            units = pd.DataFrame(rows)
            sources = sorted({SOURCES[name] for name in units["label_source"]})
            series.append(
                card.Series(
                    "deposit check",
                    f"logged levels · {level}",
                    "logged_level",
                    "level_probability",
                    units,
                    {
                        "label_run": identity(database),
                        "read_by": check.run_id,
                        "historical_register": (checked.facts.get("historical") or {}).get(
                            "register"
                        ),
                        "sources": sources,
                        "mixed_sources": len(sources) > 1,
                        "support": (
                            "the stretches of the hole that could lie inside the body (the "
                            "check's body_stretch), not the hole's whole length"
                            if level == "body" and stretch
                            else "the hole's whole length"
                        ),
                    },
                )
            )
    leading = dict(zip(checked.verdicts["hole_id"].astype(str),
                       checked.verdicts["hole_top"].astype(str), strict=False))  # fmt: skip
    falsified = (_facts(folder).get("result") or {}).get("falsified") or {}
    return series, {
        "leading": leading,
        "falsified": falsified,
        "hypotheses_run": checked.hypotheses_run,
    }


def _side_series(
    side: Side,
    roles: Roles,
    cost: bool,
    places: dict[str, str] | None = None,
    frozen: list[card.Series] | None = None,
) -> tuple[list[card.Series], dict[str, Any]]:
    """One side's series. A candidate is given the frozen ones: its deposit hypotheses are then
    read at the frozen places whatever places its own maps run drew."""

    series: list[card.Series] = []
    record: dict[str, Any] = {}
    maps: list[card.Series] = []
    if side.maps is not None:
        maps, record["maps"] = _maps_series(side.maps, roles, cost)
        series += maps
    if frozen is not None:
        maps = [item for item in frozen if item.source == "deposit maps"]
    if side.hypotheses is not None:
        if side.check is None or not maps:
            raise ValueError("the deposit hypotheses are scored at the maps' places through the "
                             "check made on them: give the maps and check runs too")  # fmt: skip
        found, record["hypotheses"] = _area_series(side.hypotheses, side.check, maps)
        series += found
    if side.check is not None:
        if places is None:
            checked = _check(side.check)
            joined = {
                unit: units.split("; ")
                for item in maps[:1]
                for unit, units in zip(item.units["unit"], item.units["holes"], strict=True)
            }
            grid = record.get("maps") or {}
            places = _check_places(
                checked,
                joined,
                grid.get("epsg") or checked.traces.crs.to_epsg(),
                float(grid.get("cell_m") or _standard_cell()),
            )
        record["check_places"] = places
        started = _date(side.hypotheses.manifest.started_at) if side.hypotheses else None
        found, record["check"] = _check_series(side.check, roles, places, started)
        series += found
    return series, record


def _standard_cell() -> float:
    from mining_pipeline.core.processing_standard import operation_standard

    return float(operation_standard(MAPS)["specification"]["grid"]["cell_m"])


def _leakage(side: Side) -> list[str]:
    """Each prediction run that read the drilling database its labels come from, and each run
    whose lineage could not be read to tell."""

    found = []
    for run in (side.maps, side.hypotheses):
        if run is None:
            continue
        folder = run.scientific
        labels = side.check or side.maps
        if labels is None:
            continue
        database = dict(_inputs(_facts(labels.scientific))).get("database_run")
        if database is None:
            continue
        lineage, unread = _lineage(folder)
        reason = card.label_source_refusal(
            lineage, run.run_id, database["run_id"], VALIDATION_INPUTS.get(run.workflow, ())
        )
        if reason:
            found.append(f"{run.run_id}: {reason}")
        if unread:
            found.append(f"{run.run_id}: lineage not read beyond {', '.join(unread)} (unchecked)")
    return found


def _frame_record(frame: pd.DataFrame) -> list[dict[str, Any]]:
    # Python's own floats keep every digit; a missing value is written as null.
    held = frame.astype(object).where(frame.notna(), None)
    return [{str(key): value for key, value in row.items()} for row in held.to_dict("records")]


def freeze(declaration_path: Path, output: Path) -> dict[str, Any]:
    """Read the declaration's baseline runs and write the frozen benchmark to ``output`` (a new
    file); returns its record."""

    from mining_pipeline.strict_json import load_json

    declaration_path = Path(declaration_path)
    if Path(output).exists():
        raise ValueError(f"{output} exists: a frozen benchmark is never written over")
    raw = load_json(declaration_path)
    declaration = BenchmarkDeclaration.model_validate(raw)
    settings, digest = card.load_settings()
    protocol, protocol_digest = protocols.load_protocol()
    base = declaration_path.parent
    side = Side(
        _read(declaration.baseline.maps_run, MAPS, base),
        _read(declaration.baseline.hypotheses_run, HYPOTHESES, base),
        _read(declaration.baseline.check_run, CHECK, base),
    )
    leaks = [item for item in _leakage(side) if "(unchecked)" not in item]
    if leaks:
        raise ValueError("the baseline read its own labels: " + "; ".join(leaks))
    series, record = _side_series(side, declaration.roles, declaration.cost_per_metre is not None)
    content = {
        "schema": FROZEN_SCHEMA,
        "frozen_at": datetime.now(UTC).isoformat(),
        "declaration": raw,
        "declaration_sha256": sha256_bytes(declaration_path.read_bytes()),
        "settings": {"file": card.SETTINGS_FILE, "version": settings.version, "sha256": digest},
        "protocol": protocols.record(protocol, protocol_digest),
        "tolerance": {"absolute": Tolerance().absolute, "relative": Tolerance().relative},
        "baseline": {
            name: identity(run)
            for name, run in (
                ("maps", side.maps),
                ("hypotheses", side.hypotheses),
                ("check", side.check),
            )
            if run is not None
        },  # fmt: skip
        "method": _method([identity(run) for run in (side.maps, side.hypotheses) if run]),
        "record": record,
        "series": [
            {
                "source": item.source,
                "name": item.name,
                "label_kind": item.label_kind,
                "prediction_kind": item.prediction_kind,
                "provenance": item.provenance,
                "has_cost": item.has_cost,
                "units": _frame_record(item.units),
            }
            for item in series
        ],
        "lineage_warnings": _leakage(side),
    }
    frozen = {"content": content, "content_sha256": sha256_json(content)}
    atomic_bytes(Path(output), json.dumps(frozen, indent=1, ensure_ascii=False).encode("utf-8"))
    return frozen


def read_frozen(path: Path) -> dict[str, Any]:
    """A frozen benchmark, its checksum verified and its settings those in use."""

    frozen = json.loads(Path(path).read_text("utf-8"))
    content = frozen.get("content") or {}
    if content.get("schema") != FROZEN_SCHEMA:
        raise ValueError(f"{path} is not a frozen benchmark ({FROZEN_SCHEMA})")
    if sha256_json(content) != frozen.get("content_sha256"):
        raise ValueError(f"{path} was changed after it was frozen: its checksum differs")
    _, digest = card.load_settings()
    if content["settings"]["sha256"] != digest:
        raise ValueError(
            f"{path} was frozen under other scorecard settings ({content['settings']['sha256'][:12]}"
            f" against {digest[:12]}): the settings must be written before the results are seen, "
            "so freeze the benchmark again to change them"
        )
    return content


def _frozen_series(content: dict[str, Any]) -> list[card.Series]:
    # A benchmark frozen before a quantity was renamed names it, in its series and their kind of
    # prediction, under the old words; the file stays as frozen and is read under the current.
    return [
        card.Series(item["source"], current_text(item["name"]), item["label_kind"],
                    current_text(item["prediction_kind"]), pd.DataFrame(item["units"]),
                    item["provenance"], item["has_cost"])
        for item in content["series"]
    ]  # fmt: skip


def _fixed(base: card.Series, found: list[card.Series]) -> pd.DataFrame:
    """The candidate's units on the baseline's population, in its order. A unit the candidate
    lacks takes its fallback and is an abstention: a check unit the next level's prediction of
    the same hole and evidence, a place a support ratio of one (or the prior's weight)."""

    units = base.units
    same = {item.name: item for item in found if item.source == base.source}
    candidate = same.get(base.name)
    if candidate is None:
        if base.source != "deposit check":
            raise ValueError(f"the candidate has no series {base.source}: {base.name}")
        candidate = card.Series(base.source, base.name, base.label_kind, base.prediction_kind,
                                units.iloc[0:0].copy())  # fmt: skip
    rows = candidate.units.set_index("unit")
    out = []
    for _, unit in units.iterrows():
        if unit["unit"] in rows.index:
            row = rows.loc[unit["unit"]]
            out.append({**unit.to_dict(), **{key: row[key] for key in row.index
                                             if key not in ("group", "role")}})  # fmt: skip
            continue
        fallback = None
        if base.source == "deposit check":
            hole, evidence = unit["unit"].split(" · ")[:2]
            level = base.name.split(" · ")[1]
            # A body renumbered or redrawn still predicts the hole at its own level: the
            # candidate's body the hole crosses stands for the baseline's.
            same_level = candidate.units[
                candidate.units["unit"].str.startswith(f"{hole} · {evidence} · ")
            ]
            if len(same_level):
                row = same_level.iloc[0]
                out.append(
                    {
                        **unit.to_dict(),
                        **{
                            key: row[key]
                            for key in row.index
                            if key not in ("unit", "group", "role")
                        },
                    }
                )
                continue
            for lower in CHECK_LEVELS[CHECK_LEVELS.index(level) + 1 :]:
                other = same.get(f"logged levels · {lower}")
                if other is None:
                    continue
                match = other.units[other.units["unit"].str.startswith(f"{hole} · {evidence} · ")]
                if len(match):
                    fallback = match.iloc[0].to_dict()
                    break
        row = {**unit.to_dict(), "abstained": True}
        if fallback is not None:
            row.update({key: fallback[key] for key in ("observed", "p_observed", "p_mode",
                                                       "mode_observed")})  # fmt: skip
        elif "score" in row:
            row["score"] = 0.0 if base.prediction_kind == "log10_support_ratio" else np.nan
        else:
            row["p_observed"], row["p_mode"] = np.nan, np.nan
        out.append(row)
    return pd.DataFrame(out, columns=units.columns)


def _interval(value) -> str:
    return "" if not value else f"{value[0]:.3g} to {value[1]:.3g}"


#: The prediction run whose finish dates a series' predictions: the maps predict their own
#: places; the deposit hypotheses predict their areas and the check's levels.
PREDICTED_BY = {
    "deposit maps": "maps",
    "deposit hypotheses": "hypotheses",
    "deposit check": "hypotheses",
}


def _role_guards(
    base: card.Series,
    *,
    frozen_method: str | None,
    method: str,
    looks: list[card.Look],
    identities: dict[str, dict[str, Any]],
    lineage: list[str],
    protocol: protocols.Protocol | None = None,
    protocol_refusal: str | None = None,
) -> dict[str, str | None]:
    """Why each dataset of ``base`` other than development cannot be read by the candidate,
    ``None`` where it can, decided before any label is read. An independent dataset needs the
    frozen method (``hypotheses_scorecard.independent_refusal``); a prospective one needs the
    series' own prediction run (:data:`PREDICTED_BY`) finished before each hole was started;
    both need a lineage that was read in full and the frozen validation protocol
    (``protocol_refusal``, ``validation_protocol.refusal``), and a prospective hole started
    before the protocol's freeze is refused. A prediction whose lineage reaches the run its
    labels come from is refused in every dataset (``label_source_refusal``)."""

    read = [item for item in lineage if "(unchecked)" not in item]
    if read:
        reason = "the prediction read the run its labels come from: " + "; ".join(read)
        return dict.fromkeys(base.units["role"], reason)
    leaked = "; ".join(lineage)
    finished = _date((identities.get(PREDICTED_BY[base.source]) or {}).get("finished_at"))
    guards: dict[str, str | None] = {}
    for role in dict.fromkeys(base.units["role"]):
        if role == "development":
            guards[role] = None
            continue
        if protocol is None or protocol_refusal is not None:
            guards[role] = protocol_refusal or "no validation protocol is in force"
            continue
        if role == "independent":
            reason = card.independent_refusal(frozen_method, method, looks)
        else:
            mine = base.units["role"] == role
            reasons = (
                {card.prospective_refusal(finished, _date(start))
                 for start in base.units.loc[mine, "started"]}
                if "started" in base.units
                else {card.prospective_refusal(finished, None)}
            )  # fmt: skip
            frozen_on = datetime.combine(protocol.frozen_on, datetime.min.time(), UTC)
            early = sorted(
                str(start)[:10]
                for start in base.units.loc[mine, "started"]
                if "started" in base.units and (when := _date(start)) and when < frozen_on
            )
            if early:
                reasons.add(
                    f"{len(early)} of its holes were started before the validation protocol was "
                    f"frozen on {protocol.frozen_on:%Y-%m-%d} (from {early[0]}), so it could have "
                    "been written knowing them"
                )
            reason = "; ".join(sorted(filter(None, reasons))) or None
        if reason is None and leaked:
            reason = f"the prediction's lineage was not read in full: {leaked}"
        guards[role] = reason
    return guards


def score(
    frozen_path: Path, *, maps: Path | None = None, hypotheses: Path | None = None,
    check: Path | None = None,
) -> dict[str, Any]:  # fmt: skip
    """The scorecard of the candidate runs against the frozen benchmark.

    Every dataset's guard (:func:`_role_guards`) is decided before any label is read, and a
    refused dataset's units enter nothing: no metric, regression check, calibration table,
    leading-model change or refutation. A reading of the independent dataset is logged before
    its labels are read, so a reading that fails part way is still on record."""

    content = read_frozen(frozen_path)
    declaration = BenchmarkDeclaration.model_validate(content["declaration"])
    settings, digest = card.load_settings()
    protocol, protocol_digest = protocols.load_protocol()
    protocol_refusal = protocols.refusal(protocol, protocol_digest, content.get("protocol"))
    tolerance = Tolerance(**content["tolerance"])
    side = Side(_read(maps, MAPS), _read(hypotheses, HYPOTHESES), _read(check, CHECK))
    identities = {name: identity(run) for name, run in (("maps", side.maps),
                  ("hypotheses", side.hypotheses), ("check", side.check)) if run}  # fmt: skip
    method = _method([identities[name] for name in ("maps", "hypotheses") if name in identities])
    lineage = _leakage(side)
    given = {"deposit maps": side.maps, "deposit hypotheses": side.hypotheses,
             "deposit check": side.check}  # fmt: skip
    frozen_series = _frozen_series(content)
    base_series = [item for item in frozen_series if given.get(item.source) is not None]
    looks_path = Path(str(frozen_path) + ".looks.json")
    # The looks are read, judged and extended under one lock, so two scorecards run at once
    # cannot both find the independent dataset unread, nor lose each other's look.
    with ProcessLock(Path(str(frozen_path) + ".looks.lock"), {"purpose": "scorecard looks"}):
        looks = [card.Look(**item) for item in json.loads(looks_path.read_text("utf-8"))] if (
            looks_path.is_file()) else []  # fmt: skip
        guards = {
            (base.source, base.name): _role_guards(
                base, frozen_method=declaration.independent.frozen_method, method=method,
                looks=looks, identities=identities, lineage=lineage, protocol=protocol,
                protocol_refusal=protocol_refusal,
            )
            for base in base_series
        }  # fmt: skip
        if any(found.get("independent", "refused") is None for found in guards.values()):
            looks.append(card.Look(datetime.now(UTC).isoformat(), method,
                                   protocol=protocol_digest))  # fmt: skip
            atomic_bytes(looks_path, json.dumps([look.__dict__ for look in looks]).encode("utf-8"))
    refused_holes = {
        hole
        for base in base_series
        for role, reason in guards[(base.source, base.name)].items()
        if reason is not None
        for holes in base.units.loc[base.units["role"] == role, "holes"]
        for hole in str(holes).split("; ")
    }
    places = (content["record"] or {}).get("check_places")
    found, record = _side_series(side, declaration.roles, declaration.cost_per_metre is not None,
                                 places, frozen_series)  # fmt: skip
    rows: list[dict[str, Any]] = []
    regression: list[dict[str, Any]] = []
    calibration: list[dict[str, Any]] = []
    for base in base_series:
        guard_of = guards[(base.source, base.name)]
        open_roles = [role for role, why in guard_of.items() if why is None]
        admitted = base.units["role"].isin(open_roles).to_numpy(bool)
        candidate_units = _fixed(base, found)
        quantities, shape = compare_tables(
            base.units.loc[admitted, _compared(base.units)].reset_index(drop=True),
            candidate_units.loc[admitted, _compared(base.units)].reset_index(drop=True),
            Rules(tolerance=tolerance),
        )
        regression.append({
            "source": base.source, "series": base.name,
            "changed": {item.name: item.changed for item in quantities if item.changed},
            "shape": shape,
        })  # fmt: skip
        if base.label_kind == "logged_level":
            for role_units, name in ((base.units, "baseline"), (candidate_units, "candidate")):
                kept = role_units[admitted]
                known = kept[kept["mode_observed"].notna()]
                calibration.append({
                    "series": base.name, "run": name,
                    "table": _calibration(known, settings.calibration_bins),
                })  # fmt: skip
        for role in card.ROLES:
            mine = base.units["role"] == role
            if not mine.any():
                continue
            guard = guard_of[role]
            for metric in settings.metrics():
                if metric.form != card.LABEL_KINDS[base.label_kind].form:
                    continue
                common = {
                    "objective": card.OBJECTIVES[metric.objective], "metric": metric.name,
                    "source": base.source, "series": base.name, "role": role,
                    "label_kind": base.label_kind, "prediction_kind": base.prediction_kind,
                    "label_sources": "; ".join(base.provenance.get("sources") or []),
                    "mixed_label_sources": bool(base.provenance.get("mixed_sources")),
                    "grouping": "places (deposit_map_validation.drilled_places)",
                }  # fmt: skip
                reason = (
                    guard
                    or (
                        f"{metric.name} is not the endpoint of the frozen validation protocol "
                        f"{protocol.version} ({protocol.endpoint.name}), the one measure scored on "
                        f"the {role} dataset"
                        if role in protocol.applies_to
                        else None
                    )
                    or card.refusal(
                        metric, base.label_kind, base.prediction_kind, has_cost=base.has_cost
                    )
                )
                if reason:
                    rows.append({**common, "status": "refused", "reason": reason})
                    continue
                paired = card.compare(
                    metric, base.units[mine].reset_index(drop=True),
                    candidate_units[mine.to_numpy()].reset_index(drop=True), settings, tolerance,
                )  # fmt: skip
                b, c = paired["baseline"], paired["candidate"]
                rows.append({
                    **common,
                    "status": "measured" if paired["reason"] is None else paired["verdict"],
                    "places": b["places"], "holes": b["holes"], "units": b["units"],
                    "retrospective_units": b["retrospective"],
                    "baseline": card.finite(b["value"]), "baseline_interval": b["interval"],
                    "candidate": card.finite(c["value"]), "candidate_interval": c["interval"],
                    "difference": card.finite(paired["difference"]),
                    "difference_interval": paired["interval"],
                    "verdict": paired["verdict"],
                    "interval_reliable": b.get("interval_reliable"),
                    "baseline_coverage": b["coverage"], "candidate_coverage": c["coverage"],
                    "candidate_abstentions": c["abstentions"],
                    "abstentions_counted_wrong": paired.get("abstentions_counted_wrong", 0),
                    "reason": paired["reason"],
                })  # fmt: skip
    validation = _validation(
        protocol, base_series, found, guards, side, declaration, protocol_refusal, protocol_digest
    )
    interpretive = _interpretive(content["record"] or {}, record, refused_holes)
    numerical = [item for item in regression if item["changed"] or item["shape"]]
    return {
        "benchmark": {"path": str(frozen_path), "name": content["declaration"]["name"],
                      "licence": content["declaration"]["licence"],
                      "frozen_at": content["frozen_at"],
                      "content_sha256": sha256_json(content)},
        "settings": {"version": settings.version, "sha256": digest, "confidence":
                     settings.confidence, "draws": settings.draws, "seed": settings.seed},
        "tolerance": content["tolerance"],
        "validation": validation,
        "baseline": content["baseline"],
        "candidate": identities,
        "candidate_method": method,
        "rows": rows,
        "unmeasurable": card.unmeasurable(settings.metrics(), frozen_series),
        "regression": {"numerical": numerical, "interpretive": interpretive,
                       "changed": bool(numerical or interpretive),
                       "datasets_left_out": sorted({role for found in guards.values()
                                                    for role, why in found.items() if why})},
        "calibration": calibration,
        "lineage": lineage,
        "populations": [
            {"source": item.source, "series": item.name, "units": len(item.units),
             "places": int(item.units["group"].nunique()),
             "roles": item.units["role"].value_counts().to_dict(),
             "label_kind": item.label_kind,
             "label_meaning": card.LABEL_KINDS[item.label_kind].meaning,
             "provenance": item.provenance}
            for item in frozen_series
        ],
    }  # fmt: skip


def _validation(
    protocol: protocols.Protocol,
    base_series: list[card.Series],
    found: list[card.Series],
    guards: dict[tuple[str, str], dict[str, str | None]],
    side: Side,
    declaration: BenchmarkDeclaration,
    refusal: str | None,
    digest: str,
) -> dict[str, Any]:
    """The frozen validation protocol's primary endpoint for the candidate on each dataset it
    applies to whose guard is open, and every drilled hole's independence group (reported for
    the development holes for information only)."""

    held = {"protocol": {**protocols.record(protocol, digest), "refusal": refusal},
            "endpoints": {}}  # fmt: skip
    if side.maps is None:
        return held
    folder = side.maps.scientific
    maps = json.loads((folder / "Deposit_Maps.json").read_text("utf-8"))
    places = [[str(hole) for hole in place["holes"]]
              for place in (maps.get("validation") or {}).get("places") or []]  # fmt: skip
    _, collars = _database(folder)
    groups = protocols.independence_groups(
        collars,
        places,
        window_m=protocol.independence.evidence_window_factor
        * float(maps["grid"]["window_radius_m"]),
        acquisition={name: item.holes for name, item in declaration.acquisition_groups.items()},
        links=protocol.independence.links,
    )
    held["groups"] = {"holes": len(groups), "groups": len(set(groups.values())),
                      "members": sorted(set(groups.values()))}  # fmt: skip
    wanted = f" · {protocol.endpoint.score}"
    for role in protocol.applies_to:
        rows = []
        for base in base_series:
            if base.source != protocol.endpoint.source or not base.name.endswith(wanted):
                continue
            if guards[(base.source, base.name)].get(role, "absent") is not None:
                continue
            mine = (base.units["role"] == role).to_numpy()
            units = _fixed(base, found)[mine]
            rows += [
                {"model": base.name.split(" · ")[0], "unit": unit["unit"],
                 "group": groups[str(unit["holes"]).split("; ")[0]],
                 "label": bool(unit["label"]), "score": float(unit["score"]),
                 "abstained": bool(unit["abstained"])}
                for _, unit in units.iterrows()
            ]  # fmt: skip
        if rows:
            held["endpoints"][role] = protocols.evaluate(pd.DataFrame(rows), protocol)
    return held


def _interpretive(
    base_record: dict[str, Any], record: dict[str, Any], refused: set[str]
) -> list[dict[str, Any]]:
    """The leading models and refutations that changed. The check's leading model of a hole is
    its verdict on the hole's own logs, and its refutations are read over every hole it
    checked, so a hole of a refused dataset (``refused``) is left out of the first and, where
    any is checked, the second is not compared: either would show what the labels said."""

    found = []
    for source in ("maps", "hypotheses", "check"):
        if source in record and source in base_record:
            for change in card.leading_changes(base_record[source]["leading"],
                                               record[source]["leading"]):  # fmt: skip
                if source == "check" and change["unit"] in refused:
                    continue
                found.append({"source": source, "what": "leading model", **change})
    if "check" in record and "check" in base_record:
        checked = set(base_record["check"]["leading"]) | set(record["check"]["leading"])
        if checked & refused:
            return found
        for reference in ("uniform", "null"):
            before = sorted(base_record["check"]["falsified"].get(reference) or [])
            after = sorted(record["check"]["falsified"].get(reference) or [])
            if before != after:
                found.append(
                    {
                        "source": "check",
                        "what": f"falsified against {reference}",
                        "unit": reference,
                        "baseline": before,
                        "candidate": after,
                    }
                )
    return found


def _compared(units: pd.DataFrame) -> list[str]:
    return ["unit"] + [c for c in ("label", "observed", "score", "p_observed", "p_mode",
                                   "abstained") if c in units]  # fmt: skip


def _calibration(units: pd.DataFrame, bins: int) -> list[dict[str, Any]]:
    from mining_pipeline.core.drilling.validation import calibration_table

    held = units[np.isfinite(units["p_mode"].to_numpy(float))]
    return calibration_table(held["p_mode"].to_numpy(float),
                             held["mode_observed"].to_numpy(float) == 1.0, bins)  # fmt: skip


def write_scorecard(result: dict[str, Any], output: Path) -> list[Path]:
    """``scorecard.csv``, ``scorecard.json`` and ``scorecard.md`` in ``output``, a new or empty
    folder."""

    output = Path(os.path.abspath(output))
    if output.exists() and any(output.iterdir()):
        raise ValueError(f"{output} is not empty")
    output.mkdir(parents=True, exist_ok=True)
    columns = sorted({key for row in result["rows"] for key in row}, key=_column_order)
    text = io.StringIO()
    writer = csv.DictWriter(text, fieldnames=columns, lineterminator="\n")
    writer.writeheader()
    for row in result["rows"]:
        writer.writerow({key: json.dumps(value) if isinstance(value, list) else value
                         for key, value in row.items()})  # fmt: skip
    paths = [output / "scorecard.csv", output / "scorecard.json", output / "scorecard.md"]
    atomic_bytes(paths[0], text.getvalue().encode("utf-8"))
    atomic_bytes(paths[1], json.dumps(result, indent=1, ensure_ascii=False,
                                      default=str).encode("utf-8"))  # fmt: skip
    atomic_bytes(paths[2], _markdown(result).encode("utf-8"))
    return paths


ORDER = (
    "objective",
    "metric",
    "source",
    "series",
    "role",
    "status",
    "verdict",
    "baseline",
    "baseline_interval",
    "candidate",
    "candidate_interval",
    "difference",
    "difference_interval",
    "places",
    "holes",
    "units",
)


def _column_order(name: str) -> tuple[int, str]:
    return (ORDER.index(name), name) if name in ORDER else (len(ORDER), name)


def _number(value) -> str:
    return "" if value is None else f"{value:.3f}"


def _markdown(result: dict[str, Any]) -> str:
    bench = result["benchmark"]
    lines = [
        f"# Validation scorecard: {bench['name']}",
        "",
        f"Benchmark frozen {bench['frozen_at'][:16]} ({bench['content_sha256'][:12]}); settings "
        f"{result['settings']['version']} ({result['settings']['sha256'][:12]}), "
        f"{result['settings']['confidence']:.0%} intervals from {result['settings']['draws']} "
        "resamples of whole places.",
        "",
        "Baseline: " + ", ".join(item["run_id"] for item in result["baseline"].values()) + ".",
        "Candidate: " + ", ".join(item["run_id"] for item in result["candidate"].values()) + ".",
        "",
        "Every label is a proxy: core pXRF over a declared cut, or a logged level. None is an "
        "assayed or reportable intercept (JORC Code), and none is a deposit type.",
        "",
        "## Before and after",
        "",
        "| Objective | Metric | Series | Data | Places (holes) | Baseline | Candidate | "
        "Difference | Verdict |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for row in result["rows"]:
        if row["status"] != "measured":
            continue
        flag = ("" if row.get("interval_reliable") else " *") + (
            " †" if row.get("abstentions_counted_wrong") else ""
        )
        lines.append(
            f"| {row['objective']} | {row['metric']} | {row['source']}: {row['series']} | "
            f"{row['role']} | {row['places']} ({row['holes']}) | {_number(row['baseline'])} "
            f"[{_interval(row['baseline_interval'])}] | {_number(row['candidate'])} "
            f"[{_interval(row['candidate_interval'])}] | {_number(row['difference'])} "
            f"[{_interval(row['difference_interval'])}]{flag} | {row['verdict']} |"
        )
    lines += [
        "",
        "\\* fewer places than the settings' minimum_groups: the interval understates the "
        "uncertainty. † the candidate abstained where the baseline predicted, so the difference "
        "counts those abstentions as wrong.",
        "",
        "## Regression check (R2)",
        "",
        f"Predictions changed beyond the tolerance in {len(result['regression']['numerical'])} "
        f"series; {len(result['regression']['interpretive'])} interpretive changes (leading "
        "models, refutations).",
        "",
        "## Not measured",
        "",
    ]
    seen = set()
    for row in result["rows"]:
        if row["status"] != "measured" and (row["metric"], row["reason"]) not in seen:
            seen.add((row["metric"], row["reason"]))
            lines.append(f"- {row['metric']} ({row['source']}): {row['reason']}")
    for item in result["unmeasurable"]:
        reasons = "; ".join(item["reasons"]) or (
            "no series holds labels of its form ("
            + ", ".join(item["label_kinds_of_its_form"])
            + ")"
        )
        lines.append(f"- {item['metric']} ({item['objective']}): {reasons}")
    return "\n".join(lines) + "\n"
