"""``interpretation.scene``: the sealed runs of a licence in one offline 3-D view.

The workflow only orchestrates. It reads the presentation settings and the sealed runs, has
``products.licence_scene`` turn each run into layers the way the 2-D packages draw it
(``products.historical_holes`` the historical holes, ``engine.workflows.scene_trenches`` the
trenches cut into the ground), and writes them through the shared scene writer
(``products.scene_compose``) with the drill logs drawn by ``engine.workflows.drill_logs``, then
writes what the view draws as an Open Mining Format file (``products.scene_omf``) for Leapfrog
and other OMF readers. The one thing it contours itself is the shells of a magnetics run that
kept its models but drew no bodies (``licence_scene.model_shells``), with the settings that run
records; the facts and notes name each such shell.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal, Self

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.core.geology.geology_maps import GeologyMap, MapsOverDeclaredAreas
from mining_pipeline.core.geology.trench_logs import TrenchLogSource
from mining_pipeline.core.processing_standard import read_specification
from mining_pipeline.products.scene_clouds import TrenchCloud
from mining_pipeline.products.scene_geology import (
    GeologyLayerSpec,
    IntrusiveContacts,
    check_declarations,
)
from mining_pipeline.products.sheet_package import AreaOutline

__all__ = ["SceneSpec", "execute", "source_paths"]

BASE_SCENE = "Scene_Base.json"
LOG_SPECIFICATION = "Scene_Drill_Logs.json"
FACTS = "Scene_Facts.json"
#: What About says of the view's runs, under its title: drawn as sealed, or so with the shells of
#: the runs that drew none contoured by the view (``licence_scene.model_shells``).
DRAWN_STATUS = "sealed runs drawn"
CONTOURED_STATUS = "sealed runs drawn; the shells their runs did not draw contoured by the view"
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
    """A magnetic model's shell the view lists: its quantity and its fixed level in SI."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    quantity: Literal["susceptibility", "mvi_amplitude"]
    level_si: float = Field(gt=0)


