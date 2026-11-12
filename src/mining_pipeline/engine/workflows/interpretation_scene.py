"""``interpretation.scene``: the sealed runs of a licence in one offline 3-D view.

The workflow only orchestrates. It reads the presentation settings and the sealed runs, has
``products.licence_scene`` turn each run into layers the way the 2-D packages draw it, and writes
them through the shared scene writer (``products.scene_compose``) with the drill logs drawn by
``engine.workflows.drill_logs``, then writes what the view draws as an Open Mining Format file
(``products.scene_omf``) for Leapfrog and other OMF readers. Nothing of any run is recalculated.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Self

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.core.processing_standard import read_specification
from mining_pipeline.products.geology_map import GeologyMap, check_areas
from mining_pipeline.products.sheet_package import AreaOutline

__all__ = ["SceneSpec", "execute", "source_paths"]

BASE_SCENE = "Scene_Base.json"
LOG_SPECIFICATION = "Scene_Drill_Logs.json"
FACTS = "Scene_Facts.json"
#: The note behind About where the view draws core pXRF tracks.
PXRF_TRACK_NOTE = (
    "Drill-hole traces are neon magenta, a colour no data is drawn in. Core pXRF runs beside "
    "them as tracks of the database's composites, each in a class of its element's fixed scale "
    "(config/methodology/element_scales.json): the same classes and colours on every hole and "
    "every licence, from twice the element's crustal abundance to the low-end grade of a "
    "deposit type. Grey: below detection, its class not known. Hatched: read only by an "
    "instrument whose readings the database did not convert to the reference scale, shown as "
    "read and given no class. pXRF is screening grade; a class is not a grade."
)


class SceneSpec(BaseModel):
    """What the view draws beside its runs; every setting is presentation.

    ``terrain`` is the elevation raster the packages draw their hillshade from: the view's ground,
    its hillshade and the height every section and sample hangs from. ``boundary`` is the licence
    and ``areas`` the named outlines. ``elements`` are the surface sample elements drawn, the first
    shown when the page opens, and the elements a database's core pXRF is offered for as tracks
    on their fixed scales. ``margin_m`` widens the licence for the ground drawn around it.
    ``focus_area`` is the area the page opens on, the licence when none is named. A shell is drawn
    solid where its model's DOI index is at most the level its own inversion judged its depth of
    investigation at (``licence_scene.recorded_doi_level``). ``translations`` maps a language
    the page offers (``mn``) to the project's own names in it. The processing standard
    (``interpretation.scene``) sets the elements, the margin and the terrain cells;
    ``standard_exceptions`` names a licence's departures from it.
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
    terrain_cells: int = Field(default=256, ge=16, le=1024)
    title: str | None = None
    focus_area: str | None = None
    translations: dict[str, dict[str, str]] = Field(default_factory=dict)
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
    trenches: Path | None = None,
    trench_tables: Sequence[Path] = (),
    satellite_run: Path | None = None,
    mineral_systems_run: Path | None = None,
    zonation_run: Path | None = None,
) -> dict[str, Any]:
    """Draw the given sealed runs (their scientific folders) into one view in ``output``.

    ``drill_specs`` are drilling specifications whose historical holes and trench centre-lines
    are drawn where each places them (the first given wins a hole or trench two of them read);
    ``trenches`` is an end-point table of further trenches and ``trench_tables`` the folders of
    trench interval tables their logged zones are read from.
    """

    from mining_pipeline.core.drilling.hole_support import read_specification_holes
    from mining_pipeline.core.ip.package import read_runs
    from mining_pipeline.core.magnetics import bodies
    from mining_pipeline.core.spatial.vector_io import read_layer_in
    from mining_pipeline.core.terrain.global_dem import declared_vertical_datum
    from mining_pipeline.core.terrain.terrain_sampling import SceneRasterTerrain
    from mining_pipeline.engine.workflows import drill_logs
    from mining_pipeline.products import (
        color_ramps,
        licence_scene,
        map_sheets,
        scene_compose,
        scene_imagery,
        scene_omf,
    )
    from mining_pipeline.products.geochemistry_package import read_assay_run, read_pxrf_run
    from mining_pipeline.products.ip_section_display import line_section
    from mining_pipeline.products.sheet_package import safe_name

    spec_path = Path(spec_path).resolve()
    base = spec_path.parent
    spec = SceneSpec.model_validate(read_specification(spec_path, "interpretation.scene"))
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    terrain_path = beside(spec.terrain, base)
    terrain = SceneRasterTerrain(terrain_path, epsg=spec.epsg, fallback=np.nan)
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

    drapes = []
    hillshade = licence_scene.hillshade_drape(terrain_path, extent, spec.epsg)
    if hillshade is not None:
        drapes += _tagged([hillshade], "base")
    drapes += _tagged(scene_imagery.geology_drapes(spec.geology, base, spec.epsg, extent), "base")
    remote: dict[str, str | None] = {"satellite": None, "mineral_systems": None}
    mineral_overlays: list[dict] = []
    if satellite_run is not None:
        remote["satellite"] = _run_id(satellite_run)
        drapes += _tagged(
            scene_imagery.satellite_drapes(Path(satellite_run), remote["satellite"], spec.epsg),
            "remote_sensing",
        )
    if mineral_systems_run is not None:
        remote["mineral_systems"] = _run_id(mineral_systems_run)
        drapes += _tagged(
            scene_imagery.mineral_system_drapes(
                Path(mineral_systems_run), remote["mineral_systems"]
            ),
            "remote_sensing",
        )
        mineral_overlays = _tagged(
            scene_imagery.mineral_system_overlays(
                Path(mineral_systems_run), remote["mineral_systems"]
            ),
            "remote_sensing",
        )
    zonation = None if zonation_run is None else _run_id(zonation_run)
    if zonation_run is not None:
        drapes += _tagged(
            scene_imagery.zonation_drapes(Path(zonation_run), str(zonation)), "geochemistry"
        )
    shells: list[dict] = []
    runs: dict[str, list[str]] = {"magnetics": [], "ip_lines": [], "ip_volume": []}
    for run in magnetics_runs:
        run_id = _run_id(run)
        runs["magnetics"].append(run_id)
        drapes += _tagged(licence_scene.magnetic_field_drapes(Path(run), run_id), "geophysics")
        written = bodies.load_bodies(Path(run) / "inversion")
        drawn = {record["scope"] for record in written}
        for scope_dir in sorted(
            path for path in (Path(run) / "inversion").glob("*") if path.is_dir()
        ):
            if scope_dir.name not in drawn:
                written += licence_scene.model_shells(
                    scope_dir, output / "Model_Shells" / run_id, terrain, spec.epsg
                )
        shells += _shells(written, run_id)
    for volume_run in ip_volume_runs:
        run_id = _run_id(volume_run)
        runs["ip_volume"].append(run_id)
        own = _shells(bodies.load_bodies(Path(volume_run) / "inversion"), run_id)
        licence_scene.name_fits(own, Path(volume_run))
        shells += own
    licence_scene.open_drape(drapes)
    licence_scene.doi_solids(shells, terrain)
    licence_scene.name_scopes(shells, areas)
    licence_scene.open_shells(shells)

    textured: list[dict] = []
    lines = read_runs([Path(run) for run in ip_runs], spec.epsg) if ip_runs else []
    for line in lines:
        textured += _tagged(
            licence_scene.section_layers(line, line_section(line), terrain, visible=True),
            "geophysics",
            licence_scene.layer_area(areas, declared=line.support.get("area"), trace=line.trace),
        )
    runs["ip_lines"] = sorted({line.run_id for line in lines})

    populations = []
    if assay_run is not None:
        populations += read_assay_run(Path(assay_run))
    if pxrf_run is not None:
        populations += read_pxrf_run(Path(pxrf_run))
    for population in populations:
        # An element the pXRF run's laboratory gate holds out is drawn nowhere.
        held = set(population.evidence.element)
        elements = [element for element in spec.elements if element in held]
        # The surface samples open hidden, each element one tick away in the Geochemistry list.
        textured += _tagged(
            licence_scene.geochemistry_layers(population, elements, terrain, visible=False),
            "geochemistry",
            licence_scene.layer_area(areas, within=_samples(population)),
        )

    history_notes: list[str] = []
    supports = [
        read_specification_holes(path, epsg=spec.epsg, terrain=terrain, notes=history_notes)
        for path in drill_specs
    ]
    historical, historical_logs, origin = licence_scene.historical_holes(supports)
    drawn_trenches = _trenches(supports, trenches, extent)
    overlays = [
        layer
        for layer in (
            *_tagged(
                [
                    licence_scene.outline_overlay("Areas", areas, map_sheets.AREA_COLOUR),
                    licence_scene.line_overlay(lines),
                ],
                "context",
            ),
            *_trench_layers(drawn_trenches, trench_tables, areas),
            *mineral_overlays,
        )
        if layer is not None
    ]
    focus_areas = [
        {"name": name, "bounds": tuple(bounds), "elevation_m": _ground(terrain, bounds)}
        for name, bounds in (
            (spec.project, extent),
            *((name, geometry.bounds) for name, geometry in areas),
        )
    ]
    stem = safe_name(spec.project, "Licence")
    html = output / f"{stem}_3D_View.html"
    ground = terrain(np.linspace(extent[0], extent[2], 64), np.linspace(extent[1], extent[3], 64))
    ground = ground[np.isfinite(ground)]
    title = spec.title or f"{spec.project}: 3-D view"
    notes = _notes(
        terrain_path,
        historical=bool(historical),
        trenches=bool(drawn_trenches),
        remote=satellite_run is not None or mineral_systems_run is not None,
        zonation=zonation_run is not None,
    )
    layers: dict[str, Any] = {
        "project_name": spec.project,
        "run_id": _run_id(output),
        "epsg": spec.epsg,
        "bodies": shells,
        "surface_rgb": None,
        "surface_extent": None,
        "surface_elevation_m": float(np.median(ground)) if ground.size else 0.0,
        "boundary": boundary,
        "status": "sealed runs drawn; nothing recalculated",
        "overlays": overlays,
        "terrain_of": terrain,
        "terrain_name": terrain_path.name,
        "terrain_cells": spec.terrain_cells,
        "vertical_datum": declared_vertical_datum(terrain_path),
        "method": "licence",
        "scene_notes": notes,
        "drapes": _placed(drapes, areas),
        "textured": textured,
        "title": title,
        "focus_areas": focus_areas,
        "initial_focus": _focus(spec.focus_area, focus_areas),
        "translations": spec.translations,
    }
    holes, channels, pxrf = 0, 0, None
    if database_run is not None or historical:
        specification, pxrf = _log_specification(
            Path(database_run) if database_run is not None else None,
            model_check_run,
            output,
            spec.elements,
            epsg=spec.epsg,
            historical=(historical, historical_logs),
            areas=areas,
        )
        if pxrf["offered"]:
            layers["scene_notes"] = [*layers["scene_notes"], PXRF_TRACK_NOTE]
        scene_compose.write_scene_html(output, stem, filename=BASE_SCENE, **layers)
        report = drill_logs.execute(output / BASE_SCENE, html, specification=specification)
        holes, channels = report["holes"], report["channels"]
    else:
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
            "zonation": zonation,
            **remote,
        },
        "historical": {
            "specifications": [Path(path).name for path in drill_specs],
            "holes": len(historical),
            "holes_by_specification": {
                name: sum(value == name for value in origin.values())
                for name in dict.fromkeys(origin.values())
            },
            "trenches": [trench["id"] for trench in drawn_trenches],
            "trench_table": Path(trenches).name if trenches is not None else None,
            "notes": history_notes,
        },
        "layers": {
            "shells": len(shells),
            "drapes": [drape["name"] for drape in drapes],
            "sections": sum(record["group"].startswith("IP sections") for record in textured),
            "sample_layers": sum(
                record["group"].startswith("Surface samples") for record in textured
            ),
            "overlays": list(dict.fromkeys(overlay["name"] for overlay in overlays)),
            "holes": holes,
            "log_channels": channels,
            "pxrf_tracks": pxrf,
            "historical_holes": len(historical),
            "trenches": len(drawn_trenches),
            "remote_sensing_drapes": sum(
                str(drape.get("group", "")).startswith(("Satellite", "Mineral systems"))
                for drape in drapes
            ),
        },
    }
    licence_scene.write_facts(output / FACTS, facts)
    return facts


