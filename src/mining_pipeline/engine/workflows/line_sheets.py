"""``interpretation.line-sheets``: one sheet per DC/IP line stacking, on the line's chainage,
what the licence's finished runs hold under it.

The workflow only orchestrates. The runs are read by their own readers (``core.ip.package`` for
the 2.5-D lines and joint 3-D models, the body inventory for the 3-D magnetic models,
``products.magnetics_run`` for the field grids, the geochemistry package's readers for the soil
populations, judged as the deposit hypotheses judge them, ``products.geology_package`` for the
mapped structures, ``products.drill_database_package`` for the collars and
``products.deposit_hypotheses`` for the ranked areas and bodies); ``core.interpretation.
line_profiles`` places each along the line; ``products.line_sheets`` draws the sheets and writes
the package. Nothing is re-inverted or re-scored.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal, Self

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_validator

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.products import geology_map
from mining_pipeline.products.ip_package import DetailArea
from mining_pipeline.products.sheet_package import ProvenanceRegister

__all__ = ["LineSheetsSpec", "execute", "source_paths"]

#: The mapped traces marked where they cross a line. Contacts are the strip's own unit
#: boundaries, and form lines, foliation and joints are too dense along a line to read.
CROSSED_STRUCTURES = ("mapped fault", "mapped vein", "mapped dyke")
#: The grids of a magnetics run drawn as the field along a line, in the order they are drawn.
FIELD_GRIDS = ("residual_tmi", "reduced_to_pole")
#: A magnetics run's grid scopes, in the order one is taken where two cover a line equally.
GRID_SCOPES = ("merged", "ground", "airborne")
#: The step down each hole at which its trace is placed along the line.
HOLE_STEP_M = 2.0


class Corridor(BaseModel):
    """The ground either side of each line whose samples and drill traces its sheet draws."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    half_width_m: float = Field(gt=0)
    basis: str = Field(min_length=1)


