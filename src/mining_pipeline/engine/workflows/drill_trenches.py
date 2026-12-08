"""The trench programme of a drill calculation (``core.drilling.trench_design``).

The trenches are designed after the holes and their tiers, on the base run's realisations: the
target volumes that reach the ground, the near misses and undecided volumes that do (each also
drilled at any depth, the owner's decision of 7 December 2026), the
deposit-hypothesis bodies the deposit-body holes aim at that come within reach
(``core.drilling.body_trenches``, the owner's request of 1 December 2026), and the shallow
ground the declared surface evidence shares. What a trench reads of the realisations is a plan
layer, which is written with the run (``Trench_Layer.npz``, with the cell grounds and the run's
logging channel), so a finished run can be trenched again from it without its targets stage
(:func:`retrench`, a run of ``stages: ["trenches"]`` given the earlier run as ``previous``).
Sensitivity variants compare target holes and design no trench.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.engine.workflows.drill_context import Context, declared_sites
from mining_pipeline.strict_json import finite_or_none

__all__ = ["LAYER_FILE", "TRENCH_FILES", "retrench", "trench_programme"]

#: The files the trench designs are written to, beside the holes in ``06_designs``.
TRENCH_FILES = ("Trench_Designs.csv", "Trench_Designs.gpkg", "Trench_Grounds.csv")
#: What a trench reads of the realisations, stored so a finished run can be trenched again.
LAYER_FILE = "Trench_Layer.npz"

METHOD = (
    "Straight surface trenches across each ground that reaches the trench's reach: the target "
    "volumes, the near misses and undecided volumes (each drilled too, however shallow) and "
    "the shallow ground where at least two kinds of the declared surface "
    "evidence argue for a target (shared anomalies). A trench reads each column's cells within "
    "its reach of the ground (the uppermost ground cell, and any cell whose top lies within the "
    "reach). Lines are searched over a half-turn of azimuths with the ground's own directions "
    "added and over parallel offsets across its footprint; where the ground has a strike (the "
    "declared plane, else the measured and logged attitudes near it, else the mapped traces "
    "near it, else its own tabular shape) only lines near across strike are searched. Each runs "
    "across the footprint and past its edge into background at both ends, is kept only inside "
    "the licence within the analysis extent, and is dug metre by metre as the terrain allows: "
    "a trench up to the trench slope limit, a stepped trench up to the stepped limit, pits at a "
    "spacing up to the pit limit, nothing steeper; an end that cannot be dug is cut short. Each "
    "line's dug metres and pits are counted against the realisations (expected target metres, "
    "their P10-P90, the share crossing target) and its channel samples, one reading per column "
    "of each dug stretch and one per pit, are scored for the information they would give about "
    "the competing interpretations through the run's logging channel. Lines are ranked by that "
    "information, then expected target metres, then the mean belief crossed; the best of each "
    "ground is its first programme trench. Where the ground has a strike, further trenches are "
    "laid parallel to it at the declared spacing along the strike (by the stage of work), as "
    "far as a line still crosses the ground, and added one at a time, the one whose channel "
    "samples add most to what the ground's trenches already chosen tell first, while what it "
    "adds is at least the minimum information, so a long ground whose models differ along it "
    "gets several trenches, testing its continuity along strike, and a short one gets one. The "
    "programme is ranked the same way, a further trench by what it adds. A ground whose best "
    "trench would settle nothing in the models (an information gain below the minimum) is "
    "considered and not proposed, listed with the reason. Volumes, "
    "channel samples and, where prices are declared, costs follow from each line's dug plan. "
    "Expected target metres are a frequency over the stated plausible models, not a probability "
    "of mineralisation."
)


def _boundary(ctx: Context):
    """The ground a trench must stay inside: the licence within the analysis extent."""

    from mining_pipeline.core.drilling.collar_sites import licence_area

    return licence_area(ctx.spec, ctx.path).intersection(ctx.extent)


def _structures(ctx: Context):
    """The attitudes and the mapped traces ``geology.structures`` declares, or None of each."""

    declaration = (ctx.spec.get("geology") or {}).get("structures")
    if not declaration:
        return None, None
    from mining_pipeline.core.geology import structures

    path = ctx.path(declaration)
    spec = structures.load(path)
    epsg = int(ctx.spec["epsg"])
    measured = structures.read_measurements(spec, path.parent, epsg).frame
    traces = structures.read_traces(spec, path.parent, epsg).frame
    return measured, traces


def trench_programme(
    ctx: Context,
    targets: dict[str, Any],
    designs: dict[str, Any],
    near_misses: list[dict[str, Any]],
    bodies=(),
) -> dict[str, Any]:
    """Design the base run's trenches over its target ``regions``, ``near_misses`` and the
    deposit-hypothesis ``bodies`` the deposit-body holes aim at (from ``drill_tiers.hole_tiers``,
    each with its row of ``Deposit_Body_Holes.csv``) and the shared surface anomalies, write them
    and the layer they were designed on into ``06_designs``, and return the summary
    ``Designs_Summary.json`` and ``Targeting_Run.json`` record under ``trenches`` with the
    programme."""

    from mining_pipeline.core.drilling.body_trenches import body_grounds
    from mining_pipeline.core.drilling.measured_plane import specified_plane
    from mining_pipeline.core.drilling.planning import region_geometry
    from mining_pipeline.core.drilling.trench_grounds import (
        NEAR_MISS_GROUND,
        TARGET_GROUND,
        TrenchLayer,
        cell_grounds,
        save_trench_inputs,
    )
    from mining_pipeline.core.drilling.trench_settings import TrenchSearch

    out = ctx.stage("06_designs")
    model = targets["model"]
    search = TrenchSearch.declared(ctx.spec["designs"].get("trenches"))
    layer = TrenchLayer.build(model, designs["depth"], search.reach_m)
    plane = specified_plane(ctx.spec, resolve=ctx.path, grid=model.grid, seed=ctx.seed)
    regions = [
        dict(
            region,
            geometry=region_geometry(model, region["region_id"], region["cells"], declared=plane),
        )
        if plane is not None and region["region_id"] in plane.get("regions", [region["region_id"]])
        else region
        for region in targets["regions"]
    ]
    grounds = cell_grounds(
        model, layer, designs["depth"], [dict(r, status="target volume") for r in regions],
        kind=TARGET_GROUND,
    )  # fmt: skip
    grounds += cell_grounds(model, layer, designs["depth"], near_misses, kind=NEAR_MISS_GROUND)
    found, bodies_record = body_grounds(model, layer, designs["depth"], bodies)
    grounds += found
    channel = designs["channel"]
    save_trench_inputs(out / LAYER_FILE, layer, grounds, channel)
    return _design(
        ctx, layer, grounds, channel, search, designs["boundary"], designs["sites"], out,
        bodies=bodies_record if bodies_record["aimed_at"] else None,
    )  # fmt: skip


def retrench(ctx: Context) -> dict[str, Any]:
    """Design the trenches of a finished run again from the layer it stored
    (``06_designs/Trench_Layer.npz``, copied into this run's output from the run given as
    ``previous``), with this specification's ``designs.trenches`` and structure, without its
    targets stage."""

    from mining_pipeline.core.drilling.trench_grounds import DEPOSIT_BODY_GROUND, load_trench_inputs
    from mining_pipeline.core.drilling.trench_settings import TrenchSearch

    out = ctx.stage("06_designs")
    path = out / LAYER_FILE
    if not path.is_file():
        raise ValueError(
            f"{path} is missing: a run of the trenches stage alone trenches an earlier run "
            "made with this code, given as previous, which stored the layer its trenches read"
        )
    layer, grounds, channel = load_trench_inputs(path)
    trenched = {
        g.ground_id: g.record["body_target"] for g in grounds if g.kind == DEPOSIT_BODY_GROUND
    }
    assert ctx.grid is not None
    if tuple(ctx.grid.shape) != tuple(layer.shape) or not np.allclose(
        np.asarray(ctx.grid.origin, float), layer.origin
    ):
        raise ValueError(
            "the stored trench layer was made on another grid than this specification's"
        )
    search = TrenchSearch.declared(ctx.spec["designs"].get("trenches"))
    if abs(search.reach_m - layer.reach_m) > 1e-9:
        raise ValueError(
            f"the stored trench layer reads {layer.reach_m:g} m below the ground and "
            f"designs.trenches.reach_m is {search.reach_m:g} m: a new reach needs the targets "
            "stage"
        )
    sites = declared_sites(ctx)
    if sites.reach is not None:
        sites.reach.write(out, int(ctx.spec["epsg"]))
    summary = _design(
        ctx, layer, grounds, channel, search, _boundary(ctx), sites, out,
        bodies={"grounds": trenched, "from": "the stored trench layer"} if trenched else None,
    )  # fmt: skip
    ctx.notes.append(
        "Trenches designed again from the stored trench layer of the earlier run (no targets "
        "stage was run)."
    )
    return summary


def _design(ctx: Context, layer, grounds, channel, search, boundary, sites, out: Path, *,
            bodies: dict[str, Any] | None = None) -> dict:  # fmt: skip
    """Design the trenches of ``grounds`` and the shared anomalies on the run's ``sites`` (the
    terrain they are dug on and any declared access), write them and return the summary;
    ``bodies`` is the deposit-body tier's record, None where no body was aimed at."""

    from mining_pipeline.core.drilling.body_trenches import (
        BODY_TRENCH_FIELDS,
        BODY_TRENCH_METHOD,
    )
    from mining_pipeline.core.drilling.contracts import TrajectorySearch
    from mining_pipeline.core.drilling.trench_design import (
        ACCESS_REFUSALS,
        REACH_REFUSALS,
        design_trenches,
        ground_columns,
    )
    from mining_pipeline.core.drilling.trench_grounds import DEPOSIT_BODY_GROUND, shared_grounds
    from mining_pipeline.core.drilling.trench_settings import trench_bases

    measured, traces = _structures(ctx)
    # A body is a deposit model's ground, not the calculation's: a shared anomaly over it is found
    # as before, and where its best trench is the body's it shares it.
    taken = np.concatenate(
        [g.columns for g in grounds if g.kind != DEPOSIT_BODY_GROUND] + [np.zeros(0, np.int64)]
    )
    shared, shared_record = shared_grounds(
        layer,
        search.shared_evidence,
        minimum=search.shared_minimum,
        maximum=search.shared_grounds,
        traces=traces,
        taken=taken,
    )
    every = [*grounds, *shared]
    # The hole search's own settings, its defaults where the specification declares none, so a
    # trench counts a ground grown as its holes count it and reads on the run's information stream.
    holes = TrajectorySearch.declared(ctx.spec["designs"]["search"])
    dilation = int(holes.region_dilation_cells)
    table, records = design_trenches(
        layer,
        every,
        terrain=sites.terrain,
        boundary=boundary,
        search=search,
        dilation_cells=dilation,
        channel=channel,
        information_seed=(ctx.seed, 76),
        information_samples=int(holes.information_samples),
        measured=measured,
        traces=traces,
        access=sites.access,
        reach=sites.reach,
    )
    table.to_csv(out / TRENCH_FILES[0], index=False)
    columns = ground_columns(every, access=sites.access is not None, reach=sites.reach is not None)
    pd.DataFrame(records, columns=columns).to_csv(out / TRENCH_FILES[2], index=False)
    files = [TRENCH_FILES[0], TRENCH_FILES[2], LAYER_FILE]
    stale = out / TRENCH_FILES[1]
    if stale.exists():
        stale.unlink()
    if len(table):
        _write_lines(table, out / TRENCH_FILES[1], int(ctx.spec["epsg"]))
        files.append(TRENCH_FILES[1])
    programme = table[table.programme.astype(bool)] if len(table) else table
    if every:
        ctx.notes.append(_note(programme, records, search, sites.access, sites.reach))
    sited: dict[str, Any] = {}
    if sites.access is not None:
        refused = {key: int(sum(r[key] for r in records)) for key in ACCESS_REFUSALS}
        sited["access"] = {**sites.access.record(), "lines_refused": refused}
    if sites.reach is not None:
        refused = {key: int(sum(r[key] for r in records)) for key in REACH_REFUSALS}
        sited["reachability"] = {**sites.reach.record(), "lines_refused": refused}
    if sites.site_terrain is not None:
        sited["site_terrain"] = sites.site_terrain
    summary = {
        "programme": programme[
            [
                "trench_id",
                "design_id",
                "region_id",
                "ground_kind",
                "ground_trench",
                "along_strike_m",
                "azimuth_deg",
                "length_m",
                "slope_handling",
                "volume_m3",
                "samples",
                "cost_usd",
                "information_gain_nats",
                "added_information_nats",
                "expected_target_m",
                "target_m_p10",
                "target_m_p50",
                "target_m_p90",
                "expected_target_m_per_m",
                "regions_crossed",
                "site_flag",
                *(field for field in BODY_TRENCH_FIELDS if field in programme),
            ]
        ].to_dict("records"),  # fmt: skip
        "options": int(len(table)),
        # Keyed by region_id as well, as the readers of the run's records name every ground.
        "regions": [dict(record, region_id=record["ground_id"]) for record in records],
        "shared_evidence": shared_record,
        "costs_declared": search.costs.declared,
        "settings": search.record(float(layer.cell)),
        "region_dilation_cells": dilation,
        "declared_basis": search.basis,
        "basis": trench_bases(),
        "method": METHOD + (BODY_TRENCH_METHOD if bodies is not None else ""),
        "files": files,
        **({"deposit_bodies": bodies} if bodies is not None else {}),
        **sited,
    }
    summary = finite_or_none(summary)
    _record(ctx, summary)
    return {"trenches": summary, "programme": programme}


