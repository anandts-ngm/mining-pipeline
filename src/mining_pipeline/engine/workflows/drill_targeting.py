"""Calculate ranked drill-hole designs from every independent line of evidence.

The stages run in this order, except that the hold-out runs before the designs, which read
from it how often target ground proves mineralised; each writes its tables before the next
starts:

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

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.core.drilling.grade_model import interval_probability
from mining_pipeline.core.drilling.hole_evidence import HoleEvidence, core_pxrf_sources
from mining_pipeline.core.drilling.information import interpretation_entropy
from mining_pipeline.core.drilling.positions import (
    HolePosition,
    position_draws,
    require_terrain_margin,
)
from mining_pipeline.core.interpretation.evidence_sources import GEOPHYSICAL_SOURCES
from mining_pipeline.core.interpretation.volume_stack import VoxelGrid
from mining_pipeline.engine.workflows.drill_context import (
    Context,
    _with_overrides,
    declared_sites,
    holdout_isolation,
    search_ground,
)
from mining_pipeline.engine.workflows.drill_deposit_link import (
    _realisation_types,
    deposit_link_source_paths,
    deposit_type_link,
)
from mining_pipeline.engine.workflows.drill_records import (
    design_grades,
    programme_records,
    write_programme,
)
from mining_pipeline.strict_json import write_json

__all__ = ["hole_source_paths", "source_paths"]


def build_grid(ctx: Context) -> None:
    """The common voxel grid: the analysis box, from below the lowest ground to above the highest."""

    import geopandas as gpd
    import shapely

    from mining_pipeline.core.drilling.collar_sites import extent_terrain
    from mining_pipeline.core.interpretation.analysis_extent import declared_extent, grid_box

    spec = ctx.spec
    epsg = int(spec["epsg"])
    ctx.terrain = extent_terrain(spec, ctx.path)
    grid_spec = spec["grid"]
    declared = grid_spec["extent"]
    area, records, boundary = declared_extent(spec, resolve=ctx.path)
    if records is not None:
        window = declared.get("window")
        out = ctx.stage("00_extent")
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"name": ["analysis extent"]}, geometry=[area], crs=f"EPSG:{epsg}"
        ).to_file(out / "Analysis_Extent.gpkg", layer="analysis_extent", driver="GPKG")
        write_json(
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


def check_drilled_evidence(spec: dict[str, Any]) -> None:
    """Refuse a specification whose ``holes`` block and drilled evidence disagree.

    A drilled area declares ``targets.sources.downhole``: without it the drilled intervals
    would calibrate and test nothing, and the run would not say so. An area never drilled
    declares no ``holes`` block, and then nothing that reads drilled intervals either: no
    downhole source, no ``grade_model`` and no ``holdout.blind_holes``.
    """

    drilled = spec.get("holes") is not None
    reads_holes = [
        name
        for name, declared in (
            ("targets.sources.downhole", "downhole" in spec.get("targets", {}).get("sources", {})),
            ("grade_model", "grade_model" in spec),
            ("holdout.blind_holes", bool(spec.get("holdout", {}).get("blind_holes"))),
        )
        if declared
    ]
    if drilled and "targets.sources.downhole" not in reads_holes:
        raise ValueError(
            "the specification declares holes but no targets.sources.downhole, so its drilled "
            "intervals would calibrate and test nothing"
        )
    if not drilled and reads_holes:
        raise ValueError(
            f"the specification declares no holes but {', '.join(reads_holes)}, which read "
            "drilled intervals"
        )


def check_geophysical_evidence(spec: dict[str, Any]) -> None:
    """Refuse a specification that reads neither IP nor magnetics.

    The owner's decision of 1 December 2026: no drill hole is calculated where there are no
    magnetics or IP, so an area with surface evidence alone (Buduunkhad's BT-2 and BT-5, soil
    only) waits for its geophysics. A source counts where its block under ``targets.sources`` is
    declared and not null; a null block (``"magnetics": null``) is a survey the area lacks.
    """

    sources = spec.get("targets", {}).get("sources", {}) or {}
    if not any(sources.get(name) for name in GEOPHYSICAL_SOURCES):
        raise ValueError(
            "the specification reads neither IP nor magnetics (targets.sources.ip, "
            "targets.sources.magnetics), and no drill hole is calculated without either (the "
            "owner's decision of 1 December 2026): the area waits for its geophysics"
        )


def prepare_holes(ctx: Context) -> HoleEvidence:
    """Collar alignment, classified logs and composited analyses for every relevant hole.

    An area never drilled declares no ``holes`` block (:func:`check_drilled_evidence`): its
    tables are written empty, and the run's notes say that every source's reliability stands
    as declared.
    """

    from mining_pipeline.core.drilling.hole_evidence import class_rules, read_hole_evidence

    check_drilled_evidence(ctx.spec)
    out = ctx.stage("01_holes")
    holes = read_hole_evidence(
        ctx.spec.get("holes"),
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
    write_json(out / "Holes_Summary.json", {**holes.summary, "notes": ctx.notes})
    require_terrain_margin(holes.positions().values(), ctx.terrain)
    return holes


# --------------------------------------------------------------------------- stage 2: geology


def geology_ensemble(
    ctx: Context,
    holes: HoleEvidence,
    *,
    reuse: bool = False,
    reused_from: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Jointly sampled geological models, their loggable classes and their weights by the drill
    logs and, where the specification declares ``geology.magnetic_likelihood``, by the magnetic
    readings.

    With ``reuse`` the geological models already in the stage folder, copied there from the
    sealed run ``reused_from`` names, stand in for the build where they are the ones this run
    would build (``drill_ensemble.saved_model``); otherwise the run is refused with what
    differs. The summary and the notes say which run's models were reused.
    """

    from functools import partial

    from mining_pipeline.core.geology.drill_ensemble import ModelNotReusable
    from mining_pipeline.core.geology.drill_ensemble import geology_ensemble as ensemble
    from mining_pipeline.core.geology.magnetic_likelihood import magnetic_likelihood

    assert ctx.grid is not None
    out = ctx.stage("02_geology")
    block = ctx.spec["geology"].get("magnetic_likelihood")
    source = " saved" if reused_from is None else f" of run {reused_from['run_id']}"
    try:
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
            magnetic=None
            if block is None
            else partial(magnetic_likelihood, block, resolve=ctx.path),
            terrain_source=ctx.path(ctx.spec["terrain"]),
        )
    except ModelNotReusable as exc:
        raise ValueError(
            f"the geological models{source} cannot be reused: {exc}. Without previous the "
            "geology stage builds them again."
        ) from exc
    record = geology["summary"]["geological_model"]
    if reuse:
        record["reused_from"] = reused_from
        ctx.notes.append(
            f"Geology: the geological models{source} were reused, since they record exactly the "
            "inputs, code and software this run would build them from (requested inputs "
            f"{record['requested_inputs_fingerprint'][:12]}); the drill-log and magnetic "
            "weights, the classes on the grid and the tables were computed in this run."
        )
    write_json(out / "Geology_Summary.json", geology["summary"])
    return geology


