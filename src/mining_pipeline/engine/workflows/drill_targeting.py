"""Calculate ranked drill-hole designs from every independent line of evidence.

The stages run in order and each writes its tables before the next starts:

1. holes - align collars (field-located control points correct the map positions), classify
   the logs and composite the analyses, each with its uncertainty and reliability;
2. geology - a jointly sampled ensemble of geological models weighted by the logs;
3. geophysics - every accepted inversion ensemble member resampled to one voxel grid;
4. surface - indicator kriging of the surface geochemistry, each element from the one pXRF or
   laboratory population the specification names for it, and, where the specification declares
   a satellite source, the share of a mineral system's surface assemblage anomalous above each
   column (read before the geology, so a block that cannot be read stops the run early);
5. targets - realisations of combined belief, persistent target volumes, with the 3-D grade
   model of the drilled analyses as a source when the specification declares one;
6. designs - each target region's shape, complete trajectories searched, ranked and assembled
   into a programme, with predicted grades along every design;
7. hold-out - predictions of withheld holes, written before they are scored.

The science lives in ``core`` (hole evidence, the geology ensemble, geophysical members, surface
indicators, the grade model, evidence sources, target model, trajectory planning and
validation); this module resolves the specification, runs the stages in order and records what
was done.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.core.drilling.hole_evidence import HoleEvidence, core_pxrf_sources
from mining_pipeline.core.drilling.positions import (
    HolePosition,
    position_draws,
    require_terrain_margin,
)
from mining_pipeline.core.interpretation.volume_stack import VoxelGrid

__all__ = ["execute", "hole_source_paths", "source_paths"]


def _json(path: Path, value) -> None:
    path.write_text(json.dumps(value, indent=2, allow_nan=False, default=str) + "\n", "utf-8")


@dataclass
class Context:
    spec: dict[str, Any]
    spec_dir: Path
    output: Path
    rng: np.random.Generator
    terrain: Any = None
    grid: VoxelGrid | None = None
    ground: np.ndarray | None = None
    #: The analysis extent and, per cell, whether its column lies inside it.
    extent: Any = None
    active: np.ndarray | None = None
    notes: list[str] = field(default_factory=list)

    def path(self, value) -> Path:
        return beside(value, self.spec_dir)

    def stage(self, name: str) -> Path:
        folder = self.output / name
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    @property
    def seed(self) -> int:
        return int(self.spec.get("seed", 20261012))


def build_grid(ctx: Context) -> None:
    """The common voxel grid: the analysis box, from below the lowest ground to above the highest."""

    import geopandas as gpd
    import shapely

    from mining_pipeline.core.interpretation.analysis_extent import declared_extent, grid_box
    from mining_pipeline.core.magnetics.bodies import terrain_sampler

    spec = ctx.spec
    epsg = int(spec["epsg"])
    ctx.terrain = terrain_sampler(
        ctx.path(spec["terrain"]), epsg=epsg, fallback_elevation=float("nan")
    )
    grid_spec = spec["grid"]
    declared = grid_spec["extent"]
    area, records, boundary = declared_extent(spec, resolve=ctx.path)
    if records is not None:
        window = declared.get("window")
        out = ctx.stage("00_extent")
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"name": ["analysis extent"]}, geometry=[area], crs=f"EPSG:{epsg}"
        ).to_file(out / "Analysis_Extent.gpkg", layer="analysis_extent", driver="GPKG")
        _json(
            out / "Analysis_Extent.json",
            {
                "area_km2": area.area / 1e6,
                "bounds": list(area.bounds),
                "buffer_m": float(declared["buffer_m"]),
                "clipped_to_boundary": boundary is not None,
                "window": window,
                "footprints": records,
                "basis": declared.get("basis", ""),
            },
        )
    ctx.extent = area
    cell = float(grid_spec["cell_m"])
    xmin, ymin, xmax, ymax = grid_box(area.bounds, cell)
    nx, ny = round((xmax - xmin) / cell), round((ymax - ymin) / cell)
    xs = xmin + (np.arange(nx) + 0.5) * cell
    ys = ymin + (np.arange(ny) + 0.5) * cell
    gx, gy = np.meshgrid(xs, ys, indexing="ij")
    ground = np.asarray(ctx.terrain(gx.ravel(), gy.ravel()), dtype=float).reshape(nx, ny)
    if not np.isfinite(ground).all():
        raise ValueError("terrain does not cover the whole analysis grid")
    z_top = float(np.ceil((ground.max() + cell) / cell) * cell)
    z_bottom = float(np.floor((ground.min() - float(grid_spec["depth_m"])) / cell) * cell)
    nz = int(round((z_top - z_bottom) / cell))
    ctx.grid = VoxelGrid(origin=(xmin, ymin, z_bottom), cell=cell, shape=(nx, ny, nz))
    ctx.ground = ground
    inside = shapely.contains_xy(area, gx.ravel(), gy.ravel()).reshape(nx, ny)
    ctx.active = np.repeat(inside[:, :, None], nz, axis=2).ravel()


def _bounds(ctx: Context) -> tuple[float, float, float, float]:
    assert ctx.grid is not None
    x0, y0, _ = ctx.grid.origin
    return (
        x0,
        y0,
        x0 + ctx.grid.shape[0] * ctx.grid.cell,
        y0 + ctx.grid.shape[1] * ctx.grid.cell,
    )


# --------------------------------------------------------------------------- stage 1: holes


def prepare_holes(ctx: Context) -> HoleEvidence:
    """Collar alignment, classified logs and composited analyses for every relevant hole."""

    from mining_pipeline.core.drilling.hole_evidence import class_rules, read_hole_evidence

    out = ctx.stage("01_holes")
    holes = read_hole_evidence(
        ctx.spec["holes"],
        rules=class_rules(ctx.spec["geology"]["classes"]),
        epsg=int(ctx.spec["epsg"]),
        bounds=_bounds(ctx),
        resolve=ctx.path,
        notes=ctx.notes,
    )
    holes.holes.to_csv(out / "Holes.csv", index=False)
    holes.classes.to_csv(out / "Logged_Classes.csv", index=False)
    holes.analyses.to_csv(out / "Analyses.csv", index=False)
    holes.set_aside.to_csv(out / "Analyses_QC.csv", index=False)
    holes.composites.to_csv(out / "Composites.csv", index=False)
    core = holes.core_pxrf
    if core is not None and len(core.readings):
        core.duplicates.to_csv(out / "Core_pXRF_Duplicates.csv", index=False)
        core.partial_shots.to_csv(out / "Core_pXRF_Partial_Shots.csv", index=False)
        pd.DataFrame(core.sources).to_csv(out / "Core_pXRF_Sources.csv", index=False)
        if len(core.relation):
            core.pairs.to_csv(out / "Core_pXRF_Instrument_Pairs.csv", index=False)
            core.relation.to_csv(out / "Core_pXRF_Instrument_Relation.csv", index=False)
    _json(out / "Holes_Summary.json", {**holes.summary, "notes": ctx.notes})
    require_terrain_margin(holes.positions().values(), ctx.terrain)
    return holes


# --------------------------------------------------------------------------- stage 2: geology


def geology_ensemble(ctx: Context, holes: HoleEvidence, *, reuse: bool = False) -> dict[str, Any]:
    """Jointly sampled geological models, their loggable classes and their drill-log weights."""

    from mining_pipeline.core.geology.drill_ensemble import geology_ensemble as ensemble

    assert ctx.grid is not None
    out = ctx.stage("02_geology")
    geology = ensemble(
        ctx.spec["geology"],
        holes,
        ctx.grid,
        terrain=ctx.terrain,
        epsg=int(ctx.spec["epsg"]),
        out=out,
        resolve=ctx.path,
        notes=ctx.notes,
        rng=ctx.rng,
        blind_holes=ctx.spec.get("holdout", {}).get("blind_holes", ()),
        vertical_datum=str(ctx.spec.get("vertical_datum", "unrecorded")),
        reuse=reuse,
    )
    _json(out / "Geology_Summary.json", geology["summary"])
    return geology


def load_geology(ctx: Context) -> dict[str, Any]:
    """The geology ensemble a previous stage wrote, without rebuilding the models."""

    folder = ctx.output / "02_geology"
    saved = np.load(folder / "Geology_Classes.npz")
    summary = json.loads((folder / "Geology_Summary.json").read_text(encoding="utf-8"))
    return {
        "classes": saved["classes"],
        "weights": saved["weights"],
        "log_likelihood": saved.get("log_likelihood"),
        "weighting_applied": bool(saved["weighting_applied"])
        if "weighting_applied" in saved
        else True,
        "holes": [str(h) for h in saved["holes"]] if "holes" in saved else [],
        "summary": summary,
    }


# --------------------------------------------------------------------------- stage 3: geophysics


def geophysical_members(ctx: Context) -> dict[str, Any]:
    from mining_pipeline.core.interpretation.geophysical_members import (
        ip_section_members,
        magnetic_members,
    )

    assert ctx.grid is not None and ctx.ground is not None
    spec = ctx.spec["geophysics"]
    members = {
        "ip": ip_section_members(
            spec["ip"], ctx.grid, ctx.ground, resolve=ctx.path, notes=ctx.notes, active=ctx.active
        ),
        "magnetics": magnetic_members(
            spec["magnetics"], ctx.grid, ctx.ground, resolve=ctx.path, active=ctx.active
        ),
    }
    for line in members["ip"]["lines"]:
        if "body_test" in line:
            test = line["body_test"]
            ctx.notes.append(
                f"IP {line['line_id']}: ground the members cannot see is tested for a "
                f"{test['body_size_m']:g} m cube against the line's readings (background "
                f"Matern {test['smoothness']:g}, ranges {test['ranges_m'][0]:.0f} m along and "
                f"{test['ranges_m'][1]:.0f} m in pseudo-depth); bounded grid cells per member "
                f"{'/'.join(str(n) for n in test['bounded_grid_cells_per_member'])}"
            )
    for scope in members["magnetics"]["scopes"]:
        if "body_test" in scope:
            test = scope["body_test"]
            ctx.notes.append(
                f"Magnetics {Path(scope['path']).name}: {test['tested_cells']} cells the model "
                f"cannot see are tested for a {test['body_size_m']:g} m cube magnetised "
                f"{test['magnetisation']} against the block's readings (background Matern "
                f"{test['smoothness']:g}, range {test['ranges_m'][0]:.0f} m)"
            )
    return members


# --------------------------------------------------------------------------- stage 4: surface


#: What the surface stage records for a specification without a ``surface`` block.
NO_SURFACE_SAMPLING = (
    "The specification declares no surface block, because no surface sampling of the area is "
    "held. No column has surface evidence: the surface is unknown everywhere, neither for nor "
    "against a target."
)


def surface_geochemistry(ctx: Context) -> dict[str, Any]:
    """Indicator kriging of surface geochemistry: the chance each column's soil exceeds the fence.

    An area never sampled at the surface declares no ``surface`` block, and its columns carry
    no surface evidence rather than an estimate from nothing.
    """

    from mining_pipeline.core.geochemistry.surface_indicators import surface_indicators

    assert ctx.grid is not None
    out = ctx.stage("04_surface")
    if "surface" not in ctx.spec:
        summary = {"elements": {}, "populations": {}, "basis": NO_SURFACE_SAMPLING}
        _json(out / "Surface_Summary.json", summary)
        return {"elements": [], "results": {}, "summary": summary, "tables": {}, "samples": {}}
    surface = surface_indicators(ctx.spec["surface"], ctx.grid, resolve=ctx.path)
    for name, table in surface["tables"].items():
        table.to_csv(out / f"{name}.csv", index=False)
    results = surface["results"]
    arrays = {f"{k}_probability": v["probability"] for k, v in results.items()}
    arrays.update({f"{k}_supported": v["supported"] for k, v in results.items()})
    np.savez_compressed(out / "Surface_Indicators.npz", **arrays)
    _json(out / "Surface_Summary.json", surface["summary"])
    return surface


def satellite_evidence(ctx: Context) -> dict[str, Any] | None:
    """The share of a mineral system's surface assemblage anomalous above each grid column.

    Read from the ``interpretation.mineral-systems`` folder that ``targets.sources.satellite``
    names; a specification without the block (or a variant that sets it to null) has no
    satellite source, and nothing is read or written.
    """

    from mining_pipeline.core.remote_sensing.assemblage_support import (
        SatelliteSource,
        assemblage_columns,
    )

    declared = ctx.spec.get("targets", {}).get("sources", {}).get("satellite")
    if declared is None:
        return None
    assert ctx.grid is not None
    block = SatelliteSource.model_validate(declared)
    support, record = assemblage_columns(
        block,
        ctx.path(block.folder),
        ctx.grid,
        epsg=int(ctx.spec["epsg"]),
        active=ctx.active,
    )
    out = ctx.stage("04_surface")
    np.savez_compressed(out / "Satellite_Support.npz", support=support.astype(np.float32))
    _json(out / "Satellite_Summary.json", record)
    assemblage = block.system or "the declared groups"
    ctx.notes.append(
        f"Satellite source: {assemblage} ({len(record['groups'])} mineral groups) is observed "
        f"above {record['columns_observed']} of the {record['columns_in_extent']} columns of the "
        f"analysis extent and anomalous above {record['columns_with_support']}. It lends target "
        "mass only, never mass against, and its reliability is fitted on the drilled intervals."
    )
    return {"support": support, "summary": record}


# --------------------------------------------------------------------------- stage 5: targets


@dataclass
class SharedEvidence:
    """What every target model of a run shares, built once: hold-out folds only add to it.

    ``fixed`` are the sources no withheld hole changes; ``intervals`` are the drilled intervals
    whose outcomes calibrate and test the sources, with their position draws in ``cells``;
    ``support`` holds each fitted fixed source's support at those intervals, measured once and
    only read afterwards, so folds running side by side cannot disturb it.
    """

    geology: dict[str, Any]
    geology_layer: Any
    fixed: list
    depth: np.ndarray
    below: np.ndarray
    intervals: pd.DataFrame
    cells: np.ndarray
    support: dict[str, np.ndarray] = field(default_factory=dict)


def shared_evidence(
    ctx: Context, holes: HoleEvidence, geology, geophysics, surface, satellite=None
):
    from mining_pipeline.core.interpretation.evidence_sources import (
        fixed_sources,
        geology_source,
        interval_cells,
        measured_support,
        outcome_intervals,
    )
    from mining_pipeline.core.interpretation.target_sources import depth_below_ground

    assert ctx.grid is not None and ctx.ground is not None
    spec = ctx.spec["targets"]
    sources_spec = spec["sources"]
    depth = depth_below_ground(ctx.grid, ctx.ground)
    below = depth > 0
    if ctx.active is not None:
        # Cells outside the analysis extent are not evidence for anything.
        below = below & ctx.active
    geology_layer = geology_source(
        geology,
        holes,
        ctx.grid,
        below=below,
        host_classes=ctx.spec["geology"]["host_classes"],
        contact_distance_m=float(ctx.spec["geology"]["host_contact_distance_m"]),
        spec=sources_spec["geology"],
    )
    fixed = fixed_sources(
        sources_spec,
        ctx.grid,
        depth=depth,
        geophysics=geophysics,
        surface=surface,
        satellite=satellite,
    )
    intervals = outcome_intervals(holes, spec)
    draws = int(spec.get("calibration", {}).get("position_draws", 16))
    # Positions of the outcome intervals have their own generator, so every fold and every
    # variant scores the same plausible positions.
    cells = interval_cells(
        holes,
        intervals,
        ctx.grid,
        terrain=ctx.terrain,
        draws=draws,
        rng=np.random.default_rng((ctx.seed, 11)),
    )
    support = measured_support(fixed, sources_spec, cells) if len(intervals) else {}
    return SharedEvidence(geology, geology_layer, fixed, depth, below, intervals, cells, support)


def _write_grade(out: Path, grade, source_spec: dict[str, Any]) -> None:
    """The grade model's record: summary, variograms, the data it used and its grids."""

    _json(
        out / "Grade_Model_Summary.json",
        {
            "elements": grade.summary,
            "source": source_spec,
            "basis": "Normal-score simple kriging per element: P(grade > cutoff) is the chance that a composite drilled at that point, of the data's average quality, exceeds the cutoff under the multi-Gaussian model. The source commits it in proportion to how far the data reduce the kriging variance.",
        },
    )
    for element, model in grade.models.items():
        model.variograms.to_csv(out / f"Grade_{element}_Variogram.csv", index=False)
        pd.DataFrame(
            {
                "hole_id": model.hole,
                "easting": model.xyz[:, 0],
                "northing": model.xyz[:, 1],
                "elevation": model.xyz[:, 2],
                "score": model.scores,
                "error_variance": model.error_variance,
            }
        ).to_csv(out / f"Grade_{element}_Data.csv", index=False)
    if grade.grid:
        np.savez_compressed(
            out / "Grade_Model.npz",
            **{
                f"{element}_{name}": values
                for element, arrays in grade.grid.items()
                for name, values in arrays.items()
            },
        )


