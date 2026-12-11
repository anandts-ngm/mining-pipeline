"""``drilling.package``: the drill design package of a finished ``drilling.calculate`` run.

The workflow only orchestrates. The run and the models its specification names are read by
``core.drilling.package_scene`` and drawn by ``products.drill_package``; nothing of the run's
results is recalculated. The package's lineage, back from the runs it draws to the raw data, is
gathered here (``package_layers.package_lineage``) for its Sources. :func:`draw` does both for
every package of a drill calculation; the trench package (``drilling.trench-package``,
``engine.workflows.trench_package``) is drawn through it too.
"""

from __future__ import annotations

import glob
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.core.drilling.package_scene import PackageSettings, load_scene

__all__ = [
    "SOURCE_KEYS",
    "draw",
    "execute",
    "provenance_tables",
    "source_paths",
    "source_settings",
]


def execute(
    spec_path: Path,
    drill_run: Path,
    output: Path,
    *,
    trenches: Path | None = None,
    trench_tables: list[Path] | tuple[Path, ...] = (),
    compare_run: Path | None = None,
    magnetics_run: Path | None = None,
    terrain_run: Path | None = None,
    geology_run: Path | None = None,
    value_run: Path | None = None,
    satellite_run: Path | None = None,
    settings_base: Path | None = None,
    **parameters: Any,
) -> dict[str, Any]:
    """Draw the package of the run in ``drill_run`` (its scientific folder) into
    ``output/package``.

    ``spec_path`` is the specification the run was made with; ``parameters`` are the
    :class:`PackageSettings` and the package's ``SourceSettings`` (``archive_root`` and
    ``provenance``), whose relative folders resolve against ``settings_base``, the invocation's
    folder (the specification's when not given). ``compare_run``, another run of the same area,
    adds a page and a table of what changed. ``magnetics_run``, ``terrain_run`` and
    ``geology_run``, sealed runs of the area, add a structure sheet. ``value_run``, a
    ``drilling.hole-value`` run of ``drill_run``, gives each drawn hole its class, the value of
    the target it tests and the value of its information, and draws every design of the run's
    contingent plans; with ``economics_filter`` it draws only its resource and exploration holes
    (``package_plans.drawn_designs``).
    ``satellite_run``, a ``remote-sensing.process`` run, adds its natural colour as the plans'
    faded background.
    """

    from mining_pipeline.products.drill_package import write_package

    def write(scene, out, provenance, backdrop):
        return write_package(
            scene,
            out,
            compare_run=Path(compare_run).resolve() if compare_run else None,
            provenance=provenance,
            background=backdrop,
        )

    facts = draw(
        write,
        spec_path,
        drill_run,
        output,
        trenches=trenches,
        trench_tables=trench_tables,
        context_runs=(compare_run,),
        magnetics_run=magnetics_run,
        terrain_run=terrain_run,
        geology_run=geology_run,
        value_run=value_run,
        satellite_run=satellite_run,
        settings_base=settings_base,
        parameters=parameters,
    )
    return {
        "run": facts["run_id"],
        "designs": [design["name"] for design in facts["designs"] if design["programme"]],
        "volumes": [volume["region_id"] for volume in facts["volumes"]],
        "trench_package": facts["trench_package"],
        "package": f"package/{facts['pdf']}",
        "pdf_pages": facts["pdf_pages"],
        "notes": facts["notes"],
        "qualification": "Presentation of a finished drill calculation: every entry, exit and hit "
        "fraction is the run's, and every value quoted along a hole is a model's own cell value; "
        "the drawn geophysics is interpolated between the models' cell centres for display "
        "only (bilinearly in a 2.5-D section, trilinearly in a 3-D model), so every peak and "
        "low drawn is a cell's.",
    }


