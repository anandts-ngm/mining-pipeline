"""``interpretation.deposit-maps``: licence-wide maps of every deposit model a licence finds
plausible, cell by cell, from the evidence of its finished runs and the deposit catalogue's own
likelihoods.

The workflow only orchestrates. The runs are read as ``interpretation.deposit-hypotheses`` reads
them (``read_magnetics``, ``read_ip``, ``read_samples``, the mineral-systems rasters and the
classed maps), each cell's window is scored by ``core.interpretation.deposit_maps`` under the
evidence contract the area ranking scores by (``deposit_evidence``), every map is tested on
the drilled holes by ``core.interpretation.deposit_map_validation``, and the outputs are
written by ``products.deposit_maps``. Nothing is re-inverted.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.core.processing_standard import read_specification
from mining_pipeline.engine.workflows.deposit_hypotheses import EvidenceSpec

__all__ = ["OPERATION_ID", "DepositMapsSpec", "execute", "source_paths"]

OPERATION_ID = "interpretation.deposit-maps"


class _Block(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class GridChoice(_Block):
    """The map's cells and the window each cell's evidence is read over: a disc of
    ``window_radius_m`` about the cell centre, from ``depth_from_m`` below the ground down to
    the catalogue's ``area_depth_m`` of each kind of geophysical evidence."""

    cell_m: float = Field(gt=0)
    window_radius_m: float = Field(gt=0)
    depth_from_m: float = Field(default=0.0, ge=0)


class MineralisedCut(_Block):
    """The value (ppm) at or above which a drilled composite reaches the cut in one element."""

    ppm: float = Field(gt=0)
    basis: str = Field(min_length=1)


class ValidationChoice(_Block):
    """The cut a drilled composite reaches, per element (``mineralised``), the length of core
    along which composites must reach it for a hole to count (``minimum_intersection_m``, as
    the drill back-test's own; zero: a single composite), and the draws of each chance
    reference with their seed. ``basis`` gives the reasons for all of them."""

    mineralised: dict[str, MineralisedCut] = Field(min_length=1)
    # Judgement: where most holes hold a single composite at the cut, so that nearly every hole
    # counts and the test rests on the few that do not, a specification asks for an
    # intersection of at least this length instead, as the back-test does
    # (``backtest.BacktestSettings.minimum_intersection_m``).
    minimum_intersection_m: float = Field(default=0.0, ge=0)
    draws: int = Field(default=999, ge=19)
    seed: int = 0
    basis: str = Field(min_length=1)


class DepositMapsSpec(EvidenceSpec):
    """The native specification: what the deposit hypotheses read (:class:`EvidenceSpec`, read
    under the same settings), with the licence boundary the maps cover, the grid and window,
    the drilled cuts the maps are tested against, and the terrain whose hillshade lies under the
    sheets. The detail areas' own maps give the host rock of the cells inside them, and the
    sheets outline them."""

    boundary: str = Field(min_length=1)
    grid: GridChoice
    validation: ValidationChoice | None = None
    terrain: str | None = None


def source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """Every file the specification names: the licence's hypotheses with the catalogue and
    library behind them, the boundary, the detail areas, the maps, the terrain and the
    governance records."""

    from mining_pipeline.engine.workflows import deposit_hypotheses

    found = deposit_hypotheses.source_paths({**spec, "detail_areas": []}, base)
    found += [beside(item["path"], base) for item in spec.get("detail_areas", [])]
    found += [beside(spec[key], base) for key in ("boundary", "terrain") if spec.get(key)]
    return [path for path in dict.fromkeys(found) if path.exists()]