def _satellite_fit_note(fit) -> str:
    """What the drilled intervals made of the satellite source's reliability, in words."""

    if fit.support <= 0:
        return (
            "Satellite source: no drilled interval lies under its support, so the drilling "
            f"cannot test it and its declared reliability {fit.declared:g} stands."
        )
    return (
        f"Satellite source: reliability fitted to {fit.fitted:.3f} from the declared "
        f"{fit.declared:g} on {fit.support:.1f} intervals' worth of support, "
        f"{fit.mineralised_support:.1f} of it on mineralised intervals; every hold-out fold "
        "refits it from the holes it keeps."
    )


def target_model(
    ctx: Context,
    holes: HoleEvidence,
    shared: SharedEvidence,
    *,
    rng,
    exclude_holes=(),
    label: str = "",
    realisations: int | None = None,
    write: bool = True,
    geology_weights=None,
):
    """Realisations of combined belief and the persistent target volumes they define.

    Sources that declare ``fit_prior_count`` are discounted to the reliability measured on the
    drilled intervals of holes outside ``exclude_holes``. A declared grade model is refitted
    from the holes outside ``exclude_holes``, so a withheld hole never shapes the grades it is
    tested against.
    """

    from mining_pipeline.core.interpretation.evidence_sources import (
        calibrated_sources,
        drilled_sources,
        grade_evidence,
    )
    from mining_pipeline.core.interpretation.target_model import build_realisations, target_regions

    out = ctx.stage(f"05_targets{label}") if write else ctx.output
    spec = ctx.spec["targets"]
    sources_spec = spec["sources"]
    assert ctx.grid is not None
    grid = ctx.grid
    drilled, tables = drilled_sources(
        ctx.spec,
        holes,
        grid,
        terrain=ctx.terrain,
        resolve=ctx.path,
        rng=rng,
        exclude_holes=exclude_holes,
    )
    measured = dict(shared.support)
    grade = None
    if "grade_model" in ctx.spec:
        grade = grade_evidence(
            ctx.spec,
            holes,
            grid,
            terrain=ctx.terrain,
            below=shared.below,
            exclude_holes=exclude_holes,
            intervals=shared.intervals,
            cells=shared.cells,
            describe=write and not tuple(exclude_holes),
        )
        drilled.append(grade.source)
        if grade.support is not None:
            measured[grade.source.name] = grade.support
    sources, fits = calibrated_sources(
        [*shared.fixed, *drilled],
        sources_spec,
        shared.intervals,
        shared.cells,
        exclude_holes=exclude_holes,
        measured=measured,
    )
    if write and not tuple(exclude_holes):
        ctx.notes.extend(_satellite_fit_note(fit) for fit in fits if fit.source == "satellite")
    geology_layer = shared.geology_layer
    if geology_weights is not None:
        import dataclasses

        geology_layer = dataclasses.replace(geology_layer, option_weights=geology_weights)
    if write:
        for name, table in tables.items():
            table.to_csv(out / f"{name}.csv", index=False)
        if grade is not None:
            _write_grade(out, grade, sources_spec["grade_model"])
    model = build_realisations(
        grid,
        below_ground=shared.below,
        geology=geology_layer,
        classes=shared.geology["classes"],
        class_names=[rule.name for rule in holes.rules],
        sources=sources,
        count=int(realisations or spec["realisations"]),
        belief_threshold=float(spec["belief_threshold"]),
        rng=rng,
    )
    regions, table = target_regions(
        model,
        persistence_threshold=float(spec["persistence_threshold"]),
        minimum_cells=int(spec["minimum_cells"]),
    )
    threshold = float(spec["belief_threshold"])
    attainable = [
        {
            "source": name,
            "largest_target_mass": value,
            "reaches_cutoff_alone": bool(value >= threshold),
        }
        for name, value in model.source_largest_target.items()
    ]
    if not write:
        return {
            "model": model,
            "regions": regions,
            "table": table,
            "summary": {},
            "fits": fits,
            "attainable": attainable,
            "grade": grade,
        }
    table.to_csv(out / "Target_Regions.csv", index=False)
    np.savez_compressed(
        out / "Target_Model.npz",
        persistence=model.persistence.astype(np.float32),
        belief=model.belief_mean.astype(np.float32),
        plausibility=model.plausibility_mean.astype(np.float32),
        conflict=model.conflict_mean.astype(np.float32),
        origin=np.asarray(grid.origin),
        cell=grid.cell,
        shape=np.asarray(grid.shape),
    )
    sensitivity = []
    for threshold in spec.get("persistence_sensitivity", []):
        _, alt = target_regions(
            model, persistence_threshold=float(threshold), minimum_cells=int(spec["minimum_cells"])
        )
        sensitivity.append(
            {
                "persistence_threshold": threshold,
                "regions": len(alt),
                "cells": int(alt.cells.sum()) if len(alt) else 0,
            }
        )
    summary = {
        "realisations": model.count,
        "sources": [s.name for s in [geology_layer, *sources]],
        "regions": len(regions),
        "region_table": table.to_dict("records"),
        "persistence_sensitivity": sensitivity,
        "interpretation_groups": len(model.group_names),
        "reliability_fits": [fit.as_record() for fit in fits],
        "attainable_belief": attainable,
        "attainable_basis": "The largest target mass each source committed in any cell of any realisation, against the belief cutoff: a source below the cutoff can only make a target together with others.",
        "basis": "Persistence is the share of the stated plausible realisations in which a cell's combined belief reaches the threshold; it is not a probability of mineralisation.",
    }
    if grade is not None:
        summary["grade_model"] = grade.summary
    _json(out / "Target_Summary.json", summary)
    return {
        "model": model,
        "regions": regions,
        "table": table,
        "summary": summary,
        "fits": fits,
        "attainable": attainable,
        "grade": grade,
    }


