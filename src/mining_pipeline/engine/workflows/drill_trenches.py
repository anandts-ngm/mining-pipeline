"""The trench designs of a drill calculation's designs stage (``core.drilling.trench_design``).

They are designed inside the designs stage, not as a stage of their own: the stage is where
``planning.admit_regions`` sets a region's shallow ground aside for trenching, and the trenches
are searched on the same realisations, regions, boundary and terrain as the holes, so a run that
designs holes designs trenches beside them and a run whose regions are all trench targets still
designs its trenches. The realisations live only in the run that drew them, so trenches could
not be designed apart from the targets stage in any case.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.engine.workflows.drill_context import Context

__all__ = ["TRENCH_FILES", "trench_designs"]

#: The files the trench designs are written to, beside the holes in ``06_designs``.
TRENCH_FILES = ("Trench_Designs.csv", "Trench_Designs.gpkg")

METHOD = (
    "Straight surface trenches across each target volume's near-surface footprint: its cells "
    "within the trench's reach of the ground (each column's uppermost ground cell, and any "
    "cell whose top lies within the reach), projected onto the terrain. Lines are searched over "
    "a half-turn of azimuths with the region's principal axes, across them and across strike "
    "added, and over parallel offsets across the footprint; each runs across the footprint and "
    "past its edge into background on both ends. A line is kept only where all of it lies "
    "inside the licence within the analysis extent and on terrain no steeper than the limit. "
    "Lines are ranked by expected target metres, the length of the trench through cells whose "
    "combined belief reaches the cutoff, averaged over the realisations (the persistence-"
    "weighted length through the region's footprint grown by the region dilation); P10, P50 "
    "and P90 are over the realisations. Expected target metres are a frequency over the stated "
    "plausible models, not a probability of mineralisation."
)


def trench_designs(
    ctx: Context,
    model,
    regions: list[dict[str, Any]],
    depth: np.ndarray,
    *,
    boundary,
    dilation_cells: int,
    out: Path,
) -> dict[str, Any]:
    """Design the trenches of the run's target ``regions`` and write them into ``out``; return
    the summary ``Designs_Summary.json`` records under ``trenches`` and the programme."""

    from mining_pipeline.core.drilling.measured_plane import specified_plane
    from mining_pipeline.core.drilling.planning import region_geometry
    from mining_pipeline.core.drilling.trench_design import (
        TRENCH_BASES,
        TrenchSearch,
        design_trenches,
    )

    spec = ctx.spec["designs"]
    search = TrenchSearch.declared(spec.get("trenches"))
    plane = specified_plane(ctx.spec, resolve=ctx.path, grid=model.grid, seed=ctx.seed)
    placed = [
        dict(
            region,
            geometry=region_geometry(model, region["region_id"], region["cells"], declared=plane),
        )
        if plane is not None and region["region_id"] in plane.get("regions", [region["region_id"]])
        else region
        for region in regions
    ]
    table, records = design_trenches(
        model,
        placed,
        depth,
        terrain=ctx.terrain,
        boundary=boundary,
        search=search,
        dilation_cells=dilation_cells,
    )
    table.to_csv(out / TRENCH_FILES[0], index=False)
    files = [TRENCH_FILES[0]]
    stale = out / TRENCH_FILES[1]
    if stale.exists():
        stale.unlink()
    if len(table):
        _write_lines(table, out / TRENCH_FILES[1], int(ctx.spec["epsg"]))
        files.append(TRENCH_FILES[1])
    programme = table[table.programme.astype(bool)] if len(table) else table
    if regions:
        ctx.notes.append(_note(programme, records))
    return {
        "programme": programme,
        "summary": {
            "programme": programme[
                [
                    "trench_id",
                    "design_id",
                    "region_id",
                    "azimuth_deg",
                    "length_m",
                    "expected_target_m",
                    "target_m_p10",
                    "target_m_p50",
                    "target_m_p90",
                    "expected_target_m_per_m",
                    "regions_crossed",
                ]
            ].to_dict("records"),
            "options": int(len(table)),
            "regions": records,
            "settings": search.record(float(model.grid.cell)),
            "region_dilation_cells": int(dilation_cells),
            "declared_basis": search.basis,
            "basis": TRENCH_BASES,
            "method": METHOD,
            "files": files,
        },
    }


def _write_lines(table: pd.DataFrame, path: Path, epsg: int) -> None:
    import geopandas as gpd
    from shapely.geometry import LineString

    lines = [
        LineString([(row.start_easting, row.start_northing), (row.end_easting, row.end_northing)])
        for row in table.itertuples()
    ]
    gpd.GeoDataFrame(table, geometry=lines, crs=f"EPSG:{epsg}").to_file(  # ty: ignore[no-matching-overload]
        path, layer="trench_designs", driver="GPKG"
    )


def _note(programme: pd.DataFrame, records: list[dict]) -> str:
    """The run's note on its trenches: each programme trench, and each region left without one
    with why."""

    parts = [
        f"{row.trench_id} across {row.region_id} ({row.length_m:.0f} m at azimuth "
        f"{row.azimuth_deg:.0f}, expected {row.expected_target_m:.1f} m of target, P10-P90 "
        f"{row.target_m_p10:.0f}-{row.target_m_p90:.0f} m)"
        for row in programme.itertuples()
    ]
    parts += [
        f"{record['region_id']} has none: {record['reason']}"
        for record in records
        if record["status"] != "trenched"
    ]
    return "Trench designs (Trench_Designs.csv): " + "; ".join(parts) + "."