def draw(
    write: Callable[[Any, Path, Any, Any], dict[str, Any]],
    spec_path: Path,
    drill_run: Path,
    output: Path,
    *,
    trenches: Path | None,
    trench_tables: list[Path] | tuple[Path, ...],
    context_runs: tuple[Path | None, ...] = (),
    magnetics_run: Path | None,
    terrain_run: Path | None,
    geology_run: Path | None,
    value_run: Path | None = None,
    satellite_run: Path | None,
    settings_base: Path | None,
    parameters: dict[str, Any],
) -> dict[str, Any]:
    """Load the scene of the run in ``drill_run`` and draw it with ``write`` (the scene, the
    output folder, the package's lineage and its satellite background, giving its facts), the
    way every package of a drill calculation is drawn; returns the facts.

    ``context_runs`` are other runs a writer reads itself (a drill package's ``compare_run``),
    which the lineage follows.
    """

    from mining_pipeline.core.datasets.package_lineage import run_root
    from mining_pipeline.engine.workflows.package_layers import background, package_lineage
    from mining_pipeline.products.drill_package_outputs import read_files

    sources = source_settings(parameters)
    settings = PackageSettings.model_validate(
        {key: value for key, value in parameters.items() if key not in SOURCE_KEYS}
    )
    output = Path(output).resolve()
    runs = [
        Path(run).resolve()
        for run in (
            drill_run, *context_runs, magnetics_run, terrain_run, geology_run, value_run,
            satellite_run,
        )
        if run is not None
    ]  # fmt: skip
    values = _hole_values(Path(drill_run), value_run)
    with tempfile.TemporaryDirectory(prefix="drill_package_") as cache:
        scene = load_scene(
            Path(spec_path).resolve(),
            Path(drill_run).resolve(),
            settings,
            Path(cache),
            trenches=Path(trenches) if trenches is not None else None,
            trench_tables=tuple(Path(path) for path in trench_tables),
            magnetics_run=Path(magnetics_run).resolve() if magnetics_run else None,
            terrain_run=Path(terrain_run).resolve() if terrain_run else None,
            geology_run=Path(geology_run).resolve() if geology_run else None,
            hole_values=values.holes if values is not None else None,
            hole_value_facts=dict(values.facts) if values is not None else None,
        )
        scene.trench_values = values.trenches if values is not None else None
        _deposit_bodies(scene)
        # A file the package read inside another run is that run's output, so the lineage
        # follows the run; the files outside any run are the package's own.
        read = read_files(scene)
        runs += [root for path in read if (root := run_root(path)) is not None]
        own = [path for path in read if run_root(path) is None]
        base = Path(settings_base) if settings_base is not None else Path(spec_path).parent
        return write(
            scene,
            output,
            package_lineage(sources, base, runs, own),
            background(satellite_run, boundary=scene.licence, terrain=scene.terrain_path),
        )


def _crossings(scene, run) -> dict[str, list[dict[str, Any]]]:
    """Every body of the deposit-hypotheses run ``run`` that each drawn design's planned path
    crosses, by design id, in order down the hole: the stretches the drill calculation finds for
    a deposit-body hole's other bodies and ``drilling.deposit-check`` and the 3-D view find for
    every hole, by the same samples every ``deposit_check.TRACE_STEP_M`` down the straight
    planned path from the drawn collar and the same reading of each body's own cells
    (``body_holes.path_crossings``, ``deposit_check.body_crossings``), so a hole's page names
    every body the view shows it passing through."""

    import pandas as pd

    from mining_pipeline.core.drilling.body_holes import path_crossings
    from mining_pipeline.core.drilling.deposit_check import TRACE_STEP_M
    from mining_pipeline.engine.workflows.drill_body_holes import every_body

    designs = {str(d["design_id"]): d for d in scene.designs}
    if not designs:
        return {}
    rows = pd.DataFrame(
        {
            "design_id": list(designs),
            "easting": [float(d["collar"][0]) for d in designs.values()],
            "northing": [float(d["collar"][1]) for d in designs.values()],
            "rl_m": [float(d["collar"][2]) for d in designs.values()],
            "azimuth_deg": [float(d["azimuth_grid"]) for d in designs.values()],
            "dip_deg": [-abs(float(d["dip"])) for d in designs.values()],
            "planned_depth_m": [float(d["length"]) for d in designs.values()],
        }
    )
    bodies = {body.target: body for body in every_body(run)}
    found: dict[str, list[dict[str, Any]]] = {name: [] for name in designs}
    stretches = path_crossings(rows, list(bodies.values()), float(TRACE_STEP_M))
    for item in stretches.sort_values(["hole_id", "from_m"]).to_dict("records"):
        body = bodies[str(item["target"])]
        found[str(item["hole_id"])].append(
            {
                "key": body.target,
                "body": body.body,
                "model": body.label,
                "factor": body.factor,
                "band": body.band,
                "from_m": round(float(item["from_m"]), 1),
                "to_m": round(float(item["to_m"]), 1),
            }
        )
    return found