# --------------------------------------------------------------------------- stage 6: designs


def _straight_bins(row: dict, bin_m: float) -> tuple[np.ndarray, np.ndarray]:
    """Bin edges along a design and its direction (east, north, up)."""

    from mining_pipeline.core.drilling.planning import directions

    length = float(row["planned_depth_m"])
    edges = np.append(np.arange(0.0, length, bin_m), length)
    return edges, directions(float(row["azimuth_deg"]), -float(row["dip_deg"]))


def design_grades(
    grade, designs: pd.DataFrame, search, *, probability: float
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Predicted grades along every design's planned path: per bin, as metres above each
    cutoff, and as the intervals where a cutoff is exceeded with at least ``probability``.

    Returns the per-bin table; one row per design with, for every element, the metres the
    composites inform (``grade_<element>_informed_m``) and for every cutoff the expected
    metres above it within them (the sum over informed bins of their length times its
    exceedance); and every design's intervals with their along-hole and vertical depths,
    crossing angle and true thickness, so each ranked option can be read without the programme.
    Uninformed metres count towards no cutoff: there the model would only return its prior.
    """

    from mining_pipeline.core.drilling.grade_model import grade_intervals, path_grades

    tables, totals, runs = [], [], []
    for row in designs.to_dict("records"):
        edges, vector = _straight_bins(row, search.bin_m)
        collar = np.array([row["easting"], row["northing"], row["rl_m"]], dtype=float)
        centres = (edges[:-1] + edges[1:]) / 2.0
        table = path_grades(grade.models, (collar + centres[:, None] * vector)[None], edges)
        lengths = np.diff(edges)
        total = {"design_id": row["design_id"]}
        for element, model in grade.models.items():
            informed = table[f"{element}_informed"].to_numpy(bool)
            total[f"grade_{element}_informed_m"] = float(lengths[informed].sum())
            for cutoff in model.cutoffs:
                chance = table[f"{element}_p_above_{cutoff:g}"].to_numpy(float)
                total[f"grade_{element}_m_above_{cutoff:g}"] = float(
                    lengths[informed] @ chance[informed]
                )
        totals.append(total)
        tables.append(table.assign(design_id=row["design_id"]))
        runs.append(
            grade_intervals(table, grade.models, probability=probability, direction=vector).assign(
                design_id=row["design_id"]
            )
        )
    return (
        pd.concat(tables, ignore_index=True),
        pd.DataFrame(totals),
        pd.concat(runs, ignore_index=True),
    )


def programme_grades(ctx: Context, grade, row: dict, search, *, index: int, stream: int = 51):
    """Predicted grades per bin along a programme hole over its plausible deviated paths, and the
    runs where each cutoff is exceeded with the declared probability. ``stream`` keeps the
    deviation draws of declared holes apart from those of programme holes."""

    from mining_pipeline.core.drilling.grade_model import grade_intervals, path_grades
    from mining_pipeline.core.drilling.trajectories import (
        DeviationModel,
        desurvey,
        deviation_draws,
    )

    edges, vector = _straight_bins(row, search.bin_m)
    centres = (edges[:-1] + edges[1:]) / 2.0
    # A generator of its own, so adding grades leaves every other draw of the run unchanged.
    rng = np.random.default_rng((ctx.seed, stream, index))
    draws = search.deviation_draws
    md, azimuth, dip = deviation_draws(
        row["azimuth_deg"],
        -row["dip_deg"],
        row["planned_depth_m"],
        DeviationModel(search.sd_azimuth_deg_per_100m, search.sd_dip_deg_per_100m),
        draws=draws,
        rng=rng,
    )
    collars = np.tile([row["easting"], row["northing"], row["rl_m"]], (draws, 1)).astype(float)
    collars[:, :2] += rng.normal(0.0, search.setout_sd_m, (draws, 2))
    table = path_grades(grade.models, desurvey(collars, md, azimuth, dip, centres), edges)
    runs = grade_intervals(
        table,
        grade.models,
        probability=float(ctx.spec["grade_model"].get("interval_probability", 0.5)),
        direction=vector,
    )
    hole = {"drill_hole_id": row["drill_hole_id"], "design_id": row["design_id"]}
    return table.assign(**hole), runs.assign(**hole)


#: What every declared hole must state (``designs.declared``).
DECLARED_HOLE_KEYS = ("hole_id", "easting", "northing", "azimuth_deg", "dip_deg", "length_m")


def declared_designs(
    ctx: Context,
    declared: list[dict[str, Any]],
    regions: dict[str, dict[str, Any]],
    model,
    grade,
    *,
    eligible: np.ndarray,
    boundary,
    rigs,
    search,
    out: Path,
) -> pd.DataFrame:
    """Holes proposed outside the search (``designs.declared``), forecast as programme holes are.

    Each declared hole names the target region it is aimed at (``region_id``) and is scored on
    it as a searched design would be (:func:`planning.declared_design`), then over its plausible
    deviated paths, its predicted log and, with a grade model, its predicted grades. A hole whose
    region the run did not make is recorded with that reason instead. Every declared hole has
    generators of its own, so declaring holes changes no other result of the run.
    """

    from mining_pipeline.core.drilling.planning import declared_design, deviation_intervals

    rows, logs, grade_bins, grade_runs = [], [], [], []
    ids = [str(item.get("hole_id")) for item in declared]
    if len(set(ids)) != len(ids):
        raise ValueError(f"designs.declared repeats a hole_id: {ids}")
    for index, item in enumerate(declared):
        missing = [key for key in (*DECLARED_HOLE_KEYS, "region_id") if key not in item]
        if missing:
            raise ValueError(f"designs.declared[{index}] lacks {missing}")
        # A positive dip would be scored as a hole rising from its collar, while the package
        # draws every hole going down.
        if not -90.0 <= float(item["dip_deg"]) < 0.0 or float(item["length_m"]) <= 0.0:
            raise ValueError(
                f"designs.declared[{index}] ({item['hole_id']}): dip_deg must lie in [-90, 0) "
                "(negative down) and length_m must be positive"
            )
        region = regions.get(str(item["region_id"]))
        if region is None:
            rows.append(
                {
                    "design_id": str(item["hole_id"]),
                    "region_id": str(item["region_id"]),
                    "status": "region not among this run's drill regions",
                    "basis": str(item.get("basis", "")),
                }
            )
            continue
        row, outcome = declared_design(
            model,
            region,
            item,
            eligible=eligible,
            terrain=ctx.terrain,
            boundary=boundary,
            rigs=rigs,
            search=search,
            rng=np.random.default_rng((ctx.seed, 61, index)),
        )
        row["drill_hole_id"] = row["design_id"]
        row.update(
            deviation_intervals(
                model, row, region, search, rng=np.random.default_rng((ctx.seed, 62, index))
            )
        )
        row["status"] = "evaluated"
        rows.append(row)
        if grade is not None and grade.models:
            bins, runs = programme_grades(ctx, grade, row, search, index=index, stream=63)
            grade_bins.append(bins)
            grade_runs.append(runs)
        classes, flags = outcome // 2, outcome % 2
        for b in range(outcome.shape[1]):
            entry = {
                "drill_hole_id": row["drill_hole_id"],
                "from_m": b * search.bin_m,
                "to_m": (b + 1) * search.bin_m,
                "target_fraction": float(model.weights @ flags[:, b]),
            }
            for c, name in enumerate([*model.class_names, "outside model"]):
                entry[f"class_{name}"] = float(model.weights @ (classes[:, b] == c))
            logs.append(entry)
    table = pd.DataFrame(rows)
    table.to_csv(out / "Declared_Designs.csv", index=False)
    pd.DataFrame(logs).to_csv(out / "Declared_Predicted_Logs.csv", index=False)
    if grade_bins:
        pd.concat(grade_bins, ignore_index=True).to_csv(
            out / "Declared_Predicted_Grades.csv", index=False
        )
        pd.concat(grade_runs, ignore_index=True).to_csv(
            out / "Declared_Predicted_Grade_Intervals.csv", index=False
        )
    return table


def design_programme(
    ctx: Context, holes: HoleEvidence, targets: dict[str, Any], *, label: str = ""
):
    """Complete trajectories searched per target region, ranked, and assembled into a programme.

    Every searched region's shape is recorded (``Target_Geometry.csv``): tabular regions carry
    a best-fit plane, from the realisations or declared by ``designs.geometry.plane``, and each
    design its crossing angle and true thickness. With a grade model, every design carries its
    predicted grades and each programme hole the intervals expected above each cutoff.
    """

    import geopandas as gpd

    from mining_pipeline.core.drilling.contracts import Rig, TrajectorySearch
    from mining_pipeline.core.drilling.planning import (
        REGION_GEOMETRY_COLUMNS,
        admit_regions,
        deviation_intervals,
        rank_designs,
        region_geometry,
        search_region,
        select_programme,
    )
    from mining_pipeline.core.interpretation.geophysical_members import (
        cell_centres,
        ground_of_cells,
    )

    out = ctx.stage(f"06_designs{label}")
    epsg = int(ctx.spec["epsg"])
    spec = ctx.spec["designs"]
    search = TrajectorySearch(**{k: v for k, v in spec["search"].items() if k != "basis"})
    equipment = json.loads(ctx.path(ctx.spec["equipment"]).read_text(encoding="utf-8"))
    rigs = [Rig(**item) for item in equipment["rigs"]]
    licence = gpd.read_file(ctx.path(ctx.spec["boundary"])).to_crs(epsg).geometry.union_all()
    boundary = licence.intersection(ctx.extent)
    planned_holes = [
        HolePosition(
            planned["hole_id"],
            planned["easting"],
            planned["northing"],
            0.0,
            0.0,
            0.0,
            planned["azimuth_deg"],
            planned["dip_deg"],
            planned["length_m"],
            None,
            planned["basis"],
        )
        for planned in spec.get("context_holes", [])
    ]
    every_hole = [record["position"] for record in holes.records] + planned_holes
    existing = [
        paths[0]
        for paths in position_draws(
            [(hole, np.arange(0.0, hole.length_m + 5.0, 5.0)) for hole in every_hole],
            terrain=ctx.terrain,
            draws=1,
            rng=ctx.rng,
        )
    ]
    existing_points = np.concatenate(existing) if existing else None
    model = targets["model"]
    all_designs, all_outcomes = [], {}
    assert ctx.ground is not None
    depth = ground_of_cells(model.grid, ctx.ground) - cell_centres(model.grid)[:, 2]
    minimum_depth = float(spec["minimum_target_depth_m"])
    eligible = depth >= minimum_depth
    drill_regions, coverage = admit_regions(
        targets["regions"],
        model,
        depth,
        minimum_depth_m=minimum_depth,
        minimum_cells=int(ctx.spec["targets"]["minimum_cells"]),
        budget=spec.get("search_budget_regions"),
    )
    trench_targets = coverage.region_id[coverage.status == "trench_target"].tolist()
    plane = spec.get("geometry", {}).get("plane")
    for region in drill_regions:
        if plane is not None and region["region_id"] in plane.get("regions", [region["region_id"]]):
            region["geometry"] = region_geometry(
                model, region["region_id"], region["cells"], declared=plane
            )
    for region in drill_regions:
        designs, outcomes = search_region(
            model,
            region,
            eligible=eligible,
            terrain=ctx.terrain,
            boundary=boundary,
            rigs=rigs,
            search=search,
            existing=existing_points,
            rng=ctx.rng,
        )
        searched = coverage.region_id == region["region_id"]
        coverage.loc[searched, "feasible_designs"] = len(designs)
        if len(designs):
            ranked = rank_designs(designs, search).head(int(spec["designs_per_region"]))
            all_designs.append(ranked)
            all_outcomes.update({k: outcomes[k] for k in ranked.design_id})
        else:
            coverage.loc[searched, "reason"] = (
                "no collar and path satisfies the boundary, slope, rig and separation limits"
            )
    coverage.to_csv(out / "Search_Coverage.csv", index=False)
    pd.DataFrame(
        [
            (
                region.get("geometry")
                or region_geometry(model, region["region_id"], region["cells"])
            ).as_record()
            for region in drill_regions
        ],
        columns=list(REGION_GEOMETRY_COLUMNS),
    ).to_csv(out / "Target_Geometry.csv", index=False)
    inventory = ctx.spec["geophysics"].get("body_inventory")
    if inventory:
        from mining_pipeline.core.interpretation.body_inventory import bodies_in_regions
        from mining_pipeline.products.body_inventory import read_inventory_cells

        bodies_in_regions(
            read_inventory_cells(ctx.path(inventory["path"])),
            {region["region_id"]: region["cells"] for region in targets["regions"]},
            model.grid,
            reach_m=float(inventory.get("reach_m", 0.0)),
        ).to_csv(out / "Target_Bodies.csv", index=False)
    if spec.get("declared"):
        declared_designs(
            ctx,
            spec["declared"],
            {region["region_id"]: region for region in drill_regions},
            model,
            targets.get("grade"),
            eligible=eligible,
            boundary=boundary,
            rigs=rigs,
            search=search,
            out=out,
        )
    if not all_designs:
        _json(out / "Designs_Summary.json", {"designs": 0, "notes": ctx.notes})
        return {"programme": pd.DataFrame(), "designs": pd.DataFrame(), "coverage": coverage}
    pooled = rank_designs(pd.concat(all_designs, ignore_index=True), search)
    grade = targets.get("grade")
    if grade is not None and grade.models:
        option_grades, totals, option_runs = design_grades(
            grade,
            pooled,
            search,
            probability=float(ctx.spec["grade_model"].get("interval_probability", 0.5)),
        )
        option_grades.to_csv(out / "Design_Option_Grades.csv", index=False)
        option_runs.to_csv(out / "Design_Option_Grade_Intervals.csv", index=False)
        pooled = pooled.merge(totals, on="design_id", how="left")
    pooled.to_csv(out / "Design_Options.csv", index=False)
    programme = select_programme(pooled, all_outcomes, model, search, rng=ctx.rng)
    searched_regions = {r["region_id"]: r for r in drill_regions}
    rows, logs, grade_bins, grade_runs = [], [], [], []
    for row in programme.to_dict("records"):
        row.update(
            deviation_intervals(model, row, searched_regions[row["region_id"]], search, rng=ctx.rng)
        )
        rows.append(row)
        if grade is not None and grade.models:
            bins, runs = programme_grades(ctx, grade, row, search, index=int(row["programme_rank"]))
            grade_bins.append(bins)
            grade_runs.append(runs)
        outcome = all_outcomes[row["design_id"]]
        classes = outcome // 2
        flags = outcome % 2
        for b in range(outcome.shape[1]):
            entry = {
                "drill_hole_id": row["drill_hole_id"],
                "from_m": b * search.bin_m,
                "to_m": (b + 1) * search.bin_m,
                "target_fraction": float(model.weights @ flags[:, b]),
            }
            for c, name in enumerate([*model.class_names, "outside model"]):
                entry[f"class_{name}"] = float(model.weights @ (classes[:, b] == c))
            logs.append(entry)
    programme = pd.DataFrame(rows)
    programme.to_csv(out / "Drill_Programme.csv", index=False)
    pd.DataFrame(logs).to_csv(out / "Predicted_Logs.csv", index=False)
    if grade_bins:
        pd.concat(grade_bins, ignore_index=True).to_csv(out / "Predicted_Grades.csv", index=False)
        pd.concat(grade_runs, ignore_index=True).to_csv(
            out / "Predicted_Grade_Intervals.csv", index=False
        )
    _json(
        out / "Designs_Summary.json",
        {
            "designs_evaluated": int(len(pooled)),
            "programme_holes": int(len(programme)),
            "regions_searched": int((coverage.status == "searched").sum()),
            "regions_beyond_budget": int((coverage.status == "beyond_budget").sum()),
            "trench_targets": trench_targets,
            "minimum_target_depth_m": minimum_depth,
            "search": spec["search"],
            "basis": "Hit fraction and interval quantiles are over the weighted plausible realisations and the declared drilling deviation; information gain is the mutual information between the logged outcome and the competing interpretations. None is a probability of discovery.",
            "notes": ctx.notes,
        },
    )
    return {
        "programme": programme,
        "designs": pooled,
        "outcomes": all_outcomes,
        "coverage": coverage,
    }


# --------------------------------------------------------------------------- stage 7: hold-out


def _path_cells(ctx: Context, position: HolePosition, depths, draws: int, rng):
    from mining_pipeline.core.interpretation.target_model import grid_cell_index

    assert ctx.grid is not None
    (paths,) = position_draws([(position, depths)], terrain=ctx.terrain, draws=draws, rng=rng)
    return grid_cell_index(ctx.grid, paths.reshape(-1, 3)).reshape(draws, len(depths))


def _fold_rng(ctx: Context, purpose: int, index: int) -> np.random.Generator:
    # Every fold has a generator of its own, so folds give the same answer in any order and
    # whether they run one after another or side by side.
    return np.random.default_rng((ctx.seed, purpose, index))


def blind_tests(ctx, holes: HoleEvidence, shared: SharedEvidence) -> dict[str, Any]:
    """Every declared blind hole predicted, frozen and scored, and the skill of them pooled.

    Each hole is predicted from everything except itself, unless ``holdout.blind_together``:
    then all of them are predicted from one model built without any of them, as if none had
    been drilled, which asks whether a campaign's results could have been foreseen from what
    was known before it. The pooled skill ranks every measured bin of every blind hole by its
    forecast target fraction (``validation.holdout_metrics``).
    """

    from mining_pipeline.core.drilling.validation import holdout_metrics

    spec = ctx.spec["holdout"]
    names = [str(hole) for hole in spec.get("blind_holes", ())]
    together = bool(spec.get("blind_together", False))
    out = ctx.stage("07_holdout")
    scored = []
    if together and names:
        model = _blind_model(
            ctx, holes, shared, exclude=tuple(names), rng=_fold_rng(ctx, 21, 0), label="_blind"
        )
        for index, hole in enumerate(names):
            scored.append(
                _score_blind_hole(ctx, holes, model, hole, rng=_fold_rng(ctx, 22, index), out=out)
            )
    else:
        for index, hole in enumerate(names):
            # One generator builds the hole's model and then draws its paths, as it always has.
            rng = _fold_rng(ctx, 21, index)
            model = _blind_model(
                ctx, holes, shared, exclude=(hole,), rng=rng, label=f"_blind_{hole}"
            )
            scored.append(_score_blind_hole(ctx, holes, model, hole, rng=rng, out=out))
    bins = pd.concat([table for _, table in scored], ignore_index=True) if scored else None
    summary: dict[str, Any] = {
        "blind_holes": names,
        "together": together,
        "measured_bins": 0,
        "roc_auc": None,
        "basis": (
            "Every blind hole predicted from one model built without any of them"
            if together
            else "Each blind hole predicted from a model built without it"
        )
        + "; measured bins of all of them pooled, the interval a bootstrap over holes.",
    }
    if bins is not None:
        bins.to_csv(out / "Blind_Test_Bins.csv", index=False)
        measured = bins[np.isfinite(bins.observed_target)]
        summary["measured_bins"] = int(len(measured))
        if len(measured):
            metrics = holdout_metrics(
                measured.target_fraction,
                measured.observed_target == 1,
                measured.hole_id,
                draws=int(spec.get("bootstrap_draws", 2000)),
                seed=ctx.seed,
            )
            summary.update(metrics)
            summary["roc_auc"] = metrics["roc_auc_pooled"]
    _json(out / "Blind_Test_Summary.json", summary)
    return {"holes": [scores for scores, _ in scored], "summary": summary}


def _blind_model(ctx, holes: HoleEvidence, shared: SharedEvidence, *, exclude, rng, label: str):
    """The target model built from everything except the holes in ``exclude``.

    Their logs leave the geology weights, their analyses leave the downhole evidence, the grade
    model and the reliability fits, and their logged structure leaves the structural source.
    """

    from mining_pipeline.core.geology.scenario_weighting import posterior_weights

    geology = shared.geology
    weights = None
    columns = [geology["holes"].index(hole) for hole in exclude if hole in geology.get("holes", ())]
    if (
        geology.get("weighting_applied", True)
        and geology.get("log_likelihood") is not None
        and columns
    ):
        weights, _, _ = posterior_weights(
            geology["log_likelihood"],
            exclude=columns,
            minimum_ess_fraction=float(ctx.spec["geology"]["likelihood"]["minimum_ess_fraction"]),
        )
    return target_model(
        ctx,
        holes,
        shared,
        rng=rng,
        exclude_holes=tuple(exclude),
        label=label,
        realisations=int(ctx.spec["holdout"]["realisations"]),
        geology_weights=weights,
    )


def _score_blind_hole(ctx, holes: HoleEvidence, blind, hole_id: str, *, rng, out: Path):
    """Freeze a blind model's forecast along a hole, then score it against the hole's record.

    The forecast along the hole's recorded collar and nominal path - class and target in each
    bin - is written before the comparison is made, so the comparison cannot shape it. Returns
    the scores and the hole's bins with their forecast and observed target.
    """

    from mining_pipeline.core.drilling.validation import (
        binned_outcomes,
        brier_score,
        interval_iou,
        log_score,
    )
    from mining_pipeline.core.interpretation.evidence_sources import downhole_favour, outcome_known

    spec = ctx.spec["holdout"]
    record = next(r for r in holes.records if r["position"].hole_id == hole_id)
    position = record["position"]
    model = blind["model"]
    step = float(spec["bin_m"])
    edges = np.arange(0.0, position.length_m + step, step)
    centres = (edges[:-1] + edges[1:]) / 2
    cells = _path_cells(ctx, position, centres, int(spec["position_draws"]), rng)
    rules = holes.rules
    forecast_rows = []
    for b in range(len(centres)):
        column = cells[:, b]
        inside = column >= 0
        safe = np.where(inside, column, 0)
        target = model.target[:, safe].mean(axis=1) * inside.mean()
        classes = model.classes[:, safe][model.geology_index]
        entry = {
            "hole_id": hole_id,
            "from_m": edges[b],
            "to_m": edges[b + 1],
            "target_fraction": float(model.weights @ target),
        }
        for c, rule in enumerate(rules):
            entry[f"class_{rule.name}"] = float(model.weights @ (classes == c).mean(axis=1))
        forecast_rows.append(entry)
    forecast = pd.DataFrame(forecast_rows)
    grade = blind.get("grade")
    if grade is not None and grade.models:
        from mining_pipeline.core.drilling.grade_model import path_grades
        from mining_pipeline.core.drilling.positions import nominal_positions

        path = nominal_positions(position, centres, terrain=ctx.terrain)
        grades = path_grades(grade.models, path[None], edges)
        forecast = pd.concat([forecast, grades.drop(columns=["from_m", "to_m"])], axis=1)
    forecast.to_csv(out / f"Model_Prognosis_{hole_id}.csv", index=False)

    # Only now the hole's own record: logged class and screened target per bin.
    logged = holes.classes
    logged = logged[(logged.hole_id == hole_id) & (logged.class_index >= 0)]
    observed_class = np.full(len(centres), -1)
    for start, end, index_ in logged[["from_m", "to_m", "class_index"]].to_numpy(float):
        observed_class[(centres >= start) & (centres < end)] = int(index_)
    composites_table = holes.composites
    analyses = downhole_favour(
        composites_table[composites_table.hole_id == hole_id],
        ctx.spec["targets"]["sources"]["downhole"]["elements"],
    )
    observed_target, analysed = binned_outcomes(
        analyses[["from_m", "to_m"]].to_numpy(float) if len(analyses) else np.zeros((0, 2)),
        outcome_known(analyses, 0.5),
        centres,
        step=step,
    )
    class_columns = [f"class_{rule.name}" for rule in rules]
    known = observed_class >= 0
    probabilities = forecast[class_columns].to_numpy(float)
    probabilities = probabilities / np.maximum(probabilities.sum(axis=1, keepdims=True), 1e-12)
    prior = np.full(len(rules), 1.0 / len(rules))
    scores: dict[str, Any] = {"hole_id": hole_id, "bins": int(len(centres))}
    if known.any():
        scores["class_brier"] = brier_score(probabilities[known], observed_class[known])
        scores["class_brier_uniform"] = brier_score(
            np.tile(prior, (int(known.sum()), 1)), observed_class[known]
        )
        scores["class_log_score"] = log_score(probabilities[known], observed_class[known])
    measured = np.isfinite(observed_target)
    scores["measured_bins"] = int(measured.sum())
    scores["open_bins"] = int((analysed & ~measured).sum())
    if measured.any():
        predicted = forecast.target_fraction.to_numpy(float)
        truth = observed_target[measured]
        scores["target_brier"] = float(np.mean((predicted[measured] - truth) ** 2))
        scores["target_brier_climatology"] = float(np.mean((truth.mean() - truth) ** 2))

        def spans(flags):
            runs, start = [], None
            for b, flag in enumerate(flags):
                if flag and start is None:
                    start = b
                if not flag and start is not None:
                    runs.append((edges[start], edges[b]))
                    start = None
            if start is not None:
                runs.append((edges[start], edges[len(flags)]))
            return runs

        scores["target_interval_iou"] = interval_iou(
            spans((predicted >= 0.5) & measured), spans(observed_target == 1)
        )
        scores["observed_target_bins"] = int(np.nansum(observed_target))
    scores["reliability_fits"] = [fit.as_record() for fit in blind["fits"]]
    _json(out / f"Blind_Test_{hole_id}.json", scores)
    bins = forecast[["hole_id", "from_m", "to_m", "target_fraction"]].assign(
        observed_target=observed_target
    )
    return scores, bins


def holdout_predictions(ctx, holes: HoleEvidence, shared: SharedEvidence) -> pd.DataFrame:
    """Each historical hole's withheld intervals, scored by a model built without that hole.

    For every withheld interval the mean combined belief at its cells is the score and whether
    its favour reaches the outcome level is the label. Every fold refits the declared
    reliabilities from the holes it keeps. Folds run in ``holdout.workers`` threads; the
    stored layers of fixed sources are shared and each fold has its own generator, so the
    result does not depend on the number of workers.
    """

    from concurrent.futures import ThreadPoolExecutor

    spec = ctx.spec["holdout"]
    intervals = shared.intervals
    historical = sorted(intervals.hole_id.unique()) if len(intervals) else []
    positions = holes.positions()

    def fold(index_hole):
        index, hole_id = index_hole
        withheld = intervals[intervals.hole_id == hole_id]
        rng = _fold_rng(ctx, 31, index)
        model = target_model(
            ctx,
            holes,
            shared,
            rng=rng,
            exclude_holes=(hole_id,),
            label=f"_fold_{hole_id}",
            realisations=int(spec["fold_realisations"]),
            write=False,
        )
        depths = ((withheld.from_m + withheld.to_m) / 2).to_numpy(float)
        cells = _path_cells(ctx, positions[hole_id], depths, int(spec["position_draws"]), rng)
        belief = model["model"].belief_mean
        scores = [
            float(np.mean(np.where(cells[:, i] >= 0, belief[np.maximum(cells[:, i], 0)], np.nan)))
            for i in range(len(withheld))
        ]
        fits = {fit.source: fit.fitted for fit in model["fits"]}
        return pd.DataFrame(
            {
                "hole_id": hole_id,
                "from_m": withheld.from_m.to_numpy(float),
                "to_m": withheld.to_m.to_numpy(float),
                "favour": withheld.favour.to_numpy(float),
                "mineralised": withheld.mineralised.to_numpy(bool),
                "belief_without_hole": scores,
                **{f"reliability_{name}": value for name, value in fits.items()},
            }
        )

    workers = max(1, int(spec.get("workers", 1)))
    jobs = list(enumerate(historical))
    if workers == 1:
        tables = [fold(job) for job in jobs]
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            tables = list(pool.map(fold, jobs))
    return pd.concat(tables, ignore_index=True) if tables else pd.DataFrame()


def historical_holdout(ctx, holes: HoleEvidence, shared: SharedEvidence, *, out: Path):
    """Score the held-out predictions: pooled and within-hole ROC-AUC with hole bootstraps."""

    from mining_pipeline.core.drilling.validation import holdout_metrics

    table = holdout_predictions(ctx, holes, shared)
    table.to_csv(out / "Historical_Holdout.csv", index=False)
    spec = ctx.spec["holdout"]
    summary = {
        "composites": int(len(table)),
        "mineralised": int(table.mineralised.sum()) if len(table) else 0,
        "roc_auc": None,
        "basis": "Pooled over held-out historical holes; within-hole composites are correlated, so the interval is a bootstrap over holes. Reliabilities fitted to drilled outcomes are refitted in every fold from the holes it keeps.",
    }
    if len(table):
        metrics = holdout_metrics(
            table.belief_without_hole,
            table.mineralised,
            table.hole_id,
            draws=int(spec.get("bootstrap_draws", 2000)),
            seed=ctx.seed,
        )
        summary.update(metrics)
        summary["roc_auc"] = metrics["roc_auc_pooled"]
        summary["fold_reliabilities"] = fold_reliabilities(table, ctx.spec["targets"]["sources"])
    _json(out / "Historical_Holdout_Summary.json", summary)
    return {"summary": summary, "table": table}


def fold_reliabilities(table: pd.DataFrame, sources_spec: dict[str, Any]) -> list[dict[str, Any]]:
    """Per fitted source, the range of reliabilities the hold-out folds fitted from the holes
    each kept, beside the declared one: a source the drilling does not bear out stays low in
    every fold."""

    records = []
    for column in table.columns:
        if not column.startswith("reliability_"):
            continue
        name = column.removeprefix("reliability_")
        per_fold = table.groupby("hole_id")[column].first()
        records.append(
            {
                "source": name,
                "declared_reliability": float(sources_spec[name]["reliability"]),
                "folds": int(len(per_fold)),
                "fitted_min": float(per_fold.min()),
                "fitted_median": float(per_fold.median()),
                "fitted_max": float(per_fold.max()),
            }
        )
    return records


# --------------------------------------------------------------------------- stage 8: sensitivity


def _with_overrides(spec: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    import copy

    out = copy.deepcopy(spec)
    for dotted, value in overrides.items():
        node = out
        *parents, leaf = dotted.split(".")
        for key in parents:
            node = node[key]
        if leaf not in node:
            raise KeyError(f"sensitivity override names an undeclared setting: {dotted}")
        node[leaf] = value
    return out


#: Specification blocks built once per run and shared by every sensitivity variant. A variant
#: that overrode one would silently run on the base run's version, so it is refused.
_SHARED_BLOCKS = ("terrain", "epsg", "grid", "holes", "geology")
#: Blocks a variant rebuilds for itself when it overrides them.
_REBUILT_BLOCKS = ("geophysics", "surface")
#: The satellite source's block: a variant that overrides it reads its own columns.
_SATELLITE_BLOCK = "targets.sources.satellite"


def variant_rebuilds(overrides: dict[str, Any]) -> set[str]:
    """The run-wide stages a variant must rebuild (``geophysics``, ``surface``, ``satellite``)
    for its overrides.

    Targets, designs, the grade model, structure and the hold-out are rebuilt by every variant
    anyway. Overriding a block every variant shares (the grid, holes or geology) is an error.
    """

    blocks = {dotted.split(".", 1)[0] for dotted in overrides}
    shared = sorted(blocks.intersection(_SHARED_BLOCKS))
    if shared:
        raise ValueError(
            f"sensitivity variants cannot override {shared}: they are built once and shared"
        )
    rebuilt = blocks.intersection(_REBUILT_BLOCKS)
    # Replacing an enclosing block (``targets`` or ``targets.sources``) can replace the satellite
    # block too, so it counts as a change to it.
    if any(
        dotted == _SATELLITE_BLOCK
        or dotted.startswith(f"{_SATELLITE_BLOCK}.")
        or _SATELLITE_BLOCK.startswith(f"{dotted}.")
        for dotted in overrides
    ):
        rebuilt.add("satellite")
    return rebuilt


def variant_context(ctx: Context, variant: dict[str, Any], *, index: int, root: Path) -> Context:
    """The run's context under one sensitivity variant's overrides.

    The variant keeps everything the run built (terrain, grid, ground, analysis extent, active
    cells), so only the overridden choice differs; collars stay confined to the same extent. It
    has its own output folder, generator and notes.
    """

    return replace(
        ctx,
        spec=_with_overrides(ctx.spec, variant["overrides"]),
        output=root / variant["name"],
        rng=_fold_rng(ctx, 41, index),
        notes=[],
    )


def sensitivity_runs(
    ctx, holes: HoleEvidence, base: dict[str, Any], geophysics, surface, satellite=None
):
    """Declared variants of the evidence settings, each recalculated and compared with the base.

    Every variant in ``sensitivity.variants`` overrides named settings, rebuilds the target
    model and its designs, and repeats the historical hold-out on the same withheld intervals.
    The summary pairs each variant's hold-out with the base run's on those intervals and says
    which target volumes the programme drills, so a ranking that depends on one declared
    choice shows itself.
    """

    from mining_pipeline.core.drilling.validation import paired_holdout_comparison

    variants = ctx.spec.get("sensitivity", {}).get("variants", [])
    if not variants:
        return []
    # Refuse a variant that cannot take effect before any variant runs.
    rebuilds = [variant_rebuilds(variant["overrides"]) for variant in variants]
    root = ctx.stage("08_sensitivity")
    rows = []
    base_table = base["holdout"]["table"]
    for index, (variant, rebuild) in enumerate(zip(variants, rebuilds, strict=True)):
        name = variant["name"]
        variant_ctx = variant_context(ctx, variant, index=index, root=root)
        variant_ctx.output.mkdir(parents=True, exist_ok=True)
        own_geophysics = geophysical_members(variant_ctx) if "geophysics" in rebuild else geophysics
        own_surface = surface_geochemistry(variant_ctx) if "surface" in rebuild else surface
        own_satellite = satellite_evidence(variant_ctx) if "satellite" in rebuild else satellite
        shared = shared_evidence(
            variant_ctx, holes, base["geology"], own_geophysics, own_surface, own_satellite
        )
        targets = target_model(variant_ctx, holes, shared, rng=variant_ctx.rng)
        designs = design_programme(variant_ctx, holes, targets)
        holdout = historical_holdout(
            variant_ctx, holes, shared, out=variant_ctx.stage("07_holdout")
        )
        paired = {}
        table = holdout["table"]
        if len(table) and len(base_table):
            keys = ["hole_id", "from_m", "to_m"]
            joined = base_table.merge(table, on=keys, suffixes=("_base", "_variant"))
            paired = paired_holdout_comparison(
                joined.belief_without_hole_base,
                joined.belief_without_hole_variant,
                joined.mineralised_base,
                joined.hole_id,
                draws=int(ctx.spec["holdout"].get("bootstrap_draws", 2000)),
                seed=ctx.seed,
            )
        programme = designs["programme"]
        rows.append(
            {
                "variant": name,
                "overrides": json.dumps(variant["overrides"], ensure_ascii=False),
                "basis": variant.get("basis", ""),
                "regions": int(targets["summary"]["regions"]),
                "programme_regions": " ".join(programme.region_id) if len(programme) else "",
                "ip_members_judged_by": "; ".join(
                    sorted(
                        {by for line in own_geophysics["ip"]["lines"] for by in line["judged_by"]}
                    )
                ),
                "roc_auc_pooled": holdout["summary"].get("roc_auc_pooled"),
                "roc_auc_within_hole": holdout["summary"].get("roc_auc_within_hole"),
                "gain_over_base": paired.get("gain"),
                "gain_interval": paired.get("gain_interval"),
                "share_of_draws_with_gain": paired.get("share_of_draws_with_gain"),
            }
        )
    summary = pd.DataFrame(rows)
    summary.to_csv(root / "Sensitivity_Summary.csv", index=False)
    return rows


# --------------------------------------------------------------------------- inputs and run


def hole_source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """The files the specification reads to place and log its holes and to draw its trenches.

    A magnetic campaign that draws the holes binds exactly these, and leaves them out of the
    interpretation it collects from its source folders.
    """

    def resolve(value) -> Path:
        return beside(value, base)

    historical = spec["holes"]["historical"]
    found = [resolve(historical["register_workbook"])]
    found.extend(resolve(item["path"]) for item in historical["map_positions"])
    controls = historical["field_controls"]
    found.extend(
        resolve(item["path"]) for item in ([controls] if isinstance(controls, dict) else controls)
    )
    for recent in spec["holes"].get("recent", []):
        found.append(resolve(recent["collar_workbook"]))
        if recent.get("geology_log"):
            found.append(resolve(recent["geology_log"]["path"]))
        found.extend(resolve(source.path) for source in core_pxrf_sources(recent))
    structure = spec.get("structure")
    if structure:
        found.append(resolve(structure["trench_centrelines"]["path"]))
        if structure.get("trench_panels"):
            from mining_pipeline.core.drilling.trench_panels import panel_source_files

            found.extend(panel_source_files(structure["trench_panels"], resolve))
    return list(dict.fromkeys(path.resolve() for path in found))


def satellite_source_paths(spec: dict[str, Any], resolve) -> list[Path]:
    """The mineral-systems record and rasters the satellite source reads, in the run and in
    every sensitivity variant that overrides it."""

    from mining_pipeline.core.remote_sensing.assemblage_support import SatelliteSource

    declared = [spec.get("targets", {}).get("sources", {}).get("satellite")]
    for variant in spec.get("sensitivity", {}).get("variants", []):
        if "satellite" in variant_rebuilds(variant["overrides"]):
            changed = _with_overrides(spec, variant["overrides"])
            declared.append(changed.get("targets", {}).get("sources", {}).get("satellite"))
    found: list[Path] = []
    for item in declared:
        if item is not None:
            block = SatelliteSource.model_validate(item)
            found.extend(block.files(resolve(block.folder)))
    return found


def extent_source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """The files the specification's analysis extent is drawn from: the boundary it is clipped
    to and every footprint (``analysis_extent.declared_extent``)."""

    import glob

    from mining_pipeline.core.interpretation.analysis_extent import declared_footprint

    def resolve(value) -> Path:
        return beside(value, base)

    found = [resolve(spec["boundary"])] if "boundary" in spec else []
    extent = spec["grid"]["extent"]
    if isinstance(extent, dict):
        for item in (declared_footprint(item, spec) for item in extent["footprints"]):
            if "vector" in item:
                found.append(resolve(item["vector"]))
            for key in ("ip_sections", "magnetic_models"):
                for pattern in item.get(key, []):
                    found.extend(Path(path) for path in sorted(glob.glob(str(resolve(pattern)))))
    else:
        found.append(resolve(extent))
    return found


def source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """Every file the specification reads, so a sealed run binds and hashes its real inputs."""

    import glob

    def resolve(value) -> Path:
        return beside(value, base)

    found: list[Path] = [
        resolve(spec[key]) for key in ("terrain", "boundary", "equipment") if key in spec
    ]
    found.extend(extent_source_paths(spec, base))
    found.extend(hole_source_paths(spec, base))
    from mining_pipeline.core.geology.drill_ensemble import map_sources

    found.extend(
        resolve(source["path"]) for source in map_sources(spec["geology"]["map"], required={"path"})
    )
    surface = spec.get("surface")
    if surface:
        from mining_pipeline.core.geochemistry.surface_indicators import surface_source_paths

        found.extend(surface_source_paths(surface, resolve))
    geophysics = spec.get("geophysics", {})
    for pattern in geophysics.get("ip", {}).get("section_models", []):
        for path in sorted(glob.glob(str(resolve(pattern)))):
            found.append(Path(path))
            found.extend(
                Path(path.replace("_Model_v01.parquet", suffix))
                for suffix in ("_Metadata_v01.json", "_Data_v01.parquet")
            )
    magnetics = geophysics.get("magnetics", {})
    for item in magnetics.get("models", []):
        for path in sorted(glob.glob(str(resolve(item["pattern"])))):
            found.append(Path(path))
            if magnetics.get("body_test"):
                from mining_pipeline.core.magnetics.body_response import block_files

                found.extend(block_files(path, item["kind"]))
    inventory = geophysics.get("body_inventory")
    if inventory:
        from mining_pipeline.products.body_inventory import CELLS, MANIFEST

        folder = resolve(inventory["path"])
        folder = folder if folder.is_dir() else folder.parent
        found.extend((folder / CELLS, folder / MANIFEST))
    structure = spec.get("structure")
    if structure:
        found.extend(sorted(resolve(structure["trench_tables"]).glob("*/csv/*.csv")))
    found.extend(satellite_source_paths(spec, resolve))
    unique = list(dict.fromkeys(path.resolve() for path in found))
    missing = [str(path) for path in unique if not path.exists()]
    if missing:
        raise FileNotFoundError(f"drill calculation inputs are missing: {missing}")
    return unique


def execute(spec_path: Path, output: Path, *, stages=None, reuse=()):
    spec_path, output = Path(spec_path).resolve(), Path(output).resolve()
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    output.mkdir(parents=True, exist_ok=True)
    ctx = Context(
        spec=spec,
        spec_dir=spec_path.parent,
        output=output,
        rng=np.random.default_rng(int(spec.get("seed", 20261012))),
    )
    build_grid(ctx)
    wanted = set(stages or ("holes", "geology", "surface", "targets", "designs", "holdout"))
    holes = prepare_holes(ctx)
    result: dict[str, Any] = {"holes": holes.summary}
    satellite = None
    if wanted & {"surface", "targets", "designs", "holdout"}:
        satellite = satellite_evidence(ctx)
        if satellite is not None:
            result["satellite"] = satellite["summary"]
    geology = None
    if "geology" in wanted:
        geology = geology_ensemble(ctx, holes, reuse="geology" in reuse)
        result["geology"] = geology["summary"]
    surface = None
    if wanted & {"surface", "targets", "designs", "holdout"}:
        surface = surface_geochemistry(ctx)
        result["surface"] = surface["summary"]
    if wanted & {"targets", "designs", "holdout"}:
        if geology is None:
            geology = load_geology(ctx)
        geophysics = geophysical_members(ctx)
        result["geophysics"] = {
            "ip_lines": geophysics["ip"]["lines"],
            "ip_members": len(geophysics["ip"]["members"]),
            "magnetic_scopes": geophysics["magnetics"]["scopes"],
        }
        assert surface is not None
        shared = shared_evidence(ctx, holes, geology, geophysics, surface, satellite)
        targets = target_model(ctx, holes, shared, rng=ctx.rng)
        result["targets"] = targets["summary"]
        if "designs" in wanted:
            designs = design_programme(ctx, holes, targets)
            result["designs"] = (
                designs["programme"].to_dict("records") if len(designs["programme"]) else []
            )
        if "holdout" in wanted:
            blind = blind_tests(ctx, holes, shared)
            historical = historical_holdout(ctx, holes, shared, out=ctx.stage("07_holdout"))
            result["holdout"] = {
                "blind": blind["holes"],
                "blind_summary": blind["summary"],
                "historical": historical["summary"],
            }
            if "sensitivity" in wanted:
                result["sensitivity"] = sensitivity_runs(
                    ctx,
                    holes,
                    {"geology": geology, "holdout": historical},
                    geophysics,
                    surface,
                    satellite,
                )
    _json(
        output / "Targeting_Run.json",
        {
            "stages": sorted(wanted),
            "hypothesis": spec.get("hypothesis"),
            "limits": spec.get("limits", []),
            "notes": ctx.notes,
            "targets": result.get("targets", {}).get("regions"),
            "holdout": result.get("holdout", {}).get("historical"),
            "blind": result.get("holdout", {}).get("blind_summary"),
            "sensitivity": result.get("sensitivity"),
        },
    )
    return result