def _record(ctx: Context, summary: dict[str, Any]) -> None:
    """Add the trenches to the designs stage's summary (``Designs_Summary.json``), with the
    run's notes as they now stand."""

    from mining_pipeline.strict_json import write_json

    path = ctx.output / "06_designs" / "Designs_Summary.json"
    record = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    record["trenches"] = summary
    record["notes"] = ctx.notes
    write_json(path, record)


def _write_lines(table: pd.DataFrame, path: Path, epsg: int) -> None:
    """The trenches as lines (``trench_designs``, end to end as dug) and their pits as points
    (``trench_pits``)."""

    import geopandas as gpd
    from shapely.geometry import LineString, Point

    lines = [
        LineString([(row.start_easting, row.start_northing), (row.end_easting, row.end_northing)])
        for row in table.itertuples()
    ]
    gpd.GeoDataFrame(table, geometry=lines, crs=f"EPSG:{epsg}").to_file(  # ty: ignore[no-matching-overload]
        path, layer="trench_designs", driver="GPKG"
    )
    pits = []
    for row in table.itertuples():
        start = np.array([row.start_easting, row.start_northing], float)
        end = np.array([row.end_easting, row.end_northing], float)
        length = float(np.hypot(*(end - start)))
        listed = row.pit_chainages_m
        for chainage in json.loads(listed) if isinstance(listed, str) and listed else []:
            at = start + (end - start) * (float(chainage) / length if length else 0.0)
            pits.append(
                {
                    "design_id": row.design_id,
                    "trench_id": row.trench_id,
                    "chainage_m": float(chainage),
                    "geometry": Point(at),
                }
            )
    if pits:
        gpd.GeoDataFrame(pits, geometry="geometry", crs=f"EPSG:{epsg}").to_file(  # ty: ignore[no-matching-overload]
            path, layer="trench_pits", driver="GPKG"
        )