# --------------------------------------------------------------------------- stage 3: geophysics


def geophysical_members(ctx: Context) -> dict[str, Any]:
    """Every accepted geophysical member on the grid, how the inversions' posteriors were read
    (``posterior``, ``posterior_weight.posterior_summary``, with the specification's
    ``geophysics.posterior`` and ``geophysics.posterior_unknown``), whether the members are held to
    their physical floors (``physical_floor``, the specification's ``geophysics.physical_floor``),
    how their quiet ground counts against a target (``negative_support``, the specification's
    ``geophysics.negative_support``, ``target_sources.NEGATIVE_SUPPORT``) and how many grid
    cells each member reads in each state of its floor (``cell_states``,
    ``target_sources.member_cell_states``)."""

    from mining_pipeline.core.interpretation.detection_capability import drill_capability
    from mining_pipeline.core.interpretation.geophysical_members import physical_floor_reading
    from mining_pipeline.core.interpretation.ip_members import ip_members
    from mining_pipeline.core.interpretation.magnetic_members import magnetic_members
    from mining_pipeline.core.interpretation.posterior_weight import (
        posterior_note,
        posterior_reading,
        posterior_summary,
        posterior_unknown_reading,
    )
    from mining_pipeline.core.interpretation.target_sources import (
        member_cell_states,
        negative_support_reading,
    )

    assert ctx.grid is not None and ctx.ground is not None
    spec = ctx.spec["geophysics"]
    reading = posterior_reading(spec)
    unknown = posterior_unknown_reading(spec)
    floored = physical_floor_reading(spec)
    negatives = negative_support_reading(spec)
    members = {
        "ip": ip_members(
            spec.get("ip"),
            ctx.grid,
            ctx.ground,
            resolve=ctx.path,
            notes=ctx.notes,
            active=ctx.active,
            posterior=reading,
            cache=ctx.body_tests,
            floored=floored,
            negatives=negatives,
            posterior_unknown=unknown,
        ),
        "magnetics": magnetic_members(
            spec["magnetics"],
            ctx.grid,
            ctx.ground,
            resolve=ctx.path,
            active=ctx.active,
            posterior=reading,
            cache=ctx.body_tests,
            floored=floored,
            negatives=negatives,
            posterior_unknown=unknown,
        ),
    }
    members["physical_floor"] = floored
    members["negative_support"] = negatives
    for method, scopes in (
        ("ip", [*members["ip"]["lines"], *members["ip"].get("volumes", [])]),
        ("magnetic", members["magnetics"]["scopes"]),
    ):
        for scope in scopes:
            if "body_test" in scope:
                scope["detection_capability"] = drill_capability(method, scope)
    if negatives == "detection":
        ctx.notes.append(
            "Geophysics: quiet ground counts against a target only where a body test shows a "
            "target would have been seen (geophysics.negative_support detection, off in the "
            "processing standard): a cell a member reads at most as far as the test rules out a "
            "body at the option's threshold, a halo or adjacent reading in a high its member "
            "reads and in low ground as far as the test rules out a high within its distance; "
            "every other cell stays uncommitted"
        )
    members["cell_states"] = {
        "ip": member_cell_states(members["ip"]["members"]),
        "magnetics": {
            kind: member_cell_states(found)
            for kind, found in members["magnetics"]["members"].items()
        },
    }
    ip_states = members["cell_states"]["ip"].values()
    if not floored:
        ctx.notes.append(
            "Geophysics: members are not held to their physical floors "
            "(geophysics.physical_floor is off, the method before 15 December 2026); each line, "
            "joint model and magnetic block records the floor, background and cell states it "
            "would apply"
        )
    elif ip_states:

        def listed(key: str) -> str:
            return "/".join(str(state[key]) for state in ip_states)

        ctx.notes.append(
            f"IP: per option, grid cells that may be a target {listed('may_be_target')}; seen "
            "above the chargeable floor without standing out of their line and tested for a "
            f"body {listed('above_floor_not_standing_out_tested')} or untested, so uncommitted, "
            f"{listed('above_floor_not_standing_out_inconclusive')}; seen under the floor and "
            f"tested {listed('below_floor_tested')} or untested "
            f"{listed('below_floor_inconclusive')}"
        )
    members["posterior"] = posterior_summary(
        reading,
        members["ip"]["lines"],
        members["magnetics"]["scopes"],
        members["ip"].get("volumes"),
        unknown,
    )
    ctx.notes.append(posterior_note(members["posterior"]))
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
        write_json(out / "Surface_Summary.json", summary)
        return {"elements": [], "results": {}, "summary": summary, "tables": {}, "samples": {}}
    surface = surface_indicators(ctx.spec["surface"], ctx.grid, resolve=ctx.path)
    for name, table in surface["tables"].items():
        table.to_csv(out / f"{name}.csv", index=False)
    results = surface["results"]
    arrays = {f"{k}_probability": v["probability"] for k, v in results.items()}
    arrays.update({f"{k}_supported": v["supported"] for k, v in results.items()})
    np.savez_compressed(out / "Surface_Indicators.npz", **arrays)
    write_json(out / "Surface_Summary.json", surface["summary"])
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
    write_json(out / "Satellite_Summary.json", record)
    ctx.notes.append(
        f"Satellite source: {record['system']} ({len(record['groups'])} mineral groups) is observed "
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
    only read afterwards, so folds running side by side cannot disturb it. ``posterior`` is how
    the geophysical sources read their inversions' posteriors.
    """

    geology: dict[str, Any]
    geology_layer: Any
    fixed: list
    depth: np.ndarray
    below: np.ndarray
    intervals: pd.DataFrame
    cells: np.ndarray
    support: dict[str, np.ndarray] = field(default_factory=dict)
    posterior: dict[str, Any] = field(default_factory=dict)
    #: Each fitted fixed source's mass against the target at the intervals, per unit
    #: reliability, where its absence is fitted too (``evidence_sources.measured_masses``).
    against: dict[str, np.ndarray] = field(default_factory=dict)


def shared_evidence(
    ctx: Context, holes: HoleEvidence, geology, geophysics, surface, satellite=None
):
    from mining_pipeline.core.interpretation.evidence_sources import (
        fixed_sources,
        geology_source,
        interval_cells,
        measured_masses,
        outcome_intervals,
    )
    from mining_pipeline.core.interpretation.target_sources import HaloGround, depth_below_ground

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
        halo=HaloGround.read(
            spec.get("halo_ground"), floored=bool(geophysics.get("physical_floor", False))
        ),
    )
    if sources_spec.get("modelled_structure") is not None:
        fixed += modelled_structure(ctx, holes, geology)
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
    support, against = (
        measured_masses(fixed, sources_spec, cells, below=below) if len(intervals) else ({}, {})
    )
    return SharedEvidence(
        geology,
        geology_layer,
        fixed,
        depth,
        below,
        intervals,
        cells,
        support,
        posterior=geophysics.get("posterior", {}),
        against=against,
    )


def modelled_structure(ctx: Context, holes: HoleEvidence, geology) -> list:
    """The modelled-structure source (``targets.sources.modelled_structure``), its sampled
    sites written beside the targets, or nothing where no declared site lies below ground."""

    from mining_pipeline.core.interpretation.modelled_structure import modelled_structure_source

    assert ctx.grid is not None
    built = modelled_structure_source(
        ctx.spec["targets"]["sources"]["modelled_structure"],
        geology,
        ctx.grid,
        class_names=[rule.name for rule in holes.rules],
        terrain=ctx.terrain,
        seed=int(ctx.seed),
    )
    out = ctx.stage("05_targets")
    built.table.to_csv(out / "Modelled_Structure_Sites.csv", index=False)
    write_json(out / "Modelled_Structure_Summary.json", built.record)
    if built.source is None:
        ctx.notes.append("Modelled structure: no declared site lies below ground in any model")
        return []
    return [built.source]


def _write_grade(out: Path, grade, source_spec: dict[str, Any]) -> None:
    """The grade model's record: summary, variograms, the data it used and its grids."""

    write_json(
        out / "Grade_Model_Summary.json",
        {
            "elements": grade.summary,
            "source": source_spec,
            "basis": "Normal-score simple kriging per element, mixed over draws of the variogram ranges and of the composites known only within an interval: P(grade > cutoff) is the chance that a composite drilled at that point, of the data's average quality, exceeds the cutoff under the multi-Gaussian model. The source commits it in proportion to how far the data reduce the variance of the score.",
        },
    )
    for element, model in grade.models.items():
        model.variograms.to_csv(out / f"Grade_{element}_Variogram.csv", index=False)
        bounds = model.score_bounds
        pd.DataFrame(
            {
                "hole_id": model.hole,
                "easting": model.xyz[:, 0],
                "northing": model.xyz[:, 1],
                "elevation": model.xyz[:, 2],
                "score": model.scores,
                "score_lower": model.scores if bounds is None else bounds[:, 0],
                "score_upper": model.scores if bounds is None else bounds[:, 1],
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


def _fit_note(fit) -> str:
    """What the drilled intervals made of a fitted source's reliability, in words, with how
    much of it is the declared prior and how much the drilling, what the prior is, and how the
    support was measured."""

    from mining_pipeline.core.interpretation.source_calibration import (
        PRIOR_KINDS,
        UNRECORDED_READING,
    )

    name = f"Fitted reliability of {fit.source}"
    provenance = fit.provenance
    prior = (
        f" Its declared prior is {PRIOR_KINDS.get(provenance.prior_kind, UNRECORDED_READING)}"
        + (f" ({provenance.prior_basis})" if provenance.prior_basis else "")
        + "."
    )
    measured = f" Its support was measured {provenance.support}." if provenance.support else ""
    if fit.support <= 0:
        return (
            f"{name}: no drilled interval lies under its support, so the drilling cannot test "
            f"it and its declared reliability {fit.declared:g} stands, unvalidated.{prior}"
            f"{measured}"
        )
    if fit.lift is None:
        return (
            f"{name}: every drilled interval is mineralised, so the drilling cannot tell it "
            f"from chance and its declared reliability {fit.declared:g} stands, unvalidated."
            f"{prior}{measured}"
        )
    shares, counting = fit.shares, fit.counting
    holes = (
        ""
        if counting.supporting_holes is None
        else f" in {counting.supporting_holes} holes ({counting.mineralised_supporting_holes} "
        "with support on a mineralised interval)"
    )
    return (
        f"{name}: {fit.fitted:.3f} from the declared {fit.declared:g}, "
        f"{100 * shares['prior_share']:.0f} % of it the declared prior and "
        f"{100 * shares['data_share']:.0f} % the drilling: {fit.support:.1f} {counting.unit}' "
        f"worth of support{holes}, {fit.mineralised_support:.1f} of it on mineralised "
        f"intervals, a precision of {fit.precision:.3f} against a base rate of "
        f"{fit.base_rate:.3f}. It is {shares['validation_reading']}.{prior}{measured} Every "
        "hold-out fold refits it from the holes it keeps."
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
    link=None,
):
    """Realisations of combined belief and the persistent target volumes they define.

    Sources that declare ``fit_prior_count`` are discounted to the reliability measured on the
    drilled intervals of holes outside ``exclude_holes``. A declared grade model is refitted
    from the holes outside ``exclude_holes``, so a withheld hole never shapes the grades it is
    tested against. Where the specification declares cross-fitted support
    (``targets.calibration.support``), the sources built from the drilling are measured at each
    kept hole as built without that hole too (``evidence_sources.cross_fitted_support``).
    ``link`` draws the deposit types from a link other than the specification's own
    (``drill_falsification.rejuvenate``'s renewed types).
    """

    from mining_pipeline.core.interpretation import evidence_sources as evidence
    from mining_pipeline.core.interpretation.attainability import best_cell, target_attainability
    from mining_pipeline.core.interpretation.calibration_weights import calibration_method
    from mining_pipeline.core.interpretation.evidence_sources import (
        calibrated_sources,
        calibration_support,
        cross_fitted_support,
        drilled_sources,
        grade_evidence,
    )
    from mining_pipeline.core.interpretation.target_model import (
        VOLUME_ARRAYS,
        build_realisations,
        decided_cells,
        persistence_rule,
        target_regions,
        undecided_regions,
        volume_labels,
    )

    out = ctx.stage(f"05_targets{label}") if write else ctx.output
    spec = ctx.spec["targets"]
    rule = persistence_rule(spec)
    bar = float(spec["persistence_threshold"])
    # The target volumes the designs are searched in are drawn with enough realisations to
    # decide a cell near the bar (the processing standard's rule); a hold-out fold asks for its
    # own count, since it scores the persistence along a withheld hole and outlines no volume.
    count = rule.whole(
        int(realisations)
        if realisations
        else max(int(spec["realisations"]), rule.realisations(bar))
    )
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
            cache=ctx.grade_fits,
        )
        drilled.append(grade.source)
        if grade.support is not None:
            measured[grade.source.name] = grade.support
    support_measured = {source.name: evidence.SUPPORT_FIXED for source in shared.fixed}
    support_measured |= {source.name: evidence.SUPPORT_IN_SAMPLE for source in drilled}
    if grade is not None:
        support_measured[grade.source.name] = evidence.SUPPORT_KRIGED_OUT
    if calibration_support(spec) == "cross_fitted" and len(shared.intervals):
        inner = cross_fitted_support(
            ctx.spec,
            holes,
            grid,
            shared.intervals,
            shared.cells,
            terrain=ctx.terrain,
            resolve=ctx.path,
            below=shared.below,
            exclude_holes=exclude_holes,
            cache=ctx.grade_fits,
        )
        measured.update(inner)
        support_measured |= dict.fromkeys(inner, evidence.SUPPORT_CROSS_FITTED)
    sources, fits, absence_fits = calibrated_sources(
        [*shared.fixed, *drilled],
        sources_spec,
        shared.intervals,
        shared.cells,
        exclude_holes=exclude_holes,
        measured=measured,
        measured_against=shared.against,
        below=shared.below,
        method=calibration_method(spec),
        support_measured=support_measured,
    )
    if write and not tuple(exclude_holes):
        ctx.notes.extend(_fit_note(fit) for fit in fits)
    geology_layer = shared.geology_layer
    if geology_weights is not None:
        import dataclasses

        geology_layer = dataclasses.replace(geology_layer, option_weights=geology_weights)
    if write:
        for name, table in tables.items():
            table.to_csv(out / f"{name}.csv", index=False)
        if grade is not None:
            _write_grade(out, grade, sources_spec["grade_model"])
    if link is None:
        link = deposit_type_link(ctx)
    model = build_realisations(
        grid,
        below_ground=shared.below,
        geology=geology_layer,
        classes=shared.geology["classes"],
        class_names=[rule.name for rule in holes.rules],
        sources=sources,
        count=count,
        belief_threshold=float(spec["belief_threshold"]),
        rng=rng,
        dependent=spec.get("dependent_sources") or (),
        deposit_types=None if link is None else link.types,
        replicates=rule.designs,
    )
    regions, table = target_regions(
        model, persistence_threshold=bar, minimum_cells=int(spec["minimum_cells"]), rule=rule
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
    attainability = target_attainability(model, int(spec["minimum_cells"]))
    if not write:
        return {
            "model": model,
            "regions": regions,
            "table": table,
            "summary": {},
            "fits": fits,
            "absence_fits": absence_fits,
            "attainable": attainable,
            "attainability": attainability,
            "grade": grade,
            "sources": [geology_layer, *sources],
        }
    if not label:
        ctx.notes.append(f"Target attainability: {attainability['statement']}")
    # Where the highest belief any realisation reached lies, so that ground can be found.
    if ctx.ground is not None:
        from mining_pipeline.core.interpretation.target_model import (
            cell_centres,
            ground_of_cells,
        )

        depth = ground_of_cells(grid, ctx.ground) - cell_centres(grid)[:, 2]
        attainability = {**attainability, "best_cell": best_cell(model, depth)}
    table.to_csv(out / "Target_Regions.csv", index=False)
    undecided = undecided_regions(
        model, persistence_threshold=bar, minimum_cells=int(spec["minimum_cells"]), rule=rule
    )
    undecided.to_csv(out / "Undecided_Regions.csv", index=False)
    lower, upper, _ = decided_cells(model, bar, rule)
    # Each cell's volume numbers as this run decided them, so a reader takes them as they are
    # rather than outlining them again from the single-precision interval.
    target_volume, undecided_volume = volume_labels(
        lower,
        upper,
        model.grid.shape,
        persistence_threshold=bar,
        minimum_cells=int(spec["minimum_cells"]),
    )
    arrays: dict[str, Any] = {
        "persistence": model.persistence.astype(np.float32),
        "persistence_lower": lower.astype(np.float32),
        "persistence_upper": upper.astype(np.float32),
        VOLUME_ARRAYS[0]: target_volume,
        VOLUME_ARRAYS[1]: undecided_volume,
        "realisations": np.int64(model.count),
        "belief": model.belief_mean.astype(np.float32),
        "plausibility": model.plausibility_mean.astype(np.float32),
        "conflict": model.conflict_mean.astype(np.float32),
        "origin": np.asarray(grid.origin),
        "cell": grid.cell,
        "shape": np.asarray(grid.shape),
    }
    # Each cell's largest combined belief over the realisations. Runs made before 7 December 2026
    # hold no such array, so a reader must not need it.
    if model.largest_belief is not None:
        arrays["largest_belief"] = model.largest_belief.astype(np.float32)
    np.savez_compressed(out / "Target_Model.npz", **arrays)
    if len(undecided) and not label:
        ctx.notes.append(
            f"{len(undecided)} undecided target volumes ({', '.join(undecided.region_id)}; "
            f"Undecided_Regions.csv): cells whose persistence could reach {bar:g} but is not "
            f"decided to at {100 * rule.confidence:g} % over {model.count} realisations; no hole "
            "is designed for them."
        )
    sensitivity = []
    for threshold in spec.get("persistence_sensitivity", []):
        _, alt = target_regions(
            model,
            persistence_threshold=float(threshold),
            minimum_cells=int(spec["minimum_cells"]),
            rule=rule,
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
        "persistence_decision": {
            **rule.record(bar, model.count),
            "declared_realisations": int(spec["realisations"]),
            "undecided_regions": undecided.to_dict("records"),
        },
        "sources": [s.name for s in [geology_layer, *sources]],
        "regions": len(regions),
        "region_table": table.to_dict("records"),
        "persistence_sensitivity": sensitivity,
        "interpretation_groups": len(model.group_names),
        "interpretation_entropy_nats": interpretation_entropy(model.weights, model.groups),
        "reliability_fits": [fit.as_record() for fit in fits],
        "absence": absence_record(sources_spec, sources, absence_fits),
        "geophysical_posterior": shared.posterior,
        "attainable_belief": attainable,
        "attainable_basis": "The largest target mass each source committed in any cell of any realisation, against the belief cutoff: a source below the cutoff can only make a target together with others.",
        "target_attainability": attainability,
        "basis": "Persistence is the share of the stated plausible realisations in which a cell's combined belief reaches the threshold; it is not a probability of mineralisation.",
    }
    if grade is not None:
        summary["grade_model"] = grade.summary
    if link is not None:
        summary["deposit_types"] = _realisation_types(
            ctx,
            out,
            model,
            regions,
            [geology_layer, *sources],
            link,
            minimum_cells=int(spec["minimum_cells"]),
            note=not label,
        )
    write_json(out / "Target_Summary.json", summary)
    return {
        "model": model,
        "regions": regions,
        "table": table,
        "summary": summary,
        "fits": fits,
        "absence_fits": absence_fits,
        "attainable": attainable,
        "attainability": attainability,
        "grade": grade,
        "sources": [geology_layer, *sources],
    }


def absence_record(sources_spec: dict[str, Any], sources, fits) -> list[dict[str, Any]]:
    """Per source whose non-anomalous reading has its own reliability, the reliability of its
    absence as applied: declared (its share of the source's reliability) or fitted on the
    drilled intervals, with the fit."""

    from mining_pipeline.core.interpretation.evidence_sources import (
        ABSENCE_BASIS,
        absence_share,
    )

    fitted = {fit.source: fit for fit in fits}
    records = []
    for source in sources:
        share = absence_share(source.name, sources_spec.get(source.name) or {})
        if share is None:
            continue
        reliability = float(sources_spec[source.name]["reliability"])
        fit = fitted.get(source.name)
        records.append(
            {
                "source": source.name,
                "reliability": reliability,
                "absence_share": share,
                "declared_absence_reliability": share * reliability,
                "absence_reliability": share * reliability if fit is None else fit.fitted,
                "fitted": fit is not None,
                "fit": None if fit is None else fit.as_record(),
                "basis": ABSENCE_BASIS,
            }
        )
    return records


# --------------------------------------------------------------------------- stage 6: designs


def design_programme(
    ctx: Context,
    holes: HoleEvidence,
    targets: dict[str, Any],
    *,
    label: str = "",
    holdout: pd.DataFrame | None = None,
):
    """Complete trajectories searched per target region, ranked, and assembled into a programme.
    The trenches are designed after the holes and their tiers (``drill_trenches``).

    Collars stand where the run's sites allow (``drill_context.declared_sites``: the terrain they
    stand on and any declared access), which are returned with the designs under ``sites`` for the
    tiers and the trenches, with what each collar rule removed per searched ground. Each target
    volume is searched as every tier's ground is (``drill_context.search_ground``), so a volume no
    site of which meets the slope limit and the vehicle reach is searched again with those set
    aside and its designs flagged.

    Every searched region's shape is recorded (``Target_Geometry.csv``): tabular regions carry
    a best-fit plane, from the realisations or declared by ``designs.geometry.plane``, and each
    design its crossing angle and true thickness. With a grade model, every design carries its
    predicted grades and each programme hole the intervals expected above each cutoff.

    Every information gain is that of the log a hole would read (``information.logging_channel``):
    how often a bin inside and outside a realisation's target is logged mineralised is estimated
    on the historical ``holdout`` table (``drill_holdout.holdout_predictions``) where it has a
    withheld interval, and declared in ``designs.search`` otherwise. ``Designs_Summary.json``
    records which, with the counts behind an estimate. The searched regions, the search and the
    channel are returned with the designs for the contingent plan (``drill_adaptive``), and each
    target volume as a hole declared at it is scored (``drill_regions``,
    ``drill_declared.DrillRegion``), which the declared holes are scored on after the tiers
    (``drill_declared.declared_holes``). Where the hold-out tested the target model against the null
    (``ctx.target_test``), the summary and every programme hole say whether the drilling
    supports the targets.
    """

    from mining_pipeline.core.drilling.collar_sites import licence_area
    from mining_pipeline.core.drilling.contracts import TrajectorySearch, read_rigs
    from mining_pipeline.core.drilling.hole_tiers import TARGET
    from mining_pipeline.core.drilling.information import logging_channel, reading_note
    from mining_pipeline.core.drilling.measured_plane import specified_plane
    from mining_pipeline.core.drilling.planning import (
        REGION_GEOMETRY_COLUMNS,
        admit_regions,
        declared_geometry,
        rank_designs,
        region_geometry,
        select_programme,
    )
    from mining_pipeline.core.interpretation.target_model import (
        cell_centres,
        ground_of_cells,
    )
    from mining_pipeline.engine.workflows.drill_declared import DrillRegion

    out = ctx.stage(f"06_designs{label}")
    spec = ctx.spec["designs"]
    search = TrajectorySearch.declared(spec["search"])
    fraction = mineralised = None
    if holdout is not None and len(holdout):
        fraction = holdout["target_fraction_without_hole"].to_numpy(float)
        mineralised = holdout["mineralised"].to_numpy(bool)
    channel, reading = logging_channel(search, fraction, mineralised)
    ctx.notes.append(reading_note(reading))
    rigs, _ = read_rigs(ctx.path(ctx.spec["equipment"]))
    boundary = licence_area(ctx.spec, ctx.path).intersection(ctx.extent)
    sites = declared_sites(ctx)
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
    existing_paths = existing or None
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
    plane = specified_plane(ctx.spec, resolve=ctx.path, grid=model.grid, seed=ctx.seed)
    if plane is not None and "measurements" in plane:
        write_json(out / "Declared_Plane.json", plane)
    # What every hole is searched with: the target holes here, and the near-miss, deposit-body
    # and best exploration holes after them (drill_tiers); the declared plane of the
    # mineralisation is crossed by every hole aimed at a ground it applies to (declared_geometry).
    common = {
        "search": search,
        "channel": channel,
        "rigs": rigs,
        "boundary": boundary,
        "sites": sites,
        "eligible": eligible,
        "depth": depth,
        "existing": existing_paths,
        "plane": plane,
    }
    for region in drill_regions:
        declared_geometry(model, region, plane)
    for region in drill_regions:
        designs, outcomes = search_ground(ctx, model, region, common, existing_paths, tier=TARGET)
        searched = coverage.region_id == region["region_id"]
        coverage.loc[searched, "feasible_designs"] = len(designs)
        if len(designs):
            ranked = rank_designs(designs, search).head(int(spec["designs_per_region"]))
            all_designs.append(ranked)
            all_outcomes.update({k: outcomes[k] for k in ranked.design_id})
        else:
            coverage.loc[searched, "reason"] = sites.no_collar_reason()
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
        from mining_pipeline.core.interpretation.region_bodies import bodies_in_regions
        from mining_pipeline.products.body_inventory import read_inventory_cells

        bodies_in_regions(
            read_inventory_cells(ctx.path(inventory["path"])),
            {region["region_id"]: region["cells"] for region in targets["regions"]},
            model.grid,
            reach_m=float(inventory.get("reach_m", 0.0)),
        ).to_csv(out / "Target_Bodies.csv", index=False)
    if not all_designs:
        write_json(
            out / "Designs_Summary.json",
            {
                "designs": 0,
                "trench_targets": trench_targets,
                "minimum_target_depth_m": minimum_depth,
                "information": {"logging_channel": reading},
                "geophysical_posterior": targets.get("summary", {}).get("geophysical_posterior"),
                "target_model_test": ctx.target_test,
                "notes": ctx.notes,
            },
        )
        return {
            **common,
            "programme": pd.DataFrame(),
            "designs": pd.DataFrame(),
            "coverage": coverage,
            "drill_regions": {
                region["region_id"]: DrillRegion.target(region, eligible, search)
                for region in drill_regions
            },
        }
    pooled = rank_designs(pd.concat(all_designs, ignore_index=True), search).assign(tier=TARGET)
    grade = targets.get("grade")
    if grade is not None and grade.models:
        option_grades, totals, option_runs = design_grades(
            grade,
            pooled,
            search,
            probability=interval_probability(ctx.spec["grade_model"]),
        )
        option_grades.to_csv(out / "Design_Option_Grades.csv", index=False)
        option_runs.to_csv(out / "Design_Option_Grade_Intervals.csv", index=False)
        pooled = pooled.merge(totals, on="design_id", how="left")
    pooled.to_csv(out / "Design_Options.csv", index=False)
    programme = select_programme(
        pooled, all_outcomes, model, search, seed=ctx.information_seed, channel=channel
    )
    searched_regions = {r["region_id"]: r for r in drill_regions}
    # Every programme hole's deviated paths are drawn in turn from the run's generator.
    programme, logs, grade_bins, grade_runs = programme_records(
        ctx, model, programme, searched_regions, all_outcomes, search, grade,
        deviation_rng=lambda _k, _row: ctx.rng,
    )  # fmt: skip
    if ctx.target_test is not None:
        programme = programme.assign(
            target_model_verdict=ctx.target_test["verdict"],
            targets_supported=ctx.target_test["targets_supported"],
        )
    write_programme(out, programme, logs, grade_bins, grade_runs)
    write_json(
        out / "Designs_Summary.json",
        {
            "designs_evaluated": int(len(pooled)),
            "programme_holes": int(len(programme)),
            "regions_searched": int((coverage.status == "searched").sum()),
            "regions_beyond_budget": int((coverage.status == "beyond_budget").sum()),
            "trench_targets": trench_targets,
            "minimum_target_depth_m": minimum_depth,
            "search": spec["search"],
            "information": {
                "samples": search.information_samples,
                "logging_error": search.logging_error,
                "logging_channel": reading,
                "largest_standard_error_nats": float(pooled.information_gain_se_nats.max()),
                "basis": "A hole's predicted log is read bin by bin as a geologist and a laboratory would read it: the class, misread at the logging error, and whether the bin's analyses are mineralised, at the hit rate inside a realisation's target and at the base rate outside it (logging_channel). Every information gain of the run is estimated from the same sampled readings, so two designs differ by their paths and not by their draws; each gain is written with its standard error.",
            },
            "basis": "Hit fraction and interval quantiles are over the weighted plausible realisations and the declared drilling deviation; information gain is the mutual information between the competing interpretations and what the hole would log, its classes and which of its bins are mineralised. None is a probability of discovery.",
            "geophysical_posterior": targets.get("summary", {}).get("geophysical_posterior"),
            "target_model_test": ctx.target_test,
            "notes": ctx.notes,
        },
    )
    proposed = dict(
        zip(programme.design_id.astype(str), programme.drill_hole_id.astype(str), strict=True)
    )
    return {
        **common,
        "programme": programme,
        "designs": pooled,
        "outcomes": all_outcomes,
        "coverage": coverage,
        "regions": searched_regions,
        "drill_regions": {
            region_id: DrillRegion.target(region, eligible, search, pooled, proposed)
            for region_id, region in searched_regions.items()
        },
    }


# --------------------------------------------------------------------------- stage 8: sensitivity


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
    anyway. Overriding a block every variant shares (the grid, holes or geology) is an error, and
    so is overriding where collars may stand (``designs.search.access``, ``site_terrain`` and
    ``reachability``), whose files are bound with the run's own.
    """

    from mining_pipeline.core.drilling.contracts import SITE_DECLARATIONS

    blocks = {dotted.split(".", 1)[0] for dotted in overrides}
    shared = sorted(blocks.intersection(_SHARED_BLOCKS))
    sited = sorted(
        dotted
        for dotted in overrides
        for name in SITE_DECLARATIONS
        if dotted == f"designs.search.{name}" or dotted.startswith(f"designs.search.{name}.")
    )
    if shared or sited:
        raise ValueError(
            f"sensitivity variants cannot override {shared + sited}: they are built once and shared"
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


# --------------------------------------------------------------------------- inputs and run


def hole_source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """The files the specification reads to place and log its holes and to draw its trenches.

    A magnetic campaign that draws the holes binds exactly these, and leaves them out of the
    interpretation it collects from its source folders.
    """

    def resolve(value) -> Path:
        return beside(value, base)

    found: list[Path] = []
    # An area never drilled declares no holes block and reads no hole file.
    holes = spec.get("holes")
    if holes is not None:
        historical = holes["historical"]
        found.append(resolve(historical["register_workbook"]))
        found.extend(resolve(item["path"]) for item in historical["map_positions"])
        controls = historical["field_controls"]
        found.extend(
            resolve(item["path"])
            for item in ([controls] if isinstance(controls, dict) else controls)
        )
        for recent in holes.get("recent", []):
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
    every sensitivity variant that overrides it. A block, the run's or a variant's, whose
    assemblage its mineral-systems record does not map is refused here, before a run exists
    (``SatelliteSource.files``), not when the stage or the variant comes to read it."""

    from mining_pipeline.core.remote_sensing.assemblage_support import SatelliteSource

    declared = [(None, spec.get("targets", {}).get("sources", {}).get("satellite"))]
    for variant in spec.get("sensitivity", {}).get("variants", []):
        if "satellite" in variant_rebuilds(variant["overrides"]):
            changed = _with_overrides(spec, variant["overrides"])
            block = changed.get("targets", {}).get("sources", {}).get("satellite")
            declared.append((variant["name"], block))
    found: list[Path] = []
    for name, item in declared:
        if item is None:
            continue
        try:
            block = SatelliteSource.model_validate(item)
            found.extend(block.files(resolve(block.folder)))
        except ValueError as error:
            if name is None:
                raise
            raise ValueError(f"sensitivity variant {name!r} cannot run: {error}") from error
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
    """Every file the specification reads, so a sealed run binds and hashes its real inputs.

    The invocation is bound through this, so a specification that reads neither IP nor
    magnetics (:func:`check_geophysical_evidence`), whose holes and drilled evidence disagree
    (:func:`check_drilled_evidence`), whose calibration cannot be made as declared
    (``evidence_sources.check_calibration``), whose hold-out isolation is none there is
    (``drill_context.holdout_isolation``), whose surveys cannot be valued
    (``survey_design.check_surveys``), or whose access, site terrain or vehicle reach cannot be
    read (``collar_sites.site_paths``), is refused before a run exists.
    """

    import glob

    from mining_pipeline.core.drilling.survey_design import check_surveys
    from mining_pipeline.core.interpretation.evidence_sources import check_calibration
    from mining_pipeline.engine.workflows.drill_dependence import check_dependent_sources

    def resolve(value) -> Path:
        return beside(value, base)

    check_geophysical_evidence(spec)
    check_drilled_evidence(spec)
    check_calibration(spec)
    holdout_isolation(spec.get("holdout", {}))
    check_surveys(spec)
    check_dependent_sources(spec, resolve)
    found: list[Path] = [
        resolve(spec[key]) for key in ("terrain", "boundary", "equipment") if key in spec
    ]
    from mining_pipeline.core.drilling.collar_sites import site_paths

    found.extend(site_paths(spec, resolve))
    found.extend(extent_source_paths(spec, base))
    found.extend(hole_source_paths(spec, base))
    from mining_pipeline.core.geology.drill_ensemble import map_sources

    found.extend(
        resolve(source["path"]) for source in map_sources(spec["geology"]["map"], required={"path"})
    )
    if spec["geology"].get("structures"):
        from mining_pipeline.core.geology import structures

        declaration = resolve(spec["geology"]["structures"])
        found.append(declaration)
        found.extend(structures.source_paths(structures.load(declaration), declaration.parent))
    from mining_pipeline.core.geology.magnetic_likelihood import source_paths as magnetic_paths

    found.extend(magnetic_paths(spec["geology"].get("magnetic_likelihood"), resolve))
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
    from mining_pipeline.core.interpretation.ip_volume_members import (
        volume_model_files,
        volume_model_patterns,
    )

    for pattern in volume_model_patterns(geophysics.get("ip")):
        models = sorted(glob.glob(str(resolve(pattern))))
        # A listed joint model that is not there would leave its IP reading out unnoticed.
        found.extend(Path(path) for path in models or [str(resolve(pattern))])
        for path in models:
            found.extend(volume_model_files(path))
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
    found.extend(deposit_link_source_paths(spec, resolve))
    unique = list(dict.fromkeys(path.resolve() for path in found))
    missing = [str(path) for path in unique if not path.exists()]
    if missing:
        raise FileNotFoundError(f"drill calculation inputs are missing: {missing}")
    return unique
