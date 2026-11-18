"""The candidate surveys of a drill calculation's designs stage (``designs.surveys``).

After the holes, trenches and contingent plans, the designs stage values the surveys that would
settle the ground that came close to a target: an extra IP line, magnetic infill and soil infill
over each ground in question (``core.drilling.survey_design``), each valued by how much it would
change where and whether to drill (``core.drilling.survey_value``). They are valued on the
realisations the targets stage drew, which live only in the run, so like the trenches they are
made inside the designs stage; a run that designed no hole, or outlined no target volume, still
values its surveys, which is their main use. The base run alone values them, as it alone draws
the contingent plans. The economics informs and chooses nothing: the recommended survey of each
ground is the one most likely to change its decision.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.engine.workflows.drill_adaptive import _finite
from mining_pipeline.engine.workflows.drill_context import Context

__all__ = ["SURVEY_FILES", "survey_options"]

#: The files the surveys are written to, beside the holes in ``06_designs``.
SURVEY_FILES = ("Survey_Options.csv", "Survey_Options.gpkg")
#: The purpose number the survey stream is seeded with beside the run's seed, which no other
#: stream of the run uses, so valuing surveys changes no other draw.
STREAM = 93
#: The short names in a survey's id.
KIND_CODES = {"ip": "IP", "magnetics": "MAG", "soil": "SOIL"}

METHOD = (
    "The ground in question is each connected group of cells whose persistence reaches the "
    "floor: it holds a target volume, an undecided volume or neither (a near miss). Over each, "
    "IP lines of the declared array are laid parallel to the area's lines and across the "
    "ground's long axis at offsets across it, magnetic infill halves the walked line spacing "
    "over it and a margin, and soil infill halves the station spacing. Each survey reads the "
    "cells it would constrain in groups read as one: an IP line the cells within its lateral "
    "reach down to the median depth of investigation of its deepest separation (Edwards 1977), "
    "magnetic infill the ground its old line spacing aliases (Reid 1980), soil each new "
    "station's uppermost ground cells. On one stream of scenarios, each a realisation drawn by "
    "its weight, every reading supports with the chance its source's reliability implies on "
    "the realisation's target and off it; the realisations are re-weighted by each result "
    "(Bayes' rule), the persistence is decided again on their effective number and the volumes "
    "outlined again. A survey's value is the chance that its ground's decision changes (a "
    "volume forms where none is decided, or a decided one falls below the bar), the expected "
    "information gain about the target over the grounds in question and, with the deposit-type "
    "link's economics on, the expected value of sample information under the go rule. None is "
    "a probability of discovery: the realisations are a frequency over the stated plausible "
    "models, and re-weighting cannot make target where no realisation holds one."
)

ECONOMIC_BASIS = (
    "The expected value of sample information (Raiffa and Schlaifer 1961, Applied Statistical "
    "Decision Theory; Eidsvik, Mukerji and Bhattacharjya 2015, Value of Information in the "
    "Earth Sciences; Bratvold and Begg 2010, Making Good Decisions): over the scenarios, the go "
    "rule's payoff after the survey's result less its payoff now, both at the value the result "
    "leaves (information_value.decision_gains). Each realisation is worth its deposit type's "
    "mean value where it holds the target in a target volume or in the grown cells of a ground "
    "in question (at least the minimum cells), so the decision is taken over the ground a "
    "survey could settle. A survey's cost is its declared cost per line km or per sample, a "
    "provisional proposal; its net value is its value less its cost."
)


def survey_options(ctx: Context, targets: dict[str, Any], geophysics) -> dict[str, Any]:
    """Design and value the surveys ``designs.surveys`` declares over the realisations in
    ``targets``, write them to ``06_designs`` and return the run's record of them
    (``surveys``); nothing where the specification declares no survey."""

    from mining_pipeline.core.drilling.survey_design import (
        SURVEY_BASES,
        GridGround,
        check_surveys,
        focus_regions,
        undecided_cells,
    )
    from mining_pipeline.core.drilling.survey_value import prepare_valuation
    from mining_pipeline.core.interpretation.geophysical_members import (
        cell_centres,
        ground_of_cells,
    )
    from mining_pipeline.core.interpretation.target_model import persistence_rule

    designs = ctx.spec.get("designs") or {}
    search = check_surveys(ctx.spec)
    if search is None:
        return {}
    out = ctx.stage("06_designs")
    model = targets["model"]
    spec = ctx.spec["targets"]
    rule = persistence_rule(spec)
    bar, minimum = float(spec["persistence_threshold"]), int(spec["minimum_cells"])
    assert ctx.ground is not None
    depth = ground_of_cells(model.grid, ctx.ground) - cell_centres(model.grid)[:, 2]
    below = np.asarray(model.below_ground, bool).reshape(-1)
    focus, left = focus_regions(
        model,
        depth,
        floor=search.persistence_floor,
        dilation=int((designs.get("search") or {}).get("region_dilation_cells", 1)),
        regions=targets["regions"],
        undecided=undecided_cells(model, bar=bar, minimum_cells=minimum, rule=rule),
        maximum=search.maximum_regions,
    )
    readings, skipped = {}, {}
    for kind, settings in search.kinds().items():
        try:
            readings[kind] = _reading(ctx, targets, model, kind, settings)
        except ValueError as error:
            # A declared source the run built nothing of (an IP block whose lines kept no
            # member) leaves its kind unvalued; the record says why.
            skipped[kind] = str(error)
    candidates, refused = _candidates(
        ctx, model, focus, search, GridGround(model.grid, depth, below), depth, geophysics, readings
    )
    economics, economic_record = _economics(ctx, model, targets, focus)
    rows = []
    if candidates:
        valuation = prepare_valuation(
            model,
            focus,
            bar=bar,
            minimum_cells=minimum,
            rule=rule,
            evaluation_floor=search.evaluation_floor,
            maximum_cells=search.maximum_evaluation_cells,
            scenarios=search.scenarios,
            readings=max(len(c.readings) for c in candidates),
            seed=(ctx.seed, STREAM),
            economics=economics,
        )
        rows = [_row(valuation, model, c, readings[c.kind], focus, search) for c in candidates]
        valuation_record = valuation.record
    else:
        valuation_record = {}
    table = _ranked(rows, search)
    files = _write(table, out, int(ctx.spec["epsg"]))
    record = {
        "candidates_valued": len(rows),
        "options": int(len(table)),
        "focus_regions": [f.record() for f in focus],
        "focus_regions_left": left,
        "recommended": _recommended_record(table),
        "readings": {kind: reading.record for kind, reading in readings.items()},
        "kinds_not_valued": skipped,
        "refused": refused,
        "settings": search.record(),
        "declared_basis": search.declared_bases(),
        "basis": SURVEY_BASES,
        "economics": {**economic_record, "basis": ECONOMIC_BASIS},
        "valuation": {
            **valuation_record,
            "scenarios": search.scenarios,
            "stream": [ctx.seed, STREAM],
        },
        "method": METHOD,
        "files": files,
    }
    record = _finite(json.loads(json.dumps(record, default=_plain)))
    _record(ctx, record)
    ctx.notes.append(_note(table, focus, refused))
    return {"surveys": record}


def _plain(value):
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, tuple):
        return list(value)
    return str(value)


def _run_reliability(ctx: Context, targets, name: str) -> tuple[float | None, str]:
    """A source's reliability as the run applied it: its fit where the run fitted it, else its
    declared value."""

    for fit in targets.get("fits") or []:
        if fit.source == name:
            return float(fit.fitted), "fitted on the drilled intervals (Target_Summary.json)"
    declared = (ctx.spec["targets"].get("sources") or {}).get(name)
    if declared and declared.get("reliability") is not None:
        return float(declared["reliability"]), f"declared in targets.sources.{name}"
    return None, ""


def _reading(ctx: Context, targets, model, kind: str, settings):
    from mining_pipeline.core.drilling.survey_design import SOURCE_OF_KIND
    from mining_pipeline.core.drilling.survey_value import survey_reading

    name = SOURCE_OF_KIND[kind]
    source = next((s for s in targets.get("sources") or [] if s.name == name), None)
    reliability, how = _run_reliability(ctx, targets, name)
    return survey_reading(
        kind,
        model,
        source,
        reliability=settings.reliability,
        base_rate=settings.base_rate,
        run_reliability=reliability if source is not None else None,
        reliability_basis=how,
    )


def _candidates(ctx: Context, model, focus, search, ground, depth, geophysics, readings):
    """Every candidate over every ground, each kind's refusals counted, ids not yet given."""

    import geopandas as gpd

    from mining_pipeline.core.drilling.survey_design import (
        ip_candidates,
        magnetic_candidates,
        soil_candidates,
    )

    epsg = int(ctx.spec["epsg"])
    boundary = gpd.read_file(ctx.path(ctx.spec["boundary"])).to_crs(epsg).geometry.union_all()
    existing = list((geophysics or {}).get("ip", {}).get("footprints") or [])
    found, refused = [], {kind: {} for kind in readings}
    for f in focus:
        for kind, settings in search.kinds().items():
            if kind not in readings:
                continue
            if kind == "ip":
                made, why = ip_candidates(
                    f, model, ground, settings, existing=existing, boundary=boundary
                )
            elif kind == "magnetics":
                made, why = magnetic_candidates(f, model, ground, settings, boundary=boundary)
            else:
                made, why = soil_candidates(
                    f, model, ground, settings, depth=depth, boundary=boundary
                )
            found += made
            for reason, count in why.items():
                refused[kind][reason] = refused[kind].get(reason, 0) + count
    return found, refused


