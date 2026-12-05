"""``interpretation.deposit-maps``: licence-wide maps of every deposit model a licence finds
plausible, cell by cell, from the evidence of its finished runs and the deposit catalogue's own
likelihoods.

The workflow only orchestrates. The runs are read as ``interpretation.deposit-hypotheses`` reads
them (``read_magnetics``, ``read_ip``, ``read_samples``, the mineral-systems rasters and the
classed maps), each cell's window is scored by ``core.interpretation.deposit_maps``, the
satellite systems' reliabilities are fitted and every map tested on the drilled holes by
``core.interpretation.deposit_map_validation``, and the outputs are written by
``products.deposit_maps``. Nothing is re-inverted.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.core.interpretation.deposit_sources import RockUnits
from mining_pipeline.core.processing_standard import read_specification
from mining_pipeline.engine.workflows.deposit_hypotheses import MagneticChoice, PopulationChoice
from mining_pipeline.products import geology_map, sheet_package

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


class MagneticGridChoice(_Block):
    """The 2-D grid of a ``magnetics.process`` run read where no inverted model observes a
    window: its ``quantity`` and ``scope``. The tilt and its relatives are not offered: they
    divide out the field's strength, so their upper percentile says nothing of how much
    magnetite lies under a window."""

    quantity: Literal["analytic_signal", "reduced_to_pole"]
    scope: Literal["merged", "airborne", "ground"] = "merged"


class SatelliteChoice(_Block):
    """The prior of the satellite systems' reliabilities: the ``reliability`` the fit is shrunk
    towards and its strength in drilled intervals (``fit_prior_count``), as a drill
    calculation's satellite source declares them, with their basis."""

    reliability: float = Field(ge=0, le=1)
    fit_prior_count: float = Field(ge=0)
    basis: str = Field(min_length=1)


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


class DepositMapsSpec(_Block):
    """The native specification: the licence's hypotheses, its boundary (``boundary``, and
    ``boundary_layer`` naming its polygon layer where the file holds several; the file's first
    layer, reprojected to ``epsg``, where omitted), the detail areas (whose own maps give the host rock of
    the cells inside them, and which the sheets outline), the maps and the table classing their
    units, the magnetic models and grid and the surface populations read, the grid and window,
    the satellite systems' prior reliability, the drilled cuts the maps are tested against, the
    terrain whose hillshade lies under the sheets, and ``archive_root`` and ``provenance`` for
    the Sources."""

    project: str = Field(min_length=1)
    epsg: int
    hypotheses: str = Field(min_length=1)
    boundary: str = Field(min_length=1)
    boundary_layer: str | None = None
    detail_areas: tuple[sheet_package.AreaOutline, ...] = ()
    geology: tuple[geology_map.GeologyMap, ...] = ()
    rock_units: RockUnits | None = None
    magnetics: MagneticChoice | None = None
    magnetic_grid: MagneticGridChoice | None = None
    geochemistry: PopulationChoice | None = None
    grid: GridChoice
    satellite: SatelliteChoice | None = None
    validation: ValidationChoice | None = None
    terrain: str | None = None
    archive_root: str | None = None
    provenance: tuple[sheet_package.ProvenanceRegister, ...] = ()
    standard_exceptions: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _maps_are_classed(self):
        if self.geology and self.rock_units is None:
            raise ValueError("declared geological maps need the rock_units table to class them")
        geology_map.check_areas(self.geology, [area.name for area in self.detail_areas])
        return self


def source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """Every file the specification names: the licence's hypotheses with the catalogue and
    library behind them, the boundary, the detail areas, the maps, the terrain and the
    governance records."""

    from mining_pipeline.engine.workflows import deposit_hypotheses

    found = deposit_hypotheses.source_paths({**spec, "detail_areas": []}, base)
    found += [beside(item["path"], base) for item in spec.get("detail_areas", [])]
    found += [beside(spec[key], base) for key in ("boundary", "terrain") if spec.get(key)]
    return [path for path in dict.fromkeys(found) if path.exists()]


