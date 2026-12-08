"""``interpretation.scene``: the sealed runs of a licence in one offline 3-D view.

The workflow only orchestrates. It reads the presentation settings and the sealed runs, has
``products.licence_scene`` turn each run into layers the way the 2-D packages draw it
(``products.historical_holes`` the historical holes), and writes them through the shared scene
writer (``products.scene_compose``) with the drill logs drawn by ``engine.workflows.drill_logs``,
then writes what the view draws as an Open Mining Format file (``products.scene_omf``) for
Leapfrog and other OMF readers. Nothing of any run is recalculated.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal, Self

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.core.geology.trench_logs import TrenchLogSource
from mining_pipeline.core.processing_standard import read_specification
from mining_pipeline.products.geology_map import GeologyMap, check_areas
from mining_pipeline.products.sheet_package import AreaOutline

__all__ = ["SceneSpec", "execute", "source_paths"]

BASE_SCENE = "Scene_Base.json"
LOG_SPECIFICATION = "Scene_Drill_Logs.json"
FACTS = "Scene_Facts.json"
#: The note behind About where the view draws core pXRF tracks.
PXRF_TRACK_NOTE = (
    "Drilled holes are drawn in colours no data is drawn in: the current drilling's in neon "
    "magenta, the historical campaigns' in sage green. Core pXRF runs beside them as tracks of "
    "the database's composites, each in a class of its element's fixed scale "
    "(config/methodology/element_scales.json): the same classes and colours on every hole and "
    "every licence, from twice the element's crustal abundance to the low-end grade of a "
    "deposit type. Grey: below detection, its class not known. Hatched: read only by an "
    "instrument whose readings the database did not convert to the reference scale, shown as "
    "read and given no class. pXRF is screening grade; a class is not a grade."
)


class MagneticShell(BaseModel):
    """A magnetic model's shell the view lists: its quantity, its fixed level in SI and whether
    it is shown when the page opens, as every body the view lists is unless declared not."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    quantity: Literal["susceptibility", "mvi_amplitude"]
    level_si: float = Field(gt=0)
    shown: bool = True


class TrenchDimensions(BaseModel):
    """The dug depth and floor width a trench is drawn at where its log records none."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    depth_m: float = Field(default=1.0, gt=0)
    width_m: float = Field(default=1.0, gt=0)


class SceneSpec(BaseModel):
    """What the view draws beside its runs; every setting is presentation.

    ``terrain`` is the elevation raster the packages draw their hillshade from: the view's ground,
    its hillshade and the height every section and sample hangs from. ``boundary`` is the licence
    and ``areas`` the named outlines. ``elements`` are the surface sample elements drawn, the first
    shown when the page opens, and the elements a database's core pXRF is offered for as tracks
    on their fixed scales. ``margin_m`` widens the licence for the ground drawn around it.
    ``terrain_cells`` is the ground mesh's nodes along its longer side; without it the mesh takes
    the terrain raster's own cell (``scene_grid.terrain_grid``).
    ``magnetic_shells`` are the only shells of a magnetic model the view lists, each at a fixed
    level in SI, shown or hidden when the page opens (``licence_scene.magnetic_levels``); every
    other shell opens shown (``licence_scene.open_shells``).
    ``hidden_runs`` maps a pattern of run ids to the reason every shell of a run it matches opens
    hidden, whatever its level or quantity: a licence-wide model drawn over the area models of the
    same ground, for one, stays one click away rather than doubling them at opening.
    ``focus_area`` is the area the page opens on, the licence when none is named. A shell is drawn
    solid where its model's DOI index is at most the level its own inversion judged its depth of
    investigation at (``scene_models.recorded_doi_level``), cut there at the contouring grid's
    last sample inside (``solid_cut`` ``cells``, the default) or between the samples, as the model's
    values are read (``interpolated``, ``scene_solids.SOLID_CUTS``): the owner's choice of 23
    November 2026, the cut faces stepping with the grid in the first and sloping as the depth of
    investigation and the ground do in the second. ``translations`` maps a language
    the page offers (``mn``) to the project's own names in it. ``trench_logs`` are the dug
    trenches drawn as channels in the ground (``products.dug_trenches``), each at its log's depth
    and width, else at ``trench_dimensions``. The processing standard (``interpretation.scene``)
    sets the elements, the margin, the terrain cells, the magnetic shells and the trench
    dimensions; ``standard_exceptions`` names a licence's departures from it.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    project: str = Field(min_length=1)
    epsg: int
    terrain: str = Field(min_length=1)
    boundary: str = Field(min_length=1)
    areas: tuple[AreaOutline, ...] = ()
    geology: tuple[GeologyMap, ...] = ()
    elements: tuple[str, ...] = ("Cu", "Zn", "Pb", "Mo")
    margin_m: float = Field(default=500.0, ge=0)
    terrain_cells: int | None = Field(default=None, ge=16, le=1024)
    magnetic_shells: tuple[MagneticShell, ...] = (
        MagneticShell(quantity="susceptibility", level_si=0.01),
        MagneticShell(quantity="susceptibility", level_si=0.05),
        MagneticShell(quantity="mvi_amplitude", level_si=0.01),
    )
    title: str | None = None
    focus_area: str | None = None
    translations: dict[str, dict[str, str]] = Field(default_factory=dict)
    trench_logs: tuple[TrenchLogSource, ...] = ()
    trench_dimensions: TrenchDimensions = TrenchDimensions()
    hidden_runs: dict[str, str] = Field(default_factory=dict)
    solid_cut: Literal["cells", "interpolated"] = "cells"
    standard_exceptions: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _maps_name_declared_areas(self) -> Self:
        check_areas(self.geology, [area.name for area in self.areas])
        return self


def _run_id(folder: Path) -> str:
    parents = Path(folder).parents
    return (
        parents[2].name if len(parents) >= 3 and parents[1].name == "phases" else Path(folder).name
    )