def _drilling(database_run: Path | None, validation: ValidationChoice | None, depth: tuple):
    """The drilled intervals the maps are tested on, the collars of their holes, and what was
    read: the database run's core pXRF on its reference scale, composited as the drill
    calculation composites its holes (``hole_evidence.database_evidence``, the code the drill
    back-test's composites come from), at the length and coverage the database run declared."""

    import pandas as pd

    from mining_pipeline.core.drilling.database_run import read_run
    from mining_pipeline.core.drilling.hole_evidence import database_evidence
    from mining_pipeline.core.interpretation import deposit_map_validation as check

    if database_run is None or validation is None:
        why = (
            "no drilling database was given for this licence"
            if database_run is None
            else "no cut was declared for the drilled composites to reach"
        )
        return pd.DataFrame(), pd.DataFrame(), None, {"read": False, "reason": why}
    database = read_run(Path(database_run))
    series = database.reference_series()
    if series is None:
        why = f"drilling database {database.run_id} holds no core pXRF on a reference scale"
        return pd.DataFrame(), pd.DataFrame(), database.run_id, {"read": False, "reason": why}
    cuts = {element: item.ppm for element, item in validation.mineralised.items()}
    collars = database.table("Collars")
    settings = database.native_spec()
    length = float(settings["composite_length_m"])
    holes = database_evidence(
        collars,
        pd.DataFrame(columns=["hole_id", "from_m", "to_m", "text"]),
        series,
        reference=str(database.reference),
        spacing=database.reading_spacing(),
        # The test asks only whether a composite reaches its cut, in ppm; the reliability every
        # analysis must carry to be composited weighs nothing here.
        elements=dict.fromkeys(cuts, {"unit": "ppm", "factor": 1.0, "reliability": 1.0}),
        source="core pXRF",
        rules=(),
        composite_length_m=length,
        minimum_coverage=float(settings["minimum_coverage"]),
    )
    intervals = check.drilled_intervals(
        collars, holes.composites, cuts, depth_from_m=depth[0], depth_to_m=depth[1]
    )
    reached = check.reaching(intervals, list(cuts), validation.minimum_intersection_m)
    record = {
        "read": True,
        "run": database.run_id,
        "reference_scale": database.reference,
        "composite_m": length,
        "holes": int(collars["hole_id"].nunique()),
        "holes_with_intervals": int(intervals["hole_id"].nunique()) if len(intervals) else 0,
        "intervals": int(len(intervals)),
        "intervals_reaching_cut": int(intervals[check.REACHES].fillna(False).sum()),
        "intervals_in_intersections": int(reached.fillna(False).to_numpy(bool).sum()),
        "minimum_intersection_m": validation.minimum_intersection_m,
        "depth_m": list(depth),
        "cuts": {element: item.model_dump() for element, item in validation.mineralised.items()},
        "basis": validation.basis,
    }
    if len(intervals):
        collars = collars[collars["hole_id"].astype(str).isin(set(intervals["hole_id"]))]
    else:
        collars = collars.iloc[:0]
    return intervals, collars, database.run_id, record