def _magnetic_grid(run: Path, choice: MagneticGridChoice, epsg: int, notes: list[str]):
    """The declared grid of a ``magnetics.process`` run as ground-level magnetic cells, its
    interpolated cells (the merged field's inferred mask) left unknown, with its record."""

    import rasterio
    from pyproj import CRS

    from mining_pipeline.core.interpretation.deposit_maps import grid_cells
    from mining_pipeline.products.magnetics_run import read_run

    magnetics = read_run(Path(run), epsg)
    path = magnetics.grids.get(choice.scope, {}).get(choice.quantity)
    if path is None:
        raise ValueError(
            f"{magnetics.run_id} holds no {choice.scope} {choice.quantity} grid; it holds "
            f"{ {scope: sorted(found) for scope, found in magnetics.grids.items()} }"
        )
    with rasterio.open(path) as source:
        if CRS.from_user_input(source.crs) != CRS.from_epsg(epsg):
            raise ValueError(f"{path} is not in EPSG:{epsg}")
        values = source.read(1, masked=True).filled(np.nan).astype(float)
        transform = source.transform
    supported = np.isfinite(values)
    if choice.scope == "merged" and magnetics.inferred_mask is not None:
        with rasterio.open(magnetics.inferred_mask) as mask:
            if mask.shape != values.shape or mask.transform != transform:
                raise ValueError(f"{magnetics.inferred_mask.name} is not on the grid of {path}")
            inferred = mask.read(1) == 1
        supported &= ~inferred
        notes.append(
            f"{magnetics.run_id}: {int(inferred.sum())} cells of its {choice.quantity} grid "
            "are interpolated between distant readings and read as unknown"
        )
    label = f"{magnetics.run_id}:{choice.scope}:{choice.quantity}"
    record = {"run": magnetics.run_id, "path": str(path), **choice.model_dump()}
    return grid_cells(values, transform, supported, label), record


def _drilling(database_run: Path | None, validation: ValidationChoice | None, depth: tuple):
    """The drilled intervals the maps are tested on, the collars of their holes, and what was
    read: the database run's core pXRF on its reference scale, composited as the drill
    calculation composites its holes (``hole_evidence.database_evidence``, the code the drill
    back-test's composites come from), at the length and coverage the database run declared."""

    import pandas as pd

    from mining_pipeline.core.drilling.hole_evidence import database_evidence
    from mining_pipeline.core.interpretation import deposit_map_validation as check
    from mining_pipeline.products.drill_database_package import read_run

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
    magnetics_run: Path | None = None,
    database_run: Path | None = None,
) -> dict[str, Any]:
    """Map every deposit model of the licence over its grid, test the maps on the drilled
    holes, and write the outputs."""

    from shapely import force_2d

    from mining_pipeline.core.interpretation import deposit_evidence as evidence
    from mining_pipeline.core.interpretation import deposit_map_validation as check
    from mining_pipeline.core.interpretation import deposit_maps as maps
    from mining_pipeline.core.interpretation.deposit_models import load_licence
    from mining_pipeline.core.interpretation.deposit_sources import rock_units, system_rasters
    from mining_pipeline.core.spatial.vector_io import read_layer_in
    from mining_pipeline.engine.workflows.deposit_hypotheses import (
        licence_boundary,
        read_ip,
        read_magnetics,
        read_samples,
    )
    from mining_pipeline.engine.workflows.package_layers import package_lineage
    from mining_pipeline.products import deposit_maps as product

    evidence_runs = (assay_runs, pxrf_runs, mineral_systems_run, magnetic_runs, ip_volume_runs)
    if not any((*evidence_runs, ip_runs, magnetics_run)):
        raise ValueError(f"{OPERATION_ID} needs at least one finished run")
    spec_path = Path(spec_path).resolve()
    base = spec_path.parent
    spec = DepositMapsSpec.model_validate(read_specification(spec_path, OPERATION_ID))
    compiled = load_licence(beside(spec.hypotheses, base))
    notes: list[str] = []
    boundary, boundary_record = licence_boundary(
        beside(spec.boundary, base), spec.boundary_layer, spec.epsg
    )
    areas = [
        (
            item.name,
            force_2d(
                read_layer_in(
                    beside(item.path, base), item.layer, spec.epsg, feature=item.feature
                ).geometry.union_all()
            ),
        )
        for item in spec.detail_areas
    ]
    tags = spec.magnetics.models if spec.magnetics is not None else ("SCALAR",)
    magnetic, _bodies, magnetic_facts = read_magnetics(magnetic_runs, tags, notes)
    ip, _ip_bodies, ip_facts = read_ip(ip_volume_runs, ip_runs, spec.epsg, notes)
    samples, rocks, populations = read_samples(
        assay_runs, pxrf_runs, spec.geochemistry, compiled.kind_cuts("geochemistry"), notes
    )
    suites = {element for elements in compiled.suites.values() for element in elements}
    if samples is not None:
        samples = samples[samples["element"].isin(suites)].reset_index(drop=True)
    if rocks is not None:
        rocks = rocks[rocks["element"].isin(suites)].reset_index(drop=True)
    systems = (
        system_rasters(Path(mineral_systems_run), spec.epsg, list(compiled.systems))
        if mineral_systems_run is not None
        else {}
    )
    layers = geology_map.read_all(spec.geology, base, spec.epsg)
    geology = (
        rock_units([(item.title, item.area, item.units) for item in layers], spec.rock_units)
        if layers and spec.rock_units is not None
        else None
    )
    if geology is not None:
        compiled = evidence.barren_from_map(compiled, geology, within=boundary)
    grid_record = None
    magnetic_grid = None
    if magnetics_run is not None:
        if spec.magnetic_grid is None:
            raise ValueError("a magnetics_run is read through the specification's magnetic_grid")
        magnetic_grid, grid_record = _magnetic_grid(
            Path(magnetics_run), spec.magnetic_grid, spec.epsg, notes
        )
    inputs = evidence.EvidenceInputs(
        magnetic=magnetic,
        ip=ip,
        samples=samples,
        rocks=rocks,
        systems=systems,
        geology=geology,
        missing={
            "magnetic": "no magnetic model or grid observes the window",
            "ip": "no IP run was supplied",
            "resistivity": "no joint 3-D IP run was supplied",
            "geochemistry": "no soil population was read",
            "rock_geochemistry": "no rock-chip population was read",
            "mineral_system": "no mineral-systems run was supplied",
            "geology": "no geological map was declared",
        },
    )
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
        magnetic_grid=magnetic_grid,
        reach=reach,
    )
    scores = maps.decompose(compiled, cells)
    depth = (spec.grid.depth_from_m, compiled.cut("magnetic", "area_depth_m"))
    intervals, collars, database_id, drilling = _drilling(database_run, spec.validation, depth)
    cuts = list(spec.validation.mineralised) if spec.validation is not None else []
    minimum = spec.validation.minimum_intersection_m if spec.validation is not None else 0.0
    reached = check.reaching(intervals, cuts, minimum).to_numpy()
    supports = {
        system: check.system_support(
            raster, len(compiled.systems[system]), intervals["easting"], intervals["northing"]
        )
        for system, raster in systems.items()
    } if len(intervals) else {}  # fmt: skip

    def fitted(keep: np.ndarray) -> dict[str, float]:
        if spec.satellite is None or not supports:
            return {}
        found = check.fit_satellite(
            supports,
            reached,
            declared=spec.satellite.reliability,
            prior_count=spec.satellite.fit_prior_count,
            keep=keep,
        )
        return {system: record["weight"] for system, record in found.items()}

    satellite = _satellite_record(spec.satellite, systems, supports, reached, notes)
    reliabilities = {key: item["weight"] for key, item in satellite["systems"].items()}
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
            satellite=fitted if spec.satellite is not None else None,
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
            *([magnetics_run] if magnetics_run else []),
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
        reliabilities=reliabilities,
        boundary=boundary,
        areas=areas,
        terrain=beside(spec.terrain, base) if spec.terrain else None,
        collars=collars,
        validation=validation,
        provenance=package_lineage(spec, base, runs, own),
        record={
            "specification": str(spec_path),
            "magnetic_models": magnetic_facts,
            "magnetic_grid": grid_record,
            "ip_models": ip_facts,
            "populations": populations,
            "mineral_systems_run": str(mineral_systems_run) if mineral_systems_run else None,
            "database_run": database_id,
            "drilling": drilling,
            "satellite": satellite,
            "geology": [item.title for item in layers],
            "boundary": boundary_record,
            "surface_reach": [item.record() for item in reach.values()],
            "notes": notes,
        },
    )