def _economics(ctx: Context, model, targets, focus):
    """The realisations' worth over the target volumes and the grounds in question, from the
    deposit-type link's economic layer, or ``None`` with why."""

    from mining_pipeline.core.drilling.survey_value import Economics
    from mining_pipeline.engine.workflows.drill_deposit_link import deposit_type_link
    from mining_pipeline.engine.workflows.drill_economics import economic_layer

    link = deposit_type_link(ctx)
    if link is None:
        return None, {"mode": None, "why": "no deposit-type link (targets.deposit_types)"}
    regions = [
        *targets["regions"],
        *({"region_id": f.focus_id, "cells": f.grown} for f in focus),
    ]
    layer = economic_layer(ctx, link, model, {"regions": regions})
    assert layer is not None
    if layer.reward is None:
        return None, dict(layer.record)
    reward = layer.reward
    return (
        Economics(reward.value_usd, reward.paying, reward.not_valued, reward.rule),
        dict(layer.record),
    )


def _cost(candidate, settings) -> float:
    rate = (
        settings.cost_per_sample_usd if candidate.kind == "soil" else settings.cost_per_line_km_usd
    )
    if rate is None:
        return float("nan")
    return float(settings.mobilisation_usd + rate * candidate.amount)


def _row(valuation, model, candidate, reading, focus, search) -> dict[str, Any]:
    from mining_pipeline.core.drilling.survey_value import value_survey

    ground = next(f for f in focus if f.focus_id == candidate.focus_id)
    settings = search.kinds()[candidate.kind]
    cells = candidate.cells
    geometry = candidate.geometry
    ends = np.asarray(geometry.coords)[[0, -1]] if candidate.kind == "ip" else None
    found = {
        "kind": candidate.kind,
        "focus_id": candidate.focus_id,
        "focus_status": ground.status,
        "orientation": candidate.orientation,
        "azimuth_deg": round(candidate.azimuth_deg, 3),
        "amount": round(candidate.amount, 4),
        "unit": candidate.unit,
        "length_m": float(geometry.length) if candidate.kind != "soil" else float("nan"),
        "cells_read": int(len(cells)),
        "focus_cells_read": int(np.isin(ground.cells, cells).sum()),
        "depth_m": candidate.depth_m,
        "start_easting": float(ends[0, 0]) if ends is not None else float("nan"),
        "start_northing": float(ends[0, 1]) if ends is not None else float("nan"),
        "end_easting": float(ends[1, 0]) if ends is not None else float("nan"),
        "end_northing": float(ends[1, 1]) if ends is not None else float("nan"),
        "geometry_wkt": geometry.wkt,
        "block_wkt": candidate.block.wkt if candidate.block is not None else "",
        "survey_cost_usd": _cost(candidate, settings),
        "_cells": cells,
        **value_survey(valuation, model, candidate.readings, reading, candidate.focus_id),
    }
    if "value_of_information_usd" in found:
        found["net_value_usd"] = found["value_of_information_usd"] - found["survey_cost_usd"]
    return found