def _note(programme: pd.DataFrame, records: list[dict], search, access=None, reach=None) -> str:
    """The run's note on its trenches: each programme trench, each ground left without one with
    why, those considered and not proposed among them, and why each ground with a strike has the
    trenches along it that it has; where an access is declared or the vehicle reach applies, the
    lines each refused."""

    from mining_pipeline.core.drilling.collar_sites import flagged, marked, site_footnote
    from mining_pipeline.core.drilling.trench_design import CONSIDERED

    parts = []
    records_of = programme.to_dict("records")
    for row, own in zip(programme.itertuples(), records_of, strict=True):
        price = row.cost_usd
        cost = (
            f", USD {price:,.0f}"
            if isinstance(price, int | float) and np.isfinite(price)
            else ", no cost declared"
        )
        body = (
            f" (body {row.body_id}, {row.body_model_label}, Bayes factor "
            f"{row.body_bayes_factor:.3g} against barren ground; NOT A TARGET; it exposes "
            f"{row.body_m:.0f} m across the body)"
            if row.ground_kind == "deposit body"
            else ""
        )
        parts.append(
            f"{marked(row.trench_id, own)} across {row.ground_kind} {row.region_id}{body} "
            f"({row.length_m:.0f} "
            f"m at azimuth {row.azimuth_deg:.0f}, {row.slope_handling}; {row.volume_m3:.0f} m3, "
            f"{row.samples} samples{cost}; {row.information_gain_nats:.3f} nats, expected "
            f"{row.expected_target_m:.1f} m of target, P10-P90 {row.target_m_p10:.0f}-"
            f"{row.target_m_p90:.0f} m)"
        )
    parts += [
        f"{record['ground_id']} ({record['ground_kind']}) "
        + ("is considered, not proposed" if record["status"] == CONSIDERED else "has none")
        + f": {record['reason']}"
        for record in records
        if record["status"] != "trenched"
    ]
    counted = [
        f"{record['ground_id']}, {record['count_reason']}"
        for record in records
        if record["status"] == "trenched"
        and record.get("strike_deg") is not None
        and record.get("count_reason")
    ]
    along = (
        f" Along strike, at {search.strike_spacing_m:g} m ({search.exploration_stage} stage): "
        + "; ".join(counted)
        + "."
        if counted
        else ""
    )
    costs = "" if search.costs.declared else " No trench cost is declared (designs.trenches.costs)."
    sited = ""
    if access is not None:
        no_go = sum(int(record.get("in_no_go") or 0) for record in records)
        far = sum(int(record.get("beyond_track") or 0) for record in records)
        sited = (
            f" Every trench lies {access.words()} (designs.search.access); the access refused "
            f"{no_go} candidate lines crossing a no-go area and {far} lying farther from every "
            "track."
        )
    if reach is not None:
        cut_off = sum(int(record.get("unreachable") or 0) for record in records)
        kept = [str(own["trench_id"]) for own in records_of if flagged(own)]
        sited += (
            f" Every trench is {reach.words()}, at one point of its dug stretch at least "
            f"(designs.search.reachability); the rule refused {cut_off} candidate lines."
        )
        if kept:
            sited += (
                f" No line that can be dug across the ground of {', '.join(kept)} is one a "
                "vehicle reaches, so each is kept at its best line, flagged and marked with an "
                "asterisk (the owner's decision of 8 December 2026 for holes, extended to "
                f"trenches). {site_footnote({'reachability': reach.record()}, trench=True)}"
            )
    return "Trench designs (Trench_Designs.csv): " + "; ".join(parts) + "." + along + costs + sited