def _satellite_record(choice, systems, supports, reached, notes: list[str]) -> dict[str, Any]:
    """How each satellite system enters the maps: its fit on every drilled interval and the
    weight it is read at, or why it is not read."""

    from mining_pipeline.core.interpretation import deposit_map_validation as check

    if not systems:
        return {"read": False, "reason": "no mineral-systems run was supplied", "systems": {}}
    if choice is None:
        notes.append(
            "the satellite systems are not read: the specification declares no prior "
            "reliability for them, and they enter a map only as a source fitted on drilled holes"
        )
        return {
            "read": False,
            "reason": "the specification declares no satellite reliability",
            "systems": {system: {"weight": 0.0, "tested": False} for system in systems},
        }
    if not supports:
        notes.append(
            "the satellite systems are not read: no drilled interval tests them, and they enter "
            "a map only as a source fitted on drilled holes"
        )
        return {
            "read": False,
            "reason": "no drilled interval to fit the systems' reliability on",
            "declared": choice.model_dump(),
            "systems": {system: {"weight": 0.0, "tested": False} for system in systems},
        }
    found = check.fit_satellite(
        supports,
        reached,
        declared=choice.reliability,
        prior_count=choice.fit_prior_count,
    )
    for system, item in found.items():
        if item["weight"] <= 0:
            notes.append(f"satellite {system} is not read: {item['reason']}")
    return {
        "read": any(item["weight"] > 0 for item in found.values()),
        "declared": choice.model_dump(),
        "systems": found,
    }