class TrenchDimensions(BaseModel):
    """The dug depth and floor width a trench is drawn at where its log records none."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    depth_m: float = Field(default=1.0, gt=0)
    width_m: float = Field(default=1.0, gt=0)


class SceneSpec(MapsOverDeclaredAreas):
    """What the view draws beside its runs; every setting is presentation.

    ``terrain`` is the elevation raster the packages draw their hillshade from: the view's
    ground, drawn as grey shaded relief, and the height every section and sample hangs from.
    ``satellite_image_shown`` is whether the satellite natural colour laid on the ground, where
    the view is given a satellite run, is shown when the page opens
    (``licence_scene.ground_picture``).
    ``boundary`` is the licence and ``areas`` the named outlines. ``geology`` are the geological
    maps the view draws as Lithology, ``geology_layers`` the mapped alteration, mineralisation and
    structure sources it draws beside the geology package's structures, and
    ``intrusive_contacts`` the intrusive units of a map whose contacts it draws as favourable
    (``products.scene_geology``). ``elements`` are the surface sample elements drawn, the first
    shown when the page opens, and the elements a database's core pXRF is offered for as tracks
    on their fixed scales. ``margin_m`` widens the licence for the ground drawn around it.
    ``terrain_cells`` is the ground mesh's nodes along its longer side; without it the mesh takes
    the terrain raster's own cell (``scene_grid.terrain_grid``).
    ``magnetic_shells`` are the only shells of a magnetic model the view lists, each at a fixed
    level in SI (``licence_scene.magnetic_levels``); every shell opens hidden
    (``licence_scene.open_shells``).
    ``focus_area`` is the area the page opens on, the licence when none is named. A shell is drawn
    from its model's cells (``scene_solids.shell_cells``), as the surface between their centres
    or, while the reader asks for blocks, as the cells themselves, those whose DOI index is at
    most the level its own inversion judged its depth of investigation at
    (``scene_models.recorded_doi_level``) at full opacity and the rest faint. ``translations``
    maps a language the page offers (``mn``) to the project's own names in it, and may give
    English (``en``) for words its sources record only in Mongolian; the English a geological
    map's source gives beside its own descriptions (``GeologyMap.description_en``) is added where
    the licence gives none. ``trench_logs`` are the dug
    trenches drawn as channels in the ground (``products.dug_trenches``), each at its log's depth
    and width, else at ``trench_dimensions``. ``trench_clouds`` names the drone point cloud of
    the view's ``cloud_run`` drawn over each dug trench flown (``products.scene_clouds``). The
    processing standard (``interpretation.scene``)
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
    geology_layers: tuple[GeologyLayerSpec, ...] = ()
    intrusive_contacts: tuple[IntrusiveContacts, ...] = ()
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
    trench_clouds: tuple[TrenchCloud, ...] = ()
    satellite_image_shown: bool = True
    standard_exceptions: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _layers_name_declared_areas(self) -> Self:
        names = [area.name for area in self.areas]
        check_declarations(self.geology, self.geology_layers, self.intrusive_contacts, names)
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
    drill_runs: Sequence[Path] = (),
    hole_value_runs: Sequence[Path] = (),
    deposit_hypotheses_run: Path | None = None,
    geology_run: Path | None = None,
    cloud_run: Path | None = None,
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
    ``deposit_hypotheses_run`` draws the bodies a deposit-hypotheses run ranked
    (``products.scene_deposits``). ``geology_run`` is the licence's sealed ``geology.package``
    run, whose mapped structures, attitudes, lineament draft, fault crossings and bends the view's
    Geology group draws beside the specification's maps and layers
    (``products.scene_geology``). ``satellite_run``, a ``remote-sensing.process`` run, lays its
    Sentinel-2 natural colour on the ground as a picture, shown when the page opens unless
    ``satellite_image_shown`` is off (``licence_scene.ground_picture``, the owner's decision of
    11 December 2026); without one, or where it holds no natural colour, the ground is the grey
    relief alone. In its place the reader may lay one of the magnetic grids of the first of
    ``magnetics_runs`` that gridded a field, as the magnetics package draws them
    (``licence_scene.magnetic_pictures``, the owner's decision of 14 December 2026), one image at
    a time. The view lays no other image on its ground (the owner's decisions of 9 December
    2026): the satellite run's other layers, the mineral-system, zonation and deposit maps, the
    other magnetic grids, the IP grids and their outlines stay in their packages and QGIS
    projects. ``cloud_run``, an ``interpretation.scene-clouds`` run, holds the drone point clouds
    ``trench_clouds`` draws over the dug trenches (``products.scene_clouds``). ``run_id`` is the
    view's own run, which the page names; a view drawn outside a run names its output folder.
    """

    from mining_pipeline.core.ip.package import read_runs
    from mining_pipeline.core.terrain import scene_grid
    from mining_pipeline.core.terrain.global_dem import declared_vertical_datum
    from mining_pipeline.core.terrain.terrain_sampling import SceneRasterTerrain
    from mining_pipeline.engine.workflows import drill_logs, scene_trenches
    from mining_pipeline.engine.workflows.scene_clouds import read_run as read_cloud_run
    from mining_pipeline.products import (
        color_ramps,
        licence_scene,
        scene_clouds,
        scene_compose,
        scene_omf,
        scene_sites,
    )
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
    picture = (
        licence_scene.ground_picture(
            Path(satellite_run),
            spec.epsg,
            extent,
            within=boundary,
            shown=spec.satellite_image_shown,
        )
        if satellite_run is not None
        else None
    )
    magnetic, magnetic_facts = licence_scene.magnetic_pictures(magnetics_runs, spec.epsg, extent)

    models = _models(
        magnetics_runs, ip_volume_runs, output, terrain, spec, areas, deposit_hypotheses_run
    )
    runs: dict[str, list[str]] = {"ip_lines": [], **models["runs"]}
    collar_rules = scene_sites.collar_rules(drill_runs)
    shells, absent = models["shells"], models["absent"]

    # The page draws its ground as flat triangles between the nodes of a grid over the view's
    # extent, coarser than the raster where the vertex cap coarsens it; the IP sections and the
    # trenches are hung from that same ground, made once here and given to the page, so a
    # section's top and a trench's walls meet it. Read cell by cell from the raster instead, a
    # section's top and its lines would step by metres at each raster cell's edge.
    ground_grid = scene_compose.scene_terrain(
        ground_mesh, extent, terrain_path.name, cells=spec.terrain_cells
    )
    drawn_ground = scene_grid.drawn_ground(ground_grid) if ground_grid else ground_mesh

    lines = read_runs([Path(run) for run in ip_runs], spec.epsg) if ip_runs else []
    textured: list[dict] = _ip_sections(lines, drawn_ground, areas)
    runs["ip_lines"] = sorted({line.run_id for line in lines})
    populations, samples = _sample_layers(spec, terrain, areas, assay_run, pxrf_run)
    textured += samples
    history = drilled_history(
        historical_spec, drill_specs, epsg=spec.epsg, terrain=terrain, extent=extent
    )
    historical, register = history["holes"], history["register"]
    collars_only = history["collars_only"]
    proposed, proposals = proposed_holes(
        drill_runs, hole_value_runs, epsg=spec.epsg, areas=areas, terrain=terrain
    )
    past = scene_trenches.past_trenches(
        spec, base, drawn_ground, areas, extent, history["supports"], trenches, trench_tables,
        geology_run,
    )  # fmt: skip
    planned = scene_trenches.programme_trenches(
        drill_runs, hole_value_runs, drawn_ground, areas, deposit_hypotheses_run, models["deposits"]
    )
    textured += [*past["dug"], *planned["layers"], *past["historical"]]
    vertical_datum = declared_vertical_datum(terrain_path)
    clouds, cloud_facts = scene_clouds.cloud_records(
        spec.trench_clouds,
        read_cloud_run(Path(cloud_run)) if cloud_run is not None else None,
        _run_id(cloud_run) if cloud_run is not None else None,
        past["dug"],
        epsg=spec.epsg,
        vertical_datum=vertical_datum,
    )
    from mining_pipeline.products.scene_geology import geology_overlays

    geology, geology_facts, geology_notes = geology_overlays(
        spec.geology,
        spec.geology_layers,
        geology_run,
        base=base,
        epsg=spec.epsg,
        extent=extent,
        intrusive_contacts=spec.intrusive_contacts,
    )
    overlays = _overlays(areas, lines, geology)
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
        picture=picture,
        magnetic=magnetic_facts,
    )
    notes += _not_drawn_notes(register)
    notes += _proposal_notes(proposed, proposals, planned["runs"]) + models["notes"]
    notes += past["notes"] + geology_notes + ([scene_clouds.CLOUD_NOTE] if clouds else [])
    layers: dict[str, Any] = {
        "project_name": spec.project,
        "run_id": run_id or _run_id(output),
        "epsg": spec.epsg,
        "bodies": models["bodies"],
        "models": models["models"],
        "extent": extent,
        "ground_opacity_over_solids": licence_scene.GROUND_OPACITY_OVER_SOLIDS,
        "drillholes": proposed,
        "collar_rules": collar_rules,
        "absent_shells": absent,
        "surface_elevation_m": float(np.median(ground)) if ground.size else 0.0,
        "boundary": boundary,
        "status": models["status"],
        "overlays": overlays,
        "terrain_of": ground_mesh,
        "ground": ground_grid,
        "terrain_name": terrain_path.name,
        "terrain_cells": spec.terrain_cells,
        "vertical_datum": vertical_datum,
        "method": "licence",
        "scene_notes": notes,
        "textured": textured,
        "surfaces": [*([picture] if picture is not None else []), *magnetic],
        "clouds": clouds,
        "geology": modelled_faults(drill_runs),
        "title": title,
        "focus_areas": focus_areas,
        "initial_focus": _focus(spec.focus_area, focus_areas),
        "translations": _translations(spec.translations, geology_facts["source_english"]),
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
            "satellite": _run_id(satellite_run) if satellite_run is not None else None,
            "clouds": _run_id(cloud_run) if cloud_run is not None else None,
            "drill": [item["run"] for item in proposals],
            "hole_value": [_run_id(run) for run in hole_value_runs],
        },
        "proposed_holes": proposals,
        **planned["facts"],
        "collar_rules": collar_rules,
        **past["facts"],
        "trench_clouds": cloud_facts,
        "deposit_crossings": crossings,
        "geology": geology_facts,
        "satellite_image": _picture_facts(picture),
        "magnetic_ground_images": magnetic_facts or None,
        **models["facts"],
        "historical": _historical_facts(drill_specs, history, past["records"], trenches),
        "layers": {
            "shells": len(shells),
            "magnetic_levels_absent": absent,
            **models["layers"],
            "sections": sum(record["group"].startswith("IP sections") for record in textured),
            "sample_layers": sum(
                record["group"].startswith("Surface samples") for record in textured
            ),
            "overlays": list(dict.fromkeys(overlay["name"] for overlay in overlays)),
            "ground_image": picture["name"] if picture is not None else None,
            "magnetic_ground_images": [record["name"] for record in magnetic],
            "holes": holes,
            "log_channels": channels,
            "pxrf_tracks": pxrf,
            "historical_holes": len(historical) - len(collars_only),
            "historical_collars_without_depth": len(collars_only),
            "proposed_holes": len(proposed),
            **planned["counts"],
            **past["counts"],
            "trench_clouds": len(clouds),
            "deposit_crossings": sum(len(items) for items in crossings.values()),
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

    from mining_pipeline.core.spatial.vector_io import read_boundary_in, read_layer_in

    boundary = read_boundary_in(beside(spec.boundary, base), spec.epsg)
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

    from mining_pipeline.core.geochemistry.runs import read_assay_run, read_pxrf_run
    from mining_pipeline.products import licence_scene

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
        # The surface samples open hidden, each element one tick away in the Geochemistry list
        # (the owner's decision of 10 December 2026: geochemistry and geology start off).
        layers += _tagged(
            licence_scene.geochemistry_layers(population, elements, terrain, visible=False),
            "geochemistry",
            licence_scene.layer_area(areas, within=_samples(population)),
        )
    return populations, layers


def _overlays(areas, lines, extra: Sequence[dict]) -> list[dict]:
    """The outlines the page draws over the ground: the named areas (the page's Sub-areas,
    ``context``, which it lists under Display beside the licence boundary), the IP lines (under
    Geophysics, IP) and the ``extra`` outlines of the runs drawn, each tagged with its part of the
    layer list."""

    from mining_pipeline.products import licence_scene

    return [
        layer
        for layer in (
            *_tagged([licence_scene.area_overlay(areas)], "context"),
            *_tagged([licence_scene.line_overlay(lines)], "ip"),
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


def _notes(
    terrain: Path,
    *,
    historical: bool,
    register: str | None = None,
    collars_only: bool = False,
    picture: dict | None = None,
    magnetic: dict | None = None,
) -> list[str]:
    """The notes the page shows behind About, for what the view draws; ``picture`` is the
    satellite picture laid on the ground (``licence_scene.ground_picture``), if any, and
    ``magnetic`` what the view records of the magnetic grids it may lay there instead
    (``licence_scene.magnetic_pictures``), if any."""

    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.ip_section_display import (
        BELOW_DOI_WORDS,
        CONTOUR_WORDS,
        DOI_RULE_WORDS,
        INTERPOLATED_WORDS,
    )
    from mining_pipeline.products.scene_compose import BEYOND_DOI_OPACITY

    notes = [
        _ground_note(terrain, satellite=picture is not None, magnetic=bool(magnetic)),
        *_picture_notes(picture),
        *_magnetic_notes(magnetic),
        "Shells and bodies: every magnetic and IP shell, at every level its run drew, and every "
        "certain core, widest extent, coincidence volume and deposit-hypothesis body is drawn as "
        "the surface where its model's values as inverted cross its level, the values taken to "
        "change in a straight line from one cell's centre to the next and nothing smoothed (the "
        "owner's decision of 10 December 2026). So the surface holds exactly the centres of the "
        "cells whose value reaches the level, and each piece of those cells, joined through their "
        "faces, is a surface of its own. Show bodies as blocks, under Display, draws each as those "
        "cells instead, the outer faces of each cell held whole. A model's cells inside the depth "
        "of investigation its own inversion judged are drawn at the opacity of bodies and shells; "
        "those beyond it, which the model holds but the readings constrain too weakly to draw "
        f"as a body, at {BEYOND_DOI_OPACITY:g} of it. Each shell's details give the share of its "
        "cells inside the depth of investigation and the index it was judged by.",
        "Colours follow the shared colour standard "
        f"{color_ramps.STYLE_VERSION}: every shell is coloured by its value on one fixed "
        "logarithmic scale for the whole view (susceptibility and magnetisation amplitude, "
        "striped, on the geophysics rainbow from 0.00001 to 0.1 SI; chargeability on plasma from "
        "1 to 100 mV/V; resistivity, and a conductor by its resistivity, on viridis from 1 to "
        "100,000 ohm m), in the lightness and strength of colour the deposit bodies share, and "
        "so is every IP section, unless Stretch each section, in the legend, draws each on its "
        "own stretch in its palette's full colour; magnetic sections and slices the geophysics "
        "rainbow, and every concentration, the core pXRF classes too, YlOrRd.",
        "A 2.5-D IP section hangs below its line from the view's terrain, drawn as the IP "
        "package draws the line's page (the owner's decision of 14 December 2026): "
        f"{INTERPOLATED_WORDS}. {BELOW_DOI_WORDS}. Depth of investigation (thin black line): "
        f"{DOI_RULE_WORDS}. Dashed line on the chargeability: {CONTOUR_WORDS}. Ground holding no "
        "model is left clear, where the package hatches it.",
        "Shells are the levels each run drew. A joint 3-D IP model "
        "draws its chargeability shells and, apart from them, its conductors: conductivity (1000 "
        "divided by the resistivity, in mS/m) at or above its 90th and 97th percentiles over the "
        "ground every line speaks for, a line inverted for resistivity only included, judged by "
        "the resistivity's depth of investigation; and its resistors, the resistivity in ohm m "
        "at or above its own 90th and 97th percentiles over the same ground, judged the same "
        "way; silicification and quartz veining can read resistive. Conductors and resistors "
        "are context, not deposit candidates. Where a run records them, conductivity and "
        "resistivity levels are on a logarithmic scale, and a cell the inversion held at a bound "
        "it was given (a resistivity floor or ceiling, the chargeability ceiling) is unknown and "
        "inside no shell.",
        "A joint 3-D IP model also draws its chargeable ground split by the resistivity around "
        "it: the chargeability at or above its chargeable threshold in the cells below the "
        "model's median resistivity (chargeable, conductive) and in those at or above it "
        "(chargeable, resistive). Every shell, its certain core and widest extent and each "
        "section's resistivity are hidden when the page opens, each one tick away: a shell is "
        "the model drawn at one of its levels, not an anomaly body, and carries no deposit "
        "hypothesis. The anomaly bodies, each drawn from a piece of a shell with its deposit "
        "hypothesis, are shown under Deposit hypotheses. Where a model's lines measured "
        "chargeability over two decay windows, each window's lines are fitted on their own on "
        "the one resistivity, and their shells are named by those lines and drawn at their own "
        "levels.",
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
    return notes


#: What the ground note says the view interpolates, the same with any image on the ground.
_INTERPOLATED = (
    "The view draws model cells, measurements and mapped or designed vectors as they are; only "
    "the terrain (flat triangles between the heights of its grid), the surfaces of the shells and "
    "bodies (straight between their model's cell centres), the hung 2.5-D IP sections (between "
    "their model's cell centres, as the IP package draws them), the hole paths (minimum-curvature "
    "desurvey) and the relief shading are interpolated, and nothing is smoothed"
)


def _ground_note(terrain: Path, *, satellite: bool, magnetic: bool) -> str:
    """The note behind About on the ground: the terrain drawn as grey relief, the images that
    may lie on it (the satellite picture, the magnetic grids, one at a time) and what stays in
    the packages."""

    ground = (
        f"Ground: {terrain.name}, the raster the 2-D packages draw on, drawn as grey relief shaded "
        "by its slopes"
    )
    if satellite and magnetic:
        return (
            f"{ground}, with the satellite image laid on it (the owner's decision of 11 December "
            "2026) and over it the magnetic grids the reader shows, each at its own opacity, the "
            "one reduced to the pole shown when the page opens (the owner's decision of 17 "
            f"December 2026). {_INTERPOLATED}; the satellite image, a picture, and the magnetic "
            "grids, data, are drawn pixel by pixel like the model cells. The satellite run's "
            "other layers, the mineral-system, zonation and deposit maps, the other magnetic "
            "grids and the IP grids, interpolated surfaces, and their outlines stay in their "
            "packages and QGIS projects."
        )
    if magnetic:
        return (
            f"{ground}, with the magnetic grids the reader shows laid on it, each at its own "
            "opacity, the one reduced to the pole shown when the page opens (the owner's decision "
            f"of 17 December 2026). {_INTERPOLATED}; the magnetic grids, "
            "data, are drawn pixel by pixel like the model cells. The satellite, mineral-system, "
            "zonation and deposit maps, the other magnetic grids and the IP grids, interpolated "
            "surfaces, and their outlines stay in their packages and QGIS projects."
        )
    if satellite:
        return (
            f"{ground}, with the satellite image laid on it (the owner's decision of 11 December "
            f"2026). {_INTERPOLATED}; the satellite image, a picture, is drawn pixel by pixel "
            "like the model cells. The satellite run's other layers, the mineral-system, zonation "
            "and deposit maps and the magnetic and IP grids, interpolated surfaces, and their "
            "outlines stay in their packages and QGIS projects."
        )
    return (
        f"{ground}, with no image laid on it (the owner's decision of 9 December 2026). "
        f"{_INTERPOLATED}. The satellite, mineral-system, zonation and deposit maps and the "
        "magnetic and IP grids, interpolated surfaces, and their outlines stay in their packages "
        "and QGIS projects."
    )


def _magnetic_notes(magnetic: dict | None) -> list[str]:
    """The notes behind About on the magnetic grids the view may lay on its ground: whose and
    how they are drawn, and the magnetics runs whose grids it does not draw; none without them."""

    if not magnetic:
        return []
    notes = [
        f"Magnetic grids under Ground: those of run {magnetic['run_id']}, read and coloured as "
        "the magnetics package's licence sheets draw them, on the same colour scale, a merged "
        "cell the run marked inferred left blank. They are data, gridded from the readings or "
        "computed from that grid, not measurements at a point: each cell is drawn as a block of "
        "its colour, and the view quotes no value from them. Each is shown and hidden by its own "
        "tick under Ground."
    ]
    if magnetic["not_drawn"]:
        notes.append(
            "The grids of the view's other magnetics runs are not laid on the ground, the first "
            f"run given that gridded a field being drawn: {', '.join(magnetic['not_drawn'])}."
        )
    return notes


def _picture_notes(picture: dict | None) -> list[str]:
    """The notes behind About on the satellite picture laid on the ground: what it is and where
    it comes from, and the attribution its data licence asks for; none without one. How the page
    draws it is the page's own note."""

    from mining_pipeline.products.satellite_background import NATURAL_COLOUR_MAXIMUM

    if picture is None:
        return []
    selection = picture["selection"]
    return [
        f"Satellite image: the Sentinel-2 natural colour of "
        f"{selection['acquired'] or selection['scene']}, scene {selection['scene']} of run "
        f"{picture['run_id']}, the run's scene whose ground is clearest over the licence, which "
        "the packages draw beneath their maps too: surface reflectance in bands B4, B3 and B2, "
        f"each shown from 0 to {NATURAL_COLOUR_MAXIMUM:g} with one sRGB gamma, so the colours "
        f"stay natural, on cells of {picture['cell_m'][0]:g} m. It is a picture of the ground, "
        "not data: nothing the view quotes is read from it. Satellite image (Sentinel-2 natural "
        "colour), under Ground, shows and hides it.",
        f"{picture['attribution']}.",
    ]


def _translations(
    declared: dict[str, dict[str, str]], english: dict[str, str]
) -> dict[str, dict[str, str]]:
    """The licence's ``declared`` translations, with the English its geological maps' sources
    give beside their own words (``english``) where the licence gives none of its own."""

    if not english:
        return declared
    return {**declared, "en": {**english, **declared.get("en", {})}}


def _picture_facts(picture: dict | None) -> dict[str, Any] | None:
    """What the view records of the satellite picture laid on its ground: its name, run, scene
    and why that scene, where it lies, its pixels and cell, whether it opens shown and its
    attribution; ``None`` where none is laid."""

    if picture is None:
        return None
    return {
        "name": picture["name"],
        "run_id": picture["run_id"],
        **picture["selection"],
        "extent": picture["extent"],
        "pixels": picture["pixels"],
        "cell_m": picture["cell_m"],
        "image_kind": picture["image_kind"],
        "shown_at_opening": picture["visible_default"],
        "attribution": picture["attribution"],
    }


def _magnetics(
    runs: Sequence[Path], output: Path, terrain, spec: SceneSpec, areas
) -> tuple[list[dict], dict[str, dict[str, Any]]]:
    """The magnetics runs' shells and each inversion scope with the quantities it modelled. A
    scope whose run drew no bodies is given shells here (``licence_scene.model_shells``): at the
    fixed levels its run records and, apart from them, at the view's levels it does not."""

    from mining_pipeline.core.magnetics import bodies
    from mining_pipeline.products import licence_scene

    shells: list[dict] = []
    modelled: dict[str, dict[str, Any]] = {}
    levels_si = sorted({level.level_si for level in spec.magnetic_shells})
    for run in runs:
        run_id = _run_id(run)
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
    return shells, modelled


def _contoured_notes(contoured: Sequence[dict]) -> list[str]:
    """The notes behind About naming the inversions whose shells the view contoured itself
    (``licence_scene.model_shells``), and the levels among them their runs never drew; none
    where the view contoured nothing."""

    if not contoured:
        return []
    notes = [
        "The runs of these inversions kept their models but drew no shells, so the view "
        "contoured them itself with the body code and the settings each run records (its "
        "levels, depth-of-investigation threshold, sensitivity cutoff, core depth, inducing "
        f"field and ground): {', '.join(dict.fromkeys(str(item['scope']) for item in contoured))}."
    ]
    # A scope holds one model, so its name and the level name the shell; the quantity, a word,
    # would stay in English in a Mongolian page.
    added = [
        f"{item['scope']} {item['level']:g} {item['unit'] or ''}".rstrip()
        for item in contoured
        if item["level_of"] == "view"
    ]
    if added:
        notes.append(
            "The view also contoured these levels it declares, which their runs never drew: "
            f"{', '.join(added)}."
        )
    return notes


def _ip_sections(lines: Sequence[Any], terrain, areas) -> list[dict]:
    """Each 2.5-D line's chargeability and resistivity curtains, tagged with its area.

    A curtain hangs only to a margin below the section's depth of investigation, as the IP
    package draws the line (``ip_section_display.doi_window``): the deeper model is the
    reference model, and hung to the mesh's floor the curtains of neighbouring lines overlap as
    tall slabs."""

    from mining_pipeline.products import licence_scene
    from mining_pipeline.products.ip_section_display import line_section

    textured: list[dict] = []
    for line in lines:
        textured += _tagged(
            licence_scene.section_layers(line, line_section(line), terrain, visible=True),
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
) -> tuple[list[dict], list[dict], list[dict], list[str], list[str]]:
    """The shells the view lists, each with its model cells (``scene_solids.shell_cells``: those
    inside its depth of investigation and those beyond it, which the page draws faint) and hidden
    as the view opens, its certain core and widest extent alike (``licence_scene.open_shells``),
    and the declared magnetic levels a model has no shell at. An inversion is headed before its magnetic shells are narrowed to
    the view's levels, so a model that reaches none of them is still headed by its area in the
    note saying so; a licence-wide magnetic model is drawn outside the ground the area models
    cover (``licence_scene.licence_wide_ground``). Also each shell's certain core and widest
    extent, taken with the shells (``scene_certainty``), the inversions without a complete
    ensemble, and the shells left undrawn, each named with its run: a shell whose model is not at
    hand or records no judged depth of investigation, or that holds no cell, has no cells to
    draw. Each piece of a shell is characterised where it is found, and added with its cells to
    ``cells`` where given."""

    from mining_pipeline.products import licence_scene, scene_certainty, scene_solids

    licence_scene.name_scopes(shells, areas)
    licence_scene.licence_wide_ground(shells)
    shells, absent = licence_scene.magnetic_levels(shells, spec.magnetic_shells, modelled)
    candidates, without = scene_certainty.certainty_shells(shells)
    scene_solids.shell_cells([*shells, *candidates], terrain, cells=cells)
    drawn = [shell for shell in shells if shell.get("cell_mask")]
    undrawn = [
        f"{shell.get('scope', '')} {shell.get('quantity', '')} at {shell.get('level')}"
        for shell in shells
        if not shell.get("cell_mask")
    ]
    certain = scene_certainty.finish_certainty(candidates)
    licence_scene.open_shells([*drawn, *certain])
    return drawn, absent, certain, without, undrawn


def _models(
    magnetics_runs: Sequence[Path],
    ip_volume_runs: Sequence[Path],
    output: Path,
    terrain,
    spec,
    areas,
    deposit_hypotheses_run: Path | None = None,
) -> dict[str, Any]:
    """The view's 3-D models: their runs' ids (``runs``) and every body the view draws
    (``bodies``): the runs' shells (``shells``, with ``absent``,
    the declared magnetic levels a model has no shell at), each shell's certain core and widest
    extent where its model holds its sensitivity ensemble, the coincidence volumes of the
    magnetic and joint 3-D IP models (``products.scene_coincidence``) and the bodies a
    deposit-hypotheses run ranked, found in those models (``products.scene_deposits``, also
    alone as ``deposits``), each piece of a shell naming the bodies it holds
    (``scene_deposits.held_bodies``); with the notes behind About and what ``Scene_Facts.json`` records of the certainty, the coincidences
    and the deposit bodies (``facts``, and the counts among its ``layers``). Each piece of a
    shell's solid and each deposit body carries its characteristics, and what every model of the
    view reads in its cells (``products.scene_characteristics``), read in one pass over the
    models once every body is known."""

    from mining_pipeline.products.scene_certainty import CERTAINTY_NOTE
    from mining_pipeline.products.scene_characteristics import CHARACTERISTICS_NOTE, read_properties
    from mining_pipeline.products.scene_coincidence import coincidence_layers
    from mining_pipeline.products.scene_deposits import deposit_bodies
    from mining_pipeline.products.scene_model_cells import MODEL_CELLS_NOTE, model_cells

    shells, modelled = _magnetics(magnetics_runs, output, terrain, spec, areas)
    contoured = [
        {key: shell.get(key) for key in ("scope", "quantity", "level", "unit", "level_of")}
        for shell in shells
        if shell.get("contoured_by") == "view"
    ]
    shells = _tagged(shells, "magnetics") + _tagged(_ip_volumes(ip_volume_runs), "ip")
    characterised: list = []
    shells, absent, certain, without, undrawn = _opening_shells(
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
            headings=headings,
            cells=characterised,
            shells=shells,
        )
        if deposit_hypotheses_run is not None
        else ([], None, [])
    )
    unread = read_properties(characterised, magnetic, electrical)
    notes = _contoured_notes(contoured)
    if certain:
        notes.append(CERTAINTY_NOTE)
    if undrawn:
        notes.append(
            "These shells are not drawn, as their model is not at hand, records no depth of "
            f"investigation its inversion judged, or holds no cell at their level: "
            f"{', '.join(undrawn)}."
        )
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
        "runs": {
            "magnetics": [run_id for run_id, _ in magnetic],
            "ip_volume": [run_id for run_id, _ in electrical],
            "deposit_hypotheses": deposit_facts["run"] if deposit_facts else None,
        },
        "shells": shells,
        "absent": _tagged(absent, "magnetics"),
        "bodies": [*shells, *certain, *coincident, *deposits],
        "deposits": deposits,
        "models": cells,
        "notes": notes,
        "status": CONTOURED_STATUS if contoured else DRAWN_STATUS,
        "facts": {
            "models": [
                {"key": model["key"], "cells": model["cells"]["count"], "inside": model["inside"]}
                for model in cells
            ],
            "shells_contoured_by_view": contoured,
            "shells_not_drawn": undrawn,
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
            "shells_with_cells_beyond_doi": sum("beyond" in shell["cell_mask"] for shell in shells),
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

    from mining_pipeline.core.datasets.run_folders import run_folder
    from mining_pipeline.core.geology.structural_model import fault_surface_records

    records = []
    for path in drill_runs:
        folder, run_id = run_folder(Path(path), "drilling.calculate", "Operation_Native_Spec.json")
        for manifest in sorted((folder / "02_geology").glob("*_Geological_Model_v01.json")):
            found = fault_surface_records(
                manifest.parent, json.loads(manifest.read_text(encoding="utf-8"))
            )
            records += [
                {**r, "node_id": f"{r['node_id']}:{run_id}", "visible_default": False}
                for r in found
            ]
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


def _tagged(records: Sequence[dict | None], category: str, area: str | None = None) -> list:
    """The records with the part of the page's layer list each belongs in: its category and,
    where one area holds them (``licence_scene.layer_area``), that area."""

    for record in records:
        if record is not None:
            record["category"] = category
            if area is not None:
                record["area"] = area
    return list(records)


def _samples(population):
    """Where a population's samples lie, as one multipoint, or ``None`` for none located."""

    from shapely.geometry import MultiPoint

    points = population.values[["easting", "northing"]].to_numpy(float)
    points = np.unique(points[np.isfinite(points).all(axis=1)], axis=0)
    return MultiPoint(points) if len(points) else None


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

    from mining_pipeline.core.drilling.database_run import read_run
    from mining_pipeline.core.methodology import load_element_scales
    from mining_pipeline.engine.workflows.drill_logs import LogSpecification
    from mining_pipeline.products import drill_pxrf_tracks, licence_scene
    from mining_pipeline.products.drill_database import LOG_SPECIFICATION as DATABASE_LOGS

    specification: dict[str, Any] = {"version": 1, "epsg": epsg, "holes": [], "logs": []}
    added: dict[str, list[dict]] = {}
    pxrf: dict[str, Any] = {"offered": [], "not_offered": {}, "tracks": 0, "intervals": {}}
    database = None if database_run is None else read_run(database_run)
    if database is not None:
        specification = json.loads((database.folder / DATABASE_LOGS).read_text(encoding="utf-8"))
        labels = {
            str(rule.get("name")): str(rule.get("label") or rule.get("name"))
            for rule in (database.summary.get("log_features") or {}).get("assemblages") or []
        }
        added = licence_scene.assemblage_channels(
            database.csv("Log_Assemblages", dtype={"hole_id": str}), labels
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
    if database is not None:
        scales = load_element_scales()
        offered, not_offered = drill_pxrf_tracks.offered_elements(elements, scales)
        lengths = {str(hole["id"]): float(hole["depth_m"]) for hole in specification["holes"]}
        tracks = drill_pxrf_tracks.database_tracks(database, offered, scales, lengths)
        drawn = {track["element"] for items in tracks.values() for track in items}
        for element in offered:
            if element not in drawn:
                not_offered[element] = "the database run holds no core pXRF composite of it"
        offered = [element for element in offered if element in drawn]
        for hole, items in tracks.items():
            logs.setdefault(hole, {"hole_id": hole, "channels": []})["element_tracks"] = items
        if offered:
            specification["element_scales"] = drill_pxrf_tracks.scale_record(
                scales, offered, not_offered, database.reference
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
    geological maps and geology layers, and the trench logs with the layouts they are read by."""

    from mining_pipeline.core.geology import structures, trench_logs
    from mining_pipeline.engine.workflows.package_layers import source_paths as layer_paths

    sources = [TrenchLogSource.model_validate(item) for item in spec.get("trench_logs", [])]
    found = [*layer_paths(spec, base), *trench_logs.source_paths(sources, base)]
    for item in spec.get("geology_layers", []):
        found += structures.layer_files(GeologyLayerSpec.model_validate(item), base)
    return list(dict.fromkeys(found))