def _ranked(rows: list[dict], search) -> pd.DataFrame:
    """Each ground's and kind's best distinct candidates (two that read the same cells are one),
    by the chance its ground's decision changes, then the information gain, then the smaller
    survey; each named ``<ground>-<KIND><rank>``, and the best of each ground over the kinds
    recommended."""

    from mining_pipeline.core.drilling.survey_design import SURVEY_COLUMNS, SURVEY_KINDS

    if not rows:
        return pd.DataFrame(columns=list(SURVEY_COLUMNS))
    kept = []
    for (focus_id, kind), group in pd.DataFrame(rows).groupby(["focus_id", "kind"], sort=False):
        group = group.sort_values(
            ["p_focus_changes", "information_gain_nats", "amount"],
            ascending=[False, False, True],
            kind="stable",
        )
        seen: set[bytes] = set()
        rank = 0
        for row in group.to_dict("records"):
            key = np.asarray(row["_cells"]).tobytes()
            if key in seen:
                continue
            seen.add(key)
            rank += 1
            row.update(option_rank=rank, survey_id=f"{focus_id}-{KIND_CODES[str(kind)]}{rank:02d}")
            kept.append(row)
            if rank >= search.options_per_region:
                break
    table = pd.DataFrame(kept)
    table["recommended"] = False
    for _, group in table.groupby("focus_id", sort=False):
        best = group.sort_values(
            ["p_focus_changes", "information_gain_nats", "amount"],
            ascending=[False, False, True],
            kind="stable",
        ).index[0]
        table.loc[best, "recommended"] = True
    table["_kind"] = table["kind"].map({kind: k for k, kind in enumerate(SURVEY_KINDS)})
    table = table.sort_values(["focus_id", "_kind", "option_rank"], kind="stable")
    for column in SURVEY_COLUMNS:
        if column not in table:
            table[column] = np.nan
    return table[list(SURVEY_COLUMNS)].reset_index(drop=True)