def _hypotheses_files(spec: dict[str, Any], resolve) -> tuple[Path | None, list[Path]]:
    """The deposit-hypotheses run the drill calculation's deposit-body tier read
    (``drill_body_holes.body_source``) and the files of its package the bodies' dimensions are
    read from; none where the specification names no such run."""

    from mining_pipeline.engine.workflows.drill_body_holes import HYPOTHESES_FILES, body_source
    from mining_pipeline.products.deposit_hypotheses import DIMENSIONS_TABLE, FOLDER

    source = body_source(spec, resolve)
    if source is None:
        return None, []
    folder = Path(source["folder"])
    found = [folder / "Operation_Facts.json"]
    for pattern in (*HYPOTHESES_FILES, DIMENSIONS_TABLE):
        found += sorted((folder / FOLDER).glob(pattern))
    return folder, found


def _deposit_bodies(scene) -> None:
    """Give the scene every body of the deposit-hypotheses run its specification links that each
    drawn hole's planned path crosses (``PackageScene.body_crossings``, :func:`_crossings`); and,
    where it draws a deposit-body hole or trench or a hole crosses a body, the depth below ground
    and size of the run's bodies (``PackageScene.deposit_bodies``, by body key), as that run's
    package gives them (``HypothesesRun.dimensions``), and the cells of the bodies its
    holes and trenches test or its holes cross (``PackageScene.deposit_body_cells``). A run that
    is no longer there is noted where a hole or trench tests one of its bodies, and given none."""

    from mining_pipeline.core.drilling.hole_tiers import DEPOSIT_BODY
    from mining_pipeline.products.deposit_hypotheses import DIMENSIONS_SEALED, read_results

    tested = any(d["tier"] == DEPOSIT_BODY for d in scene.designs) or any(
        t["kind"] == DEPOSIT_BODY for t in scene.trench_designs
    )
    folder, files = _hypotheses_files(scene.spec, scene.resolve)
    if folder is None:
        return
    if not (folder / "Operation_Facts.json").is_file():
        if tested:
            scene.notes.append(
                f"The deposit-hypotheses run the deposit-body holes and trenches test ({folder}) "
                "is not there, so the bodies' dimensions are not given."
            )
        return
    run = read_results(folder)
    scene.inputs += [(f"deposit hypotheses: {path.name}", path, True) for path in files]
    scene.deposit_bodies_run = run.run_id
    scene.body_crossings = _crossings(scene, run)
    crossed = {item["key"] for items in scene.body_crossings.values() for item in items}
    if not tested and not crossed:
        return
    dimensions = run.dimensions()
    if dimensions.attrs["basis"] != DIMENSIONS_SEALED:
        scene.notes.append(
            f"The deposit-hypotheses run {run.run_id} sealed no body dimensions table (it was "
            "written before 2 December 2026), so its bodies' dimensions are measured again on "
            "what it recorded."
        )
    scene.deposit_bodies = {str(row["target"]): row for row in dimensions.to_dict("records")}
    # The trench package names what a body trench's logging should look for, from the models
    # the body's run ranks, and draws the body's plan footprint.
    barren = str((run.facts.get("licence") or {}).get("barren") or "")
    tested = {str(t["row"].get("body_target")) for t in scene.trench_designs}
    tested |= {str(d["row"].get("body_target")) for d in scene.designs}
    # The sections outline the bodies a hole is aimed at and those its path crosses on the way.
    cells = run.body_cells
    if cells is not None and len(cells):
        scene.deposit_body_cells = {
            str(target): part.reset_index(drop=True)
            for target, part in cells.groupby(cells["target"].astype(str))
            if str(target) in tested | crossed
        }
    if barren:
        scene.deposit_rankings = {
            target: run.ranking(target, "body", barren)["models"]
            for target in sorted(tested & set(run.rankings["target"].astype(str)))
        }
    bodies = run.bodies
    epsg = getattr(scene, "epsg", None)
    if len(bodies) and "target" in bodies:
        bodies = bodies.to_crs(epsg) if bodies.crs is not None and epsg else bodies
        scene.deposit_footprints = {
            str(row.target): row.geometry
            for row in bodies.itertuples()
            if str(row.target) in tested
        }


