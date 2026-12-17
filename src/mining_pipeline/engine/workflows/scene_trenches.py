"""The trenches ``interpretation.scene`` cuts into the ground the page draws: those dug before,
from the declared trench logs and the historical drawings, with the drone point clouds flown over
them (:func:`past_trenches`), and those the drill programmes propose, with the stretches each
opens a deposit body over (:func:`programme_trenches`); each with what the facts record of them
and the notes behind About. The products draw them (``products.dug_trenches``,
``products.scene_clouds``, ``products.proposed_trenches``); this reads what the view's
specification and runs declare."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

if TYPE_CHECKING:
    from mining_pipeline.engine.workflows.interpretation_scene import SceneSpec

__all__ = ["HISTORICAL_TRENCH_NOTE", "past_trenches", "programme_trenches"]

HISTORICAL_TRENCH_NOTE = (
    "Historical trenches are cut into the ground along the centre-lines or end points that place "
    "them, as wide and deep as their drawings state, else at the view's default, their walls in "
    "the colours of the zones their logs place along them by chainage from the first point."
)


def past_trenches(
    spec: SceneSpec,
    base: Path,
    ground,
    areas,
    extent,
    supports,
    table: Path | None,
    tables,
    geology_run: Path | None = None,
    cloud_run: Path | None = None,
) -> dict[str, Any]:
    """The trenches dug before that the view of ``spec`` (read from ``base``) draws, hung from
    ``ground``, the ground the page draws: the dug trenches of its trench logs (``dug``), their
    walls in the colours the view draws its maps' units in (with the licence's geology package
    run ``geology_run``), and the historical trenches inside ``extent`` of the drilling
    specifications' ``supports`` and the end-point ``table``, their logged zones read from
    ``tables`` (``historical``, with each channel's record in ``records``); the drone point
    clouds of the ``interpretation.scene-clouds`` run ``cloud_run`` the specification draws over
    its dug trenches (``clouds``, ``products.scene_clouds``), lifted to the heights of the view's
    terrain; with the ``notes`` behind About and what the facts record (``facts``) and count
    (``counts``) of them."""

    from mining_pipeline.core.datasets.paths import beside
    from mining_pipeline.core.terrain.global_dem import declared_vertical_datum
    from mining_pipeline.engine.workflows.scene_clouds import read_run
    from mining_pipeline.products.scene_clouds import CLOUD_NOTE, cloud_records

    dug = _dug(spec, base, ground, areas, geology_run)
    historical, records = _historical(spec, supports, table, tables, ground, areas, extent)
    one_chainage = (dug["facts"] or {}).get("one_chainage", [])
    clouds, cloud_facts = cloud_records(
        spec.trench_clouds,
        read_run(Path(cloud_run)) if cloud_run is not None else None,
        dug["layers"],
        epsg=spec.epsg,
        vertical_datum=declared_vertical_datum(beside(spec.terrain, base)),
    )
    return {
        "dug": dug["layers"],
        "historical": historical,
        "records": records,
        "clouds": clouds,
        "notes": [
            *([HISTORICAL_TRENCH_NOTE] if historical else []),
            *dug["notes"],
            *([CLOUD_NOTE] if clouds else []),
        ],
        "facts": {"dug_trenches": dug["facts"], "trench_clouds": cloud_facts},
        "counts": {
            "trenches": len(historical),
            "dug_trenches": len(dug["layers"]) - len(one_chainage),
            "dug_trenches_one_chainage": len(one_chainage),
            "trench_clouds": len(clouds),
        },
    }


def programme_trenches(
    drill_runs: Sequence[Path],
    hole_value_runs: Sequence[Path],
    ground,
    areas,
    deposit_run: Path | None,
    deposits: Sequence[dict],
) -> dict[str, Any]:
    """The trenches the drill programmes of ``drill_runs`` design, valued by
    ``hole_value_runs``, cut into ``ground`` at their designs' dimensions
    (``products.proposed_trenches``), each with the stretches it opens a body of
    ``deposit_run`` the view draws (``deposits``) over; with the runs they are of (``runs``)
    and what the facts record (``facts``) and count (``counts``) of them."""

    from mining_pipeline.products import proposed_trenches

    planned, runs = proposed_trenches.proposed_trenches(drill_runs, hole_value_runs)
    layers, channels = proposed_trenches.trench_channels(planned, ground, areas)
    _crossings(layers, deposit_run, deposits, ground)
    return {
        "layers": layers,
        "runs": runs,
        "facts": {"proposed_trenches": runs, "proposed_trench_channels": channels},
        "counts": {"proposed_trenches": len(layers)},
    }


def _crossings(layers: Sequence[dict], run: Path | None, deposits: Sequence[dict], ground):
    """Each programme trench's stretches over the deposit bodies the view draws of ``run``
    (``scene_deposits.trench_crossings``), put on its record (``deposit_crossings``), which the
    page draws in the body's colour under the trench's line."""

    if run is None or not deposits or not layers:
        return
    from mining_pipeline.products.scene_deposits import trench_crossings

    found = trench_crossings([layer["trench"] for layer in layers], Path(run), deposits, ground)
    for layer in layers:
        stretches = found.get(str(layer["trench"]["id"]))
        if stretches:
            layer["trench"]["deposit_crossings"] = stretches


def _dug(spec: SceneSpec, base: Path, terrain, areas, geology_run: Path | None) -> dict[str, Any]:
    """The declared trench logs' trenches as channels in the ground (``products.dug_trenches``),
    hung from ``terrain``, the ground the page draws, and painted in the colours the view draws
    the geological maps' units in where their codes match (``scene_geology.lithology_maps``,
    each code its first declared map's, ``geology_map.code_colours``); with what the facts
    record and the notes behind About."""

    if not spec.trench_logs:
        return {"layers": [], "facts": None, "notes": []}
    from mining_pipeline.core.geology.trench_logs import read_trench_logs
    from mining_pipeline.core.processing_standard import processing_standard
    from mining_pipeline.products import dug_trenches, geology_map
    from mining_pipeline.products.scene_geology import lithology_maps

    read = read_trench_logs(spec.trench_logs, base, spec.epsg)
    maps, _ = lithology_maps(spec.geology, geology_run, base=base, epsg=spec.epsg)
    mapped = geology_map.code_colours(maps)
    dimensions = spec.trench_dimensions
    layers, drawn = dug_trenches.trench_layers(
        read.trenches,
        terrain,
        areas=areas,
        mapped_colours=mapped,
        depth_m=dimensions.depth_m,
        width_m=dimensions.width_m,
        marked=read.marked,
    )
    basis = processing_standard()["operations"]["interpretation.scene"]["basis"]
    notes = [dug_trenches.DUG_TRENCH_NOTE] if layers else []
    if any(item.get("one_chainage") and item["drawn"] for item in drawn):
        notes.append(dug_trenches.ONE_CHAINAGE_NOTE)
    notes += [
        f"Trench log {item['file']} could not be read and is not drawn; Scene_Facts.json gives "
        "the reason."
        for item in read.refused
    ]
    unplaced = [item["trench_id"] for source in read.sources for item in source["not_placed"]]
    unplaced += [item["id"] for item in drawn if not item["drawn"]]
    notes += [
        f"Trench {name} could not be placed on the view's ground and is not drawn; "
        "Scene_Facts.json gives the reason."
        for name in unplaced
    ]
    facts = {
        "sources": read.sources,
        "refused": read.refused,
        "trenches": drawn,
        "one_chainage": [
            item["id"] for item in drawn if item.get("one_chainage") and item["drawn"]
        ],
        "default_dimensions": dimensions.model_dump(),
        "default_basis": {
            key: spec.standard_exceptions.get(f"trench_dimensions.{key}")
            or basis["trench_dimensions"]
            for key in ("depth_m", "width_m")
        },
    }
    return {"layers": layers, "facts": facts, "notes": notes}


def _historical(
    spec: SceneSpec, supports, table: Path | None, tables: Sequence[Path], ground, areas, extent
) -> tuple[list[dict], list[dict]]:
    """The historical trenches inside ``extent`` (:func:`_lines`) as channels cut into
    ``ground`` at the declared ``trench_dimensions``, their logged zones read from ``tables``,
    with each one's record (``dug_trenches.historical_layers``)."""

    from mining_pipeline.products import dug_trenches

    return dug_trenches.historical_layers(
        _lines(supports, table, extent),
        tables,
        ground,
        areas=areas,
        depth_m=spec.trench_dimensions.depth_m,
        width_m=spec.trench_dimensions.width_m,
    )


def _lines(supports, table: Path | None, extent) -> list[dict]:
    """The trenches to draw inside the view's ``extent``: each specification's centre-lines,
    then the end-point table's, a trench two of them name drawn from the first."""

    from shapely.geometry import box

    from mining_pipeline.core.drilling.trench_tables import endpoint_trenches

    ground = box(*extent)
    drawn: dict[str, dict] = {}
    for support in supports:
        lines = support.trenches
        if lines is None:
            continue
        for row in lines.itertuples():
            drawn.setdefault(
                str(row.trench_id),
                {
                    "id": str(row.trench_id),
                    "geometry": row.geometry,
                    "status": str(row.status),
                    "source": Path(support.specification).name,
                    "sd_m": float(row.sd_m) if np.isfinite(row.sd_m) else None,
                },
            )
    if table is not None:
        for trench in endpoint_trenches(table):
            drawn.setdefault(trench["id"], {**trench, "source": Path(table).name})
    return [
        trench
        for trench in drawn.values()
        if trench["geometry"] is not None and trench["geometry"].intersects(ground)
    ]