class Soils(BaseModel):
    """The soil populations drawn (``assay/<id>`` or ``pxrf/<id>``) and their elements: the
    pathfinder suites of the ``models`` deposit models a line's area ranks first, or the
    ``elements`` declared. Each population is drawn with a marker of its own, so no more are
    declared than the sheets have markers."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    populations: tuple[str, ...] = Field(min_length=1)
    models: int = Field(2, ge=1)
    elements: tuple[str, ...] = ()
    basis: str = Field(min_length=1)

    @model_validator(mode="after")
    def one_marker_each(self) -> Self:
        from mining_pipeline.products.line_sheet_panels import POPULATION_MARKERS

        if len(set(self.populations)) != len(self.populations):
            raise ValueError(f"soils.populations names a population twice: {self.populations}")
        if len(self.populations) > len(POPULATION_MARKERS):
            raise ValueError(
                f"soils.populations declares {len(self.populations)} populations; the sheets "
                f"draw each with a marker of its own and have {len(POPULATION_MARKERS)}"
            )
        return self


class LineSheetsSpec(BaseModel):
    """The native specification: which lines are drawn and how, the soils and the maps.

    ``lines`` are drawn in the order given (every line of the runs where empty); a line's area is
    the declared ``detail_areas`` one naming it, else the one it crosses most, else the
    deposit-hypotheses run's area it crosses most. ``depth_m``, where given, is how far below a
    line's lowest ground its sections reach. ``hypotheses`` is the licence's deposit hypotheses
    file, whose catalogue gives the pathfinder suites and whose cuts judge the soils.
    ``archive_root`` and ``provenance`` are those of a package's Sources.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    project: str = Field(min_length=1)
    epsg: int
    boundary: str | None = None
    detail_areas: tuple[DetailArea, ...] = ()
    lines: tuple[str, ...] = ()
    corridor: Corridor
    depth_m: float | None = Field(None, gt=0)
    hypotheses: str | None = None
    soils: Soils | None = None
    magnetic_model: Literal["SCALAR", "MVI"] = "SCALAR"
    geology: tuple[geology_map.GeologyMap, ...] = ()
    archive_root: str | None = None
    provenance: tuple[ProvenanceRegister, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.soils is not None and self.hypotheses is None:
            raise ValueError("the soils are judged by the licence's hypotheses file: name it")
        geology_map.check_areas(self.geology, [area.name for area in self.detail_areas])
        return self


def source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """The files the specification names: the boundary, the detail areas, the maps, the
    licence's hypotheses with the catalogue and mineral-systems library behind them, and the
    governance records its Sources read."""

    from mining_pipeline.engine.workflows import deposit_hypotheses, package_layers

    if spec.get("hypotheses"):
        found = deposit_hypotheses.source_paths(spec, base)
    else:
        found = package_layers.source_paths(spec, base)
        found += [beside(item["path"], base) for item in spec.get("detail_areas", [])]
    return [path for path in dict.fromkeys(found) if path.exists()]


def _run_id(folder: Path) -> str:
    """The id of the run holding ``folder``: its run folder's name, else the folder after
    ``runs`` in its path, else the folder's own name."""

    from mining_pipeline.core.datasets.package_lineage import run_root

    root = run_root(Path(folder))
    if root is not None:
        return root.name
    parts = Path(folder).parts
    return parts[parts.index("runs") + 1] if "runs" in parts[:-1] else Path(folder).name


def _magnetics(runs: Sequence[Path], tag: str, epsg: int):
    """The 3-D magnetic models (``line_profiles.SectionModel``) of every inverted scope of the
    runs, and each run's field grids by scope; a run holding neither is refused."""

    from mining_pipeline.core.interpretation import body_inventory as inventory
    from mining_pipeline.core.interpretation.line_profiles import SectionModel
    from mining_pipeline.core.interpretation.target_table import block_models
    from mining_pipeline.products import magnetics_run

    models, grids = [], []
    for run in runs:
        run = Path(run)
        run_id = _run_id(run)
        scopes = block_models(run)
        for scope, paths, metadata in scopes:
            for model in inventory.magnetic_models(scope, paths, metadata):
                if model.tag != tag:
                    continue
                models.append(
                    SectionModel(
                        label=f"{run_id} {scope.removeprefix('block_')} {model.tag}",
                        path=model.path,
                        field=model.field,
                        doi_field=model.dois.get(model.judged) if model.judged else None,
                        doi_level=model.doi_threshold,
                        support=model.support,
                    )
                )
        held = sorted(run.glob(f"*{magnetics_run.MANIFEST_SUFFIX}"))
        if held:
            read = magnetics_run.read_run(run, epsg)
            for scope in GRID_SCOPES:
                found = {name: read.grids.get(scope, {}).get(name) for name in FIELD_GRIDS}
                found = {name: path for name, path in found.items() if path is not None}
                if found:
                    grids.append((f"{run_id} {scope} grid", found))
        if not scopes and not held:
            raise ValueError(f"{run_id} holds neither a magnetic model nor a magnetic grid")
    return models, grids


def _grids_for(station_line, start: float, end: float, grids):
    """The field grids of the scope covering most of the line, with their label."""

    from mining_pipeline.core.interpretation.line_profiles import grid_profile

    chainage = np.arange(start, end + 1.0, 2.5)
    east, north = station_line.xy(chainage)
    best, cover = ("", {}), 0.0
    for label, found in grids:
        values = grid_profile(next(iter(found.values())), east, north)
        share = float(np.isfinite(values).mean())
        if share > cover:
            best, cover = (label, found), share
    return best


def _pxrf_name(name: str) -> str:
    """A pXRF population's name on the sheets: its run's name with the medium the
    specification declares (``soils``) and the method where the name does not say them. A pXRF
    run may name a population by its area alone (``Urtiin Gol``), the words a laboratory
    population of the same soils is named by, so Nergui Undur's become ``Urtiin Gol soil,
    pXRF``; Nudengiin Khar's ``Soil (Olympus Vanta, Geochem 3-beam)`` takes only the method."""

    words = name.casefold()
    medium = "" if "soil" in words else " soil"
    method = "" if "pxrf" in words else ", pXRF"
    return f"{name}{medium}{method}"


def _soils(assay_runs, pxrf_runs, soils: Soils | None, compiled):
    """The declared soil populations' results judged against their fences, and the populations
    drawn with their names, in the order the specification declares them.

    A laboratory population is named as its run names it (``Urtiin Gol soil (SGS IC40A,
    IC40M and FAE303)``), a pXRF population as :func:`_pxrf_name` names it. Neither is ever
    named by its key (``assay/soil_2025``); the facts keep the keys."""

    from mining_pipeline.core.interpretation.deposit_sources import judged_samples
    from mining_pipeline.products.geochemistry_package import read_assay_run, read_pxrf_run

    if soils is None:
        return pd.DataFrame(), ()
    named = {p.key: (p, p.name) for run in assay_runs for p in read_assay_run(Path(run))}
    named |= {p.key: (p, _pxrf_name(p.name)) for run in pxrf_runs for p in read_pxrf_run(Path(run))}
    unknown = sorted(set(soils.populations) - set(named))
    if unknown:
        raise ValueError(f"the geochemistry runs hold no populations {unknown}")
    chosen = [named[key] for key in soils.populations]
    judged = judged_samples(
        [(p.key, p.values, p.fences) for p, _ in chosen], compiled.kind_cuts("geochemistry")
    )
    return judged, tuple((p.key, name) for p, name in chosen)


def _ranked(hypotheses, kind: str, target: str | None, barren: str | None) -> pd.DataFrame:
    """A target's models in their rank, each with its Bayes factor against barren ground (NaN
    for barren ground itself, the reference), as the hypotheses run reports them."""

    if hypotheses is None or target is None:
        return pd.DataFrame(columns=["model", "label", "rank", "bayes_factor"])
    rankings = hypotheses.rankings
    rows = rankings[(rankings["kind"] == kind) & (rankings["target"].astype(str) == target)]
    rows = rows.sort_values("rank")
    factors = hypotheses.bayes_factors(target, barren) if len(rows) and barren else {}
    return rows.assign(
        bayes_factor=[
            np.nan if key == barren else float(factors.get(key, np.nan))
            for key in rows["model"].astype(str)
        ]
    )


def _ranking(ranked: pd.DataFrame) -> list[tuple[int, str, float]]:
    """A ranking as the sheets name it: rank, model label and Bayes factor against barren
    ground (NaN for barren ground, the reference)."""

    return [
        (int(row["rank"]), str(row["label"]), float(row["bayes_factor"]))
        for row in ranked.to_dict("records")
    ]


def _elements(area, soils: Soils, compiled, hypotheses, measured) -> tuple[tuple[str, ...], str]:
    """The elements a line's soils are drawn for, and why: those declared, or the pathfinder
    suites of the deposit models its area ranks first (by the hypotheses run, else by the
    licence's priors), each taken where a declared population reports it."""

    if soils.elements:
        return tuple(soils.elements), f"as declared ({soils.basis})"
    ranked = _ranked(hypotheses, "area", area, None)
    if len(ranked):
        keys = list(ranked["model"].astype(str))
        source = f"the leading deposit models of {area} in run {hypotheses.run_id}"
    else:
        priors = compiled.licence.models
        keys = sorted(priors, key=lambda key: -float(priors[key].prior))
        source = "the licence's leading models by prior"
    chosen = [key for key in keys if compiled.suites.get(key)][: soils.models]
    elements = [
        element
        for element in dict.fromkeys(e for key in chosen for e in compiled.suites[key])
        if element in measured
    ]
    labels = [compiled.model.hypotheses[key]["label"] for key in chosen]
    return tuple(elements), f"the pathfinder suites of {', '.join(labels)} ({source})"


def _area_of(line, areas, hypotheses) -> str | None:
    """The declared area naming the line, else the declared area, then the hypotheses run's
    area, the line crosses for the longest stretch."""

    for name, _geometry, declared in areas:
        if line.line_id in declared:
            return name
    trace = line.trace
    for candidates in (
        [(name, geometry) for name, geometry, _ in areas],
        []
        if hypotheses is None
        else list(
            zip(hypotheses.areas["target"].astype(str), hypotheses.areas.geometry, strict=True)
        ),
    ):
        lengths = [(trace.intersection(geometry).length, name) for name, geometry in candidates]
        best = max(lengths, default=(0.0, None))
        if best[0] > 0:
            return best[1]
    return None


def _bodies(station_line, stretch, start, end, hypotheses, barren) -> pd.DataFrame:
    """The deposit-hypothesis bodies whose plan footprint the stretch crosses: one row per
    crossing with its chainage interval and depths, its leading deposit model and the next (the
    two highest-ranked models other than barren ground) with their Bayes factors against barren
    ground and ranks, and whether barren ground ranks first."""

    from mining_pipeline.core.interpretation.line_profiles import crossed_intervals

    if hypotheses is None or not len(hypotheses.bodies):
        return pd.DataFrame()
    bodies = hypotheses.bodies
    rows = []
    for body in bodies[bodies.intersects(stretch)].itertuples():
        ranked = _ranked(hypotheses, "body", str(body.target), barren)
        deposits = ranked[ranked["model"].astype(str) != barren]
        models: dict[str, Any] = {}
        for prefix, (_, row) in zip(("leading", "next"), deposits.head(2).iterrows(), strict=False):
            models |= {
                f"{prefix}_label": str(row["label"]),
                f"{prefix}_bayes_factor": float(row["bayes_factor"]),
                f"{prefix}_rank": int(row["rank"]),
            }
        for low, high in crossed_intervals(station_line, body.geometry, start, end):
            rows.append(
                {
                    "target": str(body.target),
                    "method": body.method,
                    "leading_label": None,
                    "next_label": None,
                    **models,
                    "barren_first": bool(len(ranked)) and str(ranked["model"].iloc[0]) == barren,
                    "depth_from_m": float(body.depth_from_m),
                    "depth_to_m": float(body.depth_to_m),
                    "from_m": low,
                    "to_m": high,
                    "footprint": body.geometry,
                }
            )
    return pd.DataFrame(rows)


def _geology_rows(station_line, start, end, layers, area):
    """Each map's units under the stretch: the area's own maps first, then the maps of no
    area, each where it holds a unit under the line."""

    from mining_pipeline.core.interpretation.line_profiles import unit_intervals

    own = [layer for layer in layers if area is not None and layer.area == area]
    shared = [layer for layer in layers if layer.area is None]
    rows = []
    for layer in [*own, *shared]:
        intervals = unit_intervals(station_line, layer.units, start, end)
        if len(intervals):
            rows.append((layer.title, intervals))
    return rows


def _holes(database_run):
    from mining_pipeline.core.drilling.model_check import hole_samples
    from mining_pipeline.products.drill_database_package import read_run

    if database_run is None:
        return pd.DataFrame(), None
    database = read_run(Path(database_run))
    collars = database.table("Collars")
    collars = collars.assign(hole_id=collars.hole_id.astype(str))
    return hole_samples(collars, HOLE_STEP_M), database.run_id


def execute(
    spec_path: Path,
    output: Path,
    *,
    ip_runs: Sequence[Path],
    ip_volume_runs: Sequence[Path] = (),
    magnetic_runs: Sequence[Path] = (),
    assay_runs: Sequence[Path] = (),
    pxrf_runs: Sequence[Path] = (),
    geology_run: Path | None = None,
    database_run: Path | None = None,
    hypotheses_run: Path | None = None,
) -> dict[str, Any]:
    """Draw one sheet per line of ``ip_runs`` into ``output`` with what the other runs hold
    under it."""

    from mining_pipeline.core.drilling.package_models import StationLine
    from mining_pipeline.core.interpretation import line_profiles
    from mining_pipeline.core.interpretation.deposit_models import load_licence
    from mining_pipeline.core.ip.package import read_runs, read_volumes
    from mining_pipeline.core.spatial.vector_io import read_layer_in
    from mining_pipeline.engine.workflows.package_layers import package_lineage
    from mining_pipeline.products import line_sheets
    from mining_pipeline.products.deposit_hypotheses import read_results
    from mining_pipeline.products.geology_package import read_structures
    from mining_pipeline.strict_json import load_json

    if not ip_runs:
        raise ValueError("interpretation.line-sheets needs at least one ip.process run in ip_runs")
    spec_path = Path(spec_path).resolve()
    base = spec_path.parent
    spec = LineSheetsSpec.model_validate(load_json(spec_path))
    if (assay_runs or pxrf_runs) and spec.soils is None:
        raise ValueError("geochemistry runs were given but the specification declares no soils")
    epsg = spec.epsg
    lines = read_runs([Path(run) for run in ip_runs], epsg)
    by_id = {line.line_id: line for line in lines}
    unknown = sorted(set(spec.lines) - set(by_id))
    if unknown:
        raise ValueError(f"the specification names lines no run inverted: {unknown}")
    if spec.lines:
        lines = [by_id[line_id] for line_id in spec.lines]
    volumes = [volume for run in ip_volume_runs for volume in read_volumes(Path(run))]
    models, grids = _magnetics(magnetic_runs, spec.magnetic_model, epsg)
    areas = [
        (
            area.name,
            read_layer_in(
                beside(area.path, base), area.layer, epsg, feature=area.feature
            ).geometry.union_all(),
            area.lines,
        )
        for area in spec.detail_areas
    ]
    compiled = load_licence(beside(spec.hypotheses, base)) if spec.hypotheses else None
    hypotheses = read_results(Path(hypotheses_run)) if hypotheses_run is not None else None
    barren = compiled.barren if compiled is not None else None
    if hypotheses is not None and barren is None:
        raise ValueError(
            "a deposit-hypotheses run is reported against barren ground, which the licence's "
            "hypotheses file names: declare it as hypotheses"
        )
    if hypotheses is not None and barren not in set(hypotheses.rankings["model"].astype(str)):
        raise ValueError(f"{hypotheses.run_id} ranks no {barren}, the licence's barren ground")
    judged, populations = _soils(assay_runs, pxrf_runs, spec.soils, compiled)
    measured = set(judged["element"]) if len(judged) else set()
    layers = geology_map.read_all(spec.geology, base, epsg)
    geology_id, traces = read_structures(geology_run, epsg) if geology_run else (None, None)
    if traces is not None:
        traces = traces[traces["source"].isin(CROSSED_STRUCTURES)].reset_index(drop=True)
    samples, database_id = _holes(database_run)
    half = spec.corridor.half_width_m
    sheets = []
    for line in lines:
        station_line = StationLine(line.stations)
        start, end = float(line.electrode_from), float(line.electrode_to)
        path = line_profiles.stretch(station_line, start, end)
        corridor = line_profiles.corridor(station_line, start, end, half)
        area = _area_of(line, areas, hypotheses)
        soils = pd.DataFrame()
        elements: tuple[str, ...] = ()
        basis = ""
        if len(judged):
            placed = line_profiles.inside_corridor(
                station_line, corridor, judged.easting, judged.northing
            )
            soils = pd.concat([judged.reset_index(drop=True), placed], axis=1)
            soils = soils[soils.inside].drop(columns="inside").reset_index(drop=True)
        if spec.soils is not None:
            elements, basis = _elements(area, spec.soils, compiled, hypotheses, measured)
        label, field_grids = _grids_for(station_line, start, end, grids) if grids else ("", {})
        sheets.append(
            line_sheets.LineSheet(
                line=line,
                area=area,
                corridor=corridor,
                volume=next((v for v in volumes if v.owns(line.line_id)), None),
                magnetic_models=tuple(models),
                magnetic_grids=field_grids,
                magnetic_grid_label=label,
                soils=soils,
                elements=elements,
                element_basis=basis,
                populations=populations,
                geology=_geology_rows(station_line, start, end, layers, area),
                structures=line_profiles.trace_crossings(station_line, traces, start, end)
                if traces is not None and len(traces)
                else pd.DataFrame(),
                bodies=_bodies(station_line, path, start, end, hypotheses, barren),
                ranking=_ranking(_ranked(hypotheses, "area", area, barren).head(3)),
                holes=line_profiles.hole_traces(station_line, corridor, samples)
                if len(samples)
                else pd.DataFrame(),
            )
        )
    boundary = (
        [
            g
            for g in read_layer_in(beside(spec.boundary, base), None, epsg).geometry
            if g is not None
        ]
        if spec.boundary
        else []
    )
    runs = [
        Path(run)
        for run in (
            *ip_runs,
            *ip_volume_runs,
            *magnetic_runs,
            *assay_runs,
            *pxrf_runs,
            *(item for item in (geology_run, database_run, hypotheses_run) if item is not None),
        )
    ]
    own = [spec_path, *source_paths(spec.model_dump(exclude={"provenance"}), base)]
    facts = line_sheets.write_package(
        sheets,
        Path(output),
        project=spec.project,
        epsg=epsg,
        corridor=(half, spec.corridor.basis),
        boundary=boundary,
        areas=[(name, geometry) for name, geometry, _ in areas],
        geology=layers,
        depth_m=spec.depth_m,
        runs={
            "ip": sorted({line.run_id for line in lines}),
            "joint_3d": sorted({volume.run_id for volume in volumes}),
            "magnetic_models": [model.label for model in models],
            "magnetic_grids": [label for label, _ in grids],
            "soils": [key for key, _ in populations],
            "geology": geology_id,
            "database": database_id,
            "hypotheses": hypotheses.run_id if hypotheses is not None else None,
        },
        provenance=package_lineage(spec, base, runs, own),
    )
    return {
        "lines": [item["line_id"] for item in facts["lines"]],
        "areas": {item["line_id"]: item["area"] for item in facts["lines"]},
        "package": f"package/{facts['pdf']}",
        "area_packages": {name: f"package/{pdf}" for name, pdf in facts["area_pdfs"].items()},
        "sheets": len(facts["lines"]),
        "qualification": line_sheets.QUALIFICATION,
    }
