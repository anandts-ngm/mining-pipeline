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

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.core.drilling.grade_cache import GradeFitCache
from mining_pipeline.core.drilling.hole_evidence import HoleEvidence, core_pxrf_sources
from mining_pipeline.core.drilling.positions import (
    HolePosition,
    position_draws,
    require_terrain_margin,
)
from mining_pipeline.core.interpretation.volume_stack import VoxelGrid

__all__ = ["hole_source_paths", "source_paths"]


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
    #: Deposit-type links resolved so far, by their block (``deposit_type_link``); shared with
    #: the contexts of the sensitivity variants, which may declare another.
    links: dict[str, Any] = field(default_factory=dict)
    #: The calculation's grade-model fits, which its folds and sensitivity variants share.
    grade_fits: GradeFitCache = field(default_factory=GradeFitCache)

    def path(self, value) -> Path:
        return beside(value, self.spec_dir)

    def stage(self, name: str) -> Path:
        folder = self.output / name
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    @property
    def seed(self) -> int:
        return int(self.spec.get("seed", 20261012))

    @property
    def information_seed(self) -> tuple[int, int]:
        """The seed of the one stream every information gain of the run is estimated on.

        Searched designs, declared holes and the programme's joint gains are compared with each
        other, so they share their random numbers (``information.expected_information_gain``);
        a sensitivity variant keeps the run's seed and so shares them too.
        """

        return (self.seed, 71)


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
    """Every accepted geophysical member on the grid."""

    from mining_pipeline.core.interpretation.geophysical_members import (
        ip_section_members,
        magnetic_members,
    )

    assert ctx.grid is not None and ctx.ground is not None
    spec = ctx.spec["geophysics"]
    members = {
        "ip": ip_section_members(
            spec.get("ip"),
            ctx.grid,
            ctx.ground,
            resolve=ctx.path,
            notes=ctx.notes,
            active=ctx.active,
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


def deposit_type_link(ctx: Context):
    """The specification's deposit-type link (``targets.deposit_types``) resolved against the
    runs it names, or ``None`` where it declares none; each block is read once per run."""

    block = ctx.spec.get("targets", {}).get("deposit_types")
    if block is None:
        return None
    key = json.dumps(block, sort_keys=True, default=str)
    if key not in ctx.links:
        ctx.links[key] = _resolve_link(block, ctx.path)
    _check_linked_sources(ctx.links[key].block, ctx.spec["targets"]["sources"])
    return ctx.links[key]


def _check_linked_sources(block, sources_spec: dict[str, Any]) -> None:
    """Refuse a linked source the specification does not declare, and linked magnetic groups
    other than those its declared readings give the source; any other source's groups are
    known only once it is built, and are checked then (``DepositTypes.option_weights``)."""

    from mining_pipeline.core.interpretation.evidence_sources import magnetic_groups

    for name, source in block.sources.items():
        if name not in sources_spec:
            raise ValueError(
                f"targets.deposit_types.sources names {name}, which targets.sources does not "
                "declare"
            )
        if name == "magnetics":
            groups = magnetic_groups(sources_spec[name]["hypothesis_prior"])
            if set(source.groups) != set(groups):
                raise ValueError(
                    f"targets.deposit_types.sources.magnetics names the groups "
                    f"{sorted(source.groups)}; under its hypothesis_prior the magnetic source "
                    f"has {list(groups)}"
                )


def _resolve_link(block: dict[str, Any], resolve):
    """The link read through the repository's own loaders: the licence's hypotheses compiled
    against their catalogue, the deposit-hypotheses run (refused where it was scored with other
    priors), and the deposit-value run (refused where it valued another run), with the value
    run's valuation and draws of each type at the linked target."""

    from mining_pipeline.core.interpretation.deposit_models import load_licence
    from mining_pipeline.core.interpretation.deposit_type_link import (
        DRAW_COLUMNS,
        DepositTypeLink,
        TypeValuation,
        linked_types,
    )
    from mining_pipeline.products.deposit_hypotheses import read_results as read_hypotheses
    from mining_pipeline.products.deposit_value import read_results as read_values

    link = DepositTypeLink.model_validate(block)
    compiled = load_licence(resolve(link.hypotheses))
    hypotheses = read_hypotheses(resolve(link.hypotheses_run))
    hypotheses.check_licence(compiled)
    values = read_values(resolve(link.value_run))
    if values.facts.get("hypotheses_run") != hypotheses.run_id:
        raise ValueError(
            f"targets.deposit_types: {values.run_id} valued "
            f"{values.facts.get('hypotheses_run')}, not {hypotheses.run_id}"
        )
    kind, name = link.target.kind, link.target.name
    weights = hypotheses.posteriors(name, kind)
    if not weights:
        ranked = hypotheses.rankings[hypotheses.rankings["kind"] == kind]
        raise ValueError(
            f"targets.deposit_types: {hypotheses.run_id} ranks no {kind} {name!r}; its "
            f"{kind}s are {sorted(ranked['target'].astype(str).unique())}"
        )
    types = values.target_types
    mine = types[(types["kind"] == kind) & (types["target"].astype(str) == name)]
    draws = values.draws(DRAW_COLUMNS)
    valuations = {}
    for row in mine.to_dict("records"):
        if row["valued"] != "valued":
            valuations[str(row["type"])] = TypeValuation(str(row["valued"]))
            continue
        chosen = draws[(draws["type"] == row["type"]) & (draws["method"] == row["method"])]
        if chosen.empty:
            raise ValueError(
                f"targets.deposit_types: {values.run_id} holds no draw of {row['type']} by "
                f"{row['method']}"
            )
        valuations[str(row["type"])] = TypeValuation(
            "valued", str(row["method"]), chosen.reset_index(drop=True)
        )
    return linked_types(
        link,
        compiled,
        weights,
        valuations,
        hypotheses_run=hypotheses.run_id,
        value_run=values.run_id,
    )


def deposit_link_source_paths(spec: dict[str, Any], resolve) -> list[Path]:
    """The files the deposit-type link reads, in the run and in every sensitivity variant that
    declares another: the licence's hypotheses with the catalogue and mineral-systems library
    behind them, and what the two runs' packages are read back from."""

    from mining_pipeline.engine.workflows import deposit_hypotheses
    from mining_pipeline.products.deposit_hypotheses import FOLDER

    blocks = [spec.get("targets", {}).get("deposit_types")]
    for variant in spec.get("sensitivity", {}).get("variants", []):
        if any(_touches(dotted, "targets.deposit_types") for dotted in variant["overrides"]):
            changed = _with_overrides(spec, variant["overrides"])
            blocks.append(changed.get("targets", {}).get("deposit_types"))
    found: list[Path] = []
    for block in blocks:
        if block is None:
            continue
        licence = resolve(block["hypotheses"])
        found += deposit_hypotheses.source_paths(
            {"hypotheses": str(licence), "detail_areas": []}, licence.parent
        )
        for key, patterns in (
            (
                "hypotheses_run",
                (
                    "*_Deposit_Hypotheses_Facts.json",
                    "*_Deposit_Hypotheses.gpkg",
                    "tables/area_rankings.csv",
                    "tables/body_rankings.csv",
                ),
            ),
            (
                "value_run",
                (
                    "*_Deposit_Value_Facts.json",
                    "*_Deposit_Value_Draws.parquet",
                    "tables/area_values.csv",
                    "tables/body_values.csv",
                    "tables/target_types.csv",
                ),
            ),
        ):
            # The run's record is named whether or not it is there, so a run folder that is
            # missing is refused with the calculation's other missing inputs.
            folder = resolve(block[key])
            found.append(folder / "Operation_Facts.json")
            for pattern in patterns:
                found += sorted((folder / FOLDER).glob(pattern))
    return found


def _touches(dotted: str, block: str) -> bool:
    """Whether an override at ``dotted`` changes ``block`` or something inside it."""

    return dotted == block or dotted.startswith(f"{block}.") or block.startswith(f"{dotted}.")


def check_link_overrides(spec: dict[str, Any], overrides: dict[str, Any]) -> None:
    """Refuse a change of a linked source's declared reading shares while the deposit-type link
    is declared: the link draws that source's groups by the types, so the shares would be set and
    never read. A variant that means them sets ``targets.deposit_types`` to null too."""

    changed = _with_overrides(spec, overrides)
    link = changed.get("targets", {}).get("deposit_types")
    if link is None:
        return
    for name in link.get("sources", {}):
        before = spec["targets"]["sources"].get(name, {}).get("hypothesis_prior")
        after = changed["targets"]["sources"].get(name, {}).get("hypothesis_prior")
        if before != after:
            raise ValueError(
                f"it changes targets.sources.{name}.hypothesis_prior, which the deposit-type "
                "link replaces; set targets.deposit_types to null in the same variant to draw "
                "by those shares"
            )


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
    support = measured_support(fixed, sources_spec, cells, below=below) if len(intervals) else {}
    return SharedEvidence(geology, geology_layer, fixed, depth, below, intervals, cells, support)


def _write_grade(out: Path, grade, source_spec: dict[str, Any]) -> None:
    """The grade model's record: summary, variograms, the data it used and its grids."""

    _json(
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


def _satellite_fit_note(fit) -> str:
    """What the drilled intervals made of the satellite source's reliability, in words."""

    if fit.support <= 0:
        return (
            "Satellite source: no drilled interval lies under its support, so the drilling "
            f"cannot test it and its declared reliability {fit.declared:g} stands."
        )
    if fit.lift is None:
        return (
            "Satellite source: every drilled interval is mineralised, so the drilling cannot "
            f"tell it from chance and its declared reliability {fit.declared:g} stands."
        )
    return (
        f"Satellite source: reliability fitted to {fit.fitted:.3f} from the declared "
        f"{fit.declared:g} on {fit.support:.1f} intervals' worth of support, "
        f"{fit.mineralised_support:.1f} of it on mineralised intervals: a precision of "
        f"{fit.precision:.3f} against a base rate of {fit.base_rate:.3f} over all the "
        "intervals; every hold-out fold refits it from the holes it keeps."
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
    from mining_pipeline.core.interpretation.target_model import (
        build_realisations,
        persistence_rule,
        target_regions,
        undecided_regions,
    )

    out = ctx.stage(f"05_targets{label}") if write else ctx.output
    spec = ctx.spec["targets"]
    rule = persistence_rule(spec)
    bar = float(spec["persistence_threshold"])
    # The target volumes the designs are searched in are drawn with enough realisations to
    # decide a cell near the bar (the processing standard's rule); a hold-out fold asks for its
    # own count, since it scores the persistence along a withheld hole and outlines no volume.
    count = (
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
    sources, fits = calibrated_sources(
        [*shared.fixed, *drilled],
        sources_spec,
        shared.intervals,
        shared.cells,
        exclude_holes=exclude_holes,
        measured=measured,
        below=shared.below,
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
    undecided = undecided_regions(
        model, persistence_threshold=bar, minimum_cells=int(spec["minimum_cells"]), rule=rule
    )
    undecided.to_csv(out / "Undecided_Regions.csv", index=False)
    lower, upper = rule.bounds(model.persistence, model.count)
    np.savez_compressed(
        out / "Target_Model.npz",
        persistence=model.persistence.astype(np.float32),
        persistence_lower=lower.astype(np.float32),
        persistence_upper=upper.astype(np.float32),
        realisations=np.int64(model.count),
        belief=model.belief_mean.astype(np.float32),
        plausibility=model.plausibility_mean.astype(np.float32),
        conflict=model.conflict_mean.astype(np.float32),
        origin=np.asarray(grid.origin),
        cell=grid.cell,
        shape=np.asarray(grid.shape),
    )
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
        "reliability_fits": [fit.as_record() for fit in fits],
        "attainable_belief": attainable,
        "attainable_basis": "The largest target mass each source committed in any cell of any realisation, against the belief cutoff: a source below the cutoff can only make a target together with others.",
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


#: What a realisation's interpretation group names once the realisations carry deposit types.
TYPE_GROUPS = (
    "Each realisation's interpretation group names its deposit type first, then the reading of "
    "each source that weighs competing readings, so a hole's information gain is about the "
    "deposit type as well as the readings."
)


def _realisation_types(
    ctx: Context, out: Path, model, regions, sources, link, *, minimum_cells: int, note: bool
) -> dict[str, Any]:
    """Each realisation's deposit type, interpretation group, option of every source and
    deposit, and whether it holds the target in each target volume and what that is worth
    there (``Realisations.csv``), with the summary the run records of them.

    The deposits are drawn from a generator of their own, so they change no other draw of the
    run. Where a linked source's own declared reading shares stand apart from what the types
    draw (they are not read), a run note says so."""

    from mining_pipeline.core.interpretation.deposit_type_link import (
        HELD_RULE,
        VALUE_RULE,
        held_in_regions,
        realisation_deposits,
    )

    names = model.deposit_types
    kinds = model.deposit_type
    deposits = realisation_deposits(
        kinds, names, link.valuations, np.random.default_rng((ctx.seed, 81))
    )
    table = pd.DataFrame(
        {
            "realisation": np.arange(model.count),
            "deposit_type": deposits["deposit_type"],
            "group": [model.group_names[g] for g in model.groups],
            **{
                f"option_{source.name}": [source.option_labels[k] for k in model.draws[source.name]]
                for source in sources
            },
        }
    )
    table = pd.concat([table, deposits.drop(columns="deposit_type")], axis=1)
    value = deposits["value_usd"].to_numpy(float)
    weights = model.weights
    held = {}
    for region, flags in held_in_regions(model.target, regions, minimum_cells).items():
        worth = np.where(flags, value, 0.0)
        table[f"target_in_{region}"] = flags
        table[f"value_in_{region}_usd"] = worth
        held[region] = {
            "share_holding_target": float(weights @ flags),
            "share_holding_target_by_type": model.share_by_type(flags),
            "mean_value_usd": float(weights @ worth),
            "share_worth_more_than_nothing": float(weights @ (worth > 0)),
        }
    table.to_csv(out / "Realisations.csv", index=False)
    record = link.record()
    for source in sources:
        if source.name not in link.types.linked:
            continue
        labels = np.asarray(source.option_groups, dtype=object)
        declared = {
            group: float(np.asarray(source.option_weights)[labels == group].sum())
            for group in dict.fromkeys(source.option_groups)
        }
        drawn = record["sources"][source.name]["marginal"]
        record["sources"][source.name]["declared_shares"] = declared
        if note and max(abs(declared[g] - drawn.get(g, 0.0)) for g in declared) > 0.01:
            ctx.notes.append(
                f"The deposit-type link draws {source.name}'s readings by the deposit types, "
                f"{_shares(drawn)} over all realisations, where the specification declares "
                f"{_shares(declared)}; the declared shares are not read."
            )
    return {
        **record,
        "realisations_by_type": dict(
            zip(names, np.bincount(kinds, minlength=len(names)).tolist(), strict=True)
        ),
        "groups": TYPE_GROUPS,
        "group_names": list(model.group_names),
        "value_rule": VALUE_RULE,
        "held_rule": HELD_RULE,
        "regions": held,
        "file": "Realisations.csv",
    }


def _shares(shares: dict[str, float]) -> str:
    return ", ".join(f"{group} {share:.2f}" for group, share in shares.items())


# --------------------------------------------------------------------------- stage 6: designs


def _reading_note(reading: dict[str, Any]) -> str:
    """How the information gains read a logged bin, and where that came from, in words."""

    rates = (
        f"a bin inside a realisation's target logged mineralised with probability "
        f"{reading['on_target']:.3f} and any other bin with {reading['off_target']:.3f}"
    )
    if reading["target_reading"] != "fitted":
        return f"Information gains read {rates}. {reading['basis']}"
    estimated = (
        f"Information gains read {rates}, estimated on {reading['intervals']} withheld drilled "
        f"intervals ({reading['mineralised_intervals']} mineralised): "
        f"{reading['target_support_mineralised']:.1f} of {reading['target_support']:.1f} "
        f"intervals' worth inside the target and {reading['outside_support_mineralised']:.1f} "
        f"of {reading['outside_support']:.1f} outside it, each shrunk towards the declared "
        f"{reading['declared_on_target']:.3f} and {reading['declared_base_rate']:.3f} by "
        f"{reading['prior_count']:g} intervals."
    )
    if reading["worse_than_chance"]:
        return (
            f"{estimated} The target reads worse than chance, mineralised less often inside it "
            "than outside; the gains still measure how far the logs set the interpretations "
            "apart."
        )
    return (
        f"{estimated} The implied reliability is {reading['implied_reliability']:.3f} against "
        f"the declared {reading['declared_reliability']:g}."
    )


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
    channel,
    out: Path,
) -> pd.DataFrame:
    """Holes proposed outside the search (``designs.declared``), forecast as programme holes are.

    Each declared hole names the target region it is aimed at (``region_id``) and is scored on
    it as a searched design would be (:func:`planning.declared_design`), then over its plausible
    deviated paths, its predicted log and, with a grade model, its predicted grades. A hole whose
    region the run did not make is recorded with that reason instead. A declared hole's
    information gain is that of its log read through the run's ``channel``, estimated on the
    run's one stream, which no estimate uses up, and its deviated paths and grades are drawn
    from generators of its own, so declaring holes changes no other result of the run.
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
            seed=ctx.information_seed,
            channel=channel,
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
    ctx: Context,
    holes: HoleEvidence,
    targets: dict[str, Any],
    *,
    label: str = "",
    holdout: pd.DataFrame | None = None,
):
    """Complete trajectories searched per target region, ranked, and assembled into a programme.

    Every searched region's shape is recorded (``Target_Geometry.csv``): tabular regions carry
    a best-fit plane, from the realisations or declared by ``designs.geometry.plane``, and each
    design its crossing angle and true thickness. With a grade model, every design carries its
    predicted grades and each programme hole the intervals expected above each cutoff.

    Every information gain is that of the log a hole would read (``information.logging_channel``):
    how often a bin inside and outside a realisation's target is logged mineralised is estimated
    on the historical ``holdout`` table (``drill_holdout.holdout_predictions``) where it has a
    withheld interval, and declared in ``designs.search`` otherwise. ``Designs_Summary.json``
    records which, with the counts behind an estimate.
    """

    import geopandas as gpd

    from mining_pipeline.core.drilling.contracts import Rig, TrajectorySearch
    from mining_pipeline.core.drilling.information import logging_channel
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
    fraction = mineralised = None
    if holdout is not None and len(holdout):
        fraction = holdout["target_fraction_without_hole"].to_numpy(float)
        mineralised = holdout["mineralised"].to_numpy(bool)
    channel, reading = logging_channel(search, fraction, mineralised)
    ctx.notes.append(_reading_note(reading))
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
            seed=ctx.information_seed,
            channel=channel,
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
            channel=channel,
            out=out,
        )
    if not all_designs:
        _json(
            out / "Designs_Summary.json",
            {"designs": 0, "information": {"logging_channel": reading}, "notes": ctx.notes},
        )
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
    programme = select_programme(
        pooled, all_outcomes, model, search, seed=ctx.information_seed, channel=channel
    )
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
            "information": {
                "samples": search.information_samples,
                "logging_error": search.logging_error,
                "logging_channel": reading,
                "largest_standard_error_nats": float(pooled.information_gain_se_nats.max()),
                "basis": "A hole's predicted log is read bin by bin as a geologist and a laboratory would read it: the class, misread at the logging error, and whether the bin's analyses are mineralised, at the hit rate inside a realisation's target and at the base rate outside it (logging_channel). Every information gain of the run is estimated from the same sampled readings, so two designs differ by their paths and not by their draws; each gain is written with its standard error.",
            },
            "basis": "Hit fraction and interval quantiles are over the weighted plausible realisations and the declared drilling deviation; information gain is the mutual information between the competing interpretations and what the hole would log, its classes and which of its bins are mineralised. None is a probability of discovery.",
            "notes": ctx.notes,
        },
    )
    return {
        "programme": programme,
        "designs": pooled,
        "outcomes": all_outcomes,
        "coverage": coverage,
    }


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
    """Every file the specification reads, so a sealed run binds and hashes its real inputs.

    The invocation is bound through this, so a specification whose holes and drilled evidence
    disagree (:func:`check_drilled_evidence`) is refused before a run exists.
    """

    import glob

    def resolve(value) -> Path:
        return beside(value, base)

    check_drilled_evidence(spec)
    found: list[Path] = [
        resolve(spec[key]) for key in ("terrain", "boundary", "equipment") if key in spec
    ]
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
    found.extend(deposit_link_source_paths(spec, resolve))
    unique = list(dict.fromkeys(path.resolve() for path in found))
    missing = [str(path) for path in unique if not path.exists()]
    if missing:
        raise FileNotFoundError(f"drill calculation inputs are missing: {missing}")
    return unique
