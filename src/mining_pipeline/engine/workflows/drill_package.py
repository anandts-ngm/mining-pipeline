"""``drilling.package``: the drill design package of a finished ``drilling.calculate`` run.

The workflow only orchestrates. The run and the models its specification names are read by
``core.drilling.package_scene`` and drawn by ``products.drill_package``; nothing of the run's
results is recalculated. The package's lineage, back from the runs it draws to the raw data, is
gathered here (``package_layers.package_lineage``) for its Sources.
"""

from __future__ import annotations

import glob
import tempfile
from pathlib import Path
from typing import Any

from mining_pipeline.core.datasets.paths import beside
from mining_pipeline.core.drilling.package_scene import PackageSettings, load_scene

__all__ = ["SOURCE_KEYS", "execute", "provenance_tables", "source_paths", "source_settings"]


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

    from mining_pipeline.core.datasets.package_lineage import run_root
    from mining_pipeline.engine.workflows.package_layers import background, package_lineage
    from mining_pipeline.products.drill_package import write_package
    from mining_pipeline.products.drill_package_outputs import read_files

    sources = source_settings(parameters)
    settings = PackageSettings.model_validate(
        {key: value for key, value in parameters.items() if key not in SOURCE_KEYS}
    )
    output = Path(output).resolve()
    runs = [
        Path(run).resolve()
        for run in (
            drill_run, compare_run, magnetics_run, terrain_run, geology_run, value_run,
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
        # A file the package read inside another run is that run's output, so the lineage
        # follows the run; the files outside any run are the package's own.
        read = read_files(scene)
        runs += [root for path in read if (root := run_root(path)) is not None]
        own = [path for path in read if run_root(path) is None]
        base = Path(settings_base) if settings_base is not None else Path(spec_path).parent
        facts = write_package(
            scene,
            output,
            compare_run=Path(compare_run).resolve() if compare_run else None,
            provenance=package_lineage(sources, base, runs, own),
            background=background(
                satellite_run, boundary=scene.licence, terrain=scene.terrain_path
            ),
        )
    return {
        "run": facts["run_id"],
        "designs": [design["name"] for design in facts["designs"] if design["programme"]],
        "volumes": [volume["region_id"] for volume in facts["volumes"]],
        "trenches": [trench["name"] for trench in facts["trenches"] if trench["programme"]],
        "package": f"package/{facts['pdf']}",
        "pdf_pages": facts["pdf_pages"],
        "notes": facts["notes"],
        "qualification": "Presentation of a finished drill calculation: every entry, exit and hit "
        "fraction is the run's, and every value quoted along a hole is a model's own cell value; "
        "the drawn geophysics is interpolated linearly between the models' cell centres for "
        "display only, so every value drawn is a cell's.",
    }


def _hole_values(drill_run: Path, value_run: Path | None):
    """A ``drilling.hole-value`` run, refused unless it valued ``drill_run``."""

    if value_run is None:
        return None
    from mining_pipeline.products.hole_value import read_hole_values
    from mining_pipeline.products.sheet_package import run_folder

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
    footprints, and the IP sections and magnetic models with their records."""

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
    for model in geophysics.get("magnetics", {}).get("models", []):
        if model.get("kind", "scalar") != "scalar":
            continue
        for name in sorted(glob.glob(str(resolve(model["pattern"])))):
            path = Path(name)
            scope = path.parent
            found += [
                path,
                scope / f"{scope.name}_Scalar_Data_Residuals_v01.parquet",
                scope / f"{scope.name}_Inversion_Metadata_v01.json",
            ]
    return [path for path in dict.fromkeys(found) if path.exists()]