def _hole_values(drill_run: Path, value_run: Path | None):
    """A ``drilling.hole-value`` run, refused unless it valued ``drill_run``."""

    if value_run is None:
        return None
    from mining_pipeline.core.datasets.run_folders import run_folder
    from mining_pipeline.products.hole_value import read_hole_values

    values = read_hole_values(Path(value_run))
    _folder, drill_id = run_folder(drill_run, "drilling.calculate", "Operation_Native_Spec.json")
    if values.drill_run != drill_id:
        raise ValueError(f"{values.run_id} valued the holes of {values.drill_run}, not {drill_id}")
    return values


#: The parameters that name where the package's Sources come from, beside its PackageSettings.
SOURCE_KEYS = ("archive_root", "provenance")


def source_settings(parameters: dict[str, Any]):
    """The invocation's ``archive_root`` and ``provenance`` (``SourceSettings``)."""

    from mining_pipeline.products.drill_package_outputs import SourceSettings

    return SourceSettings.model_validate(
        {key: parameters[key] for key in SOURCE_KEYS if key in parameters}
    )


def provenance_tables(parameters: dict[str, Any], base: Path) -> list[Path]:
    """The governance records the package's Sources read, bound with the run: every CSV record
    of each ``provenance`` folder, as ``package_layers.source_paths`` binds a specification's."""

    from mining_pipeline.core.datasets.package_lineage import origin_tables

    found = [
        table
        for register in source_settings(parameters).provenance
        for table in origin_tables(beside(register.folder, base))
    ]
    return list(dict.fromkeys(found))


def source_paths(spec: dict[str, Any], base: Path) -> list[Path]:
    """The files the package reads beyond the run itself: the terrain, the boundary and area
    footprints, the IP sections, joint 3-D IP models, and the scalar and MVI magnetic models,
    each scalar model with the readings it was fitted to and its inversion's record, which the
    hole data copy."""

    from mining_pipeline.core.interpretation.ip_volume_members import (
        volume_model_files,
        volume_model_patterns,
    )
    from mining_pipeline.core.ip.storage import MANIFEST
    from mining_pipeline.core.magnetics.body_response import block_files

    def resolve(value) -> Path:
        return beside(value, base)

    found = [resolve(spec[key]) for key in ("terrain", "boundary") if spec.get(key)]
    extent = spec.get("grid", {}).get("extent", {})
    if isinstance(extent, dict):
        found += [
            resolve(item["vector"]) for item in extent.get("footprints", []) if "vector" in item
        ]
    geophysics = spec.get("geophysics", {})
    for pattern in geophysics.get("ip", {}).get("section_models", []):
        for name in sorted(glob.glob(str(resolve(pattern)))):
            path = Path(name)
            found.append(path)
            found += [
                path.with_name(path.name.replace("_Model_v01.parquet", suffix))
                for suffix in ("_Metadata_v01.json", "_Data_v01.parquet")
            ]
            found += sorted(path.parents[2].glob("*IP_Line_Support_v01.gpkg"))
    for pattern in volume_model_patterns(geophysics.get("ip", {})):
        for name in sorted(glob.glob(str(resolve(pattern)))):
            path = Path(name)
            found += [path, *volume_model_files(path), path.parent / MANIFEST]
    for model in geophysics.get("magnetics", {}).get("models", []):
        kind = model.get("kind", "scalar")
        if kind not in ("scalar", "mvi"):
            continue
        for name in sorted(glob.glob(str(resolve(model["pattern"])))):
            path = Path(name)
            found += [path, *(block_files(path, "scalar") if kind == "scalar" else ())]
    # The deposit-hypotheses run the deposit-body holes and trenches test, whose bodies' sizes
    # the packages give.
    found += _hypotheses_files(spec, resolve)[1]
    return [path for path in dict.fromkeys(found) if path.exists()]