def _write(table: pd.DataFrame, out: Path, epsg: int) -> list[str]:
    """``Survey_Options.csv`` (with its columns where empty) and, with any option, the
    GeoPackage: the IP lines, the infill lines, the soil stations and the infill blocks."""

    import geopandas as gpd
    from shapely import wkt

    table.to_csv(out / SURVEY_FILES[0], index=False)
    stale = out / SURVEY_FILES[1]
    if stale.exists():
        stale.unlink()
    if not len(table):
        return [SURVEY_FILES[0]]
    attributes = [c for c in table.columns if c not in ("geometry_wkt", "block_wkt", "by_region")]
    layers = {
        "ip_lines": table[table.kind == "ip"],
        "magnetic_infill_lines": table[table.kind == "magnetics"],
        "soil_infill_stations": table[table.kind == "soil"],
    }
    for layer, rows in layers.items():
        if len(rows):
            gpd.GeoDataFrame(
                rows[attributes],
                geometry=[wkt.loads(text) for text in rows.geometry_wkt],
                crs=f"EPSG:{epsg}",
            ).to_file(stale, layer=layer, driver="GPKG")  # ty: ignore[no-matching-overload]
    blocks = table[table.block_wkt.astype(str).str.len() > 0]
    if len(blocks):
        from shapely.geometry import MultiPolygon

        shapes = [wkt.loads(text) for text in blocks.block_wkt]
        gpd.GeoDataFrame(
            blocks[["survey_id", "kind", "focus_id"]],
            geometry=[s if s.geom_type == "MultiPolygon" else MultiPolygon([s]) for s in shapes],
            crs=f"EPSG:{epsg}",
        ).to_file(stale, layer="infill_blocks", driver="GPKG")  # ty: ignore[no-matching-overload]
    return list(SURVEY_FILES)


def _recommended_record(table: pd.DataFrame) -> list[dict]:
    if not len(table):
        return []
    keep = [
        "survey_id", "kind", "focus_id", "focus_status", "amount", "unit", "p_focus_changes",
        "p_focus_changes_se", "focus_target_now", "p_focus_target_after", "focus_peak_now",
        "information_gain_nats", "survey_cost_usd", "value_of_information_usd", "net_value_usd",
    ]  # fmt: skip
    rows = table[table.recommended.astype(bool)]
    return rows[[c for c in keep if c in rows]].to_dict("records")


def _record(ctx: Context, record: dict[str, Any]) -> None:
    """Add the surveys to the designs stage's summary (``Designs_Summary.json``)."""

    from mining_pipeline.engine.workflows.drill_targeting import _json

    path = ctx.output / "06_designs" / "Designs_Summary.json"
    summary = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    _json(path, {**summary, "surveys": record})


def _note(table: pd.DataFrame, focus, refused) -> str:
    """The run's note on its surveys: each ground in question and its recommended survey."""

    if not focus:
        return (
            "Surveys (Survey_Options.csv): no ground reaches the survey floor, so no survey is "
            "designed."
        )
    parts = []
    for f in focus:
        best = table[(table.focus_id == f.focus_id) & table.recommended.astype(bool)]
        ground = (
            f"{f.focus_id} ({f.status}{', ' + ', '.join(f.holds) if f.holds else ''}, peak "
            f"persistence {f.persistence_max:.2f}, {f.depth_top_m:.0f}-{f.depth_bottom_m:.0f} m "
            "below ground)"
        )
        if not len(best):
            parts.append(f"{ground}: no survey reads it")
            continue
        row = best.iloc[0]
        parts.append(
            f"{ground}: {row.survey_id} would change its decision with chance "
            f"{row.p_focus_changes:.2f} ± {row.p_focus_changes_se:.2f} "
            f"({float(row.amount):.2f} {row.unit})"
        )
    unread = [kind for kind, why in refused.items() if why and not (table.kind == kind).any()]
    tail = (
        "; no candidate of " + ", ".join(unread) + " reads any ground (Designs_Summary.json)"
        if unread
        else ""
    )
    return "Surveys (Survey_Options.csv): " + "; ".join(parts) + tail + "."