def execute(
    spec_path: Path,
    output: Path,
    *,
    assay_runs: Sequence[Path] = (),
    pxrf_runs: Sequence[Path] = (),
    mineral_systems_run: Path | None = None,
    magnetic_runs: Sequence[Path] = (),
    ip_volume_runs: Sequence[Path] = (),
    ip_runs: Sequence[Path] = (),
    database_run: Path | None = None,
) -> dict[str, Any]:
    """Map every deposit model of the licence over its grid, test the maps on the drilled
    holes, and write the outputs."""

    from mining_pipeline.core.interpretation import deposit_map_validation as check
    from mining_pipeline.core.interpretation import deposit_maps as maps
    from mining_pipeline.engine.workflows.deposit_hypotheses import assemble_evidence
    from mining_pipeline.engine.workflows.package_layers import package_lineage
    from mining_pipeline.products import deposit_maps as product

    evidence_runs = (assay_runs, pxrf_runs, mineral_systems_run, magnetic_runs, ip_volume_runs)
    if not any((*evidence_runs, ip_runs)):
        raise ValueError(f"{OPERATION_ID} needs at least one finished run")
    spec_path = Path(spec_path).resolve()
    base = spec_path.parent
    spec = DepositMapsSpec.model_validate(read_specification(spec_path, OPERATION_ID))
    found = assemble_evidence(
        spec,
        base,
        assay_runs=assay_runs,
        pxrf_runs=pxrf_runs,
        mineral_systems_run=mineral_systems_run,
        magnetic_runs=magnetic_runs,
        ip_volume_runs=ip_volume_runs,
        ip_runs=ip_runs,
    )
    compiled, areas, boundary, notes = found.compiled, found.areas, found.boundary, found.notes
    # A map reads the soils and rock chips only in the elements of some model's suite.
    suites = {element for elements in compiled.suites.values() for element in elements}
    samples, rocks = found.inputs.samples, found.inputs.rocks
    if samples is not None:
        samples = samples[samples["element"].isin(suites)].reset_index(drop=True)
    if rocks is not None:
        rocks = rocks[rocks["element"].isin(suites)].reset_index(drop=True)
    inputs = replace(found.inputs, samples=samples, rocks=rocks)
    grid = maps.MapGrid.over(boundary, spec.grid.cell_m, spec.epsg)
    minimum = compiled.cut("geochemistry", "minimum_samples")
    reach = {
        **maps.surface_reach(samples, "soil", spec.grid.window_radius_m, minimum),
        **maps.surface_reach(rocks, "rock chip", spec.grid.window_radius_m, minimum),
    }
    for item in reach.values():
        if item.set_by == "station spacing":
            notes.append(
                f"{item.population} is read within {item.radius_m:.0f} m of each cell, where a "
                f"grid of its {item.spacing_m:.0f} m station spacing (the median distance to the "
                f"farthest of a station's {item.held} nearest) always holds {item.held}; the "
                f"map's window is {spec.grid.window_radius_m:g} m"
            )
    cells = maps.evaluate(
        grid,
        inputs,
        compiled,
        radius_m=spec.grid.window_radius_m,
        depth_from_m=spec.grid.depth_from_m,
        areas=areas,
        reach=reach,
    )
    scores = maps.decompose(compiled, cells)
    depth = (spec.grid.depth_from_m, compiled.cut("magnetic", "area_depth_m"))
    intervals, collars, database_id, drilling = _drilling(database_run, spec.validation, depth)
    cuts = list(spec.validation.mineralised) if spec.validation is not None else []
    minimum = spec.validation.minimum_intersection_m if spec.validation is not None else 0.0
    validation = (
        check.validate(
            scores,
            grid,
            intervals,
            {
                key: compiled.catalogue.models[key].commodities
                for key in compiled.model.keys
                if key != compiled.barren
            },
            cuts=cuts,
            minimum_intersection_m=minimum,
            composite_m=drilling.get("composite_m"),
            domains=check.evaluation_domains(
                collars,
                depth_from_m=depth[0],
                depth_to_m=depth[1],
                composite_m=float(drilling["composite_m"]),
            ),
            draws=spec.validation.draws if spec.validation else 999,
            seed=spec.validation.seed if spec.validation else 0,
        )
        if len(intervals) and spec.validation is not None
        else {"results": [], "holes": [], "reason": drilling["reason"] if not drilling["read"]
              else "no drilled interval lies within the map's depth with a judged reading"}
    )  # fmt: skip
    runs = [
        Path(run)
        for run in (
            *assay_runs,
            *pxrf_runs,
            *([mineral_systems_run] if mineral_systems_run else []),
            *magnetic_runs,
            *ip_volume_runs,
            *ip_runs,
            *([database_run] if database_run else []),
        )
    ]
    own = [spec_path, *source_paths(spec.model_dump(exclude={"provenance"}), base)]
    return product.write_maps(
        Path(output),
        spec=spec,
        compiled=compiled,
        grid=grid,
        scores=scores,
        levels=found.surface.levels,
        boundary=boundary,
        areas=areas,
        terrain=beside(spec.terrain, base) if spec.terrain else None,
        collars=collars,
        validation=validation,
        provenance=package_lineage(spec, base, runs, own),
        record={
            "specification": str(spec_path),
            "magnetic_models": found.magnetic_facts,
            "ip_models": found.ip_facts,
            "evidence_settings": spec.evidence_settings(),
            "populations": found.surface.populations,
            "mineral_systems_run": str(mineral_systems_run) if mineral_systems_run else None,
            "database_run": database_id,
            "drilling": drilling,
            "geology": [item.title for item in found.layers],
            "boundary": found.boundary_record,
            "surface_reach": [item.record() for item in reach.values()],
            "notes": notes,
        },
    )
