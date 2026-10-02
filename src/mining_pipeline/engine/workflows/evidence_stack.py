"""Stack a campaign's evidence per inversion block, counting only what could have spoken.

One run of `core.volume_stack` against the campaign's real outputs:

* the scalar magnetic inversion, a **volume**, supported where the DOI says the data reach;
* the geological model, a **volume**, supported inside its extent and below ground;
* each inverted IP line, a **section**, supported within half a cell of its own line and
  above the deepest elevation the inversion resolved;
* soil geochemistry, a **surface**, supported at one cell per sampled column.

Blocks carry different subsets - one may have soil and no IP, another both lines and no
soil - which is the whole point of reporting support beside presence.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from mining_pipeline.core.interpretation.volume_stack import (
    EvidenceVolume,
    VoxelGrid,
    coincidence_summary,
    section_layer,
    stack_evidence,
    surface_layer,
    volume_layer,
)
from mining_pipeline.core.magnetics.bodies import build_regular_grid

__all__ = ["EvidenceStackResult", "SoilSource", "write_evidence_stack"]

log = logging.getLogger(__name__)

#: The IP model cell, and the geological model's own resolution. Stacking on the coarsest
#: layer's cell rather than the finest is what keeps the stack from claiming a resolution
#: only the magnetics has.
CELL_M = 50.0

#: Oldenburg & Li index above which a cell's value is the regularisation talking, not the
#: data. The inversions declare their own in metadata; this is only the fallback.
DOI_FALLBACK = 0.2

#: The absolute susceptibility level the shipped body shells use. An absolute level travels
#: between blocks; a percentile of each block's own cells does not.
SUSCEPTIBILITY_SI = 0.010


@dataclass(frozen=True)
class SoilSource:
    """A soil geochemistry GeoPackage and the column that carries the element of interest.

    The threshold is the given percentile of the assayed samples, computed from the survey
    rather than fixed, so it is a property of the data and not a number somebody chose.
    """

    path: Path
    element_column: str
    easting_column: str = "Easting"
    northing_column: str = "Northing"
    percentile: float = 95.0
    #: How the layer is named in the stack and its columns; a reader wants "soil copper",
    #: not the assay column's spelling.
    label: str | None = None

    @property
    def layer_name(self) -> str:
        return self.label or f"soil {self.element_column}"


@dataclass(frozen=True)
class EvidenceStackResult:
    output_dir: Path
    summary: Path
    blocks: tuple[str, ...]
    corroborated_cells: dict[str, int]


def _octree(path: Path, array_name: str):
    import pyvista as pv

    grid = pv.read(path)
    centres = np.asarray(grid.cell_centers().points, dtype=float)
    edge = np.cbrt(np.abs(np.asarray(grid.compute_cell_sizes()["Volume"], dtype=float)))
    widths = np.column_stack((edge, edge, edge))
    values = np.asarray(grid.cell_data[array_name], dtype=float)
    doi = (
        np.asarray(grid.cell_data["doi_index"], dtype=float)
        if "doi_index" in grid.cell_data
        else None
    )
    return centres, widths, values, doi


def _xyz(grid: np.ndarray) -> np.ndarray:
    """build_regular_grid returns (z, y, x); VoxelGrid counts (x, y, z)."""

    return np.asarray(grid).transpose(2, 1, 0)


def _magnetics_layer(
    deliverables: Path, block: str, *, susceptibility_si: float
) -> tuple[VoxelGrid, EvidenceVolume, dict]:
    directory = deliverables / "inversion" / f"block_{block}"
    meta = json.loads(
        (directory / f"block_{block}_Inversion_Metadata_v01.json").read_text(encoding="utf-8")
    )
    doi_threshold = float(meta["depth_of_investigation"].get("threshold", DOI_FALLBACK))

    centres, widths, values, doi = _octree(
        directory / f"block_{block}_Scalar_Susceptibility_Model_v01.vtu", "susceptibility_si"
    )
    model, origin, cell = build_regular_grid(centres, widths, values, cell=CELL_M)
    lattice = (origin, model.shape)
    if doi is None:
        raise ValueError(f"{block}: the scalar model carries no DOI cube; rerun with --doi")
    doi_cube, _, _ = build_regular_grid(centres, widths, doi, cell=CELL_M, lattice=lattice)

    model = _xyz(model)
    doi_cube = _xyz(doi_cube)
    voxels = VoxelGrid(
        origin=(float(origin[0]), float(origin[1]), float(origin[2])),
        cell=cell,
        shape=model.shape,
    )

    # Support is where the data reach, not where the mesh extends: a cell the DOI calls
    # regularisation is a cell the inversion could not speak about, and counting it would
    # let the smoothness operator vote.
    support = np.isfinite(model) & np.isfinite(doi_cube) & (doi_cube <= doi_threshold)
    present = support & (model >= susceptibility_si)
    layer = volume_layer("magnetic susceptibility", present, support)
    facts = {
        "doi_threshold": doi_threshold,
        "susceptibility_level_si": susceptibility_si,
        "mesh_cells_on_grid": int(np.isfinite(model).sum()),
        "data_constrained_cells": int(support.sum()),
    }
    return voxels, layer, facts


def _geology_layer(
    deliverables: Path, voxels: VoxelGrid, *, data_prefix: str
) -> tuple[EvidenceVolume | None, np.ndarray, dict | None]:
    """An intrusive contact within one cell - geometry from the model, not a favourability call.

    Skarn and contact-metasomatic mineralisation sits at the margin of an intrusion, so the
    geometric statement "an intrusive unit meets a non-intrusive one here" is the one the
    model can actually make. Calling a unit favourable would be a geologist's judgement
    dressed up as a derived layer.

    Where that contact runs depends on assumed dips, unit order, reach and cover as much as on
    the map, so the layer speaks only where the model's alternative-assumption scenarios agree:
    present where every one of them puts a contact, absent where none does, and silent where
    they disagree. A model without scenarios cannot say which of its contacts survive its own
    assumptions, so it contributes no layer at all.
    """

    import pyvista as pv

    from mining_pipeline.core.geology.geological_model import contact_cells

    meta_path = deliverables / f"{data_prefix}_Phase11_Geological_Model_v01.json"
    mesh_path = deliverables / f"{data_prefix}_Phase11_Geological_Model_v01.vtu"
    if not meta_path.is_file() or not mesh_path.is_file():
        # Without a model there is no "below ground" either, so every column is reachable.
        return None, np.ones(voxels.shape, dtype=bool), None
    model_meta = json.loads(meta_path.read_text(encoding="utf-8"))
    intrusive = {
        int(unit["unit_index"]) for unit in model_meta["units"] if unit["kind"] == "intrusive"
    }
    mesh = pv.read(mesh_path)
    centres = np.asarray(mesh.cell_centers().points, dtype=float)
    edge = np.cbrt(np.abs(np.asarray(mesh.compute_cell_sizes()["Volume"], dtype=float)))
    widths = np.column_stack((edge, edge, edge))
    unit_index = np.asarray(mesh.cell_data["unit_index"], dtype=float)
    above = np.asarray(mesh.cell_data["above_ground"], dtype=float)

    lattice = (
        np.asarray(voxels.origin, dtype=float),
        (voxels.shape[2], voxels.shape[1], voxels.shape[0]),
    )

    def regular(values):
        grid, _, _ = build_regular_grid(centres, widths, values, cell=voxels.cell, lattice=lattice)
        return _xyz(grid)

    units = regular(unit_index)
    air = regular(above)
    below_ground = np.isfinite(units) & np.isfinite(air) & (air < 0.5)
    contact = contact_cells(units, below_ground, intrusive)
    facts: dict = {
        "intrusive_unit_indices": sorted(intrusive),
        "model_status": "provisional, not production-accepted",
        "caveat": model_meta.get("caveat"),
        "modelled_cells_on_grid": int(below_ground.sum()),
        "contact_cells": int(contact.sum()),
    }
    fields = [s["field"] for s in model_meta.get("scenarios") or [] if s["field"] in mesh.cell_data]
    if not fields:
        facts["decision_use"] = "not_assessed"
        facts["excluded"] = (
            "the model records no alternative-assumption scenarios, so none of its contacts is "
            "known to survive its own assumptions"
        )
        return None, below_ground, facts
    alternatives = [
        contact_cells(
            regular(np.asarray(mesh.cell_data[name], dtype=float)), below_ground, intrusive
        )
        for name in fields
    ]
    always = contact & np.logical_and.reduce(alternatives)
    never = ~contact & ~np.logical_or.reduce(alternatives)
    support = below_ground & (always | never)
    layer = volume_layer("intrusive contact", always, support)
    facts.update(
        decision_use="eligible",
        scenarios=len(fields),
        contact_cells_in_every_scenario=int(always.sum()),
        cells_where_scenarios_disagree=int((below_ground & ~support).sum()),
    )
    return layer, below_ground, facts


def _ip_layers(
    deliverables: Path, voxels: VoxelGrid, *, data_prefix: str
) -> tuple[list[EvidenceVolume], list[dict]]:
    """One evidence layer per decision-eligible inverted line.

    A line whose inversion missed its fit or lost its requested DOI measures nothing a
    coincidence count may rely on, so it contributes neither presence nor support; its facts
    entry says why it was left out.
    """

    import geopandas as gpd

    from mining_pipeline.core.ip.inversion_2d import LINE_LAYER
    from mining_pipeline.core.ip.model_support import electrical_model_support
    from mining_pipeline.core.ip.storage import read_collection
    from mining_pipeline.core.ip.workflow import load_ip_inversion

    with read_collection(deliverables, data_prefix, "2D"):
        support = load_ip_inversion(deliverables, data_prefix)
        if support is None or support.geopackage is None:
            return [], []
        lines = gpd.read_file(support.geopackage, layer=LINE_LAYER).set_index("line_id")
    eastings, northings, _elevations = voxels.centres()
    east_lo, east_hi = eastings.min() - voxels.cell, eastings.max() + voxels.cell
    north_lo, north_hi = northings.min() - voxels.cell, northings.max() + voxels.cell

    layers: list[EvidenceVolume] = []
    facts: list[dict] = []
    for inverted in support.lines:
        line = lines.loc[inverted.line_id]
        state = electrical_model_support(inverted.metadata)
        model = inverted.cells
        inside = model["easting"].between(east_lo, east_hi) & model["northing"].between(
            north_lo, north_hi
        )
        if not inside.any():
            continue
        if not state.eligible:
            facts.append(
                {
                    "line_id": inverted.line_id,
                    "decision_use": state.decision_use,
                    "fit_status": state.fit_status,
                    "doi_state": state.doi_state,
                    "excluded": state.decision_basis,
                }
            )
            continue
        model = model[inside]
        coordinates = np.asarray(line.geometry.coords, dtype=float)

        threshold = float(line["chargeable_threshold_mv_v"])
        resolved = model[model["in_core"].astype(bool)]
        floor = float(resolved["elevation_m"].min()) if len(resolved) else None

        present = np.zeros(voxels.shape, dtype=bool)
        chargeable = model[model["chargeability_mv_v"] >= threshold]
        xi = np.clip(
            ((chargeable["easting"] - voxels.origin[0]) / voxels.cell).astype(int),
            0,
            voxels.shape[0] - 1,
        )
        yi = np.clip(
            ((chargeable["northing"] - voxels.origin[1]) / voxels.cell).astype(int),
            0,
            voxels.shape[1] - 1,
        )
        zi = np.clip(
            ((chargeable["elevation_m"] - voxels.origin[2]) / voxels.cell).astype(int),
            0,
            voxels.shape[2] - 1,
        )
        present[xi, yi, zi] = True

        layer = section_layer(
            f"IP {inverted.line_id}",
            present,
            grid=voxels,
            line_easting=coordinates[:, 0],
            line_northing=coordinates[:, 1],
            half_width_m=voxels.cell / 2.0,
            min_elevation_m=floor,
        )
        layers.append(layer)
        facts.append(
            {
                "line_id": inverted.line_id,
                "array": str(line["array"]),
                "readings": int(line["readings"]),
                "chargeable_threshold_mv_v": threshold,
                "deepest_resolved_elevation_m": floor,
                "corridor_half_width_m": voxels.cell / 2.0,
                "supported_cells": int(layer.support.sum()),
                "chargeable_cells": int(layer.present.sum()),
                "decision_use": state.decision_use,
                "fit_status": state.fit_status,
                "doi_state": state.doi_state,
            }
        )
    return layers, facts


def _soil_layer(
    source: SoilSource, voxels: VoxelGrid, below_ground: np.ndarray
) -> tuple[EvidenceVolume | None, dict | None]:
    import geopandas as gpd

    soil = gpd.read_file(source.path)
    assayed = soil[soil[source.element_column].notna()]
    if not len(assayed):
        return (None, None)
    values = assayed[source.element_column].astype(float)
    threshold = float(np.percentile(values, source.percentile))

    eastings, northings, _ = voxels.centres()
    east_lo, east_hi = eastings.min() - voxels.cell / 2, eastings.max() + voxels.cell / 2
    north_lo, north_hi = northings.min() - voxels.cell / 2, northings.max() + voxels.cell / 2
    inside = assayed[source.easting_column].between(east_lo, east_hi) & assayed[
        source.northing_column
    ].between(north_lo, north_hi)
    if not inside.any():
        return (None, None)
    held = assayed[inside]

    def _columns(frame) -> np.ndarray:
        mask = np.zeros(voxels.shape[:2], dtype=bool)
        xi = np.clip(
            ((frame[source.easting_column] - voxels.origin[0]) / voxels.cell).astype(int),
            0,
            voxels.shape[0] - 1,
        )
        yi = np.clip(
            ((frame[source.northing_column] - voxels.origin[1]) / voxels.cell).astype(int),
            0,
            voxels.shape[1] - 1,
        )
        mask[xi, yi] = True
        return mask

    # Support is the columns a sampler actually stood in, not the whole block. Two samples
    # clipping a corner speak for two cells; letting them speak for the grid would report
    # the survey as having looked at ground it never visited and found nothing.
    sampled = _columns(held)
    columns = _columns(held[held[source.element_column].astype(float) >= threshold])

    # A sample over a column the geological model does not reach has nowhere to sit, and the
    # surface layer refuses rather than dropping it - so the map is clipped to modelled ground
    # and the drop is counted here instead of vanishing.
    reachable = below_ground.any(axis=2)
    unreachable = int(np.count_nonzero(sampled & ~reachable))
    sampled &= reachable
    columns &= reachable

    layer = surface_layer(
        source.layer_name,
        columns,
        grid=voxels,
        below_ground=below_ground,
        sampled_columns=sampled,
    )
    facts = {
        "source": str(source.path),
        "element": source.element_column,
        "percentile": source.percentile,
        "threshold": threshold,
        "assayed_samples": int(len(assayed)),
        "samples_over_this_block": int(len(held)),
        "sampled_columns": int(sampled.sum()),
        "anomalous_columns": int(columns.sum()),
        "columns_dropped_outside_the_geological_model": unreachable,
    }
    return (layer, facts)


def write_evidence_stack(
    deliverables: Path,
    output_dir: Path,
    *,
    data_prefix: str,
    epsg: int,
    blocks: tuple[str, ...] | None = None,
    soil: SoilSource | None = None,
    susceptibility_si: float = SUSCEPTIBILITY_SI,
) -> EvidenceStackResult:
    """Stack every layer the campaign folder holds, per inverted block."""

    import geopandas as gpd

    from mining_pipeline.core.interpretation.target_table import discover_blocks

    deliverables = Path(deliverables)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    chosen = tuple(blocks) if blocks else discover_blocks(deliverables)
    if not chosen:
        raise ValueError(f"no inverted blocks under {deliverables / 'inversion'}")
    report: dict[str, object] = {"cell_m": CELL_M, "blocks": {}}
    corroborated_cells: dict[str, int] = {}

    for block in chosen:
        voxels, magnetics, mag_facts = _magnetics_layer(
            deliverables, block, susceptibility_si=susceptibility_si
        )
        geology, below_ground, geo_facts = _geology_layer(
            deliverables, voxels, data_prefix=data_prefix
        )
        ip_layers, ip_facts = _ip_layers(deliverables, voxels, data_prefix=data_prefix)
        soil_layer, soil_facts = (
            _soil_layer(soil, voxels, below_ground) if soil is not None else (None, None)
        )

        layers = [magnetics, *([geology] if geology is not None else []), *ip_layers]
        if soil_layer is not None:
            layers.append(soil_layer)
        table = stack_evidence(voxels, layers)
        summary = coincidence_summary(table, layers)

        table.to_parquet(output_dir / f"{block}_evidence_stack.parquet", index=False)
        corroborated = table[(table["support"] > 1) & (table["present"] == table["support"])]
        gpkg = output_dir / f"{block}_evidence_stack.gpkg"
        if gpkg.exists():
            gpkg.unlink()
        if len(corroborated):
            points = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                corroborated.reset_index(drop=True),
                geometry=gpd.points_from_xy(corroborated["easting_m"], corroborated["northing_m"]),
                crs=f"EPSG:{epsg}",
            )
            # One layer per support level: a reader opening this in QGIS should not have to
            # know that 2 of 2 and 3 of 3 are different strengths of the same claim.
            for level in sorted(set(corroborated["support"])):
                points[points["support"] == level].to_file(
                    gpkg, layer=f"agree_{int(level)}_of_{int(level)}", driver="GPKG"
                )
        corroborated_cells[block] = int(len(corroborated))
        log.info(
            "%s: %s cells supported; %s fully agreeing; max support %s of %s",
            block,
            f"{summary['cells']:,}",
            f"{summary['fully_agreeing_cells']:,}",
            summary["max_support_anywhere"],
            summary["layer_count"],
        )
        report["blocks"][block] = {
            "grid": {
                "origin": list(voxels.origin),
                "cell_m": voxels.cell,
                "shape": list(voxels.shape),
            },
            "magnetics": mag_facts,
            "geology": geo_facts,
            "ip": ip_facts,
            "soil": soil_facts,
            "stack": summary,
            "corroborated_cells": int(len(corroborated)),
        }

    summary_path = output_dir / "evidence_stack_summary.json"
    summary_path.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    return EvidenceStackResult(
        output_dir=output_dir,
        summary=summary_path,
        blocks=chosen,
        corroborated_cells=corroborated_cells,
    )