def _notes(
    terrain: Path, *, historical: bool, trenches: bool, remote: bool, zonation: bool
) -> list[str]:
    """The notes the page shows behind About, for what the view draws."""

    from mining_pipeline.products import color_ramps

    notes = [
        f"Ground and hillshade: {terrain.name}, the raster the 2-D packages draw on.",
        "Colours follow the shared colour standard "
        f"{color_ramps.STYLE_VERSION}: susceptibility and magnetisation amplitude inferno, "
        "chargeability plasma, resistivity viridis, concentration on the geochemistry palette.",
        "A section hangs below its line from the view's terrain, faded below its run's depth of "
        "investigation. Shells are the bodies each run wrote. A joint 3-D IP model draws its "
        "chargeability shells and, apart from them, its conductors: conductivity (1000 divided by "
        "the resistivity, in mS/m) at or above its 90th and 97th percentiles over the ground "
        "every line speaks for, a line inverted for resistivity only included, solid where the "
        "resistivity's depth of investigation reaches; and its resistors, the resistivity in "
        "ohm m at or above its own 90th and 97th percentiles over the same ground, judged the "
        "same way; silicification and quartz veining can read resistive. Conductors and "
        "resistors are hidden until turned on. Where a run records them, conductivity and "
        "resistivity are contoured on a logarithmic scale, and a cell the inversion held at a "
        "bound it was given (a resistivity floor or ceiling, the chargeability ceiling) is "
        "unknown and inside no shell.",
        "A joint 3-D IP model also draws its chargeable ground split by the resistivity around "
        "it: the chargeability at or above its chargeable threshold in the cells below the "
        "model's median resistivity (chargeable, conductive) and in those at or above it "
        "(chargeable, resistive), where both are resolved; the chargeable, conductive ground is "
        "shown when the page opens and the chargeable, resistive ground is hidden until turned "
        "on. Where a model's lines measured chargeability over two decay windows, each window's "
        "lines are fitted on their own on the one resistivity, and their shells are named by "
        "those lines and drawn at their own levels.",
    ]
    if historical:
        notes.append(
            "Historical holes stand where their area's drilling specification places them, on "
            "the nominal straight path its calculation spreads their plausible positions around, "
            "collared on the view's terrain; their register analyses are shown in ppm."
        )
    if trenches:
        notes.append(
            "Historical trenches lie on the ground as their centre-lines or end points place "
            "them, their logged zones along them by chainage from the first point."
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
            "section."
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


def _trench_layers(trenches: Sequence[dict], tables: Sequence[Path], areas) -> list[dict | None]:
    """The trenches as one outline layer per area holding their first points, so the page lists
    each under its area (``licence_scene.layer_area``); the trenches no area holds share one."""

    from shapely.geometry import Point

    from mining_pipeline.products import licence_scene

    groups: dict[str | None, list[dict]] = {}
    for trench in trenches:
        line = trench["geometry"]
        start = None if line is None or line.is_empty else Point(line.coords[0][:2])
        groups.setdefault(licence_scene.layer_area(areas, start=start), []).append(trench)
    return [
        layer
        for area, group in groups.items()
        for layer in _tagged([licence_scene.trench_overlay(group, tables)], "drilling", area)
    ]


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
) -> tuple[Path, dict[str, Any]]:
    """The database run's drill-log specification with its alteration assemblages and, where a
    model check is given, its intervals added as categorical channels, and the ``historical``
    holes with their logs; written beside the view, with what it drew of the core pXRF. The
    database's core pXRF channels give way to element tracks of the view's declared
    ``elements`` on their fixed scales (``drill_pxrf_tracks``), for the elements the
    methodology offers. Each hole names the area holding its collar
    (``licence_scene.layer_area``), the one the page lists it under."""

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
    path = output / LOG_SPECIFICATION
    path.write_text(
        LogSpecification.model_validate(specification).model_dump_json(), encoding="utf-8"
    )
    return path, pxrf


def source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """The files the specification names: the terrain, the licence boundary and the areas."""

    from mining_pipeline.engine.workflows.package_layers import source_paths as layer_paths

    return layer_paths(spec, base)