def execute(
    spec_path: Path,
    output: Path,
    *,
    database_run: Path | None = None,
    magnetics_runs: Sequence[Path] = (),
    ip_runs: Sequence[Path] = (),
    ip_volume_runs: Sequence[Path] = (),
    assay_run: Path | None = None,
    pxrf_run: Path | None = None,
    model_check_run: Path | None = None,
    drill_specs: Sequence[Path] = (),
    historical_spec: Path | None = None,
    trenches: Path | None = None,
    trench_tables: Sequence[Path] = (),
    satellite_run: Path | None = None,
    mineral_systems_run: Path | None = None,
    zonation_run: Path | None = None,
    drill_runs: Sequence[Path] = (),
    hole_value_runs: Sequence[Path] = (),
    deposit_hypotheses_run: Path | None = None,
    deposit_maps_run: Path | None = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Draw the given sealed runs (their scientific folders) into one view in ``output``.

    ``historical_spec`` is a specification whose ``historical`` block
    (``historical_check.HistoricalHoles``, the one ``drilling.deposit-check`` reads) names a
    register of record and the drill specifications that place its holes: every hole of that
    register is drawn from it, placed as the deposit check places it
    (``historical_holes.register_holes``), and one no placement locates is listed as not drawn.
    ``drill_specs`` are drilling specifications whose historical holes and trench centre-lines
    are drawn where each places them (the first given wins a hole or trench two of them read),
    the holes of a register of record left to it; a hole located but never given a depth is
    drawn as its collar only.
    ``trenches`` is an end-point table of further trenches and ``trench_tables`` the folders of
    trench interval tables their logged zones are read from. ``drill_runs`` are finished drill
    calculations whose designed holes are drawn as proposed holes, and ``hole_value_runs`` the
    hole-value runs that class and rank them (``products.proposed_holes``); their programme
    trenches are cut into the ground at their designs' dimensions (``proposed_trenches``). The surveys a drill run valued are left
    to its drill package: the view proposes no survey (the owner's decision of 24 November
    2026).
    ``deposit_hypotheses_run`` draws the bodies a deposit-hypotheses run ranked and
    ``deposit_maps_run`` lays a deposit-maps run's rasters on the ground
    (``products.scene_deposits``). ``run_id`` is the view's own run, which the page names; a
    view drawn outside a run names its output folder.
    """

    from mining_pipeline.core.ip.package import read_runs
    from mining_pipeline.core.terrain import scene_grid
    from mining_pipeline.core.terrain.global_dem import declared_vertical_datum
    from mining_pipeline.core.terrain.terrain_sampling import SceneRasterTerrain
    from mining_pipeline.engine.workflows import drill_logs
    from mining_pipeline.products import (
        color_ramps,
        licence_scene,
        scene_compose,
        scene_omf,
        scene_sites,
    )
    from mining_pipeline.products import proposed_trenches as planned_trenches
    from mining_pipeline.products.historical_holes import drilled_history
    from mining_pipeline.products.proposed_holes import proposed_holes
    from mining_pipeline.products.scene_deposits import CROSSING_NOTE
    from mining_pipeline.products.sheet_package import safe_name

    spec_path = Path(spec_path).resolve()
    base = spec_path.parent
    spec = SceneSpec.model_validate(read_specification(spec_path, "interpretation.scene"))
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    terrain_path = beside(spec.terrain, base)
    terrain = SceneRasterTerrain(terrain_path, epsg=spec.epsg, fallback=np.nan)
    # The ground mesh has about one node per raster cell, not on the cell centres, so it reads
    # the raster between them: a node reading the cell it falls in would step at every cell edge.
    ground_mesh = SceneRasterTerrain(terrain_path, epsg=spec.epsg, fallback=np.nan, bilinear=True)
    boundary, areas, extent = _outlines(spec, base)

    images = _images(
        spec,
        base,
        terrain_path,
        extent,
        boundary,
        satellite_run=satellite_run,
        mineral_systems_run=mineral_systems_run,
        zonation_run=zonation_run,
        deposit_maps_run=deposit_maps_run,
    )
    drapes, hillshade, natural = images["drapes"], images["hillshade"], images["natural"]
    models = _models(
        magnetics_runs, ip_volume_runs, output, terrain, spec, areas, deposit_hypotheses_run
    )
    runs: dict[str, list[str]] = {"ip_lines": [], **models["runs"]}
    drapes += _tagged(models["grids"], "magnetics")
    licence_scene.open_drape(drapes)
    # Each drill programme's collar ground (scene_sites), hidden when the page opens.
    sites, site_facts = scene_sites.site_drapes(drill_runs, epsg=spec.epsg)
    drapes += _tagged(sites, "drilling")
    collar_rules = scene_sites.collar_rules(drill_runs)
    shells, absent = models["shells"], models["absent"]

    lines = read_runs([Path(run) for run in ip_runs], spec.epsg) if ip_runs else []
    textured: list[dict] = _ip_sections(lines, terrain, areas)
    runs["ip_lines"] = sorted({line.run_id for line in lines})
    populations, samples = _sample_layers(spec, terrain, areas, assay_run, pxrf_run)
    textured += samples

    # The page draws its ground as flat triangles between the nodes of a grid over its drapes,
    # coarser than the raster where the vertex cap coarsens it; the trenches are hung from that
    # same ground, made once here and given to the page, so their walls meet it at the lip.
    ground_grid = (
        scene_compose.scene_terrain(
            ground_mesh, drapes, {}, terrain_path.name, cells=spec.terrain_cells
        )
        if drapes
        else None
    )
    drawn_ground = scene_grid.drawn_ground(ground_grid) if ground_grid else ground_mesh
    dug = _dug_trenches(spec, base, drawn_ground, areas)
    textured += dug["layers"]
    history = drilled_history(
        historical_spec, drill_specs, epsg=spec.epsg, terrain=terrain, extent=extent
    )
    historical, register = history["holes"], history["register"]
    collars_only = history["collars_only"]
    proposed, proposals = proposed_holes(
        drill_runs, hole_value_runs, epsg=spec.epsg, areas=areas, terrain=terrain
    )
    planned, planned_runs = planned_trenches.proposed_trenches(drill_runs, hole_value_runs)
    planned_channels, planned_facts = planned_trenches.trench_channels(planned, drawn_ground, areas)
    _trench_crossings(planned_channels, deposit_hypotheses_run, models["deposits"], drawn_ground)
    textured += planned_channels
    trench_channels, channel_facts = _historical_trenches(
        spec, history["supports"], trenches, trench_tables, drawn_ground, areas, extent
    )
    textured += trench_channels
    overlays = _overlays(
        areas, lines, [*images["overlays"], *_tagged(models["contours"], "magnetics")]
    )
    focus_areas = _focus_areas(spec, extent, areas, terrain)
    stem = safe_name(spec.project, "Licence")
    html = output / f"{stem}_3D_View.html"
    ground = terrain(np.linspace(extent[0], extent[2], 64), np.linspace(extent[1], extent[3], 64))
    ground = ground[np.isfinite(ground)]
    title = spec.title or f"{spec.project}: 3-D view"
    notes = _notes(
        terrain_path,
        historical=any(
            not hole.get("collar_only") and hole["id"] not in (register or {}).get("origin", {})
            for hole in historical
        ),
        register=register["register"] if register and register["origin"] else None,
        collars_only=bool(collars_only),
        trenches=bool(trench_channels),
        remote=satellite_run is not None or mineral_systems_run is not None,
        zonation=zonation_run is not None,
        deposit_maps=deposit_maps_run is not None,
        hillshade=hillshade,
    )
    notes += _not_drawn_notes(register)
    notes += _proposal_notes(proposed, proposals, planned_runs) + models["notes"]
    notes += dug["notes"]
    if sites:
        notes.append(scene_sites.SITES_NOTE)
    layers: dict[str, Any] = {
        "project_name": spec.project,
        "run_id": run_id or _run_id(output),
        "epsg": spec.epsg,
        "bodies": models["bodies"],
        "models": models["models"],
        "surface_rgb": None,
        "ground_opacity_over_solids": licence_scene.GROUND_OPACITY_OVER_SOLIDS,
        "drillholes": proposed,
        "collar_rules": collar_rules,
        "absent_shells": absent,
        "surface_extent": None,
        "surface_elevation_m": float(np.median(ground)) if ground.size else 0.0,
        "boundary": boundary,
        "status": "sealed runs drawn; nothing recalculated",
        "overlays": overlays,
        "terrain_of": ground_mesh,
        "ground": ground_grid,
        "terrain_name": terrain_path.name,
        "terrain_cells": spec.terrain_cells,
        "vertical_datum": declared_vertical_datum(terrain_path),
        "method": "licence",
        "scene_notes": notes,
        "drapes": _placed(drapes, areas),
        "textured": textured,
        "geology": modelled_faults(drill_runs),
        "title": title,
        "focus_areas": focus_areas,
        "initial_focus": _focus(spec.focus_area, focus_areas),
        "translations": spec.translations,
    }
    holes, channels, pxrf = 0, 0, None
    crossings_of = _crossings_of(deposit_hypotheses_run, models["deposits"])
    crossings = crossings_of(proposed) if crossings_of is not None else {}
    for hole in proposed:
        if crossings.get(str(hole["id"])):
            hole["deposit_crossings"] = crossings[str(hole["id"])]
    if database_run is not None or historical:
        specification, pxrf, drilled = _log_specification(
            Path(database_run) if database_run is not None else None,
            model_check_run,
            output,
            spec.elements,
            epsg=spec.epsg,
            historical=(historical, history["logs"]),
            areas=areas,
            crossings_of=crossings_of,
        )
        crossings = {**crossings, **drilled}
        if pxrf["offered"]:
            layers["scene_notes"] = [*layers["scene_notes"], PXRF_TRACK_NOTE]
        if crossings:
            layers["scene_notes"] = [*layers["scene_notes"], CROSSING_NOTE]
        scene_compose.write_scene_html(output, stem, filename=BASE_SCENE, **layers)
        report = drill_logs.execute(output / BASE_SCENE, html, specification=specification)
        # The report counts the page's proposed holes too, which the facts count apart.
        holes, channels = report["holes"] - len(proposed), report["channels"]
    else:
        if crossings:
            layers["scene_notes"] = [*layers["scene_notes"], CROSSING_NOTE]
        scene_compose.write_scene_html(output, stem, filename=html.name, **layers)
    omf_file = html.with_suffix(".omf")
    omf_elements = scene_omf.write_scene_omf(
        html,
        omf_file,
        terrain=terrain,
        lines=lines,
        populations=populations,
        elements=spec.elements,
    )
    facts = {
        "project": spec.project,
        "title": title,
        "epsg": spec.epsg,
        "colour_standard": color_ramps.STYLE_VERSION,
        "shell_scales": {
            name: dict(vars(scale)) for name, scale in color_ramps.SHELL_SCALES.items()
        },
        "terrain": str(terrain_path),
        "vertical_datum": layers["vertical_datum"],
        "html": html.name,
        "html_bytes": html.stat().st_size,
        "omf": omf_file.name,
        "omf_bytes": omf_file.stat().st_size,
        "omf_elements": omf_elements,
        "runs": {
            **runs,
            "database": _run_id(database_run) if database_run is not None else None,
            "assays": _run_id(assay_run) if assay_run is not None else None,
            "pxrf": _run_id(pxrf_run) if pxrf_run is not None else None,
            "model_check": _run_id(model_check_run) if model_check_run is not None else None,
            **images["runs"],
            "drill": [item["run"] for item in proposals],
            "hole_value": [_run_id(run) for run in hole_value_runs],
        },
        "proposed_holes": proposals,
        "proposed_trenches": planned_runs,
        "proposed_trench_channels": planned_facts,
        "collar_ground": site_facts,
        "collar_rules": collar_rules,
        "dug_trenches": dug["facts"],
        "deposit_crossings": crossings,
        "hidden_runs": _hidden_runs(spec, shells),
        "natural_colour": natural["selection"] if natural is not None else None,
        **models["facts"],
        "historical": _historical_facts(drill_specs, history, channel_facts, trenches),
        "layers": {
            "shells": len(shells),
            "magnetic_levels_absent": absent,
            **models["layers"],
            "drapes": [drape["name"] for drape in drapes],
            "ground_images": _ground_images(drapes),
            "ground_images_with_values": [
                drape["name"] for drape in drapes if isinstance(drape.get("values"), dict)
            ],
            "sections": sum(record["group"].startswith("IP sections") for record in textured),
            "sample_layers": sum(
                record["group"].startswith("Surface samples") for record in textured
            ),
            "overlays": list(dict.fromkeys(overlay["name"] for overlay in overlays)),
            "holes": holes,
            "log_channels": channels,
            "pxrf_tracks": pxrf,
            "historical_holes": len(historical) - len(collars_only),
            "historical_collars_without_depth": len(collars_only),
            "proposed_holes": len(proposed),
            "proposed_trenches": len(planned_channels),
            "trenches": len(trench_channels),
            "dug_trenches": len(dug["layers"]) - len((dug["facts"] or {}).get("one_chainage", [])),
            "dug_trenches_one_chainage": len((dug["facts"] or {}).get("one_chainage", [])),
            "deposit_crossings": sum(len(items) for items in crossings.values()),
            "remote_sensing_drapes": sum(
                str(drape.get("group", "")).startswith(("Satellite", "Mineral systems"))
                for drape in drapes
            ),
        },
    }
    licence_scene.write_facts(output / FACTS, facts)
    return facts


def _historical_facts(drill_specs, history: dict[str, Any], channels, trenches) -> dict:
    """What the view records of the drilled history it drew (``history``,
    ``historical_holes.drilled_history``): the register of record and what became of its holes,
    the specifications read, the holes drawn on a path by the specification that placed each,
    those drawn as their collars only, the trenches drawn, each channel's dimensions and their
    source (``channels``, ``dug_trenches.historical_layers``), the trench table, and the notes."""

    historical, origin, register = history["holes"], history["origin"], history["register"]
    traced = [hole["id"] for hole in historical if not hole.get("collar_only")]
    collars = [hole["id"] for hole in historical if hole.get("collar_only")]
    record = None
    if register is not None:
        drawn = register["origin"]
        record = {
            "specification": register["specification"],
            "register_workbook": register["register"],
            "holes": sum(hole not in collars for hole in drawn),
            "collars_without_depth": [hole for hole in collars if hole in drawn],
            "not_placed": register["not_placed"],
            "unlisted_on_maps": register["unlisted_on_maps"],
        }
    return {
        "register_of_record": record,
        "specifications": [Path(path).name for path in drill_specs],
        "holes": len(traced),
        "holes_by_specification": {
            name: sum(origin[hole] == name for hole in traced)
            for name in dict.fromkeys(origin[hole] for hole in traced)
        },
        "collars_without_depth": {hole: origin[hole] for hole in collars},
        "trenches": [item["id"] for item in channels if item["drawn"]],
        "trench_channels": channels,
        "trench_table": Path(trenches).name if trenches is not None else None,
        "notes": history["notes"],
    }


def _outlines(
    spec: SceneSpec, base: Path
) -> tuple[Any, list[tuple[str, Any]], tuple[float, float, float, float]]:
    """The licence boundary, the named areas (``(name, outline)``, in the order declared) and
    the extent the view draws: the boundary's bounds widened by ``margin_m``."""

    from mining_pipeline.core.spatial.vector_io import read_layer_in

    boundary = read_layer_in(beside(spec.boundary, base), None, spec.epsg)
    areas = [
        (
            area.name,
            read_layer_in(
                beside(area.path, base), area.layer, spec.epsg, feature=area.feature
            ).geometry.union_all(),
        )
        for area in spec.areas
    ]
    west, south, east, north = boundary.total_bounds
    extent = (
        west - spec.margin_m,
        south - spec.margin_m,
        east + spec.margin_m,
        north + spec.margin_m,
    )
    return boundary, areas, extent


def _sample_layers(
    spec: SceneSpec, terrain, areas, assay_run: Path | None, pxrf_run: Path | None
) -> tuple[list, list[dict]]:
    """The surface sample populations of the assay and pXRF runs given, and their layers: each
    population's declared elements it holds, hidden when the page opens and placed in the area
    holding all its samples."""

    from mining_pipeline.products import licence_scene
    from mining_pipeline.products.geochemistry_package import read_assay_run, read_pxrf_run

    populations = []
    if assay_run is not None:
        populations += read_assay_run(Path(assay_run))
    if pxrf_run is not None:
        populations += read_pxrf_run(Path(pxrf_run))
    layers: list[dict] = []
    for population in populations:
        # An element the pXRF run's laboratory gate holds out is drawn nowhere.
        held = set(population.evidence.element)
        elements = [element for element in spec.elements if element in held]
        # The surface samples open hidden, each element one tick away in the Geochemistry list.
        layers += _tagged(
            licence_scene.geochemistry_layers(population, elements, terrain, visible=False),
            "geochemistry",
            licence_scene.layer_area(areas, within=_samples(population)),
        )
    return populations, layers


def _historical_trenches(
    spec: SceneSpec, supports, table: Path | None, tables: Sequence[Path], ground, areas, extent
) -> tuple[list[dict], list[dict]]:
    """The historical trenches inside ``extent`` (:func:`_trenches`) as channels cut into
    ``ground`` at the declared ``trench_dimensions``, their logged zones read from ``tables``,
    with each one's record (``dug_trenches.historical_layers``)."""

    from mining_pipeline.products import dug_trenches

    return dug_trenches.historical_layers(
        _trenches(supports, table, extent),
        tables,
        ground,
        areas=areas,
        depth_m=spec.trench_dimensions.depth_m,
        width_m=spec.trench_dimensions.width_m,
    )


def _overlays(areas, lines, extra: Sequence[dict]) -> list[dict]:
    """The outlines the page draws over the ground: the named areas and the IP lines and the
    ``extra`` outlines of the runs drawn, each tagged with its part of the layer list."""

    from mining_pipeline.products import licence_scene

    return [
        layer
        for layer in (
            *_tagged(
                [
                    licence_scene.area_overlay(areas),
                    licence_scene.line_overlay(lines),
                ],
                "context",
            ),
            *extra,
        )
        if layer is not None
    ]


def _not_drawn_notes(register: dict[str, Any] | None) -> list[str]:
    """The notes behind About on the register of record's holes not drawn: those no placement
    locates, and those its maps locate but no placement lists; none without a register."""

    notes = [
        f"Historical hole {hole} is in the register of record but is not drawn, since no "
        "placement locates it; Scene_Facts.json gives the reason."
        for hole in (register["not_placed"] if register else {})
    ]
    notes += [
        f"Historical hole {hole} is on the historical maps but is not drawn, since no placement "
        "lists it and no drilling specification's extent holds it; Scene_Facts.json gives the "
        "reason."
        for hole in (register["unlisted_on_maps"] if register else {})
    ]
    return notes


def _hidden_runs(spec: SceneSpec, shells: Sequence[dict]) -> dict[str, dict[str, Any]]:
    """Each ``hidden_runs`` pattern with its reason and the runs whose shells it hid when the
    page opens."""

    return {
        pattern: {
            "basis": basis,
            "runs": sorted(
                {
                    str(shell["run_id"])
                    for shell in shells
                    if shell.get("hidden_at_opening") == basis
                }
            ),
        }
        for pattern, basis in spec.hidden_runs.items()
    }


def _ground_images(drapes) -> list[dict]:
    """Each ground image's name, the area, group and run it is listed under where it records
    them, its pixels, cell, whether it is data or a picture, interpolation and whether it is a
    class image, as the view draws it, and what the status bar reads of the cell under the
    pointer (``cursor``): the cell's value where the image carries its values (``values``: their
    unit, encoding, the step they are read to and their range, ``scene_values.value_summary``),
    the class its colour keys for a class image, and for any other image only what it is. A
    surface the page draws from its values says how (``drawn_from_values``:
    ``scene_value_drape.drape_summary``)."""

    from mining_pipeline.products.scene_value_drape import drape_summary
    from mining_pipeline.products.scene_values import value_summary

    images = []
    for drape in drapes:
        image = {
            key: drape[key]
            for key in (
                "name",
                "area",
                "group",
                "run_id",
                "pixels",
                "cell_m",
                "image_kind",
                "interpolation",
                "classes",
            )
            if key in drape
        }
        values = value_summary(drape.get("values"))
        if values is not None:
            image["values"] = values
        drawn = drape_summary(drape)
        if drawn is not None:
            image["drawn_from_values"] = drawn
        image["cursor"] = (
            "value" if values is not None else "class" if drape.get("classes") else "image"
        )
        images.append(image)
    return images


def _notes(
    terrain: Path,
    *,
    historical: bool,
    trenches: bool,
    register: str | None = None,
    collars_only: bool = False,
    remote: bool,
    zonation: bool,
    deposit_maps: bool = False,
    hillshade: dict | None = None,
) -> list[str]:
    """The notes the page shows behind About, for what the view draws; ``hillshade`` is the
    view's hillshade drape, whose note is repeated here where it was shaded on blocks of cells."""

    from mining_pipeline.core.magnetics.isosurfaces import (
        CONTOUR_REFINE,
        TAUBIN_ITERATIONS,
        TAUBIN_PASS_BAND,
    )
    from mining_pipeline.products import color_ramps

    notes = [
        f"Ground and hillshade: {terrain.name}, the raster the 2-D packages draw on.",
        "Every ground image of data is drawn cell for cell, each pixel the value of the cell it "
        "shows and drawn close up by nearest pixel, never blended with its neighbours, at its "
        "source's own cells, except the deposit maps, the geochemical zonation's surfaces and "
        "the magnetic grids, whose cells are finer than what they resolve or which are "
        "interpolated surfaces already: as their packages draw them, they are drawn between the "
        "cells' centres up to the edge of the mapped cells (the owner's decisions of 2 December "
        "2026), from their values, each value interpolated linearly between the centres and only "
        "then coloured, so every colour drawn is its palette's, and contoured where they are "
        "drawn at their packages' levels, which a switch under the ground image turns off; their "
        "contours are outlines of their own too, hidden when the page opens. The hillshade, shaded on the terrain raster's own cells, and the "
        "satellite natural colour are pictures of the ground, not data, and are drawn "
        "bilinearly. A section is interpolated linearly between its model's cell centres for "
        "display (resistivity in log10); the values are the model's cells'. Ground images keep "
        "their legend's colours; Shade drapes by terrain, under Display, darkens them by the "
        "relief.",
        "Shell surfaces: a shell at a fixed level is contoured on its model as inverted and "
        "left as contoured; a shell at a percentile on its model smoothed by a Gaussian of one "
        f"cell, its surface then smoothed by {TAUBIN_ITERATIONS} Taubin iterations (pass band "
        f"{TAUBIN_PASS_BAND:g}). A shell and its solid inside the depth of investigation are "
        f"contoured on a grid {CONTOUR_REFINE} times finer than their model's cells, interpolated "
        "linearly between their centres, the solid smoothed as its shell is, so where the ground, "
        "the footprint, the core depth or the sensitivity floor ends a body both close at the "
        "face of the last cell they wrap; a shell its run contoured on its model's own cells "
        "closes at that cell's centre instead. Each shell's details say how its own surface was "
        "drawn.",
        "Colours follow the shared colour standard "
        f"{color_ramps.STYLE_VERSION}: every shell is coloured by its value on one fixed "
        "logarithmic scale for the whole view (susceptibility and magnetisation amplitude, "
        "striped, on the geophysics rainbow from 0.00001 to 0.1 SI; chargeability on plasma from "
        "1 to 100 mV/V; resistivity, and a conductor by its resistivity, on viridis from 1 to "
        "100,000 ohm m), in the lightness and strength of colour the deposit bodies share, and "
        "so is every IP section, unless Stretch each section, in the legend, draws each on its "
        "own stretch in its palette's full colour; magnetic field maps, sections and slices the "
        "geophysics rainbow, magnetic derivatives RdBu_r, and every concentration, the core "
        "pXRF classes too, YlOrRd.",
        "A section hangs below its line from the view's terrain in its shells' colours, its run's depth "
        "of investigation a black line across it. Shells are the bodies each run wrote. A joint 3-D IP model draws its "
        "chargeability shells and, apart from them, its conductors: conductivity (1000 divided by "
        "the resistivity, in mS/m) at or above its 90th and 97th percentiles over the ground "
        "every line speaks for, a line inverted for resistivity only included, solid where the "
        "resistivity's depth of investigation reaches; and its resistors, the resistivity in "
        "ohm m at or above its own 90th and 97th percentiles over the same ground, judged the "
        "same way; silicification and quartz veining can read resistive. Conductors and "
        "resistors are context, not deposit candidates, so they are hidden when the page opens "
        "and shown by their tick. Where a run records them, "
        "conductivity and "
        "resistivity are contoured on a logarithmic scale, and a cell the inversion held at a "
        "bound it was given (a resistivity floor or ceiling, the chargeability ceiling) is "
        "unknown and inside no shell.",
        "A joint 3-D IP model also draws its chargeable ground split by the resistivity around "
        "it: the chargeability at or above its chargeable threshold in the cells below the "
        "model's median resistivity (chargeable, conductive) and in those at or above it "
        "(chargeable, resistive), where both are resolved; both are shown when the page opens, "
        "as is every chargeability shell. Where a model's lines measured chargeability over two "
        "decay windows, each window's "
        "lines are fitted on their own on the one resistivity, and their shells are named by "
        "those lines and drawn at their own levels.",
    ]
    if register is not None:
        notes.append(
            f"The historical holes of the register of record, {register}, each stand where the "
            "drilling specification its placement names places it, on the nominal straight path "
            "that specification's calculation spreads its plausible positions around, collared "
            "on the view's terrain; their logs are the register's descriptions, each classed "
            "into the first rock unit whose word it holds, and their register analyses are "
            "shown in ppm."
        )
    if historical:
        notes.append(
            "Historical holes stand where their area's drilling specification places them, on "
            "the nominal straight path its calculation spreads their plausible positions around, "
            "collared on the view's terrain; their register analyses are shown in ppm."
        )
    if collars_only:
        notes.append(
            "A historical hole located on its map whose depth was never recorded is drawn as its "
            "collar only: a short post standing on the ground at the collar, named as any hole, "
            "with nothing drawn below the ground."
        )
    if trenches:
        notes.append(
            "Historical trenches are cut into the ground along the centre-lines or end points "
            "that place them, as wide and deep as their drawings state, else at the view's "
            "default, their walls in the colours of the zones their logs place along them by "
            "chainage from the first point."
        )
    if remote:
        notes.append(
            "Satellite layers are drawn as their run styles them, a quantity on the palette the "
            "colour standard now gives it; mineral-system and mineral-group maps in their "
            "package's class colours."
        )
    if zonation:
        notes.append(
            "Geochemical zonation: each soil population's proximity index and mapped P50 "
            "surfaces lie on the ground in the colours of the geochemistry package's zonation "
            "section, drawn between their cell centres, and their contours are outlines at the "
            "processing standard's levels, each named in its legend."
        )
    if deposit_maps:
        from mining_pipeline.products.scene_deposits import (
            DEPOSIT_MAPS_BETWEEN_NOTE,
            DEPOSIT_MAPS_NOTE,
        )

        notes += [DEPOSIT_MAPS_NOTE, DEPOSIT_MAPS_BETWEEN_NOTE]
    if hillshade is not None and int(hillshade.get("block_cells") or 1) > 1:
        notes.append(hillshade["legend"]["note"])
    return notes


def _images(
    spec: SceneSpec,
    base: Path,
    terrain: Path,
    extent,
    boundary,
    *,
    satellite_run: Path | None,
    mineral_systems_run: Path | None,
    zonation_run: Path | None,
    deposit_maps_run: Path | None,
) -> dict[str, Any]:
    """The view's ground images but the magnetic grids, each tagged with its part of the layer
    list: the hillshade and the declared geological maps, then the images of the satellite,
    mineral-systems, zonation and deposit-maps runs given (``drapes``); with the hillshade, the
    mineral-systems, zonation and deposit-maps runs' outlines (``overlays``), the natural-colour scene chosen and each of
    these runs' ids (``runs``)."""

    from mining_pipeline.products import licence_scene, scene_imagery
    from mining_pipeline.products.scene_deposits import deposit_map_drapes, deposit_map_outlines

    drapes = []
    hillshade = licence_scene.hillshade_drape(terrain, extent, spec.epsg)
    if hillshade is not None:
        drapes += _tagged([hillshade], "base")
    drapes += _tagged(scene_imagery.geology_drapes(spec.geology, base, spec.epsg, extent), "base")
    runs: dict[str, str | None] = {
        "satellite": None,
        "mineral_systems": None,
        "zonation": None,
        "deposit_maps": None,
    }
    overlays: list[dict] = []
    natural = None
    if satellite_run is not None:
        runs["satellite"] = _run_id(satellite_run)
        satellite, natural = _satellite(
            Path(satellite_run), runs["satellite"], spec, boundary, terrain
        )
        drapes += _tagged(satellite, "remote_sensing")
    if mineral_systems_run is not None:
        label = runs["mineral_systems"] = _run_id(mineral_systems_run)
        drapes += _tagged(
            scene_imagery.mineral_system_drapes(Path(mineral_systems_run), label),
            "remote_sensing",
        )
        overlays = _tagged(
            scene_imagery.mineral_system_overlays(Path(mineral_systems_run), label),
            "remote_sensing",
        )
    if zonation_run is not None:
        label = runs["zonation"] = _run_id(zonation_run)
        drapes += _tagged(scene_imagery.zonation_drapes(Path(zonation_run), label), "geochemistry")
        overlays += _tagged(
            scene_imagery.zonation_outlines(Path(zonation_run), label), "geochemistry"
        )
    if deposit_maps_run is not None:
        maps, runs["deposit_maps"] = deposit_map_drapes(Path(deposit_maps_run), spec.epsg)
        drapes += _tagged(maps, "targeting")
        overlays += _tagged(deposit_map_outlines(Path(deposit_maps_run), spec.epsg), "targeting")
    return {
        "drapes": drapes,
        "hillshade": hillshade,
        "overlays": overlays,
        "natural": natural,
        "runs": runs,
    }


def _satellite(
    run: Path, label: str, spec: SceneSpec, boundary, terrain: Path
) -> tuple[list[dict], dict | None]:
    """A satellite run's ground images: its Sentinel-2 natural-colour image shaded by the
    ``terrain`` and plain first, then every layer the run shows; and the natural-colour image
    with the record of the scene it chose."""

    from mining_pipeline.products import scene_imagery

    natural = scene_imagery.natural_colour_drape(
        run, label, spec.epsg, within=boundary, terrain=terrain
    )
    drapes = []
    if natural is not None:
        drapes = [
            natural["relief_shaded"],
            {k: v for k, v in natural.items() if k not in ("selection", "relief_shaded")},
        ]
    return drapes + scene_imagery.satellite_drapes(run, label, spec.epsg), natural


def _magnetics(
    runs: Sequence[Path], output: Path, terrain, spec: SceneSpec, areas
) -> tuple[list[dict], list[dict], list[dict], dict[str, dict[str, Any]]]:
    """The magnetics runs' shells, their 2-D grids as ground images, each placed in its area and
    grouped by its survey, a grid two runs wrote drawn once, each grid's contours as an outline
    layer, and each inversion scope with the quantities it modelled. A scope whose run drew no bodies is contoured here at its fixed levels
    and the view's (``licence_scene.model_shells``)."""

    from mining_pipeline.core.magnetics import bodies
    from mining_pipeline.products import licence_scene, scene_magnetic_drapes

    shells: list[dict] = []
    drapes: list[dict] = []
    outlines: list[tuple[dict, dict]] = []
    grids: set[str] = set()
    modelled: dict[str, dict[str, Any]] = {}
    levels_si = sorted({level.level_si for level in spec.magnetic_shells})
    for run in runs:
        run_id = _run_id(run)
        drapes += scene_magnetic_drapes.magnetic_field_drapes(
            Path(run), run_id, grids, areas, outlines=outlines
        )
        written = bodies.load_bodies(Path(run) / "inversion")
        drawn = {record["scope"] for record in written}
        for scope_dir in sorted(
            path for path in (Path(run) / "inversion").glob("*") if path.is_dir()
        ):
            if scope_dir.name not in drawn:
                written += licence_scene.model_shells(
                    scope_dir,
                    output / "Model_Shells" / run_id,
                    terrain,
                    spec.epsg,
                    levels_si=levels_si,
                )
        shells += _shells(written, run_id)
        modelled |= licence_scene.magnetic_models(Path(run), run_id, areas)
    drapes = _apart(drapes)
    # Each grid's contours are named after its image, under the heading the image takes.
    contours = []
    for image, layer in outlines:
        name = f"{image['group']} · {image['name']} · contours"
        contours.append(
            layer
            | {"name": name, "title": name, **({"area": image["area"]} if "area" in image else {})}
        )
    return shells, drapes, contours, modelled


def _apart(drapes: list[dict]) -> list[dict]:
    """The runs' ground images, each named by its quantity alone under a heading of its area and
    survey: where two runs' images would share a heading, each run's group also names its run,
    so that no two images of one heading share a name."""

    runs: dict[tuple[str | None, str], set[str]] = {}
    for drape in drapes:
        runs.setdefault((drape.get("area"), drape["group"]), set()).add(drape["run_id"])
    for drape in drapes:
        if len(runs[(drape.get("area"), drape["group"])]) > 1:
            drape["group"] = f"{drape['group']} · {drape['run_id']}"
    return drapes


def _ip_sections(lines: Sequence[Any], terrain, areas) -> list[dict]:
    """Each 2.5-D line's chargeability and resistivity curtains, tagged with its area.

    A curtain hangs only to the section's depth of investigation and a margin below it, as the IP
    package draws it: the deeper model is the reference model, and hung to the mesh's floor the
    curtains of neighbouring lines overlap as tall slabs."""

    from mining_pipeline.products import licence_scene
    from mining_pipeline.products.ip_section_display import crop, doi_window, line_section

    textured: list[dict] = []
    for line in lines:
        full = line_section(line)
        textured += _tagged(
            licence_scene.section_layers(
                line, crop(full, *doi_window(full)), terrain, visible=True
            ),
            "ip",
            licence_scene.layer_area(areas, declared=line.support.get("area"), trace=line.trace),
        )
    return textured


def _ip_volumes(runs: Sequence[Path]) -> list[dict]:
    """The shells of each joint 3-D IP run, each fit's headed by its lines
    (``licence_scene.name_fits``)."""

    from mining_pipeline.core.magnetics import bodies
    from mining_pipeline.products import licence_scene

    shells: list[dict] = []
    for run in runs:
        own = _shells(bodies.load_bodies(Path(run) / "inversion"), _run_id(run))
        licence_scene.name_fits(own, Path(run))
        shells += own
    return shells


def _opening_shells(
    shells: list[dict], spec: SceneSpec, modelled, areas, terrain, cells: list | None = None
) -> tuple[list[dict], list[dict], list[dict], list[str]]:
    """The shells the view lists, each with its solid inside its depth of investigation (a
    magnetic shell also with its part beyond it, which the page draws only on the reader's
    demand, the owner's decision of 4 December 2026) and opened or hidden as the view opens
    (``licence_scene.open_shells``), and the declared magnetic levels a model has no shell at.
    An inversion is headed before its magnetic shells are narrowed to the view's levels, so a
    model that reaches none of them is still headed by its area in the note saying so; a
    licence-wide magnetic model is drawn outside the ground the area models cover
    (``licence_scene.licence_wide_ground``). Also each
    shell's certain core and widest extent, solidified with the shells (``scene_certainty``), and
    the inversions without a complete ensemble. Each piece of a solid is characterised where it is
    made, and added with its cells to ``cells`` where given."""

    from mining_pipeline.products import licence_scene, scene_certainty, scene_solids

    licence_scene.name_scopes(shells, areas)
    licence_scene.licence_wide_ground(shells)
    shells, absent = licence_scene.magnetic_levels(shells, spec.magnetic_shells, modelled)
    candidates, without = scene_certainty.certainty_shells(shells)
    scene_solids.doi_solids(
        [*shells, *candidates],
        terrain,
        cut=spec.solid_cut,
        beyond=licence_scene.MAGNETIC_QUANTITIES,
        cells=cells,
    )
    licence_scene.open_shells(shells, spec.magnetic_shells, spec.hidden_runs)
    return shells, absent, scene_certainty.finish_certainty(candidates), without


def _models(
    magnetics_runs: Sequence[Path],
    ip_volume_runs: Sequence[Path],
    output: Path,
    terrain,
    spec,
    areas,
    deposit_hypotheses_run: Path | None = None,
) -> dict[str, Any]:
    """The view's 3-D models: their runs' ids (``runs``), the magnetic runs' grids (``grids``)
    and every body the view draws (``bodies``): the runs' shells (``shells``, with ``absent``,
    the declared magnetic levels a model has no shell at), each shell's certain core and widest
    extent where its model holds its sensitivity ensemble, the coincidence volumes of the
    magnetic and joint 3-D IP models (``products.scene_coincidence``) and the bodies a
    deposit-hypotheses run ranked, found in those models (``products.scene_deposits``, also
    alone as ``deposits``); with the notes behind About and what ``Scene_Facts.json`` records of the certainty, the coincidences
    and the deposit bodies (``facts``, and the counts among its ``layers``). Each piece of a
    shell's solid and each deposit body carries its characteristics, and what every model of the
    view reads in its cells (``products.scene_characteristics``), read in one pass over the
    models once every body is known."""

    from mining_pipeline.products.scene_certainty import CERTAINTY_NOTE
    from mining_pipeline.products.scene_characteristics import CHARACTERISTICS_NOTE, read_properties
    from mining_pipeline.products.scene_coincidence import coincidence_layers
    from mining_pipeline.products.scene_deposits import deposit_bodies
    from mining_pipeline.products.scene_model_cells import MODEL_CELLS_NOTE, model_cells

    shells, grids, contours, modelled = _magnetics(magnetics_runs, output, terrain, spec, areas)
    shells = _tagged(shells, "magnetics") + _tagged(_ip_volumes(ip_volume_runs), "ip")
    characterised: list = []
    shells, absent, certain, without = _opening_shells(
        shells, spec, modelled, areas, terrain, characterised
    )
    unmodelled: list[str] = []
    cells = model_cells(shells, terrain, notes=unmodelled)
    keys = ("scope_area", "scope_method", "scope_lines", "licence_wide")
    headings: dict[str, dict] = {}
    for scope, heading in [*((shell.get("scope"), shell) for shell in shells), *modelled.items()]:
        headings.setdefault(str(scope or ""), {key: heading[key] for key in keys if key in heading})
    magnetic = [(_run_id(run), Path(run)) for run in magnetics_runs]
    electrical = [(_run_id(run), Path(run)) for run in ip_volume_runs]
    coincident, coincidence = coincidence_layers(
        magnetic, electrical, terrain, headings, cells=characterised
    )
    coincident = _tagged(coincident, "coincidence")
    deposits, deposit_facts, deposit_notes = (
        deposit_bodies(
            Path(deposit_hypotheses_run),
            magnetic,
            electrical,
            [name for name, _ in areas],
            shells=shells,
            headings=headings,
            cells=characterised,
        )
        if deposit_hypotheses_run is not None
        else ([], None, [])
    )
    unread = read_properties(characterised, magnetic, electrical)
    notes = [CERTAINTY_NOTE] if certain else []
    if without:
        notes.append(
            "These inversions carry no complete sensitivity ensemble, so how certain their "
            f"bodies are is not drawn: {', '.join(without)}."
        )
    if magnetics_runs and ip_volume_runs:
        notes += _coincidence_notes(coincidence)
    notes += deposit_notes
    if characterised:
        notes.append(CHARACTERISTICS_NOTE)
    if cells:
        notes.append(MODEL_CELLS_NOTE)
    notes += unmodelled
    coincidence["drawn"] = [record["label"] for record in coincident]
    certainty = {
        "drawn": [record["node_id"] for record in certain],
        "without_ensemble": without,
        "agreement": [
            {"shell": shell["node_id"], "scope": shell.get("scope"), **shell["member_agreement"]}
            for shell in shells
            if "member_agreement" in shell
        ],
    }
    return {
        "contours": contours,
        "runs": {
            "magnetics": [run_id for run_id, _ in magnetic],
            "ip_volume": [run_id for run_id, _ in electrical],
            "deposit_hypotheses": deposit_facts["run"] if deposit_facts else None,
        },
        "shells": shells,
        "absent": _tagged(absent, "magnetics"),
        "grids": grids,
        "bodies": [*shells, *certain, *coincident, *deposits],
        "deposits": deposits,
        "models": cells,
        "notes": notes,
        "facts": {
            "models": [
                {"key": model["key"], "cells": model["cells"]["count"], "inside": model["inside"]}
                for model in cells
            ],
            "coincidence": coincidence,
            "certainty": certainty,
            "deposit_hypotheses": deposit_facts,
            "characteristics": {
                "bodies": len(characterised),
                "rule": CHARACTERISTICS_NOTE,
                "models_unread": unread,
            },
        },
        "layers": {
            "shells_with_part_beyond_doi": sum("beyond_doi" in shell for shell in shells),
            "coincidence_volumes": len(coincident),
            "certainty_shells": len(certain),
            "deposit_bodies": len(deposits),
            "deposit_bodies_shown": sum(bool(item["visible_default"]) for item in deposits),
        },
    }


def _crossings_of(run: Path | None, deposits: Sequence[dict]):
    """Where holes pass through the deposit bodies the view draws of the deposit-hypotheses run
    ``run`` (``scene_deposits.hole_crossings``), as a function of the holes; ``None`` where the
    view draws no such body."""

    if run is None or not deposits:
        return None
    from mining_pipeline.products.scene_deposits import hole_crossings

    def crossings_of(holes: Sequence[dict]) -> dict[str, list]:
        return hole_crossings(holes, Path(run), deposits)

    return crossings_of


def _trench_crossings(layers: Sequence[dict], run: Path | None, deposits: Sequence[dict], ground):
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


def _coincidence_notes(coincidence: dict[str, Any]) -> list[str]:
    """The notes behind About on the coincidence volumes: how they are drawn, and for each pair
    of models over common ground that makes none, why: one draws no body, or how far apart their
    nearest bodies lie."""

    from mining_pipeline.products.scene_coincidence import COINCIDENCE_NOTE

    compared = coincidence["compared"]
    if not compared:
        return [
            "No magnetic model of the view covers the ground of a joint 3-D IP model, so no "
            "coincidence is drawn."
        ]
    notes = [COINCIDENCE_NOTE]
    for pair in compared:
        if pair["coincidences"]:
            continue
        empty = next(
            (pair[side] for side in ("magnetic", "chargeable") if not pair[f"{side}_bodies"]), None
        )
        named = f"{pair['magnetic']} and {pair['chargeable']}"
        if empty is not None:
            notes.append(f"{named}: no coincidence, since {empty} draws no body at its level.")
        elif pair["nearest_gap_m"] == 0:
            notes.append(
                f"{named}: no magnetic body shares a cell with a chargeable body, though the "
                "nearest touch."
            )
        else:
            notes.append(
                f"{named}: no magnetic body shares a cell with a chargeable body; the nearest lie "
                f"{pair['nearest_gap_m']:.0f} m apart."
            )
    return notes


def _focus_areas(spec, extent, areas, terrain) -> list[dict]:
    """The places the page can go to: the licence's extent and each named area."""

    return [
        {"name": name, "bounds": tuple(bounds), "elevation_m": _ground(terrain, bounds)}
        for name, bounds in (
            (spec.project, extent),
            *((name, geometry.bounds) for name, geometry in areas),
        )
    ]


def modelled_faults(drill_runs) -> list[dict]:
    """The fault surfaces the drill runs' geological models modelled (``geology.faults``), as
    the view's geology surfaces, hidden when it opens; none where no run modelled faults."""

    from mining_pipeline.core.geology.structural_model import fault_surface_records
    from mining_pipeline.products.sheet_package import run_folder

    records = []
    for path in drill_runs:
        folder, run_id = run_folder(Path(path), "drilling.calculate", "Operation_Native_Spec.json")
        for manifest in sorted((folder / "02_geology").glob("*_Geological_Model_v01.json")):
            found = fault_surface_records(
                manifest.parent, json.loads(manifest.read_text(encoding="utf-8"))
            )
            records += [{**r, "node_id": f"{r['node_id']}:{run_id}"} for r in found]
    return records


def _proposal_notes(
    proposed: Sequence[dict],
    proposals: Sequence[dict],
    trenches: Sequence[dict] = (),
) -> list[str]:
    """The notes behind About on the proposed holes and trenches: how they are drawn, and each
    drill run that draws no hole, with why and whether its trenches are drawn."""

    from mining_pipeline.products.proposed_holes import PROPOSED_NOTE
    from mining_pipeline.products.proposed_trenches import PROPOSED_TRENCH_NOTE

    drawn = {item["run"]: item["drawn"] for item in trenches}
    notes = [PROPOSED_NOTE] if proposed else []
    if any(drawn.values()):
        notes.append(PROPOSED_TRENCH_NOTE)
    for item in proposals:
        if item["note"] == "designed no hole" and drawn.get(item["run"]):
            notes.append(
                f"{item['run']} designed no hole; no proposed hole of it is drawn, only its "
                f"programme trenches ({', '.join(drawn[item['run']])})."
            )
        elif item["note"] == "designed no hole":
            notes.append(f"{item['run']} designed no hole; no proposed hole of it is drawn.")
        elif item["note"]:
            notes.append(
                f"{item['run']}: no designed hole is a resource or exploration hole by "
                f"{item['value_run']}; no proposed hole of it is drawn."
            )
    return notes


def _trenches(supports, table: Path | None, extent) -> list[dict]:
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


def _tagged(records: Sequence[dict | None], category: str, area: str | None = None) -> list:
    """The records with the part of the page's layer list each belongs in: its category and,
    where one area holds them (``licence_scene.layer_area``), that area."""

    for record in records:
        if record is not None:
            record["category"] = category
            if area is not None:
                record["area"] = area
    return list(records)


def _placed(drapes: Sequence[dict], areas) -> list[dict]:
    """The draped images, each with the area holding its whole extent or the area its map is
    declared for (``licence_scene.layer_area``); the rest are licence-wide."""

    from shapely.geometry import box

    from mining_pipeline.products.licence_scene import layer_area

    for drape in drapes:
        area = layer_area(areas, declared=drape.pop("area", None), within=box(*drape["extent"]))
        if area is not None:
            drape["area"] = area
    return list(drapes)


def _samples(population):
    """Where a population's samples lie, as one multipoint, or ``None`` for none located."""

    from shapely.geometry import MultiPoint

    points = population.values[["easting", "northing"]].to_numpy(float)
    points = np.unique(points[np.isfinite(points).all(axis=1)], axis=0)
    return MultiPoint(points) if len(points) else None


def _dug_trenches(spec: SceneSpec, base: Path, terrain, areas) -> dict[str, Any]:
    """The declared trench logs' trenches as channels in the ground (``products.dug_trenches``),
    hung from ``terrain``, the ground the page draws, and painted in the geological maps' unit
    colours where their codes match; with what the facts record and the notes behind About."""

    if not spec.trench_logs:
        return {"layers": [], "facts": None, "notes": []}
    from mining_pipeline.core.geology.trench_logs import read_trench_logs
    from mining_pipeline.core.processing_standard import processing_standard
    from mining_pipeline.products import dug_trenches, geology_map

    read = read_trench_logs(spec.trench_logs, base, spec.epsg)
    maps = geology_map.read_all(spec.geology, base, spec.epsg)
    mapped = {unit: colour for layer in maps for unit, colour in layer.colours.items()}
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


def _ground(terrain, bounds) -> float:
    """The median ground elevation over ``bounds`` (west, south, east, north)."""

    heights = terrain(np.linspace(bounds[0], bounds[2], 32), np.linspace(bounds[1], bounds[3], 32))
    heights = np.asarray(heights, float)
    heights = heights[np.isfinite(heights)]
    return float(np.median(heights)) if heights.size else 0.0


def _focus(name: str | None, areas: Sequence[dict]) -> np.ndarray | None:
    """The corners the page opens framed on: the named area's box at its ground, or ``None``
    (the whole view) for no name. A name no area carries is refused."""

    if name is None:
        return None
    area = next((area for area in areas if area["name"] == name), None)
    if area is None:
        raise ValueError(f"focus_area {name!r} is not one of the view's areas")
    west, south, east, north = area["bounds"]
    return np.array([[west, south, area["elevation_m"]], [east, north, area["elevation_m"]]])


def _shells(records: list[dict], run_id: str) -> list[dict]:
    """A run's bodies, their scope named with the run so two runs' blocks stay apart, each
    carrying its run."""

    for record in records:
        record["scope"] = f"{run_id}: {record.get('scope') or ''}"
        record["run_id"] = run_id
    return records


def _core_pxrf_channel(key: str) -> bool:
    """Whether a database log channel is one of its core pXRF element channels
    (``pxrf_<series>_<element>``), which the view draws as element tracks instead."""

    parts = key.casefold().split("_")
    return parts[0] == "pxrf" and len(parts) >= 3 and len(parts[-1]) <= 2


def _log_specification(
    database_run: Path | None,
    model_check_run: Path | None,
    output: Path,
    elements: Sequence[str],
    *,
    epsg: int,
    historical: tuple[list[dict], list[dict]] = ([], []),
    areas: Sequence[tuple[str, Any]] = (),
    crossings_of=None,
) -> tuple[Path, dict[str, Any], dict[str, list]]:
    """The database run's drill-log specification with its alteration assemblages and, where a
    model check is given, its intervals added as categorical channels, and the ``historical``
    holes with their logs; written beside the view, with what it drew of the core pXRF and the
    stretches of the holes inside the view's deposit bodies. The database's core pXRF channels
    give way to element tracks of the view's declared ``elements`` on their fixed scales
    (``drill_pxrf_tracks``), for the elements the methodology offers. Each hole names the area
    holding its collar (``licence_scene.layer_area``), the one the page lists it under, and the
    stretches ``crossings_of(holes)`` finds it inside a deposit body (``deposit_crossings``,
    ``scene_deposits.hole_crossings``)."""

    from shapely.geometry import Point

    from mining_pipeline.core.methodology import load_element_scales
    from mining_pipeline.engine.workflows.drill_logs import LogSpecification
    from mining_pipeline.products import drill_pxrf_tracks, licence_scene

    specification: dict[str, Any] = {"version": 1, "epsg": epsg, "holes": [], "logs": []}
    added: dict[str, list[dict]] = {}
    pxrf: dict[str, Any] = {"offered": [], "not_offered": {}, "tracks": 0, "intervals": {}}
    if database_run is not None:
        specification = json.loads(
            (database_run / "Drill_Log_Specification.json").read_text(encoding="utf-8")
        )
        summary_path = database_run / "Drillhole_Database.json"
        summary = (
            json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.is_file() else {}
        )
        labels = {
            str(rule.get("name")): str(rule.get("label") or rule.get("name"))
            for rule in (summary.get("log_features") or {}).get("assemblages") or []
        }
        added = licence_scene.assemblage_channels(
            licence_scene.read_table(database_run / "csv" / "Log_Assemblages.csv"), labels
        )
    if model_check_run is not None:
        checks = licence_scene.model_check_channels(
            licence_scene.read_table(Path(model_check_run) / licence_scene.MODEL_CHECK_TABLE)
        )
        for hole, items in checks.items():
            added.setdefault(hole, []).extend(items)
    logs = {item["hole_id"]: item for item in specification.get("logs", [])}
    for item in logs.values():
        for key in ("channels", "point_channels"):
            item[key] = [
                channel for channel in item.get(key, []) if not _core_pxrf_channel(channel["key"])
            ]
    if database_run is not None:
        scales = load_element_scales()
        offered, not_offered = drill_pxrf_tracks.offered_elements(elements, scales)
        lengths = {str(hole["id"]): float(hole["depth_m"]) for hole in specification["holes"]}
        tracks = drill_pxrf_tracks.database_tracks(database_run, offered, scales, lengths)
        drawn = {track["element"] for items in tracks.values() for track in items}
        for element in offered:
            if element not in drawn:
                not_offered[element] = "the database run holds no core pXRF composite of it"
        offered = [element for element in offered if element in drawn]
        for hole, items in tracks.items():
            logs.setdefault(hole, {"hole_id": hole, "channels": []})["element_tracks"] = items
        if offered:
            specification["element_scales"] = drill_pxrf_tracks.scale_record(
                scales, offered, not_offered, drill_pxrf_tracks.database_reference(database_run)
            )
        statuses = [
            interval["status"]
            for items in tracks.values()
            for track in items
            for interval in track["intervals"]
        ]
        pxrf = {
            "offered": offered,
            "not_offered": not_offered,
            "tracks": sum(len(items) for items in tracks.values()),
            "intervals": {status: statuses.count(status) for status in sorted(set(statuses))},
        }
    for hole, items in added.items():
        entry = logs.setdefault(hole, {"hole_id": hole, "channels": []})
        entry.setdefault("channels", []).extend(items)
    holes, history = historical
    held = {item["id"] for item in specification.get("holes", [])}
    specification.setdefault("holes", []).extend(item for item in holes if item["id"] not in held)
    for item in specification["holes"]:
        item["area"] = licence_scene.layer_area(areas, start=Point(item["e"], item["n"]))
    for item in history:
        if item["hole_id"] not in held:
            logs.setdefault(item["hole_id"], item)
    specification["logs"] = list(logs.values())
    crossings: dict[str, list] = {}
    if crossings_of is not None:
        # The holes as the page will draw them: validated, so each carries the grid north its
        # survey azimuths are read in, which its drawn path is computed from.
        drawn = LogSpecification.model_validate(specification).holes
        crossings = crossings_of([hole.model_dump(exclude_none=True) for hole in drawn])
        for item in specification["holes"]:
            if crossings.get(str(item["id"])):
                item["deposit_crossings"] = crossings[str(item["id"])]
    path = output / LOG_SPECIFICATION
    path.write_text(
        LogSpecification.model_validate(specification).model_dump_json(), encoding="utf-8"
    )
    return path, pxrf, crossings


def source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """The files the specification names: the terrain, the licence boundary, the areas, the
    geological maps, and the trench logs with the layouts they are read by."""

    from mining_pipeline.core.geology import trench_logs
    from mining_pipeline.engine.workflows.package_layers import source_paths as layer_paths

    sources = [TrenchLogSource.model_validate(item) for item in spec.get("trench_logs", [])]
    found = [*layer_paths(spec, base), *trench_logs.source_paths(sources, base)]
    return list(dict.fromkeys(found))
